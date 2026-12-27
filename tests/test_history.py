import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from functools import partial
from threading import Barrier, Event, Lock
from types import SimpleNamespace

import pytest

from anime_cli import history as history_module
from anime_cli.history import MIGRATIONS, History, HistoryError
from anime_cli.models import Anime, Audio

LENGTH = 1440.0
FRIEREN = Anime(
    provider="site-a",
    provider_id="frieren",
    title="Frieren: Beyond Journey's End",
    mal_id=52991,
    anilist_id=154587,
    kind="TV",
    year=2023,
    episode_count=28,
)
ONE_PIECE = Anime(provider="site-a", provider_id="one-piece", title="One Piece", mal_id=21)


@pytest.fixture
def history(tmp_path):
    with History(tmp_path / "history.db") as history:
        yield history


def test_remembers_where_an_episode_was_stopped(history):
    history.record(FRIEREN, 3, 754.2, LENGTH, Audio.DUB)

    [entry] = history.entries()
    assert entry.anime == FRIEREN
    assert entry.audio is Audio.DUB
    assert (entry.last.episode, entry.last.position, entry.last.duration) == (3, 754.2, LENGTH)
    assert not entry.last.finished


def test_a_quick_look_at_a_new_episode_leaves_no_trace(history):
    history.record(FRIEREN, 8, 12, LENGTH)

    assert history.entries() == []
    assert history.progress(FRIEREN) == {}


def test_rewinding_a_started_episode_is_remembered(history):
    history.record(FRIEREN, 8, 600, LENGTH)
    history.record(FRIEREN, 8, 12, LENGTH)

    assert history.progress(FRIEREN)[8].position == 12


def test_a_quick_look_at_a_finished_episode_changes_nothing(history):
    history.record(FRIEREN, 8, 1400, LENGTH)
    history.record(FRIEREN, 8, 12, LENGTH)

    assert history.progress(FRIEREN)[8].position == 1400


@pytest.mark.parametrize(("position", "watched"), [(1200, False), (1230, True), (1440, True)])
def test_episode_counts_as_watched_after_85_percent(history, position, watched):
    history.record(FRIEREN, 3, position, LENGTH)

    assert history.progress(FRIEREN)[3].watched is watched


def test_rewatching_keeps_the_episode_watched_but_not_finished(history):
    history.record(FRIEREN, 3, 1400, LENGTH)
    history.record(FRIEREN, 3, 300, LENGTH)

    progress = history.progress(FRIEREN)[3]
    assert progress.watched
    assert not progress.finished


def test_unknown_length_never_counts_as_watched(history):
    history.record(FRIEREN, 3, 1400, None)

    assert not history.progress(FRIEREN)[3].watched


def test_known_length_is_not_forgotten(history):
    history.record(FRIEREN, 3, 600, LENGTH)
    history.record(FRIEREN, 3, 610, None)

    assert history.progress(FRIEREN)[3].duration == LENGTH


def test_title_survives_a_change_of_source(history):
    moved = replace(FRIEREN, provider="site-b", provider_id="9f8e")
    history.record(FRIEREN, 1, 1400, LENGTH)
    history.record(moved, 2, 600, LENGTH)

    [entry] = history.entries()
    assert entry.anime == moved
    assert set(history.progress(FRIEREN)) == {1, 2}


def test_missing_ids_are_filled_in_and_kept(history):
    history.record(replace(FRIEREN, mal_id=None), 1, 600, LENGTH)
    history.record(FRIEREN, 1, 700, LENGTH)
    history.record(replace(FRIEREN, mal_id=None, anilist_id=None), 1, 800, LENGTH)

    [entry] = history.entries()
    assert entry.anime == FRIEREN
    assert entry.last.position == 800


def test_different_mal_ids_stay_apart_despite_a_shared_anilist_id(history):
    other = replace(FRIEREN, provider_id="part-2", mal_id=1)
    history.record(FRIEREN, 1, 600, LENGTH)
    history.record(other, 1, 900, LENGTH)

    assert history.progress(FRIEREN)[1].position == 600
    assert history.progress(other)[1].position == 900


def test_source_id_reused_for_another_title_does_not_mix_them(history):
    other = replace(ONE_PIECE, provider_id=FRIEREN.provider_id)
    history.record(FRIEREN, 1, 600, LENGTH)
    history.record(other, 1, 900, LENGTH)

    assert history.progress(FRIEREN)[1].position == 600
    assert history.progress(other)[1].position == 900


def test_entries_are_sorted_by_last_activity(history):
    history.record(FRIEREN, 5, 1400, LENGTH)
    history.record(ONE_PIECE, 1100, 600, LENGTH)
    history.record(FRIEREN, 2, 600, LENGTH)

    entries = history.entries()
    assert [(entry.anime.title, entry.last.episode) for entry in entries] == [
        (FRIEREN.title, 2),
        (ONE_PIECE.title, 1100),
    ]


@pytest.mark.parametrize(
    ("episode", "position", "episode_count", "completed"),
    [
        (28, 1400, 28, True),
        (28, 600, 28, False),
        (27, 1400, 28, False),
        (28, 1400, None, False),
    ],
)
def test_completed_needs_the_last_planned_episode(
    history, episode, position, episode_count, completed
):
    history.record(replace(FRIEREN, episode_count=episode_count), episode, position, LENGTH)

    assert history.entries()[0].completed is completed


def test_history_is_kept_between_runs(tmp_path):
    path = tmp_path / "new-directory" / "history.db"
    with History(path) as history:
        history.record(FRIEREN, 3, 600, LENGTH)
    with History(path) as history:
        assert history.progress(FRIEREN)[3].position == 600


def test_default_location_is_the_user_data_directory(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    History().close()

    assert (tmp_path / "anime-cli" / "history.db").is_file()


def test_refuses_a_file_from_a_newer_version(tmp_path):
    path = tmp_path / "history.db"
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA user_version = 99")

    with pytest.raises(HistoryError, match="newer version"):
        History(path)


def test_reports_a_location_that_cannot_be_used(tmp_path):
    (tmp_path / "file").touch()

    with pytest.raises(HistoryError, match="Cannot open the watch history"):
        History(tmp_path / "file" / "history.db")


def test_highest_finished_episode_waits_to_be_sent(history):
    history.record(FRIEREN, 2, 1400, LENGTH)
    history.record(FRIEREN, 1, 1400, LENGTH)
    history.record(FRIEREN, 3, 600, LENGTH)
    history.record(ONE_PIECE, 5, 600, LENGTH)

    assert history.unsent() == [(FRIEREN, 2)]
    history.mark_sent(FRIEREN, 1)  # an episode finished meanwhile must not get lost
    assert history.unsent() == [(FRIEREN, 2)]
    history.mark_sent(FRIEREN, 2)
    assert history.unsent() == []


def test_entries_know_the_highest_finished_episode(history):
    history.record(FRIEREN, 5, 1400, LENGTH)
    history.record(FRIEREN, 2, 600, LENGTH)
    history.record(ONE_PIECE, 7, 600, LENGTH)

    one_piece, frieren = history.entries()
    assert (frieren.last.episode, frieren.watched_up_to) == (2, 5)
    assert one_piece.watched_up_to == 0


def test_history_from_the_first_version_is_kept_and_sent(tmp_path):
    path = tmp_path / "history.db"
    with closing(sqlite3.connect(path, autocommit=True)) as db:
        db.executescript(MIGRATIONS[0])
        db.execute("PRAGMA user_version = 1")
        title = (1, 52991, 154587, "site-a", "frieren", FRIEREN.title, "TV", 2023, 28, "sub")
        db.execute("INSERT INTO anime VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", title)
        db.executemany(
            "INSERT INTO progress VALUES (1, ?, ?, 1440, ?, 0)",
            [(1, 1440, 1), (2, 1440, 1), (3, 600, 0)],
        )

    with History(path) as history:
        assert history.progress(FRIEREN)[3].position == 600
        assert history.unsent() == [(FRIEREN, 2)]


def test_reports_a_damaged_file(tmp_path):
    path = tmp_path / "history.db"
    path.write_bytes(b"this is not a database" * 100)

    with pytest.raises(HistoryError, match="Cannot open the watch history"):
        History(path)


def test_every_method_works_in_another_thread(history):
    with ThreadPoolExecutor(1) as pool:

        def there(method, *args):
            return pool.submit(method, *args).result()

        there(history.record, FRIEREN, 1, 1400, LENGTH)
        assert there(history.progress, FRIEREN)[1].watched
        assert [entry.anime for entry in there(history.entries)] == [FRIEREN]
        assert there(history.unsent) == [(FRIEREN, 1)]
        there(history.mark_sent, FRIEREN, 1)
        assert there(history.unsent) == []
        there(history.close)


def test_threads_can_record_and_read_at_the_same_time(history):
    titles = [replace(FRIEREN, provider_id=str(n), mal_id=n, anilist_id=n) for n in range(1, 9)]
    start = Barrier(len(titles), timeout=5)

    def watch(anime):
        start.wait()
        for episode in range(1, 11):
            history.record(anime, episode, 1400, LENGTH)
            assert history.progress(anime)[episode].watched
            assert anime in [entry.anime for entry in history.entries()]
            assert (anime, episode) in history.unsent()
            history.mark_sent(anime, episode)

    with ThreadPoolExecutor(len(titles)) as pool:
        list(pool.map(watch, titles))  # raises what a thread has raised

    assert [len(history.progress(anime)) for anime in titles] == [10] * len(titles)
    assert history.unsent() == []


class WatchedLock:
    """A lock that tells when a thread has to wait for it."""

    def __init__(self):
        self.lock, self.waited_for = Lock(), Event()

    def __enter__(self):
        if not self.lock.acquire(blocking=False):
            self.waited_for.set()
            self.lock.acquire()

    def __exit__(self, *exc_info):
        self.lock.release()


def test_a_failed_write_does_not_take_another_threads_write_with_it(tmp_path, monkeypatch):
    lock = WatchedLock()
    monkeypatch.setattr(history_module, "Lock", lambda: lock)
    inside, fail = Event(), Event()

    def clock():
        inside.set()
        assert fail.wait(5)
        raise RuntimeError("the clock is broken")

    with History(tmp_path / "history.db") as history, ThreadPoolExecutor() as pool:
        history.record(FRIEREN, 1, 1400, LENGTH)
        monkeypatch.setattr(history_module, "time", SimpleNamespace(time=clock))  # read in record
        failing = pool.submit(history.record, ONE_PIECE, 1, 600, LENGTH)
        assert inside.wait(5)
        other = pool.submit(history.mark_sent, FRIEREN, 1)
        other.add_done_callback(lambda _: lock.waited_for.set())  # it did not wait at all
        assert lock.waited_for.wait(5)
        fail.set()

        with pytest.raises(RuntimeError):
            failing.result()
        other.result()
        assert history.unsent() == []
        assert history.progress(ONE_PIECE) == {}


def test_a_write_that_could_not_be_saved_does_not_block_later_ones(tmp_path, monkeypatch):
    monkeypatch.setattr(sqlite3, "connect", partial(sqlite3.connect, timeout=0))
    path = tmp_path / "history.db"
    with History(path) as history, closing(sqlite3.connect(path, autocommit=True)) as other:
        history.record(FRIEREN, 1, 600, LENGTH)
        other.execute("BEGIN")
        other.execute("SELECT * FROM anime").fetchall()  # another program is reading
        with pytest.raises(HistoryError, match="locked"):
            history.record(FRIEREN, 1, 700, LENGTH)
        other.execute("COMMIT")
        history.record(FRIEREN, 1, 800, LENGTH)

        assert history.progress(FRIEREN)[1].position == 800


@pytest.fixture
def locked(tmp_path, monkeypatch):
    """A history that another program has locked, and that program's connection."""
    monkeypatch.setattr(sqlite3, "connect", partial(sqlite3.connect, timeout=0))
    path = tmp_path / "history.db"
    with History(path) as history, closing(sqlite3.connect(path, autocommit=True)) as other:
        history.record(FRIEREN, 1, 600, LENGTH)
        other.execute("BEGIN EXCLUSIVE")
        yield history, other


@pytest.mark.parametrize(
    "use",
    [
        lambda history: history.record(FRIEREN, 1, 700, LENGTH),
        lambda history: history.progress(FRIEREN),
        lambda history: history.entries(),
        lambda history: history.unsent(),
        lambda history: history.mark_sent(FRIEREN, 1),
    ],
    ids=["record", "progress", "entries", "unsent", "mark_sent"],
)
def test_every_method_reports_a_history_that_cannot_be_used(locked, use):
    history, _ = locked

    with pytest.raises(HistoryError, match=r"Cannot use the watch history: .*locked"):
        use(history)


def test_a_full_disk_is_reported_and_leaves_the_history_usable(history):
    history.record(FRIEREN, 1, 600, LENGTH)
    pages = history._db.execute("PRAGMA page_count").fetchone()[0]
    history._db.execute(f"PRAGMA max_page_count = {pages}")  # nothing more fits

    with pytest.raises(HistoryError, match="full"):
        for number in range(2, 500):
            history.record(FRIEREN, number, 600, LENGTH)

    history._db.execute("PRAGMA max_page_count = 100000")
    history.record(FRIEREN, 500, 600, LENGTH)
    assert history.progress(FRIEREN)[500].position == 600


def test_an_interface_is_not_kept_waiting_for_a_locked_history(tmp_path):
    path = tmp_path / "history.db"
    with History(path) as history, closing(sqlite3.connect(path, autocommit=True)) as other:
        history.record(FRIEREN, 1, 600, LENGTH)
        history.keep_responsive()
        other.execute("BEGIN EXCLUSIVE")

        began = time.monotonic()
        with pytest.raises(HistoryError):
            history.entries()
        assert time.monotonic() - began < 2
        began = time.monotonic()
        for _ in range(20):  # a screen reads more than once
            with pytest.raises(HistoryError):
                history.progress(FRIEREN)
        assert time.monotonic() - began < 0.5

        other.execute("ROLLBACK")
        assert history.progress(FRIEREN)[1].position == 600


def test_the_other_threads_wait_for_a_locked_history(tmp_path):
    path = tmp_path / "history.db"
    with (
        History(path) as history,
        closing(sqlite3.connect(path, autocommit=True, check_same_thread=False)) as other,
        ThreadPoolExecutor(1) as pool,
    ):
        history.record(FRIEREN, 1, 600, LENGTH)
        history.keep_responsive()
        other.execute("BEGIN EXCLUSIVE")
        reading = pool.submit(history.progress, FRIEREN)

        time.sleep(1.5)  # longer than the interface would wait
        assert not reading.done()
        other.execute("ROLLBACK")
        assert reading.result(5)[1].position == 600


def test_an_interface_does_not_wait_behind_a_thread_that_is_saving(tmp_path):
    path = tmp_path / "history.db"
    with (
        History(path) as history,
        closing(sqlite3.connect(path, autocommit=True)) as other,
        ThreadPoolExecutor(1) as pool,
    ):
        history.record(FRIEREN, 1, 600, LENGTH)
        history.keep_responsive()
        other.execute("BEGIN IMMEDIATE")  # another program is writing
        saving = Event()
        history._db.set_trace_callback(lambda statement: saving.set())
        saved = pool.submit(history.record, FRIEREN, 2, 600, LENGTH)
        assert saving.wait(5)  # it has the lock of the history and waits for the file

        began = time.monotonic()
        assert list(history.progress(FRIEREN)) == [1]
        assert len(history.entries()) == 1
        assert time.monotonic() - began < 1
        assert not saved.done()

        other.execute("ROLLBACK")
        saved.result(10)
        assert list(history.progress(FRIEREN)) == [1, 2]
