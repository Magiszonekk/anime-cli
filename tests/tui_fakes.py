"""The real interface over stand-ins for the network and mpv, for the tests of its screens."""

import time
from io import BytesIO

from fakes import FakeCovers, FakeMal, FakePlayer, FakeSite, Today
from PIL import Image

from anime_cli import player
from anime_cli.history import History
from anime_cli.tui import backend
from anime_cli.tui.app import AnimeApp

WAIT = 20.0  # seconds, far more than anything here needs


class World:
    """Everything around the interface. Tests get one from the fixture ``world``.

    The app, the backend, the playback and the history are the real ones. Whether there is a
    Client ID and a login has to be set before start(), or be followed by app.account_changed().
    """

    def __init__(self, monkeypatch):
        self.client_id = "id"  # None when the user has not entered one yet
        self.mal = FakeMal()
        self.covers = FakeCovers()
        self.site = FakeSite()
        self.viewer = FakePlayer()
        self.viewer.holds = True  # episodes play until the test or the program ends them
        self.history = History()
        self.app = None
        monkeypatch.setattr(backend, "load_client_id", lambda: self.client_id)
        monkeypatch.setattr(backend, "open_account", self.mal.open_account)
        monkeypatch.setattr(backend, "MyAnimeList", lambda client_id: self.mal)
        monkeypatch.setattr(backend, "Covers", lambda: self.covers)
        monkeypatch.setenv("TERM", "xterm-256color")  # wherever the tests are run
        monkeypatch.setattr(backend, "date", Today)
        monkeypatch.setattr(player, "play", self.viewer.play)
        monkeypatch.setattr(AnimeApp, "NOTIFICATION_TIMEOUT", 60.0)  # none runs out mid-test

    def start(self):
        """Make the app, for ``async with world.start().run_test(size=...) as pilot``.

        Textual shows notifications in tests only with run_test(notifications=True).
        """
        self.app = AnimeApp(self.history, self.site)
        return self.app

    def close(self):
        self.mal.responds.set()
        self.covers.responds.set()
        self.site.responds.set()
        if self.app is not None:
            self.app.playback.close()
            self.app.backend.close()
        self.history.close()


def picture(colour="red", size=(425, 600)):
    """The data of a cover in one colour, for ``world.covers.pictures``."""
    data = BytesIO()
    Image.new("RGB", size, colour).save(data, "PNG")
    return data.getvalue()


async def until(pilot, condition, what="it"):
    """Let the interface go on until a condition holds."""
    deadline = time.monotonic() + WAIT
    while not condition():
        assert time.monotonic() < deadline, f"{what} did not happen:\n{screen_text(pilot.app)}"
        await pilot.pause(0.01)


async def wait_for(pilot, text):
    """Wait until a text is on the screen."""
    await until(pilot, lambda: text in screen_text(pilot.app), repr(text))


def screen_text(app):
    """What the screen on top shows, without colours and empty lines."""
    lines = [strip.text.rstrip() for strip in app.screen._compositor.render_strips()]
    return "\n".join(filter(None, lines))
