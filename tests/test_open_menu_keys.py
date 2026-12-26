"""Only an obsolete list of Git paths may interfere with the editor's usual keys."""
from io import StringIO

import pytest
from prompt_toolkit.buffer import CompletionState
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.data_structures import Size
from prompt_toolkit.document import Document
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output.vt100 import Vt100_Output

from anaconda_harness import console_ui, path_completion, policy, terminal
from anaconda_harness.experiment_data import fixture_repository


@pytest.mark.parametrize("revoke", [False, True])
@pytest.mark.parametrize("key, selected, expected", [
    ("\t", False, "a.py"), ("\x1b[Z", False, "c.py"), ("\x1b[A", False, "c.py"), ("\x1b[B", False, "a.py"),
    ("\r", False, ""), ("\r", True, "a.py"), ("\x1b[D", True, "a.py"), ("\x1b[C", True, "a.py"),
], ids=["tab", "backtab", "up", "down", "enter", "selected-enter", "selected-left", "selected-right"])
def test_only_a_stale_source_menu_is_cancelled_before_accepting_a_choice(tmp_path, monkeypatch, revoke, key, selected, expected):
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    paths = ["src/a.py", "src/b.py", "src/c.py"]
    fixture_repository(repo, {path: "x = 1\n" for path in paths}, "Editor")
    session = terminal.Session(repo=repo, scope="src", data_dir=profile)
    original = Document("/read src/")
    with create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe,
                                   output=Vt100_Output(StringIO(), lambda: Size(rows=22, columns=96)))
        prompt = ui._session.prompt

        def open_menu(*, pre_run):
            def prepare():
                pre_run()
                buffer = ui._session.default_buffer
                buffer.document = original
                choices = list(ui._completer.get_completions(original, CompleteEvent(completion_requested=True)))
                assert [item.text for item in choices] == paths
                buffer.complete_state = CompletionState(original, choices)
                if selected:
                    buffer.go_to_completion(0)
                if revoke:
                    policy.set_policy(profile, repo, ["src"], [paths[0], paths[-1]], False)
                # If Enter cancels the selection, a second Enter accepts the original prefix.
                pipe.send_text(key if key == "\r" and not (selected and revoke) else key + "\r")
            return prompt(pre_run=prepare)

        monkeypatch.setattr(ui._session, "prompt", open_menu)
        line = ui.read(repo, "src", session.model, scope_root="src", menu=path_completion.Menu(session))
        assert line == original.text + ("" if revoke else expected)
        assert ui._session.history.get_strings() == [line]


def test_ordinary_editing_and_history_do_not_query_the_source_menu(monkeypatch):
    menu = path_completion.Menu(terminal.Session())
    monkeypatch.setattr(menu, "paths", lambda: pytest.fail("unexpected source lookup"))
    with create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe,
                                   output=Vt100_Output(StringIO(), lambda: Size(rows=22, columns=96)))
        ui._session.history.append_string("/help")
        pipe.send_text("\x1b[A\r")
        assert ui.read("repo", ".", "model", menu=menu) == "/help"
        pipe.send_text("\x1b[A\x1b[Bab\x1b[DX\x1b[CY\r")
        assert ui.read("repo", ".", "model", menu=menu) == "aXbY"
