"""The MyAnimeList API. Public data only needs a Client ID, the user's list needs a login."""

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from typing import Any, Self

import httpx

from anime_cli import __version__
from anime_cli.models import Anime

API = "https://api.myanimelist.net/v2/"
USER_AGENT = f"anime-cli/{__version__} (+https://github.com/Magiszonekk/anime-cli)"
TIMEOUT = 15.0  # seconds that MyAnimeList gets for an answer
SEASONS = ("winter", "spring", "summer", "fall")
NOT_SHOWS = ("music", "pv", "cm")  # music videos, trailers and commercials
# What _title() reads, on top of the id and title that every answer has.
TITLE_FIELDS = (
    "alternative_titles,media_type,num_episodes,start_season,start_date,end_date,status,mean"
)


class MalError(Exception):
    """MyAnimeList cannot be used. The message is shown to the user.

    It says what is wrong. What to do about it depends on the interface, which adds that.
    """


class InvalidClientId(MalError):
    """MyAnimeList does not know the Client ID."""


class LoginRequired(MalError):
    """There is no login, or MyAnimeList does not accept it any more."""

    def __init__(self, message: str | None = None) -> None:
        self.expired = message is None  # there was a login, and it is no good any more
        super().__init__(message or "MyAnimeList wants you to log in again.")


class Rejected(MalError):
    """MyAnimeList does not accept this one request, others can still work."""


class Airing(StrEnum):
    UPCOMING = "not_yet_aired"
    NOW = "currently_airing"
    FINISHED = "finished_airing"


class ListState(StrEnum):
    WATCHING = "watching"
    COMPLETED = "completed"
    ON_HOLD = "on_hold"
    DROPPED = "dropped"
    PLANNED = "plan_to_watch"


@dataclass(frozen=True, slots=True)
class ListStatus:
    """What the user's list says about a title."""

    state: ListState
    watched: int  # how many episodes, during a rewatch it starts again from zero
    updated_at: float  # any change counts, also a new score
    is_rewatching: bool = False


@dataclass(frozen=True, slots=True)
class MalTitle:
    anime: Anime
    airing: Airing
    start_season: tuple[int, str] | None
    start_date: str | None  # as precise as it is known: "2027-01-10", "2027-01" or "2027"
    end_date: str | None
    score: float | None  # the average of all users
    listed: ListStatus | None = None  # only known in the user's own list


@dataclass(frozen=True, slots=True)
class Details:
    """What there is to read about a title."""

    title: MalTitle  # never with ``listed``, the user's own list has that
    synopsis: str | None  # to be shown unchanged, the API agreement forbids editing it
    genres: tuple[str, ...]
    studios: tuple[str, ...]


def season_at(day: date, offset: int = 0) -> tuple[int, str]:
    """Return the season that ``day`` is in, or the one ``offset`` seasons later."""
    year, index = divmod(day.year * 4 + (day.month - 1) // 3 + offset, 4)
    return year, SEASONS[index]


class MyAnimeList:
    def __init__(
        self,
        client_id: str,
        login: httpx.Auth | None = None,
        transport: httpx.BaseTransport | None = None,
        timeout: float = TIMEOUT,
    ) -> None:
        self._client = httpx.Client(
            base_url=API,
            auth=login,
            transport=transport,
            headers={"User-Agent": USER_AGENT} | ({} if login else {"X-MAL-CLIENT-ID": client_id}),
            timeout=httpx.Timeout(timeout, connect=min(timeout, 5)),
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def check_client_id(self) -> None:
        """Raise ``InvalidClientId`` if MyAnimeList does not know the Client ID."""
        self._request("GET", "anime/ranking", params={"ranking_type": "all", "limit": 1})

    def season(self, year: int, name: str) -> list[MalTitle]:
        """Return the shows of a season by popularity, new ones before continuing ones."""
        items = self._items(
            f"anime/season/{year}/{name}",
            {
                "limit": 500,  # the most it allows
                "sort": "anime_num_list_users",
                "nsfw": "true",  # otherwise some ordinary shows are missing, like Ranma 1/2
                "fields": f"{TITLE_FIELDS},nsfw",
            },
        )
        titles = [
            _title(node)
            for node in (item["node"] for item in items)
            if node["media_type"] not in NOT_SHOWS and node.get("nsfw") != "black"
        ]
        return sorted(titles, key=lambda title: title.start_season != (year, name))

    def user_name(self) -> str:
        return self._request("GET", "users/@me")["name"]

    def my_list(self) -> list[MalTitle]:
        """Return everything on the user's list."""
        items = self._items(
            "users/@me/animelist",
            {
                "limit": 1000,  # the most it allows
                "nsfw": "true",
                "fields": f"{TITLE_FIELDS},list_status{{is_rewatching}}",
            },
        )
        return [_title(item["node"], item["list_status"]) for item in items]

    def progress(
        self, mal_id: int, timeout: float | None = None
    ) -> tuple[ListStatus | None, int | None]:
        """Return what the user's list says about a title, and how many episodes it has.

        ``timeout`` replaces the usual one, for when somebody is waiting to watch.
        """
        fields = "num_episodes,my_list_status{is_rewatching}"
        limit = httpx.USE_CLIENT_DEFAULT if timeout is None else timeout
        node = self._request("GET", f"anime/{mal_id}", params={"fields": fields}, timeout=limit)
        listed = node.get("my_list_status")
        return _list_status(listed) if listed else None, node["num_episodes"] or None

    def details(self, mal_id: int) -> Details:
        """Return the description of a title."""
        fields = f"{TITLE_FIELDS},synopsis,genres,studios"
        node = self._request("GET", f"anime/{mal_id}", params={"fields": fields})
        return Details(
            title=_title(node),
            synopsis=node.get("synopsis") or None,
            genres=_names(node.get("genres")),
            studios=_names(node.get("studios")),
        )

    def update(self, mal_id: int, changes: Mapping[str, str | int]) -> ListStatus:
        """Change a title on the user's list, or add it. Returns its status afterwards."""
        return _list_status(self._request("PATCH", f"anime/{mal_id}/my_list_status", data=changes))

    def _items(self, url: str, params: Mapping[str, str | int]) -> Iterator[dict[str, Any]]:
        """Yield the items of a list from all its pages."""
        page = self._request("GET", url, params=params)
        yield from page["data"]
        while following := page.get("paging", {}).get("next"):
            page = self._request("GET", following)
            yield from page["data"]

    def _request(self, method: str, url: str, **kwargs: Any) -> dict[str, Any]:
        try:
            response = self._client.request(method, url, **kwargs)
        except httpx.HTTPError as error:
            reason = str(error) or type(error).__name__
            raise MalError(f"Could not reach MyAnimeList: {reason}.") from error
        status = response.status_code
        if status == 400 and "Invalid client id" in response.text:
            raise InvalidClientId("MyAnimeList does not accept the Client ID.")
        if status == 401:
            raise LoginRequired
        if status != 200:
            kind = Rejected if status in (400, 404) else MalError
            raise kind(f"MyAnimeList refused the request (HTTP {status}).")
        try:
            return response.json()
        except ValueError as error:
            raise MalError("MyAnimeList answered in an unexpected way. Try again later.") from error


def _title(node: dict[str, Any], listed: dict[str, Any] | None = None) -> MalTitle:
    season = node.get("start_season")
    return MalTitle(
        anime=_anime(node),
        airing=Airing(node["status"]),
        start_season=(season["year"], season["season"]) if season else None,
        start_date=node.get("start_date"),
        end_date=node.get("end_date"),
        score=node.get("mean"),
        listed=_list_status(listed) if listed else None,
    )


def _names(entries: list[dict[str, Any]] | None) -> tuple[str, ...]:
    return tuple(entry["name"] for entry in entries or ())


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


def _list_status(listed: dict[str, Any]) -> ListStatus:
    return ListStatus(
        state=ListState(listed.get("status") or "watching"),  # the documentation allows null
        watched=listed["num_episodes_watched"],
        updated_at=datetime.fromisoformat(listed["updated_at"]).timestamp(),
        is_rewatching=listed.get("is_rewatching", False),
    )
