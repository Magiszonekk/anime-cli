"""Playback and its bar, with a stand-in for mpv.

The Session is the real one, over stand-ins for the history and the tracker, so no database is
shared between threads and the order of saving and sending is still the real thing.
"""

import asyncio
import re
import threading
import time
from dataclasses import replace

import pytest
import test_player
from fakes import FRIEREN, LENGTH, FakePlayer, FakeSite, on_mal
from textual.app import App
from textual.screen import Screen
from textual.widgets import Footer

from anime_cli import player
from anime_cli.history import HistoryError, Progress, is_finished
from anime_cli.mal import MalError
from anime_cli.models import Anime, Audio, Episode, Stream
from anime_cli.player import PlayerError
from anime_cli.providers import ProviderUnavailable
from anime_cli.session import Session
from anime_cli.tui import playback
from anime_cli.tui.playback import Ended, Playback, PlaybackBar, Playing
from anime_cli.tui.settings import Settings

# The server with its videos and the remote control of mpv, for the test with the real one.
needs_mpv, media, server = test_player.needs_mpv, test_player.media, test_player.server
stream, mpv, processes = test_player.stream, test_player.mpv, test_player.processes


class MemoryHistory:
    def __init__(self):
        self.saved = {}

    def record(self, anime, episode, position, duration, audio=Audio.SUB):
        if position >= 30 or (anime.provider_id, episode) in self.saved:
            finished = is_finished(position, duration)
            self.saved[anime.provider_id, episode] = Progress(
                episode, position, duration, finished, time.time()
            )

    def progress(self, anime):
        return {
            number: progress
            for (title, number), progress in list(self.saved.items())
            if title == anime.provider_id
        }


class Tracker:
    def __init__(self):
        self.sending = threading.Event()  # set while send() is waiting
        self.go = threading.Event()  # what it waits for
        self.go.set()

    def status(self, anime):
        return None

    def send(self):
        self.sending.set()
        assert self.go.wait(20)


class Site(FakeSite):
    """Looking for streams can be made to wait, or to fail."""

    def __init__(self):
        super().__init__()
        self.looked_up = []
        self.go = threading.Event()
        self.go.set()
        self.stream_error = None
        self.real_streams = None  # for the tests that run mpv

    def streams(self, anime, episode, audio=Audio.SUB):
        self.looked_up.append(episode.number)
        assert self.go.wait(20)
        if self.stream_error:
            raise self.stream_error
        return self.real_streams or super().streams(anime, episode, audio)


class Backend:
    def __init__(self, site, history, tracker):
        self.site, self.history, self.tracker = site, history, tracker
        self.opened = []
        self.go = threading.Event()
        self.go.set()

    def open(self, anime, audio, max_height=None):
        self.opened.append((anime.title, audio, max_height))
        assert self.go.wait(20)
        return Session(self.site, self.history, self.tracker, anime, audio, max_height)


class Watching(Screen):
    def compose(self):
        yield PlaybackBar()
        yield Footer()


class PlayerApp(App):
    def __init__(self, backend):
        super().__init__()
        self.settings = Settings()
        self.backend = backend
        self.playback = Playback(self, backend, self.settings)
        self.changes = []
        self.ended = []
        self.notified = []

    def get_default_screen(self):
        return Watching()

    def on_mount(self):
        self.playback.changed.subscribe(self, self.changes.append)
        self.playback.ended.subscribe(self, self.ended.append)

    def notify(self, message, **options):
        self.notified.append((message, options))
        super().notify(message, **options)

    def line(self):
        """The bar of the screen on top, as it looks. Empty when it is not there."""
        bar = self.screen.query_one(PlaybackBar)
        return bar.render_line(0).text.strip() if bar.display else ""


@pytest.fixture
def viewer(monkeypatch):
    viewer = FakePlayer()
    viewer.holds = True
    monkeypatch.setattr(player, "play", viewer.play)
    return viewer


@pytest.fixture
def site():
    return Site()


@pytest.fixture
def history():
    return MemoryHistory()


@pytest.fixture
def tracker():
    tracker = Tracker()
    yield tracker
    tracker.go.set()


@pytest.fixture
def backend(site, history, tracker):
    return Backend(site, history, tracker)


@pytest.fixture
def app(backend, viewer):
    app = PlayerApp(backend)
    yield app
    backend.go.set()
    backend.site.go.set()
    app.playback.close()


@pytest.fixture
def session(backend):
    return backend.open(FRIEREN, Audio.SUB)


async def until(condition):
    async with asyncio.timeout(10):
        while not condition():
            await asyncio.sleep(0.01)


def play(app, session, number):
    app.playback.play(session, session.episode(number))


def threads():
    return [thread for thread in threading.enumerate() if thread.name == "playback"]


@pytest.mark.anyio
async def test_plays_an_episode_and_tells_the_screens(app, session, viewer, history):
    async with app.run_test():
        assert app.playback.playing is None
        assert app.line() == ""

        play(app, session, 1)
        assert app.playback.playing == Playing(FRIEREN, Episode(1))
        video = await viewer.video()
        await until(lambda: app.playback.playing.stream is not None)
        assert app.playback.playing.position is None

        video.move(600)
        await until(lambda: app.playback.playing.position == 600)
        assert app.playback.playing.duration == LENGTH
        assert app.ended == []

        video.close()
        await until(lambda: app.ended)

        assert app.playback.playing is None
        assert app.changes[-1] is None
        assert app.ended == [Ended(FRIEREN, Episode(1), history.progress(FRIEREN)[1])]
        assert app.ended[0].progress.position == 600
        assert app.line() == ""


@pytest.mark.anyio
async def test_nothing_ended_when_there_never_was_a_picture(app, session, viewer):
    async with app.run_test() as pilot:
        play(app, session, 1)
        video = await viewer.video()
        video.move(600, picture=False)
        video.close()
        await until(lambda: app.playback.playing is None)
        await pilot.pause()

        assert app.ended == []


@pytest.mark.anyio
async def test_the_position_is_shown_once_there_is_a_picture(app, session, viewer):
    async with app.run_test() as pilot:
        play(app, session, 1)
        video = await viewer.video()
        video.move(600, picture=False)
        video.pause()  # told at once, with whatever is known
        await until(lambda: app.changes and app.changes[-1].paused)
        await pilot.pause()
        assert app.playback.playing.position is None

        video.move(600)
        await until(lambda: app.playback.playing.position == 600)

        video.fail_over()
        await until(lambda: app.playback.playing.position is None)
        video.move(600, picture=False)
        video.pause(False)
        await until(lambda: not app.changes[-1].paused)
        assert app.playback.playing.position is None


@pytest.mark.anyio
async def test_another_episode_opens_after_the_position_of_the_first_is_saved(
    app, session, viewer, history, monkeypatch
):
    saved_when_opened = []
    hold = viewer._hold

    def watched(video, stop):
        saved_when_opened.append(sorted(number for _, number in history.saved))
        return hold(video, stop)

    monkeypatch.setattr(viewer, "_hold", watched)
    async with app.run_test():
        play(app, session, 1)
        first = await viewer.video()
        first.move(600)

        play(app, session, 2)
        assert app.playback.playing == Playing(FRIEREN, Episode(2))
        await viewer.video()

        assert first.stopped
        assert viewer.most_open == 1
        assert saved_when_opened == [[], [1]]
        await until(lambda: app.ended)
        assert app.ended[0].episode == Episode(1)
        assert app.playback.playing.episode == Episode(2)


@pytest.mark.anyio
async def test_only_the_last_of_several_requests_counts(app, session, site, viewer):
    async with app.run_test():
        site.go.clear()
        for number in (1, 2, 2.5, 3):
            play(app, session, number)
        assert app.playback.playing.episode == Episode(3)
        await until(lambda: len(site.looked_up) == 4)
        site.go.set()
        video = await viewer.video()
        await until(lambda: len(threads()) == 1)

        assert video.title == "Frieren, episode 3"
        assert viewer.titles == ["Frieren, episode 3"]


@pytest.mark.anyio
async def test_the_episode_that_is_playing_or_opening_is_not_restarted(app, session, site, viewer):
    async with app.run_test():
        site.go.clear()
        play(app, session, 1)
        play(app, session, 1)
        site.go.set()
        video = await viewer.video()
        video.move(600)
        await until(lambda: app.playback.playing.position == 600)

        play(app, session, 1)

        assert app.playback.playing.position == 600
        assert site.looked_up == [1]
        assert not video.stopped


@pytest.mark.anyio
async def test_an_episode_asked_for_again_resumes_where_the_closing_player_left_it(
    app, session, viewer
):
    async with app.run_test():
        play(app, session, 1)
        (await viewer.video()).move(600)

        app.playback.stop()
        play(app, session, 1)  # the first player has not saved yet
        await viewer.video()

        assert viewer.starts == [0, 600]
        assert viewer.most_open == 1


@pytest.mark.anyio
@pytest.mark.parametrize("ask", ["play", "play_next"])
async def test_an_episode_that_has_just_closed_can_be_asked_for_before_the_screens_know(
    ask, app, session, viewer
):
    async with app.run_test():
        play(app, session, 1)
        video = await viewer.video()
        video.move(600)
        video.close()
        for thread in threads():
            thread.join(10)  # on purpose in the interface's thread, so that it cannot hear of it

        if ask == "play":
            play(app, session, 1)
        else:
            app.playback.play_next(FRIEREN, Audio.SUB)

        assert (await viewer.video()).title == "Frieren, episode 1"
        await until(lambda: app.ended)
        assert app.playback.playing is not None


@pytest.mark.anyio
async def test_the_same_episode_in_the_other_audio_replaces_it(app, backend, session, viewer):
    async with app.run_test():
        play(app, session, 1)
        first = await viewer.video()

        play(app, backend.open(FRIEREN, Audio.DUB), 1)
        await viewer.video()

        assert first.stopped
        assert "/dub/" in viewer.urls[1][0]


@pytest.mark.anyio
async def test_stop_closes_the_player(app, session, viewer, history):
    async with app.run_test():
        play(app, session, 1)
        video = await viewer.video()
        video.move(600)

        app.playback.stop()

        assert app.playback.playing is None
        await until(lambda: app.ended)
        assert video.stopped
        assert history.progress(FRIEREN)[1].position == 600


@pytest.mark.anyio
@pytest.mark.parametrize("error", [None, ProviderUnavailable("The site does not respond.")])
async def test_stop_does_not_wait_for_the_streams_and_drops_them(error, app, session, site, viewer):
    async with app.run_test() as pilot:
        site.go.clear()
        site.stream_error = error
        play(app, session, 1)
        await until(lambda: site.looked_up)

        app.playback.stop()
        assert app.playback.playing is None

        site.go.set()
        await until(lambda: not threads())
        await pilot.pause()
        assert viewer.titles == []
        assert app.notified == []


@pytest.mark.anyio
async def test_play_next_plays_what_continue_would(app, backend, viewer, history):
    history.record(FRIEREN, 2, 600, LENGTH)
    app.settings.max_height = 720
    async with app.run_test():
        app.playback.play_next(on_mal(FRIEREN).anime, Audio.SUB)
        assert app.playback.playing.episode is None
        video = await viewer.video()
        await until(lambda: app.playback.playing.stream is not None)

        assert backend.opened == [("Frieren", Audio.SUB, 720)]
        assert video.title == "Frieren, episode 2"
        assert viewer.starts == [600]
        assert app.playback.playing.anime == FRIEREN  # as the video site knows it


@pytest.mark.anyio
async def test_play_next_says_when_there_is_nothing_left(app, viewer, history):
    history.record(FRIEREN, 3, LENGTH, LENGTH)
    async with app.run_test():
        app.playback.play_next(FRIEREN, Audio.SUB)
        await until(lambda: app.notified)

        assert app.playback.playing is None
        assert app.notified == [("Frieren: nothing left to watch for now.", {"markup": False})]
        assert viewer.titles == []


@pytest.mark.anyio
async def test_play_next_leaves_the_title_that_is_playing_alone(app, backend, session, viewer):
    async with app.run_test():
        play(app, session, 1)
        video = await viewer.video()
        app.playback.play_next(FRIEREN, Audio.SUB)  # still opening
        video.move(600)
        await until(lambda: app.playback.playing.position == 600)

        app.playback.play_next(on_mal(FRIEREN).anime, Audio.SUB)

        assert app.playback.playing.position == 600
        assert len(backend.opened) == 1  # the one for the session
        assert not video.stopped


@pytest.mark.anyio
async def test_play_next_keeps_the_audio_of_what_is_playing(app, backend, viewer):
    """The list may still say subtitles about a title that now plays dubbed."""
    dub = backend.open(FRIEREN, Audio.DUB)
    async with app.run_test():
        play(app, dub, 1)
        first = await viewer.video()
        first.move(600)
        await until(lambda: app.playback.playing.position == 600)

        app.playback.play_next(FRIEREN, Audio.SUB)

        assert app.playback.playing.position == 600  # nothing else has been asked for

        first.move(LENGTH - 60)
        await until(lambda: app.playback.playing.position == LENGTH - 60)
        app.playback.play_next(FRIEREN, Audio.SUB)
        second = await viewer.video()

        assert second.title == "Frieren, episode 2"
        assert app.playback.playing.audio is Audio.DUB
        assert "/dub/" in viewer.urls[-1][0]


@pytest.mark.parametrize(
    ("numbers", "last"), [([1], 1), ([1, 2, 3], 3)], ids=["a film", "the newest episode"]
)
@pytest.mark.anyio
async def test_play_next_leaves_the_end_on_when_nothing_comes_next(
    numbers, last, app, backend, site, viewer
):
    site.numbers = numbers
    async with app.run_test():
        play(app, backend.open(FRIEREN, Audio.SUB), last)
        video = await viewer.video()
        video.move(LENGTH - 60)  # counts as watched, but there is still something to see
        await until(lambda: app.playback.playing.position == LENGTH - 60)

        app.playback.play_next(FRIEREN, Audio.SUB)

        assert app.playback.playing.position == LENGTH - 60
        assert app.notified == [("Frieren: nothing left to watch for now.", {"markup": False})]
        assert len(backend.opened) == 1


@pytest.mark.anyio
async def test_play_next_moves_on_from_an_episode_that_is_as_good_as_over(
    app, session, viewer, history
):
    async with app.run_test():
        play(app, session, 1)
        first = await viewer.video()
        first.move(LENGTH - 60)
        await until(lambda: app.playback.playing.position is not None)

        app.playback.play_next(FRIEREN, Audio.SUB)
        second = await viewer.video()

        assert first.stopped
        assert second.title == "Frieren, episode 2"


@pytest.mark.anyio
async def test_play_next_replaces_another_title(app, session, viewer, site):
    other = replace(FRIEREN, provider_id="other", title="Other", mal_id=1)
    site.titles = [FRIEREN, other]
    async with app.run_test():
        play(app, session, 1)
        first = await viewer.video()

        app.playback.play_next(other, Audio.SUB)
        second = await viewer.video()

        assert first.stopped
        assert second.title == "Other, episode 1"


@pytest.mark.anyio
@pytest.mark.parametrize(
    "error",
    [
        PlayerError("Nothing [works]."),
        ProviderUnavailable("Nothing [works]."),
        MalError("Nothing [works]."),
        HistoryError("Nothing [works]."),
    ],
)
async def test_errors_for_the_user_become_notifications(error, app, session, site, viewer):
    site.stream_error = error
    async with app.run_test():
        play(app, session, 1)
        await until(lambda: app.notified)

        assert app.notified == [("Nothing [works].", {"severity": "error", "markup": False})]
        assert app.playback.playing is None
        assert app.return_code is None


@pytest.mark.anyio
async def test_errors_cannot_drive_the_terminal(app, session, viewer):
    async with app.run_test():
        play(app, session, 1)
        (await viewer.video()).fail(PlayerError("mpv stopped.\n\x1b]52;c;eA==\x07bad"))
        await until(lambda: app.notified)

        assert app.notified[0][0] == "mpv stopped.\n]52;c;eA==bad"


@pytest.mark.anyio
async def test_ended_comes_also_when_the_stream_failed_afterwards(app, session, viewer):
    async with app.run_test():
        play(app, session, 1)
        video = await viewer.video()
        video.move(600)
        video.fail(PlayerError("None of the streams could be played."))
        await until(lambda: app.ended and app.notified)

        assert app.ended[0].progress.position == 600
        assert app.playback.playing is None


@pytest.mark.anyio
@pytest.mark.parametrize("where", ["player", "lookup"])
async def test_a_bug_ends_the_program(where, app, session, site, viewer):
    with pytest.raises(ZeroDivisionError):
        async with app.run_test():
            if where == "lookup":
                site.stream_error = ZeroDivisionError()
            play(app, session, 1)
            if where == "player":
                (await viewer.video()).fail(ZeroDivisionError())
            await until(lambda: app.return_code is not None)


@pytest.mark.anyio
async def test_ended_does_not_wait_for_mal(app, session, viewer, tracker):
    tracker.go.clear()
    async with app.run_test():
        play(app, session, 1)
        (await viewer.video()).finish()

        await until(lambda: app.ended)

        assert app.ended[0].progress.finished
        assert tracker.sending.wait(10)
        play(app, session, 2)  # and the next one does not wait either
        await viewer.video()


@pytest.mark.anyio
async def test_new_streams_pauses_and_the_end_are_told_at_once(app, session, viewer, monkeypatch):
    monkeypatch.setattr(playback, "CHANGE_INTERVAL", 600)  # the timer never fires here
    async with app.run_test():
        play(app, session, 1)
        video = await viewer.video()
        await until(lambda: app.changes and app.changes[-1].stream is not None)

        video.move(600)
        video.pause()
        await until(lambda: app.changes[-1].paused)
        assert app.changes[-1].position == 600

        video.pause(False)
        await until(lambda: not app.changes[-1].paused)

        video.fail_over()
        await until(lambda: app.changes[-1].stream.height == 720)
        assert app.changes[-1].position is None

        video.close()
        await until(lambda: app.changes[-1] is None)


@pytest.mark.anyio
async def test_the_position_is_told_at_most_four_times_a_second(app, session, viewer):
    async with app.run_test() as pilot:
        play(app, session, 1)
        video = await viewer.video()
        video.move(1)
        await until(lambda: app.playback.playing.position == 1)
        await pilot.pause()

        told = len(app.changes)
        began = time.monotonic()
        position = 1
        while time.monotonic() - began < 1.1:
            position += 1
            video.move(position)
            await asyncio.sleep(0.005)
        elapsed = time.monotonic() - began

        assert position > 10
        assert 1 <= len(app.changes) - told <= elapsed * 4 + 1


@pytest.mark.anyio
async def test_quality_is_the_one_set_when_the_episode_starts(app, session, viewer):
    async with app.run_test():
        app.settings.max_height = 480
        play(app, session, 1)
        await viewer.video()

        assert [url.rsplit("/", 1)[1] for url in viewer.urls[0]] == ["480", "720", "1080"]


@pytest.mark.anyio
async def test_close_saves_the_position_and_leaves_no_player(app, session, viewer, history):
    async with app.run_test():
        play(app, session, 1)
        video = await viewer.video()
        video.move(600)
        assert all(thread.daemon for thread in threads())

    began = time.monotonic()
    app.playback.close()

    assert time.monotonic() - began < 2.5
    assert video.closed.is_set() and video.stopped
    assert history.progress(FRIEREN)[1].position == 600


@pytest.mark.anyio
async def test_close_does_not_wait_for_the_interface(app, session, viewer, history):
    async with app.run_test():
        play(app, session, 1)
        video = await viewer.video()
        video.move(600)
        video.pause()

        began = time.monotonic()
        app.playback.close()  # its own thread is busy in here

        assert time.monotonic() - began < 2.5
        assert history.progress(FRIEREN)[1].position == 600


@pytest.mark.anyio
async def test_close_does_not_wait_for_the_network(app, session, site, viewer, tracker):
    async with app.run_test():
        tracker.go.clear()
        play(app, session, 1)
        (await viewer.video()).finish()
        assert await asyncio.to_thread(tracker.sending.wait, 10)
        site.go.clear()
        play(app, session, 2)
        await until(lambda: 2 in site.looked_up)

    began = time.monotonic()
    app.playback.close()

    assert time.monotonic() - began < 2  # it did not run into its own time limit


def test_close_returns_at_once_when_nothing_is_playing(app):
    began = time.monotonic()
    app.playback.close()

    assert time.monotonic() - began < 1


@pytest.mark.anyio
async def test_close_gives_up_on_a_player_that_does_not_end(app, session, monkeypatch):
    opened, release = threading.Event(), threading.Event()

    def stuck(*args, **kwargs):
        opened.set()
        release.wait(20)
        return player.Ending.STOPPED

    monkeypatch.setattr(player, "play", stuck)
    monkeypatch.setattr(playback, "CLOSE_TIMEOUT", 0.3)
    async with app.run_test():
        play(app, session, 1)
        assert await asyncio.to_thread(opened.wait, 10)

        began = time.monotonic()
        app.playback.close()

        assert 0.3 <= time.monotonic() - began < 5
        release.set()


@pytest.mark.parametrize("still_listening", [False, True])
def test_nothing_is_printed_once_the_interface_has_ended(
    still_listening, app, session, viewer, history, capfd
):
    async def watch():
        async with app.run_test():
            play(app, session, 1)
            video = await viewer.video()
            video.move(600)
            return video

    video = asyncio.run(watch())  # its event loop is closed now
    capfd.readouterr()
    if still_listening:  # as if the app had not marked itself closed, so the loop is tried
        app._closing = app._closed = False

    app.playback.close()
    for thread in threads():
        thread.join(10)

    assert video.stopped
    assert history.progress(FRIEREN)[1].position == 600
    assert capfd.readouterr() == ("", "")


@pytest.mark.anyio
async def test_the_bar_sits_above_the_footer(app, session, viewer):
    async with app.run_test(size=(80, 24)) as pilot:
        play(app, session, 1)
        await pilot.pause()
        bar = app.screen.query_one(PlaybackBar)

        assert bar.region.y == app.screen.query_one(Footer).region.y - 1
        assert (bar.region.width, bar.region.height) == (80, 1)


@pytest.mark.anyio
async def test_notifications_do_not_cover_the_bar(app, session, viewer):
    async with app.run_test(size=(80, 24), notifications=True) as pilot:

        def bottom_of_toast():
            return app.screen.query_one("Toast").region.bottom

        play(app, session, 1)
        await viewer.video()
        app.notify("Hello")
        await pilot.pause()
        assert bottom_of_toast() <= app.screen.query_one(PlaybackBar).region.y

        app.playback.stop()
        await pilot.pause()
        assert bottom_of_toast() == app.screen.query_one(Footer).region.y


@pytest.mark.anyio
async def test_the_bar_says_what_is_going_on(app, backend, site, viewer):
    async with app.run_test(size=(80, 24)) as pilot:

        async def shows(start, *parts):
            await until(lambda: app.line().startswith(start))
            assert all(part in app.line() for part in parts), app.line()

        backend.go.clear()
        site.go.clear()
        app.playback.play_next(FRIEREN, Audio.SUB)
        await shows("▷ Frieren", "looking up…")
        backend.go.set()
        await shows("▷ Frieren, episode 1 ", "looking for streams…")
        site.go.set()
        video = await viewer.video()
        await shows("▷ Frieren, episode 1 ", "opening A, 1080p…")
        video.move(754)
        await shows("▶ Frieren, episode 1 ", "12:34 / 24:00", "━", "─")
        video.pause()
        await shows("‖ Frieren, episode 1 ", "paused 12:34 / 24:00", "━")
        video.close()
        await until(lambda: not app.line())
        await pilot.pause()
        assert app.screen.query_one(PlaybackBar).region.height == 0


@pytest.mark.anyio
async def test_a_screen_opened_during_playback_shows_it_at_once(app, session, viewer):
    async with app.run_test(size=(80, 24)) as pilot:
        play(app, session, 1)
        video = await viewer.video()
        video.move(754)
        await until(lambda: app.playback.playing.position == 754)

        await app.push_screen(Watching())
        await pilot.pause()
        assert app.line().startswith("▶ Frieren, episode 1   12:34 / 24:00")

        video.move(800)
        await until(lambda: "13:20" in app.line())
        app.pop_screen()
        await pilot.pause()
        assert "13:20" in app.line()


@pytest.mark.anyio
async def test_goes_on_after_the_screen_that_started_it_is_closed(app, session, viewer):
    class Starting(Watching):
        BINDINGS = [("enter", "start", "Play")]

        def action_start(self):
            play(app, session, 1)

    async with app.run_test(size=(80, 24)) as pilot:
        await app.push_screen(Starting())
        await pilot.press("enter")
        video = await viewer.video()
        app.pop_screen()
        await pilot.pause()

        video.move(754)

        await until(lambda: "12:34" in app.line())


@pytest.mark.anyio
async def test_the_bar_follows_the_width_of_the_terminal(app, session, viewer):
    async with app.run_test(size=(140, 40)) as pilot:
        play(app, session, 1)
        (await viewer.video()).move(754)
        await until(lambda: "━" in app.line())

        await pilot.resize_terminal(40, 24)
        await pilot.pause()

        assert app.line() == "▶ Frieren, episode 1   12:34 / 24:00"


@pytest.mark.anyio
@pytest.mark.parametrize("theme", ["nord", "textual-light", "ansi-dark"])
async def test_the_bar_takes_its_colours_from_the_theme(theme, app, session, viewer):
    async with app.run_test(size=(80, 24)) as pilot:
        app.theme = theme
        play(app, session, 1)
        (await viewer.video()).move(754)
        await until(lambda: "━" in app.line())
        await pilot.pause()

        strip = app.screen.query_one(PlaybackBar).render_line(0)
        styles = {segment.text[0]: segment.style for segment in strip}
        done, rest, plain = styles["━"], styles["─"], styles["F"]
        assert done.color != plain.color
        assert (rest.color, rest.dim) != (plain.color, plain.dim)
        if theme == "ansi-dark":  # only colours that the terminal knows by name
            for style in styles.values():
                assert style.color.is_default or style.color.number < 16
                assert style.bgcolor.is_default


TWELVE = Episode(12)


def line(width, anime=FRIEREN, episode=TWELVE, **state):
    return playback._line(Playing(anime, episode, **state), width - 2).plain


def long_title(**changes):
    return replace(FRIEREN, title="Frieren: Beyond Journey's End", episode_count=28, **changes)


STREAM = Stream("https://example.com/a", "vault-7-direct-2 (hardsub)", 1080)
STATES = {
    "title": {"episode": None},
    "streams": {},
    "opening": {"stream": STREAM},
    "opening-paused": {"stream": STREAM, "paused": True},
    "playing": {"stream": STREAM, "position": 754, "duration": 1440},
    "paused": {"stream": STREAM, "position": 754, "duration": 1440, "paused": True},
    "long": {"stream": STREAM, "position": 3723, "duration": 7200, "paused": True},
}


@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize(
    ("anime", "number"),
    [
        (FRIEREN, 12),
        (long_title(), 12),
        (replace(FRIEREN, title="葬送のフリーレン 黄金郷のマハト編 とても長い題名"), 12),
        (replace(FRIEREN, title="One Piece", episode_count=None), 1178),
    ],
)
def test_the_bar_fits_any_width_and_keeps_what_matters(anime, number, state):
    for width in range(40, 201):
        shown = line(width, anime, **{"episode": Episode(number)} | STATES[state])
        assert playback._cells(shown) <= width - 2, (width, shown)
        if state != "title":
            assert f", episode {number} " in shown, (width, shown)
        if "position" in STATES[state]:
            assert ("1:02:03" if state == "long" else "12:34") in shown, (width, shown)
        if "paused" in STATES[state]:
            assert "paused" in shown
        if state.startswith("opening"):
            assert ", 1080p" in shown and re.search(" v[a…]", shown), (width, shown)
        if state in ("streams", "title"):
            assert "looking" in shown


@pytest.mark.parametrize("state", STATES)
def test_the_bar_survives_a_terminal_that_is_too_narrow(state):
    for width in range(2, 40):
        line(width, long_title(), **STATES[state])


def test_the_progress_bar_goes_before_the_title_is_cut():
    anime = long_title()
    state = {"position": 754, "duration": 1440}
    widths = {width: line(width, anime, **state) for width in range(40, 201)}

    assert all("…" not in shown for shown in widths.values() if "━" in shown)
    assert "━" in widths[80] and "━" not in widths[60]
    assert widths[60] == "▶ Frieren: Beyond Journey's E…, episode 12   12:34 / 24:00"
    assert widths[40] == "▶ Frieren…, episode 12   12:34 / 24:00"
    assert playback._cells(widths[200]) == 198


def test_japanese_characters_take_two_columns():
    anime = replace(FRIEREN, title="葬送のフリーレン")

    shown = line(40, anime, position=754, duration=1440)

    assert shown == "▶ 葬送の…, episode 12   12:34 / 24:00"
    assert playback._cells(shown) == 37


def test_a_pause_while_a_stream_opens_reads_well():
    shown = line(100, stream=STREAM, paused=True)

    assert shown.startswith("‖ Frieren, episode 12   paused, opening vault-7-direct-2")


def test_a_film_has_no_episode_number():
    film = replace(FRIEREN, title="Kimi no Na wa.", episode_count=1)

    assert line(80, film, Episode(1)).startswith("▷ Kimi no Na wa.   looking for streams…")


@pytest.mark.anyio
async def test_titles_and_servers_are_shown_literally(app, backend, site, viewer):
    title = "[Oshi no Ko] [red]x[/] \x1b[31m\nNext"
    anime = Anime("fake", "oshi", title, episode_count=11)
    site.titles = [anime]
    async with app.run_test(size=(100, 24)):
        play(app, backend.open(anime, Audio.SUB), 1)
        await viewer.video()
        await until(lambda: "opening" in app.line())

        assert app.line().startswith("▷ [Oshi no Ko] [red]x[/] [31m Next, episode 1 ")


@needs_mpv
@pytest.mark.anyio
async def test_works_with_the_real_mpv(backend, site, history, stream, mpv, processes):
    site.real_streams = [stream()]
    session = backend.open(FRIEREN, Audio.SUB)
    app = PlayerApp(backend)
    async with app.run_test(size=(80, 24)):
        history.record(FRIEREN, 1, 60, 120)
        play(app, session, 1)
        await until(lambda: (app.playback.playing.position or 0) > 60)
        assert app.playback.playing.duration == pytest.approx(120, abs=0.5)

        mpv("set_property", "pause", True)
        await until(lambda: app.changes[-1].paused)
        await until(lambda: "paused 1:0" in app.line())

        play(app, session, 2)
        await until(lambda: app.ended)
        assert processes[0].poll() is not None  # before the second one is there
        assert app.ended[0].progress.position == pytest.approx(60, abs=10)
        await until(lambda: (app.playback.playing.position or 0) > 1)
        assert len(processes) == 2

        mpv("quit")  # as the viewer would
        await until(lambda: app.playback.playing is None)
        play(app, session, 3)
        await until(lambda: len(processes) == 3)

    began = time.monotonic()
    app.playback.close()

    assert time.monotonic() - began < 2.5
    assert all(process.poll() is not None for process in processes)
