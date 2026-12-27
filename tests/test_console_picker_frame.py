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
