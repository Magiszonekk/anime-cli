"""Decisions about the user's MyAnimeList list, and sending progress to it."""

import time
from concurrent.futures import ThreadPoolExecutor
from threading import Event, Lock
from types import SimpleNamespace

import pytest

from anime_cli import tracker as tracker_module
from anime_cli.history import History, HistoryError, Progress
from anime_cli.mal import Airing, ListState, ListStatus, LoginRequired, MalError, MalTitle, Rejected
from anime_cli.models import Anime
from anime_cli.tracker import FORGET_AFTER, STATUS_TIMEOUT, Tracker, changes_for, latest

LENGTH = 1440.0
FRIEREN = Anime("site", "frieren", "Frieren", mal_id=52991, episode_count=28)
BLEACH = Anime("site", "bleach", "Bleach", mal_id=269)
NO_ID = Anime("site", "stone-ocean", "Stone Ocean Part 2", anilist_id=146722)


def listed(state, watched, updated_at=100.0, is_rewatching=False):
    return ListStatus(ListState(state), watched, updated_at, is_rewatching)


def viewing(episode, position=LENGTH, updated_at=100.0):
    return Progress(episode, position, LENGTH, position == LENGTH, updated_at)


@pytest.mark.parametrize(
    ("status", "total", "episode", "changes"),
    [
        (None, 28, 1, ("watching", 1)),
        (None, 1, 1, ("completed", 1)),
        (None, None, 1100, ("watching", 1100)),
        (listed("watching", 5), 28, 6, ("watching", 6)),
        (listed("watching", 27), 28, 28, ("completed", 28)),
        (listed("plan_to_watch", 0), 28, 1, ("watching", 1)),
        (listed("on_hold", 5), 28, 6, ("watching", 6)),
        (listed("dropped", 5), 28, 6, ("watching", 6)),
        # the count never goes down
        (listed("watching", 5), 28, 5, None),
        (listed("watching", 5), 28, 2, None),
        (listed("completed", 28), 28, 1, None),
        (listed("completed", 0), 28, 1, None),
        # numbers that the list cannot hold
        (listed("watching", 12), 28, 12.5, None),
        (None, 28, 0.5, None),
        (None, 12, 13, ("completed", 12)),
    ],
)
def test_changes_for(status, total, episode, changes):
    expected = {"status": changes[0], "num_watched_episodes": changes[1]} if changes else {}

    assert changes_for(status, total, episode) == expected


def test_rewatch_only_moves_the_count():
    status = listed("completed", 3, is_rewatching=True)

    assert changes_for(status, 28, 4) == {"num_watched_episodes": 4}
    assert changes_for(status, 28, 3) == {}


@pytest.mark.parametrize(
    ("here", "watched_up_to", "status", "episode"),
    [
        pytest.param(None, 0, None, None, id="never watched"),
        pytest.param(None, 0, listed("plan_to_watch", 0), None, id="only planned"),
        pytest.param(viewing(3), 3, None, 3, id="only here"),
        pytest.param(None, 0, listed("watching", 5), 5, id="only elsewhere"),
        pytest.param(viewing(3), 3, listed("watching", 5, 200), 5, id="further elsewhere"),
        pytest.param(viewing(4, 600), 3, listed("watching", 5, 200), 5, id="finished elsewhere"),
        pytest.param(viewing(6, 600, 300), 3, listed("watching", 5, 200), 6, id="went on here"),
        pytest.param(viewing(3), 3, listed("watching", 3, 200), 3, id="only a new score"),
        pytest.param(viewing(2, 600), 5, listed("watching", 5, 200), 2, id="went back here"),
        pytest.param(viewing(9, 600), 0, listed("watching", 5, 200), 9, id="skipped ahead here"),
        pytest.param(viewing(1, LENGTH, 300), 1, listed("completed", 28), 1, id="again from 1"),
        pytest.param(
            viewing(3), 3, listed("completed", 1, 200, is_rewatching=True), 1, id="rewatching"
        ),
        pytest.param(
            viewing(3), 3, listed("completed", 0, 200, is_rewatching=True), None, id="rewatch new"
        ),
        pytest.param(
            viewing(1, 600, 300),
            3,
            listed("completed", 0, 200, is_rewatching=True),
            1,
            id="rewatched here since",
        ),
    ],
)
def test_latest(here, watched_up_to, status, episode):
    last = latest(here, watched_up_to, status)

    assert (last and last.episode) == episode
    if here and episode == here.episode:
        assert last is here
    elif last:
        assert last.finished


class Gate:
    """Holds a thread in the middle of a request until the test lets it go on."""

    def __init__(self):
        self.reached, self.opened = Event(), Event()

    def __call__(self):
        self.reached.set()
        assert self.opened.wait(5)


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


class FakeAccount:
    def __init__(self):
        self.lists = {}
        self.errors = {}
        self.requests = 0
        self.updates = []  # the counts in the order they were written
        self.gate = None  # holds back the next answer about a title
        self.update_gate = None
        self.timeouts = []  # of the questions about a title, None for the usual one

    def my_list(self):
        self.requests += 1
        return [
            MalTitle(
                Anime("myanimelist", str(number), f"Title {number}", number),
                Airing.NOW,
                None,
                None,
                None,
                None,
                status,
            )
            for number, status in self.lists.items()
        ]

    def progress(self, mal_id, timeout=None):
        self.requests += 1
        self.timeouts.append(timeout)
        status = self.lists.get(mal_id)
        if gate := self.gate:
            self.gate = None
            gate()
        if error := self.errors.get(mal_id):
            raise error
        return status, 28

    def update(self, mal_id, changes):
        if gate := self.update_gate:
            self.update_gate = None
            gate()
        self.updates.append(changes["num_watched_episodes"])
        state = changes.get("status") or self.lists[mal_id].state
        status = listed(state, changes["num_watched_episodes"])
        self.lists[mal_id] = status
        return status


@pytest.fixture
def account():
    return FakeAccount()


@pytest.fixture
def history(tmp_path):
    with History(tmp_path / "history.db") as history:
        yield history


@pytest.fixture
def messages():
    return []


@pytest.fixture
def tracker(history, account, messages):
    return Tracker(history, account, messages.append)


def test_sends_the_highest_finished_episode_once(tracker, history, account, messages):
    for episode in (1, 2, 28):
        history.record(FRIEREN, episode, LENGTH, LENGTH)
    history.record(BLEACH, 7, LENGTH, LENGTH)

    assert tracker.send()
    assert account.lists[52991] == listed("completed", 28)
    assert account.lists[269] == listed("watching", 7)
    assert messages == ["  MyAnimeList: Frieren, completed", "  MyAnimeList: Bleach, 7 of 28"]
    assert tracker.send()
    assert account.requests == 2


def test_nothing_is_said_when_the_list_is_already_ahead(tracker, history, account, messages):
    account.lists[52991] = listed("completed", 28)
    history.record(FRIEREN, 1, LENGTH, LENGTH)

    assert tracker.send()
    assert messages == []
    assert history.unsent() == []


def test_progress_waits_while_mal_cannot_be_reached(tracker, history, account, messages):
    account.errors[52991] = MalError("Could not reach MyAnimeList.")
    history.record(FRIEREN, 1, LENGTH, LENGTH)

    assert not tracker.send()
    assert tracker.status(BLEACH) is None
    assert account.requests == 1  # the viewer does not wait for a second failure
    assert messages == [
        "Could not reach MyAnimeList. Your progress is saved and will be sent later."
    ]
    account.errors.clear()
    assert tracker.send()
    assert account.lists[52991].watched == 1
    assert tracker.status(FRIEREN) == account.lists[52991]


def test_refused_title_does_not_block_the_others(tracker, history, account, messages):
    account.errors[52991] = Rejected("MyAnimeList refused the request (HTTP 404).")
    history.record(FRIEREN, 1, LENGTH, LENGTH)
    history.record(BLEACH, 7, LENGTH, LENGTH)

    assert tracker.send()
    assert messages[0] == "Frieren, episode 1: MyAnimeList refused the request (HTTP 404)."
    assert account.lists[269].watched == 7
    assert history.unsent() == []


def test_expired_login_is_reported_once(tracker, history, account, messages):
    account.errors[52991] = LoginRequired("MyAnimeList wants you to log in again: anime login.")
    history.record(FRIEREN, 1, LENGTH, LENGTH)

    assert not tracker.send()
    assert not tracker.send()
    assert tracker.status(FRIEREN) is None
    assert len(messages) == 1
    assert history.unsent() == [(FRIEREN, 1)]


@pytest.mark.parametrize("error", [MalError("Unreachable."), Rejected("Refused."), LoginRequired()])
def test_reports_say_what_the_interface_adds_to_an_error(history, account, messages, error):
    tracker = Tracker(history, account, messages.append, lambda error: f"{error} Do this.")
    account.errors[52991] = error
    history.record(FRIEREN, 1, LENGTH, LENGTH)

    tracker.status(FRIEREN)
    tracker.send()

    assert messages and all(f"{error} Do this." in message for message in messages)


def test_title_without_an_entry_stays_unsent(tracker, history, account):
    history.record(NO_ID, 1, LENGTH, LENGTH)

    assert tracker.send()
    assert tracker.status(NO_ID) is None
    assert account.requests == 0
    assert history.unsent() == [(NO_ID, 1)]


def test_without_an_account_nothing_happens(history, messages):
    history.record(FRIEREN, 1, LENGTH, LENGTH)
    tracker = Tracker(history, None, messages.append)

    assert not tracker.send()
    assert tracker.status(FRIEREN) is None
    assert tracker.titles() == []
    assert messages == []
    assert history.unsent() == [(FRIEREN, 1)]


def test_overlapping_sends_never_lower_the_count(history, account, messages, monkeypatch):
    lock = WatchedLock()
    monkeypatch.setattr(tracker_module, "Lock", lambda: lock)
    tracker = Tracker(history, account, messages.append)
    account.lists[52991] = listed("watching", 5)
    history.record(FRIEREN, 6, LENGTH, LENGTH)
    account.gate = gate = Gate()
    with ThreadPoolExecutor() as pool:
        first = pool.submit(tracker.send)
        assert gate.reached.wait(5)  # it has read 5 and is going to write 6
        history.record(FRIEREN, 7, LENGTH, LENGTH)
        second = pool.submit(tracker.send)
        second.add_done_callback(lambda _: lock.waited_for.set())  # it did not wait at all
        assert lock.waited_for.wait(5)
        gate.opened.set()

    assert first.result() and second.result()
    assert account.updates == [6, 7]
    assert history.unsent() == []


@pytest.mark.parametrize(
    "error", [None, MalError("Unreachable."), Rejected("Refused."), LoginRequired()]
)
def test_a_switch_during_a_request_leaves_the_rest_to_the_new_account(
    tracker, history, account, messages, error
):
    history.record(FRIEREN, 1, LENGTH, LENGTH)
    history.record(BLEACH, 7, LENGTH, LENGTH)
    if error:
        account.errors[52991] = error
    account.gate = gate = Gate()
    new = FakeAccount()
    with ThreadPoolExecutor() as pool:
        sending = pool.submit(tracker.send)
        assert gate.reached.wait(5)
        tracker.switch(new)  # does not wait for the request
        gate.opened.set()

    assert not sending.result()
    assert (account.requests, account.updates) == (1, [])
    assert messages == []  # nothing about the account that was left
    assert tracker.refusal is None
    assert tracker.send()
    assert new.updates == [1, 7]


def test_an_episode_written_during_a_switch_is_sent_to_the_new_account_too(
    tracker, history, account, messages
):
    history.record(FRIEREN, 1, LENGTH, LENGTH)
    account.update_gate = gate = Gate()
    new = FakeAccount()
    with ThreadPoolExecutor() as pool:
        sending = pool.submit(tracker.send)
        assert gate.reached.wait(5)
        tracker.switch(new)
        gate.opened.set()

    assert not sending.result()
    assert account.updates == [1]
    assert messages == []
    assert history.unsent() == [(FRIEREN, 1)]
    assert tracker.send()
    assert new.updates == [1]


def test_nothing_is_sent_after_a_switch_to_no_account(tracker, history, account):
    tracker.switch(None)
    history.record(FRIEREN, 1, LENGTH, LENGTH)

    assert not tracker.send()
    assert tracker.status(FRIEREN) is None
    assert account.requests == 0
    assert history.unsent() == [(FRIEREN, 1)]


def test_an_expired_login_does_not_carry_over_to_the_next(tracker, history, account):
    account.errors[52991] = LoginRequired()
    history.record(FRIEREN, 1, LENGTH, LENGTH)
    assert not tracker.send()
    assert isinstance(tracker.refusal, LoginRequired)

    new = FakeAccount()
    tracker.switch(new)
    assert tracker.refusal is None
    assert tracker.send()
    assert new.updates == [1]


def test_status_of_an_account_that_was_left_meanwhile_is_not_used(tracker, account):
    account.lists[52991] = listed("watching", 5)
    account.gate = gate = Gate()
    with ThreadPoolExecutor() as pool:
        asking = pool.submit(tracker.status, FRIEREN)
        assert gate.reached.wait(5)
        tracker.switch(None)
        gate.opened.set()

    assert asking.result() is None


def test_a_refused_title_does_not_hide_the_status_of_others(tracker, account, messages):
    account.errors[52991] = Rejected("MyAnimeList refused the request (HTTP 404).")
    account.lists[269] = listed("watching", 7)

    assert tracker.status(FRIEREN) is None
    assert tracker.status(BLEACH) == account.lists[269]
    assert messages == ["MyAnimeList refused the request (HTTP 404)."]


def test_the_fetched_list_answers_for_a_title_that_cannot_be_asked_about(
    tracker, account, messages
):
    account.lists[52991] = listed("watching", 5)
    tracker.titles()
    account.errors[52991] = MalError("Unreachable.")

    assert tracker.status(FRIEREN) == listed("watching", 5)
    assert tracker.status(FRIEREN) == listed("watching", 5)  # without asking again
    assert account.requests == 2  # the list and one question
    assert messages == ["Unreachable."]


@pytest.mark.parametrize("failing", ["status", "send"])
def test_the_list_is_not_asked_for_right_after_a_failure(tracker, history, account, failing):
    account.errors[52991] = MalError("Unreachable.")
    history.record(FRIEREN, 1, LENGTH, LENGTH)
    if failing == "status":
        tracker.status(FRIEREN)
    else:
        assert not tracker.send()

    with pytest.raises(MalError, match="Unreachable"):
        tracker.titles()
    assert account.requests == 1


def test_a_failure_is_forgotten_after_a_minute(tracker, account, monkeypatch):
    now = 1000.0
    monkeypatch.setattr(tracker_module, "time", SimpleNamespace(monotonic=lambda: now))
    account.errors[52991] = MalError("Unreachable.")
    assert tracker.status(FRIEREN) is None
    account.errors.clear()
    account.lists[52991] = listed("watching", 5)

    now += FORGET_AFTER - 1
    assert tracker.status(FRIEREN) is None
    now += 2
    assert tracker.status(FRIEREN) == listed("watching", 5)


def test_a_question_about_a_title_is_given_up_after_a_few_seconds(
    tracker, account, messages, monkeypatch
):
    assert STATUS_TIMEOUT == 4
    monkeypatch.setattr(tracker_module, "STATUS_TIMEOUT", 0.2)
    account.gate = gate = Gate()  # the answer does not come, whatever the client makes of that
    began = time.monotonic()

    assert tracker.status(FRIEREN) is None
    assert time.monotonic() - began < 2
    assert account.timeouts == [0.2]
    assert messages == ["Could not reach MyAnimeList: timed out."]
    gate.opened.set()


DECISIONS = [("dropped", False), ("on_hold", False), ("plan_to_watch", False), ("completed", True)]


@pytest.mark.parametrize(("state", "rewatching"), DECISIONS)
def test_a_later_decision_on_mal_stands(tracker, history, account, messages, state, rewatching):
    history.record(FRIEREN, 5, LENGTH, LENGTH)
    account.lists[52991] = listed(state, 2, time.time() + 60, rewatching)

    assert tracker.send()
    assert account.updates == []
    assert messages == []
    assert history.unsent() == []  # it counts as sent, nothing brings it up again


@pytest.mark.parametrize(("state", "rewatching"), DECISIONS)
def test_an_episode_watched_after_a_decision_is_sent(tracker, history, account, state, rewatching):
    account.lists[52991] = listed(state, 2, time.time() - 60, rewatching)
    history.record(FRIEREN, 5, LENGTH, LENGTH)

    assert tracker.send()
    assert account.updates == [5]


@pytest.mark.parametrize("state", ["watching", None])
def test_a_later_count_or_removal_does_not_keep_an_episode_back(tracker, history, account, state):
    history.record(FRIEREN, 5, LENGTH, LENGTH)
    if state:  # the count was lowered by hand, otherwise the title was taken off the list
        account.lists[52991] = listed(state, 2, time.time() + 60)

    assert tracker.send()
    assert account.updates == [5]


def test_what_the_program_has_written_itself_is_no_decision(tracker, history, account):
    """In a rewatch, on a computer whose clock is behind the one of MyAnimeList."""

    def update(mal_id, changes):
        account.updates.append(changes["num_watched_episodes"])
        count, later = changes["num_watched_episodes"], time.time() + 3600
        account.lists[mal_id] = listed("completed", count, later, is_rewatching=True)
        return account.lists[mal_id]

    account.update = update
    account.lists[52991] = listed("completed", 0, time.time() - 60, is_rewatching=True)

    for episode in (1, 2):
        history.record(FRIEREN, episode, LENGTH, LENGTH)
        assert tracker.send()

    assert account.updates == [1, 2]


def switch_accounts(monkeypatch):
    """What login.account_since() says once somebody else has logged in."""
    moment = time.time()
    monkeypatch.setattr(tracker_module, "account_since", lambda: moment)


def test_what_the_account_before_has_not_got_is_not_sent_to_this_one(
    tracker, history, account, messages, monkeypatch
):
    history.record(FRIEREN, 5, LENGTH, LENGTH)
    switch_accounts(monkeypatch)

    assert tracker.send()
    assert account.requests == 0
    assert messages == []
    assert history.unsent() == []  # it is not offered again


def test_what_was_for_the_account_before_is_set_aside_although_nothing_can_be_sent(
    tracker, history, account, monkeypatch
):
    history.record(BLEACH, 2, LENGTH, LENGTH)
    history.record(FRIEREN, 7, LENGTH, LENGTH)
    switch_accounts(monkeypatch)
    history.record(BLEACH, 3, LENGTH, LENGTH)  # the first title in the queue, and it fails
    account.errors[269] = MalError("Unreachable.")

    assert not tracker.send()
    assert history.unsent() == [(BLEACH, 3)]


def test_an_episode_finished_after_the_switch_is_sent_although_a_higher_one_waits(
    tracker, history, account, monkeypatch
):
    history.record(FRIEREN, 7, LENGTH, LENGTH)
    history.record(BLEACH, 2, LENGTH, LENGTH)
    switch_accounts(monkeypatch)
    history.record(FRIEREN, 3, LENGTH, LENGTH)

    assert tracker.send()
    assert account.updates == [3]
    assert history.unsent() == []


def test_a_login_as_somebody_else_during_a_send_keeps_the_episode_off_their_list(
    tracker, history, account, monkeypatch
):
    since = [0.0]
    monkeypatch.setattr(tracker_module, "account_since", lambda: since[0])
    history.record(FRIEREN, 5, LENGTH, LENGTH)
    answer = account.progress

    def progress(mal_id, timeout=None):
        since[0] = time.time()  # the request already goes out with the new login
        return answer(mal_id, timeout)

    account.progress = progress

    assert tracker.send()
    assert account.updates == []
    assert history.unsent() == []


def test_without_another_account_an_episode_started_again_is_still_sent(tracker, history, account):
    history.record(FRIEREN, 5, LENGTH, LENGTH)
    history.record(FRIEREN, 5, 600, LENGTH)

    assert tracker.send()
    assert account.updates == [5]


@pytest.mark.parametrize("method", ["unsent", "progress", "mark_sent"])
def test_a_history_that_cannot_be_used_does_not_get_in_the_way(
    tracker, history, account, messages, monkeypatch, method
):
    def fail(*args):
        raise HistoryError("Cannot use the watch history: database is locked.")

    history.record(FRIEREN, 1, LENGTH, LENGTH)
    monkeypatch.setattr(history, method, fail)

    assert not tracker.send()
    assert messages[-1] == "Cannot use the watch history: database is locked."
