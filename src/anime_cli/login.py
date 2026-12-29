"""Logging in to MyAnimeList, which lets the program read and change the user's list.

This is OAuth 2.0 with PKCE: https://myanimelist.net/apiconfig/references/authorization
"""

import atexit
import fcntl
import hashlib
import json
import os
import secrets
import select
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Generator, Iterator
from concurrent.futures import Future
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import IO, Self
from urllib.parse import parse_qsl, urlencode, urlsplit

import httpx
from platformdirs import user_data_path

from anime_cli.credentials import (
    PRIVACY,
    REDIRECT_URL,
    get_client_id,
    replacing_privately,
    write_private,
)
from anime_cli.mal import TIMEOUT, USER_AGENT, LoginRequired, MalError, MyAnimeList
from anime_cli.threads import DaemonPool

AUTHORIZE_URL = "https://myanimelist.net/v1/oauth2/authorize"
TOKEN_URL = "https://myanimelist.net/v1/oauth2/token"
# A login can be renewed for a month, and every renewal starts a new month. Doing it on each day
# of use means that only a break of a month needs a new login.
RENEW_AFTER = 24 * 60 * 60  # seconds
# Lock files next to the token. The first is only held while the token file is read or written,
# the second while the login is renewed, which takes a request.
_FILE_LOCK = "mal-token.lock"
_RENEWAL_LOCK = "mal-token.renewal.lock"
# Next to the token too: who has logged in last, and when that last became somebody else.
_ACCOUNT_FILE = "mal-account.json"
# Taken together with those: on some file systems a lock file does not keep threads apart.
_THREAD_LOCKS = {_FILE_LOCK: threading.Lock(), _RENEWAL_LOCK: threading.Lock()}
_EXIT_WAIT = 5.0  # seconds that the end of the program waits for a renewal at most
_END_SIGNALS = (signal.SIGINT, signal.SIGHUP, signal.SIGTERM)
# The tokens that this program has renewed to, with the mark that their login had before.
_MARKS: dict["_Token", str] = {}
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
    return _Token.saved() is not None


def saved_login() -> str | None:
    """Return a mark of the saved login, None when there is none.

    Another program can log in or out at any time, and then the mark is another one. It stays
    the same when this program renews the login, and may change when another one does.
    """
    token = _Token.saved()
    return None if token is None else _mark(token)


def _mark(token: "_Token") -> str:
    """What saved_login() says about a token."""
    return _MARKS.get(token) or hashlib.sha256(token.refresh.encode()).hexdigest()


def account_since() -> float:
    """Return when another account took the place of the one before, 0.0 if none ever has.

    What was watched before that moment is not meant for the list of this account.
    """
    account = _saved_account()
    return 0.0 if account is None else account[1]


def _saved_account() -> tuple[str, float] | None:
    """Return the name and the moment that are written down, None if they cannot be read."""
    try:
        saved = json.loads(token_path().with_name(_ACCOUNT_FILE).read_text())
        return str(saved["name"]), float(saved["since"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _note_account(name: str) -> None:
    """Write down who is logging in. Needs the file lock."""
    before = _saved_account()
    if before is None:
        since = 0.0  # the first login, what was watched before it belongs on this list
    elif before[0] == name:
        since = before[1]
    else:
        since = time.time()
    account = {"name": name, "since": since}
    write_private(token_path().with_name(_ACCOUNT_FILE), json.dumps(account))


def open_account(client_id: str | None = None, timeout: float = TIMEOUT) -> MyAnimeList:
    """Open MyAnimeList as the user who is logged in.

    Without a Client ID it uses the saved one, and asks for it in the terminal if there is none.
    """
    if (token := _Token.saved()) is None:
        raise _logged_out()
    client_id = client_id or get_client_id()
    return MyAnimeList(client_id, Login(client_id, token), timeout=timeout)


class LoginAttempt:
    """One attempt to connect the user's account, for any kind of interface.

    Show ``url`` to the user and call wait(). Other threads may call the other methods meanwhile.
    """

    url: str  # the page on which the user allows access
    listening: bool  # if not, the port is taken and the last address has to be pasted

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
        self.listening = self._server is not None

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
            token, name = issued.result()
            try:
                token.save(name)  # inside the lock, so nothing is saved after close()
            except OSError as error:
                raise MalError(f"Could not save your login: {error}.") from error
        return True

    def close(self) -> None:
        """Give up. A wait() in another thread returns at once."""
        with self._changed:
            self._closed = True
            self._changed.notify_all()
        self._stop_listening()

    def _wake(self) -> None:
        with self._changed:
            self._changed.notify_all()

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

    def _exchange(self, code: str) -> "Future[tuple[_Token, str]]":
        """Ask for the login in another thread, so that close() can end wait() meanwhile."""
        issued = DaemonPool(1).submit(self._request_login, code)
        issued.add_done_callback(lambda _: self._wake())
        return issued

    def _request_login(self, code: str) -> "tuple[_Token, str]":
        """Return the tokens for the code, and the name of the account that they are for."""
        token = self._request_token(code)
        with MyAnimeList(self._client_id, _Bearer(token.access)) as mal:
            return token, mal.user_name()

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
        print(f"By logging in you agree to the privacy policy of anime-cli:\n{PRIVACY}\n")
        print(f"Allow access to your list on this page:\n\n{attempt.url}\n")
        attempt.open_browser()
        print("If the page after that does not load, copy its address and paste it here.")
        _paste_from_terminal(attempt)
        attempt.wait()
    finally:
        attempt.close()


def log_out() -> None:
    """Forget the login. Does not wait for a renewal that is running."""
    with _locked(_FILE_LOCK):
        token_path().unlink(missing_ok=True)


class _Unsaved:
    """The renewals that have been asked for and whose answer is not saved yet.

    Such an answer revokes the token that is saved, so the program must not end without it.
    """

    def __init__(self) -> None:
        self._changed = threading.Condition()
        self._count = 0
        self._ending = False

    @contextmanager
    def renewal(self) -> Iterator[None]:
        """Surround asking for a renewal and saving what it brings."""
        with self._changed:
            if self._ending:
                raise MalError("The program is ending.")  # too late to ask for anything
            self._count += 1
        try:
            yield
        finally:
            with self._changed:
                self._count -= 1
                self._changed.notify_all()

    def finish(self) -> None:
        """Wait for them, _EXIT_WAIT seconds at most. No new one is asked for from now on."""
        with self._changed:
            self._ending = True
            if not self._count:
                return
            # Or a second Ctrl+C, or closing the terminal, would cut the wait short.
            handlers = [(number, signal.signal(number, signal.SIG_IGN)) for number in _END_SIGNALS]
            try:
                self._changed.wait_for(lambda: not self._count, _EXIT_WAIT)
            finally:
                for number, handler in handlers:
                    signal.signal(number, handler)


_UNSAVED = _Unsaved()
atexit.register(_UNSAVED.finish)  # daemon threads go on while this runs


def _logged_out() -> LoginRequired:
    return LoginRequired("This needs your MyAnimeList account.")


@contextmanager
def _locked(name: str) -> Iterator[None]:
    """Keep other threads and other programs out, with a lock file next to the token."""
    path = token_path().with_name(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    with _THREAD_LOCKS[name], _open_lock(path) as file:  # closing it lets the lock go
        fcntl.flock(file, fcntl.LOCK_EX)
        yield


def _open_lock(path: Path) -> IO[str]:
    try:
        return path.open("a")
    except PermissionError:
        if not path.exists():
            raise  # it is the directory that cannot be written to
    # A run with sudo has left it to root.
    try:
        return path.open()  # reading is enough to lock it
    except PermissionError:
        # Not even that, so the programs of this user meet at a file of their own.
        return path.with_name(f"{path.name}.{os.getuid()}").open("a")


@dataclass(frozen=True, slots=True)
class _Token:
    access: str
    refresh: str
    renew_at: float

    @classmethod
    def saved(cls) -> Self | None:
        """Return the saved login, None if there is none that can be read."""
        try:
            return cls.read()
        except OSError:  # for example a file that a run with sudo has left to root
            return None

    @classmethod
    def read(cls) -> Self | None:
        """Like saved(), but a file that is there and cannot be opened raises OSError."""
        try:
            return cls(**json.loads(token_path().read_text()))
        except (FileNotFoundError, ValueError, TypeError):
            return None

    @classmethod
    def issued(cls, response: httpx.Response) -> Self:
        try:
            answer = response.json()
            renew_at = time.time() + min(answer["expires_in"] / 2, RENEW_AFTER)
            return cls(answer["access_token"], answer["refresh_token"], renew_at)
        except (ValueError, KeyError, TypeError) as error:
            raise MalError("MyAnimeList answered in an unexpected way. Try again later.") from error

    def save(self, name: str | None = None) -> None:
        """Save a new login, whatever was saved before, and whose it is if that is known."""
        with _locked(_FILE_LOCK):
            if name is None:
                self._write()
                return
            # The token is written first and put in place last: a full disk must not leave
            # another account noted, and nobody may see the new token with the old moment.
            with replacing_privately(token_path(), json.dumps(asdict(self))):
                _note_account(name)

    def save_renewed(self, replaced: Self) -> bool:
        """Save a renewed token, unless the file no longer holds ``replaced``.

        Then somebody has logged in or out meanwhile, which wins, and the result is False.
        """
        with _locked(_FILE_LOCK):
            if self.read() != replaced:  # nor is anything saved over what cannot be read
                return False
            # Before the file has it, or somebody could read it and see another login.
            _MARKS[self] = _mark(replaced)
            self._write()
            return True

    def _write(self) -> None:
        write_private(token_path(), json.dumps(asdict(self)))


class _Bearer(httpx.Auth):
    """Signs requests with a token that is not saved yet."""

    def __init__(self, access: str) -> None:
        self._access = access

    def auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response]:
        request.headers["Authorization"] = f"Bearer {self._access}"
        yield request


class Login(httpx.Auth):
    """Signs requests as the user and renews the token when it is time.

    Another program can renew the login, replace it or end it at any time, so the saved one is
    looked at before every request. A renewal revokes the token that it replaces, so there is
    only one at a time.
    """

    def __init__(self, client_id: str, token: _Token) -> None:
        self._client_id = client_id
        # The token to sign with, and how many times one was taken over from the file. One
        # value, so that no thread sees the one without the other.
        self._in_use = (token, 0)
        self._in_file = token  # what was last seen there, not in use if saving has failed
        self._lock = threading.Lock()  # for the two above, never held during a request
        self._issued: _Token | None = None  # what the latest renewal of this object brought
        self._attempts = 0  # renewals that have ended, well or not
        self._failure: MalError | None = None  # of the latest one
        self._read = threading.local()  # .taken: the count at this thread's latest read

    @property
    def _token(self) -> _Token:
        return self._in_use[0]

    def auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response]:
        self._follow()
        # A renewal is waited for as long as an answer to the request itself, never forever: a
        # program that has been stopped in the middle of a renewal goes on holding it.
        patience = request.extensions.get("timeout", {}).get("read") or TIMEOUT
        hurried = patience < TIMEOUT  # less than usual: somebody is waiting to watch
        issued_before = self._issued
        unrenewed, renewal = None, None  # the token that a renewal is for, and that renewal
        token = self._token
        if time.time() >= token.renew_at:
            unrenewed, renewal = token, self._renew(token)
            if not hurried:  # somebody who is goes on with the old token at once
                try:
                    renewal.result(patience)  # if it fails, the old token may still work
                except TimeoutError:
                    patience = 0  # a request waits that long only once
        # More than one other token may have to be tried: what somebody else has saved can be
        # out of date too, and then it has to be renewed like our own.
        for more in (2, 1, 0):  # how often it can still be sent again
            self._follow()
            token, taken = self._in_use
            if request.method == "GET":
                self._read.taken = taken
            elif getattr(self._read, "taken", taken) != taken:
                # A token from the file can belong to another account, and then what was read
                # from one list would be written to another.
                raise MalError("The MyAnimeList login has changed meanwhile.")
            request.headers["Authorization"] = f"Bearer {token.access}"
            response = yield request
            if response.status_code != 401 or not more:
                return
            self._follow()  # somebody else may have renewed it, and that is why
            if self._token != token:
                continue
            if token != unrenewed:
                brand_new = token is self._issued and token is not issued_before
                unrenewed, renewal = token, self._renew(token, brand_new)
            try:
                failure = renewal.result(patience)
            except TimeoutError:
                raise MalError("Could not reach MyAnimeList: timed out.") from None
            if failure:
                raise failure  # the 401 would read as the end of the login, an outage is not

    def _follow(self) -> None:
        """Go on with the saved login, and stop here if there is none any more."""
        with self._lock:
            saved = _Token.saved()
            if saved is None:
                raise _logged_out()
            if saved != self._in_file:  # renewed by somebody else, or a new login
                self._in_use = (saved, self._in_use[1] + 1)
                self._in_file = saved

    def _renew(self, old: _Token, brand_new: bool = False) -> "Future[MalError | None]":
        """Start to get another token than ``old``. The result is None, or why there is none.

        It runs in a thread of its own: neither the patience of a request nor Ctrl+C may end
        it. A renewal that finds one running waits for it and shares what comes of it.
        ``brand_new`` says that ``old`` was renewed for the very request that it was refused to.
        """
        return DaemonPool(1).submit(self._renew_in_turn, old, self._attempts, brand_new)

    def _renew_in_turn(self, old: _Token, attempts: int, brand_new: bool) -> MalError | None:
        """What _renew() does, once no other thread and no other program is renewing."""
        try:
            with _locked(_RENEWAL_LOCK):
                self._follow()
                if self._token != old:
                    return None  # another request or program has done it meanwhile
                if brand_new:
                    return LoginRequired()  # nobody has replaced it, it is just no good
                if self._attempts == attempts:  # none has ended while this one was waiting
                    self._failure = self._replace(old)
                    self._attempts += 1
                return self._failure
        except OSError as error:  # the lock file or the token cannot be written
            raise MalError(f"Could not update your MyAnimeList login: {error}.") from error

    def _replace(self, old: _Token) -> MalError | None:
        """Ask for a new token instead of ``old`` and save it. Needs the renewal lock."""
        with _UNSAVED.renewal():  # the end of the program waits for this
            return self._ask_and_save(old)

    def _ask_and_save(self, old: _Token) -> MalError | None:
        replaced = self._in_file
        try:
            response = httpx.post(
                TOKEN_URL,
                headers={"User-Agent": USER_AGENT},
                data={
                    "client_id": self._client_id,
                    "grant_type": "refresh_token",
                    "refresh_token": old.refresh,
                },
                timeout=httpx.Timeout(TIMEOUT, connect=5),
            )
        except httpx.HTTPError as error:
            reason = str(error) or type(error).__name__
            return MalError(f"Could not reach MyAnimeList: {reason}.")
        if response.status_code in (400, 401):
            self._follow()  # a new login may be why, it can revoke what this one had
            return None if self._token != old else LoginRequired()
        if response.status_code != 200:
            status = response.status_code
            return MalError(f"MyAnimeList could not renew your login (HTTP {status}).")
        try:
            token = _Token.issued(response)
        except MalError as error:
            return error
        with self._lock:
            if self._in_file != replaced:
                return None  # a new login has been taken over meanwhile, it stays
            try:
                if not token.save_renewed(replaced):
                    return None  # logged in or out, the next look at the file finds it
                self._in_file = token
            except OSError:
                self._in_use = (token, self._in_use[1])  # the old one is revoked, keep this one
                raise
            self._issued = token
            self._in_use = (token, self._in_use[1])  # after _issued, other threads act on this
        return None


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
