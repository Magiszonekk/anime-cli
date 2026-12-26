# anime-cli

Watch anime from the terminal and pick up exactly where you stopped.

```console
$ anime search frieren
Frieren: Beyond Journey’s End, episode 1
  from bee Vidstream-1, 1080p
Stopped at 10:04. To go on: anime continue
```

Early development. Playback and history already work, MyAnimeList sync, seasonal lists and a
full-screen TUI are planned.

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
| `anime history` | show what you watched recently |

- `-q 720` sets the highest quality to use if there is a choice (`search` and `continue`).
- `-e 12` plays an episode without showing the episode menu (`search`).
- `--dub` plays English audio instead of Japanese with subtitles (`search`). `continue` remembers
  the choice.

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

## Where the videos come from

They are streamed from miruro.cx, a site this project has no ties to. anime-cli hosts nothing.
When the site changes, playback can break until the module for it is updated.

## Planned

- MyAnimeList sync, including progress made offline
- Lists: unfinished, new episodes, seasonal
- A full-screen TUI next to the plain commands
- An AUR package

Design notes (in Polish): [docs/koncept.md](docs/koncept.md)

## Development

```sh
uv sync
uv run pytest           # the player tests need mpv and ffmpeg, without them they are skipped
uv run pytest -m live   # talks to the real site
```

## License

MIT
