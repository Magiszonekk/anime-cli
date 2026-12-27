"""The screen of one title with its episodes."""

from functools import partial
from typing import TYPE_CHECKING

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import Screen
from textual.widgets import Footer, Static

from anime_cli.describe import describe_upcoming, facts, out_of, viewing
from anime_cli.history import Progress
from anime_cli.mal import Airing, Details, InvalidClientId, ListState, ListStatus
from anime_cli.models import Anime, Audio, Episode
from anime_cli.providers import NotFound
from anime_cli.session import Session
from anime_cli.text import printable
from anime_cli.tui import background
from anime_cli.tui.about import About
from anime_cli.tui.backend import Access
from anime_cli.tui.browser import Browser, Row, Tone
from anime_cli.tui.playback import Ended, PlaybackBar, Playing, same_title

if TYPE_CHECKING:
    from anime_cli.tui.app import AnimeApp

# The states of a MyAnimeList list in plain words.
_STATES = {
    ListState.WATCHING: "watching",
    ListState.COMPLETED: "completed",
    ListState.ON_HOLD: "on hold",
    ListState.DROPPED: "dropped",
    ListState.PLANNED: "planned",
}


class TitleScreen(Screen[None]):
    """The episodes of a title with how far they were watched, and its description.

    Two classes change what is shown. With -info the description is there instead of the
    episodes, which only a narrow screen needs. With -empty there are no episodes to show.
    """

    app: "AnimeApp"
    AUTO_FOCUS = ""  # Textual would also focus the list while it is not shown
    BINDINGS = [
        # Of two bindings for one key, check_action leaves the one that applies.
        Binding("d", "audio('dub')", "Dub"),
        Binding("d", "audio('sub')", "Subtitles"),
        Binding("i", "info", "Info"),
        Binding("i", "episodes", "Episodes"),
        Binding("escape", "back", "Back"),
        Binding("r", "reload", "Refresh", show=False),
        # The arrows and j and k belong to the list, so they only get here when it is hidden.
        # The action is not called scroll_..., the window under ? would leave it out then.
        Binding("J,down,j,pagedown", "about(1)", "Scroll description down", show=False),
        Binding("K,up,k,pageup", "about(-1)", "Scroll description up", show=False),
    ]
    DEFAULT_CSS = """
    TitleScreen {
        #header {
            height: auto;
            padding: 0 1;
            border-bottom: solid $foreground 30%;
            &:ansi { border-bottom: solid $foreground; }

            & > Horizontal { height: 1; }
            Static { text-wrap: nowrap; text-overflow: ellipsis; }
        }
        #name, #facts { width: 1fr; }
        #listed, #audio { width: auto; margin-left: 2; }
        #name { text-style: bold; }
        #facts {
            color: $text-muted;
            &:ansi { color: $foreground; text-style: dim; }
        }
        #audio { color: $text-accent; }
        #why { display: none; height: auto; padding: 0 1; margin-bottom: 1; }
        #about {
            width: 40%;
            max-width: 72;
            padding-left: 1;
            scrollbar-size-vertical: 1;
            border-left: solid $foreground 30%;
            &:ansi { border-left: solid $foreground; }
        }

        &.-narrow #about { display: none; }
        &.-narrow.-info {
            #episodes { display: none; }
            #about { display: block; width: 1fr; max-width: 100%; border-left: none; }
        }
        &.-empty {
            #why { display: block; }
            #episodes { display: none; }
            #about { display: block; width: 1fr; max-width: 100%; border-left: none; }
        }
    }
    """

    def __init__(self, anime: Anime, audio: Audio = Audio.SUB) -> None:
        super().__init__()
        self.anime = anime
        self.audio = audio  # of the episodes that are shown
        self._sessions: dict[Audio, Session] = {}
        self._jobs: dict[Audio, background.Job] = {}  # loading episodes
        self._wanted: Audio | None = None  # being loaded in order to switch to it
        self._error: Exception | None = None  # why there are no episodes
        self._details: Details | None = None
        self._describing: background.Job | None = None
        self._marked: float | None = None  # the episode whose row says "playing"
        self._before: dict[float, Progress | None] = {}  # what each had when it began to play
        self._covered = False  # whether something is shown instead of the list
        # Kept here, because news can still arrive while the screen is being closed.
        self._listed = Static(id="listed", markup=False)
        self._facts = Static(id="facts", markup=False)
        self._dub = Static(id="audio", markup=False)
        self._why = Static(id="why", markup=False)
        self._browser = Browser(enter="Play", id="episodes")
        self._about = About(heading=False, id="about")

    def compose(self) -> ComposeResult:
        with Vertical(id="header"):
            with Horizontal():
                yield Static(printable(self.anime.title), id="name", markup=False)
                yield self._listed
            with Horizontal():
                yield self._facts
                yield self._dub
        yield self._why
        with Horizontal():
            yield self._browser
            yield self._about
        yield PlaybackBar()
        yield Footer()

    def on_mount(self) -> None:
        self.app.titles_changed.subscribe(self, self._titles_changed)
        self.app.playback.changed.subscribe(self, self._playback_changed)
        self.app.playback.ended.subscribe(self, self._episode_ended)
        self._browser.focus()
        self._load(self.audio)
        self._describe()

    def on_resize(self) -> None:
        self.call_later(self._arrange)  # the classes for the new width are set after this

    def on_descendant_focus(self) -> None:
        # Textual moves the focus a little later than asked, and gives it back by itself when the
        # terminal window is selected again. Neither must leave it on a list that is not shown.
        if self._covered:
            self.set_focus(None)

    def on_browser_selected(self, event: Browser.Selected) -> None:
        self.app.playback.play(self._sessions[self.audio], event.row.value)

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        wide, info, empty = (self.has_class(name) for name in ("-wide", "-info", "-empty"))
        match action:
            case "info":
                return not (wide or info or empty)
            case "episodes":
                return info and not empty
            case "about":
                return wide or info or empty
            case "audio":
                if parameters[0] == self.audio or (empty and self._upcoming()):
                    return False  # before the premiere neither audio has anything
                # Grey while a switch is under way, and until the first load has ended.
                ready = self._wanted is None and (self._sessions or self._error)
                return True if ready else None
        return True

    def action_back(self) -> None:
        if self.has_class("-info"):
            self.action_episodes()
        else:
            self.dismiss()

    def action_info(self) -> None:
        self.add_class("-info")
        self._arrange()

    def action_episodes(self) -> None:
        self.remove_class("-info")
        self._arrange()

    def action_about(self, direction: int) -> None:
        self._about.scroll_text(direction)

    def action_audio(self, audio: str) -> None:
        other = Audio(audio)
        if other in self._sessions:
            self.audio = other
            self._show()
            return
        self._wanted = other
        if other in self._jobs:  # still being reloaded since it was left
            self._show()
        else:
            self._load(other)

    def action_reload(self) -> None:
        if self._details is None and self._describing is None:
            self._describe()
        if self.audio not in self._jobs:
            self._load(self.audio)

    # Episodes

    def _load(self, audio: Audio) -> None:
        session = self._sessions.get(self.audio)
        anime = session.anime if session else self.anime  # by the site's own id, if known
        work = partial(self.app.backend.open, anime, audio, self.app.settings.max_height)
        done, failed = partial(self._loaded, audio), partial(self._load_failed, audio)
        self._jobs[audio] = background.run(self, work, done, failed)
        self._show()

    def _loaded(self, audio: Audio, session: Session) -> None:
        del self._jobs[audio]
        first = self.audio not in self._sessions  # no rows yet, so the cursor has no place
        self._sessions[audio] = session
        if audio is self._wanted:
            self.audio, self._wanted = audio, None
        if audio is not self.audio:
            self._show()
            return
        self._error = None
        key = None
        if first:
            key = (session.up_next() or session.episodes[-1]).number
        self._show(key)

    def _load_failed(self, audio: Audio, error: Exception) -> None:
        del self._jobs[audio]
        switching = audio is self._wanted
        if switching:
            self._wanted = None
        if switching or self.audio in self._sessions:  # what is on the screen stays
            severity = "warning" if isinstance(error, NotFound) else "error"
            self.notify(str(error), severity=severity)
        elif audio is self.audio:
            self._error = error
        self._show()

    def _show(self, key: float | None = None) -> None:
        """Bring the header and the list up to date. A key puts the cursor on that episode."""
        status, count = self._on_list()
        self._show_header(status, count)
        session = self._sessions.get(self.audio)
        if session is not None:
            self._browser.show_rows(self._rows(session, status), key)
        elif self._error is not None:
            self._browser.show_message(_followed(self._error, "Press r to try again."))
        if self._loading():
            self._browser.show_loading()
        empty = session is None and isinstance(self._error, NotFound)
        self.set_class(empty, "-empty")
        if empty:
            self._why.update(self._why_empty())
        self._arrange()

    def _loading(self) -> bool:
        """Whether what is shown, or about to be, is being loaded."""
        return self.audio in self._jobs or self._wanted is not None

    def _rows(self, session: Session, status: ListStatus | None) -> list[Row]:
        progress = session.progress()
        watched = status.watched if status else 0
        marked = self._playing_episode()
        if marked is not None and marked != self._marked:
            self._before[marked] = progress.get(marked)
        self._marked = marked
        return [
            _row(
                episode,
                progress.get(episode.number),
                listed=watched > 0 and episode.number <= watched,
                playing=episode.number == self._marked,
            )
            for episode in session.episodes
        ]

    def _upcoming(self) -> bool:
        return self._details is not None and self._details.title.airing is Airing.UPCOMING

    def _why_empty(self) -> str:
        if self._loading():
            return "Loading…"
        if self._upcoming():
            return describe_upcoming(self._details.title)
        return printable(str(self._error))

    def _arrange(self) -> None:
        """Make the focus and the footer suit what is shown now."""
        if self.has_class("-wide") or self.has_class("-empty"):
            self.remove_class("-info")  # the description is there without it
        covered = self.has_class("-info") or self.has_class("-empty")
        if covered:
            self.set_focus(None)
        elif self._covered:
            # Only now. At other times the focus is missing because the terminal window is not
            # selected, and Textual puts it back where it was, maybe into the filter.
            self._browser.focus()
        self._covered = covered
        self.refresh_bindings()

    # The header and the description

    def _show_header(self, status: ListStatus | None, count: int | None) -> None:
        self._facts.update(facts(self._details.title if self._details else self.anime))
        self._listed.update(_on_the_list(status, count) if status else "")
        self._dub.update("English dub" if self.audio is Audio.DUB else "")

    def _on_list(self) -> tuple[ListStatus | None, int | None]:
        """What the user's list says about this title, and how many episodes the title has."""
        session = self._sessions.get(self.audio)
        names = [self.anime, session.anime] if session else [self.anime]
        found = next(
            (
                title
                for title in self.app.backend.titles()
                if title.status and any(same_title(title.anime, anime) for anime in names)
            ),
            None,
        )
        # The list was also asked about this title when it was opened, the later answer counts.
        answers = [found and found.status, session and session.listed]
        status = max(filter(None, answers), key=lambda each: each.updated_at, default=None)
        return status, found.episode_count if found else names[-1].episode_count

    def _describe(self) -> None:
        """Load the description, for About and for the score in the header."""
        if self.anime.mal_id is None:
            self._about.show(self.anime)  # there is nothing to load, About says why
            return
        self._about.show_message("Loading…")  # given the title, it would ask for itself
        self._describing = background.run(
            self,
            partial(self.app.backend.details, self.anime),
            self._described,
            self._describe_failed,
        )

    def _described(self, details: Details | None) -> None:
        self._describing = None
        self._details = details
        self._about.show(details or self.anime)  # given only the title, it says what is missing
        self._show()

    def _describe_failed(self, error: Exception) -> None:
        self._describing = None
        refused = isinstance(error, InvalidClientId)
        hint = "Press a to enter another one." if refused else "Press r to try again."
        self._about.show_message(_followed(error, hint))

    # News from the app

    def _titles_changed(self, _: None) -> None:
        wanted = self._details is None and self._describing is None
        if wanted and self.app.backend.access is not Access.NOTHING:
            self._describe()  # there may be a Client ID or a connection by now
        self._show()

    def _playing_episode(self) -> float | None:
        playing = self.app.playback.playing
        session = self._sessions.get(self.audio)
        if session is None or playing is None or playing.episode is None:
            return None
        return playing.episode.number if same_title(playing.anime, session.anime) else None

    def _playback_changed(self, _: Playing | None) -> None:
        # Published several times a second, the rows only care about which episode is playing.
        if self._playing_episode() != self._marked:
            self._show()

    def _episode_ended(self, ended: Ended) -> None:
        session = self._sessions.get(self.audio)
        if session is None or not same_title(ended.anime, session.anime):
            return
        number = ended.episode.number
        row = self._browser.highlighted
        on_it = row is not None and row.key == number
        self._show()
        progress = ended.progress
        # The old one comes back when a second viewing was too short to be saved.
        if progress is None or not progress.finished or progress == self._before.get(number):
            return
        following = session.after(number)
        # Not when it has started anew meanwhile, for example with the other audio.
        if on_it and following and self._marked != number:
            self._browser.move_to(following.number)
        if self.app.backend.access is Access.ACCOUNT and session.anime.mal_id is not None:
            self.app.load_list()  # for the new count, the app does not fetch it by itself


def _row(episode: Episode, progress: Progress | None, *, listed: bool, playing: bool) -> Row:
    """``listed`` says that the MyAnimeList list counts the episode as watched."""
    if playing:
        state, tone = "playing", Tone.ACCENT
    elif progress:
        state, tone = viewing(progress), Tone.DIM if progress.finished else Tone.ACCENT
    elif listed:
        state, tone = "watched", Tone.DIM
    else:
        state, tone = "", Tone.NORMAL
    title = episode.title or ""
    return Row(episode.number, title, lead=episode.label, cells=(state,), tone=tone, value=episode)


def _on_the_list(status: ListStatus, count: int | None) -> str:
    """Return "watching, 5 of 28", or "planned"."""
    state = "rewatching" if status.is_rewatching else _STATES[status.state]
    if status.state is ListState.PLANNED and not status.watched:
        return state
    return f"{state}, {out_of(status.watched, count)}"


def _followed(error: Exception, advice: str) -> str:
    """The message of an error as a sentence, followed by what to do about it."""
    message = printable(str(error))
    end = "" if message.endswith((".", "!", "?")) else "."
    return f"{message}{end} {advice}"
