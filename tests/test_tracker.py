"""Decisions about the user's MyAnimeList list, and sending progress to it."""

import pytest

from anime_cli.history import History, Progress
from anime_cli.mal import ListState, ListStatus, LoginRequired, MalError, Rejected
from anime_cli.models import Anime
from anime_cli.tracker import Tracker, changes_for, latest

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
    ],
)
def test_latest(here, watched_up_to, status, episode):
    last = latest(here, watched_up_to, status)

    assert (last and last.episode) == episode
    if here and episode == here.episode:
        assert last is here
    elif last:
        assert last.finished


class FakeAccount:
    def __init__(self):
        self.lists = {}
        self.errors = {}
        self.requests = 0

    def progress(self, mal_id):
        self.requests += 1
        if error := self.errors.get(mal_id):
            raise error
        return self.lists.get(mal_id), 28

    def update(self, mal_id, changes):
        status = listed(changes["status"], changes["num_watched_episodes"])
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
