"""Keeps the user's MyAnimeList list in step with what they watch here."""

from collections.abc import Callable
from threading import Lock

from anime_cli.history import History, Progress
from anime_cli.mal import (
    InvalidClientId,
    ListState,
    ListStatus,
    LoginRequired,
    MalError,
    MalTitle,
    MyAnimeList,
    Rejected,
)
from anime_cli.models import Anime
from anime_cli.text import printable


class _Login:
    """One account and what went wrong with it, none of which carries over to the next one."""

    def __init__(self, account: MyAnimeList | None) -> None:
        self.account = account
        self.failed = False  # after that only send() tries again, so nobody waits twice
        self.refusal: MalError | None = None  # MyAnimeList will not have it, until a new login

    @property
    def expired(self) -> bool:
        return isinstance(self.refusal, LoginRequired)


class Tracker:
    """Reads and updates the list. Without an account it does nothing.

    Problems with MyAnimeList are reported and not raised, they must not get in the way of
    watching. What cannot be sent now stays unsent in the history and goes with the next attempt.
    Can be used from several threads at once.
    """

    def __init__(
        self,
        history: History,
        account: MyAnimeList | None,
        report: Callable[[str], None] = print,
        describe: Callable[[MalError], str] = str,
    ) -> None:
        """``describe`` turns an error into what is reported, to add what can be done about it."""
        self._history = history
        self._report = report
        self._describe = describe
        self._login = _Login(account)
        # Held from reading a count until the new one is written, or an older count could be
        # written last. One lock for all logins, a new one can be the same account again.
        self._sending = Lock()

    @property
    def refusal(self) -> MalError | None:
        """Why MyAnimeList will not accept the account, None as far as is known."""
        return self._login.refusal

    def switch(self, account: MyAnimeList | None) -> None:
        """Go on with another account, or with none. Does not wait for anything.

        The replaced client is not closed, a request can still be running on it.
        """
        self._login = _Login(account)

    def note_refusal(self, account: MyAnimeList, error: LoginRequired) -> None:
        """Stop using a login that another request found to be no longer accepted."""
        login = self._login
        if login.account is account:  # not one that has been switched away from
            login.refusal = error

    def titles(self) -> list[MalTitle]:
        """Return the whole list. Without it there is nothing to show, so this can raise."""
        account = self._login.account
        return account.my_list() if account else []

    def status(self, anime: Anime) -> ListStatus | None:
        """Return what the list says about a title, None if it is not there or not known."""
        login = self._login
        if login.account is None or login.failed or login.expired or anime.mal_id is None:
            return None
        try:
            status = login.account.progress(anime.mal_id)[0]
        except MalError as error:
            self._fail(login, error, self._describe(error))
            return None
        return status if login is self._login else None

    def send(self) -> bool:
        """Send all finished episodes that are still unsent. Returns False if that failed."""
        if self._login.account is None:
            return False  # without waiting for a send that is still running
        with self._sending:
            login = self._login
            if login.account is None or login.expired:
                return False
            login.failed = False
            for anime, episode in self._history.unsent():
                if anime.mal_id is None:
                    continue
                title = printable(anime.title)
                try:
                    self._send(login, anime.mal_id, title, episode)
                except Rejected as error:
                    # Repeating it would not help, but the next episode will be a new attempt.
                    self._tell(login, f"{title}, episode {episode:g}: {self._describe(error)}")
                except MalError as error:
                    reason = self._describe(error)
                    self._fail(
                        login, error, f"{reason} Your progress is saved and will be sent later."
                    )
                    return False
                if login is not self._login:
                    return False  # logged out or in meanwhile, the rest waits for the next send
                self._history.mark_sent(anime, episode)
            return True

    def _send(self, login: _Login, mal_id: int, title: str, episode: float) -> None:
        """Put an episode on the list, unless the account is switched before that."""
        status, total = login.account.progress(mal_id)
        changes = changes_for(status, total, episode)
        if not changes or login is not self._login:
            return
        status = login.account.update(mal_id, changes)
        done = status.state is ListState.COMPLETED and not status.is_rewatching
        progress = "completed" if done else f"{status.watched} of {total or '?'}"
        self._tell(login, f"  MyAnimeList: {title}, {progress}")

    def _tell(self, login: _Login, message: str) -> None:
        if login is self._login:  # nobody wants to hear about an account they have left
            self._report(message)

    def _fail(self, login: _Login, error: MalError, message: str) -> None:
        if not isinstance(error, Rejected):  # which is about a single title
            login.failed = True
        if isinstance(error, LoginRequired | InvalidClientId):
            login.refusal = error
        self._tell(login, message)


def changes_for(
    status: ListStatus | None, total: int | None, episode: float
) -> dict[str, str | int]:
    """Return what to change on the list after an episode. The count never goes down."""
    watched = int(episode)
    if total is not None:
        watched = min(watched, total)  # the video site can count two seasons as one
    if watched <= (status.watched if status else 0):
        return {}
    if status and status.is_rewatching:
        return {"num_watched_episodes": watched}
    if status and status.state is ListState.COMPLETED:
        return {}
    state = ListState.COMPLETED if watched == total else ListState.WATCHING
    return {"status": state.value, "num_watched_episodes": watched}


def latest(
    here: Progress | None, watched_up_to: float, status: ListStatus | None
) -> Progress | None:
    """Return the viewing to go on from: the last one here, or a later one from elsewhere.

    ``watched_up_to`` is the highest episode finished here.
    """
    if status is None or status.watched <= watched_up_to:
        return here  # the list knows nothing new, it may just have got a score
    if here and (status.updated_at <= here.updated_at or status.watched < here.episode):
        return here
    # The list only counts finished episodes, it does not know their length.
    return Progress(status.watched, 1.0, 1.0, watched=True, updated_at=status.updated_at)
