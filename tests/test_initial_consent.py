"""A cancelled first command must leave a live console usable."""
import io

import pytest
from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output.vt100 import Vt100_Output

from anaconda_harness import console_ui, terminal
from anaconda_harness.experiment_data import fixture_repository


@pytest.mark.parametrize("key", ["\r", "\x03"])
def test_initial_consent_returns_to_the_same_console(tmp_path, capsys, key):
    repo = tmp_path / "loja"
    fixture_repository(repo, {"soma.py": "total = 42\n"}, "loja")
    state = terminal.Session(repo=repo, data_dir=tmp_path / "perfil", use_sources=True)
    stream = io.StringIO()
    output = Vt100_Output(stream, lambda: Size(rows=25, columns=90))
    with create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=output)
        pipe.send_text(key)
        finished = terminal._initial_command(state, ("/implementar", "Documente a soma."), ui, authorized=False)
        assert not finished
        assert "Send this patch request? Type yes to send (Enter cancels)" in stream.getvalue()
        assert "Cancelled. Nothing was sent." in capsys.readouterr().out
        assert not state.chat.approved and not state.chat.history
        assert not state.data_dir.exists()
        pipe.send_text("/ler soma.py\r")
        state.execute(ui.read(repo, state.scope, state.model, sources=state.use_sources))
        assert "total = 42" in capsys.readouterr().out


def test_initial_local_error_leaves_prompt_available_for_correction(tmp_path, capsys):
    repo = tmp_path / "loja"
    fixture_repository(repo, {"soma.py": "total = 42\n"}, "loja")
    state = terminal.Session(repo=repo, data_dir=tmp_path / "perfil")
    output = Vt100_Output(io.StringIO(), lambda: Size(rows=24, columns=80))
    with create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=output)
        assert not terminal._initial_command(state, ("/ler", "soma.py:0"), ui, authorized=False)
        assert "A numeração começa em 1" in capsys.readouterr().out
        assert "!" in "".join(text for _, text in ui._message())
        pipe.send_text("/ler soma.py:1\r")
        state.execute(ui.read(repo, state.scope, state.model))
        assert "total = 42" in capsys.readouterr().out
