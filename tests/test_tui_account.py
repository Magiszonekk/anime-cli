"""The account window over a MyAnimeList on this computer, from the Client ID to logging out.

Everything behind the window is the real thing: the Client ID and the login are saved to files,
and the stand-in of test_login.py is asked over HTTP. Only the browser is replaced.
"""

import asyncio
import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

import httpx
import pytest
from fakes import FRIEREN, LENGTH, FakeSite
from test_login import CLIENT_ID, Handler, Site
from textual import events
from tui_fakes import WAIT, screen_text, until, wait_for

from anime_cli import credentials, login, mal
from anime_cli.credentials import client_id_path, load_client_id, write_private
from anime_cli.history import History
from anime_cli.login import is_logged_in, log_out, token_path
from anime_cli.tui import app as tui
from anime_cli.tui.account import AccountScreen
from anime_cli.tui.backend import Access

OTHER_ID = "0" * 32  # MyAnimeList does not know it
TITLE = f"/v2/anime/{FRIEREN.mal_id}"


class MalHandler(Handler):
    """The stand-in for the login, which also has a list and a season, and can be made slow."""

    def do_GET(self):
        site, path = self.server, urlsplit(self.path).path
        if path == "/v2/anime/ranking":  # how a Client ID is checked
            site.checked.append(path)
            site.checking.set()
            site.checks.wait(60)
        if path.startswith("/v2/users/@me") or path == TITLE:
            site.account.wait(60)
            if site.down:
                self.answer(503, {})
                return
        allowed = self.headers["Authorization"] == f"Bearer access-{site.issued}"
        if path == "/v2/users/@me/animelist" and allowed:
            self.answer(200, {"data": [], "paging": {}})
        elif path == TITLE and allowed:  # asked before progress is sent
            listed = {"status": "completed", "num_episodes_watched": 4}
            listed["updated_at"] = "2026-12-20T18:00:00+00:00"
            self.answer(200, {"num_episodes": 4, "my_list_status": listed})
        elif not path.startswith("/v2/anime/season/"):
            super().do_GET()
        elif self.headers["X-MAL-CLIENT-ID"] == CLIENT_ID:
            self.answer(200, {"data": [], "paging": {}})
        else:
            self.answer(400, {"message": "Invalid client id", "error": "bad_request"})

    def do_POST(self):
        self.server.asked_for_tokens.set()
        self.server.exchanges.wait(60)
        super().do_POST()


class MalSite(Site):
    def __init__(self):
        super().__init__()
        self.RequestHandlerClass = MalHandler
        self.checking = threading.Event()
        self.checked = []  # a mark for every check of a Client ID
        self.down = False  # only the part with the account
        # Cleared to make a part of it slow.
        self.checks, self.account, self.exchanges = (threading.Event() for _ in range(3))
        self.release()

    def release(self):
        for slow in (self.checks, self.account, self.exchanges):
            slow.set()

    def point_the_program_here(self, setattr):
        """Make the program ask this server and listen on a free port."""
        with socket.create_server(("127.0.0.1", 0)) as unused:
            self.redirect_port = unused.getsockname()[1]
        url = f"http://127.0.0.1:{self.server_port}"
        setattr(mal, "API", f"{url}/v2/")
        setattr(login, "AUTHORIZE_URL", f"{url}/authorize")
        setattr(login, "TOKEN_URL", f"{url}/token")
        setattr(login, "REDIRECT_URL", f"http://localhost:{self.redirect_port}/callback")
        threading.Thread(target=self.serve_forever, args=(0.02,), daemon=True).start()


class Browser:
    """The browser of this computer. It notes what it is asked to open."""

    def __init__(self):
        self.opened = []

    def open(self, url):
        self.opened.append(url)
        return True


@pytest.fixture
def site(monkeypatch):
    with MalSite() as site:
        site.point_the_program_here(monkeypatch.setattr)
        yield site
        site.release()
        site.shutdown()


@pytest.fixture(autouse=True)
def browser(monkeypatch):
    browser = Browser()
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setattr(login, "_start_browser", browser.open)
    return browser


@pytest.fixture
def history():
    with History() as history:
        yield history


@pytest.fixture
def start(site, history, monkeypatch):
    """Makes the app, once what is saved has been set up."""
    monkeypatch.setattr(tui.AnimeApp, "NOTIFICATION_TIMEOUT", 60.0)  # none runs out mid-test
    apps = []

    def start():
        apps.append(tui.AnimeApp(history, FakeSite()))
        return apps[-1]

    yield start
    site.release()
    for app in apps:
        app.playback.close()
        app.backend.close()


def save_client_id(client_id=CLIENT_ID):
    write_private(client_id_path(), client_id)


def save_login(site, access="access-1"):
    """A login from before. MyAnimeList still accepts it if it is the latest it has given out."""
    site.issued = 1
    token = {"access": access, "refresh": "refresh-1", "renew_at": time.time() + 3600}
    write_private(token_path(), json.dumps(token))


async def open_window(pilot, focused):
    await pilot.press("a")
    await on(pilot, focused)


async def on(pilot, focused):
    """Wait until the widget with this id or class has the focus, which every step sets."""

    def has_focus():
        widget = pilot.app.focused
        return widget is not None and (widget.id == focused or widget.has_class(focused))

    await until(pilot, has_focus, f"the focus on {focused}")


def text_of(app, selector):
    return str(app.screen.query_one(selector).render())


async def paste(pilot, text):
    """Paste like a terminal does it."""
    pilot.app.post_message(events.Paste(text))
    await pilot.pause()


async def log_in_until_the_address(pilot):
    button = pilot.app.screen.query_one("#log-in")
    # For a moment after a press a button takes no other, and the stand-in answers that fast.
    await until(pilot, lambda: not button.has_class("-active"), "the button to be ready")
    await pilot.press("enter")  # on "Log in"
    await on(pilot, "pasted")


def answer_to(app, **answer):
    """The address the browser is sent to by the login that is on the screen."""
    state = dict(parse_qsl(urlsplit(app.screen._address).query))["state"]
    query = "&".join(f"{name}={value}" for name, value in (answer | {"state": state}).items())
    return f"{login.REDIRECT_URL}?{query}"


async def allow(site, app):
    """The user allows access in the browser, which then comes back to this computer."""
    await asyncio.to_thread(httpx.get, app.screen._address, follow_redirects=True)


def port_is_free(port):
    try:
        socket.create_server(("127.0.0.1", port)).close()
    except OSError:
        return False
    return True


def links_on_screen(app):
    """What a terminal can open."""
    strips = app.screen._compositor.render_strips()
    return {segment.style.link for strip in strips for segment in strip if segment.style}


def assert_fits(app):
    """Nothing of the window is outside of the screen, and no button has lost a part of its name."""
    window = app.screen.query_one("AccountScreen > VerticalScroll")
    assert window.max_scroll_y == 0
    for widget in window.query("Static, Input, Button"):
        if all(node.display for node in widget.ancestors_with_self):
            assert window.region.contains_region(widget.region), widget
    shown = screen_text(app)
    for button in window.query("Button"):
        if button.region.area:
            assert str(button.label) in shown


@pytest.mark.anyio
async def test_from_a_client_id_to_the_name_of_the_account(site, start, browser):
    app = start()
    async with app.run_test(size=(80, 24)) as pilot:
        assert app.backend.access is Access.NOTHING
        await open_window(pilot, "client-id")
        await wait_for(pilot, "https://myanimelist.net/apiconfig")
        assert "https://myanimelist.net/apiconfig" in links_on_screen(app)
        assert credentials.PRIVACY in links_on_screen(app)
        assert credentials.PRIVACY in screen_text(app)  # in one piece
        assert f"     {credentials.REDIRECT_URL}\n" in screen_text(app)
        assert_fits(app)

        await paste(pilot, f" {CLIENT_ID}\n")
        await pilot.press("enter")
        await on(pilot, "log-in")

        assert load_client_id() == CLIENT_ID
        assert app.backend.access is Access.PUBLIC  # seasons and descriptions work at once
        assert "This is optional" in screen_text(app)
        assert credentials.PRIVACY in links_on_screen(app)
        assert credentials.PRIVACY in screen_text(app)
        assert browser.opened == []
        assert_fits(app)

        await log_in_until_the_address(pilot)
        await wait_for(pilot, "If none has opened")
        assert browser.opened == [app.screen._address]
        assert "does not load" in text_of(app, "#paste-hint")  # the port is ours
        assert_fits(app)
        await allow(site, app)

        await wait_for(pilot, "Logged in as tester.")
        assert is_logged_in()
        assert app.backend.access is Access.ACCOUNT
        assert_fits(app)
        await pilot.press("enter")  # on "Close", not on "Log out"
        await until(pilot, lambda: not isinstance(app.screen, AccountScreen))
        assert is_logged_in()

        await open_window(pilot, "close")
        await pilot.press("shift+tab", "enter")
        await wait_for(pilot, "Logged out. Your history stays on this computer.")
        assert not is_logged_in()


@pytest.mark.parametrize(
    ("client_id", "message"),
    [
        (OTHER_ID, "MyAnimeList does not accept the Client ID."),
        ("not an id", "A Client ID is made of letters and digits only."),
    ],
)
@pytest.mark.anyio
async def test_a_wrong_client_id_stays_in_the_field(start, client_id, message):
    app = start()
    async with app.run_test(size=(80, 24)) as pilot:
        await open_window(pilot, "client-id")
        await pilot.press("enter")
        await wait_for(pilot, "Paste the Client ID into the field first.")

        await paste(pilot, client_id)
        await pilot.click("#save")
        await wait_for(pilot, message)

        field = app.screen.query_one("#client-id")
        assert field.value == client_id
        assert load_client_id() is None
        assert_fits(app)
        await on(pilot, "client-id")
        await paste(pilot, CLIENT_ID)  # takes the place of the wrong one
        await pilot.press("enter")
        await on(pilot, "log-in")
        assert load_client_id() == CLIENT_ID


@pytest.mark.anyio
async def test_a_client_id_that_cannot_be_checked_stays_in_the_field(start, monkeypatch):
    with socket.create_server(("127.0.0.1", 0)) as unused:
        nobody = unused.getsockname()[1]
    monkeypatch.setattr(mal, "API", f"http://127.0.0.1:{nobody}/v2/")
    app = start()
    async with app.run_test(size=(80, 24)) as pilot:
        await open_window(pilot, "client-id")

        await paste(pilot, CLIENT_ID)
        await pilot.press("enter")
        await wait_for(pilot, "Could not reach MyAnimeList")

        assert app.screen.query_one("#client-id").value == CLIENT_ID
        assert load_client_id() is None


@pytest.mark.anyio
async def test_a_client_id_is_used_also_if_the_window_is_closed_during_its_check(site, start):
    app = start()
    async with app.run_test() as pilot:
        await open_window(pilot, "client-id")
        site.checks.clear()
        await paste(pilot, CLIENT_ID)
        await pilot.press("enter")
        await wait_for(pilot, "Checking with MyAnimeList")

        await pilot.press("escape")
        site.checks.set()

        await until(pilot, lambda: app.backend.access is Access.PUBLIC)
        assert load_client_id() == CLIENT_ID


@pytest.mark.anyio
async def test_the_address_can_be_copied_and_opened_and_has_nothing_beside_it(start):
    save_client_id()
    app = start()
    async with app.run_test(size=(80, 24)) as pilot:
        await open_window(pilot, "log-in")
        await log_in_until_the_address(pilot)
        url = app.screen._address
        await wait_for(pilot, "http://")

        lines = [strip.text for strip in app.screen._compositor.render_strips()]
        first = next(y for y, line in enumerate(lines) if line.startswith("http://"))
        rows = -(-len(url) // 80)
        assert "".join(lines[first : first + rows]).rstrip() == url  # from edge to edge
        links = {
            segment.style.link
            for strip in app.screen._compositor.render_strips()[first : first + rows]
            for segment in strip
            if segment.text.strip()
        }
        assert links == {url}

        await pilot.press("ctrl+y")
        assert app.clipboard == url
        await wait_for(pilot, "Copied.")

        app.copy_to_clipboard("")
        await pilot.click("#copy")
        assert app.clipboard == url
        await on(pilot, "pasted")  # not on the button, where the next paste would be lost


@pytest.mark.anyio
async def test_with_a_browser_on_another_computer_the_address_is_pasted(
    site, start, browser, monkeypatch
):
    monkeypatch.delenv("DISPLAY")
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setattr(sys, "platform", "linux")
    save_client_id()
    app = start()
    async with app.run_test(size=(80, 24)) as pilot:
        await open_window(pilot, "log-in")
        await log_in_until_the_address(pilot)
        await wait_for(pilot, "No browser could be opened here.")
        assert browser.opened == []

        await pilot.press("enter")
        await wait_for(pilot, "Paste the address into the field first.")
        await paste(pilot, "https://myanimelist.net/")
        await pilot.press("enter")
        await wait_for(pilot, "That is not the right address.")
        assert_fits(app)

        # The stand-in has to have seen the question, like MyAnimeList when the page is opened.
        address = answer_to(app, code="the-code", session_state="x" * 900)
        site.question = dict(parse_qsl(urlsplit(app.screen._address).query))
        await paste(pilot, address)  # takes the place of the wrong one
        assert app.screen.query_one("#pasted").value == address
        await pilot.click("#finish")

        await wait_for(pilot, "Logged in as tester.")
        assert browser.opened == []


@pytest.mark.anyio
async def test_a_taken_port_is_said_and_the_address_can_still_be_pasted(site, start, monkeypatch):
    # As long as the real one, which has to fit on the screen with all this. Nobody asks it.
    monkeypatch.setattr(login, "AUTHORIZE_URL", "https://myanimelist.net/v1/oauth2/authorize")
    save_client_id()
    app = start()
    async with app.run_test(size=(80, 24)) as pilot:
        await open_window(pilot, "log-in")
        with socket.create_server(("127.0.0.1", site.redirect_port)):  # another program
            await log_in_until_the_address(pilot)
            await wait_for(pilot, "Port 8765 is in use by another program.")
            assert "whatever the page shows" in text_of(app, "#paste-hint")
            await paste(pilot, "https://myanimelist.net/")
            await pilot.press("enter")
            await wait_for(pilot, "That is not the right address.")
            assert_fits(app)

            site.question = dict(parse_qsl(urlsplit(app.screen._address).query))
            await paste(pilot, answer_to(app, code="the-code"))
            await pilot.press("enter")
            await wait_for(pilot, "Logged in as tester.")


@pytest.mark.anyio
async def test_a_login_that_fails_says_why_and_can_be_tried_again(site, start, monkeypatch):
    save_client_id()
    app = start()
    async with app.run_test(size=(80, 24)) as pilot:
        await open_window(pilot, "log-in")
        with monkeypatch.context() as offline, socket.create_server(("127.0.0.1", 0)) as unused:
            offline.setattr(mal, "API", f"http://127.0.0.1:{unused.getsockname()[1]}/v2/")
            unused.close()  # nobody listens there
            await pilot.press("enter")
            await wait_for(pilot, "Could not reach MyAnimeList")
        await wait_for(pilot, "Try again")

        site.refuses = True
        await log_in_until_the_address(pilot)
        await allow(site, app)

        await wait_for(pilot, "You did not allow access to your list.")
        await wait_for(pilot, "Try again")
        assert_fits(app)
        assert port_is_free(site.redirect_port)

        site.refuses, site.broken = False, True
        await log_in_until_the_address(pilot)
        await allow(site, app)
        await wait_for(pilot, "MyAnimeList did not accept the login (HTTP 503).")

        site.broken = False
        await log_in_until_the_address(pilot)
        await allow(site, app)
        await wait_for(pilot, "Logged in as tester.")


@pytest.mark.parametrize("what", ["the Client ID", "your login"])
@pytest.mark.anyio
async def test_what_cannot_be_saved_is_said(site, start, monkeypatch, what):
    def full_disk(path, text):
        raise OSError("No space left")

    if what == "your login":
        save_client_id()
    monkeypatch.setattr(credentials, "write_private", full_disk)
    monkeypatch.setattr(login, "write_private", full_disk)
    app = start()
    async with app.run_test() as pilot:
        if what == "your login":
            await open_window(pilot, "log-in")
            await log_in_until_the_address(pilot)
            await allow(site, app)
        else:
            await open_window(pilot, "client-id")
            await paste(pilot, CLIENT_ID)
            await pilot.press("enter")

        await wait_for(pilot, f"Could not save {what}: No space left.")


@pytest.mark.anyio
async def test_a_login_that_mal_no_longer_accepts_is_offered_again(site, start, browser):
    save_client_id()
    save_login(site, access="revoked")
    site.refusal = 401
    site.issued = 2  # so the refresh token is no good either
    app = start()
    async with app.run_test(size=(80, 24), notifications=True) as pilot:
        await until(pilot, lambda: app.backend.access is Access.PUBLIC)

        await open_window(pilot, "log-in")

        assert "MyAnimeList no longer accepts your login." in screen_text(app)
        assert browser.opened == []
        await log_in_until_the_address(pilot)
        await allow(site, app)
        await wait_for(pilot, "Logged in as tester.")
        assert app.backend.access is Access.ACCOUNT


@pytest.mark.anyio
async def test_an_open_window_learns_that_the_login_has_run_out(site, start, browser):
    save_client_id()
    save_login(site, access="revoked")
    site.issued = 2
    site.account.clear()
    app = start()
    async with app.run_test() as pilot:
        await open_window(pilot, "close")
        assert "Logged in." in screen_text(app)  # the name comes with the list

        site.account.set()

        await wait_for(pilot, "MyAnimeList no longer accepts your login.")
        await pilot.press("enter")  # meant for "Close" of the step before
        await until(pilot, lambda: not isinstance(app.screen, AccountScreen))
        assert browser.opened == []


@pytest.mark.anyio
async def test_the_name_is_asked_for_again_if_it_could_not_be_had(site, start):
    save_client_id()
    save_login(site)
    site.down = True
    app = start()
    async with app.run_test(notifications=True) as pilot:
        await wait_for(pilot, "HTTP 503")
        site.down = False

        await open_window(pilot, "close")

        await wait_for(pilot, "Logged in as tester.")


@pytest.mark.anyio
async def test_a_saved_client_id_that_mal_refuses_is_asked_for_again(start):
    save_client_id(OTHER_ID)
    app = start()
    async with app.run_test(size=(80, 24)) as pilot:
        with pytest.raises(mal.InvalidClientId):
            await asyncio.to_thread(app.backend.season, 2026, "fall")

        await open_window(pilot, "client-id")

        assert "MyAnimeList refused the saved Client ID." in screen_text(app)
        assert_fits(app)
        await paste(pilot, CLIENT_ID)
        await pilot.press("enter")
        await on(pilot, "log-in")
        assert app.backend.access is Access.PUBLIC


@pytest.mark.anyio
async def test_another_client_id_can_be_entered_while_there_is_no_login(start):
    save_client_id(OTHER_ID)  # which nothing has found out yet
    app = start()
    async with app.run_test(size=(80, 24)) as pilot:
        await open_window(pilot, "log-in")
        await pilot.press("enter")
        await on(pilot, "client-id")  # trying again with this one would not help
        assert "MyAnimeList does not accept the Client ID." in screen_text(app)

        await pilot.press("escape")
        await open_window(pilot, "log-in")
        await pilot.click("#other-id")
        await on(pilot, "client-id")
        await paste(pilot, CLIENT_ID)
        await pilot.press("enter")

        await on(pilot, "log-in")
        assert load_client_id() == CLIENT_ID


@pytest.mark.anyio
async def test_logging_out_keeps_the_history_and_does_not_wait_for_mal(site, history, start):
    save_client_id()
    save_login(site)
    app = start()
    async with app.run_test(size=(80, 24)) as pilot:
        history.record(FRIEREN, 1, LENGTH, LENGTH)
        await open_window(pilot, "close")
        await wait_for(pilot, "Logged in as tester.")
        site.account.clear()  # MyAnimeList does not answer any more
        app.account_changed()

        await pilot.click("#log-out")

        await wait_for(pilot, "Logged out. Your history stays on this computer.")
        assert not is_logged_in()
        assert app.backend.access is Access.PUBLIC
        assert app.backend.user_name is None
        assert [title.anime.title for title in app.backend.titles()] == ["Frieren"]
        await pilot.press("enter")  # a second press must not start a new login
        await until(pilot, lambda: not isinstance(app.screen, AccountScreen))


@pytest.mark.parametrize("leave", ["escape", "cancel"])
@pytest.mark.anyio
async def test_giving_up_a_login_frees_its_port_for_the_next(site, start, leave):
    save_client_id()
    app = start()
    async with app.run_test(size=(80, 24)) as pilot:
        await open_window(pilot, "log-in")
        await log_in_until_the_address(pilot)
        assert not port_is_free(site.redirect_port)

        if leave == "escape":
            await pilot.press("escape")
            await until(pilot, lambda: not isinstance(app.screen, AccountScreen))
        else:
            await pilot.click("#cancel")
            await on(pilot, "close")  # not "Log in", a second enter would start one again

        assert port_is_free(site.redirect_port)
        assert not is_logged_in()
        if leave == "escape":
            await open_window(pilot, "log-in")
        else:
            app.screen.query_one("#log-in").focus()
        await log_in_until_the_address(pilot)
        await allow(site, app)
        await wait_for(pilot, "Logged in as tester.")


@pytest.mark.anyio
async def test_a_login_that_is_closed_while_it_gets_the_tokens_is_not_saved(
    site, start, monkeypatch
):
    ended = []
    wait = login.LoginAttempt.wait

    def waiting(attempt):
        ended.append(wait(attempt))
        return ended[-1]

    monkeypatch.setattr(login.LoginAttempt, "wait", waiting)
    save_client_id()
    app = start()
    async with app.run_test() as pilot:
        await open_window(pilot, "log-in")
        await log_in_until_the_address(pilot)
        site.exchanges.clear()
        await allow(site, app)
        assert await asyncio.to_thread(site.asked_for_tokens.wait, WAIT)

        await pilot.press("escape")

        # It has given up without waiting for the tokens, so it cannot save them any more.
        await until(pilot, lambda: ended == [False])
        site.exchanges.set()
        assert not is_logged_in()
        assert app.backend.access is Access.PUBLIC


@pytest.mark.anyio
async def test_an_attempt_that_is_ready_after_the_window_has_closed_is_closed(
    site, start, browser, monkeypatch
):
    closed = threading.Event()
    close = login.LoginAttempt.close
    monkeypatch.setattr(login.LoginAttempt, "close", lambda attempt: (close(attempt), closed.set()))
    save_client_id()
    app = start()
    async with app.run_test() as pilot:
        await open_window(pilot, "log-in")
        site.checks.clear()
        await pilot.press("enter")
        await wait_for(pilot, "Connecting to MyAnimeList")

        await pilot.press("escape")
        site.checks.set()

        await until(pilot, closed.is_set)
        assert port_is_free(site.redirect_port)
        assert browser.opened == []


@pytest.mark.anyio
async def test_a_login_given_up_while_connecting_leaves_the_port_to_the_next(
    site, start, monkeypatch
):
    made, next_one_made = [], threading.Event()
    make = login.LoginAttempt.__init__

    def make_and_dawdle(attempt, client_id):
        make(attempt, client_id)
        made.append(attempt)
        if len(made) > 1:
            next_one_made.set()
        else:
            # It has the port now. Give the next one time to find that out, which it cannot
            # do while it waits for its turn.
            next_one_made.wait(1)

    monkeypatch.setattr(login.LoginAttempt, "__init__", make_and_dawdle)
    save_client_id()
    app = start()
    async with app.run_test() as pilot:
        await open_window(pilot, "log-in")
        await pilot.press("enter")
        await until(pilot, lambda: made, "the first attempt")
        await pilot.press("escape")

        await open_window(pilot, "log-in")
        await log_in_until_the_address(pilot)

        assert "in use" not in text_of(app, "#paste-hint")
        await allow(site, app)
        await wait_for(pilot, "Logged in as tester.")


@pytest.mark.anyio
async def test_the_window_stays_usable_while_a_login_waits_for_the_one_before(site, start):
    save_client_id()
    app = start()
    async with app.run_test() as pilot:
        await open_window(pilot, "log-in")
        site.checks.clear()  # MyAnimeList stalls
        await pilot.press("enter")
        await until(pilot, site.checking.is_set, "the check")
        for _ in range(3):  # it takes too long: give up and try again
            await pilot.press("escape")
            await open_window(pilot, "log-in")
            await pilot.press("enter")
            await wait_for(pilot, "Connecting to MyAnimeList")

        site.checks.set()

        await on(pilot, "pasted")
        assert len(site.checked) == 2  # the first one, and the one that is still wanted


@pytest.mark.anyio
async def test_a_second_enter_does_not_cancel_a_login_that_is_starting(site, start):
    save_client_id()
    app = start()
    async with app.run_test() as pilot:
        await open_window(pilot, "log-in")
        site.checks.clear()
        await pilot.press("enter")
        await wait_for(pilot, "Connecting to MyAnimeList")

        await pilot.press("enter")
        site.checks.set()

        await on(pilot, "pasted")


@pytest.mark.anyio
async def test_the_keys_of_the_app_are_text_in_the_fields(start):
    app = start()
    async with app.run_test() as pilot:
        await open_window(pilot, "client-id")
        await pilot.press("x", "a", "question_mark", "q")
        assert app.screen.query_one("#client-id").value == "xa?q"

        await pilot.press("escape")
        save_client_id()
        app.account_changed()
        await open_window(pilot, "log-in")
        await log_in_until_the_address(pilot)
        await pilot.press("x", "a", "question_mark", "q")

        assert app.screen.query_one("#pasted").value == "xa?q"
        assert app.is_running and isinstance(app.screen, AccountScreen)


@pytest.mark.anyio
async def test_a_login_from_another_terminal_is_there_when_the_window_opens(site, start):
    save_client_id()
    app = start()
    async with app.run_test(size=(80, 24)) as pilot:
        save_login(site)  # `anime login` in another terminal

        await open_window(pilot, "close")

        await wait_for(pilot, "Logged in as tester.")
        assert "no longer accepts" not in screen_text(app)


@pytest.mark.anyio
async def test_a_logout_from_another_terminal_is_there_when_the_window_opens(site, start):
    save_client_id()
    save_login(site)
    app = start()
    async with app.run_test(size=(80, 24)) as pilot:
        await until(pilot, lambda: app.backend.user_name == "tester")
        log_out()  # `anime logout`

        await open_window(pilot, "log-in")

        assert "no longer accepts" not in screen_text(app)
        assert app.backend.access is Access.PUBLIC


@pytest.mark.anyio
async def test_a_client_id_from_another_terminal_is_there_when_the_window_opens(start):
    app = start()
    async with app.run_test(size=(80, 24)) as pilot:
        save_client_id()  # `anime season` has asked for it

        await open_window(pilot, "log-in")

        assert "refused" not in screen_text(app)
        assert app.backend.access is Access.PUBLIC


@pytest.mark.parametrize("button", ["log-in", "other-id", "cancel"])
@pytest.mark.anyio
async def test_a_button_pressed_after_a_login_elsewhere_shows_the_account(
    site, start, browser, button
):
    save_client_id()
    app = start()
    async with app.run_test(size=(80, 24)) as pilot:
        await open_window(pilot, "log-in")
        if button == "cancel":
            await log_in_until_the_address(pilot)
            await until(pilot, lambda: browser.opened)
        opened = list(browser.opened)
        save_login(site)  # `anime login` in another terminal, while the window stays open

        await pilot.click(f"#{button}")

        await wait_for(pilot, "Logged in as tester.")
        assert browser.opened == opened  # nothing more to allow


@pytest.mark.anyio
async def test_save_after_the_client_id_was_entered_elsewhere_goes_on(start, browser):
    app = start()
    async with app.run_test(size=(80, 24)) as pilot:
        await open_window(pilot, "client-id")
        save_client_id()  # in another terminal, while the window stays open

        await pilot.press("enter")  # with the field still empty

        await on(pilot, "close")  # not "Log in", a second enter would start one
        assert "This is optional" in screen_text(app)
        assert browser.opened == []


@pytest.mark.anyio
async def test_a_change_of_the_account_moves_the_window_once_and_the_name_follows(
    site, start, monkeypatch
):
    steps = []
    show = AccountScreen._show_step

    def show_and_note(screen, step, *focus):
        steps.append(step)
        show(screen, step, *focus)

    monkeypatch.setattr(AccountScreen, "_show_step", show_and_note)
    wait = login.LoginAttempt.wait

    def then_slow(attempt):
        saved = wait(attempt)  # which asks for the name before it saves
        site.account.clear()  # from now on the name and the list are slow
        return saved

    monkeypatch.setattr(login.LoginAttempt, "wait", then_slow)
    app = start()
    async with app.run_test(size=(80, 24)) as pilot:
        await open_window(pilot, "client-id")
        await paste(pilot, CLIENT_ID)
        await pilot.press("enter")
        await on(pilot, "log-in")
        await log_in_until_the_address(pilot)
        await allow(site, app)
        await on(pilot, "close")
        await pilot.pause()  # the first news of the new account is in
        assert "Logged in." in screen_text(app)
        site.account.set()
        await wait_for(pilot, "Logged in as tester.")

        await pilot.click("#log-out")
        await wait_for(pilot, "Logged out.")
        await pilot.press("escape")
        save_login(site)  # `anime login` in another terminal
        await open_window(pilot, "close")
        await wait_for(pilot, "Logged in as tester.")

        assert steps == ["client", "offer", "login", "account", "offer", "account"]


# Quits while MyAnimeList keeps it waiting, and notes when it was told to.
PROGRAM = """
import asyncio, os, sys, threading, time
from pathlib import Path

sys.path.insert(0, sys.argv[1])
import httpx
from fakes import FakeSite
from test_tui_account import CLIENT_ID, MalSite, save_client_id

from anime_cli import login
from anime_cli.history import History
from anime_cli.tui import app as tui

hangs_at = sys.argv[2]
site = MalSite()
site.point_the_program_here(setattr)
browsed = threading.Event()
if hangs_at in ("check", "queued"):
    site.checks.clear()
site.exchanges.clear()
hung = {"answer": browsed, "tokens": site.asked_for_tokens}.get(hangs_at, site.checking)

def browse(url):
    browsed.set()
    if hangs_at == "tokens":  # in the other cases the user never answers
        threading.Thread(target=httpx.get, args=(url,), kwargs={"follow_redirects": True},
                         daemon=True).start()
    return True

os.environ["DISPLAY"] = ":0"
login._start_browser = browse
save_client_id(CLIENT_ID)


async def log_in(pilot):
    await pilot.press("a")
    while getattr(pilot.app.focused, "id", None) != "log-in":
        await pilot.pause(0.01)
    await pilot.press("enter")

async def quit_while_it_hangs(pilot):
    await log_in(pilot)
    while not hung.is_set():
        await pilot.pause(0.01)
    if hangs_at == "queued":  # a second attempt waits for the first one
        await pilot.press("escape")
        await log_in(pilot)
    Path(sys.argv[3]).write_text(str(time.time()))
    await pilot.press("ctrl+q")


run = tui.AnimeApp.run
tui.AnimeApp.run = lambda app: run(app, headless=True, auto_pilot=quit_while_it_hangs)
tui.default_provider = FakeSite
sys.exit(tui.run(History()))
"""


@pytest.mark.parametrize("hangs_at", ["check", "queued", "answer", "tokens"])
def test_quitting_does_not_wait_for_a_login(tmp_path, hangs_at):
    program = tmp_path / "program.py"
    program.write_text(PROGRAM)
    told = tmp_path / "told"
    package = str(Path(tui.__file__).parents[2])
    path = os.pathsep.join(filter(None, [package, os.environ.get("PYTHONPATH")]))

    result = subprocess.run(
        [sys.executable, str(program), str(Path(__file__).parent), hangs_at, str(told)],
        capture_output=True,
        text=True,
        timeout=50,
        env={**os.environ, "PYTHONPATH": path},
    )
    ended = time.time()

    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    assert ended - float(told.read_text()) < 10  # requests give up only after 15 seconds
