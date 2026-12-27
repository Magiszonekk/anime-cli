"""The user's titles: the local history put together with their MyAnimeList list."""

from collections.abc import Iterable, Sequence
from concurrent.futures import Future
from dataclasses import dataclass, replace
from datetime import date, timedelta
from threading import Semaphore, Thread

from anime_cli.history import Entry, Progress
from anime_cli.mal import Airing, ListState, ListStatus, MalTitle
from anime_cli.models import Anime, Audio, Episode
from anime_cli.providers import Provider, ProviderError
from anime_cli.session import open_title
from anime_cli.tracker import latest

RECENT = timedelta(days=30)  # how long the last episodes of a show that ended count as new
CHECKS_AT_ONCE = 4  # keeps the load on the video site low


@dataclass(frozen=True, slots=True)
class Title:
    anime: Anime  # with the video site's own id if it was played here
    audio: Audio
    here: Progress | None  # the latest viewing in the local history
    watched_up_to: float  # the highest episode finished here, 0 when there is none
    mal: MalTitle | None  # None when it is not on the user's list

    @property
    def status(self) -> ListStatus | None:
        return self.mal.listed if self.mal else None

    @property
    def last(self) -> Progress | None:
        """The viewing to go on from, here or elsewhere."""
        return latest(self.here, self.watched_up_to, self.status)

    @property
    def episode_count(self) -> int | None:
        return (self.mal and self.mal.anime.episode_count) or self.anime.episode_count

    @property
    def updated_at(self) -> float:
        return max(source.updated_at for source in (self.here, self.status) if source)

    @property
    def is_unfinished(self) -> bool:
        """Whether something was started and is left to watch. The later source decides."""
        here, status = self.here, self.status
        if status and (here is None or status.updated_at > here.updated_at):
            return status.is_rewatching or status.state in (ListState.WATCHING, ListState.ON_HOLD)
        total = self.episode_count
        return not (here.finished and total is not None and here.episode >= total)

    def is_followed(self, today: date) -> bool:
        """Whether the user may be waiting for an episode that is out by now."""
        if self.status is None or self.status.state is not ListState.WATCHING:
            return False
        if self.episode_count is not None and self.status.watched >= self.episode_count:
            return False
        ended_recently = (self.mal.end_date or "") >= str(today - RECENT)
        return self.mal.airing is Airing.NOW or ended_recently


def combine(entries: Iterable[Entry], listed: Iterable[MalTitle]) -> list[Title]:
    """Put both sources together, the latest activity first."""
    by_id = {title.anime.mal_id: title for title in listed}
    titles = [
        Title(
            anime=entry.anime,
            audio=entry.audio,
            here=entry.last,
            watched_up_to=entry.watched_up_to,
            mal=by_id.pop(entry.anime.mal_id, None),
        )
        for entry in entries
    ]
    titles += [Title(title.anime, Audio.SUB, None, 0, title) for title in by_id.values()]
    return sorted(titles, key=lambda title: title.updated_at, reverse=True)


def find_new_episodes(
    provider: Provider, titles: Sequence[Title]
) -> tuple[list[tuple[Title, list[Episode]]], list[ProviderError]]:
    """Return the titles with episodes past the user's count, and what could not be checked."""

    def check(title: Title) -> tuple[Title, list[Episode]] | ProviderError:
        try:
            anime, episodes = open_title(provider, title.anime, title.audio)
        except ProviderError as error:
            return error
        new = [episode for episode in episodes if episode.number > title.status.watched]
        return replace(title, anime=anime), new

    turns = Semaphore(CHECKS_AT_ONCE)

    def check_in_turn(title: Title, answer: Future) -> None:
        with turns:
            try:
                answer.set_result(check(title))
            except BaseException as error:  # a thread cannot raise to its caller by itself
                answer.set_exception(error)

    answers = [Future() for _ in titles]
    for title, answer in zip(titles, answers, strict=True):
        # Daemon threads, so that quitting does not wait for the site. A thread pool would.
        Thread(target=check_in_turn, args=(title, answer), daemon=True).start()
    results = [answer.result() for answer in answers]
    errors = [result for result in results if isinstance(result, ProviderError)]
    found = [result for result in results if not isinstance(result, ProviderError)]
    return [(title, episodes) for title, episodes in found if episodes], errors
