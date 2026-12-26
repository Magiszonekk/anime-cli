"""Data passed between providers, the player and the history store."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum


class Audio(StrEnum):
    SUB = "sub"
    DUB = "dub"


@dataclass(frozen=True, slots=True)
class Anime:
    """A title as one provider knows it.

    ``provider_id`` can stop working when the site changes. Long-term storage must
    identify a title by ``mal_id`` or ``anilist_id`` whenever one is known.
    """

    provider: str
    provider_id: str
    title: str
    mal_id: int | None = None
    anilist_id: int | None = None
    alt_titles: tuple[str, ...] = ()
    kind: str | None = None  # as the site labels it: "TV", "MOVIE", ...
    year: int | None = None
    episode_count: int | None = None  # planned total, None when the site does not say


@dataclass(frozen=True, slots=True)
class Episode:
    number: float  # 12.5 is a real episode number
    title: str | None = None
    provider_id: str | None = None

    @property
    def label(self) -> str:
        return f"{self.number:g}"


@dataclass(frozen=True, slots=True)
class Subtitle:
    url: str
    language: str | None = None  # language code, when the site gives one
    label: str | None = None  # name shown to the user


@dataclass(frozen=True, slots=True)
class Stream:
    """One way to play an episode: a media URL plus what the player needs to open it."""

    url: str
    server: str  # name shown to the user when choosing or reporting a stream
    height: int | None = None  # 1080, 720, ...; None for unknown or adaptive
    headers: Mapping[str, str] = field(default_factory=dict, hash=False)
    audio_url: str | None = None  # set when the audio track is a separate file
    subtitles: tuple[Subtitle, ...] = ()
