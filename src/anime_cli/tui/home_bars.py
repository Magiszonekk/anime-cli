"""The lines above the lists of the main screen: the tabs, and the choices under them.

Neither takes the focus, keys for them are bound by the screen. Both name these keys and mark them
with a colour, but not while an input has the focus and would take them. The screen says when.
"""

from collections.abc import Iterable, Sequence

from textual import events
from textual.content import Content
from textual.message import Message
from textual.reactive import reactive
from textual.widget import Widget

from anime_cli.text import printable


class TabBar(Widget):
    """The tabs with their numbers, a line under the one that is shown, the account on the right.

    A click on a name or on the line under it sends Chosen.
    """

    class Chosen(Message):
        def __init__(self, tab: int) -> None:
            super().__init__()
            self.tab = tab

    COMPONENT_CLASSES = {
        "tabs--key",
        "tabs--name",
        "tabs--active",
        "tabs--account",
        "tabs--line",
        "tabs--mark",
    }
    DEFAULT_CSS = """
    TabBar {
        height: 2;
        text-wrap: nowrap;
        text-overflow: clip;

        & > .tabs--key { color: $primary; }
        /* Not $text-muted: in a part of a text it does not know the background it is on. */
        & > .tabs--name { color: $foreground-muted; }
        & > .tabs--active { color: $foreground; text-style: bold; }
        & > .tabs--account { color: $foreground-muted; }
        & > .tabs--line { color: $foreground 20%; }
        & > .tabs--mark { color: $primary; }
        &:ansi > .tabs--name { color: $foreground; text-style: dim; }
        &:ansi > .tabs--account { color: $foreground; text-style: dim; }
        &:ansi > .tabs--line { color: $foreground; text-style: dim; }
    }
    """

    active: reactive[int] = reactive(0)
    account: reactive[str] = reactive("")  # empty while there is none
    keys_work: reactive[bool] = reactive(True)

    def __init__(self, names: Sequence[str]) -> None:
        super().__init__()
        self._names = tuple(names)

    def render(self) -> Content:
        width = self.size.width
        places = self._places()
        parts: list[str | tuple[str, str]] = []
        end = 0
        key = ".tabs--key" if self.keys_work else ".tabs--name"
        for index, (name, place) in enumerate(zip(self._names, places, strict=True)):
            style = ".tabs--active" if index == self.active else ".tabs--name"
            parts += [" " * (place.start - end), (f"{index + 1} ", key), (name, style)]
            end = place.stop
        account = (printable(self.account), ".tabs--account")
        gap = width - end - Content(account[0]).cell_length - 1
        if account[0] and gap >= 3:  # else it would look like one more tab
            parts += [" " * gap, account]
        mark = places[self.active]
        parts += [
            "\n",
            ("─" * mark.start, ".tabs--line"),
            ("━" * len(mark), ".tabs--mark"),
            ("─" * max(width - mark.stop, 0), ".tabs--line"),
        ]
        return Content.assemble(*parts)

    def on_click(self, event: events.Click) -> None:
        # A column of the gap on either side counts too, the names are short.
        places = [range(place.start - 1, place.stop + 1) for place in self._places()]
        if (tab := _clicked(self, event, places)) is not None:
            self.post_message(self.Chosen(tab))

    def _places(self) -> list[range]:
        return _places((len(name) + 2 for name in self._names), gap=3)  # 2 for the number


class Choices(Widget):
    """Labels in a line with the chosen one in brackets, like the seasons around one.

    The arrows at both ends are the keys. A click on one or on another label sends Chosen.
    """

    class Chosen(Message):
        def __init__(self, step: int) -> None:
            super().__init__()
            self.step = step  # how many places it is from the one in brackets

    COMPONENT_CLASSES = {"choices--key", "choices--other", "choices--chosen", "choices--bracket"}
    DEFAULT_CSS = """
    Choices {
        height: 1;
        text-wrap: nowrap;
        text-overflow: clip;

        & > .choices--key { color: $primary; }
        & > .choices--other { color: $foreground-muted; }
        & > .choices--chosen { color: $foreground; text-style: bold; }
        & > .choices--bracket { color: $primary; text-style: bold; }
        &:ansi > .choices--other { color: $foreground; text-style: dim; }
    }
    """

    keys_work: reactive[bool] = reactive(True)

    def __init__(self) -> None:
        super().__init__()
        self._labels: tuple[str, ...] = ()
        self._chosen = 0

    def show(self, labels: Sequence[str], chosen: int) -> None:
        self._labels, self._chosen = tuple(labels), chosen
        self.refresh()

    def render(self) -> Content:
        key = ".choices--key" if self.keys_work else ".choices--other"
        parts: list[str | tuple[str, str]] = [" ", ("←", key), " "]
        for index, label in enumerate(self._labels):
            # As wide either way, so that nothing moves when another one is chosen.
            if index == self._chosen:
                bracket = ".choices--bracket"
                parts += [("[ ", bracket), (label, ".choices--chosen"), (" ]", bracket), " "]
            else:
                parts += [(f"  {label}  ", ".choices--other"), " "]
        return Content.assemble(*parts, ("→", key))

    def on_click(self, event: events.Click) -> None:
        places = _places([1, *(len(label) + 4 for label in self._labels), 1], gap=1)
        steps = [-1, *(index - self._chosen for index in range(len(self._labels))), 1]
        index = _clicked(self, event, places)
        if index is not None and steps[index]:
            self.post_message(self.Chosen(steps[index]))


def _places(widths: Iterable[int], gap: int) -> list[range]:
    """The columns of labels that follow each other from column 1, with ``gap`` between them."""
    places, start = [], 1
    for width in widths:
        places.append(range(start, start + width))
        start += width + gap
    return places


def _clicked(widget: Widget, event: events.Click, places: list[range]) -> int | None:
    offset = event.get_content_offset(widget)
    if offset is None or event.button != 1:
        return None
    return next((index for index, place in enumerate(places) if offset.x in place), None)
