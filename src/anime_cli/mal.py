"""The MyAnimeList API. Season lists only need a Client ID, not an account."""

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from typing import Any, Self

import httpx

from anime_cli import __version__
from anime_cli.models import Anime

API = "https://api.myanimelist.net/v2/"
USER_AGENT = f"anime-cli/{__version__} (+https://github.com/Magiszonekk/anime-cli)"
SEASONS = ("winter", "spring", "summer", "fall")
NOT_SHOWS = ("music", "pv", "cm")  # music videos, trailers and commercials
# What _anime() reads, on top of the id and title that every answer has.
TITLE_FIELDS = "alternative_titles,media_type,num_episodes,start_season"


class MalError(Exception):
    """MyAnimeList cannot be used. The message is shown to the user."""


class InvalidClientId(MalError):
    """MyAnimeList does not know the Client ID."""


class Airing(StrEnum):
    UPCOMING = "not_yet_aired"
    NOW = "currently_airing"
    FINISHED = "finished_airing"


@dataclass(frozen=True, slots=True)
class SeasonTitle:
    anime: Anime
    airing: Airing
    start_date: str | None  # as precise as it is known: "2027-01-10", "2027-01" or "2027"
    score: float | None
    is_new: bool  # False for shows that go on from an earlier season


def season_at(day: date, offset: int = 0) -> tuple[int, str]:
    """Return the season that ``day`` is in, or the one ``offset`` seasons later."""
    year, index = divmod(day.year * 4 + (day.month - 1) // 3 + offset, 4)
    return year, SEASONS[index]


class MyAnimeList:
    def __init__(self, client_id: str, transport: httpx.BaseTransport | None = None) -> None:
        self._client = httpx.Client(
            base_url=API,
            transport=transport,
            headers={"X-MAL-CLIENT-ID": client_id, "User-Agent": USER_AGENT},
            timeout=15,
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def check_client_id(self) -> None:
        """Raise ``InvalidClientId`` if MyAnimeList does not know the Client ID."""
        self._get("anime/ranking", {"ranking_type": "all", "limit": 1})

    def season(self, year: int, name: str) -> list[SeasonTitle]:
        """Return the shows of a season by popularity, new ones before continuing ones."""
        items = self._items(
            f"anime/season/{year}/{name}",
            {
                "limit": 500,  # the most it allows
                "sort": "anime_num_list_users",
                "nsfw": "true",  # otherwise some ordinary shows are missing, like Ranma 1/2
                "fields": f"{TITLE_FIELDS},start_date,status,mean,nsfw",
            },
        )
        titles = [
            SeasonTitle(
                anime=_anime(node),
                airing=Airing(node["status"]),
                start_date=node.get("start_date"),
                score=node.get("mean"),
                is_new=node.get("start_season") == {"year": year, "season": name},
            )
            for node in (item["node"] for item in items)
            if node["media_type"] not in NOT_SHOWS and node.get("nsfw") != "black"
        ]
        return sorted(titles, key=lambda title: not title.is_new)

    def _items(self, url: str, params: Mapping[str, str | int]) -> Iterator[dict[str, Any]]:
        """Yield the items of a list from all its pages."""
        page = self._get(url, params)
        yield from page["data"]
        while following := page.get("paging", {}).get("next"):
            page = self._get(following)
            yield from page["data"]

    def _get(self, url: str, params: Mapping[str, str | int] | None = None) -> dict[str, Any]:
        try:
            response = self._client.get(url, params=params)
        except httpx.HTTPError as error:
            reason = str(error) or type(error).__name__
            raise MalError(f"Could not reach MyAnimeList: {reason}") from error
        if response.status_code == 400 and "Invalid client id" in response.text:
            raise InvalidClientId("MyAnimeList does not accept the Client ID.")
        if response.status_code != 200:
            raise MalError(f"MyAnimeList refused the request (HTTP {response.status_code}).")
        try:
            return response.json()
        except ValueError as error:
            raise MalError("MyAnimeList answered in an unexpected way. Try again later.") from error


def _anime(node: dict[str, Any]) -> Anime:
    main_title = node["title"]
    title = (node.get("alternative_titles") or {}).get("en") or main_title
    kind = node["media_type"]
    return Anime(
        provider="myanimelist",
        provider_id=str(node["id"]),
        title=title,
        mal_id=node["id"],
        alt_titles=() if title == main_title else (main_title,),
        kind=None if kind == "unknown" else kind.replace("_", " ").upper(),
        year=(node.get("start_season") or {}).get("year"),
        episode_count=node["num_episodes"] or None,  # 0 means unknown
    )
