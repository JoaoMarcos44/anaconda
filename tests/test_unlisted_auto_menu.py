"""The effort picker previews auto for the active model even when it is unlisted."""
from unittest.mock import Mock

import pytest
from prompt_toolkit.data_structures import Size
from prompt_toolkit.document import Document
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from anaconda_harness import console_hints, console_preferences, console_ui, i18n, terminal, theme
from tests.test_console_choices import _prompt_timeout, catalog, session  # noqa: F401 - fixtures


@pytest.fixture
def unlisted(session, catalog, monkeypatch):
    session.model = "gpt-custom"
    session.effort = "high"
    session.inline_choices = True
    catalog.return_value["models"].append({"id": "auto", "reasoning_efforts": ["high"]})
    saved = Mock()
    monkeypatch.setattr(console_preferences, "save_model", saved)
    return session, catalog, saved


@pytest.mark.parametrize("language", ["en", "pt"])
@pytest.mark.parametrize("width,rows", [(36, 16), (80, 24)])
@pytest.mark.parametrize("pending", [False, True])
def test_unlisted_auto_previews_the_active_model_without_selecting_a_catalog_row(
        unlisted, language, width, rows, pending):
    state, catalog, saved = unlisted
    with i18n.using(language):
        state.execute("/effort")
        if pending:
            state.execute("1")
            state.execute("back")
            assert state.picker.pending_model == "gpt-small"
        picker = state.picker
        assert picker.preview("AUTO") == ((), ("auto",))
        parts = console_hints.picker_lines(picker, "AUTO", theme.Mode(rich=True), width, rows)
        view = " ".join("".join(text for _, text in parts).split())
        assert i18n.tr("Follow Codex settings for the current model.") in view
        assert i18n.tr("Changing models starts a new chat.") not in view
        assert not any(style == "class:completion-menu.completion.current" for style, _ in parts)
        assert "#1" not in view and "#2" not in view and "#3" not in view
        assert "gpt-custom" in view
        if width == 80:
            assert i18n.tr("Changing effort keeps this chat.") in view

        output = DummyOutput()
        output.get_size = lambda: Size(rows=rows, columns=width)
        with create_pipe_input() as source:
            ui = console_ui._ConsoleUI(terminal.completion_commands(), input=source, output=output)
            ui._picker = picker
            ui._session.default_buffer.reset(Document("AUTO"))
            toolbar = "".join(text for _, text in ui._toolbar())
        assert "Enter" in toolbar and "Esc" in toolbar
        assert i18n.tr("Select") in toolbar and i18n.tr("Choose a model") not in toolbar
        assert (state.model, state.effort, state.chat.history) == ("gpt-custom", "high", [("keep", "this")])
        saved.assert_not_called()
        state.execute("AUTO")
    assert state.picker is None and (state.model, state.effort) == ("gpt-custom", None)
    assert state.chat.history == [("keep", "this")]
    saved.assert_called_once_with(state.data_dir, "codex", "gpt-custom", None)
    catalog.assert_called_once_with()
    state.ask.assert_not_called()


@pytest.mark.parametrize("width", [23, 30, 32, 36, 38, 40, 44, 52, 80])
@pytest.mark.parametrize("language", ["en", "pt"])
def test_paginated_auto_never_hides_the_model_behind_the_page_number(unlisted, width, language):
    state, catalog, saved = unlisted
    catalog.return_value["models"].extend(
        {"id": f"gpt-choice-{n}", "reasoning_efforts": ["low"]} for n in range(100))
    with i18n.using(language):
        state.execute("/effort")
        parts = console_hints.picker_lines(state.picker, "auto", theme.Mode(rich=True), width - 4, 17, framed=True)
    lines = "".join(text for _, text in parts).splitlines()
    assert len(lines) <= 13 and all(theme.cells(row) <= width - 4 for row in lines)
    assert any("gpt-custom" in line for line in lines[:2]), lines
    assert "/103" in lines[0] and "high" in " ".join(lines[:2]), lines
    assert not any(style == "class:completion-menu.completion.current" for style, _ in parts)
    assert (state.model, state.effort, state.chat.history) == ("gpt-custom", "high", [("keep", "this")])
    saved.assert_not_called()
    state.ask.assert_not_called()


@pytest.mark.parametrize("language", ["en", "pt"])
@pytest.mark.parametrize("finish", ["enter", "escape"])
def test_f1_and_cancel_do_not_change_the_unlisted_auto_choice(unlisted, language, finish):
    state, _, saved = unlisted
    with i18n.using(language):
        state.execute("/effort")
        with create_pipe_input() as source, _prompt_timeout(source):
            ui = console_ui._ConsoleUI(terminal.completion_commands(), input=source, output=DummyOutput())
            ui._session.app.ttimeoutlen = 0.05
            source.send_text("auto\x1bOP" + ("\r" if finish == "enter" else "\x1b"))
            line = ui.read("shop", ".", state.model, picker=state.picker, model_ids=state.model_ids)
        assert line == ("auto" if finish == "enter" else "")
        state.execute(line)
    assert state.picker is None and state.model == "gpt-custom" and state.chat.history == [("keep", "this")]
    assert state.effort == (None if finish == "enter" else "high")
    if finish == "enter":
        saved.assert_called_once_with(state.data_dir, "codex", "gpt-custom", None)
    else:
        saved.assert_not_called()
    state.ask.assert_not_called()


@pytest.mark.parametrize("keys, expected", [("au\t", "3"), ("au\x1b[Z", "3"), ("AU", "AU")])
def test_completing_the_model_named_auto_still_opens_the_level_list(unlisted, keys, expected):
    state, _, saved = unlisted
    state.execute("/effort")
    with create_pipe_input() as source, _prompt_timeout(source):
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=source, output=DummyOutput())
        source.send_text(keys + "\r")
        entry = ui.read("shop", ".", state.model, picker=state.picker, model_ids=state.model_ids)
    assert entry == expected
    state.execute(entry)
    assert state.picker.kind == "effort" and state.picker.model == "auto"
    assert (state.model, state.effort, state.chat.history) == ("gpt-custom", "high", [("keep", "this")])
    saved.assert_not_called()
    state.ask.assert_not_called()


@pytest.mark.parametrize("entry, current, hidden", [
    ("auto", "gpt-custom", True), ("AUTO", "gpt-small", True),
    ("medium", "gpt-small", True), ("high", "gpt-small", False),
    ("auto", "gpt-small", True), ("/help", "gpt-custom", False),
])
def test_only_available_shortcuts_are_removed_from_scrollback(unlisted, entry, current, hidden):
    state, catalog, saved = unlisted
    catalog.return_value["models"].pop()  # No model name matches any level.
    state.model = current
    state.execute("/effort")
    with create_pipe_input() as source, _prompt_timeout(source):
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=source, output=DummyOutput())
        source.send_text(entry + "\r")
        line = ui.read("shop", ".", state.model, picker=state.picker, model_ids=state.model_ids)
        assert line == entry and ui._session.app.erase_when_done is hidden
    saved.assert_not_called()
    state.ask.assert_not_called()


def test_model_named_auto_stays_selectable_by_prefix(unlisted):
    state, _, saved = unlisted
    state.execute("/effort")
    assert state.picker.preview("au") == (("auto",), None)
    state.execute("au")
    assert state.picker.kind == "effort" and state.picker.model == "auto"
    assert (state.model, state.effort, state.chat.history) == ("gpt-custom", "high", [("keep", "this")])
    state.execute("")
    assert state.picker is None
    saved.assert_not_called()


@pytest.mark.parametrize("level", ["high", "medium", "low"])
def test_other_unlisted_levels_are_still_rejected(unlisted, level):
    state, _, saved = unlisted
    state.execute("/effort")
    picker = state.picker
    assert picker.preview(level) == ((), ())
    with pytest.raises(ValueError, match="listed model"):
        state.execute(level)
    assert state.picker is picker and (state.model, state.effort) == ("gpt-custom", "high")
    assert state.chat.history == [("keep", "this")]
    saved.assert_not_called()


def test_direct_auto_for_an_unlisted_model_stays_available(unlisted):
    state, catalog, saved = unlisted
    state.execute("/effort auto")
    assert (state.model, state.effort, state.chat.history) == ("gpt-custom", None, [("keep", "this")])
    catalog.assert_not_called()
    saved.assert_called_once_with(state.data_dir, "codex", "gpt-custom", None)
