"""Draws a picture with the characters of a terminal.

A terminal that knows kitty's graphics protocol shows the picture itself. It gets the data once,
beside the text, under a number. Where the picture goes is said by ordinary characters, the
placeholders of the protocol: their colour is the number, the marks on them are the row and the
column. Textual can move, cut and cover them like any text. Elsewhere a character shows two pixels.

https://sw.kovidgoyal.net/kitty/graphics-protocol/#unicode-placeholders
"""

import base64
import fcntl
import random
import struct
import sys
import termios
import warnings
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass
from io import BytesIO
from itertools import count

from PIL import Image
from rich.color import Color
from rich.segment import Segment
from rich.style import Style
from textual.strip import Strip

_PLACEHOLDER = "\U0010eeee"
# The marks for 0, 1, 2 and so on, as the protocol lists them. A real picture is never wider or
# higher than there are marks, a cover does not need more.
_MARKS = (
    "\u0305\u030d\u030e\u0310\u0312\u033d\u033e\u033f\u0346\u034a\u034b\u034c\u0350\u0351\u0352\u0357"
    "\u035b\u0363\u0364\u0365\u0366\u0367\u0368\u0369\u036a\u036b\u036c\u036d\u036e\u036f\u0483\u0484"
    "\u0485\u0486\u0487\u0592\u0593\u0594\u0595\u0597\u0598\u0599\u059c\u059d\u059e\u059f\u05a0\u05a1"
    "\u05a8\u05a9\u05ab\u05ac\u05af\u05c4\u0610\u0611\u0612\u0613\u0614\u0615\u0616\u0617\u0657\u0658"
)
# What covers come in. Pillow reads far more, and hands PostScript to Ghostscript.
_FORMATS = ("JPEG", "PNG", "WEBP", "GIF")
_LARGEST = 16_000_000  # pixels, much more than a cover has, and decoding them takes memory
# draw() prints nothing, also not what Pillow warns about some pictures. catch_warnings() would not
# do: draw() runs in threads, and they share the filters.
warnings.filterwarnings("ignore", module=r"PIL\.")
# Other programs in the same window have pictures too, so do not start where everybody does.
_numbers = count(random.randrange(0x010000, 0xF00000))


class PictureError(Exception):
    """The data is not a picture that can be shown."""


@dataclass(frozen=True, slots=True)
class Drawing:
    lines: tuple[Strip, ...]  # all equally wide, only the picture without the rest of its place
    upload: str = ""  # has to reach the terminal before the lines do, empty for blocks
    number: int | None = None  # of the picture in the terminal, None for blocks


def supported(environ: Mapping[str, str]) -> bool:
    """Whether the terminal shows real pictures, judged by the variables that it sets."""
    # Not by KITTY_WINDOW_ID: tmux hands that on, but not the pictures. Zellij even keeps TERM.
    return environ.get("TERM") in ("xterm-kitty", "xterm-ghostty") and "ZELLIJ" not in environ


def cell_size() -> tuple[int, int]:
    """Return the width and the height of a character in pixels, a guess if nobody knows them."""
    with suppress(OSError, TypeError, ValueError):  # there is no terminal
        size = fcntl.ioctl(sys.__stderr__, termios.TIOCGWINSZ, bytes(8))
        rows, columns, width, height = struct.unpack("4H", size)
        if rows and columns and width >= columns and height >= rows:
            return width // columns, height // rows
    return 10, 20


def draw(data: bytes, columns: int, rows: int, cell: tuple[int, int], real: bool) -> Drawing:
    """Draw a picture as large as it fits into a place, without distorting it.

    ``real`` is for terminals that are supported(). It takes up to 50 ms, so it has no place in
    the thread of the interface. Raises PictureError.
    """
    try:
        source = Image.open(BytesIO(data), formats=_FORMATS)
        if source.width * source.height > _LARGEST:
            raise ValueError("the picture is too large")
        source.load()
        # Only the pixels go along: a transparent colour would make holes in them, and with some
        # of these save() fails.
        profile = source.info.get("icc_profile")
        source.info.clear()
        picture = source.convert("RGB")
    except Exception as error:  # decoders raise all kinds of them for data that they cannot read
        raise PictureError(str(error)) from error
    if profile and profile[16:20] == b"RGB ":  # kitty goes by it, one of grey or CMYK does not fit
        picture.info["icc_profile"] = profile
    if real:
        columns, rows = min(columns, len(_MARKS)), min(rows, len(_MARKS))
    width, height = cell
    scale = min(columns * width / picture.width, rows * height / picture.height)
    across = max(1, min(columns, round(picture.width * scale / width)))
    down = max(1, min(rows, round(picture.height * scale / height)))
    return (_real if real else _blocks)(picture, across, down, cell)


def removal(number: int) -> str:
    """Return what makes the terminal forget a picture that is not shown any more."""
    return f"\x1b_Ga=d,d=I,i={number},q=2\x1b\\"


def _real(picture: Image.Image, columns: int, rows: int, cell: tuple[int, int]) -> Drawing:
    width, height = columns * cell[0], rows * cell[1]
    if width < picture.width:  # else the terminal enlarges it, there is no point in sending more
        picture = picture.resize((width, height), Image.Resampling.LANCZOS)
    png = BytesIO()
    picture.save(png, "PNG", compress_level=1)
    data = base64.standard_b64encode(png.getvalue()).decode()
    number = next(_numbers)
    # The first part says what it is: a PNG with this number, to be shown by placeholders in so
    # many columns and rows. No part may be answered, an answer would arrive among the keys. kitty
    # would do with q=2 on the first one, Zellij needs it on each.
    head = f"a=T,U=1,f=100,i={number},c={columns},r={rows},"
    parts = [data[at : at + 4096] for at in range(0, len(data), 4096)]
    upload = "".join(
        f"\x1b_G{'' if index else head}q=2,m={int(index < len(parts) - 1)};{part}\x1b\\"
        for index, part in enumerate(parts)
    )
    style = Style(color=Color.from_rgb(*number.to_bytes(3, "big")))
    # A segment for every character: Textual cuts lines where something covers a part of them,
    # and in a longer segment Rich can cut between a placeholder and its marks.
    lines = (
        Strip([Segment(f"{_PLACEHOLDER}{row}{column}", style) for column in _MARKS[:columns]])
        for row in _MARKS[:rows]
    )
    return Drawing(tuple(lines), upload, number)


def _blocks(picture: Image.Image, columns: int, rows: int, cell: tuple[int, int]) -> Drawing:
    pixels = picture.resize((columns, rows * 2), Image.Resampling.LANCZOS).tobytes()

    def colour(column: int, line: int) -> Color:
        start = (line * columns + column) * 3
        return Color.from_rgb(*pixels[start : start + 3])

    lines = (
        Strip(
            Segment("▀", Style(color=colour(column, 2 * row), bgcolor=colour(column, 2 * row + 1)))
            for column in range(columns)
        )
        for row in range(rows)
    )
    return Drawing(tuple(lines))
