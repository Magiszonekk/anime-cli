"""Logging in to MyAnimeList, which lets the program read and change the user's list.

This is OAuth 2.0 with PKCE: https://myanimelist.net/apiconfig/references/authorization
"""

import json
import os
import secrets
import select
import subprocess
import sys
import threading
import time
from collections.abc import Generator
from concurrent.futures import Future
from dataclasses import asdict, dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Self
from urllib.parse import parse_qsl, urlencode, urlsplit

import httpx
from platformdirs import user_data_path

from anime_cli.credentials import REDIRECT_URL, get_client_id, write_private
from anime_cli.mal import USER_AGENT, LoginRequired, MalError, MyAnimeList

AUTHORIZE_URL = "https://myanimelist.net/v1/oauth2/authorize"
TOKEN_URL = "https://myanimelist.net/v1/oauth2/token"
# A login can be renewed for a month, and every renewal starts a new month. Doing it on each day
# of use means that only a break of a month needs a new login.
RENEW_AFTER = 24 * 60 * 60  # seconds
_BROWSER_TIMEOUT = 1.0  # seconds, open_browser() does not wait longer than this
_TEXT_BROWSERS = ("elinks", "links", "links2", "lynx", "w3m", "www-browser")
# What xdg-open tries when BROWSER is not set, without the text browsers at the end of its list.
_GRAPHICAL_BROWSERS = (
    "x-www-browser:firefox:iceweasel:seamonkey:mozilla:epiphany:konqueror"
    ":chromium:chromium-browser:google-chrome"
)
# Runs in a process of its own, because what webbrowser starts inherits the terminal.
_OPENER = """
import os, signal, sys, webbrowser
signal.alarm(10)  # it may be waiting for the browser itself, which lives on without it
try:
    webbrowser.get()  # reads BROWSER, what is set after this is only seen by xdg-open
except webbrowser.Error:
    sys.exit(1)
os.environ.setdefault("BROWSER", sys.argv[2])
if not webbrowser.open(sys.argv[1]):
    sys.exit(1)
try:
    sys.exit(1 if os.wait()[1] else 0)  # it can say yes before xdg-open or gio has failed
except ChildProcessError:
    pass
"""


def token_path() -> Path:
    return user_data_path("anime-cli", appauthor=False) / "mal-token.json"


def is_logged_in() -> bool:
    return token_path().exists()


def open_account(client_id: str | None = None) -> MyAnimeList:
    """Open MyAnimeList as the user who is logged in.

    Without a Client ID it uses the saved one, and asks for it in the terminal if there is none.
    """
    try:
        token = _Token(**json.loads(token_path().read_text()))
    except (FileNotFoundError, ValueError, TypeError):
        raise LoginRequired("This needs your MyAnimeList account. Log in: anime login") from None
    client_id = client_id or get_client_id()
    return MyAnimeList(client_id, Login(client_id, token))


class LoginAttempt:
    """One attempt to connect the user's account, for any kind of interface.

    Show ``url`` to the user and call wait(). Other threads may call the other methods meanwhile.
    """

    url: str  # the page on which the user allows access

    def __init__(self, client_id: str) -> None:
        """Get ready for the answer. Checks the Client ID, so it blocks and can raise MalError."""
        with MyAnimeList(client_id) as mal:
            mal.check_client_id()  # the browser would only show an error that explains nothing
        self._client_id = client_id
        self._state = secrets.token_urlsafe(16)
        self._verifier = secrets.token_urlsafe(96)  # 128 characters, the most it allows
        question = {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": REDIRECT_URL,
            "state": self._state,
            "code_challenge": self._verifier,  # not hashed, it only supports the "plain" method
            "code_challenge_method": "plain",
        }
        self.url = f"{AUTHORIZE_URL}?{urlencode(question)}"
        self._answer: dict[str, str] | None = None
        self._closed = False
        self._changed = threading.Condition()  # tells wait() about answers, tokens and close()
        self._stopping = threading.Lock()
        try:
            self._server = _Server(self)
        except OSError:  # the port is taken, but the address can still be pasted
            self._server = None
        else:
            # The number is how often it looks whether it has to stop.
            threading.Thread(target=self._server.serve_forever, args=(0.05,), daemon=True).start()

    def open_browser(self) -> bool:
        """Open the page in a browser on this computer. Returns False if there is none.

        The browser must not touch the terminal, a full-screen interface may be using it.
        """
        graphical = (
            sys.platform == "darwin"
            or os.environ.get("DISPLAY")
            or os.environ.get("WAYLAND_DISPLAY")
        )
        return bool(graphical) and _start_browser(self.url)

    def paste(self, address: str) -> bool:
        """Take the address the browser ended up at. Returns False if it is not an answer to us.

        For a browser on another computer, where localhost leads nowhere.
        """
        answer = _read_answer(address, self._state)
        if answer is None:
            return False
        self._take(answer)
        return True

    def wait(self) -> bool:
        """Block until the user has answered, and save the login.

        Returns False if the attempt was closed. Raises MalError if the user refused or if
        MyAnimeList did not accept the login.
        """
        with self._changed:
            self._changed.wait_for(lambda: self._closed or self._answer)
        self._stop_listening()
        if self._closed:
            return False
        if "error" in self._answer:
            raise MalError("You did not allow access to your list.")
        issued = self._exchange(self._answer["code"])
        with self._changed:
            self._changed.wait_for(lambda: self._closed or issued.done())
            if self._closed:
                return False
            issued.result().save()  # inside the lock, so nothing is saved after close()
        return True

    def close(self) -> None:
        """Give up. A wait() in another thread returns at once."""
        with self._changed:
            self._closed = True
            self._changed.notify_all()
        self._stop_listening()

    def _take(self, answer: dict[str, str]) -> None:
        with self._changed:
            self._answer = self._answer or answer  # the first one counts
            self._changed.notify_all()

    def _stop_listening(self) -> None:
        with self._stopping:  # a second caller must not return before the port is free
            if self._server:
                self._server.shutdown()
                self._server.server_close()
                self._server = None

    def _exchange(self, code: str) -> "Future[_Token]":
        """Ask for the tokens in another thread, so that close() can end wait() meanwhile."""
        issued: Future[_Token] = Future()

        def ask() -> None:
            try:
                issued.set_result(self._request_token(code))
            except Exception as error:
                issued.set_exception(error)
            with self._changed:
                self._changed.notify_all()

        threading.Thread(target=ask, daemon=True).start()
        return issued

    def _request_token(self, code: str) -> "_Token":
        proof = {
            "client_id": self._client_id,
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": REDIRECT_URL,
            "code_verifier": self._verifier,
        }
        headers = {"User-Agent": USER_AGENT}
        try:
            response = httpx.post(TOKEN_URL, data=proof, headers=headers, timeout=15)
        except httpx.HTTPError as error:
            raise MalError(f"Could not reach MyAnimeList: {error}.") from error
        if "invalid_client" in response.text:
            raise MalError(
                'MyAnimeList did not accept the login. Is the App Type of your application "other"?'
            )
        if response.status_code != 200:
            raise MalError(f"MyAnimeList did not accept the login (HTTP {response.status_code}).")
        return _Token.issued(response)


def log_in() -> None:
    """Let the user connect their account in the browser."""
    attempt = LoginAttempt(get_client_id())
    try:
        print(f"Allow access to your list on this page:\n\n{attempt.url}\n")
        attempt.open_browser()
        print("If the page after that does not load, copy its address and paste it here.")
        _paste_from_terminal(attempt)
        attempt.wait()
    finally:
        attempt.close()


def log_out() -> None:
    token_path().unlink(missing_ok=True)


@dataclass(frozen=True, slots=True)
class _Token:
    access: str
    refresh: str
    renew_at: float

    @classmethod
    def issued(cls, response: httpx.Response) -> Self:
        try:
            answer = response.json()
            renew_at = time.time() + min(answer["expires_in"] / 2, RENEW_AFTER)
            return cls(answer["access_token"], answer["refresh_token"], renew_at)
        except (ValueError, KeyError, TypeError) as error:
            raise MalError("MyAnimeList answered in an unexpected way. Try again later.") from error

    def save(self) -> None:
        write_private(token_path(), json.dumps(asdict(self)))


class Login(httpx.Auth):
    """Signs requests as the user and renews the token when it is time."""

    requires_response_body = True

    def __init__(self, client_id: str, token: _Token) -> None:
        self._client_id = client_id
        self._token = token

    def auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response]:
        renewal = None
        if time.time() >= self._token.renew_at:
            renewal = yield from self._renew(request)  # if it fails, the old token may still work
        request.headers["Authorization"] = f"Bearer {self._token.access}"
        response = yield request
        if response.status_code != 401:
            return
        if renewal is None:
            renewal = yield from self._renew(request)
            if renewal == 200:
                request.headers["Authorization"] = f"Bearer {self._token.access}"
                yield request
                return
        # The caller would take the answer to the renewal for the answer to its own request.
        if renewal in (200, 400, 401):
            raise LoginRequired
        raise MalError(f"MyAnimeList could not renew your login (HTTP {renewal}).")

    def _renew(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response, int]:
        """Try to replace the token. Returns the HTTP status, 200 means that it worked."""
        response = yield httpx.Request(
            "POST",
            TOKEN_URL,
            headers={"User-Agent": USER_AGENT},
            data={
                "client_id": self._client_id,
                "grant_type": "refresh_token",
                "refresh_token": self._token.refresh,
            },
            extensions=request.extensions,  # the timeout is in there
        )
        if response.status_code == 200:
            self._token = _Token.issued(response)
            self._token.save()
        return response.status_code


class _Handler(BaseHTTPRequestHandler):
    timeout = 1  # browsers also open connections that they never use

    def do_GET(self) -> None:
        attempt = self.server.attempt
        answer = _read_answer(self.path, attempt._state)
        if answer is None:
            self.send_error(404)  # /favicon.ico and the like
            return
        text = b"You can close this page and go back to the terminal.\n"
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(text)))
            self.end_headers()
            self.wfile.write(text)
        finally:  # last, because the program may end as soon as it has the answer
            attempt._take(answer)

    def log_message(self, *args: object) -> None:
        pass


class _Server(ThreadingHTTPServer):
    """Where the browser ends up after the user has answered."""

    def __init__(self, attempt: LoginAttempt) -> None:
        self.attempt = attempt
        super().__init__(("127.0.0.1", urlsplit(REDIRECT_URL).port), _Handler)

    def handle_error(self, request: object, client_address: object) -> None:
        pass  # a browser that hangs up early is no news, and nothing may be printed


def _start_browser(url: str) -> bool:
    """Open a page without letting the browser near the terminal. Returns False if none opened."""
    # Without TERM, webbrowser does not look for text browsers, which would take over the screen.
    env = {name: value for name, value in os.environ.items() if name not in ("TERM", "BROWSER")}
    chosen = os.environ.get("BROWSER", "").split(os.pathsep)
    if allowed := os.pathsep.join(
        one for one in chosen if one.partition(" ")[0].rpartition("/")[2] not in _TEXT_BROWSERS
    ):
        env["BROWSER"] = allowed
    try:
        process = subprocess.Popen(
            # -I: nothing is imported from the current directory
            [sys.executable, "-I", "-c", _OPENER, url, _GRAPHICAL_BROWSERS],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,  # so that it cannot open /dev/tty
        )
    except OSError:
        return False
    try:
        return process.wait(_BROWSER_TIMEOUT) == 0
    except subprocess.TimeoutExpired:  # it is still waiting for the browser that it has started
        threading.Thread(target=process.wait, daemon=True).start()  # no zombie when it ends
        return True


def _paste_from_terminal(attempt: LoginAttempt) -> None:
    """Paste what is typed until there is an answer, or until only the browser can bring one."""
    while not attempt._answer:
        if not select.select([sys.stdin], [], [], 0.1)[0]:
            continue
        # Unbuffered, or select() would not see a second line that arrived with the first one.
        if not (line := sys.stdin.buffer.raw.readline()):  # there is no terminal
            if attempt._server is None:
                raise MalError("Logging in needs a browser on this computer or a terminal.")
            return
        if not attempt.paste(line.decode(errors="replace")):
            print("That address has no answer from MyAnimeList in it.")


def _read_answer(address: str, state: str) -> dict[str, str] | None:
    """Return what the address the browser was sent to says, None if it is not for us."""
    try:
        answer = dict(parse_qsl(urlsplit(address.strip()).query))
    except ValueError:
        return None
    if "error" in answer:
        # Without any state it counts too, it is not certain that MyAnimeList sends it back.
        return answer if answer.get("state", state) == state else None
    return answer if "code" in answer and answer.get("state") == state else None
