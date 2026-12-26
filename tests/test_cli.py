"""Runs whole commands with a fake site, player and menu."""

import time
from dataclasses import replace
from datetime import date

import pytest

from anime_cli import cli, player, session
from anime_cli.cli import main
from anime_cli.history import History
from anime_cli.mal import (
    Airing,
    InvalidClientId,
    ListState,
    ListStatus,
    LoginRequired,
    MalError,
    MalTitle,
)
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

    def choose(self, prompt, labels, default=0, header="", always_ask=False):
        if len(labels) == 1 and not always_ask:
            return 0
        self.shown.append((prompt, labels, default))
        answer = self.answers.pop(0)
        if answer is None:
            return None
        return next(index for index, label in enumerate(labels) if answer in label)


class FakeMal:
    """Stands in for MyAnimeList, with the public lists and the user's own."""

    def __init__(self):
        self.titles = []  # of every season
        self.listed = {}  # the user's list by id
        self.logged_in = False
        self.error = None
        self.asked = []

    def season(self, year, name):
        self.asked.append((year, name))
        self.fail()
        return self.titles

    def open_account(self):
        if not self.logged_in:
            raise LoginRequired("This needs your MyAnimeList account. Log in: anime login")
        return self

    def user_name(self):
        return "tester"

    def my_list(self):
        self.fail()
        return list(self.listed.values())

    def progress(self, mal_id):
        self.fail()
        title = self.listed.get(mal_id)
        return title and title.listed, 4

    def update(self, mal_id, changes):
        self.fail()
        status = watched(changes["status"], changes["num_watched_episodes"], time.time())
        self.listed[mal_id] = on_mal(replace(FRIEREN, mal_id=mal_id), listed=status)
        return status

    def fail(self):
        if self.error:
            raise self.error

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        pass


def on_mal(anime, airing=Airing.NOW, **fields):
    """Describe a title the way MyAnimeList does, without the site's id."""
    details = {
        "start_season": (2026, "fall"),
        "start_date": "2026-10-02",
        "end_date": None,
        "score": 8.4,
    }
    anime = replace(anime, provider="myanimelist", provider_id=str(anime.mal_id))
    return MalTitle(anime, airing, **details | fields)


@pytest.fixture(autouse=True)
def today(monkeypatch):
    class Today(date):
        @classmethod
        def today(cls):
            return cls(2026, 12, 26)

    monkeypatch.setattr(cli, "date", Today)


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
    monkeypatch.setattr(cli, "open_account", mal.open_account)
    monkeypatch.setattr(cli, "is_logged_in", lambda: mal.logged_in)
    monkeypatch.setattr(cli, "log_in", lambda: setattr(mal, "logged_in", True))
    monkeypatch.setattr(cli, "log_out", lambda: setattr(mal, "logged_in", False))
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
    assert "nothing left to watch for now" in capsys.readouterr().out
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
def test_season_is_counted_from_today(mal, menu, args, season, prompt):
    mal.titles = [on_mal(FRIEREN), on_mal(FRIEREN_2)]
    menu.answers = [None]

    assert main(["season", *args]) == 0
    assert mal.asked == [season]
    assert menu.shown[0][0] == prompt


def test_season_menu_describes_the_titles(mal, menu):
    one_piece = replace(FRIEREN, title="One Piece", year=1999, episode_count=None)
    mal.titles = [
        on_mal(FRIEREN, Airing.FINISHED),
        on_mal(FRIEREN_2, score=None),
        on_mal(FRIEREN_2, Airing.UPCOMING, start_date="2027-01-10", score=None),
        on_mal(FRIEREN_2, Airing.UPCOMING, start_date=None, score=None),
        on_mal(one_piece, score=8.72, start_season=(1999, "fall")),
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
    mal.titles = [on_mal(FRIEREN), on_mal(FRIEREN_2)]
    menu.answers = ["Season 2", "2.5"]
    viewer.stops = [600, 700]

    assert main(["season"]) == 0
    assert main(["continue"]) == 0
    assert viewer.titles == ["Frieren Season 2, episode 2.5"] * 2
    assert viewer.starts == [0, 600]
    assert len(site.searches) == 1  # from then on the site's own id is known


def test_season_title_is_found_under_its_other_name(site, viewer, menu, mal):
    mal.titles = [on_mal(replace(FRIEREN, title="Sousou no Frieren", alt_titles=("Frieren",)))]
    menu.answers = ["2"]
    viewer.stops = [600]

    assert main(["season", "--dub"]) == 0
    assert site.searches == ["Sousou no Frieren", "Frieren"]
    assert viewer.titles == ["Frieren, episode 2"]
    assert "/dub/" in viewer.urls[0][0]


def test_season_title_is_not_confused_with_a_namesake(site, viewer, mal, capsys):
    site.titles = [replace(FRIEREN, mal_id=1)]
    mal.titles = [on_mal(FRIEREN)]

    assert main(["season"]) == 1
    assert 'Could not find "Frieren" on fake' in capsys.readouterr().err
    assert viewer.titles == []


def test_upcoming_title_is_not_looked_up(site, mal, capsys):
    mal.titles = [on_mal(FRIEREN, Airing.UPCOMING, start_date="2027-01-10")]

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


def watched(state, count, updated_at=0.0):
    return ListStatus(ListState(state), count, updated_at)


def test_finished_episodes_are_sent_to_mal(viewer, menu, mal, capsys):
    mal.logged_in = True
    viewer.stops = [LENGTH, 600]
    menu.answers = ["Next"]
    main(["search", "frieren", "-e", "1"])

    assert mal.listed[52991].listed.watched == 1
    assert "  MyAnimeList: Frieren, 1 of 4\n" in capsys.readouterr().out


def test_progress_from_before_the_login_is_sent_then(viewer, menu, mal, capsys):
    viewer.stops = [LENGTH]
    menu.answers = ["Quit"]
    main(["search", "frieren", "-e", "2"])
    assert mal.listed == {}
    capsys.readouterr()

    assert main(["login"]) == 0
    assert mal.listed[52991].listed.watched == 2
    assert capsys.readouterr().out == "Logged in as tester.\n  MyAnimeList: Frieren, 2 of 4\n"


def test_mal_does_not_get_in_the_way_of_watching(viewer, menu, mal, capsys):
    mal.logged_in = True
    mal.error = MalError("Could not reach MyAnimeList.")
    viewer.stops = [LENGTH]
    menu.answers = ["Quit"]

    assert main(["search", "frieren", "-e", "2"]) == 0
    assert "will be sent later" in capsys.readouterr().out
    assert main(["sync"]) == 1
    mal.error = None
    assert main(["sync"]) == 0
    assert mal.listed[52991].listed.watched == 2
    assert capsys.readouterr().out.endswith("MyAnimeList is up to date.\n")


def test_sync_names_titles_that_mal_cannot_hold(site, viewer, menu, mal, capsys):
    site.titles = [replace(FRIEREN, mal_id=None, anilist_id=1)]
    viewer.stops = [LENGTH]
    menu.answers = ["Quit"]
    mal.logged_in = True
    main(["search", "frieren", "-e", "1"])

    assert main(["sync"]) == 0
    assert "Frieren has no single entry on MyAnimeList" in capsys.readouterr().out


def test_continue_knows_what_was_watched_elsewhere(viewer, menu, mal):
    viewer.stops = [LENGTH, 600]
    menu.answers = ["Quit"]
    main(["search", "frieren", "-e", "1"])
    mal.logged_in = True
    mal.listed[52991] = on_mal(FRIEREN, listed=watched("watching", 2, time.time() + 60))

    assert main(["continue"]) == 0
    assert viewer.titles[-1] == "Frieren, episode 2.5"


def test_episode_menu_shows_what_was_watched_elsewhere(menu, mal):
    mal.logged_in = True
    mal.listed[52991] = on_mal(FRIEREN, listed=watched("watching", 2))
    menu.answers = [None]
    main(["search", "frieren"])

    _, labels, default = menu.shown[-1]
    assert labels == ["1  [watched]", "2  [watched]", "2.5", "3"]
    assert default == 2


def test_unfinished_list_joins_both_sources(site, viewer, menu, mal):
    site.titles = [FRIEREN, FRIEREN_2]
    viewer.stops = [600, 700]
    menu.answers = ["Frieren (", "Season 2", "2.5"]
    main(["search", "frieren", "-e", "2"])
    mal.logged_in = True
    mal.listed = {
        1: on_mal(replace(FRIEREN, mal_id=1), listed=watched("completed", 4)),
        59978: on_mal(FRIEREN_2, listed=watched("on_hold", 3)),
    }

    assert main(["list"]) == 0
    assert menu.shown[1][:2] == (
        "Unfinished",
        [
            "Frieren, episode 2 of 4, stopped at 10:00",
            "Frieren Season 2, episode 3 of 4, watched, on hold",
        ],
    )
    assert viewer.titles[-1] == "Frieren Season 2, episode 2.5"


@pytest.mark.parametrize("logged_in", [False, True])
def test_unfinished_list_works_without_mal(viewer, menu, mal, capsys, logged_in):
    viewer.stops = [600]
    main(["search", "frieren", "-e", "2"])
    mal.logged_in = logged_in
    mal.error = MalError("Could not reach MyAnimeList.")
    menu.answers = [None]

    assert main(["list", "unfinished"]) == 0
    assert menu.shown[-1][1] == ["Frieren, episode 2 of 4, stopped at 10:00"]
    assert ("Could not reach MyAnimeList" in capsys.readouterr().err) is logged_in


def test_other_lists_come_from_mal(menu, mal, capsys):
    mal.logged_in = True
    mal.listed = {
        52991: on_mal(FRIEREN, Airing.FINISHED, listed=watched("plan_to_watch", 0)),
        59978: on_mal(FRIEREN_2, listed=watched("dropped", 1)),
    }
    menu.answers = [None]

    assert main(["list", "planned"]) == 0
    assert menu.shown == [("Planned", ["Frieren (TV, 2023, 4 ep., score 8.40)"], 0)]
    assert main(["list", "completed"]) == 0
    assert "This list is empty" in capsys.readouterr().out


@pytest.mark.parametrize("command", [["list", "planned"], ["new"], ["sync"]])
def test_commands_that_need_an_account_say_so(command, capsys):
    assert main(command) == 1
    assert "anime login" in capsys.readouterr().err


def test_new_episodes(site, viewer, menu, mal):
    site.titles = [FRIEREN, FRIEREN_2]
    mal.logged_in = True
    mal.listed = {
        52991: on_mal(FRIEREN, listed=watched("watching", 2)),
        59978: on_mal(FRIEREN_2, listed=watched("watching", 3)),
    }
    menu.answers = ["Frieren"]
    viewer.stops = [600]

    assert main(["new"]) == 0
    assert menu.shown == [("New episodes", ["Frieren, episodes 2.5 to 3"], 0)]
    assert viewer.titles == ["Frieren, episode 2.5"]


def test_new_says_when_there_is_nothing(site, mal, capsys):
    mal.logged_in = True
    assert main(["new"]) == 0
    assert "None of the shows you are watching" in capsys.readouterr().out

    mal.listed = {52991: on_mal(FRIEREN, listed=watched("watching", 3))}
    assert main(["new"]) == 0
    assert "No new episodes" in capsys.readouterr().out

    site.error = ProviderUnavailable("The site does not respond.")
    assert main(["new"]) == 1
    assert capsys.readouterr().err == "The site does not respond.\n"


def test_logout(mal):
    mal.logged_in = True

    assert main(["logout"]) == 0
    assert not mal.logged_in


def test_without_a_command_help_is_shown(capsys):
    assert main([]) == 0
    assert "continue" in capsys.readouterr().out
