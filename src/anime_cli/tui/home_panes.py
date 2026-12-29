"""The five tabs of the main screen: what each shows and how it gets it.

A pane owns the list of its tab and keeps what it has loaded. update() shows all that is known
now, so it can be called after any change, and the cursor stays on its title.
"""

from calendar import month_abbr
from collections.abc import Callable, Hashable, Sequence
from dataclasses import dataclass, replace
from datetime import date
from functools import partial
from typing import TYPE_CHECKING

from textual.timer import Timer

from anime_cli.describe import episode_range, out_of, season_name, viewing
from anime_cli.library import Title
from anime_cli.mal import (
    SEASONS,
    Airing,
    InvalidClientId,
    ListState,
    LoginRequired,
    MalTitle,
    season_at,
)
from anime_cli.models import Anime, Audio, Episode
from anime_cli.tui import background
from anime_cli.tui.backend import Access, NewEpisodes, explain
from anime_cli.tui.browser import Browser, Row, Tone
from anime_cli.tui.playback import same_title

if TYPE_CHECKING:
    from anime_cli.tui.app import AnimeApp
    from anime_cli.tui.home import HomeScreen

SEASON_DELAY = 0.3  # seconds a season has to stay before it is asked for
_ACCESS_ERRORS = (InvalidClientId, LoginRequired)  # a new Client ID or login can mend these
_NEEDS_CLIENT_ID = "Seasons need a valid MyAnimeList Client ID. Press a to enter one."
_RETRY = "Press r to try again."
LISTS = (
    (ListState.PLANNED, "Planned"),
    (ListState.COMPLETED, "Completed"),
    (ListState.DROPPED, "Dropped"),
)


@dataclass(frozen=True, slots=True)
class Item:
    """What a row stands for."""

    anime: Anime
    mal: MalTitle | None = None  # None where only the video site knows about it
    audio: Audio | None = None  # None where the row says nothing about it


class _List(Browser):
    """The list of a tab."""

    SCOPED_CSS = False  # for the rule about notifications
    DEFAULT_CSS = """
    Toast.-error { max-width: 100%; }  /* half of 80 columns would break an address in two */
    """


class Pane:
    """One tab of the main screen."""

    name: str  # in the line of tabs

    def __init__(self, screen: "HomeScreen") -> None:
        self.screen = screen
        self.browser: Browser = _List()

    @property
    def app(self) -> "AnimeApp":
        return self.screen.app

    @property
    def loading(self) -> bool:
        """Whether fresher rows are on their way."""
        return False

    def rows(self) -> list[Row]:
        raise NotImplementedError

    def why_empty(self) -> str:
        """Say why there are no rows and which key helps."""
        raise NotImplementedError

    def update(self) -> None:
        playing = self.app.playback.playing
        rows = self.rows()
        if playing is not None:
            rows = [_marked(row, playing.anime) for row in rows]
        if rows:
            self.browser.show_rows(rows)
            if self.loading:
                self.browser.show_loading()
        elif self.loading:
            self.browser.show_message("")  # what was there is not what is coming
            self.browser.show_loading()
        else:
            self.browser.show_message(self.why_empty())
        self.screen.updated(self)

    def load_missing(self) -> None:
        """Fetch what has to be there now that the tab is shown."""

    def reload(self) -> None:
        raise NotImplementedError

    def titles_changed(self) -> None:
        """The user's titles or the access to MyAnimeList may be different now."""
        self.update()

    def choices(self) -> tuple[list[str], int] | None:
        """What is offered under the tabs, and which of it is shown."""
        return None

    def step(self, step: int) -> None:
        """Show a neighbour of what choices() has chosen."""


class UnfinishedPane(Pane):
    name = "Unfinished"

    @property
    def loading(self) -> bool:
        return self.screen.list_loading

    def rows(self) -> list[Row]:
        titles = self.app.backend.titles()
        return [_unfinished_row(title) for title in titles if title.is_unfinished]

    def why_empty(self) -> str:
        backend = self.app.backend
        if backend.access is Access.ACCOUNT and backend.user_name is None:
            return f"Your MyAnimeList list has not been loaded. {_RETRY}"
        return "Nothing to continue. Press 5 to search or 3 to see this season."

    def reload(self) -> None:
        self.screen.load_list()


class NewPane(Pane):
    name = "New"

    def __init__(self, screen: "HomeScreen") -> None:
        super().__init__(screen)
        self._found: NewEpisodes | None = None  # None until it is loaded
        self._user: str | None = None  # whose list it is about
        self._error: Exception | None = None
        self._job: background.Job | None = None

    @property
    def loading(self) -> bool:
        return self._job is not None

    def rows(self) -> list[Row]:
        if self._found is None:
            return []
        listed = {t.mal.anime.mal_id: t for t in self.app.backend.titles() if t.mal}
        rows = []
        for title, episodes in self._found.found:
            now = listed.get(title.mal.anime.mal_id)
            if now is None or now.status.state is not ListState.WATCHING:
                continue  # dropped, put on hold or taken off since it was found
            seen = max(now.status.watched, now.watched_up_to)
            if left := [episode for episode in episodes if episode.number > seen]:
                rows.append(_new_row(replace(title, audio=now.audio), left))
        return rows

    def why_empty(self) -> str:
        access = self.app.backend.access
        # Without the access an older failure to reach the site is not the point any more.
        error = self._error
        if error and (access is Access.ACCOUNT or isinstance(error, _ACCESS_ERRORS)):
            return explain(error, _RETRY)
        if access is Access.NOTHING:  # also somebody who is logged in
            return "New episodes need a valid MyAnimeList Client ID. Press a to enter one."
        if access is Access.PUBLIC:
            return "New episodes come from your MyAnimeList list. Press a to log in."
        if self._found is None:
            return ""  # it is asked for when the tab is opened
        if self.app.backend.user_name is None:  # without the list nothing can be told apart
            return f"Your MyAnimeList list has not been loaded. {_RETRY}"
        if self._found.unchecked:
            return f"No new episodes found, but not every show could be checked. {_RETRY}"
        return "No new episodes of the shows you are watching. Press r to look again."

    def load_missing(self) -> None:
        if self._found is None and self._error is None:
            self.reload()

    def reload(self) -> None:
        if self._job is None:
            backend = self.app.backend
            # new_episodes() takes over what another program has saved, see Backend.outdated.
            if backend.access is Access.ACCOUNT or backend.outdated:
                self._error = None
                self._job = background.run(
                    self.screen, self.app.backend.new_episodes, self._loaded, self._failed
                )
            elif self.rows():  # found before the access was lost
                self.app.notify(lost_access(self.app.backend.access), severity="error")
        self.update()

    def titles_changed(self) -> None:
        backend = self.app.backend
        if self._found is not None and backend.user_name != self._user:
            self._forget()  # logged out, or in to another account
        elif backend.access is Access.ACCOUNT:
            if isinstance(self._error, _ACCESS_ERRORS):
                self._error = None  # there is another login now
        elif not isinstance(self._error, InvalidClientId):
            self._error = None  # without an account there is nothing to try again
        self.update()

    def _forget(self) -> None:
        if self._job is not None:
            self._job.cancel()
        self._job = self._found = self._error = None

    def _loaded(self, found: NewEpisodes) -> None:
        self._job = None
        user = self.app.backend.user_name
        if found.unchecked and self._found and user == self._user:
            # What could not be checked this time stays as it was found before.
            checked = {title.mal.anime.mal_id for title, _ in found.found}
            kept = [pair for pair in self._found.found if pair[0].mal.anime.mal_id not in checked]
            found = NewEpisodes(found.found + kept, found.unchecked)
        self._found, self._user = found, user
        if found.unchecked:
            self.app.notify(
                "\n".join(found.unchecked),
                title="Not all shows could be checked",
                severity="warning",
            )
        self.screen.titles_loaded()  # looking for episodes has fetched the list too

    def _failed(self, error: Exception) -> None:
        self._job = None
        if self.rows():
            self.app.notify(explain(error, _RETRY), severity="error")
        else:
            self._found, self._error = None, error
        # Looking for episodes can have taken over another login, the other tabs are to know.
        self.screen.titles_loaded()


class SeasonPane(Pane):
    name = "Season"

    def __init__(self, screen: "HomeScreen", today: Callable[[], date]) -> None:
        super().__init__(screen)
        self._today = today
        # None while the user follows the current season, which becomes another one with time.
        self._chosen: tuple[int, str] | None = None
        self.season = season_at(today())  # the one on the screen
        self._known: dict[tuple[int, str], list[MalTitle]] = {}
        self._jobs: dict[tuple[int, str], background.Job] = {}
        self._error: Exception | None = None  # about the season that is shown
        self._delay: Timer | None = None  # runs while the user goes through the seasons

    @property
    def loading(self) -> bool:
        return self.season in self._jobs or self._delay is not None

    def rows(self) -> list[Row]:
        season = self.season
        return [_season_row(title, season) for title in self._known.get(season, ())]

    def why_empty(self) -> str:
        if self._error is not None:
            return explain(self._error, _RETRY)
        if self.season in self._known:
            name = season_name(*self.season)
            return f"No shows are listed for {name}. ← → show other seasons."
        if self.app.backend.access is Access.NOTHING:
            return _NEEDS_CLIENT_ID
        return ""  # it is asked for when the tab is opened

    def load_missing(self) -> None:
        turned = self._turn()
        if self.season not in self._known and self._error is None and self._delay is None:
            self._load()
        elif turned:
            self.update()

    def reload(self) -> None:
        backend = self.app.backend
        # season() does not take over a Client ID that another program has saved. Only asked
        # without one: a renewal of the login counts as a change too, and empties the lists.
        if backend.access is Access.NOTHING and backend.outdated:
            self.app.account_changed()
        self._turn()
        self._stop_delay()
        if self.app.backend.access is Access.NOTHING and self.rows():
            self.app.notify(_NEEDS_CLIENT_ID, severity="error")
        self._load(refresh=True)

    def titles_changed(self) -> None:
        refused = isinstance(self._error, _ACCESS_ERRORS)
        if refused and self.app.backend.access is not Access.NOTHING:
            self._error = None  # there is another Client ID now
        self.update()

    def choices(self) -> tuple[list[str], int]:
        around = (_neighbour(self.season, step) for step in (-1, 0, 1))
        return [season_name(*season) for season in around], 1

    def step(self, step: int) -> None:
        self.season = _neighbour(self.season, step)
        self._chosen = None if self.season == season_at(self._today()) else self.season
        self._error = None
        self._stop_delay()
        missing = self.season not in self._known and self.season not in self._jobs
        if missing and self.app.backend.access is not Access.NOTHING:
            self._delay = self.screen.set_timer(SEASON_DELAY, self._delay_over)
        self.browser.show_message("")  # another season starts at its top
        self.update()

    def _turn(self) -> bool:
        """Go on to the current season if the user follows it and it is another one by now."""
        season = self._chosen or season_at(self._today())
        if season == self.season:
            return False
        self.season = season
        self._error = None
        self.browser.show_message("")  # another season starts at its top
        return True

    def _delay_over(self) -> None:
        self._delay = None
        self._load()

    def _stop_delay(self) -> None:
        if self._delay is not None:
            self._delay.stop()
            self._delay = None

    def _load(self, refresh: bool = False) -> None:
        season = self.season
        if season not in self._jobs and self.app.backend.access is not Access.NOTHING:
            self._error = None
            self._jobs[season] = background.run(
                self.screen,
                partial(self.app.backend.season, *season, refresh),
                partial(self._loaded, season),
                partial(self._failed, season),
            )
        self.update()

    def _loaded(self, season: tuple[int, str], titles: list[MalTitle]) -> None:
        del self._jobs[season]
        self._known[season] = titles
        if season == self.season:
            self._error = None
            self.update()

    def _failed(self, season: tuple[int, str], error: Exception) -> None:
        del self._jobs[season]
        if season != self.season:
            return  # nobody is waiting for it any more
        if self._known.get(season):
            self.app.notify(explain(error, _RETRY), severity="error")
        else:
            self._error = error
        self.update()


class ListsPane(Pane):
    name = "Lists"

    def __init__(self, screen: "HomeScreen") -> None:
        super().__init__(screen)
        self._chosen = 0  # in LISTS

    @property
    def loading(self) -> bool:
        return self.screen.list_loading

    def rows(self) -> list[Row]:
        state = LISTS[self._chosen][0]
        return [
            _list_row(title)
            for title in self.app.backend.titles()
            if title.status and title.status.state is state
        ]

    def why_empty(self) -> str:
        backend = self.app.backend
        if not any(title.status for title in backend.titles()):
            if backend.access is Access.NOTHING:
                return "Your lists need a valid MyAnimeList Client ID. Press a to enter one."
            if backend.access is Access.PUBLIC:
                return "Your lists are on MyAnimeList. Press a to log in."
            if backend.user_name is None:
                return f"Your MyAnimeList list has not been loaded. {_RETRY}"
        name = LISTS[self._chosen][1]
        return f"Nothing on your {name} list. ← → show the other lists, r loads again."

    def reload(self) -> None:
        self.screen.load_list()

    def choices(self) -> tuple[list[str], int]:
        return [name for _, name in LISTS], self._chosen

    def step(self, step: int) -> None:
        self._chosen = (self._chosen + step) % len(LISTS)
        self.browser.show_message("")  # another list starts at its top
        self.update()


class SearchPane(Pane):
    name = "Search"

    def __init__(self, screen: "HomeScreen") -> None:
        super().__init__(screen)
        self.results: list[Anime] | None = None  # None until a search has ended
        self.error: Exception | None = None
        self._query = ""
        self._job: background.Job | None = None

    @property
    def loading(self) -> bool:
        return self._job is not None

    def rows(self) -> list[Row]:
        return [_search_row(anime) for anime in self.results or ()]

    def why_empty(self) -> str:
        if self.error is not None:
            return explain(self.error, "Press enter to try again.")  # in the field
        if self.results is None:
            return "Type a title and press enter."
        return f'Nothing found for "{self._query}". Type another title and press enter.'

    def search(self, query: str) -> None:
        self._query = query
        self.results = None
        self.browser.show_message("")  # the new results start at their top
        self._search()

    def reload(self) -> None:
        if self._query and self._job is None:
            self._search()

    def _search(self) -> None:
        if self._job is not None:
            self._job.cancel()
        self.error = None
        self._job = background.run(
            self.screen,
            partial(self.app.backend.search, self._query),
            self._found,
            self._failed,
        )
        self.update()

    def _found(self, results: list[Anime]) -> None:
        self._job = None
        self.results = results
        self.update()
        if not results:
            self.screen.nothing_to_choose()

    def _failed(self, error: Exception) -> None:
        self._job = None
        if self.results:
            self.app.notify(explain(error, _RETRY), severity="error")
        else:
            self.error = error
        self.update()
        if not self.results:
            self.screen.nothing_to_choose()


def _neighbour(season: tuple[int, str], step: int) -> tuple[int, str]:
    year, name = season
    return season_at(date(year, 3 * SEASONS.index(name) + 1, 1), step)


def lost_access(access: Access) -> str:
    """Say why the list cannot be fetched any more, Backend.load_list() just does nothing then."""
    if access is Access.PUBLIC:
        return explain(LoginRequired())  # the login has expired
    return "Your list needs a valid MyAnimeList Client ID. Press a to enter one."


def _key(anime: Anime) -> Hashable:
    """What stays the same for a title when it is loaded again, see playback.same_title."""
    if anime.mal_id is not None:
        return "mal", anime.mal_id
    if anime.anilist_id is not None:
        return "anilist", anime.anilist_id
    return anime.provider, anime.provider_id


def _marked(row: Row, playing: Anime) -> Row:
    if not same_title(row.value.anime, playing):
        return row
    return replace(row, cells=(*row.cells[:-1], "playing"), tone=Tone.ACCENT)


def _row(item: Item, *cells: str) -> Row:
    anime = item.anime
    names = anime.alt_titles
    if item.mal is not None:  # the history keeps only one name
        names += (item.mal.anime.title, *item.mal.anime.alt_titles)
    keywords = tuple(name for name in dict.fromkeys(names) if name != anime.title)
    return Row(_key(anime), anime.title, cells=cells, keywords=keywords, value=item)


def _item(title: Title) -> Item:
    return Item(title.anime, title.mal, title.audio)


def _count(anime: Anime) -> str:
    return f"{anime.episode_count} ep." if anime.episode_count else ""


def _mal_cells(title: MalTitle, when: str) -> tuple[str, str, str, str]:
    """Kind, episodes, ``when`` it airs and score."""
    score = f"{title.score:.2f}" if title.score else ""
    return title.anime.kind or "", _count(title.anime), when, score


def _unfinished_row(title: Title) -> Row:
    last = title.last
    on_hold = title.status is not None and title.status.state is ListState.ON_HOLD
    return _row(
        _item(title),
        "on hold" if on_hold else "",
        # A film has no episode number.
        out_of(last.episode, title.episode_count) if last and title.episode_count != 1 else "",
        viewing(last) if last else "not started",
    )


def _new_row(title: Title, episodes: Sequence[Episode]) -> Row:
    return _row(_item(title), episode_range(episodes))


def _season_row(title: MalTitle, season: tuple[int, str]) -> Row:
    # All that is said about time is in one short column, 80 of them have to do for the titles too.
    if title.airing is Airing.UPCOMING:
        when = _day(title.start_date)
    elif title.anime.year and title.start_season != season:
        when = str(title.anime.year)  # it goes on from an earlier season
    else:
        when = "airing" if title.airing is Airing.NOW else ""
    return _row(Item(title.anime, title), *_mal_cells(title, when))


def _list_row(title: Title) -> Row:
    when = {Airing.NOW: "airing", Airing.UPCOMING: title.mal.start_date or "no date yet"}
    return _row(_item(title), *_mal_cells(title.mal, when.get(title.mal.airing, "")))


def _day(start: str | None) -> str:
    """Return "Jan 10" for 2027-01-10 and "Jan" for 2027-01. The season already says the year."""
    _, *known = (start or "").split("-")
    if not known:
        return "no date"
    month, *day = map(int, known)
    return " ".join([month_abbr[month], *map(str, day)])


def _search_row(anime: Anime) -> Row:
    return _row(Item(anime), anime.kind or "", str(anime.year or ""), _count(anime))
