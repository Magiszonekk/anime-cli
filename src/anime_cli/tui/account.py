"""The window for the user's Client ID and MyAnimeList account."""

from textual.screen import ModalScreen


class AccountScreen(ModalScreen[None]):
    """Leads through the Client ID and the login, or offers to log out.

    It calls AnimeApp.account_changed() after every change.
    """

    BINDINGS = [("escape", "dismiss", "Back")]
