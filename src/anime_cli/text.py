"""Formatting shared by the commands and the TUI."""


def printable(text: str) -> str:
    """Flatten whitespace and drop control characters, so a site cannot drive the terminal."""
    return "".join(char for char in " ".join(text.split()) if char.isprintable())


def clock(seconds: float) -> str:
    """Format a position in a video: 754 becomes 12:34."""
    minutes, seconds = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02}:{seconds:02}" if hours else f"{minutes}:{seconds:02}"
