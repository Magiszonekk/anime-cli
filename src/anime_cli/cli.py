"""The ``anime`` command."""

import argparse
import sys
from collections.abc import Iterator, Sequence
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from datetime import date, datetime

from anime_cli import __version__
from anime_cli.credentials import client_id_path, connect
from anime_cli.history import Entry, History, HistoryError, Progress
from anime_cli.library import Title, combine, find_new_episodes
from anime_cli.login import is_logged_in, log_in, log_out, open_account
from anime_cli.mal import Airing, InvalidClientId, ListState, MalError, MalTitle, season_at
from anime_cli.menu import MenuError, choose
from anime_cli.models import Anime, Audio, Episode, Stream
from anime_cli.player import PlayerError
from anime_cli.providers import ProviderError, default_provider
from anime_cli.session import Session
from anime_cli.text import clock, printable
from anime_cli.tracker import Tracker

# The lists that can be shown and what they are called on MyAnimeList. Unfinished titles are
# worked out from the local history as well, so that list also exists without an account.
LISTS = {
    "unfinished": None,
    "planned": ListState.PLANNED,
    "completed": ListState.COMPLETED,
    "dropped": ListState.DROPPED,
}


def main(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if args.run is None:
        parser.print_help()
        return 0
    try:
        with History() as history:
            return args.run(args, history)
    except InvalidClientId as error:
        hint = f"To enter another one, delete {client_id_path()}"
        print(f"anime: {error} {hint}", file=sys.stderr)
        return 1
    except (HistoryError, MalError, MenuError, PlayerError, ProviderError) as error:
        print(f"anime: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


def height(text: str) -> int:
    return int(text.removesuffix("p"))


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="anime", description="Watch anime from the terminal.")
    parser.add_argument("--version", action="version", version=f"anime-cli {__version__}")
    parser.set_defaults(run=None)
    commands = parser.add_subparsers(title="commands", metavar="<command>")

    playback = argparse.ArgumentParser(add_help=False)
    playback.add_argument(
        "-q",
        "--quality",
        type=height,
        metavar="HEIGHT",
        help="highest quality to use if there is a choice, for example 720",
    )
    dub = argparse.ArgumentParser(add_help=False)
    dub.add_argument(
        "--dub", action="store_true", help="English audio instead of Japanese with subtitles"
    )

    search = commands.add_parser(
        "search", parents=[playback, dub], help="find a title and watch it"
    )
    search.add_argument("title", nargs="+")
    search.add_argument(
        "-e", "--episode", type=float, metavar="NUMBER", help="play this episode, skip the menu"
    )
    search.set_defaults(run=_search)

    resume = commands.add_parser(
        "continue", parents=[playback], help="go back to where you stopped"
    )
    resume.set_defaults(run=_continue)

    new = commands.add_parser(
        "new", parents=[playback, dub], help="new episodes of the shows you are watching"
    )
    new.set_defaults(run=_new)

    season = commands.add_parser(
        "season", parents=[playback, dub], help="see what airs this season and watch it"
    )
    season.add_argument(
        "which", nargs="?", choices=["previous", "next"], help="look at another season instead"
    )
    season.set_defaults(run=_season)

    listing = commands.add_parser(
        "list", parents=[playback, dub], help="open your unfinished titles or another list"
    )
    listing.add_argument("which", nargs="?", choices=LISTS, default="unfinished")
    listing.set_defaults(run=_list)

    history = commands.add_parser("history", help="show what you watched recently")
    history.set_defaults(run=_history)

    login = commands.add_parser("login", help="connect your MyAnimeList account")
    login.set_defaults(run=_login)

    logout = commands.add_parser("logout", help="disconnect it again")
    logout.set_defaults(run=_logout)

    sync = commands.add_parser("sync", help="send progress that MyAnimeList does not have yet")
    sync.set_defaults(run=_sync)
    return parser


@contextmanager
def _tracking(history: History, required: bool = False) -> Iterator[Tracker]:
    """Open the user's account, if they have one, and send what is left from last time."""
    with open_account() if required or is_logged_in() else nullcontext() as account:
        tracker = Tracker(history, account)
        tracker.send()
        yield tracker


def _search(args: argparse.Namespace, history: History) -> int:
    query = " ".join(args.title)
    with default_provider() as provider, _tracking(history) as tracker:
        results = provider.search(query)
        if not results:
            print(f'Nothing found for "{query}".', file=sys.stderr)
            return 1
        choice = choose("Title", [_describe_anime(anime) for anime in results])
        if choice is None:
            return 0
        audio = Audio.DUB if args.dub else Audio.SUB
        session = Session(provider, history, tracker, results[choice], audio, args.quality)
        number = args.episode
        episode = _pick_episode(session) if number is None else session.episode(number)
        _watch(session, episode)
    return 0


def _continue(args: argparse.Namespace, history: History) -> int:
    entries = [entry for entry in history.entries() if not entry.completed]
    if not entries:
        print("Nothing to continue. Start with: anime search <title>")
        return 0
    choice = choose("Continue", [_describe_entry(entry) for entry in entries])
    if choice is None:
        return 0
    entry = entries[choice]
    with default_provider() as provider, _tracking(history) as tracker:
        session = Session(provider, history, tracker, entry.anime, entry.audio, args.quality)
        episode = session.up_next()
        if episode is None:
            print(f"{printable(entry.anime.title)}: nothing left to watch for now.")
        _watch(session, episode)
    return 0


def _new(args: argparse.Namespace, history: History) -> int:
    with _tracking(history, required=True) as tracker, default_provider() as provider:
        titles = combine(history.entries(), tracker.titles())
        followed = [title for title in titles if title.is_followed(date.today())]
        if not followed:
            print("None of the shows you are watching is airing now.")
            return 0
        if args.dub:
            followed = [replace(title, audio=Audio.DUB) for title in followed]
        print(f"Looking for new episodes, shows to check: {len(followed)}")
        found, errors = find_new_episodes(provider, followed)
        for message in dict.fromkeys(str(error) for error in errors):
            print(message, file=sys.stderr)
        if len(errors) == len(followed):
            return 1
        if not found:
            print("No new episodes.")
            return 0
        labels = [_describe_new(title, episodes) for title, episodes in found]
        choice = choose("New episodes", labels, always_ask=True)
        if choice is None:
            return 0
        title, episodes = found[choice]
        session = Session(provider, history, tracker, title.anime, title.audio, args.quality)
        _watch(session, session.episode(episodes[0].number))
    return 0


def _season(args: argparse.Namespace, history: History) -> int:
    offset = {"previous": -1, "next": 1}.get(args.which, 0)
    year, name = season_at(date.today(), offset)
    with connect() as mal:
        titles = mal.season(year, name)
    labels = [_describe_mal_title(title, (year, name)) for title in titles]
    choice = choose(f"{name.capitalize()} {year}", labels)
    if choice is None:
        return 0
    title = titles[choice]
    if title.airing is Airing.UPCOMING:
        print(_describe_upcoming(title))
        return 0
    with default_provider() as provider, _tracking(history) as tracker:
        audio = Audio.DUB if args.dub else Audio.SUB
        session = Session(provider, history, tracker, title.anime, audio, args.quality)
        _watch(session, _pick_episode(session))
    return 0


def _list(args: argparse.Namespace, history: History) -> int:
    state = LISTS[args.which]
    with _tracking(history, required=state is not None) as tracker:
        try:
            listed = tracker.titles()
        except MalError as error:
            if state is not None:
                raise
            print(f"Only showing what was watched here. {error}", file=sys.stderr)
            listed = []
        titles = combine(history.entries(), listed)
        if state is None:
            titles = [title for title in titles if title.is_unfinished]
            labels = [_describe_unfinished(title) for title in titles]
        else:
            titles = [title for title in titles if title.status and title.status.state is state]
            labels = [_describe_mal_title(title.mal) for title in titles]
        if not titles:
            print("This list is empty.")
            return 0
        choice = choose(args.which.capitalize(), labels, always_ask=True)
        if choice is None:
            return 0
        title = titles[choice]
        if title.mal and title.mal.airing is Airing.UPCOMING:
            print(_describe_upcoming(title.mal))
            return 0
        with default_provider() as provider:
            audio = Audio.DUB if args.dub else title.audio
            session = Session(provider, history, tracker, title.anime, audio, args.quality)
            _watch(session, _pick_episode(session))
    return 0


def _history(args: argparse.Namespace, history: History) -> int:
    entries = history.entries()
    if not entries:
        print("Nothing watched yet. Start with: anime search <title>")
    for entry in entries:
        when = datetime.fromtimestamp(entry.last.updated_at)
        print(f"{when:%Y-%m-%d %H:%M}  {_describe_entry(entry)}")
    return 0


def _login(args: argparse.Namespace, history: History) -> int:
    log_in()
    with open_account() as account:
        print(f"Logged in as {printable(account.user_name())}.")
        Tracker(history, account).send()
    return 0


def _logout(args: argparse.Namespace, history: History) -> int:
    log_out()
    print("Logged out. Your history stays on this computer.")
    return 0


def _sync(args: argparse.Namespace, history: History) -> int:
    with open_account() as account:
        if not Tracker(history, account).send():
            return 1
    for anime, _ in history.unsent():
        title = printable(anime.title)
        print(f"{title} has no single entry on MyAnimeList, its progress is only kept here.")
    print("MyAnimeList is up to date.")
    return 0


def _watch(session: Session, episode: Episode | None) -> None:
    """Play an episode, then keep going for as long as the viewer wants."""
    while episode is not None:
        print(session.describe(episode))
        progress = session.play(episode, on_stream=_report_stream)
        if progress is None:
            return
        if not progress.finished:
            print(f"Stopped at {clock(progress.position)}. To go on: anime continue")
            return
        episode = _ask_what_next(session, episode)


def _ask_what_next(session: Session, episode: Episode) -> Episode | None:
    following = session.after(episode.number)
    if following is None:
        return None
    choice = choose("Now", [f"Next: episode {following.label}", "Choose an episode", "Quit"])
    if choice == 0:
        return following
    return _pick_episode(session) if choice == 1 else None


def _pick_episode(session: Session) -> Episode | None:
    progress = session.progress()
    elsewhere = session.listed.watched if session.listed else 0
    labels = [
        _describe_episode(episode, progress.get(episode.number), episode.number <= elsewhere)
        for episode in session.episodes
    ]
    up_next = session.up_next()
    default = len(labels) - 1 if up_next is None else session.episodes.index(up_next)
    choice = choose("Episode", labels, default, header=session.anime.title)
    return None if choice is None else session.episodes[choice]


def _report_stream(stream: Stream) -> None:
    quality = f", {stream.height}p" if stream.height else ""
    print(f"  from {printable(stream.server)}{quality}")


def _describe_anime(anime: Anime, *more: str | None) -> str:
    count = f"{anime.episode_count} ep." if anime.episode_count else None
    year = str(anime.year) if anime.year else None
    details = ", ".join(filter(None, [anime.kind, year, count, *more]))
    return f"{anime.title} ({details})" if details else anime.title


def _describe_mal_title(title: MalTitle, season: tuple[int, str] | None = None) -> str:
    # In the list of a season the year only matters for shows that started in another one.
    anime = replace(title.anime, year=None) if title.start_season == season else title.anime
    when = {Airing.UPCOMING: _premiere(title), Airing.NOW: "airing"}.get(title.airing)
    score = f"score {title.score:.2f}" if title.score else None
    return _describe_anime(anime, when, score)


def _describe_upcoming(title: MalTitle) -> str:
    return f"{printable(title.anime.title)} is not out yet ({_premiere(title)})."


def _premiere(title: MalTitle) -> str:
    return f"starts {title.start_date}" if title.start_date else "no start date yet"


def _describe_unfinished(title: Title) -> str:
    name = printable(title.anime.title)
    hold = ", on hold" if title.status and title.status.state is ListState.ON_HOLD else ""
    if title.last is None:
        return f"{name}, not started{hold}"
    total = f" of {title.episode_count}" if title.episode_count else ""
    return f"{name}, episode {title.last.episode:g}{total}, {_state(title.last)}{hold}"


def _describe_new(title: Title, episodes: Sequence[Episode]) -> str:
    first, last = episodes[0].label, episodes[-1].label
    which = f"episode {first}" if first == last else f"episodes {first} to {last}"
    return f"{printable(title.anime.title)}, {which}"


def _describe_episode(episode: Episode, progress: Progress | None, elsewhere: bool) -> str:
    label = f"{episode.label}  {episode.title}" if episode.title else episode.label
    if progress is not None:
        return f"{label}  [{_state(progress)}]"
    return f"{label}  [watched]" if elsewhere else label


def _describe_entry(entry: Entry) -> str:
    title = printable(entry.anime.title)
    return f"{title}, episode {entry.last.episode:g}, {_state(entry.last)}"


def _state(progress: Progress) -> str:
    return "watched" if progress.finished else f"stopped at {clock(progress.position)}"
