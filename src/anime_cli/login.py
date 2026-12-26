"""Logging in to MyAnimeList, which lets the program read and change the user's list.

This is OAuth 2.0 with PKCE: https://myanimelist.net/apiconfig/references/authorization
"""

import json
import os
import secrets
import select
import sys
import time
import webbrowser
from collections.abc import Generator
from dataclasses import asdict, dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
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
        raise NotImplementedError

    def open_browser(self) -> bool:
        """Open the page in a browser on this computer. Returns False if there is none.

        The browser must not touch the terminal, a full-screen interface may be using it.
        """
        raise NotImplementedError

    def paste(self, address: str) -> bool:
        """Take the address the browser ended up at. Returns False if it is not an answer to us.

        For a browser on another computer, where localhost leads nowhere.
        """
        raise NotImplementedError

    def wait(self) -> bool:
        """Block until the user has answered, and save the login.

        Returns False if the attempt was closed. Raises MalError if the user refused or if
        MyAnimeList did not accept the login.
        """
        raise NotImplementedError

    def close(self) -> None:
        """Give up. A wait() in another thread returns at once."""
        raise NotImplementedError


def log_in() -> None:
    """Let the user connect their account in the browser."""
    client_id = get_client_id()
    with MyAnimeList(client_id) as mal:
        mal.check_client_id()  # the browser would only show an error that explains nothing
    state = secrets.token_urlsafe(16)
    verifier = secrets.token_urlsafe(96)  # 128 characters, the most it allows
    question = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": REDIRECT_URL,
        "state": state,
        "code_challenge": verifier,  # not hashed, it only supports the "plain" method
        "code_challenge_method": "plain",
    }
    code = _ask_permission(f"{AUTHORIZE_URL}?{urlencode(question)}", state)
    proof = {
        "client_id": client_id,
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": REDIRECT_URL,
        "code_verifier": verifier,
    }
    try:
        response = httpx.post(TOKEN_URL, data=proof, headers={"User-Agent": USER_AGENT}, timeout=15)
    except httpx.HTTPError as error:
        raise MalError(f"Could not reach MyAnimeList: {error}.") from error
    if "invalid_client" in response.text:
        raise MalError(
            'MyAnimeList did not accept the login. Is the App Type of your application "other"?'
        )
    if response.status_code != 200:
        raise MalError(f"MyAnimeList did not accept the login (HTTP {response.status_code}).")
    _Token.issued(response).save()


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
        self.server.address = self.path
        text = b"You can close this page and go back to the terminal.\n"
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(text)))
        self.end_headers()
        self.wfile.write(text)

    def log_message(self, *args: object) -> None:
        pass


class _Server(HTTPServer):
    """Where the browser ends up after the user has answered."""

    address = ""


def _ask_permission(url: str, state: str) -> str:
    """Send the user to MyAnimeList and return the code it answers with."""
    try:
        server = _Server(("127.0.0.1", urlsplit(REDIRECT_URL).port), _Handler)
    except OSError:  # the port is taken, but the address can still be pasted
        server = None
    print(f"Allow access to your list on this page:\n\n{url}\n")
    if sys.platform == "darwin" or os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):
        webbrowser.open(url)
    print("If the page after that does not load, copy its address and paste it here.")
    sources = [sys.stdin, server] if server else [sys.stdin]
    try:
        while sources:
            for source in select.select(sources, [], [])[0]:
                if source is server:
                    server.handle_request()
                    address = server.address
                elif not (address := sys.stdin.readline()):  # there is no terminal
                    sources.remove(source)
                if code := _read_code(address, state):
                    return code
                if source is not server and address:
                    print("That address has no answer from MyAnimeList in it.")
    finally:
        if server:
            server.server_close()
    raise MalError("Logging in needs a browser on this computer or a terminal.")


def _read_code(address: str, state: str) -> str | None:
    """Return the code from the address the browser was sent to, None if it is not for us."""
    try:
        answer = dict(parse_qsl(urlsplit(address.strip()).query))
    except ValueError:
        return None
    if "error" in answer:
        raise MalError("You did not allow access to your list.")
    return answer.get("code") if answer.get("state") == state else None
