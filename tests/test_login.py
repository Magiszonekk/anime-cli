"""The whole login against a local stand-in for MyAnimeList."""

import json
import os
import shlex
import socket
import stat
import struct
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlencode, urlsplit

import httpx
import pytest

from anime_cli import login, mal
from anime_cli.credentials import client_id_path, write_private
from anime_cli.login import (
    LoginAttempt,
    is_logged_in,
    log_in,
    log_out,
    open_account,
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
        elif self.headers["Authorization"] == f"Bearer access-{site.issued}":
            self.answer(200, {"id": 1, "name": "tester"})
        else:
            self.answer(401, {"error": "invalid_token"})

    def do_POST(self):
        site = self.server
        site.asked_for_tokens.set()
        site.gives_tokens.wait(5)
        form = dict(parse_qsl(self.rfile.read(int(self.headers["Content-Length"])).decode()))
        if form["grant_type"] == "refresh_token":
            proof = {"refresh_token": f"refresh-{site.issued}"}
        else:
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

    with pytest.raises(LoginRequired, match="anime login"):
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
