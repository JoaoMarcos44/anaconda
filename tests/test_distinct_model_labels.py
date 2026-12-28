"""Long model variants remain distinguishable before a selection is confirmed."""
from unittest.mock import Mock

import pytest

from anaconda_harness import codex_models, console_hints, console_preferences, i18n, terminal, theme
from anaconda_harness.review import valid_model_id


MARKERS = ("J", "K")
MODELS = tuple("gpt-6-" + "common-" * 5 + marker + "-shared" * 6 for marker in MARKERS)
HISTORY = [("previous question", "previous answer")]


@pytest.fixture
def model_session(monkeypatch, tmp_path):
    entries = [
        {"slug": model, "priority": index, "visibility": "list",
         "supported_reasoning_levels": [{"effort": "high"}], "default_reasoning_level": "high"}
        for index, model in enumerate(MODELS)
    ]
    assert all(valid_model_id(model) for model in MODELS)
    models = codex_models._models(entries)
    assert tuple(row["id"] for row in models) == MODELS
    catalog = Mock(return_value={"models": models})
    monkeypatch.setattr(codex_models, "catalog", catalog)
    save = Mock()
    monkeypatch.setattr(console_preferences, "save_model", save)
    state = terminal.Session(data_dir=tmp_path / "profile", model="gpt-6-current",
                             effort="low", skill="code-review")
    state.inline_choices = True
    state.chat.history = HISTORY.copy()
    monkeypatch.setattr(state, "ask", Mock(side_effect=AssertionError("selection reached a provider")))
    return state, save


def render(picker, text, width):
    mode = theme.Mode(rich=True, color=False, unicode=True, width=width)
    fragments = console_hints.picker_lines(picker, text, mode, width, 24, framed=True)
    view = "".join(part for _, part in fragments)
    assert all(theme.cells(line) <= width for line in view.splitlines())
    return view


@pytest.mark.parametrize("command", ["/models", "/effort"])
@pytest.mark.parametrize("language", ["en", "pt"])
@pytest.mark.parametrize("width", [24, 40])
@pytest.mark.parametrize("number", [1, 2])
def test_focused_model_exposes_its_distinctive_id_before_enter(model_session, command, language, width, number):
    state, save = model_session
    with i18n.using(language):
        state.execute(command)
        assert state.picker.preview(str(number))[0] == (MODELS[number - 1],)
        view = render(state.picker, str(number), width)
        assert (state.model, state.effort, state.skill, state.chat.history) == (
            "gpt-6-current", "low", "code-review", HISTORY)
        save.assert_not_called()
        assert MARKERS[number - 1] in view

        state.execute(str(number))
        if command == "/effort":
            assert state.picker.model == MODELS[number - 1]
            assert (state.model, state.effort, state.chat.history) == ("gpt-6-current", "low", HISTORY)
            save.assert_not_called()
            state.execute("2")  # The second effort entry is high.
        expected_effort = "high" if command == "/effort" else None
        assert (state.model, state.effort, state.skill) == (MODELS[number - 1], expected_effort, "code-review")
        save.assert_called_once_with(state.data_dir, "codex", MODELS[number - 1], expected_effort)
    state.ask.assert_not_called()


@pytest.mark.parametrize("language", ["en", "pt"])
@pytest.mark.parametrize("width", [24, 40])
@pytest.mark.parametrize("number", [1, 2])
def test_pending_model_stays_identifiable_at_effort_step(model_session, language, width, number):
    state, save = model_session
    with i18n.using(language):
        state.execute("/effort")
        state.execute(str(number))
        assert state.picker.kind == "effort" and state.picker.model == MODELS[number - 1]
        assert (state.model, state.effort, state.chat.history) == ("gpt-6-current", "low", HISTORY)
        save.assert_not_called()
        view = render(state.picker, "2", width)
        assert MARKERS[number - 1] in view

        state.execute("2")
        assert (state.model, state.effort) == (MODELS[number - 1], "high")
        save.assert_called_once_with(state.data_dir, "codex", MODELS[number - 1], "high")
    state.ask.assert_not_called()


@pytest.mark.parametrize("command", ["/models", "/effort"])
@pytest.mark.parametrize("language", ["en", "pt"])
def test_wide_catalog_displays_full_original_ids(model_session, command, language):
    state, save = model_session
    with i18n.using(language):
        state.execute(command)
        view = render(state.picker, "", 100)
        assert all(model in view for model in MODELS)
        assert (state.model, state.effort, state.skill, state.chat.history) == (
            "gpt-6-current", "low", "code-review", HISTORY)
        save.assert_not_called()
    state.ask.assert_not_called()


@pytest.mark.parametrize("width", [20, 24, 40, 56])
@pytest.mark.parametrize("unicode", [False, True])
@pytest.mark.parametrize("step", ["list", "effort"])
def test_two_independent_model_variants_remain_visible_before_confirmation(model_session, monkeypatch, width, unicode, step):
    state, save = model_session
    combinations = [(tier, region) for tier in ("J", "K") for region in ("U", "V")]
    ids = tuple("gpt-" + "common-" * 4 + tier + "-shared" * 5 + "-" + region + "-release" * 4
                for tier, region in combinations)
    assert all(valid_model_id(name) for name in ids)
    monkeypatch.setattr(codex_models, "catalog", lambda: {"models": [
        {"id": name, "reasoning_efforts": ["high"]} for name in ids
    ]})
    mode = theme.Mode(rich=True, color=False, unicode=unicode, width=width)
    with i18n.using("en"):
        state.execute("/effort")
        for number, (tier, region) in enumerate(combinations, 1):
            if step == "effort":
                state.execute(str(number))
            parts = console_hints.picker_lines(state.picker, str(number) if step == "list" else "2",
                                               mode, width, 24, framed=True)
            lines = "".join(part for _, part in parts).splitlines()
            assert all(theme.cells(line) <= width for line in lines)
            if step == "list":
                shown, = (line for line in lines if f"{number}. " in line)
            else:
                shown = lines[1]
                state.execute("back")
            assert tier in shown and region in shown, shown
            assert state.model == "gpt-6-current" and state.effort == "low"
    save.assert_not_called()
    state.ask.assert_not_called()
