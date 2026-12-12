"""TUI/CLI da cobra: cancelamento com Ctrl+C, espera animada, erros e textos didáticos."""
from __future__ import annotations

import io
import sys

import pytest
from prompt_toolkit.input import create_pipe_input

from anaconda_harness import console_ui, terminal
from anaconda_harness.commands import COMMANDS


def _console(pipe, columns=80):
    from prompt_toolkit.data_structures import Size
    from prompt_toolkit.output import DummyOutput

    class Output(DummyOutput):
        def get_size(self):
            return Size(rows=24, columns=columns)

    return console_ui._ConsoleUI({name: desc for name, (_, desc) in COMMANDS.items()}, input=pipe, output=Output())


# ---------------------------------------------------------------- P0-1 Ctrl+C


def test_ctrl_c_with_text_clears_the_buffer_and_keeps_the_prompt():
    with create_pipe_input() as pipe:
        console = _console(pipe)
        pipe.send_text("abc\x03/sair\r")
        assert console.read("repo", ".", "modelo") == "/sair"


def test_ctrl_c_on_empty_prompt_still_interrupts():
    with create_pipe_input() as pipe:
        console = _console(pipe)
        pipe.send_text("\x03")
        with pytest.raises(KeyboardInterrupt):
            console.read("repo", ".", "modelo")


@pytest.mark.parametrize("line, note", [
    ("uma pergunta livre", "Pergunta cancelada."),
    ("/perguntar algo", "Pergunta cancelada."),
    ("/analisar", "Análise cancelada."),
    ("/auditar", "Auditoria cancelada."),
    ("/login entrar", "Login cancelado."),
])
def test_ctrl_c_during_a_command_cancels_only_the_command(line, note, monkeypatch, capsys):
    session = terminal.Session()

    def interrupt(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(session, "ask", interrupt)
    monkeypatch.setattr(session, "local_analysis", interrupt)
    monkeypatch.setattr(session, "audit", interrupt)
    monkeypatch.setattr(terminal.codex, "login_chatgpt", interrupt)
    assert session.execute(line) is None
    assert note in capsys.readouterr().out


def test_session_loop_continues_after_a_cancelled_question(monkeypatch, capsys):
    monkeypatch.setattr(terminal, "interactive_console", lambda commands: None)
    monkeypatch.setattr(sys, "stdin", io.StringIO("pergunta\n/sair\n"))

    def interrupt(self, *args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(terminal.Conversation, "ask", interrupt)
    assert terminal.session() == 0
    out = capsys.readouterr().out
    assert "Pergunta cancelada." in out and "Até logo!" in out
