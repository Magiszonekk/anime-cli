import stat
from functools import partial

import httpx
import pytest

from anime_cli import credentials
from anime_cli.credentials import client_id_path, connect
from anime_cli.mal import MalError, MyAnimeList

GOOD = "0123456789abcdef" * 2


@pytest.fixture(autouse=True)
def mal(monkeypatch, tmp_path):
    """Make MyAnimeList accept only one Client ID."""

    def answer(request):
        if request.headers["X-MAL-CLIENT-ID"] == GOOD:
            return httpx.Response(200, json={"data": [], "paging": {}})
        return httpx.Response(400, json={"message": "Invalid client id", "error": "bad_request"})

    fake = partial(MyAnimeList, transport=httpx.MockTransport(answer))
    monkeypatch.setattr(credentials, "MyAnimeList", fake)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))


@pytest.fixture
def typed(monkeypatch):
    def prepare(*lines):
        pending = list(lines)

        def read(prompt):
            if not pending:
                raise EOFError
            return pending.pop(0)

        monkeypatch.setattr("builtins.input", read)

    return prepare


def test_client_id_is_asked_for_once_and_kept_private(typed):
    typed(f" {GOOD} ")
    connect().close()

    assert client_id_path().read_text() == GOOD
    assert stat.S_IMODE(client_id_path().stat().st_mode) == 0o600
    typed()  # asking again would now fail
    connect().close()


@pytest.mark.parametrize("wrong", ["", "0" * 32, "two words", "żółw"])
def test_wrong_client_id_is_not_accepted(typed, capsys, wrong):
    typed(wrong, GOOD)
    connect().close()

    assert "does not know this Client ID" in capsys.readouterr().out
    assert client_id_path().read_text() == GOOD


def test_nothing_is_saved_without_a_client_id(typed):
    typed("0" * 32)

    with pytest.raises(MalError, match="without a Client ID"):
        connect()
    assert not client_id_path().exists()
