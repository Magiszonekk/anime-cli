"""Shared by all tests."""

import pytest


@pytest.fixture
def anyio_backend():
    """What runs the tests that are coroutines, they are marked with pytest.mark.anyio."""
    return "asyncio"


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
