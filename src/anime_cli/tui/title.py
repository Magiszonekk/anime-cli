"""The screen of one title with its episodes."""

from typing import TYPE_CHECKING

from textual.app import ComposeResult
from textual.screen import Screen
from textual.widgets import Footer

from anime_cli.models import Anime, Audio
from anime_cli.tui.playback import PlaybackBar

if TYPE_CHECKING:
    from anime_cli.tui.app import AnimeApp


class TitleScreen(Screen[None]):
    app: "AnimeApp"

    def __init__(self, anime: Anime, audio: Audio = Audio.SUB) -> None:
        super().__init__()
        self.anime = anime
        self.audio = audio

    def compose(self) -> ComposeResult:
        yield PlaybackBar()
        yield Footer()
