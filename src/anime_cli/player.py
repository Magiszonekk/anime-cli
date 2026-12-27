"""Plays an episode in mpv and reports how far the viewer got."""

import json
import math
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
from collections import deque
from collections.abc import Callable, Sequence
from enum import Enum, auto
from typing import Any, Self

from anime_cli.models import Stream, Subtitle

STALL_TIMEOUT = 20.0  # seconds without progress before the next stream is tried
END_TOLERANCE = 15.0  # seconds, the announced length is not always exact
VERY_END = 3.0  # seconds before the end that may only be where mpv was sent, not where it is
SETTLE_TIME = 0.2  # seconds until mpv is asked again where it is, when its answer was in doubt
STOP_INTERVAL = 0.1  # seconds between two looks at whether another thread wants the end
STOP_GRACE = 0.5  # seconds mpv gets to quit by itself then, before it is killed
# The parts of mpv that report a download that failed: its own reader, and FFmpeg's.
NETWORK_ERRORS = ("curl", "stream", "ffmpeg")

OPTIONS = (
    "--idle=yes",  # keeps the window open while the next stream is being tried
    "--force-window=immediate",  # shows that something is happening while a stream opens
    "--script-opts-append=osc-idlescreen=no",
    "--keep-open=no",  # the end of the file has to be reported
    "--loop-file=no",  # a loop or a cut in the user's mpv.conf would change where an episode ends
    "--end=none",
    "--length=none",
    "--resume-playback=no",  # positions are kept in our own history
    "--save-position-on-quit=no",
    "--ytdl=no",  # the URLs are direct, yt-dlp would only delay the error
    "--network-timeout=15",
    "--cache-secs=30",  # some hosts refuse segments to a player that reads far ahead
    "--demuxer-lavf-o-append=seg_max_retry=3",  # by default ffmpeg skips a failed segment
    "--input-terminal=no",
    "--msg-level=all=error",
)


class PlayerError(Exception):
    """Playback failed. The message is shown to the user."""


class Ending(Enum):
    FINISHED = auto()  # played to the end
    STOPPED = auto()  # the viewer closed the player


def play(
    streams: Sequence[Stream],
    title: str,
    start: float = 0.0,
    on_progress: Callable[[float, float | None], None] = lambda position, duration: None,
    on_stream: Callable[[Stream], None] = lambda stream: None,
    on_pause: Callable[[bool], None] = lambda paused: None,
    on_picture: Callable[[], None] = lambda: None,
    stop: threading.Event | None = None,
) -> Ending:
    """Play the first stream that works and wait until the viewer is done.

    When a stream breaks off, the next one takes over at the same position. ``on_pause`` hears
    when the viewer pauses and when they go on. ``on_picture`` is called once a stream has
    something on the screen, and again after a jump.

    ``on_progress`` hears only of positions that mpv has really reached. While it is getting
    to where it was sent, after loading and after a jump, the last one stays: the stream can
    refuse, and then mpv goes on somewhere else. A jump to the very end that ends the file at
    once is the end of the episode, unless a download has just failed: then the stream counts
    as broken off.

    Another thread can end the playback by setting ``stop``, at any moment. mpv is then closed
    within about a second and the result is ``Ending.STOPPED``.
    """
    if stop is not None and stop.is_set():
        return Ending.STOPPED
    if shutil.which("mpv") is None:
        raise PlayerError("mpv is not installed.")
    position = start
    reason = "there are no streams"
    played = False

    def picture() -> None:
        nonlocal played
        played = True
        on_picture()

    with _Mpv(title, on_pause, stop) as mpv:
        try:
            # In this order, so that the length is usually known when the first position comes.
            mpv.observe("duration", "time-pos", "pause")
            mpv.command("request_log_messages", "warn")  # FFmpeg only warns about HTTP errors
            for stream in streams:
                mpv.check_stop()
                on_stream(stream)
                try:
                    return _play_stream(mpv, stream, position, on_progress, picture)
                except _StreamFailed as failure:
                    position, reason = failure.position, failure.reason
            mpv.check_stop()  # the end can be asked for just as the last stream fails
        except _Stopped:
            return Ending.STOPPED
        except _Closed:
            mpv.check_exit()
            return Ending.STOPPED
    if played:
        raise PlayerError("The stream broke off and no other one could take over.")
    raise PlayerError(f"None of the streams could be played, the last error was: {reason}.")


def _play_stream(
    mpv: "_Mpv",
    stream: Stream,
    start: float,
    on_progress: Callable[[float, float | None], None],
    on_picture: Callable[[], None],
) -> Ending:
    # mpv also understands local paths and its own pseudo protocols, the site must not use them.
    urls = [stream.url, stream.audio_url, *(subtitle.url for subtitle in stream.subtitles)]
    if not all(url is None or url.startswith(("https://", "http://")) for url in urls):
        raise _StreamFailed(start, "the site gave an address that is not a web address")

    headers = [f"{name}: {value}" for name, value in stream.headers.items()]
    mpv.command("set_property", "http-header-fields", headers)
    mpv.command("set_property", "audio-files", [stream.audio_url] if stream.audio_url else [])
    mpv.command("set_property", "start", f"{start:.3f}")
    mpv.load(stream.url)

    place = _Place(mpv, start, on_progress)
    heard = time.monotonic()  # when mpv last said something about the video
    while True:
        if place.ask_at is not None and time.monotonic() >= place.ask_at:
            place.look()
        if mpv.paused:
            heard = time.monotonic()
        silence_left = heard + STALL_TIMEOUT - time.monotonic()
        if silence_left <= 0:
            raise place.failed("the server stopped responding")
        try:
            message = mpv.next_message(
                silence_left if place.ask_at is None else min(silence_left, SETTLE_TIME)
            )
        except TimeoutError:
            continue
        if message.get("event") != "log-message":  # errors keep coming while nothing arrives
            heard = time.monotonic()
        match message:
            case {"event": "log-message", "prefix": module}:
                place.note_error(module)
            case {"event": "file-loaded"}:
                languages = mpv.command("get_property", "slang")
                for index, subtitle in enumerate(_readable(stream.subtitles, languages)):
                    mpv.command_async(
                        "sub-add",
                        subtitle.url,
                        "auto" if index else "select",
                        subtitle.label or "",
                        subtitle.language or "",
                    )
            case {"event": "property-change", "name": "duration", "data": int() | float() as value}:
                place.learn(value)
            case {"event": "property-change", "name": "time-pos", "data": int() | float() as value}:
                place.move(value)
            case {"event": "seek"}:
                place.jump()
            case {"event": "playback-restart"}:
                place.restart()
                on_picture()
            case {"event": "end-file", "reason": "quit" | "stop"}:
                return Ending.STOPPED
            case {"event": "end-file", **details}:
                if details.get("reason") == "eof" and place.played_out():
                    return Ending.FINISHED
                # A dropped connection is often reported as "eof", without an error.
                raise place.failed(details.get("file_error", "the stream broke off"))


class _Place:
    """Where the viewer is in a stream, as far as that is certain.

    After loading and after a jump, time-pos only names the place mpv is heading for, and the
    stream can refuse it: mpv reports the end of the video for a moment then, before it goes on
    somewhere else. So nothing counts until mpv, asked once playback has started again, says
    where it is. Until then the position from before stays.
    """

    def __init__(
        self, mpv: "_Mpv", start: float, on_progress: Callable[[float, float | None], None]
    ) -> None:
        self.position = start
        self.duration: float | None = None
        self.ask_at: float | None = None  # when to ask mpv again where it is
        self._mpv = mpv
        self._start = start
        self._on_progress = on_progress
        self._heading: float | None = start  # what time-pos names while mpv is on its way
        self._shown = False  # there has been a picture
        self._jumped = False
        self._doubted = False  # mpv has said where it is, but that was not clear
        self._troubled = False  # a download has failed since the last certain position

    def learn(self, length: float) -> None:
        if length <= self._start:  # for example a short "video removed" clip
            raise _StreamFailed(self._start, "the video is shorter than the part already watched")
        self.duration = length

    def note_error(self, module: str) -> None:
        self._troubled = self._troubled or module in NETWORK_ERRORS

    def move(self, value: float) -> None:
        """Take a change of time-pos."""
        if self._heading is None:
            self._reach(value)
        elif self._shown:  # before the first picture mpv is heading for the start
            self._heading = value

    def jump(self) -> None:
        if not self._shown:
            return  # the one to the start, before the first picture
        if self._heading is None:  # time-pos stays silent if it has named the target already
            self._heading = self.position
        self._jumped, self._doubted, self.ask_at = True, False, None

    def restart(self) -> None:
        self._shown, self._doubted = True, False
        self.look()

    def look(self) -> None:
        """Ask mpv where it is, because the changes of time-pos lag behind."""
        value, length, at_end, read = self._mpv.whereabouts()
        if self.duration is None and length is not None:
            self.learn(length)  # its change can still be on the way
        if value is None:
            self.ask_at = time.monotonic() + SETTLE_TIME
            return
        # A stream with nothing where mpv was sent still names that place for a moment. It
        # has read nothing there, or the place is at the very end.
        very_end = self.duration is not None and value >= self.duration - VERY_END
        if self._doubted:
            clear = read or not (at_end or very_end)
        else:
            heading = self._heading
            target = self._jumped and heading is not None and abs(value - heading) < 0.001
            clear = read and not (at_end or very_end or target)
        if clear:
            self._reach(value)
        else:
            self._heading, self._doubted = value, True
            self.ask_at = time.monotonic() + SETTLE_TIME

    def played_out(self) -> bool:
        """Whether the file that has just ended was watched to its end. Reports that, if the
        end came with a jump.
        """
        if self._heading is None:
            return self.position > self._start and (
                self.duration is None or self.position >= self.duration - END_TOLERANCE
            )
        # So can a jump into a part that cannot be loaded.
        if (
            not self._jumped
            or self._troubled
            or self.duration is None
            or self._heading < self.duration - END_TOLERANCE
        ):
            return False
        self._on_progress(self.duration, self.duration)
        return True

    def failed(self, reason: str) -> "_StreamFailed":
        """The failure of this stream, with the place where the next one has to go on."""
        # Where the viewer was going, unless that can be past the end.
        heading, duration = self._heading, self.duration
        if heading is not None and duration is not None and heading < duration - VERY_END:
            return _StreamFailed(heading, reason)
        return _StreamFailed(self.position, reason)

    def _reach(self, value: float) -> None:
        self._heading = self.ask_at = None
        self._doubted = self._troubled = False
        # Without the length, a position before the start can be the end of a clip that is
        # too short. It must not replace what the viewer has already watched.
        if self.duration is not None or value >= self._start:
            self.position = value
            self._on_progress(value, self.duration)


def _readable(subtitles: Sequence[Subtitle], languages: Sequence[str]) -> list[Subtitle]:
    """Keep the languages from mpv's ``slang`` setting and English, in this order.

    A stream can come with dozens of files, and mpv downloads every one it is given.
    """
    wanted = [language.casefold().split("-")[0] for language in (*languages, "en")]
    return list(
        dict.fromkeys(
            subtitle
            for language in wanted
            for subtitle in subtitles
            if (subtitle.language or "").casefold().split("-")[0] == language
        )
    )


def _excerpt(output: str) -> str:
    """The last five different lines that mpv printed, short enough for a notification."""
    lines = dict.fromkeys(line.strip() for line in output.splitlines() if line.strip())
    return "\n".join(textwrap.shorten(line, 100, placeholder=" …") for line in list(lines)[-5:])


class _Closed(Exception):
    """mpv ended the connection."""


class _Stopped(Exception):
    """Another thread wants the playback to end."""


class _StreamFailed(Exception):
    def __init__(self, position: float, reason: str) -> None:
        super().__init__(reason)
        self.position = position
        self.reason = reason


class _Mpv:
    """A running mpv, controlled over its JSON IPC protocol."""

    def __init__(
        self, title: str, on_pause: Callable[[bool], None], stop: threading.Event | None
    ) -> None:
        self._output = tempfile.TemporaryFile()  # noqa: SIM115 - closed in __exit__
        self._socket, remote = socket.socketpair()
        self._buffer = b""
        self._on_pause = on_pause
        self._stop = stop
        self.paused = False
        self._unread: deque[dict[str, Any]] = deque()
        self._request_id = 0
        with remote:
            self._process = subprocess.Popen(
                [
                    "mpv",
                    *OPTIONS,
                    f"--force-media-title={title}",
                    f"--input-ipc-client=fd://{remote.fileno()}",
                ],
                pass_fds=[remote.fileno()],
                stdin=subprocess.DEVNULL,
                stdout=self._output,
                stderr=subprocess.STDOUT,
            )

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        # mpv quits when the connection is closed. The window goes at once, but the process can
        # linger for seconds, and by now it has nothing left to save.
        self._socket.close()
        try:
            self._process.wait(timeout=STOP_GRACE if self._stop_wanted() else 1)
        except subprocess.TimeoutExpired:
            self._process.kill()
            self._process.wait()
        self._output.close()

    def check_stop(self) -> None:
        """Raise ``_Stopped`` if another thread wants the end."""
        if self._stop_wanted():
            raise _Stopped

    def _stop_wanted(self) -> bool:
        return self._stop is not None and self._stop.is_set()

    def observe(self, *names: str) -> None:
        """Ask for a message whenever one of the properties changes."""
        for number, name in enumerate(names, start=1):
            self.command("observe_property", number, name)

    def load(self, url: str) -> None:
        """Replace the current file. The messages that follow are about the new one."""
        entry = self.command("loadfile", url)["playlist_entry_id"]
        message: dict[str, Any] = {}
        while message.get("event") != "start-file" or message["playlist_entry_id"] != entry:
            message = self.next_message()

    def command(self, *command: object) -> Any:
        """Run a command and return its result."""
        request_id = self.command_async(*command, background=False)
        while True:
            message = self._receive()
            if message.get("request_id") != request_id:
                self._unread.append(message)
            elif message["error"] == "success":
                return message.get("data")
            else:
                raise PlayerError(f"mpv refused the command {command[0]}: {message['error']}.")

    def command_async(self, *command: object, background: bool = True) -> int:
        """Send a command without waiting for its result."""
        self._request_id += 1
        message = {"command": command, "request_id": self._request_id, "async": background}
        try:
            self._socket.settimeout(STALL_TIMEOUT)  # the last read may have left a short one
            self._socket.sendall(json.dumps(message, ensure_ascii=False).encode() + b"\n")
        except OSError:
            raise _Closed from None
        return self._request_id

    def whereabouts(self) -> tuple[float | None, float | None, bool, bool]:
        """Ask for the position, the length, and whether the file ends or has data there.

        The position is None while mpv is on its way there, or if it has no file any more.
        """
        answer = self.command(
            "expand-text",
            "${=seeking} ${=time-pos} ${=duration} ${=eof-reached} ${=demuxer-cache-time}",
        )
        seeking, position, length, at_end, read_up_to = answer.split(" ")
        if seeking != "no" or not position:
            return None, None, False, False
        # Changes of the position that have not been read yet are older, up to the next jump.
        for message in list(self._unread):
            if message.get("event") == "seek":
                return None, None, False, False
            if message.get("name") == "time-pos":
                self._unread.remove(message)
        return float(position), float(length) if length else None, at_end != "no", read_up_to != ""

    def next_message(self, timeout: float | None = None) -> dict[str, Any]:
        """Return the next message. Raises ``TimeoutError`` when none comes in time."""
        return self._unread.popleft() if self._unread else self._receive(timeout)

    def check_exit(self) -> None:
        """Raise an error if mpv ended for another reason than the viewer closing it."""
        while self._stop is not None and self._process.poll() is None:
            if self._stop.wait(STOP_INTERVAL):
                break
        if self._stop_wanted():
            return  # how mpv ends does not matter any more, __exit__ sees to it
        status = self._process.wait()
        # 1 and 127 mean that mpv could not start, the latter for want of a library. A negative
        # status means that a signal killed it.
        if status not in (1, 127) and status >= 0:
            return
        self._output.seek(0)
        output = self._output.read().decode(errors="replace")
        display = os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
        if status == 1 and "VO window" in output and sys.platform == "linux" and not display:
            raise PlayerError("mpv cannot open a window because there is no graphical session.")
        message = f"mpv stopped unexpectedly (status {status}).\n{_excerpt(output)}"
        raise PlayerError(message.rstrip())

    def _receive(self, timeout: float | None = None) -> dict[str, Any]:
        deadline = math.inf if timeout is None else time.monotonic() + timeout
        while True:
            self.check_stop()  # also while messages keep coming
            if b"\n" in self._buffer:
                break
            wait = deadline - time.monotonic()
            if wait <= 0:
                raise TimeoutError
            if self._stop is not None:
                wait = min(wait, STOP_INTERVAL)
            self._socket.settimeout(None if wait == math.inf else wait)
            try:
                data = self._socket.recv(65536)
            except TimeoutError:
                continue
            except ConnectionError:
                data = b""
            if not data:
                raise _Closed
            self._buffer += data
        line, _, self._buffer = self._buffer.partition(b"\n")
        message = json.loads(line.decode(errors="replace"))
        # Noticed here and not by whoever reads the messages, because load() drops some of them.
        if message.get("name") == "pause" and message["data"] != self.paused:
            self.paused = message["data"]
            self._on_pause(self.paused)
        return message
