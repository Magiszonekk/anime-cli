"""Runs the real mpv against a local server, without a window or sound."""

import json
import re
import shutil
import socket
import subprocess
import threading
import time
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

    def command(*args):
        with socket.socket(socket.AF_UNIX) as connection:
            connection.connect(str(path))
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
