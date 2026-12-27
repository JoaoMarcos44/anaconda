"""A reasoning level belongs to one selected Codex model, never to the prompt."""
from unittest.mock import Mock

import pytest

from anaconda_harness import cli, codex, codex_models, implementation, terminal
from anaconda_harness.experiment_data import fixture_repository


ASTRA = "gpt-6.3-astra"
OTHER = "gpt-6.2-astra"


@pytest.fixture
def listing(monkeypatch):
    catalog = Mock(return_value={"models": [
        {"id": ASTRA, "reasoning_efforts": ["low", "medium", "ultra", "persistent"],
         "default_reasoning_effort": "medium"},
        {"id": OTHER, "reasoning_efforts": ["low", "high"], "default_reasoning_effort": "low"},
    ]})
    monkeypatch.setattr(codex_models, "catalog", catalog)
    return catalog


def test_select_effort_by_number_and_clear_on_model_or_provider_change(listing, capsys):
    state = terminal.Session(model=OTHER)
    state.execute("/modelos")
    assert state.model_efforts[ASTRA][-1] == "persistent"
    state.execute("/modelo 1 persistent")
    assert (state.model, state.effort, state.chat_settings().effort) == (ASTRA, "persistent", "persistent")
    report = capsys.readouterr().out
    assert "more tokens" in report and "24 hours" in report and "Requested effort" in report
    state.execute("/esforco")
    assert "persistent" in capsys.readouterr().out
    state.chat.history.append(("pedido", "resposta"))
    state.execute("/esforco medium")
    assert state.chat.history == [("pedido", "resposta")]
    state.execute("/modelo 2")
    assert state.effort is None and not state.chat.history
    state.execute("/effort high")
    assert state.effort == "high"
    state.execute("/provedor claude-code")
    assert state.effort is None and not state.model_efforts and not state.model_ids
    listing.assert_called_once_with()


def test_effort_is_checked_atomically_against_current_model_and_list(listing):
    state = terminal.Session(model=ASTRA)
    state.execute("/modelos")
    state.execute("/esforco persistent")
    for command in ("/modelo 2 persistent", "/modelo 1 high", "/effort bad", "/modelo 1 low high"):
        with pytest.raises(ValueError):
            state.execute(command)
        assert (state.model, state.effort) == (ASTRA, "persistent")
    state.execute("/esforco auto")
    assert state.effort is None
    state.execute(f"/modelo {OTHER}")
    with pytest.raises(ValueError):
        state.execute("/esforco persistent")
    assert state.effort is None


@pytest.mark.parametrize("default", ["medium", None])
def test_auto_defers_to_codex_and_distinguishes_the_listed_default(listing, default, tmp_path, capsys):
    state = terminal.Session(model=ASTRA, effort="low", data_dir=tmp_path / "profile")
    listing.return_value["models"][0]["default_reasoning_effort"] = default
    state.execute("/effort 1")
    menu = capsys.readouterr().out
    row = next(line for line in menu.splitlines() if "1. auto" in line)
    assert "Codex settings" in row
    assert ("listed default medium" in row) == bool(default)
    state.execute("auto")
    assert state.effort is None and "Codex settings" in capsys.readouterr().out
    listing.assert_called_once_with()


@pytest.mark.parametrize("rich", [False, True])
@pytest.mark.parametrize("language", ["en", "pt"])
def test_auto_uses_codex_settings_in_help_and_confirmation(
        rich, language, request, monkeypatch, tmp_path, capsys):
    from anaconda_harness import i18n

    if rich:
        request.getfixturevalue("rich_tty")(width=79)
    state = terminal.Session(model=ASTRA, effort="low", data_dir=tmp_path / "profile")
    state.chat.history = [("previous", "answer")]
    catalog = Mock(side_effect=AssertionError("unexpected catalog lookup"))
    monkeypatch.setattr(codex_models, "catalog", catalog)
    with i18n.using(language):
        state.execute("/help effort")
        guide = capsys.readouterr().out
        shortcut = i18n.usage("/effort") + " auto"
        line, = [line.strip() for line in guide.splitlines() if line.strip().startswith(shortcut)]
        assert ("Codex settings" if language == "en" else "configurações do Codex") in line
        assert state.effort == "low"
        state.execute("/effort auto")
        confirmation = capsys.readouterr().out
        assert i18n.tr("Follow Codex settings.") in confirmation
        assert "auto" in confirmation
        assert state.chat_settings().effort is None and state.model == ASTRA
        assert state.chat.history == [("previous", "answer")]
        assert not state.data_dir.exists()
        catalog.assert_not_called()


@pytest.mark.parametrize("language", ["en", "pt"])
@pytest.mark.parametrize("width", [38, 39, 48, 79, 100])
@pytest.mark.parametrize("command, expected_model, level", [
    ("/model 1", ASTRA, None),
    ("/model 2 auto", OTHER, None),
    ("/model 2", OTHER, "high"),
    ("/effort 1 medium", ASTRA, "medium"),
    ("/effort high", OTHER, "high"),
    ("/effort auto", OTHER, None),
    ("/effort 1 persistent", ASTRA, "persistent"),
])
def test_model_confirmation_shows_the_pair_and_explains_the_result(
        listing, language, width, command, expected_model, level, rich_tty, tmp_path, capsys):
    from anaconda_harness import console_preferences, i18n, model_ui, theme

    rich_tty(width=width)
    state = terminal.Session(model=OTHER, effort="high", data_dir=tmp_path / "profile")
    state.inline_choices = True
    state.chat.history = [("keep", "this")]
    with i18n.using(language):
        state.execute("/models")
        capsys.readouterr()
        state.execute(command)
        output = capsys.readouterr().out
        rows = output.splitlines()
        assert all(theme.cells(row) <= width for row in rows)
        assert i18n.tr("Model" if width < 48 else "Selected model") in rows[0]
        assert expected_model in rows[0]
        assert i18n.tr("Effort" if width < 48 else "Requested effort") in rows[1]
        assert rows[1].split()[-1] == (level or "auto")
        if level == "persistent":
            assert "24" in output and "Ctrl+C" in output
        else:
            assert i18n.tr(model_ui.EFFORT_HINTS[level or "auto"]) in " ".join(output.split())
    assert state.chat.history == ([("keep", "this")] if expected_model == OTHER else [])
    assert console_preferences.load(state.data_dir, "codex") == {"model": expected_model, "effort": level}
    listing.assert_called_once_with()


def test_claude_model_confirmation_does_not_suggest_codex_effort(rich_tty, tmp_path, capsys):
    rich_tty(width=39)
    state = terminal.Session(provider="claude-code", model="claude-a", data_dir=tmp_path / "profile")
    state.execute("/model claude-b")
    text = capsys.readouterr().out
    assert "claude-b" in text and "Codex" not in text and "effort" not in text.casefold()


@pytest.mark.parametrize("command", ["/model 1", "/model 2 auto"])
def test_plain_model_selection_explains_the_return_to_auto(listing, capsys, tmp_path, command):
    state = terminal.Session(model=OTHER, effort="high", data_dir=tmp_path / "profile")
    state.execute("/models")
    capsys.readouterr()
    state.execute(command)
    text = capsys.readouterr().out
    assert "Requested effort: auto" in text and "Follow Codex settings." in text
    assert state.effort is None and not state.data_dir.exists()
    listing.assert_called_once_with()


def test_direct_level_explains_when_support_will_be_checked_without_a_lookup(listing, capsys):
    state = terminal.Session(model=OTHER)
    state.execute("/effort high")
    text = capsys.readouterr().out
    assert "before sending" in text and "/effort" in text
    listing.assert_not_called()
    state.execute("/effort 2 high")
    assert "before sending" not in capsys.readouterr().out
    listing.assert_called_once_with()


def test_unlisted_model_can_be_selected_but_not_paired_with_an_unavailable_level(listing, tmp_path):
    state = terminal.Session(model=OTHER, effort="low", data_dir=tmp_path / "profile")
    state.inline_choices = True
    state.chat.history.append(("question", "answer"))
    state.execute("/models")
    with pytest.raises(ValueError, match="listed model"):
        state.execute("/model custom-model high")
    assert (state.model, state.effort) == (OTHER, "low")
    assert state.chat.history and not state.data_dir.exists()
    state.execute("/model custom-model")
    assert state.model == "custom-model" and state.effort is None
    with pytest.raises(ValueError, match="listed model"):
        state.execute("/effort high")
    assert state.effort is None
    state.execute("/effort auto")
    listing.assert_called_once_with()


def test_login_and_restore_forget_explicit_effort(listing, monkeypatch, tmp_path):
    from anaconda_harness import terminal_dispatch

    state = terminal.Session(model=ASTRA, data_dir=tmp_path)
    monkeypatch.setattr(codex, "logged_in", lambda: False)
    state.execute("/modelos")
    state.execute("/esforco persistent")
    with pytest.raises(ValueError):
        state.execute("/login")
    assert not state.model_efforts and state.effort is None
    state.execute("/modelos")
    state.execute("/esforco persistent")
    saved = {"scope": ".", "model": OTHER, "budget_tokens": 32000, "audit_id": None,
             "provider": "codex", "blue": False, "skill": None, "use_sources": False, "stale": False}
    monkeypatch.setattr(terminal_dispatch, "resume", lambda *_: saved)
    state.execute("/retomar")
    assert state.model == OTHER and state.effort is None and not state.model_efforts


def test_cli_question_passes_effort_as_native_option_only(tmp_path, monkeypatch):
    send = Mock(return_value=("ok", {"input_tokens": 4, "output_tokens": 1}))
    monkeypatch.setattr(codex, "complete", send)
    code = cli.main(["--ledger-dir", str(tmp_path), "--model", ASTRA, "--esforco", "persistent",
                     "--prompt", "Como arredondar um total?"])
    assert code == 0
    assert send.call_count == 1 and send.call_args.kwargs["effort"] == "persistent"
    assert send.call_args.args[1] == ASTRA
    assert "model_reasoning_effort" not in send.call_args.args[0]


@pytest.mark.parametrize("options", [
    ["--model", OTHER, "--effort", "persistent"],
    ["--model", ASTRA, "--effort", "turbo"],
    ["--provider", "claude-code", "--model", ASTRA, "--effort", "persistent"],
])
def test_cli_rejects_invalid_effort_before_conversation(options, monkeypatch, tmp_path):
    send = Mock(side_effect=AssertionError("envio inesperado"))
    monkeypatch.setattr(codex, "complete", send)
    assert cli.main(["--ledger-dir", str(tmp_path), *options, "--prompt", "teste"]) != 0
    assert not list(tmp_path.iterdir())
    send.assert_not_called()


def test_preview_never_queries_login_or_catalog_and_generation_forwards_effort(tmp_path, monkeypatch, capsys):
    repo = tmp_path / "loja"
    profile = tmp_path / "profile"
    fixture_repository(repo, {"src/loja.py": "def total(quantidade): return quantidade\n"}, "base")
    blocked = Mock(side_effect=AssertionError("acesso externo inesperado"))
    monkeypatch.setattr(codex_models, "catalog", blocked)
    monkeypatch.setattr(codex, "logged_in", blocked)
    send = Mock(return_value=("resposta sintética sem diff", {}))
    monkeypatch.setattr(codex, "complete", send)
    args = ["implementar", "--repo", str(repo), "--scope", ".", "--ledger-dir", str(profile),
            "--model", ASTRA, "--effort", "persistent", "--alvo", "src/loja.py", "Calcule descontos"]
    assert cli.main([*args, "--previa"]) == 0
    assert "persistent" in capsys.readouterr().out
    assert not profile.exists()
    send.assert_not_called()
    assert cli.main([*args, "--authorized"]) == 1
    assert send.call_count == 1 and send.call_args.kwargs["effort"] == "persistent"
    assert send.call_args.kwargs["schema"] == implementation.PATCH_SCHEMA
    blocked.assert_not_called()


def test_failed_resume_keeps_the_effort_and_the_model_list(listing, tmp_path):
    repo = tmp_path / "repo"
    fixture_repository(repo, {"a.py": "a = 1\n"}, "base")
    state = terminal.Session(model=OTHER, repo=repo, data_dir=tmp_path / "perfil")
    state.execute("/modelos")
    state.execute("/modelo 1 persistent")
    with pytest.raises(ValueError, match="checkpoint"):
        state.execute("/retomar")
    assert (state.model, state.effort) == (ASTRA, "persistent")
    assert state.model_ids == (ASTRA, OTHER)
