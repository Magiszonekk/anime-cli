"""What the screens get from the rest of the program, with a fake site, player and accounts."""

import time
from concurrent.futures import Future
from dataclasses import replace
from datetime import date
from threading import Event, RLock, Thread

import httpx
import pytest

from anime_cli import player
from anime_cli.history import History, HistoryError
from anime_cli.mal import (
    Airing,
    Covers,
    Details,
    InvalidClientId,
    ListState,
    ListStatus,
    LoginRequired,
    MalError,
    MalTitle,
)
from anime_cli.models import Anime, Audio, Episode, Stream
from anime_cli.providers import NoSource, Provider, ProviderUnavailable
from anime_cli.tui import backend as backend_module
from anime_cli.tui.backend import Access, Backend, explain

LENGTH = 1440.0
FRIEREN = Anime("site", "frieren", "Frieren", mal_id=52991, episode_count=4)
BLEACH = Anime("site", "bleach", "Bleach", mal_id=269, episode_count=366)


class Gate:
    """Holds a thread in the middle of a request until the test lets it go on."""

    def __init__(self):
        self.reached, self.opened = Event(), Event()

    def __call__(self):
        self.reached.set()
        assert self.opened.wait(5)


class FakeMal:
    """A client for MyAnimeList. Like the real one it cannot be used once it is closed."""

    def __init__(self, name="tester"):
        self.name = name
        self.listed = {}
        self.shows = []  # of every season
        self.errors = {}  # by method
        self.gates = {}  # by method
        self.calls = []
        self.closed = False

    def _call(self, method, *args):
        if self.closed:
            raise RuntimeError("Cannot send a request, as the client has been closed.")
        self.calls.append((method, *args))
        if gate := self.gates.pop(method, None):
            gate()
        if error := self.errors.get(method):
            raise error

    def count(self, method):
        return sum(call[0] == method for call in self.calls)

    def user_name(self):
        self._call("user_name")
        return self.name

    def my_list(self):
        self._call("my_list")
        return list(self.listed.values())

    def progress(self, mal_id, timeout=None):
        self._call("progress", mal_id)
        title = self.listed.get(mal_id)
        return title and title.listed, 4

    def update(self, mal_id, changes):
        self._call("update", mal_id, dict(changes))
        status = ListStatus(
            ListState(changes["status"]), changes["num_watched_episodes"], updated_at=0
        )
        self.listed[mal_id] = on_mal(replace(FRIEREN, mal_id=mal_id), listed=status)
        return status

    def season(self, year, name):
        self._call("season", year, name)
        return list(self.shows)

    def details(self, mal_id):
        self._call("details", mal_id)
        return Details(on_mal(FRIEREN), "An elf outlives her friends.", ("Fantasy",), ())

    def close(self):
        self.closed = True


class FakeSite(Provider):
    name = "site"

    def __init__(self):
        self.titles = [FRIEREN, BLEACH]
        self.broken = set()  # ids whose episodes cannot be loaded
        self.gates = {}
        self.closed = False

    def _call(self, method):
        if gate := self.gates.pop(method, None):
            gate()
        if self.closed:
            raise RuntimeError("Cannot send a request, as the client has been closed.")

    def search(self, query):
        self._call("search")
        return [anime for anime in self.titles if query.lower() in anime.title.lower()]

    def episodes(self, anime, audio=Audio.SUB):
        self._call("episodes")
        if anime.provider_id in self.broken:
            raise ProviderUnavailable("The site does not respond.")
        return [Episode(number) for number in (1, 2, 3, 4)]

    def streams(self, anime, episode, audio=Audio.SUB):
        self._call("streams")
        return [Stream("https://example.com/video", "A")]

    def close(self):
        self.closed = True


class Saved:
    """The Client ID and the login on disk. Each login opens its own client."""

    def __init__(self):
        self.client_id = "id"
        self.account = None
        self.login = None  # the mark of the login file, a test changes it to act as another program
        self.opened = 0
        self.gate = None  # holds back the next account that is opened
        self.public = FakeMal()

    def open_account(self, client_id):
        self.opened += 1
        if gate := self.gate:
            self.gate = None
            gate()
        if self.account is None:
            raise LoginRequired("This needs your MyAnimeList account.")
        return self.account


def on_mal(anime, airing=Airing.NOW, **fields):
    """Describe a title the way MyAnimeList does, without the site's id."""
    details = {
        "start_season": (2026, "fall"),
        "start_date": "2026-10-02",
        "end_date": None,
        "score": 8.4,
    }
    anime = replace(anime, provider="myanimelist", provider_id=str(anime.mal_id))
    return MalTitle(anime, airing, **details | fields)


def watching(anime, count, updated_at=0.0, **fields):
    return on_mal(anime, listed=ListStatus(ListState.WATCHING, count, updated_at), **fields)


def account_with(*titles, name="tester"):
    account = FakeMal(name)
    account.listed = {title.anime.mal_id: title for title in titles}
    return account


def in_thread(call, *args):
    future = Future()

    def run():
        try:
            future.set_result(call(*args))
        except BaseException as error:
            future.set_exception(error)

    Thread(target=run, daemon=True).start()
    return future


def play_to_the_end(session, number, monkeypatch):
    def play(streams, title, start, on_progress, on_stream, **kwargs):
        on_progress(LENGTH, LENGTH)
        return player.Ending.FINISHED

    monkeypatch.setattr(player, "play", play)
    session.play(session.episode(number))


@pytest.fixture(autouse=True)
def saved(monkeypatch):
    saved = Saved()
    monkeypatch.setattr(backend_module, "load_client_id", lambda: saved.client_id)
    monkeypatch.setattr(backend_module, "open_account", saved.open_account)
    monkeypatch.setattr(backend_module, "saved_login", lambda: saved.login)
    monkeypatch.setattr(backend_module, "MyAnimeList", lambda client_id: saved.public)
    return saved


@pytest.fixture(autouse=True)
def today(monkeypatch):
    class Today(date):
        @classmethod
        def today(cls):
            return cls(2026, 12, 26)

    monkeypatch.setattr(backend_module, "date", Today)


@pytest.fixture
def history(tmp_path):
    with History(tmp_path / "history.db") as history:
        yield history


@pytest.fixture
def site():
    return FakeSite()


@pytest.fixture
def news():
    return []


@pytest.fixture
def start(history, site, news):
    """Make a Backend, after the test has set up what is saved."""
    return lambda: Backend(history, site, news.append)


@pytest.mark.parametrize(
    ("client_id", "logged_in", "access"),
    [
        (None, False, Access.NOTHING),
        (None, True, Access.NOTHING),
        ("id", False, Access.PUBLIC),
        ("id", True, Access.ACCOUNT),
    ],
)
def test_access_depends_on_what_is_saved(saved, start, client_id, logged_in, access):
    saved.client_id = client_id
    saved.account = FakeMal() if logged_in else None

    assert start().access is access


def test_reconnect_reads_what_is_saved_again(saved, start):
    saved.client_id = None
    backend = start()

    saved.client_id = "id"
    assert backend.access is Access.NOTHING
    backend.reconnect()
    assert backend.access is Access.PUBLIC
    saved.account = FakeMal()
    backend.reconnect()
    assert backend.access is Access.ACCOUNT


def test_a_refused_login_only_leaves_public_access_until_reconnect(saved, start):
    saved.account = FakeMal()
    saved.account.errors["user_name"] = LoginRequired()
    backend = start()

    with pytest.raises(LoginRequired):
        backend.load_list()
    assert backend.access is Access.PUBLIC
    backend.load_list()  # without an account it does nothing
    assert saved.account.count("user_name") == 1
    with pytest.raises(LoginRequired):
        backend.new_episodes()

    saved.account = FakeMal()
    backend.reconnect()
    assert backend.access is Access.ACCOUNT


def test_a_login_refused_by_the_list_is_not_used_again(saved, start, history, news, monkeypatch):
    saved.account = FakeMal()
    saved.account.errors["my_list"] = LoginRequired()
    backend = start()
    with pytest.raises(LoginRequired):
        backend.load_list()
    saved.account.calls.clear()

    play_to_the_end(backend.open(FRIEREN, Audio.SUB), 1, monkeypatch)

    assert saved.account.calls == []
    assert news == []
    assert history.unsent() == [(FRIEREN, 1)]


def test_a_login_refused_while_opening_a_title_counts_too(saved, start, news):
    saved.account = FakeMal()
    saved.account.errors["progress"] = LoginRequired()
    backend = start()

    backend.open(FRIEREN, Audio.SUB)
    assert backend.access is Access.PUBLIC
    assert news == ["MyAnimeList wants you to log in again. Press a to do it."]


def test_a_refused_client_id_leaves_nothing_until_reconnect(saved, start):
    saved.public.errors["season"] = InvalidClientId("MyAnimeList does not accept the Client ID.")
    saved.account = FakeMal()
    backend = start()

    with pytest.raises(InvalidClientId):
        backend.season(2026, "fall")
    assert backend.access is Access.NOTHING
    assert backend.details(FRIEREN) is None
    backend.load_list()
    assert saved.account.calls == []

    saved.public = FakeMal()
    backend.reconnect()
    assert backend.access is Access.ACCOUNT


def test_a_client_id_refused_while_loading_the_list(saved, start):
    saved.account = FakeMal()
    saved.account.errors["my_list"] = InvalidClientId("MyAnimeList does not accept the Client ID.")
    backend = start()

    with pytest.raises(InvalidClientId):
        backend.load_list()
    assert backend.access is Access.NOTHING


def test_titles_join_the_history_with_the_list(saved, start, history):
    history.record(FRIEREN, 2, 600, LENGTH, Audio.DUB)
    saved.account = account_with(watching(FRIEREN, 1), watching(BLEACH, 7))
    backend = start()

    [here] = backend.titles()
    assert (here.anime, here.mal) == (FRIEREN, None)
    assert backend.user_name is None
    backend.load_list()

    first, second = backend.titles()
    assert (first.anime, first.audio, first.here.position) == (FRIEREN, Audio.DUB, 600)
    assert first.status.watched == 1
    assert (second.anime.title, second.here, second.status.watched) == ("Bleach", None, 7)
    assert backend.user_name == "tester"


def test_loading_the_list_sends_unsent_progress_first(saved, start, history, news):
    history.record(FRIEREN, 2, LENGTH, LENGTH)
    saved.account = FakeMal()
    backend = start()
    backend.load_list()

    assert [call[0] for call in saved.account.calls] == [
        "progress",
        "update",
        "user_name",
        "my_list",
    ]
    assert backend.titles()[0].status.watched == 2
    assert news == ["MyAnimeList: Frieren, 2 of 4"]  # the commands indent it


def test_the_user_name_is_fetched_once_per_account(saved, start):
    saved.account = first = account_with(name="first")
    backend = start()
    backend.load_list()
    backend.load_list()
    assert (first.count("user_name"), first.count("my_list")) == (1, 2)

    saved.account = account_with(name="second")
    backend.reconnect()
    assert backend.user_name is None
    backend.load_list()
    assert backend.user_name == "second"


def test_a_failed_load_keeps_the_previous_list(saved, start):
    saved.account = account_with(watching(BLEACH, 7))
    backend = start()
    backend.load_list()
    saved.account.errors["my_list"] = MalError("Could not reach MyAnimeList.")

    with pytest.raises(MalError, match="Could not reach"):
        backend.load_list()
    assert [title.anime.title for title in backend.titles()] == ["Bleach"]
    assert backend.access is Access.ACCOUNT


def test_logout_takes_the_list_and_the_name_away(saved, start, history):
    history.record(FRIEREN, 1, 600, LENGTH)
    saved.account = account_with(watching(BLEACH, 7))
    backend = start()
    backend.load_list()

    saved.account = None
    backend.reconnect()

    assert [(title.anime.title, title.mal) for title in backend.titles()] == [("Frieren", None)]
    assert backend.user_name is None
    assert backend.access is Access.PUBLIC


@pytest.mark.parametrize("method", ["progress", "user_name", "my_list"])
@pytest.mark.parametrize("error", [None, LoginRequired()])
def test_a_load_that_outlives_a_logout_brings_nothing_back(saved, start, history, method, error):
    history.record(FRIEREN, 1, LENGTH, LENGTH)
    saved.account = old = account_with(watching(BLEACH, 7))
    old.gates[method] = gate = Gate()
    if error:
        old.errors[method] = error
    backend = start()
    loading = in_thread(backend.load_list)
    assert gate.reached.wait(5)

    saved.account = None
    backend.reconnect()
    gate.opened.set()

    assert loading.result(5) is None  # nor its error
    assert [(title.anime, title.mal) for title in backend.titles()] == [(FRIEREN, None)]
    assert backend.user_name is None
    assert backend.access is Access.PUBLIC
    assert not old.closed  # a running request would have failed


def test_a_refusal_of_the_previous_login_does_not_count_against_the_new_one(saved, start):
    saved.account = old = FakeMal()
    old.errors["my_list"] = LoginRequired()
    old.gates["my_list"] = gate = Gate()
    backend = start()
    loading = in_thread(backend.load_list)
    assert gate.reached.wait(5)

    saved.account = account_with(watching(BLEACH, 7))
    backend.reconnect()
    gate.opened.set()
    loading.result(5)

    assert backend.access is Access.ACCOUNT


def test_the_interface_does_not_wait_for_a_running_load(saved, start, history):
    history.record(FRIEREN, 1, LENGTH, LENGTH)
    saved.account = FakeMal()
    backend = start()
    session = backend.open(FRIEREN, Audio.SUB)
    saved.account.gates["update"] = sending = Gate()
    loading = in_thread(backend.load_list)
    assert sending.reached.wait(5)  # both locks of a load are held now

    def what_the_interface_does():
        history.record(BLEACH, 3, 600, LENGTH)
        assert session.up_next().number == 2
        found = backend.access, backend.user_name, len(backend.titles())
        backend.reconnect()
        return found

    assert in_thread(what_the_interface_does).result(2) == (Access.ACCOUNT, None, 2)
    sending.opened.set()
    loading.result(5)


def test_an_open_session_follows_the_account(saved, start, history, news, monkeypatch):
    backend = start()
    session = backend.open(FRIEREN, Audio.SUB)

    saved.account = first = FakeMal()
    backend.reconnect()
    play_to_the_end(session, 1, monkeypatch)
    assert first.listed[FRIEREN.mal_id].listed.watched == 1

    saved.account = None
    backend.reconnect()
    play_to_the_end(session, 2, monkeypatch)
    assert first.count("update") == 1
    assert history.unsent() == [(FRIEREN, 2)]

    saved.account = second = FakeMal()
    backend.reconnect()
    play_to_the_end(session, 3, monkeypatch)
    assert second.listed[FRIEREN.mal_id].listed.watched == 3
    assert news == ["MyAnimeList: Frieren, 1 of 4", "MyAnimeList: Frieren, 3 of 4"]


def test_an_open_session_drops_what_the_previous_account_had_watched(saved, start):
    saved.account = account_with(watching(FRIEREN, 2))
    backend = start()
    session = backend.open(FRIEREN, Audio.SUB)
    assert (session.listed.watched, session.up_next().number) == (2, 3)

    saved.account = None
    backend.reconnect()

    assert session.listed is None
    assert session.up_next().number == 1


def test_a_session_goes_by_the_later_of_the_two_answers_of_the_list(saved, start):
    saved.account = account_with(watching(FRIEREN, 1, updated_at=10))
    backend = start()
    backend.load_list()

    saved.account.listed = {FRIEREN.mal_id: watching(FRIEREN, 2, updated_at=20)}
    session = backend.open(FRIEREN, Audio.SUB)
    assert session.listed.watched == 2  # asked later than the list was loaded

    saved.account.listed = {FRIEREN.mal_id: watching(FRIEREN, 3, updated_at=30)}
    backend.load_list()
    assert session.listed.watched == 3  # loaded later than the title was opened
    assert session.up_next().number == 4


def test_a_session_drops_a_title_that_was_taken_off_the_list(saved, start):
    saved.account = account_with(watching(FRIEREN, 2))
    backend = start()
    backend.load_list()
    opened_before = backend.open(FRIEREN, Audio.SUB)

    saved.account.listed = {}  # on MyAnimeList, after the list was loaded

    assert backend.open(FRIEREN, Audio.SUB).listed is None
    assert opened_before.listed.watched == 2  # nothing newer has reached it
    backend.load_list()
    assert opened_before.listed is None


@pytest.mark.parametrize("error", [MalError("Could not reach MyAnimeList."), LoginRequired()])
@pytest.mark.parametrize("failing", ["progress", "my_list"])
def test_a_failed_request_does_not_hide_what_the_list_has_said(saved, start, failing, error):
    saved.account = account_with(watching(FRIEREN, 2))
    backend = start()
    backend.load_list()

    saved.account.errors[failing] = error
    if failing == "my_list":
        with pytest.raises(type(error)):
            backend.load_list()
    session = backend.open(FRIEREN, Audio.SUB)

    assert session.up_next().number == 3


def test_a_title_is_not_asked_about_right_after_the_list_has_failed(saved, start):
    saved.account = FakeMal()
    saved.account.errors["my_list"] = MalError("Could not reach MyAnimeList.")
    backend = start()
    with pytest.raises(MalError):
        backend.load_list()

    backend.open(FRIEREN, Audio.SUB)

    assert saved.account.count("progress") == 0


def test_a_loaded_list_ends_the_pause_after_a_failure(saved, start):
    saved.account = FakeMal()
    saved.account.errors["progress"] = MalError("Could not reach MyAnimeList.")
    backend = start()
    backend.open(FRIEREN, Audio.SUB)

    saved.account.errors.clear()
    backend.load_list()
    backend.open(BLEACH, Audio.SUB)

    assert saved.account.count("progress") == 2


class Unreadable:
    """Stands in for a method of History while the file cannot be read."""

    def __call__(self, *args):
        raise HistoryError("Cannot use the watch history: database is locked.")


def test_screens_get_what_was_read_last_while_the_history_cannot_be_read(
    start, history, news, monkeypatch
):
    history.record(FRIEREN, 1, 600, LENGTH)
    backend = start()
    session = backend.open(FRIEREN, Audio.SUB)
    before = backend.titles()

    with monkeypatch.context() as broken:
        broken.setattr(history, "entries", Unreadable())
        broken.setattr(history, "progress", Unreadable())
        assert backend.titles() == before
        assert session.progress()[1].position == 600
        assert session.up_next().number == 1
        assert news == ["Cannot use the watch history: database is locked."]

    history.record(FRIEREN, 1, 700, LENGTH)
    assert backend.titles()[0].last.position == 700
    assert session.progress()[1].position == 700
    monkeypatch.setattr(history, "entries", Unreadable())
    backend.titles()
    assert len(news) == 2  # a new failure is new


def test_playing_does_not_go_back_to_what_was_read_earlier(start, history, monkeypatch):
    history.record(FRIEREN, 1, 100, LENGTH)
    backend = start()
    session = backend.open(FRIEREN, Audio.SUB)
    history.record(FRIEREN, 1, 900, LENGTH)  # watched further in another window
    starts = []

    def play(streams, title, start, **kwargs):
        starts.append(start)
        return player.Ending.STOPPED

    monkeypatch.setattr(player, "play", play)
    monkeypatch.setattr(history, "progress", Unreadable())

    with pytest.raises(HistoryError):  # in a thread of its own, like a playback
        in_thread(session.play, session.episode(1)).result(5)
    with pytest.raises(HistoryError):
        in_thread(session.up_next).result(5)
    assert starts == []
    assert session.up_next().number == 1  # the screens still have something to show


def test_a_title_is_not_opened_as_never_watched_when_the_history_cannot_be_read(
    start, history, monkeypatch
):
    history.record(FRIEREN, 1, LENGTH, LENGTH)
    backend = start()
    monkeypatch.setattr(history, "progress", Unreadable())

    with pytest.raises(HistoryError):
        backend.open(FRIEREN, Audio.SUB)


def test_the_list_is_loaded_although_the_history_cannot_be_written(
    saved, start, history, news, monkeypatch
):
    history.record(FRIEREN, 1, LENGTH, LENGTH)
    saved.account = account_with(watching(BLEACH, 7))
    backend = start()
    monkeypatch.setattr(history, "mark_sent", Unreadable())

    backend.load_list()

    listed = {title.anime.mal_id for title in backend.titles() if title.mal}
    assert listed == {BLEACH.mal_id, FRIEREN.mal_id}
    assert news == [
        "MyAnimeList: Frieren, 1 of 4",
        "Cannot use the watch history: database is locked.",
    ]


def test_loading_the_list_takes_over_a_login_made_elsewhere(saved, start):
    saved.account, saved.login = account_with(watching(BLEACH, 7)), "a"
    backend = start()
    backend.load_list()

    saved.account, saved.login = account_with(watching(FRIEREN, 2), name="other"), "b"
    backend.load_list()

    assert backend.user_name == "other"
    assert [title.anime.title for title in backend.titles()] == ["Frieren"]


def test_loading_the_list_notices_a_logout_elsewhere(saved, start):
    saved.account, saved.login = account_with(watching(BLEACH, 7)), "a"
    backend = start()
    backend.load_list()

    saved.account, saved.login = None, None
    backend.load_list()

    assert backend.access is Access.PUBLIC
    assert backend.user_name is None and backend.titles() == []
    with pytest.raises(LoginRequired):
        backend.new_episodes()


def test_loading_the_list_notices_a_client_id_entered_elsewhere(saved, start):
    saved.client_id = None
    backend = start()

    saved.client_id = "id"
    backend.load_list()

    assert backend.access is Access.PUBLIC


def test_new_episodes_are_those_of_a_login_made_elsewhere(saved, start):
    saved.account, saved.login = account_with(watching(FRIEREN, 2)), "a"
    backend = start()
    backend.load_list()

    saved.account, saved.login = account_with(watching(BLEACH, 3), name="other"), "b"

    assert [title.anime.title for title, _ in backend.new_episodes().found] == ["Bleach"]


def test_an_unchanged_login_is_not_opened_again(saved, start):
    saved.account, saved.login = FakeMal(), "a"
    backend = start()

    backend.load_list()
    backend.new_episodes()

    assert saved.opened == 1
    assert saved.account.count("user_name") == 1


class WatchedRLock:
    """A reentrant lock that tells when a thread has to wait for it."""

    def __init__(self):
        self.lock, self.waited_for = RLock(), Event()

    def __enter__(self):
        if not self.lock.acquire(blocking=False):
            self.waited_for.set()
            self.lock.acquire()

    def __exit__(self, *exc_info):
        self.lock.release()


def test_two_loads_take_over_a_change_only_once(saved, start):
    saved.account, saved.login = FakeMal(), "a"
    backend = start()
    backend._changing = lock = WatchedRLock()

    saved.account, saved.login = account_with(watching(FRIEREN, 2), name="other"), "b"
    saved.gate = gate = Gate()
    first = in_thread(backend.load_list)
    assert gate.reached.wait(5)
    second = in_thread(backend.load_list)
    assert lock.waited_for.wait(5)
    gate.opened.set()
    first.result(5), second.result(5)

    assert saved.opened == 2
    assert backend.user_name == "other"
    assert [title.anime.title for title in backend.titles()] == ["Frieren"]


def test_nothing_is_taken_over_after_close(saved, start):
    saved.account, saved.login = FakeMal(), "a"
    backend = start()
    backend.close()

    saved.login = "b"
    backend.load_list()

    assert saved.opened == 1
    assert backend.access is Access.NOTHING


def test_a_login_file_that_cannot_be_read_changes_nothing(saved, start, monkeypatch):
    saved.account = account_with(watching(BLEACH, 7))
    backend = start()

    def unreadable():
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(backend_module, "saved_login", unreadable)
    backend.load_list()

    assert not backend.outdated
    assert backend.user_name == "tester"


def test_the_name_is_only_there_once_the_list_is(saved, start):
    saved.account = FakeMal()
    saved.account.errors["my_list"] = MalError("Could not reach MyAnimeList.")
    backend = start()
    with pytest.raises(MalError):
        backend.load_list()
    assert backend.user_name is None

    saved.account.errors.clear()
    backend.load_list()

    assert backend.user_name == "tester"


@pytest.mark.parametrize(("count", "last", "following"), [(1, 1, 2), (0, None, 1)])
def test_a_rewatch_started_on_the_list_goes_by_its_count(
    saved, start, history, count, last, following
):
    for number in (1, 2, 3):
        history.record(FRIEREN, number, LENGTH, LENGTH)
    status = ListStatus(ListState.COMPLETED, count, time.time() + 60, is_rewatching=True)
    saved.account = account_with(on_mal(FRIEREN, listed=status))
    backend = start()
    backend.load_list()

    [title] = backend.titles()
    assert (title.last and title.last.episode) == last
    assert title.is_unfinished
    assert backend.open(FRIEREN, Audio.SUB).up_next().number == following


def test_a_season_is_loaded_once_unless_refreshed(saved, start):
    saved.public.shows = [on_mal(FRIEREN)]
    backend = start()
    backend.season(2026, "fall").clear()

    assert backend.season(2026, "fall") == saved.public.shows
    assert saved.public.count("season") == 1
    backend.season(2026, "summer")
    backend.season(2026, "fall", refresh=True)
    assert saved.public.count("season") == 3


def test_seasons_and_details_stay_after_a_reconnect(saved, start):
    backend = start()
    backend.season(2026, "fall")
    details = backend.details(FRIEREN)

    saved.client_id = None
    backend.reconnect()

    backend.season(2026, "fall")
    assert backend.details(FRIEREN) is details
    assert (saved.public.count("season"), saved.public.count("details")) == (1, 1)


def test_known_details_are_those_that_were_loaded(saved, start):
    backend = start()
    assert backend.known_details(FRIEREN) is None

    details = backend.details(FRIEREN)

    assert backend.known_details(FRIEREN) is details
    assert backend.known_details(replace(FRIEREN, mal_id=None)) is None
    assert saved.public.count("details") == 1


def test_a_season_needs_a_client_id(saved, start):
    saved.client_id = None

    with pytest.raises(MalError, match="Client ID"):
        start().season(2026, "fall")


@pytest.mark.parametrize(
    ("client_id", "anime"), [(None, FRIEREN), ("id", replace(FRIEREN, mal_id=None))]
)
def test_there_are_no_details_to_ask_for(saved, start, client_id, anime):
    saved.client_id = client_id

    assert start().details(anime) is None
    assert saved.public.calls == []


def test_search_asks_the_video_site(start):
    assert start().search("frie") == [FRIEREN]


def test_new_episodes_of_the_followed_shows(saved, start, site):
    finished_long_ago = replace(FRIEREN, provider_id="old", title="Old", mal_id=1)
    planned = replace(FRIEREN, provider_id="planned", title="Planned", mal_id=2)
    site.titles += [finished_long_ago, planned]
    saved.account = account_with(
        watching(FRIEREN, 2),
        watching(finished_long_ago, 1, airing=Airing.FINISHED, end_date="2026-01-01"),
        on_mal(planned, listed=ListStatus(ListState.PLANNED, 0, 0)),
    )
    result = start().new_episodes()

    [(title, episodes)] = result.found
    assert title.anime == FRIEREN  # with the id that the site knows
    assert [episode.number for episode in episodes] == [3, 4]
    assert result.unchecked == []


def test_each_reason_for_not_checking_is_given_once(saved, start, site):
    other = replace(FRIEREN, provider_id="other", title="Other", mal_id=1)
    site.titles += [other]
    site.broken = {FRIEREN.provider_id, other.provider_id}
    saved.account = account_with(watching(FRIEREN, 2), watching(other, 2), watching(BLEACH, 3))

    result = start().new_episodes()

    assert [title.anime.title for title, _ in result.found] == ["Bleach"]
    assert result.unchecked == ["The site does not respond."]


def test_new_episodes_are_counted_from_a_fresh_list(saved, start):
    saved.account = account_with(watching(FRIEREN, 2))
    backend = start()
    backend.load_list()
    saved.account.listed[FRIEREN.mal_id] = watching(FRIEREN, 4)  # watched elsewhere

    assert backend.new_episodes().found == []


def test_new_episodes_need_an_account(start):
    with pytest.raises(LoginRequired):
        start().new_episodes()


def test_new_episodes_start_over_after_a_switch_during_the_list(saved, start, site):
    saved.account = old = account_with(watching(FRIEREN, 2))
    old.gates["my_list"] = gate = Gate()
    backend = start()
    looking = in_thread(backend.new_episodes)
    assert gate.reached.wait(5)

    saved.account = account_with(watching(BLEACH, 3), name="other")
    backend.reconnect()
    gate.opened.set()

    assert [title.anime.title for title, _ in looking.result(5).found] == ["Bleach"]


def test_new_episodes_start_over_after_a_switch_during_the_site_checks(saved, start, site):
    saved.account = account_with(watching(FRIEREN, 2))
    site.gates["episodes"] = gate = Gate()
    backend = start()
    looking = in_thread(backend.new_episodes)
    assert gate.reached.wait(5)

    saved.account = account_with(watching(BLEACH, 3), name="other")
    backend.reconnect()
    gate.opened.set()

    assert [title.anime.title for title, _ in looking.result(5).found] == ["Bleach"]


def test_close_releases_all_connections(saved, start, site):
    saved.account = first = FakeMal()
    backend = start()
    saved.account = second = FakeMal()
    backend.reconnect()

    backend.close()

    assert first.closed and second.closed and saved.public.closed and site.closed
    assert backend.access is Access.NOTHING


@pytest.mark.parametrize("running", ["load_list", "search", "play"])
def test_close_leaves_running_requests_alone(saved, start, site, running, monkeypatch):
    saved.account = FakeMal()
    gate = Gate()
    backend = start()
    if running == "load_list":
        saved.account.gates["user_name"] = gate
        request = in_thread(backend.load_list)
    elif running == "search":
        site.gates["search"] = gate
        request = in_thread(backend.search, "frieren")
    else:
        session = backend.open(FRIEREN, Audio.SUB)
        site.gates["streams"] = gate
        request = in_thread(play_to_the_end, session, 1, monkeypatch)
    assert gate.reached.wait(5)

    in_thread(backend.close).result(2)  # quitting does not wait for the network
    gate.opened.set()

    request.result(5)  # no error from a connection that was closed under it


def test_closing_during_playback_leaves_the_episode_for_later(
    saved, start, site, history, news, monkeypatch
):
    saved.account = FakeMal()
    backend = start()
    session = backend.open(FRIEREN, Audio.SUB)
    site.gates["streams"] = gate = Gate()
    playing = in_thread(play_to_the_end, session, 1, monkeypatch)
    assert gate.reached.wait(5)

    backend.close()
    gate.opened.set()
    playing.result(5)

    assert saved.account.count("update") == 0
    assert history.unsent() == [(FRIEREN, 1)]
    assert news == []


def test_quitting_does_not_wait_for_a_running_send(saved, start, history, monkeypatch):
    history.record(BLEACH, 7, LENGTH, LENGTH)
    saved.account = FakeMal()
    backend = start()
    session = backend.open(FRIEREN, Audio.SUB)
    saved.account.gates["update"] = sending = Gate()
    loading = in_thread(backend.load_list)
    assert sending.reached.wait(5)

    backend.close()
    # A finished episode does not wait for the send that is still running.
    in_thread(play_to_the_end, session, 1, monkeypatch).result(2)
    assert history.unsent() == [(BLEACH, 7), (FRIEREN, 1)]

    history.close()  # the program is on its way out
    sending.opened.set()
    assert loading.result(5) is None


def test_calls_that_are_over_do_not_keep_connections_open(saved, start, site, monkeypatch):
    saved.account = FakeMal()
    saved.account.errors["my_list"] = MalError("Could not reach MyAnimeList.")
    backend = start()
    with pytest.raises(MalError):
        backend.load_list()
    play_to_the_end(backend.open(FRIEREN, Audio.SUB), 1, monkeypatch)

    backend.close()

    assert saved.account.closed and saved.public.closed and site.closed


@pytest.mark.parametrize(
    ("error", "said"),
    [
        (LoginRequired(), "MyAnimeList wants you to log in again. Press a to do it."),
        (LoginRequired("This needs your account."), "This needs your account. Press a to log in."),
        (InvalidClientId("It is refused."), "It is refused. Press a to enter another one."),
        (MalError("Unreachable."), "Unreachable."),
    ],
)
def test_errors_that_the_account_window_can_mend_name_its_key(error, said):
    assert explain(error) == said


@pytest.mark.parametrize(
    ("error", "said"),
    [
        (LoginRequired(), "MyAnimeList wants you to log in again. Press a to do it."),
        (InvalidClientId("It is refused."), "It is refused. Press a to enter another one."),
        (MalError("Unreachable."), "Unreachable. Press r to try again."),
        (ProviderUnavailable("timed out"), "timed out. Press r to try again."),
        (NoSource("None, see https://example.com"), "None, see https://example.com"),
    ],
)
def test_other_errors_get_the_advice_of_the_screen_if_it_can_help(error, said):
    assert explain(error, "Press r to try again.") == said


COVER = "https://example.com/frieren.jpg"


class CoverHost(httpx.BaseTransport):
    """Stands in for the host of the covers."""

    def __init__(self):
        self.asked = []
        self.gate = None  # holds back the next answer
        self.closed = False

    def handle_request(self, request):
        self.asked.append(str(request.url))
        if gate := self.gate:
            self.gate = None
            gate()
        return httpx.Response(200, content=b"a picture")

    def close(self):
        self.closed = True


@pytest.fixture
def host(monkeypatch):
    host = CoverHost()
    monkeypatch.setattr(backend_module, "Covers", lambda: Covers(host))
    return host


def test_a_cover_needs_no_client_id(saved, start, host):
    saved.client_id = None
    backend = start()

    assert backend.cover(COVER) == b"a picture"
    assert host.asked == [COVER]


def test_close_closes_the_connection_of_the_covers(start, host):
    backend = start()
    backend.cover(COVER)

    backend.close()

    assert host.closed


def test_close_leaves_a_running_download_alone(start, host):
    host.gate = gate = Gate()
    backend = start()
    loading = in_thread(backend.cover, COVER)
    assert gate.reached.wait(5)

    in_thread(backend.close).result(2)  # quitting does not wait for the network
    assert not host.closed
    gate.opened.set()

    assert loading.result(5) == b"a picture"


def test_a_cover_that_is_asked_for_after_close_is_an_error(start, host):
    """The panel's thread can come that late, and any other error would be taken for a bug."""
    backend = start()
    backend.close()

    with pytest.raises(MalError, match="Could not load the cover"):
        backend.cover(COVER)
    assert host.asked == []
