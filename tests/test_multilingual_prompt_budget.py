"""An offline prompt preview and the eventual chat turn must agree on the bytes that fit."""
import json
from unittest.mock import Mock

import pytest

from anaconda_harness import error_text, experiment_tokens
from anaconda_harness.conversation import ChatSettings, Conversation, Prompt
from anaconda_harness.terminal import Session


def _line(role, content):
    return "\n" + json.dumps({"role": role, "content": content}, ensure_ascii=False, separators=(",", ":"))


@pytest.fixture
def sent(monkeypatch):
    prompts = []

    def submit(prompt, *args, **kwargs):
        prompts.append(prompt.text)
        return "Resposta local.", {"input_tokens": 123}, {"provider_execution": {"elapsed_ms": 3}}

    monkeypatch.setattr(Prompt, "submit", submit)
    return prompts


@pytest.mark.parametrize("language,preview,tokens,ask", [
    ("pt", "/orçamento prever", "/orc\u0327amento tokens", "/perguntar"),
    ("en", "/budget preview", "/budget tokens", "/ask"),
])
@pytest.mark.parametrize("question", [
    "Please explain this error.\n" + "ValueError: ação inválida\n" * 78 + "Fim",
    "Qual o erro?\r\n" + ("ValueError: " + "資料" * 12 + " 🌱\r\n") * 50 + "Fim",
], ids=["latin", "multibyte-crlf"])
def test_pasted_error_previews_count_exactly_what_ask_sends(
        language, preview, tokens, ask, question, sent, monkeypatch, capsys):
    monkeypatch.setenv("ANACONDA_LANG", language)
    count = Mock(side_effect=experiment_tokens.estimate_tokens)
    monkeypatch.setattr(experiment_tokens, "token_counter", lambda: (count, "bytes/4"))
    session = Session(budget=4096)
    session.sources_declined = True
    session.execute(preview + " " + question)
    first = capsys.readouterr().out
    count.assert_not_called()
    session.execute(tokens + " " + question)
    second = capsys.readouterr().out
    assert not sent and not session.chat.history
    assert "ValueError" not in first + second and "Fim" not in first + second
    session.execute(ask + " " + question)
    wire, = sent
    count.assert_called_once_with(wire)
    size = len(wire.encode("utf-8"))
    assert size == session.chat.last_prompt_bytes <= session.budget
    assert f"Total: {size} " in first and f"Total: {size} " in second
    assert f"{(size + 3) // 4} · bytes/4" in second
    retained = json.loads(wire.rsplit("\n", 1)[1])["content"]
    assert retained.startswith(question.splitlines()[0]) and retained.endswith("Fim")
    assert 0 < retained.count("ValueError") < question.count("ValueError")
    assert session.chat.history == [(retained, "Resposta local.")]


def test_short_gaps_between_errors_must_fit_in_utf8_bytes():
    diagnostic = "資料がありません。" * 6
    pasted = "ValueError: x\n" + (diagnostic + "\n   ^\n") * 25 + "Fim"
    reduced, missing = error_text.shortened(pasted, 1024)
    assert 0 < missing < len(pasted.splitlines()) and len(reduced.encode("utf-8")) <= 1024
    assert reduced.startswith("ValueError: x\n") and diagnostic in reduced and reduced.endswith("Fim")


@pytest.mark.parametrize("extra", [0, 1])
def test_paste_reduction_starts_strictly_above_half_the_byte_budget(sent, extra):
    session = Session(budget=4096)
    pasted = "Qual é o erro?\r\n" + "ValueError: 数量 inválida 🌱\r\n" * 55
    question = pasted + "!" * (session.budget // 2 + extra - len(pasted.encode("utf-8")))
    assert len(question.encode("utf-8")) == session.budget // 2 + extra
    session.ask(question, authorized=True)
    stored = session.chat.history[0][0]
    assert sent == [session.chat_settings().instructions + _line("user", stored)]
    if extra:
        assert 0 < stored.count("ValueError") < question.count("ValueError")
        assert len(stored.encode("utf-8")) <= session.budget // 4
    else:
        assert stored == question


def test_direct_preview_checks_even_the_lines_that_compaction_would_drop(sent, monkeypatch):
    count = Mock(return_value=0)
    monkeypatch.setattr(experiment_tokens, "token_counter", lambda: (count, "bytes/4"))
    text = "ValueError: descrição\n" * 80
    with pytest.raises(ValueError, match="segredo"):
        Session(budget=4096).preview_prompt(text + "senha=synthetic-example\n" + text, include_tokens=True)
    count.assert_not_called()
    assert not sent


@pytest.mark.parametrize("unit,repeat", [("x", 2500), ("🦉", 600)])
def test_one_line_at_the_limit_never_becomes_just_an_omission_marker(sent, unit, repeat):
    question = "ValueError: " + unit * repeat
    wire = ChatSettings().instructions + _line("user", question)
    limit = len(wire.encode("utf-8"))
    session = Session(budget=limit)
    session.sources_declined = True
    session.execute("/ask " + question)
    assert sent == [wire] and session.chat.last_prompt_bytes == limit
    session.execute("/clear")
    session.budget -= 1
    with pytest.raises(ValueError, match="orçamento"):
        session.execute("/ask " + question)
    assert sent == [wire]


def test_whole_history_and_summary_fit_after_json_escaping_at_every_boundary(sent):
    question = 'E agora, 漢字 e cafe\u0301?\r\n"ação" 🌱'
    history = [("Preço?", "αβγ\t👩\u200d💻"), ('"taxa"\r\n', 'A\\B\u2028C\u2029D')]
    excerpts = ("Q: Ano?\nA: 2026", "Q: café?\nA: cafe\u0301 🌱")
    system = ChatSettings(skill="code-review").instructions
    variants = []
    for turns, notes in ((0, 0), (1, 0), (2, 0), (2, 1), (2, 2)):
        earlier = _line("history_excerpts", "\n".join(excerpts[-notes:])) if notes else ""
        full = "".join(_line("user", q) + _line("assistant", a) for q, a in history[len(history) - turns:])
        text = system + earlier + full + _line("user", question)
        variants.append((len(text.encode("utf-8")), text, turns, notes, len((earlier + full).encode("utf-8"))))
    for exact, *_ in variants:
        for budget in (exact - 1, exact, exact + 1):
            settings = ChatSettings(skill="code-review", budget=budget)
            chat = Conversation(history=history.copy(), excerpts=excerpts, binding=(settings, None))
            count = Mock(return_value=1)
            fits = [v for v in variants if v[0] <= budget]
            if not fits:
                with pytest.raises(ValueError, match="orçamento"):
                    chat.preview(question, settings, count_tokens=count)
                count.assert_not_called()
                with pytest.raises(ValueError, match="orçamento"):
                    chat.ask(question, settings)
                assert not sent and chat.history == history and chat.excerpts == excerpts
                continue
            size, wire, turns, notes, prior = fits[-1]
            preview = chat.preview(question, settings, count_tokens=count)
            count.assert_called_once_with(wire)
            assert (preview.prompt_bytes, preview.turns, preview.excerpts, preview.history_bytes) == (size, turns, notes, prior)
            assert chat.history == history and chat.excerpts == excerpts
            result = chat.ask(question, settings)
            assert sent == [wire] and size == result["prompt_bytes"] <= budget
            assert chat.last_history_window == (turns, len(history))
            assert chat.excerpts == excerpts[len(excerpts) - notes:]
            sent.clear()
