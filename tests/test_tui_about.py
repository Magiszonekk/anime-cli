"""The description of a title, over the real app and backend and a stand-in for MyAnimeList."""

import asyncio
import threading
from dataclasses import replace

import pytest
from fakes import FRIEREN, FRIEREN_2, on_mal
from textual.screen import Screen
from textual.widgets import Input
from textual.widgets._toast import Toast
from tui_fakes import screen_text, until, wait_for

from anime_cli.mal import InvalidClientId, MalError
from anime_cli.tui.about import About

pytestmark = pytest.mark.anyio

SYNOPSIS = "An elf outlives her friends."
LONG = "\n\n".join(f"Paragraph {number} of a synopsis." for number in range(20))
NO_MAL_ID = replace(FRIEREN, provider_id="specials", title="Frieren Specials", mal_id=None)
WITNESS = replace(FRIEREN, provider_id="witness", title="Witness", mal_id=1)


class Beside(Screen[None]):
    """A screen with the description, which in a narrow window has no room for ``#beside``."""

    DEFAULT_CSS = "Beside.-narrow #beside { display: none; }"

    def __init__(self, **options):
        super().__init__()
        self.about = About(**options)

    def compose(self):
        yield self.about


async def open_about(pilot, **options):
    screen = Beside(**options)
    await pilot.app.push_screen(screen)
    return screen.about


def lines(app):
    """What the screen shows, with its empty lines up to the last text."""
    shown = [strip.text.strip() for strip in app.screen._compositor.render_strips()]
    return "\n".join(shown).rstrip("\n").split("\n")


async def after_a_moment(pilot, world):
    """Return once a title shown before has stayed long enough to be asked about."""
    witness = About()
    await pilot.app.screen.mount(witness)
    witness.show(WITNESS)
    await until(pilot, lambda: WITNESS.mal_id in world.mal.described)
    await witness.remove()


async def answered(pilot, about):
    """Wait until the widget has the answers to all its requests."""
    await until(pilot, lambda: not about._asking, "the answer")
    await pilot.pause()


async def test_the_heading_stands_above_the_synopsis(world):
    world.mal.titles = [on_mal(FRIEREN)]
    app = world.start()
    async with app.run_test(size=(80, 24)) as pilot:
        about = await open_about(pilot)
        about.show(FRIEREN)
        await wait_for(pilot, SYNOPSIS)
        assert lines(app) == [
            "Frieren",
            "TV, 2023, 4 ep., airing, score 8.40",  # with what only MyAnimeList knows
            "Adventure, Fantasy",
            "Studio: Madhouse",
            "",
            SYNOPSIS,
        ]


async def test_without_a_heading_it_starts_with_the_genres(world):
    app = world.start()
    async with app.run_test(size=(80, 24)) as pilot:
        about = await open_about(pilot, heading=False)
        about.show(FRIEREN)
        await wait_for(pilot, SYNOPSIS)
        assert lines(app) == ["Adventure, Fantasy", "Studio: Madhouse", "", SYNOPSIS]


async def test_the_synopsis_is_shown_as_it_is(world):
    world.mal.synopsis = (
        "[b]Elves[/b] live long.\r\n\r\n\x1b[2JTheirs is.\n\n[Written by MAL Rewrite]"
    )
    app = world.start()
    async with app.run_test(size=(80, 24)) as pilot:
        about = await open_about(pilot, heading=False)
        about.show(FRIEREN)
        await wait_for(pilot, "[Written by MAL Rewrite]")
        assert lines(app)[3:] == [
            "[b]Elves[/b] live long.",
            "",
            "[2JTheirs is.",  # without the escape, the terminal would have been cleared
            "",
            "[Written by MAL Rewrite]",
        ]


@pytest.mark.parametrize("theme", ["nord", "textual-light", "ansi-dark"])
async def test_only_the_synopsis_is_in_the_normal_colour(world, theme):
    app = world.start()
    app.theme = theme
    async with app.run_test(size=(80, 24)) as pilot:
        about = await open_about(pilot)
        about.show(FRIEREN)
        await wait_for(pilot, SYNOPSIS)

        def look(text):
            for strip in app.screen._compositor.render_strips():
                for segment in strip:
                    if text in segment.text:
                        return segment.style.color, bool(segment.style.dim)
            raise AssertionError(f"{text!r} is not on the screen")

        assert look("Adventure") == look("2023") == look("Madhouse") != look(SYNOPSIS)


async def test_moving_through_a_list_asks_only_about_the_title_it_stops_at(world, monkeypatch):
    monkeypatch.setattr("anime_cli.tui.about._DELAY", 1.0)  # longer than the moves take under load
    app = world.start()
    async with app.run_test(size=(80, 24)) as pilot:
        about = await open_about(pilot)
        for number in range(2, 7):
            about.show(replace(FRIEREN, mal_id=number, title=f"Title {number}"))
            await pilot.pause()
        await wait_for(pilot, SYNOPSIS)
        assert world.mal.described == [6]


async def test_a_title_loaded_before_appears_at_once(world):
    app = world.start()
    async with app.run_test(size=(80, 24)) as pilot:
        about = await open_about(pilot)
        about.show(FRIEREN)
        await wait_for(pilot, SYNOPSIS)
        world.mal.synopsis = "The second journey."
        about.show(FRIEREN_2)
        await wait_for(pilot, "The second journey.")

        world.mal.responds.clear()
        about.show(FRIEREN)
        await pilot.pause()
        assert SYNOPSIS in screen_text(app)
        assert world.mal.described == [FRIEREN.mal_id, FRIEREN_2.mal_id]


async def test_a_late_answer_does_not_appear_under_another_title(world, monkeypatch):
    answer = world.mal.details
    turns = {anime.mal_id: threading.Event() for anime in (FRIEREN, FRIEREN_2)}

    def one_by_one(mal_id):
        found = answer(mal_id)
        assert turns[mal_id].wait(10)
        return replace(found, synopsis=f"Synopsis {mal_id}.")

    monkeypatch.setattr(world.mal, "details", one_by_one)
    app = world.start()
    async with app.run_test(size=(80, 24)) as pilot:
        about = await open_about(pilot)
        about.show(FRIEREN)
        await until(pilot, lambda: world.mal.described == [FRIEREN.mal_id])
        about.show(FRIEREN_2)
        await until(pilot, lambda: len(world.mal.described) == 2)
        turns[FRIEREN_2.mal_id].set()
        await wait_for(pilot, f"Synopsis {FRIEREN_2.mal_id}.")

        turns[FRIEREN.mal_id].set()
        await answered(pilot, about)
        assert f"Synopsis {FRIEREN_2.mal_id}." in screen_text(app)
        assert f"Synopsis {FRIEREN.mal_id}." not in screen_text(app)

        about.show(FRIEREN)  # it was not thrown away
        await wait_for(pilot, f"Synopsis {FRIEREN.mal_id}.")
        assert len(world.mal.described) == 2


async def test_coming_back_to_a_title_that_is_still_loading_asks_only_once(world):
    world.mal.responds.clear()
    app = world.start()
    async with app.run_test(size=(80, 24)) as pilot:
        about = await open_about(pilot)
        about.show(FRIEREN)
        await until(pilot, lambda: world.mal.described == [FRIEREN.mal_id])
        about.show(FRIEREN_2)
        about.show(FRIEREN)
        await after_a_moment(pilot, world)
        assert world.mal.described == [FRIEREN.mal_id, WITNESS.mal_id]

        world.mal.responds.set()
        await wait_for(pilot, SYNOPSIS)


async def test_showing_the_same_title_again_keeps_the_place_and_asks_nothing(world):
    world.mal.synopsis = LONG
    app = world.start()
    async with app.run_test(size=(80, 12)) as pilot:
        about = await open_about(pilot)
        about.show(FRIEREN)
        await wait_for(pilot, "Paragraph 0")
        about.scroll_text(1)
        place = about.scroll_offset.y
        assert place > 0

        about.show(on_mal(FRIEREN))  # as the list has it after loading again
        app.titles_changed.publish(None)
        await after_a_moment(pilot, world)
        assert about.scroll_offset.y == place
        assert world.mal.described == [FRIEREN.mal_id, WITNESS.mal_id]


async def test_it_asks_nothing_until_a_wider_window_has_room_for_it(world):
    app = world.start()
    async with app.run_test(size=(80, 24)) as pilot:
        about = await open_about(pilot, id="beside")
        about.show(FRIEREN)
        about.show(FRIEREN_2)
        await after_a_moment(pilot, world)
        assert world.mal.described == [WITNESS.mal_id]

        await pilot.resize_terminal(120, 24)
        await wait_for(pilot, SYNOPSIS)
        assert world.mal.described == [WITNESS.mal_id, FRIEREN_2.mal_id]


async def test_it_loads_the_current_title_when_the_screen_switches_to_it(world):
    app = world.start()
    async with app.run_test(size=(80, 24)) as pilot:
        about = await open_about(pilot)
        about.display = False
        about.show(FRIEREN)
        await after_a_moment(pilot, world)
        assert world.mal.described == [WITNESS.mal_id]

        about.display = True
        await wait_for(pilot, SYNOPSIS)
        assert world.mal.described == [WITNESS.mal_id, FRIEREN.mal_id]


async def test_it_loads_also_when_textual_misses_that_it_is_shown(world):
    """Textual compares two layouts to find out, and here something asks for the new one first."""
    app = world.start()
    async with app.run_test(size=(80, 24)) as pilot:
        about = await open_about(pilot)
        about.display = False
        about.show(FRIEREN)
        await after_a_moment(pilot, world)

        about.display = True
        compositor = app.screen._compositor
        compositor._full_map_invalidated = True  # as after scrolling
        assert about in compositor.full_map
        await wait_for(pilot, SYNOPSIS)


async def test_it_asks_nothing_while_another_screen_covers_it(world):
    app = world.start()
    async with app.run_test(size=(80, 24)) as pilot:
        about = await open_about(pilot)
        await app.push_screen(Screen())
        about.show(FRIEREN)
        await after_a_moment(pilot, world)
        assert world.mal.described == [WITNESS.mal_id]

        await app.pop_screen()
        await wait_for(pilot, SYNOPSIS)
        assert world.mal.described == [WITNESS.mal_id, FRIEREN.mal_id]


async def test_what_one_screen_has_loaded_the_others_show_too(world):
    app = world.start()
    async with app.run_test(size=(80, 24)) as pilot:
        below = await open_about(pilot)
        above = await open_about(pilot)
        below.show(FRIEREN)  # covered, so it does not ask
        above.show(FRIEREN)
        await wait_for(pilot, SYNOPSIS)

        await app.pop_screen()
        await wait_for(pilot, SYNOPSIS)
        assert world.mal.described == [FRIEREN.mal_id]


async def test_a_screen_opened_while_a_title_loads_gets_it_too(world):
    world.mal.responds.clear()
    app = world.start()
    async with app.run_test(size=(80, 24)) as pilot:
        below = await open_about(pilot)
        below.show(FRIEREN)
        await until(pilot, lambda: world.mal.described == [FRIEREN.mal_id])
        above = await open_about(pilot)
        above.show(FRIEREN)
        world.mal.responds.set()
        await wait_for(pilot, SYNOPSIS)


async def test_an_answer_that_came_after_its_screen_was_closed_is_not_lost(world):
    world.mal.responds.clear()
    app = world.start()
    async with app.run_test(size=(80, 24)) as pilot:
        below = await open_about(pilot)
        above = await open_about(pilot)
        others = set(threading.enumerate())
        above.show(FRIEREN)
        await until(pilot, lambda: world.mal.described == [FRIEREN.mal_id])
        [job] = [each for each in set(threading.enumerate()) - others if each.name == "anime-job"]
        await app.pop_screen()
        world.mal.responds.set()
        await until(pilot, lambda: not job.is_alive(), "the answer")

        below.show(FRIEREN)
        await pilot.pause()
        assert SYNOPSIS in screen_text(app)
        assert world.mal.described == [FRIEREN.mal_id]


async def test_details_that_a_screen_has_loaded_are_not_asked_for(world):
    app = world.start()
    async with app.run_test(size=(80, 24)) as pilot:
        about = await open_about(pilot)
        about.show(await asyncio.to_thread(app.backend.details, FRIEREN))
        await wait_for(pilot, SYNOPSIS)
        await after_a_moment(pilot, world)
        assert world.mal.described == [FRIEREN.mal_id, WITNESS.mal_id]


@pytest.mark.parametrize(
    ("anime", "client_id", "synopsis", "error", "sentence"),
    [
        (NO_MAL_ID, "id", SYNOPSIS, None, "this title has no single entry on MyAnimeList."),
        (FRIEREN, None, SYNOPSIS, None, "Press a to enter one."),
        (FRIEREN, "id", None, None, "MyAnimeList has no synopsis for this title."),
        (FRIEREN, "id", SYNOPSIS, MalError("Could not reach it."), "Could not reach it."),
        (FRIEREN, "id", SYNOPSIS, InvalidClientId("Not this one."), "Not this one. Press a to"),
    ],
    ids=["no MAL id", "no Client ID", "no synopsis", "no connection", "wrong Client ID"],
)
async def test_a_sentence_says_why_there_is_no_description(
    world, anime, client_id, synopsis, error, sentence
):
    world.client_id, world.mal.synopsis, world.mal.error = client_id, synopsis, error
    app = world.start()
    async with app.run_test(size=(100, 24), notifications=True) as pilot:
        about = await open_about(pilot)
        about.show(anime)
        await wait_for(pilot, sentence)
        assert anime.title in screen_text(app)  # the heading stays
        assert not app.screen.query(Toast)


@pytest.mark.parametrize(
    "error",
    [MalError("Could not reach it."), InvalidClientId("Not this one.")],
    ids=["no connection", "wrong Client ID"],
)
async def test_it_names_no_key_while_a_key_would_be_typed(world, error):
    world.mal.error = error
    app = world.start()
    async with app.run_test(size=(100, 24)) as pilot:
        about = await open_about(pilot)
        field = Input()
        await app.screen.mount(field)
        about.show(FRIEREN)
        await wait_for(pilot, "Press")

        field.focus()
        await until(pilot, lambda: "Press" not in screen_text(app), "the advice to go")
        assert f"No description. {error}" in screen_text(app)

        app.screen.set_focus(None)
        await wait_for(pilot, "Press")


async def test_after_an_error_the_next_look_at_the_title_tries_again(world):
    world.mal.error = MalError("Could not reach MyAnimeList.")
    app = world.start()
    async with app.run_test(size=(80, 24)) as pilot:
        about = await open_about(pilot)
        about.show(FRIEREN)
        await wait_for(pilot, "Could not reach MyAnimeList.")
        world.mal.error = None
        await after_a_moment(pilot, world)
        assert world.mal.described == [FRIEREN.mal_id, WITNESS.mal_id]

        about.show(FRIEREN)
        await wait_for(pilot, SYNOPSIS)


@pytest.mark.parametrize(
    ("client_id", "error"),
    [(None, None), ("wrong", InvalidClientId("MyAnimeList does not accept the Client ID."))],
    ids=["none before", "a wrong one before"],
)
async def test_a_client_id_entered_meanwhile_brings_the_description(world, client_id, error):
    world.client_id, world.mal.error = client_id, error
    app = world.start()
    async with app.run_test(size=(100, 24)) as pilot:
        about = await open_about(pilot)
        about.show(FRIEREN)
        await wait_for(pilot, "Press a to")

        world.client_id, world.mal.error = "id", None
        app.account_changed()
        await wait_for(pilot, SYNOPSIS)


async def test_an_error_from_before_the_client_id_was_changed_does_not_stay(world, monkeypatch):
    answer, entered, asked = world.mal.details, threading.Event(), []

    def the_first_fails_late(mal_id):
        asked.append(mal_id)
        if len(asked) == 1:
            assert entered.wait(10)
            raise MalError("Could not reach MyAnimeList.")
        return answer(mal_id)

    monkeypatch.setattr(world.mal, "details", the_first_fails_late)
    app = world.start()
    async with app.run_test(size=(80, 24)) as pilot:
        about = await open_about(pilot)
        await until(pilot, lambda: app._list_job is None)  # the news of the start is out
        await pilot.pause()
        changes = []
        app.titles_changed.subscribe(about, changes.append)
        about.show(FRIEREN)
        await until(pilot, lambda: asked)

        app.account_changed()
        await until(pilot, lambda: changes)
        entered.set()
        await wait_for(pilot, SYNOPSIS)


async def test_a_title_can_be_shown_before_the_widget_is_on_a_screen(world):
    app = world.start()
    async with app.run_test(size=(80, 24)) as pilot:
        about = About()
        about.show(FRIEREN)
        await app.screen.mount(about)
        await wait_for(pilot, SYNOPSIS)


async def test_a_message_stays_until_something_else_is_shown(world):
    world.mal.responds.clear()
    app = world.start()
    async with app.run_test(size=(80, 24)) as pilot:
        about = await open_about(pilot)
        about.show(FRIEREN)
        await until(pilot, lambda: world.mal.described == [FRIEREN.mal_id])
        about.show_message("Nothing was [found].")
        world.mal.responds.set()
        await answered(pilot, about)
        app.titles_changed.publish(None)
        await pilot.pause()
        assert lines(app) == ["Nothing was [found]."]

        about.show(None)
        await pilot.pause()
        assert screen_text(app) == ""


async def test_scrolling_goes_by_half_the_height_and_stops_at_the_ends(world):
    world.mal.synopsis = LONG
    app = world.start()
    async with app.run_test(size=(40, 10)) as pilot:
        about = await open_about(pilot)
        about.show(FRIEREN)
        await wait_for(pilot, "Paragraph 0")
        about.scroll_text(-1)
        assert about.scroll_offset.y == 0

        about.scroll_text(1)
        assert about.scroll_offset.y == 5
        for _ in range(20):
            about.scroll_text(1)
        await wait_for(pilot, "Paragraph 19")
        assert about.scroll_offset.y == about.max_scroll_y

        about.scroll_text(-1)
        assert about.scroll_offset.y == about.max_scroll_y - 5
        about.show(FRIEREN_2)
        assert about.scroll_offset.y == 0


async def test_it_fits_thirty_columns_and_five_lines(world):
    world.mal.synopsis = "A synopsis that takes several lines in a place as narrow as this one."
    app = world.start()
    async with app.run_test(size=(30, 5)) as pilot:
        about = await open_about(pilot)
        about.show(replace(FRIEREN, title="Frieren: Beyond Journey's End Season 2"))
        await until(pilot, lambda: about.max_scroll_y > 4)  # only with the synopsis there
        assert about.show_vertical_scrollbar and about.scrollbar_size_vertical == 1
        assert about.max_scroll_x == 0
        for _ in range(20):
            about.scroll_text(1)
        await wait_for(pilot, "as this one.")


async def test_lines_stay_readable_on_a_wide_screen(world):
    world.mal.synopsis = "word " * 200
    app = world.start()
    async with app.run_test(size=(200, 24)) as pilot:
        about = await open_about(pilot, heading=False)
        about.show(FRIEREN)
        await wait_for(pilot, "word word")
        assert 85 < max(len(line) for line in lines(app)) <= 90
