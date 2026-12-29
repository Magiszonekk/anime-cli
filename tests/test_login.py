"""The whole login against a local stand-in for MyAnimeList."""

import fcntl
import json
import os
import shlex
import signal
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import contextmanager, suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qsl, urlencode, urlsplit

import httpx
import pytest

from anime_cli import login, mal
from anime_cli.credentials import PRIVACY, client_id_path, write_private
from anime_cli.login import (
    LoginAttempt,
    account_since,
    is_logged_in,
    log_in,
    log_out,
    open_account,
    saved_login,
    token_path,
)
from anime_cli.mal import InvalidClientId, LoginRequired, MalError

CLIENT_ID = "0123456789abcdef" * 2


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        site, address = self.server, urlsplit(self.path)
        if address.path == "/authorize":
            site.question = dict(parse_qsl(address.query))
            answer = {"error": "access_denied"} if site.refuses else {"code": "the-code"}
            query = urlencode(answer | {"state": site.question["state"]})
            self.send_response(302)
            self.send_header("Location", f"{site.question['redirect_uri']}?{query}")
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif address.path == "/v2/anime/ranking":
            if self.headers["X-MAL-CLIENT-ID"] == CLIENT_ID:
                self.answer(200, {"data": [], "paging": {}})
            else:
                self.answer(400, {"message": "Invalid client id", "error": "bad_request"})
        elif self.allowed():
            if address.path == "/v2/users/@me":
                site.asked_for_name.set()
                site.gives_names.wait(5)
            self.answer(200, {"id": 1, "name": site.name})
        else:
            self.answer(401, {"error": "invalid_token"})

    def allowed(self):
        """Whether the list may be read and changed with what the request is signed with."""
        site, signature = self.server, self.headers["Authorization"]
        site.asked.append(signature)
        current = signature == f"Bearer access-{site.issued}" or signature in site.others
        return current and not site.hates_all

    def do_PATCH(self):
        site = self.server
        self.rfile.read(int(self.headers["Content-Length"]))
        if not self.allowed():
            self.answer(401, {"error": "invalid_token"})
            return
        site.changes.append(self.headers["Authorization"])
        listed = {"status": "watching", "num_episodes_watched": 1}
        self.answer(200, listed | {"updated_at": "2026-12-20T18:00:00+00:00"})

    def do_POST(self):
        site = self.server
        form = dict(parse_qsl(self.rfile.read(int(self.headers["Content-Length"])).decode()))
        if form["grant_type"] == "refresh_token":
            proof = {"refresh_token": f"refresh-{site.issued}"}  # as it is when asked
            site.renewals.append(form["refresh_token"])
            site.asked_to_renew.set()
            site.renews.wait(10)
        else:
            site.asked_for_tokens.set()
            site.gives_tokens.wait(5)
            proof = {
                "code": "the-code",
                "code_verifier": site.question["code_challenge"],
                "redirect_uri": site.question["redirect_uri"],
            }
        if site.broken:
            self.answer(503, {})
        elif site.wants_secret:
            self.answer(401, {"error": "invalid_client"})
        elif form == {"client_id": CLIENT_ID, "grant_type": form["grant_type"]} | proof:
            site.issued += 1
            tokens = {
                "access_token": f"access-{site.issued}",
                "refresh_token": f"refresh-{site.issued}",
            }
            self.answer(200, {"token_type": "Bearer", "expires_in": 2415600} | tokens)
        else:
            self.answer(site.refusal, {"error": "invalid_request"})

    def answer(self, status, content):
        body = json.dumps(content).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class Site(ThreadingHTTPServer):
    """Answers at once, as if the user had already clicked."""

    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.question = {}
        self.issued = 0  # only the latest pair of tokens is valid
        self.refuses = False
        self.wants_secret = False
        self.broken = False  # only the part that gives out tokens
        self.refusal = 401  # what it says to a token that is not valid any more
        self.asked_for_tokens = threading.Event()
        self.gives_tokens = threading.Event()  # cleared to make it slow
        self.gives_tokens.set()
        self.renewals = []  # the refresh tokens of the requests for a renewal
        self.asked_to_renew = threading.Event()
        self.renews = threading.Event()  # cleared to make renewals slow
        self.renews.set()
        self.hates_all = False  # no access token is good enough
        self.changes = []  # who has changed the list
        self.asked = []  # how the requests for the list were signed
        self.others = set()  # other signatures that are good, of other accounts
        self.name = "tester"  # of whoever logs in
        self.asked_for_name = threading.Event()
        self.gives_names = threading.Event()  # cleared to make it slow
        self.gives_names.set()

    def handle_error(self, request, client_address):
        if not isinstance(sys.exception(), ConnectionError):  # some programs do not wait
            super().handle_error(request, client_address)


@pytest.fixture(autouse=True)
def site(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    write_private(client_id_path(), CLIENT_ID)
    with Site() as site:
        # Only now, or the stand-in could be given the very port that was found free.
        with socket.create_server(("127.0.0.1", 0)) as unused:
            port = unused.getsockname()[1]
        url = f"http://127.0.0.1:{site.server_port}"
        monkeypatch.setattr(mal, "API", f"{url}/v2/")
        monkeypatch.setattr(login, "AUTHORIZE_URL", f"{url}/authorize")
        monkeypatch.setattr(login, "TOKEN_URL", f"{url}/token")
        monkeypatch.setattr(login, "REDIRECT_URL", f"http://localhost:{port}/callback")
        threading.Thread(target=site.serve_forever, args=(0.02,), daemon=True).start()
        yield site
        site.shutdown()


@pytest.fixture(autouse=True)
def threads(site, monkeypatch):
    """No thread of the login may outlive its test: afterwards the addresses and directories are
    the real ones again, and a failed test would otherwise go on with those."""
    started = []

    class Noted(login.DaemonPool):
        def submit(self, work, *args):
            started.append(super().submit(work, *args))
            return started[-1]

    monkeypatch.setattr(login, "DaemonPool", Noted)
    yield
    for held in (site.renews, site.gives_tokens, site.gives_names):
        held.set()
    assert not wait(started, timeout=30).not_done


@pytest.fixture(autouse=True)
def keyboard(monkeypatch):
    """The other end of the terminal that the program reads from. There is no screen."""
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    receiver, sender = os.pipe()
    with open(receiver) as stdin, open(sender, "w", buffering=1) as keyboard:
        monkeypatch.setattr("sys.stdin", stdin)
        yield keyboard


@pytest.fixture
def browser(monkeypatch):
    """A browser on this computer. Returns the addresses it opens before the right one."""
    before = []

    def visit(*urls):
        for url in urls:
            httpx.get(url, follow_redirects=True)

    def open_page(url):
        threading.Thread(target=visit, args=(*before, url), daemon=True).start()
        return True

    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setattr(login, "_start_browser", open_page)
    return before


def save_token(access="access-1", refresh="refresh-1", renew_in=3600):
    token = {"access": access, "refresh": refresh, "renew_at": time.time() + renew_in}
    write_private(token_path(), json.dumps(token))


def saved_token():
    return json.loads(token_path().read_text())


def test_login_with_a_browser_on_this_computer(site, browser):
    assert not is_logged_in()
    log_in()

    assert is_logged_in()
    assert stat.S_IMODE(token_path().stat().st_mode) == 0o600
    assert len(site.question["code_challenge"]) == 128
    with open_account() as account:
        assert account.user_name() == "tester"


def test_the_privacy_policy_is_named_before_the_page_of_the_login(browser, capsys):
    log_in()

    said = capsys.readouterr().out
    assert said.index(PRIVACY) < said.index(login.AUTHORIZE_URL)


def test_answer_that_was_not_asked_for_is_ignored(browser):
    browser.append(f"{login.REDIRECT_URL}?code=evil&state=guess")
    browser.append(login.REDIRECT_URL)
    log_in()

    assert saved_token()["access"] == "access-1"


@pytest.mark.parametrize("port_is_taken", [False, True])
def test_address_can_be_pasted(site, keyboard, monkeypatch, capsys, port_is_taken):
    """For a browser on another computer, where localhost leads nowhere."""
    monkeypatch.setattr(login.secrets, "token_urlsafe", lambda size: "x" * size)
    site.question = {"code_challenge": "x" * 96, "redirect_uri": login.REDIRECT_URL}
    keyboard.write("https://myanimelist.net/\n")
    address = f"{login.REDIRECT_URL}?code=the-code&state={'x' * 16}\n"
    threading.Timer(0.3, keyboard.write, (address,)).start()

    if port_is_taken:
        with socket.create_server(("127.0.0.1", urlsplit(login.REDIRECT_URL).port)):
            log_in()
    else:
        log_in()
    assert is_logged_in()
    assert "no answer from MyAnimeList in it" in capsys.readouterr().out


def test_lines_that_arrive_together_are_all_read(site, keyboard, monkeypatch):
    monkeypatch.setattr(login.secrets, "token_urlsafe", lambda size: "x" * size)
    site.question = {"code_challenge": "x" * 96, "redirect_uri": login.REDIRECT_URL}
    keyboard.write(f"\n{login.REDIRECT_URL}?code=the-code&state={'x' * 16}\n")
    rescue = threading.Timer(5, keyboard.close)  # or a line that got lost would hang the test
    rescue.start()
    log_in()
    rescue.cancel()

    assert not keyboard.closed


def test_browser_is_enough_without_a_terminal(keyboard, browser):
    keyboard.close()
    log_in()

    assert is_logged_in()


def test_login_needs_a_browser_or_a_terminal(keyboard):
    keyboard.close()

    with (
        socket.create_server(("127.0.0.1", urlsplit(login.REDIRECT_URL).port)),
        pytest.raises(MalError, match="needs a browser"),
    ):
        log_in()


def test_refusal(site, browser):
    site.refuses = True

    with pytest.raises(MalError, match="did not allow access"):
        log_in()
    assert not is_logged_in()


def test_application_of_the_wrong_type(site, browser):
    site.wants_secret = True

    with pytest.raises(MalError, match="App Type"):
        log_in()


def test_wrong_client_id_is_noticed_before_the_browser_opens(site, browser):
    write_private(client_id_path(), "0" * 32)

    with pytest.raises(InvalidClientId):
        log_in()
    assert site.question == {}


@pytest.mark.parametrize("content", [None, "", "{}", "[]"])
def test_account_needs_a_login(content):
    if content is not None:
        write_private(token_path(), content)

    with pytest.raises(LoginRequired, match=r"needs your MyAnimeList account\.$"):
        open_account()


def test_valid_token_is_kept(site):
    site.issued = 1
    save_token()
    with open_account() as account:
        account.user_name()

    assert saved_token()["access"] == "access-1"


@pytest.mark.parametrize("token", [{"renew_in": -1}, {"access": "revoked"}])
def test_token_is_renewed(site, token):
    site.issued = 1
    save_token(**token)
    with open_account() as account:
        assert account.user_name() == "tester"
        assert account.user_name() == "tester"

    assert site.issued == 2
    assert saved_token()["refresh"] == "refresh-2"
    assert 0 < saved_token()["renew_at"] - time.time() <= login.RENEW_AFTER


@pytest.mark.parametrize("renew_in", [-1, 3600])
@pytest.mark.parametrize("refusal", [400, 401])
def test_login_that_ran_out_is_reported(site, refusal, renew_in):
    site.issued = 1
    site.refusal = refusal
    save_token(access="old", refresh="old", renew_in=renew_in)

    with open_account() as account, pytest.raises(LoginRequired, match="log in again"):
        account.user_name()


@pytest.mark.parametrize("renew_in", [-1, 3600])
def test_outage_is_not_taken_for_the_end_of_the_login(site, renew_in):
    site.issued = 1
    site.broken = True
    save_token(access="old", renew_in=renew_in)

    with open_account() as account, pytest.raises(MalError, match="HTTP 503") as caught:
        account.user_name()
    assert caught.type is MalError


def test_old_token_is_used_while_it_cannot_be_renewed(site):
    site.issued = 1
    site.broken = True
    save_token(renew_in=-1)

    with open_account() as account:
        assert account.user_name() == "tester"


def test_logout():
    save_token()
    log_out()
    log_out()

    assert not is_logged_in()


@pytest.fixture
def worker():
    with ThreadPoolExecutor(1) as worker:
        yield worker


@pytest.fixture
def attempt(site, worker):  # closed before the worker stops, or a failing test would hang
    attempt = LoginAttempt(CLIENT_ID)
    yield attempt
    attempt.close()


def redirect(site, attempt, **answer):
    """The address the browser is sent to. By default the user has allowed access."""
    site.question = dict(parse_qsl(urlsplit(attempt.url).query))  # it has seen the page
    answer = answer or {"code": "the-code", "state": site.question["state"]}
    return f"{login.REDIRECT_URL}?{urlencode(answer)}"


def idle_connection():
    """What browsers open in advance and then never use."""
    return socket.create_connection(("127.0.0.1", urlsplit(login.REDIRECT_URL).port))


def test_attempt_is_answered_by_the_browser(worker, attempt):
    waiting = worker.submit(attempt.wait)
    page = httpx.get(attempt.url, follow_redirects=True)

    assert "You can close this page" in page.text
    assert waiting.result(2) is True
    assert saved_token()["access"] == "access-1"


def test_pasted_address_ends_the_waiting(site, worker, attempt):
    waiting = worker.submit(attempt.wait)
    with pytest.raises(TimeoutError):
        waiting.result(0.1)

    assert attempt.paste(f"  {redirect(site, attempt)}\n")

    assert waiting.result(2) is True
    assert is_logged_in()


@pytest.mark.parametrize("with_state", [True, False])
def test_pasted_refusal(site, worker, attempt, with_state):
    waiting = worker.submit(attempt.wait)
    state = dict(parse_qsl(urlsplit(attempt.url).query))["state"]
    answer = {"error": "access_denied"} | ({"state": state} if with_state else {})

    assert attempt.paste(redirect(site, attempt, **answer))

    with pytest.raises(MalError, match="did not allow access"):
        waiting.result(0.5)
    assert not is_logged_in()


@pytest.mark.parametrize(
    "address",
    [
        "",
        "not an address",
        "https://myanimelist.net/",
        "http://[",
        "?code=the-code",
        "?code=the-code&state=guess",
        "?error=access_denied&state=guess",
    ],
)
def test_paste_ignores_what_is_not_an_answer_to_us(worker, attempt, address):
    waiting = worker.submit(attempt.wait)

    assert not attempt.paste(address)
    with pytest.raises(TimeoutError):
        waiting.result(0.1)


def test_stray_requests_neither_block_nor_end_the_attempt(worker, attempt, monkeypatch):
    monkeypatch.setattr(login._Handler, "timeout", 30)  # so that waiting for the idle one shows
    waiting = worker.submit(attempt.wait)
    server = login.REDIRECT_URL.removesuffix("/callback")
    with idle_connection():
        for stray in ("/favicon.ico", "/callback", "/callback?code=evil&state=guess"):
            assert httpx.get(server + stray, timeout=5).status_code == 404
        with pytest.raises(TimeoutError):
            waiting.result(0.1)

        httpx.get(attempt.url, follow_redirects=True, timeout=5)
        assert waiting.result(2) is True


def test_browser_that_hangs_up_is_not_reported(attempt, monkeypatch, capfd):
    handled = threading.Event()
    finish = login._Server.shutdown_request
    monkeypatch.setattr(
        login._Server, "shutdown_request", lambda *args: (finish(*args), handled.set())
    )
    with idle_connection() as connection:
        connection.sendall(b"GET /")
        # Closing now resets the connection, in the middle of the request.
        connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))

    assert handled.wait(2)
    assert capfd.readouterr() == ("", "")


def test_attempt_on_a_taken_port_can_be_pasted(site):
    with socket.create_server(("127.0.0.1", urlsplit(login.REDIRECT_URL).port)):
        attempt = LoginAttempt(CLIENT_ID)
        assert attempt.paste(redirect(site, attempt))
        assert attempt.wait() is True


def test_close_ends_the_waiting(worker, attempt):
    waiting = worker.submit(attempt.wait)
    with pytest.raises(TimeoutError):
        waiting.result(0.1)

    attempt.close()

    assert waiting.result(0.5) is False
    assert not is_logged_in()


def test_close_does_not_wait_for_the_tokens(site, worker, attempt):
    site.gives_tokens.clear()
    waiting = worker.submit(attempt.wait)
    attempt.paste(redirect(site, attempt))
    assert site.asked_for_tokens.wait(2)

    attempt.close()

    assert waiting.result(0.5) is False
    site.gives_tokens.set()
    assert not is_logged_in()


def test_close_before_the_waiting_and_twice(site, attempt):
    attempt.close()
    attempt.close()

    assert attempt.paste(redirect(site, attempt))
    assert attempt.wait() is False
    assert not is_logged_in()


def test_close_after_the_login_keeps_it(site, attempt):
    attempt.paste(redirect(site, attempt))
    assert attempt.wait() is True

    attempt.close()

    assert is_logged_in()


def test_close_frees_the_port_for_the_next_attempt(attempt):
    with idle_connection():
        httpx.get(login.REDIRECT_URL)  # a finished connection stays on the port for a while too
        attempt.close()
        following = LoginAttempt(CLIENT_ID)
        try:
            page = httpx.get(following.url, follow_redirects=True)
            assert page.status_code == 200  # or wait() would never end
            assert following.wait() is True
        finally:
            following.close()


def test_no_browser_without_a_display(attempt, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(login, "_start_browser", pytest.fail)

    assert attempt.open_browser() is False


@pytest.mark.parametrize("desktop", ["DISPLAY", "WAYLAND_DISPLAY", "macOS"])
def test_browser_on_a_desktop(attempt, monkeypatch, desktop):
    opened = []
    monkeypatch.setattr(login, "_start_browser", lambda url: not opened.append(url))
    if desktop == "macOS":
        monkeypatch.setattr(sys, "platform", "darwin")
    else:
        monkeypatch.setenv(desktop, ":0")

    assert attempt.open_browser() is True
    assert opened == [attempt.url]


FAKE_BROWSER = """
import json, os, sys, time

null = os.stat(os.devnull).st_rdev
report = {
    "url": sys.argv[1],
    "silent": all(os.fstat(stream).st_rdev == null for stream in (0, 1, 2)),
    "session": os.getsid(0),
    "term": os.environ.get("TERM"),
}
with open(os.environ["REPORT"] + ".part", "w") as file:
    json.dump(report, file)
os.replace(file.name, os.environ["REPORT"])
deadline = time.monotonic() + 5
while os.environ.get("CLOSED") and not os.path.exists(os.environ["CLOSED"]):
    if time.monotonic() > deadline:
        break
    time.sleep(0.01)
"""


@pytest.fixture
def programs(tmp_path, monkeypatch):
    """A desktop on which only the programs in this empty directory can be found."""
    directory = tmp_path / "bin"
    directory.mkdir()
    monkeypatch.setenv("PATH", str(directory))
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.delenv("BROWSER", raising=False)
    monkeypatch.setattr(login, "_BROWSER_TIMEOUT", 10)  # nothing here stays open
    return directory


@pytest.fixture
def program(programs, tmp_path, monkeypatch):
    """A browser that writes down what it can reach. Returns where it does that."""
    script = tmp_path / "browser.py"
    script.write_text(FAKE_BROWSER)
    monkeypatch.setenv("BROWSER", shlex.join([sys.executable, str(script)]) + " %s")
    monkeypatch.setenv("REPORT", str(tmp_path / "report.json"))
    return tmp_path / "report.json"


def test_browser_is_kept_away_from_the_terminal(attempt, program):
    assert attempt.open_browser() is True

    report = json.loads(program.read_text())
    assert report["url"] == attempt.url
    assert report["silent"]
    assert report["session"] != os.getsid(0)  # so it cannot open /dev/tty either
    assert report["term"] is None  # or a text browser could be chosen


def test_browser_that_stays_open_is_not_waited_for(attempt, program, tmp_path, monkeypatch):
    closed = tmp_path / "closed"
    monkeypatch.setenv("CLOSED", str(closed))
    monkeypatch.setattr(login, "_BROWSER_TIMEOUT", 0.3)
    began = time.monotonic()
    try:
        assert attempt.open_browser() is True
        assert time.monotonic() - began < 2
    finally:
        closed.touch()


def shell_script(directory, name, commands):
    """A program that takes a moment, like the real ones, and then does this."""
    commands = f"/bin/sleep 0.2\n{commands}"
    path = directory / name
    path.write_text(f"#!/bin/sh\n{commands}\n")
    path.chmod(0o755)


@pytest.mark.skipif(sys.platform == "darwin", reason="macOS has a browser whatever PATH says")
def test_desktop_without_a_browser(attempt, programs):
    assert attempt.open_browser() is False


@pytest.mark.skipif(sys.platform == "darwin", reason="macOS does not use these")
@pytest.mark.parametrize(
    ("helper", "status", "opened"),
    [("xdg-open", 3, False), ("gio", 2, False), ("xdg-open", 0, True)],
)
def test_helper_that_finds_no_browser(attempt, programs, helper, status, opened):
    shell_script(programs, helper, f"exit {status}")

    assert attempt.open_browser() is opened


@pytest.mark.skipif(sys.platform == "darwin", reason="macOS does not use these")
def test_text_browser_of_the_user_is_not_used(attempt, programs, tmp_path, monkeypatch):
    used, told = tmp_path / "used", tmp_path / "told"
    shell_script(programs, "w3m", f": > '{used}'")  # without a terminal it succeeds unseen
    shell_script(programs, "xdg-open", f"printf %s \"$BROWSER\" > '{told}'")
    monkeypatch.setenv("BROWSER", "w3m")

    assert attempt.open_browser() is True
    assert not used.exists()
    assert told.read_text() == login._GRAPHICAL_BROWSERS  # or xdg-open picks a text browser


class WatchedLock:
    """A lock that tells when a thread has to wait for it."""

    def __init__(self):
        self.lock, self.waited_for = threading.Lock(), threading.Event()

    def __enter__(self):
        if not self.lock.acquire(blocking=False):
            self.waited_for.set()
            self.lock.acquire()

    def __exit__(self, *exc_info):
        self.lock.release()


@pytest.fixture
def pool():
    with ThreadPoolExecutor() as pool:
        yield pool


def watch_thread_lock(monkeypatch, name):
    """Return an event that is set when a thread has to wait for this lock."""
    lock = WatchedLock()
    monkeypatch.setitem(login._THREAD_LOCKS, name, lock)
    return lock.waited_for


@pytest.fixture
def waiting(monkeypatch):
    """Set when a request waits for a renewal that another thread is making."""
    return watch_thread_lock(monkeypatch, login._RENEWAL_LOCK)


@pytest.mark.parametrize("token", [{"renew_in": -1}, {"access": "revoked"}])
def test_requests_at_the_same_time_renew_once(site, pool, waiting, token):
    site.issued = 1
    save_token(**token)
    site.renews.clear()
    with open_account() as account:
        first = pool.submit(account.user_name)
        assert site.asked_to_renew.wait(2)
        second = pool.submit(account.user_name)
        assert waiting.wait(2)
        site.renews.set()

        assert (first.result(2), second.result(2)) == ("tester", "tester")
    assert site.renewals == ["refresh-1"]


def test_requests_that_waited_for_a_renewal_that_failed_do_not_try_again(site, pool, waiting):
    site.issued = 1
    site.broken = True
    save_token(renew_in=-1)
    site.renews.clear()
    with open_account() as account:
        first = pool.submit(account.user_name)
        assert site.asked_to_renew.wait(2)
        second = pool.submit(account.user_name)
        assert waiting.wait(2)
        site.renews.set()

        assert (first.result(2), second.result(2)) == ("tester", "tester")  # the old token works
        assert len(site.renewals) == 1
        account.user_name()  # a later request tries again
        assert len(site.renewals) == 2


@pytest.mark.parametrize("token", [{"renew_in": -1}, {"access": "access-1"}])
def test_token_renewed_by_somebody_else_is_used_instead(site, token):
    save_token(**token)
    with open_account() as account:
        site.issued = 2
        save_token(access="access-2", refresh="refresh-2")

        assert account.user_name() == "tester"
    assert site.renewals == []
    assert saved_token()["access"] == "access-2"


def test_second_login_object_waits_and_takes_the_renewed_token(site, pool, waiting):
    """What reconnect() leaves behind, a request that is running with the old Login."""
    site.issued = 1
    save_token(renew_in=-1)
    site.renews.clear()
    with open_account() as old, open_account() as new:
        first = pool.submit(old.user_name)
        assert site.asked_to_renew.wait(2)
        second = pool.submit(new.user_name)
        assert waiting.wait(2)
        site.renews.set()

        assert (first.result(2), second.result(2)) == ("tester", "tester")
    assert site.renewals == ["refresh-1"]


SECOND_PROGRAM = """
import fcntl, sys

from anime_cli import login, mal

mal.API, login.TOKEN_URL = sys.argv[1], sys.argv[2]
flock = fcntl.flock


def watched(file, operation):
    try:
        flock(file, operation | fcntl.LOCK_NB)
    except BlockingIOError:
        print("waiting", flush=True)
        flock(file, operation)


fcntl.flock = watched
with login.open_account() as account:
    print(account.user_name())
"""


def test_second_program_waits_and_takes_the_renewed_token(site, pool):
    site.issued = 1
    save_token(renew_in=-1)
    site.renews.clear()
    with open_account() as account:
        first = pool.submit(account.user_name)
        assert site.asked_to_renew.wait(2)
        command = [sys.executable, "-c", SECOND_PROGRAM, mal.API, login.TOKEN_URL]
        with subprocess.Popen(command, stdout=subprocess.PIPE, text=True) as second:
            rescue = threading.Timer(20, second.kill)  # or a program that hangs hangs the test
            rescue.start()
            said = second.stdout.readline()
            site.renews.set()
            said += second.stdout.read()
            rescue.cancel()

        assert (said, first.result(2)) == ("waiting\ntester\n", "tester")
    assert site.renewals == ["refresh-1"]


@pytest.mark.parametrize("token", [{"renew_in": -1}, {"access": "revoked"}])
def test_nothing_is_renewed_after_a_logout(site, token):
    site.issued = 1
    save_token(**token)
    with open_account() as account:
        log_out()

        with pytest.raises(LoginRequired):
            account.user_name()
    assert site.renewals == []
    assert not is_logged_in()


def test_logout_during_a_renewal_is_not_undone(site, pool):
    site.issued = 1
    save_token(renew_in=-1)
    site.renews.clear()
    with open_account() as account:
        request = pool.submit(account.user_name)
        assert site.asked_to_renew.wait(2)

        pool.submit(log_out).result(2)  # does not wait for the renewal
        site.renews.set()

        with pytest.raises(LoginRequired):
            request.result(2)
        with pytest.raises(LoginRequired):
            account.user_name()
    assert not is_logged_in()


LOGGING_OUT_PROGRAM = """
import fcntl

from anime_cli import login

flock = fcntl.flock


def watched(file, operation):
    try:
        flock(file, operation | fcntl.LOCK_NB)
    except BlockingIOError:
        print("waiting", flush=True)
        flock(file, operation)


fcntl.flock = watched
login.log_out()
"""


def hold_saving(monkeypatch, access):
    """Stop just before the token with this access token is written. Returns two events: one
    tells that it got there, the other lets it go on."""
    write = login.write_private
    writing, go_on = threading.Event(), threading.Event()

    def slow_write(path, text):
        if access in text:
            writing.set()
            assert go_on.wait(10)
        write(path, text)

    monkeypatch.setattr(login, "write_private", slow_write)
    return writing, go_on


@pytest.mark.parametrize("meanwhile", ["logout", "another login"])
def test_nothing_gets_between_looking_and_saving(site, pool, monkeypatch, meanwhile):
    """The renewed token is about to be written when the user does something."""
    writing, go_on = hold_saving(monkeypatch, "access-2")
    blocked = watch_thread_lock(monkeypatch, login._FILE_LOCK)
    site.issued = 1
    save_token(renew_in=-1)
    newer = login._Token("newer", "newer", time.time() + 3600)
    site.others = {"Bearer newer"}  # the request may go on with it
    with open_account() as account:
        request = pool.submit(account.user_name)
        assert writing.wait(2)
        doing = pool.submit(log_out if meanwhile == "logout" else newer.save)
        doing.add_done_callback(lambda _: blocked.set())  # it did not wait at all
        assert blocked.wait(2)
        go_on.set()
        doing.result(2)
        with suppress(LoginRequired):  # the request is sent before the logout, or not at all
            request.result(2)

    if meanwhile == "logout":
        assert not is_logged_in()
    else:
        assert saved_token()["access"] == "newer"


def test_logout_by_another_program_is_not_undone(site, pool, monkeypatch):
    writing, go_on = hold_saving(monkeypatch, "access-2")
    site.issued = 1
    save_token(renew_in=-1)
    with open_account() as account:
        request = pool.submit(account.user_name)
        assert writing.wait(2)
        command = [sys.executable, "-c", LOGGING_OUT_PROGRAM]
        with subprocess.Popen(command, stdout=subprocess.PIPE, text=True) as other:
            rescue = threading.Timer(20, other.kill)
            rescue.start()
            said = other.stdout.readline()  # ends without a line if it did not have to wait
            go_on.set()
            rescue.cancel()
        with suppress(LoginRequired):  # the request is sent before the logout, or not at all
            request.result(2)

    assert (said, other.returncode) == ("waiting\n", 0)
    assert not is_logged_in()


def test_login_saved_during_a_renewal_is_kept(site, pool, attempt):
    site.issued = 1
    save_token(renew_in=-1)
    site.renews.clear()
    with open_account() as account:
        request = pool.submit(account.user_name)
        assert site.asked_to_renew.wait(2)

        attempt.paste(redirect(site, attempt))
        assert pool.submit(attempt.wait).result(2)  # saving it does not wait for the renewal
        new = saved_token()
        site.others = {f"Bearer {new['access']}"}  # the stand-in forgets it with the renewal
        site.renews.set()

        assert request.result(2) == "tester"
    assert saved_token() == new
    assert site.asked[-1] == f"Bearer {new['access']}"  # it went on with the new login


@pytest.mark.parametrize("renew_in", [-1, 3600])  # before a request, or after its refusal
def test_login_saved_while_a_renewal_is_refused_is_used(site, pool, renew_in):
    """A new login revokes the old token, so the renewal that is under way fails."""
    site.issued = 1
    save_token(access="old", refresh="old", renew_in=renew_in)
    site.renews.clear()
    with open_account() as account:
        request = pool.submit(account.user_name)
        assert site.asked_to_renew.wait(2)
        save_token()  # the new one
        site.renews.set()

        assert request.result(2) == "tester"
    assert site.renewals == ["old"]


def test_saved_token_that_is_refused_too_is_renewed(site):
    site.issued = 1
    save_token(access="revoked")
    with open_account() as account:
        save_token(access="also-revoked")

        assert account.user_name() == "tester"
    assert site.renewals == ["refresh-1"]


def test_token_replaced_while_the_refused_request_was_under_way_is_used(site):
    site.issued = 1
    site.broken = True
    save_token(access="revoked", renew_in=-1)  # it cannot be renewed before it is sent
    with open_account() as account:
        auth = account._client.auth

        def another_request_renews_it(response):
            if response.status_code == 401:
                site.broken = False
                assert auth._renew(auth._token).result() is None

        account._client.event_hooks = {"response": [another_request_renews_it]}

        assert account.user_name() == "tester"
    assert len(site.renewals) == 2  # the one that failed and the other request's


def test_nothing_is_renewed_for_a_request_that_is_not_sent_again(site):
    site.issued = 1
    save_token(access="revoked")
    replacements = iter(["also-revoked", "revoked-too"])
    with open_account() as account:

        def somebody_else_replaces_it(response):
            if access := next(replacements, None):
                save_token(access=access)

        account._client.event_hooks = {"response": [somebody_else_replaces_it]}

        with pytest.raises(LoginRequired):
            account.user_name()
    assert len(site.asked) == 3
    assert site.renewals == []


def test_token_replaced_right_after_this_request_renewed_it_is_used(site):
    site.issued = 1
    save_token(renew_in=-1)
    with open_account() as account:

        def somebody_else_renews_it(request):
            account._client.event_hooks = {}  # only the first time it is sent
            site.issued = 3
            save_token(access="access-3", refresh="refresh-3")

        account._client.event_hooks = {"request": [somebody_else_renews_it]}

        assert account.user_name() == "tester"
    assert site.renewals == ["refresh-1"]


def test_renewal_that_is_still_running_is_waited_for(site, pool, waiting, monkeypatch):
    """Somebody else renews the token that was just renewed for this request: it is revoked
    before the new one has been saved."""
    monkeypatch.setattr(login, "RENEW_AFTER", -1)  # whatever is issued is due again at once
    writing, go_on = hold_saving(monkeypatch, "access-3")
    site.issued = 1
    save_token(renew_in=-1)

    def use_another_login():
        with open_account() as other:
            return other.user_name()

    with open_account() as account:
        others = []

        def somebody_else_starts_renewing(request):
            account._client.event_hooks = {}  # only the first time it is sent
            others.append(pool.submit(use_another_login))
            assert writing.wait(2)

        account._client.event_hooks = {"request": [somebody_else_starts_renewing]}
        request = pool.submit(account.user_name)
        assert waiting.wait(2)
        go_on.set()

        assert (request.result(2), others[0].result(2)) == ("tester", "tester")
    assert site.renewals == ["refresh-1", "refresh-2"]


@pytest.mark.parametrize("noticed_by", ["the change itself", "another request"])
def test_change_is_not_sent_as_a_newer_login_than_it_was_read_as(site, pool, attempt, noticed_by):
    """Or what one account's list said would be written to another one's."""
    site.issued = 1
    save_token()
    with open_account() as account:
        account.user_name()  # read as the first login
        attempt.paste(redirect(site, attempt))
        assert attempt.wait()  # a new login, perhaps as somebody else
        if noticed_by == "another request":
            pool.submit(account.user_name).result(2)

        with pytest.raises(MalError, match="login has changed"):
            account.update(1, {"num_watched_episodes": 1})
        assert site.changes == []

        account.user_name()  # read again, a change that follows from this is fine
        account.update(1, {"num_watched_episodes": 1})
    assert site.changes == ["Bearer access-2"]


def test_change_is_sent_after_a_renewal(site, monkeypatch):
    monkeypatch.setattr(login, "RENEW_AFTER", -1)  # every request renews first
    site.issued = 1
    save_token(renew_in=-1)
    with open_account() as account:
        account.user_name()
        account.update(1, {"num_watched_episodes": 1})

    assert site.changes == ["Bearer access-3"]


def test_requests_give_up_when_every_token_is_refused(site):
    site.issued = 1
    site.hates_all = True
    save_token()

    with open_account() as account, pytest.raises(LoginRequired):
        account.user_name()
    assert len(site.renewals) == 1


@pytest.mark.parametrize("renew_in", [-1, 3600])
def test_unreachable_renewal_is_an_outage_too(site, monkeypatch, renew_in):
    with socket.create_server(("127.0.0.1", 0)) as unused:
        port = unused.getsockname()[1]
    monkeypatch.setattr(login, "TOKEN_URL", f"http://127.0.0.1:{port}/token")
    site.issued = 1
    save_token(renew_in=renew_in)
    with open_account() as account:
        assert account.user_name() == "tester"  # due or not, the token is still good
        site.issued = 2  # now it is not
        with pytest.raises(MalError, match="Could not reach") as caught:
            account.user_name()
    assert caught.type is MalError


def test_renewed_token_that_cannot_be_saved_is_not_lost(site, monkeypatch):
    def full_disk(path, text):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(login, "RENEW_AFTER", -1)  # whatever is issued is due again at once
    site.issued = 1
    save_token(renew_in=-1)
    with open_account() as account:
        with monkeypatch.context() as patch:
            patch.setattr(login, "write_private", full_disk)
            with pytest.raises(MalError, match=r"Could not update.*No space left"):
                account.user_name()

        # The file still holds the revoked one, which is no news from anybody else.
        assert account.user_name() == "tester"
    assert site.renewals == ["refresh-1", "refresh-2"]
    assert saved_token()["access"] == "access-3"


def test_after_a_logout_elsewhere_nothing_is_sent(site):
    site.issued = 1
    save_token()
    with open_account() as account:
        account.user_name()
        log_out()  # in another terminal
        site.asked.clear()

        with pytest.raises(LoginRequired, match=r"needs your MyAnimeList account\.$") as caught:
            account.update(1, {"num_watched_episodes": 1})
        with pytest.raises(LoginRequired):
            account.user_name()
    assert site.asked == []
    assert not caught.value.expired  # "log in", not "log in again"


def test_after_another_login_elsewhere_requests_go_to_that_account(site):
    site.issued = 1
    site.others = {"Bearer somebody-else"}  # logging in as them leaves our tokens valid
    save_token()
    with open_account() as account:
        account.user_name()
        save_token(access="somebody-else", refresh="theirs")
        site.asked.clear()

        account.user_name()
    assert site.asked == ["Bearer somebody-else"]
    assert site.renewals == []


def test_own_renewal_is_not_taken_for_a_new_login(site, pool, monkeypatch):
    """The renewed token is in the file a moment before the program notes that it is its own."""
    later = [0]
    now = time.time
    clock = SimpleNamespace(time=lambda: now() + later[0], monotonic=time.monotonic)
    monkeypatch.setattr(login, "time", clock)
    write = login.write_private
    written, go_on = threading.Event(), threading.Event()

    def write_and_wait(path, text):
        write(path, text)
        if "access-2" in text:
            written.set()
            assert go_on.wait(5)

    monkeypatch.setattr(login, "write_private", write_and_wait)
    site.issued = 1
    save_token()
    with open_account() as account, ThreadPoolExecutor(1) as reader:
        account._client.auth._lock = noted = WatchedLock()
        reader.submit(account.user_name).result(2)  # reads with access-1
        later[0] = 10**5  # the token is due now
        renewing = pool.submit(account.user_name)
        assert written.wait(2)
        noted.waited_for.clear()
        changing = reader.submit(account.update, 1, {"num_watched_episodes": 1})
        changing.add_done_callback(lambda _: noted.waited_for.set())  # it did not wait at all
        assert noted.waited_for.wait(2)
        go_on.set()

        renewing.result(2)
        changing.result(2)
    assert site.changes == ["Bearer access-2"]


@contextmanager
def another_program(code, *args, api=None):
    """Run ``code`` as a program of its own, pointed at the stand-in."""
    command = [sys.executable, "-c", code, api or mal.API, login.TOKEN_URL, *args]
    pipe = subprocess.PIPE
    with subprocess.Popen(command, stdin=pipe, stdout=pipe, stderr=pipe, text=True) as process:
        rescue = threading.Timer(20, process.kill)  # or a program that hangs hangs the test
        rescue.start()
        try:
            yield process
        finally:
            rescue.cancel()
            process.kill()


ENDING_PROGRAM = """
import signal, sys, threading

from anime_cli import login, mal

mal.API, login.TOKEN_URL, how = sys.argv[1:4]
login._EXIT_WAIT = float(sys.argv[4])
install = signal.signal


def watched(number, handler):
    previous = install(number, handler)
    if number == signal.SIGTERM and handler == signal.SIG_IGN:
        print("waiting", flush=True)  # all three are ignored by now
    return previous


install(signal.SIGINT, signal.default_int_handler)  # whatever has been inherited
signal.signal = watched
account = login.open_account()
if how == "quit":  # like q in the interface, the request runs in a thread that is left behind
    threading.Thread(target=account.user_name, daemon=True).start()
    sys.stdin.readline()
else:  # like Ctrl+C in a command
    try:
        account.user_name()
    except KeyboardInterrupt:
        sys.exit(130)
"""


def end(program, how):
    if how == "quit":
        program.stdin.write("q\n")
        program.stdin.flush()
    else:
        program.send_signal(signal.SIGINT)


@pytest.mark.parametrize(("how", "status"), [("quit", 0), ("ctrl-c", 130)])
def test_end_of_the_program_waits_until_a_renewal_is_saved(site, how, status):
    site.issued = 1
    save_token(renew_in=-1)
    site.renews.clear()
    with another_program(ENDING_PROGRAM, how, "8") as program:
        assert site.asked_to_renew.wait(5)
        end(program, how)
        assert program.stdout.readline() == "waiting\n"
        for number in (signal.SIGINT, signal.SIGHUP, signal.SIGTERM):
            program.send_signal(number)  # none of these may cut the wait short
        site.renews.set()
        errors = program.communicate(timeout=10)[1]

    assert (program.returncode, errors) == (status, "")
    assert saved_token()["refresh"] == "refresh-2"


@pytest.mark.parametrize("how", ["quit", "ctrl-c"])
def test_end_of_the_program_does_not_wait_for_a_renewal_forever(site, how):
    site.issued = 1
    save_token(renew_in=-1)
    site.renews.clear()  # no answer for ten seconds
    with another_program(ENDING_PROGRAM, how, "0.5") as program:
        assert site.asked_to_renew.wait(5)
        end(program, how)
        assert program.stdout.readline() == "waiting\n"
        began = time.monotonic()
        errors = program.communicate(timeout=10)[1]
        waited = time.monotonic() - began
        site.renews.set()

    assert 0.3 < waited < 8  # an unlimited wait would take ten
    assert errors == ""


@pytest.mark.parametrize("how", ["quit", "ctrl-c"])
def test_end_of_the_program_does_not_wait_for_other_requests(how):
    save_token()  # not due
    with socket.create_server(("127.0.0.1", 0)) as silent:
        silent.settimeout(5)
        api = f"http://127.0.0.1:{silent.getsockname()[1]}/v2/"
        # The connection is only accepted once the request is under way.
        with another_program(ENDING_PROGRAM, how, "8", api=api) as program, silent.accept()[0]:
            end(program, how)
            output = program.communicate(timeout=5)

    assert output == ("", "")


def test_nothing_is_asked_for_that_could_not_be_saved_any_more(site, monkeypatch):
    monkeypatch.setattr(login, "_UNSAVED", login._Unsaved())
    site.issued = 1
    save_token(renew_in=-1)
    login._UNSAVED.finish()  # the program is ending

    with open_account() as account, pytest.raises(MalError, match="ending"):
        account.user_name()
    assert site.renewals == []


def test_request_waits_for_a_renewal_no_longer_than_for_its_own_answer(site):
    site.issued = 1
    save_token(access="revoked")
    site.renews.clear()
    with open_account(timeout=1) as account:
        began = time.monotonic()
        with pytest.raises(MalError, match="Could not reach MyAnimeList: timed out") as caught:
            account.user_name()
        assert time.monotonic() - began < 5
        assert caught.type is MalError
        assert site.asked_to_renew.wait(5)
        site.renews.set()
        with login._locked(login._RENEWAL_LOCK):  # the renewal has gone on, and has ended
            pass

        assert saved_token()["refresh"] == "refresh-2"
        assert account.user_name() == "tester"
    assert site.renewals == ["refresh-1"]


@pytest.mark.parametrize("due", [{}, {"renew_in": -1}], ids=["not due yet", "due already"])
def test_usual_request_waits_no_longer_for_the_new_token_than_for_its_answer(
    site, monkeypatch, due
):
    monkeypatch.setattr(login, "TIMEOUT", 2)  # the usual one
    site.issued = 1
    save_token(access="revoked", **due)
    with open_account(timeout=2) as account:
        with login._locked(login._RENEWAL_LOCK):  # as a renewal that hangs holds it
            began = time.monotonic()
            with pytest.raises(MalError, match="timed out"):
                account.user_name()
            assert time.monotonic() - began < 3.5
        assert site.asked_to_renew.wait(5)
        with login._locked(login._RENEWAL_LOCK):  # it has ended
            pass


def test_somebody_who_waits_does_not_wait_for_a_renewal_that_is_only_due(site):
    site.issued = 1
    save_token(renew_in=-1)
    site.renews.clear()
    with open_account(timeout=4) as account:
        began = time.monotonic()
        assert account.user_name() == "tester"  # with the old token, which is still good
        assert time.monotonic() - began < 2
        assert site.asked_to_renew.wait(2)
        site.renews.set()
        with login._locked(login._RENEWAL_LOCK):
            pass

        assert saved_token()["refresh"] == "refresh-2"
    assert site.renewals == ["refresh-1"]


def test_renewal_that_ends_the_old_token_under_a_request_is_waited_for(site):
    site.issued = 1
    save_token(renew_in=-1)
    with open_account(timeout=4) as account:

        def renewed_before_it_arrives(request):
            with login._locked(login._RENEWAL_LOCK):
                pass

        assert site.asked_to_renew.is_set() is False
        account._client.event_hooks = {
            "request": [lambda request: site.asked_to_renew.wait(2), renewed_before_it_arrives]
        }

        assert account.user_name() == "tester"
    assert site.asked == ["Bearer access-1", "Bearer access-2"]
    assert site.renewals == ["refresh-1"]


def account_path():
    return token_path().with_name("mal-account.json")


def log_in_as(site, name):
    """Log in with an attempt of its own, as the user of this name."""
    site.name = name
    attempt = LoginAttempt(CLIENT_ID)
    try:
        assert attempt.paste(redirect(site, attempt))
        assert attempt.wait()
    finally:
        attempt.close()


def test_account_since_is_when_another_account_took_over(site):
    log_in_as(site, "first")
    assert account_since() == 0.0  # what was watched before the first login belongs on its list
    log_out()
    log_in_as(site, "first")
    assert account_since() == 0.0

    before = time.time()
    log_out()  # which forgets the token, not whose it was
    log_in_as(site, "second")
    switched = account_since()
    assert before <= switched <= time.time()
    log_in_as(site, "second")
    assert account_since() == switched

    assert stat.S_IMODE(account_path().stat().st_mode) == 0o600
    assert set(saved_token()) == {"access", "refresh", "renew_at"}  # 0.2.0 takes no more


@pytest.mark.parametrize(
    "content", [None, "", "{}", "[]", '{"name": "a"}', '{"name": "a", "since": "x"}']
)
def test_account_that_cannot_be_read_never_took_over(content):
    if content is None:
        account_path().mkdir(parents=True)
    else:
        write_private(account_path(), content)

    assert account_since() == 0.0


def test_new_token_is_never_seen_with_the_old_moment(site, monkeypatch):
    log_in_as(site, "first")
    replace = os.replace
    moments = []

    def look_then_replace(source, target):
        if target == token_path():
            moments.append(account_since())  # what goes with the new token from now on
        replace(source, target)

    monkeypatch.setattr(os, "replace", look_then_replace)
    log_in_as(site, "second")

    assert moments == [account_since()]
    assert moments[0] > 0


def test_login_whose_account_cannot_be_asked_for_is_not_saved(site, attempt):
    site.hates_all = True  # the token is given out, the name is not
    attempt.paste(redirect(site, attempt))

    with pytest.raises(MalError):
        attempt.wait()
    assert not is_logged_in()
    assert not account_path().exists()


def test_close_does_not_wait_for_the_name(site, worker, attempt):
    site.gives_names.clear()
    waiting = worker.submit(attempt.wait)
    attempt.paste(redirect(site, attempt))
    assert site.asked_for_name.wait(2)

    attempt.close()

    assert waiting.result(0.5) is False
    site.gives_names.set()
    assert not is_logged_in()
    assert not account_path().exists()


def test_login_that_cannot_be_saved_is_said(site, attempt, monkeypatch):
    def full_disk(path, text):
        raise OSError("No space left")

    monkeypatch.setattr(login, "write_private", full_disk)
    attempt.paste(redirect(site, attempt))

    with pytest.raises(MalError, match=r"Could not save your login: No space left\."):
        attempt.wait()


def test_login_keeps_its_mark_when_this_program_renews_it(site, monkeypatch):
    monkeypatch.setattr(login, "RENEW_AFTER", -1)  # every request renews first
    site.issued = 1
    save_token(renew_in=-1)
    first = saved_login()
    write = login.write_private
    seen = []

    def write_and_look(path, text):
        write(path, text)
        seen.append(saved_login())  # another thread can ask at once

    monkeypatch.setattr(login, "write_private", write_and_look)
    with open_account() as account:
        account.user_name()
        account.user_name()

    assert site.renewals == ["refresh-1", "refresh-2"]
    assert seen == [first, first]
    assert saved_login() == first
    save_token(access="other", refresh="renewed elsewhere, or somebody else")
    assert saved_login() not in (first, None)


def test_another_login_has_another_mark(site):
    log_in_as(site, "tester")
    first = saved_login()
    log_out()
    assert saved_login() is None
    log_in_as(site, "tester")

    assert saved_login() not in (first, None)


@pytest.fixture
def unreadable(monkeypatch):
    """While this is set the token file cannot be opened, as after a run with sudo."""
    blocked = threading.Event()
    read_text = Path.read_text

    def read(path, *args, **kwargs):
        if blocked.is_set() and path == token_path():
            raise PermissionError(13, "Permission denied")
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read)
    return blocked


def test_login_that_cannot_be_read_counts_as_none(site, unreadable):
    site.issued = 1
    save_token()
    with open_account() as account:
        account.user_name()
        unreadable.set()
        site.asked.clear()

        with pytest.raises(LoginRequired, match=r"needs your MyAnimeList account\.$"):
            account.user_name()
    with pytest.raises(LoginRequired, match=r"needs your MyAnimeList account\.$"):
        open_account()
    assert saved_login() is None
    assert not is_logged_in()  # or a command that only watches would ask for the account
    assert site.asked == []

    log_in_as(site, "tester")  # replaces the file
    unreadable.clear()
    assert saved_token()["access"] == "access-2"


def test_renewal_saves_nothing_over_a_login_that_it_cannot_read(site, pool, unreadable):
    site.issued = 1
    save_token(renew_in=-1)
    site.renews.clear()
    with open_account() as account:
        request = pool.submit(account.user_name)
        assert site.asked_to_renew.wait(2)
        unreadable.set()
        site.renews.set()

        with pytest.raises(MalError, match=r"Could not update.*Permission denied"):
            request.result(2)
        unreadable.clear()
        assert saved_token()["refresh"] == "refresh-1"
        assert account.user_name() == "tester"  # what was not saved is not lost either
    assert site.renewals == ["refresh-1"]


def test_usual_request_outlasts_the_renewal_and_uses_the_old_token(site, monkeypatch):
    """The website, which renews, can hang while the API answers."""
    monkeypatch.setattr(login, "TIMEOUT", 1)  # what a renewal gets, and a usual request
    site.issued = 1
    save_token(renew_in=-1)
    site.renews.clear()
    with open_account(timeout=1) as account:
        assert account.user_name() == "tester"
    site.renews.set()
    with login._locked(login._RENEWAL_LOCK):  # or the renewal outlives the test
        pass
    assert site.renewals == ["refresh-1"]


def test_lock_file_that_root_has_made_does_not_stop_a_login(site, monkeypatch):
    """After a run with sudo the lock files are root's, and others can only read them."""
    opening = Path.open

    def open_as_another_user(path, mode="r", *args, **kwargs):
        if path.suffix == ".lock" and mode != "r":
            raise PermissionError(13, "Permission denied")
        return opening(path, mode, *args, **kwargs)

    save_token(renew_in=-1)
    for name in ("mal-token.lock", "mal-token.renewal.lock"):
        token_path().with_name(name).touch()
    monkeypatch.setattr(Path, "open", open_as_another_user)

    log_out()
    assert not is_logged_in()
    log_in_as(site, "tester")
    save_token(access="access-1", refresh="refresh-1", renew_in=-1)
    site.issued = 1
    with open_account() as account:
        assert account.user_name() == "tester"
    assert saved_token()["refresh"] == "refresh-2"
    lock = token_path().with_name("mal-token.renewal.lock")  # which root's runs use too
    with login._locked(login._RENEWAL_LOCK), opening(lock) as file, pytest.raises(BlockingIOError):
        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)


@pytest.mark.parametrize("failing", [1, 2])
def test_login_that_cannot_be_saved_changes_nothing(site, monkeypatch, failing):
    """Or the old account would stay logged in with another one noted as having taken over."""
    log_in_as(site, "first")
    before = token_path().read_text(), account_path().read_text()
    files = sorted(path.name for path in token_path().parent.iterdir())
    make = tempfile.NamedTemporaryFile
    made = []

    def full_disk(text):
        raise OSError(28, "No space left on device")

    def make_on_a_filling_disk(*args, **kwargs):
        made.append(make(*args, **kwargs))
        if len(made) == failing:
            monkeypatch.setattr(made[-1], "write", full_disk)
        return made[-1]

    monkeypatch.setattr(tempfile, "NamedTemporaryFile", make_on_a_filling_disk)
    with pytest.raises(MalError, match="Could not save your login"):
        log_in_as(site, "second")

    assert (token_path().read_text(), account_path().read_text()) == before
    assert sorted(path.name for path in token_path().parent.iterdir()) == files


def test_login_taken_over_during_a_renewal_stays(site, pool, unreadable):
    """Also when the renewed token then cannot be saved."""
    site.issued = 1
    site.others = {"Bearer somebody-else"}
    save_token(renew_in=-1)
    site.renews.clear()
    with open_account() as account:
        renewing = pool.submit(account.user_name)
        assert site.asked_to_renew.wait(2)
        save_token(access="somebody-else", refresh="theirs")
        account.user_name()  # takes the new login over while the renewal is still running
        unreadable.set()
        site.renews.set()
        with suppress(MalError):
            renewing.result(2)
        unreadable.clear()
        site.asked.clear()

        account.user_name()
    assert site.asked == ["Bearer somebody-else"]


def test_renewal_that_failed_is_not_tried_again_by_the_same_request(site):
    site.issued = 1
    site.broken = True
    save_token(access="revoked", renew_in=-1)
    with open_account(timeout=4) as account:

        def wait_until_the_renewal_has_ended(request):
            assert site.asked_to_renew.wait(2)
            with login._locked(login._RENEWAL_LOCK):
                pass

        account._client.event_hooks = {"request": [wait_until_the_renewal_has_ended]}
        with pytest.raises(MalError, match="HTTP 503"):
            account.user_name()
    assert len(site.renewals) == 1


def test_reason_is_kept_when_a_lock_file_cannot_be_made(monkeypatch):
    opening = Path.open

    def no_new_files_here(path, mode="r", *args, **kwargs):
        if mode != "r":
            raise PermissionError(13, "Permission denied")
        return opening(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", no_new_files_here)

    with pytest.raises(PermissionError):  # not that the file is missing
        log_out()


def test_no_request_waits_forever_for_whoever_holds_the_renewal(site, monkeypatch):
    """A program that is stopped with Ctrl+Z in the middle of a renewal keeps holding it."""
    monkeypatch.setattr(login, "TIMEOUT", 1)  # the usual one
    site.issued = 1
    save_token(renew_in=-1)
    with open_account(timeout=1) as account:
        with login._locked(login._RENEWAL_LOCK):
            assert account.user_name() == "tester"  # due, but the old token is still good
            site.issued = 2  # now it is not
            with pytest.raises(MalError, match="timed out"):
                account.user_name()
        assert site.asked_to_renew.wait(2)
        with login._locked(login._RENEWAL_LOCK):
            pass


def test_lock_file_that_cannot_even_be_read_does_not_stop_a_login(site, monkeypatch):
    """With a umask like 077 a run with sudo leaves lock files that only root can open."""
    opening = Path.open
    theirs = [token_path().with_name(name) for name in ("mal-token.lock", "mal-token.renewal.lock")]

    def open_as_another_user(path, *args, **kwargs):
        if path in theirs:
            raise PermissionError(13, "Permission denied")
        return opening(path, *args, **kwargs)

    save_token(renew_in=-1)
    for path in theirs:
        path.touch()
    monkeypatch.setattr(Path, "open", open_as_another_user)

    log_out()
    assert not is_logged_in()
    log_in_as(site, "tester")
    save_token(access="access-1", refresh="refresh-1", renew_in=-1)
    site.issued = 1
    with open_account() as account:
        assert account.user_name() == "tester"
    assert saved_token()["refresh"] == "refresh-2"
    with login._locked(login._RENEWAL_LOCK):  # which all programs of this user share
        own = token_path().with_name(f"mal-token.renewal.lock.{os.getuid()}")
        with own.open() as file, pytest.raises(BlockingIOError):
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
