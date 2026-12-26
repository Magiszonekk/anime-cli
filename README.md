# anime-cli

Watch anime from the terminal, pick up where you stopped and keep your MyAnimeList in sync.

> Early development. There is nothing to install yet.

## Planned

- Search and play in mpv
- Resume an episode at the exact position
- MyAnimeList sync, including progress made offline
- Lists: unfinished, new episodes, seasonal
- A full-screen TUI next to the plain commands

Design notes (in Polish): [docs/koncept.md](docs/koncept.md)

## Development

```sh
uv sync
uv run pytest
uv run pytest -m live   # talks to the real site
```

## License

MIT
