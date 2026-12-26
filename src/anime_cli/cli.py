"""The ``anime`` command."""

import argparse
import sys
from collections.abc import Sequence
from datetime import datetime

from anime_cli import __version__
from anime_cli.history import Entry, History, HistoryError, Progress
from anime_cli.menu import MenuError, choose
from anime_cli.models import Anime, Audio, Episode, Stream
from anime_cli.player import PlayerError
from anime_cli.providers import ProviderError, default_provider
from anime_cli.session import Session
from anime_cli.text import clock, printable


def main(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if args.run is None:
        parser.print_help()
        return 0
    try:
        with History() as history:
            return args.run(args, history)
    except (HistoryError, MenuError, PlayerError, ProviderError) as error:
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

    search = commands.add_parser("search", parents=[playback], help="find a title and watch it")
    search.add_argument("title", nargs="+")
    search.add_argument(
        "-e", "--episode", type=float, metavar="NUMBER", help="play this episode, skip the menu"
    )
    search.add_argument(
        "--dub", action="store_true", help="English audio instead of Japanese with subtitles"
    )
    search.set_defaults(run=_search)

    resume = commands.add_parser(
        "continue", parents=[playback], help="go back to where you stopped"
    )
    resume.set_defaults(run=_continue)

    history = commands.add_parser("history", help="show what you watched recently")
    history.set_defaults(run=_history)
    return parser


def _search(args: argparse.Namespace, history: History) -> int:
    query = " ".join(args.title)
    with default_provider() as provider:
        results = provider.search(query)
        if not results:
            print(f'Nothing found for "{query}".', file=sys.stderr)
            return 1
        choice = choose("Title", [_describe_anime(anime) for anime in results])
        if choice is None:
            return 0
        audio = Audio.DUB if args.dub else Audio.SUB
        session = Session(provider, history, results[choice], audio, args.quality)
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
    with default_provider() as provider:
        session = Session(provider, history, entry.anime, entry.audio, args.quality)
        episode = session.up_next()
        if episode is None:
            title = printable(entry.anime.title)
            print(f"{title}: nothing after episode {entry.last.episode:g} yet.")
        _watch(session, episode)
    return 0


def _history(args: argparse.Namespace, history: History) -> int:
    entries = history.entries()
    if not entries:
        print("Nothing watched yet. Start with: anime search <title>")
    for entry in entries:
        when = datetime.fromtimestamp(entry.last.updated_at)
        print(f"{when:%Y-%m-%d %H:%M}  {_describe_entry(entry)}")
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
    up_next = session.up_next()
    labels = [
        _describe_episode(episode, progress.get(episode.number)) for episode in session.episodes
    ]
    default = len(labels) - 1 if up_next is None else session.episodes.index(up_next)
    choice = choose("Episode", labels, default, header=session.anime.title)
    return None if choice is None else session.episodes[choice]


def _report_stream(stream: Stream) -> None:
    quality = f", {stream.height}p" if stream.height else ""
    print(f"  from {printable(stream.server)}{quality}")


def _describe_anime(anime: Anime) -> str:
    count = f"{anime.episode_count} ep." if anime.episode_count else None
    year = str(anime.year) if anime.year else None
    details = ", ".join(filter(None, [anime.kind, year, count]))
    return f"{anime.title} ({details})" if details else anime.title


def _describe_episode(episode: Episode, progress: Progress | None) -> str:
    label = f"{episode.label}  {episode.title}" if episode.title else episode.label
    return label if progress is None else f"{label}  [{_state(progress)}]"


def _describe_entry(entry: Entry) -> str:
    title = printable(entry.anime.title)
    return f"{title}, episode {entry.last.episode:g}, {_state(entry.last)}"


def _state(progress: Progress) -> str:
    return "watched" if progress.finished else f"stopped at {clock(progress.position)}"
