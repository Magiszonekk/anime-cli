"""Session.play with a fake site and player."""

import threading
from contextlib import contextmanager
from dataclasses import replace

import pytest
from fakes import FRIEREN, LENGTH, FakePlayer, FakeSite, watched

from anime_cli import player
from anime_cli.history import History, HistoryError
from anime_cli.models import Audio
from anime_cli.player import PlayerError
from anime_cli.session import Session, TitleNotFound, open_title


class Tracker:
    """Notes when it is asked to send, and what was already true then."""

    def __init__(self):
        self.listed = None
        self.on_send = lambda: None

    def status(self, anime):
        return self.listed

    def send(self):
        self.on_send()


@pytest.fixture
def viewer(monkeypatch):
    viewer = FakePlayer()
    monkeypatch.setattr(player, "play", viewer.play)
    return viewer


@pytest.fixture
def history():
    with History() as history:
        yield history


@pytest.fixture
def site():
    return FakeSite()


@pytest.fixture
def tracker():
    return Tracker()


@pytest.fixture
def session(site, history, tracker):
    return Session(site, history, tracker, FRIEREN)


def test_a_title_that_the_site_does_not_have_is_reported_without_a_command(site):
    elsewhere = replace(FRIEREN, provider="myanimelist", mal_id=1)

    with pytest.raises(TitleNotFound) as caught:
        open_title(site, elsewhere, Audio.SUB)

    assert str(caught.value) == 'Could not find "Frieren" on fake.'


def test_no_player_opens_when_the_end_is_asked_for_during_the_lookup(session, site, viewer):
    stop = threading.Event()
    lookup = site.streams

    def streams(*args):
        stop.set()
        return lookup(*args)

    site.streams = streams
    saved = []

    assert session.play(session.episode(1), stop=stop, on_saved=saved.append) is None
    assert viewer.titles == []
    assert saved == []


def test_no_player_opens_when_the_end_is_asked_for_while_waiting_for_the_lock(session, viewer):
    stop = threading.Event()

    @contextmanager
    def lock():
        stop.set()
        yield

    assert session.play(session.episode(1), stop=stop, player_lock=lock()) is None
    assert viewer.titles == []


def test_position_is_saved_and_reported_before_mal_is_told(session, tracker, viewer, history):
    viewer.stops = [LENGTH]
    steps = []

    @contextmanager
    def lock():
        steps.append("lock")
        yield
        steps.append("unlock")

    tracker.on_send = lambda: steps.append(("send", history.progress(FRIEREN)[1].position))

    progress = session.play(
        session.episode(1),
        player_lock=lock(),
        on_saved=lambda progress: steps.append(("saved", progress.position)),
    )

    assert progress.finished
    assert steps == ["lock", ("saved", LENGTH), "unlock", ("send", LENGTH)]


def test_saved_is_reported_after_a_failed_playback_too(session, viewer):
    viewer.stops = [PlayerError("Nothing works.")]
    saved = []

    with pytest.raises(PlayerError):
        session.play(session.episode(1), on_saved=saved.append)

    assert saved == [None]


def test_what_the_player_reports_is_passed_on(session, monkeypatch):
    stop = threading.Event()

    def play(streams, title, start, on_progress, on_stream, on_pause, on_picture, stop):
        on_stream(streams[0])
        on_progress(100, LENGTH)
        on_picture()
        on_pause(True)
        assert not stop.is_set()
        return player.Ending.STOPPED

    monkeypatch.setattr(player, "play", play)
    reports = []

    session.play(
        session.episode(1),
        on_stream=lambda stream: reports.append(stream.height),
        on_progress=lambda *progress: reports.append(progress),
        on_pause=reports.append,
        on_picture=lambda: reports.append("picture"),
        stop=stop,
    )

    assert reports == [1080, (100, LENGTH), "picture", True]


def test_quality_can_change_after_the_session_was_opened(session, viewer):
    viewer.stops = [600]
    session.max_height = 480

    session.play(session.episode(1))

    assert [url.rsplit("/", 1)[1] for url in viewer.urls[0]] == ["480", "720", "1080"]


def test_up_next_counts_what_was_watched_elsewhere(site, history, tracker):
    tracker.listed = watched("watching", 2)

    assert Session(site, history, tracker, FRIEREN).up_next().number == 2.5


def test_a_pause_and_a_jump_while_paused_are_saved_at_once(session, history, monkeypatch):
    saved = []

    def note():
        progress = history.progress(FRIEREN).get(1)
        saved.append(progress and progress.position)

    def play(streams, title, start, on_progress, on_pause, **kwargs):
        on_progress(600, LENGTH)
        note()  # too soon after the start for the regular save
        on_pause(True)
        note()
        on_progress(900, LENGTH)  # the viewer jumps
        note()
        return player.Ending.STOPPED

    monkeypatch.setattr(player, "play", play)

    session.play(session.episode(1))

    assert saved == [None, 600, 900]


class FullDisk:
    """A history that cannot be written to for the first ``failures`` times."""

    def __init__(self, history, failures):
        self.progress = history.progress
        self._record, self._failures = history.record, failures

    def record(self, *args):
        if self._failures:
            self._failures -= 1
            raise HistoryError("Cannot use the watch history: the disk is full.")
        self._record(*args)


def test_a_save_that_fails_is_tried_again_while_the_episode_goes_on(
    site, history, tracker, monkeypatch
):
    session = Session(site, FullDisk(history, failures=1), tracker, FRIEREN)
    saved = []

    def note():
        progress = history.progress(FRIEREN).get(1)
        saved.append(progress and progress.position)

    def play(streams, title, start, on_progress, on_pause, **kwargs):
        on_progress(600, LENGTH)
        on_pause(True)  # this save fails
        note()
        on_progress(900, LENGTH)
        note()
        return player.Ending.STOPPED

    monkeypatch.setattr(player, "play", play)

    assert session.play(session.episode(1)).position == 900
    assert saved == [None, 900]


def test_a_position_that_cannot_be_saved_at_the_end_is_an_error(site, history, tracker, viewer):
    viewer.stops = [600]
    session = Session(site, FullDisk(history, failures=99), tracker, FRIEREN)

    with pytest.raises(HistoryError, match="the disk is full"):
        session.play(session.episode(1))


def test_a_save_that_fails_slowly_is_not_tried_again_right_away(
    site, history, tracker, monkeypatch
):
    now = 0.0
    tries = []

    class Locked:
        progress = history.progress

        def record(self, *args):
            nonlocal now
            tries.append(now)
            now += 5  # waiting for the database
            raise HistoryError("Cannot use the watch history: database is locked.")

    def play(streams, title, start, on_progress, **kwargs):
        nonlocal now
        for _ in range(9):
            now += 1
            on_progress(600 + now, LENGTH)
        return player.Ending.STOPPED

    monkeypatch.setattr("anime_cli.session.time.monotonic", lambda: now)
    monkeypatch.setattr(player, "play", play)
    session = Session(site, Locked(), tracker, FRIEREN)

    with pytest.raises(HistoryError):
        session.play(session.episode(1))

    assert len(tries) == 2  # once while playing, and once at the end
