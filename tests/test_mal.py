"""MyAnimeList with canned answers in the shape of the real ones."""

from datetime import date

import httpx
import pytest

from anime_cli.mal import Airing, InvalidClientId, MalError, MyAnimeList, SeasonTitle, season_at
from anime_cli.models import Anime

CLIENT_ID = "0123456789abcdef" * 2


def item(mal_id, title, **fields):
    node = {
        "id": mal_id,
        "title": title,
        "alternative_titles": {"synonyms": [], "en": "", "ja": ""},
        "media_type": "tv",
        "num_episodes": 12,
        "start_season": {"year": 2026, "season": "fall"},
        "start_date": "2026-10-02",
        "status": "currently_airing",
        "nsfw": "white",
    }
    return {"node": node | fields}


def page(*items, following=None):
    paging = {"next": following} if following else {}
    return httpx.Response(200, json={"data": items, "paging": paging})


def open_mal(*answers):
    """Return a MyAnimeList that gives these answers, and the list of requests it gets."""
    pending = list(answers)
    requests = []

    def answer(request):
        requests.append(request)
        response = pending.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    return MyAnimeList(CLIENT_ID, transport=httpx.MockTransport(answer)), requests


@pytest.mark.parametrize(
    ("day", "offset", "season"),
    [
        (date(2026, 12, 26), 0, (2026, "fall")),
        (date(2026, 12, 26), -1, (2026, "summer")),
        (date(2026, 12, 26), 1, (2027, "winter")),
        (date(2027, 1, 1), -1, (2026, "fall")),
        (date(2027, 3, 31), 0, (2027, "winter")),
        (date(2027, 4, 1), 0, (2027, "spring")),
    ],
)
def test_season_at(day, offset, season):
    assert season_at(day, offset) == season


def test_season_describes_its_titles():
    names = {"synonyms": [], "en": "The Apothecary Diaries Season 3", "ja": ""}
    mal, _ = open_mal(
        page(
            item(
                61987,
                "Kusuriya no Hitorigoto 3rd Season",
                alternative_titles=names,
                status="finished_airing",
                mean=8.4,
            ),
            item(1, "Untranslated", media_type="tv_special", num_episodes=0),
        )
    )
    known, sparse = mal.season(2026, "fall")

    assert known == SeasonTitle(
        anime=Anime(
            provider="myanimelist",
            provider_id="61987",
            title="The Apothecary Diaries Season 3",
            mal_id=61987,
            alt_titles=("Kusuriya no Hitorigoto 3rd Season",),
            kind="TV",
            year=2026,
            episode_count=12,
        ),
        airing=Airing.FINISHED,
        start_date="2026-10-02",
        score=8.4,
        is_new=True,
    )
    assert (sparse.anime.title, sparse.anime.alt_titles) == ("Untranslated", ())
    assert (sparse.anime.kind, sparse.anime.episode_count, sparse.score) == (
        "TV SPECIAL",
        None,
        None,
    )


def test_season_asks_for_everything_at_once():
    mal, requests = open_mal(page())
    mal.season(2027, "winter")

    [request] = requests
    assert request.url.path == "/v2/anime/season/2027/winter"
    assert request.url.params["limit"] == "500"
    assert request.url.params["nsfw"] == "true"
    assert request.headers["X-MAL-CLIENT-ID"] == CLIENT_ID


def test_new_shows_come_before_continuing_ones():
    mal, _ = open_mal(
        page(
            item(21, "One Piece", start_season={"year": 1999, "season": "fall"}),
            item(1, "Popular"),
            item(2, "Less popular"),
        )
    )

    titles = mal.season(2026, "fall")
    assert [(title.anime.title, title.is_new) for title in titles] == [
        ("Popular", True),
        ("Less popular", True),
        ("One Piece", False),
    ]


def test_only_shows_are_listed():
    mal, _ = open_mal(
        page(
            item(1, "Song", media_type="music"),
            item(2, "Trailer", media_type="pv"),
            item(3, "Commercial", media_type="cm"),
            item(4, "Explicit", nsfw="black"),
            item(5, "Ranma", nsfw="gray"),
            item(6, "Film", media_type="movie"),
        )
    )

    assert [title.anime.title for title in mal.season(2026, "fall")] == ["Ranma", "Film"]


def test_season_reads_every_page():
    following = "https://api.myanimelist.net/v2/anime/season/2026/fall?offset=500&limit=500"
    mal, requests = open_mal(page(item(1, "A"), following=following), page(item(2, "B")))

    assert [title.anime.mal_id for title in mal.season(2026, "fall")] == [1, 2]
    assert str(requests[1].url) == following


@pytest.mark.parametrize(
    ("answer", "error", "message"),
    [
        (
            httpx.Response(400, json={"message": "Invalid client id", "error": "bad_request"}),
            InvalidClientId,
            "does not accept the Client ID",
        ),
        (httpx.Response(403, json={"message": "", "error": "forbidden"}), MalError, "HTTP 403"),
        (httpx.Response(200, text="<html>Maintenance</html>"), MalError, "unexpected way"),
        (httpx.ConnectTimeout("timed out"), MalError, "Could not reach MyAnimeList: timed out"),
    ],
)
def test_errors(answer, error, message):
    mal, _ = open_mal(answer)

    with pytest.raises(error, match=message):
        mal.season(2026, "fall")
