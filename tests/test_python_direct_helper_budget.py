"""Check serialized Python source variants at conversation budget boundaries."""

import ast
from hashlib import sha256
from unittest.mock import Mock

import pytest

from anaconda_harness import conversation, python_bindings, python_closure, slicing, terminal
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope, Prompt, SourceContext
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.ledger import recent_attempts


PATH = "src/valores.py"
BODY = (6, 7)
MODULE = (1, 2, *BODY)
HELPER = (1, 2, 3, 4, *BODY)
QUESTION = f"Confira calcular() no arquivo {PATH}."


def defined_on(source, numbers):
    """R7/R3(b): a name whose def, class or module assignment is on the sent rows is not external."""
    tree = ast.parse(source)
    names = {node.name for node in tree.body
             if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.lineno in numbers}
    return names | {target.id for node in tree.body if isinstance(node, ast.Assign) and node.lineno in numbers
                    for target in node.targets if isinstance(target, ast.Name)}


@pytest.fixture
def contexts(tmp_path, request):
    newline = getattr(request, "param", "\n")
    source = ("import math\n"
              "LIMITE = 3\n"
              "def helper(valor):\n"
              "    return valor  # ação 🌱\n"
              + "# " + "x" * 3000 + "\n"
              + "def calcular(valor):\n"
              "    return helper(math.ceil(valor)) + LIMITE\n").replace("\n", newline)
    repo = tmp_path / "repo"
    fixture_repository(repo, {PATH: source}, "budget fixture")
    scope = GitScope(repo, PATH, tmp_path / "profile")
    revision = scope.revision()
    lines = source.splitlines()

    def context(numbers):
        payload = {"path": PATH, "lines": [(n, lines[n - 1]) for n in numbers],
                   "external_names": [name for name in ("LIMITE", "helper", "math")
                                      if name not in defined_on(source, numbers)]}
        text = conversation._numbered_source("alvo", payload)
        return SourceContext(revision, (PATH,), text, tuple(numbers))

    return scope, {"body": context(BODY), "module": context(MODULE), "helper": context(HELPER)}


def wire_size(context, question=QUESTION):
    return Prompt(ChatSettings().instructions, context, conversation._messages([], question)).size()


@pytest.mark.parametrize("contexts", ["\n", "\r\n"], indirect=True, ids=["lf", "crlf"])
@pytest.mark.parametrize(("boundary", "offset", "expected"), [
    ("helper", 0, "helper"),
    ("helper", -1, "module"),
    ("module", 0, "module"),
    ("module", -1, "body"),
    ("body", 0, "body"),
    ("body", -1, None),
])
def test_python_context_fits_exact_serialized_boundaries(contexts, monkeypatch, boundary, offset, expected):
    scope, choices = contexts
    assert wire_size(choices["body"]) < wire_size(choices["module"]) < wire_size(choices["helper"])
    settings = ChatSettings(budget=wire_size(choices[boundary]) + offset)
    sent = []
    confirm = Mock(return_value=True)

    def submit(prompt, settings, *, authorized, data_dir):
        sent.append((prompt.text, prompt.sources))
        return "Resposta local.", None, {}

    monkeypatch.setattr(Prompt, "submit", submit)
    chat = Conversation()
    if expected is None:
        with pytest.raises(ValueError, match="orçamento"):
            chat.ask(QUESTION, settings, scope, confirm=confirm)
        assert not sent and not chat.history
        confirm.assert_not_called()
        return

    result = chat.ask(QUESTION, settings, scope, confirm=confirm)
    assert len(sent) == 1
    wire, selected = sent[0]
    assert selected.text == choices[expected].text and selected.lines == choices[expected].lines
    assert result["prompt_bytes"] == len(wire.encode("utf-8")) <= settings.budget
    confirm.assert_called_once_with(selected)


def test_followup_drops_only_the_helper_then_the_module_without_reparsing(contexts, monkeypatch):
    scope, choices = contexts
    settings = ChatSettings(budget=wire_size(choices["helper"]))
    parsed = Mock(wraps=slicing.parse_source)
    numbered = Mock(wraps=conversation._numbered_source)
    for layer in (slicing, python_bindings, python_closure):
        monkeypatch.setattr(layer, "parse_source", parsed)
    monkeypatch.setattr("anaconda_harness.chat_context._numbered_source", numbered)
    sent = []
    confirm = Mock(return_value=True)

    def submit(prompt, settings, *, authorized, data_dir):
        sent.append((prompt.text, prompt.sources))
        return "Resposta local.", None, {}

    monkeypatch.setattr(Prompt, "submit", submit)
    chat = Conversation()
    first = chat.ask(QUESTION, settings, scope, confirm=confirm)
    assert sent[-1][1].text == choices["helper"].text
    assert first["prompt_bytes"] == settings.budget
    assert parsed.call_count == 1 and numbered.call_count == 2

    second = chat.ask(QUESTION + "?", settings, scope, confirm=confirm)
    assert sent[-1][1].text == choices["module"].text
    assert second["prompt_bytes"] == len(sent[-1][0].encode("utf-8")) <= settings.budget
    assert parsed.call_count == 1 and numbered.call_count == 3

    extra = wire_size(choices["helper"]) - wire_size(choices["module"])
    third = chat.ask(QUESTION + " " + "x" * extra, settings, scope, confirm=confirm)
    assert sent[-1][1].text == choices["body"].text
    assert third["prompt_bytes"] == len(sent[-1][0].encode("utf-8")) <= settings.budget
    assert parsed.call_count == 1 and numbered.call_count == 3
    assert chat.builds == 1 and chat.hits == 2
    confirm.assert_called_once_with(chat.context)


@pytest.mark.parametrize("target", ["module", "body"])
def test_history_keeps_newest_turn_after_multiple_source_fallbacks(monkeypatch, target):
    body = SourceContext(None, (PATH,), "corpo 🌱")
    module = SourceContext(None, body.paths, body.text + " módulo λ" * 40, base_context=body)
    helper = SourceContext(None, body.paths, module.text + " auxiliar á" * 40, base_context=module)
    chosen = {"module": module, "body": body}[target]
    richer = {"module": helper, "body": module}[target]
    history = [("anterior", "resposta antiga"), ("nova", "resposta nova")]
    question = "Continuar?"
    system = ChatSettings().instructions
    expected = Prompt(system, chosen, conversation._messages(history[-1:], question)).text
    budget = len(expected.encode("utf-8"))
    assert budget < Prompt(system, richer, conversation._messages([], question)).size()
    prompt = Prompt(system, helper, conversation._messages(history, question))
    serialized = Mock(wraps=conversation._json)
    monkeypatch.setattr("anaconda_harness.chat_context._json", serialized)

    assert prompt.fit_history(history, budget) == budget
    assert prompt.sources is chosen and prompt.text == expected
    assert history == [("nova", "resposta nova")]
    assert serialized.call_count == 5


@pytest.fixture
def long_contexts(tmp_path):
    body = ["def calcular(valor):", *(["    valor += 1"] * 24), "    return helper(math.ceil(valor))"]
    lines = ["def helper(valor):", "    return valor", "import math", *body]
    source = "\n".join([*lines, "# " + "x" * 3000, ""])
    repo = tmp_path / "repo"
    fixture_repository(repo, {PATH: source}, "packed Python fixture")
    scope = GitScope(repo, PATH, tmp_path / "profile")
    revision = scope.revision()

    def context(first):
        rows = [(number, lines[number - 1]) for number in range(first, len(lines) + 1)]
        sent = defined_on(source, [number for number, _ in rows])
        payload = {"path": PATH, "lines": rows,
                   "external_names": [name for name in ("helper", "math") if name not in sent]}
        return SourceContext(revision, (PATH,), conversation._numbered_source("alvo", payload),
                             tuple(number for number, _ in rows))

    choices = {"body": context(4), "module": context(3), "helper": context(1)}
    return scope, choices


@pytest.mark.parametrize("approved", [True, False], ids=["approved", "denied"])
def test_long_python_preview_warns_before_unicode_followup(long_contexts, monkeypatch, capsys, approved):
    scope, choices = long_contexts
    # Numbered rows cost bytes in line order: every wider closure is strictly larger.
    assert choices["body"].size_bytes < choices["module"].size_bytes < choices["helper"].size_bytes
    settings = ChatSettings(budget=wire_size(choices["helper"]))
    parsed = Mock(wraps=slicing.parse_source)
    numbered = Mock(wraps=conversation._numbered_source)
    transport = Mock(return_value=("Resposta local.", None))
    answer = Mock(return_value="sim" if approved else "não")
    for layer in (slicing, python_bindings, python_closure):
        monkeypatch.setattr(layer, "parse_source", parsed)
    monkeypatch.setattr("anaconda_harness.chat_context._numbered_source", numbered)
    monkeypatch.setattr(conversation.codex, "complete", transport)
    monkeypatch.setattr("builtins.input", answer)
    chat, session = Conversation(), terminal.Session()

    if approved:
        first = chat.ask(QUESTION, settings, scope, confirm=session.confirm_sources)
    else:
        with pytest.raises(ValueError, match="(?i)cancelado"):
            chat.ask(QUESTION, settings, scope, confirm=session.confirm_sources)
    preview = capsys.readouterr().out
    assert "O limite de tamanho pode reduzir o envio a parte destas linhas." in preview
    assert chat.context.text == choices["helper"].text
    assert parsed.call_count == 1 and numbered.call_count == 2 and answer.call_count == 1
    if not approved:
        assert not transport.called and not chat.history and not scope.profile.exists()
        return

    assert first["prompt_bytes"] == len(transport.call_args.args[0].encode("utf-8")) <= settings.budget
    follow = chat.ask(QUESTION + "🌱" * 3, settings, scope, confirm=session.confirm_sources)
    wire = transport.call_args.args[0]
    assert wire.startswith(settings.instructions + "\n" + choices["module"].text + "\n")
    assert follow["prompt_bytes"] == len(wire.encode("utf-8")) <= settings.budget
    assert parsed.call_count == 1 and numbered.call_count == 3 and answer.call_count == 1
    for result, selected in ((first, "helper"), (follow, "module")):
        receipt, = recent_attempts(scope.profile, result["attempt_id"])
        assert receipt["selection_id"] == sha256(choices[selected].text.encode("utf-8")).hexdigest()


@pytest.mark.parametrize(("boundary", "offset", "expected"), [
    ("helper", 0, "helper"), ("module", 0, "module"), ("module", -1, "body"), ("body", -1, None),
])
def test_long_python_uses_smaller_serialized_expansions(long_contexts, monkeypatch, boundary, offset, expected):
    scope, choices = long_contexts
    settings = ChatSettings(budget=wire_size(choices[boundary]) + offset)
    sent = []

    def submit(prompt, settings, *, authorized, data_dir):
        sent.append((prompt.text, prompt.sources))
        return "Resposta local.", None, {}

    monkeypatch.setattr(Prompt, "submit", submit)
    chat = Conversation()
    if expected is None:
        with pytest.raises(ValueError, match="orçamento"):
            chat.ask(QUESTION, settings, scope, confirm=lambda _: True)
        assert not sent and not chat.history
        return
    result = chat.ask(QUESTION, settings, scope, confirm=lambda _: True)
    assert sent[0][1].text == choices[expected].text
    assert result["prompt_bytes"] == len(sent[0][0].encode("utf-8")) <= settings.budget
