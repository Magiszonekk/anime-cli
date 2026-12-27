from dataclasses import replace

import pytest
from fakes import FRIEREN, on_mal, watched

from anime_cli import describe
from anime_cli.history import Entry, Progress
from anime_cli.library import Title
from anime_cli.mal import Airing
from anime_cli.models import Anime, Audio, Episode

LONG = replace(FRIEREN, episode_count=28)


def progress(position, duration=1440):
    return Progress(3, position, duration, watched=False, updated_at=0)


def test_the_facts_of_a_title_from_the_video_site():
    assert describe.facts(LONG) == "TV, 2023, 28 ep."


def test_the_facts_of_a_title_from_mal():
    title = on_mal(LONG, Airing.FINISHED, score=9.27)

    assert describe.facts(title) == "TV, 2023, 28 ep., score 9.27"


@pytest.mark.parametrize(
    ("airing", "start", "when"),
    [
        (Airing.NOW, "2026-10-02", "airing"),
        (Airing.UPCOMING, "2027-01-10", "starts 2027-01-10"),
        (Airing.UPCOMING, None, "no start date yet"),
    ],
)
def test_the_facts_say_whether_it_is_out(airing, start, when):
    title = on_mal(FRIEREN, airing, start_date=start, score=None)

    assert describe.facts(title) == f"TV, 2023, 4 ep., {when}"


def test_the_year_is_left_out_in_the_list_of_the_season_it_began_in():
    title = on_mal(FRIEREN, Airing.FINISHED, score=None, start_season=(2023, "fall"))

    assert describe.facts(title, (2023, "fall")) == "TV, 4 ep."
    assert describe.facts(title, (2024, "winter")) == "TV, 2023, 4 ep."


def test_there_are_no_facts_about_a_title_that_nothing_is_known_of():
    assert describe.facts(Anime("fake", "x", "Frieren")) == ""
    assert describe.describe_title(Anime("fake", "x", "Frieren")) == "Frieren"


def test_facts_cannot_control_the_terminal():
    title = replace(FRIEREN, kind="TV\x1b]52;c;ZXZpbA==\x07")

    assert describe.facts(title) == "TV]52;c;ZXZpbA==, 2023, 4 ep."


@pytest.mark.parametrize(
    ("date", "text"), [("2027-01-10", "starts 2027-01-10"), (None, "no start date yet")]
)
def test_a_title_that_is_not_out_says_when_it_starts(date, text):
    assert describe.premiere(on_mal(FRIEREN, start_date=date)) == text


@pytest.mark.parametrize(
    ("number", "total", "text"),
    [(12, 28, "12 of 28"), (1178, None, "1178"), (12.5, 24, "12.5 of 24")],
)
def test_an_episode_out_of_the_total(number, total, text):
    assert describe.out_of(number, total) == text


@pytest.mark.parametrize(
    ("viewing", "text"),
    [
        (progress(754), "12:34"),
        (progress(3723, duration=7200), "1:02:03"),
        (progress(1400), "watched"),
    ],
)
def test_a_viewing_is_watched_or_the_place_where_it_was_left(viewing, text):
    assert describe.viewing(viewing) == text


def test_a_season_is_named_with_its_year():
    assert describe.season_name(2026, "fall") == "Fall 2026"


@pytest.mark.parametrize(
    ("numbers", "text"),
    [([3], "episode 3"), ([3, 4, 5], "episodes 3 to 5"), ([2.5, 3], "episodes 2.5 to 3")],
)
def test_a_range_of_episodes(numbers, text):
    assert describe.episode_range([Episode(number) for number in numbers]) == text


def test_an_episode_line_with_its_name_and_state():
    episode = Episode(3, "Killing Magic")

    assert describe.describe_episode(episode, None, False) == "3  Killing Magic"
    assert describe.describe_episode(episode, None, True) == "3  Killing Magic  [watched]"
    assert (
        describe.describe_episode(episode, progress(754), False)
        == "3  Killing Magic  [stopped at 12:34]"
    )


@pytest.mark.parametrize(
    ("left_at", "state"), [(754, "stopped at 12:34"), (1400, "watched")], ids=["half", "whole"]
)
def test_a_film_is_named_without_an_episode_number(left_at, state):
    film = replace(FRIEREN, kind="MOVIE", episode_count=1)
    last = replace(progress(left_at), episode=1)
    title = Title(film, Audio.SUB, last, 0, None)

    assert describe.describe_entry(Entry(film, Audio.SUB, last, 0)) == f"Frieren, {state}"
    assert describe.describe_unfinished(title) == f"Frieren, {state}"
    assert describe.describe_new(title, [Episode(1)]) == "Frieren"


def test_a_film_is_known_by_the_count_on_mal_too():
    site_does_not_say = replace(FRIEREN, episode_count=None)
    listed = on_mal(replace(FRIEREN, episode_count=1), listed=watched("on_hold", 0))
    last = replace(progress(754), episode=1)
    title = Title(site_does_not_say, Audio.SUB, last, 0, listed)

    assert describe.describe_unfinished(title) == "Frieren, stopped at 12:34, on hold"


def test_a_title_that_was_not_started():
    title = Title(FRIEREN, Audio.SUB, None, 0, on_mal(FRIEREN, listed=watched("on_hold", 0)))

    assert describe.describe_unfinished(title) == "Frieren, not started, on hold"
