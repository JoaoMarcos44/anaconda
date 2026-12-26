"""Local prompt budgeting uses the same selection as a send, without touching the conversation."""
from copy import deepcopy
from unittest.mock import Mock

import pytest

from anaconda_harness import cli, console_history, conversation, terminal
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope, Prompt
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.terminal import Session


@pytest.fixture(autouse=True)
def local_only(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("A preview must not consult or launch a client or ask for approval.")

    monkeypatch.setattr(Prompt, "submit", unexpected)
    monkeypatch.setattr(terminal, "client_present", unexpected)
    monkeypatch.setattr(Session, "confirm_sources", unexpected)


@pytest.fixture
def project(tmp_path):
    repo = tmp_path / "repo"
    fixture_repository(repo, {
        "src/loja.py": ("def total():\n    return 17\n\ndef saldo():\n    return 23\n" + "# outro trecho\n" * 80),
        "src/extra.py": "valor = 1\n",
    }, "Prévia local")
    return GitScope(repo, "src", tmp_path / "profile")


@pytest.mark.parametrize("provider", ["codex", "claude-code"])
def test_cli_preview_uses_neither_client_nor_receipt(project, capsys, provider):
    question = "Por que total() em src/loja.py falha com maçã?"
    code = cli.main(["orcamento", "prever", question, "--provider", provider,
                     "--repo", str(project.location), "--scope", project.scope, "--ledger-dir", str(project.profile)])
    captured = capsys.readouterr()
    assert code == 0 and not captured.err
    assert "No data was sent" in captured.out and "32000 UTF-8 bytes" in captured.out
    assert "src/loja.py" in captured.out and "src/extra.py" not in captured.out
    assert project.revision().commit in captured.out
    assert "return 17" not in captured.out and "maçã" not in captured.out
    assert not project.profile.exists()
    assert console_history.history_line(f"/orcamento prever {question}") is None


def test_help_keeps_the_byte_limit_and_shows_the_local_preview(capsys):
    Session().execute("/ajuda orcamento")
    help_text = capsys.readouterr().out
    assert "/orcamento [BYTES]" in help_text and "/orcamento prever TEXTO" in help_text
    assert "anaconda orcamento prever" in help_text


def test_preview_of_a_new_selection_never_changes_the_approved_turn(project, monkeypatch):
    settings = ChatSettings()
    chat = Conversation()
    pending = Mock(return_value=True)
    with monkeypatch.context() as send:
        send.setattr(Prompt, "submit", lambda *args, **kwargs: ("Conteúdo anterior", {"input_tokens": 4}, {}))
        chat.ask("Erro em src/loja.py:2", settings, project, confirm=pending)
    original = deepcopy(chat)
    approved = chat.context
    preview = chat.preview("Erro em src/loja.py:5", settings, project)
    assert preview.lines_by_path == (("src/loja.py", (4, 5)),)
    assert preview.turns == preview.history_bytes == 0
    assert chat == original
    assert chat.context is approved and chat.approved and pending.call_count == 1

    with pytest.raises(ValueError, match="ausente"):
        chat.preview("Veja src/ausente.py", settings, project)
    assert chat == original


def test_preview_counts_serialized_utf8_and_only_the_pairs_that_fit(monkeypatch, capsys):
    session = Session()
    history = [("Antes." * 80, "Resposta." * 80), ('Pergunta "ç"', "Uma resposta.\n🌱")]
    question = 'E agora, "ação"? 🌱'
    settings = session.chat_settings()
    expected = Prompt(settings.instructions, None, conversation._messages(history[-1:], question))
    session.budget = expected.size()
    session.chat = Conversation(history=history.copy(), binding=(session.chat_settings(), None))

    preview = session.chat.preview(question, session.chat_settings())
    counter = Mock(return_value=37)
    counted = session.chat.preview(question, session.chat_settings(), count_tokens=counter)
    counter.assert_called_once_with(expected.text)
    assert counted.prompt_tokens == 37 and preview.prompt_tokens is None
    required = Prompt(settings.instructions, None, conversation._messages([], question)).size()
    assert preview.prompt_bytes == session.budget and preview.source_bytes == 0
    assert preview.history_bytes == session.budget - required and preview.turns == 1
    session.execute("/orcamento prever " + question)
    output = capsys.readouterr().out
    assert f"{session.budget} of {session.budget} UTF-8 bytes" in output
    assert f"{preview.history_bytes} UTF-8 bytes" in output and "1 of 2 full turns" in output
    assert "/clear keep 0" in output
    assert "Resposta." not in output and "🌱" not in output
    assert session.chat.history == history and session.chat.last_prompt_bytes is None
    sent = []
    monkeypatch.setattr(Prompt, "submit", lambda prompt, *a, **kw: (sent.append(prompt.text) or "ok", None, {}))
    result = session.chat.ask(question, session.chat_settings())
    assert sent == [expected.text] and result["prompt_bytes"] == preview.prompt_bytes


def test_preview_respects_privacy_and_prompt_limit(monkeypatch):
    chat = Conversation()
    with pytest.raises(ValueError, match="orçamento"):
        chat.preview("Pergunta", ChatSettings(budget=400))
    with pytest.raises(ValueError, match="Digite"):
        chat.preview("   ", ChatSettings())
    settings = ChatSettings()  # Construct the checked model ID before flagging the preview text.
    monkeypatch.setattr("anaconda_harness.privacy.privacy_flags", lambda files: [{"path": "0"}])
    with pytest.raises(ValueError, match="segredo"):
        chat.preview("Texto", settings)
    assert chat == Conversation()


def test_preview_reports_reduced_files_without_replacing_approved_context(project, monkeypatch):
    settings = ChatSettings(budget=5200)
    chat = Conversation()
    sent = []
    monkeypatch.setattr(Prompt, "submit", lambda prompt, *a, **kw: (sent.append(prompt.text) or "ok", None, {}))
    result = chat.ask("Explique o projeto", settings, project, confirm=lambda _: True)
    assert len(result["selected"]) == 2
    approved = chat.context
    question = "🧪" * 700
    preview = chat.preview(question, settings, project)
    assert preview.lines_by_path == (("src/extra.py", None),)
    assert len(sent) == 1 and chat.context is approved and chat.hits == 0
    result = chat.ask(question, settings, project)
    assert result["selected"] == ["src/extra.py"] and result["prompt_bytes"] == preview.prompt_bytes
    assert preview.prompt_bytes == len(sent[-1].encode()) and chat.context is approved


def test_history_can_be_dropped_without_losing_git_context(project, monkeypatch, capsys):
    session = Session(repo=project.location, scope=project.scope, data_dir=project.profile, use_sources=True)
    chat = session.chat
    settings = session.chat_settings()
    sent = []
    monkeypatch.setattr(Prompt, "submit", lambda prompt, *a, **kw: (sent.append(prompt.text) or "ok", None, {}))
    chat.ask("Veja total() em src/loja.py", settings, project, confirm=lambda _: True)
    chat.ask("Pergunta adicional", settings, project)
    approved = chat.context
    question = "E agora?"
    before = chat.preview(question, settings, project)
    session.execute("/limpar manter 0")
    assert "Kept 0 of 2 full turns. Git context preserved." in capsys.readouterr().out
    assert not chat.history and chat.approved and chat.context is approved
    after = chat.ask(question, settings, project)
    assert after["prompt_bytes"] == before.prompt_bytes - before.history_bytes
    assert "Pergunta adicional" not in sent[-1] and "return 17" in sent[-1]


@pytest.mark.parametrize("command", [
    "/orcamento prever", "/orcamento tokens", "/budget tokens", "/limpar manter -1", "/limpar manter 9", "/limpar manter 00",
])
def test_incomplete_budget_commands_do_not_change_state(command):
    session = Session()
    session.chat.history = [("questão", "resposta")]
    with pytest.raises(ValueError):
        session.execute(command)
    assert session.chat.history == [("questão", "resposta")] and session.budget == 32000


def test_token_counter_receives_the_exact_serialized_prompt_after_fitting(project):
    question = "Confira total() em src/loja.py com maçã 🍏"
    captured = []

    def count(text):
        captured.append(text)
        return len(text.split())

    chat = Conversation()
    settings = ChatSettings()
    preview = chat.preview(question, settings, project, count_tokens=count)
    wire, = captured
    assert preview.prompt_tokens == len(wire.split())
    assert len(wire.encode("utf-8")) == preview.prompt_bytes
    assert settings.instructions in wire and "src/loja.py" in wire and question in wire
    assert chat.preview(question, settings, project).prompt_tokens is None
    assert not chat.history and chat.context is None and not project.profile.exists()


@pytest.mark.parametrize("command", ["budget", "orcamento"])
@pytest.mark.parametrize("method", ["tiktoken:cl100k_base", "bytes/4"])
def test_local_token_preview_respects_the_budget_and_does_not_print_the_question(
    project, command, method, monkeypatch, capsys
):
    from anaconda_harness import experiment_tokens

    question = "Explain total() in src/loja.py with 🍏"
    count = Mock(return_value=612)
    monkeypatch.setattr(experiment_tokens, "token_counter", lambda: (count, method))
    args = ["--repo", str(project.location), "--scope", project.scope, "--ledger-dir", str(project.profile)]
    assert cli.main([*args, command, "tokens", question]) == 0
    output = capsys.readouterr().out
    assert "612" in output and method in output and "UTF-8 bytes" in output
    assert ("estimate" in output.casefold()) is (method == "bytes/4")
    assert "No data was sent" in output and "src/loja.py" in output
    assert "return 17" not in output and question not in output
    count.assert_called_once()
    wire, = count.call_args.args
    assert question in wire and "return 17" in wire and str(len(wire.encode())) in output
    assert not project.profile.exists() and console_history.history_line(f"/{command} tokens {question}") is None


def test_token_preview_never_counts_a_rejected_prompt(monkeypatch):
    from anaconda_harness import experiment_tokens

    counter = Mock(return_value=1)
    loader = Mock(return_value=(counter, "bytes/4"))
    monkeypatch.setattr(experiment_tokens, "token_counter", loader)
    session = Session()
    session.budget = 150
    with pytest.raises(ValueError, match="orçamento"):
        session.execute("/budget tokens Why?")
    loader.assert_not_called()
    counter.assert_not_called()
    assert session.budget == 150 and not session.chat.history


@pytest.mark.parametrize("initial,action,amount,changes", [
    ("list((4,))", "send = lambda dst=ref: dst.append(23)\nref = []\nsend()", "sum(prices)", True),
    ("list((4,))", "send = lambda: ref.append(23)\nref = []\nsend()", "sum(prices)", False),
    ("[4]", "ops = map(ref.append, [23])\nref = []\ntuple(ops)", "sum(prices)", True),
    ("[4]", "ops = map(ref.append, [23])", "sum(prices)", False),
    ("[4]", "codes = [ref.append(23) for n in (0,)]", "sum(prices)", True),
    ("[4]", "codes = [ref.append(23) for ref in ([],)]", "sum(prices)", False),
    ("dict(fee=4)", "def add(dst): dst.update(tax=23)\nsubmit = add\nsubmit(ref)", "sum(prices.values())", True),
    ("dict(fee=4)", "def read(dst): return dst.get(23)\nread(ref)", "sum(prices.values())", False),
    ("set((4,))", "for item in (23,): ref.add(item)", "sum(prices)", True),
    ("set((4,))", "for item in (): ref.add(23)", "sum(prices)", False),
    ("{4}", "result = ref.add(23) if True else None", "sum(prices)", True),
    ("{4}", "def check(n): return ref.issubset({n})\ncheck(23)", "sum(prices)", False),
    ("{}", "ref.update(extra=23)", "sum(prices.values())", True),
    ("{}", "if True: other = {}\nif True: other.update(extra=23)", "sum(prices.values())", False),
])
@pytest.mark.parametrize("timing", ["before", "after", "live"])
def test_preview_preserves_calls_that_affect_the_selected_total(tmp_path, initial, action, amount, changes, timing):
    lines = [f"prices = {initial}"]
    if timing == "before":
        lines.append(f"saved = {amount}")
    lines.extend(["ref = prices", *action.splitlines()])
    if timing == "after":
        lines.append(f"saved = {amount}")
    lines.append("def charge(): return " + (amount if timing == "live" else "saved"))
    repo = tmp_path / "repo"
    fixture_repository(repo, {"order.py": "\n".join(lines) + "\n"}, "Observe a computed total")
    scope = GitScope(repo, ".", tmp_path / "profile")
    preview = Conversation().preview("Explain charge() in order.py", ChatSettings(budget=3200), scope)
    (path, selected), = preview.lines_by_path
    assert path == "order.py" and preview.prompt_bytes <= 3200
    rows = selected or range(1, len(lines) + 1)
    assert 1 in rows and len(lines) in rows
    assert any(amount in lines[n - 1] for n in rows)
    assert any("23" in lines[n - 1] for n in rows) == (changes and timing != "before")
