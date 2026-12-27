"""Local watch history, kept in SQLite."""

import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from threading import Lock, Thread, current_thread
from typing import Self

from platformdirs import user_data_path

from anime_cli.models import Anime, Audio

WATCHED_SHARE = 0.85  # an episode counts as watched from this point on
MIN_POSITION = 30.0  # seconds; starting an episode for less than this leaves no trace
# Seconds that the thread of an interface waits for a file that another program has locked,
# see History.keep_responsive(). All other threads wait as long as SQLite does by itself.
READ_TIMEOUT = 0.5

# Each script raises the schema version by one. Never edit a script that has been released.
MIGRATIONS = (
    """
    CREATE TABLE anime (
        id            INTEGER PRIMARY KEY,
        mal_id        INTEGER UNIQUE,
        anilist_id    INTEGER,
        provider      TEXT NOT NULL,
        provider_id   TEXT NOT NULL,
        title         TEXT NOT NULL,
        kind          TEXT,
        year          INTEGER,
        episode_count INTEGER,
        audio         TEXT NOT NULL
    ) STRICT;

    CREATE TABLE progress (
        anime_id   INTEGER NOT NULL REFERENCES anime (id) ON DELETE CASCADE,
        episode    REAL NOT NULL,
        position   REAL NOT NULL,
        duration   REAL,
        watched    INTEGER NOT NULL,
        updated_at REAL NOT NULL,
        PRIMARY KEY (anime_id, episode)
    ) STRICT, WITHOUT ROWID;
    """,
    """
    -- The highest finished episode that MyAnimeList has not been told about.
    ALTER TABLE anime ADD COLUMN unsent REAL;
    UPDATE anime SET unsent = (
        SELECT max(episode) FROM progress WHERE anime_id = anime.id AND watched
    );
    """,
)


class HistoryError(Exception):
    """The history file cannot be used. The message is shown to the user."""


def is_finished(position: float, duration: float | None) -> bool:
    return duration is not None and duration > 0 and position >= duration * WATCHED_SHARE


@dataclass(frozen=True, slots=True)
class Progress:
    episode: float
    position: float  # seconds
    duration: float | None
    watched: bool  # finished at least once, rewatching does not clear it
    updated_at: float

    @property
    def finished(self) -> bool:
        """Whether the latest viewing got to the end."""
        return is_finished(self.position, self.duration)


@dataclass(frozen=True, slots=True)
class Entry:
    anime: Anime
    audio: Audio
    last: Progress  # the most recently played episode, not the highest number
    watched_up_to: float  # the highest finished episode, 0 when there is none

    @property
    def completed(self) -> bool:
        """Whether nothing is left to watch. Always False when the total is unknown."""
        total = self.anime.episode_count
        return total is not None and self.last.finished and self.last.episode >= total


class History:
    """Can be used from any thread. A file that cannot be used raises HistoryError."""

    def __init__(self, path: Path | None = None) -> None:
        path = path or user_data_path("anime-cli", appauthor=False) / "history.db"
        # One connection for all threads. Every method holds the lock from its first statement
        # to its last row, so that nothing runs inside the transaction of another thread.
        self._lock = Lock()
        # And one for the interface, so that it never waits behind a thread that is saving.
        self._reading_lock = Lock()
        self._interface: Thread | None = None  # set by keep_responsive()
        self._blocked = False  # its latest reading gave up waiting, the next does not wait
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            self._db = sqlite3.connect(path, autocommit=True, check_same_thread=False)
            self._db.row_factory = sqlite3.Row
            try:
                self._db.execute("PRAGMA foreign_keys = ON")
                self._migrate()
            except sqlite3.Error:
                self._db.close()
                raise
            self._reader = sqlite3.connect(path, autocommit=True, check_same_thread=False)
            self._reader.row_factory = sqlite3.Row
        except (OSError, sqlite3.Error) as error:
            raise HistoryError(f"Cannot open the watch history at {path}: {error}") from error

    def keep_responsive(self) -> None:
        """Never keep the calling thread waiting long, it is the one of an interface.

        What it reads with entries() and progress() then raises HistoryError soon instead.
        """
        self._interface = current_thread()

    def record(
        self,
        anime: Anime,
        episode: float,
        position: float,
        duration: float | None,
        audio: Audio = Audio.SUB,
    ) -> None:
        """Remember how far a viewing got. Meant to be called repeatedly during playback."""
        finished = is_finished(position, duration)
        with self._using(), self._transaction():
            anime_id = self._find(self._db, anime)
            if position < MIN_POSITION and not self._is_interrupted(anime_id, episode):
                return
            anime_id = self._save_anime(anime_id, anime, audio)
            self._db.execute(
                """
                INSERT INTO progress (anime_id, episode, position, duration, watched, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT (anime_id, episode) DO UPDATE SET
                    position = excluded.position,
                    duration = coalesce(excluded.duration, duration),
                    watched = max(watched, excluded.watched),
                    updated_at = excluded.updated_at
                """,
                (anime_id, episode, position, duration, finished, time.time()),
            )
            if finished:
                self._db.execute(
                    "UPDATE anime SET unsent = max(coalesce(unsent, 0), ?) WHERE id = ?",
                    (episode, anime_id),
                )

    def unsent(self) -> list[tuple[Anime, float]]:
        """Return the finished episodes that MyAnimeList does not know, the highest per title."""
        with self._using():
            rows = self._db.execute(
                "SELECT * FROM anime WHERE unsent IS NOT NULL ORDER BY id"
            ).fetchall()
        return [(_anime(row), row["unsent"]) for row in rows]

    def mark_sent(self, anime: Anime, episode: float) -> None:
        with self._using():
            self._db.execute(
                "UPDATE anime SET unsent = NULL WHERE id = ? AND unsent <= ?",
                (self._find(self._db, anime), episode),
            )

    def progress(self, anime: Anime) -> dict[float, Progress]:
        """Return the progress of every started episode, keyed by episode number."""
        with self._reading() as db:
            rows = db.execute(
                "SELECT * FROM progress WHERE anime_id = ? ORDER BY episode",
                (self._find(db, anime),),
            ).fetchall()
        return {row["episode"]: _progress(row) for row in rows}

    def entries(self) -> list[Entry]:
        """Return every title with its latest progress, most recent first."""
        # With exactly one max() SQLite takes the bare progress columns from that same row.
        with self._reading() as db:
            rows = db.execute(
                """
                SELECT anime.*, episode, position, duration, watched,
                       max(updated_at) AS updated_at,
                       (SELECT coalesce(max(episode), 0) FROM progress
                        WHERE anime_id = anime.id AND watched) AS watched_up_to
                FROM anime JOIN progress ON progress.anime_id = anime.id
                GROUP BY anime.id
                """
            ).fetchall()
        entries = [
            Entry(
                anime=_anime(row),
                audio=Audio(row["audio"]),
                last=_progress(row),
                watched_up_to=row["watched_up_to"],
            )
            for row in rows
        ]
        return sorted(entries, key=lambda entry: entry.last.updated_at, reverse=True)

    def close(self) -> None:
        with self._using():
            self._db.close()
        with self._reading_lock:
            self._reader.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    @contextmanager
    def _using(self) -> Iterator[None]:
        """Keep other threads off the connection while a method works with it."""
        with self._lock, _reporting():
            yield

    @contextmanager
    def _reading(self) -> Iterator[sqlite3.Connection]:
        """Give the connection that the calling thread reads with."""
        if current_thread() is not self._interface:
            with self._using():
                yield self._db
            return
        with self._reading_lock, _reporting():
            wait = 0.0 if self._blocked else READ_TIMEOUT
            self._reader.execute(f"PRAGMA busy_timeout = {int(wait * 1000)}")
            try:
                yield self._reader
            except sqlite3.OperationalError:
                self._blocked = True  # one wait for a lock that lasts, not one for each reading
                raise
            self._blocked = False

    def _find(self, db: sqlite3.Connection, anime: Anime) -> int | None:
        """Return the row describing the same title, even if it came from another source."""
        # A weaker identifier only counts when the stronger ones do not contradict it.
        conditions = (
            "mal_id = :mal_id",
            "anilist_id = :anilist_id AND (mal_id IS NULL OR :mal_id IS NULL)",
            "provider = :provider AND provider_id = :provider_id"
            " AND (mal_id IS NULL OR :mal_id IS NULL)"
            " AND (anilist_id IS NULL OR :anilist_id IS NULL)",
        )
        for condition in conditions:
            row = db.execute(f"SELECT id FROM anime WHERE {condition}", asdict(anime)).fetchone()
            if row is not None:
                return row["id"]
        return None

    def _is_interrupted(self, anime_id: int | None, episode: float) -> bool:
        row = self._db.execute(
            "SELECT * FROM progress WHERE anime_id = ? AND episode = ?", (anime_id, episode)
        ).fetchone()
        return row is not None and not _progress(row).finished

    def _save_anime(self, anime_id: int | None, anime: Anime, audio: Audio) -> int:
        values = asdict(anime) | {"id": anime_id, "audio": audio.value}
        return self._db.execute(
            """
            INSERT INTO anime (id, mal_id, anilist_id, provider, provider_id,
                               title, kind, year, episode_count, audio)
            VALUES (:id, :mal_id, :anilist_id, :provider, :provider_id,
                    :title, :kind, :year, :episode_count, :audio)
            ON CONFLICT (id) DO UPDATE SET
                mal_id = coalesce(excluded.mal_id, mal_id),
                anilist_id = coalesce(excluded.anilist_id, anilist_id),
                provider = excluded.provider,
                provider_id = excluded.provider_id,
                title = excluded.title,
                kind = coalesce(excluded.kind, kind),
                year = coalesce(excluded.year, year),
                episode_count = coalesce(excluded.episode_count, episode_count),
                audio = excluded.audio
            RETURNING id
            """,
            values,
        ).fetchone()["id"]

    def _migrate(self) -> None:
        with self._transaction():
            version = self._db.execute("PRAGMA user_version").fetchone()[0]
            if version > len(MIGRATIONS):
                raise sqlite3.DatabaseError("it was written by a newer version of anime-cli")
            for script in MIGRATIONS[version:]:
                self._db.executescript(script)
            self._db.execute(f"PRAGMA user_version = {len(MIGRATIONS)}")

    @contextmanager
    def _transaction(self) -> Iterator[None]:
        self._db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self._db.execute("COMMIT")
        except BaseException:
            # A failed commit leaves it open, and then nothing else could be recorded.
            if self._db.in_transaction:
                self._db.execute("ROLLBACK")
            raise


@contextmanager
def _reporting() -> Iterator[None]:
    """Turn what SQLite raises into the error that the rest of the program knows."""
    try:
        yield
    except sqlite3.Error as error:
        raise HistoryError(f"Cannot use the watch history: {error}.") from error


def _anime(row: sqlite3.Row) -> Anime:
    return Anime(
        provider=row["provider"],
        provider_id=row["provider_id"],
        title=row["title"],
        mal_id=row["mal_id"],
        anilist_id=row["anilist_id"],
        kind=row["kind"],
        year=row["year"],
        episode_count=row["episode_count"],
    )


def _progress(row: sqlite3.Row) -> Progress:
    return Progress(
        episode=row["episode"],
        position=row["position"],
        duration=row["duration"],
        watched=bool(row["watched"]),
        updated_at=row["updated_at"],
    )
