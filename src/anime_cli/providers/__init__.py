"""Video sources.

anime-cli has none of its own. A source is an add-on, a package that is installed together with it.
Its pyproject.toml names the class in the entry point group ``anime_cli.providers``:

    [project.entry-points."anime_cli.providers"]
    example = "anime_cli_example:Example"

The class implements ``Provider`` and is created without arguments. Add-ons may use this package,
``anime_cli.models`` and ``anime_cli.threads``, so a change in one of these can break them.
"""

from importlib.metadata import EntryPoint, entry_points

from anime_cli.models import Anime, Audio, Episode, Stream
from anime_cli.providers.base import (
    NoSource,
    NotFound,
    Provider,
    ProviderChanged,
    ProviderError,
    ProviderUnavailable,
)

__all__ = [
    "NoSource",
    "NotFound",
    "Provider",
    "ProviderChanged",
    "ProviderError",
    "ProviderUnavailable",
    "default_provider",
    "installed_source",
    "require_source",
]


def installed_source() -> EntryPoint | None:
    """Return the source that the program uses, the first one by name if there are several."""
    return min(entry_points(group="anime_cli.providers"), key=lambda each: each.name, default=None)


def default_provider() -> Provider:
    """Open the installed source.

    Seasons, lists and the history need none, so it is no error here when there is none or when it
    does not load. What is returned then raises NoSource, with the reason, for every request.
    """
    source = installed_source()
    if source is None:
        return _Missing(
            "No video source is installed, "
            "see https://github.com/Magiszonekk/anime-cli#video-sources"
        )
    try:
        return source.load()()
    except Exception as error:  # the code of an add-on can fail in any way
        reason = str(error) or type(error).__name__
        return _Missing(f"The video source {source.name} does not load: {reason}")


def require_source(provider: Provider) -> None:
    """Raise NoSource now if there is no source, and not only with the first request."""
    if isinstance(provider, _Missing):
        provider.search("")


class _Missing(Provider):
    """Takes the place of a source, so that whatever needs none works without it."""

    name = "none"

    def __init__(self, reason: str) -> None:
        self._reason = reason

    def search(self, query: str) -> list[Anime]:
        raise NoSource(self._reason)

    def episodes(self, anime: Anime, audio: Audio = Audio.SUB) -> list[Episode]:
        raise NoSource(self._reason)

    def streams(self, anime: Anime, episode: Episode, audio: Audio = Audio.SUB) -> list[Stream]:
        raise NoSource(self._reason)
