"""The cover of a title in its description: the place for it, and the picture that comes."""

import os
from collections.abc import Callable
from functools import partial
from typing import TYPE_CHECKING

from textual import events
from textual.geometry import Size
from textual.message import Message
from textual.strip import Strip
from textual.widget import Widget

from anime_cli.tui import background, pictures
from anime_cli.tui.pictures import Drawing

if TYPE_CHECKING:
    from anime_cli.tui.app import AnimeApp

_MAX_ROWS = 20

# What a picture is made for: its address, the size of the place and that of a character.
_Order = tuple[str, Size, tuple[int, int]]


def place(width: int, height: int, cell: tuple[int, int]) -> tuple[int, int]:
    """Return the columns and rows of the place for a cover, 5:7 in pixels.

    It takes at most 20 rows, half of the height of the window and half of the width of the
    description.
    """
    across, down = cell
    widest = width // 2
    rows = min(_MAX_ROWS, height // 2, round(widest * across * 7 / (down * 5)))
    return min(widest, round(rows * down * 5 / (across * 7))), rows


class Cover(Widget):
    """The place for the cover of a title, with its picture once that has come.

    About says with show() what belongs here, and calls load() when the title has stayed and can
    be seen. The place is empty until then, so that the text beside it does not move.
    """

    app: "AnimeApp"
    ALLOW_SELECT = False  # a selection changes the colour, which is the number of the picture
    DEFAULT_CSS = """
    Cover {
        width: auto;
        height: auto;
        margin: 0 2 1 0;
    }
    """

    class Stale(Message):
        """There is a picture to load or to draw, About says when."""

    def __init__(self) -> None:
        super().__init__()
        self.display = False
        self._address: str | None = None
        self._drawing: Drawing | None = None
        self._drawn: _Order | None = None  # what the drawing was made for
        self._loading: set[_Order] = set()
        self._failed = False  # to load or to draw the picture at the address
        self._retries = 0  # how often retry() has been called
        self._place = Size(0, 0)  # as it was last laid out

    def show(self, address: str | None, coming: bool = False) -> None:
        """Make room for the cover at ``address``, or with ``coming`` for one not yet known.

        No address and nothing coming means that there will be no cover, and takes no room.
        """
        if address != self._address:
            self._drop()
            self._address, self._failed = address, False
        self.display = (address is not None or coming) and not self._failed

    def retry(self) -> None:
        """Forget that the cover could not be loaded. The next show() makes room again."""
        self._retries += 1
        self._failed = False

    @property
    def missing(self) -> bool:
        """Whether load() has something to do."""
        if self._address is None or self._failed:
            return False
        return self._drawn != (self._address, self._place, pictures.cell_size())

    def load(self) -> None:
        """Load and draw the picture, unless that is done or under way."""
        if self._address is None or self._failed or not self.size:
            return  # without a size it is not laid out yet, and on_resize() follows
        order = (self._address, self.size, pictures.cell_size())
        if order == self._drawn or order in self._loading:
            return
        self._loading.add(order)
        real = (
            pictures.supported(os.environ)
            and self.app.console.color_system == "truecolor"
            and not self.app.no_color
        )
        background.run(
            self,
            partial(_make, self.app.backend.cover, order, real),
            partial(self._arrived, order),
            partial(self._load_failed, order, self._retries),
        )

    def get_content_width(self, container: Size, viewport: Size) -> int:
        return self._room(container, viewport)[0]

    def get_content_height(self, container: Size, viewport: Size, width: int) -> int:
        return self._room(container, viewport)[1]

    def on_resize(self, event: events.Resize) -> None:
        self._place = event.size
        if self.missing:
            self.post_message(self.Stale())

    def render_line(self, y: int) -> Strip:
        width, style = self.size.width, self.rich_style
        lines = self._drawing.lines if self._drawing else ()
        if y >= len(lines):
            return Strip.blank(width, style)
        return lines[y].apply_style(style).extend_cell_length(width, style)

    def _room(self, container: Size, viewport: Size) -> tuple[int, int]:
        width = container.width + self.styles.margin.width  # which was taken off already
        return place(width, viewport.height, pictures.cell_size())

    def _arrived(self, order: _Order, drawing: Drawing | None) -> None:
        self._loading.discard(order)
        if order != (self._address, self.size, pictures.cell_size()):
            return  # another title or another size by now
        if drawing is None:
            self._fail()
            return
        if drawing.number is not None:
            self.app._driver.write(drawing.upload)  # before the lines that show it
        self._drop()
        self._drawing, self._drawn = drawing, order
        self.refresh()

    def _load_failed(self, order: _Order, retries: int, error: Exception) -> None:
        self._loading.discard(order)
        if order[0] != self._address:
            return
        if retries == self._retries:
            self._fail()  # silently, a cover is only decoration
        else:
            self.post_message(self.Stale())  # it failed before what asks to try again

    def _fail(self) -> None:
        self._drop()
        self._failed, self.display = True, False

    def _drop(self) -> None:
        """Take the picture off the screen."""
        if self._drawing is not None:
            self._drawing = self._drawn = None
            self.refresh()


def _make(load: Callable[[str], bytes], order: _Order, real: bool) -> Drawing | None:
    """Load and draw a cover, in a thread of its own. None means that the data is no picture."""
    address, size, cell = order
    try:
        return pictures.draw(load(address), size.width, size.height, cell, real)
    except pictures.PictureError:  # background.run() would take it for a bug
        return None
