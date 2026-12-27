"""Plays episodes while the interface goes on, and the bar that shows it on every screen."""

import threading
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, cast

from textual.app import App
from textual.content import Content
from textual.signal import Signal
from textual.timer import Timer
from textual.widget import Widget

from anime_cli.history import HistoryError, Progress, is_finished
from anime_cli.mal import MalError
from anime_cli.models import Anime, Audio, Episode, Stream
from anime_cli.player import PlayerError
from anime_cli.providers import ProviderError
from anime_cli.session import Session, episode_suffix
from anime_cli.text import clock, printable
from anime_cli.tui.backend import Backend, explain
from anime_cli.tui.settings import Settings

if TYPE_CHECKING:
    from anime_cli.tui.app import AnimeApp

CHANGE_INTERVAL = 0.25  # seconds between two reports of the position
CLOSE_TIMEOUT = 3.0  # seconds that close() waits for the player at most
GAP = "   "  # between the parts of the bar
MIN_BAR = 10  # cells, a shorter progress bar says nothing
MIN_NAME = 8  # cells of the name that stay before other things are given up
MIN_OPENING = 14  # cells for the server and quality, however long the title is


@dataclass(frozen=True, slots=True)
class Playing:
    """What is being played, or looked up to be played."""

    anime: Anime  # as the video site knows it, or as asked for while the title is looked up
    episode: Episode | None = None  # None while the title is being looked up
    stream: Stream | None = None  # None while its streams are being looked up
    position: float | None = None  # None until there is a picture
    duration: float | None = None
    paused: bool = False
    audio: Audio = Audio.SUB


@dataclass(frozen=True, slots=True)
class Ended:
    """An episode that has just stopped playing. Its progress is already saved."""

    anime: Anime  # as the video site knows it, so provider_id tells whose episode it was
    episode: Episode
    progress: Progress | None  # None when it was closed too early to be remembered


class Playback:
    """Plays one episode at a time, in a thread of its own.

    The methods are for the interface's thread, and the signals are published there. Only close()
    blocks. What goes wrong is shown to the user as a notification. Subscribe to the signals in
    on_mount.

    Every request gets a daemon thread, which finds what to play and then waits until the player
    is free. Asking for something else sets the stop event of the request before it: its thread
    closes its player, or drops what it was still looking up.
    """

    changed: Signal[Playing | None]  # a few times per second, None when nothing plays any more
    # After every episode that had a picture, also a replaced one. MyAnimeList may not know yet.
    ended: Signal[Ended]

    def __init__(self, app: App[None], backend: Backend, settings: Settings) -> None:
        self.changed = Signal(app, "playback-changed")
        self.ended = Signal(app, "playback-ended")
        self._app = app
        self._backend = backend
        self._settings = settings
        self._request: _Request | None = None  # what the user wants to watch now
        self._playing: Playing | None = None  # what was last published about it
        self._timer: Timer | None = None
        self._player = threading.Lock()  # held while mpv is open and until its position is saved

    @property
    def playing(self) -> Playing | None:
        """What plays or is being looked up, as last published by ``changed``."""
        return self._playing

    def play(self, session: Session, episode: Episode) -> None:
        """Play an episode from where it was left. Closes the one that is playing now.

        Does nothing if that episode is already playing or opening.
        """
        current = self._request
        if (
            current is not None
            and not current.over
            and current.audio == session.audio
            and current.playing.episode is not None
            and current.playing.episode.number == episode.number
            and current.playing.anime.provider_id == session.anime.provider_id
        ):
            return
        request = _Request(Playing(session.anime, episode, audio=session.audio), session.audio)
        self._switch_to(request)
        self._start(request, lambda: (session, episode))

    def play_next(self, anime: Anime, audio: Audio) -> None:
        """Look a title up and play what ``anime continue`` would play.

        Closes what is playing at once. While this very title is playing or being looked up it
        does nothing, until the episode has been watched far enough to count as finished, and it
        keeps the audio that plays. Tells the user when there is nothing left to watch.
        """
        current = self._request
        if current is not None and not current.over and same_title(current.playing.anime, anime):
            audio = current.audio
            now = current.playing
            if now.position is None or not is_finished(now.position, now.duration):
                return
            if current.session is not None and current.session.after(now.episode.number) is None:
                self._say_nothing_left(now.anime)  # and the end of the last one stays on
                return
        request = _Request(Playing(anime, audio=audio), audio)
        self._switch_to(request)
        self._start(request, lambda: self._look_up(request))

    def stop(self) -> None:
        """Close the player, or give up looking for something to play."""
        self._switch_to(None)

    def let_go(self) -> None:
        """Have the player closed and its position saved, without waiting and without telling.

        For signal handlers, which can interrupt the interface at any moment.
        """
        if (request := self._request) is not None:
            request.stop.set()

    def close(self) -> None:
        """Close the player and wait until its position is saved, but never for the network.

        For when the interface has ended, so the screens are not told.
        """
        if self._request is not None:
            self._request.stop.set()
            self._request = None
        self._playing = None
        if self._player.acquire(timeout=CLOSE_TIMEOUT):
            self._player.release()

    # In the interface's thread

    def _switch_to(self, request: "_Request | None") -> None:
        if self._request is not None:
            self._request.stop.set()
        self._request = request
        self._show(request.playing if request else None)

    def _show(self, playing: Playing | None) -> None:
        if playing == self._playing:
            return
        self._playing = playing
        if playing is None:
            if self._timer is not None:
                self._timer.stop()
                self._timer = None
        elif self._timer is None:
            self._timer = self._app.set_interval(CHANGE_INTERVAL, self._tick)
        self.changed.publish(playing)

    def _tick(self) -> None:
        """Pass the position on. The player reports it far too often to pass on every time."""
        if self._request is not None:
            self._show(self._request.playing)

    def _update(self, request: "_Request") -> None:
        if request is self._request:
            self._show(request.playing)

    def _clear(self, request: "_Request") -> None:
        """Show that nothing plays, unless something else has been asked for meanwhile."""
        if request is self._request:
            self._request = None
            self._show(None)

    def _saved(self, request: "_Request", ended: Ended) -> None:
        self._clear(request)
        if request.seen:
            self.ended.publish(ended)

    def _nothing_left(self, request: "_Request") -> None:
        if request is self._request:
            self._clear(request)
            self._say_nothing_left(request.playing.anime)

    def _say_nothing_left(self, anime: Anime) -> None:
        title = printable(anime.title)
        self._app.notify(f"{title}: nothing left to watch for now.", markup=False)

    def _failed(self, request: "_Request", error: Exception) -> None:
        if request.stop.is_set() and not request.seen:
            return  # it was only looked up, and nobody waits for it any more
        self._clear(request)
        # A message can quote a site or mpv, which must not be able to drive the terminal.
        message = "\n".join(printable(line) for line in explain(error).splitlines())
        self._app.notify(message, severity="error", markup=False)

    def _crash(self, error: Exception) -> None:
        raise error  # a bug, it has to end the program with its traceback

    # In the thread of a request

    def _start(
        self, request: "_Request", find: Callable[[], tuple[Session, Episode] | None]
    ) -> None:
        def run() -> None:
            try:
                found = find()
                if found is not None:
                    self._watch(request, *found)
            except (HistoryError, MalError, PlayerError, ProviderError) as error:
                self._hand_over(self._failed, request, error)
            except Exception as error:
                self._hand_over(self._crash, error)

        threading.Thread(target=run, name="playback", daemon=True).start()

    def _look_up(self, request: "_Request") -> tuple[Session, Episode] | None:
        anime = request.playing.anime
        session = self._backend.open(anime, request.audio, self._settings.max_height)
        if request.stop.is_set():
            return None
        with self._player:
            pass  # the player before this one has saved its position now, up_next() needs it
        if request.stop.is_set():
            return None
        episode = session.up_next()
        if episode is None:
            self._hand_over(self._nothing_left, request)
            return None
        request.playing = Playing(session.anime, episode, audio=request.audio)
        self._hand_over(self._update, request)
        return session, episode

    def _watch(self, request: "_Request", session: Session, episode: Episode) -> None:
        times: tuple[float, float | None] | None = None  # the latest that mpv has told
        picture = False  # whether the current stream has something on the screen

        def show() -> None:
            if picture and times:
                position, duration = times
                request.playing = replace(request.playing, position=position, duration=duration)
                request.seen = True  # the timer of the interface passes it on

        def on_stream(stream: Stream) -> None:
            nonlocal times, picture
            times, picture = None, False
            request.playing = replace(request.playing, stream=stream, position=None, duration=None)
            self._hand_over(self._update, request)

        def on_progress(position: float, duration: float | None) -> None:
            nonlocal times
            times = position, duration
            show()

        def on_picture() -> None:
            nonlocal picture
            picture = True
            show()

        def on_pause(paused: bool) -> None:
            request.playing = replace(request.playing, paused=paused)
            self._hand_over(self._update, request)

        def on_saved(progress: Progress | None) -> None:
            request.over = True  # at once, the interface only hears of it a little later
            self._hand_over(self._saved, request, Ended(session.anime, episode, progress))

        request.session = session
        session.max_height = self._settings.max_height
        session.play(
            episode,
            on_stream=on_stream,
            on_progress=on_progress,
            on_pause=on_pause,
            on_picture=on_picture,
            on_saved=on_saved,
            stop=request.stop,
            player_lock=self._player,
        )

    def _hand_over(self, callback: Callable[..., None], *args: object) -> None:
        """Have the interface's thread call ``callback``, without waiting for it."""
        with suppress(RuntimeError):  # its event loop is closed, the interface has ended
            self._app.call_later(callback, *args)


class _Request:
    """Something the user asked to watch, from the lookup until its player is gone."""

    def __init__(self, playing: Playing, audio: Audio) -> None:
        self.playing = playing  # its thread replaces it as a whole, the interface reads it
        self.audio = audio
        self.stop = threading.Event()  # set by the interface when it wants something else
        self.seen = False  # whether there has been a picture
        self.over = False  # its player is closed, asking for the same again starts anew
        self.session: Session | None = None  # once it is on its way to the player


def same_title(one: Anime, other: Anime) -> bool:
    """Like the history, go by the shared ids first: the video site's own id can change."""
    if one.mal_id is not None and other.mal_id is not None:
        return one.mal_id == other.mal_id
    if one.anilist_id is not None and other.anilist_id is not None:
        return one.anilist_id == other.anilist_id
    return (one.provider, one.provider_id) == (other.provider, other.provider_id)


class PlaybackBar(Widget):
    """One line about what is playing. It takes no space when there is nothing.

    A screen only has to yield it: it follows app.playback by itself. It docks one line above the
    bottom of the screen, where it counts on a Footer below it.
    """

    COMPONENT_CLASSES = {
        "playback--sign",
        "playback--title",
        "playback--note",
        "playback--paused",
        "playback--done",
        "playback--rest",
    }

    SCOPED_CSS = False  # for the rule about notifications
    DEFAULT_CSS = """
    PlaybackBar {
        display: none;
        dock: bottom;
        margin-bottom: 1;  /* the footer */
        height: 1;
        padding: 0 1;
        background: $surface;
        color: $foreground;
        text-wrap: nowrap;
    }
    PlaybackBar > .playback--sign { color: $text-accent; }
    PlaybackBar > .playback--title { text-style: bold; }
    PlaybackBar > .playback--note { color: $foreground-muted; }
    PlaybackBar > .playback--paused { color: $text-warning; text-style: bold; }
    PlaybackBar > .playback--done { color: $primary; }
    PlaybackBar > .playback--rest { color: $foreground 30%; }
    PlaybackBar:ansi > .playback--rest { color: $foreground; text-style: dim; }
    .-playback ToastRack { margin-bottom: 2; }  /* so that notifications do not cover the bar */
    """

    _playing: Playing | None = None

    def on_mount(self) -> None:
        playback = cast("AnimeApp", self.app).playback
        playback.changed.subscribe(self, self._follow)
        self._follow(playback.playing)

    def _follow(self, playing: Playing | None) -> None:
        self._playing = playing
        self.display = playing is not None
        if self.is_attached:  # a signal can arrive while the screen is being closed
            self.screen.set_class(self.display, "-playback")
        self.refresh()

    def render(self) -> Content:
        return _line(self._playing, self.size.width) if self._playing else Content("")


def _line(playing: Playing, width: int) -> Content:
    """A sign, what plays, how far it is and, if there is room, a progress bar.

    When it gets narrow the progress bar goes first, then the title is cut and, if even that is
    not enough, the length of the video. The episode number and the position stay.
    """
    name = printable(playing.anime.title)
    suffix = "" if playing.episode is None else episode_suffix(playing.anime, playing.episode)
    position, duration = playing.position, playing.duration
    sign = "‖" if playing.paused else "▷" if position is None else "▶"
    paused = ""
    if playing.paused:
        paused = "paused " if position is not None else "paused, "  # before "opening …"
    room = width - _cells(f"{sign} {GAP}{paused}")  # shared by the title and the status
    needed = min(_cells(name), MIN_NAME) + _cells(suffix)  # for the title to still say much
    if position is None:
        status = _waiting(playing, room, name, suffix)
    else:
        status = clock(position)
        if duration is not None and needed + _cells(f"{status} / {clock(duration)}") <= room:
            status += f" / {clock(duration)}"
    title = _cut(name, room - _cells(status), suffix)
    parts = [
        (sign, ".playback--sign"),
        " ",
        (title, ".playback--title"),
        GAP,
        (paused, ".playback--paused"),
        (status, ".playback--note" if position is None else ""),
    ]

    cells = room - _cells(title) - _cells(status) - len(GAP)  # left for a progress bar
    if position is not None and duration and cells >= MIN_BAR:
        halves = int(min(max(position / duration, 0), 1) * cells * 2)
        done = "━" * (halves // 2) + "╸" * (halves % 2)
        parts += [GAP, (done, ".playback--done"), ("─" * (cells - len(done)), ".playback--rest")]
    return Content.assemble(*parts)


def _waiting(playing: Playing, room: int, name: str, suffix: str) -> str:
    """What is going on while there is no picture yet.

    It shares ``room`` with the title, which is ``name`` and ``suffix``.
    """
    if playing.episode is None:
        return "looking up…"
    free = room - min(_cells(name), MIN_NAME) - _cells(suffix)  # beside a title that says much
    if playing.stream is None:
        text = "looking for streams…"
        return text if _cells(text) <= free else "looking up…"
    server = printable(playing.stream.server)
    quality = f", {playing.stream.height}p" if playing.stream.height else ""
    # Without the word there is more space for the server, the sign says enough.
    for text in (f"opening {server}{quality}…", f"{server}{quality}…"):
        if _cells(text) <= free:
            return text
    # The server is cut now. The title gives way to it, but never its episode number.
    spare = room - _cells(name + suffix)
    limit = room - min(_cells(name), 2) - _cells(suffix)
    return _cut(server, max(spare, min(MIN_OPENING, limit)), quality)


def _cut(text: str, room: int, suffix: str = "") -> str:
    """Fit ``text`` and ``suffix`` into ``room`` cells, with an ellipsis where text is missing.

    The suffix is only cut when there is no other way.
    """
    if _cells(text + suffix) <= room:
        return text + suffix
    if room - _cells(suffix) < 2:
        text, suffix = text + suffix, ""
    if room < 1:
        return ""
    kept = Content(text).truncate(room - _cells(suffix) - 1).plain
    return f"{kept.rstrip()}…{suffix}"


def _cells(text: str) -> int:
    """How many columns a text takes, Japanese characters take two."""
    return Content(text).cell_length
