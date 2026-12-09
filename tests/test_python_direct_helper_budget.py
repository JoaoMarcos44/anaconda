"""Check serialized Python source variants at conversation budget boundaries."""

from unittest.mock import Mock

import pytest

from anaconda_harness import conversation, slicing
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope, Prompt, SourceContext
from anaconda_harness.experiment_data import fixture_repository


PATH = "src/valores.py"
BODY = (6, 7)
MODULE = (1, 2, *BODY)
HELPER = (1, 2, 3, 4, *BODY)
QUESTION = f"Confira calcular() no arquivo {PATH}."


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
                   "external_names": ["LIMITE", "helper", "math"], "omitted": "restante do arquivo"}
        text = conversation._numbered_source("Função do commit", payload)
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
    monkeypatch.setattr(slicing, "parse_source", parsed)
    monkeypatch.setattr(conversation, "_numbered_source", numbered)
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
    monkeypatch.setattr(conversation, "_json", serialized)

    assert prompt.fit_history(history, budget) == budget
    assert prompt.sources is chosen and prompt.text == expected
    assert history == [("nova", "resposta nova")]
    assert serialized.call_count == 5
