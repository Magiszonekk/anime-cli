"""Stand-ins for the video site, mpv, the menu and MyAnimeList, shared by several tests."""

import asyncio
import queue
import threading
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
    """Stands in for mpv.

    The viewer closes each video at the next position from ``stops``. With ``holds`` set, a video
    stays open instead, until the test lets it go on or the program stops it.
    """

    def __init__(self):
        self.stops = []
        self.titles = []
        self.starts = []
        self.urls = []
        self.holds = False
        self.videos = queue.Queue()  # the held ones, in the order they were opened
        self.open = 0  # how many of them are open now
        self.most_open = 0
        self._counting = threading.Lock()

    def play(
        self,
        streams,
        title,
        start,
        on_progress,
        on_stream,
        on_pause=lambda paused: None,
        on_picture=lambda: None,
        stop=None,
    ):
        if stop is not None and stop.is_set():
            return Ending.STOPPED
        self.titles.append(title)
        self.starts.append(start)
        self.urls.append([stream.url for stream in streams])
        if self.holds:
            video = FakeVideo(title, streams, on_progress, on_stream, on_pause, on_picture)
            return self._hold(video, stop)
        position = self.stops.pop(0)
        on_stream(streams[0])
        if isinstance(position, Exception):
            raise position
        on_progress(position, LENGTH)
        on_picture()
        return Ending.FINISHED if position == LENGTH else Ending.STOPPED

    async def video(self):
        """Wait for the next held video to open, while the interface goes on."""
        async with asyncio.timeout(10):
            while self.videos.empty():
                await asyncio.sleep(0.01)
        return self.videos.get()

    def _hold(self, video, stop):
        with self._counting:
            self.open += 1
            self.most_open = max(self.most_open, self.open)
        try:
            video.next_stream()
            self.videos.put(video)
            return video.run(stop)
        finally:
            with self._counting:
                self.open -= 1
            video.closed.set()


class FakeVideo:
    """A video that stays open while the test plays the viewer.

    It is opening its first stream and has no picture until ``move``. The methods that act on it
    return once that has happened, in the thread of the player like the real one.
    """

    def __init__(self, title, streams, on_progress, on_stream, on_pause, on_picture):
        self.title = title
        self.closed = threading.Event()
        self.stopped = False  # by the program, not by the viewer
        self._streams = iter(streams)
        self._on_progress = on_progress
        self._on_stream = on_stream
        self._on_pause = on_pause
        self._on_picture = on_picture
        self._actions = queue.Queue()

    def move(self, position, duration=LENGTH, picture=True):
        """Report a position. Without a picture mpv is still on its way there."""

        def report():
            self._on_progress(position, duration)
            if picture:
                self._on_picture()

        self._act(report)

    def pause(self, paused=True):
        self._act(lambda: self._on_pause(paused))

    def fail_over(self):
        """The stream breaks off and the next one takes over."""
        self._act(self.next_stream)

    def close(self):
        """The viewer closes the window."""
        self._act(lambda: Ending.STOPPED)

    def finish(self):
        """It plays to the end."""
        self.move(LENGTH)
        self._act(lambda: Ending.FINISHED)

    def fail(self, error):
        def give_up():
            raise error

        self._act(give_up)

    def next_stream(self):
        self._on_stream(next(self._streams))

    def run(self, stop):
        """What the player does until the video is over."""
        while stop is None or not stop.is_set():
            try:
                action, done = self._actions.get(timeout=0.01)
            except queue.Empty:
                continue
            try:
                ending = action()
            finally:
                done.set()
            if isinstance(ending, Ending):
                return ending
        self.stopped = True
        return Ending.STOPPED

    def _act(self, action):
        done = threading.Event()
        self._actions.put((action, done))
        assert done.wait(10), f"{self.title} is not open any more"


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
