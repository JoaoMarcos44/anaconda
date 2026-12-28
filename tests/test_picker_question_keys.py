"""Questions outside the model picker retain normal prompt keys."""
import threading
from unittest.mock import Mock, patch

import pytest
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from anaconda_harness import console_ui, terminal
from tests.test_console_choices import catalog, session  # noqa: F401 - synthetic fixtures


QUESTION = "Explain src/to"


def read_after_prefix(session, prefix, keys, load_paths):
    observed = False
    with patch.object(console_ui.motion, "reduced_motion", return_value=True), create_pipe_input() as source:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=source, output=DummyOutput())
        ui._session.history.append_string("/help")
        ui._session.app.ttimeoutlen = 0.05

        def observe(app):
            nonlocal observed
            if not app.is_done and not observed and ui._session.default_buffer.text == prefix:
                observed = True
                source.send_text(keys + "\r")

        ui._session.app.after_render += observe
        timeout = threading.Timer(4, lambda: source.send_text("timeout\r"))
        timeout.start()
        try:
            source.send_text(prefix)
            line = ui.read("shop", ".", session.model, picker=session.picker, model_ids=session.model_ids,
                           model_efforts=session.model_efforts, load_paths=load_paths)
        finally:
            timeout.cancel()
            timeout.join()
            ui._session.app.after_render -= observe
    assert observed, "prefix was not rendered before the deadline"
    return line


def test_question_after_models_up_recalls_command_history(session, catalog):
    session.inline_choices = True
    session.execute("/models")
    assert session.picker.kind == "model" and not session.picker.accepts(QUESTION)
    load_paths = Mock(return_value=("src/total.py",))

    assert read_after_prefix(session, QUESTION, "\x1b[A", load_paths) == "/help"
    load_paths.assert_not_called()
    session.ask.assert_not_called()


def test_question_after_models_tab_completes_path(session, catalog):
    session.inline_choices = True
    session.execute("/models")
    assert session.picker.kind == "model" and not session.picker.accepts(QUESTION)
    load_paths = Mock(return_value=("src/total.py",))

    assert read_after_prefix(session, QUESTION, "\t", load_paths) == "Explain src/total.py"
    load_paths.assert_called_once_with()
    session.ask.assert_not_called()


def test_model_prefix_up_still_selects_the_matching_row(session, catalog):
    session.inline_choices = True
    session.execute("/models")
    assert session.picker.accepts("gpt-6.3")
    load_paths = Mock(return_value=("src/total.py",))

    assert read_after_prefix(session, "gpt-6.3", "\x1b[A", load_paths) == "2"
    load_paths.assert_not_called()
    session.ask.assert_not_called()


@pytest.mark.parametrize("kind,commands", [
    ("effort-model", ("/effort",)),
    ("effort", ("/effort", "2")),
    ("skill", ("/skill",)),
])
@pytest.mark.parametrize("keys", ["\t", "\x1b[A"], ids=["tab", "up"])
def test_other_pickers_keep_question_like_input_local(session, catalog, kind, commands, keys):
    session.inline_choices = True
    for command in commands:
        session.execute(command)
    picker = session.picker
    assert picker.kind == kind and picker.accepts(QUESTION)
    load_paths = Mock(return_value=("src/total.py",))

    line = read_after_prefix(session, QUESTION, keys, load_paths)
    assert line == QUESTION
    load_paths.assert_not_called()
    with pytest.raises(ValueError):
        session.execute(line)
    assert session.picker is picker
    session.ask.assert_not_called()
