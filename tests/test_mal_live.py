"""Talks to the real MyAnimeList: MAL_CLIENT_ID=... uv run pytest -m live"""

import os
from datetime import date

import pytest

from anime_cli.mal import Airing, InvalidClientId, MyAnimeList, season_at
from anime_cli.providers.miruro import Miruro
from anime_cli.session import Session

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

    assert sum(title.is_new for title in titles) > 20
    assert titles[0].is_new
    if offset == 1:
        assert any(title.airing is Airing.UPCOMING for title in titles)


def test_popular_titles_are_found_on_the_video_site(mal):
    titles = mal.season(*season_at(date.today()))
    out = [title.anime for title in titles if title.airing is not Airing.UPCOMING]

    with Miruro() as site:
        for anime in out[:3]:
            session = Session(site, None, anime)
            assert session.anime.mal_id == anime.mal_id
            assert session.episodes


def test_unknown_client_id_is_recognised():
    with MyAnimeList("0" * 32) as mal, pytest.raises(InvalidClientId):
        mal.check_client_id()
