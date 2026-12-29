"""The contract every video source implements.

A broken source must never look like an empty one:

* An empty search result means the site itself reported no matches.
* A response without the expected structure raises ``ProviderChanged``.
* Network failures, HTTP errors and browser checks raise ``ProviderUnavailable``.
"""

from abc import ABC, abstractmethod
from typing import ClassVar, Self

from anime_cli.models import Anime, Audio, Episode, Stream


class ProviderError(Exception):
    """Base class. The message is shown to the user, so it must make sense on its own."""


class ProviderUnavailable(ProviderError):
    """The site did not answer, refused the request or asked for a browser check."""


class ProviderChanged(ProviderError):
    """The site answered, but not in the shape this module understands."""


class NotFound(ProviderError):
    """The site works, but it does not have this title, episode or audio version."""


class NoSource(ProviderError):
    """There is no site to ask: no source is installed, or the one that is does not load."""


class Provider(ABC):
    """A video source. Methods block; the TUI runs them in worker threads."""

    name: ClassVar[str]  # the history keeps it with every title, so it must stay the same

    @abstractmethod
    def search(self, query: str) -> list[Anime]:
        """Return titles matching ``query`` in the order the site ranks them."""

    @abstractmethod
    def episodes(self, anime: Anime, audio: Audio = Audio.SUB) -> list[Episode]:
        """Return the episodes that can be watched now, sorted by number.

        The list is empty when nothing is out yet or there is no such audio version.

        ``anime`` may come from the local history instead of a fresh search, so only
        ``provider_id`` and ``title`` can be relied on. Raises ``NotFound`` when the site
        no longer knows ``provider_id``.
        """

    @abstractmethod
    def streams(self, anime: Anime, episode: Episode, audio: Audio = Audio.SUB) -> list[Stream]:
        """Return playable candidates, best first.

        Some candidates may be dead, the player then moves on to the next one. Raises
        ``NotFound`` when the site has no video for this episode and audio version.
        """

    def close(self) -> None:  # noqa: B027 - optional hook
        """Release network connections."""

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()
