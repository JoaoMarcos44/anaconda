"""The short skill catalog helps users choose a review focus locally."""
import re

import pytest
from prompt_toolkit.utils import get_cwidth

from anaconda_harness import skill_ui
from anaconda_harness.commands import COMMANDS, ENGLISH_COMMANDS, FIRST_STEPS, SKILL_HINTS
from anaconda_harness.review import SKILLS


@pytest.mark.parametrize("active", [None, "code-review"])
def test_catalog_shows_aligned_numbered_shortcuts_and_one_purpose(active, capsys):
    skill_ui.show_catalog(active)
    text = capsys.readouterr().out
    lines = text.splitlines()
    rows = [re.match(r"^\s*(\d+)\.\s+(/\S+)\s+(.+)$", line) for line in lines]
    rows = [row for row in rows if row]

    assert "Active focus: " + (active or "general") in text
    assert len(rows) == len(SKILLS) == 13
    assert [int(row.group(1)) for row in rows] == list(range(1, len(SKILLS) + 1))
    assert [row.group(2) for row in rows] == ["/" + name for name in SKILLS]
    assert [row.group(3) for row in rows] == list(SKILL_HINTS.values())
    assert len({row.start(2) for row in rows}) == len({row.start(3) for row in rows}) == 1
    assert len(set(SKILL_HINTS.values())) == len(SKILLS)
    assert all(hint.endswith(".") and len(hint) <= 48 for hint in SKILL_HINTS.values())
    assert all(get_cwidth(line) <= 80 for line in lines)
    assert len(lines) <= 23


def test_catalog_explains_selection_help_and_turning_the_focus_off(capsys):
    skill_ui.show_catalog()
    text = capsys.readouterr().out
    assert "number" in text and "press Enter" in text
    assert "Enter alone" in text and "cancel" in text
    assert "/skill N" in text and "/help NAME" in text and "/skill off" in text
    assert "/help skills" in text and "new chat" in text


@pytest.mark.parametrize("width", [40, 60, 80])
@pytest.mark.parametrize("unicode", [False, True])
def test_catalog_fits_rich_terminal_and_has_ascii_fallback(width, unicode, rich_tty, capsys):
    rich_tty(width=width, unicode=unicode)
    skill_ui.show_catalog("evidence-review")
    text = capsys.readouterr().out
    assert all(get_cwidth(line) <= width for line in text.splitlines())
    assert "evidence-review" in text and "/skill" in text
    assert all("/" + name in text for name in SKILLS)
    assert "\x1b" not in text
    if not unicode:
        assert text.isascii()


def test_skill_metadata_points_to_the_catalog_and_accepts_a_number():
    syntax, description = COMMANDS["/skill"]
    assert re.search(r"(?:\[|\|)N(?:\||\])", syntax)
    assert "NAME" in syntax and "off" in syntax
    assert "list" in description.lower() or "catalog" in description.lower()
    assert ENGLISH_COMMANDS["/skills"][1:] == (syntax, description)
    assert "list" in dict(FIRST_STEPS)["/skill"].lower() or "catalog" in dict(FIRST_STEPS)["/skill"].lower()
