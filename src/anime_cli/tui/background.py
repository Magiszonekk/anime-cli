"""Runs work that blocks, like network requests, without freezing the interface.

Textual has thread workers for this, but it waits for them when the program ends. The threads
started here are left behind, so quitting never waits for the network.
"""

import sys
import threading
from collections.abc import Callable, Iterable
from concurrent.futures import thread as pools
from contextlib import suppress
from typing import Any

from textual.app import App
from textual.dom import DOMNode

from anime_cli.history import HistoryError
from anime_cli.mal import MalError
from anime_cli.player import PlayerError
from anime_cli.providers import ProviderError

# Something outside the program went wrong, and the message says what, for the user.
USER_ERRORS = (HistoryError, MalError, PlayerError, ProviderError)


class Job:
    """Work in progress."""

    def __init__(self) -> None:
        self.cancelled = False

    def cancel(self) -> None:
        """Drop the result. The work itself goes on, there is no way to interrupt it."""
        self.cancelled = True


def hand_over(app: App[Any], callback: Callable[..., object], *args: object) -> None:
    """Have the interface call ``callback`` in its own thread. Can be called from any thread.

    It does not wait, unlike call_from_thread(), and once the interface has ended nothing
    happens, silently.
    """
    with suppress(BaseException):  # nothing may be printed by a thread that is left behind
        app.call_later(callback, *args)


def run[T](
    owner: DOMNode,
    work: Callable[[], T],
    done: Callable[[T], None],
    failed: Callable[[Exception], None] | None = None,
) -> Job:
    """Do ``work`` in a thread, then call ``done`` with its result in the interface's thread.

    ``owner`` is who wants the result: a widget, a screen (another one may cover it by then) or
    the app. Start the job in on_mount or later: a result that arrives before its owner is
    mounted is dropped.

    Errors with a message for the user, like MalError and ProviderError, go to ``failed``. Without
    it they are shown as a notification. Any other exception is a bug and ends the program, also
    when nobody waits for the result any more.

    Nothing is called once the job is cancelled or its owner, a widget or a screen, is gone.
    """
    job = Job()
    app = owner.app

    def wanted() -> bool:
        if job.cancelled:
            return False
        if owner is app:
            return True
        # A popped screen and a removed widget stay attached for a moment.
        return owner.is_attached and not owner._pruning and owner.screen in app.screen_stack

    def succeed(result: T) -> None:
        if wanted():
            done(result)

    def fail(error: Exception) -> None:
        if not wanted():
            return
        if failed is None:
            app.notify(str(error), severity="error", markup=False)
        else:
            failed(error)

    def crash(error: BaseException) -> None:
        if isinstance(error, Exception):
            raise error
        raise RuntimeError("Work in the background was interrupted.") from error

    def target() -> None:
        try:
            result = work()
        except USER_ERRORS as error:
            hand_over(app, fail, error)
        except BaseException as error:
            hand_over(app, crash, error)
        else:
            hand_over(app, succeed, result)

    threading.Thread(target=target, name="anime-job", daemon=True).start()
    return job


def leave_behind() -> None:
    """Get ready to end the program while jobs may still be running.

    From then on what daemon threads print, warn or log is dropped, and thread pools that they
    have started do not hold up the end.
    """
    sys.stdout, sys.stderr = _Quiet(sys.stdout), _Quiet(sys.stderr)
    # Python does not wait for daemon threads, but it does wait for the workers of every thread
    # pool, and there is no public way to stop that. This hook runs before the one that waits.
    threading._register_atexit(_forget_daemon_workers)


class _Quiet:
    """A stream that drops what daemon threads write to it."""

    def __init__(self, stream: Any) -> None:
        self._stream = stream

    def write(self, text: str) -> int:
        return len(text) if threading.current_thread().daemon else self._stream.write(text)

    def writelines(self, lines: Iterable[str]) -> None:
        for line in lines:
            self.write(line)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._stream, name)


def _forget_daemon_workers() -> None:
    with suppress(AttributeError), pools._global_shutdown_lock:
        pools._shutdown = True  # no new workers from here on, the next hook says the same
        for worker in list(pools._threads_queues):
            if worker.daemon:  # a pool takes this over from the thread that started it
                del pools._threads_queues[worker]
