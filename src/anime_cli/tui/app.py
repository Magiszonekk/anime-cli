"""The full-screen interface.

A screen or widget that uses what is on AnimeApp says that its app is one::

    from typing import TYPE_CHECKING

    if TYPE_CHECKING:
        from anime_cli.tui.app import AnimeApp

    class HomeScreen(Screen[None]):
        app: "AnimeApp"

The import is for type checkers only. This module imports the screens, so importing it back while
the program runs would go in a circle. The annotation changes nothing then, ``self.app`` stays
Textual's property.

Names and texts from a site can hold control characters, which Textual passes on to the terminal.
Show them through ``text.printable``, and never as markup. notify() does both by itself.

The keys x, a, q and ? work on every screen, so screens do not use them. Give your own bindings a
description, also those with show=False: the view under ? only lists keys that have one.
"""

import os
import signal
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from functools import partial

from rich.traceback import Traceback
from textual.app import App, ComposeResult, SystemCommand
from textual.binding import Binding
from textual.containers import Grid, VerticalScroll
from textual.content import Content
from textual.dom import DOMNode
from textual.notifications import Notify, SeverityLevel
from textual.screen import ModalScreen, Screen
from textual.signal import Signal
from textual.widget import Widget
from textual.widgets import DataTable, Label, Static

from anime_cli.history import History
from anime_cli.models import Anime, Audio
from anime_cli.providers import Provider, default_provider
from anime_cli.text import printable
from anime_cli.tui import background, pictures
from anime_cli.tui.account import AccountScreen
from anime_cli.tui.backend import Access, Backend, explain
from anime_cli.tui.home import HomeScreen
from anime_cli.tui.playback import Ended, Playback, Playing
from anime_cli.tui.settings import Settings
from anime_cli.tui.title import TitleScreen

# What the palette offers and the Settings.max_height it stands for.
QUALITIES = {"Best": None, "1080p": 1080, "720p": 720, "480p": 480, "360p": 360}
# Do nothing on a screen with only one widget to focus.
FOCUS_MOVES = {"app.focus_next", "app.focus_previous"}
# Seconds that the program gets to end after a signal, before it is ended the hard way.
SIGNAL_TIMEOUT = 5
ERROR_TIMEOUT = 10.0  # seconds that an error stays, the usual time is too short to read one


class AnimeApp(App[None]):
    """Holds what all screens share."""

    TITLE = "anime-cli"
    # Not get_default_screen(), which would leave the CSS of HomeScreen unused.
    MODES = {"home": HomeScreen}
    DEFAULT_MODE = "home"
    # The class that every screen has from this width on. Wide ones have room for About.
    HORIZONTAL_BREAKPOINTS = [(0, "-narrow"), (110, "-wide")]
    # Keys for all screens, so screens should not use them for anything else. Priority makes them
    # work in windows like AccountScreen too, and a focused input still gets what is typed.
    BINDINGS = [
        Binding("x", "stop_player", "Stop", tooltip="Stop the player", priority=True),
        Binding("a", "account", "Account", tooltip="MyAnimeList account", priority=True),
        Binding(
            "question_mark",
            "toggle_keys",
            "Keys",
            key_display="?",
            tooltip="Show or hide the keys",
            priority=True,
        ),
        Binding("q", "quit", "Quit", show=False, priority=True),
    ]
    # The footer: one column less for each key, and the palette is only in the list of keys. So
    # those of a screen fit beside the ones above in 80 columns, also with a filter on while an
    # episode is playing. The palette: dim text is hard to read on the terminal's own colours.
    CSS = """
    FooterKey {
        .footer-key--key { padding: 0; }
        .footer-key--description { padding: 0 1; }
        &.-command-palette { display: none; }
    }
    .-covered Toast { visibility: hidden; }  /* see _screen_changed() */
    Toast.-error { max-width: 100%; }  /* half of 80 columns would break an address in two */
    CommandPalette:ansi > .command-palette--help-text {
        text-style: not dim not bold;
    }
    """

    backend: Backend
    playback: Playback
    settings: Settings
    # The user's titles or the access to MyAnimeList may be different now. Published after the
    # list was loaded, after an episode was played and after the account has changed.
    titles_changed: Signal[None]

    def __init__(self, history: History, provider: Provider) -> None:
        super().__init__()
        self.titles_changed = Signal(self, "titles_changed")
        self._list_job: background.Job | None = None
        self._playing = False
        self._is_up = False  # whether the first screen has been shown
        self._asked_to_leave = False
        self.settings = Settings.load()
        # The backend reports from worker threads, also from ones that outlive the interface.
        report = partial(background.hand_over, self, self.notify)
        self.backend = Backend(history, provider, report)
        self.playback = Playback(self, self.backend, self.settings)
        known = self.settings.theme in self.available_themes
        self.theme = self.settings.theme if known else Settings().theme

    def on_mount(self) -> None:
        self.playback.changed.subscribe(self, self._playback_changed)
        self.playback.ended.subscribe(self, self._episode_ended)
        self.watch(self, "theme", self._theme_chosen, init=False)
        self.screen_change_signal.subscribe(self, self._screen_changed)
        self.watch(self, "app_focus", self._focus_changed, init=False)
        self.load_list()

    def on_ready(self) -> None:
        self._is_up = True
        if self._asked_to_leave:
            self.exit()

    def leave(self) -> None:
        """Exit, or as soon as that is possible.

        Textual fails with a traceback when it is told to while it builds its first screen.
        """
        self._asked_to_leave = True
        if self._is_up:
            self.exit()

    @property
    def list_loading(self) -> bool:
        """Whether the user's MyAnimeList list is on its way."""
        return self._list_job is not None

    def load_list(self) -> None:
        """Fetch the user's MyAnimeList list in the background."""
        if self._list_job is None:
            self._list_job = background.run(
                self, self.backend.load_list, self._list_loaded, self._list_failed
            )

    def account_changed(self) -> None:
        """Start using the Client ID and the login that are saved now, after one has changed."""
        self.backend.reconnect()
        self._load_list_anew()
        self.titles_changed.publish(None)  # at once, what came from the old account is gone

    def _load_list_anew(self) -> None:
        """Fetch the list, and drop what a running fetch brings, it can be out of date."""
        if self._list_job is not None:
            self._list_job.cancel()
            self._list_job = None
        self.load_list()

    def open_title(self, anime: Anime, audio: Audio = Audio.SUB) -> None:
        """Show the screen of a title."""
        self.push_screen(TitleScreen(anime, audio))

    def notify(
        self,
        message: str,
        *,
        title: str = "",
        severity: SeverityLevel = "information",
        timeout: float | None = None,
        markup: bool = False,
    ) -> None:
        """Show a message as literal text, unless the screen still says the same.

        ``markup`` is ignored: a title like "[Oshi no Ko]" would be read as a tag, and widgets
        ask for markup without being told to. Can be called from any thread.
        """
        if timeout is None and severity == "error":
            timeout = max(ERROR_TIMEOUT, self.NOTIFICATION_TIMEOUT)  # never less than others
        super().notify(
            "\n".join(map(printable, message.splitlines())),
            title=printable(title),
            severity=severity,
            timeout=timeout,
            markup=False,
        )

    def on_notify(self, event: Notify) -> None:
        # Nor one that is the beginning of another. Without a connection, sending an episode fails
        # and so does loading the list after it, and the first message says more.
        new = event.notification
        if any(
            shown.title == new.title and f"{shown.message} ".startswith(f"{new.message} ")
            for shown in self._notifications
        ):
            event.prevent_default()  # which would add it
        else:
            # Textual can leave a notification that is gone on the screen: asking for the size
            # of a widget works out the new layout, and then the refresh finds no difference.
            self.set_timer(new.timeout + 0.2, lambda: self.screen.refresh(layout=True))

    def get_system_commands(self, screen: Screen) -> Iterable[SystemCommand]:
        """What the palette offers, instead of Textual's own choice."""
        height = self.settings.max_height
        quality = f"{height}p" if height else "Best"
        yield SystemCommand("Theme", "Change the colours", self.action_change_theme)
        yield SystemCommand(
            "Quality", f"Highest quality to play, now {quality}", self.action_choose_quality
        )
        yield SystemCommand("Keys", "Show or hide all keys", self.action_toggle_keys)
        yield SystemCommand("Quit", "Close the player and leave", self.action_quit)

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action == "stop_player":
            return self.playback.playing is not None
        return True

    def action_stop_player(self) -> None:
        self.playback.stop()

    def action_account(self) -> None:
        if isinstance(self.screen, KeysScreen):
            self.pop_screen()
        if not any(isinstance(screen, AccountScreen) for screen in self.screen_stack):
            self.push_screen(AccountScreen())

    def action_toggle_keys(self) -> None:
        if isinstance(self.screen, KeysScreen):
            self.pop_screen()
        else:
            self.push_screen(KeysScreen(self._keys_of(self.screen), self._keys_of_all()))

    def action_choose_quality(self) -> None:
        current = self.settings.max_height
        self.search_commands(
            [
                (
                    name,
                    partial(self._set_quality, height),
                    "Current setting" if height == current else None,
                )
                for name, height in QUALITIES.items()
            ],
            placeholder="Highest quality, if there is a choice…",
        )

    def _fatal_error(self) -> None:
        # Textual's own report also shows the local variables, which can hold the user's login.
        self.bell()
        self.panic(Traceback(width=None))

    def action_help_quit(self) -> None:
        # What Textual says on ctrl+c is written with markup.
        self.notify("Press q to quit, or ctrl+q while typing.", title="Do you want to quit?")

    def _keys_of(self, screen: Screen) -> list[tuple[str, str]]:
        """Return what works on a screen and its focused widget, apart from the keys for all."""
        # Textual has no public way to ask for all of this, its active_bindings stops at the
        # first widget that names a key, even if that one then passes the key on.
        chain = [
            (node, key, binding)
            for node, bindings in screen._modal_binding_chain
            if node is not self
            for key, binding in bindings
        ]
        chain.sort(key=lambda item: not item[2].priority)  # keys with priority are tried first
        actions: dict[tuple[DOMNode, str], list[Binding]] = {}
        taken: set[str] = set()
        for node, key, binding in chain:
            if key in taken or binding.system or binding.action == "screen.copy_text":
                continue
            if _scrolls_nothing(node, binding.action):
                continue
            if binding.action in FOCUS_MOVES and len(screen.focus_chain) < 2:
                continue
            if self._check_action_state(binding.action, node) is False:
                continue
            taken.add(key)
            actions.setdefault((node, binding.action), []).append(binding)
        entries = []
        for bindings in actions.values():
            if text := next((b.description for b in bindings if b.description), None):
                keys = dict.fromkeys(map(self.get_key_display, bindings))
                entries.append((" ".join(keys), text))
        return entries

    def _keys_of_all(self) -> list[tuple[str, str]]:
        # The last two are Textual's: the way to quit while typing, and the palette.
        palette = Binding(self.COMMAND_PALETTE_BINDING, "command_palette", "Theme and quality")
        entries: dict[str, tuple[list[str], str]] = {}
        for binding in [*self.BINDINGS, Binding("ctrl+q", "quit"), palette]:
            text = binding.tooltip or binding.description
            keys, _ = entries.setdefault(binding.action, ([], text))
            keys.append(self.get_key_display(binding))
        return [(" ".join(keys), text) for keys, text in entries.values()]

    def _set_quality(self, height: int | None) -> None:
        self.settings.max_height = height
        self.settings.save()

    def _theme_chosen(self, theme: str) -> None:
        self.settings.theme = theme
        self.settings.save()

    def _list_loaded(self, _: None) -> None:
        self._list_job = None
        self.titles_changed.publish(None)

    def _list_failed(self, error: Exception) -> None:
        self.notify(explain(error), severity="error")
        self._list_loaded(None)

    def _screen_changed(self, _: Screen) -> None:
        # Every screen shows the notifications itself. Under a window, those of the screen below
        # would be seen in the gaps between the ones on top.
        for screen in self.screen_stack:
            screen.set_class(screen is not self.screen, "-covered")
            # A window has no bar of its own, but its notifications must not cover the one below.
            if isinstance(screen, ModalScreen):
                screen.set_class(self.playback.playing is not None, "-playback")

    def _playback_changed(self, playing: Playing | None) -> None:
        # Published a few times a second, only the start and the end matter here.
        if (playing is not None) != self._playing:
            self._playing = playing is not None
            self._screen_changed(self.screen)
            self._refresh_footers()

    def _focus_changed(self, focused: bool) -> None:
        # A footer takes no news while the terminal is not selected, and Textual then asks only
        # the screen on top to say it again.
        if focused:
            self._refresh_footers()

    def _refresh_footers(self) -> None:
        for screen in self.screen_stack:  # refresh_bindings() misses those under a window
            screen.refresh_bindings()

    def _episode_ended(self, ended: Ended) -> None:
        self.titles_changed.publish(None)
        finished = ended.progress is not None and ended.progress.finished
        if finished and self.backend.access is Access.ACCOUNT:
            self._load_list_anew()  # it has a new count, which the screens show


def _scrolls_nothing(node: DOMNode, action: str) -> bool:
    """Whether Textual passes the key on, because there is nothing to scroll that way."""
    if isinstance(node, DataTable) and action in ("cursor_left", "cursor_right"):
        # A table that selects rows has no cursor to move sideways, it only scrolls.
        if node.cursor_type in ("cell", "column") and node.show_cursor:
            return False
        action = action.replace("cursor", "scroll")
    name = f"action_{action.partition('(')[0]}"
    if not action.startswith(("scroll_", "page_")) or not isinstance(node, Widget):
        return False
    if getattr(type(node), name, None) is not getattr(Widget, name, None):
        return False  # the widget's own action, like page down in a list
    sideways, vertical = node.allow_horizontal_scroll, node.allow_vertical_scroll
    if action.endswith(("left", "right")):
        return not sideways
    if action.endswith(("up", "down")):
        return not vertical
    return not (sideways or vertical)  # home and end


# Of the 76 columns of KeysScreen: without border, padding, scrollbar and the gap, halved.
HALF = 34


class KeysScreen(ModalScreen[None]):
    """All keys that work, also those that the footer does not show.

    First the described bindings of the focused widget and the screen, then those that work
    everywhere. Textual has a panel for this, but in 80x24 a large part of it is below the edge
    and it cannot be scrolled with the keyboard.
    """

    BINDINGS = [Binding("escape", "dismiss", "Close")]
    DEFAULT_CSS = """
    KeysScreen {
        align: center middle;
    }
    KeysScreen > VerticalScroll {
        width: 76;
        max-width: 100%;
        height: auto;
        max-height: 100%;
        padding: 0 1;
        background: $surface;
        border: round $primary;
        border-title-color: $text-primary;
        &:ansi { background: $background; }
    }
    KeysScreen Label {
        color: $text-primary;
        text-style: bold;
    }
    KeysScreen Grid {
        grid-rows: 1;
        grid-gutter: 0 2;
        height: auto;
    }
    KeysScreen Grid.-halves {
        grid-size: 2;
    }
    KeysScreen Static {
        text-wrap: nowrap;
        text-overflow: ellipsis;
    }
    """

    def __init__(self, here: list[tuple[str, str]], everywhere: list[tuple[str, str]]) -> None:
        super().__init__()
        self.sections = {"Here": here, "Everywhere": everywhere}

    def compose(self) -> ComposeResult:
        width = max(len(keys) for entries in self.sections.values() for keys, _ in entries)
        with VerticalScroll() as box:
            box.border_title = "Keys"
            box.border_subtitle = "esc or ? to close"
            for heading, entries in self.sections.items():
                if not entries:
                    continue
                yield Label(heading)
                # Two columns, unless a text would be cut off in one of them.
                longest = width + 1 + max(len(text) for _, text in entries)
                with Grid(classes="-halves" if longest <= HALF else ""):
                    for keys, text in entries:
                        key = (f"{keys:>{width}}", "bold $text-accent")
                        yield Static(Content.assemble(key, " ", text))


def run(history: History) -> int:
    """Run the interface until the user quits, and return the exit status of the program.

    It is meant to be the last thing the program does: work that is left in the background is
    kept quiet, and ending the program does not wait for it.
    """
    background.leave_behind()
    # ssh passes TERM on, but not COLORTERM, and without it Textual makes do with 256 colours. That
    # spoils the theme, and no real picture can be shown: its number is said with a colour.
    if pictures.supported(os.environ):
        os.environ.setdefault("COLORTERM", "truecolor")
    # The backend closes the provider, and not under a request that is still running.
    app = AnimeApp(history, default_provider())
    with _ended_by_signals(app):
        try:
            app.run()
        finally:
            try:
                app.playback.close()
            finally:
                app.backend.close()
    return app.return_code or 0


@contextmanager
def _ended_by_signals(app: AnimeApp) -> Iterator[None]:
    """Let SIGTERM, and the SIGHUP of a closed terminal window, end the program like q does."""

    signalled = False

    def leave(signum: int, frame: object) -> None:
        nonlocal signalled
        # A closed window can send SIGHUP twice. The second one must not interrupt the first
        # while it sets an Event, it would wait for itself for ever.
        if signalled:
            return
        signalled = True
        # A terminal that takes no more output blocks the interface for good.
        signal.alarm(SIGNAL_TIMEOUT)
        app.playback.let_go()  # at once, also while the interface is stuck
        if app._loop is None:  # not running yet
            app.leave()
        else:  # it may be asleep, and nothing else here is sure to wake it
            app._loop.call_soon_threadsafe(app.leave)

    replaced = {each: signal.signal(each, leave) for each in (signal.SIGTERM, signal.SIGHUP)}
    try:
        yield
    finally:
        signal.alarm(0)  # what still runs after this may take longer
        for signum, handler in replaced.items():
            signal.signal(signum, handler)
