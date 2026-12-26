"""Runs the real fzf. Its filter mode picks the best match without a terminal."""

import shutil

import pytest

from anime_cli.menu import MenuError, choose

needs_fzf = pytest.mark.skipif(not shutil.which("fzf"), reason="needs fzf")


@pytest.fixture
def typed(monkeypatch):
    return lambda query: monkeypatch.setenv("FZF_DEFAULT_OPTS", f"--filter='{query}'")


@needs_fzf
def test_returns_the_index_of_the_chosen_label(typed):
    typed("piece")

    assert choose("Title", ["Frieren", "One Piece", "Bleach"]) == 1


@needs_fzf
def test_exact_episode_number_comes_first(typed):
    typed("12")

    assert choose("Episode", [str(number) for number in range(1, 1200)]) == 11


@needs_fzf
def test_index_is_not_searched(typed):
    typed("1")

    assert choose("Title", ["Frieren", "One Piece", "Bleach"]) is None


@needs_fzf
def test_label_with_line_breaks_and_tabs_stays_one_line(typed):
    typed("piece")

    assert choose("Title", ["Frieren\n7\tone piece?", "Bleach"]) == 0


def test_single_label_needs_no_menu(monkeypatch):
    monkeypatch.setenv("PATH", "")

    assert choose("Title", ["Frieren"]) == 0


@needs_fzf
def test_single_label_can_still_be_asked_about(typed):
    typed("bleach")

    assert choose("Unfinished", ["Frieren"], always_ask=True) is None


def test_reports_missing_fzf(monkeypatch):
    monkeypatch.setenv("PATH", "")

    with pytest.raises(MenuError, match="fzf is not installed"):
        choose("Title", ["Frieren", "Bleach"])
