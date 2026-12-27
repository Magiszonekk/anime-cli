"""The app, the backend, the playback and the history working together."""

import pytest
from fakes import FRIEREN
from tui_fakes import until, wait_for

from anime_cli.mal import LoginRequired
from anime_cli.models import Audio


@pytest.mark.anyio
async def test_a_finished_episode_gets_from_the_player_to_the_list(world):
    world.mal.logged_in = True
    app = world.start()
    async with app.run_test(size=(100, 24), notifications=True) as pilot:
        await until(pilot, lambda: app.backend.user_name == "tester")
        app.playback.play_next(FRIEREN, Audio.SUB)
        video = await world.viewer.video()
        video.move(754)
        await wait_for(pilot, "▶ Frieren, episode 1   12:34 / 24:00")

        video.finish()
        await until(pilot, lambda: 52991 in world.mal.listed)
        assert world.mal.listed[52991].listed.watched == 1
        await wait_for(pilot, "MyAnimeList: Frieren, 1 of 4")
        [title] = app.backend.titles()
        assert title.last.episode == 1


@pytest.mark.anyio
@pytest.mark.parametrize(("width", "name"), [(80, "-narrow"), (109, "-narrow"), (110, "-wide")])
async def test_screens_know_whether_there_is_room_for_a_description(world, width, name):
    app = world.start()
    async with app.run_test(size=(width, 24)) as pilot:
        await pilot.pause()
        assert [each for each in ("-narrow", "-wide") if app.screen.has_class(each)] == [name]


@pytest.mark.anyio
async def test_a_login_that_runs_out_during_an_episode_names_the_key_that_helps(world):
    world.mal.logged_in = True
    app = world.start()
    async with app.run_test(size=(100, 24)) as pilot:
        await until(pilot, lambda: app.backend.user_name == "tester")
        app.playback.play_next(FRIEREN, Audio.SUB)
        video = await world.viewer.video()
        world.mal.error = LoginRequired()

        video.finish()

        await until(pilot, lambda: app._notifications)
        [news] = app._notifications
        assert news.message == (
            "MyAnimeList wants you to log in again. Press a to do it. "
            "Your progress is saved and will be sent later."
        )
