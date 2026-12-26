"""A list with a filter, fast enough for shows with more than a thousand episodes."""

from collections.abc import Hashable, Sequence
from dataclasses import dataclass
from enum import Enum, auto
from typing import Any

from textual.containers import Vertical
from textual.message import Message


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
    cells: tuple[str, ...] = ()  # right-aligned columns after it, the last one matters most
    tone: Tone = Tone.NORMAL
    keywords: tuple[str, ...] = ()  # the filter finds these too, like the original title
    value: Any = None  # what the row stands for, for the screen that made it


class Browser(Vertical):
    """Shows rows, or a sentence when there are none. The filter opens with a slash.

    Calling focus() on it moves the focus to the rows inside.
    """

    class Highlighted(Message):
        """The cursor has moved to another row, or there is no row any more."""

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

    @property
    def highlighted(self) -> Row | None:
        raise NotImplementedError

    def show_rows(self, rows: Sequence[Row], key: Hashable | None = None) -> None:
        """Replace the rows. The filter stays as it is.

        The cursor goes to the row with this key. Without a key it stays on its row, or on its
        place in the list if that row is gone.
        """
        raise NotImplementedError

    def show_message(self, text: str) -> None:
        """Show a sentence instead of rows, for example why there are none."""
        raise NotImplementedError

    def show_loading(self) -> None:
        """Show that rows are on their way. Rows that are already there stay."""
        raise NotImplementedError

    def move_to(self, key: Hashable) -> None:
        """Move the cursor to the row with this key, if it is there."""
        raise NotImplementedError
