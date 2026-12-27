"""Drives the list in a headless app and reads what is on the screen."""

from contextlib import asynccontextmanager
from time import perf_counter

import pytest
from rich.cells import cell_len
from textual import events, on
from textual.app import App
from textual.binding import Binding
from textual.screen import Screen
from textual.widgets import Footer, Input

from anime_cli.tui.browser import Browser, Row, Tone

pytestmark = pytest.mark.anyio

FRIEREN = Row("frieren", "Frieren", cells=("12 of 28", "12:34"), tone=Tone.ACCENT)
ONE_PIECE = Row("op", "One Piece", cells=("1178", "watched"))
STEEL = Row("sbr", "Steel Ball Run", cells=("1", "watched"), tone=Tone.DIM)
TITLES = [FRIEREN, ONE_PIECE, STEEL]


def numbered(count):
    return [Row(n, f"Episode {n}", lead=str(n)) for n in range(1, count + 1)]


class ListScreen(Screen[None]):
    BINDINGS = [
        ("escape", "app.note('back')", "Back"),
        ("q", "app.note('q')", "Quit"),
        Binding("p", "app.note_row", show=False),
        Binding("1", "app.note('1')", show=False),
        Binding("left", "app.note('left')", show=False),
        Binding("right", "app.note('right')", show=False),
    ]

    def compose(self):
        yield Browser(enter="Play", id="list")
        yield Footer()

    def on_mount(self):
        browser = self.query_one(Browser)
        if self.app.rows:
            browser.show_rows(self.app.rows)
        browser.focus()

    def on_input_changed(self):
        self.app.notes.append("input changed")

    @on(Browser.Highlighted, "#list")
    def note_highlighted(self, message):
        self.app.seen_by_selector.append(message.row and message.row.key)


class ListApp(App[None]):
    def __init__(self, rows=()):
        super().__init__()
        self.rows = rows
        self.highlighted = []  # the keys of the Highlighted messages
        self.seen_by_selector = []
        self.opened = []  # the keys of the Selected messages
        self.notes = []  # what reached the screen or the app

    def get_default_screen(self):
        return ListScreen()

    def action_note(self, what):
        self.notes.append(what)

    def action_note_row(self):
        self.notes.append(self.screen.query_one(Browser).highlighted.key)

    def on_browser_highlighted(self, message):
        self.highlighted.append(message.row and message.row.key)

    def on_browser_selected(self, message):
        self.opened.append(message.row.key)


@asynccontextmanager
async def listing(rows=(), size=(60, 12)):
    app = ListApp(rows)
    async with app.run_test(size=size) as pilot:
        await pilot.pause()
        yield pilot, app.screen.query_one(Browser)


def screen_lines(pilot):
    return [strip.text.rstrip() for strip in pilot.app.screen._compositor.render_strips()]


def shown(pilot):
    """The lines of the list itself, without the footer, the filter and the scrollbar."""
    region = pilot.app.screen.query_one("_Rows").region
    strips = pilot.app.screen._compositor.render_strips()[region.y : region.bottom]
    lines = [strip.crop(region.x, region.right - 1).text.rstrip() for strip in strips]
    while lines and not lines[-1]:
        lines.pop()
    return lines


def style_of(pilot, text):
    for strip in pilot.app.screen._compositor.render_strips():
        for segment in strip:
            if text in segment.text:
                return segment.style
    raise AssertionError(f"{text!r} is not on the screen")


async def settle(pilot):
    for _ in range(5):
        await pilot.pause()


async def type_at_once(pilot, *keys):
    """Hand the keys over together, as they arrive over a slow connection."""
    characters = {"slash": "/", "enter": "\r", "escape": "\x1b"}
    for key in keys:
        character = characters.get(key, key if len(key) == 1 else None)
        pilot.app.post_message(events.Key(key, character))
    await settle(pilot)


# The lines


async def test_a_line_shows_the_cursor_the_title_and_right_aligned_cells():
    async with listing(TITLES) as (pilot, _):
        assert shown(pilot) == [
            f" ▌ {'Frieren':<36}{'12 of 28':>8}   {'12:34':>7}",
            f"   {'One Piece':<36}{'1178':>8}   {'watched':>7}",
            f"   {'Steel Ball Run':<36}{'1':>8}   {'watched':>7}",
        ]


async def test_the_lead_is_right_aligned_before_the_title():
    rows = [Row(1, "Pilot", lead="1"), Row(2, "Finale", lead="1178")]
    async with listing(rows) as (pilot, _):
        assert shown(pilot) == [" ▌    1  Pilot", "   1178  Finale"]


async def test_a_long_title_is_cut_with_an_ellipsis():
    rows = [Row(1, "That Time I Got Reincarnated as a Slime " * 3, cells=("new",))]
    async with listing(rows) as (pilot, _):
        line = shown(pilot)[0]
        assert line.endswith("…  new")
        assert cell_len(line) == 57


async def test_nothing_moves_while_filtering():
    rows = [
        Row(1, "A very long title " * 5, lead="1", cells=("3", "new")),
        Row(2, "Other", lead="1178", cells=("1178", "1:02:03")),
    ]
    async with listing(rows) as (pilot, _):
        line = shown(pilot)[0]

        await pilot.press("slash", "v", "e", "r", "y")

        assert shown(pilot) == [line]


async def test_a_column_that_is_empty_in_every_row_takes_no_room():
    rows = [Row(1, "x" * 100, cells=("", "new")), Row(2, "y", cells=("", ""))]
    async with listing(rows) as (pilot, _):
        assert shown(pilot)[0] == f" ▌ {'x' * 48}…  new"


async def test_a_row_with_fewer_cells_fills_the_columns_from_the_right():
    rows = [Row(1, "One", cells=("12 of 28", "12:34")), Row(2, "Two", cells=("8 Jan",))]
    async with listing(rows) as (pilot, _):
        first, second = shown(pilot)
        assert second.endswith("8 Jan")
        assert len(first) == len(second)


async def test_a_narrow_list_drops_cells_from_the_left_to_keep_the_title_readable():
    rows = [Row(1, "Frieren: Beyond Journey's End", cells=("12 of 28", "12:34"))]
    async with listing(rows, size=(40, 12)) as (pilot, _):
        line = shown(pilot)[0]
        assert "12 of 28" not in line
        assert line.startswith(" ▌ Frieren: Beyond Journ")
        assert "…" in line and line.endswith(" 12:34")


async def test_the_last_cell_stays_until_the_title_is_hardly_there():
    rows = [Row(1, "Frieren: Beyond Journey's End", cells=("12 of 28", "watched"))]
    async with listing(rows, size=(24, 12)) as (pilot, _):
        assert shown(pilot)[0] == " ▌ Frieren:…  watched"
        await pilot.resize_terminal(20, 12)
        assert shown(pilot)[0] == " ▌ Frieren: Beyo…"


@pytest.mark.parametrize("width", [40, 80, 200])
async def test_wide_and_combining_characters_keep_the_columns_in_line(width):
    titles = [
        "葬送のフリーレン 〜旅の終わりから始まる物語〜 " * 5,
        "Cafe\u0301 Terrace and Its Goddesses " * 8,  # the accent is a character of its own
        "ｱﾞ 한글 ❤️ mixed " * 20,
        "Short",
    ]
    rows = [Row(n, title, lead=str(n), cells=("watched",)) for n, title in enumerate(titles)]
    async with listing(rows, size=(width, 12)) as (pilot, _):
        lines = shown(pilot)
        assert [cell_len(line) for line in lines] == [width - 3] * len(rows)
        assert all(line.endswith("  watched") for line in lines)


async def test_control_characters_are_dropped_before_the_texts_are_measured():
    rows = [Row(1, "Bad\x1b[31m\ttitle\n\x9b", lead="\x001\x07", cells=("\x1bnew\r",))]
    async with listing(rows) as (pilot, _):
        assert shown(pilot) == [f" ▌ 1  {'Bad[31m title':<48}new"]


async def test_all_texts_are_shown_literally():
    rows = [Row(1, "[Oshi no Ko]", lead="[1]", cells=("[bold]", "[/]"))]
    async with listing(rows) as (pilot, browser):
        assert shown(pilot)[0].split() == ["▌", "[1]", "[Oshi", "no", "Ko]", "[bold]", "[/]"]

        browser.show_message("[b]Press[/b] [link=x]a[/link] to log in. [/]")
        await pilot.pause()

        assert shown(pilot) == ["   [b]Press[/b] [link=x]a[/link] to log in. [/]"]


async def test_a_long_message_is_wrapped():
    async with listing(size=(40, 12)) as (pilot, browser):
        browser.show_message("Lists need a MyAnimeList account. Press a to log in to yours.")
        await pilot.pause()

        assert shown(pilot) == [
            "   Lists need a MyAnimeList account.",
            "   Press a to log in to yours.",
        ]


# Looks


@pytest.mark.parametrize("theme", ["nord", "textual-light", "ansi-dark"])
async def test_the_cursor_is_visible_and_weaker_without_the_focus(theme):
    async with listing([ONE_PIECE, Row("other", "Another One")]) as (pilot, _):
        pilot.app.theme = theme
        await pilot.pause()
        plain = style_of(pilot, "Another One")
        focused = style_of(pilot, "One Piece")
        assert focused.bgcolor != plain.bgcolor

        pilot.app.screen.set_focus(None)
        await pilot.pause()
        blurred = style_of(pilot, "One Piece")

        assert shown(pilot)[0].startswith(" ▌ One Piece")
        assert blurred.bgcolor != focused.bgcolor
        # The terminal's colours have no pale shade, there bold has to do.
        assert blurred.bgcolor != plain.bgcolor or (blurred.bold and not plain.bold)


@pytest.mark.parametrize("theme", ["nord", "textual-light"])
async def test_the_cursor_takes_its_colours_from_the_theme(theme):
    async with listing(TITLES) as (pilot, _):
        pilot.app.theme = theme
        await pilot.pause()

        expected = pilot.app.theme_variables["block-cursor-background"].lower()
        assert style_of(pilot, "Frieren").bgcolor.triplet.hex == expected


async def test_an_ansi_theme_gets_only_the_colours_of_the_terminal():
    async with listing(TITLES) as (pilot, _):
        pilot.app.theme = "ansi-dark"
        await pilot.pause()
        for text in ["Frieren", "One Piece", "Steel Ball Run", "1178"]:
            style = style_of(pilot, text)
            for colour in (style.color, style.bgcolor):
                assert colour is None or colour.triplet is None
        assert style_of(pilot, "Steel Ball Run").dim
        assert not style_of(pilot, "One Piece").dim


async def test_done_and_important_rows_look_different():
    async with listing([Row("first", "Under the cursor"), *TITLES]) as (pilot, _):
        normal = style_of(pilot, "One Piece").color
        muted = style_of(pilot, "1178").color  # every cell but the last one

        assert style_of(pilot, "Steel Ball Run").color == muted != normal
        assert style_of(pilot, "Frieren").color not in (normal, muted)


# Keys and the mouse


@pytest.mark.parametrize(
    ("keys", "expected"),
    [
        (["down"], 2),
        (["j"], 2),
        (["down", "down", "up"], 2),
        (["j", "j", "k"], 2),
        (["up"], 1),
        (["end"], 40),
        (["end", "down"], 40),
        (["end", "home"], 1),
        (["pagedown"], 12),
        (["pagedown", "pagedown", "pageup"], 12),
        (["pageup"], 1),
    ],
)
async def test_keys_move_the_cursor(keys, expected):
    async with listing(numbered(40)) as (pilot, browser):
        await pilot.press(*keys)

        assert browser.highlighted.key == expected
        assert any(line.startswith(f" ▌ {expected:>2}") for line in shown(pilot))


async def test_enter_opens_the_row_under_the_cursor():
    async with listing(TITLES) as (pilot, _):
        await pilot.press("down", "enter")

        assert pilot.app.opened == ["op"]


async def test_the_footer_names_enter_and_slash_only():
    async with listing(numbered(40)) as (pilot, _):
        bindings = pilot.app.screen.active_bindings.values()
        named = [active.binding.description for active in bindings if active.binding.show]

        assert sorted(named) == ["Back", "Filter", "Play", "Quit"]
        assert "enter Play  / Filter" in screen_lines(pilot)[-1]


async def test_the_footer_says_how_to_end_a_filter():
    async with listing(TITLES) as (pilot, _):
        await pilot.press("slash", "o", "enter")
        await settle(pilot)

        assert "esc End filter" in screen_lines(pilot)[-1]

        await pilot.press("escape")
        await settle(pilot)

        assert "End filter" not in screen_lines(pilot)[-1]


async def test_other_keys_reach_the_screen():
    async with listing(TITLES) as (pilot, _):
        await pilot.press("q", "1", "left", "right", "escape")

        assert pilot.app.notes == ["q", "1", "left", "right", "back"]


async def test_the_wheel_scrolls_and_leaves_the_cursor():
    async with listing(numbered(40)) as (pilot, browser):
        rows = pilot.app.screen.query_one("_Rows")
        rows.post_message(events.MouseScrollDown(rows, 5, 5, 0, 1, 0, False, False, False))
        await settle(pilot)

        assert rows.scroll_offset.y > 0
        assert browser.highlighted.key == 1


async def test_a_click_moves_the_cursor_and_another_one_opens():
    async with listing(TITLES) as (pilot, browser):
        await pilot.click("_Rows", offset=(10, 2))
        assert browser.highlighted.key == "sbr"
        assert pilot.app.opened == []

        await pilot.click("_Rows", offset=(30, 2))
        assert pilot.app.opened == ["sbr"]


@pytest.mark.parametrize("line", [0, 2])
async def test_a_double_click_opens_once(line):
    async with listing(TITLES) as (pilot, _):
        await pilot.double_click("_Rows", offset=(10, line))
        await settle(pilot)

        assert pilot.app.opened == [TITLES[line].key]


async def test_a_click_below_the_rows_does_nothing():
    async with listing(TITLES) as (pilot, browser):
        await pilot.click("_Rows", offset=(10, 7))

        assert browser.highlighted.key == "frieren"
        assert pilot.app.opened == []


async def test_focus_goes_to_the_rows():
    class Plain(App[None]):
        def compose(self):
            yield Input(id="other")
            yield Browser()

    async with Plain().run_test() as pilot:
        pilot.app.query_one(Browser).focus()
        await pilot.pause()
        await pilot.press("slash")

        assert pilot.app.focused is not pilot.app.query_one("#other")
        assert pilot.app.query_one(Browser) in pilot.app.focused.ancestors


# The filter


async def test_the_rows_change_with_every_letter_of_the_filter():
    async with listing(TITLES) as (pilot, _):
        await pilot.press("slash")
        assert isinstance(pilot.app.focused, Input)
        assert len(shown(pilot)) == 3

        await pilot.press("e")
        assert len(shown(pilot)) == 3
        await pilot.press("e")
        assert len(shown(pilot)) == 1
        await pilot.press("backspace")
        assert len(shown(pilot)) == 3


async def test_what_is_typed_into_the_filter_is_not_taken_for_keys():
    async with listing(numbered(40)) as (pilot, _):
        await pilot.press("slash", "q", "j", "k", "1", "?", "slash", "left", "home", "end")

        assert pilot.app.focused.value == "qjk1?/"
        assert pilot.app.notes == []


@pytest.mark.parametrize("key", ["enter", "down"])
async def test_enter_and_down_go_to_the_rows_with_the_filter_still_on(key):
    async with listing(TITLES) as (pilot, _):
        await pilot.press("slash", "l", key)

        assert pilot.app.screen.query_one("_Rows").has_focus
        assert pilot.app.screen.query_one(Input).value == "l"
        assert "/ l" in screen_lines(pilot)[0]
        assert len(shown(pilot)) == 1
        assert pilot.app.opened == []


async def test_slash_goes_back_into_the_filter():
    async with listing(TITLES) as (pilot, _):
        await pilot.press("slash", "e", "enter", "slash", "e")

        assert pilot.app.focused.value == "ee"


@pytest.mark.parametrize("keys", [["escape"], ["enter", "escape"]])
async def test_escape_ends_the_filter_and_the_cursor_stays_on_its_row(keys):
    async with listing(numbered(40)) as (pilot, browser):
        await pilot.press("slash", "3", "3", *keys)

        assert browser.highlighted.key == 33
        assert not pilot.app.screen.query_one(Input).is_on_screen
        assert pilot.app.screen.query_one("_Rows").has_focus
        assert any(line.startswith(" ▌ 33") for line in shown(pilot))
        assert shown(pilot)[-1].split()[0] > "33"  # all rows are back
        assert pilot.app.notes == []


async def test_a_new_filter_starts_empty():
    async with listing(TITLES) as (pilot, _):
        await pilot.press("slash", "o", "n", "e", "escape", "slash")

        assert pilot.app.focused.value == ""


async def test_the_screen_gets_escape_back_when_there_is_no_filter():
    async with listing(TITLES) as (pilot, _):
        await pilot.press("slash", "o", "enter")
        assert "Back" not in screen_lines(pilot)[-1]

        await pilot.press("escape", "escape")

        assert pilot.app.notes == ["back"]
        assert "esc Back" in screen_lines(pilot)[-1]


async def test_the_screen_does_not_hear_about_the_filter():
    async with listing(TITLES) as (pilot, _):
        await pilot.press("slash", "o", "enter", "escape")
        await settle(pilot)

        assert pilot.app.notes == []


SEARCHED = [
    Row("pokemon", "Pokémon", keywords=("Pocket Monsters",)),
    Row("frieren", "Frieren: Beyond Journey’s End", keywords=("Sousou no Frieren", "葬送の")),
    Row("spy", "Spy \u00d7 Family", lead="7"),
    Row("ranma", "Ranma ½"),
    Row("school", "がっこうぐらし!"),
]


@pytest.mark.parametrize(
    ("query", "found"),
    [
        ("pokemon", ["pokemon"]),
        ("POKÉMON", ["pokemon"]),
        ("monsters pock", ["pokemon"]),  # every word, anywhere, in any order
        ("journey's", ["frieren"]),  # a straight apostrophe for a typographic one
        ("beyond sousou", ["frieren"]),  # title and keyword
        ("葬送", ["frieren"]),
        ("spy x family", ["spy"]),
        ("7", ["spy"]),  # the lead
        ("1/2", ["ranma"]),
        ("がっこう", ["school"]),
        ("かっこう", []),  # a voicing mark is not an accent
        ("frieren pokemon", []),
    ],
)
async def test_what_the_filter_finds(query, found):
    async with listing(SEARCHED) as (pilot, browser):
        await pilot.press("slash")
        pilot.app.focused.value = query
        await pilot.pause()

        keys = []
        await pilot.press("enter", "home")
        while browser.highlighted and browser.highlighted.key not in keys:
            keys.append(browser.highlighted.key)
            await pilot.press("down")
        assert keys == found


async def test_a_filter_equal_to_a_lead_puts_the_cursor_on_that_row():
    rows = numbered(300)[::-1]  # 212 and 112 come before 12
    async with listing(rows) as (pilot, browser):
        await pilot.press("slash", "1", "2")

        assert browser.highlighted.key == 12
        assert any(line.startswith(" ▌  12") for line in shown(pilot))


async def test_otherwise_a_filter_puts_the_cursor_on_the_first_match():
    async with listing(TITLES) as (pilot, browser):
        await pilot.press("end", "slash", "e")

        assert browser.highlighted.key == "frieren"


async def test_a_filter_that_matches_nothing_is_quoted():
    async with listing(TITLES) as (pilot, browser):
        await pilot.press("end", "slash", *"[x] y")

        assert shown(pilot) == ['   Nothing matches "[x] y".']
        assert browser.highlighted is None
        assert pilot.app.highlighted[-1] is None

        await pilot.press("enter", "enter")
        assert pilot.app.opened == []

        await pilot.press("escape")
        assert browser.highlighted == STEEL  # where it was before the filter


async def test_a_click_works_on_filtered_rows_too():
    async with listing(TITLES) as (pilot, browser):
        await pilot.press("slash", "e")

        await pilot.click("_Rows", offset=(10, 2))
        assert browser.highlighted == STEEL
        assert pilot.app.screen.query_one("_Rows").has_focus

        await pilot.click("_Rows", offset=(10, 2))
        assert pilot.app.opened == ["sbr"]
        assert pilot.app.screen.query_one(Input).value == "e"


async def test_the_filter_stays_when_the_rows_are_replaced():
    async with listing(TITLES) as (pilot, browser):
        await pilot.press("slash", "o", "n", "e")

        browser.show_message("Nothing to see.")
        await pilot.pause()
        browser.show_rows([STEEL, Row("new", "Another One")])
        await pilot.pause()

        assert shown(pilot) == [" ▌ Another One"]
        assert pilot.app.focused.value == "one"


# Keys that arrive together


async def test_a_key_of_the_screen_and_a_move_typed_fast_are_taken_in_order():
    async with listing(numbered(99)) as (pilot, browser):
        await type_at_once(pilot, "p", "j", "p", "end", "p", "home")

        assert pilot.app.notes == [1, 2, 99]
        assert browser.highlighted.key == 1


async def test_letters_typed_right_after_the_slash_go_into_the_filter():
    async with listing(TITLES) as (pilot, _):
        await type_at_once(pilot, "slash", "q", "j")

        assert pilot.app.focused.value == "qj"
        assert pilot.app.notes == []


async def test_a_number_and_enter_typed_fast_open_that_episode():
    async with listing(numbered(99)[::-1]) as (pilot, _):
        await type_at_once(pilot, "slash", "1", "2", "enter", "enter")

        assert pilot.app.opened == [12]


async def test_keys_typed_fast_after_the_filter_is_left_act_on_the_rows():
    async with listing(numbered(99)) as (pilot, browser):
        await type_at_once(pilot, "slash", "5", "enter", "j", "q")

        assert pilot.app.screen.query_one(Input).value == "5"
        assert browser.highlighted.key == 15
        assert pilot.app.notes == ["q"]


async def test_backspace_and_enter_typed_fast_are_taken_in_order():
    async with listing(numbered(99)) as (pilot, browser):
        await type_at_once(pilot, "slash", "1", "2", "backspace", "enter")

        assert pilot.app.screen.query_one(Input).value == "1"
        assert browser.highlighted.key == 1


async def test_leaving_the_filter_and_going_back_typed_fast_keeps_the_order():
    async with listing(numbered(99)) as (pilot, browser):
        await type_at_once(pilot, "slash", "5", "escape", "j", "enter", "slash", "7")

        assert pilot.app.opened == [6]
        assert pilot.app.focused.value == "7"
        assert browser.highlighted.key == 7


async def test_up_typed_in_the_filter_does_not_move_the_cursor_after_an_escape():
    async with listing(numbered(99)) as (pilot, browser):
        await type_at_once(pilot, "slash", "5", "1", "up", "pageup", "escape")

        assert browser.highlighted.key == 51


async def test_an_escape_and_a_slash_typed_fast_start_the_filter_over():
    async with listing(numbered(99)) as (pilot, _):
        await pilot.press("slash", "5", "enter")

        await type_at_once(pilot, "escape", "slash", "7")

        assert pilot.app.focused.value == "7"


async def test_escape_typed_fast_ends_the_filter_before_the_next_key():
    async with listing(numbered(99)) as (pilot, browser):
        await type_at_once(pilot, "slash", "5", "escape", "j")

        assert browser.highlighted.key == 6
        assert not pilot.app.screen.query_one(Input).is_on_screen


async def test_keys_typed_fast_before_the_slash_still_act_on_the_rows():
    async with listing(numbered(99)) as (pilot, _):
        await type_at_once(pilot, "j", "enter", "slash", "5")

        assert pilot.app.opened == [2]
        assert pilot.app.focused.value == "5"


async def test_an_escape_typed_just_before_the_slash_does_not_end_the_filter():
    async with listing(numbered(99)) as (pilot, _):
        await type_at_once(pilot, "escape", "slash", "5")

        assert pilot.app.focused.value == "5"


# Loading and messages


async def test_loading_without_rows_says_so():
    async with listing() as (pilot, browser):
        browser.show_loading()
        await pilot.pause()
        assert shown(pilot) == ["   Loading…"]

        browser.show_message("Nothing new.")
        await pilot.pause()
        assert shown(pilot) == ["   Nothing new."]


async def test_loading_with_rows_adds_a_sign_that_moves_nothing():
    async with listing(TITLES) as (pilot, browser):
        before = shown(pilot)

        browser.show_loading()
        await pilot.pause()
        first, *rest = shown(pilot)
        assert first.endswith("↻")
        assert [first.rstrip("↻ "), *rest] == before

        browser.show_rows(TITLES)
        await pilot.pause()
        assert shown(pilot) == before


async def test_loading_stays_with_the_rows_while_scrolling():
    async with listing(numbered(40)) as (pilot, browser):
        browser.show_loading()
        await pilot.press("end")

        assert [line.endswith("↻") for line in shown(pilot)].count(True) == 1
        assert shown(pilot)[0].endswith("↻")


async def test_a_list_without_rows_says_that_it_is_empty():
    async with listing(TITLES) as (pilot, browser):
        browser.show_rows([])
        await pilot.pause()

        assert shown(pilot) == ["   Nothing here."]
        assert browser.highlighted is None


# Highlighted


async def test_highlighted_follows_the_cursor():
    async with listing(TITLES) as (pilot, browser):
        await pilot.press("down", "down", "down", "up")
        browser.move_to("frieren")
        await pilot.pause()

        assert pilot.app.highlighted == ["frieren", "op", "sbr", "op", "frieren"]
        assert pilot.app.seen_by_selector == pilot.app.highlighted


async def test_a_row_that_is_shown_again_is_not_announced():
    async with listing(TITLES) as (pilot, browser):
        renamed = Row("frieren", "Frieren, renamed")
        browser.show_rows([STEEL, renamed])
        await pilot.pause()

        assert pilot.app.highlighted == ["frieren"]
        assert browser.highlighted == renamed


async def test_highlighted_tells_when_another_row_or_none_gets_under_the_cursor():
    async with listing(TITLES) as (pilot, browser):
        browser.show_rows([ONE_PIECE, STEEL])
        browser.show_message("Nothing to see.")
        browser.show_message("Still nothing.")
        browser.show_rows([STEEL])
        await pilot.pause()

        assert pilot.app.highlighted == ["frieren", "op", None, "sbr"]


async def test_rows_with_the_same_key_are_told_apart():
    rows = [Row("same", "First"), Row("same", "Second"), Row("same", "Third")]
    async with listing(rows) as (pilot, browser):
        await pilot.press("down")
        assert browser.highlighted.title == "Second"
        assert pilot.app.highlighted == ["same", "same"]

        browser.show_rows(rows, key="same")
        browser.move_to("same")
        await pilot.pause()
        assert browser.highlighted.title == "Second"

        await pilot.press("slash", "t", "h", "i", "escape")
        assert browser.highlighted.title == "Third"


# Where the cursor goes


async def test_the_cursor_stays_on_its_row_and_line_when_the_rows_change():
    async with listing(numbered(100)) as (pilot, browser):
        browser.move_to(50)
        await pilot.pause()
        line = next(i for i, text in enumerate(shown(pilot)) if "▌" in text)

        browser.show_rows([Row(0, "Recap"), Row(-1, "Special"), *numbered(100)])
        await pilot.pause()

        assert browser.highlighted.key == 50
        assert shown(pilot)[line].startswith(" ▌  50")


async def test_a_list_that_shows_its_top_goes_on_showing_it():
    async with listing(numbered(40)) as (pilot, _):
        pilot.app.screen.query_one(Browser).show_rows([Row(0, "Recap"), *numbered(40)])
        await pilot.pause()

        assert shown(pilot)[0].endswith("Recap")


async def test_the_cursor_keeps_its_place_when_its_row_is_gone():
    async with listing(TITLES) as (pilot, browser):
        await pilot.press("down")

        browser.show_rows([FRIEREN, STEEL])
        await pilot.pause()

        assert browser.highlighted == STEEL


async def test_a_key_puts_the_cursor_on_its_row_in_the_middle():
    async with listing() as (pilot, browser):
        browser.show_rows(numbered(1200), key=700)
        await pilot.pause()

        assert shown(pilot)[5].startswith(" ▌  700")
        assert browser.highlighted.key == 700


async def test_the_scrollbar_shows_where_the_list_is():
    async with listing(TITLES) as (pilot, browser):
        rows = pilot.app.screen.query_one("_Rows")
        assert not rows.show_vertical_scrollbar

        browser.show_rows(numbered(1200), key=700)
        await settle(pilot)

        assert rows.show_vertical_scrollbar
        assert rows.vertical_scrollbar.position == rows.scroll_offset.y > 600


async def test_a_key_that_is_not_there_counts_as_no_key():
    async with listing(TITLES) as (pilot, browser):
        await pilot.press("down")

        browser.show_rows(TITLES, key="gone")
        browser.move_to("also gone")
        await pilot.pause()

        assert browser.highlighted == ONE_PIECE


async def test_rows_shown_before_the_list_is_mounted_are_scrolled_to():
    class Early(App[None]):
        def compose(self):
            browser = Browser()
            browser.show_rows(numbered(100), key=60)
            yield browser

    async with Early().run_test(size=(60, 12)) as pilot:
        await pilot.pause()

        assert any(line.startswith(" ▌  60") for line in shown(pilot))


@pytest.mark.parametrize("told", [True, False])
async def test_rows_that_come_while_the_list_is_hidden_are_scrolled_to(told, monkeypatch):
    async with listing(TITLES) as (pilot, browser):
        if not told:  # Textual does not always send a Resize when a widget is shown again
            rows = pilot.app.screen.query_one("_Rows")
            monkeypatch.setattr(type(rows), "on_resize", lambda self: None)
        browser.display = False
        await pilot.pause()
        browser.show_rows(numbered(100), key=60)
        await pilot.pause()
        browser.display = True
        await settle(pilot)

        assert any(line.startswith(" ▌  60") for line in shown(pilot))


async def test_a_cursor_moved_while_the_list_is_hidden_is_scrolled_to(monkeypatch):
    async with listing(numbered(100)) as (pilot, browser):
        rows = pilot.app.screen.query_one("_Rows")
        monkeypatch.setattr(type(rows), "on_resize", lambda self: None)
        browser.display = False
        await pilot.pause()
        browser.move_to(80)
        await pilot.pause()
        browser.display = True
        await settle(pilot)

        assert any(line.startswith(" ▌  80") for line in shown(pilot))


async def test_a_message_that_comes_while_the_list_is_hidden_fits_when_shown(monkeypatch):
    async with listing(TITLES) as (pilot, browser):
        rows = pilot.app.screen.query_one("_Rows")
        monkeypatch.setattr(type(rows), "on_resize", lambda self: None)
        browser.display = False
        await pilot.pause()
        browser.show_message("Lists need a MyAnimeList account. Press a to log in.")
        await pilot.pause()
        browser.display = True
        await settle(pilot)

        assert shown(pilot) == ["   Lists need a MyAnimeList account. Press a to log in."]
        assert not rows.show_vertical_scrollbar


async def test_rows_that_come_while_another_screen_is_up_are_scrolled_to():
    async with listing() as (pilot, browser):
        await pilot.app.push_screen(Screen())
        browser.show_rows(numbered(100), key=60)
        await pilot.app.pop_screen()
        await settle(pilot)

        assert any(line.startswith(" ▌  60") for line in shown(pilot))


async def test_the_filter_does_not_cover_the_cursor():
    async with listing(numbered(40)) as (pilot, browser):
        browser.move_to(12)  # the bottom line
        await pilot.pause()

        await pilot.press("slash")
        await settle(pilot)

        assert any(line.startswith(" ▌ 12") for line in shown(pilot))


@pytest.mark.parametrize("size", [(60, 30), (60, 4), (40, 2), (200, 50)])
async def test_the_cursor_is_visible_after_a_resize(size):
    async with listing(numbered(100), size=(60, 20)) as (pilot, browser):
        browser.move_to(77)
        await pilot.pause()

        await pilot.resize_terminal(*size)
        await settle(pilot)

        assert any(line.startswith(" ▌  77") for line in shown(pilot))


# Long shows


async def test_only_the_lines_on_the_screen_are_drawn(monkeypatch):
    drawn = set()
    async with listing() as (pilot, browser):
        rows = pilot.app.screen.query_one("_Rows")
        draw = rows._draw
        monkeypatch.setattr(
            rows, "_draw", lambda place, width: drawn.add(place) or draw(place, width)
        )

        browser.show_rows(numbered(1200))
        await pilot.pause()

        assert drawn == set(range(rows.size.height))


async def test_a_very_long_show_does_not_freeze_the_interface():
    rows = [
        Row(n, f"The {n}th episode, with a rather long name", lead=str(n), cells=("watched",))
        for n in range(1, 1201)
    ]
    async with listing(size=(140, 40)) as (pilot, browser):
        # The limit is ten times what is wanted, so that a busy machine passes too. A list that
        # prepares all rows at once takes longer than it.
        start = perf_counter()
        browser.show_rows(rows)
        await pilot.pause()
        assert perf_counter() - start < 0.5

        for key in ["down", "slash", "1"]:
            start = perf_counter()
            await pilot.press(key)
            assert perf_counter() - start < 0.5
