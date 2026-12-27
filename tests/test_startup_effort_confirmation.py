"""Startup reports each selected effort and persistent warning once."""
from contextlib import nullcontext
from unittest.mock import Mock

import pytest

from anaconda_harness import codex_models, console_preferences, model_ui, motion, review_options, terminal, terminal_dispatch, theme
from anaconda_harness.review import ProviderError


ASTRA = "gpt-6.3-astra"


@pytest.fixture
def startup(monkeypatch, tmp_path, rich_tty):
    rich_tty(width=79)
    blocks = []
    for module in (terminal, terminal_dispatch, review_options, model_ui):
        monkeypatch.setattr(module, "emit", lambda *items: blocks.extend(items))
    monkeypatch.setattr(terminal, "repository_root", lambda _: None)
    monkeypatch.setattr(terminal, "repository_context", lambda _: (None, None))
    monkeypatch.setattr(terminal, "repository_state", lambda _: None)
    monkeypatch.setattr(terminal.moved_profile, "offer", lambda _: True)
    monkeypatch.setattr(console_preferences, "save_model", Mock())
    monkeypatch.setattr(motion, "Waiting", lambda *_: nullcontext())
    catalog = Mock(return_value={"models": [{"id": ASTRA, "reasoning_efforts": ["high", "persistent"]}]})
    monkeypatch.setattr(codex_models, "catalog", catalog)

    def run(command, *, effort="persistent", inline=True, provider="codex"):
        ui = Mock(inline_choices=inline)
        ui.read.side_effect = EOFError
        monkeypatch.setattr(terminal, "interactive_console", lambda _: ui)
        choices = {
            "codex": {"model": ASTRA, "effort": effort, "skill": "code-review"},
            "claude-code": {"model": "claude-sonnet-4-6", "effort": None, "skill": "regression-review"},
        }
        monkeypatch.setattr(console_preferences, "load", lambda _path, name: choices[name].copy())
        options = {} if inline else {"model": ASTRA, "effort": effort}
        assert terminal.session(data_dir=tmp_path / "profile", provider=provider,
                                command=command, keep_open=True, **options) == 0
        assert not (tmp_path / "profile").exists()
        return blocks, ui

    return run, catalog


@pytest.mark.parametrize("command,saved_effort,expected", [
    (("/provedor", ""), "high", "high"),
    (("/provedor", ""), "persistent", "persistent"),
    (("/modelo", ASTRA), "high", "high"),
    (("/modelo", ASTRA), "persistent", "persistent"),
    (("/esforco", "high"), "persistent", "high"),
    (("/esforco", "persistent"), "high", "persistent"),
    (("/esforco", "auto"), "persistent", "auto"),
])
def test_successful_initial_choice_confirms_effort_once(startup, command, saved_effort, expected):
    run, _ = startup
    blocks, _ = run(command, effort=saved_effort)
    confirmations = [item for item in blocks if isinstance(item, theme.Field)
                     and item.label in {"Effort", "Requested effort"} and item.value == expected]
    warnings = [item for item in blocks if isinstance(item, theme.Note) and item.text == model_ui.PERSISTENT_NOTE]
    assert len(confirmations) == 1
    assert len(warnings) == (expected == "persistent")


def test_initial_provider_switch_reports_the_new_providers_effort_once(startup):
    run, _ = startup
    blocks, ui = run(("/provedor", "codex"), provider="claude-code")
    assert ui.read.call_args.kwargs["effort"] == "persistent"
    assert sum(isinstance(item, theme.Note) and item.text == model_ui.PERSISTENT_NOTE for item in blocks) == 1
    assert sum(isinstance(item, theme.Field) and item.label in {"Effort", "Requested effort"}
               and item.value == "persistent" for item in blocks) == 1


@pytest.mark.parametrize("command,kind", [
    (("/modelo", ""), "model"), (("/modelos", ""), "model"), (("/esforco", ""), "effort-model"),
    (("/esforco", ASTRA), "effort"), (("/skill", ""), "skill"),
    (None, None),
])
@pytest.mark.parametrize("inline", [True, False])
def test_initial_selector_or_plain_startup_keeps_one_persistent_warning(startup, command, kind, inline):
    run, _ = startup
    blocks, ui = run(command, inline=inline)
    warnings = [item for item in blocks if isinstance(item, theme.Note) and item.text == model_ui.PERSISTENT_NOTE]
    assert len(warnings) == 1
    confirmations = [item for item in blocks if isinstance(item, theme.Field)
                     and item.label in {"Effort", "Requested effort"} and item.value == "persistent"]
    assert len(confirmations) == (0 if inline else 1)
    assert (ui.read.call_args.kwargs["picker"].kind if kind else None) == kind


@pytest.mark.parametrize("command", [
    ("/provedor", "invalid"), ("/modelo", "too many words"), ("/esforco", "too many words"),
])
def test_failed_initial_choice_keeps_one_persistent_warning(startup, command):
    run, _ = startup
    blocks, ui = run(command)
    assert ui.mark_error.called
    assert sum(isinstance(item, theme.Note) and item.text == model_ui.PERSISTENT_NOTE for item in blocks) == 1


@pytest.mark.parametrize("command", [("/esforco", ""), ("/modelos", "")])
def test_failed_catalog_keeps_one_persistent_warning(startup, command):
    run, catalog = startup
    catalog.side_effect = ProviderError("transport_error", "Synthetic catalog failure.")
    blocks, _ = run(command)
    assert sum(isinstance(item, theme.Note) and item.text == model_ui.PERSISTENT_NOTE for item in blocks) == 1


@pytest.mark.parametrize("command", [("/modelo", ""), ("/modelos", ""), ("/esforco", "")])
def test_empty_initial_catalog_keeps_one_persistent_warning(startup, command):
    run, catalog = startup
    catalog.return_value = {"models": []}
    blocks, ui = run(command)
    assert ui.read.call_args.kwargs["picker"] is None
    assert sum(isinstance(item, theme.Note) and item.text == model_ui.PERSISTENT_NOTE for item in blocks) == 1
    assert sum(isinstance(item, theme.Field) and item.label in {"Effort", "Requested effort"}
               and item.value == "persistent" for item in blocks) == 1


def test_initial_provider_warning_is_rendered_once(monkeypatch, tmp_path, rich_tty, capsys):
    from anaconda_harness import i18n

    rich_tty(width=79)
    ui = Mock(inline_choices=True)
    ui.read.side_effect = EOFError
    monkeypatch.setattr(terminal, "interactive_console", lambda _: ui)
    monkeypatch.setattr(terminal, "repository_root", lambda _: None)
    monkeypatch.setattr(terminal, "repository_state", lambda _: None)
    monkeypatch.setattr(terminal.moved_profile, "offer", lambda _: True)
    monkeypatch.setattr(console_preferences, "load", lambda *_: {
        "model": ASTRA, "effort": "persistent", "skill": "code-review",
    })
    with i18n.using("en"):
        assert terminal.session(data_dir=tmp_path / "profile", command=("/provedor", ""), keep_open=True) == 0
    assert capsys.readouterr().out.count(model_ui.PERSISTENT_NOTE) == 1
    assert not (tmp_path / "profile").exists()
