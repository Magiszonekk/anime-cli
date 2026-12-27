"""Titles, episodes and progress as text, for the commands and the TUI.

The first functions return single facts, which the screens show in columns of their own. The
``describe_`` functions put them together into the lines of the commands.

Names like ``anime.title`` and ``episode.title`` come from a site and can hold control characters.
Whoever shows one has to pass it through ``text.printable``.
"""

from collections.abc import Sequence
from dataclasses import replace

from anime_cli.history import Entry, Progress
from anime_cli.library import Title
from anime_cli.mal import Airing, ListState, MalTitle
from anime_cli.models import Anime, Episode
from anime_cli.session import episode_suffix
from anime_cli.text import clock, printable


def facts(title: Anime | MalTitle, season: tuple[int, str] | None = None) -> str:
    """Return what is known about a title besides its name: "TV, 2023, 28 ep., score 9.27".

    Of a MalTitle it also says "airing" or when it starts. In the list of a ``season`` the year
    is left out for the shows that began in it. Empty when nothing is known.
    """
    when = score = None
    if isinstance(title, MalTitle):
        anime = replace(title.anime, year=None) if title.start_season == season else title.anime
        when = {Airing.UPCOMING: premiere(title), Airing.NOW: "airing"}.get(title.airing)
        score = f"score {title.score:.2f}" if title.score else None
    else:
        anime = title
    count = f"{anime.episode_count} ep." if anime.episode_count else None
    year = str(anime.year) if anime.year else None
    return printable(", ".join(filter(None, [anime.kind, year, count, when, score])))


def premiere(title: MalTitle) -> str:
    """Return "starts 2027-01-10", or "no start date yet"."""
    return f"starts {printable(title.start_date)}" if title.start_date else "no start date yet"


def out_of(number: float, total: int | None) -> str:
    """Return "12 of 28", or "1178" when the total is not known."""
    return f"{number:g} of {total}" if total else f"{number:g}"


def viewing(progress: Progress) -> str:
    """Return "watched", or the position the viewing was left at, like "12:34"."""
    return "watched" if progress.finished else clock(progress.position)


def season_name(year: int, name: str) -> str:
    """Return "Fall 2026". The arguments are what ``mal.season_at`` returns."""
    return f"{name.capitalize()} {year}"


def episode_range(episodes: Sequence[Episode]) -> str:
    """Return "episode 3", or "episodes 3 to 5". Takes at least one episode, in order."""
    first, last = episodes[0].label, episodes[-1].label
    return f"episode {first}" if first == last else f"episodes {first} to {last}"


def describe_title(title: Anime | MalTitle, season: tuple[int, str] | None = None) -> str:
    """Return "Frieren (TV, 2023, 28 ep., score 9.27)". The name is left to the menu to clean."""
    anime = title.anime if isinstance(title, MalTitle) else title
    details = facts(title, season)
    return f"{anime.title} ({details})" if details else anime.title


def describe_upcoming(title: MalTitle) -> str:
    return f"{printable(title.anime.title)} is not out yet ({premiere(title)})."


def describe_unfinished(title: Title) -> str:
    name = printable(title.anime.title)
    hold = ", on hold" if title.status and title.status.state is ListState.ON_HOLD else ""
    if title.last is None:
        return f"{name}, not started{hold}"
    total = title.episode_count
    number = "" if total == 1 else f", episode {out_of(title.last.episode, total)}"  # a film
    return f"{name}{number}, {_state(title.last)}{hold}"


def describe_new(title: Title, episodes: Sequence[Episode]) -> str:
    which = "" if title.episode_count == 1 else f", {episode_range(episodes)}"
    return f"{printable(title.anime.title)}{which}"


def describe_episode(episode: Episode, progress: Progress | None, elsewhere: bool) -> str:
    """``elsewhere`` says that the MyAnimeList list counts it as watched."""
    label = f"{episode.label}  {episode.title}" if episode.title else episode.label
    if progress is not None:
        return f"{label}  [{_state(progress)}]"
    return f"{label}  [watched]" if elsewhere else label


def describe_entry(entry: Entry) -> str:
    title = printable(entry.anime.title)
    number = episode_suffix(entry.anime, Episode(entry.last.episode))
    return f"{title}{number}, {_state(entry.last)}"


def _state(progress: Progress) -> str:
    return "watched" if progress.finished else f"stopped at {viewing(progress)}"
