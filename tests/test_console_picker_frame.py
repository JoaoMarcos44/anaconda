"""The inline choices, their explanations and the input share one terminal frame."""
import re

import pytest
from prompt_toolkit.data_structures import Size
from prompt_toolkit.document import Document
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from anaconda_harness import codex_models, console_ui, i18n, terminal, theme
from anaconda_harness.commands import SKILL_HINTS


@pytest.fixture
def frame(monkeypatch, tmp_path):
    models = [
        {"id": "gpt-small", "reasoning_efforts": ["low", "medium"], "default_reasoning_effort": "medium"},
        {"id": "gpt-other", "reasoning_efforts": ["high", "xhigh"], "default_reasoning_effort": "high",
         "context_window": 128000},
        {"id": "gpt-5.3-codex-spark", "reasoning_efforts": ["low"], "default_reasoning_effort": "low"},
    ]
    monkeypatch.setattr(codex_models, "catalog", lambda: {"models": models})
    output = DummyOutput()
    with i18n.using("en"), create_pipe_input() as source:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=source, output=output)
        monkeypatch.setattr(ui._session, "prompt", lambda **kw: "")

        def render(command, text="", *, width=80, height=24):
            output.get_size = lambda: Size(rows=height, columns=width)
            state = terminal.Session(data_dir=tmp_path / "profile", model="gpt-small", effort="low", skill="code-review")
            state.inline_choices = True
            state.execute(command)
            ui.read("shop", ".", state.model, picker=state.picker, skill=state.skill, effort=state.effort)
            ui._session.default_buffer.reset(Document(text))
            lines = "".join(part for _, part in ui._message()).splitlines()
            assert len(lines) <= height - 4
            assert all(theme.cells(line) <= width - 4 for line in lines)
            return lines

        yield render


@pytest.mark.parametrize("command", ["/models", "/effort", "/effort 2", "/skill"])
def test_roomy_picker_separates_instructions_choices_and_input(frame, command):
    lines = frame(command, "2")
    assert all(line.startswith(" ") for line in lines if line.strip())
    assert lines[0].strip() and lines[1].strip() and not lines[2].strip()
    assert "1. " in lines[3] and any("▸" in line and "2. " in line for line in lines)
    assert not lines[-3].strip() and lines[-2].strip() and "›" in lines[-1]
    assert not any(not line.strip() for line in lines[3:-3])


@pytest.mark.parametrize("command,detail", [
    ("/effort", "* gpt-small · low"), ("/models", "* gpt-small · low"), ("/effort 2", "Model  gpt-other"),
])
def test_wide_heading_separates_active_and_pending_settings(frame, command, detail):
    lines = frame(command, "2")
    assert lines[0].endswith("    " + detail)
    assert "▸ 2." in "\n".join(lines)
    assert any("* 1. gpt-small" in line for line in lines) == (command != "/effort 2")


@pytest.mark.parametrize("width,model,level", [(42, "gpt-other", "high"), (44, "gpt-small", "medium")])
def test_margin_preserves_model_defaults_at_column_boundary(frame, width, model, level):
    lines = frame("/effort", "3", width=width, height=16)
    assert any(model in line and line.endswith("default " + level) for line in lines)


@pytest.mark.parametrize("language", ["en", "pt"])
@pytest.mark.parametrize("choice,pair", [
    ("", "1 medium"), ("1", "1 medium"), ("2", "2 high"), ("3", "3 low"),
])
def test_model_footer_teaches_a_working_pair_for_the_highlighted_row(frame, language, choice, pair):
    with i18n.using(language):
        for width in (80, 120):
            lines = frame("/effort", choice, width=width)
            footer = lines[-2].strip()
            assert pair in footer
            action = "Changing models starts a new chat." if choice in {"2", "3"} else "Changing effort keeps this chat."
            assert i18n.tr(action) in footer
            assert ("Type" if language == "en" else "Digite") in footer
            assert "N LEVEL" not in footer and "N NÍVEL" not in footer


@pytest.mark.parametrize("text", ["bad-model", "0", "2 low", "1 xhigh"])
def test_unmatched_model_or_level_has_no_conflicting_shortcut(frame, text):
    lines = frame("/effort", text, width=100)
    view = "\n".join(lines)
    assert "to set both" not in view and "/effort " not in view
    assert "Changing models" not in view and "Changing effort" not in view


def test_selected_level_replaces_the_example_with_its_own_explanation(frame):
    lines = frame("/effort", "2 xh", width=100)
    assert "Check interactions and edge cases." in "\n".join(lines)
    assert "Changing models starts a new chat." in lines[-2]
    assert "2 high" not in "\n".join(lines)


@pytest.mark.parametrize("width", [71, 72, 80, 110])
@pytest.mark.parametrize("height", [19, 20, 21, 22, 24])
def test_whitespace_never_displaces_visible_skill_descriptions(frame, width, height):
    lines = frame("/skill", "13", width=width, height=height)
    choices = [line for line in lines if re.search(r"\d+\. /", line)]
    assert len(choices) == min(len(SKILL_HINTS), height - 8)
    assert "13. /responsible-disclosure" in choices[-1]
    for line in choices:
        name = line.split("/")[1].split()[0]
        assert SKILL_HINTS[name] in line


@pytest.mark.parametrize("command", ["/effort", "/models"])
@pytest.mark.parametrize("width", [40, 50, 72, 80, 112])
def test_model_rows_stay_in_place_while_the_focused_details_change(frame, command, width):
    positions = []
    for answer, info in (("", "low"), ("1", "low"), ("2", "xhigh"), ("3", "low"), ("2 xh", "edge cases")):
        lines = frame(command, answer, width=width, height=24)
        rows = [i for i, line in enumerate(lines) if re.search(r"\d+\. gpt-", line)]
        assert len(rows) == 3
        assert rows == [rows[0], rows[0] + 1, rows[0] + 2], lines
        positions.append(rows)
        focused = answer[:1] or "1"
        preview = " ".join(" ".join(lines[rows[-1] + 1:-2]).split())
        assert "#" + focused in preview and info in preview, (answer, lines)
        if answer == "2":
            assert "128,000 tokens" in " ".join(lines)
    assert all(rows == positions[0] for rows in positions)


@pytest.mark.parametrize("command,height", [("/effort", 14), ("/models", 13)])
@pytest.mark.parametrize("width", [40, 44, 50])
def test_the_gap_above_a_full_catalog_does_not_depend_on_the_preview_height(frame, command, height, width):
    positions = []
    for answer in ("1", "2", "3"):
        lines = frame(command, answer, width=width, height=height)
        rows = [i for i, line in enumerate(lines) if re.search(r"\d+\. gpt-", line)]
        assert len(rows) == 3
        positions.append(rows)
    assert positions[0] == positions[1] == positions[2]


@pytest.mark.parametrize("command", ["/effort", "/models"])
def test_short_preview_names_the_row_even_when_model_ids_are_abbreviated(frame, command):
    lines = frame(command, "2", width=24, height=18)
    assert any(line.startswith("#2 ") for line in lines)
    assert any("128,000 tokens" in line for line in lines)


@pytest.mark.parametrize("language", ["en", "pt"])
@pytest.mark.parametrize("width", [48, 50, 56, 64])
def test_mid_width_skill_rows_explain_every_visible_action(frame, width, language):
    from anaconda_harness import commands

    with i18n.using(language):
        positions = []
        for number in (1, 4, 13):
            lines = frame("/skill", str(number), width=width, height=25)
            items = [(i, line.strip()) for i, line in enumerate(lines) if re.search(r"\d+\. /", line)]
            assert len(items) == 13
            positions.append([i for i, _ in items])
            descriptions = []
            for (_, row), name in zip(items, SKILL_HINTS):
                label = "/" + name
                description = row.partition(label)[2].strip()
                assert description and "…" not in description, row
                assert description in (i18n.tr(commands.SKILL_SUMMARIES[name]), i18n.tr(SKILL_HINTS[name]))
                descriptions.append(description)
            assert len(set(descriptions)) == len(items)
            detail = " ".join(" ".join(lines[items[-1][0] + 1:]).split())
            assert f"#{number}" in detail
            assert i18n.tr(tuple(SKILL_HINTS.values())[number - 1]) in detail
        assert positions[0] == positions[1] == positions[2]


@pytest.mark.parametrize("language", ["en", "pt"])
@pytest.mark.parametrize("width", [50, 56])
def test_mid_width_effort_compares_every_available_level(tmp_path, monkeypatch, language, width):
    from anaconda_harness import console_hints, model_ui

    models = [{"id": "gpt-6.3-astra", "reasoning_efforts": list(codex_models.EFFORTS),
               "default_reasoning_effort": "medium"}]
    monkeypatch.setattr(codex_models, "catalog", lambda: {"models": models})
    state = terminal.Session(data_dir=tmp_path / "profile", model="gpt-6.3-astra", effort="medium")
    state.inline_choices = True
    mode = theme.Mode(rich=True, width=width)
    with i18n.using(language):
        state.execute("/effort 1")
        picker = state.picker
        for n, value in enumerate(picker.values, 1):
            parts = console_hints.picker_lines(picker, str(n), mode, width - 4, 23, framed=True)
            lines = "".join(text for _, text in parts).splitlines()
            assert all(theme.cells(line) <= width - 4 for line in lines)
            rows = [line for line in lines if re.search(r"\d+\. \w+", line)]
            assert len(rows) == len(picker.values)
            for row, key in zip(rows, picker.values):
                description = row.partition(". " + key)[2].strip()
                assert description and "…" not in description, row
                assert description == i18n.tr(model_ui.EFFORT_SUMMARIES[key])
            detail = " ".join(" ".join(lines[lines.index(rows[-1]) + 1:]).split())
            assert f"#{n}" in detail and picker.hints[n - 1] in detail
    assert state.effort == "medium" and not state.data_dir.exists()


@pytest.mark.parametrize("language", ["en", "pt"])
@pytest.mark.parametrize("width", [40, 42, 44])
@pytest.mark.parametrize("height", [15, 18])
def test_partial_effort_page_shows_its_range_model_and_purposes(tmp_path, monkeypatch, width, height, language):
    from anaconda_harness import console_hints

    model = "gpt-6.3-astra"
    catalog = {"models": [{"id": model, "reasoning_efforts": list(codex_models.EFFORTS),
                           "default_reasoning_effort": "medium"}]}
    monkeypatch.setattr(codex_models, "catalog", lambda: catalog)
    state = terminal.Session(data_dir=tmp_path / "profile", model="another-model")
    state.inline_choices = True
    with i18n.using(language):
        state.execute("/effort 1")
        menu = state.picker
        positions = []
        for number in (1, 5, 10):
            parts = console_hints.picker_lines(menu, str(number), theme.Mode(rich=True), width - 4, height, framed=True)
            lines = "".join(text for _, text in parts).splitlines()
            items = [line for line in lines if re.search(r"\d+\. \w+", line)]
            assert len(lines) <= height - 4 and all(theme.cells(line) <= width - 4 for line in lines)
            numbers = [int(row.split(".")[0].strip(" ▸*")) for row in items]
            assert number in numbers and len(items) < len(menu.values)
            assert f"{numbers[0]}-{numbers[-1]}/{len(menu.values)}" in lines[0], lines
            assert "2/2" in lines[0] and model in lines[0]
            positions.append((lines[0].index(i18n.tr("Effort")), lines[0].index(model)))
            for row, n in zip(items, numbers):
                assert row.endswith(menu.summaries[n - 1]), row
            detail = " ".join(text.strip() for style, text in parts if style == "class:info")
            assert menu.hints[number - 1] in " ".join(detail.split())
        assert len(set(positions)) == 1


@pytest.mark.parametrize("language", ["en", "pt"])
@pytest.mark.parametrize("width,height", [(24, 10), (28, 9), (32, 9), (40, 9)])
@pytest.mark.parametrize("command,number,total", [
    ("/effort", 2, 3), ("/models", 2, 3), ("/skill", 4, 13), ("/skill", 13, 13),
])
def test_compact_menu_identifies_the_visible_part_of_the_catalog(frame, language, width, height, command, number, total):
    with i18n.using(language):
        lines = frame(command, str(number), width=width, height=height)
    rows = [int(match[1]) for line in lines if (match := re.search(r"(\d+)\. (?:/|gpt-)", line))]
    assert number in rows and len(rows) < total
    span = str(number) if len(rows) == 1 else f"{rows[0]}-{rows[-1]}"
    assert f"{span}/{total}" in lines[0], lines
    assert "…" not in lines[0]
    assert ("1/2" in lines[0].split()) == (command == "/effort")


@pytest.mark.parametrize("width", [24, 28, 32, 40])
@pytest.mark.parametrize("language", ["en", "pt"])
def test_moving_to_double_digits_keeps_the_same_menu_heading(tmp_path, monkeypatch, width, language):
    from anaconda_harness import console_hints

    models = [{"id": f"gpt-model-{i:02}", "reasoning_efforts": ["low", "medium", "high"]} for i in range(1, 20)]
    monkeypatch.setattr(codex_models, "catalog", lambda: {"models": models})
    state = terminal.Session(data_dir=tmp_path / "profile", model="gpt-model-01", effort="low")
    state.inline_choices = True
    with i18n.using(language):
        for command in ("/effort", "/models", "/skill"):
            state.execute(command)
            headings = []
            for answer in ("1", "13"):
                parts = console_hints.picker_lines(state.picker, answer, theme.Mode(rich=True), width - 4, 12, framed=True)
                first = "".join(text for _, text in parts).splitlines()[0]
                page = re.search(r"\d+-\d+/\d+", first)
                assert page and theme.cells(first) <= width - 4
                headings.append((first[:page.start()].strip(), first[page.end():], page.end()))
            assert headings[0] == headings[1], (command, headings)


def test_summary_fits_the_last_narrow_row_without_wrapping_a_single_word(frame):
    lines = frame("/effort 2", "2", width=48, height=20)
    assert any("#2" in line and "Trace a bug or plan a multi-file change." in line for line in lines)
