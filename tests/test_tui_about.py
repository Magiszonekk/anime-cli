"""The description of a title, over the real app, backend and a stand-in for MyAnimeList."""

from dataclasses import replace

import pytest
from fakes import FRIEREN, FRIEREN_2, on_mal
from textual.screen import Screen
from tui_fakes import wait_for

from anime_cli.tui.about import About


class Beside(Screen[None]):
    """A screen with nothing but the description."""

    def __init__(self, **options):
        super().__init__()
        self.about = About(**options)

    def compose(self):
        yield self.about


async def open_about(pilot, **options):
    screen = Beside(**options)
    await pilot.app.push_screen(screen)
    return screen.about


@pytest.mark.anyio
async def test_the_description_follows_the_title(world):
    world.mal.titles = [on_mal(FRIEREN)]
    app = world.start()
    async with app.run_test(size=(80, 24)) as pilot:
        about = await open_about(pilot)
        about.show(FRIEREN)
        await wait_for(pilot, "TV, 2023, 4 ep.")
        await wait_for(pilot, "An elf outlives her friends.")
        await wait_for(pilot, "Adventure, Fantasy")
        await wait_for(pilot, "Studio: Madhouse")

        world.mal.synopsis = "The second journey."
        about.show(FRIEREN_2)
        await wait_for(pilot, "The second journey.")
        assert world.mal.described == [FRIEREN.mal_id, FRIEREN_2.mal_id]


@pytest.mark.anyio
async def test_moving_through_a_list_asks_only_about_the_title_it_stops_at(world):
    app = world.start()
    async with app.run_test(size=(80, 24)) as pilot:
        about = await open_about(pilot)
        for number in range(1, 6):
            about.show(replace(FRIEREN, mal_id=number, title=f"Title {number}"))
        await wait_for(pilot, "An elf outlives her friends.")
        assert world.mal.described == [5]
