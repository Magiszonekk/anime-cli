"""MyAnimeList with canned answers in the shape of the real ones."""

import socket
import time
from datetime import UTC, date, datetime
from urllib.parse import parse_qs

import httpx
import pytest

from anime_cli.mal import (
    TITLE_FIELDS,
    USER_AGENT,
    Airing,
    Covers,
    InvalidClientId,
    ListState,
    ListStatus,
    LoginRequired,
    MalError,
    MalTitle,
    MyAnimeList,
    Rejected,
    season_at,
)
from anime_cli.models import Anime

CLIENT_ID = "0123456789abcdef" * 2
LISTED = {
    "status": "watching",
    "score": 0,
    "num_episodes_watched": 5,
    "is_rewatching": False,
    "updated_at": "2026-12-20T18:00:00+00:00",
}
UPDATED_AT = datetime(2026, 12, 20, 18, tzinfo=UTC).timestamp()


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
                end_date="2026-12-18",
                mean=8.4,
            ),
            item(1, "Untranslated", media_type="tv_special", num_episodes=0),
        )
    )
    known, sparse = mal.season(2026, "fall")

    assert known == MalTitle(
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
        start_season=(2026, "fall"),
        start_date="2026-10-02",
        end_date="2026-12-18",
        score=8.4,
    )
    assert (sparse.anime.title, sparse.anime.alt_titles) == ("Untranslated", ())
    assert (sparse.anime.kind, sparse.anime.episode_count) == ("TV SPECIAL", None)
    assert (sparse.score, sparse.end_date) == (None, None)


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
    assert [title.anime.title for title in titles] == ["Popular", "Less popular", "One Piece"]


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


def test_my_list_has_the_status_of_every_title():
    completed = LISTED | {"status": "completed", "is_rewatching": True, "num_episodes_watched": 2}
    mal, requests = open_mal(
        page(item(1, "A") | {"list_status": LISTED}, item(2, "B") | {"list_status": completed})
    )
    first, second = mal.my_list()

    assert requests[0].url.path == "/v2/users/@me/animelist"
    assert first.anime.mal_id == 1
    assert first.listed == ListStatus(ListState.WATCHING, 5, UPDATED_AT)
    assert second.listed == ListStatus(ListState.COMPLETED, 2, UPDATED_AT, is_rewatching=True)


@pytest.mark.parametrize(
    ("node", "progress"),
    [
        (
            {"id": 1, "num_episodes": 12, "my_list_status": LISTED},
            (ListStatus(ListState.WATCHING, 5, UPDATED_AT), 12),
        ),
        ({"id": 1, "num_episodes": 0}, (None, None)),  # not on the list, length unknown
    ],
)
def test_progress(node, progress):
    mal, _ = open_mal(httpx.Response(200, json=node))

    assert mal.progress(1) == progress


def test_update_sends_only_the_changes():
    mal, requests = open_mal(httpx.Response(200, json=LISTED | {"num_episodes_watched": 6}))
    status = mal.update(52991, {"status": "watching", "num_watched_episodes": 6})

    [request] = requests
    assert (request.method, request.url.path) == ("PATCH", "/v2/anime/52991/my_list_status")
    form = parse_qs(request.content.decode())
    assert form == {"status": ["watching"], "num_watched_episodes": ["6"]}
    assert status.watched == 6


def test_details_describe_a_title():
    synopsis = "A mage outlives her party.\n\nThen she sets out again.\n\n[Written by MAL Rewrite]"
    node = item(
        52991,
        "Sousou no Frieren",
        status="finished_airing",
        mean=9.27,
        synopsis=synopsis,
        genres=[{"id": 2, "name": "Adventure"}, {"id": 8, "name": "Drama"}],
        studios=[{"id": 11, "name": "Madhouse"}],
    )["node"]
    mal, requests = open_mal(httpx.Response(200, json=node))

    details = mal.details(52991)

    [request] = requests
    assert request.url.path == "/v2/anime/52991"
    fields = request.url.params["fields"].split(",")
    assert {*TITLE_FIELDS.split(","), "synopsis", "genres", "studios"} == set(fields)
    assert request.headers["X-MAL-CLIENT-ID"] == CLIENT_ID
    assert (details.title.anime.mal_id, details.title.airing) == (52991, Airing.FINISHED)
    assert (details.title.score, details.title.listed) == (9.27, None)
    assert details.synopsis == synopsis
    assert details.genres == ("Adventure", "Drama")
    assert details.studios == ("Madhouse",)


@pytest.mark.parametrize("fields", [{}, {"synopsis": "", "genres": [], "studios": []}])
def test_title_without_a_description(fields):
    mal, _ = open_mal(httpx.Response(200, json=item(1, "Obscure", **fields)["node"]))

    details = mal.details(1)

    assert (details.synopsis, details.genres, details.studios) == (None, (), ())


def test_details_of_an_unknown_title_are_rejected():
    mal, _ = open_mal(httpx.Response(404, json={"message": "", "error": "not_found"}))

    with pytest.raises(Rejected, match="HTTP 404"):
        mal.details(1)


@pytest.mark.parametrize(
    ("answer", "error", "message"),
    [
        (
            httpx.Response(400, json={"message": "Invalid client id", "error": "bad_request"}),
            InvalidClientId,
            "does not accept the Client ID",
        ),
        (
            httpx.Response(401, json={"error": "invalid_token"}),
            LoginRequired,
            r"wants you to log in again\.$",
        ),
        (httpx.Response(404, json={"message": "", "error": "not_found"}), Rejected, "HTTP 404"),
        (httpx.Response(403, json={"message": "", "error": "forbidden"}), MalError, "HTTP 403"),
        (httpx.Response(200, text="<html>Maintenance</html>"), MalError, "unexpected way"),
        (httpx.ConnectTimeout("timed out"), MalError, "Could not reach MyAnimeList: timed out"),
    ],
)
def test_errors(answer, error, message):
    mal, _ = open_mal(answer)

    with pytest.raises(error, match=message) as caught:
        mal.progress(1)
    assert caught.type is error


WITHOUT = object()


def odd(mal_id=1, listed=LISTED, **fields):
    """An entry of a list. A field that is ``WITHOUT`` is left out."""
    entry = item(mal_id, f"Title {mal_id}") | {"list_status": listed}
    node = entry["node"] | fields
    entry["node"] = {name: value for name, value in node.items() if value is not WITHOUT}
    return {name: value for name, value in entry.items() if value is not WITHOUT}


ODD_ENTRIES = {
    "no number of episodes": odd(num_episodes=WITHOUT),
    "a new airing status": odd(status="cancelled"),
    "no title": odd(title=WITHOUT),
    "a title that is no text": odd(title=None),
    "no media type": odd(media_type=WITHOUT),
    "a score that is no number": odd(mean="great"),
    "a date that is no text": odd(end_date=2026),
    "a start that is no text": odd(start_date=2026),
    "a year that is no number": odd(start_season={"year": "soon", "season": "fall"}),
    "no status on the list": odd(listed=WITHOUT),
    "an empty status on the list": odd(listed=None),
    "a new state on the list": odd(listed=LISTED | {"status": "paused"}),
    "no count on the list": odd(listed=LISTED | {"num_episodes_watched": None}),
    "no date on the list": odd(listed=LISTED | {"updated_at": "soon"}),
    "not an object": "gone",
}


@pytest.mark.parametrize("entry", ODD_ENTRIES.values(), ids=ODD_ENTRIES)
def test_entry_that_cannot_be_read_is_left_out_of_the_list(entry):
    good = item(2, "Good") | {"list_status": LISTED}
    mal, _ = open_mal(page(entry, good))

    assert [title.anime.title for title in mal.my_list()] == ["Good"]


@pytest.mark.parametrize("entry", ODD_ENTRIES.values(), ids=ODD_ENTRIES)
def test_list_of_which_nothing_can_be_read_is_an_error(entry):
    mal, _ = open_mal(page(entry, entry))

    with pytest.raises(MalError, match="unexpected way"):
        mal.my_list()


def test_entry_that_cannot_be_read_is_left_out_of_a_season():
    broken = ODD_ENTRIES["a new airing status"]
    mal, _ = open_mal(page(broken, item(2, "Good")))

    assert [title.anime.title for title in mal.season(2026, "fall")] == ["Good"]


def test_season_of_which_no_show_can_be_read_is_an_error():
    broken = ODD_ENTRIES["a new airing status"]
    mal, _ = open_mal(page(broken, item(2, "Song", media_type="music")))

    with pytest.raises(MalError, match="unexpected way"):  # not a season without shows
        mal.season(2026, "fall")


def test_season_without_shows_is_not_an_error():
    mal, _ = open_mal(page(item(2, "Song", media_type="music")))

    assert mal.season(2026, "fall") == []


@pytest.mark.parametrize(
    "answer",
    [None, "maintenance", [], {}, {"data": None}, {"data": [], "paging": None}],
    ids=["null", "text", "list", "no data", "data is null", "paging is null"],
)
@pytest.mark.parametrize(
    "call",
    [MyAnimeList.my_list, lambda mal: mal.season(2026, "fall")],
    ids=["my_list", "season"],
)
def test_page_that_cannot_be_read_is_an_error(call, answer):
    mal, _ = open_mal(httpx.Response(200, json=answer))

    with pytest.raises(MalError, match="unexpected way"):
        call(mal)


@pytest.mark.parametrize(
    ("following", "message"),
    [
        ("http://[::1", "Could not reach"),
        ("http://host:port/", "Could not reach"),
        (5, "unexpected way"),
        (["a"], "unexpected way"),
    ],
)
def test_next_page_that_is_no_address_is_an_error(following, message):
    mal, _ = open_mal(page(item(1, "A"), following=following))

    with pytest.raises(MalError, match=message):
        mal.season(2026, "fall")


CALLS = {
    "user_name": MyAnimeList.user_name,
    "progress": lambda mal: mal.progress(1),
    "details": lambda mal: mal.details(1),
    "update": lambda mal: mal.update(1, {"num_watched_episodes": 1}),
}


@pytest.mark.parametrize(
    "answer",
    [None, "maintenance", [], {}, {"name": None, "num_episodes": "many", "status": "x"}],
    ids=["null", "text", "list", "empty", "wrong values"],
)
@pytest.mark.parametrize("call", CALLS.values(), ids=CALLS)
def test_answer_that_cannot_be_read_is_an_error(call, answer):
    mal, _ = open_mal(httpx.Response(200, json=answer))

    with pytest.raises(MalError, match="unexpected way") as caught:
        call(mal)
    assert caught.type is MalError


@pytest.mark.parametrize(
    "fields",
    [{"synopsis": 5}, {"genres": [{"id": 1}]}, {"studios": [{"name": None}]}, {"genres": "x"}],
)
def test_description_that_cannot_be_read_is_an_error(fields):
    mal, _ = open_mal(httpx.Response(200, json=item(1, "A", **fields)["node"]))

    with pytest.raises(MalError, match="unexpected way"):
        mal.details(1)


SIZES = {"medium": "https://example.com/1.jpg", "large": "https://example.com/1l.jpg"}


@pytest.mark.parametrize(
    ("picture", "cover"),
    [
        (SIZES, SIZES["large"]),
        ({"medium": SIZES["medium"]}, SIZES["medium"]),
        ({"large": SIZES["large"]}, SIZES["large"]),
        ({"large": "", "medium": SIZES["medium"]}, SIZES["medium"]),
        (WITHOUT, None),
        (None, None),
        ({}, None),
        (SIZES["large"], None),
        ([SIZES["large"]], None),
        ({"large": 5}, None),
        ({"large": [SIZES["large"]]}, None),
        ({"large": None, "medium": None}, None),
        ({"large": "/images/1l.jpg"}, None),
        ({"large": "http://example.com/1l.jpg"}, None),
    ],
)
def test_the_address_of_the_cover_comes_with_a_title(picture, cover):
    mal, _ = open_mal(page(odd(main_picture=picture)))

    [title] = mal.season(2026, "fall")

    assert (title.anime.title, title.cover) == ("Title 1", cover)


def test_the_cover_is_known_from_the_list_and_from_the_description():
    mal, _ = open_mal(
        page(odd(main_picture=SIZES)),
        httpx.Response(200, json=odd(main_picture=SIZES)["node"]),
    )

    assert mal.my_list()[0].cover == mal.details(1).title.cover == SIZES["large"]


def open_covers(*answers):
    """Return Covers that get these answers, and the list of requests that they make."""
    pending = list(answers)
    requests = []

    def answer(request):
        requests.append(request)
        response = pending.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    return Covers(httpx.MockTransport(answer)), requests


def jpeg(content=b"a picture"):
    return httpx.Response(200, content=content)


def test_neither_client_id_nor_login_goes_with_a_request_for_a_cover():
    covers, requests = open_covers(jpeg())

    assert covers.load("https://example.com/1.jpg") == b"a picture"

    [request] = requests
    assert str(request.url) == "https://example.com/1.jpg"
    assert set(request.headers) == {
        "host",
        "accept",
        "accept-encoding",
        "connection",
        "user-agent",
    }
    assert request.headers["user-agent"] == USER_AGENT


def test_a_cover_is_downloaded_once_while_it_is_among_the_latest():
    covers, requests = open_covers(*[jpeg(str(number).encode()) for number in range(62)])

    def load(number):
        return covers.load(f"https://example.com/{number}.jpg")

    assert [load(0), load(0)] == [b"0", b"0"]
    assert len(requests) == 1
    for number in range(1, 61):
        load(number)
    assert load(60) == b"60"
    assert len(requests) == 61
    assert load(0) == b"61"  # 60 others have come since


@pytest.mark.parametrize(
    "answer",
    [
        httpx.ConnectError("no route to host"),
        httpx.ConnectTimeout("timed out"),
        httpx.ReadTimeout(""),
        httpx.RemoteProtocolError("peer closed connection"),
        httpx.Response(204),
        httpx.Response(302, headers={"location": "https://example.com/elsewhere.jpg"}),
        httpx.Response(404),
        httpx.Response(503, text="<html>Maintenance</html>"),
    ],
    ids=[
        "no connection",
        "connect timeout",
        "read timeout",
        "broken off",
        "204",
        "302",
        "404",
        "503",
    ],
)
def test_a_cover_that_cannot_be_loaded_is_an_error_that_is_not_remembered(answer):
    covers, requests = open_covers(answer, jpeg())

    with pytest.raises(MalError, match=r"Could not load the cover.*\.$"):
        covers.load("https://example.com/1.jpg")

    assert covers.load("https://example.com/1.jpg") == b"a picture"
    assert len(requests) == 2


@pytest.mark.parametrize(
    "address",
    [
        "",
        "nothing",
        "https://",
        "ftp://example.com/1.jpg",
        "https://[::1",
        "https://example.com:port/1.jpg",
        "https://a..example.com/1.jpg",  # no name can have an empty part
        "https://xn--.com/1.jpg",  # nor this one
    ],
)
def test_an_address_that_is_none_is_an_error(address):
    covers = Covers(httpx.HTTPTransport())  # none of these gets as far as the network

    with pytest.raises(MalError, match="Could not load the cover"):
        covers.load(address)


def test_a_host_that_does_not_answer_is_given_up_soon():
    """Their host has several addresses, and in some networks the first ones never answer.

    Each gets a second to connect, which is also the time of the handshake.
    """
    with socket.create_server(("127.0.0.1", 0)) as server:  # nobody takes its connections
        covers = Covers(httpx.HTTPTransport())
        began = time.monotonic()

        with pytest.raises(MalError, match="Could not load the cover"):
            covers.load(f"https://127.0.0.1:{server.getsockname()[1]}/1.jpg")

        assert time.monotonic() - began < 8  # far from the 15 s that an answer gets
