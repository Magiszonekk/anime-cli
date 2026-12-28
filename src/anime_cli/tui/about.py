"""The description of a title, beside a list or instead of it."""

from functools import partial
from typing import TYPE_CHECKING

from textual.app import ComposeResult
from textual.containers import HorizontalGroup, VerticalScroll
from textual.content import Content
from textual.screen import Screen
from textual.timer import Timer
from textual.widgets import Input, Static

from anime_cli.describe import facts
from anime_cli.mal import Details, MalTitle
from anime_cli.models import Anime
from anime_cli.text import printable
from anime_cli.tui import background
from anime_cli.tui.backend import Access, explain
from anime_cli.tui.cover import Cover
from anime_cli.tui.playback import same_title

if TYPE_CHECKING:
    from anime_cli.tui.app import AnimeApp

_DELAY = 0.3  # seconds a title has to stay before MyAnimeList is asked about it
_MUTED = ".about--muted"


class About(VerticalScroll, can_focus=False):
    """What there is to read about a title: its name and facts, the genres and the synopsis.

    The name and the facts are there at once. The rest comes from MyAnimeList in the background,
    and only when the same title stays for a moment, so that moving through a long list does not
    send a request for every row. Nothing is asked for while the widget is not displayed.

    The cover of the title stands left of everything but the synopsis, and is loaded likewise.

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
    About > Static, About > HorizontalGroup {
        max-width: 91;  /* 90 columns of text, longer lines are tiring to read */
    }
    About Static {
        padding-right: 1;  /* apart from the scrollbar */
    }
    About > HorizontalGroup > Static {
        width: 1fr;
        margin-bottom: 1;  /* before the synopsis */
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
        self._cover = Cover()
        self._beside = Static(markup=False)  # name, facts, genres and studio: beside the cover
        self._text = Static(markup=False)  # the synopsis or why there is none: below both
        self._title: Anime | MalTitle | None = None  # what is described, None also for a message
        self._problem: Exception | None = None  # why its description could not be loaded
        self._changes = 0  # how often titles_changed has said that things may be different now
        self._asking: set[int] = set()  # the MAL ids of the requests that are running
        self._wait: Timer | None = None  # until the title has stayed long enough
        self._was_shown = False  # in the latest layout of the screen

    def compose(self) -> ComposeResult:
        with HorizontalGroup():
            yield self._cover
            yield self._beside
        yield self._text

    def on_mount(self) -> None:
        self.app.titles_changed.subscribe(self, self._titles_changed)
        self.app.screen_change_signal.subscribe(self, self._screen_changed)
        self.screen.screen_layout_refresh_signal.subscribe(self, self._laid_out)
        self.watch(self.screen, "focused", self._draw, init=False)  # see _why_not()

    def on_show(self) -> None:
        self._laid_out(self.screen)

    def on_cover_stale(self, event: Cover.Stale) -> None:
        event.stop()
        if self._cover.missing:  # else the running timer is for the description, let it be
            self._stop_waiting()  # of several sizes in a row, only the last needs a picture
            self._ask_soon()

    def show(self, title: Anime | MalTitle | Details | None) -> None:
        """Describe another title, None for nothing. Can be called for every move of a cursor.

        With Details there is nothing left to ask for, a screen that has loaded them passes them.
        """
        if isinstance(title, Details):
            title = title.title  # the backend, where they come from, remembers the rest
        before, self._title = self._title, title
        self._problem = None  # shown once more, so try once more
        self._cover.retry()
        if title is None or before is None or not same_title(_anime(title), _anime(before)):
            self._stop_waiting()  # the moment starts over
            self.scroll_home(animate=False, immediate=True, force=True)
        if title is None:
            self._cover.show(None)
            self._write_beside([])
            self._text.update("")
        self._draw()
        self._ask_soon()

    def show_message(self, text: str, loading: Anime | None = None) -> None:
        """Show a sentence instead, for example why there is no description.

        With ``loading`` it stands in for the description of that title, which is on its way, and
        the place for its cover is kept.
        """
        self._title = None
        self._stop_waiting()
        self.scroll_home(animate=False, immediate=True, force=True)
        self._cover.show(None, coming=loading is not None and self._can_be_described(loading))
        self._write_beside([])
        self._text.update(Content.styled(printable(text), _MUTED))

    def scroll_text(self, direction: int) -> None:
        """Scroll by half of the height, down for 1 and up for -1."""
        half = max(self.size.height // 2, 1)
        self.scroll_relative(y=direction * half, animate=False, immediate=True)

    def _draw(self) -> None:
        """Write what is known about the title, and why that is not all."""
        title = self._title
        if title is None:
            return  # a message, or nothing: there is only what has been written already
        anime = _anime(title)
        details = self.app.backend.known_details(anime)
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
        address = title.cover if isinstance(title, MalTitle) else None
        if address is None and details:
            address = details.title.cover
        # A title of the video site has its address only with the description.
        coming = isinstance(title, Anime) and not details and not self._problem
        # First of all, so that the picture of the title before is never beside the new name.
        self._cover.show(address, coming=coming and self._can_be_described(anime))
        lines = [Content.styled(name, "bold")]
        lines += [Content.styled(note, _MUTED) for note in notes]
        self._write_beside([line for line in lines if line])
        if details and details.synopsis:
            # Unchanged, as the API agreement wants it. Line by line, to keep the paragraphs.
            self._text.update(Content("\n".join(map(printable, details.synopsis.splitlines()))))
        else:
            self._text.update(Content.styled(self._why_not(anime, details), _MUTED))

    def _write_beside(self, lines: list[Content]) -> None:
        self._beside.update(Content("\n").join(lines))
        self._beside.display = bool(lines)  # empty, it would still keep its margin

    def _can_be_described(self, anime: Anime) -> bool:
        return anime.mal_id is not None and self.app.backend.access is not Access.NOTHING

    def _why_not(self, anime: Anime, details: Details | None) -> str:
        """Why there is no synopsis to show."""
        if anime.mal_id is None:
            return "No description: this title has no single entry on MyAnimeList."
        if details:
            return "MyAnimeList has no synopsis for this title."
        # While an input has the focus, a named key would only be typed into it.
        typing = self.is_attached and isinstance(self.screen.focused, Input)
        if self._problem:
            problem = self._problem
            said = str(problem) if typing else explain(problem, "Press r to try again.")
            return printable(f"No description. {said}")
        if self.app.backend.access is Access.NOTHING:
            missing = "Descriptions need a valid MyAnimeList Client ID."
            return missing if typing else f"{missing} Press a to enter one."
        return "Loading…"

    def _missing(self) -> Anime | None:
        """The title to ask MyAnimeList about, None when there is nothing to ask for now."""
        if self._title is None or self._problem:
            return None
        anime = _anime(self._title)
        backend = self.app.backend
        if anime.mal_id is None or anime.mal_id in self._asking or backend.known_details(anime):
            return None
        return None if backend.access is Access.NOTHING else anime

    def _catch_up(self) -> None:
        """For when the widget may be visible again, or there may be more to know."""
        self._draw()  # another About may have loaded the title meanwhile
        self._ask_soon()

    def _ask_soon(self) -> None:
        if self._wait is None and self.is_mounted and (self._missing() or self._cover.missing):
            self._wait = self.set_timer(_DELAY, self._ask)

    def _stop_waiting(self) -> None:
        if self._wait is not None:
            self._wait.stop()
            self._wait = None

    def _ask(self) -> None:
        self._wait = None
        self._draw()  # another About may have loaded the title meanwhile
        # Not is_current: Textual says that also of the screen under the top one, however covered.
        if not (self._is_shown and self.screen.is_active):
            return  # _laid_out() and _screen_changed() bring us back here
        self._cover.load()
        anime = self._missing()
        if anime is None:
            return
        self._asking.add(anime.mal_id)
        background.run(
            self,
            partial(self.app.backend.details, anime),
            partial(self._arrived, anime.mal_id),
            partial(self._failed, anime.mal_id, self._changes),
        )

    def _arrived(self, mal_id: int, _: Details | None) -> None:
        self._asking.discard(mal_id)
        if self._describes(mal_id):  # else it is there when the cursor comes back
            self._draw()
            if self._wait is None:
                self._ask()  # the title has stayed, its cover need not wait once more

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
        self._cover.retry(changed=True)
        self._catch_up()

    @property
    def _is_shown(self) -> bool:
        # Not is_on_screen, which can make Textual work out a new layout, see _laid_out().
        return all(node.display for node in self.ancestors_with_self)

    def _laid_out(self, _: Screen) -> None:
        # Show alone is not enough. Textual compares two layouts to find out who gets it, and
        # misses a widget if anything has asked for the new layout in between.
        shown = self._is_shown
        if shown:
            self._cover.follow()  # other letters can leave the place as it was
        if shown and not self._was_shown:
            self._catch_up()
        self._was_shown = shown

    def _screen_changed(self, _: Screen) -> None:
        self._catch_up()  # this screen may be on top again


def _anime(title: Anime | MalTitle) -> Anime:
    return title.anime if isinstance(title, MalTitle) else title
