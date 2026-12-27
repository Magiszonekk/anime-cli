"""Plays an episode in mpv and reports how far the viewer got."""

import json
import math
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from collections import deque
from collections.abc import Callable, Sequence
from enum import Enum, auto
from typing import Any, Self

from anime_cli.models import Stream, Subtitle

STALL_TIMEOUT = 20.0  # seconds without progress before the next stream is tried
END_TOLERANCE = 15.0  # seconds, the announced length is not always exact
STOP_INTERVAL = 0.1  # seconds between two looks at whether another thread wants the end
STOP_GRACE = 0.5  # seconds mpv gets to quit by itself then, before it is killed

OPTIONS = (
    "--idle=yes",  # keeps the window open while the next stream is being tried
    "--force-window=immediate",  # shows that something is happening while a stream opens
    "--script-opts-append=osc-idlescreen=no",
    "--keep-open=no",  # the end of the file has to be reported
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
    something on the screen, and again after a jump. ``on_progress`` can report a position
    before that, while mpv is still getting there.

    Another thread can end the playback by setting ``stop``, at any moment. mpv is then closed
    within about a second and the result is ``Ending.STOPPED``.
    """
    if stop is not None and stop.is_set():
        return Ending.STOPPED
    if shutil.which("mpv") is None:
        raise PlayerError("mpv is not installed.")
    position = start
    reason = "there are no streams"
    with _Mpv(title, on_pause, stop) as mpv:
        try:
            # In this order, so that the length is usually known when the first position comes.
            mpv.observe("duration", "time-pos", "pause")
            for stream in streams:
                mpv.check_stop()
                on_stream(stream)
                try:
                    return _play_stream(mpv, stream, position, on_progress, on_picture)
                except _StreamFailed as failure:
                    position, reason = failure.position, failure.reason
            mpv.check_stop()  # the end can be asked for just as the last stream fails
        except _Stopped:
            return Ending.STOPPED
        except _Closed:
            mpv.check_exit()
            return Ending.STOPPED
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

    position, duration = start, None
    while True:
        try:
            message = mpv.next_message(STALL_TIMEOUT)
        except TimeoutError:
            if mpv.paused:
                continue
            raise _StreamFailed(position, "the server stopped responding") from None
        match message:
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
                if value <= start:  # for example a short "video removed" clip
                    raise _StreamFailed(start, "the video is shorter than the part already watched")
                duration = value
            case {"event": "property-change", "name": "time-pos", "data": int() | float() as value}:
                # Without the length, a position before the start can be the end of a clip that
                # is too short. It must not replace what the viewer has already watched.
                if duration is None and value < start:
                    continue
                position = value
                on_progress(position, duration)
            case {"event": "playback-restart"}:
                on_picture()
            case {"event": "end-file", "reason": "quit" | "stop"}:
                return Ending.STOPPED
            case {"event": "end-file", "reason": "eof"} if position > start and (
                duration is None or position >= duration - END_TOLERANCE
            ):
                return Ending.FINISHED
            case {"event": "end-file", **details}:
                # A dropped connection is often reported as "eof", without an error.
                raise _StreamFailed(position, details.get("file_error", "the stream broke off"))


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
        # 1 means that mpv could not start, a negative status that a signal killed it.
        if status == 1 or status < 0:
            self._output.seek(0)
            output = self._output.read().decode(errors="replace").strip()
            raise PlayerError(f"mpv stopped unexpectedly (status {status}).\n{output}".rstrip())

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
