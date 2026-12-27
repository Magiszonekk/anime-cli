"""The threads that the end of the program does not wait for."""

import subprocess
import sys
from concurrent.futures import CancelledError, wait
from threading import Barrier, Event, Thread

import pytest

from anime_cli import threads
from anime_cli.threads import DaemonPool


def test_results_and_errors_reach_whoever_asks():
    with DaemonPool(2) as pool:
        assert pool.submit(divmod, 7, 2).result(5) == (3, 1)
        with pytest.raises(ZeroDivisionError):
            pool.submit(divmod, 7, 0).result(5)


def test_only_so_many_run_at_once(monkeypatch):
    made = []

    class Counted(Thread):
        def start(self):
            made.append(self)
            super().start()

    monkeypatch.setattr(threads, "Thread", Counted)
    together = Barrier(3, timeout=5)  # breaks if fewer run at once
    gate = Event()

    def work(number):
        together.wait()
        assert gate.wait(5)
        return number

    with DaemonPool(3) as pool:
        futures = [pool.submit(work, number) for number in range(9)]
        assert len(made) == 3 and all(thread.daemon for thread in made)
        gate.set()
        assert [future.result(5) for future in futures] == list(range(9))


def test_work_starts_in_the_order_it_was_submitted():
    gate, started = Event(), []
    with DaemonPool(1) as pool:
        pool.submit(gate.wait, 5)
        futures = [pool.submit(started.append, number) for number in range(20)]
        gate.set()
        for future in futures:
            future.result(5)

    assert started == list(range(20))


def test_leaving_cancels_what_has_not_started_and_waits_for_nothing():
    running, gate, started = Event(), Event(), []

    def hang():
        running.set()
        return gate.wait(5)

    with DaemonPool(1) as pool:
        first = pool.submit(hang)
        second = pool.submit(started.append, 2)
        assert running.wait(5)

    assert second.cancelled()
    assert wait([second], timeout=1).done == {second}
    assert not first.done()
    gate.set()
    assert first.result(5) is True
    with pytest.raises(CancelledError):
        second.result()
    assert started == []


def test_a_pool_can_be_used_again_after_it_ran_dry():
    with DaemonPool(1) as pool:
        for number in range(50):
            assert pool.submit(abs, -number).result(5) == number


def test_the_program_ends_while_work_is_hanging():
    program = """
import threading

from anime_cli.threads import DaemonPool

running = threading.Event()


def hang():
    running.set()
    threading.Event().wait()


with DaemonPool(2) as pool:
    pool.submit(hang)
    assert running.wait(5)
"""

    subprocess.run([sys.executable, "-c", program], check=True, timeout=30)
