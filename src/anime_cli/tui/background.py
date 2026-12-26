"""Runs work that blocks, like network requests, without freezing the interface.

Textual has thread workers for this, but it waits for them when the program ends. The threads
started here are left behind, so quitting never waits for the network.
"""

from collections.abc import Callable

from textual.dom import DOMNode


class Job:
    """Work in progress."""

    def cancel(self) -> None:
        """Drop the result. The work itself goes on, there is no way to interrupt it."""
        raise NotImplementedError


def run[T](
    owner: DOMNode,
    work: Callable[[], T],
    done: Callable[[T], None],
    failed: Callable[[Exception], None] | None = None,
) -> Job:
    """Do ``work`` in a thread, then call ``done`` with its result in the interface's thread.

    Errors with a message for the user, like MalError and ProviderError, go to ``failed``. Without
    it they are shown as a notification. Any other exception is a bug and ends the program.

    Nothing is called once the job is cancelled or its owner, a widget or a screen, is gone.
    """
    raise NotImplementedError
