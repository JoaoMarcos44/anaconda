"""The up arrow: commands stay, and a question that was cancelled or failed comes back once."""
import pytest
from prompt_toolkit.input import DummyInput
from prompt_toolkit.output import DummyOutput

from anaconda_harness.console_history import CommandHistory


@pytest.mark.parametrize("line, back", [("o que faz total()?", True), ("  /implementar mude x  ", True), ("/ler src/a.py", False), ("/ajuda", False), ("", False), ("   ", False), ("a" * 4_001, False),
                                        ("minha senha é password = 'hunter2hunter2'", False)])
def test_only_what_the_arrows_do_not_have_comes_back(line, back):
    history = CommandHistory()
    history.append_string("/ajuda")
    assert history.bring_back(line) == back and history.again == (line.strip() if back else "")
    assert next(iter(history.load_history_strings())) == (line.strip() if back else "/ajuda")


@pytest.mark.parametrize("interrupt", [None, KeyboardInterrupt, EOFError])
def test_the_next_prompt_forgets_it(monkeypatch, interrupt):
    from anaconda_harness import console_ui, terminal
    ui = console_ui._ConsoleUI(terminal.completion_commands(), input=DummyInput(), output=DummyOutput())
    ui.bring_back("o que faz total()?")
    seen = []

    def prompt(*, pre_run=None):
        seen.append(ui._session.history.get_strings())
        if interrupt:
            raise interrupt
        return "/ajuda"

    monkeypatch.setattr(ui._session, "prompt", prompt)
    if interrupt:
        with pytest.raises(interrupt):
            ui.read("repo", ".", "modelo")
    else:
        assert ui.read("repo", ".", "modelo") == "/ajuda"
    assert seen == [["o que faz total()?"]] and ui._session.history.get_strings() == []


def test_a_failed_question_is_not_in_the_commands():
    history = CommandHistory()
    history.bring_back("segredo do projeto?")
    history.append_string("/ler a.py")
    assert history.get_strings() == ["/ler a.py", "segredo do projeto?"] and "segredo" not in repr(history._commands)


@pytest.mark.parametrize("label_first", [True, False])
@pytest.mark.parametrize("paste", [True, False])
@pytest.mark.parametrize("clear", ["\x15", "\x03"])  # Ctrl+U or Ctrl+C
def test_keyboard_macro_cannot_replay_a_value_without_its_label(label_first, paste, clear):
    from io import StringIO
    from uuid import uuid4

    from prompt_toolkit.data_structures import Size
    from prompt_toolkit.input.defaults import create_pipe_input
    from prompt_toolkit.output.vt100 import Vt100_Output

    from anaconda_harness import console_ui, terminal

    marker = uuid4().hex
    value = "\x1b[200~" + marker + "\x1b[201~" if paste else marker
    screen = StringIO()
    with create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe,
                                   output=Vt100_Output(screen, lambda: Size(rows=23, columns=90)))
        # Record only the value. Type the label before recording or insert it after recording has stopped.
        macro = "\x18(" + value + "\x18)"
        line = "senha=" + macro if label_first else macro + "\x01senha=\x05"
        pipe.send_text(line + clear + "\x18enext\r")
        assert ui.read("repo", ".", "model") == "next"
        assert marker[:8] not in screen.getvalue()
        assert ui._session.history.get_strings() == []


@pytest.mark.parametrize("label", ["senha", "/read senha", "/ler Chave Pix", "\x12senha", "\x13password"])
@pytest.mark.parametrize("confirm", [True, False])
def test_a_tab_read_separately_cannot_join_a_label_and_its_value(label, confirm):
    from io import StringIO
    from uuid import uuid4

    from prompt_toolkit.data_structures import Size
    from prompt_toolkit.input.defaults import create_pipe_input
    from prompt_toolkit.output.vt100 import Vt100_Output

    from anaconda_harness import console_ui, prompt_privacy, terminal

    marker = uuid4().hex
    screen = StringIO()
    with create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe,
                                   output=Vt100_Output(screen, lambda: Size(rows=23, columns=90)))
        pipe.send_text(label + "\t" + marker + "\r\r")
        if confirm:
            assert ui.confirm("Ok?") == ""
        else:
            with pytest.raises(prompt_privacy.SensitivePrompt):
                ui.read("repo", ".", "model")
        assert not ui._session.history.get_strings()
        assert marker not in ui._session.default_buffer.text
        assert marker not in ui._session.search_buffer.text
        assert marker[:8] not in screen.getvalue()


def test_a_redacted_value_can_be_typed_after_a_tab():
    from prompt_toolkit.input.defaults import create_pipe_input

    from anaconda_harness import console_ui, terminal

    with create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=DummyOutput())
        pipe.send_text("password\t<redacted>\r")
        assert ui.read("repo", ".", "model") == "password\t<redacted>"


def test_macro_still_works_for_an_ordinary_command():
    from prompt_toolkit.input.defaults import create_pipe_input

    from anaconda_harness import console_ui, terminal

    with create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=DummyOutput())
        pipe.send_text("\x18(/help\x18)\x15\x18e\r")
        assert ui.read("repo", ".", "model") == "/help"
