import pytest

from anime_cli.text import clock, printable


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Frieren: Beyond Journey’s End", "Frieren: Beyond Journey’s End"),
        ("葬送の\u3000フリーレン", "葬送の フリーレン"),
        ("One\n\tPiece ", "One Piece"),
        ("\x1b[31mred\x1b[0m", "[31mred[0m"),
    ],
)
def test_printable(text, expected):
    assert printable(text) == expected


@pytest.mark.parametrize(
    ("seconds", "expected"), [(0, "0:00"), (5.9, "0:05"), (754, "12:34"), (3723, "1:02:03")]
)
def test_clock(seconds, expected):
    assert clock(seconds) == expected
