"""What the interface remembers between runs."""

from dataclasses import dataclass
from typing import Self


@dataclass(slots=True)
class Settings:
    theme: str = "nord"
    max_height: int | None = None  # highest quality to use if there is a choice, None for the best

    @classmethod
    def load(cls) -> Self:
        """Read the saved settings. What is missing or makes no sense gets its default value."""
        raise NotImplementedError

    def save(self) -> None:
        """Save them. If that is not possible, they just do not outlive the program."""
        raise NotImplementedError
