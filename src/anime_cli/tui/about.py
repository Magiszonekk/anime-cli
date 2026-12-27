"""The description of a title, beside a list or instead of it."""

from functools import partial
from typing import TYPE_CHECKING
from weakref import WeakKeyDictionary

from textual.app import ComposeResult
from textual.containers import VerticalScroll
from textual.content import Content
from textual.screen import Screen
from textual.timer import Timer
from textual.widgets import Static

from anime_cli.describe import facts
from anime_cli.mal import Details, InvalidClientId, MalTitle
from anime_cli.models import Anime
from anime_cli.text import printable
from anime_cli.tui import background
from anime_cli.tui.backend import Access, Backend
from anime_cli.tui.playback import same_title

if TYPE_CHECKING:
    from anime_cli.tui.app import AnimeApp

_DELAY = 0.3  # seconds a title has to stay before MyAnimeList is asked about it
_MUTED = ".about--muted"

# What can be shown without asking. All screens share it, so a description read beside a list
# is there at once on the screen of the title.
_loaded: WeakKeyDictionary[Backend, dict[int, Details]] = WeakKeyDictionary()


class About(VerticalScroll, can_focus=False):
    """What there is to read about a title: its name and facts, the genres and the synopsis.

    The name and the facts are there at once. The rest comes from MyAnimeList in the background,
    and only when the same title stays for a moment, so that moving through a long list does not
    send a request for every row. Nothing is asked for while the widget is not displayed.

    The screen decides when it is displayed, how wide it is and which keys call scroll_text().
    """

    app: "AnimeApp"
    COMPONENT_CLASSES = {"about--muted"}
    DEFAULT_CSS = """
    About {
        padding-left: 1;
        scrollbar-gutter: stable;
        scrollbar-size-vertical: 1;
    }
    About > Static {
        max-width: 91;  /* 90 columns of text, longer lines are tiring to read */
        padding-right: 1;  /* apart from the scrollbar */
    }
    About > .about--muted { color: $foreground-muted; }
    About:ansi > .about--muted { color: $foreground; text-style: dim; }
    """

    def __init__(
        self, *, heading: bool = True, id: str | None = None, classes: str | None = None
    ) -> None:
        """Without ``heading`` the name and the facts are left out, for a screen that has them."""
        super().__init__(id=id, classes=classes)
        self._heading = heading
        self._text = Static(markup=False)
        self._title: Anime | MalTitle | None = None  # what is described, None also for a message
        self._problem: Exception | None = None  # why its description could not be loaded
        self._changes = 0  # how often titles_changed has said that things may be different now
        self._asking: set[int] = set()  # the MAL ids of the requests that are running
        self._wait: Timer | None = None  # until the title has stayed long enough

    def compose(self) -> ComposeResult:
        yield self._text

    def on_mount(self) -> None:
        self.app.titles_changed.subscribe(self, self._titles_changed)
        self.app.screen_change_signal.subscribe(self, self._screen_changed)

    def on_show(self) -> None:
        self._catch_up()

    def show(self, title: Anime | MalTitle | Details | None) -> None:
        """Describe another title, None for nothing. Can be called for every move of a cursor.

        With Details there is nothing left to ask for, a screen that has loaded them passes them.
        """
        if isinstance(title, Details):
            self._cache[title.title.anime.mal_id] = title
            title = title.title
        before, self._title = self._title, title
        self._problem = None  # shown once more, so try once more
        if title is None or before is None or not same_title(_anime(title), _anime(before)):
            self._stop_waiting()  # the moment starts over
            self.scroll_home(animate=False, immediate=True, force=True)
        self._draw()
        self._ask_soon()

    def show_message(self, text: str) -> None:
        """Show a sentence instead, for example why there is no description."""
        self._title = None
        self._stop_waiting()
        self.scroll_home(animate=False, immediate=True, force=True)
        self._text.update(Content.styled(printable(text), _MUTED))

    def scroll_text(self, direction: int) -> None:
        """Scroll by half of the height, down for 1 and up for -1."""
        half = max(self.size.height // 2, 1)
        self.scroll_relative(y=direction * half, animate=False, immediate=True)

    @property
    def _cache(self) -> dict[int, Details]:
        return _loaded.setdefault(self.app.backend, {})

    def _draw(self) -> None:
        """Write what is known about the title, and why that is not all."""
        title = self._title
        if title is None:
            self._text.update("")
            return
        anime = _anime(title)
        details = None if anime.mal_id is None else self._cache.get(anime.mal_id)
        name, notes = "", []
        if self._heading:
            name = printable(anime.title)
            # MyAnimeList knows more than the video site, like the score.
            notes.append(facts(details.title if details and isinstance(title, Anime) else title))
        if details:
            notes.append(", ".join(map(printable, details.genres)))
            if studios := ", ".join(map(printable, details.studios)):
                label = "Studios" if len(details.studios) > 1 else "Studio"
                notes.append(f"{label}: {studios}")
        lines = [Content.styled(name, "bold")]
        lines += [Content.styled(note, _MUTED) for note in notes]
        if lines := [line for line in lines if line]:
            lines.append(Content(""))
        if details and details.synopsis:
            # Unchanged, as the API agreement wants it. Line by line, to keep the paragraphs.
            lines.append(Content("\n".join(map(printable, details.synopsis.splitlines()))))
        else:
            lines.append(Content.styled(self._why_not(anime, details), _MUTED))
        self._text.update(Content("\n").join(lines))

    def _why_not(self, anime: Anime, details: Details | None) -> str:
        """Why there is no synopsis to show."""
        if anime.mal_id is None:
            return "No description: this title has no single entry on MyAnimeList."
        if details:
            return "MyAnimeList has no synopsis for this title."
        if self._problem:
            hint = " Press a to change it." if isinstance(self._problem, InvalidClientId) else ""
            return printable(f"No description. {self._problem}{hint}")
        if self.app.backend.access is Access.NOTHING:
            return "Descriptions need a MyAnimeList Client ID. Press a to enter one."
        return "Loading…"

    def _missing(self) -> Anime | None:
        """The title to ask MyAnimeList about, None when there is nothing to ask for now."""
        if self._title is None or self._problem:
            return None
        anime = _anime(self._title)
        if anime.mal_id is None or anime.mal_id in self._asking or anime.mal_id in self._cache:
            return None
        return None if self.app.backend.access is Access.NOTHING else anime

    def _catch_up(self) -> None:
        """For when the widget may be visible again, or there may be more to know."""
        if self._title is not None:  # a message stays as it is
            self._draw()  # another About may have loaded the title meanwhile
            self._ask_soon()

    def _ask_soon(self) -> None:
        if self._wait is None and self.is_mounted and self._missing():
            self._wait = self.set_timer(_DELAY, self._ask)

    def _stop_waiting(self) -> None:
        if self._wait is not None:
            self._wait.stop()
            self._wait = None

    def _ask(self) -> None:
        self._wait = None
        anime = self._missing()
        if anime is None:
            self._draw()  # another About may have loaded the title meanwhile
            return
        # Not is_current: Textual says that also of the screen under the top one, however covered.
        if not (self.is_on_screen and self.screen.is_active):
            return  # on_show() and _screen_changed() bring us back here
        self._asking.add(anime.mal_id)
        background.run(
            self,
            partial(_load, self.app.backend, self._cache, anime),
            partial(self._arrived, anime.mal_id),
            partial(self._failed, anime.mal_id, self._changes),
        )

    def _arrived(self, mal_id: int, _: None) -> None:
        self._asking.discard(mal_id)
        if self._describes(mal_id):  # else it is there when the cursor comes back
            self._draw()
            self._ask_soon()

    def _failed(self, mal_id: int, changes: int, error: Exception) -> None:
        self._asking.discard(mal_id)
        if self._describes(mal_id):
            # An error from before a change, say of the Client ID, is no reason not to ask again.
            self._problem = error if changes == self._changes else None
            self._draw()
            self._ask_soon()

    def _describes(self, mal_id: int) -> bool:
        return self._title is not None and _anime(self._title).mal_id == mal_id

    def _titles_changed(self, _: None) -> None:
        self._changes += 1
        self._problem = None  # there may be a Client ID now, or a working connection
        self._catch_up()

    def _screen_changed(self, _: Screen) -> None:
        self._catch_up()  # this screen may be on top again


def _anime(title: Anime | MalTitle) -> Anime:
    return title.anime if isinstance(title, MalTitle) else title


def _load(backend: Backend, known: dict[int, Details], anime: Anime) -> None:
    """Run in a thread. The answer is kept also when nobody waits for it any more."""
    if details := backend.details(anime):  # None if the Client ID was taken away meanwhile
        known[anime.mal_id] = details
