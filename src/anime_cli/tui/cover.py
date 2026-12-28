"""The cover of a title in its description: the place for it, and the picture that comes.

A real picture is held by the terminal, under a number. All that concerns it is written through
the driver, which keeps the order of that and of the text that Textual writes: a picture goes out
before its lines do, and is removed after they are gone.
"""

import os
from collections.abc import Callable
from functools import partial
from typing import TYPE_CHECKING
from weakref import WeakKeyDictionary

from textual.geometry import Size
from textual.message import Message
from textual.messages import Update
from textual.strip import Strip
from textual.widget import Widget

from anime_cli.tui import background, pictures
from anime_cli.tui.pictures import Drawing

if TYPE_CHECKING:
    from anime_cli.tui.app import AnimeApp

_MAX_ROWS = 20

# What a picture is made for: its address, the size of the place and that of a character.
_Order = tuple[str, Size, tuple[int, int]]

# The numbers of the pictures that the terminal of an app holds.
_held: WeakKeyDictionary["AnimeApp", set[int]] = WeakKeyDictionary()


def place(width: int, height: int, cell: tuple[int, int]) -> tuple[int, int]:
    """Return the columns and rows of the place for a cover, 5:7 in pixels.

    ``width`` is that of the description and ``height`` that of the window. The place takes at
    most 20 rows, half of that height and half of that width.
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
        """The place or the characters have another size, About says when to draw anew."""

    def __init__(self) -> None:
        super().__init__()
        self.display = False
        self._address: str | None = None
        self._drawing: Drawing | None = None  # what is shown
        self._drawn: _Order | None = None  # what that was made for
        self._loading: set[_Order] = set()
        self._failed = False  # to load or to draw the picture at the address
        self._changes = 0  # how often retry() has said that things may be different now
        self._measures: tuple[Size, tuple[int, int]] | None = None  # as follow() saw them last

    def on_mount(self) -> None:
        self.app.app_resume_signal.subscribe(self, self._resumed)

    def on_unmount(self) -> None:
        if self._drawing and self._drawing.number is not None:  # its screen has been closed
            self.app.call_after_refresh(_forget, self.app, self._drawing.number)

    def show(self, address: str | None, coming: bool = False) -> None:
        """Make room for the cover at ``address``, or with ``coming`` for one not yet known.

        No address and nothing coming means that there will be no cover, and takes no room.
        """
        if address != self._address:
            self._drop()
            self._address, self._failed = address, False
        self.display = (address is not None or coming) and not self._failed

    def retry(self, changed: bool = False) -> None:
        """Forget that the cover could not be loaded, the next show() makes room again.

        With ``changed``, when there may be a connection by now, a load that is still running
        does not count either if it fails.
        """
        self._changes += changed
        self._failed = False

    @property
    def missing(self) -> bool:
        """Whether load() has something to do."""
        return self._next() is not None

    def load(self) -> None:
        """Load and draw the picture, unless that is done or under way."""
        if (order := self._next()) is None:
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
            partial(self._load_failed, order, self._changes),
        )

    def follow(self) -> None:
        """Post Stale if the place or the characters are not of the size they were."""
        measures = self.outer_size, pictures.cell_size()
        if measures != self._measures:
            if self._measures and measures[1] != self._measures[1]:
                self.refresh(layout=True)  # the place has its proportions from them
            self._measures = measures
            self.post_message(self.Stale())

    def get_content_width(self, container: Size, viewport: Size) -> int:
        return self._room(container, viewport)[0]

    def get_content_height(self, container: Size, viewport: Size, width: int) -> int:
        return self._room(container, viewport)[1]

    def on_resize(self) -> None:
        self.follow()

    def render_line(self, y: int) -> Strip:
        width, style = self.outer_size.width, self.rich_style
        # In a place of another size it would be cut off: rather nothing until the new one.
        fits = self._drawn is not None and self._drawn[1] == self.outer_size
        lines = self._drawing.lines if self._drawing and fits else ()
        if y >= len(lines):
            return Strip.blank(width, style)
        return lines[y].apply_style(style).extend_cell_length(width, style)

    def _room(self, container: Size, viewport: Size) -> tuple[int, int]:
        width = container.width + self.styles.margin.width  # which was taken off already
        return place(width, viewport.height, pictures.cell_size())

    def _order(self) -> _Order | None:
        """What a picture has to be made for now, None if none can be."""
        # Not size, which can make Textual work out a new layout, see About._laid_out().
        if self._address is None or self._failed or not self.outer_size:
            return None
        return self._address, self.outer_size, pictures.cell_size()

    def _next(self) -> _Order | None:
        """What is to be loaded now, None for nothing."""
        order = self._order()
        return None if order == self._drawn or order in self._loading else order

    def _arrived(self, order: _Order, drawing: Drawing | None) -> None:
        self._loading.discard(order)
        if order != self._order():
            return  # another title or another size by now
        if drawing is None:
            self._fail()
            return
        self._drop()
        if drawing.number is not None:
            _send(self.app, drawing)
        self._drawing, self._drawn = drawing, order
        self.refresh()

    def _load_failed(self, order: _Order, changes: int, error: Exception) -> None:
        self._loading.discard(order)
        if order[0] != self._address:
            return
        if changes == self._changes:
            self._fail()  # silently, a cover is only decoration
        else:
            self.post_message(self.Stale())  # it failed before what asks to try again

    def _fail(self) -> None:
        self._drop()
        self._failed, self.display = True, False

    def _drop(self) -> None:
        """Take the picture off the screen, and then out of the terminal."""
        if self._drawing is None or not self.is_attached:
            return  # a screen that is closing: on_unmount() or the end of the app see to it
        number, self._drawing, self._drawn = self._drawing.number, None, None
        self.refresh()
        # The screen hears of a refresh only once the widget is idle. Until then it could paint a
        # new name beside the old picture, so it is told at once, and asked to remove it after that.
        screen = self.screen
        screen.post_message(Update(self))
        if number is not None:
            screen.call_after_refresh(_forget, self.app, number)

    def _resumed(self, _: object) -> None:
        # While stopped, the terminal may have lost the picture, and it looks for one only in text
        # that is written anew. Textual does not paint the screen again by itself.
        if self._drawing and self._drawing.number is not None:
            _send(self.app, self._drawing)
        self.app.screen.refresh()


def _make(load: Callable[[str], bytes], order: _Order, real: bool) -> Drawing | None:
    """Load and draw a cover, in a thread of its own. None means that the data is no picture."""
    address, size, cell = order
    try:
        return pictures.draw(load(address), size.width, size.height, cell, real)
    except pictures.PictureError:  # background.run() would take it for a bug
        return None


def _send(app: "AnimeApp", drawing: Drawing) -> None:
    """Give the terminal a picture, before the lines that show it are written."""
    if (held := _held.get(app)) is None:
        held = _held[app] = set()
        app.message_signal.subscribe(app, partial(_on_app_message, app), immediate=True)
    held.add(drawing.number)
    app._driver.write(drawing.upload)


def _forget(app: "AnimeApp", *numbers: int) -> None:
    """Make the terminal forget pictures that are not shown any more."""
    held = _held.get(app, set())
    if gone := held.intersection(numbers):
        held -= gone
        app._driver.write("".join(map(pictures.removal, sorted(gone))))


def _on_app_message(app: "AnimeApp", _: Message) -> None:
    # The terminal keeps the pictures of its two screens apart, and Textual goes back to the other
    # one before it removes any widget. So they are removed as soon as the program is to end, after
    # q, a signal or a crash: each of these sets the return code.
    if app.return_code is not None:
        _forget(app, *_held.get(app, ()))
