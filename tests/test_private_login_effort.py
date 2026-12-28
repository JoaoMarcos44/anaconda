"""Private sends preserve an effort pending after a failed Codex login."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from anaconda_harness import codex, console_ui, i18n, private_prompt, prompt_privacy, terminal, vault_store
from anaconda_harness.conversation import Conversation
from anaconda_harness.display import Cancelled
from anaconda_harness.review import ProviderError


MODEL = "gpt-6.3-astra"
PRIVATE = "SampleConfidentialZeta987"
PUBLIC = "Describe the order."
HIDDEN_QUESTION = f"{PUBLIC} [private]{PRIVATE}[/private]"
REDACTED_QUESTION = f"{PUBLIC} {prompt_privacy.MASK}"


@pytest.fixture
def private_console(tmp_path, monkeypatch, capsys):
    state = terminal.Session(repo=tmp_path, data_dir=tmp_path / "profile", model=MODEL)
    state.inline_choices = True
    state.chat.history = [("Earlier question", "Earlier answer")]
    state.transcript = [("Earlier question", "Earlier answer", "Earlier model")]
    flow = SimpleNamespace(state=state, consent=True, failure=False, confirmations=[], sent=[])

    status = Mock(return_value=True)
    monkeypatch.setattr(codex, "logged_in", status)
    blocked = Mock(side_effect=AssertionError("unexpected real Codex client access"))
    for name in ("login_chatgpt", "verified_binary", "executable", "complete"):
        monkeypatch.setattr(codex, name, blocked)
    monkeypatch.setattr(terminal, "client_present", lambda _: True)
    monkeypatch.setattr(console_ui, "interactive_terminal", lambda: True)
    monkeypatch.setattr(console_ui, "discard_pending_input", lambda: None)
    monkeypatch.setattr(private_prompt, "read_hidden", Mock(return_value=HIDDEN_QUESTION))

    def consent():
        flow.confirmations.append(capsys.readouterr().out)
        return flow.consent

    def vault_consent(prompt):
        if "save confidential text" in prompt:
            return True
        return consent()

    monkeypatch.setattr(terminal, "_confirm_send", consent)
    monkeypatch.setattr(console_ui, "ask", Mock(return_value="2"))
    monkeypatch.setattr(console_ui, "agreed", vault_consent)
    require = Mock()
    save = Mock(return_value=("synthetic-vault-id",))
    monkeypatch.setattr(vault_store, "require", require)
    monkeypatch.setattr(vault_store, "save", save)

    def send(chat, question, settings, source=None, *, confirm=None, data_dir=None):
        assert chat is not state.chat and not chat.history and source is None
        assert prompt_privacy.in_private_turn()
        assert flow.confirmations and flow.consent
        flow.sent.append((question, settings.model, settings.effort))
        if flow.failure:
            raise ProviderError("transport_error", "Synthetic provider failure.")
        return {"answer": "Synthetic answer."}

    monkeypatch.setattr(Conversation, "ask", send)
    flow.status, flow.blocked, flow.require, flow.save = status, blocked, require, save
    return flow


def pending(flow, effort):
    flow.state.effort = effort
    flow.state.failed_codex_login("codex", MODEL, effort)
    assert flow.state.effort is None and flow.state._login_effort == (MODEL, effort)


def invoke(flow, route):
    with i18n.using("en"):
        flow.state.execute(route)


def assert_private_state(flow, capsys):
    captured = capsys.readouterr()
    output = "".join(flow.confirmations) + captured.out + captured.err
    assert PRIVATE not in output
    assert PRIVATE not in repr(flow.sent)
    assert flow.state.chat.history == [("Earlier question", "Earlier answer")]
    assert flow.state.transcript == [("Earlier question", "Earlier answer", "Earlier model")]
    assert PRIVATE not in flow.state.failed_line
    assert not flow.state.data_dir.exists()
    flow.blocked.assert_not_called()
    flow.status.assert_not_called()


def assert_effort_before_consent(flow, effort):
    assert flow.confirmations
    shown = flow.confirmations[-1]
    assert "Requested effort" in shown and effort in shown
    assert shown.count("24 hours") == int(effort == "persistent")


@pytest.mark.parametrize("route", ["/private", "/vault"])
@pytest.mark.parametrize("effort", ["high", "persistent"])
def test_private_send_uses_pending_effort_and_warns_before_consent(private_console, capsys, route, effort):
    flow = private_console
    pending(flow, effort)
    invoke(flow, route)

    assert flow.sent == [(REDACTED_QUESTION, MODEL, effort)]
    assert_effort_before_consent(flow, effort)
    assert flow.state.effort == effort and flow.state._login_effort is None
    if route == "/vault":
        flow.require.assert_called_once_with(flow.state.data_dir)
        flow.save.assert_called_once_with(flow.state.data_dir, (PRIVATE,))
    assert_private_state(flow, capsys)


@pytest.mark.parametrize("route", ["/private", "/vault"])
@pytest.mark.parametrize("effort", ["high", "persistent"])
def test_cancelling_private_send_keeps_effort_pending_without_login_lookup(private_console, capsys, route, effort):
    flow = private_console
    pending(flow, effort)
    flow.consent = False
    flow.status.side_effect = AssertionError("cancelled request must not query login")

    if route == "/private":
        with pytest.raises(Cancelled):
            invoke(flow, route)
    else:
        invoke(flow, route)

    assert_effort_before_consent(flow, effort)
    assert not flow.sent and flow.state.effort is None
    assert flow.state._login_effort == (MODEL, effort)
    flow.status.assert_not_called()
    assert_private_state(flow, capsys)


@pytest.mark.parametrize("route", ["/private", "/vault"])
@pytest.mark.parametrize("effort", ["high", "persistent"])
def test_provider_failure_keeps_private_effort_pending(private_console, capsys, route, effort):
    flow = private_console
    pending(flow, effort)
    flow.failure = True

    with pytest.raises(ProviderError, match="Synthetic provider failure"):
        invoke(flow, route)

    assert flow.sent == [(REDACTED_QUESTION, MODEL, effort)]
    assert_effort_before_consent(flow, effort)
    assert flow.state.effort is None and flow.state._login_effort == (MODEL, effort)
    assert_private_state(flow, capsys)

    flow.failure = False
    invoke(flow, route)
    assert flow.sent == [(REDACTED_QUESTION, MODEL, effort)] * 2
    assert len(flow.confirmations) == 2
    assert_effort_before_consent(flow, effort)
    assert flow.state.effort == effort and flow.state._login_effort is None
    assert_private_state(flow, capsys)


@pytest.mark.parametrize("route", ["/private", "/vault"])
def test_private_send_without_pending_effort_does_not_check_login(private_console, capsys, route):
    flow = private_console
    flow.state.effort = "high"
    flow.status.side_effect = AssertionError("no pending effort to recover")
    invoke(flow, route)

    assert flow.sent == [(REDACTED_QUESTION, MODEL, "high")]
    flow.status.assert_not_called()
    assert_private_state(flow, capsys)
