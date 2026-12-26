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
