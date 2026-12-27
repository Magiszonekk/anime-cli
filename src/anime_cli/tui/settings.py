"""What the interface remembers between runs."""

import json
from contextlib import suppress
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Self

from platformdirs import user_config_path

from anime_cli.credentials import write_private


@dataclass(slots=True)
class Settings:
    theme: str = "nord"
    max_height: int | None = None  # highest quality to use if there is a choice, None for the best

    @classmethod
    def load(cls) -> Self:
        """Read the saved settings. What is missing or makes no sense gets its default value."""
        settings = cls()
        try:
            saved = json.loads(_path().read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):  # the last one: absurdly deep nesting
            return settings
        if not isinstance(saved, dict):
            return settings
        theme = saved.get("theme")
        if isinstance(theme, str):
            settings.theme = theme  # the app checks that there is such a theme
        height = saved.get("max_height")
        if type(height) is int and height > 0:  # not isinstance, true is an int to Python
            settings.max_height = height
        return settings

    def save(self) -> None:
        """Save them. If that is not possible, they just do not outlive the program."""
        with suppress(OSError):
            write_private(_path(), json.dumps(asdict(self)))


def _path() -> Path:
    return user_config_path("anime-cli", appauthor=False) / "tui.json"
