"""Keeps the user's MyAnimeList list in step with what they watch here."""

from collections.abc import Callable

from anime_cli.history import History, Progress
from anime_cli.mal import (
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


class Tracker:
    """Reads and updates the list. Without an account it does nothing.

    Problems with MyAnimeList are reported and not raised, they must not get in the way of
    watching. What cannot be sent now stays unsent in the history and goes with the next attempt.
    """

    def __init__(
        self,
        history: History,
        account: MyAnimeList | None,
        report: Callable[[str], None] = print,
    ) -> None:
        self._history = history
        self._account = account
        self._report = report
        self._failed = False  # after that only send() tries again, so nobody waits twice
        self._expired = False

    def titles(self) -> list[MalTitle]:
        """Return the whole list. Without it there is nothing to show, so this can raise."""
        return self._account.my_list() if self._account else []

    def status(self, anime: Anime) -> ListStatus | None:
        """Return what the list says about a title, None if it is not there or not known."""
        if self._account is None or self._failed or anime.mal_id is None:
            return None
        try:
            return self._account.progress(anime.mal_id)[0]
        except MalError as error:
            self._fail(error, str(error))
            return None

    def send(self) -> bool:
        """Send all finished episodes that are still unsent. Returns False if that failed."""
        if self._account is None or self._expired:
            return False
        self._failed = False
        for anime, episode in self._history.unsent():
            if anime.mal_id is None:
                continue
            title = printable(anime.title)
            try:
                self._send(anime.mal_id, title, episode)
            except Rejected as error:
                # Repeating it would not help, but the next episode will be a new attempt.
                self._report(f"{title}, episode {episode:g}: {error}")
            except MalError as error:
                self._fail(error, f"{error} Your progress is saved and will be sent later.")
                return False
            self._history.mark_sent(anime, episode)
        return True

    def _send(self, mal_id: int, title: str, episode: float) -> None:
        status, total = self._account.progress(mal_id)
        changes = changes_for(status, total, episode)
        if not changes:
            return
        status = self._account.update(mal_id, changes)
        done = status.state is ListState.COMPLETED and not status.is_rewatching
        progress = "completed" if done else f"{status.watched} of {total or '?'}"
        self._report(f"  MyAnimeList: {title}, {progress}")

    def _fail(self, error: MalError, message: str) -> None:
        self._report(message)
        self._failed = True
        self._expired = isinstance(error, LoginRequired)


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
