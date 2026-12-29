"""The ``anime`` command."""

import argparse
import signal
import sys
from collections.abc import Iterator, Sequence
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from datetime import date, datetime
from typing import TextIO

from anime_cli import __version__
from anime_cli.credentials import client_id_path, connect
from anime_cli.describe import (
    describe_entry,
    describe_episode,
    describe_new,
    describe_title,
    describe_unfinished,
    describe_upcoming,
    season_name,
)
from anime_cli.history import History, HistoryError
from anime_cli.library import Title, combine, find_new_episodes
from anime_cli.login import is_logged_in, log_in, log_out, open_account
from anime_cli.mal import (
    TIMEOUT,
    Airing,
    InvalidClientId,
    ListState,
    LoginRequired,
    MalError,
    season_at,
)
from anime_cli.menu import MenuError, choose
from anime_cli.models import Audio, Episode, Stream
from anime_cli.player import PlayerError
from anime_cli.providers import Provider, ProviderError, default_provider, installed_source
from anime_cli.session import Session, TitleNotFound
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

# The first keys to know, for the help. The interface itself shows all of them.
KEYS = """\
1 to 5, tab  change the tab
enter        open a title, play an episode
?            show all keys
q            quit"""

# Seconds that MyAnimeList gets for an answer when somebody is waiting to watch.
QUICK_TIMEOUT = 4.0


def main(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if args.version:
        print(_versions())
        return 0
    if args.run is None:
        if not (_is_terminal(sys.stdin) and _is_terminal(sys.stdout)):
            parser.print_help()
            return 0
        args.run = _interface
    try:
        with _ended_by_signals(), History() as history:
            return args.run(args, history)
    except InvalidClientId as error:
        hint = f"To enter another one, delete {client_id_path()}"
        print(f"anime: {error} {hint}", file=sys.stderr)
        return 1
    except (HistoryError, MalError, MenuError, PlayerError, ProviderError) as error:
        print(f"anime: {_explain(error)}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


@contextmanager
def _ended_by_signals() -> Iterator[None]:
    """Let SIGTERM, and the SIGHUP of a closed terminal window, end the program like Ctrl+C.

    By itself Python ends at once then, without saving a position or a renewed login.
    """
    replaced: dict[int, signal.Handlers] = {}

    def leave(number: int, frame: object) -> None:
        # Only once, and none is let through any more: a closed window can send two, and the
        # second one would interrupt the saving that the first one has started.
        for each in replaced:
            signal.signal(each, signal.SIG_IGN)
        replaced.clear()
        sys.exit(128 + number)

    for number in (signal.SIGHUP, signal.SIGTERM):
        if signal.getsignal(number) == signal.SIG_DFL:  # nohup has set another one
            replaced[number] = signal.signal(number, leave)
    try:
        yield
    finally:
        for number, handler in replaced.items():
            signal.signal(number, handler)


def _explain(error: Exception) -> str:
    """What is wrong, and which command helps where one does."""
    if isinstance(error, LoginRequired):
        if error.expired:
            return f"{str(error).removesuffix('.')}: anime login"
        return f"{error} Log in: anime login"
    if isinstance(error, TitleNotFound):
        return f"{error} To look for it yourself: anime search <title>"
    return str(error)


def _versions() -> str:
    """The program and its video source, whoever reports a problem has to name both."""
    lines = [f"anime-cli {__version__}"]
    if source := installed_source():
        lines.append(f"{source.dist.name} {source.dist.version}")
    return "\n".join(lines)


def height(text: str) -> int:
    return int(text.removesuffix("p"))


def _is_terminal(stream: TextIO | None) -> bool:
    return stream is not None and stream.isatty()


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="anime",
        usage="anime                open the full-screen interface\n"
        "       anime <command> ...  do one thing and return to the shell",
        description="Watch anime from the terminal.",
        formatter_class=argparse.RawDescriptionHelpFormatter,  # keeps the lines of KEYS
    )
    parser.add_argument(
        "--version", action="store_true", help="show the version, also of the video source"
    )
    parser.set_defaults(run=None)
    # Without prog the help of every command would begin with the whole usage from above.
    commands = parser.add_subparsers(title="commands", metavar="<command>", prog="anime")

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

    parser.add_argument_group("keys in the interface", KEYS)
    return parser


@contextmanager
def _tracking(
    history: History, required: bool = False, told: set[str] | None = None
) -> Iterator[Tracker]:
    """Open the user's account, if they have one, and send what is left from last time.

    A command that requires the account is about the list and waits for it as usual. Any other
    one is about watching. What the tracker says is wrong is added to ``told``.
    """

    def describe(error: MalError) -> str:
        reason = _explain(error)
        if told is not None:
            told.add(reason)
        return reason

    timeout = TIMEOUT if required else QUICK_TIMEOUT
    with open_account(timeout=timeout) if required or is_logged_in() else nullcontext() as account:
        tracker = Tracker(history, account, describe=describe)
        tracker.send()
        yield tracker


def _video_source() -> Provider:
    """Open the source, or raise NoSource at once and not only with the first request."""
    provider = default_provider()
    if provider.name == "none":  # what default_provider() returns when there is no source
        provider.search("")
    return provider


def _interface(args: argparse.Namespace, history: History) -> int:
    from anime_cli.tui.app import run  # Textual is slow to import, the commands do without it

    return run(history)


def _search(args: argparse.Namespace, history: History) -> int:
    query = " ".join(args.title)
    with default_provider() as provider, _tracking(history) as tracker:
        results = provider.search(query)
        if not results:
            print(f'Nothing found for "{query}".', file=sys.stderr)
            return 1
        choice = choose("Title", [describe_title(anime) for anime in results])
        if choice is None:
            return 0
        audio = Audio.DUB if args.dub else Audio.SUB
        session = Session(provider, history, tracker, results[choice], audio, args.quality)
        number = args.episode
        episode = _pick_episode(session) if number is None else session.episode(number)
        _watch(session, episode)
    return 0


def _continue(args: argparse.Namespace, history: History) -> int:
    told: set[str] = set()
    with _tracking(history, told=told) as tracker:
        titles = _unfinished(history, tracker, told)
        if not titles:
            print("Nothing to continue. Start with: anime search <title>")
            return 0
        choice = choose("Continue", [describe_unfinished(title) for title in titles])
        if choice is None:
            return 0
        title = titles[choice]
        # What was watched here can be played, whatever MyAnimeList says about its airing.
        if title.here is None and title.mal and title.mal.airing is Airing.UPCOMING:
            print(describe_upcoming(title.mal))
            return 0
        with default_provider() as provider:
            session = Session(provider, history, tracker, title.anime, title.audio, args.quality)
            episode = session.up_next()
            if episode is None:
                print(f"{printable(title.anime.title)}: nothing left to watch for now.")
            _watch(session, episode)
    return 0


def _new(args: argparse.Namespace, history: History) -> int:
    with _video_source() as provider, _tracking(history, required=True) as tracker:
        titles = combine(history.entries(), tracker.titles())
        followed = [title for title in titles if title.is_followed(date.today())]
        if not followed:
            print("None of the shows you are watching is airing now.")
            return 0
        if args.dub:
            followed = [replace(title, audio=Audio.DUB) for title in followed]
        print(f"Looking for new episodes, shows to check: {len(followed)}")
        found, errors = find_new_episodes(provider, followed)
        for message in dict.fromkeys(map(_explain, errors)):
            print(message, file=sys.stderr)
        if len(errors) == len(followed):
            return 1
        if not found:
            print("No new episodes.")
            return 0
        labels = [describe_new(title, episodes) for title, episodes in found]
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
    labels = [describe_title(title, (year, name)) for title in titles]
    choice = choose(season_name(year, name), labels)
    if choice is None:
        return 0
    title = titles[choice]
    if title.airing is Airing.UPCOMING:
        print(describe_upcoming(title))
        return 0
    with default_provider() as provider, _tracking(history) as tracker:
        audio = Audio.DUB if args.dub else Audio.SUB
        session = Session(provider, history, tracker, title.anime, audio, args.quality)
        _watch(session, _pick_episode(session))
    return 0


def _list(args: argparse.Namespace, history: History) -> int:
    state = LISTS[args.which]
    told: set[str] = set()
    with _tracking(history, required=state is not None, told=told) as tracker:
        if state is None:
            titles = _unfinished(history, tracker, told)
            labels = [describe_unfinished(title) for title in titles]
        else:
            titles = combine(history.entries(), tracker.titles())
            titles = [title for title in titles if title.status and title.status.state is state]
            labels = [describe_title(title.mal) for title in titles]
        if not titles:
            print("This list is empty.")
            return 0
        choice = choose(args.which.capitalize(), labels, always_ask=True)
        if choice is None:
            return 0
        title = titles[choice]
        if title.mal and title.mal.airing is Airing.UPCOMING:
            print(describe_upcoming(title.mal))
            return 0
        with default_provider() as provider:
            audio = Audio.DUB if args.dub else title.audio
            session = Session(provider, history, tracker, title.anime, audio, args.quality)
            _watch(session, _pick_episode(session))
    return 0


def _unfinished(history: History, tracker: Tracker, told: set[str]) -> list[Title]:
    """Return what `continue` and `list` offer, from the history and the list together.

    When the list cannot be fetched, the history has to do.
    """
    try:
        listed = tracker.titles()
    except MalError as error:
        reason = _explain(error)
        note = "" if reason in told else f" {reason}"  # else sending has just said it
        print(f"Only showing what was watched here.{note}", file=sys.stderr)
        listed = []
    return [title for title in combine(history.entries(), listed) if title.is_unfinished]


def _history(args: argparse.Namespace, history: History) -> int:
    entries = history.entries()
    if not entries:
        print("Nothing watched yet. Start with: anime search <title>")
    for entry in entries:
        when = datetime.fromtimestamp(entry.last.updated_at)
        print(f"{when:%Y-%m-%d %H:%M}  {describe_entry(entry)}")
    return 0


def _login(args: argparse.Namespace, history: History) -> int:
    log_in()
    with open_account() as account:
        print(f"Logged in as {printable(account.user_name())}.")
        Tracker(history, account, describe=_explain).send()
    return 0


def _logout(args: argparse.Namespace, history: History) -> int:
    try:
        log_out()
    except OSError as error:
        print(f"anime: Could not log out: {error}.", file=sys.stderr)
        return 1
    print("Logged out. Your history stays on this computer.")
    return 0


def _sync(args: argparse.Namespace, history: History) -> int:
    with open_account() as account:
        if not Tracker(history, account, describe=_explain).send():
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
        describe_episode(episode, progress.get(episode.number), episode.number <= elsewhere)
        for episode in session.episodes
    ]
    up_next = session.up_next()
    default = len(labels) - 1 if up_next is None else session.episodes.index(up_next)
    choice = choose("Episode", labels, default, header=session.anime.title)
    return None if choice is None else session.episodes[choice]


def _report_stream(stream: Stream) -> None:
    quality = f", {stream.height}p" if stream.height else ""
    print(f"  from {printable(stream.server)}{quality}")
