"""A smaller context can drop optional evidence, never an explicitly cited file."""
from dataclasses import replace

import pytest

from anaconda_harness.conversation import ChatSettings, Conversation, GitScope, Prompt
from anaconda_harness.experiment_data import fixture_repository


@pytest.fixture
def source(tmp_path):
    repo = tmp_path / "repo"
    fixture_repository(repo, {
        "loja.py": "def total():\n    return 5\n\n" + "# outra função\n" * 60,
        "curto.py": "valor = 5\n",
        "caixa.py": "from loja import total\ndef fechar_caixa():\n    return total() + 2\n",
        "dados.py": 'def carregar():\n    return "taxa.json", "extra.toml"\n' + "# reserva\n" * 40,
        "taxa.json": '{"taxa": 0.1}\n',
        "extra.toml": 'moeda = "euro"\n',
        "texto.json": r'{"letra": "\\U{B1}"}' + "\n",
        "main.go": "package loja\nfunc Total() int { return 5 }\n",
        "go.mod": "module exemplo.invalid/loja\n\ngo 1.21\n",
    }, "Dados citados")
    return GitScope(repo, ".", tmp_path / "profile")


@pytest.mark.parametrize("question, paths", [
    ("Veja taxa.json", ("taxa.json",)),
    ("Compare taxa.json e extra.toml", ("taxa.json", "extra.toml")),
    ("Veja total() em loja.py usando taxa.json", ("loja.py", "taxa.json")),
    ("Veja curto.py com taxa.json", ("curto.py", "taxa.json")),
    ("Veja total() em loja.py usando texto.json", ("loja.py", "texto.json")),
    ("Veja total() em loja.py usando taxa.json e ausente.yaml", ("loja.py", "taxa.json")),
    ("Veja total() em loja.py usando ausente.yaml", ("loja.py",)),
    ("Veja taxa.json e ausente.yaml", ("taxa.json",)),
])
def test_exact_serialized_budget_includes_every_citation_and_note(source, question, paths, monkeypatch):
    sent = []
    monkeypatch.setattr(Prompt, "submit", lambda p, *a, **kw: (sent.append(p.text) or "ok", None, {}))
    chat = Conversation()
    full = chat.preview(question, ChatSettings(), source)
    assert set(dict(full.lines_by_path)) == set(paths)
    exact = ChatSettings(budget=full.prompt_bytes)
    assert chat.preview(question, exact, source) == full
    with pytest.raises(ValueError, match="orçamento"):
        chat.ask(question, replace(exact, budget=exact.budget - 1), source, confirm=lambda _: True)
    assert not sent and not chat.approved
    reply = chat.ask(question, exact, source, confirm=lambda _: True)
    assert reply["prompt_bytes"] == len(sent[0].encode("utf-8")) == exact.budget
    assert ("arquivo citado não encontrado no escopo: ausente.yaml" in sent[0]) == ("ausente.yaml" in question)
    assert set(reply["selected"]) == set(paths)


def test_long_followup_cannot_drop_the_required_data(source, monkeypatch):
    sent = []
    monkeypatch.setattr(Prompt, "submit", lambda p, *a, **kw: (sent.append(p.text) or "ok", None, {}))
    chat = Conversation()
    question = "Veja total() em loja.py usando taxa.json"
    settings = ChatSettings(budget=2500)
    result = chat.ask(question, settings, source, confirm=lambda _: True)
    assert result["selected"] == ["loja.py", "taxa.json"]
    longer = question + " " + "x" * (settings.budget - result["prompt_bytes"])
    with pytest.raises(ValueError, match="orçamento"):
        chat.preview(longer, settings, source)
    with pytest.raises(ValueError, match="orçamento"):
        chat.ask(longer, settings, source)
    assert len(sent) == 1
    assert chat.ask(question, settings, source)["selected"] == ["loja.py", "taxa.json"]


@pytest.mark.parametrize("data", ["taxa.json", "ausente.yaml", "taxa.json e ausente.yaml"])
def test_followup_can_drop_a_caller_and_keep_citations(source, monkeypatch, data):
    sent = []
    monkeypatch.setattr(Prompt, "submit", lambda p, *a, **kw: (sent.append(p.text) or "ok", None, {}))
    chat = Conversation()
    question = f"Confira total() em loja.py para fechar_caixa com {data}"
    settings = ChatSettings(budget=3000)
    answer = chat.ask(question, settings, source, confirm=lambda _: True)
    assert "caixa.py" in answer["selected"]
    longer = question + " " + "x" * (settings.budget - answer["prompt_bytes"])
    preview = chat.preview(longer, settings, source)
    result = chat.ask(longer, settings, source)
    expected = ["loja.py"] + (["taxa.json"] if "taxa.json" in data else [])
    assert result["selected"] == expected == list(dict(preview.lines_by_path))
    assert result["prompt_bytes"] == preview.prompt_bytes == len(sent[-1].encode())
    assert ("arquivo citado não encontrado no escopo: ausente.yaml" in sent[-1]) == ("ausente.yaml" in data)


def test_cited_data_comes_before_optional_literals_and_is_sent_once(source, monkeypatch):
    sent = []
    monkeypatch.setattr(Prompt, "submit", lambda p, *a, **kw: (sent.append(p.text) or "ok", None, {}))
    question = "Veja carregar() em dados.py com taxa.json"
    minimum = Conversation().preview(question, ChatSettings(), source).prompt_bytes
    enabled = replace(source, include_config=True)
    for budget, paths in [(minimum, {"dados.py", "taxa.json"}), (3200, {"dados.py", "extra.toml", "taxa.json"})]:
        chat = Conversation()
        result = chat.ask(question, ChatSettings(budget=budget), enabled, confirm=lambda _: True)
        assert set(result["selected"]) == paths and result["prompt_bytes"] <= budget
        assert sent[-1].count("@@ taxa.json (") == 1


def test_explicit_go_mod_takes_precedence_over_automatic_version_line(source):
    enabled = replace(source, include_config=True)
    chat = Conversation()
    auto = chat.preview("Explique main.go", ChatSettings(), enabled)
    assert dict(auto.lines_by_path)["go.mod"] == (3,)
    explicit = chat.preview("Explique main.go e go.mod", ChatSettings(), enabled)
    assert dict(explicit.lines_by_path)["go.mod"] == (1, 3)


@pytest.mark.parametrize("scope", [".", "taxa.json"])
@pytest.mark.parametrize("include_config", [True, False])
def test_unresolved_symbol_never_duplicates_the_only_cited_config(tmp_path, scope, include_config):
    repo = tmp_path / "repo"
    fixture_repository(repo, {"taxa.json": '{"taxa": 0.1}\n'}, "Configuração")
    source = GitScope(repo, scope, tmp_path / "profile", include_config=include_config)
    question = "O que total() faz com taxa.json?"
    chat = Conversation()
    full = chat.preview(question, ChatSettings(), source)
    assert full.lines_by_path == (("taxa.json", (1,)),)
    assert chat.preview(question, ChatSettings(budget=full.prompt_bytes), source) == full


def test_missing_file_note_survives_fitting_a_whole_file_plan(source, monkeypatch):
    sent = []
    monkeypatch.setattr(Prompt, "submit", lambda p, *a, **kw: (sent.append(p.text) or "ok", None, {}))
    question = "Veja ausente.yaml"
    chat = Conversation()
    settings = ChatSettings(budget=6000)
    first = chat.ask(question, settings, source, confirm=lambda _: True)
    assert len(first["selected"]) > 1
    longer = question + " " + "x" * (settings.budget - first["prompt_bytes"])
    next_reply = chat.ask(longer, settings, source)
    assert set(next_reply["selected"]) < set(first["selected"])
    assert "arquivo citado não encontrado no escopo: ausente.yaml" in sent[-1]
    assert next_reply["prompt_bytes"] == len(sent[-1].encode()) <= settings.budget
