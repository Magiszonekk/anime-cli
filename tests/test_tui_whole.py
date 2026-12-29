"""The app, the backend, the playback and the history working together."""

import fcntl
import os
import pty
import select
import signal
import struct
import subprocess
import sys
import termios
import threading
import time
from pathlib import Path

import pytest
from fakes import FRIEREN, FRIEREN_2, LENGTH, on_mal, watched
from tui_fakes import screen_text, until, wait_for

from anime_cli import cli, providers
from anime_cli.history import History
from anime_cli.mal import LoginRequired, MalError
from anime_cli.models import Audio
from anime_cli.tui import app as tui
from anime_cli.tui import background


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
        # The list is loaded again by itself, so the screens know the new count as well.
        await until(pilot, lambda: app.backend.titles()[0].status is not None)
        assert app.backend.titles()[0].status.watched == 1


@pytest.mark.anyio
async def test_the_count_is_right_after_an_episode_that_ends_while_the_list_is_loading(world):
    """What that load brings was asked for before the episode went on the list."""
    world.mal.logged_in = True
    world.mal.listed = {FRIEREN.mal_id: on_mal(FRIEREN, listed=watched("watching", 0, 5.0))}
    fetched, answer = threading.Event(), threading.Event()
    answer.set()
    my_list = world.mal.my_list

    def slow_list():
        rows = my_list()  # what MyAnimeList has when it is asked
        fetched.set()
        assert answer.wait(20)
        return rows

    world.mal.my_list = slow_list
    app = world.start()
    async with app.run_test(size=(100, 24)) as pilot:
        await until(pilot, lambda: app.backend.user_name == "tester" and not app.list_loading)
        app.playback.play_next(FRIEREN, Audio.SUB)
        video = await world.viewer.video()
        fetched.clear()
        answer.clear()
        app.load_list()  # r, or a slow load since the start
        await until(pilot, fetched.is_set)

        video.finish()
        await until(pilot, lambda: world.mal.listed[FRIEREN.mal_id].listed.watched == 1)
        answer.set()

        await until(pilot, lambda: not app.list_loading)
        assert app.backend.titles()[0].status.watched == 1


@pytest.mark.anyio
@pytest.mark.parametrize(("width", "name"), [(80, "-narrow"), (109, "-narrow"), (110, "-wide")])
async def test_screens_know_whether_there_is_room_for_a_description(world, width, name):
    app = world.start()
    async with app.run_test(size=(width, 24)) as pilot:
        await pilot.pause()
        assert [each for each in ("-narrow", "-wide") if app.screen.has_class(each)] == [name]


@pytest.mark.anyio
async def test_an_episode_finished_without_a_connection_is_reported_once(world):
    """Sending it fails, and so does loading the list again after it."""
    world.mal.logged_in = True
    app = world.start()
    async with app.run_test(size=(100, 24)) as pilot:
        await until(pilot, lambda: app.backend.user_name == "tester" and app._list_job is None)
        changes = []
        app.titles_changed.subscribe(app.screen, changes.append)
        app.playback.play_next(FRIEREN, Audio.SUB)
        video = await world.viewer.video()
        world.mal.error = MalError("Could not reach MyAnimeList.")

        video.finish()

        await until(pilot, lambda: len(changes) == 2)  # the episode has ended, the list has failed
        await pilot.pause()
        assert [news.message for news in app._notifications] == [
            "Could not reach MyAnimeList. Your progress is saved and will be sent later."
        ]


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


def test_without_a_video_source_all_the_rest_works(world, monkeypatch):
    """Started like the command does it. Whatever needs a video says what is missing."""
    address = "https://github.com/Magiszonekk/anime-cli#video-sources"  # found only in one piece
    world.mal.logged_in = True
    world.mal.titles = [on_mal(FRIEREN), on_mal(FRIEREN_2, score=9.1)]
    planned = watched("plan_to_watch", 0)
    world.mal.listed = {FRIEREN_2.mal_id: on_mal(FRIEREN_2, listed=planned)}
    world.history.record(FRIEREN, 1, 754, LENGTH)
    screens = []

    async def go_through(pilot):
        async def look(*keys, wanted):
            await pilot.press(*keys)
            for text in wanted:
                await wait_for(pilot, text)
            screens.append(screen_text(pilot.app))

        await look(wanted=["tester", "12:34"])
        await look("p", wanted=[address])
        pilot.app.clear_notifications()
        await until(pilot, lambda: address not in screen_text(pilot.app))
        await look("2", wanted=[address])
        await look("3", wanted=["9.10"])
        await look("enter", wanted=[address, world.mal.synopsis])
        await look("escape", "4", wanted=["[ Planned ]", "Frieren Season 2"])
        await look("5", *"frieren", "enter", wanted=[address])
        await pilot.press("escape", "q")

    run = tui.AnimeApp.run
    monkeypatch.setattr(
        tui.AnimeApp,
        "run",
        lambda app: run(app, headless=True, size=(80, 24), auto_pilot=go_through),
    )
    monkeypatch.setattr(providers, "entry_points", lambda group: [])
    monkeypatch.setattr(background, "leave_behind", lambda: None)  # it replaces sys.stdout
    monkeypatch.setattr(cli, "_is_terminal", lambda stream: True)

    assert cli.main([]) == 0
    assert [screen.count(address) for screen in screens] == [0, 1, 1, 0, 1, 0, 1]
    assert not any("again" in screen for screen in screens)  # nor to look again


# The whole program in a terminal of its own, over stand-ins for the site and mpv.
SIGNALLED = """
import fcntl, sys, termios
from pathlib import Path

sys.path.insert(0, sys.argv[1])
from fakes import FRIEREN, FakeSite

from anime_cli import player
from anime_cli.history import History
from anime_cli.tui import app


def play(streams, title, start, on_progress, on_stream, on_pause, on_picture, stop=None):
    on_stream(streams[0])
    on_progress(start + 1, 1440.0)
    on_progress(start + 300, 1440.0)  # the viewer jumps and pauses, nothing more is reported
    on_picture()
    on_pause(True)
    stop.wait()
    Path(sys.argv[2]).touch()  # the player is closed
    return player.Ending.STOPPED


if "stalling" in sys.argv:  # much output, and less patience than usual
    ready = app.AnimeApp.on_ready

    def chatter(self):
        ready(self)
        self.set_interval(0.01, self.screen.refresh)

    app.AnimeApp.on_ready = chatter
    app.SIGNAL_TIMEOUT = 1
fcntl.ioctl(0, termios.TIOCSCTTY, 0)  # so that the program feels when the terminal is closed
player.play = play
app.default_provider = FakeSite
with History() as history:
    history.record(FRIEREN, 1, 100.0, 1440.0)
    sys.exit(app.run(history))
"""


class Terminal:
    """The program above in a terminal of 80x24. ``output`` is what it has written so far."""

    def __init__(self, tmp_path, *options):
        self.player_closed = tmp_path / "player closed"
        self.output = b""
        self.main, second = pty.openpty()
        fcntl.ioctl(second, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 80, 0, 0))
        package = str(Path(tui.__file__).parents[2])
        path = os.pathsep.join(filter(None, [package, os.environ.get("PYTHONPATH")]))
        here = str(Path(__file__).parent)
        self.process = subprocess.Popen(
            [sys.executable, "-c", SIGNALLED, here, str(self.player_closed), *options],
            stdin=second,
            stdout=second,
            stderr=second,
            env={**os.environ, "PYTHONPATH": path, "TERM": "xterm-256color"},
            start_new_session=True,
        )
        os.close(second)

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        self.process.kill()
        self.process.wait()
        self.close()

    def close(self):
        """Like closing the window of the terminal."""
        if self.main is not None:
            os.close(self.main)
            self.main = None

    def _read(self):
        if self.main is not None and select.select([self.main], [], [], 0.02)[0]:
            try:
                self.output += os.read(self.main, 65536)
            except OSError:  # the program has let go of it
                time.sleep(0.02)

    def read_until(self, text):
        deadline = time.monotonic() + 20
        while text not in self.output:
            assert time.monotonic() < deadline, self.output[-600:]
            self._read()

    def play(self):
        """Play the next episode and wait until it is paused."""
        self.read_until(b"Frieren")
        os.write(self.main, b"p")
        self.read_until(b"paused")

    def wait(self):
        """Wait for the program to end, while reading what it writes."""
        deadline = time.monotonic() + 20
        while self.process.poll() is None:
            assert time.monotonic() < deadline, "the program did not end"
            self._read() if self.main is not None else time.sleep(0.02)
        for _ in range(5):
            self._read()
        return self.process.returncode

    def is_restored(self):
        """Whether the terminal is as it was before the program started."""
        modes = [(b"\x1b[?1049", b"l"), (b"\x1b[?25", b"h"), (b"\x1b[?1003", b"l")]
        lines = termios.tcgetattr(self.main)[3]
        return bool(lines & termios.ECHO and lines & termios.ICANON) and all(
            self.output.rfind(mode + off)
            > self.output.rfind(mode + (b"h" if off == b"l" else b"l"))
            for mode, off in modes
        )


def saved_position():
    with History() as history:
        return history.progress(FRIEREN)[1].position


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGHUP], ids=["SIGTERM", "SIGHUP"])
def test_a_signal_saves_the_position_closes_the_player_and_restores_the_terminal(signum, tmp_path):
    with Terminal(tmp_path) as terminal:
        terminal.play()

        terminal.process.send_signal(signum)

        assert terminal.wait() == 0
        assert terminal.is_restored()
    assert terminal.player_closed.exists()
    assert saved_position() == 400


def test_closing_the_terminal_window_saves_the_position_and_closes_the_player(tmp_path):
    with Terminal(tmp_path) as terminal:
        terminal.play()

        terminal.close()

        terminal.wait()  # the status says nothing, nobody can read what Python has left to write
    assert terminal.player_closed.exists()
    assert saved_position() == 400


@pytest.mark.parametrize(
    "shown", [b"\x1b[?1049h", b"Frieren"], ids=["while it starts", "while nothing happens"]
)
def test_a_signal_ends_the_program_also_when_nothing_plays(shown, tmp_path):
    with Terminal(tmp_path) as terminal:
        terminal.read_until(shown)
        if shown == b"Frieren":
            for _ in range(50):  # until the interface has nothing left to do
                terminal._read()

        terminal.process.send_signal(signal.SIGTERM)

        assert terminal.wait() == 0
        assert terminal.is_restored()


def test_a_signal_ends_the_program_and_its_player_when_the_terminal_takes_no_output(tmp_path):
    with Terminal(tmp_path, "stalling") as terminal:
        terminal.play()
        time.sleep(2)  # nothing is read any more, so the interface gets stuck writing

        terminal.process.send_signal(signal.SIGTERM)

        assert terminal.process.wait(timeout=10) == -signal.SIGALRM
    assert terminal.player_closed.exists()
    assert saved_position() == 400
