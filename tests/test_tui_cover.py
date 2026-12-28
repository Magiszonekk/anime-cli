"""The cover in the description of a title, over the real app and backend and stand-ins."""

import base64
import re
import threading
from contextlib import nullcontext
from dataclasses import replace
from io import BytesIO

import pytest
from fakes import FRIEREN, FRIEREN_2, on_mal
from PIL import Image
from rich.segment import Segment
from test_tui_about import LONG, SYNOPSIS, after_a_moment, open_about
from textual.screen import Screen
from textual.strip import Strip
from textual.widgets import Static
from textual.widgets._toast import Toast
from tui_fakes import picture, screen_text, until, wait_for

from anime_cli.mal import MalError
from anime_cli.tui import background, cover, pictures

pytestmark = pytest.mark.anyio

COVER = "https://example.com/frieren.jpg"
COVER_2 = "https://example.com/frieren-2.jpg"
FIRST = on_mal(FRIEREN, cover=COVER)
SECOND = on_mal(FRIEREN_2, cover=COVER_2)
NO_PICTURE = on_mal(FRIEREN)  # MyAnimeList has none of it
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


@pytest.fixture(autouse=True)
def nothing_in_the_way(monkeypatch):
    """Of what would turn real pictures into blocks, wherever the tests are run."""
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.delenv("ZELLIJ", raising=False)


def kitty(world, monkeypatch):
    """Make the app run as in kitty, which shows real pictures."""
    monkeypatch.setenv("TERM", "xterm-kitty")
    monkeypatch.setenv("COLORTERM", "truecolor")
    return world.start()


class Terminal:
    """What reaches the terminal of an app: the pictures, and the lines that show them.

    The driver of the tests writes nothing, so both are watched on their way.
    """

    def __init__(self, app, monkeypatch):
        self.app = app
        self.log = []  # "send" or "forget" with a number, "paint" with the numbers then shown
        self.pictures = []  # the data of each one sent, as it was written
        self.text = []  # what each repaint writes, without the colours
        self.ending = False  # the screen with the lines is about to be left
        self._paint = app._display
        monkeypatch.setattr(app._driver, "write", self.write)
        monkeypatch.setattr(app, "_display", self.display)

    def write(self, data):
        if data.startswith("\x1b_Ga=T"):
            self.pictures.append(data)
            self.log.append(("send", int(re.search(r"i=(\d+)", data)[1])))
        for number in re.findall(r"a=d,d=I,i=(\d+)", data):
            assert self.ending or int(number) not in self.painted, (
                f"removed while shown: {self.log}"
            )
            self.log.append(("forget", int(number)))

    def display(self, screen, renderable):
        self._paint(screen, renderable)
        if renderable is not None and not self.app._batch_count:
            shown = numbers(self.app)
            assert self.ending or shown <= self.held, f"shown, but not there: {self.log}"
            self.log.append(("paint", shown))
            written = renderable.render_segments(self.app.console)
            self.text.append(re.sub(r"\x1b\[[\d;?]*[A-Za-z]", "", written))

    @property
    def painted(self):
        return next((what for kind, what in reversed(self.log) if kind == "paint"), set())

    @property
    def held(self):
        """The numbers of the pictures that the terminal has not been told to forget."""
        sent = {number for kind, number in self.log if kind == "send"}
        return sent - {number for kind, number in self.log if kind == "forget"}


def numbers(app):
    """The numbers of the pictures that the lines on the screen ask for."""
    return {
        int.from_bytes(bytes(segment.style.color.triplet))
        for strip in app.screen._compositor.render_strips()
        for segment in strip
        if "\U0010eeee" in segment.text
    }


def rows(app):
    """The lines of the screen, with all that is at their left."""
    return [strip.text.rstrip() for strip in app.screen._compositor.render_strips()]


def drawn(app):
    """The columns and rows of the cover on the screen as blocks."""
    counts = [count for line in rows(app) if (count := line.count("▀"))]
    return (max(counts), len(counts)) if counts else (0, 0)


def pixels(upload):
    """The size of the PNG in an upload."""
    data = "".join(re.findall(r";([^\x1b]*)\x1b", upload))
    return Image.open(BytesIO(base64.standard_b64decode(data))).size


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


async def test_moving_through_a_list_loads_only_the_cover_it_stops_at(world, monkeypatch):
    monkeypatch.setattr("anime_cli.tui.about._DELAY", 1.0)  # longer than the moves take under load
    app = world.start()
    async with app.run_test(size=(80, 24)) as pilot:
        about = await open_about(pilot)
        for title in (FIRST, SECOND, FIRST, SECOND):
            about.show(title)
            await pilot.pause()
        await until(pilot, lambda: shown(app) == {BLUE}, "the cover")
        assert world.covers.asked == [COVER_2]


async def test_in_a_narrow_window_the_main_screen_loads_nothing(world):
    app = world.start()
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.press("3")  # the season, with the cursor on its first title
        await wait_for(pilot, "Frieren Season 2")
        await after_a_moment(pilot, world)
        assert world.covers.asked == []

        await pilot.resize_terminal(120, 30)
        await until(pilot, lambda: shown(app) == {RED}, "the cover")
        assert world.covers.asked == [COVER]


async def test_nothing_is_loaded_while_another_screen_is_on_top(world):
    app = world.start()
    async with app.run_test(size=(80, 24)) as pilot:
        about = await open_about(pilot)
        await app.push_screen(Screen())
        about.show(FIRST)
        await after_a_moment(pilot, world)
        assert world.covers.asked == []

        await app.pop_screen()
        await until(pilot, lambda: shown(app) == {RED}, "the cover")


async def test_the_place_is_there_while_the_picture_is_on_its_way(world):
    world.covers.responds.clear()
    app = world.start()
    async with app.run_test(size=(80, 24)) as pilot:
        about = await open_about(pilot)
        about.show(FIRST)
        await wait_for(pilot, SYNOPSIS)
        await until(pilot, lambda: world.covers.asked, "the request")
        before = rows(app)
        assert before[0] == " " * 20 + "Frieren" and not shown(app)

        world.covers.responds.set()
        await until(pilot, lambda: shown(app) == {RED}, "the cover")
        assert [line[20:] for line in rows(app)] == [line[20:] for line in before]  # no jump


async def test_the_place_of_a_title_of_the_video_site_is_there_before_its_address(world):
    world.mal.responds.clear()
    app = world.start()
    async with app.run_test(size=(80, 24)) as pilot:
        about = await open_about(pilot)
        about.show(FRIEREN)  # the address comes with the description
        await until(pilot, lambda: rows(app)[0] == " " * 20 + "Frieren", "the place")
        await wait_for(pilot, "Loading…")
        assert world.covers.asked == []

        world.mal.responds.set()
        await until(pilot, lambda: shown(app) == {RED}, "the cover")
        assert rows(app)[0] == f"{PLACE}  Frieren"
        assert world.covers.asked == [COVER]


@pytest.mark.parametrize(
    ("title", "client_id", "error", "sentence"),
    [
        (NO_PICTURE, "id", None, SYNOPSIS),
        (replace(FRIEREN, mal_id=None), "id", None, "no single entry"),
        (FRIEREN, None, None, "need a valid MyAnimeList Client ID"),
        (FRIEREN, "id", MalError("Could not reach it."), "Could not reach it."),
    ],
    ids=["no picture", "no MAL id", "no Client ID", "no description"],
)
async def test_there_is_no_place_when_there_will_be_no_cover(
    world, title, client_id, error, sentence
):
    world.mal.titles = [NO_PICTURE]  # as the description of FRIEREN has it
    world.client_id, world.mal.error = client_id, error
    app = world.start()
    async with app.run_test(size=(80, 24)) as pilot:
        about = await open_about(pilot)
        about.show(title)
        await wait_for(pilot, sentence)
        await until(pilot, lambda: rows(app)[0] == " Frieren", "the name, with nothing before it")
        await until(pilot, lambda: about._wait is None and not about._asking, "the end of it")
        assert rows(app)[0] == " Frieren"
        assert world.covers.asked == []


async def test_a_title_that_brings_its_address_has_its_cover_also_without_a_description(world):
    world.mal.error = MalError("Could not reach it.")
    app = world.start()
    async with app.run_test(size=(80, 24)) as pilot:
        about = await open_about(pilot)
        about.show(FIRST)
        await until(pilot, lambda: shown(app) == {RED}, "the cover")
        await wait_for(pilot, "Could not reach it.")
        assert rows(app)[0] == f"{PLACE}  Frieren"


@pytest.mark.parametrize("data", [None, b"<html>Not found</html>"], ids=["no answer", "no image"])
async def test_a_cover_that_cannot_be_loaded_or_drawn_leaves_no_trace(world, data):
    if data is None:
        del world.covers.pictures[COVER]  # which ends in a MalError
    else:
        world.covers.pictures[COVER] = data
    app = world.start()
    async with app.run_test(size=(80, 24), notifications=True) as pilot:
        about = await open_about(pilot)
        about.show(FIRST)
        await wait_for(pilot, SYNOPSIS)
        await until(pilot, lambda: world.covers.asked, "the request")
        await until(pilot, lambda: rows(app)[0] == " Frieren", "the place to go")
        assert rows(app)[5] == f" {SYNOPSIS}"  # just as without a cover
        assert not app.screen.query(Toast)
        await after_a_moment(pilot, world)
        assert world.covers.asked == [COVER]


@pytest.mark.parametrize("again", ["shown again", "titles changed"])
async def test_a_cover_that_could_not_be_loaded_is_tried_again(world, again):
    del world.covers.pictures[COVER]
    app = world.start()
    async with app.run_test(size=(80, 24)) as pilot:
        await until(pilot, lambda: app._list_job is None)  # the news of the start is out
        about = await open_about(pilot)
        about.show(FIRST)
        await until(pilot, lambda: world.covers.asked and rows(app)[0] == " Frieren", "it to fail")

        world.covers.pictures[COVER] = picture("red")
        if again == "shown again":
            about.show(FIRST)
        else:
            app.titles_changed.publish(None)
        await until(pilot, lambda: shown(app) == {RED}, "the cover")


async def test_a_failure_from_before_a_change_does_not_stay(world, monkeypatch):
    load, changed, asked = world.covers.load, threading.Event(), []

    def the_first_fails_late(address):
        asked.append(address)
        if len(asked) == 1:
            assert changed.wait(10)
            raise MalError("Could not load the cover.")
        return load(address)

    monkeypatch.setattr(world.covers, "load", the_first_fails_late)
    app = world.start()
    async with app.run_test(size=(80, 24)) as pilot:
        await until(pilot, lambda: app._list_job is None)  # the news of the start is out
        about = await open_about(pilot)
        about.show(FIRST)
        await until(pilot, lambda: asked, "the request")
        news = []
        app.titles_changed.subscribe(about, news.append)
        app.account_changed()
        await until(pilot, lambda: news and app._list_job is None, "the news")
        await pilot.pause()  # all of it, so that nothing asks again after the failure
        changed.set()
        await until(pilot, lambda: shown(app) == {RED}, "the cover")


async def test_the_picture_of_the_title_before_is_gone_at_once(world):
    app = world.start()
    async with app.run_test(size=(80, 24)) as pilot:
        about = await open_about(pilot)
        about.show(FIRST)
        await until(pilot, lambda: shown(app) == {RED}, "the cover")
        world.covers.responds.clear()

        about.show(SECOND)
        await until(pilot, lambda: rows(app)[0].endswith("Frieren Season 2"), "the next title")
        assert not shown(app)
        assert rows(app)[0] == " " * 20 + "Frieren Season 2"  # the place stays
        world.covers.responds.set()
        await until(pilot, lambda: shown(app) == {BLUE}, "the cover")


@pytest.mark.parametrize("late", ["a picture", "a failure"])
async def test_what_comes_late_for_an_earlier_title_changes_nothing(world, monkeypatch, late):
    if late == "a failure":
        del world.covers.pictures[COVER]
    load = world.covers.load
    turns = {address: threading.Event() for address in (COVER, COVER_2)}

    def one_by_one(address):
        assert turns[address].wait(10)
        return load(address)

    monkeypatch.setattr(world.covers, "load", one_by_one)
    app = world.start()
    async with app.run_test(size=(80, 24)) as pilot:
        about = await open_about(pilot)
        about.show(FIRST)
        await until(pilot, lambda: about._cover._loading, "the request")
        about.show(SECOND)
        await until(pilot, lambda: len(about._cover._loading) == 2, "the next request")
        turns[COVER_2].set()
        await until(pilot, lambda: shown(app) == {BLUE}, "the cover")

        turns[COVER].set()
        await until(pilot, lambda: not about._cover._loading, "the late one")
        await pilot.pause()
        assert shown(app) == {BLUE}


async def test_a_reloaded_list_leaves_the_picture_where_it_is(world, monkeypatch):
    app = kitty(world, monkeypatch)
    async with app.run_test(size=(120, 30)) as pilot:
        terminal = Terminal(app, monkeypatch)
        await pilot.press("3")  # the season, with the cursor on the first title
        await until(pilot, lambda: terminal.painted, "the lines")
        [number] = terminal.painted
        before = len(terminal.log)

        await pilot.press("r")
        season = app.screen._season
        await until(pilot, lambda: len(world.mal.asked) == 2 and not season._jobs, "the reload")
        app.titles_changed.publish(None)
        await pilot.pause()
        assert all(entry == ("paint", {number}) for entry in terminal.log[before:])
        assert world.covers.asked == [COVER]


async def test_a_real_picture_is_sent_before_its_lines_and_forgotten_after_them(world, monkeypatch):
    app = kitty(world, monkeypatch)
    async with app.run_test(size=(80, 24)) as pilot:
        terminal = Terminal(app, monkeypatch)
        about = await open_about(pilot)
        about.show(FIRST)
        await until(pilot, lambda: terminal.painted, "the lines")
        [first] = terminal.painted
        assert terminal.log.index(("send", first)) < terminal.log.index(("paint", {first}))
        assert terminal.held == {first}

        about.show(SECOND)
        await until(pilot, lambda: ("forget", first) in terminal.log, "the removal")
        await until(pilot, lambda: terminal.painted, "the next lines")
        [second] = terminal.painted
        assert terminal.held == {second} and second != first

        about.show(None)
        await until(pilot, lambda: not terminal.held, "the last removal")


async def test_a_move_of_the_cursor_forgets_a_picture_only_after_its_lines(world, monkeypatch):
    app = kitty(world, monkeypatch)
    async with app.run_test(size=(120, 30)) as pilot:
        terminal = Terminal(app, monkeypatch)
        await pilot.press("3")  # the season
        await until(pilot, lambda: terminal.painted, "the lines")
        for key in ("down", "up", "down"):
            [before] = terminal.painted
            await pilot.press(key)
            await until(pilot, lambda old=before: terminal.painted - {old}, "the next picture")
            await until(pilot, lambda: terminal.held == terminal.painted, "the old one to go")


async def test_the_picture_of_a_closed_screen_is_forgotten(world, monkeypatch):
    app = kitty(world, monkeypatch)
    async with app.run_test(size=(80, 24)) as pilot:
        terminal = Terminal(app, monkeypatch)
        about = await open_about(pilot)
        about.show(FIRST)
        await until(pilot, lambda: terminal.painted, "the lines")
        [number] = terminal.painted
        app.pop_screen()
        await until(pilot, lambda: ("forget", number) in terminal.log, "the removal")
        assert not terminal.held


@pytest.mark.parametrize(
    "leaving", ["by a key", "by a signal", "by a crash", "by a crash in a thread"]
)
async def test_the_terminal_forgets_the_pictures_when_the_program_ends(world, monkeypatch, leaving):
    app = kitty(world, monkeypatch)
    with pytest.raises(ZeroDivisionError) if "crash" in leaving else nullcontext():
        async with app.run_test(size=(80, 24)) as pilot:
            terminal = Terminal(app, monkeypatch)
            below = await open_about(pilot)
            below.show(FIRST)
            await until(pilot, lambda: terminal.painted, "the lines")
            above = await open_about(pilot)
            above.show(SECOND)
            await until(pilot, lambda: len(terminal.held) == 2 and terminal.painted, "both")

            # Textual goes back to the other screen of the terminal before it removes any widget,
            # and from there the pictures cannot be reached. So they go while their lines are there.
            terminal.ending = True
            if leaving == "by a key":
                await pilot.press("q")
            elif leaving == "by a signal":
                app.leave()  # what the handler of the signal calls
            elif leaving == "by a crash":
                above.call_later(lambda: 1 / 0)
            else:
                background.run(above, lambda: 1 / 0, print)
            await until(pilot, lambda: not terminal.held, "the removals")
    # Out here, because what fails in the block is lost when the crash is raised on the way out.
    assert not terminal.held


async def test_after_a_suspension_the_picture_is_sent_again_and_painted(world, monkeypatch):
    app = kitty(world, monkeypatch)
    async with app.run_test(size=(80, 24)) as pilot:
        terminal = Terminal(app, monkeypatch)
        about = await open_about(pilot)
        about.show(FIRST)
        await until(pilot, lambda: terminal.painted, "the lines")
        [number] = terminal.painted
        before, painted = len(terminal.log), len(terminal.text)

        app.app_resume_signal.publish(app)  # as Textual does after ctrl+z and fg
        await until(pilot, lambda: ("paint", {number}) in terminal.log[before:], "the lines")
        assert terminal.log[before] == ("send", number)
        assert terminal.pictures == [terminal.pictures[0]] * 2
        # The terminal shows an empty screen by then, so all of it has to be written again.
        await until(pilot, lambda: SYNOPSIS in "".join(terminal.text[painted:]), "the text")


@pytest.mark.parametrize(
    ("environ", "real"),
    [
        ({"TERM": "xterm-kitty", "COLORTERM": "truecolor"}, True),
        ({"TERM": "xterm-ghostty", "COLORTERM": "truecolor"}, True),
        ({"TERM": "xterm-kitty", "COLORTERM": ""}, False),  # 256 colours cannot say a number
        ({"TERM": "xterm-kitty", "COLORTERM": "truecolor", "NO_COLOR": "1"}, False),
        ({"TERM": "xterm-256color", "COLORTERM": "truecolor"}, False),
    ],
    ids=["kitty", "Ghostty", "256 colours", "no colour", "another terminal"],
)
async def test_real_pictures_only_where_they_can_be_shown(world, monkeypatch, environ, real):
    for name, value in environ.items():
        monkeypatch.setenv(name, value)
    app = world.start()
    async with app.run_test(size=(80, 24)) as pilot:
        terminal = Terminal(app, monkeypatch)
        about = await open_about(pilot)
        about.show(FIRST)
        await until(pilot, lambda: terminal.painted if real else shown(app), "the cover")
        assert bool(terminal.pictures) is real


async def test_another_size_of_the_window_gives_the_picture_another_size(world, monkeypatch):
    monkeypatch.setattr("anime_cli.tui.about._DELAY", 1.0)  # longer than the steps take under load
    app = kitty(world, monkeypatch)
    async with app.run_test(size=(80, 24)) as pilot:
        terminal = Terminal(app, monkeypatch)
        about = await open_about(pilot)
        about.show(FIRST)
        await until(pilot, lambda: terminal.painted, "the lines")
        [first] = terminal.painted
        for height in (30, 36, 40):  # as from dragging the edge
            await pilot.resize_terminal(80, height)
        await until(pilot, lambda: terminal.painted - {first}, "the new picture")
        await until(pilot, lambda: terminal.held == terminal.painted, "the old one to go")
        assert len(terminal.pictures) == 2  # none for the sizes in between
        assert "c=28,r=20," in terminal.pictures[1]
        assert pixels(terminal.pictures[1]) == (280, 400)
        assert world.mal.described == [FRIEREN.mal_id]


async def test_other_letters_get_a_picture_of_their_size(world, monkeypatch):
    app = kitty(world, monkeypatch)
    async with app.run_test(size=(80, 24)) as pilot:
        terminal = Terminal(app, monkeypatch)
        about = await open_about(pilot)
        about.show(FIRST)
        await until(pilot, lambda: terminal.pictures, "the picture")
        assert pixels(terminal.pictures[0]) == (170, 240)

        monkeypatch.setattr(pictures, "cell_size", lambda: (14, 28))
        await pilot.resize_terminal(60, 18)  # fewer of them fit into the window now
        await until(pilot, lambda: len(terminal.pictures) == 2, "the next picture")
        assert "c=13,r=9," in terminal.pictures[1]
        assert pixels(terminal.pictures[1]) == (182, 252)


async def test_until_the_new_size_is_drawn_the_place_is_empty(world):
    app = world.start()
    async with app.run_test(size=(80, 24)) as pilot:
        about = await open_about(pilot)
        about.show(FIRST)
        await until(pilot, lambda: drawn(app) == (17, 12), "the cover")
        world.covers.responds.clear()

        await pilot.resize_terminal(80, 16)
        await until(pilot, lambda: len(world.covers.asked) == 2, "the next request")
        assert drawn(app) == (0, 0)  # not a part of the old one
        assert rows(app)[0].index("Frieren") == 14  # the place has its new size already
        world.covers.responds.set()
        await until(pilot, lambda: drawn(app) == (11, 8), "the cover")


async def test_the_picture_follows_a_window_that_changed_under_another_screen(world):
    app = world.start()
    async with app.run_test(size=(80, 24)) as pilot:
        about = await open_about(pilot)
        about.show(FIRST)
        await until(pilot, lambda: drawn(app) == (17, 12), "the cover")
        await app.push_screen(Screen())
        await pilot.resize_terminal(80, 40)
        await after_a_moment(pilot, world)
        assert world.covers.asked == [COVER]

        await app.pop_screen()
        await until(pilot, lambda: drawn(app) == (28, 20), "the cover")


async def test_a_title_that_the_site_does_not_have_shows_its_cover(world):
    app = world.start()
    world.site.titles = []  # so there are no episodes, and the description takes their place
    async with app.run_test(size=(80, 24)) as pilot:
        app.open_title(FRIEREN)
        await until(pilot, lambda: shown(app) == {RED}, "the cover")
        await wait_for(pilot, SYNOPSIS)


async def test_what_lies_over_a_part_of_the_picture_leaves_every_character_whole(
    world, monkeypatch
):
    draw = pictures.draw

    def by_characters(*args):
        """A segment for every character: in a longer one, Rich can cut off its marks."""
        drawing = draw(*args)
        lines = tuple(
            Strip(
                [
                    Segment(segment.text[at : at + 3], segment.style)
                    for segment in line
                    for at in range(0, len(segment.text), 3)
                ]
            )
            for line in drawing.lines
        )
        return replace(drawing, lines=lines)

    monkeypatch.setattr(pictures, "draw", by_characters)
    app = kitty(world, monkeypatch)
    async with app.run_test(size=(80, 24)) as pilot:
        about = await open_about(pilot)
        about.show(FIRST)
        await until(pilot, lambda: numbers(app), "the cover")
        over = Static("window")
        over.styles.position, over.styles.offset = "absolute", (5, 2)
        over.styles.width, over.styles.height = 6, 3
        await app.screen.mount(over)
        await until(pilot, lambda: "window" in screen_text(app), "it")
        characters = [
            segment.text
            for strip in app.screen._compositor.render_strips()
            for segment in strip
            if "\U0010eeee" in segment.text
        ]
        assert len(characters) == 17 * 12 - 6 * 3
        assert {len(character) for character in characters} == {3}  # with its two marks


async def test_quitting_does_not_wait_for_a_cover(world, monkeypatch):
    load, loading = world.covers.load, []

    def noted(address):
        loading.append(threading.current_thread())
        return load(address)

    monkeypatch.setattr(world.covers, "load", noted)
    world.covers.responds.clear()
    app = world.start()
    async with app.run_test(size=(80, 24)) as pilot:
        about = await open_about(pilot)
        about.show(FIRST)
        await until(pilot, lambda: loading, "the request")
        await pilot.press("q")
    assert loading[0].is_alive()  # the program has ended without it


async def test_a_long_drag_of_the_edge_of_the_window_needs_one_drawing(world, monkeypatch):
    monkeypatch.setattr("anime_cli.tui.about._DELAY", 1.5)  # far longer than a step
    app = kitty(world, monkeypatch)
    async with app.run_test(size=(80, 24)) as pilot:
        terminal = Terminal(app, monkeypatch)
        about = await open_about(pilot)
        about.show(FIRST)
        await until(pilot, lambda: terminal.painted, "the lines")
        for height in (26, 28, 30, 32, 34):  # longer than the delay altogether
            await pilot.resize_terminal(80, height)
            await pilot.pause(0.4)
        await until(pilot, lambda: len(terminal.pictures) > 1, "the next picture")
        assert len(terminal.pictures) == 2
        assert "r=17," in terminal.pictures[1]  # for the last of the sizes


@pytest.mark.parametrize(
    ("cell", "place", "size"),
    [((20, 40), "c=17,r=12,", (340, 480)), ((16, 40), "c=21,r=12,", (336, 480))],
    ids=["larger", "narrower"],
)
async def test_other_letters_are_noticed_also_where_the_window_keeps_its_rows(
    world, monkeypatch, cell, place, size
):
    app = kitty(world, monkeypatch)
    async with app.run_test(size=(80, 24)) as pilot:
        terminal = Terminal(app, monkeypatch)
        about = await open_about(pilot)
        about.show(FIRST)
        await until(pilot, lambda: terminal.pictures, "the picture")

        monkeypatch.setattr(pictures, "cell_size", lambda: cell)
        await pilot.resize_terminal(90, 24)
        await until(pilot, lambda: len(terminal.pictures) == 2, "the next picture")
        assert place in terminal.pictures[1] and pixels(terminal.pictures[1]) == size


@pytest.mark.parametrize(
    ("size", "keys"),
    [((120, 30), []), ((80, 24), ["i"])],
    ids=["beside the episodes", "instead of them"],
)
async def test_the_screen_of_a_title_has_the_place_from_the_start(world, size, keys):
    def line_with(text):
        return next((number for number, line in enumerate(rows(app)) if text in line), None)

    world.mal.responds.clear()
    app = world.start()
    async with app.run_test(size=size) as pilot:
        app.open_title(FRIEREN)
        await until(pilot, lambda: getattr(app.screen, "_sessions", None), "the episodes")
        await pilot.press(*keys, "f24")  # a key that does nothing, for no keys at all
        await until(pilot, lambda: (line_with("Loading…") or 0) > 8, "the empty place above")
        waiting = line_with("Loading…")

        world.mal.responds.set()
        await until(pilot, lambda: shown(app) == {RED}, "the cover")
        await wait_for(pilot, SYNOPSIS)
        assert line_with(SYNOPSIS) == waiting  # nothing has jumped
        genres = rows(app)[line_with("Adventure, Fantasy")]
        assert "▀" * 15 + "  Adventure, Fantasy" in genres
        assert rows(app)[line_with("Adventure, Fantasy") + 1].endswith("Studio: Madhouse")
