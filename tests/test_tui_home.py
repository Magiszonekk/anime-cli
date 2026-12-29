"""The main screen, in the real app over stand-ins for the network and mpv."""

import re
import threading
import time
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import date
from itertools import pairwise

import pytest
from fakes import FRIEREN, FRIEREN_2, LENGTH, Today, on_mal, watched
from textual import events
from textual.geometry import Region
from textual.screen import Screen
from textual.widgets import Input, Static
from textual.widgets._footer import FooterKey
from textual.widgets._toast import Toast
from tui_fakes import screen_text, until, wait_for

from anime_cli.mal import Airing, InvalidClientId, LoginRequired, MalError
from anime_cli.models import Anime, Audio
from anime_cli.providers import NoSource, ProviderUnavailable
from anime_cli.tui import app as tui
from anime_cli.tui import home, home_panes
from anime_cli.tui.about import About
from anime_cli.tui.browser import Browser, Tone
from anime_cli.tui.home_bars import Choices, TabBar

pytestmark = pytest.mark.anyio

NARROW = (80, 24)
WIDE = (140, 40)
FALL, WINTER, SPRING, SUMMER = (2026, "fall"), (2027, "winter"), (2027, "spring"), (2027, "summer")

ONE_PIECE = Anime("fake", "one-piece", "One Piece", mal_id=21, kind="TV", year=1999)
APOTHECARY = Anime(
    "fake", "kusuriya", "The Apothecary Diaries", mal_id=54492, kind="TV", year=2026,
    episode_count=12,
)  # fmt: skip
OSHI = Anime("fake", "oshi", "[Oshi no Ko]", mal_id=52034, kind="TV", year=2026, episode_count=11)
MUSHOKU = Anime("fake", "mushoku", "Mushoku Tensei", mal_id=39535, kind="TV", year=2027)


class Calendar(date):
    """A day that can be moved on while the program runs."""

    day = (2026, 12, 31)

    @classmethod
    def today(cls):
        return cls(*cls.day)


class Described(About):
    """Remembers what it was told."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.shown = None
        self.scrolled = []

    def show(self, title):
        self.shown = title
        super().show(title)

    def scroll_text(self, direction):
        self.scrolled.append(direction)


class Opened(Screen):
    """Stands in for the screen of a title."""

    def __init__(self, anime, audio):
        super().__init__()
        self.anime, self.audio = anime, audio


@pytest.fixture(autouse=True)
def stand_ins(monkeypatch):
    monkeypatch.setattr(home, "date", Today)
    monkeypatch.setattr(home, "About", Described)
    monkeypatch.setattr(tui, "TitleScreen", Opened)


@asynccontextmanager
async def running(world, size=NARROW):
    """The app once it has loaded the list, if there is one to load."""
    app = world.start()
    async with app.run_test(size=size, notifications=True) as pilot:
        await until(pilot, lambda: app._list_job is None and not app.screen.list_loading)
        yield pilot, app


def on_list(world, *titles):
    """Log the user in, with these titles on their list."""
    world.mal.logged_in = True
    world.mal.listed = {title.anime.mal_id: title for title in titles}


def viewed(world, anime, episode, position=LENGTH, audio=Audio.SUB):
    """Put a viewing into the history that MyAnimeList does not have to be told about."""
    world.history.record(anime, episode, position, LENGTH, audio)
    world.history.mark_sent(anime, episode)


def airing(world):
    """A list with two shows that have new episodes, and two that have none."""
    on_list(
        world,
        on_mal(FRIEREN, listed=watched("watching", 2, 4.0)),
        on_mal(APOTHECARY, listed=watched("watching", 1, 3.0)),
        on_mal(OSHI, listed=watched("on_hold", 1, 2.0)),
        on_mal(MUSHOKU, listed=watched("watching", 3, 1.0)),
    )
    world.site.titles = [FRIEREN, APOTHECARY, OSHI, MUSHOKU]  # with episodes 1, 2, 2.5 and 3


def seasons(world):
    world.mal.seasons = {
        FALL: [
            on_mal(APOTHECARY, score=8.91),
            on_mal(ONE_PIECE, start_season=(1999, "fall"), score=8.72),
            on_mal(OSHI, Airing.UPCOMING, start_date="2027-01-10", score=None),
        ],
        WINTER: [on_mal(MUSHOKU, start_season=WINTER)],
        SPRING: [],
        SUMMER: [on_mal(FRIEREN, start_season=SUMMER)],
    }


def shown_list(app):
    return next(browser for browser in app.screen.query(Browser) if browser.display)


def lines(app):
    """The lines of the list that is shown, without the cursor and the sign for loading.

    Read from the list itself, a notification can cover it on the screen.
    """
    listed = shown_list(app).query_one("_Rows")
    strips = listed.render_lines(Region(0, 0, *listed.size))
    texts = (strip.crop(0, listed.size.width - 1).text.strip(" ▌") for strip in strips)
    return [text for text in texts if text]


def rows(app):
    """The rows of the list, each as its title and its cells."""
    return [re.split(r" {2,}", line) for line in lines(app)]


def titles(app):
    return [row[0] for row in rows(app)]


def sentence(app):
    return " ".join(lines(app))


def cursor(app):
    return shown_list(app).highlighted.title


def tab(app):
    """The name above the heavy line, without the number before it."""
    names, line = screen_text(app).splitlines()[:2]
    _, name = names[line.index("━") : line.rindex("━") + 1].split()
    return name


def colour(widget, text):
    """The colour of a text in the first line of a widget."""
    return next(part.style.color for part in widget.render_line(0) if text in part.text)


def focus(app):
    if isinstance(app.focused, Input):
        return "field" if app.focused.id == "search" else "filter"
    return "list" if app.focused and isinstance(app.focused.parent, Browser) else app.focused


def described(app):
    """The text of the description, whatever its line breaks on the screen."""
    return str(app.screen.query_one(About).query_one(Static).render())


def footer(app):
    """The keys that the footer shows, from the left."""
    shown = (key for key in app.screen.query(FooterKey) if key.region.area)
    return sorted(shown, key=lambda key: key.region.x)


def toasts(app):
    return [str(toast.render()) for toast in app.screen.query(Toast)]


async def shows(pilot, text):
    """Wait until the list says this, also in a sentence that is wrapped."""
    await until(pilot, lambda: text in sentence(pilot.app), repr(text))


async def search(pilot, query):
    await pilot.press("5")
    if focus(pilot.app) != "field":
        await pilot.press("escape")
    pilot.app.screen.query_one("#search", Input).value = ""
    await pilot.press(*query, "enter")


# Tabs


def test_it_starts_the_way_the_program_runs_it(world):
    """Unlike run_test(), app.run() runs new tasks at once, so widgets can mount too early."""
    app = world.start()
    seen = []

    async def look(pilot):
        await pilot.press("5")
        seen.append(screen_text(app))
        app.exit()

    app.run(headless=True, size=NARROW, auto_pilot=look)

    assert app._exception is None  # exit() in look() would hide it in the return code
    assert "Search for a title" in seen[0]


async def test_it_starts_on_unfinished_with_the_account_beside_the_tabs(world):
    on_list(world)
    async with running(world) as (_, app):
        names = " ".join(screen_text(app).splitlines()[0].split())
        assert names == "1 Unfinished 2 New 3 Season 4 Lists 5 Search tester"
        assert (tab(app), focus(app)) == ("Unfinished", "list")


async def test_number_keys_tab_and_shift_tab_change_the_tab(world):
    async with running(world) as (pilot, app):
        for key, name in [("3", "Season"), ("2", "New"), ("4", "Lists"), ("1", "Unfinished")]:
            await pilot.press(key)
            assert (tab(app), focus(app)) == (name, "list")
        await pilot.press("shift+tab")  # around the end
        assert tab(app) == "Search"
        await pilot.press("tab")
        assert tab(app) == "Unfinished"
        await pilot.press("tab")
        assert tab(app) == "New"
        await pilot.press("slash")
        assert focus(app) == "filter"
        await pilot.press("tab")  # also from a filter
        assert (tab(app), focus(app)) == ("Season", "list")


@pytest.mark.parametrize("line", [0, 1])
async def test_a_click_on_a_name_or_on_the_line_under_it_changes_the_tab(world, line):
    async with running(world) as (pilot, app):
        for name in ["Season", "Search", "New", "Lists", "Unfinished"]:
            column = screen_text(app).splitlines()[0].index(name)
            await pilot.click(TabBar, offset=(column + 1, line))
            assert tab(app) == name


async def test_the_number_before_a_name_is_the_key_to_that_tab(world):
    async with running(world) as (pilot, app):
        shown = screen_text(app).splitlines()[0].split()
        for key, name in zip(shown[::2], shown[1::2], strict=True):
            await pilot.press(key)
            assert tab(app) == name


async def test_a_click_on_an_arrow_shows_the_neighbour(world):
    async with running(world) as (pilot, app):
        await pilot.press("4")
        line = screen_text(app).splitlines()[2]
        await pilot.click(Choices, offset=(line.index("→"), 0))
        assert "[ Completed ]" in screen_text(app)
        await pilot.click(Choices, offset=(line.index("←"), 0))
        assert "[ Planned ]" in screen_text(app)


async def test_the_bars_mark_their_keys_only_while_these_work(world):
    async with running(world) as (pilot, app):
        await pilot.press("4")
        tabs, choices = app.screen.query_one(TabBar), app.screen.query_one(Choices)
        assert colour(tabs, "2") != colour(tabs, "New")
        assert colour(choices, "→") != colour(choices, "Dropped")
        await pilot.press("slash")  # the filter takes what is typed now
        assert colour(tabs, "2") == colour(tabs, "New")
        assert colour(choices, "→") == colour(choices, "Dropped")
        await pilot.press("escape")
        assert colour(tabs, "2") != colour(tabs, "New")
        await pilot.press("5")  # and here the search field does
        assert colour(tabs, "2") == colour(tabs, "New")


async def test_a_name_of_the_account_that_does_not_fit_is_left_out(world):
    on_list(world)
    world.mal.user_name = lambda: "x" * 40
    async with running(world) as (pilot, app):
        assert screen_text(app).splitlines()[0].split()[-1] == "Search"
        await pilot.resize_terminal(*WIDE)
        await wait_for(pilot, "x" * 40)


async def test_every_tab_keeps_its_cursor_and_filter_also_after_the_screen_of_a_title(world):
    frieren = replace(FRIEREN, alt_titles=("Sousou no Frieren",))
    on_list(
        world,
        on_mal(frieren, listed=watched("watching", 1, 3.0)),
        on_mal(ONE_PIECE, listed=watched("watching", 1100, 2.0)),
        on_mal(APOTHECARY, listed=watched("watching", 3, 1.0)),
    )
    async with running(world) as (pilot, app):
        await pilot.press("down")
        await pilot.press("4", "1")
        assert cursor(app) == "One Piece"
        await pilot.press("enter")
        assert isinstance(app.screen, Opened)
        app.pop_screen()
        await pilot.pause()
        assert (tab(app), cursor(app), focus(app)) == ("Unfinished", "One Piece", "list")

        await pilot.press("slash", *"sousou", "enter")  # an alternative title
        await pilot.press("4", "1")
        assert (titles(app), focus(app)) == (["Frieren"], "list")


async def test_every_tab_stays_scrolled_where_it_was_left(world):
    on_list(
        world,
        *(
            on_mal(
                replace(FRIEREN, title=f"Title {number}", mal_id=1000 + number),
                listed=watched(state, 1, 100.0 - number),
            )
            for number, state in enumerate(["watching", "plan_to_watch"] * 40)
        ),
    )
    async with running(world) as (pilot, app):
        for key in "14":
            await pilot.press(key, "end", *["up"] * 8)
        shown = {}
        for key in "14":
            await pilot.press(key)
            await pilot.pause()
            shown[key] = lines(app), cursor(app)

        for key in [*"231", *"45", "escape", *"14"]:
            await pilot.press(key)
            await pilot.pause()
            if key in shown:
                assert (lines(app), cursor(app)) == shown[key]


async def test_search_has_the_focus_in_its_field_until_there_are_results(world):
    async with running(world) as (pilot, app):
        await pilot.press("5")
        assert focus(app) == "field"
        assert sentence(app) == "Type a title and press enter."
        await pilot.press("1", "p", "q")  # only text there
        assert app.screen.query_one("#search", Input).value == "1pq"
        await pilot.press("down")  # there is nothing to go to
        assert focus(app) == "field"
        await pilot.press("tab")  # the next tab, not the next widget
        assert (tab(app), focus(app)) == ("Unfinished", "list")
        await pilot.press("shift+tab")
        assert (tab(app), focus(app)) == ("Search", "field")
        await pilot.press("shift+tab")
        assert tab(app) == "Lists"

        await search(pilot, "frieren")
        await shows(pilot, "4 ep.")
        await pilot.press("1", "5")
        assert focus(app) == "list"
        await pilot.press("escape", "down")
        assert focus(app) == "list"


# Rows


async def test_unfinished_says_how_far_every_title_is(world):
    viewed(world, FRIEREN, 1, 754)
    viewed(world, ONE_PIECE, 1178)
    on_list(
        world,
        on_mal(APOTHECARY, listed=watched("on_hold", 2, 2.0)),
        on_mal(OSHI, listed=watched("watching", 0, 1.0)),
    )
    async with running(world) as (_, app):
        assert rows(app) == [
            ["One Piece", "1178", "watched"],
            ["Frieren", "1 of 4", "12:34"],
            ["The Apothecary Diaries", "on hold", "2 of 12", "watched"],
            ["[Oshi no Ko]", "not started"],
        ]


async def test_a_film_in_unfinished_has_no_episode_number(world):
    stopped = replace(FRIEREN, provider_id="reze", title="Reze Arc", mal_id=57555, episode_count=1)
    held = replace(FRIEREN, provider_id="back", title="Look Back", mal_id=58939, episode_count=1)
    viewed(world, stopped, 1, 754)
    on_list(world, on_mal(held, listed=watched("on_hold", 1, 2.0)))
    async with running(world) as (_, app):
        assert rows(app) == [["Reze Arc", "12:34"], ["Look Back", "on hold", "watched"]]


async def test_new_lists_the_episodes_past_the_users_count(world):
    airing(world)
    async with running(world) as (pilot, app):
        await pilot.press("2")
        await shows(pilot, "episodes")
        assert rows(app) == [
            ["Frieren", "episodes 2.5 to 3"],
            ["The Apothecary Diaries", "episodes 2 to 3"],
        ]


async def test_a_season_says_what_each_show_is_and_the_year_of_older_ones(world):
    seasons(world)
    async with running(world) as (pilot, app):
        await pilot.press("3")
        await shows(pilot, "8.91")
        assert "Summer 2026   [ Fall 2026 ]   Winter 2027" in screen_text(app)
        assert rows(app) == [
            ["The Apothecary Diaries", "TV", "12 ep.", "airing", "8.91"],
            ["One Piece", "TV", "1999", "8.72"],
            ["[Oshi no Ko]", "TV", "11 ep.", "Jan 10"],
        ]


@pytest.mark.parametrize(
    ("start", "shown"),
    [("2027-01-05", "Jan 5"), ("2027-07", "Jul"), ("2027", "no date"), (None, "no date")],
)
async def test_a_season_shows_as_much_of_a_premiere_as_is_known(world, start, shown):
    world.mal.titles = [on_mal(MUSHOKU, Airing.UPCOMING, start_date=start, score=None)]
    async with running(world) as (pilot, app):
        await pilot.press("3")
        await shows(pilot, "Mushoku Tensei")
        assert rows(app) == [["Mushoku Tensei", "TV", shown]]


async def test_a_season_in_80_columns_leaves_the_titles_half_of_the_line(world):
    long = "The Exiled Heavy Knight Knows How to Game the System"
    world.mal.titles = [
        on_mal(replace(APOTHECARY, title=long, kind="TV SPECIAL")),
        on_mal(ONE_PIECE, Airing.FINISHED, start_season=(1999, "fall")),
        on_mal(OSHI, Airing.UPCOMING, start_date="2027-01-10", score=None),
    ]
    async with running(world) as (pilot, app):
        await pilot.press("3")
        await shows(pilot, "8.40")

        title, *cells = rows(app)[0]
        assert cells == ["TV SPECIAL", "12 ep.", "airing", "8.40"]
        assert len(title) >= 36


async def test_left_and_right_go_through_planned_completed_and_dropped(world):
    on_list(
        world,
        on_mal(OSHI, listed=watched("plan_to_watch", 0)),
        on_mal(FRIEREN, Airing.FINISHED, listed=watched("completed", 4)),
        on_mal(APOTHECARY, listed=watched("dropped", 2)),
    )
    async with running(world) as (pilot, app):
        await pilot.press("4")
        assert rows(app) == [["[Oshi no Ko]", "TV", "11 ep.", "airing", "8.40"]]
        await pilot.press("right")
        assert "[ Completed ]" in screen_text(app)
        assert rows(app) == [["Frieren", "TV", "4 ep.", "8.40"]]
        await pilot.press("right")
        assert titles(app) == ["The Apothecary Diaries"]
        await pilot.press("right")  # around the end
        assert titles(app) == ["[Oshi no Ko]"]
        await pilot.press("left")
        assert titles(app) == ["The Apothecary Diaries"]
        await pilot.click(Choices, offset=(3, 0))  # on "Planned"
        assert titles(app) == ["[Oshi no Ko]"]


async def test_search_shows_what_the_site_knows(world):
    world.site.titles = [FRIEREN, FRIEREN_2]
    async with running(world) as (pilot, app):
        await search(pilot, "frieren")
        await shows(pilot, "Season 2")
        assert rows(app) == [
            ["Frieren", "TV", "2023", "4 ep."],
            ["Frieren Season 2", "TV", "2023", "4 ep."],
        ]
        assert focus(app) == "list"


async def test_the_title_that_is_playing_says_so_until_it_ends(world):
    viewed(world, FRIEREN, 1, 754)
    viewed(world, ONE_PIECE, 1178)
    async with running(world) as (pilot, app):
        await pilot.press("down", "p")
        video = await world.viewer.video()
        await shows(pilot, "playing")
        assert rows(app) == [["One Piece", "1178", "watched"], ["Frieren", "1 of 4", "playing"]]
        assert shown_list(app).highlighted.tone is Tone.ACCENT
        await search(pilot, "frieren")
        await shows(pilot, "playing")

        video.close()
        await shows(pilot, "4 ep.")
        await pilot.press("1")
        assert rows(app)[1] == ["Frieren", "1 of 4", "12:34"]


async def test_the_lists_are_left_alone_while_only_the_position_changes(world, monkeypatch):
    viewed(world, FRIEREN, 1, 754)
    async with running(world) as (pilot, _):
        await pilot.press("p")
        video = await world.viewer.video()
        await shows(pilot, "playing")
        loads = []
        show_rows = Browser.show_rows
        monkeypatch.setattr(Browser, "show_rows", lambda *args: loads.append(1) or show_rows(*args))
        video.move(800)
        await wait_for(pilot, "13:20")
        video.pause()
        await wait_for(pilot, "paused")

        assert loads == []


# Data


async def test_local_titles_are_there_while_the_list_loads_and_the_cursor_stays(world):
    viewed(world, FRIEREN, 1, 754)
    viewed(world, ONE_PIECE, 1178)
    on_list(world, on_mal(APOTHECARY, listed=watched("watching", 3, time.time() + 60)))
    world.mal.responds.clear()
    app = world.start()
    async with app.run_test(size=NARROW) as pilot:
        await shows(pilot, "Frieren")
        assert titles(app) == ["One Piece", "Frieren"]
        assert "↻" in screen_text(app)
        await pilot.press("down")

        world.mal.responds.set()
        await shows(pilot, "Apothecary")
        assert titles(app) == ["The Apothecary Diaries", "One Piece", "Frieren"]
        assert cursor(app) == "Frieren"
        await until(pilot, lambda: "↻" not in screen_text(app))


async def test_after_a_login_the_list_is_shown_as_on_its_way(world):
    on_list(world, on_mal(OSHI, listed=watched("plan_to_watch", 0)))
    world.mal.logged_in = False
    async with running(world) as (pilot, app):
        await pilot.press("4", "a")
        world.mal.logged_in = True
        world.mal.responds.clear()
        app.account_changed()
        await pilot.press("escape")  # out of the account window
        await shows(pilot, "Loading…")

        world.mal.responds.set()
        await shows(pilot, "Oshi no Ko")
        await wait_for(pilot, "tester")


async def test_new_is_looked_for_when_it_is_first_opened_and_with_r(world):
    airing(world)
    async with running(world) as (pilot, app):
        calls = []
        look = app.backend.new_episodes
        app.backend.new_episodes = lambda: calls.append(1) or look()
        assert calls == []
        await pilot.press("2")
        await shows(pilot, "episodes")
        await pilot.press("1", "2")
        assert len(calls) == 1
        await pilot.press("r")
        await until(pilot, lambda: len(calls) == 2)


async def test_watched_episodes_leave_new_by_themselves(world):
    airing(world)
    async with running(world) as (pilot, app):
        await pilot.press("2")
        await shows(pilot, "episodes")
        await pilot.press("down", "p")
        video = await world.viewer.video()
        assert video.title == "The Apothecary Diaries, episode 2"
        video.finish()
        await until(pilot, lambda: ["The Apothecary Diaries", "episodes 2.5 to 3"] in rows(app))

        viewed(world, FRIEREN, 3)
        app.titles_changed.publish(None)
        await until(pilot, lambda: titles(app) == ["The Apothecary Diaries"])


async def test_shows_that_cannot_be_checked_are_reported_and_the_rest_is_shown(world):
    airing(world)
    world.site.titles.remove(APOTHECARY)
    async with running(world) as (pilot, app):
        await pilot.press("2")
        await shows(pilot, "Frieren")
        await until(pilot, lambda: toasts(app))

        [toast] = toasts(app)
        assert toast.startswith(
            'Not all shows could be checked\nCould not find "The Apothecary Diaries"'
        )
        assert titles(app) == ["Frieren"]


async def test_a_show_that_cannot_be_checked_again_keeps_its_row(world):
    airing(world)
    async with running(world) as (pilot, app):
        await pilot.press("2")
        await shows(pilot, "episodes")
        world.site.titles.remove(APOTHECARY)
        world.site.numbers.append(4)
        await pilot.press("r")
        await until(pilot, lambda: ["Frieren", "episodes 2.5 to 4"] in rows(app))

        assert ["The Apothecary Diaries", "episodes 2 to 3"] in rows(app)


@pytest.mark.parametrize("state", ["dropped", "on_hold", "completed", None])
async def test_new_offers_only_what_is_still_being_watched(world, state):
    airing(world)
    async with running(world) as (pilot, app):
        await pilot.press("2")
        await shows(pilot, "Apothecary")
        world.site.titles.remove(FRIEREN)  # so it cannot be checked, then or ever again
        if state is None:  # taken off the list
            del world.mal.listed[APOTHECARY.mal_id]
        else:
            world.mal.listed[APOTHECARY.mal_id] = on_mal(APOTHECARY, listed=watched(state, 1, 9.0))
        await pilot.press("r")
        await until(pilot, lambda: titles(app) == ["Frieren"])


def taking_over_a_change_elsewhere(app, change):
    """Let new_episodes() find another login saved and switch to it by itself, without news."""
    look = app.backend.new_episodes

    def new_episodes():
        change()
        app.backend.reconnect()
        app.backend.new_episodes = look
        return look()

    app.backend.new_episodes = new_episodes


async def test_new_forgets_an_account_that_was_left_in_another_terminal(world):
    airing(world)
    async with running(world) as (pilot, app):
        await pilot.press("2")
        await shows(pilot, "episodes")
        taking_over_a_change_elsewhere(app, lambda: setattr(world.mal, "logged_in", False))
        await pilot.press("r")

        await shows(pilot, "Press a to log in.")
        assert "tester" not in screen_text(app)


async def test_new_keeps_nothing_of_an_account_that_another_login_replaced(world):
    airing(world)
    async with running(world) as (pilot, app):
        await pilot.press("2")
        await shows(pilot, "episodes")
        world.site.titles.remove(FRIEREN)  # it cannot be checked for the new account

        def log_in_as_somebody_else():
            world.mal.user_name = lambda: "somebody"
            world.mal.listed[FRIEREN.mal_id] = on_mal(FRIEREN, listed=watched("watching", 0, 9.0))

        taking_over_a_change_elsewhere(app, log_in_as_somebody_else)
        await pilot.press("r")

        await wait_for(pilot, "somebody")
        await until(pilot, lambda: titles(app) == ["The Apothecary Diaries"])


async def test_new_shows_nothing_of_the_old_account_when_the_new_list_cannot_be_loaded(world):
    airing(world)
    async with running(world) as (pilot, app):
        await pilot.press("2")
        await shows(pilot, "episodes")
        down = MalError("Could not reach MyAnimeList: timed out.")
        taking_over_a_change_elsewhere(app, lambda: setattr(world.mal, "error", down))
        await pilot.press("r")

        await shows(pilot, "Could not reach MyAnimeList: timed out. Press r to try again.")
        assert "tester" not in screen_text(app)


async def test_new_does_not_say_there_is_nothing_while_the_list_is_fetched_anew(world):
    airing(world)
    async with running(world) as (pilot, app):
        await pilot.press("2")
        await shows(pilot, "episodes")
        await pilot.press("1")
        world.mal.responds.clear()
        app.backend.reconnect()  # as a load does that finds another login saved
        app.load_list()
        await pilot.press("2")
        assert sentence(app) == "Your MyAnimeList list has not been loaded. Press r to try again."

        world.mal.responds.set()
        await until(pilot, lambda: titles(app) == ["Frieren", "The Apothecary Diaries"])


def following_changes_elsewhere(app):
    """Let loads take over what another program has saved, as Backend does."""

    def following(load):
        def follow():
            if app.backend.outdated:
                app.backend.reconnect()
            return load()

        return follow

    for name in ("load_list", "new_episodes"):
        setattr(app.backend, name, following(getattr(app.backend, name)))


@pytest.mark.parametrize("key", ["1", "2", "4"])
async def test_r_takes_over_a_login_from_another_terminal_without_complaining(world, key):
    airing(world)
    async with running(world) as (pilot, app):
        following_changes_elsewhere(app)
        await pilot.press("2")
        await shows(pilot, "episodes")
        world.mal.error = LoginRequired()
        await pilot.press("r")
        await until(pilot, lambda: toasts(app))  # the login is over

        world.mal.error = None
        world.client_id = "another"  # `anime login` has saved something new
        app.clear_notifications()
        await pilot.press(key, "r")
        await until(pilot, lambda: app._list_job is None and app.backend.user_name)
        await pilot.press("2")
        await shows(pilot, "episodes")
        assert not [toast for toast in toasts(app) if "log in" in toast]


async def test_r_on_the_season_takes_over_a_client_id_from_another_terminal(world):
    seasons(world)
    world.client_id = None
    async with running(world) as (pilot, app):
        following_changes_elsewhere(app)
        await pilot.press("3")
        await shows(pilot, "need a valid MyAnimeList Client ID")
        world.client_id = "id"  # `anime season` has asked for it in another terminal
        await pilot.press("r")

        await shows(pilot, "8.91")


async def test_an_old_failure_of_new_does_not_outlast_the_account(world):
    airing(world)
    async with running(world) as (pilot, app):
        world.mal.error = MalError("Could not reach MyAnimeList: timed out.")
        await pilot.press("2")
        await shows(pilot, "Press r to try again.")
        world.mal.error = None
        world.mal.logged_in = False
        app.account_changed()
        await shows(pilot, "Press a to log in.")

        world.mal.logged_in = True
        app.account_changed()
        await shows(pilot, "episodes 2.5 to 3")


async def test_the_season_tab_goes_on_with_the_calendar(world, monkeypatch):
    monkeypatch.setattr(home, "date", Calendar)
    seasons(world)
    async with running(world) as (pilot, app):
        await pilot.press("3")
        await shows(pilot, "8.91")
        monkeypatch.setattr(Calendar, "day", (2027, 1, 1))
        await pilot.press("r")  # on the tab that is shown
        await shows(pilot, "Mushoku Tensei")
        assert "Fall 2026   [ Winter 2027 ]   Spring 2027" in screen_text(app)

        monkeypatch.setattr(Calendar, "day", (2027, 4, 1))
        await pilot.press("1", "3")  # on coming back to it
        await shows(pilot, "No shows are listed for Spring 2027.")
        assert "Winter 2027   [ Spring 2027 ]   Summer 2027" in screen_text(app)


async def test_a_season_that_is_loaded_already_becomes_the_current_one(world, monkeypatch):
    monkeypatch.setattr(home, "date", Calendar)
    seasons(world)
    async with running(world) as (pilot, app):
        await pilot.press("3")
        await shows(pilot, "8.91")
        await pilot.press("right")
        await shows(pilot, "Mushoku Tensei")
        await pilot.press("left", "1")
        monkeypatch.setattr(Calendar, "day", (2027, 1, 1))
        await pilot.press("3")

        assert "[ Winter 2027 ]" in screen_text(app)
        assert titles(app) == ["Mushoku Tensei"]
        assert world.mal.asked == [FALL, WINTER]


async def test_a_season_the_user_went_to_stays_when_the_calendar_moves_on(world, monkeypatch):
    monkeypatch.setattr(home, "date", Calendar)
    seasons(world)
    async with running(world) as (pilot, app):
        await pilot.press("3", "left")
        await shows(pilot, "No shows are listed for Summer 2026.")
        monkeypatch.setattr(Calendar, "day", (2027, 1, 1))
        await pilot.press("1", "3", "r")
        await shows(pilot, "No shows are listed for Summer 2026.")
        assert "[ Summer 2026 ]" in screen_text(app)

        await pilot.press("right", "right")  # to what is the current season by now
        await shows(pilot, "Mushoku Tensei")
        monkeypatch.setattr(Calendar, "day", (2027, 4, 1))
        await pilot.press("r")  # which it goes on following
        await shows(pilot, "No shows are listed for Spring 2027.")


async def test_a_season_is_asked_for_only_where_the_user_stops(world, monkeypatch):
    monkeypatch.setattr(home_panes, "SEASON_DELAY", 2.0)  # not even a busy machine is this slow
    seasons(world)
    async with running(world) as (pilot, app):
        await pilot.press("3")
        await shows(pilot, "8.91")
        await pilot.press("right", "right", "right")
        assert "[ Summer 2027 ]" in screen_text(app)
        assert sentence(app) == "Loading…"
        await shows(pilot, "Frieren")
        assert world.mal.asked == [FALL, SUMMER]

        await pilot.press("left", "left", "left")  # back to one that is known
        assert titles(app)[0] == "The Apothecary Diaries"
        assert world.mal.asked == [FALL, SUMMER]


async def test_another_season_or_list_starts_at_the_top_and_keeps_the_filter(world):
    on_list(
        world,
        on_mal(FRIEREN, listed=watched("plan_to_watch", 0, 2.0)),
        on_mal(OSHI, listed=watched("plan_to_watch", 0, 1.0)),
        on_mal(APOTHECARY, listed=watched("completed", 12, 2.0)),
        on_mal(ONE_PIECE, listed=watched("completed", 1, 1.0)),
    )
    seasons(world)
    world.mal.seasons[WINTER] = world.mal.seasons[FALL]
    async with running(world) as (pilot, app):
        await pilot.press("3")
        await shows(pilot, "8.91")
        await pilot.press("end", "right")  # the same shows are in that season
        await shows(pilot, "8.91")
        assert cursor(app) == "The Apothecary Diaries"
        await pilot.press("slash", *"piece", "enter", "left")
        assert titles(app) == ["One Piece"]
        assert "/ piece" in screen_text(app)

        await pilot.press("4", "down")
        assert cursor(app) == "[Oshi no Ko]"
        await pilot.press("right")
        assert cursor(app) == "The Apothecary Diaries"


async def test_a_season_that_answers_late_does_not_show_under_another(world):
    seasons(world)
    held, threads = threading.Event(), []
    ask = world.mal.season

    def slow(year, name):
        answer = ask(year, name)
        if (year, name) == WINTER:
            threads.append(threading.current_thread())
            assert held.wait(10)
        return answer

    world.mal.season = slow
    async with running(world) as (pilot, app):
        await pilot.press("3")
        await shows(pilot, "8.91")
        await pilot.press("right")
        await until(pilot, lambda: threads)
        await pilot.press("left")
        held.set()
        threads[0].join(10)  # the answer is on its way now
        await pilot.pause()

        assert "[ Fall 2026 ]" in screen_text(app)
        assert titles(app)[0] == "The Apothecary Diaries"
        await pilot.press("right")  # and it was kept
        assert titles(app) == ["Mushoku Tensei"]
        assert world.mal.asked == [FALL, WINTER]


async def test_a_new_search_drops_the_one_before(world):
    world.site.titles = [FRIEREN, ONE_PIECE]
    held, threads = threading.Event(), []
    ask = world.site.search

    def slow(query):
        if query == "frieren":
            threads.append(threading.current_thread())
            assert held.wait(10)
        return ask(query)

    world.site.search = slow
    async with running(world) as (pilot, app):
        await search(pilot, "frieren")
        await shows(pilot, "Loading…")
        await search(pilot, "piece")
        await shows(pilot, "One Piece")
        held.set()
        threads[0].join(10)
        await pilot.pause()

        assert titles(app) == ["One Piece"]


async def test_nothing_found_quotes_the_query_and_goes_back_to_the_field(world):
    async with running(world) as (pilot, app):
        await search(pilot, "zzz")
        await shows(pilot, 'Nothing found for "zzz".')
        await until(pilot, lambda: focus(app) == "field")
        await pilot.press(*"frieren", "enter")  # which replaces the old query
        await shows(pilot, "4 ep.")


async def test_a_click_into_the_empty_search_tab_leaves_typing_to_the_field(world):
    async with running(world) as (pilot, app):
        await pilot.press("5", "f", "r")
        await pilot.click(offset=(20, 12))
        await until(pilot, lambda: focus(app) == "field")
        await pilot.press("q")

        assert app.is_running
        assert app.screen.query_one("#search", Input).value == "frq"


async def test_typing_is_text_also_when_nothing_was_found_in_another_window(world):
    async with running(world) as (pilot, app):
        world.site.responds.clear()
        await search(pilot, "zzz")
        app.post_message(events.AppBlur())  # another window of the desktop is selected
        await pilot.pause()
        world.site.responds.set()
        await shows(pilot, "Nothing found")
        app.post_message(events.AppFocus())  # where Textual puts the focus back
        await pilot.pause()
        await pilot.press("q")

        assert app.is_running
        assert app.screen.query_one("#search", Input).value == "q"


async def test_a_failed_search_leaves_the_focus_in_the_field(world):
    world.site.error = ProviderUnavailable("The site is down.")
    async with running(world) as (pilot, app):
        await search(pilot, "frieren")
        await shows(pilot, "The site is down. Press enter to try again.")
        assert focus(app) == "field"

        world.site.error = None
        await pilot.press("enter")
        await shows(pilot, "4 ep.")


async def test_what_is_typed_while_a_search_runs_stays_when_it_finds_nothing(world):
    async with running(world) as (pilot, app):
        world.site.responds.clear()
        await search(pilot, "zzz")
        await pilot.press("escape", *"one")  # back in the field for another title
        world.site.responds.set()
        await shows(pilot, "Nothing found")
        await pilot.press("x")

        assert app.screen.query_one("#search", Input).value == "onex"


async def test_logging_out_takes_away_everything_of_the_account(world):
    airing(world)
    world.mal.listed[OSHI.mal_id] = on_mal(OSHI, listed=watched("plan_to_watch", 0))
    viewed(world, ONE_PIECE, 1178)
    async with running(world) as (pilot, app):
        await pilot.press("2")
        await shows(pilot, "episodes")
        await pilot.press("4")
        assert titles(app) == ["[Oshi no Ko]"]

        world.mal.logged_in = False
        app.account_changed()
        await shows(pilot, "Press a to log in.")
        assert "tester" not in screen_text(app)
        await pilot.press("2")
        await shows(pilot, "Press a to log in.")
        await pilot.press("1")
        assert titles(app) == ["One Piece"]


async def test_nothing_of_the_old_account_stays_while_the_new_list_is_on_its_way(world):
    airing(world)
    world.mal.listed[OSHI.mal_id] = on_mal(OSHI, listed=watched("plan_to_watch", 0))
    viewed(world, ONE_PIECE, 1178)
    async with running(world) as (pilot, app):
        await pilot.press("2")
        await shows(pilot, "episodes")
        await pilot.press("a")
        world.mal.listed = {}  # somebody else logs in, and their list is slow to come
        world.mal.responds.clear()
        app.account_changed()  # what the window does then
        await pilot.press("escape")

        assert "tester" not in screen_text(app)
        assert sentence(app) == "Loading…"  # not the new episodes of the other one
        await pilot.press("4")
        assert sentence(app) == "Loading…"
        await pilot.press("1")
        assert titles(app) == ["One Piece"]  # what was watched here
        assert "↻" in screen_text(app)

        world.mal.responds.set()
        await wait_for(pilot, "tester")
        await pilot.press("2")
        await shows(pilot, "No new episodes of the shows you are watching.")
        await pilot.press("4")
        await shows(pilot, "Nothing on your Planned list.")


async def test_what_was_missing_is_loaded_once_it_is_there(world):
    seasons(world)
    airing(world)
    world.mal.logged_in = False
    world.client_id = None
    async with running(world) as (pilot, app):
        await pilot.press("3")
        await shows(pilot, "need a valid MyAnimeList Client ID. Press a to enter one.")
        world.client_id = "id"
        app.account_changed()
        await shows(pilot, "8.91")

        await pilot.press("2")
        await shows(pilot, "Press a to log in.")
        world.mal.logged_in = True
        app.account_changed()
        await shows(pilot, "episodes 2.5 to 3")
        await wait_for(pilot, "tester")


# Keys


async def test_enter_opens_the_title_with_the_audio_it_was_watched_in(world):
    seasons(world)
    viewed(world, APOTHECARY, 1, audio=Audio.DUB)
    async with running(world) as (pilot, app):
        await pilot.press("enter")
        assert (app.screen.anime.mal_id, app.screen.audio) == (APOTHECARY.mal_id, Audio.DUB)
        app.pop_screen()
        await pilot.press("3")
        await shows(pilot, "8.91")
        await pilot.press("enter")  # the same title, as MyAnimeList lists it
        assert (app.screen.anime.mal_id, app.screen.audio) == (APOTHECARY.mal_id, Audio.DUB)
        app.pop_screen()
        await pilot.press("down", "enter")
        assert (app.screen.anime.title, app.screen.audio) == ("One Piece", Audio.SUB)


async def test_p_plays_the_next_episode_in_the_audio_it_was_watched_in(world):
    viewed(world, FRIEREN, 1, audio=Audio.DUB)
    async with running(world) as (pilot, _):
        await pilot.press("p")
        video = await world.viewer.video()

        assert video.title == "Frieren, episode 2"
        assert "/dub/" in world.viewer.urls[0][0]


async def test_p_on_a_title_that_is_not_out_says_when_it_starts(world):
    on_list(
        world,
        on_mal(
            MUSHOKU,
            Airing.UPCOMING,
            start_date="2027-01-10",
            listed=watched("plan_to_watch", 0),
        ),
    )
    async with running(world) as (pilot, app):
        await pilot.press("4", "p")
        await until(pilot, lambda: toasts(app))

        assert toasts(app) == ["Mushoku Tensei is not out yet (starts 2027-01-10)."]
        assert app.playback.playing is None
        await pilot.press("enter")  # there is still something to read
        assert isinstance(app.screen, Opened)


async def test_r_loads_what_the_tab_shows_again(world):
    seasons(world)
    on_list(world)
    async with running(world) as (pilot, _):
        world.mal.listed[FRIEREN.mal_id] = on_mal(FRIEREN, listed=watched("watching", 1))
        await pilot.press("r")
        await shows(pilot, "Frieren")

        await pilot.press("3")
        await shows(pilot, "8.91")
        world.mal.seasons[FALL] = [on_mal(APOTHECARY, score=9.5)]
        await pilot.press("r")
        await shows(pilot, "9.50")

        await search(pilot, "frieren")
        await shows(pilot, "4 ep.")
        world.site.titles.append(FRIEREN_2)
        await pilot.press("r")
        await shows(pilot, "Season 2")


@pytest.mark.parametrize(("size", "scrolled"), [(WIDE, [1, -1]), (NARROW, [])])
async def test_shift_j_and_k_scroll_the_description_if_there_is_one(world, size, scrolled):
    viewed(world, FRIEREN, 1)
    async with running(world, size) as (pilot, app):
        await pilot.press("J", "K")

        assert app.screen.query_one(About).scrolled == scrolled


async def test_escape_goes_from_the_results_to_the_field_and_then_out_of_the_search(world):
    async with running(world) as (pilot, app):
        await pilot.press("4")
        await search(pilot, "frieren")
        await shows(pilot, "4 ep.")
        await pilot.press("slash", "f", "enter", "escape")  # ends the filter first
        assert (focus(app), "/ f" in screen_text(app)) == ("list", False)
        await pilot.press("escape")
        assert (tab(app), focus(app)) == ("Search", "field")
        await pilot.press("escape")
        assert (tab(app), focus(app)) == ("Lists", "list")

        for key in "1234":  # on the other tabs it does nothing, and it never quits
            await pilot.press(key, "escape", "escape")
            assert focus(app) == "list"
        assert app.is_running
        assert len(app.screen_stack) == 1


@pytest.mark.parametrize(
    ("way_in", "before"),
    [(["5"], "Unfinished"), (["2", "5"], "New"), (["4", "tab"], "Lists"), (["3", "5"], "Season")],
)
async def test_escape_in_the_search_field_goes_back_to_the_tab_before(world, way_in, before):
    async with running(world) as (pilot, app):
        await pilot.press(*way_in)
        column = screen_text(app).splitlines()[0].index("Search")
        await pilot.click(TabBar, offset=(column, 0))  # on the tab that is shown already
        await pilot.press("escape")

        assert (tab(app), focus(app)) == (before, "list")


async def test_the_footer_of_the_search_field_names_the_way_out(world):
    viewed(world, FRIEREN, 1, 754)
    async with running(world) as (pilot, app):
        await pilot.press("p")
        await world.viewer.video()
        await pilot.press("5")

        def keys():
            return [(key.key, key.description) for key in footer(app)]

        await until(
            pilot, lambda: keys() == [("enter", "Search"), ("escape", "Back")], "the footer"
        )


# When there is nothing to show


async def test_an_empty_list_says_why_and_which_key_helps(world):
    world.client_id = None
    async with running(world) as (pilot, app):
        assert sentence(app) == "Nothing to continue. Press 5 to search or 3 to see this season."
        await pilot.press("2")
        assert sentence(app) == (
            "New episodes need a valid MyAnimeList Client ID. Press a to enter one."
        )
        await pilot.press("3")
        assert sentence(app) == (
            "Seasons need a valid MyAnimeList Client ID. Press a to enter one."
        )
        await pilot.press("4")
        assert sentence(app) == (
            "Your lists need a valid MyAnimeList Client ID. Press a to enter one."
        )


async def test_with_a_client_id_and_no_login_new_and_lists_ask_for_the_login(world):
    async with running(world) as (pilot, app):
        await pilot.press("2")
        assert sentence(app) == "New episodes come from your MyAnimeList list. Press a to log in."
        await pilot.press("4")
        assert sentence(app) == "Your lists are on MyAnimeList. Press a to log in."


async def test_a_refused_client_id_is_not_taken_for_a_missing_login(world):
    on_list(world)

    def refused(year, name):
        raise InvalidClientId("MyAnimeList does not accept the Client ID.")

    world.mal.season = refused
    async with running(world) as (pilot, app):
        world.mal.error = MalError("Could not reach MyAnimeList: timed out.")
        await pilot.press("2")  # which now has an older error of its own
        await shows(pilot, "Press r to try again.")
        world.mal.error = None
        await pilot.press("3")
        await shows(pilot, "does not accept the Client ID")
        for key in "24":
            await pilot.press(key)
            assert "need a valid MyAnimeList Client ID" in sentence(app)
            assert "log in" not in sentence(app)


async def test_an_account_with_nothing_to_show_says_so(world):
    on_list(world)
    async with running(world) as (pilot, app):
        await pilot.press("2")
        await shows(pilot, "No new episodes of the shows you are watching. Press r to look again.")
        await pilot.press("3")
        await shows(pilot, "No shows are listed for Fall 2026. ← → show other seasons.")
        await pilot.press("4")
        assert sentence(app) == (
            "Nothing on your Planned list. ← → show the other lists, r loads again."
        )


async def test_what_cannot_be_reached_is_named_and_r_tries_again(world):
    seasons(world)
    world.mal.logged_in = True
    world.mal.error = MalError("Could not reach MyAnimeList: timed out.")
    async with running(world) as (pilot, app):
        await pilot.press("4")
        assert sentence(app) == "Your MyAnimeList list has not been loaded. Press r to try again."
        await pilot.press("3")
        await shows(pilot, "Could not reach MyAnimeList: timed out. Press r to try again.")
        world.mal.error = None
        await pilot.press("r")
        await shows(pilot, "8.91")

        world.site.error = ProviderUnavailable("Could not reach the site: refused")
        await search(pilot, "frieren")
        await shows(pilot, "Could not reach the site: refused. Press enter to try again.")
        world.site.error = None
        await pilot.press("enter")
        await shows(pilot, "4 ep.")


async def test_without_a_video_source_new_and_search_say_so_and_name_no_key(world):
    airing(world)
    world.site.error = NoSource("No source, see https://example.com")
    async with running(world) as (pilot, app):
        await pilot.press("2")
        await shows(pilot, "No source")
        assert sentence(app) == "No source, see https://example.com"
        assert toasts(app) == []  # said once

        await search(pilot, "frieren")
        await shows(pilot, "No source")
        assert sentence(app) == "No source, see https://example.com"
        assert focus(app) == "field"


async def test_p_without_a_video_source_says_so_and_the_lists_stay(world):
    seasons(world)
    viewed(world, FRIEREN, 1, 754)
    world.site.error = NoSource("No source, see https://example.com")
    async with running(world) as (pilot, app):
        await pilot.press("p")
        await until(pilot, lambda: toasts(app))
        assert toasts(app) == ["No source, see https://example.com"]
        assert app.playback.playing is None
        assert rows(app) == [["Frieren", "1 of 4", "12:34"]]

        await pilot.press("3")
        await shows(pilot, "8.91")


async def test_a_failed_reload_keeps_the_rows_and_says_why(world):
    seasons(world)
    airing(world)
    unreachable = "Could not reach MyAnimeList: timed out."
    said = f"{unreachable} Press r to try again."
    async with running(world) as (pilot, app):
        await pilot.press("3")
        await shows(pilot, "8.91")
        world.mal.error = MalError(unreachable)
        await pilot.press("r")
        await until(pilot, lambda: said in toasts(app))
        assert titles(app)[0] == "The Apothecary Diaries"

        world.mal.error = None
        await pilot.press("2")
        await shows(pilot, "episodes")
        app.clear_notifications()
        world.mal.error = MalError(unreachable)
        await pilot.press("r")
        await until(pilot, lambda: said in toasts(app))
        assert titles(app) == ["Frieren", "The Apothecary Diaries"]

        world.mal.error = None
        world.site.error = ProviderUnavailable("The site is down.")
        await pilot.press("r")
        await until(
            pilot, lambda: "Not all shows could be checked\nThe site is down." in toasts(app)
        )
        assert titles(app) == ["Frieren", "The Apothecary Diaries"]

        world.site.error = None
        await search(pilot, "frieren")
        await shows(pilot, "4 ep.")
        world.site.error = ProviderUnavailable("The site is down.")
        await pilot.press("r")
        await until(pilot, lambda: "The site is down. Press r to try again." in toasts(app))
        assert titles(app) == ["Frieren"]


async def test_a_client_id_that_is_refused_can_be_replaced(world):
    seasons(world)
    world.mal.error = InvalidClientId("MyAnimeList does not accept the Client ID.")
    async with running(world) as (pilot, app):
        await pilot.press("3")
        await shows(pilot, "does not accept the Client ID. Press a to enter another one.")
        await pilot.press("r")
        assert "Press a to enter another one." in sentence(app)

        world.mal.error = None
        app.account_changed()
        await shows(pilot, "8.91")


async def test_an_expired_login_keeps_the_lists_and_r_says_what_to_do(world):
    airing(world)
    async with running(world) as (pilot, app):
        await pilot.press("2")
        await shows(pilot, "episodes")
        world.mal.error = LoginRequired()
        hint = "MyAnimeList wants you to log in again. Press a to do it."
        for _ in range(2):  # the first finds out, the second knows
            app.clear_notifications()
            await pilot.press("r")
            await until(pilot, lambda: hint in toasts(app))
            assert titles(app) == ["Frieren", "The Apothecary Diaries"]

        await pilot.press("1")
        app.clear_notifications()
        await pilot.press("r")
        await until(pilot, lambda: hint in toasts(app))
        assert "Frieren" in titles(app)
        await pilot.press("2")
        assert titles(app) == ["Frieren", "The Apothecary Diaries"]


async def test_new_names_an_expired_login_like_the_other_screens(world):
    airing(world)
    async with running(world) as (pilot, _):
        world.mal.error = LoginRequired()
        await pilot.press("2")
        await shows(pilot, "MyAnimeList wants you to log in again. Press a to do it.")


async def test_r_says_that_a_refused_client_id_stands_in_the_way_of_the_list(world):
    on_list(world, on_mal(FRIEREN, listed=watched("watching", 1)))
    async with running(world) as (pilot, app):
        world.mal.error = InvalidClientId("MyAnimeList does not accept the Client ID.")
        await pilot.press("r")  # this finds it out
        await until(pilot, lambda: toasts(app))
        app.clear_notifications()

        await pilot.press("r")

        said = "Your list needs a valid MyAnimeList Client ID. Press a to enter one."
        await until(pilot, lambda: said in toasts(app))
        assert titles(app) == ["Frieren"]


# The description and the footer


async def test_the_description_stands_beside_the_list_only_in_a_wide_window(world):
    seasons(world)
    viewed(world, FRIEREN, 1)
    async with running(world) as (pilot, app):
        about = app.screen.query_one(About)
        assert not about.display
        await pilot.resize_terminal(*WIDE)
        await until(pilot, lambda: about.display and about.shown is not None)
        assert about.shown.title == "Frieren"
        assert "│" in screen_text(app)

        await pilot.press("3")
        await shows(pilot, "8.91")
        assert about.shown.score == 8.91  # the title as MyAnimeList knows it, with the score
        await pilot.press("down")
        assert about.shown.anime.title == "One Piece"
        await pilot.press("5")
        assert about.shown is None


@pytest.mark.parametrize("key", ["1", "2", "3", "4", "5"])
async def test_r_asks_again_for_a_description_that_could_not_be_loaded(world, key):
    airing(world)
    seasons(world)
    world.mal.listed[OSHI.mal_id] = on_mal(OSHI, listed=watched("plan_to_watch", 0))
    broken, describe = [True], world.mal.details

    def details(mal_id):
        if broken:
            raise MalError("Could not reach MyAnimeList: timed out.")
        return describe(mal_id)

    world.mal.details = details
    async with running(world, WIDE) as (pilot, app):
        if key == "5":
            await search(pilot, "frieren")
            await shows(pilot, "4 ep.")
        else:
            await pilot.press(key)
        await until(pilot, lambda: "Press r to try again." in described(app))
        broken.clear()

        await pilot.press("r")

        await until(pilot, lambda: world.mal.synopsis in described(app))


@pytest.mark.parametrize(
    ("client_id", "said", "advice"),
    [
        ("id", "No description. Could not reach MyAnimeList.", "Press r to try again."),
        (None, "Descriptions need a valid MyAnimeList Client ID.", "Press a to enter one."),
    ],
)
async def test_the_description_names_no_key_while_the_search_field_has_the_focus(
    world, client_id, said, advice
):
    world.client_id = client_id
    world.mal.error = MalError("Could not reach MyAnimeList.")
    async with running(world, WIDE) as (pilot, app):
        await search(pilot, "frieren")
        await until(pilot, lambda: advice in described(app))
        await pilot.press("escape")  # back in the field, where every letter is text
        await until(pilot, lambda: advice not in described(app))
        assert said in described(app)

        await pilot.press("down")  # in the results again
        await until(pilot, lambda: advice in described(app))


async def test_the_footer_fits_80_columns(world):
    viewed(world, FRIEREN, 1, 754)
    async with running(world) as (pilot, app):
        await pilot.press("p")
        await world.viewer.video()
        await pilot.press("slash", "f", "enter")

        wanted = ["enter", "slash", "escape", "p", "r", "x", "a", "question_mark"]
        await until(pilot, lambda: [key.key for key in footer(app)] == wanted, "the footer")
        assert all(one.region.right <= other.region.x for one, other in pairwise(footer(app)))
        assert footer(app)[-1].region.right <= 80
