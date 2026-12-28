"""Talks to the real MyAnimeList: MAL_CLIENT_ID=... uv run pytest -m live"""

import os
from contextlib import closing
from datetime import date

import pytest

from anime_cli.mal import Airing, Covers, InvalidClientId, MyAnimeList, Rejected, season_at
from anime_cli.models import Audio
from anime_cli.providers.miruro import Miruro
from anime_cli.session import open_title
from anime_cli.tui import pictures

pytestmark = pytest.mark.live


@pytest.fixture
def mal():
    client_id = os.environ.get("MAL_CLIENT_ID")
    if not client_id:
        pytest.skip("needs MAL_CLIENT_ID")
    with MyAnimeList(client_id) as mal:
        yield mal


@pytest.mark.parametrize("offset", [-1, 0, 1])
def test_neighbouring_seasons(mal, offset):
    titles = mal.season(*season_at(date.today(), offset))

    season = season_at(date.today(), offset)
    assert sum(title.start_season == season for title in titles) > 20
    assert titles[0].start_season == season
    if offset == 1:
        assert any(title.airing is Airing.UPCOMING for title in titles)


def test_popular_titles_are_found_on_the_video_site(mal):
    titles = mal.season(*season_at(date.today()))
    out = [title.anime for title in titles if title.airing is not Airing.UPCOMING]

    with Miruro() as site:
        for anime in out[:3]:
            found, episodes = open_title(site, anime, Audio.SUB)
            assert found.mal_id == anime.mal_id
            assert episodes


def test_popular_titles_have_covers_that_can_be_drawn(mal):
    titles = mal.season(*season_at(date.today()))[:10]

    with closing(Covers()) as covers:
        for title in titles:
            assert title.cover, title.anime.title
            data = covers.load(title.cover)
            for real in (True, False):
                drawing = pictures.draw(data, 28, 20, (10, 20), real)
                across, down = drawing.lines[0].cell_length, len(drawing.lines)
                # It fills a place of 5 by 7 one way or the other, and is taller than wide.
                assert (across == 28 and 16 <= down <= 20) or (down == 20 and 20 <= across <= 28)


def test_details_of_a_title(mal):
    details = mal.details(52991)  # Frieren, finished long ago, so this stays as it is

    assert details.title.anime.mal_id == 52991
    assert (details.title.airing, details.title.start_season) == (Airing.FINISHED, (2023, "fall"))
    assert details.title.listed is None
    assert "Frieren" in details.synopsis
    assert "Fantasy" in details.genres
    assert details.studios == ("Madhouse",)


def test_details_of_an_unknown_title(mal):
    with pytest.raises(Rejected, match="HTTP 404"):
        mal.details(999_999_999)


def test_unknown_client_id_is_recognised():
    with MyAnimeList("0" * 32) as mal, pytest.raises(InvalidClientId):
        mal.check_client_id()
