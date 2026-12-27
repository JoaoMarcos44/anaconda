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
CATALOGUES = {name: json.loads((PACKAGE / f"ui_{name}.json").read_text(encoding="utf-8")) for name in i18n.LANGUAGES}
_HOLE = re.compile(r"\{#?\}")


@pytest.fixture
def portuguese(monkeypatch):
    monkeypatch.setenv(i18n.ENVIRONMENT, "pt")


@pytest.fixture
def english(monkeypatch):
    monkeypatch.setenv(i18n.ENVIRONMENT, "en")


@pytest.fixture(autouse=True)
def keep_session_choice():
    before = i18n._choice
    yield
    i18n._choice = before


# ---------------------------------------------------------------- which language


@pytest.mark.parametrize("variables,interface,reply", [
    ({}, "en", "English"), ({"LANG": "C"}, "en", "English"), ({"LANG": "pt_BR.UTF-8"}, "en", "English"),
    ({"LANG": "pt"}, "en", "English"), ({"LANG": "es_ES.UTF-8"}, "en", "English"), ({"LANG": "ja_JP"}, "en", "English"),
    ({"LANG": "xx_XX"}, "en", "English"),
    ({"LANG": "pt_BR", "LC_ALL": "en_US.UTF-8"}, "en", "English"),
    ({"LANG": "en_US", "LC_MESSAGES": "pt_PT@euro"}, "en", "English"),
    ({"LANG": "pt_BR", "ANACONDA_LANG": "en"}, "en", "English"),
    ({"LANG": "en_US", "ANACONDA_LANG": "pt-BR"}, "pt", "Portuguese"),
    ({"LANG": "pt_BR", "ANACONDA_LANG": "auto"}, "pt", "Portuguese"),
    ({"LANG": "es_ES.UTF-8", "ANACONDA_LANG": "auto"}, "en", "Spanish"),
    ({"LANG": "pt_BR", "ANACONDA_LANG": "klingon"}, "en", "English"),
])
def test_the_language_defaults_to_english_and_auto_follows_the_system(monkeypatch, variables, interface, reply):
    for name in ("LC_ALL", "LC_MESSAGES", "LANG", i18n.ENVIRONMENT):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(i18n.sys, "platform", "linux")
    for name, value in variables.items():
        monkeypatch.setenv(name, value)
    assert (i18n.language(), i18n.reply_language()) == (interface, reply)


def test_windows_ui_language_is_used_only_when_auto_is_chosen(monkeypatch):
    for name in ("LC_ALL", "LC_MESSAGES", "LANG", i18n.ENVIRONMENT):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(i18n.sys, "platform", "win32")
    monkeypatch.setattr(i18n, "_windows_language", lambda: "pt_BR")

    assert (i18n.language(), i18n.reply_language()) == ("en", "English")
    monkeypatch.setenv(i18n.ENVIRONMENT, "auto")
    assert (i18n.language(), i18n.reply_language()) == ("pt", "Portuguese")
    monkeypatch.setenv(i18n.ENVIRONMENT, "en")
    i18n.choose("auto")  # Session selection takes precedence over the environment.
    assert (i18n.language(), i18n.reply_language()) == ("pt", "Portuguese")
    i18n.choose("en")
    assert (i18n.language(), i18n.reply_language()) == ("en", "English")
    i18n.choose("pt")
    assert (i18n.language(), i18n.reply_language()) == ("pt", "Portuguese")


def test_the_session_command_changes_the_interface_and_reports_it(monkeypatch, capsys):
    from anaconda_harness import terminal

    session = terminal.Session()
    session.execute("/language pt")
    assert "Idioma da interface: português" in capsys.readouterr().out
    session.execute("/idioma")
    assert "O modelo responde no idioma da sua pergunta." in capsys.readouterr().out
    session.execute("/idioma en")
    assert "Interface language: English" in capsys.readouterr().out
    for unknown in ("klingon", "source"):
        with pytest.raises(ValueError, match="Use /idioma"):
            session.execute(f"/idioma {unknown}")
    assert i18n.language() == "en"


def test_a_formal_review_writes_in_the_operator_language(monkeypatch):
    from anaconda_harness.review import render_prompt

    assert "Write in English." in render_prompt({"a.py": "x = 1\n"})
    monkeypatch.setenv(i18n.ENVIRONMENT, "pt")
    prompt = render_prompt({"a.py": "'Write in English.'\n"})
    assert "Write in Portuguese." in prompt
    assert prompt.count("Write in English.") == 1  # the one in the source


def test_reviews_without_a_question_follow_the_default_or_explicit_auto(monkeypatch):
    from anaconda_harness.review import render_prompt

    for name in ("LC_ALL", "LC_MESSAGES", i18n.ENVIRONMENT):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LANG", "pt_BR.UTF-8")
    assert "Write in English." in render_prompt({"a.py": "x = 1\n"})
    i18n.choose("auto")
    assert "Write in Portuguese." in render_prompt({"a.py": "x = 1\n"})


def test_default_interface_keeps_the_instruction_to_follow_the_question_language(monkeypatch):
    from anaconda_harness.chat_context import ChatSettings

    monkeypatch.delenv(i18n.ENVIRONMENT, raising=False)
    monkeypatch.setenv("LANG", "pt_BR.UTF-8")
    assert i18n.language() == "en"
    assert "Use the last message's language unless told otherwise." in ChatSettings().instructions


# ---------------------------------------------------------------- the catalogue


@pytest.mark.parametrize("name", i18n.LANGUAGES)
def test_catalogue_entries_keep_their_holes_and_never_match_plain_data(name):
    for source, target in CATALOGUES[name].items():
        holes = len(_HOLE.findall(source))
        assert {int(number) for number in re.findall(r"\{(\d+)\}", target)} == set(range(holes)), source
        assert target.format(*["x"] * holes)
        assert target != source, source
        assert not re.fullmatch(r"[a-z]+", source), f"{source!r} can be a folder or a file"
        assert re.search(r"[A-Za-z]{2}", _HOLE.sub("", source)), source


def test_catalogue_commands_exist_and_use_the_name_of_their_language():
    known = {*commands.COMMANDS, *commands.ENGLISH_COMMANDS, *commands.ENGLISH_HELP, *commands.SHORTCUTS,
             *commands.PORTUGUESE_NAMES.values(), *commands.FOCUS_COMMANDS}
    for language, named in (("pt", commands.portuguese_name), ("en", commands.english_name)):
        for target in CATALOGUES[language].values():
            for name in re.findall(r"(?<![\w/.<}])/[a-z-]+", target):
                if name != "/usr":
                    assert name in known, (name, target)
                    assert named(name) == name, (name, target)


_CALLS = {"Title", "Line", "Field", "Note", "Item", "ask", "_ask", "_working", "_entry", "announce", "activity", "Completion",
          "ValueError", "LedgerError", "Cancelled", "ProviderError"}
_ENGLISH = re.compile(r"\b(the|of|to|is|are|not|no|with|for|from|this|that|your|you|nothing|only|selected|invalid|choose|"
                      r"enter|cannot|before|after|unavailable|current|missing|unknown|must|see|check)\b", re.I)
_PORTUGUESE = re.compile(r"[ãõçáéíóúâêôà]|\b(para|uma?|com|os|as|do|da|dos|das|na|em|por|sem|nenhum|nada|foi|ou|que|se|"
                         r"mais|arquivos?|linhas?|digite|escopo|exigem?|falha|aspas|exemplo)\b", re.I)
# Command-line tools with their own output, and text for another program.
_SEPARATE = re.compile(r"(?:experiment|purple)\w*\.py|(?:audit_evaluation|paired_controls|lens_verifier)\.py")


def _literals(path):
    tree = ast.parse(path.read_text(encoding="utf-8-sig"))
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


@pytest.mark.parametrize("language,own,other", [("pt", _ENGLISH, _PORTUGUESE), ("en", _PORTUGUESE, _ENGLISH)], ids=["pt", "en"])
def test_every_message_has_a_translation(monkeypatch, language, own, other):
    """A new message needs an entry in ui_pt.json when it is in English, and in ui_en.json when it is in Portuguese."""
    monkeypatch.setenv(i18n.ENVIRONMENT, language)
    missing = []
    for path in sorted(PACKAGE.glob("*.py")):
        if _SEPARATE.fullmatch(path.name):
            continue
        for line, text in _literals(path):
            if len(text) < 12 or len(own.findall(text)) <= len(other.findall(text)) or text.endswith(("from ", ": ", "\0", "| ")):
                continue
            if "\0 \0 " in text or "\0\0" in text or text.startswith("Use /"):
                continue  # assembled from parts or syntax; test_errors_quote_the_command_of_the_language covers those
            samples = [text.replace("\0", value) for value in ("7", "x.py", "/analyze", "bloqueia", "")]
            if all(i18n.tr(sample) == sample for sample in samples):
                missing.append(f"{path.name}:{line}: {text!r}")
    assert not missing, "\n".join(missing)


_PORTUGUESE_NOUNS = ("arquivo", "grupo", "condiç", "observaç", "pendente", "achado", "ligaç", "componente", "ciclo", "pasta")


def test_every_counted_noun_has_a_translation(monkeypatch):
    for path in sorted(PACKAGE.glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8-sig"))):
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "_count" and len(node.args) == 3:
                for number, noun in enumerate((node.args[1].value, node.args[2].value), 1):
                    monkeypatch.setenv(i18n.ENVIRONMENT, "en" if noun.startswith(_PORTUGUESE_NOUNS) else "pt")
                    assert i18n.tr(f"{number} {noun}") != f"{number} {noun}", noun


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


def test_blocks_speak_english(english):
    shown = _shown(theme.Title("Contexto off"), theme.Title("Plano offline"), theme.Field("Escopo", "."), theme.Field("Escopo", "src"),
                   theme.Field("Citação", "Plano offline", data=True), theme.Commands((("/ler CAMINHO", "Plano offline"),)),
                   theme.Note("Codex excedeu o limite de execução. Tente de novo; veja /diagnostico.", "error"), rich=True)
    for text in ("Offline plan", "Scope  root", "Scope  src", "Quote  Plano offline", "/read PATH",
                 "Codex exceeded the time limit. Try again or see /doctor."):
        assert text in " ".join(shown.split("\n")).replace("   ", "  ") or text in shown, text


def test_the_source_mode_of_the_tests_shows_the_texts_as_written(monkeypatch):
    monkeypatch.setenv(i18n.ENVIRONMENT, "source")
    assert _shown(theme.Title("Context window"), theme.Field("Escopo", ".")) == "\nContext window\nEscopo: .\n"


def test_severities_states_and_counts_follow_the_language(monkeypatch):
    from anaconda_harness import report_ui

    findings = [{"severity": "HIGH"}, {"severity": "LOW"}, {"severity": "LOW"}]
    for language, expected in (("pt", ("3 · 1 alto · 2 baixos", "alta", "em revisão", "em-revisao")),
                               ("en", ("3 · 1 high · 2 low", "high", "under review", "under-review"))):
        monkeypatch.setenv(i18n.ENVIRONMENT, language)
        assert (report_ui.counts(findings), report_ui.severity("HIGH")[0], report_ui.state("UNDER_REVIEW"),
                report_ui.state_word("UNDER_REVIEW")) == expected
    for typed in ("em-revisao", "Em revisão", "under-review", "UNDER_REVIEW", "under review"):
        assert report_ui.typed_state(typed) == "UNDER_REVIEW"
    assert report_ui.typed_state("verified-by-a-person") == report_ui.typed_state("verificado por humano") == "HUMAN_VERIFIED"


@pytest.mark.parametrize("answer,agrees", [("yes", True), ("sim", True), (" SIM ", True), ("y", False), ("", False), ("não", False)])
def test_every_consent_accepts_both_languages(monkeypatch, answer, agrees):
    from anaconda_harness import console_ui

    monkeypatch.setattr(console_ui, "ask", lambda prompt: answer)
    assert console_ui.agreed("Type yes to send: ") is agrees


def test_a_missing_catalogue_leaves_the_source_texts(monkeypatch, tmp_path, english):
    monkeypatch.setattr(i18n, "__file__", str(tmp_path / "i18n.py"))
    i18n._catalogue.cache_clear()
    try:
        assert i18n.tr("Plano offline") == "Plano offline"
    finally:
        i18n._catalogue.cache_clear()


@pytest.mark.parametrize("text", ["source", "files", "off", "/analyze", "/test", "src/Answer.py", "", "ação", "3 files",
                                  "Answer the question in this file and nothing else"])
def test_paths_and_words_of_the_operator_are_not_messages(portuguese, text):
    assert i18n.tr(text) in {text, "3 arquivos"}


def test_errors_quote_the_command_of_the_language(portuguese, monkeypatch):
    assert human_error("Use /implement [--preview] [--target=PATH] TEXT.", console=True) == (
        "Use /implementar [--previa] [--alvo=CAMINHO] TEXTO.")
    assert human_error("/cache takes no arguments. See /help cache.", console=True) == (
        "/cache não recebe argumentos. Veja /ajuda cache.")
    assert human_error("Use anaconda read PATH[:LINE].", console=False) == "Use anaconda ler CAMINHO[:LINHA]."
    assert human_error("[Errno 2] No such file or directory: 'a b.json'", console=True) == "Arquivo não encontrado: a b.json"
    monkeypatch.setenv(i18n.ENVIRONMENT, "en")
    assert human_error("Use /decidir ID_DO_ACHADO ESTADO NOTA.", console=True) == "Use /decide FINDING_ID STATE NOTE."
    assert human_error("unknown investigation ID", console=False) == (
        "Case ID not found. Use anaconda cases --repo PATH to see the IDs.")


@pytest.mark.parametrize("console, findings, switch", [
    (True, "/findings", "/model"),
    (False, "anaconda findings AUDIT_ID --repo PATH", "--model"),
])
def test_error_hints_match_the_interface_and_where_the_command_runs(english, console, findings, switch):
    assert human_error("HEAD mudou. Tente novamente.", console=console) == "HEAD changed. Try again."
    missing = human_error("ID do achado não encontrado: A-42.", console=console)
    assert missing == f"Finding ID not found: A-42. Use {findings} to see the IDs."
    mismatch = human_error("O Claude Code respondeu com o modelo claude-other, e não com o que você pediu. "
                           "A resposta foi descartada. Use /modelo claude-other para aceitar esse modelo.", console=console)
    assert "The answer was discarded." in mismatch
    assert f"Use {switch} claude-other to accept that model." in mismatch


@pytest.mark.parametrize("console, doctor, login", [
    (True, "/doctor", "/login sign-in"),
    (False, "anaconda doctor", "anaconda login sign-in"),
])
def test_joined_provider_errors_keep_the_whole_message_in_english(english, console, doctor, login):
    checksum = "O executável de Codex difere do checksum esperado. Confira ANACONDA_CODEX_SHA256 na distribuição oficial."
    message = ("The Codex executable differs from the expected checksum. Check ANACONDA_CODEX_SHA256 in the official distribution. "
               "This is common after a Codex update. Nothing was sent.")
    assert human_error(checksum, console=console) == f"{message} See {doctor}."
    assert human_error(checksum, console=console, in_doctor=True) == message
    failure = "O Codex registrou uma falha durante a revisão. O provedor recusou a solicitação."
    assert human_error(failure, console=console, conversation=True) == (
        "Codex recorded a failure during the chat. The provider refused the request.")
    auth = "O Codex não confirmou o login pelo ChatGPT. Use /login entrar no ANACONDA."
    assert human_error(auth, console=console) == f"Codex could not confirm the ChatGPT sign-in. Run {login}."
    assert human_error("--previa e --novo exigem anaconda criar ou implementar.", console=console) == (
        "--preview and --new-file require anaconda create or implement.")


@pytest.mark.parametrize("rich", [False, True], ids=["plain", "rich"])
@pytest.mark.parametrize("field", ["arquivos_tocados", "testes_novos", "riscos"])
def test_rejected_patch_with_duplicate_items_is_explained_in_english(english, request, capsys, rich, field):
    from anaconda_harness import implementation, patch_prompt, patch_ui

    if rich:
        request.getfixturevalue("rich_tty")
    payload = {"justificativa": "A small change.", "arquivos_tocados": ["src/soma.py"],
               "testes_novos": ["tests/test_soma.py"], "riscos": ["A small risk."],
               "patch": "diff --git a/src/soma.py b/src/soma.py\n"}
    payload[field].append(payload[field][0])
    with pytest.raises(ValueError) as rejected:
        patch_prompt.extract_response(json.dumps(payload))
    assert str(rejected.value) == f"{field} tem itens repetidos."
    result = implementation.Result("patch_" + "a" * 32, "REJEITADO", (str(rejected.value),), "", None, None)
    patch_ui._show_result(result)
    shown = capsys.readouterr().out
    assert f"{field} has duplicate items." in shown
    assert "tem itens repetidos" not in shown
    assert i18n.tr("Minha nota tem itens repetidos.") == "Minha nota tem itens repetidos."


@pytest.mark.parametrize("rich", [False, True], ids=["plain", "rich"])
def test_rejected_incomplete_patch_is_explained_in_english(english, request, capsys, rich):
    from anaconda_harness import implementation, patch_ui, patching

    if rich:
        request.getfixturevalue("rich_tty")
    literal = 'mensagem = "riscos tem itens repetidos."'
    diff = ("diff --git a/src/ação.py b/src/ação.py\n"
            "--- a/src/ação.py\n+++ b/src/ação.py\n@@ -1,2 +1,2 @@\n"
            f"-{literal}\n")
    validation = patching.validate_patch(diff, (), None)
    assert validation.reasons == ("hunk incompleto",)
    result = implementation.Result("patch_" + "a" * 32, "REJEITADO", validation.reasons, diff, None, None)
    patch_ui._show_result(result)
    shown = capsys.readouterr().out
    assert "incomplete hunk" in shown
    assert "hunk incompleto" not in shown
    assert "src/ação.py" in shown and literal in shown


@pytest.mark.parametrize("rich", [False, True], ids=["plain", "rich"])
@pytest.mark.parametrize("detail", [False, True], ids=["history", "record"])
def test_english_patch_history_translates_each_reason_before_rendering(
        english, monkeypatch, tmp_path, request, capsys, rich, detail):
    from types import SimpleNamespace
    from anaconda_harness import patch_ui

    if rich:
        request.getfixturevalue("rich_tty")
    path = "tests/ação.py"
    reason = f"teste existente não pode ser alterado: {path}; arquivo fora dos alvos do pedido: {path}"
    record = {"id": "patch_" + "a" * 32, "estado": "REJEITADO", "commit_base": "b" * 40,
              "motivo": reason, "arquivos": [path], "criado_em": "2026-01-01T00:00:00Z",
              "desfechos": {}, "recibo_provedor": None}
    monkeypatch.setattr(patch_ui, "patches", lambda _: [record])
    monkeypatch.setattr(patch_ui, "patch_record", lambda *_: record)
    patch_ui.handle_patch(SimpleNamespace(data_dir=tmp_path), "/patches", record["id"] if detail else "")
    text = " ".join(capsys.readouterr().out.split())
    assert f"an existing test cannot be changed: {path}" in text
    assert f"file outside the targets of the request: {path}" in text
    assert "arquivo fora" not in text and record["motivo"] == reason


@pytest.mark.parametrize("rich", [False, True], ids=["plain", "rich"])
def test_english_rejection_for_a_new_conftest_keeps_the_literal_path(english, request, capsys, rich):
    from anaconda_harness import implementation, patch_ui, patching
    from anaconda_harness.policy import ScopePolicy

    if rich:
        request.getfixturevalue("rich_tty")
    path = "tests/conftest.py"
    diff = (f"diff --git a/{path} b/{path}\nnew file mode 100644\n--- /dev/null\n+++ b/{path}\n"
            "@@ -0,0 +1 @@\n+flag = True\n")
    validation = patching.validate_patch(diff, ["tests/test_cart.py"], ScopePolicy())
    assert f"revisão humana obrigatória: conftest.py novo: {path}" in validation.reasons
    patch_ui._show_result(implementation.Result("patch_" + "a" * 32, "REJEITADO", validation.reasons, diff, None, None))
    text = " ".join(capsys.readouterr().out.split())
    assert f"human review required for new conftest.py: {path}" in text
    assert "revisão humana" not in text


def test_every_command_spelling_works_in_both_languages(monkeypatch):
    for language in i18n.LANGUAGES:
        monkeypatch.setenv(i18n.ENVIRONMENT, language)
        for name in (*commands.ENGLISH_COMMANDS, *commands.ENGLISH_HELP, *commands.SHORTCUTS, *commands.COMMANDS):
            assert parse_command(name)[0] in commands.COMMANDS
            assert commands.command_name(commands.portuguese_name(name)) == commands.command_name(name)
            assert commands.command_name(commands.english_name(name)) == commands.command_name(name)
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


@pytest.mark.parametrize("rich", [False, True], ids=["plain", "rich"])
def test_the_state_of_the_configuration_files_is_in_english(english, request, capsys, rich):
    """The state is one word put into the message. It stayed in Portuguese: `Explicit configuration files: ativas.`"""
    from anaconda_harness.terminal import Session

    if rich:
        request.getfixturevalue("rich_tty")
    session = Session()
    for value in ("on", "off"):
        session.execute(f"/config {value}")
        shown = re.sub(r"\x1b\[[0-9;]*m", "", capsys.readouterr().out)
        assert re.search(rf"Explicit configuration files:? +{value}\.", shown), shown
        assert "ativas" not in shown


def test_a_decimal_number_uses_the_comma_in_portuguese(monkeypatch):
    from anaconda_harness.display import kilobytes
    from anaconda_harness.i18n import tr
    monkeypatch.setenv("ANACONDA_LANG", "pt")
    assert tr("exit code 0 in 2.2 s") == "código de saída 0 em 2,2 s" and tr("Tests after review: timed out in 1,300.5 s") == "Testes depois da revisão: prazo esgotado em 1.300,5 s"
    assert tr("4.2 KB of 32 KB") == "4,2 KB de 32 KB" and tr("exit code 1.4 in 3 s") == "código de saída 1.4 em 3 s" and kilobytes(4200) == "4,2 KB"
    monkeypatch.setenv("ANACONDA_LANG", "en")
    assert tr("exit code 0 in 2.2 s") == "exit code 0 in 2.2 s" and kilobytes(4200) == "4.2 KB" and kilobytes(32000) == "32 KB"
