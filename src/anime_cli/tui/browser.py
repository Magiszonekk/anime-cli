"""A list with a filter, fast enough for shows with more than a thousand episodes.

Textual's own lists prepare every row when they are filled, which freezes the interface for a
show that long. This one only draws the lines that are on the screen.
"""

import unicodedata
from collections.abc import Hashable, Sequence
from dataclasses import dataclass, replace
from enum import Enum, auto
from functools import lru_cache
from typing import Any, Self

from rich.cells import cell_len, set_cell_size
from rich.segment import Segment
from rich.style import Style
from textual import events
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.content import Content
from textual.geometry import Region, Size
from textual.message import Message
from textual.scroll_view import ScrollView
from textual.strip import Strip
from textual.widget import Widget
from textual.widgets import Input, Static

from anime_cli.text import printable

# Cells are hidden, from the left, to leave the titles this much room. The last cell stays until
# they would get less than the second number.
_TITLE_ROOM = 24
_TITLE_MINIMUM = 8


class Tone(Enum):
    NORMAL = auto()
    DIM = auto()  # done with, for example a watched episode
    ACCENT = auto()  # should catch the eye, for example an interrupted episode


@dataclass(frozen=True, slots=True)
class Row:
    """One line of the list. All texts are shown literally, they are never markup."""

    key: Hashable  # stays the same when the list is loaded again, so that the cursor can stay
    title: str
    lead: str = ""  # a short right-aligned column before the title, like an episode number
    # Right-aligned columns after it, the last one matters most. A row with fewer of them than
    # others fills the columns from the right. A column that is empty in every row takes no space,
    # and in a narrow list the columns are hidden from the left.
    cells: tuple[str, ...] = ()
    tone: Tone = Tone.NORMAL
    keywords: tuple[str, ...] = ()  # the filter finds these too, like the original title
    value: Any = None  # what the row stands for, for the screen that made it


# What people type instead of the characters that titles are written with. Accents are removed
# here too, after NFKD has split them from their letters.
_AS_TYPED = str.maketrans(
    {
        "\u2018": "'",  # single quotes and apostrophes
        "\u2019": "'",
        "\u02bc": "'",
        "\u201c": '"',  # double quotes
        "\u201d": '"',
        "\u201e": '"',
        "\u2010": "-",  # hyphens, dashes and the minus sign
        "\u2013": "-",
        "\u2014": "-",
        "\u2212": "-",
        "\u2044": "/",  # the slash NFKD makes of a fraction, as in "Ranma ½"
        "\u00d7": "x",  # the times sign, as in "Spy x Family"
        "\u0142": "l",  # letters that NFKD leaves whole
        "\u00f8": "o",
        "\u0111": "d",
        "\u00e6": "ae",
        "\u0153": "oe",
    }
    | dict.fromkeys(map(chr, range(0x300, 0x370)))
)


def _fold(text: str) -> str:
    """Reduce a text to what the filter compares: without case, accents and fancy punctuation."""
    if text.isascii():
        return text.lower()
    text = unicodedata.normalize("NFKD", text).casefold().translate(_AS_TYPED)
    return unicodedata.normalize("NFC", text)  # puts the voicing marks of kana back


def _cut(text: str, width: int) -> str:
    """Shorten a text to ``width`` cells at most, with an ellipsis for what is missing."""
    if cell_len(text) <= width:
        return text
    return set_cell_size(text, width - 1).rstrip() + "…" if width > 0 else ""


def _right(text: str, width: int) -> str:
    return " " * (width - cell_len(text)) + text


@lru_cache(maxsize=16)
def _wrap(text: str, width: int) -> tuple[str, ...]:
    return tuple(line.plain for line in Content(text).wrap(width))


async def _run_binding(widget: Widget, key: str) -> bool:
    """Run what the widget has bound to a key. Tell whether that took the key."""
    for binding in widget._bindings.key_to_bindings.get(key, ()):
        if await widget.app.run_action(binding.action, widget):
            return True
    return False


@dataclass(slots=True)
class _Entry:
    """A row and its texts as they are shown, safe for the terminal."""

    row: Row
    lead: str
    title: str
    cells: tuple[str, ...]
    searched: str | None = None  # made by the first filter that needs it

    @classmethod
    def of(cls, row: Row) -> Self:
        cells = tuple(map(printable, row.cells))
        return cls(row, printable(row.lead), printable(row.title), cells)

    def has(self, words: Sequence[str]) -> bool:
        if self.searched is None:
            texts = (self.lead, self.title, *map(printable, self.row.keywords))
            self.searched = "\n".join(map(_fold, texts))
        return all(word in self.searched for word in words)


class _Rows(ScrollView, can_focus=True, inherit_bindings=False):
    """The lines of a Browser. It holds the rows and the cursor."""

    ALLOW_SELECT = False
    ALLOW_MAXIMIZE = False  # maximized, it would leave the filter behind
    COMPONENT_CLASSES = {
        "browser--row",
        "browser--muted",
        "browser--accent",
        "browser--marker",
        "browser--cursor",
    }
    BINDINGS = [
        Binding("enter", "open", "Open", key_display="enter"),
        # With priority the filter has the focus before the next key is handed out, so what is
        # typed right after the slash cannot act as a key, like "q" for quit, however fast it comes.
        Binding("slash", "filter", "Filter", key_display="/", priority=True),
        Binding("up,k", "move(-1)", "Up", show=False),
        Binding("down,j", "move(1)", "Down", show=False),
        Binding("pageup", "page(-1)", "Page up", show=False),
        Binding("pagedown", "page(1)", "Page down", show=False),
        Binding("home", "first", "First", show=False),
        Binding("end", "last", "Last", show=False),
    ]
    # Themes with the terminal's own colours cannot blend, so they use "dim" for muted text.
    DEFAULT_CSS = """
    _Rows {
        height: 1fr;
        overflow-x: hidden;
        overflow-y: auto;
        scrollbar-gutter: stable;
        scrollbar-size-vertical: 1;
        color: $foreground;

        & > .browser--muted {
            color: $text-muted;
        }
        & > .browser--accent {
            color: $text-accent;
            text-style: bold;
        }
        & > .browser--marker {
            color: $primary;
        }
        & > .browser--cursor {
            color: $block-cursor-blurred-foreground;
            background: $block-cursor-blurred-background;
            text-style: $block-cursor-blurred-text-style;
        }
        &:ansi > .browser--muted {
            color: $foreground;
            text-style: dim;
        }
        &:ansi > .browser--cursor {
            text-style: bold;
        }
        &:focus > .browser--cursor {
            color: $block-cursor-foreground;
            background: $block-cursor-background;
            text-style: $block-cursor-text-style;
        }
    }
    """

    def __init__(self, browser: "Browser", enter: str) -> None:
        super().__init__()
        self._browser = browser
        opening = self._bindings.key_to_bindings["enter"][0]
        self._bindings.key_to_bindings["enter"] = [replace(opening, description=enter)]
        self._entries: list[_Entry] = []
        self._shown: Sequence[int] = range(0)  # the entries that pass the filter
        self._cursor = 0  # a place in _shown
        self._sent: tuple[int, Row] | None = None  # the entry the last Highlighted was about
        self._anchor: tuple[int, Row] | None = None  # the same, but kept when nothing matches
        self._query = ""
        self._message = ""
        self._loading = False
        self._clicked_to = False  # the last click moved the cursor, another one may open
        self._fitted = Size()  # the size of the list that the lines and the scrolling suit
        self._lead_width = 0
        self._cell_widths: list[int] = []
        self._title_width = 0

    @property
    def row(self) -> Row | None:
        return self._entries[self._shown[self._cursor]].row if self._shown else None

    def load(self, rows: Sequence[Row], key: Hashable | None) -> None:
        before, place, line = self.row, self._cursor, self._line()
        top = self.scroll_offset.y
        self._entries = [_Entry.of(row) for row in rows]
        self._message = "" if self._entries else "Nothing here."
        self._loading = False
        self._measure()
        self._shown = self._matching()

        asked = None if key is None else self._find(key, near=place)
        if asked is not None:
            target = asked
        elif before is None:
            target = self._wanted()
        else:
            target = self._find(before.key, near=place)
            if target is None:
                target = min(place, len(self._shown) - 1)
        self._cursor = max(target, 0)

        self._update_size()
        if before is None:
            self._scroll(0)
            self._reveal(jump=True)
        elif asked is not None and before.key != key:
            self._reveal(jump=True)
        elif line is not None:
            # A list that shows its top goes on showing it, else the cursor's row stays where it is.
            self._scroll(self._cursor - line if top else 0)
            self._reveal()
        self.refresh()
        self._announce(reloaded=True)

    def show_message(self, text: str) -> None:
        self._entries, self._shown, self._cursor = [], range(0), 0
        self._anchor = None
        self._message = printable(text)
        self._loading = False
        self._measure()
        self._update_size()
        self._scroll(0)
        self.refresh()
        self._announce()

    def show_loading(self) -> None:
        self._loading = True
        if not self._entries:
            self._update_size()
            self._scroll(0)
        self.refresh()

    def filter(self, text: str) -> None:
        query = printable(text)
        if query == self._query:
            return
        line = self._line()
        self._query = query
        self._shown = self._matching()
        if query:
            self._cursor = self._wanted()
        elif self._anchor is not None:
            index, row = self._anchor
            place = self._find(row.key, near=index)
            self._cursor = place if place is not None else max(min(index, len(self._shown) - 1), 0)
        self._update_size()
        if query or line is None:
            self._scroll(0)
            self._reveal(jump=True)
        else:
            self._scroll(self._cursor - line)
        self.refresh()
        self._announce()

    def move_to(self, key: Hashable) -> None:
        place = self._find(key, near=self._cursor)
        if place is not None:
            self._cursor = place
            self._reveal(jump=True)
            self.refresh()
            self._announce()

    def _matching(self) -> Sequence[int]:
        words = _fold(self._query).split()
        if not words:
            return range(len(self._entries))
        return [index for index, entry in enumerate(self._entries) if entry.has(words)]

    def _wanted(self) -> int:
        """Where a filter puts the cursor: on the row whose lead it is, else on the first one."""
        query = _fold(self._query)
        if query:
            for place, index in enumerate(self._shown):
                if _fold(self._entries[index].lead) == query:
                    return place
        return 0

    def _find(self, key: Hashable, near: int) -> int | None:
        """The place of the shown row with this key, ``near`` if that one of several has it."""
        if 0 <= near < len(self._shown) and self._entries[self._shown[near]].row.key == key:
            return near
        for place, index in enumerate(self._shown):
            if self._entries[index].row.key == key:
                return place
        return None

    def _announce(self, reloaded: bool = False) -> None:
        """Send Highlighted if another row is under the cursor now."""
        now = None
        if self._shown:
            index = self._shown[self._cursor]
            now = self._anchor = (index, self._entries[index].row)
        before, self._sent = self._sent, now
        if now is None or before is None:
            changed = now != before
        elif reloaded:
            changed = now[1].key != before[1].key
        else:
            changed = now[0] != before[0]
        if changed:
            row = None if now is None else now[1]
            self._post(Browser.Highlighted(self._browser, row))

    def _post(self, message: Message) -> None:
        # Sent by the Browser, whoever called it: a message "from the parent" stops at the parent.
        self._browser.post_message(message.set_sender(self._browser))

    # Scrolling

    @property
    def _height(self) -> int:
        return self.scrollable_content_region.height

    def _line(self) -> int | None:
        """The line of the screen the cursor is on, None when it is not on the screen."""
        line = self._cursor - self.scroll_offset.y
        return line if self._shown and 0 <= line < self._height else None

    def _scroll(self, y: int) -> None:
        if self._height:
            self.scroll_to(y=y, animate=False, force=True, immediate=True)
            # Textual moves the thumb only while the bar is shown, and it may be about to appear.
            self.vertical_scrollbar.position = self.scroll_y

    def _reveal(self, jump: bool = False) -> None:
        """Scroll the cursor into view. After a jump far away, show what is around it too."""
        height, top, cursor = self._height, self.scroll_offset.y, self._cursor
        if not height:
            self._fitted = Size()  # nothing can be scrolled now, see render_lines()
            return
        if jump and not top - 1 <= cursor <= top + height:
            self._scroll(cursor - height // 2)
        elif cursor < top:
            self._scroll(cursor)
        elif cursor >= top + height:
            self._scroll(cursor - height + 1)

    def _update_size(self) -> None:
        self._fitted = self.scrollable_content_region.size
        width = self._fitted.width
        lines = len(self._shown) if self._shown else len(self._sentence(width))
        if lines != self.virtual_size.height:
            # Without the new layout of the whole screen that assigning virtual_size asks for,
            # which would repaint everything once more. Only the scrollbar depends on it.
            self.set_reactive(Widget.virtual_size, Size(0, lines))
            if self.is_mounted:
                self._scroll_update(self.virtual_size)  # before anything scrolls

    def _fit(self) -> None:
        """Make the number of lines and the scroll position suit the size of the list."""
        self._update_size()
        self._reveal(jump=True)

    def on_resize(self) -> None:
        self._fit()

    def render_lines(self, crop: Region) -> list[Strip]:
        # Textual does not always say that the list has been resized or is shown again.
        if self.scrollable_content_region.size != self._fitted:
            self._fit()
        return super().render_lines(crop)

    # Drawing

    def _measure(self) -> None:
        """Find the widths of the columns, over all rows so that filtering moves nothing."""
        entries = self._entries
        columns = max((len(entry.cells) for entry in entries), default=0)
        for entry in entries:
            entry.cells = ("",) * (columns - len(entry.cells)) + entry.cells
        self._cell_widths = [
            max(cell_len(entry.cells[column]) for entry in entries) for column in range(columns)
        ]
        self._lead_width = max((cell_len(entry.lead) for entry in entries), default=0)
        self._title_width = max((cell_len(entry.title) for entry in entries), default=0)

    def _columns(self, width: int) -> tuple[list[int], int]:
        """The columns of cells that fit into ``width``, and the room left for the title."""
        # Besides the lead: a margin, the cursor, a space, and two columns on the right.
        room = width - 5 - (self._lead_width + 2 if self._lead_width else 0)
        shown = [column for column, size in enumerate(self._cell_widths) if size]
        wanted = min(self._title_width, _TITLE_ROOM)
        while shown:
            cells = sum(self._cell_widths[column] for column in shown) + 3 * (len(shown) - 1)
            left = room - 2 - cells
            if left >= wanted or (len(shown) == 1 and left >= min(wanted, _TITLE_MINIMUM)):
                return shown, left
            del shown[0]
        return shown, max(room, 0)

    def _sentence(self, width: int) -> tuple[str, ...]:
        """The lines shown when there are no rows."""
        if self._entries:
            text = f'Nothing matches "{self._query}".'
        elif self._loading:
            text = "Loading…"
        else:
            text = self._message
        return _wrap(text, max(width - 5, 1))

    def render_line(self, y: int) -> Strip:
        width = self.scrollable_content_region.width
        line = self.scroll_offset.y + y
        segments: list[Segment] = []
        fill = self.get_component_rich_style("browser--row")
        sign_style = self.get_component_rich_style("browser--marker")
        if not self._shown:
            sentence = self._sentence(width)
            if line < len(sentence):
                loading = self._loading and not self._entries
                style = "browser--muted" if loading else "browser--row"
                segments = [Segment("   " + sentence[line], self.get_component_rich_style(style))]
        elif line < len(self._shown):
            segments, fill = self._draw(line, width)
            if line == self._cursor:
                sign_style = fill
        # The last column is free in every line. The sign that more rows are on their way goes
        # into the top one, where it moves nothing.
        sign = "↻" if y == 0 and self._loading and self._entries else " "
        body = Strip(segments).adjust_cell_length(max(width - 1, 0), fill)
        return Strip.join([body, Strip([Segment(sign, sign_style)])]).crop(0, width)

    def _draw(self, place: int, width: int) -> tuple[list[Segment], Style]:
        """The parts of a row's line, and the style for the space around them."""
        entry = self._entries[self._shown[place]]
        fill = self.get_component_rich_style("browser--row")
        muted = self.get_component_rich_style("browser--muted")
        marker = self.get_component_rich_style("browser--marker")
        match entry.row.tone:
            case Tone.DIM:
                lead = title = cell = last = muted
            case Tone.ACCENT:
                lead = title = cell = last = self.get_component_rich_style("browser--accent")
            case _:
                lead = cell = muted
                title = last = fill
        mark = " "
        if place == self._cursor:
            mark = "▌"
            cursor = self.get_component_rich_style("browser--cursor")
            if self.has_focus:
                lead = title = cell = last = marker = fill = cursor
            else:  # weaker: only its background, the texts keep their colours
                over = Style(bgcolor=cursor.bgcolor, bold=cursor.bold or None)
                lead, title, cell, last = lead + over, title + over, cell + over, last + over
                marker, fill = marker + over, fill + over

        columns, room = self._columns(width)
        segments = [Segment(" ", fill), Segment(mark, marker), Segment(" ", fill)]
        if self._lead_width:
            segments.append(Segment(_right(entry.lead, self._lead_width) + "  ", lead))
        text = _cut(entry.title, room)
        segments.append(Segment(text, title))
        gap = room - cell_len(text) + 2
        for column in columns:
            value = _right(entry.cells[column], self._cell_widths[column])
            segments.append(Segment(" " * gap, fill))
            segments.append(Segment(value, last if column == columns[-1] else cell))
            gap = 3
        return segments, fill

    # Keys and the mouse

    async def on_key(self, event: events.Key) -> None:
        # A key typed before a slash can get here when the slash has moved the focus already. It
        # is meant for the rows, not for the filter.
        if self.screen.focused is self._browser._input:
            if event.key == "escape":
                self._browser._input.value = ""  # escape and slash, the filter starts over
            else:
                await _run_binding(self, event.key)
            event.stop()
            event.prevent_default()

    def action_move(self, step: int) -> None:
        self._move(self._cursor + step)

    def action_page(self, direction: int) -> None:
        line = self._line()
        self._move(self._cursor + direction * max(self._height, 1))
        if line is not None:
            self._scroll(self._cursor - line)

    def action_first(self) -> None:
        self._move(0)

    def action_last(self) -> None:
        self._move(len(self._shown) - 1)

    def action_open(self) -> None:
        if (row := self.row) is not None:
            self._post(Browser.Selected(self._browser, row))

    def action_filter(self) -> None:
        self._browser._start_filter()

    def _move(self, place: int) -> None:
        if not self._shown:
            return
        old, self._cursor = self._cursor, max(0, min(place, len(self._shown) - 1))
        self.refresh_line(old)
        self.refresh_line(self._cursor)
        self._reveal()
        self._announce()

    def on_click(self, event: events.Click) -> None:
        offset = event.get_content_offset(self)
        if offset is None or event.button != 1:
            return
        place = self.scroll_offset.y + offset.y
        if place >= len(self._shown):
            return
        if place != self._cursor:
            self._move(place)
            self._clicked_to = True
        # A double click opens once. Its second half does nothing if the first one has opened the
        # row already, here or on the screen that was here before.
        elif event.chain == 1 or (event.chain == 2 and self._clicked_to):
            self._clicked_to = False
            self.action_open()


class _Filter(Input):
    """The input of the filter.

    It acts on its keys as soon as it gets them. Left to the bindings they would act later, out of
    order with what was typed next.
    """

    def __init__(self, browser: "Browser") -> None:
        super().__init__(placeholder="Filter", compact=True, select_on_focus=False)
        self._browser = browser

    def watch_value(self, value: str) -> None:
        # Now and not with Input.Changed: keys may be waiting that depend on the rows left.
        self._browser._list.filter(value)

    async def on_key(self, event: events.Key) -> None:
        rows = self._browser._list
        if self.screen.focused is rows:
            # Typed right after a key that left the filter, and on its way here before the focus
            # moved. It is not to be typed, it does now what it does on the rows. Not later: the
            # keys typed after it are already waiting.
            event.prevent_default()
            if event.key == "escape" and self._browser._bar.display:
                self._browser._action_end_filter()
            elif not await _run_binding(rows, event.key):
                return  # a key of the screen, it goes on up
        elif event.key in ("enter", "down"):
            self._browser._to_rows()
        elif event.key == "escape":
            self._browser._action_end_filter()
        elif event.key in ("up", "pageup", "pagedown"):
            pass  # passed up, they could still move the cursor after an escape typed later
        elif not await _run_binding(self, event.key):  # editing keys, like backspace
            return
        event.stop()
        event.prevent_default()


class _FilterBar(Horizontal):
    DEFAULT_CSS = """
    _FilterBar {
        dock: top;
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
    """


class Browser(Vertical):
    """Shows rows, or a sentence when there are none. The filter opens with a slash.

    Calling focus() on it moves the focus to the rows inside. It takes all the room that its parent
    has for it, set its width or height to change that.

    The rows take up, down, j, k, pageup, pagedown, home, end, enter and slash, all other keys reach
    the screen. Enter opens a row, and so does a click on the row that has the cursor. ``enter`` is
    what the footer says about that key.

    The filter keeps the rows that have each of its words in the lead, the title or the keywords,
    regardless of case and accents. It puts the cursor on the row whose lead it equals, like an
    episode number, else on the first match. While it is open, escape ends it, otherwise escape
    reaches the screen. Only the user opens and ends it: it stays when the rows are replaced, also
    by a sentence. The filter is an Input inside this widget, so a screen has to find inputs of
    its own by their id.
    """

    BINDINGS = [Binding("escape", "end_filter", "End filter", show=False)]

    class Highlighted(Message):
        """The cursor has moved to another row, or there is no row any more.

        It also comes when new rows or the filter put another row under the cursor, but not when
        the row with the same key is shown again: ``highlighted`` then has the new version of it.
        """

        def __init__(self, browser: "Browser", row: Row | None) -> None:
            super().__init__()
            self.browser = browser
            self.row = row

        @property
        def control(self) -> "Browser":
            return self.browser

    class Selected(Message):
        """The user has opened a row."""

        def __init__(self, browser: "Browser", row: Row) -> None:
            super().__init__()
            self.browser = browser
            self.row = row

        @property
        def control(self) -> "Browser":
            return self.browser

    def __init__(
        self, *, enter: str = "Open", id: str | None = None, classes: str | None = None
    ) -> None:
        super().__init__(id=id, classes=classes)
        self._list = _Rows(self, enter)
        self._input = _Filter(self)
        self._bar = _FilterBar(Static("/"), self._input)
        self._bar.display = False

    def compose(self) -> ComposeResult:
        yield self._list  # first, so that it is what a screen focuses by itself
        yield self._bar

    @property
    def highlighted(self) -> Row | None:
        """The row under the cursor, None when no row is shown."""
        return self._list.row

    def show_rows(self, rows: Sequence[Row], key: Hashable | None = None) -> None:
        """Replace the rows. The filter stays as it is.

        The cursor goes to the row with this key. Without a key it stays on its row, or on its
        place in the list if that row is gone. A key whose row is not there, or is hidden by the
        filter, counts as no key. So give a key to put the cursor somewhere, and none for a mere
        refresh, or the cursor leaves the row the user has moved it to.

        The first rows, and rows that follow a sentence, start at the top unless there is a key.
        Without any row it says "Nothing here.", show_message() can say more. Ends show_loading()
        and show_message().
        """
        self._list.load(rows, key)

    def show_message(self, text: str) -> None:
        """Show a sentence instead of rows, for example why there are none.

        The rows are gone, ``highlighted`` is None. Ends show_loading().
        """
        self._list.show_message(text)

    def show_loading(self) -> None:
        """Show that rows are on their way. Rows that are already there stay.

        Without rows it says "Loading…" instead of what was there, with rows it adds a small sign.
        The next show_rows() or show_message() ends it.
        """
        self._list.show_loading()

    def move_to(self, key: Hashable) -> None:
        """Move the cursor to the row with this key, if it is there.

        A row that the filter hides counts as not there.
        """
        self._list.move_to(key)

    def focus(self, scroll_visible: bool = True) -> Self:
        self._list.focus(scroll_visible)
        return self

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        # Without a filter, escape means "back" to the screen.
        return self._bar.display if action == "end_filter" else True

    def _action_end_filter(self) -> None:
        """Show all rows again, with the cursor on the same one. Does nothing without a filter."""
        if not self._bar.display:
            return
        typing = self.screen.focused is self._input
        self._bar.display = False
        self._input.value = ""
        if typing:
            self._to_rows()
        self.refresh_bindings()

    def _to_rows(self) -> None:
        self.screen.set_focus(self._list, scroll_visible=False)

    def _start_filter(self) -> None:
        self._bar.display = True
        # Not self._input.focus(), which would move the focus later, see the slash binding.
        self.screen.set_focus(self._input, scroll_visible=False)

    # A screen with inputs of its own is not to hear about this one.
    def on_input_changed(self, event: Input.Changed) -> None:
        event.stop()

    def on_input_blurred(self, event: Input.Blurred) -> None:
        event.stop()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
