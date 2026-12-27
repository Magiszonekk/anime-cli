"""Shared by all tests."""

import pytest


@pytest.fixture
def anyio_backend():
    """What runs the tests that are coroutines, they are marked with pytest.mark.anyio."""
    return "asyncio"


@pytest.fixture(autouse=True, scope="session")
def nobodys_home(tmp_path_factory):
    """Where a thread that outlives its test ends up, and not at the real login of somebody."""
    with pytest.MonkeyPatch.context() as patch:
        home = tmp_path_factory.mktemp("home")
        patch.setenv("XDG_DATA_HOME", str(home / "data"))
        patch.setenv("XDG_CONFIG_HOME", str(home / "config"))
        yield


@pytest.fixture(autouse=True)
def private_home(tmp_path, monkeypatch):
    """Keep the tests away from the history, the login and the settings of whoever runs them."""
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))


@pytest.fixture
def world(monkeypatch):
    """Everything around the full-screen interface, see tui_fakes.World."""
    from tui_fakes import World  # it imports Textual, which is slow

    world = World(monkeypatch)
    yield world
    world.close()
