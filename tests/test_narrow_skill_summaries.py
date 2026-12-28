"""Skill rows remain identifiable and informative in a narrow interactive frame."""
import re

import pytest

from anaconda_harness import i18n
from anaconda_harness.commands import SKILL_HINTS
from tests.test_console_choices import session  # noqa: F401 - fixture
from tests.test_console_picker_frame import frame  # noqa: F401 - fixture


WIDTHS = [38, 39, 40, 42, 47]
SKILLS = tuple(SKILL_HINTS)
ROW = re.compile(r"(?<!\d)(\d{1,2})\.\s*/")


def _skill_rows(lines):
    rows = []
    for position, line in enumerate(lines):
        match = ROW.search(line)
        if not match:
            continue
        number = int(match.group(1))
        assert 1 <= number <= len(SKILLS), line
        label = "/" + SKILLS[number - 1]
        actual = line[match.end() - 1:]
        assert actual.startswith(label), line
        remainder = actual[len(label):]
        assert remainder and remainder[0].isspace(), line
        summary = remainder.strip()
        assert summary and "…" not in summary and "..." not in summary, line
        rows.append((position, number, summary))
    assert len({summary.casefold() for _, _, summary in rows}) == len(rows)
    return rows


@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize("language", ["en", "pt"])
def test_narrow_full_frame_explains_all_skills_and_keeps_rows_stable(frame, width, language):
    positions = []
    with i18n.using(language):
        for number in (1, 4, 13):
            lines = frame("/skill", str(number), width=width, height=25)
            rows = _skill_rows(lines)
            assert [item[1] for item in rows] == list(range(1, 14))
            positions.append([item[0] for item in rows])
            detail = " ".join(" ".join(lines[rows[-1][0] + 1:]).split())
            assert re.search(rf"(?<!\d)#{number}(?!\d)", detail)
            assert i18n.tr(SKILL_HINTS[SKILLS[number - 1]]) in detail
    assert positions[0] == positions[1] == positions[2]


@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize("height", [16, 18])
@pytest.mark.parametrize("language", ["en", "pt"])
@pytest.mark.parametrize("number", [1, 4, 13])
def test_narrow_paginated_frame_keeps_selection_range_and_visible_summaries(
        frame, width, height, language, number):
    with i18n.using(language):
        lines = frame("/skill", str(number), width=width, height=height)
        rows = _skill_rows(lines)
        numbers = [item[1] for item in rows]
        assert numbers and len(numbers) < len(SKILLS)
        assert numbers == list(range(numbers[0], numbers[-1] + 1))
        selected = next(item for item in rows if item[1] == number)
        assert re.match(r"\s*[▸>]\s*", lines[selected[0]])
        span = str(numbers[0]) if len(numbers) == 1 else f"{numbers[0]}-{numbers[-1]}"
        assert re.search(rf"(?<!\d){span}/13(?!\d)", lines[0])
        assert i18n.tr(SKILL_HINTS[SKILLS[number - 1]]) in " ".join(" ".join(lines).split())


@pytest.mark.parametrize("language", ["en", "pt"])
@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize("history", [False, True])
def test_short_menu_keeps_the_current_model_level_and_focus_visible(session, language, width, history):
    from anaconda_harness import console_hints, theme

    session.inline_choices = True
    session.skill = "responsible-disclosure"
    if not history:
        session.chat.history.clear()
    mode = theme.Mode(rich=True, color=False, unicode=True)
    with i18n.using(language):
        session.execute("/skill")
        for choice in ("", "1", "code-r", "13"):
            parts = console_hints.picker_lines(session.picker, choice, mode, width - 4, 16,
                                              model_label="gpt-6.3-astra · persistent", framed=True)
            lines = "".join(text for _, text in parts).splitlines()
            assert len(lines) <= 12 and all(theme.cells(line) <= width - 4 for line in lines)
            assert sum("gpt-6.3-astra · persistent" in line for line in lines[:3]) == 1
            assert "responsible-disclosure" in lines[0] or "#13" in lines[0]
            if history:
                assert i18n.tr("Changing focus starts a new chat.") in " ".join(" ".join(lines).split())
            assert len(_skill_rows(lines)) >= 4
    assert session.skill == "responsible-disclosure" and not session.data_dir.exists()
    session.ask.assert_not_called()


@pytest.mark.parametrize("language", ["en", "pt"])
def test_every_short_label_describes_its_own_skill_in_the_chosen_language(frame, language):
    from anaconda_harness.commands import SKILL_SUMMARIES, SKILL_TAGS

    with i18n.using(language):
        for width in range(38, 48):
            rows = _skill_rows(frame("/skill", "1", width=width, height=25))
            assert len(rows) == 13
            for _, number, summary in rows:
                name = SKILLS[number - 1]
                standard = SKILL_SUMMARIES[name]
                allowed = {standard, SKILL_TAGS.get(name, standard)}
                assert summary in {i18n.tr(item) for item in allowed}
                assert (summary in allowed) == (language == "en")
