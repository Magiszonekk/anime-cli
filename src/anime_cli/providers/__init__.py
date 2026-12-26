"""Video sources."""

from anime_cli.providers.base import (
    NotFound,
    Provider,
    ProviderChanged,
    ProviderError,
    ProviderUnavailable,
)

__all__ = [
    "NotFound",
    "Provider",
    "ProviderChanged",
    "ProviderError",
    "ProviderUnavailable",
    "default_provider",
]


def default_provider() -> Provider:
    from anime_cli.providers.miruro import Miruro  # slow to import, not every command needs it

    return Miruro()
