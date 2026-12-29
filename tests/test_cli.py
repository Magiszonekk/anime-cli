"""Runs whole commands with a fake site, player and menu."""

import json
import os
import signal
import socket
import subprocess
import sys
import time
from dataclasses import replace
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest
from fakes import (
    FRIEREN,
    FRIEREN_2,
    LENGTH,
    FakeMal,
    FakeMenu,
    FakePlayer,
    FakeSite,
    on_mal,
    watched,
)

from anime_cli import __version__, cli, login, player, providers, session
from anime_cli.cli import main
from anime_cli.credentials import client_id_path, write_private
from anime_cli.history import History
from anime_cli.mal import (
    TIMEOUT,
    Airing,
    InvalidClientId,
    LoginRequired,
    MalError,
)
from anime_cli.player import Ending, PlayerError
from anime_cli.providers import ProviderUnavailable


@pytest.fixture(autouse=True)
def today(monkeypatch):
    class Today(date):
        @classmethod
        def today(cls):
            return cls(2026, 12, 26)

    monkeypatch.setattr(cli, "date", Today)


@pytest.fixture(autouse=True)
def site(monkeypatch):
    site = FakeSite()
    monkeypatch.setattr(cli, "default_provider", lambda: site)
    return site


@pytest.fixture
def no_source(monkeypatch, site):
    """The program as it is without an add-on."""
    monkeypatch.setattr(cli, "default_provider", providers.default_provider)
    monkeypatch.setattr(providers, "entry_points", lambda group: [])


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
    def interrupted(streams, title, start, on_progress, on_stream, **kwargs):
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

    def play(streams, title, start, on_progress, on_stream, **kwargs):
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
    assert capsys.readouterr().err == (
        'anime: Could not find "Frieren" on fake. To look for it yourself: anime search <title>\n'
    )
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


def test_a_silent_mal_hardly_holds_up_an_episode_and_is_named_once(
    monkeypatch, viewer, menu, capsys
):
    viewer.stops = [LENGTH, 600]
    menu.answers = ["Quit"]
    main(["search", "frieren", "-e", "1"])  # not logged in yet, so it waits to be sent
    token = {"access": "a", "refresh": "r", "renew_at": time.time() + 3600}
    write_private(login.token_path(), json.dumps(token))
    write_private(client_id_path(), "abc123")
    monkeypatch.setattr(cli, "open_account", login.open_account)
    monkeypatch.setattr(cli, "is_logged_in", login.is_logged_in)
    monkeypatch.setattr(cli, "QUICK_TIMEOUT", 0.2)
    capsys.readouterr()

    with socket.create_server(("127.0.0.1", 0)) as silent:  # takes connections, says nothing
        url = f"http://127.0.0.1:{silent.getsockname()[1]}/v2/"
        monkeypatch.setattr("anime_cli.mal.API", url)
        began = time.monotonic()
        assert main(["continue"]) == 0

    assert time.monotonic() - began < TIMEOUT
    assert viewer.titles[-1] == "Frieren, episode 2"
    printed = capsys.readouterr()
    assert (printed.out + printed.err).count("Could not reach MyAnimeList: timed out.") == 1
    assert printed.err == "Only showing what was watched here.\n"


@pytest.mark.parametrize(
    ("command", "about_the_list"),
    [
        (["search", "frieren", "-e", "2"], False),
        (["continue"], False),
        (["season"], False),
        (["list"], False),
        (["list", "planned"], True),
        (["new"], True),
        (["sync"], True),
        (["login"], True),
    ],
)
def test_mal_gets_less_time_when_somebody_is_waiting_to_watch(
    monkeypatch, viewer, menu, mal, command, about_the_list
):
    asked = []

    def open_account(client_id=None, timeout=TIMEOUT):
        asked.append(timeout)
        return mal

    monkeypatch.setattr(cli, "open_account", open_account)
    mal.logged_in = True
    mal.titles = [on_mal(FRIEREN)]
    menu.answers = [None]
    viewer.stops = [600]

    assert main(command) == 0
    assert asked == [TIMEOUT if about_the_list else cli.QUICK_TIMEOUT]
    assert cli.QUICK_TIMEOUT <= 5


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


def test_continue_offers_what_anime_list_does_and_plays_what_it_names(site, viewer, menu, mal):
    viewer.stops = [600, 700]
    main(["search", "frieren", "-e", "1"])
    site.titles = [FRIEREN, FRIEREN_2]
    mal.logged_in = True
    mal.listed = {
        52991: on_mal(FRIEREN, listed=watched("watching", 2, time.time() + 60)),
        59978: on_mal(FRIEREN_2, listed=watched("watching", 1)),
    }
    menu.answers = [None, "Frieren,"]
    main(["list"])

    assert main(["continue"]) == 0
    assert menu.shown[-1][:2] == ("Continue", menu.shown[-2][1])
    assert menu.shown[-1][1] == [
        "Frieren, episode 2 of 4, watched",
        "Frieren Season 2, episode 1 of 4, watched",
    ]
    assert viewer.titles[-1] == "Frieren, episode 2.5"


def test_continue_goes_on_with_a_title_that_was_only_watched_elsewhere(viewer, menu, mal):
    mal.logged_in = True
    mal.listed = {52991: on_mal(FRIEREN, listed=watched("watching", 2))}
    viewer.stops = [600]

    assert main(["continue"]) == 0
    assert viewer.titles == ["Frieren, episode 2.5"]
    assert menu.shown == []  # there is nothing to choose between


def test_continue_says_that_a_title_from_the_list_is_not_out(site, mal, capsys):
    mal.logged_in = True
    upcoming = on_mal(
        FRIEREN, Airing.UPCOMING, start_date="2027-01-10", listed=watched("watching", 0)
    )
    mal.listed = {52991: upcoming}

    assert main(["continue"]) == 0
    assert capsys.readouterr().out == "Frieren is not out yet (starts 2027-01-10).\n"
    assert site.searches == []


def test_continue_plays_what_was_watched_here_even_if_mal_says_it_is_not_out(viewer, mal):
    viewer.stops = [600, 700]
    main(["search", "frieren", "-e", "1"])  # MyAnimeList can be behind the video site
    mal.logged_in = True
    mal.listed = {52991: on_mal(FRIEREN, Airing.UPCOMING, listed=watched("watching", 0))}

    assert main(["continue"]) == 0
    assert viewer.starts == [0, 600]


def test_continue_goes_on_without_a_list_that_cannot_be_fetched(viewer, mal, capsys):
    viewer.stops = [600, 700]
    main(["search", "frieren", "-e", "2"])
    mal.logged_in = True
    mal.error = MalError("Could not reach MyAnimeList.")
    capsys.readouterr()

    assert main(["continue"]) == 0
    assert capsys.readouterr().err == (
        "Only showing what was watched here. Could not reach MyAnimeList.\n"
    )
    assert viewer.titles[-1] == "Frieren, episode 2"
    assert viewer.starts[-1] == 600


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


@pytest.mark.parametrize("command", [["new"], ["sync"], ["list", "planned"]])
def test_commands_that_need_an_account_say_how_to_log_in(mal, capsys, command):
    assert main(command) == 1
    assert capsys.readouterr().err == (
        "anime: This needs your MyAnimeList account. Log in: anime login\n"
    )


def test_a_login_that_ran_out_names_the_command(viewer, mal, capsys):
    mal.logged_in = True
    mal.error = LoginRequired()
    viewer.stops = [LENGTH, LENGTH]
    expired = "MyAnimeList wants you to log in again: anime login"

    assert main(["season"]) == 1
    assert capsys.readouterr().err == f"anime: {expired}\n"

    assert main(["search", "frieren", "-e", "3"]) == 0  # asks about the title first
    assert f"{expired}\n" in capsys.readouterr().out

    assert main(["sync"]) == 1  # there is something to send now
    assert capsys.readouterr().out == f"{expired} Your progress is saved and will be sent later.\n"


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


def test_new_says_how_to_look_for_a_title_that_the_site_does_not_have(site, mal, capsys):
    mal.logged_in = True
    mal.listed = {52991: on_mal(FRIEREN, listed=watched("watching", 2))}
    site.titles = []

    assert main(["new"]) == 1
    assert capsys.readouterr().err == (
        'Could not find "Frieren" on fake. To look for it yourself: anime search <title>\n'
    )


NO_SOURCE = (
    "anime: No video source is installed, "
    "see https://github.com/Magiszonekk/anime-cli#video-sources\n"
)


def test_search_without_a_video_source_says_so_in_one_line(no_source, capsys):
    assert main(["search", "frieren"]) == 1
    assert capsys.readouterr() == ("", NO_SOURCE)


@pytest.mark.parametrize(
    ("command", "prompt"),
    [(["season"], "Fall 2026"), (["list"], "Unfinished"), (["continue"], "Continue")],
)
def test_lists_are_shown_without_a_video_source(no_source, menu, mal, capsys, command, prompt):
    mal.logged_in = True
    mal.titles = [on_mal(FRIEREN), on_mal(FRIEREN_2)]
    mal.listed = {
        title.anime.mal_id: replace(title, listed=watched("watching", 1)) for title in mal.titles
    }
    menu.answers = [None, "Season 2"]

    assert main(command) == 0  # only looked at
    assert [shown[0] for shown in menu.shown] == [prompt]
    assert capsys.readouterr().err == ""

    assert main(command) == 1
    assert capsys.readouterr().err == NO_SOURCE


@pytest.mark.parametrize("logged_in", [False, True])
def test_new_without_a_video_source_says_so_before_anything_else(no_source, mal, capsys, logged_in):
    mal.logged_in = logged_in
    mal.error = MalError("Could not reach MyAnimeList.")  # it is not even asked

    assert main(["new"]) == 1
    assert capsys.readouterr() == ("", NO_SOURCE)


def test_the_history_and_the_account_need_no_video_source(no_source, mal, capsys):
    with History() as history:
        history.record(FRIEREN, 2, LENGTH, LENGTH)

    for command in ("history", "login", "sync", "logout"):
        assert main([command]) == 0
    assert mal.listed[52991].listed.watched == 2
    assert capsys.readouterr().err == ""


def test_logout(mal):
    mal.logged_in = True

    assert main(["logout"]) == 0
    assert not mal.logged_in


def test_logout_says_in_one_line_why_it_cannot(monkeypatch, capsys):
    monkeypatch.setattr(cli, "log_out", login.log_out)
    lock = login.token_path().with_name("mal-token.lock")
    lock.mkdir(parents=True)  # cannot be opened as a file, not even by root

    assert main(["logout"]) == 1
    printed = capsys.readouterr()
    assert printed.out == ""
    assert printed.err.startswith("anime: Could not log out: ")
    assert printed.err.endswith(f"'{lock}'.\n")
    assert printed.err.count("\n") == 1


# A command that gets a signal during an episode, and again while it saves the position.
SIGNALLED = """
import signal, sys

sys.path.insert(0, sys.argv[1])
from fakes import FakeSite

from anime_cli import cli, player
from anime_cli.history import History

number = int(sys.argv[2])
record = History.record


def record_while_it_comes_again(*args, **kwargs):
    signal.raise_signal(number)
    record(*args, **kwargs)


def play(streams, title, on_progress, **rest):
    on_progress(400.0, 1440.0)
    History.record = record_while_it_comes_again
    signal.raise_signal(number)


player.play = play
cli.default_provider = FakeSite
sys.exit(cli.main(["search", "frieren", "-e", "1"]))
"""


@pytest.mark.parametrize("number", [signal.SIGHUP, signal.SIGTERM], ids=["SIGHUP", "SIGTERM"])
def test_a_closed_terminal_ends_a_command_with_the_position_saved(number):
    package = str(Path(cli.__file__).parents[1])
    path = os.pathsep.join(filter(None, [package, os.environ.get("PYTHONPATH")]))

    ended = subprocess.run(
        [sys.executable, "-c", SIGNALLED, str(Path(__file__).parent), str(int(number))],
        env={**os.environ, "PYTHONPATH": path},
        capture_output=True,
        text=True,
        timeout=30,
    )

    assert ended.returncode == 128 + number, ended.stderr
    with History() as history:
        assert history.progress(FRIEREN)[1].position == 400


def test_the_signal_handlers_are_as_before_after_a_command(viewer):
    before = [signal.getsignal(number) for number in (signal.SIGHUP, signal.SIGTERM)]
    viewer.stops = [600]
    main(["search", "frieren", "-e", "1"])

    assert [signal.getsignal(number) for number in (signal.SIGHUP, signal.SIGTERM)] == before


@pytest.fixture
def interface(monkeypatch):
    """Stands in for the full-screen interface."""
    interface = SimpleNamespace(opened=[], status=0)

    def run(history):
        interface.opened.append(history)
        return interface.status

    monkeypatch.setattr("anime_cli.tui.app.run", run)
    return interface


def in_terminal(monkeypatch, stdin=True, stdout=True):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: stdin)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: stdout)


@pytest.mark.parametrize("status", [0, 1])
def test_without_a_command_the_interface_opens(monkeypatch, interface, capsys, status):
    in_terminal(monkeypatch)
    interface.status = status

    assert main([]) == status
    assert [type(history) for history in interface.opened] == [History]
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize(("stdin", "stdout"), [(True, False), (False, True), (False, False)])
def test_without_a_command_and_a_terminal_help_is_shown(
    monkeypatch, interface, capsys, stdin, stdout
):
    in_terminal(monkeypatch, stdin, stdout)

    assert main([]) == 0
    assert "continue" in capsys.readouterr().out
    assert interface.opened == []


def test_the_version_names_the_program_alone_without_a_video_source(no_source, capsys):
    assert main(["--version"]) == 0
    assert capsys.readouterr().out == f"anime-cli {__version__}\n"


def test_the_version_names_the_video_source_also_when_that_does_not_load(
    monkeypatch, tmp_path, capsys
):
    info = tmp_path / "anime_cli_another-1.2.dist-info"  # what pip leaves behind
    info.mkdir()
    (info / "METADATA").write_text("Metadata-Version: 2.1\nName: anime-cli-another\nVersion: 1.2\n")
    (info / "entry_points.txt").write_text("[anime_cli.providers]\nanother = not_there:Source\n")
    monkeypatch.syspath_prepend(tmp_path)

    assert main(["--version"]) == 0
    assert capsys.readouterr().out == f"anime-cli {__version__}\nanime-cli-another 1.2\n"


def test_help_begins_with_anime_alone_opening_the_interface(monkeypatch, capsys):
    in_terminal(monkeypatch, stdin=False, stdout=False)  # also under pytest -s
    main([])

    usage, _, rest = capsys.readouterr().out.partition("\n\n")
    first = usage.splitlines()[0]
    assert first.split(maxsplit=2) == ["usage:", "anime", "open the full-screen interface"]
    assert "  1 to 5, tab  change the tab\n" in rest


def test_help_of_a_command_is_only_about_that_command(capsys):
    with pytest.raises(SystemExit) as ended:
        main(["search", "--help"])

    assert ended.value.code == 0
    assert capsys.readouterr().out.startswith("usage: anime search [-h]")
