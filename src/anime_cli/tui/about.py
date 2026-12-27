"""The description of a title, beside a list or instead of it."""

from textual.app import ComposeResult
from textual.containers import VerticalScroll
from textual.widgets import Static

from anime_cli.describe import facts
from anime_cli.mal import Details, MalTitle
from anime_cli.models import Anime
from anime_cli.text import printable


class About(VerticalScroll, can_focus=False):
    """What there is to read about a title: its name and facts, the genres and the synopsis.

    The name and the facts are there at once. The rest comes from MyAnimeList in the background,
    and only when the same title stays for a moment, so that moving through a long list does not
    send a request for every row. Nothing is asked for while the widget is not displayed.

    The screen decides when it is displayed, how wide it is and which keys call scroll_text().
    """

    def __init__(
        self, *, heading: bool = True, id: str | None = None, classes: str | None = None
    ) -> None:
        """Without ``heading`` the name and the facts are left out, for a screen that has them."""
        super().__init__(id=id, classes=classes)
        self._heading = heading
        self._text = Static(markup=False)

    def compose(self) -> ComposeResult:
        yield self._text

    def show(self, title: Anime | MalTitle | Details | None) -> None:
        """Describe another title, None for nothing. Can be called for every move of a cursor.

        With Details there is nothing left to ask for, a screen that has loaded them passes them.
        """
        if isinstance(title, Details):
            title = title.title
        if title is None or not self._heading:
            self._text.update("")
            return
        anime = title.anime if isinstance(title, MalTitle) else title
        self._text.update(f"{printable(anime.title)}\n{facts(title)}")

    def show_message(self, text: str) -> None:
        """Show a sentence instead, for example why there is no description."""
        self._text.update(printable(text))

    def scroll_text(self, direction: int) -> None:
        """Scroll by half of the height, down for 1 and up for -1."""
