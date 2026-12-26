"""Choosing from a list with fzf."""

import shutil
import subprocess
from collections.abc import Sequence

from anime_cli.text import printable


class MenuError(Exception):
    """The menu cannot be shown. The message is shown to the user."""


def choose(
    prompt: str,
    labels: Sequence[str],
    default: int = 0,
    header: str = "",
    always_ask: bool = False,
) -> int | None:
    """Return the index of the chosen label, None when the user backs out.

    A single label is chosen without asking, unless ``always_ask`` is set.
    """
    if len(labels) == 1 and not always_ask:
        return 0
    if shutil.which("fzf") is None:
        raise MenuError("fzf is not installed.")
    result = subprocess.run(
        [
            "fzf",
            f"--prompt={prompt}: ",
            "--layout=reverse",
            "--height=60%",
            "--no-multi",
            "--delimiter=\t",
            "--with-nth=2..",  # the first column is the index, only we need it
            "--tiebreak=begin,index",  # "12" finds 12 before 112, titles keep the site's order
            f"--bind=load:pos({default + 1})",
            *([f"--header={printable(header)}"] if header else []),
        ],
        input="".join(f"{index}\t{printable(label)}\n" for index, label in enumerate(labels)),
        stdout=subprocess.PIPE,
        encoding="utf-8",
    )
    if result.returncode in (1, 130):  # nothing matches, or Esc and Ctrl+C
        return None
    if result.returncode != 0:
        raise MenuError(f"fzf failed with status {result.returncode}.")
    return int(result.stdout.split("\t", 1)[0])
