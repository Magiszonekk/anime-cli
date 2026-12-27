"""Watching one title: which episode is next, playing it and saving the progress."""

import threading
import time
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager, nullcontext, suppress

from anime_cli import player
from anime_cli.history import History, HistoryError, Progress
from anime_cli.models import Anime, Audio, Episode, Stream
from anime_cli.providers import NotFound, Provider
from anime_cli.text import printable
from anime_cli.tracker import Tracker, latest

SAVE_INTERVAL = 5.0  # seconds between saves, the most that a crash can cost


class TitleNotFound(NotFound):
    """No title on the video site could be recognised as the wanted one."""


class Session:
    def __init__(
        self,
        provider: Provider,
        history: History,
        tracker: Tracker,
        anime: Anime,
        audio: Audio = Audio.SUB,
        max_height: int | None = None,
    ) -> None:
        self.anime, self.episodes = open_title(provider, anime, audio)
        if not self.episodes:
            what = "English dub" if audio is Audio.DUB else "episodes"
            raise NotFound(f'{provider.name} lists no {what} of "{printable(anime.title)}" yet.')
        self.listed = tracker.status(self.anime)  # on MyAnimeList, before anything is played
        self._provider = provider
        self._history = history
        self._tracker = tracker
        self.audio = audio
        self.max_height = max_height  # a preference that can change between two episodes

    def describe(self, episode: Episode) -> str:
        return printable(self.anime.title) + episode_suffix(self.anime, episode)

    def progress(self) -> dict[float, Progress]:
        return self._history.progress(self.anime)

    def episode(self, number: float) -> Episode:
        for episode in self.episodes:
            if episode.number == number:
                return episode
        first, last = self.episodes[0].label, self.episodes[-1].label
        raise NotFound(f"Episode {number:g} is not available, the site has {first} to {last}.")

    def after(self, number: float) -> Episode | None:
        return next((episode for episode in self.episodes if episode.number > number), None)

    def up_next(self) -> Episode | None:
        """Return the interrupted episode or the one after the last finished, if it is out."""
        played = self.progress().values()
        here = max(played, key=lambda item: item.updated_at, default=None)
        watched_up_to = max((item.episode for item in played if item.watched), default=0)
        last = latest(here, watched_up_to, self.listed)
        if last is None:
            return self.episodes[0]
        if not last.finished:
            for episode in self.episodes:
                if episode.number == last.episode:
                    return episode
        return self.after(last.episode)

    def play(
        self,
        episode: Episode,
        on_stream: Callable[[Stream], None] = lambda stream: None,
        on_progress: Callable[[float, float | None], None] = lambda position, duration: None,
        on_pause: Callable[[bool], None] = lambda paused: None,
        on_picture: Callable[[], None] = lambda: None,
        on_saved: Callable[[Progress | None], None] = lambda progress: None,
        stop: threading.Event | None = None,
        player_lock: AbstractContextManager[object] | None = None,
    ) -> Progress | None:
        """Play an episode from where it was left and return its progress afterwards.

        Returns None when it was closed too early to be remembered.

        ``stop`` ends the playback from another thread, as in ``player.play``. When it is set
        before the player opens, for example while the streams are still being looked up, the
        player does not open at all and the result is None.
        ``player_lock`` is held from just before the player opens until the position is stored,
        for callers that must not have two players at a time. ``on_saved`` gets the progress at
        that moment, before MyAnimeList is told, which can take long. It is called after a
        playback that failed as well.

        A save that fails during the playback is tried again with the next one. Raises
        HistoryError if the position cannot be saved once the player has closed.
        """
        streams = self._provider.streams(self.anime, episode, self.audio)
        if stop is not None and stop.is_set():
            return None
        with player_lock or nullcontext():
            if stop is not None and stop.is_set():  # while waiting for the lock
                return None
            # Read only now: a player that had the lock before may just have stored this.
            before = self.progress().get(episode.number)
            start = before.position if before and not before.finished else 0.0
            position: float | None = None  # stays None until mpv tells where it is
            duration: float | None = None
            saved_at = time.monotonic()
            paused = False

            def record() -> None:
                if position is not None:
                    self._history.record(self.anime, episode.number, position, duration, self.audio)

            def save() -> None:
                nonlocal saved_at
                with suppress(HistoryError):  # the episode goes on, the next save tries again
                    record()
                saved_at = time.monotonic()  # a failure can have taken seconds, do not retry yet

            def progressed(new_position: float, new_duration: float | None) -> None:
                nonlocal position, duration
                position, duration = new_position, new_duration
                # Paused, a new position comes from a jump, and nothing may follow it.
                if paused or time.monotonic() - saved_at >= SAVE_INTERVAL:
                    save()
                on_progress(new_position, new_duration)

            def pause_changed(now_paused: bool) -> None:
                nonlocal paused
                paused = now_paused
                if paused:
                    save()  # the next position may be hours away
                on_pause(now_paused)

            try:
                ending = player.play(
                    _prefer(streams, self.max_height),
                    self.describe(episode),
                    start=start,
                    on_progress=progressed,
                    on_stream=on_stream,
                    on_pause=pause_changed,
                    on_picture=on_picture,
                    stop=stop,
                )
                if ending is player.Ending.FINISHED:
                    duration = position  # the announced length can be missing or a little off
            finally:
                record()  # there is no next save, so a failure has to be told
                progress = self.progress().get(episode.number)
                on_saved(progress)
        if progress is not None and progress.finished:
            self._tracker.send()
        return progress


def episode_suffix(anime: Anime, episode: Episode) -> str:
    """What follows the title when an episode is named. A film needs no episode number."""
    return "" if anime.episode_count == 1 else f", episode {episode.label}"


def _prefer(streams: Sequence[Stream], max_height: int | None) -> Sequence[Stream]:
    """Put streams above the wanted quality last, starting with the closest one."""
    if max_height is None:
        return streams
    return sorted(streams, key=lambda stream: max((stream.height or 0) - max_height, 0))


def open_title(provider: Provider, anime: Anime, audio: Audio) -> tuple[Anime, list[Episode]]:
    """Return the title as the provider knows it, with its episodes."""
    if anime.provider == provider.name:
        try:
            return anime, provider.episodes(anime, audio)
        except NotFound:
            found = _find(provider, anime)  # its id there may have changed
            if found is None or found.provider_id == anime.provider_id:
                raise  # the id is not the problem
    else:
        found = _find(provider, anime)
        if found is None:
            raise TitleNotFound(f'Could not find "{printable(anime.title)}" on {provider.name}.')
    return found, provider.episodes(found, audio)


def _find(provider: Provider, anime: Anime) -> Anime | None:
    """Look a title up by its names and recognise it by its ids."""
    for title in (anime.title, *anime.alt_titles):
        for candidate in provider.search(title):
            if anime.mal_id is not None and candidate.mal_id is not None:
                same = candidate.mal_id == anime.mal_id
            else:
                same = anime.anilist_id is not None and candidate.anilist_id == anime.anilist_id
            if same:
                return candidate
    return None
