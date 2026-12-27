import json

import pytest

from anime_cli.tui.settings import Settings


@pytest.fixture
def path(tmp_path):
    return tmp_path / "config" / "anime-cli" / "tui.json"


def write(path, saved):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(saved))


def test_without_a_file_the_theme_is_nord_and_the_quality_the_best():
    assert Settings.load() == Settings(theme="nord", max_height=None)


def test_what_is_saved_is_there_the_next_time(path):
    Settings(theme="ansi-dark", max_height=720).save()

    assert Settings.load() == Settings(theme="ansi-dark", max_height=720)
    assert json.loads(path.read_text()) == {"theme": "ansi-dark", "max_height": 720}

    Settings().save()
    assert Settings.load() == Settings()


@pytest.mark.parametrize(
    "content",
    [b"", b"{", b"[]", b"null", b'"nord"', b"\xff\xfe\x00", b"[" * 100_000],
    ids=["empty", "cut off", "a list", "null", "a string", "not text", "nested too deeply"],
)
def test_a_damaged_file_gives_the_defaults(path, content):
    path.parent.mkdir(parents=True)
    path.write_bytes(content)

    assert Settings.load() == Settings()


@pytest.mark.parametrize("theme", [1, None, True, ["nord"], {}])
def test_a_theme_that_is_not_a_name_is_ignored(path, theme):
    write(path, {"theme": theme, "max_height": 480})

    assert Settings.load() == Settings(max_height=480)


@pytest.mark.parametrize("height", ["720", True, False, 720.5, -1, 0, [720], None])
def test_a_quality_that_is_not_a_height_is_ignored(path, height):
    write(path, {"theme": "textual-light", "max_height": height})

    assert Settings.load() == Settings(theme="textual-light")


def test_what_is_missing_or_unknown_does_not_matter(path):
    write(path, {"max_height": 360, "from a newer version": 1})

    assert Settings.load() == Settings(max_height=360)


def test_a_file_where_the_directory_should_be_does_not_get_in_the_way(path):
    path.parent.parent.mkdir(parents=True)
    path.parent.write_text("in the way")

    Settings(theme="ansi-dark").save()

    assert Settings.load() == Settings()
    assert path.parent.read_text() == "in the way"


def test_a_directory_where_the_file_should_be_does_not_get_in_the_way(path):
    path.mkdir(parents=True)

    Settings(theme="ansi-dark").save()

    assert Settings.load() == Settings()
