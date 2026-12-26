"""The full-screen interface."""

from textual.app import App
from textual.signal import Signal

from anime_cli.history import History
from anime_cli.models import Anime, Audio
from anime_cli.providers import Provider
from anime_cli.tui.backend import Backend
from anime_cli.tui.playback import Playback
from anime_cli.tui.settings import Settings


class AnimeApp(App[None]):
    """Holds what all screens share."""

    backend: Backend
    playback: Playback
    settings: Settings
    # The user's titles or the access to MyAnimeList may be different now. Published after the
    # list was loaded, after an episode was played and after the account has changed.
    titles_changed: Signal[None]

    def __init__(self, history: History, provider: Provider) -> None:
        raise NotImplementedError

    def load_list(self) -> None:
        """Fetch the user's MyAnimeList list in the background."""
        raise NotImplementedError

    def account_changed(self) -> None:
        """Start using the Client ID and the login that are saved now, after one has changed."""
        raise NotImplementedError

    def open_title(self, anime: Anime, audio: Audio = Audio.SUB) -> None:
        """Show the screen of a title."""
        raise NotImplementedError
