"""The window for the user's Client ID and MyAnimeList account."""

from typing import TYPE_CHECKING

from textual.screen import ModalScreen

if TYPE_CHECKING:
    from anime_cli.tui.app import AnimeApp


class AccountScreen(ModalScreen[None]):
    """Leads through the Client ID and the login, or offers to log out.

    It calls AnimeApp.account_changed() after every change.
    """

    app: "AnimeApp"
    BINDINGS = [("escape", "dismiss", "Back")]
