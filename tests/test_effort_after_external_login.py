"""Keep confirmed TUI effort when a failed login is completed outside the console."""
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from anaconda_harness import codex, codex_models, console_preferences, source_offer, terminal
from anaconda_harness.review import ProviderError


MODEL = "gpt-6.3-astra"
OTHER = "gpt-6.2-astra"
QUESTION = "What is two plus two?"
ANSWER = "Synthetic answer."


@pytest.fixture
def offline_console(tmp_path, monkeypatch):
    access = SimpleNamespace(available=False, accepted=[])

    def complete(prompt, model, blue, **options):
        if not access.available:
            raise ProviderError("authentication_rejected", "Synthetic login unavailable.")
        message = json.loads(prompt.splitlines()[-1])
        access.accepted.append((model, options.get("effort"), message["content"]))
        return ANSWER, None

    login = Mock(side_effect=ProviderError("authentication_rejected", "Synthetic login failure."))
    monkeypatch.setattr(codex, "login_chatgpt", login)
    monkeypatch.setattr(codex, "logged_in", lambda: access.available)
    monkeypatch.setattr(codex, "complete", complete)
    monkeypatch.setattr(codex, "verified_binary", Mock(side_effect=AssertionError("real client access")))
    monkeypatch.setattr(codex, "executable", Mock(side_effect=AssertionError("real client access")))
    monkeypatch.setattr(codex_models, "catalog", lambda: {"models": [
        {"id": MODEL, "reasoning_efforts": ["low", "high", "persistent"]},
        {"id": OTHER, "reasoning_efforts": ["low", "high"]},
    ]})
    monkeypatch.setattr(console_preferences, "load", lambda *_: {})
    monkeypatch.setattr(console_preferences, "save_model", Mock())
    monkeypatch.setattr(terminal, "client_present", lambda _: True)
    monkeypatch.setattr(source_offer, "check_repository", lambda *_: None)
    monkeypatch.setattr(source_offer, "offered", lambda *_: None)

    state = terminal.Session(repo=tmp_path, data_dir=tmp_path / "profile", provider="codex", model=MODEL)
    state.inline_choices = True
    return state, access, login


def fail_login(state, kind, effort):
    state.effort = effort
    with pytest.raises(ProviderError if kind == "sign-in" else ValueError):
        state.execute("/login sign-in" if kind == "sign-in" else "/login")
    assert state.effort is None and state._login_effort == (MODEL, effort)


@pytest.mark.parametrize("kind", ["status", "sign-in"])
@pytest.mark.parametrize("action", ["question", "try again"])
@pytest.mark.parametrize("effort", ["high", "persistent"])
def test_external_login_preserves_effort_for_the_next_question(offline_console, kind, action, effort):
    state, access, login = offline_console
    state.effort = effort
    if action == "try again":
        with pytest.raises(ProviderError) as error:
            state.execute(QUESTION)
        assert error.value.kind == "authentication_rejected" and state.failed_line == QUESTION

    fail_login(state, kind, effort)
    if action == "try again":
        assert state.failed_line == QUESTION
    login_attempts = login.call_count

    access.available = True  # The account was signed in outside this TUI.
    state.execute(QUESTION if action == "question" else "try again")

    assert login.call_count == login_attempts
    assert access.accepted == [(MODEL, effort, QUESTION)]
    assert state.model == MODEL and state.effort == effort
    assert state.chat.history == [(QUESTION, ANSWER)]


@pytest.mark.parametrize("kind", ["status", "sign-in"])
@pytest.mark.parametrize("choice, model, effort", [
    ("/effort low", MODEL, "low"),
    ("/effort auto", MODEL, None),
    (f"/model {OTHER}", OTHER, None),
])
def test_explicit_choice_after_failed_login_supersedes_pending_effort(offline_console, kind, choice, model, effort):
    state, access, login = offline_console
    fail_login(state, kind, "high")
    state.execute(choice)
    login_attempts = login.call_count

    access.available = True
    state.execute(QUESTION)

    assert login.call_count == login_attempts
    assert access.accepted == [(model, effort, QUESTION)]
    assert (state.model, state.effort) == (model, effort)


@pytest.mark.parametrize("kind", ["status", "sign-in"])
def test_still_unavailable_does_not_restore_effort_or_accept_a_question(offline_console, kind):
    state, access, login = offline_console
    fail_login(state, kind, "high")
    login_attempts = login.call_count

    with pytest.raises(ProviderError) as error:
        state.execute(QUESTION)
    assert error.value.kind == "authentication_rejected"
    assert state.effort is None and state._login_effort == (MODEL, "high")
    assert not access.accepted and not state.chat.history and not state.last_answer

    access.available = True
    state.execute("try again")
    assert login.call_count == login_attempts
    assert access.accepted == [(MODEL, "high", QUESTION)]


@pytest.mark.parametrize("plain", [False, True])
def test_recovered_persistent_is_visible_before_the_first_send_only(
        offline_console, monkeypatch, capsys, plain):
    from anaconda_harness import i18n

    state, access, login = offline_console
    state.inline_choices = not plain
    state.line_terminal = plain
    fail_login(state, "status", "persistent")
    capsys.readouterr()
    access.available = True
    status = Mock(return_value=True)
    monkeypatch.setattr(codex, "logged_in", status)
    original = codex.complete
    seen = []

    def send(*args, **kwargs):
        seen.append(capsys.readouterr().out)
        return original(*args, **kwargs)

    monkeypatch.setattr(codex, "complete", send)
    with i18n.using("en"):
        state.execute(QUESTION)
        state.execute("Explain the steps.")
    assert len(seen) == 2 and "Requested effort" in seen[0] and "persistent" in seen[0]
    assert seen[0].count("24 hours") == 1 and "24 hours" not in seen[1]
    assert access.accepted == [(MODEL, "persistent", QUESTION), (MODEL, "persistent", "Explain the steps.")]
    assert state._login_effort is None and state.effort == "persistent"
    status.assert_not_called()  # The provider already verifies login during the request.
    login.assert_not_called()


@pytest.mark.parametrize("one_shot", [False, True])
def test_noninteractive_login_failure_does_not_enable_recovery(offline_console, monkeypatch, one_shot):
    state, access, _ = offline_console
    state.inline_choices = False
    state.one_shot = one_shot
    state.effort = "high"
    with pytest.raises(ValueError):
        state.execute("/login")
    assert state._login_effort is None and state.effort is None
    access.available = True
    status = Mock(side_effect=AssertionError("no pending effort"))
    monkeypatch.setattr(codex, "logged_in", status)
    state.execute(QUESTION)
    assert access.accepted == [(MODEL, None, QUESTION)]
    status.assert_not_called()


@pytest.mark.parametrize("outcome", ["preview", "cancel", "unavailable", "sent"])
def test_patch_after_external_login_shows_the_exact_effort_before_consent(offline_console, monkeypatch, capsys, outcome):
    from anaconda_harness import console_ui, i18n, implementation, patch_ui
    from anaconda_harness.display import Cancelled

    state, access, _ = offline_console
    fail_login(state, "status", "persistent")
    access.available = outcome != "unavailable"
    status = Mock(return_value=access.available)
    monkeypatch.setattr(codex, "logged_in", status)
    prepared = SimpleNamespace(kind="change", has_python=True, out_of_reach=False, repair=None, preview=outcome == "preview",
                               policy=SimpleNamespace(allow_send=True))
    monkeypatch.setattr(patch_ui, "_summary", lambda *_: None)
    capsys.readouterr()
    consent = []

    def allow(_):
        text = capsys.readouterr().out
        assert "Requested effort" in text and "persistent" in text and "24 hours" in text
        consent.append("asked")
        return outcome != "cancel"

    def submit(preparation, *, provider, model, effort=None, **kwargs):
        assert consent == ["asked"] and preparation is prepared
        assert effort == "persistent"
        if not access.available:
            raise ProviderError("authentication_rejected", "Synthetic login unavailable.")
        access.accepted.append((provider, model, effort))
        return SimpleNamespace(state="REJEITADO")

    monkeypatch.setattr(console_ui, "agreed", allow)
    monkeypatch.setattr(implementation, "implement", submit)
    monkeypatch.setattr(patch_ui, "_show_result", lambda *args, **kwargs: None)
    with i18n.using("en"):
        if outcome == "cancel":
            with pytest.raises(Cancelled):
                patch_ui.offer_patch(state, prepared)
        elif outcome == "unavailable":
            with pytest.raises(ProviderError) as error:
                patch_ui.offer_patch(state, prepared)
            assert error.value.kind == "authentication_rejected"
        else:
            patch_ui.offer_patch(state, prepared)
    status.assert_not_called()
    if outcome == "preview":
        assert "24 hours" not in capsys.readouterr().out
    assert consent == ([] if outcome == "preview" else ["asked"])
    if outcome == "sent":
        assert access.accepted == [("codex", MODEL, "persistent")]
        assert state.effort == "persistent" and state._login_effort is None
    else:
        assert not access.accepted
        assert state.effort is None and state._login_effort == (MODEL, "persistent")
