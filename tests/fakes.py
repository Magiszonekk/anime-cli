"""Stand-ins for the video site, mpv, the menu and MyAnimeList, shared by several tests."""

import time
from dataclasses import replace

from anime_cli.mal import Airing, ListState, ListStatus, LoginRequired, MalTitle
from anime_cli.models import Anime, Audio, Episode, Stream
from anime_cli.player import Ending
from anime_cli.providers import NotFound, Provider

LENGTH = 1440.0


FRIEREN = Anime(
    provider="fake",
    provider_id="frieren",
    title="Frieren",
    mal_id=52991,
    kind="TV",
    year=2023,
    episode_count=4,
)


FRIEREN_2 = replace(FRIEREN, provider_id="frieren-2", title="Frieren Season 2", mal_id=59978)


def watched(state, count, updated_at=0.0):
    return ListStatus(ListState(state), count, updated_at)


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


class FakeSite(Provider):
    name = "fake"

    def __init__(self):
        self.titles = [FRIEREN]
        self.numbers = [1, 2, 2.5, 3]
        self.has_dub = True
        self.error = None
        self.searches = []

    def search(self, query):
        self.searches.append(query)
        if self.error:
            raise self.error
        return [anime for anime in self.titles if query.lower() in anime.title.lower()]

    def episodes(self, anime, audio=Audio.SUB):
        if anime.provider_id not in [known.provider_id for known in self.titles]:
            raise NotFound("The site does not know this title.")
        if audio is Audio.DUB and not self.has_dub:
            return []
        return [Episode(number) for number in self.numbers]

    def streams(self, anime, episode, audio=Audio.SUB):
        base = f"https://example.com/{audio}/{episode.label}"
        return [Stream(f"{base}/{height}", "A", height) for height in (1080, 720, 480)]


class FakePlayer:
    """Stands in for mpv. The viewer closes each video at the next position from ``stops``."""

    def __init__(self):
        self.stops = []
        self.titles = []
        self.starts = []
        self.urls = []

    def play(self, streams, title, start, on_progress, on_stream):
        self.titles.append(title)
        self.starts.append(start)
        self.urls.append([stream.url for stream in streams])
        stop = self.stops.pop(0)
        on_stream(streams[0])
        if isinstance(stop, Exception):
            raise stop
        on_progress(stop, LENGTH)
        return Ending.FINISHED if stop == LENGTH else Ending.STOPPED


class FakeMenu:
    """Picks the first label that contains the next of ``answers``, None backs out."""

    def __init__(self):
        self.answers = []
        self.shown = []

    def choose(self, prompt, labels, default=0, header="", always_ask=False):
        if len(labels) == 1 and not always_ask:
            return 0
        self.shown.append((prompt, labels, default))
        answer = self.answers.pop(0)
        if answer is None:
            return None
        return next(index for index, label in enumerate(labels) if answer in label)


class FakeMal:
    """Stands in for MyAnimeList, with the public lists and the user's own."""

    def __init__(self):
        self.titles = []  # of every season
        self.listed = {}  # the user's list by id
        self.logged_in = False
        self.error = None
        self.asked = []

    def season(self, year, name):
        self.asked.append((year, name))
        self.fail()
        return self.titles

    def open_account(self):
        if not self.logged_in:
            raise LoginRequired("This needs your MyAnimeList account. Log in: anime login")
        return self

    def user_name(self):
        return "tester"

    def my_list(self):
        self.fail()
        return list(self.listed.values())

    def progress(self, mal_id):
        self.fail()
        title = self.listed.get(mal_id)
        return title and title.listed, 4

    def update(self, mal_id, changes):
        self.fail()
        status = watched(changes["status"], changes["num_watched_episodes"], time.time())
        self.listed[mal_id] = on_mal(replace(FRIEREN, mal_id=mal_id), listed=status)
        return status

    def fail(self):
        if self.error:
            raise self.error

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        pass
