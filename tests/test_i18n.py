"""The interface language: which one, what is translated and what never changes."""
import ast
import io
import json
import re
import time
from contextlib import redirect_stdout
from pathlib import Path

import pytest

from anaconda_harness import commands, i18n, motion, theme
from anaconda_harness.commands import parse_command
from anaconda_harness.display import human_error

PACKAGE = Path(i18n.__file__).parent
CATALOGUE = json.loads((PACKAGE / "ui_pt.json").read_text(encoding="utf-8"))
_HOLE = re.compile(r"\{#?\}")


@pytest.fixture
def portuguese(monkeypatch):
    monkeypatch.setenv(i18n.ENVIRONMENT, "pt")


@pytest.fixture(autouse=True)
def keep_session_choice():
    before = i18n._choice
    yield
    i18n._choice = before


# ---------------------------------------------------------------- which language


@pytest.mark.parametrize("variables,interface,reply", [
    ({}, "en", "English"), ({"LANG": "C"}, "en", "English"), ({"LANG": "pt_BR.UTF-8"}, "pt", "Portuguese"),
    ({"LANG": "pt"}, "pt", "Portuguese"), ({"LANG": "es_ES.UTF-8"}, "en", "Spanish"), ({"LANG": "ja_JP"}, "en", "Japanese"),
    ({"LANG": "xx_XX"}, "en", "English"),
    ({"LANG": "pt_BR", "LC_ALL": "en_US.UTF-8"}, "en", "English"),
    ({"LANG": "en_US", "LC_MESSAGES": "pt_PT@euro"}, "pt", "Portuguese"),
    ({"LANG": "pt_BR", "ANACONDA_LANG": "en"}, "en", "English"),
    ({"LANG": "en_US", "ANACONDA_LANG": "pt-BR"}, "pt", "Portuguese"),
    ({"LANG": "pt_BR", "ANACONDA_LANG": "auto"}, "pt", "Portuguese"),
    ({"LANG": "pt_BR", "ANACONDA_LANG": "klingon"}, "pt", "Portuguese"),
])
def test_the_language_follows_the_choice_then_the_system(monkeypatch, variables, interface, reply):
    for name in ("LC_ALL", "LC_MESSAGES", "LANG", i18n.ENVIRONMENT):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(i18n.sys, "platform", "linux")
    for name, value in variables.items():
        monkeypatch.setenv(name, value)
    assert (i18n.language(), i18n.reply_language()) == (interface, reply)


def test_the_session_command_changes_the_interface_and_reports_it(capsys):
    from anaconda_harness import terminal

    session = terminal.Session()
    session.execute("/language pt")
    assert "Idioma da interface: português" in capsys.readouterr().out
    session.execute("/idioma")
    assert "O modelo responde no idioma da sua pergunta." in capsys.readouterr().out
    session.execute("/idioma en")
    assert "Interface language: English" in capsys.readouterr().out
    with pytest.raises(ValueError, match="Use /idioma"):
        session.execute("/idioma klingon")
    assert i18n.language() == "en"


def test_a_formal_review_writes_in_the_operator_language(monkeypatch):
    from anaconda_harness.review import render_prompt

    assert "Write in English." in render_prompt({"a.py": "x = 1\n"})
    monkeypatch.setenv(i18n.ENVIRONMENT, "pt")
    prompt = render_prompt({"a.py": "'Write in English.'\n"})
    assert "Write in Portuguese." in prompt
    assert prompt.count("Write in English.") == 1  # the one in the source


# ---------------------------------------------------------------- the catalogue


def test_catalogue_entries_keep_their_holes_and_never_match_plain_data():
    for source, target in CATALOGUE.items():
        holes = len(_HOLE.findall(source))
        assert {int(number) for number in re.findall(r"\{(\d+)\}", target)} == set(range(holes)), source
        assert target.format(*["x"] * holes)
        assert target != source, source
        assert not re.fullmatch(r"[a-z]+", source), f"{source!r} can be a folder or a file"
        assert re.search(r"[A-Za-z]{2}", _HOLE.sub("", source)), source


def test_catalogue_commands_exist_and_use_their_portuguese_name():
    known = {*commands.COMMANDS, *commands.ENGLISH_COMMANDS, *commands.ENGLISH_HELP, *commands.SHORTCUTS,
             *commands.PORTUGUESE_NAMES.values(), *commands.FOCUS_COMMANDS}
    for source, target in CATALOGUE.items():
        for name in re.findall(r"(?<![\w/.<])/[a-z-]+", target):
            assert name in known, (name, target)
            assert commands.portuguese_name(name) == name, (name, target)


_CALLS = {"Title", "Line", "Field", "Note", "Item", "ask", "_ask", "_working", "_entry", "announce", "activity", "Completion",
          "ValueError", "LedgerError", "Cancelled", "ProviderError"}
_ENGLISH = re.compile(r"\b(the|of|to|is|are|not|no|with|for|from|this|that|your|you|nothing|only|selected|invalid|choose|"
                      r"enter|cannot|before|after|unavailable|current|missing|unknown|must|see|check)\b", re.I)
_PORTUGUESE = re.compile(r"[ãõçáéíóúâêôà]|\b(para|uma?|com|os|as|do|da|dos|das|na|em|por|sem|nenhum|nada|foi|ou|que|se|"
                         r"mais|arquivos?|linhas?|digite|escopo|exigem?|falha|aspas|exemplo)\b", re.I)
# Command-line tools with their own output, and text for another program.
_SEPARATE = {"rsi.py", "experiment.py", "experiment_purple.py", "purple_cli.py", "updater.py", "codex.py", "claude_code.py"}


def _literals(tree):
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            text = "".join(part.value if isinstance(part, ast.Constant) else "\0" for part in node.values)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and not isinstance(parents.get(node), ast.JoinedStr):
            text = node.value
        else:
            continue
        child, parent = node, parents.get(node)
        while isinstance(parent, (ast.IfExp, ast.BinOp)):
            child, parent = parent, parents.get(parent)
        if isinstance(parent, ast.Call) and parent.func is not child:
            name = parent.func.id if isinstance(parent.func, ast.Name) else getattr(parent.func, "attr", "")
            if name in _CALLS:
                yield node.lineno, text


def test_every_english_message_has_a_portuguese_one(portuguese):
    """A new message in English needs an entry in ui_pt.json."""
    missing = []
    for path in sorted(PACKAGE.glob("*.py")):
        if path.name in _SEPARATE:
            continue
        for line, text in _literals(ast.parse(path.read_text(encoding="utf-8-sig"))):
            if len(text) < 12 or len(_ENGLISH.findall(text)) <= len(_PORTUGUESE.findall(text)) or text.endswith(("from ", ": ", "\0")):
                continue
            if text.startswith("\0 \0 "):
                continue  # an error assembled from parts; test_errors_quote_the_portuguese_command covers those
            samples = [text.replace("\0", value) for value in ("7", "x.py", "/analyze")]
            if all(i18n.tr(sample) == sample for sample in samples):
                missing.append(f"{path.name}:{line}: {text}")
    assert not missing, "\n".join(missing)


def test_every_counted_noun_has_a_portuguese_one(portuguese):
    for path in sorted(PACKAGE.glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8-sig"))):
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "_count" and len(node.args) == 3:
                for number, noun in enumerate((node.args[1].value, node.args[2].value), 1):
                    shown = i18n.tr(f"{number} {noun}")
                    assert shown != f"{number} {noun}" or noun.startswith(("arquivo", "condiç", "observaç", "pendente")), noun


# ---------------------------------------------------------------- translation


def _shown(*blocks, rich=False):
    mode = theme.Mode(rich=rich, width=100)
    if rich:
        return theme.render_text(blocks, mode)
    stream = io.StringIO()
    theme.emit(*blocks, stream=stream)
    return stream.getvalue()


@pytest.mark.parametrize("rich", [False, True])
def test_blocks_speak_portuguese_and_data_stays(portuguese, rich):
    shown = _shown(
        theme.Title("Context window"), theme.Field("Scope", "root"), theme.Field("Scope", "src"),
        theme.Note("Cleared the chat and cached context.", "ok"),
        theme.Commands((("/read PATH", "Clear the chat and cached context."),)),
        theme.Spans((("title", "Answer"),)), theme.Spans((("title", "Answer"),), data=True),
        theme.Spans((("accent", "Answer.md"), ("", "  Answer"))),
        theme.Field("Repository", "Context window", data=True), theme.Line("Cancelled. Nothing was sent.", hard=True), rich=rich)
    assert "Janela de contexto" in shown and "raiz" in shown and "src" in shown
    assert "/ler CAMINHO" in shown and "Resposta" in shown and "Repositório" in shown
    # Marked as data: an answer, code, a path or a value from a record.
    assert "\nAnswer\n" in shown and "Answer.md  Answer" in shown
    assert "Context window" in shown and "Cancelled. Nothing was sent." in shown


def test_english_keeps_the_source_text():
    assert _shown(theme.Title("Context window"), theme.Field("Scope", "root")) == "\nContext window\nScope: root\n"


@pytest.mark.parametrize("text", ["source", "files", "off", "/analyze", "/test", "src/Answer.py", "", "ação", "3 files",
                                  "Answer the question in this file and nothing else"])
def test_paths_and_words_of_the_operator_are_not_messages(portuguese, text):
    assert i18n.tr(text) in {text, "3 arquivos"}


def test_errors_quote_the_portuguese_command(portuguese):
    assert human_error("Use /implement [--preview] [--target=PATH] TEXT.", console=True) == (
        "Use /implementar [--previa] [--alvo=CAMINHO] TEXTO.")
    assert human_error("/cache takes no arguments. See /help cache.", console=True) == (
        "/cache não recebe argumentos. Veja /ajuda cache.")
    assert human_error("Use anaconda read PATH[:LINE].", console=False) == "Use anaconda ler CAMINHO[:LINHA]."
    assert human_error("[Errno 2] No such file or directory: 'a b.json'", console=True) == "Arquivo não encontrado: a b.json"


def test_every_command_spelling_works_in_both_languages(monkeypatch):
    for language in i18n.LANGUAGES:
        monkeypatch.setenv(i18n.ENVIRONMENT, language)
        for name in (*commands.ENGLISH_COMMANDS, *commands.ENGLISH_HELP, *commands.SHORTCUTS, *commands.COMMANDS):
            assert parse_command(name)[0] in commands.COMMANDS
            assert commands.command_name(commands.portuguese_name(name)) == commands.command_name(name)
    assert parse_command("/help") == ("/ajuda", "english")
    monkeypatch.setenv(i18n.ENVIRONMENT, "pt")
    assert parse_command("/help") == ("/ajuda", "") and parse_command("/help read") == ("/ajuda", "read")


def test_help_can_still_be_read_in_english(portuguese, capsys):
    from anaconda_harness import terminal

    session = terminal.Session()
    session.execute("/ajuda english")
    assert "Session commands" in capsys.readouterr().out
    session.execute("/help")
    assert "Comandos da sessão" in capsys.readouterr().out
    session.execute("/help keys")
    assert commands.KEYS_TOPIC in capsys.readouterr().out
    session.execute("/help read")
    shown = capsys.readouterr().out
    assert "/ler CAMINHO[:LINHA]" in shown and "ler o arquivo em HEAD" in shown


def test_completion_offers_one_spelling_per_command(portuguese):
    from prompt_toolkit.completion import CompleteEvent
    from prompt_toolkit.document import Document

    from anaconda_harness.console_ui import _ConsoleCompleter
    from anaconda_harness.terminal_views import completion_commands

    completer = _ConsoleCompleter(completion_commands())

    def offered(text):
        return [item.text for item in completer.get_completions(Document(text), CompleteEvent())]

    every = offered("/")
    assert {commands.command_name(name) for name in every} >= set(commands.COMMANDS)
    assert {"/analisar", "/janela", "/achados", "/idioma"} <= set(every)
    assert not {"/analyze", "/window", "/findings", "/help"} & set(every)
    assert offered("/analy") == ["/analyze"]  # the English spelling, once typed
    assert offered("/compactar ") == ["previa", "manter"]
    assert offered("/compactar previa manter 3") == ["3"] and offered("/idioma ") == ["pt", "en", "auto"]


def test_compacting_accepts_portuguese_words(portuguese, capsys):
    from anaconda_harness import terminal

    session = terminal.Session()
    session.chat.history += [("pergunta " * 80, "resposta " * 80)] * 4
    session.execute("/compactar prévia manter 2")
    assert "Prévia" in capsys.readouterr().out and len(session.chat.history) == 4
    session.execute("/compactar manter 2")
    assert len(session.chat.history) == 2


def test_the_waiting_line_and_the_farewell_are_portuguese(portuguese):
    mode = theme.Mode(rich=True, color=True, unicode=True, width=80)
    waiting = motion.Waiting("Searching the local commit · Ctrl+C cancels", m=mode, output=None)
    line = "".join(text for _, text in motion.spinner_frame(3, 2.0, 80, mode, waiting.label))
    assert "Ctrl+C cancela" in line and "cancels" not in line and "Searching" not in line
    assert "Até logo" in "".join(text for _, text in motion.farewell(mode, 3, 2))


def test_json_and_exported_reports_do_not_change_with_the_language(monkeypatch, tmp_path):
    from anaconda_harness import cli
    from anaconda_harness.experiment_data import fixture_repository

    fixture_repository(tmp_path / "repo", {"a.py": "def total(x=[]):\n    return x\n"}, "language")
    shown = {}
    for language in i18n.LANGUAGES:
        monkeypatch.setenv(i18n.ENVIRONMENT, language)
        out = io.StringIO()
        with redirect_stdout(out):
            assert cli.main(["--repo", str(tmp_path / "repo"), "--scope", ".", "--search", "total", "--authorized",
                             "--ledger-dir", str(tmp_path / "p")]) == 0
        shown[language] = json.loads(out.getvalue())
    assert shown["pt"] == shown["en"]


def test_hostile_text_does_not_slow_the_catalogue(portuguese):
    texts = ["Use " * 480, "{} · " * 390, "a: " * 600, "1,234" * 390, "Use /" + "x" * 1900 + ". See " + "y" * 80, "\n" * 1900,
             " of " * 480, "Local 1 | ~" * 180]
    started = time.perf_counter()
    for text in texts:
        for _ in range(20):
            i18n.tr(text)
            i18n.usage(text)
    assert time.perf_counter() - started < 5
    assert i18n.tr("Answer" + "x" * 5000) == "Answer" + "x" * 5000
