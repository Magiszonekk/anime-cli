"""The user's own Client ID for MyAnimeList."""

import os
import tempfile
from pathlib import Path

from platformdirs import user_config_path

from anime_cli.mal import InvalidClientId, MalError, MyAnimeList

REDIRECT_URL = "http://localhost:8765/callback"

INSTRUCTIONS = f"""\
This needs a MyAnimeList Client ID. Their rules do not allow sharing one, so you need your own:
  1. Create an application at https://myanimelist.net/apiconfig
  2. Set App Type to "other" and App Redirect URL to {REDIRECT_URL}
  3. Paste its Client ID here.
"""


def client_id_path() -> Path:
    return user_config_path("anime-cli", appauthor=False) / "mal-client-id"


def load_client_id() -> str | None:
    """Return the saved Client ID, None when there is none."""
    raise NotImplementedError


def save_client_id(client_id: str) -> None:
    """Check a Client ID and save it. Raises ``InvalidClientId`` if MyAnimeList does not know it."""
    raise NotImplementedError


def get_client_id() -> str:
    """Return the Client ID, after asking for it if there is none yet."""
    path = client_id_path()
    client_id = path.read_text().strip() if path.exists() else ""
    if not client_id:
        client_id = _ask_for_client_id()
        write_private(path, client_id)
    return client_id


def connect() -> MyAnimeList:
    """Open MyAnimeList without an account, which is enough for public data."""
    return MyAnimeList(get_client_id())


def _ask_for_client_id() -> str:
    print(INSTRUCTIONS)
    while True:
        try:
            client_id = input("Client ID: ").strip()
        except EOFError:
            raise MalError("MyAnimeList cannot be used without a Client ID.") from None
        if client_id.isascii() and client_id.isalnum() and _is_known(client_id):
            return client_id
        print("MyAnimeList does not know this Client ID.")


def _is_known(client_id: str) -> bool:
    with MyAnimeList(client_id) as mal:
        try:
            mal.check_client_id()
        except InvalidClientId:
            return False
    return True


def write_private(path: Path, text: str) -> None:
    """Replace a file with one that only the user can read."""
    path.parent.mkdir(parents=True, exist_ok=True)
    # Temporary files are created with these permissions, so it is never readable by others.
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as file:
        file.write(text)
    os.replace(file.name, path)
