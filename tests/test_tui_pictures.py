"""Pictures as the characters of a terminal, and what is sent to it beside them."""

import base64
import fcntl
import math
import os
import pty
import random
import re
import struct
import subprocess
import sys
import termios
import zlib
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image

from anime_cli.tui import pictures

CELL = (10, 20)  # pixels of a character
RED, GREEN, BLUE, YELLOW = (220, 40, 40), (40, 160, 60), (40, 70, 200), (240, 200, 40)
PLACEHOLDER = "\U0010eeee"
# The marks that the protocol lists for 0, 1, 2 and so on, as far as a cover needs them.
MARKS = [
    chr(code)
    for first, last in [
        (0x0305, 0x0305),
        (0x030D, 0x030E),
        (0x0310, 0x0310),
        (0x0312, 0x0312),
        (0x033D, 0x033F),
        (0x0346, 0x0346),
        (0x034A, 0x034C),
        (0x0350, 0x0352),
        (0x0357, 0x0357),
        (0x035B, 0x035B),
        (0x0363, 0x036F),
        (0x0483, 0x0484),
    ]
    for code in range(first, last + 1)
]


def data_of(picture, format="PNG", **options):
    data = BytesIO()
    picture.save(data, format, **options)
    return data.getvalue()


def cover(size=(425, 600)):
    """A picture that does not compress, so that its upload has many parts."""
    pixels = random.Random(1).randbytes(size[0] * size[1] * 3)
    return data_of(Image.frombytes("RGB", size, pixels))


def codes(upload):
    """The keys and the payload of each escape code of an upload."""
    found = re.findall(r"\x1b_G([^;\x1b]*);([^\x1b]*)\x1b\\", upload)
    assert "".join(f"\x1b_G{keys};{payload}\x1b\\" for keys, payload in found) == upload
    return [(dict(key.split("=") for key in keys.split(",")), payload) for keys, payload in found]


def sent(upload):
    """The picture that the terminal gets."""
    data = "".join(payload for _, payload in codes(upload))
    return Image.open(BytesIO(base64.b64decode(data, validate=True)))


def text(line):
    return "".join(segment.text for segment in line)


def test_the_first_part_of_an_upload_says_what_it_is():
    drawing = pictures.draw(cover(), 28, 20, CELL, real=True)

    (first, _), *others = codes(drawing.upload)

    assert first == {
        "a": "T",  # send it and place it
        "U": "1",  # where the placeholders are
        "q": "2",  # without an answer, which would arrive among the keys
        "f": "100",  # PNG
        "i": str(drawing.number),
        "c": "28",
        "r": "20",
        "m": "1",
    }
    assert len(others) > 2
    # Zellij reads the parts one by one and answers each that does not ask it to be quiet.
    middle, end = {"q": "2", "m": "1"}, {"q": "2", "m": "0"}
    assert [keys for keys, _ in others] == [middle] * (len(others) - 1) + [end]


def test_a_part_holds_4096_characters_at_most():
    drawing = pictures.draw(cover(), 28, 20, CELL, real=True)

    *full, last = [payload for _, payload in codes(drawing.upload)]

    assert {len(payload) for payload in full} == {4096}
    assert 0 < len(last) <= 4096 and len(last) % 4 == 0


def test_a_picture_that_fits_into_one_part_is_the_last_one_at_once():
    drawing = pictures.draw(data_of(Image.new("RGB", (425, 600), "red")), 14, 10, CELL, real=True)

    [(keys, _)] = codes(drawing.upload)

    assert (keys["a"], keys["m"]) == ("T", "0")


def test_the_picture_is_sent_in_the_size_of_its_place():
    drawing = pictures.draw(cover(), 28, 20, CELL, real=True)

    picture = sent(drawing.upload)

    assert (picture.format, picture.size) == ("PNG", (280, 400))


def test_a_small_picture_is_left_to_the_terminal_to_enlarge():
    drawing = pictures.draw(cover((85, 120)), 28, 20, CELL, real=True)

    assert sent(drawing.upload).size == (85, 120)
    assert (len(drawing.lines), drawing.lines[0].cell_length) == (20, 28)


def test_the_lines_say_which_picture_goes_where():
    drawing = pictures.draw(cover(), 28, 20, CELL, real=True)

    assert len(drawing.lines) == 20
    for row, line in enumerate(drawing.lines):
        assert line.cell_length == 28
        assert text(line) == "".join(PLACEHOLDER + MARKS[row] + MARKS[col] for col in range(28))
        # The colour of a placeholder is the number of its picture.
        colours = {segment.style.color.triplet for segment in line}
        assert [int.from_bytes(colour) for colour in colours] == [drawing.number]


def test_a_line_that_is_cut_keeps_every_character_whole():
    """Textual cuts lines where something covers a part of them."""
    line = pictures.draw(cover(), 28, 20, CELL, real=True).lines[3]
    cells = [PLACEHOLDER + MARKS[3] + MARKS[column] for column in range(28)]

    for start in range(28):
        for end in range(start + 1, 29):
            assert text(line.crop(start, end)) == "".join(cells[start:end]), (start, end)
    for cut in range(1, 28):
        left, right = line.divide([cut, 28])
        assert (text(left), text(right)) == ("".join(cells[:cut]), "".join(cells[cut:])), cut


def test_two_drawings_never_have_the_same_number():
    data = data_of(Image.new("RGB", (10, 14)))
    with ThreadPoolExecutor(8) as threads:
        drawings = list(threads.map(lambda _: pictures.draw(data, 2, 2, CELL, True), range(200)))

    assert len({drawing.number for drawing in drawings}) == 200


def test_the_terminal_is_told_to_forget_a_picture_without_answering():
    assert pictures.removal(70000) == "\x1b_Ga=d,d=I,i=70000,q=2\x1b\\"


def test_blocks_show_two_pixels_in_a_character_the_upper_one_in_front():
    picture = Image.new("RGB", (200, 200))
    # The border between the upper and the lower quarters runs through the middle of a row.
    picture.paste(RED, (0, 0, 100, 90))
    picture.paste(GREEN, (100, 0, 200, 90))
    picture.paste(BLUE, (0, 90, 100, 200))
    picture.paste(YELLOW, (100, 90, 200, 200))

    drawing = pictures.draw(data_of(picture), 20, 10, CELL, real=False)

    assert (drawing.upload, drawing.number) == ("", None)
    assert len(drawing.lines) == 10
    above, below = [RED] * 10 + [GREEN] * 10, [BLUE] * 10 + [YELLOW] * 10

    def seen(colour):
        return min((RED, GREEN, BLUE, YELLOW), key=lambda known: math.dist(known, colour.triplet))

    for row, line in enumerate(drawing.lines):
        assert text(line) == "▀" * 20
        assert [seen(cell.style.color) for cell in line] == (above if row < 5 else below), row
        assert [seen(cell.style.bgcolor) for cell in line] == (above if row < 4 else below), row
    away_from_the_borders = list(drawing.lines[1])[4].style
    assert math.dist(away_from_the_borders.color.triplet, RED) < 8
    assert math.dist(away_from_the_borders.bgcolor.triplet, RED) < 8


@pytest.mark.parametrize("real", [True, False], ids=["picture", "blocks"])
@pytest.mark.parametrize("cell", [(10, 20), (8, 20), (14, 28)])
@pytest.mark.parametrize(
    "size",
    [
        (425, 600),
        (600, 600),
        (900, 400),
        (20, 900),
        (900, 20),
        (2, 900),
        (900, 2),
        (30, 42),
        (1, 1),
    ],
)
def test_a_picture_is_as_large_as_it_fits_and_keeps_its_proportions(size, cell, real):
    columns, rows = 28, 20

    drawing = pictures.draw(data_of(Image.new("RGB", size)), columns, rows, cell, real)

    across, down = drawing.lines[0].cell_length, len(drawing.lines)
    assert {line.cell_length for line in drawing.lines} == {across}
    assert 1 <= across <= columns and 1 <= down <= rows
    assert across == columns or down == rows
    # Without rounding to whole characters, of which there is one at least.
    scale = min(columns * cell[0] / size[0], rows * cell[1] / size[1])
    assert abs(across - max(1, size[0] * scale / cell[0])) <= 0.5
    assert abs(down - max(1, size[1] * scale / cell[1])) <= 0.5
    if real:
        keys = codes(drawing.upload)[0][0]
        assert (keys["c"], keys["r"]) == (str(across), str(down))
        assert sent(drawing.upload).size in (size, (across * cell[0], down * cell[1]))


def test_a_place_with_more_characters_than_there_are_marks_is_not_filled():
    drawing = pictures.draw(data_of(Image.new("RGB", (900, 400))), 100, 90, CELL, real=True)

    keys = codes(drawing.upload)[0][0]
    assert (int(keys["c"]), int(keys["r"])) == (drawing.lines[0].cell_length, len(drawing.lines))
    assert (keys["c"], keys["r"]) == ("64", "14")


def png_chunk(kind, content):
    checksum = struct.pack(">I", zlib.crc32(kind + content))
    return struct.pack(">I", len(content)) + kind + content + checksum


def claiming(width, height):
    """A PNG of a few bytes that says it is this large."""
    head = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    pixels = png_chunk(b"IDAT", zlib.compress(bytes(100)))
    return b"\x89PNG\r\n\x1a\n" + png_chunk(b"IHDR", head) + pixels


def with_a_damaged_chunk(data):
    """Behind the pixels, where Pillow looks when it reads them and not when it opens."""
    end = data.index(b"IEND") - 4
    return data[:end] + png_chunk(b"iCCP", b"") + data[end:]


def cut_off(format):
    data = data_of(Image.new("RGB", (425, 600), "red"), format)
    return data[: len(data) // 2]


NO_PICTURES = {
    "nothing": b"",
    "an error page": b"<!DOCTYPE html><title>502 Bad Gateway</title>",
    "a JPEG that is cut off": cut_off("JPEG"),
    "a PNG that is cut off": cut_off("PNG"),
    "a WebP that is cut off": cut_off("WEBP"),
    "a damaged PNG": with_a_damaged_chunk(data_of(Image.new("RGB", (20, 30)))),
    "one that claims to be absurdly large": claiming(100_000, 100_000),
    "one that is absurdly large": data_of(Image.new("1", (4100, 4100))),
    "a format of another kind": data_of(Image.new("RGB", (20, 30)), "TIFF"),
    "PostScript, which Pillow hands to Ghostscript": (
        b"%!PS-Adobe-3.0 EPSF-3.0\n%%BoundingBox: 0 0 20 30\nshowpage\n%%EOF\n"
    ),
}


@pytest.mark.parametrize("data", NO_PICTURES.values(), ids=NO_PICTURES)
def test_data_that_is_no_picture_is_an_error(data):
    with pytest.raises(pictures.PictureError):
        pictures.draw(data, 28, 20, CELL, real=True)


def profile(colours):
    """The beginning of a colour profile, which says what kind of colours it is for."""
    return bytes(16) + colours + bytes(108)


RED_IN_CMYK = Image.new("RGB", (20, 30), RED).convert("CMYK")
MODES = {
    "grey": (Image.new("L", (20, 30), 90), "JPEG", {}),
    "grey with a profile": (
        Image.new("L", (20, 30), 90),
        "JPEG",
        {"icc_profile": profile(b"GRAY")},
    ),
    "CMYK": (RED_IN_CMYK, "JPEG", {}),
    "CMYK with a profile": (RED_IN_CMYK, "JPEG", {"icc_profile": profile(b"CMYK")}),
    "a palette": (Image.new("P", (20, 30), 1), "PNG", {}),
    "a palette with a transparent colour": (Image.new("P", (20, 30)), "GIF", {"transparency": 0}),
    "a palette that is partly transparent": (
        Image.new("P", (20, 30)),
        "PNG",
        {"transparency": bytes([128])},
    ),
    "transparency": (Image.new("RGBA", (20, 30), (*RED, 100)), "WEBP", {}),
    "grey with transparency": (Image.new("LA", (20, 30), (90, 100)), "PNG", {}),
    "black and white with a transparent colour": (
        Image.new("1", (20, 30)),
        "PNG",
        {"transparency": 0},
    ),
    "16 bits of grey with a transparent colour": (
        Image.new("I;16", (20, 30)),
        "PNG",
        {"transparency": 0},
    ),
}


@pytest.mark.parametrize("real", [True, False], ids=["picture", "blocks"])
@pytest.mark.parametrize(("picture", "format", "options"), MODES.values(), ids=MODES)
def test_the_colour_modes_of_covers_are_drawn(picture, format, options, real):
    drawing = pictures.draw(data_of(picture, format, **options), 2, 2, CELL, real)

    assert drawing.lines
    if real:
        # Only the pixels: what else the original had may not fit them any more.
        upload = sent(drawing.upload)
        assert upload.mode == "RGB"
        assert not {"icc_profile", "transparency"} & set(upload.info)


@pytest.mark.parametrize("format", ["JPEG", "PNG", "WEBP"])
def test_a_profile_of_rgb_colours_goes_along(format):
    """kitty shows the pixels by it, without it the colours of some covers would be off."""
    data = data_of(Image.new("RGB", (425, 600)), format, icc_profile=profile(b"RGB "))

    for columns in (14, 100):  # made smaller, and sent as it is
        drawing = pictures.draw(data, columns, 60, CELL, real=True)

        assert sent(drawing.upload).info["icc_profile"] == profile(b"RGB ")


def test_red_in_cmyk_stays_red():
    drawing = pictures.draw(data_of(RED_IN_CMYK, "JPEG"), 2, 2, CELL, real=True)

    assert math.dist(sent(drawing.upload).getpixel((5, 5)), RED) < 16


def test_what_pillow_complains_about_is_not_printed():
    """A warning would land in the middle of the interface."""
    exif = Image.Exif()
    exif[0x010F] = "A maker of cameras with a long name"
    damaged = data_of(Image.new("RGB", (20, 30)), "JPEG", exif=exif.tobytes()[:20])
    program = (
        "import sys; from anime_cli.tui import pictures; "
        "pictures.draw(sys.stdin.buffer.read(), 2, 2, (10, 20), True)"
    )
    package = str(Path(pictures.__file__).parents[2])
    path = os.pathsep.join(filter(None, [package, os.environ.get("PYTHONPATH")]))

    result = subprocess.run(
        [sys.executable, "-c", program],
        input=damaged,
        capture_output=True,
        env={**os.environ, "PYTHONPATH": path},
        timeout=60,
    )

    assert (result.returncode, result.stdout, result.stderr) == (0, b"", b"")


@pytest.mark.parametrize(
    ("environ", "real"),
    [
        ({"TERM": "xterm-kitty"}, True),
        ({"TERM": "xterm-ghostty"}, True),
        # tmux in kitty hands the variables of kitty on, but not the pictures
        ({"TERM": "tmux-256color", "KITTY_WINDOW_ID": "1", "KITTY_PID": "2"}, False),
        ({"TERM": "screen-256color", "TERM_PROGRAM": "ghostty"}, False),
        ({"TERM": "xterm-kitty", "ZELLIJ": "0"}, False),  # it keeps TERM and shows nothing
        ({"TERM": "xterm-256color", "COLORTERM": "truecolor"}, False),
        ({"TERM": "alacritty"}, False),
        ({}, False),
    ],
)
def test_which_terminals_get_real_pictures(environ, real):
    assert pictures.supported(environ) is real


@pytest.fixture
def resize(monkeypatch):
    """Put a pseudo-terminal in the place of the program's. Returns what sets its size."""
    ours, theirs = pty.openpty()
    with open(theirs, "w") as stream:
        monkeypatch.setattr(sys, "__stderr__", stream)

        def set_size(rows, columns, width, height):
            size = struct.pack("4H", rows, columns, width, height)
            fcntl.ioctl(theirs, termios.TIOCSWINSZ, size)

        yield set_size
    os.close(ours)


@pytest.mark.parametrize(
    ("window", "cell"),
    [
        ((24, 80, 640, 384), (8, 16)),
        ((46, 148, 1480, 874), (10, 19)),
        ((24, 80, 1125, 675), (14, 28)),  # with pixels to spare
        ((24, 80, 0, 0), (10, 20)),  # the terminal does not say
        ((0, 0, 0, 0), (10, 20)),
        ((24, 80, 40, 12), (10, 20)),  # nor can it be less than a pixel each
    ],
)
def test_the_size_of_a_character_is_asked_from_the_terminal(resize, window, cell):
    resize(*window)

    assert pictures.cell_size() == cell


@pytest.mark.parametrize("stream", ["nothing", "a file", "closed"])
def test_without_a_terminal_the_size_of_a_character_is_a_guess(stream, tmp_path, monkeypatch):
    with open(tmp_path / "output", "w") as file:
        if stream == "closed":
            file.close()
        monkeypatch.setattr(sys, "__stderr__", None if stream == "nothing" else file)

        assert pictures.cell_size() == (10, 20)
