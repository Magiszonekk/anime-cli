# anime-cli

Watch anime from the terminal, pick up exactly where you stopped and keep your MyAnimeList up to
date. There is a full-screen interface, and plain commands next to it.

```
 1 Unfinished   2 New   3 Season   4 Lists   5 Search                    tester
─━━━━━━━━━━━━───────────────────────────────────────────────────────────────────
 ▌ Frieren: Beyond Journey’s End                            1 of 28   playing
   One Piece                                                   1178   watched
   Steel Ball Run: JoJo's Bizarre Adventure                       1   watched
   The Apothecary Diaries Season 3                          8 of 12   watched

 ▶ Frieren: Beyond Journey’s End, episode 2   0:06 / 26:00   ──────────────────
enter Open / Filter p Play r Refresh x Stop a Account ? Keys
```

Early development.

## Install

anime-cli comes without a source for videos. Sources are [add-ons](#video-sources), and each of them
brings anime-cli along. To watch something, install an add-on, its README has the command. What
follows installs anime-cli by itself, for seasons, descriptions, your lists and your history.

What the program keeps and sends is said in its [privacy policy](PRIVACY.md). By installing it you
agree to that.

On Arch Linux:

```sh
sudo pacman -S --needed git mpv fzf python-pipx
pipx install git+https://github.com/Magiszonekk/anime-cli
```

If the shell cannot find `anime` afterwards, run `pipx ensurepath` and open a new terminal.
To update, run `pipx reinstall anime-cli`.

On Ubuntu 24.04 the first line is `sudo apt install git mpv fzf pipx`. Other systems need Python 3.12
or newer, [mpv](https://mpv.io), [fzf](https://github.com/junegunn/fzf) and
[pipx](https://pipx.pypa.io), but have not been tested. The `anime-cli` package on PyPI is a
different project.

## Usage

`anime` opens the full-screen interface. Episodes play in a window of mpv, so you can go on
browsing meanwhile. That needs a graphical session, over plain ssh no window can open.

| Key | What it does |
| --- | --- |
| `1` to `5`, `tab` | change the tab: Unfinished, New, Season, Lists, Search |
| `←`, `→` | another season or list |
| `enter` | open a title, play an episode |
| `p` | play the next episode of a title right away |
| `/` | filter the list |
| `r` | load again |
| `d` | on the screen of a title: Japanese with subtitles, or the English dub |
| `i` | also there: the description, when there is no room beside the episodes |
| `x` | close the player |
| `a` | your MyAnimeList account |
| `ctrl+p` | choose the theme and the highest quality |
| `?` | show all keys |
| `esc` | go back, end a filter, leave the search |
| `q` | quit, or `ctrl+q` while you are typing |

It needs 80 columns. From 110 on, the description of a title stands beside the list, with its cover.
The cover is a real picture in kitty and Ghostty, and coloured blocks in other terminals and inside
tmux or Zellij.

The commands do one thing each:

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
3. Paste its Client ID into the window that opens with `a`, or when a command asks for it.

That is enough for seasons, descriptions and covers. To track what you watch, log in, in the same
window or with `anime login`, and allow access in the browser. If the browser is on another
computer, copy the address it ends up at and paste it into the terminal.

Every finished episode then raises the count on your list, also the ones you finished here before
your first login. The title moves to "watching", and to "completed" after its last episode. The
count never goes down and nothing else is changed. Episodes you mark there yourself count here too,
`anime continue` goes on after them.

While MyAnimeList cannot be reached, progress waits on your computer and is sent later. A title that
you have dropped, put on hold, planned or started to rewatch there in the meantime stays as you have
set it. When you log in to another account, what the one before has not got yet is only kept here.

The login is kept in `~/.local/share/anime-cli/mal-token.json`, which only you can read. It runs
out when you do not use it for a month.

## Video sources

anime-cli hosts nothing and knows no video site. It plays what an add-on finds, a separate package
for one site. An add-on depends on anime-cli, so one command installs both and one updates both, see
its README.

Without an add-on everything works that needs no video. The rest says that no source is installed.

If you have anime-cli by itself, or 0.4.0 or older, which had a source inside, run
`pipx uninstall anime-cli` before you install an add-on. Otherwise `anime` goes on starting the old
one. Your history, your Client ID and your login stay.

How to write an add-on is said in [`anime_cli.providers`](src/anime_cli/providers/__init__.py).

## Planned

- Search by tags, skipping openings, downloads, recommendations
- An AUR package

Design notes (in Polish): [docs/koncept.md](docs/koncept.md) and [docs/tui.md](docs/tui.md)

## Development

```sh
uv sync
uv run pytest           # the player tests need mpv and ffmpeg, without them they are skipped
uv run pytest -m live   # talks to the real MyAnimeList, most tests need MAL_CLIENT_ID
```

## License

MIT
