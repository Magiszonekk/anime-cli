"""The screen of one title, over the real app, backend, playback and history."""

import re
import threading
from dataclasses import replace

import pytest
from fakes import FRIEREN, on_mal, watched
from textual import events
from textual.widgets import Footer
from tui_fakes import screen_text, until, wait_for

from anime_cli.mal import Airing, InvalidClientId, MalError
from anime_cli.models import Anime, Audio
from anime_cli.providers import NoSource, ProviderUnavailable
from anime_cli.tui.about import About
from anime_cli.tui.account import AccountScreen
from anime_cli.tui.app import KeysScreen
from anime_cli.tui.browser import Browser, Tone
from anime_cli.tui.home import HomeScreen
from anime_cli.tui.title import TitleScreen

pytestmark = pytest.mark.anyio

NARROW = (80, 24)
WIDE = (140, 40)


@pytest.fixture
def world(world):
    world.site.names = {number: f"Part {number}" for number in (1, 2, 2.5, 3, 4)}
    return world


def browser(app):
    return app.screen.query_one(Browser)


def on(app):
    """The number of the episode under the cursor."""
    row = browser(app).highlighted
    return None if row is None else row.key


def rows(app):
    """What the list shows of each row: the number, the title and, if it has one, the state."""
    region = app.screen.query_one("_Rows").region
    strips = app.screen._compositor.render_strips()[region.y : region.bottom]
    lines = [strip.crop(region.x, region.right - 1).text.replace("▌", " ") for strip in strips]
    return [re.split(r" {2,}", line.strip()) for line in lines if line.strip()]


def states(app):
    return {number: state[0] if state else "" for number, _, *state in rows(app)}


def header(app):
    """The two lines of the header, without the space between their ends."""
    lines = screen_text(app).splitlines()[:2]
    return [" | ".join(re.split(r" {2,}", line.strip())) for line in lines]


def footer(app):
    return " ".join(screen_text(app).splitlines()[-1].split())


def read(app, widget):
    """What a widget shows, as one line."""
    region = app.screen.query_one(widget).content_region
    strips = app.screen._compositor.render_strips()[region.y : region.bottom]
    return " ".join(" ".join(strip.crop(region.x, region.right).text for strip in strips).split())


async def keys_are(pilot, present, absent=()):
    """Wait until the footer names some keys and not others. It follows a moment later."""

    def right():
        line = footer(pilot.app)
        return all(key in line for key in present) and not any(key in line for key in absent)

    await until(pilot, right, f"the footer with {present} and without {absent}")


def listed(world, state="watching", count=1, anime=FRIEREN, **fields):
    world.mal.logged_in = True
    world.mal.listed = {anime.mal_id: on_mal(anime, listed=watched(state, count), **fields)}


async def opened(pilot, anime: Anime = FRIEREN, audio=Audio.SUB):
    """Open the screen of a title and wait for its episodes."""
    app = pilot.app
    app.open_title(anime, audio)
    await until(
        pilot,
        lambda: (
            isinstance(app.screen, TitleScreen)
            and app.screen.query(Browser)
            and on(app) is not None
        ),
        "the episodes",
    )


async def playing(pilot, world, *keys):
    """Play the episode that the keys lead to, up to where it has a picture."""
    await pilot.press(*keys, "enter")
    video = await world.viewer.video()
    video.move(700)
    await until(pilot, lambda: "playing" in states(pilot.app).values())
    return video


async def turn(pilot, audio):
    await pilot.press("d")
    dubbed = audio is Audio.DUB
    await until(pilot, lambda: ("English dub" in screen_text(pilot.app)) is dubbed, str(audio))


async def ended(pilot):
    await until(pilot, lambda: pilot.app.playback.playing is None)
    await pilot.pause()


# Loading and the header


async def test_the_name_and_the_facts_are_there_before_anything_is_loaded(world):
    world.site.responds.clear()
    world.mal.responds.clear()
    async with world.start().run_test(size=NARROW) as pilot:
        pilot.app.open_title(FRIEREN)
        await wait_for(pilot, "Loading…")
        assert header(pilot.app) == ["Frieren", "TV, 2023, 4 ep."]

        world.site.responds.set()
        world.mal.responds.set()

        await wait_for(pilot, "Part 3")
        await wait_for(pilot, "TV, 2023, 4 ep., airing, score 8.40")  # from the description


async def test_the_header_says_what_the_list_says(world):
    listed(world, "watching", 1)
    async with world.start().run_test(size=NARROW) as pilot:
        await opened(pilot)
        await until(pilot, lambda: header(pilot.app)[0] == "Frieren | watching, 1 of 4")


@pytest.mark.parametrize(
    ("state", "count", "shown"),
    [
        ("plan_to_watch", 0, "planned"),
        ("on_hold", 2, "on hold, 2 of 4"),
        ("completed", 4, "completed, 4 of 4"),
        ("dropped", 1, "dropped, 1 of 4"),
    ],
)
async def test_the_states_of_the_list_have_plain_words(world, state, count, shown):
    listed(world, state, count)
    async with world.start().run_test(size=NARROW) as pilot:
        await opened(pilot)
        await until(pilot, lambda: header(pilot.app)[0] == f"Frieren | {shown}")


async def test_a_long_name_is_cut_and_the_state_stays(world):
    anime = replace(FRIEREN, title="[Oshi no Ko] 葬送のフリーレン " * 5)
    world.site.titles = [anime]
    listed(world, anime=anime)
    async with world.start().run_test(size=NARROW) as pilot:
        await opened(pilot, anime)
        await until(pilot, lambda: header(pilot.app)[0].endswith("… | watching, 1 of 4"))
        assert header(pilot.app)[0].startswith("[Oshi no Ko] 葬送のフリーレン [Oshi")


async def test_logging_in_and_out_brings_the_screen_up_to_date(world):
    listed(world, count=2)
    world.mal.logged_in = False
    async with world.start().run_test(size=NARROW) as pilot:
        await opened(pilot)
        assert header(pilot.app)[0] == "Frieren"
        assert states(pilot.app)["1"] == ""

        world.mal.logged_in = True
        pilot.app.account_changed()
        await until(pilot, lambda: header(pilot.app)[0] == "Frieren | watching, 2 of 4")
        assert states(pilot.app) == {"1": "watched", "2": "watched", "2.5": "", "3": ""}

        world.mal.logged_in = False
        pilot.app.account_changed()
        await until(pilot, lambda: header(pilot.app)[0] == "Frieren")
        assert states(pilot.app)["1"] == ""


async def test_a_title_without_a_mal_id_has_its_episodes_and_asks_mal_nothing(world):
    anime = replace(FRIEREN, mal_id=None)
    world.site.titles = [anime]
    listed(world)
    async with world.start().run_test(size=WIDE) as pilot:
        await opened(pilot, anime)

        assert header(pilot.app) == ["Frieren", "TV, 2023, 4 ep."]
        assert world.mal.described == []


async def test_the_description_is_asked_for_once_there_is_a_client_id(world):
    world.client_id = None
    async with world.start().run_test(size=NARROW) as pilot:
        await opened(pilot)
        assert world.mal.described == []

        world.client_id = "id"
        pilot.app.account_changed()

        await wait_for(pilot, "score 8.40")


async def test_a_description_that_failed_is_asked_for_again_with_r(world):
    world.mal.error = MalError("Could not reach MyAnimeList: timed out.")
    async with world.start().run_test(size=WIDE) as pilot:
        await opened(pilot)
        await until(pilot, lambda: "Press r to try again." in read(pilot.app, About))
        assert states(pilot.app)  # the episodes are there all the same

        world.mal.error = None
        await pilot.press("r")

        await wait_for(pilot, "score 8.40")


async def test_a_description_that_was_read_before_is_there_at_once(world, monkeypatch):
    async with world.start().run_test(size=WIDE) as pilot:
        pilot.app.backend.details(FRIEREN)  # as the main screen does
        monkeypatch.setattr(pilot.app.backend, "details", pytest.fail)  # nothing left to ask
        world.site.responds.clear()  # it does not wait for the episodes either

        pilot.app.open_title(FRIEREN)

        await wait_for(pilot, "An elf outlives her friends.")
        await wait_for(pilot, "TV, 2023, 4 ep., airing, score 8.40")
        world.site.responds.set()


async def test_a_refused_client_id_names_the_key_that_mends_it(world):
    world.mal.error = InvalidClientId("MyAnimeList does not accept the Client ID.")
    async with world.start().run_test(size=WIDE) as pilot:
        await opened(pilot)

        await until(pilot, lambda: "Press a to enter another one." in read(pilot.app, About))


# The rows


async def test_each_episode_says_how_far_it_was_watched(world):
    world.history.record(FRIEREN, 1, 1400, 1440)
    world.history.record(FRIEREN, 2, 754, 1440)
    async with world.start().run_test(size=NARROW) as pilot:
        await opened(pilot)

        assert rows(pilot.app) == [
            ["1", "Part 1", "watched"],
            ["2", "Part 2", "12:34"],
            ["2.5", "Part 2.5"],
            ["3", "Part 3"],
        ]
        assert browser(pilot.app).highlighted.tone is Tone.ACCENT  # on the interrupted one
        await pilot.press("up")
        assert browser(pilot.app).highlighted.tone is Tone.DIM
        await pilot.press("down", "down")
        assert browser(pilot.app).highlighted.tone is Tone.NORMAL


async def test_what_the_list_counts_is_watched_too(world):
    listed(world, count=3)
    async with world.start().run_test(size=NARROW) as pilot:
        await opened(pilot)

        await until(
            pilot,
            lambda: states(pilot.app) == dict.fromkeys(["1", "2", "2.5", "3"], "watched"),
        )


async def test_texts_of_the_site_are_shown_literally(world):
    world.site.names = {1: "[bold]The End[/] \x1b]0;x\x07", 2: "旅の終わり [2]"}
    async with world.start().run_test(size=NARROW) as pilot:
        await opened(pilot)

        assert rows(pilot.app)[:2] == [["1", "[bold]The End[/] ]0;x"], ["2", "旅の終わり [2]"]]


@pytest.mark.parametrize(
    ("finished", "expected"),
    [((), 1), ((1,), 2), ((1, 2), 2.5), ((1, 2, 2.5, 3), 3)],
    ids=["new", "after one", "a half episode", "all watched"],
)
async def test_the_cursor_starts_on_the_episode_to_continue_with(world, finished, expected):
    for number in finished:
        world.history.record(FRIEREN, number, 1400, 1440)
    async with world.start().run_test(size=NARROW) as pilot:
        await opened(pilot)

        assert on(pilot.app) == expected


async def test_a_show_with_more_than_a_thousand_episodes(world):
    one_piece = replace(FRIEREN, title="One Piece", episode_count=None)
    world.site.titles = [one_piece]
    world.site.numbers = list(range(1, 1179))
    world.site.names = {}
    listed(world, count=1100, anime=one_piece)
    async with world.start().run_test(size=NARROW) as pilot:
        await opened(pilot, one_piece)

        assert on(pilot.app) == 1101
        assert header(pilot.app)[0] == "One Piece | watching, 1100"
        assert ["1100", "watched"] in rows(pilot.app)
        await pilot.press("slash", "1", "1", "7", "8", "enter", "enter")
        video = await world.viewer.video()
        assert video.title == "One Piece, episode 1178"


async def test_a_film_has_one_row_and_no_episode_number_in_the_player(world):
    film = replace(FRIEREN, title="Your Name.", kind="MOVIE", episode_count=1)
    world.site.titles = [film]
    world.site.numbers = [1]
    world.site.names = {}
    async with world.start().run_test(size=NARROW) as pilot:
        await opened(pilot, film)
        assert rows(pilot.app) == [["1"]]

        await pilot.press("enter")

        assert (await world.viewer.video()).title == "Your Name."


async def test_a_title_from_mal_is_looked_up_on_the_site_once(world):
    anime = on_mal(FRIEREN).anime  # its provider_id is not the one of the site
    world.history.record(FRIEREN, 1, 1400, 1440)
    async with world.start().run_test(size=NARROW) as pilot:
        await opened(pilot, anime)
        assert states(pilot.app)["1"] == "watched"
        assert on(pilot.app) == 2

        await pilot.press("d")
        await wait_for(pilot, "English dub")
        await pilot.press("r")
        await until(pilot, lambda: "↻" not in screen_text(pilot.app))
        await playing(pilot, world)

        assert world.site.searches == ["Frieren"]
        assert states(pilot.app)["2"] == "playing"


# Playing


async def test_enter_plays_the_episode_under_the_cursor(world):
    async with world.start().run_test(size=NARROW) as pilot:
        await opened(pilot)
        video = await playing(pilot, world, "down", "down")

        assert video.title == "Frieren, episode 2.5"
        assert states(pilot.app)["2.5"] == "playing"
        await wait_for(pilot, "▶ Frieren, episode 2.5")


async def test_the_screen_can_be_left_while_an_episode_goes_on(world):
    async with world.start().run_test(size=NARROW) as pilot:
        await opened(pilot)
        video = await playing(pilot, world)

        await pilot.press("escape")

        await until(pilot, lambda: isinstance(pilot.app.screen, HomeScreen))
        assert not video.stopped
        video.move(800)  # it answers, so it is still open
        await opened(pilot)
        assert states(pilot.app)["1"] == "playing"


async def test_a_watched_episode_hands_the_cursor_to_the_next_one(world):
    async with world.start().run_test(size=NARROW) as pilot:
        await opened(pilot)
        video = await playing(pilot, world, "down")

        video.finish()

        await until(pilot, lambda: on(pilot.app) == 2.5)
        assert states(pilot.app)["2"] == "watched"
        assert pilot.app.playback.playing is None  # the next one waits for enter
        assert world.viewer.titles == ["Frieren, episode 2"]


async def test_the_cursor_stays_where_the_user_has_moved_it(world):
    async with world.start().run_test(size=NARROW) as pilot:
        await opened(pilot)
        video = await playing(pilot, world)
        await pilot.press("end")

        video.finish()
        await ended(pilot)

        assert states(pilot.app)["1"] == "watched"
        assert on(pilot.app) == 3


async def test_the_cursor_stays_on_an_episode_that_was_not_finished(world):
    async with world.start().run_test(size=NARROW) as pilot:
        await opened(pilot)
        video = await playing(pilot, world)

        video.close()
        await ended(pilot)

        assert states(pilot.app)["1"] == "11:40"
        assert on(pilot.app) == 1


async def test_a_second_viewing_that_is_closed_at_once_moves_nothing(world):
    world.history.record(FRIEREN, 1, 1400, 1440)
    async with world.start().run_test(size=NARROW) as pilot:
        await opened(pilot)
        await pilot.press("up", "enter")
        video = await world.viewer.video()
        video.move(5)  # too short to be remembered, it stays watched
        await until(pilot, lambda: states(pilot.app)["1"] == "playing")

        video.close()
        await ended(pilot)

        assert states(pilot.app)["1"] == "watched"
        assert on(pilot.app) == 1


async def test_an_episode_that_ends_under_the_account_window_is_up_to_date(world):
    async with world.start().run_test(size=NARROW) as pilot:
        await opened(pilot)
        screen = pilot.app.screen
        video = await playing(pilot, world)
        await pilot.press("a")
        await until(pilot, lambda: isinstance(pilot.app.screen, AccountScreen))

        video.finish()
        await ended(pilot)
        await pilot.press("escape")

        await until(pilot, lambda: pilot.app.screen is screen)
        assert states(pilot.app)["1"] == "watched"
        assert on(pilot.app) == 2


async def test_the_count_of_the_list_follows_a_watched_episode(world):
    listed(world, count=0)
    async with world.start().run_test(size=NARROW) as pilot:
        await opened(pilot)
        video = await playing(pilot, world)

        video.finish()

        await until(pilot, lambda: header(pilot.app)[0] == "Frieren | watching, 1 of 4")


# Dub


@pytest.mark.parametrize("audio", [Audio.SUB, Audio.DUB])
async def test_only_the_list_of_the_audio_that_plays_says_playing(world, audio):
    other = Audio.DUB if audio is Audio.SUB else Audio.SUB
    async with world.start().run_test(size=NARROW) as pilot:
        await opened(pilot, audio=audio)
        await playing(pilot, world)

        await turn(pilot, other)
        assert "playing" not in states(pilot.app).values()

        await turn(pilot, audio)
        assert states(pilot.app)["1"] == "playing"


async def test_a_rewatch_with_the_dub_that_is_closed_at_once_moves_nothing(world):
    world.history.record(FRIEREN, 1, 1400, 1440)
    async with world.start().run_test(size=NARROW) as pilot:
        dub = pilot.app.backend.open(FRIEREN, Audio.DUB)
        pilot.app.playback.play(dub, dub.episodes[0])  # as from the main screen
        video = await world.viewer.video()
        video.move(5)  # too short to be remembered, it stays watched
        await opened(pilot)  # the list with subtitles
        await pilot.press("up")

        video.close()
        await ended(pilot)

        assert states(pilot.app)["1"] == "watched"
        assert on(pilot.app) == 1


async def test_d_changes_between_the_dub_and_the_subtitles(world):
    async with world.start().run_test(size=NARROW) as pilot:
        await opened(pilot)
        await keys_are(pilot, ["d Dub"])
        await wait_for(pilot, "score 8.40")

        await pilot.press("d")
        await until(pilot, lambda: header(pilot.app)[1].endswith("| English dub"))
        await keys_are(pilot, ["d Subtitles"])
        await pilot.press("enter")
        await world.viewer.video()
        assert world.viewer.urls[-1][0] == "https://example.com/dub/1/1080"

        world.site.responds.clear()  # both lists are kept
        await pilot.press("d")
        await until(pilot, lambda: "English dub" not in screen_text(pilot.app))
        await pilot.press("d")
        await until(pilot, lambda: "English dub" in screen_text(pilot.app))


async def test_the_episodes_stay_while_the_dub_is_loading(world):
    async with world.start().run_test(size=NARROW) as pilot:
        await opened(pilot)
        world.site.responds.clear()

        await pilot.press("d")

        await wait_for(pilot, "↻")
        assert "Part 3" in screen_text(pilot.app)
        assert "English dub" not in screen_text(pilot.app)
        await pilot.press("d")  # changes nothing while the dub is on its way
        world.site.responds.set()
        await wait_for(pilot, "English dub")
        assert "↻" not in screen_text(pilot.app)


@pytest.mark.parametrize(("start", "expected"), [(2, 2), (3, 2.5)], ids=["there", "not there"])
async def test_the_cursor_stays_on_its_episode_in_the_other_audio(world, start, expected):
    episodes = world.site.episodes

    def fewer_in_the_dub(anime, audio=Audio.SUB):
        found = episodes(anime, audio)
        return found[:-1] if audio is Audio.DUB else found

    world.site.episodes = fewer_in_the_dub
    async with world.start().run_test(size=NARROW) as pilot:
        await opened(pilot)
        browser(pilot.app).move_to(start)

        await pilot.press("d")
        await wait_for(pilot, "English dub")

        assert on(pilot.app) == expected


def dub_without(world, *missing, count=12):
    """The dub of a show lacks some of its episodes."""
    world.site.numbers = list(range(1, count + 1))
    world.site.names = {number: f"Part {number}" for number in world.site.numbers}
    episodes = world.site.episodes

    def fewer_in_the_dub(anime, audio=Audio.SUB):
        found = episodes(anime, audio)
        if audio is Audio.DUB:
            return [episode for episode in found if episode.number not in missing]
        return found

    world.site.episodes = fewer_in_the_dub


async def test_coming_back_from_a_dub_that_is_behind_finds_the_cursor_where_it_was(world):
    dub_without(world, 9, 10, 11, 12)
    async with world.start().run_test(size=NARROW) as pilot:
        await opened(pilot)
        browser(pilot.app).move_to(11)

        for _ in range(2):  # the first time the dub is loaded, then it is kept
            await turn(pilot, Audio.DUB)
            assert on(pilot.app) == 8
            await turn(pilot, Audio.SUB)
            assert on(pilot.app) == 11


@pytest.mark.parametrize(("keys", "expected"), [(["up"], 7), (["up", "down"], 8)])
async def test_a_cursor_that_was_moved_in_the_dub_stays_on_its_episode(world, keys, expected):
    dub_without(world, 9, 10, 11, 12)
    async with world.start().run_test(size=NARROW) as pilot:
        await opened(pilot)
        browser(pilot.app).move_to(11)
        await turn(pilot, Audio.DUB)

        await pilot.press(*keys)
        await turn(pilot, Audio.SUB)

        assert on(pilot.app) == expected


@pytest.mark.parametrize(
    ("before", "after"),
    [
        (["slash", "1", "1", "enter"], ["escape"]),  # to see whether the dub has it
        ([], ["slash", "x", "enter", "escape"]),  # a typo in the filter
    ],
)
async def test_a_filter_that_hides_every_episode_does_not_move_the_cursor(world, before, after):
    dub_without(world, 9, 10, 11, 12)
    async with world.start().run_test(size=NARROW) as pilot:
        await opened(pilot)
        browser(pilot.app).move_to(11)
        await pilot.press(*before)

        await turn(pilot, Audio.DUB)
        await pilot.press(*after)
        await turn(pilot, Audio.SUB)

        assert on(pilot.app) == 11


async def test_an_episode_finished_in_the_dub_moves_the_cursor_on(world):
    dub_without(world, 5)
    async with world.start().run_test(size=NARROW) as pilot:
        await opened(pilot)
        browser(pilot.app).move_to(5)
        await turn(pilot, Audio.DUB)
        video = await playing(pilot, world)  # episode 6, in the place of the missing one

        video.finish()
        await until(pilot, lambda: on(pilot.app) == 7)
        await turn(pilot, Audio.SUB)

        assert on(pilot.app) == 7


async def test_an_episode_to_come_back_to_that_ends_meanwhile_moves_the_cursor_on(world):
    dub_without(world, 9, 10, 11, 12)
    async with world.start().run_test(size=NARROW) as pilot:
        await opened(pilot)
        browser(pilot.app).move_to(11)
        video = await playing(pilot, world)
        await turn(pilot, Audio.DUB)

        video.finish()
        await ended(pilot)
        await turn(pilot, Audio.SUB)

        assert on(pilot.app) == 12


async def test_a_gap_in_the_dub_does_not_skip_an_episode(world):
    dub_without(world, 11, 12, count=13)
    async with world.start().run_test(size=NARROW) as pilot:
        await opened(pilot, audio=Audio.DUB)  # the list with the gap is loaded first
        await turn(pilot, Audio.SUB)
        browser(pilot.app).move_to(11)
        video = await playing(pilot, world)
        await turn(pilot, Audio.DUB)

        video.finish()
        await ended(pilot)
        await turn(pilot, Audio.SUB)

        assert on(pilot.app) == 12


async def test_a_missing_dub_is_said_and_changes_nothing(world):
    world.site.has_dub = False
    async with world.start().run_test(size=NARROW, notifications=True) as pilot:
        await opened(pilot)
        await pilot.press("down")

        await pilot.press("d")

        await wait_for(pilot, "lists no English dub")
        assert "English dub" not in header(pilot.app)[1]
        assert "Part 3" in screen_text(pilot.app)
        assert on(pilot.app) == 2
        await keys_are(pilot, ["d Dub"])


async def test_a_screen_for_a_missing_dub_leads_to_the_subtitles(world):
    world.site.has_dub = False
    async with world.start().run_test(size=NARROW) as pilot:
        pilot.app.open_title(FRIEREN, Audio.DUB)
        await wait_for(pilot, "lists no English dub")
        await keys_are(pilot, ["d Subtitles"])

        await pilot.press("d")

        await wait_for(pilot, "Part 3")
        assert "English dub" not in screen_text(pilot.app)
        assert on(pilot.app) == 1
        await until(pilot, lambda: pilot.app.screen.focused is not None)
        await pilot.press("down")
        assert on(pilot.app) == 2


# The description


async def test_a_wide_screen_has_the_description_beside_the_episodes(world):
    async with world.start().run_test(size=WIDE) as pilot:
        await opened(pilot)
        about, episodes = pilot.app.screen.query_one(About), browser(pilot.app)

        assert about.display and episodes.display
        assert about.region.x >= episodes.region.right
        await keys_are(pilot, ["? Keys"], absent=["i Info"])
        await pilot.press("i")
        assert about.display and episodes.display


@pytest.mark.parametrize("back", ["i", "escape"])
async def test_a_narrow_screen_shows_the_description_instead_of_the_episodes(world, back):
    async with world.start().run_test(size=NARROW) as pilot:
        await opened(pilot)
        screen = pilot.app.screen
        about, episodes = screen.query_one(About), browser(pilot.app)
        assert not about.display
        await keys_are(pilot, ["i Info"])

        await pilot.press("i")

        await until(pilot, lambda: about.display and not episodes.display)
        await keys_are(pilot, ["i Episodes"], absent=["enter Play", "/ Filter"])
        assert about.region.width == 80
        assert screen.focused is None
        await pilot.press("enter")  # there is no episode to be seen
        assert pilot.app.playback.playing is None

        await pilot.press(back)

        await until(pilot, lambda: episodes.display and not about.display)
        assert pilot.app.screen is screen
        await until(pilot, lambda: screen.focused is not None)
        await pilot.press("down")
        assert on(pilot.app) == 2


async def test_resizing_in_the_description_leaves_nothing_empty_or_hidden(world):
    async with world.start().run_test(size=NARROW) as pilot:
        await opened(pilot)
        screen = pilot.app.screen
        about, episodes = screen.query_one(About), browser(pilot.app)
        await pilot.press("i")

        await pilot.resize_terminal(*WIDE)
        await until(pilot, lambda: about.display and episodes.display)
        await until(pilot, lambda: screen.focused is not None)

        await pilot.resize_terminal(*NARROW)
        await until(pilot, lambda: episodes.display and not about.display)
        await until(pilot, lambda: screen.focused is not None)
        await keys_are(pilot, ["i Info", "enter Play"])


async def test_a_closed_window_gives_the_hidden_list_no_focus(world):
    async with world.start().run_test(size=NARROW) as pilot:
        await opened(pilot)
        screen = pilot.app.screen
        await pilot.press("i", "a")
        await until(pilot, lambda: isinstance(pilot.app.screen, AccountScreen))

        await pilot.press("escape")

        await until(pilot, lambda: pilot.app.screen is screen)
        await pilot.pause()
        assert screen.focused is None


@pytest.mark.parametrize("size", [NARROW, WIDE])
async def test_capital_j_and_k_scroll_the_description(world, monkeypatch, size):
    scrolled = []
    monkeypatch.setattr(About, "scroll_text", lambda about, direction: scrolled.append(direction))
    async with world.start().run_test(size=size) as pilot:
        await opened(pilot)
        if size == NARROW:
            await pilot.press("J")
            assert scrolled == []  # it is not there
            await pilot.press("i")

        await pilot.press("J", "K")
        assert scrolled == [1, -1]

        await pilot.press("question_mark")
        await wait_for(pilot, "Scroll description down")
        assert "Scroll description up" in screen_text(pilot.app)


async def test_the_arrows_scroll_a_description_that_is_alone_on_the_screen(world, monkeypatch):
    scrolled = []
    monkeypatch.setattr(About, "scroll_text", lambda about, direction: scrolled.append(direction))
    async with world.start().run_test(size=NARROW) as pilot:
        await opened(pilot)
        await pilot.press("down", "up")
        assert scrolled == []  # they move the cursor
        await pilot.press("i")

        await pilot.press("down", "up", "j", "k")

        assert scrolled == [1, -1, 1, -1]
        assert on(pilot.app) == 1


# Without episodes


async def test_a_title_that_is_not_out_yet_says_when_it_starts(world):
    world.site.numbers = []
    world.mal.titles = [on_mal(FRIEREN, Airing.UPCOMING, start_date="2027-01-10", score=None)]
    async with world.start().run_test(size=NARROW) as pilot:
        pilot.app.open_title(FRIEREN)

        await wait_for(pilot, "Frieren is not out yet (starts 2027-01-10).")

        about = pilot.app.screen.query_one(About)
        assert about.display and about.region.width == 80
        assert not browser(pilot.app).display
        assert header(pilot.app)[1] == "TV, 2023, 4 ep., starts 2027-01-10"
        await keys_are(pilot, ["esc Back"], absent=["i Info", "enter Play", "d Dub"])
        await pilot.press("escape")
        await until(pilot, lambda: isinstance(pilot.app.screen, HomeScreen))


@pytest.mark.parametrize("size", [NARROW, WIDE])
async def test_a_title_that_the_site_does_not_have_says_so(world, size):
    anime = on_mal(replace(FRIEREN, mal_id=111, title="Somewhere Else")).anime
    async with world.start().run_test(size=size) as pilot:
        pilot.app.open_title(anime)

        await wait_for(pilot, 'Could not find "Somewhere Else" on fake.')

        about = pilot.app.screen.query_one(About)
        await until(pilot, lambda: about.region.width == size[0], "the whole width for it")
        assert not browser(pilot.app).display
        assert pilot.app.screen.focused is None


@pytest.mark.parametrize("size", [NARROW, WIDE])
async def test_without_a_video_source_the_description_has_the_screen_to_itself(world, size):
    world.site.error = NoSource("No source, see https://example.com")
    async with world.start().run_test(size=size, notifications=True) as pilot:
        pilot.app.open_title(FRIEREN)

        await wait_for(pilot, "An elf outlives her friends.")
        await wait_for(pilot, "No source, see https://example.com")

        about = pilot.app.screen.query_one(About)
        await until(pilot, lambda: about.region.width == size[0], "the whole width for it")
        assert not browser(pilot.app).display
        assert "try again" not in screen_text(pilot.app)
        await keys_are(pilot, ["esc Back"], absent=["enter Play", "d Dub"])
        await pilot.press("d", "enter")  # neither has anything to do
        await pilot.pause()
        assert not pilot.app._notifications


async def test_a_title_that_is_not_out_yet_says_when_it_starts_also_without_a_source(world):
    world.site.error = NoSource("No source, see https://example.com")
    world.mal.titles = [on_mal(FRIEREN, Airing.UPCOMING, start_date="2027-01-10", score=None)]
    async with world.start().run_test(size=NARROW) as pilot:
        pilot.app.open_title(FRIEREN)

        await wait_for(pilot, "Frieren is not out yet (starts 2027-01-10).")
        assert "No source" not in screen_text(pilot.app)


async def test_one_escape_leaves_a_title_that_turns_out_to_have_no_episodes(world):
    world.site.numbers = []
    world.site.responds.clear()
    async with world.start().run_test(size=NARROW) as pilot:
        pilot.app.open_title(FRIEREN)
        await wait_for(pilot, "Loading…")
        await pilot.press("i")  # to read while it loads
        world.site.responds.set()
        await wait_for(pilot, "lists no episodes")

        await pilot.press("escape")

        await until(pilot, lambda: isinstance(pilot.app.screen, HomeScreen))


async def test_a_list_that_is_gone_does_not_get_the_focus_back(world):
    world.site.numbers = []
    world.site.responds.clear()
    async with world.start().run_test(size=NARROW) as pilot:
        pilot.app.open_title(FRIEREN)
        await wait_for(pilot, "Loading…")
        screen = pilot.app.screen
        await until(pilot, lambda: screen.focused is not None)
        pilot.app.post_message(events.AppBlur())  # the user looks at another window
        await pilot.pause()

        world.site.responds.set()
        await wait_for(pilot, "lists no episodes")
        pilot.app.post_message(events.AppFocus())
        await pilot.pause()
        await pilot.pause()

        assert screen.focused is None


async def test_news_in_an_unselected_window_leaves_the_focus_in_the_filter(world):
    async with world.start().run_test(size=NARROW) as pilot:
        await opened(pilot)
        screen = pilot.app.screen
        await pilot.press("slash", "3")
        filter_input = screen.focused
        pilot.app.post_message(events.AppBlur())  # the user looks at another window
        await until(pilot, lambda: screen.focused is None)

        pilot.app.titles_changed.publish(None)
        await pilot.pause()
        pilot.app.post_message(events.AppFocus())

        await until(pilot, lambda: screen.focused is filter_input)


@pytest.mark.parametrize("size", [NARROW, WIDE])
async def test_the_window_of_keys_works_on_a_title_without_episodes(world, monkeypatch, size):
    scrolled = []
    monkeypatch.setattr(About, "scroll_text", lambda about, direction: scrolled.append(direction))
    world.site.numbers = []
    world.site.responds.clear()
    async with world.start().run_test(size=size) as pilot:
        pilot.app.open_title(FRIEREN)
        await wait_for(pilot, "Loading…")
        screen = pilot.app.screen
        await pilot.press("question_mark")  # while the list still has the focus
        await until(pilot, lambda: isinstance(pilot.app.screen, KeysScreen))
        world.site.responds.set()
        await until(pilot, lambda: screen.has_class("-empty"))
        await pilot.press("escape")
        await until(pilot, lambda: pilot.app.screen is screen)
        assert screen.focused is None  # not given back to the list that is gone

        await pilot.press("question_mark")
        await until(pilot, lambda: isinstance(pilot.app.screen, KeysScreen))
        here = {text for _, text in pilot.app.screen.sections["Here"]}
        scrolling = {"Scroll description down", "Scroll description up"}
        assert here == {"Dub", "Back", "Refresh"} | scrolling
        await pilot.press("question_mark")
        await until(pilot, lambda: pilot.app.screen is screen)
        assert screen.focused is None

        await pilot.press("J", "K", "escape")  # the keys of the screen work again
        await until(pilot, lambda: isinstance(pilot.app.screen, HomeScreen))
        assert scrolled == [1, -1]


# Failures and refreshing


async def test_a_site_that_cannot_be_reached_is_said_and_r_tries_again(world):
    world.site.error = ProviderUnavailable("Could not reach fake: timed out")
    async with world.start().run_test(size=NARROW) as pilot:
        pilot.app.open_title(FRIEREN)
        await wait_for(pilot, "Could not reach fake: timed out. Press r to try again.")
        assert browser(pilot.app).display  # the message is where the episodes belong

        world.site.error = None
        await pilot.press("r")

        await wait_for(pilot, "Part 3")
        assert on(pilot.app) == 1


async def test_r_finds_the_first_episode_of_a_title_that_had_none(world):
    world.site.numbers = []
    async with world.start().run_test(size=NARROW) as pilot:
        pilot.app.open_title(FRIEREN)
        await wait_for(pilot, "lists no episodes")
        world.site.numbers = [1, 2]

        await pilot.press("r")

        await wait_for(pilot, "Part 2")
        assert "lists no episodes" not in screen_text(pilot.app)
        await until(pilot, lambda: pilot.app.screen.focused is not None)
        await keys_are(pilot, ["enter Play", "d Dub", "i Info"])
        await pilot.press("down")
        assert on(pilot.app) == 2


async def test_r_finds_a_new_episode_and_leaves_the_cursor(world):
    async with world.start().run_test(size=NARROW) as pilot:
        await opened(pilot)
        await pilot.press("down")
        world.site.numbers = [1, 2, 2.5, 3, 4]

        await pilot.press("r")

        await wait_for(pilot, "Part 4")
        assert on(pilot.app) == 2


async def test_a_failed_refresh_keeps_the_episodes(world):
    async with world.start().run_test(size=NARROW, notifications=True) as pilot:
        await opened(pilot)
        world.site.error = ProviderUnavailable("Could not reach fake: timed out")

        await pilot.press("r")

        await wait_for(pilot, "Could not reach fake: timed out")
        assert "Part 3" in screen_text(pilot.app)
        await until(pilot, lambda: "↻" not in screen_text(pilot.app))


def jobs_running():
    return any(thread.name == "anime-job" for thread in threading.enumerate())


async def test_the_screen_can_be_left_while_it_is_loading(world):
    world.site.responds.clear()
    async with world.start().run_test(size=NARROW, notifications=True) as pilot:
        pilot.app.open_title(FRIEREN)
        await wait_for(pilot, "Loading…")

        await pilot.press("escape")
        await until(pilot, lambda: isinstance(pilot.app.screen, HomeScreen))
        world.site.responds.set()
        await until(pilot, lambda: not jobs_running())  # they have handed over what they got
        await pilot.pause()

        assert isinstance(pilot.app.screen, HomeScreen)
        assert not pilot.app._notifications


# The keys


async def test_the_footer_fits_80_columns_while_an_episode_plays(world):
    async with world.start().run_test(size=NARROW) as pilot:
        await opened(pilot)
        await playing(pilot, world)
        await pilot.press("d")  # the longest word that d can have

        keys = "enter Play / Filter d Subtitles i Info esc Back x Stop a Account ? Keys"
        await until(pilot, lambda: footer(pilot.app) == keys)
        assert pilot.app.screen.query_one(Footer).max_scroll_x == 0  # nothing is beyond the edge

        await pilot.press("slash", "1", "enter")
        keys = "enter Play / Filter esc End filter d Subtitles i Info x Stop a Account ? Keys"
        await until(pilot, lambda: footer(pilot.app) == keys)
        assert pilot.app.screen.query_one(Footer).max_scroll_x == 0


async def test_escape_ends_the_filter_first_and_then_goes_back(world):
    async with world.start().run_test(size=NARROW) as pilot:
        await opened(pilot)
        screen = pilot.app.screen
        await pilot.press("slash", "3", "enter")
        assert rows(pilot.app) == [["3", "Part 3"]]

        await pilot.press("escape")

        assert pilot.app.screen is screen
        assert len(rows(pilot.app)) == 4
        assert on(pilot.app) == 3
        await pilot.press("escape")
        await until(pilot, lambda: isinstance(pilot.app.screen, HomeScreen))


async def test_letters_typed_into_the_filter_are_not_keys(world):
    async with world.start().run_test(size=NARROW) as pilot:
        await opened(pilot)

        await pilot.press("slash", "d", "i", "r", "J")

        assert pilot.app.screen.focused.value == "dirJ"
        assert not pilot.app.screen.has_class("-info")
