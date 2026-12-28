"""Runs the real mpv against a local server, without a window or sound."""

import json
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from itertools import pairwise

import pytest

from anime_cli import player
from anime_cli.models import Stream, Subtitle
from anime_cli.player import Ending, PlayerError, play

needs_mpv = pytest.mark.skipif(
    not (shutil.which("mpv") and shutil.which("ffmpeg")), reason="needs mpv and ffmpeg"
)

LENGTH = 120
SEGMENT = 4
CUT = 104  # where the "cut" and "hang" servers give up, past the 85% that counts as watched
HEADERS = {"Referer": "https://player.example.com/", "User-Agent": "Test/1.0 (a, b; c)"}


class Handler(SimpleHTTPRequestHandler):
    """Serves /<behaviour>/<file> to clients that send the right headers."""

    def do_GET(self):
        _, behaviour, name = self.path.split("/")
        self.server.requests.append(self.path)
        segment = re.search(r"(\d+)\.ts$", name)
        start = int(segment[1]) * SEGMENT if segment else 0
        if any(self.headers[key] != value for key, value in HEADERS.items()):
            self.send_error(403)
        elif behaviour == "dead" or (behaviour == "cut" and start >= CUT):
            self.send_error(404)
        elif behaviour == "silent" or (behaviour == "hang" and start >= CUT):
            self.server.stuck.set()
            time.sleep(10)
        elif behaviour == "flaky" and start and self.server.requests.count(self.path) <= 2:
            self.send_error(503)
        else:
            self.path = f"/{name}"
            super().do_GET()

    def log_message(self, *args):
        pass


@pytest.fixture(scope="session")
def media(tmp_path_factory):
    path = tmp_path_factory.mktemp("media")
    video = ["-f", "lavfi", "-i", "testsrc2=size=160x90:rate=10"]
    audio = ["-f", "lavfi", "-i", "sine"]
    hls = ["-g", "40", "-pix_fmt", "yuv420p", "-f", "hls", "-hls_playlist_type", "vod"]
    hls += ["-hls_time", str(SEGMENT)]
    clips = {
        "full": (video + audio, LENGTH),
        "video": (video, LENGTH),
        "audio": (audio, LENGTH),
        "short": (video + audio, 10),
    }
    for name, (inputs, length) in clips.items():
        command = ["ffmpeg", "-v", "error", *inputs, "-t", str(length), *hls, f"{name}.m3u8"]
        subprocess.run(command, cwd=path, check=True)
    for language in ("en", "fr", "pl"):
        (path / f"{language}.vtt").write_text("WEBVTT\n\n00:00.000 --> 00:20.000\nHello\n")
    return path


@pytest.fixture
def server(media):
    def handler(*args):
        return Handler(*args, directory=media)

    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        server.requests = []
        server.stuck = threading.Event()  # set when a request is left unanswered
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield server
        server.shutdown()


@pytest.fixture
def stream(server):
    def make(behaviour="good", name="full.m3u8", **kwargs):
        url = f"http://127.0.0.1:{server.server_port}/{behaviour}/{name}"
        return Stream(url=url, server=behaviour, headers=HEADERS, **kwargs)

    return make


@pytest.fixture
def mpv(tmp_path, monkeypatch):
    """Configure mpv for tests. Returns a function that controls it like the viewer would."""
    path = tmp_path / "mpv.sock"
    config = tmp_path / "mpv.conf"
    config.write_text(f"vo=null\nao=null\ninput-ipc-server={path}\nkeep-open=yes\n")
    monkeypatch.setenv("MPV_HOME", str(tmp_path))

    def connect(connection):
        """mpv can report something before it has opened its socket."""
        deadline = time.monotonic() + 10
        while True:
            try:
                return connection.connect(str(path))
            except OSError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.02)

    def command(*args):
        with socket.socket(socket.AF_UNIX) as connection:
            connect(connection)
            connection.sendall(json.dumps({"command": args, "request_id": 7}).encode() + b"\n")
            for line in connection.makefile():
                message = json.loads(line)
                if message.get("request_id") == 7:
                    return message.get("data")

    return command


@pytest.fixture
def fast(mpv, tmp_path):
    with (tmp_path / "mpv.conf").open("a") as config:
        config.write("speed=30\n")


@pytest.fixture
def impatient(monkeypatch):
    monkeypatch.setattr(player, "STALL_TIMEOUT", 2)


class Log:
    """Collects what the player reports."""

    def __init__(self):
        self.positions = []
        self.durations = set()
        self.servers = []
        self.switched_at = []

    def progress(self, position, duration):
        self.positions.append(position)
        self.durations.add(duration)

    def stream(self, stream):
        self.servers.append(stream.server)
        self.switched_at.append(len(self.positions))

    def play(self, streams, **kwargs):
        return play(streams, "Test", on_progress=self.progress, on_stream=self.stream, **kwargs)


@needs_mpv
def test_plays_to_the_end(stream, fast):
    log = Log()

    assert log.play([stream()]) is Ending.FINISHED
    assert log.positions == sorted(log.positions)
    assert log.positions[-1] > LENGTH - 1
    assert all(duration == pytest.approx(LENGTH, abs=0.5) for duration in log.durations)


@needs_mpv
def test_starts_at_the_given_position(stream, fast):
    log = Log()

    assert log.play([stream()], start=100.5) is Ending.FINISHED
    assert log.positions[0] == pytest.approx(100.5, abs=0.2)


@needs_mpv
def test_stops_when_the_viewer_closes_mpv(stream, mpv):
    positions = []

    def on_progress(position, duration):
        positions.append(position)
        if len(positions) == 5:
            mpv("quit")

    assert play([stream()], "Test", start=5, on_progress=on_progress) is Ending.STOPPED
    assert 5 <= positions[-1] < 8


@needs_mpv
def test_a_pause_is_not_a_stall(stream, mpv, impatient):
    log = Log()

    def on_progress(position, duration):
        log.progress(position, duration)
        if len(log.positions) == 5:
            mpv("set_property", "pause", True)
            threading.Timer(4, mpv, ("set_property", "pause", False)).start()
        elif len(log.positions) == 10:
            mpv("quit")

    ending = play([stream(), stream()], "Test", on_progress=on_progress, on_stream=log.stream)
    assert ending is Ending.STOPPED
    assert log.servers == ["good"]


@needs_mpv
@pytest.mark.parametrize("behaviour", ["dead", "silent"])
def test_moves_on_from_a_stream_that_does_not_open(behaviour, stream, fast, impatient):
    log = Log()

    assert log.play([stream(behaviour), stream()], start=100) is Ending.FINISHED
    assert log.servers == [behaviour, "good"]
    assert log.positions[0] == pytest.approx(100, abs=0.2)


@needs_mpv
@pytest.mark.parametrize("behaviour", ["cut", "hang"])
def test_next_stream_takes_over_where_the_previous_one_broke_off(
    behaviour, stream, fast, impatient
):
    log = Log()

    assert log.play([stream(behaviour), stream()], start=80) is Ending.FINISHED
    assert log.servers == [behaviour, "good"]
    before, after = log.positions[log.switched_at[1] - 1], log.positions[log.switched_at[1]]
    assert CUT - 2 * SEGMENT < before <= CUT  # ffmpeg asks for the next segment in advance
    assert after == pytest.approx(before, abs=0.5)
    assert log.positions[-1] > LENGTH - 1


@needs_mpv
def test_skips_a_clip_that_ends_before_the_resume_position(stream, fast):
    log = Log()

    assert log.play([stream(name="short.m3u8"), stream()], start=100) is Ending.FINISHED
    assert len(log.servers) == 2
    assert min(log.positions) > 99


class Scripted:
    """An mpv that says exactly this, for what the real one says only now and then."""

    paused = False

    def __init__(self, *messages):
        self.messages = list(messages)

    def command(self, *command):
        pass

    def load(self, url):
        pass

    def next_message(self, timeout):
        return self.messages.pop(0)


def change(name, value):
    return {"event": "property-change", "name": name, "data": value}


@pytest.mark.parametrize(
    "then",
    [change("duration", 10.0), {"event": "end-file", "reason": "eof"}],
    ids=["length", "end"],
)
def test_the_end_of_a_clip_that_is_too_short_is_not_taken_for_the_position(then):
    """Even when mpv reports the position before the length."""
    log = Log()
    mpv = Scripted(change("time-pos", 10.0), then)
    clip = Stream("https://example.com/removed.m3u8", "A")

    with pytest.raises(player._StreamFailed) as failure:
        player._play_stream(mpv, clip, 700.0, log.progress, lambda: None)

    assert failure.value.position == 700  # where the next stream goes on
    assert log.positions == []


@needs_mpv
def test_retries_a_segment_instead_of_skipping_it(stream, server, fast):
    log = Log()

    assert log.play([stream("flaky")], start=60) is Ending.FINISHED
    assert server.requests.count("/flaky/full20.ts") == 3
    assert max(after - before for before, after in pairwise(log.positions)) < 1.5


@needs_mpv
@pytest.mark.parametrize(
    ("config", "titles"),
    [("", ["English"]), ("slang=pl\n", ["Polski", "English"]), ("slang=de\n", ["English"])],
)
def test_adds_separate_audio_and_readable_subtitles(stream, mpv, tmp_path, config, titles):
    with (tmp_path / "mpv.conf").open("a") as file:
        file.write(config)
    base = stream(name="").url
    tracks = []

    def on_progress(position, duration):
        if position > 2 and not tracks:
            tracks.extend(mpv("get_property", "track-list"))
            mpv("quit")

    subtitles = (
        Subtitle(f"{base}en.vtt", "en", "English"),
        Subtitle(f"{base}fr.vtt", "fr", "Français"),
        Subtitle(f"{base}pl.vtt", "pl", "Polski"),
    )
    video = stream(name="video.m3u8", audio_url=f"{base}audio.m3u8", subtitles=subtitles)
    play([video], "Test", on_progress=on_progress)

    selected = {track["type"]: track.get("title") for track in tracks if track["selected"]}
    assert set(selected) == {"video", "audio", "sub"}
    assert selected["sub"] == titles[0]
    loaded = [track["title"] for track in tracks if track["type"] == "sub"]
    assert sorted(loaded) == sorted(titles)  # they load at the same time, so in any order


@needs_mpv
def test_reports_when_nothing_can_be_played(stream, fast):
    with pytest.raises(PlayerError, match="None of the streams could be played"):
        play([stream("dead"), stream("dead")], "Test")


@needs_mpv
def test_does_not_open_local_files(media, fast):
    with pytest.raises(PlayerError, match="not a web address"):
        play([Stream(url=str(media / "full.m3u8"), server="evil")], "Test")


@needs_mpv
def test_reports_why_mpv_did_not_start(stream, mpv, monkeypatch):
    monkeypatch.setattr(player, "OPTIONS", (*player.OPTIONS, "--no-such-option"))

    with pytest.raises(PlayerError, match="no-such-option"):
        play([stream()], "Test")


def test_reports_missing_mpv(monkeypatch):
    monkeypatch.setenv("PATH", "")

    with pytest.raises(PlayerError, match="mpv is not installed"):
        play([Stream(url="https://example.com/a.m3u8", server="any")], "Test")


@pytest.fixture
def processes(monkeypatch):
    """The mpv processes the player has started."""
    started = []
    popen = subprocess.Popen

    def record(command, *args, **kwargs):
        process = popen(command, *args, **kwargs)
        if command[0] == "mpv":
            started.append(process)
        return process

    monkeypatch.setattr(subprocess, "Popen", record)
    return started


def wait_for(condition):
    deadline = time.monotonic() + 20
    while not condition():
        assert time.monotonic() < deadline
        time.sleep(0.01)


class Running:
    """play() in a thread of its own, as the interface runs it."""

    def __init__(self, streams, **kwargs):
        self.stop = threading.Event()
        self._pool = ThreadPoolExecutor(1)
        self.result = self._pool.submit(play, streams, "Test", stop=self.stop, **kwargs)
        self._pool.shutdown(wait=False)

    def wait_until(self, condition):
        wait_for(lambda: condition() or self.result.done())
        assert not self.result.done(), self.result.result()

    def end(self):
        """Ask for the end and check that it comes soon."""
        asked = time.monotonic()
        self.stop.set()
        assert self.result.result(timeout=20) is Ending.STOPPED
        assert time.monotonic() - asked < 3  # about a second, with room for a busy machine


def test_does_not_start_mpv_when_the_end_has_been_asked_for(processes):
    stop = threading.Event()
    stop.set()
    seen = []

    streams = [Stream(url="https://example.com/a.m3u8", server="any")]
    assert play(streams, "Test", on_stream=seen.append, stop=stop) is Ending.STOPPED
    assert seen == []
    assert processes == []


@needs_mpv
def test_another_thread_can_end_it_while_mpv_is_starting(stream, mpv, processes):
    running = Running([stream()])
    running.wait_until(lambda: processes)

    running.end()

    assert processes[0].poll() is not None


@needs_mpv
def test_another_thread_can_end_it_while_a_stream_is_opening(stream, server, mpv, processes):
    running = Running([stream("silent"), stream()])
    running.wait_until(server.stuck.is_set)

    running.end()

    assert processes[0].poll() is not None
    assert server.requests == ["/silent/full.m3u8"]


@needs_mpv
def test_nothing_is_reported_while_mpv_is_still_getting_to_the_position(stream, server, mpv):
    positions, pictures = [], []
    running = Running(
        [stream("hang"), stream()],
        start=CUT + SEGMENT,
        on_progress=lambda position, duration: positions.append(position),
        on_picture=lambda: pictures.append(True),
    )
    running.wait_until(server.stuck.is_set)

    mpv("quit")

    assert running.result.result(timeout=20) is Ending.STOPPED
    assert positions == []
    assert pictures == []


@needs_mpv
@pytest.mark.parametrize("config", ["", "pause=yes\n"])
def test_reports_the_picture(config, stream, mpv, tmp_path):
    with (tmp_path / "mpv.conf").open("a") as file:
        file.write(config)
    seen = []

    def on_picture():
        seen.append("picture")
        mpv("quit")

    play(
        [stream()],
        "Test",
        start=60,
        on_progress=lambda position, duration: seen.append(round(position)),
        on_picture=on_picture,
    )

    assert seen.index("picture") > 0  # the position is known by then
    assert seen[: seen.index("picture")] == [60]


@needs_mpv
def test_another_thread_can_end_it_while_a_stream_is_stalled(stream, server, fast, mpv, processes):
    running = Running([stream("hang"), stream()], start=80)
    running.wait_until(server.stuck.is_set)
    running.wait_until(lambda: mpv("get_property", "paused-for-cache"))

    running.end()

    assert processes[0].poll() is not None
    assert not any(path.startswith("/good/") for path in server.requests)


@needs_mpv
def test_another_thread_can_end_it_while_it_plays(stream, mpv, processes):
    positions = []
    running = Running([stream()], on_progress=lambda position, duration: positions.append(position))
    running.wait_until(lambda: len(positions) >= 5)

    running.end()

    assert processes[0].poll() is not None


@needs_mpv
def test_another_thread_can_end_it_while_it_is_paused(stream, mpv, processes):
    positions, pauses = [], []
    running = Running(
        [stream()],
        on_progress=lambda position, duration: positions.append(position),
        on_pause=pauses.append,
    )
    running.wait_until(lambda: positions)
    mpv("set_property", "pause", True)
    running.wait_until(lambda: pauses)

    running.end()

    assert processes[0].poll() is not None


@needs_mpv
def test_asking_for_the_end_after_the_end_is_harmless(stream, fast):
    stop = threading.Event()

    assert play([stream()], "Test", start=100, stop=stop) is Ending.FINISHED
    stop.set()


@needs_mpv
def test_reports_when_the_viewer_pauses_and_goes_on(stream, mpv):
    positions, pauses = [], []

    def on_progress(position, duration):
        positions.append(position)
        if len(positions) == 5:
            mpv("set_property", "pause", True)

    def on_pause(paused):
        pauses.append(paused)
        if paused:
            mpv("set_property", "pause", False)
        else:
            mpv("quit")

    ending = play([stream()], "Test", on_progress=on_progress, on_pause=on_pause)

    assert ending is Ending.STOPPED
    assert pauses == [True, False]


@needs_mpv
def test_reports_a_pause_that_is_there_from_the_start(stream, mpv, tmp_path):
    with (tmp_path / "mpv.conf").open("a") as config:
        config.write("pause=yes\n")
    pauses = []

    def on_pause(paused):
        pauses.append(paused)
        mpv("quit")

    assert play([stream()], "Test", on_pause=on_pause) is Ending.STOPPED
    assert pauses == [True]


@needs_mpv
def test_ctrl_c_closes_mpv(stream, mpv, processes):
    def on_progress(position, duration):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        play([stream()], "Test", on_progress=on_progress)

    assert processes[0].poll() is not None


@pytest.fixture
def fake_mpv(tmp_path, monkeypatch):
    """Put a stand-in called mpv on the PATH, which runs ``body`` with the IPC connection."""

    def install(body):
        script = tmp_path / "bin" / "mpv"
        script.parent.mkdir()
        script.write_text(f"""#!{sys.executable}
import json, socket, sys, time
argument = next(a for a in sys.argv if a.startswith("--input-ipc-client="))
connection = socket.socket(fileno=int(argument.rsplit("/", 1)[1]))
{body}
""")
        script.chmod(0o755)
        monkeypatch.setenv("PATH", str(script.parent))

    return install


OBEDIENT = """
for line in connection.makefile():
    reply = {"request_id": json.loads(line)["request_id"], "error": "success"}
    connection.sendall(json.dumps(reply).encode() + b"\\n")
"""

ANY = [Stream(url="https://example.com/a.m3u8", server="any")]


def test_an_mpv_that_does_not_answer_or_quit_is_killed(fake_mpv, processes):
    fake_mpv("time.sleep(60)")
    running = Running(ANY)
    running.wait_until(lambda: processes)

    running.end()

    assert processes[0].returncode == -9


def test_an_mpv_that_lingers_after_its_window_has_closed_can_be_ended(
    fake_mpv, processes, monkeypatch
):
    fake_mpv("connection.close()\ntime.sleep(60)")
    waiting = threading.Event()
    check_exit = player._Mpv.check_exit

    def watched(mpv):
        waiting.set()
        check_exit(mpv)

    monkeypatch.setattr(player._Mpv, "check_exit", watched)
    running = Running(ANY)
    running.wait_until(waiting.is_set)

    running.end()

    assert processes[0].returncode == -9


@pytest.mark.parametrize("status", [0, 1])
def test_a_lingering_mpv_is_still_judged_by_how_it_ends(status, fake_mpv):
    fake_mpv(f"connection.close()\ntime.sleep(0.5)\nsys.exit({status})")
    running = Running(ANY)

    if status:
        with pytest.raises(PlayerError, match="status 1"):
            running.result.result(timeout=20)
    else:
        assert running.result.result(timeout=20) is Ending.STOPPED


def test_an_end_asked_for_as_the_last_stream_fails_is_not_an_error(fake_mpv, monkeypatch):
    fake_mpv(OBEDIENT)
    stop = threading.Event()

    def fail(mpv, stream, position, *callbacks):
        stop.set()
        raise player._StreamFailed(position, "gone")

    monkeypatch.setattr(player, "_play_stream", fail)

    assert play(ANY, "Test", stop=stop) is Ending.STOPPED


class Watching(Running):
    """play() in the background with what it reports, while the test is the viewer."""

    def __init__(self, mpv, streams, start=20.0, paused=False):
        self.log = Log()
        super().__init__(
            streams, start=start, on_progress=self.log.progress, on_stream=self.log.stream
        )
        self.wait_until(lambda: self.log.positions)
        if paused:
            mpv("set_property", "pause", True)
            self.wait_until(lambda: mpv("get_property", "core-idle"))


@needs_mpv
@pytest.mark.parametrize("paused", [False, True], ids=["playing", "paused"])
def test_a_jump_past_the_end_that_is_refused_never_counts(paused, stream, mpv):
    watching = Watching(mpv, [stream()], paused=paused)

    mpv("seek", 600)  # what Shift+PageUp does
    watching.wait_until(lambda: watching.log.positions[-1] > 40)  # where mpv goes back to
    watching.end()

    assert max(watching.log.positions) < 90  # it goes back about a minute short of the end


@needs_mpv
@pytest.mark.parametrize(
    ("name", "paused"),
    [("full.m3u8", False), ("full.m3u8", True), ("video.m3u8", True)],
    ids=["playing", "paused", "paused, nothing more to report"],
)
def test_a_jump_that_works_counts(name, paused, stream, mpv):
    watching = Watching(mpv, [stream(name=name)], paused=paused)

    mpv("seek", 110, "absolute")

    watching.wait_until(lambda: watching.log.positions[-1] >= 110)
    watching.end()
    assert watching.log.positions[-1] < 115


@needs_mpv
@pytest.mark.parametrize("paused", [False, True], ids=["playing", "paused"])
def test_a_jump_that_ends_the_file_at_once_finishes_the_episode(paused, stream, mpv):
    watching = Watching(mpv, [stream(), stream()], start=100, paused=paused)
    before = watching.log.positions[-1]

    mpv("seek", 60)

    if paused:
        # mpv 0.37 sometimes goes back to the last seconds instead, and waits there.
        wait_for(lambda: watching.result.done() or before + 1 < watching.log.positions[-1] < LENGTH)
        if not watching.result.done():
            mpv("set_property", "pause", False)
    assert watching.result.result(timeout=40) is Ending.FINISHED
    assert watching.log.positions[-1] == pytest.approx(LENGTH, abs=0.5)
    assert watching.log.servers == ["good"]


@needs_mpv
@pytest.mark.parametrize("paused", [False, True], ids=["playing", "paused"])
def test_a_jump_does_not_count_before_mpv_has_arrived(paused, stream, server, mpv):
    watching = Watching(mpv, [stream("hang")], paused=paused)

    mpv("seek", 110, "absolute")
    watching.wait_until(server.stuck.is_set)  # and mpv stays on its way
    mpv("quit")

    assert watching.result.result(timeout=20) is Ending.STOPPED
    assert max(watching.log.positions) < 60


@needs_mpv
def test_a_jump_into_a_part_that_does_not_load_is_not_the_end(stream, mpv):
    watching = Watching(mpv, [stream("cut"), stream()])
    log = watching.log

    mpv("seek", 100, "absolute-percent")
    watching.wait_until(lambda: len(log.servers) == 2 and len(log.positions) > log.switched_at[1])
    watching.end()

    assert log.servers == ["cut", "good"]
    assert max(log.positions) < 60  # the next stream goes on from before the jump


@needs_mpv
def test_a_subtitle_that_does_not_load_does_not_spoil_a_jump_to_the_end(stream, mpv):
    missing = Subtitle(stream(name="missing.vtt").url, "en", "English")
    watching = Watching(mpv, [stream(subtitles=(missing,))], start=100)
    watching.wait_until(lambda: watching.log.positions[-1] > 102)  # it has failed by then

    mpv("seek", 60)

    assert watching.result.result(timeout=20) is Ending.FINISHED


@needs_mpv
@pytest.mark.parametrize("line", ["loop-file=inf", "loop=yes", "end=-30", "length=60"])
def test_a_line_in_mpv_conf_does_not_move_the_end_of_an_episode(line, stream, fast, tmp_path):
    with (tmp_path / "mpv.conf").open("a") as config:
        config.write(f"{line}\n")
    log = Log()
    running = Running([stream(), stream()], start=40, on_stream=log.stream)

    try:
        assert running.result.result(timeout=20) is Ending.FINISHED
    finally:
        running.stop.set()
    assert log.servers == ["good"]


def test_an_mpv_that_lacks_a_library_is_not_silent(fake_mpv):
    complaint = "mpv: error while loading shared libraries: libplacebo.so.351"
    fake_mpv(f"print({complaint!r}, file=sys.stderr)\nsys.exit(127)")

    with pytest.raises(PlayerError, match=r"status 127(.|\n)*libplacebo"):
        play(ANY, "Test")


@pytest.mark.parametrize("display", [None, ":0"])
def test_says_that_there_is_no_graphical_session(display, fake_mpv, monkeypatch):
    for name in ("DISPLAY", "WAYLAND_DISPLAY"):
        monkeypatch.delenv(name, raising=False)
    if display:
        monkeypatch.setenv("DISPLAY", display)
    fake_mpv("print('Error opening/initializing the VO window.')\nsys.exit(1)")

    with pytest.raises(PlayerError) as failure:
        play(ANY, "Test")

    if display:
        assert "VO window" in str(failure.value)
    else:
        sentence = "mpv cannot open a window because there is no graphical session."
        assert str(failure.value) == sentence


def test_shows_only_a_few_lines_of_what_mpv_printed(fake_mpv):
    fake_mpv("""
import os
for number in [1, 2, 3, 4, 5, 6, 7, 8, 8]:
    print(f"[ao/pipewire] trouble {number}", flush=True)
os.kill(os.getpid(), 11)
""")

    with pytest.raises(PlayerError) as failure:
        play(ANY, "Test")

    headline, *lines = str(failure.value).splitlines()
    assert headline == "mpv stopped unexpectedly (status -11)."
    assert lines == [f"[ao/pipewire] trouble {number}" for number in range(4, 9)]


@needs_mpv
def test_says_that_the_stream_broke_off_after_something_has_played(stream, fast):
    with pytest.raises(PlayerError, match="broke off and no other one could take over"):
        play([stream("cut"), stream("dead")], "Test", start=80)
