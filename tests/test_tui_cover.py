"""The cover in the description of a title, over the real app and backend and stand-ins."""

from dataclasses import replace

import pytest
from fakes import FRIEREN, FRIEREN_2, on_mal
from test_tui_about import LONG, SYNOPSIS, open_about
from tui_fakes import picture, until, wait_for

from anime_cli.tui import cover, pictures

pytestmark = pytest.mark.anyio

COVER = "https://example.com/frieren.jpg"
COVER_2 = "https://example.com/frieren-2.jpg"
FIRST = on_mal(FRIEREN, cover=COVER)
SECOND = on_mal(FRIEREN_2, cover=COVER_2)
RED, BLUE = (255, 0, 0), (0, 0, 255)
# In 80x24 the description has 78 columns, and the place for the cover half of its 24 rows.
PLACE = " " + "▀" * 17  # behind the padding of the description


@pytest.fixture(autouse=True)
def characters(monkeypatch):
    """Of 10 by 20 pixels, whatever the terminal that runs the tests says."""
    monkeypatch.setattr(pictures, "cell_size", lambda: (10, 20))


@pytest.fixture(autouse=True)
def two_covers(world):
    world.mal.titles = [FIRST, SECOND]
    world.covers.pictures = {COVER: picture("red"), COVER_2: picture("blue")}


def rows(app):
    """The lines of the screen, with all that is at their left."""
    return [strip.text.rstrip() for strip in app.screen._compositor.render_strips()]


def shown(app):
    """The colours of the cover on the screen as blocks, none without one."""
    return {
        tuple(segment.style.color.triplet)
        for strip in app.screen._compositor.render_strips()
        for segment in strip
        if "▀" in segment.text
    }


@pytest.mark.parametrize(
    ("width", "height", "cell", "expected"),
    [
        (91, 60, (10, 20), (29, 20)),  # 20 rows
        (78, 24, (10, 20), (17, 12)),  # half of the height of the window
        (33, 50, (10, 20), (16, 11)),  # half of the width of the description, as in 110x50
        (78, 24, (8, 20), (21, 12)),  # narrower characters
        (78, 24, (14, 28), (17, 12)),  # larger ones
    ],
)
def test_the_place_has_the_proportions_of_a_cover_within_its_limits(width, height, cell, expected):
    assert cover.place(width, height, cell) == expected


async def test_the_cover_stands_left_of_the_heading_and_above_the_synopsis(world):
    app = world.start()
    async with app.run_test(size=(80, 24)) as pilot:
        about = await open_about(pilot)
        about.show(FIRST)
        await until(pilot, lambda: shown(app) == {RED}, "the cover")
        await wait_for(pilot, SYNOPSIS)
        assert rows(app)[:14] == [
            f"{PLACE}  Frieren",
            f"{PLACE}  TV, 2023, 4 ep., airing, score 8.40",
            f"{PLACE}  Adventure, Fantasy",
            f"{PLACE}  Studio: Madhouse",
            *[PLACE] * 8,
            "",
            f" {SYNOPSIS}",
        ]


async def test_without_a_heading_only_genres_and_studio_stand_beside_it(world):
    app = world.start()
    async with app.run_test(size=(80, 24)) as pilot:
        about = await open_about(pilot, heading=False)
        about.show(FIRST)
        await until(pilot, lambda: shown(app), "the cover")
        await wait_for(pilot, SYNOPSIS)
        assert rows(app)[:3] == [
            f"{PLACE}  Adventure, Fantasy",
            f"{PLACE}  Studio: Madhouse",
            PLACE,
        ]
        assert rows(app)[13] == f" {SYNOPSIS}"


@pytest.mark.parametrize(
    ("size", "across", "down"),
    [((600, 425), 17, 6), ((200, 600), 8, 12)],
    ids=["lying", "narrow"],
)
async def test_the_picture_is_at_the_top_left_of_its_place(world, size, across, down):
    world.covers.pictures[COVER] = picture(size=size)
    app = world.start()
    async with app.run_test(size=(80, 24)) as pilot:
        about = await open_about(pilot)
        about.show(FIRST)
        await until(pilot, lambda: shown(app), "the cover")
        await wait_for(pilot, SYNOPSIS)
        blocks = [line.count("▀") for line in rows(app)[:12]]
        assert blocks == [across] * down + [0] * (12 - down)
        assert rows(app)[0].index("Frieren") == 20  # the text is beside the place, not the picture
        assert rows(app)[13] == f" {SYNOPSIS}"


async def test_the_cover_scrolls_with_the_text(world):
    world.mal.synopsis = LONG
    app = world.start()
    async with app.run_test(size=(80, 24)) as pilot:
        about = await open_about(pilot)
        about.show(replace(FIRST))
        await until(pilot, lambda: shown(app), "the cover")
        await wait_for(pilot, "Paragraph 0")
        about.scroll_relative(y=3, animate=False, immediate=True)
        await pilot.pause()
        assert rows(app)[0] == f"{PLACE}  Studio: Madhouse"
        assert [line.count("▀") for line in rows(app)[:11]] == [17] * 9 + [0] * 2
