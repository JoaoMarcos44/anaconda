"""Model controls remain local and show the exact ID that a question will use."""
import unicodedata
from unittest.mock import Mock

import pytest

from anaconda_harness import (
    claude_code, cli, codex, codex_models, console_ui, i18n, private_prompt, terminal, terminal_dispatch,
)
from anaconda_harness.display import Cancelled
from anaconda_harness.experiment_data import fixture_repository


@pytest.fixture
def transport(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    send = Mock(return_value=("synthetic reply", None))
    monkeypatch.setattr(codex, "complete", send)
    monkeypatch.setattr(claude_code, "complete", Mock(side_effect=AssertionError("unexpected Claude request")))
    monkeypatch.setattr(codex_models, "catalog", lambda: {"models": [
        {"id": "gpt-alpha", "reasoning_efforts": ["low", "high"], "default_reasoning_effort": "low"},
    ]})
    return send


@pytest.mark.parametrize("lang, retry, intervening", [
    ("pt", "tente de novo", ("/provedor",)),
    ("en", "try again", ("/provider claude-code", "/provider codex")),
    ("en", "retry", ()),
])
def test_retry_of_invalid_model_number_never_becomes_a_question(transport, lang, retry, intervening):
    with i18n.using(lang):
        state = terminal.Session()
        state.execute("/models")
        with pytest.raises(ValueError, match="/models"):
            state.execute("09")
        for command in intervening:
            state.execute(command)
        with pytest.raises(ValueError, match="/models"):
            state.execute(retry)
        transport.assert_not_called()
        if intervening:
            state.execute("/models")
        state.execute("1")
        assert state.model == "gpt-alpha"
        transport.assert_not_called()
        state.execute("09")
        transport.assert_called_once()
        assert transport.call_args.args[1] == "gpt-alpha"


@pytest.mark.parametrize("inline", [False, True], ids=["line", "tui"])
@pytest.mark.parametrize("menu, mistake, correction, expected", [
    ("/models", "09", "1", ("gpt-alpha", None, None)),
    ("/models", "model 99", "model 1", ("gpt-alpha", None, None)),
    ("/models", "model 1 medium", "model 1 high", ("gpt-alpha", "high", None)),
    ("/models", "1 turbo", "1 high", ("gpt-alpha", "high", None)),
    ("/effort", "09", "1 high", ("gpt-alpha", "high", None)),
    ("/effort 1", "09", "2", ("gpt-alpha", "low", None)),
    ("/skill", "99", "4", ("gpt-current", "low", "code-review")),
    ("/skill", "skill 99", "4", ("gpt-current", "low", "code-review")),
    ("/effort", "effort 09", "1 high", ("gpt-alpha", "high", None)),
    ("/effort", "esforço 09", "1 high", ("gpt-alpha", "high", None)),
])
def test_retry_of_an_invalid_choice_leaves_the_menu_available_for_correction(
        transport, tmp_path, inline, menu, mistake, correction, expected):
    state = terminal.Session(model="gpt-current", effort="low", data_dir=tmp_path / "profile")
    state.inline_choices = inline
    state.execute(menu)
    picker = state.picker
    assert picker is not None
    for line in (mistake, "retry", "try again"):
        with pytest.raises(ValueError):
            state.execute(line)
        assert state.picker == picker
        assert (state.model, state.effort, state.skill) == ("gpt-current", "low", None)
        assert not state.data_dir.exists()
    state.execute(correction)
    assert state.picker is None and not state.failed_line
    assert (state.model, state.effort, state.skill) == expected
    transport.assert_not_called()


@pytest.mark.parametrize("shortcut, expected", [
    ("model 1", ("gpt-alpha", None)),
    ("MODEL 01 HIGH", ("gpt-alpha", "high")),
    ("model gpt-alpha", ("gpt-alpha", None)),
    ("model gpt-alpha high", ("gpt-alpha", "high")),
    ("model 1 auto", ("gpt-alpha", None)),
])
@pytest.mark.parametrize("menu", [("/models",), ("/effort",), ("/effort 1",), ("/models", "")])
def test_bare_model_shortcuts_use_the_loaded_choices_without_sending_a_prompt(
        transport, tmp_path, shortcut, expected, menu):
    from anaconda_harness import console_preferences

    state = terminal.Session(model="gpt-current", effort="low", data_dir=tmp_path / "profile")
    state.inline_choices = True
    state.chat.history = [("previous", "answer")]
    for command in menu:
        state.execute(command)
    state.execute(shortcut)
    assert state.picker is None and not state.failed_line
    assert (state.model, state.effort) == expected
    assert not state.chat.history
    assert console_preferences.load(state.data_dir, "codex") == {"model": expected[0], "effort": expected[1]}
    transport.assert_not_called()


@pytest.mark.parametrize("menu,answer,kind", [
    ("/models", "gpt-", "model"), ("/models", "gpt-unlisted", "model"),
    ("/effort", "gpt-", "effort-model"), ("/effort 2", "m", "effort"), ("/skill", "re", "skill"),
])
@pytest.mark.parametrize("leave", ["", "/help"])
def test_retry_after_leaving_an_incomplete_choice_only_reopens_its_menu(
        transport, monkeypatch, tmp_path, menu, answer, kind, leave):
    models = [
        {"id": "gpt-alpha", "reasoning_efforts": ["low"]},
        {"id": "gpt-beta", "reasoning_efforts": ["minimal", "medium"]},
    ]
    monkeypatch.setattr(codex_models, "catalog", lambda: {"models": models})
    state = terminal.Session(model="gpt-alpha", effort="low", data_dir=tmp_path / "profile")
    state.inline_choices = True
    state.execute(menu)
    with pytest.raises(ValueError, match="Tab|listed model"):
        state.execute(answer)
    state.execute(leave)
    assert state.picker is None
    state.execute("try again")
    transport.assert_not_called()
    assert state.picker.kind == kind
    if kind == "effort":
        assert state.picker.model == "gpt-beta"
    assert (state.model, state.effort, state.skill) == ("gpt-alpha", "low", None)
    assert not state.data_dir.exists()


@pytest.mark.parametrize("form", ["NFC", "NFD"])
@pytest.mark.parametrize("level", ["HIGH", "auto", "turbo"])
@pytest.mark.parametrize("shell", [False, True])
def test_accented_effort_is_local_in_shell_and_console(transport, form, level, shell):
    verb = unicodedata.normalize(form, "esforço")
    with i18n.using("pt"):
        state = terminal.Session(effort="low")
        if shell:
            assert cli.main([verb, level]) == (1 if level == "turbo" else 0)
        elif level == "turbo":
            with pytest.raises(ValueError):
                state.execute(f"{verb} {level}")
            assert state.effort == "low"
        else:
            state.execute(f"{verb} {level}")
            assert state.effort == ("high" if level == "HIGH" else None)
    transport.assert_not_called()


@pytest.mark.parametrize("line", [
    "esforço high vale a pena?", "esforço estimado?", "model selection tutorial", "effort estimates for testing",
    "provider options?", "models available today?", "modelos disponíveis hoje",
    "model high", "model 2 is slow", "model gpt-alpha high?", "model training costs",
    "model gpt-alpha compared with beta?", "model 3 performance", "model accuracy",
])
def test_ordinary_questions_still_reach_the_conversation(transport, line):
    terminal.Session().execute(line)
    transport.assert_called_once()
    assert line in transport.call_args.args[0]


def test_explicit_questions_can_still_quote_an_effort_control(transport):
    line = "esforço high"
    terminal.Session().execute("/perguntar " + line)
    assert cli.main(["--prompt", line]) == 0
    assert transport.call_count == 2
    assert all(line in call.args[0] for call in transport.call_args_list)


@pytest.mark.parametrize("lang, model", [("pt", "Answer"), ("en", "Arquivo")])
@pytest.mark.parametrize("rich", [False, True])
def test_status_and_consent_keep_literal_model_id(transport, lang, model, rich, request, monkeypatch, capsys):
    if rich:
        request.getfixturevalue("rich_tty")(width=110)
    monkeypatch.setattr(terminal, "_confirm_send", lambda: False)
    monkeypatch.setattr(console_ui, "interactive_terminal", lambda: False)
    with i18n.using(lang):
        state = terminal.Session()
        state.execute(f"/model {model}")
        assert model in capsys.readouterr().out.split()
        for command in ("/provider", "/context-window"):
            state.execute(command)
            assert model in capsys.readouterr().out.split()
        state.execute("What model are you using?")
        assert model + "." in capsys.readouterr().out.split()
        state.execute("/provider claude-code")
        state.execute(f"/model {model}")
        capsys.readouterr()
        with pytest.raises(Cancelled):
            state.execute("/ask How do I round a number?")
        assert model in capsys.readouterr().out.split()
        assert cli.main(["--model", model, "provider"]) == 0
        assert model in capsys.readouterr().out.split()
    transport.assert_not_called()


@pytest.mark.parametrize("lang, model", [("pt", "Answer"), ("en", "Arquivo")])
@pytest.mark.parametrize("operation", ["private", "resume", "create"])
def test_local_and_private_views_show_the_requested_id(transport, lang, model, operation, monkeypatch, capsys):
    with i18n.using(lang):
        state = terminal.Session(model=model)
        if operation == "private":
            monkeypatch.setattr(console_ui, "interactive_terminal", lambda: True)
            monkeypatch.setattr(console_ui, "discard_pending_input", lambda: None)
            monkeypatch.setattr(private_prompt, "read_hidden", lambda: "How to round a [private]value[/private]?")
            monkeypatch.setattr(terminal, "_confirm_send", lambda: False)
            with pytest.raises(Cancelled):
                state.execute("/private")
        elif operation == "resume":
            saved = {"scope": ".", "model": model, "budget_tokens": 32000, "audit_id": None,
                     "provider": "codex", "blue": False, "skill": None, "use_sources": False, "stale": False}
            monkeypatch.setattr(terminal_dispatch, "resume", lambda *_: saved)
            state.execute("/resume")
        else:
            state.execute("/create --preview cart Add a discount")
        assert model in capsys.readouterr().out.split()
    transport.assert_not_called()


@pytest.mark.parametrize("lang, model", [("pt", "Answer"), ("en", "Arquivo")])
@pytest.mark.parametrize("operation", ["plan", "implement", "audit"])
def test_review_previews_keep_literal_model_id(transport, lang, model, operation, monkeypatch, tmp_path, rich_tty, capsys):
    repo = tmp_path / "project"
    fixture_repository(repo, {"price.py": "def price(): return 2\n"}, "shop")
    monkeypatch.setattr(terminal, "_confirm_send", lambda: False)
    monkeypatch.setattr(claude_code, "review", Mock(side_effect=AssertionError("unexpected audit")))
    with i18n.using(lang):
        state = terminal.Session(repo=repo, model=model, provider="claude-code")
        if operation == "audit":
            with pytest.raises(Cancelled):
                state.execute("/audit")
        elif operation == "implement":
            state.execute("/implement --preview --target=price.py Add a discount")
        else:
            state.execute("/plan")
        assert model in capsys.readouterr().out.split()
    transport.assert_not_called()
