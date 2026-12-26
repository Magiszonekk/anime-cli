# anime-cli

Watch anime from the terminal, pick up exactly where you stopped and keep your MyAnimeList up to
date.

```console
$ anime search frieren
Frieren: Beyond Journey’s End, episode 1
  from bee Vidstream-1, 1080p
Stopped at 10:04. To go on: anime continue
```

Early development. The commands below work, a full-screen TUI is next.

## Install

On Arch Linux:

```sh
sudo pacman -S --needed git mpv fzf python-pipx
pipx install git+https://github.com/Magiszonekk/anime-cli
```

If the shell cannot find `anime` afterwards, run `pipx ensurepath` and open a new terminal.
To update, run `pipx reinstall anime-cli`.

Elsewhere you need Python 3.12 or newer, [mpv](https://mpv.io),
[fzf](https://github.com/junegunn/fzf) and [pipx](https://pipx.pypa.io), but only Arch has been
tested. The `anime-cli` package on PyPI is a different project.

## Usage

| Command | What it does |
| --- | --- |
| `anime search <title>` | find a title, choose an episode and watch it |
| `anime continue` | go back to where you stopped, or on to the next episode |
| `anime season` | see what airs this season, or in the `previous` or `next` one |
| `anime new` | new episodes of the shows you are watching |
| `anime list` | your unfinished titles, or `planned`, `completed` or `dropped` ones |
| `anime history` | show what you watched recently |
| `anime login` | connect your MyAnimeList account, `anime logout` disconnects it |
| `anime sync` | send progress that MyAnimeList does not have yet |

- `-q 720` sets the highest quality to use if there is a choice.
- `-e 12` plays an episode without showing the episode menu (`search`).
- `--dub` plays English audio instead of Japanese with subtitles. `continue` remembers the choice.

If a stream does not open or breaks off, the next one takes over at the same position. An episode
counts as watched after 85% of its length. The history stays on your computer, in
`~/.local/share/anime-cli/history.db`.

### Subtitles

Subtitles are in English by default. To get another language when the title has it, list it in
`~/.config/mpv/mpv.conf`:

```
slang=pl,en
```

While watching, `j` switches between the loaded subtitles and `v` hides them.

## MyAnimeList

Searching, watching and the history work without it. For the rest you need your own Client ID,
because the rules of MyAnimeList do not allow sharing one:

1. Create an application at <https://myanimelist.net/apiconfig>.
2. Set App Type to `other` and App Redirect URL to `http://localhost:8765/callback`.
3. Paste its Client ID when anime-cli asks for it.

That is enough for `anime season`. To track what you watch, run `anime login` and allow access in
the browser. If the browser is on another computer, copy the address it ends up at and paste it
into the terminal.

From then on every finished episode raises the count on your list. The title moves to "watching",
and to "completed" after its last episode. The count never goes down and nothing else is changed.
While MyAnimeList cannot be reached, progress waits on your computer and is sent later. Episodes
you mark there yourself count here too, `anime continue` goes on after them.

The login is kept in `~/.local/share/anime-cli/mal-token.json`, which only you can read. It runs
out when you do not use it for a month.

## Where the videos come from

They are streamed from miruro.cx, a site this project has no ties to. anime-cli hosts nothing.
When the site changes, playback can break until the module for it is updated.

## Planned

- A full-screen TUI next to the plain commands
- Skipping openings, downloads, recommendations
- An AUR package

Design notes (in Polish): [docs/koncept.md](docs/koncept.md)

## Development

```sh
uv sync
uv run pytest           # the player tests need mpv and ffmpeg, without them they are skipped
uv run pytest -m live   # talks to the real sites, some tests need MAL_CLIENT_ID
```

## License

MIT
