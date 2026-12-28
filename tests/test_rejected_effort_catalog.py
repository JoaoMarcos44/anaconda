"""A rejected Codex model/effort pair must not leave the console using an old catalog."""
from unittest.mock import Mock

import pytest

from anaconda_harness import codex, console_preferences, source_offer, terminal
from anaconda_harness.review import ProviderError
from tests.test_codex_effort import ASTRA, client, entry  # noqa: F401 - synthetic Codex fixture


QUESTION = "/ask How are you?"
HISTORY = [("Hi", "Hello")]


@pytest.fixture
def console(client, monkeypatch, tmp_path):
    monkeypatch.setattr(codex, "executable", lambda: ["verified-codex"])
    monkeypatch.setattr(codex, "_BREAKER", codex.CircuitBreaker())
    monkeypatch.setattr(source_offer, "offered", lambda *_: None)
    monkeypatch.setattr(source_offer, "check_repository", lambda *_: None)
    client["entries"] = [dict(entry(ASTRA, ("high",), "high"), context_window=128000)]
    state = terminal.Session(repo=tmp_path, data_dir=tmp_path / "choices", model=ASTRA,
                             effort="high", skill="code-review")
    state.inline_choices = True
    console_preferences.save_model(state.data_dir, "codex", ASTRA, "high")
    console_preferences.save_skill(state.data_dir, "codex", "code-review")
    state.execute("/effort")
    state.execute("")
    assert state.model_windows == {ASTRA: (128000, None)}
    state.chat.history = HISTORY.copy()
    state.chat.binding = (state.chat_settings(), None)
    return state, client


def test_rejected_pair_refreshes_menu_without_losing_pending_question(console):
    state, client = console
    saved = console_preferences.load(state.data_dir, "codex")
    client["entries"] = [entry(ASTRA, ("low", "medium"), "medium")]

    with pytest.raises(ProviderError) as error:
        state.execute(QUESTION)
    assert error.value.kind == "unavailable_or_unauthorized"
    assert error.value.execution["provider_calls"] == 0
    assert len(client["catalog"]) == 2 and not client["requests"]
    assert (state.model, state.effort, state.skill) == (ASTRA, "high", "code-review")
    assert state.chat.history == HISTORY and state.failed_line == QUESTION
    assert console_preferences.load(state.data_dir, "codex") == saved

    state.execute("/effort")
    assert len(client["catalog"]) == 3
    assert state.picker.kind == "effort-model"
    assert state.picker.model_levels == (("auto", "low", "medium"),)
    assert (state.model, state.effort, state.skill) == (ASTRA, "high", "code-review")
    assert state.chat.history == HISTORY and state.failed_line == QUESTION
    assert console_preferences.load(state.data_dir, "codex") == saved
    assert not client["requests"]

    state.execute("1")
    state.execute("low")
    assert (state.model, state.effort, state.skill) == (ASTRA, "low", "code-review")
    assert state.chat.history == HISTORY and state.failed_line == QUESTION
    assert console_preferences.load(state.data_dir, "codex") == {**saved, "effort": "low"}
    assert not client["requests"]

    state.execute("try again")
    assert len(client["requests"]) == 1 and not state.failed_line
    args, prompt, *_ = client["requests"][0]
    assert 'model_reasoning_effort="low"' in args
    assert b"How are you?" in prompt and b"Hi" in prompt and b"Hello" in prompt
    assert state.chat.history == [*HISTORY, ("How are you?", "resposta sintética")]


@pytest.mark.parametrize("inline", [False, True], ids=["line", "tui"])
def test_removed_model_discards_old_numbers_and_waits_for_confirmation(console, inline):
    state, client = console
    state.inline_choices = inline
    saved = console_preferences.load(state.data_dir, "codex")
    client["entries"] = [dict(entry("gpt-small", ("medium",), "medium"), priority=2),
                         entry("gpt-other", ("low",), "low")]
    with pytest.raises(ProviderError, match="reasoning level"):
        state.execute(QUESTION)
    assert not state.model_ids and not state.model_defaults and not state.model_efforts and not state.model_windows
    with pytest.raises(ValueError, match="outside this session"):
        state.execute("/model 1")
    assert len(client["catalog"]) == 2
    assert state.failed_line == QUESTION and not client["requests"]

    state.execute("/effort")
    assert state.picker.values == ("gpt-other", "gpt-small")
    state.execute("2")
    assert state.picker.model == "gpt-small" and state.picker.values == ("auto", "medium")
    state.execute("")
    assert state.picker is None and state.failed_line == QUESTION
    assert state.chat.history == HISTORY and not client["requests"]
    assert (state.model, state.effort, state.skill) == (ASTRA, "high", "code-review")
    assert console_preferences.load(state.data_dir, "codex") == saved

    state.execute("/effort")
    state.execute("2 2")
    assert (state.model, state.effort, state.skill) == ("gpt-small", "medium", "code-review")
    assert not state.chat.history and state.failed_line == QUESTION and not client["requests"]
    expected = {**saved, "model": "gpt-small", "effort": "medium"} if inline else saved
    assert console_preferences.load(state.data_dir, "codex") == expected
    state.execute("try again")
    (args, prompt, *_), = client["requests"]
    assert "gpt-small" in args and 'model_reasoning_effort="medium"' in args
    assert b"How are you?" in prompt and b"Hello" not in prompt
    assert not state.failed_line


def test_failed_refresh_allows_manual_auto_without_losing_the_question(console, monkeypatch):
    from anaconda_harness import codex_models

    state, client = console
    client["entries"] = []
    with pytest.raises(ProviderError, match="reasoning level"):
        state.execute(QUESTION)
    refresh = Mock(side_effect=ProviderError("transport_error", "synthetic refresh failure"))
    monkeypatch.setattr(codex_models, "capture", refresh)
    state.execute("/effort")
    refresh.assert_called_once()
    assert state.picker is None and not state.model_ids
    assert state.failed_line == QUESTION and state.chat.history == HISTORY
    assert state.effort == "high" and not client["requests"]

    state.execute("/effort auto")
    assert state.effort is None and state.model == ASTRA and not client["requests"]
    assert console_preferences.load(state.data_dir, "codex") == {
        "model": ASTRA, "effort": None, "skill": "code-review",
    }
    assert state.failed_line == QUESTION and state.chat.history == HISTORY
    state.execute("try again")
    refresh.assert_called_once()
    (args, prompt, *_), = client["requests"]
    assert ASTRA in args and not any("model_reasoning_effort" in arg for arg in args)
    assert b"How are you?" in prompt and b"Hello" in prompt
    assert not state.failed_line


def test_network_error_keeps_catalog_and_does_not_retry_automatically(console, monkeypatch):
    state, client = console
    saved = console_preferences.load(state.data_dir, "codex")
    send = Mock(side_effect=ProviderError("network_error", "synthetic network failure"))
    monkeypatch.setattr(codex, "capture", send)

    with pytest.raises(ProviderError) as error:
        state.execute(QUESTION)
    assert error.value.kind == "network_error"
    assert len(client["catalog"]) == 2 and send.call_count == 1
    assert state.chat.history == HISTORY and state.failed_line == QUESTION

    state.execute("/effort")
    assert len(client["catalog"]) == 2 and send.call_count == 1
    assert state.picker.kind == "effort-model"
    assert state.picker.model_levels == (("auto", "high"),)
    assert state.model_windows == {ASTRA: (128000, None)}
    assert (state.model, state.effort, state.skill) == (ASTRA, "high", "code-review")
    assert state.chat.history == HISTORY and state.failed_line == QUESTION
    assert console_preferences.load(state.data_dir, "codex") == saved
