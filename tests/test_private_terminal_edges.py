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
