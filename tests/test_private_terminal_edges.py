"""Regression tests for the real editor, including split keystrokes and competing completions."""
import io
from unittest.mock import Mock
from uuid import uuid4

import pytest
from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output.vt100 import Vt100_Output

from anaconda_harness import console_ui, prompt_privacy, terminal


def _editor(pipe, screen):
    output = Vt100_Output(screen, lambda: Size(rows=22, columns=120))
    return console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=output)


@pytest.mark.parametrize("prefix, field", [
    ("/read ", "password"), ("/ler ", "senha"), ("/read ", "token"),
    ("/ler ", "CPF"), ("/read ", "api_key"), ("show ", "token"),
])
@pytest.mark.parametrize("suffixes", [("_parser.py",), ("_parser.py", "_map.py")])
@pytest.mark.parametrize("indexed", [False, True])
def test_field_separator_wins_over_matching_paths(prefix, field, suffixes, indexed):
    paths = tuple(field + suffix for suffix in suffixes)
    load = Mock(return_value=paths)
    screen, marker = io.StringIO(), uuid4().hex
    with create_pipe_input() as pipe:
        ui = _editor(pipe, screen)
        ui._session.history.append_string("/help")
        # A spreadsheet can reach a terminal as separate keys even if paths have already been indexed.
        pipe.send_text(prefix + field + "\t" + marker + "\r")
        with pytest.raises(prompt_privacy.SensitivePrompt):
            ui.read("repo", ".", "model", paths if indexed else (), load_paths=load)
        load.assert_not_called()
        assert ui._session.history.get_strings() == ["/help"]
        assert not ui._session.default_buffer.text
        assert not ui._session.app.clipboard.get_data().text
        pipe.send_text("\x1b[A\r")
        assert ui.read("repo", ".", "model") == "/help"
    assert marker[:8] not in screen.getvalue()


def test_tab_still_completes_an_unambiguous_prefix_of_the_same_path():
    with create_pipe_input() as pipe:
        ui = _editor(pipe, io.StringIO())
        load = Mock(return_value=("token_parser.py",))
        pipe.send_text("/read tok\t\r")
        assert ui.read("repo", ".", "model", load_paths=load) == "/read token_parser.py"
        load.assert_called_once_with()


@pytest.mark.parametrize("line", [
    "curl --cookie cookies.txt https://example.invalid",
    "curl.exe --cookie='jar.cookies' https://example.invalid",
    "curl --cookie C:\\dados\\sessao.jar https://example.invalid",
    "Como trocar minha senha atual?", "A senha era inválida", "Meu token atual é válido?",
    "A senha do banco de dados é validada?", "How do I change my current password?",
    "WIFI:T:nopass;S:Demo;P:;;", "WIFI:T:WPA;S:Demo;P:<redacted>;;",
])
@pytest.mark.parametrize("paste", [False, True])
def test_non_secret_arguments_still_work_key_by_key_or_pasted(line, paste):
    with create_pipe_input() as pipe:
        ui = _editor(pipe, io.StringIO())
        pipe.send_text(("\x1b[200~" + line + "\x1b[201~" if paste else line) + "\r")
        assert ui.read("repo", ".", "model") == line


@pytest.mark.parametrize("template", [
    "/vault {}", "/cofre {}", "cofre {}", "vault {}", "/ask /vault {}",
    "curl --cookie sid={}.txt", "curl --cookie='id={}.jar'", "curl --cookie cookies.txt --cookie sid={}",
    "--cookie {}.txt", "curl --cookie '{}.txt", "curl --cookie cookies.txt={}", "curl -b sid={}.txt",
    "WIFI:S:Demo;P:{};;", "A senha era {}", "Senha do banco de dados: {}", "Código de login: {}",
])
def test_a_value_cannot_hide_behind_a_filename_or_status(template):
    marker = uuid4().hex
    line = template.format(marker)
    assert prompt_privacy.sensitive_entry(line)
    with create_pipe_input() as pipe:
        screen = io.StringIO()
        ui = _editor(pipe, screen)
        pipe.send_text(line + "\r")
        with pytest.raises(prompt_privacy.SensitivePrompt):
            ui.read("repo", ".", "model")
        assert not ui._session.history.get_strings()
        assert not ui._session.default_buffer.text
        assert not ui._session.app.clipboard.get_data().text
        assert marker[:8] not in screen.getvalue()
