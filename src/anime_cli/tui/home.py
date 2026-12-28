"""The main screen: the user's titles, new episodes, seasons, lists and the search.

What each tab shows is in home_panes. This is the frame around them: which tab is shown, the
keys, the focus and the description beside the list.
"""

import asyncio
from datetime import date
from typing import TYPE_CHECKING

from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import Screen
from textual.widget import Widget
from textual.widgets import Footer, Input, Static

from anime_cli.describe import describe_upcoming
from anime_cli.mal import Airing
from anime_cli.models import Anime, Audio
from anime_cli.tui.about import About
from anime_cli.tui.backend import Access
from anime_cli.tui.browser import Browser
from anime_cli.tui.home_bars import Choices, TabBar
from anime_cli.tui.home_panes import (
    Item,
    ListsPane,
    NewPane,
    Pane,
    SearchPane,
    SeasonPane,
    UnfinishedPane,
    lost_access,
)
from anime_cli.tui.playback import PlaybackBar, Playing, same_title

if TYPE_CHECKING:
    from anime_cli.tui.app import AnimeApp


class _SearchField(Input):
    BINDINGS = [
        Binding("enter", "submit", "Search", key_display="enter"),
        Binding("escape", "screen.leave_search", "Back"),
        Binding("down", "screen.to_results", "Go to the results", show=False),
    ]


class HomeScreen(Screen[None]):
    app: "AnimeApp"

    AUTO_FOCUS = ""  # the tab that is shown decides what has the focus
    BINDINGS = [
        Binding("p", "play", "Play"),
        Binding("r", "reload", "Refresh"),
        Binding("1", "tab(0)", "Unfinished", show=False),
        Binding("2", "tab(1)", "New", show=False),
        Binding("3", "tab(2)", "Season", show=False),
        Binding("4", "tab(3)", "Lists", show=False),
        Binding("5", "tab(4)", "Search", show=False),
        # These replace the ones of Screen, which move the focus.
        Binding("tab", "next_tab(1)", "Next tab", show=False),
        Binding("shift+tab", "next_tab(-1)", "Previous tab", show=False),
        Binding("left", "step(-1)", "Previous season or list", show=False),
        Binding("right", "step(1)", "Next season or list", show=False),
        Binding("J", "scroll_about(1)", "Scroll description down", show=False),
        Binding("K", "scroll_about(-1)", "Scroll description up", show=False),
        Binding("escape", "to_field", "Back to search field", show=False),
    ]
    CSS = """
    #search-bar {
        height: 1;
        background: $surface;

        & > Static {
            width: 3;
            padding: 0 1;
            color: $primary;
        }
        & > Input {
            width: 1fr;
            background: transparent;
        }
    }
    #body {
        height: 1fr;
    }
    #lists {
        width: 2fr;
    }
    #about {
        display: none;
        width: 1fr;
        border-left: solid $foreground 20%;

        &:ansi { border-left: solid $foreground; }
    }
    HomeScreen.-wide #about {
        display: block;
    }
    """

    def __init__(self) -> None:
        super().__init__()
        self.list_loading = False  # the MyAnimeList list of the user is on its way
        self._access = Access.NOTHING  # as of the latest news about the titles
        self._unfinished = UnfinishedPane(self)
        self._new = NewPane(self)
        self._season = SeasonPane(self, date.today)  # not the date, it moves on
        self._lists = ListsPane(self)
        self._search = SearchPane(self)
        self._panes = (self._unfinished, self._new, self._season, self._lists, self._search)
        self._pane: Pane = self._unfinished  # the tab that is shown
        self._before_search: Pane = self._unfinished  # where esc in the search field goes back to
        self._playing: Anime | None = None  # what the lists mark
        self._field = _SearchField(
            placeholder="Search for a title", compact=True, select_on_focus=False, id="search"
        )
        self._about = About(id="about")
        self._tab_bar = TabBar([pane.name for pane in self._panes])
        self._choice_bar = Choices()

    def compose(self) -> ComposeResult:
        yield self._tab_bar
        yield self._choice_bar
        with Horizontal(id="search-bar"):
            yield Static(">")
            yield self._field
        with Horizontal(id="body"):
            with Vertical(id="lists"):
                for pane in self._panes:
                    yield pane.browser
            yield self._about
        yield PlaybackBar()
        yield Footer()

    async def mount_composed_widgets(self, widgets: list[Widget]) -> None:
        # With app.run() the first screen of a mode composes before it is on the stack, and an
        # Input mounted then crashes the program. After one turn of the loop it is there.
        await asyncio.sleep(0)
        await super().mount_composed_widgets(widgets)

    def on_mount(self) -> None:
        self.app.titles_changed.subscribe(self, self._titles_changed)
        self.app.playback.changed.subscribe(self, self._playback_changed)
        self.watch(self, "focused", self._focus_moved, init=False)
        self._access = self.app.backend.access
        self._show_account()
        if self._list_missing():
            self.load_list()  # the app asks for it at its start too, one request serves both
        for pane in self._panes:
            pane.update()
        self._show_tab(self._unfinished)

    def on_screen_resume(self) -> None:
        # Back from the account window: after a login the app may still be fetching the list.
        if self._access is not Access.ACCOUNT and self._list_missing():
            self.load_list()

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action == "step":
            return self._pane.choices() is not None
        if action == "to_field":
            return self._pane is self._search and not self.typing
        if action == "scroll_about":
            return self.has_class("-wide")
        return True

    # What the panes need

    @property
    def typing(self) -> bool:
        """Whether the search field has the focus."""
        return self.focused is self._field

    def updated(self, pane: Pane) -> None:
        """The list of a pane shows something else now."""
        if pane is self._pane:
            self._show_choices()  # the calendar can have moved them on
            self._describe()

    def load_list(self) -> None:
        backend = self.app.backend
        if backend.access is Access.ACCOUNT:
            self.list_loading = True
            self._unfinished.update()
            self._lists.update()
        # An outdated connection is no reason to complain, the load takes over what was saved.
        elif not backend.outdated and any(title.status for title in backend.titles()):
            self.app.notify(lost_access(backend.access), severity="error")
        self.app.load_list()

    def titles_loaded(self) -> None:
        """Show what a pane has found to be new in Backend.titles()."""
        self._show_account()
        for pane in (self._unfinished, self._new, self._lists):
            pane.update()

    def nothing_to_choose(self) -> None:
        """A search has ended without results, what comes next is typing."""
        if self._pane is self._search and not self.typing:
            self.action_to_field()

    # News

    def _titles_changed(self, _: None) -> None:
        self._access = self.app.backend.access
        self.list_loading = self.app.list_loading and self._access is Access.ACCOUNT
        self._show_account()
        for pane in self._panes:
            pane.titles_changed()
        self._pane.load_missing()  # what it lacked may be there to get now

    def _playback_changed(self, playing: Playing | None) -> None:
        # Published a few times a second, the lists only care about which title it is.
        anime = playing.anime if playing else None
        before, self._playing = self._playing, anime
        if (before is None and anime is None) or (before and anime and same_title(before, anime)):
            return
        for pane in self._panes:
            pane.update()

    # Keys and the mouse

    def action_tab(self, number: int) -> None:
        self._show_tab(self._panes[number])

    def action_next_tab(self, step: int) -> None:
        number = self._panes.index(self._pane) + step
        self._show_tab(self._panes[number % len(self._panes)])

    def action_step(self, step: int) -> None:
        self._pane.step(step)

    def action_reload(self) -> None:
        self._pane.reload()

    def action_play(self) -> None:
        if (item := self._item()) is None:
            return
        if item.mal and item.mal.airing is Airing.UPCOMING:
            self.app.notify(describe_upcoming(item.mal))
        else:
            self.app.playback.play_next(item.anime, self._audio(item))

    def action_scroll_about(self, direction: int) -> None:
        self._about.scroll_text(direction)

    def action_leave_search(self) -> None:
        self._show_tab(self._before_search)

    def action_to_field(self) -> None:
        self.set_focus(self._field)
        self._field.select_all()  # most likely the next search is for something else

    def action_to_results(self) -> None:
        if self._search.results:
            self._search.browser.focus()

    def on_tab_bar_chosen(self, event: TabBar.Chosen) -> None:
        self._show_tab(self._panes[event.tab])

    def on_choices_chosen(self, event: Choices.Chosen) -> None:
        self.action_step(event.step)

    @on(Input.Submitted, "#search")
    def _submitted(self, event: Input.Submitted) -> None:
        if query := event.value.strip():
            self._search.browser.focus()  # asked for first, a search can end at once
            self._search.search(query)

    def on_browser_highlighted(self, event: Browser.Highlighted) -> None:
        if event.browser is self._pane.browser:
            self._describe()

    def on_browser_selected(self, event: Browser.Selected) -> None:
        item: Item = event.row.value
        self.app.open_title(item.anime, self._audio(item))

    def on_descendant_focus(self) -> None:
        # A click gives the focus to an empty list too, and so does Textual when the terminal
        # window is selected again. What is typed then must not act as keys, like q for quit.
        search = self._search
        if self._pane is search and not (search.results or search.loading):
            self.set_focus(self._field)

    # Showing

    def _show_tab(self, pane: Pane) -> None:
        if pane is self._search and self._pane is not self._search:
            self._before_search = self._pane
        self._pane = pane
        self._tab_bar.active = self._panes.index(pane)
        for each in self._panes:
            each.browser.display = each is pane
        self.query_one("#search-bar").display = pane is self._search
        if pane is self._search and not self._search.results:
            self._field.focus()  # deferred like the lists, so that the last tab wins
        else:
            pane.browser.focus()
        pane.load_missing()
        pane.update()  # the access can have changed since the list was written
        self.refresh_bindings()

    def _focus_moved(self) -> None:
        typing = isinstance(self.focused, Input)  # also in a filter
        self._tab_bar.keys_work = self._choice_bar.keys_work = not typing

    def _show_choices(self) -> None:
        line = self._choice_bar
        choices = self._pane.choices()
        line.display = choices is not None
        if choices is not None:
            line.show(*choices)

    def _list_missing(self) -> bool:
        backend = self.app.backend
        return backend.access is Access.ACCOUNT and backend.user_name is None

    def _show_account(self) -> None:
        self._tab_bar.account = self.app.backend.user_name or ""

    def _item(self) -> Item | None:
        row = self._pane.browser.highlighted
        return None if row is None else row.value

    def _describe(self) -> None:
        item = self._item()
        self._about.show(None if item is None else item.mal or item.anime)

    def _audio(self, item: Item) -> Audio:
        """The audio the user watches the title in, as far as that is known."""
        if item.audio is not None:
            return item.audio
        titles = self.app.backend.titles()
        return next((t.audio for t in titles if same_title(t.anime, item.anime)), Audio.SUB)
