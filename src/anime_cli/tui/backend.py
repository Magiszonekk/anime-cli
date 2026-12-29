"""What the screens need from the rest of the program. Nothing in here knows about Textual."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import date
from enum import Enum, auto
from threading import Lock, RLock, current_thread
from typing import Any, Self

from anime_cli.credentials import load_client_id
from anime_cli.history import Entry, History, HistoryError, Progress
from anime_cli.library import Title, combine, find_new_episodes
from anime_cli.login import open_account, saved_login
from anime_cli.mal import (
    Covers,
    Details,
    InvalidClientId,
    ListStatus,
    LoginRequired,
    MalError,
    MalTitle,
    MyAnimeList,
)
from anime_cli.models import Anime, Audio, Episode
from anime_cli.providers import NoSource, Provider
from anime_cli.session import Session
from anime_cli.tracker import Tracker


class Access(Enum):
    """How much of MyAnimeList can be used."""

    NOTHING = auto()  # there is no Client ID yet
    PUBLIC = auto()  # seasons and descriptions
    ACCOUNT = auto()  # also the user's own list


@dataclass(frozen=True, slots=True)
class NewEpisodes:
    found: list[tuple[Title, list[Episode]]]  # the episodes past the user's count, never empty
    unchecked: list[str]  # why some titles could not be checked, each reason once


def explain(error: Exception, otherwise: str = "") -> str:
    """Say what is wrong, and which key helps.

    Where the account window can mend it, that is its key. ``otherwise`` is the advice for all
    other errors, for example "Press r to try again." Without a video source no key helps.
    """
    if isinstance(error, LoginRequired):
        advice = f"Press a to {'do it' if error.expired else 'log in'}."
    elif isinstance(error, InvalidClientId):
        advice = "Press a to enter another one."
    elif isinstance(error, NoSource):
        advice = ""
    else:
        advice = otherwise
    text = str(error)
    if not advice:
        return text
    end = "" if text.endswith((".", "!", "?")) else "."
    return f"{text}{end} {advice}"


class _Connection:
    """The Client ID and the login that are in use, with all that was learned through them.

    A new one replaces it as a whole, so what a running request brings back for the old one
    is never seen.
    """

    def __init__(self) -> None:
        self.public: MyAnimeList | None = None  # needs only the Client ID, None without one
        self.account: MyAnimeList | None = None
        self.opened_from: tuple[str | None, str | None] = (None, None)  # Client ID and login
        self.client_id_refused = False
        self.user_name: str | None = None
        self.listed: list[MalTitle] = []  # the user's list as last fetched
        self.loading = Lock()  # one load at a time, so that an older list cannot arrive last

    @classmethod
    def saved(cls) -> Self:
        """Open what is saved now. This only reads local files."""
        connection = cls()
        client_id = load_client_id()
        connection.opened_from = (client_id, saved_login())
        if client_id:
            connection.public = MyAnimeList(client_id)
            with suppress(LoginRequired):  # there is no login that can be read
                connection.account = open_account(client_id)
        return connection

    def close(self) -> None:
        for client in (self.public, self.account):
            if client is not None:
                client.close()


class _Session(Session):
    """A session that stays in step with its Backend after reconnect() and close()."""

    def __init__(self, backend: "Backend", *args: Any) -> None:
        self._backend = backend
        self._opened_with = backend._connection
        self._list_at_opening = self._opened_with.listed
        super().__init__(*args)
        # This raises HistoryError: knowing nothing, `p` would start an episode watched long ago.
        self._progress = super().progress()

    def progress(self) -> dict[float, Progress]:
        """Never raises in the thread of the interface, where the screens ask.

        Playing raises HistoryError instead: what was read earlier could take the viewer back,
        and that position would then be saved.
        """
        if current_thread() is not self._backend._interface:
            return super().progress()
        self._progress = self._backend._read_history(super().progress, self._progress)
        return self._progress

    @property
    def listed(self) -> ListStatus | None:
        """What the list says: when the title was opened, or as it has been loaded since.

        The first of these answers is gone along with the account that gave it.
        """
        connection = self._backend._connection
        found = (t.listed for t in connection.listed if t.anime.mal_id == self.anime.mal_id)
        loaded = next(found, None)
        if connection is not self._opened_with:
            return loaded
        if self._listed and loaded:
            return max(self._listed, loaded, key=lambda status: status.updated_at)
        # One of the two has no entry for the title, then the one that was asked later counts.
        return self._listed if connection.listed is self._list_at_opening else loaded

    @listed.setter
    def listed(self, status: ListStatus | None) -> None:
        self._listed = status

    def play(self, *args: Any, **kwargs: Any) -> Progress | None:
        with self._backend._working():  # so that close() leaves the connections alone
            return super().play(*args, **kwargs)


class Backend:
    """Loads and remembers what the screens show. Can be used from several threads at once.

    Methods that block use the network, so the interface has to call them outside its own thread.
    They raise MalError, ProviderError and HistoryError, and explain() turns those into words for
    the user.
    """

    def __init__(self, history: History, provider: Provider, report: Callable[[str], None]) -> None:
        """``report`` gets news for the user and can be called from any thread.

        The calling thread is taken for the one of the interface, see History.keep_responsive().
        """
        history.keep_responsive()
        self._interface = current_thread()
        self._history = history
        self._report = report
        self._entries: list[Entry] = []  # the history as it was last read
        self._unreadable = False  # that has been reported
        self._provider = provider
        self._connection = _Connection.saved()
        self._tracker = Tracker(
            history,
            self._connection.account,
            lambda message: report(message.strip()),  # the commands indent some of them
            describe=explain,
        )
        self._seasons: dict[tuple[int, str], list[MalTitle]] = {}
        self._details: dict[int, Details] = {}
        self._covers = Covers()
        self._replaced: list[_Connection] = []  # closed at the end, requests can still use them
        # One item for each call that is using the network. Appending is atomic, += 1 is not.
        self._running: list[None] = []
        self._changing = RLock()  # for reconnect() and close(), never held during a request
        self._closed = False

    @property
    def access(self) -> Access:
        """What can be used now. A login that MyAnimeList no longer accepts does not count."""
        return self._access(self._connection)

    @property
    def outdated(self) -> bool:
        """Whether the saved Client ID or login is no longer the one that is in use.

        Another program has changed it, and reconnect() takes it over. Only reads local files.
        """
        try:
            saved = (load_client_id(), saved_login())
        except OSError:
            return False  # there is nothing to take over from a file that cannot be read
        return self._connection.opened_from != saved

    @property
    def user_name(self) -> str | None:
        """The name of the account, None until load_list() has brought the list."""
        return self._connection.user_name

    def reconnect(self) -> None:
        """Start using the Client ID and the login that are saved now, after one has changed."""
        with self._changing:
            connection = _Connection.saved()
            # The tracker goes first: who sees the new connection must not send to the old account.
            self._tracker.switch(connection.account)
            self._replaced.append(self._connection)
            self._connection = connection

    def titles(self) -> list[Title]:
        """Return the user's titles, the latest activity first. Does not block and never raises.

        They come from the local history and, after load_list(), from MyAnimeList.
        """
        self._entries = self._read_history(self._history.entries, self._entries)
        return combine(self._entries, self._connection.listed)

    def load_list(self) -> None:
        """Send progress that is still unsent, then fetch the user's list again. Blocks.

        Does nothing without an account. Takes over what another program has saved, see outdated.
        """
        with self._working():
            self._follow()
            connection = self._connection
            if self._access(connection) is Access.ACCOUNT:
                self._load(connection)

    def new_episodes(self) -> NewEpisodes:
        """Look for new episodes of the shows the user is watching. Blocks. Needs an account.

        It loads the list first, like load_list().
        """
        with self._working():
            self._follow()
            while True:  # starts over if the user logs out or in meanwhile
                connection = self._connection
                if self._access(connection) is not Access.ACCOUNT:
                    raise LoginRequired("This needs your MyAnimeList account.")
                self._load(connection)
                if connection is not self._connection:
                    continue
                today = date.today()
                titles = combine(self._history.entries(), connection.listed)
                followed = [title for title in titles if title.is_followed(today)]
                found, errors = find_new_episodes(self._provider, followed)
                if connection is self._connection:
                    reasons = dict.fromkeys(str(error) for error in errors)
                    return NewEpisodes(found, list(reasons))

    def season(self, year: int, name: str, refresh: bool = False) -> list[MalTitle]:
        """Return the shows of a season. Blocks, unless it is already loaded. Needs a Client ID."""
        if refresh or (year, name) not in self._seasons:
            with self._working(), self._public() as mal:
                self._seasons[year, name] = mal.season(year, name)
        return list(self._seasons[year, name])

    def search(self, query: str) -> list[Anime]:
        """Search the video site. Blocks."""
        with self._working():
            return self._provider.search(query)

    def known_details(self, anime: Anime) -> Details | None:
        """Return what details() has loaded before, None if it has not. Never blocks."""
        return None if anime.mal_id is None else self._details.get(anime.mal_id)

    def details(self, anime: Anime) -> Details | None:
        """Return what MyAnimeList says about a title. Blocks, unless it is already loaded.

        None means that there is nothing to ask for: no Client ID, or a title without a MAL id.
        """
        if anime.mal_id is None:
            return None
        if anime.mal_id not in self._details:
            if self.access is Access.NOTHING:
                return None
            with self._working(), self._public() as mal:
                self._details[anime.mal_id] = mal.details(anime.mal_id)
        return self._details[anime.mal_id]

    def cover(self, address: str) -> bytes:
        """Return the picture that MalTitle.cover leads to. Blocks, unless it was shown lately."""
        with self._working():
            # After telling close() that this is running: it has either seen that and leaves the
            # connection open, or it has set the flag already.
            if self._closed:
                raise MalError("Could not load the cover: the program is ending.")
            return self._covers.load(address)

    def open(self, anime: Anime, audio: Audio, max_height: int | None = None) -> Session:
        """Find a title on the video site and load its episodes. Blocks."""
        with self._working():
            return _Session(
                self, self._provider, self._history, self._tracker, anime, audio, max_height
            )

    def close(self) -> None:
        """Release network connections. Never waits: what is still in use stays open."""
        with self._changing:
            self._closed = True
            self._tracker.switch(None)  # what is watched from now on waits in the history
            self._replaced.append(self._connection)
            self._connection = _Connection()
            # Closing under a running request would break it with an error that nothing
            # expects, and the end of the program closes everything anyway.
            if self._running:
                return
            for connection in self._replaced:
                connection.close()
            self._covers.close()
            self._provider.close()

    @contextmanager
    def _working(self) -> Iterator[None]:
        self._running.append(None)
        try:
            yield
        finally:
            self._running.pop()

    def _read_history[T](self, read: Callable[[], T], last: T) -> T:
        """Return what ``read`` brings, or ``last`` while the history cannot be read."""
        try:
            value = read()
        except HistoryError as error:
            if not self._unreadable:
                self._unreadable = True
                self._report(str(error))
            return last
        self._unreadable = False
        return value

    def _follow(self) -> None:
        """reconnect() if another program has changed the Client ID or the login."""
        with self._changing:  # or two callers would open a connection each
            if not self._closed and self.outdated:
                self.reconnect()

    def _access(self, connection: _Connection) -> Access:
        refusal = self._tracker.refusal  # what sending or asking about one title has found out
        if (
            connection.public is None
            or connection.client_id_refused
            or isinstance(refusal, InvalidClientId)
        ):
            return Access.NOTHING
        if connection.account is None or isinstance(refusal, LoginRequired):
            return Access.PUBLIC
        return Access.ACCOUNT

    def _load(self, connection: _Connection) -> None:
        """Send what is unsent, then fetch the list of this connection's account."""
        with connection.loading:
            self._tracker.send()
            if connection is not self._connection:
                return  # logged out or in meanwhile
            try:
                name = connection.user_name or connection.account.user_name()
                connection.listed = connection.account.my_list()
                # Only now: a name without a list would read as a list that is empty.
                connection.user_name = name
                self._tracker.note_list(connection.account, connection.listed)
            except MalError as error:
                self._tracker.note_failure(connection.account, error)
                if isinstance(error, InvalidClientId):
                    connection.client_id_refused = True
                if connection is self._connection:  # nobody waits for news about an old one
                    raise

    @contextmanager
    def _public(self) -> Iterator[MyAnimeList]:
        """MyAnimeList for what only needs the Client ID."""
        connection = self._connection
        if connection.public is None:
            raise MalError("This needs a MyAnimeList Client ID.")
        try:
            yield connection.public
        except InvalidClientId:
            connection.client_id_refused = True
            raise
