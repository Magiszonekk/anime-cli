"""The main screen: the user's titles, seasons, lists and the search."""

from textual.app import ComposeResult
from textual.screen import Screen
from textual.widgets import Footer

from anime_cli.tui.playback import PlaybackBar


class HomeScreen(Screen[None]):
    def compose(self) -> ComposeResult:
        yield PlaybackBar()
        yield Footer()
