"""How the program finds its video source among the installed packages."""

import importlib
import sys
from pathlib import Path

import pytest
from fakes import FRIEREN

from anime_cli import providers
from anime_cli.models import Episode
from anime_cli.providers import NoSource, default_provider, installed_source

WORKING = """
from anime_cli.providers import Provider


class Source(Provider):
    name = "{name}"

    def search(self, query):
        return []

    def episodes(self, anime, audio=None):
        return []

    def streams(self, anime, episode, audio=None):
        return []
"""


@pytest.fixture
def install(tmp_path, monkeypatch):
    """Leave behind what pip does when it installs a package with a source."""
    site = tmp_path / "site-packages"
    site.mkdir()
    monkeypatch.syspath_prepend(site)

    def install(name, code=WORKING):
        module = f"anime_cli_{name}"
        monkeypatch.delitem(sys.modules, module, raising=False)  # from the test before
        (site / f"{module}.py").write_text(code.format(name=name))
        info = site / f"{module}-1.2.dist-info"
        info.mkdir()
        (info / "METADATA").write_text(
            f"Metadata-Version: 2.1\nName: anime-cli-{name}\nVersion: 1.2\n"
        )
        (info / "entry_points.txt").write_text(f"[anime_cli.providers]\n{name} = {module}:Source\n")
        importlib.invalidate_caches()

    return install


def refused(provider):
    """Return the reason that the provider gives for every kind of request."""
    reasons = set()
    for request in (
        lambda: provider.search("frieren"),
        lambda: provider.episodes(FRIEREN),
        lambda: provider.streams(FRIEREN, Episode(1, None)),
    ):
        with pytest.raises(NoSource) as raised:
            request()
        reasons.add(str(raised.value))
    (reason,) = reasons
    return reason


def test_the_installed_source_is_used(install):
    install("example")

    with default_provider() as provider:
        assert provider.name == "example"
        assert provider.search("frieren") == []
    package = installed_source().dist
    assert (package.name, package.version) == ("anime-cli-example", "1.2")


def test_of_several_sources_the_first_by_name(install):
    install("example")
    install("another")

    assert default_provider().name == "another"


def test_without_a_source_every_request_says_where_to_read_about_them(monkeypatch):
    monkeypatch.setattr(providers, "entry_points", lambda group: [])

    assert installed_source() is None
    with default_provider() as provider:
        assert refused(provider) == (
            "No video source is installed, "
            "see https://github.com/Magiszonekk/anime-cli#video-sources"
        )


def test_the_readme_has_the_section_that_the_message_leads_to():
    readme = Path(__file__).parents[1] / "README.md"

    assert "\n## Video sources\n" in readme.read_text()


@pytest.mark.parametrize(
    ("code", "why"),
    [
        ("import not_installed", "No module named 'not_installed'"),
        ("from anime_cli.providers import Gone", "cannot import name 'Gone'"),
        ("Renamed = None", "has no attribute 'Source'"),
        ("def Source():\n    raise AssertionError", "AssertionError"),
    ],
)
def test_a_source_that_does_not_load_says_why(install, code, why):
    install("broken", code)

    reason = refused(default_provider())
    assert reason.startswith("The video source broken does not load: ")
    assert why in reason
