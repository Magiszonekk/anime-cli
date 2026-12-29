import stat
from functools import partial
from pathlib import Path

import httpx
import pytest

from anime_cli import credentials
from anime_cli.credentials import (
    client_id_path,
    connect,
    load_client_id,
    save_client_id,
    write_private,
)
from anime_cli.mal import InvalidClientId, MalError, MyAnimeList

GOOD = "0123456789abcdef" * 2


@pytest.fixture(autouse=True)
def mal(monkeypatch, tmp_path):
    """Make MyAnimeList accept only one Client ID. Returns the requests it gets."""
    requests = []

    def answer(request):
        requests.append(request)
        if request.headers["X-MAL-CLIENT-ID"] == GOOD:
            return httpx.Response(200, json={"data": [], "paging": {}})
        return httpx.Response(400, json={"message": "Invalid client id", "error": "bad_request"})

    fake = partial(MyAnimeList, transport=httpx.MockTransport(answer))
    monkeypatch.setattr(credentials, "MyAnimeList", fake)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    return requests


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


def test_whoever_is_asked_for_a_client_id_is_led_to_the_privacy_policy(typed, capsys):
    typed(GOOD)
    connect().close()

    assert credentials.PRIVACY in capsys.readouterr().out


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


@pytest.mark.parametrize(
    ("content", "client_id"),
    [
        (None, None),
        ("", None),
        (" \n", None),
        (f"{GOOD}\n", GOOD),
        (f"{GOOD}\nsecond-line\n", None),
        ("abc-123", None),
        ("żółw", None),
    ],
)
def test_loading_the_client_id(content, client_id):
    if content is not None:
        write_private(client_id_path(), content)

    assert load_client_id() == client_id


def test_client_id_is_checked_before_it_is_saved(mal):
    save_client_id(f"  {GOOD}\n")

    assert [request.headers["X-MAL-CLIENT-ID"] for request in mal] == [GOOD]
    assert load_client_id() == GOOD
    assert stat.S_IMODE(client_id_path().stat().st_mode) == 0o600


@pytest.mark.parametrize("wrong", ["", "  ", "two words", "żółw", "abc\r\nHost: x", "abc-123"])
def test_what_cannot_be_a_client_id_is_not_sent(mal, wrong):
    with pytest.raises(InvalidClientId, match="letters and digits"):
        save_client_id(wrong)

    assert mal == []
    assert load_client_id() is None


def test_unknown_client_id_does_not_replace_the_saved_one():
    save_client_id(GOOD)

    with pytest.raises(InvalidClientId):
        save_client_id("0" * 32)
    assert load_client_id() == GOOD


def test_client_id_that_cannot_be_checked_is_not_saved(monkeypatch, typed):
    def answer(request):
        raise httpx.ConnectError("no network")

    offline = partial(MyAnimeList, transport=httpx.MockTransport(answer))
    monkeypatch.setattr(credentials, "MyAnimeList", offline)
    typed(GOOD)

    for attempt in (partial(save_client_id, GOOD), connect):
        with pytest.raises(MalError, match="Could not reach") as caught:
            attempt()
        assert caught.type is MalError
    assert load_client_id() is None


def test_client_id_file_of_other_bytes_counts_as_none():
    write_private(client_id_path(), "")
    client_id_path().write_bytes(b"\xff\xfe\x00")

    assert load_client_id() is None


def test_client_id_file_with_something_else_is_asked_for_again(typed):
    write_private(client_id_path(), "abc123\nHost: x\n")
    typed(GOOD)

    connect().close()

    assert client_id_path().read_text() == GOOD


@pytest.mark.parametrize("failing", ["write", "replace"])
def test_no_temporary_file_is_left_when_saving_fails(monkeypatch, tmp_path, failing):
    target = tmp_path / "private" / "file"
    write_private(target, "old")

    def full_disk(*args):
        raise OSError(28, "No space left on device")

    if failing == "write":
        make = credentials.tempfile.NamedTemporaryFile

        def make_on_full_disk(*args, **kwargs):
            file = make(*args, **kwargs)
            monkeypatch.setattr(file, "write", full_disk)
            return file

        monkeypatch.setattr(credentials.tempfile, "NamedTemporaryFile", make_on_full_disk)
    else:
        monkeypatch.setattr(credentials.os, "replace", full_disk)

    with pytest.raises(OSError, match="No space left"):
        write_private(target, "new")
    assert [path.name for path in target.parent.iterdir()] == ["file"]
    assert target.read_text() == "old"


def test_client_id_file_that_cannot_be_opened_is_replaced(monkeypatch, typed):
    """A run with sudo can leave it to root."""
    write_private(client_id_path(), GOOD)
    read_text = Path.read_text
    theirs = [True]

    def read(path, *args, **kwargs):
        if theirs and path == client_id_path():
            raise PermissionError(13, "Permission denied")
        return read_text(path, *args, **kwargs)

    def save_as_the_user(path, text):
        write_private(path, text)
        theirs.clear()  # the new file is the user's own

    monkeypatch.setattr(Path, "read_text", read)
    monkeypatch.setattr(credentials, "write_private", save_as_the_user)
    assert load_client_id() is None
    typed(GOOD)

    connect().close()

    assert load_client_id() == GOOD
