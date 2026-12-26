"""What the screens need from the rest of the program. Nothing in here knows about Textual."""

from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum, auto

from anime_cli.history import History
from anime_cli.library import Title
from anime_cli.mal import Details, MalTitle
from anime_cli.models import Anime, Audio, Episode
from anime_cli.providers import Provider
from anime_cli.session import Session


class Access(Enum):
    """How much of MyAnimeList can be used."""

    NOTHING = auto()  # there is no Client ID yet
    PUBLIC = auto()  # seasons and descriptions
    ACCOUNT = auto()  # also the user's own list


@dataclass(frozen=True, slots=True)
class NewEpisodes:
    found: list[tuple[Title, list[Episode]]]  # the episodes past the user's count, never empty
    unchecked: list[str]  # why some titles could not be checked, each reason once


class Backend:
    """Loads and remembers what the screens show. Can be used from several threads at once.

    Methods that block use the network, so the interface has to call them outside its own thread.
    They raise MalError and ProviderError, with messages that can be shown to the user.
    """

    def __init__(self, history: History, provider: Provider, report: Callable[[str], None]) -> None:
        """``report`` gets news about MyAnimeList for the user and can be called from any thread."""
        raise NotImplementedError

    @property
    def access(self) -> Access:
        """What can be used now. A login that MyAnimeList no longer accepts does not count."""
        raise NotImplementedError

    @property
    def user_name(self) -> str | None:
        """The name of the account, None until load_list() has run."""
        raise NotImplementedError

    def reconnect(self) -> None:
        """Start using the Client ID and the login that are saved now, after one has changed."""
        raise NotImplementedError

    def titles(self) -> list[Title]:
        """Return the user's titles, the latest activity first. Does not block.

        They come from the local history and, after load_list(), from MyAnimeList.
        """
        raise NotImplementedError

    def load_list(self) -> None:
        """Send progress that is still unsent, then fetch the user's list again. Blocks.

        Does nothing without an account.
        """
        raise NotImplementedError

    def new_episodes(self) -> NewEpisodes:
        """Look for new episodes of the shows the user is watching. Blocks. Needs an account."""
        raise NotImplementedError

    def season(self, year: int, name: str, refresh: bool = False) -> list[MalTitle]:
        """Return the shows of a season. Blocks, unless it is already loaded. Needs a Client ID."""
        raise NotImplementedError

    def search(self, query: str) -> list[Anime]:
        """Search the video site. Blocks."""
        raise NotImplementedError

    def details(self, anime: Anime) -> Details | None:
        """Return what MyAnimeList says about a title. Blocks, unless it is already loaded.

        None means that there is nothing to ask for: no Client ID, or a title without a MAL id.
        """
        raise NotImplementedError

    def open(self, anime: Anime, audio: Audio, max_height: int | None = None) -> Session:
        """Find a title on the video site and load its episodes. Blocks."""
        raise NotImplementedError

    def close(self) -> None:
        """Release network connections."""
        raise NotImplementedError
