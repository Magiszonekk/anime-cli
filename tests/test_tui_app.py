"""The frame of the interface, with stand-ins for what other modules provide, screens too."""

import asyncio
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from fakes import FRIEREN
from textual import events
from textual.app import App
from textual.binding import Binding
from textual.command import CommandList
from textual.containers import VerticalScroll
from textual.screen import ModalScreen, Screen
from textual.signal import Signal
from textual.widget import Widget
from textual.widgets import DataTable, Footer, Input, OptionList
from textual.widgets._footer import FooterKey
from textual.widgets._toast import Toast

from anime_cli.history import Progress
from anime_cli.mal import InvalidClientId, LoginRequired, MalError
from anime_cli.models import Audio, Episode
from anime_cli.tui import app as tui
from anime_cli.tui import background
from anime_cli.tui.backend import Access
from anime_cli.tui.home import HomeScreen
from anime_cli.tui.playback import Ended, PlaybackBar, Playing
from anime_cli.tui.settings import Settings

WAIT = 20.0  # seconds, far more than anything here needs
MODES = dict(tui.AnimeApp.MODES)  # as they are without the stand-ins


class Home(Screen):
    def compose(self):
        yield PlaybackBar()
        yield Footer()


class Title(Screen):
    def __init__(self, anime, audio=Audio.SUB):
        super().__init__()
        self.anime = anime
        self.audio = audio

    def compose(self):
        yield PlaybackBar()
        yield Footer()


class Account(ModalScreen):
    BINDINGS = [("escape", "dismiss", "Back")]


class Gate:
    """Holds one call of Backend.load_list()."""

    def __init__(self):
        self.entered = threading.Event()
        self.open = threading.Event()


class Backend:
    def __init__(self, history, provider, report):
        self.report = report
        self.access = Access.PUBLIC
        self.calls = []
        self.error = None
        self.gates = []  # for the next calls of load_list()
        self.closed = 0

    def load_list(self):
        self.calls.append("load_list")
        if self.gates:
            gate = self.gates.pop(0)
            gate.thread = threading.current_thread()
            gate.entered.set()
            assert gate.open.wait(WAIT)
        if self.error:
            raise self.error

    def hold(self, calls):
        """Let the next calls of load_list() wait at a gate each, in the order they come."""
        self.gates = [Gate() for _ in range(calls)]
        return list(self.gates)

    def reconnect(self):
        self.calls.append("reconnect")

    def close(self):
        self.closed += 1


class Playback:
    def __init__(self, app, backend, settings):
        self.settings = settings
        self.playing = None
        self.changed = Signal(app, "changed")
        self.ended = Signal(app, "ended")
        self.stops = 0
        self.closed = 0

    def start(self):
        self.playing = Playing(FRIEREN, Episode(1))
        self.changed.publish(self.playing)

    def stop(self):
        self.stops += 1
        self.playing = None
        self.changed.publish(None)

    def let_go(self):
        pass

    def close(self):
        self.closed += 1


@pytest.fixture(autouse=True)
def stand_ins(monkeypatch):
    monkeypatch.setattr(tui, "Backend", Backend)
    monkeypatch.setattr(tui, "Playback", Playback)
    monkeypatch.setitem(tui.AnimeApp.MODES, "home", Home)
    monkeypatch.setattr(tui, "TitleScreen", Title)
    monkeypatch.setattr(tui, "AccountScreen", Account)
    monkeypatch.setattr(tui.AnimeApp, "NOTIFICATION_TIMEOUT", 60.0)  # none runs out mid-test


def make_app():
    return tui.AnimeApp(None, None)


class Listener(Widget):
    def __init__(self):
        super().__init__()
        self.heard = []

    def on_mount(self):
        self.app.titles_changed.subscribe(self, self.heard.append)


async def until(pilot, condition):
    deadline = time.monotonic() + WAIT
    while not condition():
        assert time.monotonic() < deadline, "it did not happen"
        await pilot.pause(0.005)


async def listen(pilot):
    """Wait for the list that is loaded at the start, then count how often titles_changed comes."""
    app = pilot.app
    await until(pilot, lambda: app._list_job is None)
    await pilot.pause()
    listener = Listener()
    await app.screen.mount(listener)
    return listener


def footer_keys(app):
    return [key for key in app.screen.query(FooterKey) if key.display]


def footer(app):
    return [(key.key, key.description) for key in footer_keys(app)]


def toasts(app):
    return [str(toast.render()) for toast in app.screen.query(Toast)]


async def commands(pilot):
    """What the open palette offers, with its help texts."""
    await until(pilot, lambda: pilot.app.screen.has_class("-ready"))  # all of them are listed
    offered = pilot.app.screen.query_one(CommandList)
    return {str(option.hit.text): option.hit.help for option in offered.options}


async def choose(pilot, name):
    """Pick an entry of the open palette by typing its name."""
    await until(pilot, lambda: pilot.app.screen.query(Input))
    palette = pilot.app.screen
    palette.query_one(Input).value = name
    offered = palette.query_one(CommandList)
    await until(pilot, lambda: offered.option_count and str(offered.options[0].hit.text) == name)
    await pilot.press("enter")
    await until(pilot, lambda: palette not in pilot.app.screen_stack)


@pytest.mark.anyio
async def test_it_starts_on_the_home_screen_and_loads_the_list():
    assert MODES["home"] is HomeScreen
    app = make_app()
    async with app.run_test() as pilot:
        await until(pilot, lambda: app.backend.calls == ["load_list"])

        assert isinstance(app.screen, Home)
        assert len(app.screen_stack) == 1
        assert app.theme == "nord"
        assert app.playback.settings is app.settings


@pytest.mark.parametrize(
    ("saved", "theme"),
    [("textual-light", "textual-light"), ("ansi-dark", "ansi-dark"), ("no-such-theme", "nord")],
)
@pytest.mark.anyio
async def test_it_starts_with_the_saved_theme_if_there_is_such_a_theme(saved, theme):
    Settings(theme=saved).save()

    async with make_app().run_test() as pilot:
        assert pilot.app.theme == theme
        assert pilot.app.has_class(f"-theme-{theme}")


@pytest.mark.anyio
async def test_a_screen_hears_of_the_list_that_is_loaded_at_the_start(monkeypatch):
    heard = []

    def on_mount(screen):
        screen.app.titles_changed.subscribe(screen, heard.append)

    monkeypatch.setattr(Home, "on_mount", on_mount, raising=False)

    async with make_app().run_test() as pilot:
        await until(pilot, lambda: heard == [None])


@pytest.mark.anyio
async def test_titles_changed_is_published_after_the_list_was_loaded():
    app = make_app()
    async with app.run_test() as pilot:
        listener = await listen(pilot)

        app.load_list()
        await until(pilot, lambda: listener.heard)
        await pilot.pause()

        assert listener.heard == [None]
        assert toasts(app) == []


@pytest.mark.anyio
async def test_a_list_that_cannot_be_loaded_is_reported_and_still_published():
    app = make_app()
    async with app.run_test(notifications=True) as pilot:
        listener = await listen(pilot)
        app.backend.error = MalError("Could not reach MyAnimeList.")

        app.load_list()
        await until(pilot, lambda: listener.heard and toasts(app))

        assert toasts(app) == ["Could not reach MyAnimeList."]
        assert app.screen.query_one(Toast).has_class("-error")


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (LoginRequired(), "MyAnimeList wants you to log in again. Press a to do it."),
        (
            InvalidClientId("MyAnimeList does not accept the Client ID."),
            "MyAnimeList does not accept the Client ID. Press a to enter another one.",
        ),
    ],
    ids=["login that ran out", "refused Client ID"],
)
@pytest.mark.anyio
async def test_what_the_account_window_can_fix_names_its_key(error, message):
    app = make_app()
    async with app.run_test(notifications=True) as pilot:
        await listen(pilot)
        app.backend.error = error

        app.load_list()
        await until(pilot, lambda: toasts(app))

        assert toasts(app) == [message]


@pytest.mark.anyio
async def test_the_list_is_not_loaded_twice_at_once():
    app = make_app()
    async with app.run_test() as pilot:
        listener = await listen(pilot)
        [running] = app.backend.hold(1)

        app.load_list()
        job = app._list_job
        app.load_list()
        assert app._list_job is job
        running.open.set()
        await until(pilot, lambda: listener.heard)
        assert app.backend.calls.count("load_list") == 2

        app.load_list()
        await until(pilot, lambda: app.backend.calls.count("load_list") == 3)


@pytest.mark.anyio
async def test_a_changed_account_drops_the_running_load_and_starts_another():
    app = make_app()
    async with app.run_test() as pilot:
        listener = await listen(pilot)
        dropped, started = app.backend.hold(2)

        app.load_list()
        assert dropped.entered.wait(WAIT)
        app.account_changed()
        assert started.entered.wait(WAIT)
        assert app.backend.calls[-3:] == ["load_list", "reconnect", "load_list"]
        await until(pilot, lambda: listener.heard == [None])  # the old titles are gone at once

        dropped.open.set()
        dropped.thread.join(WAIT)  # its result is on the way now
        await asyncio.sleep(0)
        await pilot.pause()
        assert listener.heard == [None]
        job = app._list_job
        app.load_list()  # the new one is still running
        assert app._list_job is job

        started.open.set()
        await until(pilot, lambda: listener.heard == [None, None])


@pytest.mark.anyio
async def test_the_end_of_an_episode_changes_the_titles():
    app = make_app()
    async with app.run_test() as pilot:
        listener = await listen(pilot)
        app.open_title(FRIEREN)  # it covers the screen that listens
        await pilot.pause()
        progress = Progress(1, 1400, 1440, watched=True, updated_at=0)

        app.playback.ended.publish(Ended(FRIEREN, Episode(1), progress))
        await until(pilot, lambda: listener.heard == [None])


@pytest.mark.parametrize(
    ("access", "position", "loads"),
    [(Access.ACCOUNT, 1400, 2), (Access.ACCOUNT, 700, 1), (Access.PUBLIC, 1400, 1)],
    ids=["finished", "interrupted", "without an account"],
)
@pytest.mark.anyio
async def test_a_finished_episode_loads_the_list_again(access, position, loads):
    app = make_app()
    async with app.run_test() as pilot:
        listener = await listen(pilot)
        app.backend.access = access
        progress = Progress(1, position, 1440, watched=position == 1400, updated_at=0)

        app.playback.ended.publish(Ended(FRIEREN, Episode(1), progress))
        await until(pilot, lambda: listener.heard)
        await until(pilot, lambda: app._list_job is None)

        assert app.backend.calls.count("load_list") == loads


@pytest.mark.anyio
async def test_a_title_is_opened_on_its_own_screen():
    app = make_app()
    async with app.run_test() as pilot:
        app.open_title(FRIEREN, Audio.DUB)
        await pilot.pause()

        assert isinstance(app.screen, Title)
        assert (app.screen.anime, app.screen.audio) == (FRIEREN, Audio.DUB)


@pytest.mark.anyio
async def test_stop_is_offered_only_while_something_is_playing():
    app = make_app()
    async with app.run_test() as pilot:
        await until(pilot, lambda: footer(app))
        assert ("x", "Stop") not in footer(app)
        await pilot.press("x")
        assert app.playback.stops == 0

        app.playback.start()
        await until(pilot, lambda: ("x", "Stop") in footer(app))
        await pilot.press("x")
        assert app.playback.stops == 1
        await until(pilot, lambda: ("x", "Stop") not in footer(app))


@pytest.mark.anyio
async def test_stop_stays_in_the_footer_of_a_screen_that_was_covered():
    app = make_app()
    async with app.run_test() as pilot:
        app.open_title(FRIEREN)
        await pilot.pause()
        app.playback.start()
        await until(pilot, lambda: ("x", "Stop") in footer(app))

        app.pop_screen()
        await until(pilot, lambda: ("x", "Stop") in footer(app))

        app.open_title(FRIEREN)
        await pilot.pause()
        app.playback.stop()
        await pilot.pause()
        app.pop_screen()
        await until(pilot, lambda: ("x", "Stop") not in footer(app))


@pytest.mark.parametrize("away", [False, True], ids=["", "while the terminal is not selected"])
@pytest.mark.anyio
async def test_the_footer_under_a_window_stops_offering_stop_when_nothing_plays(away):
    """The viewer closes the player in its own window, so the terminal is often not selected."""
    app = make_app()
    async with app.run_test() as pilot:
        below = app.screen

        def offered():
            return [key.description for key in below.query(FooterKey)]

        app.playback.start()
        await until(pilot, lambda: "Stop" in offered())
        await pilot.press("a")
        await until(pilot, lambda: app.screen is not below)

        if away:
            app.post_message(events.AppBlur())
            await pilot.pause()
        app.playback.stop()
        if away:
            await pilot.pause()
            app.post_message(events.AppFocus())

        await until(pilot, lambda: "Stop" not in offered())


@pytest.mark.anyio
async def test_the_keys_of_the_app_work_on_every_screen():
    app = make_app()
    async with app.run_test() as pilot:
        app.open_title(FRIEREN)
        app.playback.start()
        await pilot.press("x")
        assert app.playback.stops == 1

        await pilot.press("a")
        assert isinstance(app.screen, Account)
        await pilot.press("a")  # there is one already
        assert [type(screen) for screen in app.screen_stack] == [
            Home,
            Title,
            Account,
        ]
        app.playback.start()
        await pilot.press("x")  # also in a window
        assert app.playback.stops == 2


@pytest.mark.anyio
async def test_keys_typed_into_an_input_are_only_text():
    app = make_app()
    async with app.run_test() as pilot:
        app.playback.start()
        await pilot.press("a")
        field = Input()
        await app.screen.mount(field)
        field.focus()
        await pilot.pause()

        await pilot.press("x", "a", "question_mark", "q")

        assert field.value == "xa?q"
        assert app.playback.stops == 0
        assert [type(screen) for screen in app.screen_stack] == [Home, Account]
        assert app.is_running


@pytest.mark.anyio
async def test_keys_typed_into_the_palette_are_only_text():
    app = make_app()
    async with app.run_test() as pilot:
        app.playback.start()
        await pilot.press("ctrl+p")
        await until(pilot, lambda: isinstance(app.focused, Input))

        await pilot.press("q", "a", "x", "question_mark")

        assert app.screen.query_one(Input).value == "qax?"
        assert (app.playback.stops, len(app.screen_stack), app.is_running) == (0, 2, True)


@pytest.mark.anyio
async def test_q_quits():
    app = make_app()
    async with app.run_test() as pilot:
        await pilot.press("q")
        await until(pilot, lambda: not app.is_running)

    assert app.return_code == 0


@pytest.mark.anyio
async def test_ctrl_q_quits_also_while_typing():
    app = make_app()
    async with app.run_test() as pilot:
        field = Input()
        await app.screen.mount(field)
        field.focus()
        await pilot.pause()

        await pilot.press("ctrl+q")

        await until(pilot, lambda: not app.is_running)


class Episodes(Widget, can_focus=True):
    BINDINGS = [("enter", "open", "Play")]


@pytest.mark.anyio
async def test_the_footer_fits_80_columns_also_with_the_keys_of_a_screen():
    app = make_app()
    async with app.run_test(size=(80, 24)) as pilot:
        # The main screen in docs/tui.md with a filter on, the longest footer there is.
        keys = [("slash", "Filter"), ("escape", "End filter"), ("p", "Play"), ("r", "Refresh")]
        for key, text in keys:
            app.screen._bindings.bind(key, key, text, key_display="/" if key == "slash" else None)
        episodes = Episodes()
        await app.screen.mount(episodes)
        episodes.focus()
        app.playback.start()
        await until(pilot, lambda: ("x", "Stop") in footer(app))
        await until(pilot, lambda: all(key.region.area for key in footer_keys(app)))

        assert [key for key, _ in footer(app)][-3:] == ["x", "a", "question_mark"]
        assert len(footer(app)) == 8
        assert app.screen.query_one(Footer).max_scroll_x == 0  # nothing is beyond the edge


def listed_keys(app):
    assert isinstance(app.screen, tui.KeysScreen)
    return {
        heading: {text: keys for keys, text in entries}
        for heading, entries in app.screen.sections.items()
    }


@pytest.mark.anyio
async def test_the_question_mark_shows_and_hides_all_keys():
    app = make_app()
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.press("question_mark")
        sections = listed_keys(app)

        assert sections["Everywhere"] == {
            "Stop the player": "x",
            "MyAnimeList account": "a",
            "Show or hide the keys": "?",
            "Quit": "q ^q",
            "Theme and quality": "^p",
        }
        assert sections["Here"] == {}  # the placeholder screen has no keys of its own
        await pilot.press("question_mark")
        assert isinstance(app.screen, Home)
        await pilot.press("question_mark", "escape")
        await until(pilot, lambda: isinstance(app.screen, Home))


@pytest.mark.anyio
async def test_the_account_can_be_opened_from_the_view_of_the_keys():
    app = make_app()
    async with app.run_test() as pilot:
        await pilot.press("question_mark", "a")

        assert [type(screen) for screen in app.screen_stack] == [Home, Account]


class Rows(Widget, can_focus=True):
    BINDINGS = [
        ("j", "down", "Down"),
        ("down", "down", "Down"),
        ("left", "scroll_left", "Scroll Left"),
        ("enter", "open", "Open"),
    ]


@pytest.mark.anyio
async def test_all_keys_include_those_of_the_focused_widget_and_those_not_in_the_footer():
    app = make_app()
    async with app.run_test(size=(80, 24)) as pilot:
        home = app.screen
        home._bindings.bind("left", "season(-1)", "Previous season", show=False)
        home._bindings.bind("1", "tab(1)", "Unfinished", show=False)
        rows = Rows()
        await home.mount(rows)
        rows.focus()
        await pilot.pause()

        await pilot.press("question_mark")

        assert listed_keys(app)["Here"] == {
            "Down": "j ↓",
            "Open": "⏎",
            "Previous season": "←",  # the list has nothing to scroll sideways, so it passes it on
            "Unfinished": "1",
        }


class Described(Home):
    BINDINGS = [Binding("J", "scroll_about(1)", "Scroll description down", show=False)]

    def action_scroll_about(self, direction):
        pass


@pytest.mark.anyio
async def test_scrolling_that_a_screen_does_itself_is_listed():
    app = make_app()
    async with app.run_test(size=(80, 24)) as pilot:
        await app.push_screen(Described())

        await pilot.press("question_mark")

        assert "Scroll description down" in listed_keys(app)["Here"]


@pytest.mark.anyio
async def test_scrolling_that_would_do_nothing_is_not_listed():
    app = make_app()
    async with app.run_test() as pilot:
        field = Input()
        await app.screen.mount(field)
        field.focus()
        await pilot.pause()

        app.action_toggle_keys()  # a "?" would be typed into the input
        await pilot.pause()

        here = listed_keys(app)["Here"]
        assert "Move cursor left" in here
        assert not any(text.startswith(("Scroll", "Page")) for text in here)


@pytest.mark.anyio
async def test_a_list_keeps_its_own_paging_keys_even_when_it_is_short():
    app = make_app()
    async with app.run_test() as pilot:
        rows = OptionList("one", "two")
        await app.screen.mount(rows)
        rows.focus()

        await pilot.press("question_mark")

        assert {"Page Up", "Page Down", "First", "Last"} <= set(listed_keys(app)["Here"])


@pytest.mark.parametrize(
    ("cursor", "sideways"), [("row", "Previous season"), ("cell", "Cursor left")]
)
@pytest.mark.anyio
async def test_the_keys_of_a_table_are_listed_with_what_they_do(cursor, sideways):
    app = make_app()
    async with app.run_test() as pilot:
        app.screen._bindings.bind("left", "season(-1)", "Previous season", show=False)
        table = DataTable(cursor_type=cursor)
        await app.screen.mount(table)
        table.add_columns("title", "episodes")
        table.add_row("Frieren", "28")
        table.focus()
        await pilot.pause()

        await pilot.press("question_mark")

        here = listed_keys(app)["Here"]
        assert [text for text, keys in here.items() if keys == "←"] == [sideways]


@pytest.mark.anyio
async def test_keys_that_a_screen_has_switched_off_are_not_listed(monkeypatch):
    def check_action(screen, action, parameters):
        return action != "dub"

    monkeypatch.setattr(Home, "check_action", check_action)
    app = make_app()
    async with app.run_test() as pilot:
        app.screen._bindings.bind("d", "dub", "Dub")
        app.screen._bindings.bind("r", "reload", "Refresh")

        await pilot.press("question_mark")

        assert listed_keys(app)["Here"] == {"Refresh": "r"}


@pytest.mark.anyio
async def test_tab_is_listed_where_there_is_something_to_move_between():
    app = make_app()
    async with app.run_test() as pilot:
        await app.screen.mount(Rows(), Rows())
        await pilot.press("question_mark")

        here = listed_keys(app)["Here"]

        assert (here["Focus Next"], here["Focus Previous"]) == ("tab", "shift+tab")


@pytest.mark.anyio
async def test_all_keys_can_be_scrolled_to_in_80x24():
    app = make_app()
    async with app.run_test(size=(80, 24)) as pilot:
        for number in range(60):  # two of them share a line
            app.screen._bindings.bind(f"f{number + 1}", f"do({number})", f"Thing {number}")
        await pilot.press("question_mark")
        await until(pilot, lambda: isinstance(app.focused, VerticalScroll))
        box = app.focused
        await until(pilot, lambda: box.max_scroll_y > 0)

        assert box.region.height <= 24 and box.region.width <= 80
        await pilot.press("end")
        await until(pilot, lambda: box.scroll_y == box.max_scroll_y)


@pytest.mark.anyio
async def test_long_descriptions_of_keys_are_not_cut_off():
    app = make_app()
    async with app.run_test(size=(80, 24)) as pilot:
        long = "Move the cursor to the right or accept the suggestion"
        app.screen._bindings.bind("f1", "do", long)
        await pilot.press("question_mark")

        def entries():
            return [(str(e.render()), e.size.width) for e in app.screen.query("Grid Static")]

        await until(pilot, lambda: entries() and all(width for _, width in entries()))
        assert any(long in text for text, _ in entries())
        assert all(len(text) <= width for text, width in entries())


@pytest.mark.anyio
async def test_the_palette_offers_only_what_makes_sense_here():
    app = make_app()
    async with app.run_test(notifications=True) as pilot:
        await pilot.press("ctrl+p")

        offered = await commands(pilot)

        assert sorted(offered) == ["Keys", "Quality", "Quit", "Theme"]
        assert offered["Quality"] == "Highest quality to play, now Best"


@pytest.mark.parametrize(("name", "height"), [("720p", 720), ("360p", 360), ("Best", None)])
@pytest.mark.anyio
async def test_the_chosen_quality_is_shown_saved_at_once_and_used_from_then_on(name, height):
    Settings(max_height=1080).save()
    app = make_app()
    async with app.run_test() as pilot:
        await pilot.press("ctrl+p")
        await choose(pilot, "Quality")
        offered = await commands(pilot)
        assert list(offered) == ["Best", "1080p", "720p", "480p", "360p"]
        assert [text for text, note in offered.items() if note] == ["1080p"]

        await choose(pilot, name)

        await until(pilot, lambda: app.playback.settings.max_height == height)
        assert Settings.load().max_height == height
        await pilot.press("ctrl+p")
        assert (await commands(pilot))["Quality"] == f"Highest quality to play, now {name}"


@pytest.mark.anyio
async def test_a_theme_chosen_in_the_palette_is_saved():
    app = make_app()
    async with app.run_test() as pilot:
        await pilot.press("ctrl+p")
        await choose(pilot, "Theme")
        await choose(pilot, "textual-light")

        await until(pilot, lambda: Settings.load().theme == "textual-light")
        assert app.theme == "textual-light"


@pytest.mark.anyio
async def test_falling_back_to_nord_does_not_change_the_saved_settings():
    Settings(theme="from-a-newer-version").save()

    async with make_app().run_test() as pilot:
        await pilot.pause()

    assert Settings.load().theme == "from-a-newer-version"


@pytest.mark.anyio
async def test_the_palette_opens_the_keys():
    app = make_app()
    async with app.run_test() as pilot:
        await pilot.press("ctrl+p")
        await choose(pilot, "Keys")

        await until(pilot, lambda: isinstance(app.screen, tui.KeysScreen))


@pytest.mark.anyio
async def test_notifications_are_literal_text():
    app = make_app()
    async with app.run_test(notifications=True) as pilot:
        app.notify("[Oshi no Ko] is out [/]")
        app.screen.notify("[b]bold[/b]", title="[red]")  # widgets ask for markup by default
        app.screen.notify("[@click=quit]a[/]", markup=True)
        app.notify("two\nlines\x1b]52;c;ZXZpbA==\x07")
        await until(pilot, lambda: len(toasts(app)) == 4)

        assert toasts(app) == [
            "[Oshi no Ko] is out [/]",
            "[red]\n[b]bold[/b]",
            "[@click=quit]a[/]",
            "two\nlines]52;c;ZXZpbA==",
        ]


@pytest.mark.anyio
async def test_a_message_that_another_one_already_contains_is_not_shown():
    app = make_app()
    async with app.run_test(notifications=True) as pilot:
        app.notify("Could not reach it. Your progress is saved.")
        app.notify("Could not reach it.")
        app.notify("Frieren, 1 of 280")
        app.notify("Frieren, 1 of 28")  # says something else, although it starts like that one
        await until(pilot, lambda: len(toasts(app)) >= 3)
        await pilot.pause()

        assert toasts(app) == [
            "Could not reach it. Your progress is saved.",
            "Frieren, 1 of 280",
            "Frieren, 1 of 28",
        ]


@pytest.mark.anyio
async def test_a_window_hides_the_notifications_of_the_screen_below():
    """Every screen shows them itself, and the lower ones would be seen between the upper ones."""
    app = make_app()
    async with app.run_test(notifications=True) as pilot:
        below = app.screen

        def seen(screen):
            return [toast.visible for toast in screen.query(Toast)]

        app.notify("A message\nof several\nlines")
        await until(pilot, lambda: seen(below) == [True])

        await pilot.press("a")
        await until(pilot, lambda: app.screen is not below and seen(app.screen) == [True])
        await until(pilot, lambda: seen(below) == [False])

        await pilot.press("escape")
        await until(pilot, lambda: app.screen is below and seen(below) == [True])


@pytest.mark.anyio
async def test_notifications_leave_the_line_of_the_playback_bar_free():
    app = make_app()
    async with app.run_test(notifications=True) as pilot:

        def rows_below():
            shown = app.screen.query(Toast)
            return app.size.height - shown.last().region.bottom if shown else None

        app.notify("Sent later.")
        await until(pilot, lambda: rows_below() == 1)  # the footer

        app.playback.start()
        await until(pilot, lambda: rows_below() == 2)  # the bar and the footer

        app.open_title(FRIEREN)  # every screen shows the notifications anew
        await until(pilot, lambda: rows_below() == 2)

        app.playback.stop()  # and the screen below hears of it too
        await until(pilot, lambda: rows_below() == 1)
        app.pop_screen()
        await until(pilot, lambda: rows_below() == 1)

        app.open_title(FRIEREN)
        await pilot.pause()
        app.playback.start()
        await pilot.pause()
        app.pop_screen()
        await until(pilot, lambda: rows_below() == 2)


@pytest.mark.parametrize("key", ["a", "question_mark", "ctrl+p"])
@pytest.mark.parametrize("first", ["the window", "the player"])
@pytest.mark.anyio
async def test_notifications_over_a_window_leave_the_line_of_the_playback_bar_free(key, first):
    app = make_app()
    async with app.run_test(notifications=True) as pilot:
        below = app.screen

        def rows_below():
            shown = app.screen.query(Toast)
            return app.size.height - shown.last().region.bottom if shown else None

        app.notify("Sent later.")
        if first == "the player":
            app.playback.start()
        await pilot.press(key)
        await until(pilot, lambda: app.screen is not below)
        if first == "the window":
            await until(pilot, lambda: rows_below() == 1)
            app.playback.start()

        await until(pilot, lambda: rows_below() == 2)  # the bar and the footer below the window

        app.playback.stop()
        await until(pilot, lambda: rows_below() == 1)


@pytest.mark.anyio
async def test_a_notification_that_is_on_the_screen_is_not_shown_again():
    app = make_app()
    async with app.run_test(notifications=True) as pilot:
        for _ in range(3):
            app.notify("Sent later.", severity="warning")
            app.screen.notify("Sent later.")
        app.notify("Sent later.", title="MyAnimeList")
        await until(pilot, lambda: len(toasts(app)) >= 2)
        await pilot.pause()

        assert toasts(app) == ["Sent later.", "MyAnimeList\nSent later."]


@pytest.mark.anyio
async def test_a_notification_that_is_gone_can_come_again():
    app = make_app()
    async with app.run_test(notifications=True) as pilot:
        app.notify("Sent later.")
        await until(pilot, lambda: toasts(app))
        app.screen.query_one(Toast)._expire()  # what a click does, and the end of its time
        await until(pilot, lambda: not toasts(app))

        app.notify("Sent later.")

        await until(pilot, lambda: toasts(app) == ["Sent later."])


@pytest.mark.parametrize("window", [False, True], ids=["", "a window opened meanwhile"])
@pytest.mark.anyio
async def test_the_screen_is_laid_out_anew_after_a_notification_has_gone(window, monkeypatch):
    """Textual can leave it painted, which only a real terminal shows."""
    monkeypatch.setattr(tui.AnimeApp, "NOTIFICATION_TIMEOUT", 0.5)
    asked = []  # screens that were asked for a new layout when nothing was left to show
    refresh = Screen.refresh

    def watched(screen, *regions, **options):
        if options.get("layout") and not screen.app._notifications:
            asked.append(screen)
        return refresh(screen, *regions, **options)

    monkeypatch.setattr(Screen, "refresh", watched)
    app = make_app()
    async with app.run_test(notifications=True) as pilot:
        app.notify("Sent later.")
        await until(pilot, lambda: toasts(app))
        asked.clear()
        if window:
            await pilot.press("a")

        await until(pilot, lambda: app.screen in asked)


@pytest.mark.anyio
async def test_errors_stay_longer_than_other_messages(monkeypatch):
    monkeypatch.setattr(tui.AnimeApp, "NOTIFICATION_TIMEOUT", App.NOTIFICATION_TIMEOUT)
    app = make_app()
    async with app.run_test(notifications=True) as pilot:
        app.notify("Done.")
        app.notify("Careful.", severity="warning")
        app.notify("It failed.", severity="error")
        app.screen.notify("A widget failed.", severity="error")  # like the screens do
        app.notify("Briefly.", severity="error", timeout=2)
        await until(pilot, lambda: len(app._notifications) == 5)

        assert {news.message: news.timeout for news in app._notifications} == {
            "Done.": 5,
            "Careful.": 5,
            "It failed.": 10,
            "A widget failed.": 10,
            "Briefly.": 2,
        }


@pytest.mark.anyio
async def test_ctrl_c_says_how_to_quit_without_markup():
    app = make_app()
    async with app.run_test(notifications=True) as pilot:
        await pilot.press("ctrl+c")
        await until(pilot, lambda: toasts(app))

        assert toasts(app) == ["Do you want to quit?\nPress q to quit, or ctrl+q while typing."]


@pytest.mark.anyio
async def test_the_backend_reports_from_its_threads_without_waiting():
    app = make_app()
    async with app.run_test(notifications=True) as pilot:
        # The interface's thread is waiting here, so anything that waits for it would be stuck.
        thread = threading.Thread(
            target=app.backend.report, args=["  MyAnimeList: Frieren"], daemon=True
        )
        thread.start()
        thread.join(WAIT)
        assert not thread.is_alive()

        await until(pilot, lambda: toasts(app) == ["MyAnimeList: Frieren"])


@pytest.mark.anyio
async def test_news_after_the_interface_has_ended_go_nowhere_silently(capfd):
    app = make_app()
    async with app.run_test():
        pass
    raised = []

    def report():
        try:
            app.backend.report("too late")
            background.hand_over(app, raised.append, "called")
        except BaseException as error:
            raised.append(error)

    thread = threading.Thread(target=report)
    thread.start()
    thread.join(WAIT)

    assert raised == []
    assert capfd.readouterr() == ("", "")


@pytest.fixture
def ending(monkeypatch):
    """Replace what run() opens and what it does for the end of the program."""
    seen = {}

    class Provider:
        def close(self):
            seen["provider closed"] = True

    class App(tui.AnimeApp):
        def __init__(self, history, provider):
            super().__init__(history, provider)
            seen["app"] = self

    monkeypatch.setenv("TERM", "xterm-256color")  # run() looks at it, wherever the tests are run
    monkeypatch.setattr(tui, "default_provider", Provider)
    monkeypatch.setattr(tui, "AnimeApp", App)
    monkeypatch.setattr(background, "leave_behind", lambda: seen.setdefault("left behind", True))
    return seen


def drive(monkeypatch, app_class, keys):
    """Let run() show nothing and press these keys."""
    original = app_class.run

    async def press(pilot):
        await pilot.press(*keys)

    monkeypatch.setattr(
        app_class, "run", lambda app: original(app, headless=True, auto_pilot=press)
    )


def signal_during_run(monkeypatch, app_class):
    """Let run() show nothing and get a SIGTERM. Returns a list for signals that got past it.

    A test catches those with handlers of its own, and they end the program with a key.
    """
    original = app_class.run
    missed = []

    async def terminate(pilot):
        signal.raise_signal(signal.SIGTERM)
        if missed:  # or the test would never end
            await pilot.press("q")

    monkeypatch.setattr(
        app_class, "run", lambda app: original(app, headless=True, auto_pilot=terminate)
    )
    return missed


def test_run_closes_the_player_and_the_backend_which_closes_the_provider(ending, monkeypatch):
    drive(monkeypatch, tui.AnimeApp, ["q"])

    assert tui.run(None) == 0

    app = ending["app"]
    assert (app.playback.closed, app.backend.closed) == (1, 1)
    assert "provider closed" not in ending
    assert ending["left behind"]


def unset(monkeypatch, name):
    """Take a variable away, also one that run() sets afterwards is gone when the test is over."""
    monkeypatch.setenv(name, "")
    monkeypatch.delenv(name)


@pytest.mark.parametrize(
    ("term", "before", "after", "colours"),
    [
        ("xterm-kitty", None, "truecolor", "truecolor"),  # over ssh, which passes only TERM on
        ("xterm-ghostty", None, "truecolor", "truecolor"),
        ("xterm-kitty", "24bit", "24bit", "truecolor"),
        ("xterm-kitty", "", "", "256"),  # somebody has emptied it on purpose
        ("xterm-256color", None, None, "256"),
        ("tmux-256color", None, None, "256"),
    ],
)
def test_run_takes_kitty_and_ghostty_to_have_true_colours(
    ending, monkeypatch, term, before, after, colours
):
    monkeypatch.setenv("TERM", term)
    unset(monkeypatch, "COLORTERM")
    if before is not None:
        monkeypatch.setenv("COLORTERM", before)
    unset(monkeypatch, "NO_COLOR")
    drive(monkeypatch, tui.AnimeApp, ["q"])

    assert tui.run(None) == 0

    assert os.environ.get("COLORTERM") == after
    assert ending["app"].console.color_system == colours  # it was set before the app was made
    assert not ending["app"].no_color


def test_no_color_means_the_same_in_kitty(ending, monkeypatch):
    monkeypatch.setenv("TERM", "xterm-kitty")
    unset(monkeypatch, "COLORTERM")
    monkeypatch.setenv("NO_COLOR", "1")
    drive(monkeypatch, tui.AnimeApp, ["q"])

    assert tui.run(None) == 0

    assert ending["app"].no_color
    assert os.environ["NO_COLOR"] == "1"


def test_run_puts_the_signal_handlers_back_and_leaves_no_alarm(ending, monkeypatch):
    """What runs after it, like a renewal of the login, may take longer than the alarm."""
    missed = signal_during_run(monkeypatch, tui.AnimeApp)

    def before(signum, frame):
        missed.append(signum)

    replaced = {each: signal.signal(each, before) for each in (signal.SIGTERM, signal.SIGHUP)}
    try:
        status = tui.run(None)

        assert (status, missed) == (0, [])
        assert [signal.getsignal(each) for each in replaced] == [before, before]
        assert signal.alarm(0) == 0
    finally:
        for signum, handler in replaced.items():
            signal.signal(signum, handler)


def test_a_signal_that_arrives_while_one_is_handled_does_nothing(ending, monkeypatch):
    """A closed window can send two, and the Event that stops the player cannot take that."""
    stops = []

    def let_go(self):
        stops.append(self)
        if len(stops) == 1:
            signal.raise_signal(signal.SIGHUP)  # it can come at any moment

    monkeypatch.setattr(Playback, "let_go", let_go)
    missed = signal_during_run(monkeypatch, tui.AnimeApp)
    replaced = signal.signal(signal.SIGHUP, lambda *_: missed.append("SIGHUP"))
    term = signal.signal(signal.SIGTERM, lambda signum, frame: missed.append(signum))
    try:
        assert tui.run(None) == 0

        assert (len(stops), missed) == (1, [])
    finally:
        signal.signal(signal.SIGHUP, replaced)
        signal.signal(signal.SIGTERM, term)


def test_run_cleans_up_after_a_crash_and_returns_1(ending, monkeypatch, capsys):
    def crash(self):
        token = "".join(["hush", "-hush"])  # stands for a login that is in a local variable
        raise ZeroDivisionError(f"a bug, {len(token)}")

    monkeypatch.setattr(Home, "on_mount", crash, raising=False)
    drive(monkeypatch, tui.AnimeApp, [])

    assert tui.run(None) == 1

    app = ending["app"]
    assert (app.playback.closed, app.backend.closed) == (1, 1)
    shown = capsys.readouterr().err
    assert "ZeroDivisionError" in shown
    assert "hush-hush" not in shown


def test_the_backend_is_closed_even_if_the_player_cannot_be(ending, monkeypatch):
    def fail(self):
        raise OSError("no player")

    monkeypatch.setattr(Playback, "close", fail)
    drive(monkeypatch, tui.AnimeApp, ["q"])

    with pytest.raises(OSError):
        tui.run(None)

    assert ending["app"].backend.closed == 1


PROGRAM = """
import logging, sys, threading, time, warnings
from pathlib import Path

from textual.screen import Screen
from textual.signal import Signal

from anime_cli import cli
from anime_cli.threads import DaemonPool
from anime_cli.tui import app as tui


hanging, gone, talked = threading.Event(), threading.Event(), threading.Event()


def request():
    hanging.set()
    time.sleep(60)


class Backend:
    def __init__(self, history, provider, report):
        self.report = report

    def load_list(self):
        threading.Thread(target=self.chatter, daemon=True).start()
        DaemonPool(2).submit(request)  # like the one with which the site's servers are tried
        time.sleep(60)

    def chatter(self):
        assert gone.wait(30)
        print("noise")
        warnings.warn("noise")
        logging.getLogger("late").warning("noise")
        self.report("news")
        broken = threading.Thread(target=lambda: 1 / 0)
        broken.start()
        broken.join()
        talked.set()

    def close(self):
        gone.set()  # the interface has ended
        assert talked.wait(30)
        Path(sys.argv[1]).touch()


class Playback:
    def __init__(self, app, backend, settings):
        self.playing = None
        self.changed, self.ended = Signal(app, "changed"), Signal(app, "ended")

    def close(self):
        pass


class Provider:
    pass


async def quit_while_it_hangs(pilot):
    while not hanging.is_set():
        await pilot.pause(0.01)
    await pilot.press("q")


run = tui.AnimeApp.run
tui.AnimeApp.run = lambda app: run(app, headless=True, auto_pilot=quit_while_it_hangs)
tui.AnimeApp.MODES = {"home": Screen}
tui.Backend, tui.Playback, tui.default_provider = Backend, Playback, Provider
cli._is_terminal = lambda stream: True
sys.exit(cli.main([]))
"""


def environment(**more):
    """The environment of this test, with the package on the path as it is here."""
    package = str(Path(tui.__file__).parents[2])
    path = os.pathsep.join(filter(None, [package, os.environ.get("PYTHONPATH")]))
    return {**os.environ, "PYTHONPATH": path, **more}


def test_quitting_does_not_wait_for_the_network_and_leaves_the_terminal_alone(tmp_path):
    program = tmp_path / "program.py"
    program.write_text(PROGRAM)
    closed = tmp_path / "closed"

    result = subprocess.run(
        [sys.executable, str(program), str(closed)],
        capture_output=True,
        text=True,
        timeout=50,  # the work and the pool that it started sleep for 60
        env=environment(PYTHONWARNINGS="always"),
    )

    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    assert closed.exists()  # it did run to the end


EVERY_COMMAND = """
import sys

sys.path.insert(0, sys.argv[1])
from fakes import FakeMal, FakeSite

from anime_cli import cli

mal = FakeMal()
mal.logged_in = True
cli.default_provider = FakeSite
cli.connect = lambda: mal
cli.open_account = mal.open_account
cli.is_logged_in = lambda: True
cli.log_in = cli.log_out = lambda: None
cli.choose = lambda *args, **kwargs: None
for command in ("search frieren", "continue", "new", "season", "list", "history", "login", "sync"):
    assert cli.main(command.split()) == 0, command
assert cli.main(["logout"]) == cli.main([]) == 0
sys.exit(" ".join(name for name in sys.modules if name.split(".")[0] == "textual") or 0)
"""


def test_the_commands_do_not_import_textual():
    """It is slow to import."""
    result = subprocess.run(
        [sys.executable, "-c", EVERY_COMMAND, str(Path(__file__).parent)],
        capture_output=True,
        text=True,
        timeout=60,
        env=environment(),
    )

    assert result.returncode == 0, result.stderr
