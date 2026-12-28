"""A short picker keeps a complete purpose when its full explanation cannot fit."""
import re

import pytest

from anaconda_harness import codex_models, console_hints, i18n, model_ui, theme
from anaconda_harness.commands import SKILL_HINTS
from tests.test_console_choices import catalog, session  # noqa: F401 - fixtures


# The framed console reserves four columns around a 23-column terminal.
VIEW_WIDTH = 19
CASES = [
    pytest.param("effort", level, height, budget, id=f"effort-{level}-{height}")
    for level in ("auto", *codex_models.EFFORTS)
    for height, budget in ((9, 1), (10, 2))
] + [
    pytest.param("skill", name, height, budget, id=f"skill-{name}-{height}")
    for name in SKILL_HINTS
    for height, budget in ((8, 1), (9, 2))
]


def _open_picker(state, listing, kind):
    listing.return_value["models"][1]["reasoning_efforts"] = list(codex_models.EFFORTS)
    state.inline_choices = True
    state.execute("/effort 2" if kind == "effort" else "/skill")
    return state.picker


def _render(picker, name, height):
    number = picker.values.index(name) + 1
    mode = theme.Mode(rich=True, color=False, unicode=True, width=VIEW_WIDTH)
    parts = console_hints.picker_lines(picker, str(number), mode, VIEW_WIDTH, height, framed=True)
    text = "".join(text for _, text in parts)
    lines = text.splitlines()
    return number, mode, lines, " ".join(text.split())


def _assert_navigation(picker, number, mode, lines, height):
    assert len(lines) <= height - 5
    assert all(theme.cells(line) <= VIEW_WIDTH for line in lines)
    numbered = []
    for line in lines:
        match = re.match(r"\s*(?:[▸>*]\s*)?(\d+)\.\s", line)
        if match:
            numbered.append((int(match.group(1)), line))
    values = [value for value, _ in numbered]
    assert values and number in values
    assert values == list(range(values[0], values[-1] + 1))
    focused = next(line for value, line in numbered if value == number)
    assert focused.lstrip().startswith(theme.glyph("marker", mode))
    page = re.search(rf"(?<!\d)(\d+)(?:-(\d+))?/{len(picker.values)}(?!\d)", lines[0])
    assert page
    assert int(page[1]) == values[0] and int(page[2] or page[1]) == values[-1]
    if picker.kind == "effort":
        assert picker.model in " ".join(lines[:2])


@pytest.mark.parametrize("language", ["en", "pt"])
@pytest.mark.parametrize("kind,name,height,budget", CASES)
def test_short_picker_purpose_fits_without_losing_navigation(
        session, catalog, language, kind, name, height, budget):
    before = (session.model, session.effort, session.skill, tuple(session.chat.history))
    with i18n.using(language):
        picker = _open_picker(session, catalog, kind)
        number, mode, lines, flat = _render(picker, name, height)
        _assert_navigation(picker, number, mode, lines, height)
        full = " ".join(picker.hints[number - 1].split())
        summary = " ".join(picker.summaries[number - 1].split())
        assert len(theme.wrap(summary, VIEW_WIDTH)) == 1
        generic_auto = i18n.tr(model_ui.EFFORT_HINTS["auto"])
        if len(theme.wrap(full, VIEW_WIDTH)) <= budget:
            assert full in flat, (name, language, height, lines)
        elif name == "auto" and len(theme.wrap(generic_auto, VIEW_WIDTH)) <= budget:
            assert generic_auto in flat or full in flat, (name, language, height, lines)
        else:
            complete_summary = any(re.search(rf"(?:^|\s){re.escape(summary)}\s*$", line) for line in lines)
            assert full in flat or complete_summary, (name, language, height, lines)
    assert (session.model, session.effort, session.skill, tuple(session.chat.history)) == before
    assert not session.data_dir.exists()
    session.ask.assert_not_called()


@pytest.mark.parametrize("language", ["en", "pt"])
@pytest.mark.parametrize("kind,name,height", [("effort", "xhigh", 10), ("skill", "paired-evidence", 9)])
def test_full_purpose_is_preserved_when_two_rows_are_enough(session, catalog, language, kind, name, height):
    with i18n.using(language):
        picker = _open_picker(session, catalog, kind)
        number, mode, lines, flat = _render(picker, name, height)
        full = " ".join(picker.hints[number - 1].split())
        assert len(theme.wrap(full, VIEW_WIDTH)) <= 2
        _assert_navigation(picker, number, mode, lines, height)
        assert full in flat
    assert not session.data_dir.exists()
    session.ask.assert_not_called()
