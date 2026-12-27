"""The main screen: the user's titles, seasons, lists and the search."""

from typing import TYPE_CHECKING

from textual.app import ComposeResult
from textual.screen import Screen
from textual.widgets import Footer

from anime_cli.tui.playback import PlaybackBar

if TYPE_CHECKING:
    from anime_cli.tui.app import AnimeApp


class HomeScreen(Screen[None]):
    app: "AnimeApp"

    def compose(self) -> ComposeResult:
        yield PlaybackBar()
        yield Footer()
