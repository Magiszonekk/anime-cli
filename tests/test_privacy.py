"""The privacy policy has to say what the program really does."""

from pathlib import Path

from anime_cli import credentials, login
from anime_cli.history import History
from anime_cli.tui import settings

POLICY = Path(__file__).parents[1] / "PRIVACY.md"


def test_the_program_leads_to_the_policy():
    assert credentials.PRIVACY.endswith(f"/Magiszonekk/anime-cli/blob/main/{POLICY.name}")


def test_the_policy_names_every_file_that_is_kept():
    token = login.token_path()
    with History():
        kept = [*token.parent.glob("*.db"), token, token.with_name(login._ACCOUNT_FILE)]
    kept += [credentials.client_id_path(), settings._path()]

    text = POLICY.read_text()
    assert len(kept) == 5
    for path in kept:
        assert f"/anime-cli/{path.name}`" in text
