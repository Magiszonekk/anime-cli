"""The MyAnimeList API. Public data only needs a Client ID, the user's list needs a login."""

from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from functools import lru_cache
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
_UNEXPECTED = "MyAnimeList answered in an unexpected way. Try again later."
# What reading an answer can raise when it is not in the expected shape.
_ODD = (AttributeError, KeyError, OverflowError, TypeError, ValueError)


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
    cover: str | None = None  # the address of its picture, for Covers.load()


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


class Covers:
    """The pictures of titles. They are public, so neither the Client ID nor the login is sent."""

    def __init__(self, transport: httpx.BaseTransport | None = None) -> None:
        self._client = httpx.Client(
            transport=transport,
            headers={"User-Agent": USER_AGENT},
            # Their host has several addresses, and in some networks the first ones never answer.
            # So each gets little time, and a connection that works stays open for the next cover.
            timeout=httpx.Timeout(TIMEOUT, connect=1),
            limits=httpx.Limits(keepalive_expiry=60),
        )
        self._load = lru_cache(maxsize=60)(self._download)  # about 120 KB each, errors are not kept

    def load(self, address: str) -> bytes:
        """Return a picture. Blocks, unless it is one of the latest. Raises MalError."""
        return self._load(address)

    def close(self) -> None:
        self._client.close()

    def _download(self, address: str) -> bytes:
        try:
            response = self._client.get(address)
        # UnicodeError: a host that cannot be a name, like one with an empty part, gets that far.
        except (httpx.HTTPError, httpx.InvalidURL, UnicodeError) as error:
            reason = str(error) or type(error).__name__
            raise MalError(f"Could not load the cover: {reason}.") from error
        if response.status_code != 200:
            raise MalError(f"Could not load the cover (HTTP {response.status_code}).")
        return response.content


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
        titles = _each(items, _show)
        return sorted(titles, key=lambda title: title.start_season != (year, name))

    def user_name(self) -> str:
        answer = self._request("GET", "users/@me")
        with _reading():
            return _text(answer["name"])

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
        return _each(items, lambda item: _title(item["node"], _list_status(item["list_status"])))

    def progress(
        self, mal_id: int, timeout: float | None = None
    ) -> tuple[ListStatus | None, int | None]:
        """Return what the user's list says about a title, and how many episodes it has.

        ``timeout`` replaces the usual one, for when somebody is waiting to watch.
        """
        fields = "num_episodes,my_list_status{is_rewatching}"
        limit = httpx.USE_CLIENT_DEFAULT if timeout is None else timeout
        node = self._request("GET", f"anime/{mal_id}", params={"fields": fields}, timeout=limit)
        with _reading():
            listed = node.get("my_list_status")
            total = int(node["num_episodes"] or 0) or None  # 0 means unknown
            return _list_status(listed) if listed else None, total

    def details(self, mal_id: int) -> Details:
        """Return the description of a title."""
        fields = f"{TITLE_FIELDS},synopsis,genres,studios"
        node = self._request("GET", f"anime/{mal_id}", params={"fields": fields})
        with _reading():
            return Details(
                title=_title(node),
                synopsis=_optional(node.get("synopsis") or None, _text),
                genres=_names(node.get("genres")),
                studios=_names(node.get("studios")),
            )

    def update(self, mal_id: int, changes: Mapping[str, str | int]) -> ListStatus:
        """Change a title on the user's list, or add it. Returns its status afterwards."""
        answer = self._request("PATCH", f"anime/{mal_id}/my_list_status", data=changes)
        with _reading():
            return _list_status(answer)

    def _items(self, url: str, params: Mapping[str, str | int]) -> Iterator[dict[str, Any]]:
        """Yield the items of a list from all its pages."""
        page = self._request("GET", url, params=params)
        while True:
            with _reading():
                items = list(page["data"])
                following = _optional(page.get("paging", {}).get("next"), _text)
            yield from items
            if not following:
                return
            page = self._request("GET", following)

    def _request(self, method: str, url: str, **kwargs: Any) -> dict[str, Any]:
        try:
            response = self._client.request(method, url, **kwargs)
        except (httpx.HTTPError, httpx.InvalidURL) as error:  # also the address of a next page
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
            raise MalError(_UNEXPECTED) from error


@contextmanager
def _reading() -> Iterator[None]:
    """Turn what an answer in an unexpected shape causes into a MalError."""
    try:
        yield
    except _ODD as error:
        raise MalError(_UNEXPECTED) from error


def _each[T](items: Iterable[Any], read: Callable[[Any], T | None]) -> list[T]:
    """Read the entries of a list, ``read`` returns None for those that are not wanted.

    One that cannot be read is left out too, so that it does not cost the user all the others.
    Raises if something cannot be read and nothing is left.
    """
    found: list[T] = []
    failure = None
    for item in items:
        try:
            if (one := read(item)) is not None:
                found.append(one)
        except _ODD as error:
            failure = error
    if failure and not found:
        raise MalError(_UNEXPECTED) from failure
    return found


def _show(item: dict[str, Any]) -> MalTitle | None:
    """Read an entry of a season, None for what is not a show or is for adults only."""
    node = item["node"]
    if node["media_type"] in NOT_SHOWS or node.get("nsfw") == "black":
        return None
    return _title(node)


def _text(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError(f"a text was expected, not {type(value).__name__}")
    return value


def _optional[T](value: object, read: Callable[[Any], T]) -> T | None:
    return None if value is None else read(value)


def _title(node: dict[str, Any], listed: ListStatus | None = None) -> MalTitle:
    season = node.get("start_season")
    return MalTitle(
        anime=_anime(node),
        airing=Airing(node["status"]),
        start_season=(season["year"], season["season"]) if season else None,
        start_date=_optional(node.get("start_date"), _text),
        end_date=_optional(node.get("end_date"), _text),
        score=_optional(node.get("mean"), float),
        listed=listed,
        cover=_cover(node.get("main_picture")),  # comes without being asked for
    )


def _cover(picture: object) -> str | None:
    """Return the address of a picture. An odd one is no reason to leave the title out."""
    if not isinstance(picture, dict):
        return None
    address = picture.get("large") or picture.get("medium")
    return address if isinstance(address, str) and address.startswith("https://") else None


def _names(entries: list[dict[str, Any]] | None) -> tuple[str, ...]:
    return tuple(_text(entry["name"]) for entry in entries or ())


def _anime(node: dict[str, Any]) -> Anime:
    main_title = _text(node["title"])
    title = _text((node.get("alternative_titles") or {}).get("en") or main_title)
    kind = node["media_type"]
    return Anime(
        provider="myanimelist",
        provider_id=str(node["id"]),
        title=title,
        mal_id=int(node["id"]),
        alt_titles=() if title == main_title else (main_title,),
        kind=None if kind == "unknown" else kind.replace("_", " ").upper(),
        year=_optional((node.get("start_season") or {}).get("year"), int),
        episode_count=int(node["num_episodes"] or 0) or None,  # 0 means unknown
    )


def _list_status(listed: dict[str, Any]) -> ListStatus:
    return ListStatus(
        state=ListState(listed.get("status") or "watching"),  # the documentation allows null
        watched=int(listed["num_episodes_watched"]),
        updated_at=datetime.fromisoformat(listed["updated_at"]).timestamp(),
        is_rewatching=listed.get("is_rewatching", False),
    )
