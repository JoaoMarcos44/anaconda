"""A pending sign-in must not make the next effort disappear on compact screens."""
from contextlib import nullcontext
from unittest.mock import Mock

import pytest
from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from anaconda_harness import codex_models, console_preferences, console_ui, i18n, model_ui, motion, terminal, theme


MODEL = "gpt-6.3-astra"


@pytest.fixture
def draw(tmp_path, monkeypatch):
    models = [
        {"id": "gpt-small", "reasoning_efforts": ["low", "medium"]},
        {"id": MODEL, "reasoning_efforts": ["high", "xhigh", "persistent"],
         "default_reasoning_effort": "high", "context_window": 128000},
        {"id": "gpt-6.2-astra", "reasoning_efforts": ["low", "medium", "high"]},
        {"id": "gpt-5.3-codex-spark", "reasoning_efforts": ["medium"]},
    ]
    monkeypatch.setattr(codex_models, "catalog", lambda: {"models": models})
    monkeypatch.setattr(motion, "Waiting", lambda *args: nullcontext())
    blocked = Mock(side_effect=AssertionError("display cannot change the saved model or start a request"))
    monkeypatch.setattr(console_preferences, "save_model", blocked)
    monkeypatch.setattr(terminal.Session, "ask", blocked)
    output = DummyOutput()
    with create_pipe_input() as source:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=source, output=output)
        monkeypatch.setattr(ui._session, "prompt", lambda **kwargs: "")

        def render(state, width, rows, repo="work", scope="."):
            output.get_size = lambda: Size(rows=rows, columns=width)
            ui.read(repo, scope, state.model, picker=state.picker, skill=state.skill,
                    effort=model_ui.effort_caption(state))
            lines = "".join(part for _, part in ui._message()).splitlines()
            assert len(lines) + 4 <= rows and all(theme.cells(line) <= width - 4 for line in lines), lines
            assert state.effort is None and state.model == MODEL
            assert state.pending_codex_effort in {"high", "persistent"}
            blocked.assert_not_called()
            assert not state.data_dir.exists()
            return lines[:-1]

        def session(effort, skill):
            state = terminal.Session(model=MODEL, effort=effort, skill=skill, data_dir=tmp_path / "profile")
            state.inline_choices = True
            state.failed_codex_login("codex", MODEL, effort)
            return state

        yield session, render


@pytest.mark.parametrize("language,label", [("en", "pending"), ("pt", "pendente")])
@pytest.mark.parametrize("effort", ["persistent", "high"])
@pytest.mark.parametrize("width,rows", [(23, 10), (24, 10), (28, 12), (38, 16), (40, 16), (54, 19), (96, 24)])
@pytest.mark.parametrize("scope", [".", "packages/core/source/"])
def test_prompt_preserves_model_level_and_pending_state(draw, language, label, effort, width, rows, scope):
    session, render = draw
    with i18n.using(language):
        state = session(effort, "code-review")
        for repo in ("work", "repository-with-a-long-name"):
            header = "\n".join(render(state, width, rows, repo, scope))
            assert header.count(MODEL) == header.count(effort) == 1, header
            assert header.casefold().count(label) == 1 and "code-review" in header, header


@pytest.mark.parametrize("language,label", [("en", "pending"), ("pt", "pendente")])
@pytest.mark.parametrize("effort", ["persistent", "high"])
@pytest.mark.parametrize("width,rows", [(23, 10), (24, 10), (28, 12), (38, 16), (40, 16), (54, 19), (96, 24)])
@pytest.mark.parametrize("command", ["/models", "/effort"])
def test_model_picker_keeps_pending_state_in_view_during_resize(draw, language, label, effort, width, rows, command):
    session, render = draw
    with i18n.using(language):
        state = session(effort, "code-review")
        state.execute(command)
        picker = state.picker
        for columns, height in ((98, 24), (width, rows), (98, 24)):
            lines = render(state, columns, height)
            assert any(label in line.casefold() and effort in line for line in lines), lines
            assert any("* 2. " + MODEL in line for line in lines), lines
            if command == "/effort":
                assert "1/2" in lines[0]
            assert state.picker is picker
        state.execute("")
        assert state.picker is None and state.pending_codex_effort == effort
