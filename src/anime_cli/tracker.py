"""Keeps the user's MyAnimeList list in step with what they watch here."""

import time
from collections.abc import Callable
from threading import Lock

from anime_cli.history import History, HistoryError, Progress
from anime_cli.login import account_since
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
from anime_cli.threads import DaemonPool

STATUS_TIMEOUT = 4.0  # seconds for the question about one title, somebody is waiting to watch
FORGET_AFTER = 60.0  # seconds after which a failed request is no reason any more not to ask


class _Login:
    """One account and what went wrong with it, none of which carries over to the next one."""

    def __init__(self, account: MyAnimeList | None) -> None:
        self.account = account
        self.listed: dict[int, ListStatus] = {}  # by MAL id, as titles() has brought it
        self.written: dict[int, float] = {}  # by MAL id, when the entry was changed by send()
        self.failure: MalError | None = None  # of the latest request, None if that went well
        self.failed_at = 0.0
        self.refusal: MalError | None = None  # MyAnimeList will not have it, until a new login

    @property
    def expired(self) -> bool:
        return isinstance(self.refusal, LoginRequired)

    @property
    def trouble(self) -> MalError | None:
        """Why not to ask now: it would only make somebody wait for the same answer again."""
        recent = time.monotonic() - self.failed_at < FORGET_AFTER
        return self.refusal or (self.failure if recent else None)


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

    def note_list(self, account: MyAnimeList, titles: list[MalTitle]) -> None:
        """Take in a list that was fetched with this account."""
        login = self._login
        if login.account is account:  # not one that has been switched away from
            login.failure = None
            login.listed = {title.anime.mal_id: title.listed for title in titles if title.listed}

    def note_failure(self, account: MyAnimeList, error: MalError) -> None:
        """Take in what another request with this account has run into."""
        login = self._login
        if login.account is account:  # not one that has been switched away from
            self._note(login, error)

    def titles(self) -> list[MalTitle]:
        """Return the whole list. Without it there is nothing to show, so this can raise.

        Right after a failed request it raises that error at once.
        """
        login = self._login
        if login.account is None:
            return []
        if trouble := login.trouble:
            raise trouble.with_traceback(None)
        try:
            titles = login.account.my_list()
        except MalError as error:
            self._note(login, error)
            raise
        self.note_list(login.account, titles)
        return titles

    def status(self, anime: Anime) -> ListStatus | None:
        """Return what the list says about a title, None if it is not there or not known.

        When MyAnimeList cannot be asked, this is what titles() has brought.
        """
        login = self._login
        if login.account is None or anime.mal_id is None:
            return None
        if login.trouble is None:
            try:
                status = _ask(login.account, anime.mal_id)
            except MalError as error:
                self._fail(login, error, self._describe(error))
            else:
                login.failure = None
                return status if login is self._login else None
        return login.listed.get(anime.mal_id) if login is self._login else None

    def send(self) -> bool:
        """Send all finished episodes that are still unsent. Returns False if that failed."""
        if self._login.account is None:
            return False  # without waiting for a send that is still running
        with self._sending:
            login = self._login
            if login.account is None or login.expired:
                return False
            try:
                return self._send_waiting(login)
            except HistoryError as error:
                self._tell(login, str(error))  # what has not been marked is looked at again
                return False

    def _send_waiting(self, login: _Login) -> bool:
        for anime, unsent, last in self._to_send():
            title = printable(anime.title)
            try:
                self._send(login, anime.mal_id, title, last)
            except Rejected as error:
                # Repeating it would not help, but the next episode will be a new attempt.
                self._tell(login, f"{title}, episode {last.episode:g}: {self._describe(error)}")
            except MalError as error:
                reason = self._describe(error)
                self._fail(login, error, f"{reason} Your progress is saved and will be sent later.")
                return False
            if login is not self._login:
                return False  # logged out or in meanwhile, the rest waits for the next send
            self._history.mark_sent(anime, unsent)
        return True

    def _to_send(self) -> list[tuple[Anime, float, Progress]]:
        """Return each waiting title with its highest unsent episode and the viewing to send.

        What was watched for another account than today's counts as sent from now on. That is
        settled before any request, so a failing one leaves none of it behind.
        """
        since = account_since()
        waiting = []
        for anime, unsent in self._history.unsent():
            if anime.mal_id is None:
                continue
            finished = [
                viewing
                for number, viewing in self._history.progress(anime).items()
                if number <= unsent and viewing.watched and viewing.updated_at >= since
            ]
            if finished:
                waiting.append((anime, unsent, finished[-1]))  # they come in episode order
            else:
                self._history.mark_sent(anime, unsent)
        return waiting

    def _send(self, login: _Login, mal_id: int, title: str, viewing: Progress) -> None:
        """Put an episode on the list, unless the account is switched before that."""
        status, total = login.account.progress(mal_id)
        login.failure = None
        if account_since() > viewing.updated_at:
            return  # another program has logged in to another account meanwhile
        own = status is not None and status.updated_at == login.written.get(mal_id)
        if not own and _set_aside(status, viewing.updated_at):
            return  # what the user has decided there since then stands
        changes = changes_for(status, total, viewing.episode)
        if not changes or login is not self._login:
            return
        status = login.account.update(mal_id, changes)
        login.written[mal_id] = status.updated_at
        done = status.state is ListState.COMPLETED and not status.is_rewatching
        progress = "completed" if done else f"{status.watched} of {total or '?'}"
        self._tell(login, f"  MyAnimeList: {title}, {progress}")

    def _tell(self, login: _Login, message: str) -> None:
        if login is self._login:  # nobody wants to hear about an account they have left
            self._report(message)

    def _note(self, login: _Login, error: MalError) -> None:
        if not isinstance(error, Rejected):  # which is about a single title
            login.failure, login.failed_at = error, time.monotonic()
        if isinstance(error, LoginRequired | InvalidClientId):
            login.refusal = error

    def _fail(self, login: _Login, error: MalError, message: str) -> None:
        self._note(login, error)
        self._tell(login, message)


def _ask(account: MyAnimeList, mal_id: int) -> ListStatus | None:
    """Ask about one title, and give up after STATUS_TIMEOUT."""
    # The timeout of httpx is for each step of a request, and a renewal of the login can come on
    # top. So the whole is waited for here, and what is left behind ends by itself.
    answer = DaemonPool(1).submit(account.progress, mal_id, STATUS_TIMEOUT)
    try:
        return answer.result(STATUS_TIMEOUT)[0]
    except TimeoutError:
        raise MalError("Could not reach MyAnimeList: timed out.") from None


def _set_aside(status: ListStatus | None, watched_at: float) -> bool:
    """Whether the title was put away or started over on MyAnimeList after the viewing."""
    if status is None or status.updated_at <= watched_at:
        return False
    away = (ListState.DROPPED, ListState.ON_HOLD, ListState.PLANNED)
    return status.is_rewatching or status.state in away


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

    ``watched_up_to`` is the highest episode finished here. None means from the start.
    """
    if status and status.is_rewatching and (not here or status.updated_at > here.updated_at):
        # The count has started again, what was finished here before says nothing.
        return _counted(status) if status.watched else None
    if status is None or status.watched <= watched_up_to:
        return here  # the list knows nothing new, it may just have got a score
    if here and (status.updated_at <= here.updated_at or status.watched < here.episode):
        return here
    return _counted(status)


def _counted(status: ListStatus) -> Progress:
    """The viewing that the list's count stands for. It does not know the length of episodes."""
    return Progress(status.watched, 1.0, 1.0, watched=True, updated_at=status.updated_at)
