"""Show the effort that a pending login recovery will use on the next send."""
from contextlib import nullcontext
import re
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from anaconda_harness import codex, codex_models, console_hints, console_preferences, i18n, motion, terminal, theme
from anaconda_harness.review import ProviderError


MODEL = "gpt-6.3-astra"
OTHER = "gpt-6.2-astra"
HISTORY = [("Earlier question", "Earlier answer")]


@pytest.fixture
def chooser(tmp_path, monkeypatch):
    catalog = Mock(return_value={"models": [
        {"id": MODEL, "reasoning_efforts": ["low", "high", "persistent"], "default_reasoning_effort": "low"},
        {"id": OTHER, "reasoning_efforts": ["low", "high"], "default_reasoning_effort": "low"},
    ]})
    monkeypatch.setattr(codex_models, "catalog", catalog)
    monkeypatch.setattr(motion, "Waiting", lambda *args, **kwargs: nullcontext())
    blocked = Mock(side_effect=AssertionError("display must not access a real client or profile"))
    for name in ("logged_in", "login_chatgpt", "verified_binary", "executable", "complete"):
        monkeypatch.setattr(codex, name, blocked)
    monkeypatch.setattr(console_preferences, "load", blocked)
    save = Mock()
    monkeypatch.setattr(console_preferences, "save_model", save)
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("COLUMNS", "120")

    def make(effort, inline):
        monkeypatch.setattr(theme, "_is_tty", lambda _: inline)
        state = terminal.Session(repo=tmp_path, data_dir=tmp_path / "profile", model=MODEL, effort=effort)
        state.inline_choices = inline
        state.line_terminal = not inline
        state.chat.history = HISTORY.copy()
        monkeypatch.setattr(state, "ask", blocked)
        state.failed_codex_login("codex", MODEL, effort)
        assert state.effort is None and state._login_effort == (MODEL, effort)
        return SimpleNamespace(state=state, catalog=catalog, blocked=blocked, save=save)

    return make


def assert_pending(choice, effort):
    assert choice.state.effort is None
    assert choice.state._login_effort == (MODEL, effort)
    assert choice.state.pending_codex_effort == effort
    assert choice.state.chat.history == HISTORY
    assert not choice.state.data_dir.exists()
    choice.blocked.assert_not_called()
    choice.save.assert_not_called()


def assert_pending_label(text, effort):
    normalized = " ".join(text.casefold().split())
    pending = r"(?:pending|awaiting|next (?:send|request|question|turn)|after (?:login|sign.in))"
    level = rf"\b{re.escape(effort)}\b"
    assert re.search(rf"(?:{pending}.{{0,100}}{level}|{level}.{{0,100}}{pending})", normalized), text
    assert not re.search(r"\beffort\s*:\s*auto\b", normalized), text
    if effort == "persistent":
        assert normalized.count("24 hours") == 1, text
        assert re.search(r"persistent.{0,100}24 hours.{0,100}(?:tokens|cost)", normalized) or re.search(
            r"persistent.{0,100}(?:tokens|cost).{0,100}24 hours", normalized), text


def picker_text(picker):
    mode = theme.Mode(rich=True, color=False, unicode=False, width=100)
    return "".join(text for _, text in console_hints.picker_lines(picker, "", mode, 100, 24))


def assert_selected(text, effort):
    assert re.search(rf"(?im)^\s*\*\s*\d+\.\s+{re.escape(effort)}(?:\s|$)", text), text


@pytest.mark.parametrize("inline", [False, True], ids=["text", "inline"])
@pytest.mark.parametrize("effort", ["high", "persistent"])
def test_provider_status_identifies_the_pending_level(chooser, capsys, inline, effort):
    choice = chooser(effort, inline)
    with i18n.using("en"):
        choice.state.execute("/provider")
    assert_pending_label(capsys.readouterr().out, effort)
    assert_pending(choice, effort)


@pytest.mark.parametrize("inline", [False, True], ids=["text", "inline"])
@pytest.mark.parametrize("command", ["/models", "/effort"])
@pytest.mark.parametrize("effort", ["high", "persistent"])
def test_model_list_shows_the_pending_level_without_activating_it(chooser, capsys, inline, command, effort):
    choice = chooser(effort, inline)
    with i18n.using("en"):
        choice.state.execute(command)
        picker = choice.state.picker
        assert picker.kind == ("model" if command == "/models" else "effort-model")
        assert picker.current == MODEL
        output = picker_text(picker) if inline else capsys.readouterr().out
    if inline:
        header = output.splitlines()[0]
        assert MODEL in header and re.search(rf"\b{effort}\b", header), output
        assert not re.search(r"\bauto\b", header), output
        assert "pending" in header.casefold(), output
    else:
        assert MODEL in output
        assert_pending_label(output, effort)
    assert_pending(choice, effort)
    choice.state.execute("")
    assert choice.state.picker is None
    assert_pending(choice, effort)


@pytest.mark.parametrize("inline", [False, True], ids=["text", "inline"])
@pytest.mark.parametrize("entry", ["direct", "through-list"])
@pytest.mark.parametrize("effort", ["high", "persistent"])
def test_current_models_level_menu_marks_pending_choice_and_cancel_preserves_it(chooser, capsys, inline, entry, effort):
    choice = chooser(effort, inline)
    with i18n.using("en"):
        if entry == "direct":
            choice.state.execute(f"/effort {MODEL}")
        else:
            choice.state.execute("/effort")
            capsys.readouterr()
            choice.state.execute("1")
        picker = choice.state.picker
        assert picker.kind == "effort" and picker.model == MODEL
        assert picker.current == effort
        output = picker_text(picker) if inline else capsys.readouterr().out
    assert_selected(output, effort)
    assert_pending(choice, effort)
    choice.state.execute("")
    assert choice.state.picker is None
    assert_pending(choice, effort)


@pytest.mark.parametrize("inline", [False, True], ids=["text", "inline"])
@pytest.mark.parametrize("effort", ["high", "persistent"])
def test_other_model_does_not_inherit_the_pending_level(chooser, inline, effort):
    choice = chooser(effort, inline)
    choice.state.execute(f"/effort {OTHER}")
    assert choice.state.picker.kind == "effort" and choice.state.picker.model == OTHER
    assert choice.state.picker.current is None
    assert_pending(choice, effort)
    choice.state.execute("")
    assert_pending(choice, effort)


@pytest.mark.parametrize("inline", [False, True], ids=["text", "inline"])
@pytest.mark.parametrize("command,condition", [
    ("/effort", "failure"), ("/effort", "empty"), ("/models", "empty"),
])
@pytest.mark.parametrize("effort", ["high", "persistent"])
def test_unavailable_catalog_explains_the_pending_level(chooser, capsys, inline, command, condition, effort):
    choice = chooser(effort, inline)
    if condition == "failure":
        choice.catalog.side_effect = ProviderError("authentication_rejected", "Synthetic catalog unavailable.")
    else:
        choice.catalog.return_value = {"models": []}
    with i18n.using("en"):
        choice.state.execute(command)
    assert choice.state.picker is None
    output = capsys.readouterr().out
    assert_pending_label(output, effort)
    if command == "/effort":
        assert output.count("Effort sets reasoning depth.") == 1
    assert_pending(choice, effort)


@pytest.mark.parametrize("inline", [False, True], ids=["text", "inline"])
@pytest.mark.parametrize("effort", ["high", "persistent"])
@pytest.mark.parametrize("selection,expected", [("auto", None), ("low", "low")])
def test_confirmed_level_supersedes_pending_effort(chooser, capsys, inline, effort, selection, expected):
    choice = chooser(effort, inline)
    with i18n.using("en"):
        choice.state.execute(f"/effort {MODEL}")
        choice.state.execute(selection)
        capsys.readouterr()
        choice.state.execute("/provider")
    text = capsys.readouterr().out
    assert choice.state.picker is None and choice.state.effort == expected
    assert choice.state._login_effort is None and choice.state.pending_codex_effort is None
    assert re.search(rf"(?im)^.*\beffort\b.*\b{selection}\b", text), text
    assert "pending" not in text.casefold()
    choice.save.assert_called_once_with(choice.state.data_dir, "codex", MODEL, expected)
    choice.blocked.assert_not_called()
    assert not choice.state.data_dir.exists()


@pytest.mark.parametrize("effort", ["high", "persistent"])
@pytest.mark.parametrize("language,pending", [("en", "pending"), ("pt", "pendente")])
def test_prompt_follows_pending_effort_through_cancel_and_replacement(
        tmp_path, monkeypatch, effort, language, pending):
    ui = Mock(inline_choices=True)
    ui.read.side_effect = ["/login", "/effort", "", "/effort low", "/exit"]
    monkeypatch.setattr(terminal, "interactive_console", lambda _: ui)
    monkeypatch.setattr(terminal, "repository_context", lambda _: (None, None))
    monkeypatch.setattr(terminal.moved_profile, "offer", lambda _: True)
    monkeypatch.setattr(console_preferences, "load", lambda *args: {})
    saved = Mock()
    monkeypatch.setattr(console_preferences, "save_model", saved)
    monkeypatch.setattr(motion, "Waiting", lambda *args, **kwargs: nullcontext())
    catalog = Mock(return_value={"models": [
        {"id": MODEL, "reasoning_efforts": ["low", "high", "persistent"]},
    ]})
    monkeypatch.setattr(codex_models, "catalog", catalog)
    status = Mock(return_value=False)
    monkeypatch.setattr(codex, "logged_in", status)
    unexpected = Mock(side_effect=AssertionError("must not send, authenticate or read a profile"))
    for name in ("login_chatgpt", "verified_binary", "executable", "complete"):
        monkeypatch.setattr(codex, name, unexpected)
    monkeypatch.setattr(terminal.Session, "ask", unexpected)
    profile = tmp_path / "profile"
    with i18n.using(language):
        assert terminal.session(data_dir=profile, model=MODEL, effort=effort) == 0
    before, failed, menu, cancelled, confirmed = [call.kwargs for call in ui.read.call_args_list]
    assert before["effort"] == effort and confirmed["effort"] == "low"
    assert menu["picker"].kind == "effort-model" and cancelled["picker"] is None
    for state in (failed, menu, cancelled):
        assert state["effort"] and effort in state["effort"] and pending in state["effort"].casefold()
    assert menu["picker"].effort == menu["effort"]
    status.assert_called_once_with()
    catalog.assert_called_once_with()
    saved.assert_called_once_with(profile, "codex", MODEL, "low")
    unexpected.assert_not_called()
    assert not profile.exists()


@pytest.mark.parametrize("state", ["confirmed", "pending"])
@pytest.mark.parametrize("language,period", [("en", "24 hours"), ("pt", "24 horas")])
def test_empty_catalog_has_one_guide_and_one_duration(chooser, capsys, state, language, period):
    choice = chooser("persistent", False)
    choice.catalog.return_value = {"models": []}
    if state == "confirmed":
        assert choice.state.recover_codex_login_effort()
    with i18n.using(language):
        choice.state.execute("/effort")
        output = " ".join(capsys.readouterr().out.split())
        assert i18n.tr("Pending effort" if state == "pending" else "Requested effort") in output
        assert output.count(i18n.tr("Effort sets reasoning depth. Higher levels may cost time and tokens.")) == 1
        assert output.count(period) == 1 and "Ctrl+C" in output and "tokens" in output
        if language == "pt":
            assert "Pending effort" not in output
            assert i18n.tr("pending") == "pending"  # This could be a file or a folder name.
    choice.blocked.assert_not_called()
    choice.save.assert_not_called()
