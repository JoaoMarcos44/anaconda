"""Focused local help and provider-correct welcome text without authentication."""
import io
import sys
import unicodedata

import pytest
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.data_structures import Size
from prompt_toolkit.document import Document
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput
from prompt_toolkit.utils import get_cwidth

from anaconda_harness import repository_actions
from anaconda_harness import claude_code, cli, codex, console_ui, conversation, terminal
from anaconda_harness.commands import COMMANDS, COMMAND_GROUPS, command_name, shown_description


NEEDED = {"/casos", "/caso", "/caso-retomar", "/caso-exportar"}


@pytest.fixture(autouse=True)
def local_only(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("help or welcome attempted a login, client or source operation")

    monkeypatch.setattr(codex, "login_chatgpt", unexpected)
    monkeypatch.setattr(codex, "logged_in", unexpected)
    monkeypatch.setattr(codex, "complete", unexpected)
    monkeypatch.setattr(claude_code, "authentication_status", unexpected)
    monkeypatch.setattr(claude_code, "complete", unexpected)
    monkeypatch.setattr(terminal.Session, "ask", unexpected)
    monkeypatch.setattr(terminal.Session, "audit", unexpected)
    monkeypatch.setattr(repository_actions, "inventory", unexpected)
    monkeypatch.setattr(terminal, "interactive_console", lambda _: None)


def commands_in(text):
    return {command_name(line.split()[0]) for line in text.splitlines() if line.strip().startswith("/")}


@pytest.mark.parametrize("entry", ["tui", "cli"])
@pytest.mark.parametrize("topic", ["investigação", "investigacao", "INVESTIGAÇÃO", "investigações", "investigacoes"])
def test_group_help_finds_required_commands_with_fewer_lines(entry, topic, capsys):
    session = terminal.Session()
    if entry == "tui":
        session.execute("/ajuda")
    else:
        assert cli.main(["ajuda"]) == 0
    full = capsys.readouterr().out
    if entry == "tui":
        session.execute(f"/ajuda {topic}")
    else:
        assert cli.main(["ajuda", topic]) == 0
    focused = capsys.readouterr().out
    assert NEEDED <= commands_in(full)
    assert commands_in(focused) == set(COMMAND_GROUPS["Investigações"])
    assert NEEDED <= commands_in(focused)
    assert len(focused.splitlines()) == 7
    assert len(focused.splitlines()) < len(full.splitlines()) / 2


def test_full_catalog_and_every_existing_command_topic_remain_available(capsys):
    session = terminal.Session()
    session.execute("/ajuda")
    assert commands_in(capsys.readouterr().out) == set(COMMANDS)
    for name in COMMANDS:
        for topic in (name, name.lstrip("/")):
            session.execute(f"/ajuda {topic}")
            console = capsys.readouterr().out
            assert terminal._usage(name)[0] in console and shown_description(name) in console  # cycle 5: displayed text
            assert cli.main(["ajuda", topic]) == 0
            assert capsys.readouterr().out == console


def test_read_help_describes_line_references_without_changing_command_parameter(capsys):
    assert COMMANDS["/ler"][0] == "CAMINHO"
    terminal.Session().execute("/ajuda ler")
    console = capsys.readouterr().out
    assert "CAMINHO:LINHA" in console
    assert cli.main(["ajuda", "ler"]) == 0
    assert capsys.readouterr().out == console


@pytest.mark.parametrize("prefix", ["/ajuda inv", "ajuda inv", "/ajuda investigac"])
def test_tab_completion_discovers_an_executable_group_topic(prefix, capsys):
    completer = console_ui._ConsoleCompleter({name: description for name, (_, description) in COMMANDS.items()})
    completions = list(completer.get_completions(Document(prefix), CompleteEvent(completion_requested=True)))
    choices = [item for item in completions if item.text in {"investigação", "investigacao"}]
    assert len(choices) == 1
    chosen = choices[0]
    command = prefix[:len(prefix) + chosen.start_position] + chosen.text
    terminal.Session().execute(command)
    assert NEEDED <= commands_in(capsys.readouterr().out)


class WidthOutput(DummyOutput):
    def __init__(self, width):
        self.width = width

    def get_size(self):
        return Size(rows=24, columns=self.width)


def welcome(provider, width, monkeypatch, capsys):
    if width is None:
        monkeypatch.setattr(sys, "stdin", io.StringIO("/sair\n"))
        assert cli.main(["--console", "--provider", provider]) == 0
        return capsys.readouterr().out
    fragments = []
    with create_pipe_input() as pipe:
        console = console_ui._ConsoleUI({name: description for name, (_, description) in COMMANDS.items()},
                                        input=pipe, output=WidthOutput(width))
        monkeypatch.setattr(console, "_print", lambda value: fragments.extend(value))
        monkeypatch.setattr(console, "read", lambda *args, **kwargs: "/sair")
        monkeypatch.setattr(terminal, "interactive_console", lambda _: console)
        assert cli.main(["--console", "--provider", provider]) == 0
    capsys.readouterr()
    return "".join(text for _, text in fragments)


@pytest.mark.parametrize("provider", ["codex", "claude-code"])
@pytest.mark.parametrize("width", [None, 24, 60, 100], ids=["text", "24", "60", "100"])
def test_welcome_login_matches_selected_provider_without_extra_actions(provider, width, monkeypatch, capsys):
    text = welcome(provider, width, monkeypatch, capsys)
    expected = "/login claude-code" if provider == "claude-code" else "/login sign-in"
    other = "/login sign-in" if provider == "claude-code" else "/login claude-code"
    assert expected in text and other not in text
    actions = [line.split()[0] for line in text.splitlines() if line.lstrip().startswith("/")]
    steps = ["/login", "/analyze", "/skill", "/help"]
    if provider == "codex" and width == 24:
        steps.insert(-1, "/effort")
    assert actions == steps
    if width is not None:
        assert text.count("/effort") == int(provider == "codex")
        assert all(get_cwidth(line) <= width for line in text.splitlines())


@pytest.mark.parametrize("width", [None, 24, 60, 100], ids=["text", "24", "60", "100"])
def test_welcome_exposes_the_case_help_journey(width, monkeypatch, capsys):
    text = welcome("codex", width, monkeypatch, capsys)
    assert any(line.split()[:1] == ["/help"] for line in text.splitlines())
    terminal.Session().execute("/help")
    assert "/cases" in capsys.readouterr().out
    terminal.Session().execute("/ajuda")
    assert "/ajuda investigação" in " ".join(capsys.readouterr().out.split())


def test_provider_command_remains_a_local_selection(capsys):
    session = terminal.Session()
    for provider in ("claude-code", "codex"):
        session.execute(f"/provedor {provider}")
        assert session.provider == provider
        session.execute("/provedor")
    assert "Destination" in capsys.readouterr().out

@pytest.mark.parametrize("title", COMMAND_GROUPS)
@pytest.mark.parametrize("accentless", [False, True], ids=["title", "without-accents"])
@pytest.mark.parametrize("entry", ["tui", "cli"])
def test_every_published_group_title_opens_exact_individual_help(title, accentless, entry, capsys):
    session = terminal.Session()
    session.execute("/ajuda")
    assert title in capsys.readouterr().out.splitlines()
    expected = []
    for name in COMMAND_GROUPS[title]:
        session.execute(f"/ajuda {name}")
        expected.append(capsys.readouterr().out)
    topic = "".join(char for char in unicodedata.normalize("NFD", title) if not unicodedata.combining(char)) if accentless else title
    if entry == "tui":
        session.execute(f"/ajuda {topic}")
    else:
        assert cli.main(["ajuda", topic]) == 0
    assert capsys.readouterr().out == "".join(expected)


@pytest.mark.parametrize("title", COMMAND_GROUPS)
def test_tab_suggests_one_natural_executable_topic_for_each_group(title, capsys):
    prefix = "/ajuda " + title.casefold()[:3]
    completer = console_ui._ConsoleCompleter({name: description for name, (_, description) in COMMANDS.items()})
    completions = list(completer.get_completions(Document(prefix), CompleteEvent(completion_requested=True)))
    choices = [item for item in completions if item.display_meta_text == title]
    assert len(choices) == 1
    natural = "investiga\u00e7\u00e3o" if title == "Investiga\u00e7\u00f5es" else title.casefold()
    assert choices[0].text == natural
    command = prefix[:len(prefix) + choices[0].start_position] + choices[0].text
    terminal.Session().execute(command)
    assert commands_in(capsys.readouterr().out) == set(COMMAND_GROUPS[title])

def test_budget_unit_is_explicit_in_help_completion_toolbar_and_prompt_guide(capsys):
    session = terminal.Session()
    for topic in ("orcamento", "/orcamento"):
        session.execute(f"/ajuda {topic}")
        console = capsys.readouterr().out
        assert "/orcamento [BYTES]" in console and "bytes UTF-8" in console
        assert cli.main(["ajuda", topic]) == 0
        assert capsys.readouterr().out == console
    completer = console_ui._ConsoleCompleter({name: description for name, (_, description) in COMMANDS.items()})
    for prefix in ("/orc", "orc"):
        choices = list(completer.get_completions(Document(prefix), CompleteEvent(completion_requested=True)))
        choice = next(item for item in choices if item.text.lstrip("/") == "orcamento")
        assert "bytes UTF-8" in choice.display_meta_text
    with create_pipe_input() as pipe:
        output = WidthOutput(80)
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=output)
        ui._session.default_buffer.reset(document=Document("/orcamento"))
        for width in (80, 120):
            output.width = width
            text = "".join(value for _, value in ui._toolbar())
            assert "/orcamento [BYTES]" in text and "bytes UTF-8" in text
            assert get_cwidth(text) <= width
    row = next(line for line in conversation._GUIDE.splitlines() if line.startswith("/budget "))
    assert row == "/budget [BYTES]"
