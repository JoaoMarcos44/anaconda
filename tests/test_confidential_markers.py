"""Marked prose is local even when no other privacy rule recognizes the contents."""
import json
from unittest.mock import Mock

import pytest

from anaconda_harness import (
    console_ui, i18n, ledger, patch_prompt, privacy, private_prompt, prompt_privacy, providers, review, terminal,
)
from anaconda_harness.chat_context import SourceContext
from anaconda_harness.console_history import CommandHistory


NOTE = "A geleira azul chega na quinta"
PROLOGUE = "Compare os prazos. "


def _span(name, value=NOTE):
    return f"[{name}]{value}[/{name.lower()}]"


def test_split_preserves_original_text_only_when_requested():
    hidden = ("  " + NOTE + "\t", "cafe\u0301", "🌊\nmar", "", "  ")
    spans = [_span(tag, value) for tag, value in zip(
        ("CoNfIdEnCiAl", "private", "CONFIDENTIAL", "privado", "confidential"), hidden, strict=True)]
    question = PROLOGUE + "".join(spans).replace("🌊", "\ud83c\udf0a") + " Fim."
    public = PROLOGUE + "<redacted>" * len(hidden) + " Fim."
    assert prompt_privacy.without_private(question) == public
    assert prompt_privacy.split_private(question) == (public, hidden)
    assert prompt_privacy.split_private(NOTE) == (NOTE, ())


def test_only_collected_spans_require_valid_unicode():
    question = PROLOGUE + _span("confidential", NOTE + "\ud800")
    assert prompt_privacy.without_private(question) == PROLOGUE + "<redacted>"
    with pytest.raises(ValueError, match="UTF-8") as failure:
        prompt_privacy.split_private(question)
    assert NOTE not in str(failure.value) and failure.value.__context__ is None


@pytest.mark.parametrize("pair", [
    "[confidencial]{}", "{}[/confidential]", "[confidencial]{}[/confidential]", "[private]{}[/confidential]",
    "[confidential]{}[/privado]", "[confidencial][private]{}[/private][/confidencial]",
    "[ confidencial]{}[/confidencial]", "[confidential {}[/confidential]", "[confidential]{}[/confidential ]",
    "[confidencial]{}[/confidencial", "[confidéncial]{}[/confidéncial]", "[confi\u200bdential]{}[/confidential]",
])
def test_ambiguous_markers_do_not_enter_private_or_regular_messages(pair):
    text = PROLOGUE + pair.format(NOTE)
    for check in (prompt_privacy.without_private, prompt_privacy.split_private, review.input_bytes):
        with pytest.raises(prompt_privacy.SensitivePrompt) as failure:
            check(text)
        assert str(failure.value) == prompt_privacy.BLOCKED
    assert prompt_privacy.reply(text)["answer_withheld"] is True


@pytest.mark.parametrize("name", ["confidencial", "CONFIDENTIAL"])
def test_free_prose_in_a_regular_turn_reply_or_receipt_is_withheld(tmp_path, name):
    assert not prompt_privacy.sensitive(NOTE)
    text = PROLOGUE + _span(name)
    assert prompt_privacy.sensitive_entry(text)
    assert prompt_privacy.sensitive_literal(text)
    assert privacy.display_path("docs/" + _span(name) + ".md") == "[caminho oculto]"
    history = CommandHistory()
    history.append_string("/ask " + text)
    assert not history.bring_back(text) and not history.get_strings()
    answer = prompt_privacy.reply(text)
    assert answer["answer_withheld"] and NOTE not in str(answer)
    with pytest.raises(prompt_privacy.SensitivePrompt):
        with ledger.conversation_receipt(tmp_path, provider="fixture", model=text, commit=None, selection_id=None):
            pytest.fail("A marked model label reached the provider")
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("language,command,name", [("pt", "/privado", "Confidencial"), ("en", "/private", "CONFIDENTIAL")])
def test_only_the_visible_question_reaches_a_simulated_provider(tmp_path, monkeypatch, capsys, language, command, name):
    question = PROLOGUE + _span(name) + " e " + _span("private", "Trem de fevereiro") + "?"
    confirm, send = Mock(return_value=True), Mock(return_value=("Resposta simples.", None))
    monkeypatch.setattr(console_ui, "interactive_terminal", lambda: True)
    monkeypatch.setattr(console_ui, "discard_pending_input", lambda: None)
    monkeypatch.setattr(private_prompt, "read_hidden", lambda: question)
    monkeypatch.setattr(terminal, "client_present", lambda _: True)
    monkeypatch.setattr(terminal, "_confirm_send", confirm)
    monkeypatch.setattr(providers.codex, "complete", send)
    session = terminal.Session(data_dir=tmp_path)
    with i18n.using(language):
        session.execute(command)
    confirm.assert_called_once_with()
    send.assert_called_once()
    wire = send.call_args.args[0]
    assert json.loads(wire.splitlines()[-1]) == {"role": "user", "content": PROLOGUE + "<redacted> e <redacted>?"}
    assert not session.chat.history and not session.transcript and not session.failed_line
    row, = ledger.recent_attempts(tmp_path)
    assert row["provider_execution"]["prompt_bytes"] == len(wire.encode())
    out, err = capsys.readouterr()
    for value in (NOTE, "Trem de fevereiro"):
        assert value not in wire + str(row) + out + err
        assert all(value.encode() not in file.read_bytes() for file in tmp_path.rglob("*") if file.is_file())


@pytest.mark.parametrize("span", [
    _span("confidencial"), _span("CONFIDENTIAL"), "[confidential]" + NOTE, "[confidencial] " + NOTE + "[/private]",
    "[ confidencial]" + NOTE + "[/confidencial]", NOTE + "[/confidential]",
])
def test_marked_sources_stay_out_of_review_conversation_and_patch(span):
    path = "src/preco.py"
    code = "preco = 1\r\n# " + PROLOGUE + span + "\r\n"
    files = {path: code}
    assert privacy.privacy_flags(files) == [{"path": path, "line": 2, "rule": "private_span"}]
    for submit in (
        lambda: review.submission_prompt(files),
        lambda: SourceContext(None, (path,), code).check_privacy(),
        lambda: patch_prompt.build_request("Describe.", files, {}, "", True),
    ):
        with pytest.raises(ValueError, match="privacidade") as failure:
            submit()
        assert NOTE not in str(failure.value)


@pytest.mark.parametrize("code", [
    "private int count;", "private boolean confidential;", "total = values[confidencial]",
    "value = prices[confidential] + prices[private]", "print(confidential_notes, confidencialidade)",
    'example = f"Veja [confidencial]{item}[/confidencial]"', "Use [confidential]...[/confidential].",
])
def test_ordinary_code_and_unfilled_examples_remain_readable(code):
    files = {"src/help.py": code}
    assert privacy.privacy_flags(files) == []
    assert review.submission_prompt(files) == review.render_prompt(files)


@pytest.mark.parametrize("name", ["confidencial", "confidential"])
def test_entire_committed_file_is_withheld_even_when_only_its_first_line_was_requested(tmp_path, monkeypatch, name):
    from anaconda_harness import reader
    from anaconda_harness.chat_context import ChatSettings, GitScope
    from anaconda_harness.conversation import Conversation
    from anaconda_harness.experiment_data import fixture_repository

    repo, profile = tmp_path / "project", tmp_path / "profile"
    path = "src/preco.py"
    source = "preco = 1\n# " + PROLOGUE + _span(name) + "\n"
    fixture_repository(repo, {path: source}, "preços")
    send = Mock(return_value=("OK", None))
    monkeypatch.setattr(providers.codex, "complete", send)
    assert reader.read_source(repo, ".", path, profile, start=1, limit=1)["withheld"]
    with pytest.raises(ValueError, match="privacidade") as failure:
        Conversation().ask(f"Explain {path}:1-1", ChatSettings(), GitScope(repo, ".", profile), confirm=lambda _: True)
    assert NOTE not in str(failure.value)
    send.assert_not_called()
    assert not ledger.recent_attempts(profile)


@pytest.mark.parametrize("name", ["confidencial", "confidential"])
def test_marked_provider_result_keeps_only_public_measurements(tmp_path, name):
    with pytest.raises(prompt_privacy.SensitivePrompt) as failure:
        with ledger.conversation_receipt(tmp_path, provider="fixture", model="fixture", commit=None,
                                         selection_id=None) as (rid, execution):
            execution.update(reported_model=PROLOGUE + _span(name), provider_calls=1)
    assert NOTE not in str(failure.value)
    row, = ledger.recent_attempts(tmp_path, rid)
    assert row["state"] == "failed" and row["provider_execution"]["provider_calls"] == 1
    assert NOTE not in str(row)


@pytest.mark.parametrize("span", [
    "Rota[confidencial] " + NOTE, "Route[confidential] 🚂 " + NOTE,
    _span("confidéncial"), _span("confi\u200bdential"), _span("ｃｏｎｆｉｄｅｎｃｉａｌ"),
])
def test_malformed_source_markers_with_a_prologue_still_withhold_the_file(span):
    path = "src/agenda.py"
    assert privacy.privacy_flags({path: "dias = 2\r\n# " + PROLOGUE + span + "\n"}) == [
        {"path": path, "line": 2, "rule": "private_span"},
    ]
