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
from anime_cli.mal import Airing, Details, ListState, ListStatus
from anime_cli.models import Anime, Audio, Episode
from anime_cli.providers import NoSource, NotFound
from anime_cli.session import Session
from anime_cli.text import printable
from anime_cli.tui import background
from anime_cli.tui.about import About
from anime_cli.tui.backend import Access, explain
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
        Binding("J,down,j,pagedown", "scroll_about(1)", "Scroll description down", show=False),
        Binding("K,up,k,pageup", "scroll_about(-1)", "Scroll description up", show=False),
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
        # The episode that the other list did not have, and where the cursor went instead.
        self._left: tuple[float, float | None] | None = None
        self._error: Exception | None = None  # why there are no episodes
        self._details: Details | None = None
        self._describing: background.Job | None = None
        # The episode of this title that plays and with which audio, as the rows were last drawn.
        self._plays: tuple[float, Audio] | None = None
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
        self._describe()
        self._load(self.audio)

    def on_resize(self) -> None:
        self.call_later(self._arrange)  # the classes for the new width are set after this

    def on_descendant_focus(self) -> None:
        # Textual moves the focus a little later than asked, and gives it back by itself when the
        # terminal window is selected again. Neither must leave it on a list that is not shown.
        if self._covered:
            self.set_focus(None)

    def on_browser_selected(self, event: Browser.Selected) -> None:
        self.app.playback.play(self._sessions[self.audio], event.row.value)

    def on_browser_highlighted(self, event: Browser.Highlighted) -> None:
        # A filter that hides every episode moves nothing. Where the cursor turns up after one
        # is not the user's choice either, unless it had a place before.
        if self._left and event.row:
            wanted, instead = self._left
            moved = instead not in (None, event.row.key)
            self._left = None if moved else (wanted, event.row.key)

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        wide, info, empty = (self.has_class(name) for name in ("-wide", "-info", "-empty"))
        match action:
            case "info":
                return not (wide or info or empty)
            case "episodes":
                return info
            case "scroll_about":
                return wide or info or empty
            case "audio":
                # Before the premiere and without a video source neither audio has anything.
                nothing = empty and (self._upcoming() or isinstance(self._error, NoSource))
                if parameters[0] == self.audio or nothing:
                    return False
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

    def action_scroll_about(self, direction: int) -> None:
        self._about.scroll_text(direction)

    def action_audio(self, audio: str) -> None:
        other = Audio(audio)
        if other in self._sessions:
            self._turn_to(other)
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
            self._wanted = None
            if not first:
                self._turn_to(audio)
                return
            self.audio = audio
        if audio is not self.audio:
            self._show()
            return
        self._error = None
        key = None
        if first:
            key = (session.up_next() or session.episodes[-1]).number
        self._show(key)

    def _turn_to(self, audio: Audio) -> None:
        """Show the list of the other audio, with the cursor on the same episode.

        If that list lacks it, the way back finds it again, unless the cursor has been moved.
        """
        wanted = self._left[0] if self._left else self._at()
        self.audio = audio
        self._show(wanted)
        self._left = None if wanted is None or wanted == self._at() else (wanted, self._at())

    def _at(self) -> float | None:
        """The number of the episode under the cursor."""
        row = self._browser.highlighted
        return None if row is None else row.key

    def _load_failed(self, audio: Audio, error: Exception) -> None:
        del self._jobs[audio]
        switching = audio is self._wanted
        if switching:
            self._wanted = None
        if switching or self.audio in self._sessions:  # what is on the screen stays
            severity = "warning" if isinstance(error, NotFound) else "error"
            self.notify(explain(error), severity=severity)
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
            self._browser.show_message(explain(self._error, "Press r to try again."))
        if self._loading():
            self._browser.show_loading()
        empty = session is None and isinstance(self._error, (NotFound, NoSource))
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
        plays = self._what_plays()
        # A change of the audio keeps it: the end of the later viewing stands for both.
        if plays and (not self._plays or plays[0] != self._plays[0]):
            self._before[plays[0]] = progress.get(plays[0])
        self._plays = plays
        return [
            _row(
                episode,
                progress.get(episode.number),
                listed=watched > 0 and episode.number <= watched,
                playing=plays == (episode.number, self.audio),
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
        self._details = self.app.backend.known_details(self.anime)
        if self._details or self.anime.mal_id is None:
            self._about.show(self._details or self.anime)  # nothing to load
            return
        # Given the title, About would ask for itself.
        self._about.show_message("Loading…", loading=self.anime)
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
        self._about.show_message(f"No description. {explain(error, 'Press r to try again.')}")

    # News from the app

    def _titles_changed(self, _: None) -> None:
        wanted = self._details is None and self._describing is None
        if wanted and self.app.backend.access is not Access.NOTHING:
            self._describe()  # there may be a Client ID or a connection by now
        self._show()

    def _what_plays(self) -> tuple[float, Audio] | None:
        playing = self.app.playback.playing
        session = self._sessions.get(self.audio)
        if session is None or playing is None or playing.episode is None:
            return None
        if not same_title(playing.anime, session.anime):
            return None
        return playing.episode.number, playing.audio

    def _playback_changed(self, _: Playing | None) -> None:
        # Published several times a second, the rows only care about which episode is playing.
        if self._what_plays() != self._plays:
            self._show()

    def _episode_ended(self, ended: Ended) -> None:
        session = self._sessions.get(self.audio)
        if session is None or not same_title(ended.anime, session.anime):
            return
        number = ended.episode.number
        on_it = self._at() == number
        self._show()
        progress = ended.progress
        # The old one comes back when a second viewing was too short to be saved.
        if progress is None or not progress.finished or progress == self._before.get(number):
            return
        if self._plays and self._plays[0] == number:
            return  # it has started anew meanwhile, for example with the other audio
        if on_it and (following := session.after(number)):
            self._browser.move_to(following.number)
        elif self._left and self._left[0] == number:
            # The episode to come back to is done, so the one after it is next.
            later = [each.after(number) for each in self._sessions.values()]
            if numbers := [episode.number for episode in later if episode]:
                self._left = (min(numbers), self._left[1])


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
