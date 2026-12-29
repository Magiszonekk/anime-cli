"""The local history put together with the user's MyAnimeList list."""

import subprocess
import sys
from datetime import date
from threading import Barrier, Lock

import pytest

from anime_cli import providers
from anime_cli.history import Entry, Progress
from anime_cli.library import CHECKS_AT_ONCE, Title, combine, find_new_episodes
from anime_cli.mal import Airing, ListState, ListStatus, MalTitle
from anime_cli.models import Anime, Audio, Episode
from anime_cli.providers import NoSource, Provider, ProviderUnavailable, default_provider

TODAY = date(2026, 12, 26)
LENGTH = 1440.0
FRIEREN = Anime("site", "frieren", "Frieren", mal_id=52991, episode_count=28)


def viewing(episode, position=LENGTH, at=100.0):
    return Progress(episode, position, LENGTH, position == LENGTH, at)


def on_mal(state, watched=0, at=100.0, *, mal_id=52991, total=28, rewatching=False, **fields):
    anime = Anime("myanimelist", str(mal_id), f"Title {mal_id}", mal_id, episode_count=total)
    status = ListStatus(ListState(state), watched, at, rewatching)
    details = {"airing": Airing.FINISHED, "end_date": None} | fields
    return MalTitle(anime, start_season=None, start_date=None, score=None, listed=status, **details)


def make_title(here=None, mal=None, total=28):
    anime = Anime("site", "frieren", "Frieren", mal_id=52991, episode_count=total)
    return Title(anime, Audio.SUB, here, here.episode if here and here.watched else 0, mal)


def test_combine_joins_titles_by_id_and_sorts_by_activity():
    here = Entry(FRIEREN, Audio.DUB, viewing(5, at=300), 5)
    unknown = Entry(Anime("site", "x", "Not on MyAnimeList"), Audio.SUB, viewing(1, at=250), 1)
    listed = [on_mal("watching", 5, 200), on_mal("completed", 12, 400, mal_id=1)]

    titles = combine([here, unknown], listed)
    assert [title.anime.title for title in titles] == ["Title 1", "Frieren", "Not on MyAnimeList"]
    joined = titles[1]
    assert joined.anime is FRIEREN  # with the id that the video site knows
    assert joined.audio is Audio.DUB
    assert (joined.here, joined.mal) == (here.last, listed[0])


@pytest.mark.parametrize(
    ("title", "unfinished"),
    [
        pytest.param(make_title(viewing(4, 600)), True, id="interrupted"),
        pytest.param(make_title(viewing(4)), True, id="episodes left"),
        pytest.param(make_title(viewing(28)), False, id="all watched here"),
        pytest.param(make_title(viewing(28), total=None), True, id="length unknown"),
        pytest.param(make_title(None, on_mal("watching", 4)), True, id="watching"),
        pytest.param(make_title(None, on_mal("on_hold", 4)), True, id="on hold"),
        pytest.param(make_title(None, on_mal("plan_to_watch")), False, id="planned"),
        pytest.param(make_title(None, on_mal("completed", 28)), False, id="completed"),
        pytest.param(
            make_title(None, on_mal("completed", 3, rewatching=True)), True, id="rewatching"
        ),
        pytest.param(
            make_title(viewing(4), on_mal("dropped", 4, 200)), False, id="dropped afterwards"
        ),
        pytest.param(
            make_title(viewing(5, 600, 300), on_mal("dropped", 4, 200)), True, id="picked up again"
        ),
    ],
)
def test_is_unfinished(title, unfinished):
    assert title.is_unfinished is unfinished


@pytest.mark.parametrize(
    ("mal", "followed"),
    [
        pytest.param(on_mal("watching", 11, airing=Airing.NOW), True, id="airing"),
        pytest.param(on_mal("watching", 9, airing=Airing.NOW, total=None), True, id="open end"),
        pytest.param(on_mal("watching", 28, airing=Airing.NOW), False, id="all watched"),
        pytest.param(on_mal("watching", 27, end_date="2026-12-18"), True, id="just ended"),
        pytest.param(on_mal("watching", 27, end_date="2026-06-18"), False, id="ended long ago"),
        pytest.param(on_mal("on_hold", 11, airing=Airing.NOW), False, id="on hold"),
        pytest.param(None, False, id="not on the list"),
    ],
)
def test_is_followed(mal, followed):
    assert make_title(viewing(1), mal, total=None).is_followed(TODAY) is followed


class Site(Provider):
    name = "site"

    def search(self, query):
        return [Anime("site", "found", query, mal_id=1)]

    def episodes(self, anime, audio=Audio.SUB):
        if anime.provider_id == "frieren":
            raise ProviderUnavailable("The site does not respond.")
        return [Episode(number) for number in range(1, 8)]

    def streams(self, anime, episode, audio=Audio.SUB):
        raise NotImplementedError


def test_find_new_episodes():
    behind, caught_up = on_mal("watching", 5, mal_id=1), on_mal("watching", 7, mal_id=1)
    titles = [Title(title.anime, Audio.SUB, None, 0, title) for title in (behind, caught_up)] + [
        make_title(None, on_mal("watching", 1))
    ]

    [(title, episodes)], [error] = find_new_episodes(Site(), titles)
    assert title.anime.provider_id == "found"
    assert [episode.number for episode in episodes] == [6, 7]
    assert str(error) == "The site does not respond."


@pytest.mark.parametrize("count", [0, 9])
def test_without_a_video_source_there_is_one_error_however_many_titles(monkeypatch, count):
    monkeypatch.setattr(providers, "entry_points", lambda group: [])

    with pytest.raises(NoSource, match="No video source is installed"):
        find_new_episodes(default_provider(), [make_title(None, on_mal("watching", 1))] * count)


def test_a_few_titles_are_checked_at_a_time():
    together = Barrier(CHECKS_AT_ONCE, timeout=5)  # breaks if fewer are checked at once
    lock = Lock()
    running = most = 0

    class SlowSite(Site):
        def episodes(self, anime, audio=Audio.SUB):
            nonlocal running, most
            with lock:
                running += 1
                most = max(most, running)
            together.wait()
            with lock:
                running -= 1
            return [Episode(1)]

    numbers = range(1, 3 * CHECKS_AT_ONCE + 1)
    titles = [
        Title(Anime("site", str(n), f"Title {n}", n), Audio.SUB, None, 0, on_mal("watching"))
        for n in numbers
    ]
    found, _ = find_new_episodes(SlowSite(), titles)

    assert most == CHECKS_AT_ONCE
    assert [title.anime.mal_id for title, _ in found] == list(numbers)  # the order stays


def test_quitting_does_not_wait_for_the_checks():
    program = """
import threading

from anime_cli.library import Title, find_new_episodes
from anime_cli.models import Anime, Audio

asked = threading.Event()


class DeadSite:
    name = "site"

    def episodes(self, anime, audio):
        asked.set()
        threading.Event().wait()


title = Title(Anime("site", "x", "X"), Audio.SUB, None, 0, None)
threading.Thread(target=find_new_episodes, args=(DeadSite(), [title] * 9), daemon=True).start()
assert asked.wait(5)
"""

    subprocess.run([sys.executable, "-c", program], check=True, timeout=30)
