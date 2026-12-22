"""Exercise the actual VT100 renderer, input buffer and terminal cell layout."""

import io
import re

import pytest
from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output.vt100 import Vt100_Output
from prompt_toolkit.utils import get_cwidth

from anaconda_harness import console_ui, terminal
from anaconda_harness.review import DEFAULT_MODELS


@pytest.mark.parametrize("width", [23, 24, 40, 80, 116])
@pytest.mark.parametrize("provider", ["codex", "claude-code"])
def test_welcome_leaves_room_for_the_complete_prompt(width, provider):
    stream = io.StringIO()
    output = Vt100_Output(stream, lambda: Size(rows=23, columns=width))
    path = "C:/projetos/" + "pasta-longa/" * 10 + "loja"
    with create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=output)
        ui.welcome(path, ".", DEFAULT_MODELS[provider], provider=provider)

    # Strip VT control sequences, including the private cursor and autowrap modes.
    text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", stream.getvalue())
    lines = text.strip().splitlines()
    assert lines[0].startswith("🐍 ANACONDA")
    assert all(get_cwidth(line) <= width for line in lines)
    assert len(lines) + 1 + 5 <= 23  # space, framed input with context, toolbar
    assert any(line.strip().endswith("loja") and "…" in line for line in lines)
    assert "raiz" in text.lower() and provider in text and DEFAULT_MODELS[provider] in text
    actions = lines[lines.index("▸ Para começar") + 1:]
    assert [line.split()[0] for line in actions] == ["/login", "/analisar", "/perguntar", "/ajuda"]


def test_input_frame_uses_one_editing_row_at_rest_and_expands_for_wrapped_text():
    output = Vt100_Output(io.StringIO(), lambda: Size(rows=32, columns=40))
    heights = []

    def observe(app):
        if not app.is_done:
            window = app.layout.current_window
            rows = window.preferred_height(width=38, max_available_height=32)
            heights.append((app.current_buffer.text, rows.max, window.render_info.window_height))

    question = "Como calcular o total de itens de uma loja sem arredondar cada posição?"
    with create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=output)
        ui._session.app.after_render += observe
        pipe.send_text(question + "\r")
        assert ui.read("loja", ".", "modelo") == question
        assert ("", 1, 1) in heights
        pipe.send_text("\r")
        assert ui._session.prompt(default=question) == question
        assert any(text == question and rows >= 2 for text, _, rows in heights)


@pytest.mark.parametrize(("provider", "blue"), [("codex", False), ("claude-code", False), ("codex", True)])
@pytest.mark.parametrize("sources", [False, True])
def test_small_terminal_keeps_help_and_git_state_readable(provider, blue, sources):
    output = Vt100_Output(io.StringIO(), lambda: Size(rows=23, columns=23))
    with create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=output)
        pipe.send_text("/ajuda\r")
        assert ui.read("loja", ".", "modelo", provider=provider, sources=sources, blue=blue) == "/ajuda"
        ui._session.default_buffer.reset()
        idle = "".join(value for _, value in ui._toolbar())
        assert "Tab" in idle and "/ajuda" in idle and "…" not in idle
        pipe.send_text("Como somar?\r")
        assert ui.read("loja", ".", "modelo", provider=provider, sources=sources, blue=blue) == "Como somar?"
        status = "".join(value for _, value in ui._toolbar())
        assert provider in status and "Git" in status and "…" not in status
        assert ("Blue" in status) == blue
        expected = ("com fontes Git", "Git on") if sources else ("sem fontes Git", "Git off")
        assert any(label in status for label in expected)


@pytest.mark.parametrize("width", [23, 39, 79])
def test_path_hint_names_the_required_command_without_truncation(width):
    output = Vt100_Output(io.StringIO(), lambda: Size(rows=23, columns=width))
    with create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=output)
        for command in ("/ler ", "/escopo ", "/slice ", "/read "):
            pipe.send_text(command + "\r")
            assert ui.read("loja", ".", "modelo") == command
            hint = "".join(value for _, value in ui._toolbar())
            assert "Tab" in hint and "/indexar" in hint and "…" not in hint
            assert get_cwidth(hint) <= width
