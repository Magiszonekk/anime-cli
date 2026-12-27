"""Threads that the end of the program does not wait for."""

from collections import deque
from collections.abc import Callable
from concurrent.futures import Future
from threading import Lock, Thread
from typing import Any, Self


class DaemonPool:
    """What is used here of ``ThreadPoolExecutor``, with daemon threads.

    Python joins the threads of the real one on its way out, also one that is waiting for a
    server that never answers. As there, work starts in the order it was submitted. Leaving the
    ``with`` block cancels what has not started and does not wait for the rest.
    """

    def __init__(self, at_once: int) -> None:
        self._at_once = at_once
        self._threads = 0
        self._waiting: deque[tuple[Future[Any], Callable[..., Any], tuple[Any, ...]]] = deque()
        self._lock = Lock()

    def submit[T](self, work: Callable[..., T], *args: object) -> Future[T]:
        future: Future[T] = Future()
        with self._lock:
            self._waiting.append((future, work, args))
            if self._threads < self._at_once:
                Thread(target=self._serve, daemon=True).start()
                self._threads += 1
        return future

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        with self._lock:
            dropped, self._waiting = self._waiting, deque()
        for future, *_ in dropped:
            future.cancel()
            future.set_running_or_notify_cancel()  # or concurrent.futures.wait() never learns

    def _serve(self) -> None:
        while True:
            with self._lock:
                if not self._waiting:
                    self._threads -= 1
                    return
                future, work, args = self._waiting.popleft()
            if future.set_running_or_notify_cancel():
                try:
                    future.set_result(work(*args))
                except BaseException as error:  # it is for whoever asks for the result
                    future.set_exception(error)
