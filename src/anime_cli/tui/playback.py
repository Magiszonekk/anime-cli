"""Plays episodes while the interface goes on, and the bar that shows it on every screen."""

from dataclasses import dataclass

from textual.app import App
from textual.signal import Signal
from textual.widget import Widget

from anime_cli.history import Progress
from anime_cli.models import Anime, Audio, Episode, Stream
from anime_cli.session import Session
from anime_cli.tui.backend import Backend
from anime_cli.tui.settings import Settings


@dataclass(frozen=True, slots=True)
class Playing:
    """What is being played, or looked up to be played."""

    anime: Anime
    episode: Episode | None = None  # None while the title is being looked up
    stream: Stream | None = None  # None while its streams are being looked up
    position: float | None = None  # None until there is a picture
    duration: float | None = None
    paused: bool = False


@dataclass(frozen=True, slots=True)
class Ended:
    """An episode that has just stopped playing. Its progress is already saved."""

    anime: Anime  # as the video site knows it, so provider_id tells whose episode it was
    episode: Episode
    progress: Progress | None  # None when it was closed too early to be remembered


class Playback:
    """Plays one episode at a time, in a thread of its own.

    The methods are for the interface's thread, and the signals are published there. Only close()
    blocks. What goes wrong is shown to the user as a notification.
    """

    changed: Signal[Playing | None]  # a few times per second, None when nothing plays any more
    ended: Signal[Ended]

    def __init__(self, app: App[None], backend: Backend, settings: Settings) -> None:
        raise NotImplementedError

    @property
    def playing(self) -> Playing | None:
        raise NotImplementedError

    def play(self, session: Session, episode: Episode) -> None:
        """Play an episode from where it was left. Closes the one that is playing now."""
        raise NotImplementedError

    def play_next(self, anime: Anime, audio: Audio) -> None:
        """Look a title up and play what ``anime continue`` would play."""
        raise NotImplementedError

    def stop(self) -> None:
        """Close the player, or give up looking for something to play."""
        raise NotImplementedError

    def close(self) -> None:
        """Close the player and wait until its position is saved, but never for the network."""
        raise NotImplementedError


class PlaybackBar(Widget):
    """One line about what is playing. It takes no space when there is nothing."""
