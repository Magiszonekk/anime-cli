"""The whole login against a local stand-in for MyAnimeList."""

import json
import os
import socket
import stat
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlencode, urlsplit

import httpx
import pytest

from anime_cli import login, mal
from anime_cli.credentials import client_id_path, write_private
from anime_cli.login import is_logged_in, log_in, log_out, open_account, token_path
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


@pytest.fixture(autouse=True)
def site(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    write_private(client_id_path(), CLIENT_ID)
    with socket.create_server(("127.0.0.1", 0)) as unused:
        port = unused.getsockname()[1]
    with Site() as site:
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

    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setattr("webbrowser.open", open_page)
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
