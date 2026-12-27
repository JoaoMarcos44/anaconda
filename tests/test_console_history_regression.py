"""Incremental searches must not bypass the console's bounded command history."""
import pytest
from prompt_toolkit.history import DummyHistory
from prompt_toolkit.input import DummyInput, create_pipe_input
from prompt_toolkit.output import DummyOutput

from anaconda_harness.console_history import CommandHistory, ProtectedSession
from tests.test_console_choices import _prompt_timeout


@pytest.mark.parametrize("keys", ["\x12", "\x1b[A" * 3 + "\x13"], ids=["reverse", "forward"])
def test_search_recalls_commands_without_recording_queries(keys):
    history = CommandHistory()
    for command in ("/help", "/read sample.py", "/status"):
        history.append_string(command)
    with create_pipe_input() as pipe, _prompt_timeout(pipe):
        session = ProtectedSession(input=pipe, output=DummyOutput(), history=history)
        # Search backwards from the empty prompt or forwards from the oldest command.
        pipe.send_text(keys + "sample\r\r")
        assert session.prompt(pre_run=session.default_buffer.load_history_if_not_yet_loaded) == "/read sample.py"
        pipe.send_text("\x12unmatched words\r\r")
        assert session.prompt(pre_run=session.default_buffer.load_history_if_not_yet_loaded) == ""

    assert history.get_strings() == ["/help", "/read sample.py", "/status", "/read sample.py"]
    assert session.search_buffer.history.get_strings() == []


@pytest.mark.parametrize("history_type", [CommandHistory, DummyHistory], ids=["console", "confirmation"])
def test_long_sessions_do_not_accumulate_a_second_unbounded_history(history_type):
    session = ProtectedSession(input=DummyInput(), output=DummyOutput(), history=history_type())
    for index in range(1024):
        session.history.append_string(f"/read src/file{index}.py")
        session.search_buffer.text = f"phrase {index}"
        session.search_buffer.append_to_history()

    expected = [f"/read src/file{index}.py" for index in range(960, 1024)] if history_type is CommandHistory else []
    assert session.history.get_strings() == expected
    assert not session.search_buffer.history.get_strings()
