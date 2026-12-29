"""The window for the user's Client ID and MyAnimeList account.

It shows one step at a time: the form for a Client ID, the offer to log in, the login, or the
account. Which one comes first follows from Backend.access.

It is as wide as the screen and has no sides: whatever stood beside the address of the login
page would be selected along with it.
"""

import re
import threading
from collections.abc import Callable
from functools import partial
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.content import Content
from textual.screen import ModalScreen
from textual.style import Style
from textual.widgets import Button, Input, Static

from anime_cli.credentials import (
    INSTRUCTIONS,
    PRIVACY,
    REDIRECT_URL,
    load_client_id,
    save_client_id,
)
from anime_cli.login import LoginAttempt, is_logged_in, log_out
from anime_cli.mal import InvalidClientId, MalError
from anime_cli.text import printable
from anime_cli.tui import background
from anime_cli.tui.backend import Access

if TYPE_CHECKING:
    from anime_cli.tui.app import AnimeApp

WHY = "Seasons, descriptions and your own list come from MyAnimeList."
OFFER = (
    "With your account, what you watch here goes on your MyAnimeList list, and the tabs New "
    "and Lists work. This is optional: seasons and descriptions work without it.\n\n"
    f"By logging in you agree to the privacy policy of anime-cli:\n{PRIVACY}"
)


PASTE = "If the page after that does not load, copy its address and paste it here:"
# Nothing of ours gets the answer then, and that page can be anything.
PORT_TAKEN = (
    f"Port {urlsplit(REDIRECT_URL).port} is in use by another program. After you allow access, "
    "copy the address your browser ends up at, whatever the page shows, and paste it here:"
)
WRONG_ADDRESS = (
    "That is not the right address. Open the address above, allow access and paste where "
    f"your browser ends up. It starts with {REDIRECT_URL}"
)


class _Attempt:
    """A login attempt that one thread makes and another can give up at any time."""

    # One is made at a time. One that has been given up still listens for a moment after its
    # check, and to the next one the port would look taken.
    _making = threading.Lock()

    def __init__(self) -> None:
        self.login: LoginAttempt | None = None  # once it is made
        self._given_up = False
        self._lock = threading.Lock()

    def make(self, client_id: str) -> LoginAttempt | None:
        """Make the attempt. Blocks. Returns None if it was given up meanwhile."""
        with self._making:
            if self._given_up:  # while it waited for its turn, nothing is left to ask
                return None
            login = LoginAttempt(client_id)
            with self._lock:
                if self._given_up:
                    login.close()  # nobody else will hear of it, and it would keep the port
                    return None
                self.login = login
            return login

    def give_up(self) -> None:
        """Close the attempt, now or as soon as it is made.

        This waits a moment for its server, never for the network, and then the port is free.
        """
        with self._lock:
            self._given_up = True
            if self.login is not None:
                self.login.close()


class AccountScreen(ModalScreen[None]):
    """Leads through the Client ID and the login, or offers to log out.

    It calls AnimeApp.account_changed() after every change.
    """

    app: "AnimeApp"
    AUTO_FOCUS = ""  # each step focuses what it is about
    BINDINGS = [
        Binding("escape", "close", "Close"),
        Binding("ctrl+y", "copy_address", "Copy the address"),
    ]
    CSS = """
    AccountScreen {
        align: center middle;
    }
    AccountScreen > VerticalScroll {
        height: auto;
        max-height: 100%;
        background: $surface;
        border-top: solid $primary;
        border-bottom: solid $primary;
        border-title-color: $text-primary;
        border-subtitle-color: $foreground;
        &:ansi { background: $background; }
    }
    AccountScreen .step, AccountScreen #answer { height: auto; }
    AccountScreen .text {
        max-width: 100;
        padding: 0 1;
    }
    AccountScreen .spaced { margin-top: 1; }
    AccountScreen .message {
        padding: 0 1;
        margin-top: 1;
        &.-error { color: $text-error; }
    }
    AccountScreen #paste-hint.-warning { color: $text-warning; }
    AccountScreen #address {
        margin-top: 1;
        color: $text-primary;
    }
    AccountScreen .field {
        height: 1;
        padding: 0 1;
        margin-top: 1;
        & > Static { width: 2; color: $primary; }
        & > Input {
            width: 1fr;
            background: $background;
        }
        & > Input:ansi > .input--selection {  /* the theme's is hard to read */
            background: ansi_default;
            color: ansi_default;
            text-style: reverse;
        }
    }
    AccountScreen .buttons {
        height: auto;
        padding: 0 1;
        margin-top: 1;
        & > Static { width: 1fr; }
    }
    AccountScreen Button {
        min-width: 8;
        margin-right: 2;
        background: $primary-muted;
        color: $foreground;
        text-style: bold;
        &:ansi {
            background: $background;
            text-style: bold underline;
        }
        &:hover { text-style: bold underline; }
        &:focus {
            background: $block-cursor-background;
            background-tint: transparent;
            color: $block-cursor-foreground;
            text-style: bold;
        }
    }
    """

    def __init__(self) -> None:
        super().__init__()
        self._access: Access | None = None  # as it was when the current step was chosen
        self._attempt: _Attempt | None = None  # the login that is running
        self._checking = False  # whether a Client ID is being checked

    def compose(self) -> ComposeResult:
        with VerticalScroll(can_focus=False):
            with Vertical(id="client", classes="step"):
                yield Static(WHY, classes="text")
                yield Static(_instructions(), classes="text spaced")
                yield _field(Input(placeholder="Client ID", id="client-id", compact=True))
                yield Static(id="client-message", classes="message", markup=False)
                with Horizontal(classes="buttons"):
                    yield Button("Save", id="save", compact=True)
                    yield Button("Close", classes="close", compact=True)
            with Vertical(id="offer", classes="step"):
                yield Static(_linked(OFFER), classes="text")
                yield Static(id="offer-message", classes="message", markup=False)
                with Horizontal(classes="buttons"):
                    yield Button("Log in", id="log-in", compact=True)
                    yield Button("Other Client ID", id="other-id", compact=True)
                    yield Button("Close", classes="close", compact=True)
            with Vertical(id="login", classes="step"):
                yield Static(id="login-text", classes="text", markup=False)
                with Vertical(id="answer"):
                    yield Static(id="address", markup=False)
                    with Horizontal(classes="buttons"):
                        yield Button("Copy address (ctrl+y)", id="copy", compact=True)
                        yield Static(id="copied", markup=False)
                    yield Static(id="paste-hint", classes="text spaced", markup=False)
                    yield _field(Input(id="pasted", compact=True))
                    yield Static(id="login-message", classes="message", markup=False)
                with Horizontal(classes="buttons"):
                    yield Button("Finish login", id="finish", compact=True)
                    yield Button("Cancel", id="cancel", compact=True)
            with Vertical(id="account", classes="step"):
                yield Static(id="who", classes="text", markup=False)
                yield Static(id="account-message", classes="message", markup=False)
                with Horizontal(classes="buttons"):
                    yield Button("Log out", id="log-out", compact=True)
                    yield Button("Close", classes="close", compact=True)

    def on_mount(self) -> None:
        window = self.query_one(VerticalScroll)
        window.border_title = "MyAnimeList account"
        window.border_subtitle = "esc to close"
        self.app.titles_changed.subscribe(self, self._titles_changed)
        self._take_over()  # before anything is said about it
        self._show_access()

    def on_unmount(self) -> None:
        self._give_up()  # also when the program ends

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        return action != "copy_address" or self._address is not None

    def action_close(self) -> None:
        self._give_up()
        self.dismiss()

    def action_copy_address(self) -> None:
        if self._address is not None:
            self.app.copy_to_clipboard(self._address)
            self._say("#copied", "Copied. If pasting fails, hold shift and select it.")
            self.query_one("#pasted").focus()  # where the next paste is meant to go

    def on_button_pressed(self, event: Button.Pressed) -> None:
        match event.button.id:
            case "save":
                self._save_client_id()
            case "other-id":
                self._take_over()
                if self.app.backend.access is Access.ACCOUNT:
                    self._show_access()  # another terminal has logged in
                else:
                    self._ask_for_client_id()
            case "log-in":
                self._log_in()
            case "copy":
                self.action_copy_address()
            case "finish":
                self._paste()
            case "cancel":
                self._give_up()
                self._take_over()
                self._show_access()
                self._hold_back_login()
            case "log-out":
                self._log_out()
            case None:  # the buttons that close
                self.action_close()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "client-id":
            self._save_client_id()
        else:
            self._paste()

    @property
    def _address(self) -> str | None:
        """The page of the login that is running, None until it is known."""
        login = self._attempt and self._attempt.login
        return login.url if login else None

    # The steps

    def _take_over(self) -> None:
        """Start using what another program, like anime login, has saved meanwhile."""
        if self.app.backend.outdated:
            self.app.account_changed()

    def _show_access(self, note: str = "") -> None:
        """Show what comes next for the access there is, with a note on what has happened."""
        self._access = self.app.backend.access
        if self._access is Access.NOTHING:
            refused = load_client_id() is not None
            message = "MyAnimeList refused the saved Client ID." if refused else note
            self._ask_for_client_id(message, error=refused)
        elif self._access is Access.PUBLIC:
            expired = is_logged_in()  # there is a login, it just does not work
            message = "MyAnimeList no longer accepts your login." if expired else note
            self._offer_login(message, error=expired)
        else:
            if self.app.backend.user_name is None:
                self.app.load_list()  # the name comes with it, also after a failed load
            self._show_name()
            self._say("#account-message", note)
            self._show_step("account", "#account .close")  # not to log out by chance

    def _ask_for_client_id(self, message: str = "", error: bool = False) -> None:
        self._say("#client-message", message, error)
        self._show_step("client", "#client-id")

    def _offer_login(self, message: str = "", error: bool = False, button: str = "Log in") -> None:
        log_in = self.query_one("#log-in", Button)
        log_in.label = button
        log_in.refresh(layout=True)  # a new label alone keeps the old width
        self._say("#offer-message", message, error)
        self._show_step("offer", "#log-in")

    def _show_step(self, name: str, focus: str = "") -> None:
        for step in self.query(".step"):
            step.display = step.id == name
        if focus:
            self.query_one(focus).focus()
        else:
            self.set_focus(None)

    def _show_name(self) -> None:
        name = self.app.backend.user_name  # None until the list has come
        text = f"Logged in as {printable(name)}." if name else "Logged in."
        self.query_one("#who", Static).update(text)

    def _try_again(self, selector: str) -> None:
        """Go back to a field, with its text selected so that the next paste replaces it."""
        field = self.query_one(selector, Input)
        field.focus()
        field.select_all()

    def _say(self, selector: str, text: str, error: bool = False) -> None:
        """Fill in a line of text, which takes no space while there is nothing to say."""
        line = self.query_one(selector, Static)
        line.update(text)
        line.display = bool(text)
        line.set_class(error, "-error")

    def _titles_changed(self, _: None) -> None:
        if self._attempt is not None:
            return  # the login says itself how it ends
        if self.app.backend.access is self._access:
            self._show_name()
            return
        self._show_access()
        self._hold_back_login()  # an enter meant for the step before must not start one

    # The Client ID

    def _save_client_id(self) -> None:
        if self._checking:
            return
        value = self.query_one("#client-id", Input).value
        if not value.strip():
            if self.app.backend.outdated:  # it has been entered in another terminal
                self.app.account_changed()
                self._show_access()
                self._hold_back_login()
            else:
                self._say("#client-message", "Paste the Client ID into the field first.")
                self.query_one("#client-id").focus()
            return
        self._checking = True
        self._say("#client-message", "Checking with MyAnimeList…")
        # The job is the app's, so that an ID that gets saved is used also if the window is
        # closed by then.
        work = partial(_saving, "the Client ID", partial(save_client_id, value))
        background.run(self.app, work, self._client_id_saved, self._client_id_failed)

    def _client_id_saved(self, _: None) -> None:
        self._checking = False
        self.app.account_changed()
        if self in self.app.screen_stack:
            self.query_one("#client-id", Input).clear()
            self._show_access("Client ID saved. Seasons and descriptions work now.")

    def _client_id_failed(self, error: Exception) -> None:
        self._checking = False
        if self in self.app.screen_stack:
            self._say("#client-message", printable(str(error)), error=True)
            self._try_again("#client-id")

    # The login

    def _log_in(self) -> None:
        self._take_over()
        if self.app.backend.access is Access.ACCOUNT:
            self._show_access()  # another terminal has logged in, nothing is left to do
            return
        client_id = load_client_id()
        if client_id is None:  # removed meanwhile
            self._ask_for_client_id()
            return
        self._attempt = attempt = _Attempt()
        self._say("#login-text", "Connecting to MyAnimeList…")
        self.query_one("#answer").display = False
        self.query_one("#finish").display = False
        self._show_step("login")  # nothing focused, or a second enter would cancel it
        background.run(
            self,
            partial(attempt.make, client_id),
            partial(self._login_made, attempt),
            partial(self._login_failed, attempt),
        )

    def _login_made(self, attempt: _Attempt, login: LoginAttempt | None) -> None:
        if attempt is not self._attempt or login is None:
            return
        self._say("#login-text", "Allow access to your list on this page:")
        self.query_one("#address", Static).update(Content.styled(login.url, Style(link=login.url)))
        hint = self.query_one("#paste-hint", Static)
        hint.update(PASTE if login.listening else PORT_TAKEN)
        hint.set_class(not login.listening, "-warning")
        self._say("#copied", "")
        self._say("#login-message", "")
        self.query_one("#pasted", Input).clear()
        self.query_one("#answer").display = True
        self.query_one("#finish").display = True
        self.query_one("#pasted").focus()
        # The job is the app's, so that a login that gets saved is used also if the window is
        # closed by then.
        background.run(
            self.app,
            partial(_saving, "your login", login.wait),
            partial(self._login_ended, attempt),
            partial(self._login_failed, attempt),
        )
        background.run(self, login.open_browser, partial(self._browser_tried, attempt))

    def _browser_tried(self, attempt: _Attempt, opened: bool) -> None:
        if attempt is not self._attempt:
            return
        if opened:  # which does not prove that there is a window to be seen
            text = "Allow access in your browser. If none has opened, open this address:"
        else:
            text = "No browser could be opened here. Open this address in any browser:"
        self._say("#login-text", text)

    def _paste(self) -> None:
        login = self._attempt and self._attempt.login
        if login is None:
            return
        address = self.query_one("#pasted", Input).value
        if not address.strip():
            self._say("#login-message", "Paste the address into the field first.")
            self.query_one("#pasted").focus()
        elif login.paste(address):
            self._say("#login-message", "Logging in…")
        else:
            self._say("#login-message", WRONG_ADDRESS, error=True)
            self._try_again("#pasted")

    def _login_ended(self, attempt: _Attempt, saved: bool) -> None:
        if not saved:
            return  # it was given up
        self.app.account_changed()
        if attempt is self._attempt:
            self._attempt = None
            self._show_access()

    def _login_failed(self, attempt: _Attempt, error: Exception) -> None:
        if attempt is not self._attempt:
            return
        self._give_up()
        message = printable(str(error))
        if isinstance(error, InvalidClientId):  # trying again would not help
            self._ask_for_client_id(message, error=True)
        else:
            self._offer_login(message, error=True, button="Try again")

    def _give_up(self) -> None:
        """Stop the login that is running, if there is one."""
        attempt, self._attempt = self._attempt, None
        if attempt is not None:
            attempt.give_up()

    def _log_out(self) -> None:
        try:
            log_out()  # only removes the file
        except OSError as error:
            self._say("#account-message", f"Could not log out: {error}.", error=True)
            return
        self.app.account_changed()
        self._show_access("Logged out. Your history stays on this computer.")
        self._hold_back_login()  # a second enter must not start one

    def _hold_back_login(self) -> None:
        """Keep the focus off "Log in" where the user has not asked for that step."""
        if self._access is Access.PUBLIC:
            self.query_one("#offer .close").focus()


def _saving[T](what: str, work: Callable[[], T]) -> T:
    """Do work that writes a file of ours, and say it in words if that cannot be done."""
    try:
        return work()
    except OSError as error:
        raise MalError(f"Could not save {what}: {error}.") from error


def _field(field: Input) -> Horizontal:
    """An input with a sign in front, which shows where to type also without colours."""
    return Horizontal(Static(">"), field, classes="field")


def _instructions() -> Content:
    """The steps to get a Client ID as the terminal prints them, with the pages as links."""
    # On a line of its own the redirect address is never broken, and is easy to select.
    return _linked(INSTRUCTIONS.rstrip().replace(f" {REDIRECT_URL}", f"\n     {REDIRECT_URL}"))


def _linked(text: str) -> Content:
    """The text with its pages as links. The redirect address is no page, it has no https."""
    content = Content(text)
    for page in re.finditer(r"https://\S+", text):
        content = content.stylize(Style(link=page[0]), *page.span())
    return content
