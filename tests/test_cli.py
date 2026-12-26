"""Runs whole commands with a fake site, player and menu."""

from dataclasses import replace
from datetime import date

import pytest

from anime_cli import cli, player, session
from anime_cli.cli import main
from anime_cli.history import History
from anime_cli.mal import Airing, InvalidClientId, MalError, SeasonTitle
from anime_cli.models import Anime, Audio, Episode, Stream
from anime_cli.player import Ending, PlayerError
from anime_cli.providers import NotFound, Provider, ProviderUnavailable

LENGTH = 1440.0
FRIEREN = Anime(
    provider="fake",
    provider_id="frieren",
    title="Frieren",
    mal_id=52991,
    kind="TV",
    year=2023,
    episode_count=4,
)
FRIEREN_2 = replace(FRIEREN, provider_id="frieren-2", title="Frieren Season 2", mal_id=59978)


class FakeSite(Provider):
    name = "fake"

    def __init__(self):
        self.titles = [FRIEREN]
        self.numbers = [1, 2, 2.5, 3]
        self.has_dub = True
        self.error = None
        self.searches = []

    def search(self, query):
        self.searches.append(query)
        if self.error:
            raise self.error
        return [anime for anime in self.titles if query.lower() in anime.title.lower()]

    def episodes(self, anime, audio=Audio.SUB):
        if anime.provider_id not in [known.provider_id for known in self.titles]:
            raise NotFound("The site does not know this title.")
        if audio is Audio.DUB and not self.has_dub:
            return []
        return [Episode(number) for number in self.numbers]

    def streams(self, anime, episode, audio=Audio.SUB):
        base = f"https://example.com/{audio}/{episode.label}"
        return [Stream(f"{base}/{height}", "A", height) for height in (1080, 720, 480)]


class FakePlayer:
    """Stands in for mpv. The viewer closes each video at the next position from ``stops``."""

    def __init__(self):
        self.stops = []
        self.titles = []
        self.starts = []
        self.urls = []

    def play(self, streams, title, start, on_progress, on_stream):
        self.titles.append(title)
        self.starts.append(start)
        self.urls.append([stream.url for stream in streams])
        stop = self.stops.pop(0)
        on_stream(streams[0])
        if isinstance(stop, Exception):
            raise stop
        on_progress(stop, LENGTH)
        return Ending.FINISHED if stop == LENGTH else Ending.STOPPED


class FakeMenu:
    """Picks the first label that contains the next of ``answers``, None backs out."""

    def __init__(self):
        self.answers = []
        self.shown = []

    def choose(self, prompt, labels, default=0, header=""):
        if len(labels) == 1:
            return 0
        self.shown.append((prompt, labels, default))
        answer = self.answers.pop(0)
        if answer is None:
            return None
        return next(index for index, label in enumerate(labels) if answer in label)


class FakeMal:
    """Stands in for MyAnimeList."""

    def __init__(self):
        self.titles = []
        self.error = None
        self.asked = []

    def season(self, year, name):
        self.asked.append((year, name))
        if self.error:
            raise self.error
        return self.titles

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        pass


def seasonal(anime, airing=Airing.NOW, start_date="2026-10-02", score=8.4, is_new=True):
    """Describe a title the way MyAnimeList does, without the site's id."""
    anime = replace(anime, provider="myanimelist", provider_id=str(anime.mal_id))
    return SeasonTitle(anime, airing, start_date, score, is_new)


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))


@pytest.fixture(autouse=True)
def site(monkeypatch):
    site = FakeSite()
    monkeypatch.setattr(cli, "default_provider", lambda: site)
    return site


@pytest.fixture(autouse=True)
def viewer(monkeypatch):
    viewer = FakePlayer()
    monkeypatch.setattr(player, "play", viewer.play)
    return viewer


@pytest.fixture(autouse=True)
def menu(monkeypatch):
    menu = FakeMenu()
    monkeypatch.setattr(cli, "choose", menu.choose)
    return menu


@pytest.fixture(autouse=True)
def mal(monkeypatch):
    mal = FakeMal()
    monkeypatch.setattr(cli, "connect", lambda: mal)
    return mal


def test_search_plays_the_chosen_episode(site, viewer, menu, capsys):
    site.titles = [FRIEREN, FRIEREN_2]
    menu.answers = ["Season 2 (TV, 2023, 4 ep.)", "2.5"]
    viewer.stops = [600]

    assert main(["search", "frieren"]) == 0
    assert viewer.titles == ["Frieren Season 2, episode 2.5"]
    assert viewer.starts == [0]
    assert "Stopped at 10:00" in capsys.readouterr().out


def test_continue_returns_to_the_same_place(viewer):
    viewer.stops = [600, 900]
    main(["search", "frieren", "-e", "2"])

    assert main(["continue"]) == 0
    assert viewer.titles == ["Frieren, episode 2"] * 2
    assert viewer.starts == [0, 600]


def test_continue_goes_on_after_a_finished_episode(viewer, menu):
    viewer.stops = [LENGTH, 600]
    menu.answers = ["Quit"]
    main(["search", "frieren", "-e", "2"])
    main(["continue"])

    assert viewer.titles == ["Frieren, episode 2", "Frieren, episode 2.5"]
    assert viewer.starts == [0, 0]


def test_closing_the_player_during_the_credits_leads_to_the_next_episode(viewer, menu):
    viewer.stops = [1300, 600]
    menu.answers = ["Next"]
    main(["search", "frieren", "-e", "1"])

    assert viewer.titles == ["Frieren, episode 1", "Frieren, episode 2"]


def test_episode_menu_shows_progress_and_starts_at_the_right_one(viewer, menu):
    viewer.stops = [LENGTH, 754]
    menu.answers = ["Next", None]
    main(["search", "frieren", "-e", "1"])
    main(["search", "frieren"])

    prompt, labels, default = menu.shown[-1]
    assert prompt == "Episode"
    assert labels == ["1  [watched]", "2  [stopped at 12:34]", "2.5", "3"]
    assert default == 1


def test_continue_says_that_the_next_episode_is_not_out(viewer, capsys):
    viewer.stops = [LENGTH]
    main(["search", "frieren", "-e", "3"])

    assert main(["continue"]) == 0
    assert "nothing after episode 3 yet" in capsys.readouterr().out
    assert len(viewer.titles) == 1


def test_completed_titles_are_not_offered_again(site, viewer, capsys):
    site.numbers = [1, 2, 3, 4]
    viewer.stops = [LENGTH]
    main(["search", "frieren", "-e", "4"])

    assert main(["continue"]) == 0
    assert "Nothing to continue" in capsys.readouterr().out


def test_continue_finds_a_title_whose_id_has_changed(site, viewer):
    viewer.stops = [600, 700, 800]
    main(["search", "frieren", "-e", "2"])
    site.titles = [replace(FRIEREN_2, provider_id="x"), replace(FRIEREN, provider_id="new")]
    main(["continue"])
    main(["continue"])

    assert viewer.titles == ["Frieren, episode 2"] * 3
    assert viewer.starts == [0, 600, 700]
    assert len(site.searches) == 2  # the new id was remembered


def test_continue_reports_a_title_that_is_gone(site, viewer, capsys):
    viewer.stops = [600]
    main(["search", "frieren", "-e", "2"])
    site.titles = [FRIEREN_2]

    assert main(["continue"]) == 1
    assert "The site does not know this title" in capsys.readouterr().err


def test_dub_is_remembered(viewer):
    viewer.stops = [600, 700]
    main(["search", "frieren", "-e", "2", "--dub"])
    main(["continue"])

    assert all("/dub/" in urls[0] for urls in viewer.urls)


def test_missing_dub_is_reported(site, capsys):
    site.has_dub = False

    assert main(["search", "frieren", "--dub"]) == 1
    assert capsys.readouterr().err == 'anime: fake lists no English dub of "Frieren" yet.\n'


@pytest.mark.parametrize(
    ("quality", "order"), [("720p", [720, 480, 1080]), ("480", [480, 720, 1080])]
)
def test_quality_is_a_preference_not_a_filter(viewer, quality, order):
    viewer.stops = [600]
    main(["search", "frieren", "-e", "1", "-q", quality])

    assert [int(url.rsplit("/", 1)[1]) for url in viewer.urls[0]] == order


def test_progress_survives_ctrl_c(viewer, monkeypatch):
    def interrupted(streams, title, start, on_progress, on_stream):
        on_progress(600, LENGTH)
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(player, "play", interrupted)
        assert main(["search", "frieren", "-e", "1"]) == 130
    viewer.stops = [700]
    main(["continue"])

    assert viewer.starts == [600]


def test_progress_is_saved_during_playback(monkeypatch):
    """Closing the terminal window ends the program without any cleanup."""
    now = 0.0
    saved = []

    def play(streams, title, start, on_progress, on_stream):
        nonlocal now
        for _ in range(60):
            now += 1
            on_progress(600 + now, LENGTH)
        with History() as history:
            saved.append(history.entries()[0].last.position)
        return Ending.STOPPED

    monkeypatch.setattr(session.time, "monotonic", lambda: now)
    monkeypatch.setattr(player, "play", play)
    main(["search", "frieren", "-e", "1"])

    assert 655 <= saved[0] <= 660


def test_failed_playback_leaves_the_history_alone(viewer, menu, capsys):
    viewer.stops = [LENGTH, PlayerError("Nothing works."), 600]
    menu.answers = ["Quit"]
    main(["search", "frieren", "-e", "1"])

    assert main(["search", "frieren", "-e", "1"]) == 1
    assert capsys.readouterr().err == "anime: Nothing works.\n"
    main(["continue"])
    assert viewer.titles[-1] == "Frieren, episode 2"


def test_a_quick_look_at_a_finished_episode_does_not_restart_it(viewer, menu):
    viewer.stops = [LENGTH, 5, 600]
    menu.answers = ["Quit", "Quit"]
    main(["search", "frieren", "-e", "1"])
    main(["search", "frieren", "-e", "1"])
    main(["continue"])

    assert viewer.titles[-1] == "Frieren, episode 2"


def test_history_lists_the_latest_first(site, viewer, menu, capsys):
    site.titles = [FRIEREN, FRIEREN_2]
    viewer.stops = [LENGTH, 754]
    menu.answers = ["Frieren (", "Quit"]
    main(["search", "frieren", "-e", "1"])
    main(["search", "season 2", "-e", "3"])
    capsys.readouterr()

    assert main(["history"]) == 0
    first, second = capsys.readouterr().out.splitlines()
    assert first.endswith("  Frieren Season 2, episode 3, stopped at 12:34")
    assert second.endswith("  Frieren, episode 1, watched")


def test_movie_is_played_without_asking(site, viewer, menu):
    site.titles = [replace(FRIEREN, title="Kimi no Na wa.", kind="MOVIE", episode_count=1)]
    site.numbers = [1]
    viewer.stops = [LENGTH]

    assert main(["search", "kimi", "no", "na", "wa."]) == 0
    assert viewer.titles == ["Kimi no Na wa."]
    assert menu.shown == []


def test_backing_out_of_a_menu_ends_quietly(viewer, menu, capsys):
    menu.answers = [None]

    assert main(["search", "frieren"]) == 0
    assert viewer.titles == []
    assert capsys.readouterr().err == ""


def test_no_results(capsys):
    assert main(["search", "no", "such", "title"]) == 1
    assert capsys.readouterr().err == 'Nothing found for "no such title".\n'


def test_unknown_episode(capsys):
    assert main(["search", "frieren", "-e", "40"]) == 1
    assert "Episode 40 is not available, the site has 1 to 3" in capsys.readouterr().err


def test_title_without_episodes(site, capsys):
    site.numbers = []

    assert main(["search", "frieren"]) == 1
    assert 'fake lists no episodes of "Frieren" yet' in capsys.readouterr().err


def test_site_errors_are_one_line(site, capsys):
    site.error = ProviderUnavailable("The site does not respond.")

    assert main(["search", "frieren"]) == 1
    assert capsys.readouterr().err == "anime: The site does not respond.\n"


def test_titles_cannot_control_the_terminal(site, viewer, capsys):
    site.titles = [replace(FRIEREN, title="Frieren\x1b]52;c;ZXZpbA==\x07")]
    viewer.stops = [600]
    main(["search", "frieren", "-e", "1"])
    main(["history"])

    output = capsys.readouterr().out
    assert "\x1b" not in output + viewer.titles[0]
    assert "\x07" not in output + viewer.titles[0]


@pytest.mark.parametrize(
    ("args", "season", "prompt"),
    [
        ([], (2026, "fall"), "Fall 2026"),
        (["previous"], (2026, "summer"), "Summer 2026"),
        (["next"], (2027, "winter"), "Winter 2027"),
    ],
)
def test_season_is_counted_from_today(mal, menu, monkeypatch, args, season, prompt):
    class Today(date):
        @classmethod
        def today(cls):
            return cls(2026, 12, 26)

    monkeypatch.setattr(cli, "date", Today)
    mal.titles = [seasonal(FRIEREN), seasonal(FRIEREN_2)]
    menu.answers = [None]

    assert main(["season", *args]) == 0
    assert mal.asked == [season]
    assert menu.shown[0][0] == prompt


def test_season_menu_describes_the_titles(mal, menu):
    one_piece = replace(FRIEREN, title="One Piece", year=1999, episode_count=None)
    mal.titles = [
        seasonal(FRIEREN, Airing.FINISHED),
        seasonal(FRIEREN_2, score=None),
        seasonal(FRIEREN_2, Airing.UPCOMING, start_date="2027-01-10", score=None),
        seasonal(FRIEREN_2, Airing.UPCOMING, start_date=None, score=None),
        seasonal(one_piece, score=8.72, is_new=False),
    ]
    menu.answers = [None]
    main(["season"])

    _, labels, _ = menu.shown[0]
    assert labels == [
        "Frieren (TV, 4 ep., score 8.40)",
        "Frieren Season 2 (TV, 4 ep., airing)",
        "Frieren Season 2 (TV, 4 ep., starts 2027-01-10)",
        "Frieren Season 2 (TV, 4 ep., no start date yet)",
        "One Piece (TV, 1999, airing, score 8.72)",
    ]


def test_season_leads_to_playback(site, viewer, menu, mal):
    site.titles = [FRIEREN, FRIEREN_2]
    mal.titles = [seasonal(FRIEREN), seasonal(FRIEREN_2)]
    menu.answers = ["Season 2", "2.5"]
    viewer.stops = [600, 700]

    assert main(["season"]) == 0
    assert main(["continue"]) == 0
    assert viewer.titles == ["Frieren Season 2, episode 2.5"] * 2
    assert viewer.starts == [0, 600]
    assert len(site.searches) == 1  # from then on the site's own id is known


def test_season_title_is_found_under_its_other_name(site, viewer, menu, mal):
    mal.titles = [seasonal(replace(FRIEREN, title="Sousou no Frieren", alt_titles=("Frieren",)))]
    menu.answers = ["2"]
    viewer.stops = [600]

    assert main(["season", "--dub"]) == 0
    assert site.searches == ["Sousou no Frieren", "Frieren"]
    assert viewer.titles == ["Frieren, episode 2"]
    assert "/dub/" in viewer.urls[0][0]


def test_season_title_is_not_confused_with_a_namesake(site, viewer, mal, capsys):
    site.titles = [replace(FRIEREN, mal_id=1)]
    mal.titles = [seasonal(FRIEREN)]

    assert main(["season"]) == 1
    assert 'Could not find "Frieren" on fake' in capsys.readouterr().err
    assert viewer.titles == []


def test_upcoming_title_is_not_looked_up(site, mal, capsys):
    mal.titles = [seasonal(FRIEREN, Airing.UPCOMING, start_date="2027-01-10")]

    assert main(["season", "next"]) == 0
    assert capsys.readouterr().out == "Frieren is not out yet (starts 2027-01-10).\n"
    assert site.searches == []


def test_mal_errors_are_one_line(mal, capsys):
    mal.error = MalError("Could not reach MyAnimeList.")

    assert main(["season"]) == 1
    assert capsys.readouterr().err == "anime: Could not reach MyAnimeList.\n"


def test_refused_client_id_can_be_replaced(mal, capsys):
    mal.error = InvalidClientId("MyAnimeList does not accept the Client ID.")

    assert main(["season"]) == 1
    assert "anime-cli/mal-client-id" in capsys.readouterr().err


def test_without_a_command_help_is_shown(capsys):
    assert main([]) == 0
    assert "continue" in capsys.readouterr().out
