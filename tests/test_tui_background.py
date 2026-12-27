"""Work in threads, tried out in a small app of its own."""

import asyncio
import os
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

import pytest
from textual.app import App
from textual.screen import ModalScreen, Screen
from textual.widget import Widget
from textual.widgets._toast import Toast

from anime_cli.history import HistoryError
from anime_cli.mal import LoginRequired, MalError
from anime_cli.player import PlayerError
from anime_cli.providers import NotFound, ProviderError
from anime_cli.tui import background

WAIT = 20.0  # seconds, far more than anything here needs


class Panel(Widget):
    pass


class Home(Screen):
    def compose(self):
        yield Panel()


class Window(ModalScreen):
    def compose(self):
        yield Panel()


class Small(App):
    MODES = {"home": Home}
    DEFAULT_MODE = "home"


class Work:
    """Work that ends when the test says so."""

    def __init__(self, error=None):
        self.error = error
        self.started = threading.Event()
        self.go = threading.Event()
        self.thread = None

    def __call__(self):
        self.thread = threading.current_thread()
        self.started.set()
        assert self.go.wait(WAIT)
        if self.error:
            raise self.error
        return "result"

    def finish(self):
        """Let the work end and wait for its thread, while the interface does nothing.

        Its result is then on the way but not delivered.
        """
        assert self.started.wait(WAIT)
        self.go.set()
        self.thread.join(WAIT)
        assert not self.thread.is_alive(), "the thread waits for the interface"


def raising(error):
    def work():
        raise error

    return work


def explode():
    raise ZeroDivisionError("a bug")


async def delivered(pilot):
    """Let the interface handle what has been handed over."""
    await asyncio.sleep(0)
    await pilot.pause()


async def until(condition):
    deadline = time.monotonic() + WAIT
    while not condition():
        assert time.monotonic() < deadline, "it did not happen"
        await asyncio.sleep(0.005)


@pytest.mark.anyio
async def test_the_result_of_work_in_a_daemon_thread_arrives_in_the_interface_thread():
    seen = []
    work = Work()

    async with Small().run_test() as pilot:
        background.run(pilot.app, work, lambda result: seen.append(threading.current_thread()))
        work.go.set()
        await until(lambda: seen)

    assert seen == [threading.current_thread()]
    assert work.thread is not threading.current_thread()
    assert work.thread.daemon


@pytest.mark.anyio
async def test_every_job_has_its_own_thread():
    works = [Work(), Work(), Work()]
    seen = []

    async with Small().run_test() as pilot:
        for work in works:
            background.run(pilot.app, work, seen.append)
        for work in reversed(works):  # the last one does not wait for the ones before it
            work.finish()
        await until(lambda: len(seen) == 3)

    assert len({work.thread for work in works}) == 3


@pytest.mark.parametrize("owner", ["app", "screen", "widget"])
@pytest.mark.anyio
async def test_the_result_arrives_also_behind_another_screen(owner):
    work = Work()
    seen = []

    async with Small().run_test() as pilot:
        home = pilot.app.screen
        owners = {"app": pilot.app, "screen": home, "widget": home.query_one(Panel)}
        background.run(owners[owner], work, seen.append)
        await pilot.app.push_screen(Window())
        work.finish()
        await delivered(pilot)

    assert seen == ["result"]


@pytest.mark.parametrize("error", [None, MalError("late")])
@pytest.mark.parametrize(
    ("owner", "event"),
    [
        ("widget", "nothing"),
        ("widget", "cancel"),
        ("widget", "remove the widget"),
        ("widget", "close the screen"),
        ("screen", "close the screen"),
        ("app", "cancel"),
    ],
)
@pytest.mark.anyio
async def test_nothing_is_called_once_the_job_is_cancelled_or_its_owner_gone(owner, event, error):
    """Also when that happens after the work is done, before the result was delivered."""
    work = Work(error)
    done, failed = [], []

    async with Small().run_test() as pilot:
        window = Window()
        await pilot.app.push_screen(window)
        await pilot.pause()  # nothing of this is left to do when the result arrives
        panel = window.query_one(Panel)
        owners = {"app": pilot.app, "screen": window, "widget": panel}
        job = background.run(owners[owner], work, done.append, failed.append)

        work.finish()
        await asyncio.sleep(0)  # the result now waits in the interface's queue
        if event == "cancel":
            job.cancel()
        elif event == "remove the widget":
            panel.remove()
        elif event == "close the screen":
            pilot.app.pop_screen()
        await delivered(pilot)

    expected = [error or "result"] if event == "nothing" else []
    assert done + failed == expected


@pytest.mark.anyio
async def test_a_job_that_is_cancelled_early_delivers_nothing():
    work = Work()
    seen = []

    async with Small().run_test() as pilot:
        background.run(pilot.app, work, seen.append).cancel()
        work.finish()
        await delivered(pilot)

    assert seen == []


@pytest.mark.parametrize(
    "error",
    [
        MalError("No MyAnimeList."),
        LoginRequired(),
        ProviderError("No site."),
        NotFound("No title."),
        HistoryError("No history."),
        PlayerError("No player."),
    ],
    ids=lambda error: type(error).__name__,
)
@pytest.mark.anyio
async def test_errors_with_a_message_for_the_user_go_to_failed(error):
    done, failed = [], []

    async with Small().run_test() as pilot:
        background.run(pilot.app, raising(error), done.append, failed.append)
        await until(lambda: failed)

    assert (done, failed) == ([], [error])


@pytest.mark.anyio
async def test_without_failed_the_error_is_shown_as_a_notification():
    async with Small().run_test(notifications=True) as pilot:
        background.run(pilot.app, raising(MalError("MyAnimeList said [no]")), print)
        await until(lambda: pilot.app.screen.query(Toast))
        toast = pilot.app.screen.query_one(Toast)

        assert str(toast.render()) == "MyAnimeList said [no]"
        assert toast.has_class("-error")


@pytest.mark.parametrize("cancelled", [False, True])
@pytest.mark.anyio
async def test_any_other_exception_ends_the_program_with_its_traceback(cancelled):
    """A bug does so even when nobody waits for the result any more."""
    app = Small()
    done, failed = [], []

    with pytest.raises(ZeroDivisionError) as caught:
        async with app.run_test():
            job = background.run(app, explode, done.append, failed.append)
            if cancelled:
                job.cancel()
            await until(lambda: app.return_code == 1)

    assert done + failed == []
    assert "explode" in [frame.name for frame in traceback.extract_tb(caught.value.__traceback__)]


@pytest.mark.anyio
async def test_work_that_is_interrupted_ends_the_program_too():
    app = Small()

    with pytest.raises(RuntimeError) as caught:
        async with app.run_test():
            background.run(app, raising(SystemExit(3)), print)
            await until(lambda: app.return_code == 1)

    assert isinstance(caught.value.__cause__, SystemExit)


@pytest.mark.parametrize(
    "error",
    [None, MalError("late"), ZeroDivisionError("late"), SystemExit("late"), KeyboardInterrupt()],
    ids=lambda error: type(error).__name__,
)
def test_work_that_ends_after_the_interface_does_so_silently(error, capfd, monkeypatch):
    crashed_threads = []
    monkeypatch.setattr(threading, "excepthook", crashed_threads.append)
    work = Work(error)
    seen = []

    class Short(Small):
        def on_mount(self):
            background.run(self, work, seen.append, seen.append)

    async def leave(pilot):
        pilot.app.exit()

    Short().run(headless=True, auto_pilot=leave)  # the event loop is closed afterwards
    work.finish()

    assert seen == crashed_threads == []
    assert capfd.readouterr() == ("", "")


def test_a_hand_over_to_an_interface_that_is_gone_does_nothing():
    class Gone:
        def call_later(self, callback, *args):
            raise RuntimeError("Event loop is closed")

    background.hand_over(Gone(), print, "too late")


PROGRAM = """
import logging, sys, threading, time, warnings
from concurrent.futures import ThreadPoolExecutor

from textual.app import App

from anime_cli.tui import background

case = sys.argv[1]
hanging, ended, talked = threading.Event(), threading.Event(), threading.Event()


def network():
    hanging.set()
    time.sleep(60)


def pool_of_requests():
    with ThreadPoolExecutor(2) as pool:  # Python waits for its workers when it ends
        pool.submit(network).result()


def chatter():
    hanging.set()
    assert ended.wait(30)
    print("noise")
    sys.stderr.writelines(["noise", "noise"])
    warnings.warn("noise")
    logging.getLogger("late").warning("noise")
    broken = threading.Thread(target=lambda: 1 / 0)
    broken.start()
    broken.join()
    talked.set()


class Program(App):
    def on_mount(self):
        work = {"request": network, "pool": pool_of_requests, "noise": chatter}[case]
        background.run(self, work, print)


async def leave(pilot):
    assert hanging.wait(30)
    pilot.app.exit()


if case != "request":  # a single daemon thread needs no help
    background.leave_behind()
Program().run(headless=True, auto_pilot=leave)
ended.set()
if case == "noise":
    assert talked.wait(30)
"""


@pytest.mark.parametrize("case", ["request", "pool", "noise"])
def test_a_program_ends_at_once_and_quietly_while_a_job_is_still_running(case, tmp_path):
    program = tmp_path / "program.py"
    program.write_text(PROGRAM)
    package = str(Path(background.__file__).parents[2])
    path = os.pathsep.join(filter(None, [package, os.environ.get("PYTHONPATH")]))

    result = subprocess.run(
        [sys.executable, str(program), case],
        capture_output=True,
        text=True,
        timeout=45,  # the jobs take 60 seconds, the program must not wait for them
        env={**os.environ, "PYTHONPATH": path, "PYTHONWARNINGS": "default"},
    )

    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
