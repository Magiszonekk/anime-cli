"""The user's own Client ID for MyAnimeList."""

import os
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from platformdirs import user_config_path

from anime_cli.mal import InvalidClientId, MalError, MyAnimeList

REDIRECT_URL = "http://localhost:8765/callback"
# The agreement for the API wants users to agree to one before they connect their account.
PRIVACY = "https://github.com/Magiszonekk/anime-cli/blob/main/PRIVACY.md"

INSTRUCTIONS = f"""\
This needs a MyAnimeList Client ID. Their rules do not allow sharing one, so you need your own:
  1. Create an application at https://myanimelist.net/apiconfig
  2. Set App Type to "other" and App Redirect URL to {REDIRECT_URL}
  3. Paste its Client ID here.
With that you agree to the privacy policy of anime-cli:
  {PRIVACY}
"""


def client_id_path() -> Path:
    return user_config_path("anime-cli", appauthor=False) / "mal-client-id"


def load_client_id() -> str | None:
    """Return the saved Client ID, None when there is none.

    A file with something else in it counts as none, it must not end up in an error message.
    So does a file that cannot be opened, saving a new one replaces it.
    """
    try:
        client_id = client_id_path().read_text(errors="replace").strip()
    except OSError:  # there is no file, or a run with sudo has left it to root
        return None
    return client_id if _could_be_one(client_id) else None


def save_client_id(client_id: str) -> None:
    """Check a Client ID and save it. Raises ``InvalidClientId`` if MyAnimeList does not know it."""
    client_id = client_id.strip()
    if not _could_be_one(client_id):
        raise InvalidClientId("A Client ID is made of letters and digits only.")
    with MyAnimeList(client_id) as mal:
        mal.check_client_id()
    write_private(client_id_path(), client_id)


def _could_be_one(client_id: str) -> bool:
    return client_id.isascii() and client_id.isalnum()  # nothing else may go into a header


def get_client_id() -> str:
    """Return the Client ID, after asking for it if there is none yet."""
    while not (client_id := load_client_id()):
        _ask_for_client_id()
    return client_id


def connect() -> MyAnimeList:
    """Open MyAnimeList without an account, which is enough for public data."""
    return MyAnimeList(get_client_id())


def _ask_for_client_id() -> None:
    """Ask in the terminal until a Client ID has been saved."""
    print(INSTRUCTIONS)
    while True:
        try:
            save_client_id(input("Client ID: "))
            return
        except EOFError:
            raise MalError("MyAnimeList cannot be used without a Client ID.") from None
        except InvalidClientId:
            print("MyAnimeList does not know this Client ID.")


def write_private(path: Path, text: str) -> None:
    """Replace a file with one that only the user can read."""
    with replacing_privately(path, text):
        pass


@contextmanager
def replacing_privately(path: Path, text: str) -> Iterator[None]:
    """Like write_private(), but the file takes its place only once the block has ended well."""
    path.parent.mkdir(parents=True, exist_ok=True)
    name = None
    try:
        # Temporary files are created with these permissions, never readable by others.
        with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as file:
            name = file.name
            file.write(text)
        yield
        os.replace(name, path)
    finally:
        if name is not None:
            Path(name).unlink(missing_ok=True)  # it is still there if anything has failed
