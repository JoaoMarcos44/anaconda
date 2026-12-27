"""A choice is local, cancellable and only changes settings on confirmation."""
import threading
from contextlib import contextmanager
from unittest.mock import Mock, patch

import pytest
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from anaconda_harness import codex_models, console_ui, terminal, theme
from anaconda_harness.commands import SKILL_HINTS
from anaconda_harness.review import SKILLS, ProviderError
from tests.test_console_choices import catalog, session  # noqa: F401 - fixtures


def test_effort_chooses_model_then_level_in_one_visit(session, catalog, capsys):
    session.execute("/effort")
    menu = capsys.readouterr().out
    assert "Choose a model" in menu and "gpt-small" in menu and "gpt-6.3-astra" in menu
    assert "reasoning" in menu.lower() and "time" in menu and "tokens" in menu
    session.execute("2")
    menu = capsys.readouterr().out
    assert "Choose effort" in menu and "gpt-6.3-astra" in menu
    assert "default" in menu and "auto" in menu and "24 hours" in menu
    assert "medium" not in menu and "xhigh" in menu
    assert (session.model, session.effort) == ("gpt-small", "low")
    assert session.chat.history == [("keep", "this")]
    session.execute("3")
    assert (session.model, session.effort) == ("gpt-6.3-astra", "xhigh")
    assert not session.chat.history and session.picker is None
    assert session.model_windows[session.model][0] == 128000
    assert "new chat" in capsys.readouterr().out
    catalog.assert_called_once_with()


@pytest.mark.parametrize("choice", ["auto", "1", "medium", "3"])
def test_effort_only_change_preserves_context(session, catalog, choice):
    session.execute("/models")
    session.execute("/effort")
    session.execute("1")
    session.execute(choice)
    assert session.model == "gpt-small" and session.effort == (None if choice in ("auto", "1") else "medium")
    assert session.chat.history == [("keep", "this")] and session.picker is None
    catalog.assert_called_once_with()


@pytest.mark.parametrize("sequence", [
    ["/effort", ""], ["/effort", "2", ""], ["/effort", "2", "back", ""], ["/skill", ""],
    ["/effort", "2", "/help effort"], ["/skill", "/help skills"],
])
def test_cancelling_never_changes_model_skill_or_history(session, catalog, sequence):
    for line in sequence:
        session.execute(line)
    assert session.picker is None
    assert (session.model, session.effort, session.skill) == ("gpt-small", "low", None)
    assert session.chat.history == [("keep", "this")]


def test_reject_bad_pair_locally_keep_picker_and_accept_correction(session, catalog):
    session.execute("/effort")
    for wrong in ("0", "3", "0" * 5000, "2 medium"):
        with pytest.raises(ValueError):
            session.execute(wrong)
        assert session.picker and session.model == "gpt-small"
    session.execute("2")
    for wrong in ("99", "medium", "hgh"):
        with pytest.raises(ValueError):
            session.execute(wrong)
        assert session.effort == "low" and session.model == "gpt-small" and session.picker
    session.execute("high")
    assert (session.model, session.effort) == ("gpt-6.3-astra", "high")
    assert session.picker is None


@pytest.mark.parametrize("line", ["2 high", "/effort 2 high", "/effort gpt-6.3-astra high", "/model 2 high"])
def test_choose_pair_with_one_line(session, catalog, line):
    session.execute("/effort")
    session.execute(line)
    assert (session.model, session.effort) == ("gpt-6.3-astra", "high")
    assert session.picker is None


@pytest.mark.parametrize("model", ["2", "gpt-6.3-astra"])
def test_effort_can_start_at_a_specific_model_in_a_fresh_console(session, catalog, model):
    from anaconda_harness import console_preferences

    session.inline_choices = True
    session.execute(f"/effort {model}")
    assert session.picker.kind == "effort" and session.picker.model == "gpt-6.3-astra"
    assert session.picker.values == ("auto", "high", "xhigh", "persistent")
    assert (session.model, session.effort) == ("gpt-small", "low")
    assert session.chat.history and not session.data_dir.exists()
    session.execute("back")
    assert session.picker.kind == "effort-model"
    session.execute("")
    assert session.chat.history and not session.data_dir.exists()
    session.execute(f"/effort {model} high")
    assert console_preferences.load(session.data_dir, "codex") == {"model": "gpt-6.3-astra", "effort": "high"}
    assert not session.chat.history and not session.picker
    catalog.assert_called_once_with()


@pytest.mark.parametrize("model", ["2", "gpt-6.3-astra"])
def test_quick_effort_pair_loads_compatible_choices_before_saving(session, catalog, model):
    session.inline_choices = True
    with pytest.raises(ValueError, match="auto, high, xhigh, persistent"):
        session.execute(f"/effort {model} medium")
    assert (session.model, session.effort) == ("gpt-small", "low")
    assert session.chat.history and not session.data_dir.exists()
    session.execute(f"/effort {model} high")
    assert (session.model, session.effort) == ("gpt-6.3-astra", "high")
    assert not session.chat.history
    catalog.assert_called_once_with()


def test_effort_only_shortcuts_do_not_load_the_catalog(session, catalog):
    for entry in ("/effort high", "/effort MEDIUM", "/effort auto"):
        session.execute(entry)
    assert session.model == "gpt-small" and session.effort is None and session.chat.history
    catalog.assert_not_called()


@pytest.mark.parametrize("line, model, level", [
    ("effort high", "gpt-small", "high"),
    ("effort AUTO", "gpt-small", None),
    ("effort 2 xhigh", "gpt-6.3-astra", "xhigh"),
    ("effort gpt-6.3-astra high", "gpt-6.3-astra", "high"),
    ("esforço 2 HIGH", "gpt-6.3-astra", "high"),
    ("esforco gpt-6.3-astra high", "gpt-6.3-astra", "high"),
])
def test_unambiguous_effort_shortcuts_are_local_without_a_slash(session, catalog, line, model, level):
    session.execute(line)
    session.ask.assert_not_called()
    assert (session.model, session.effort) == (model, level)
    assert catalog.call_count == int(model != "gpt-small")


@pytest.mark.parametrize("text", [
    "effort estimates for testing", "effort high enough?", "effort versus cost",
    "effort required?", "esforço high vale a pena?", "effort 2 hours?",
])
def test_effort_questions_remain_conversational(session, catalog, text):
    session.ask = Mock()
    session.execute(text)
    session.ask.assert_called_once_with(text)
    catalog.assert_not_called()


@pytest.mark.parametrize("args, kind", [
    (["effort"], "effort-model"), (["effort", "2"], "effort"),
    (["effort", "gpt-6.3-astra"], "effort"), (["skill"], "skill"), (["skills"], "skill"),
])
def test_shell_shortcuts_open_the_requested_interactive_step(tmp_path, catalog, monkeypatch, args, kind):
    from anaconda_harness import cli

    ui = Mock(inline_choices=True)
    ui.read.side_effect = ["", "/exit"]
    profile = tmp_path / "profile"
    monkeypatch.setattr(console_ui, "interactive_terminal", lambda: True)
    monkeypatch.setattr(terminal, "interactive_console", lambda _: ui)
    monkeypatch.setattr(terminal, "repository_root", lambda _: None)
    monkeypatch.setattr(terminal, "repository_state", lambda _: "none")
    monkeypatch.setattr(terminal.Session, "ask", Mock(side_effect=AssertionError("provider question")))
    assert cli.main(["--ledger-dir", str(profile), *args]) == 0
    picker = ui.read.call_args_list[0].kwargs["picker"]
    assert picker.kind == kind
    if kind == "effort":
        assert picker.model == "gpt-6.3-astra" and "high" in picker.values
    assert ui.read.call_args_list[-1].kwargs["picker"] is None and not profile.exists()
    assert catalog.call_count == int(kind != "skill")


@pytest.mark.parametrize("selector", ["gpt-6.3-astra", "2"])
@pytest.mark.parametrize("pair", [False, True])
def test_redirected_effort_shortcuts_explain_the_next_step_without_persisting(
        tmp_path, catalog, monkeypatch, selector, pair, capsys):
    from anaconda_harness import cli, i18n

    profile = tmp_path / "profile"
    monkeypatch.setattr(console_ui, "interactive_terminal", lambda: False)
    monkeypatch.setattr(terminal, "interactive_console", Mock(side_effect=AssertionError("unexpected prompt")))
    monkeypatch.setattr(terminal.Session, "ask", Mock(side_effect=AssertionError("provider question")))
    args = ["--ledger-dir", str(profile), "effort", selector]
    with i18n.using("en"):
        if pair:
            assert cli.main([*args, "low"]) == 1
            assert "high" in capsys.readouterr().err
            args.append("high")
        assert cli.main(args) == 0
    out, err = capsys.readouterr()
    assert not err and "gpt-6.3-astra" in out and "high" in out
    assert "anaconda --console" in out and not profile.exists()
    assert "press Enter" not in out and "Choose a model number" not in out
    if pair:
        assert "--model gpt-6.3-astra --effort high" in out
    else:
        assert "Choose effort" in out and "xhigh" in out and "24 hours" in out
    assert catalog.call_count == 1 + int(pair)


def test_explicit_shell_level_stays_offline_and_explains_how_to_keep_it(tmp_path, catalog, monkeypatch, capsys):
    from anaconda_harness import cli, i18n

    profile = tmp_path / "profile"
    monkeypatch.setattr(console_ui, "interactive_terminal", lambda: True)
    monkeypatch.setattr(terminal, "interactive_console", Mock(side_effect=AssertionError("unexpected prompt")))
    with i18n.using("en"):
        assert cli.main(["--ledger-dir", str(profile), "effort", "high"]) == 0
    assert "anaconda --console --effort high" in capsys.readouterr().out
    assert not profile.exists()
    catalog.assert_not_called()


@pytest.mark.parametrize("shortcut", ["effort 2", "effort gpt-6.3-astra", "esforço 2"])
def test_bare_model_shortcut_waits_for_a_level_before_changing_chat(session, catalog, shortcut):
    session.inline_choices = True
    session.execute(shortcut)
    assert session.picker.kind == "effort" and session.picker.model == "gpt-6.3-astra"
    assert session.model == "gpt-small" and session.chat.history
    session.execute("high")
    assert session.model == "gpt-6.3-astra" and session.effort == "high"
    session.ask.assert_not_called()
    catalog.assert_called_once_with()


@pytest.mark.parametrize("args, hint", [
    (["effort", "auto"], "anaconda --console effort auto"),
    (["effort", "2", "auto"], "anaconda --console --model gpt-6.3-astra effort auto"),
    (["effort"], "anaconda --console effort"),
])
def test_redirected_defaults_never_suggest_an_invalid_effort_flag(args, hint, tmp_path, catalog, monkeypatch, capsys):
    from anaconda_harness import cli

    profile = tmp_path / "profile"
    monkeypatch.setattr(console_ui, "interactive_terminal", lambda: True)
    monkeypatch.setattr(terminal, "interactive_console", Mock(side_effect=AssertionError("unexpected prompt")))
    assert cli.main(["--ledger-dir", str(profile), "--format", "text", *args]) == 0
    out = capsys.readouterr().out
    assert hint in out and "--effort auto" not in out
    assert not profile.exists() and catalog.call_count == int(len(args) == 3)


@pytest.mark.parametrize("arg", ["turbo", "hiigh"])
def test_single_level_typos_stay_offline(arg, tmp_path, catalog, monkeypatch):
    from anaconda_harness import cli

    profile = tmp_path / "profile"
    monkeypatch.setattr(console_ui, "interactive_terminal", lambda: True)
    monkeypatch.setattr(terminal, "interactive_console", Mock(side_effect=AssertionError("unexpected prompt")))
    assert cli.main(["--ledger-dir", str(profile), "effort", arg]) == 1
    catalog.assert_not_called()
    assert not profile.exists()


def test_empty_catalog_never_accepts_a_quick_pair(session, catalog):
    session.inline_choices = True
    catalog.return_value = {"models": []}
    with pytest.raises(ValueError, match="No models"):
        session.execute("/effort gpt-6.3-astra high")
    assert not session.data_dir.exists() and session.model == "gpt-small"
    assert session.chat.history and session.effort == "low"


def test_missing_or_offline_catalog_still_teaches_effort_locally(session, catalog, capsys):
    catalog.side_effect = ProviderError("authentication_rejected", "Sign in with /login sign-in.")
    session.execute("/effort")
    output = capsys.readouterr().out
    assert "/login" in output and "/effort" in output and "low" in output and "24 hours" in output
    assert session.picker is None and session.model == "gpt-small" and session.effort == "low"
    catalog.side_effect = None
    catalog.return_value = {"models": []}
    session.execute("/effort")
    assert "No models" in capsys.readouterr().out and not session.picker


def test_help_and_completion_explain_every_supported_level(session, catalog, capsys):
    session.execute("/help effort")
    output = capsys.readouterr().out
    catalog.assert_not_called()
    completer = console_ui._ConsoleCompleter(terminal.completion_commands())
    completer.current_model = "gpt-6.3-astra"
    completer.model_efforts = {completer.current_model: codex_models.EFFORTS}
    choices = list(completer.get_completions(Document("/effort "), CompleteEvent(completion_requested=True)))
    assert [item.text for item in choices] == ["auto", *codex_models.EFFORTS]
    for item in choices:
        assert len(item.display_meta_text) >= 15
        assert item.display_meta_text in output


@pytest.mark.parametrize("name", SKILLS)
def test_skill_numbers_match_the_visible_list_and_shortcuts(session, name, capsys):
    session.execute("/skill")
    number = str(tuple(SKILLS).index(name) + 1)
    output = capsys.readouterr().out
    assert SKILL_HINTS[name] in output and "/help skills" in output
    assert "Manage context" not in output
    session.execute(number)
    assert session.skill == name and session.picker is None
    assert SKILL_HINTS[name] in capsys.readouterr().out
    session.execute("/skill off")
    session.execute("/skill " + number)
    assert session.skill == name


def test_bad_skill_number_remains_local(session):
    session.execute("/skill")
    with pytest.raises(ValueError, match="number"):
        session.execute("14")
    assert session.picker and not session.skill
    session.execute("code-review")
    assert session.skill == "code-review" and not session.picker


@pytest.mark.parametrize("command", ["/effort", "/skill", "/models"])
def test_bare_commands_leave_the_menu_without_becoming_a_selection(session, catalog, command, capsys):
    session.execute(command)
    capsys.readouterr()
    session.execute("help effort")
    assert "tokens" in capsys.readouterr().out
    assert session.picker is None and session.chat.history == [("keep", "this")]
    session.execute(command)
    assert session.execute("exit") is False


def test_unlisted_pair_and_mistyped_skill_stay_in_the_menu(session, catalog):
    session.execute("/effort")
    with pytest.raises(ValueError, match="listed model"):
        session.execute("wrong high")
    assert session.picker.kind == "effort-model" and session.model == "gpt-small"
    session.execute("/skill")
    with pytest.raises(ValueError, match="Unknown review focus"):
        session.execute("code review")
    assert session.picker.kind == "skill" and not session.skill
    session.execute("off")
    assert session.picker is None and not session.skill


@pytest.mark.parametrize("width", [40, 71, 72, 80, 100])
def test_model_rows_show_useful_details_and_no_cut_off_instructions(session, catalog, width):
    from anaconda_harness import console_hints, i18n

    catalog.return_value["models"][1]["reasoning_efforts"] = [
        "low", "medium", "high", "xhigh", "max", "ultra", "persistent"]
    session.inline_choices = True
    mode = theme.Mode(rich=True, width=width)
    with i18n.using("en"):
        for command in ("/effort", "2", "/skill"):
            session.execute(command)
            parts = console_hints.picker_lines(session.picker, "", mode, width - 4, 24)
            lines = "".join(s for _, s in parts).splitlines()
            assert all(theme.cells(line) <= width - 4 for line in lines)
            assert all("…" not in line for line in lines)
            if command == "/effort":
                assert "low" in lines[0]
                assert any("gpt-small" in line and "medium" in line for line in lines[1:])
                assert any("gpt-6.3-astra" in line and "high" in line for line in lines[1:])
            if command == "/skill" and width >= 71:  # Windows reserves the last column at 72.
                assert all(any("/" + name in line and hint in line for line in lines)
                           for name, hint in SKILL_HINTS.items())


@pytest.mark.parametrize("command", ["/models", "/effort"])
@pytest.mark.parametrize("width", [40, 72, 80, 100])
def test_model_menu_compares_reported_windows_with_the_focused_levels(session, catalog, command, width):
    from anaconda_harness import console_hints, i18n

    models = catalog.return_value["models"]
    models[1]["max_context_window"] = 256000
    models.append({"id": "gpt-other", "reasoning_efforts": [], "max_context_window": 96000})
    session.inline_choices = True
    with i18n.using("en"):
        session.execute(command)
        for number, expected in (("2", ("128,000", "256,000", "high", "persistent")),
                                 ("3", ("96,000", "No levels reported"))):
            parts = console_hints.picker_lines(session.picker, number, theme.Mode(rich=True), width - 4, 24)
            text = "".join(s for _, s in parts)
            assert all(theme.cells(line) <= width - 4 for line in text.splitlines())
            assert "…" not in text
            assert all(value in text for value in expected)
            assert "max" in text.lower() and "tokens" in text
            assert not any("gpt-small" in line and "tokens" in line for line in text.splitlines())
            if width >= 72:
                assert any("gpt-6.3-astra" in line and "128,000" in line for line in text.splitlines())
                assert any("gpt-other" in line and "96,000" in line for line in text.splitlines())
    catalog.assert_called_once_with()


@pytest.mark.parametrize("language", ["en", "pt"])
def test_menu_redraw_does_not_retranslate_an_entire_model_catalog(session, catalog, language):
    from anaconda_harness import console_hints, i18n

    catalog.return_value["models"].extend(
        {"id": f"gpt-example-{n}", "reasoning_efforts": ["low", "high"], "default_reasoning_effort": "high"}
        for n in range(200)
    )
    session.inline_choices = True
    with i18n.using(language):
        session.execute("/effort")
        mode = theme.Mode(rich=True, color=False, width=80)
        with patch.object(console_hints, "tr", wraps=i18n.tr) as translate:
            frame = console_hints.picker_lines(session.picker, "202", mode, 76, 16)
        view = "".join(text for _, text in frame)
        assert "gpt-example-199" in view and i18n.word("default") + " high" in view
        assert "low, high" in view and "gpt-example-100" not in view
        assert translate.call_count <= 16  # Limit translation work to the visible screen.
    catalog.assert_called_once_with()
    session.ask.assert_not_called()


@pytest.mark.parametrize("language", ["en", "pt"])
def test_skill_menu_and_tab_use_the_same_localized_purpose(session, language):
    from anaconda_harness import console_hints, i18n

    session.inline_choices = True
    with i18n.using(language):
        session.execute("/skill")
        hint = i18n.tr(SKILL_HINTS["code-review"])
        frame = console_hints.picker_lines(session.picker, "4", theme.Mode(rich=True), 36, 16)
        assert hint in " ".join("".join(part for _, part in frame).split())
        completer = console_ui._ConsoleCompleter(terminal.completion_commands())
        completer.picker = session.picker
        item, = completer.get_completions(Document("code-r"), CompleteEvent(completion_requested=True))
        assert item.display_meta_text == hint and item.text == "code-review"


def test_model_text_view_distinguishes_normal_from_maximum_window(session, catalog, capsys):
    catalog.return_value["models"][1]["max_context_window"] = 256000
    session.execute("/models")
    text = capsys.readouterr().out
    assert "128,000" in text and "256,000" in text and "max" in text.lower()
    assert "tokens" in text and "does not verify account access" in text


@pytest.mark.parametrize("number, example", [("1", "1 medium"), ("2", "2 high"), ("3", "3 auto")])
def test_short_model_hint_shows_a_supported_pair_for_this_row(session, catalog, number, example):
    from anaconda_harness import console_hints, i18n

    catalog.return_value["models"].append({"id": "gpt-other", "reasoning_efforts": []})
    session.inline_choices = True
    with i18n.using("en"):
        session.execute("/effort")
        parts = console_hints.picker_lines(session.picker, number, theme.Mode(rich=True), 36, 18)
        text = "".join(s for _, s in parts)
        assert f"/effort {example}" in text
        assert "Levels  No levels" not in text
        session.execute(example)
        assert session.picker is None
        assert session.model == session.model_ids[int(number) - 1]
        assert (session.effort or "auto") == example.split()[1]


@pytest.mark.parametrize("kind,choice", [
    ("skill", ""), ("skill", "4"), ("effort", ""), ("effort", "2"),
])
@pytest.mark.parametrize("width", [32, 36])
def test_compact_picker_identifies_its_description_without_an_active_value(session, catalog, kind, choice, width):
    from anaconda_harness import console_hints, i18n

    session.inline_choices = True
    before = (session.model, session.effort, session.skill, tuple(session.chat.history))
    with i18n.using("en"):
        if kind == "skill":
            session.execute("/skill")
        else:
            session.execute("/effort")
            session.execute("2")
        picker = session.picker
        assert picker.kind == kind and picker.current is None
        number = int(choice or "1")
        name, hint = picker.values[number - 1], picker.hints[number - 1]
        mode = theme.Mode(rich=True, color=False, unicode=False, width=width)
        lines = "".join(text for _, text in console_hints.picker_lines(picker, choice, mode, width, 16)).splitlines()
    assert all(theme.cells(line) <= width and "\x1b" not in line for line in lines)
    label = "/" + name if kind == "skill" else name
    row = next(i for i, line in enumerate(lines) if f"{number}. {label}" in line)
    if kind == "effort" and width == 36:
        assert lines[row].endswith(picker.summaries[number - 1])
        assert f"#{number} {hint}" in " ".join(" ".join(lines[row + 1:]).split())
    else:
        assert " ".join(" ".join(lines[row + 1:]).split()).startswith(" ".join(hint.split()))
    assert (session.model, session.effort, session.skill, tuple(session.chat.history)) == before
    session.ask.assert_not_called()


def test_compact_effort_model_keeps_default_label_with_a_long_other_model(session, catalog):
    import re
    from anaconda_harness import console_hints, i18n

    catalog.return_value["models"].append({
        "id": "gpt-example-mini", "reasoning_efforts": ["low"], "default_reasoning_effort": "low",
    })
    session.inline_choices = True
    with i18n.using("en"):
        session.execute("/effort")
        mode = theme.Mode(rich=True, color=False, unicode=False, width=36)
        lines = "".join(text for _, text in console_hints.picker_lines(session.picker, "1", mode, 36, 16)).splitlines()
    assert all(theme.cells(line) <= 36 and "\x1b" not in line for line in lines)
    assert any("gpt-small" in line for line in lines)
    assert any("gpt-example-mini" in line for line in lines)
    without_example = " ".join(line for line in lines if "/effort" not in line)
    assert re.search(r"\bdefault\W+medium\b|\bmedium\W+default\b", without_example, re.IGNORECASE)
    assert (session.model, session.effort, session.skill) == ("gpt-small", "low", None)
    session.ask.assert_not_called()


@pytest.mark.parametrize("width, height", [(26, 10), (40, 18), (72, 24), (80, 24), (100, 24)])
def test_focused_model_keeps_window_units_and_level_names_together(session, catalog, width, height):
    from anaconda_harness import console_hints, i18n

    model = catalog.return_value["models"][1]
    model.update(max_context_window=400000, reasoning_efforts=list(codex_models.EFFORTS))
    session.inline_choices = True
    with i18n.using("en"):
        session.execute("/effort")
        parts = console_hints.picker_lines(session.picker, "2", theme.Mode(rich=True), width - 4, height)
    text = "".join(s for _, s in parts)
    lines = text.splitlines()
    assert len(lines) <= height - 5 and all(theme.cells(line) <= width - 4 for line in lines)
    assert all("128,000 tokens" in line for line in lines if "128,000" in line)
    assert all("max 400,000" in line for line in lines if "400,000" in line)
    assert text.count("128,000") <= 1 and not any(line.rstrip().endswith(("max", "|")) for line in lines)
    if width >= 40:
        assert "persistent" in text and "Levels" in text and "400,000" in text


@pytest.mark.parametrize("provider", ["codex", "claude-code"])
@pytest.mark.parametrize("language", ["en", "pt"])
def test_idle_shortcuts_are_separate_from_the_context_meter_across_resizes(provider, language):
    from anaconda_harness import console_hints, i18n

    with i18n.using(language):
        for sources in (False, True):
            for width in range(23, 113):
                parts = console_hints.idle_toolbar(width, provider, sources, "Local 17% | ~1,375/128,000 tokens")
                line = "".join(value for _, value in parts)
                assert theme.cells(line) <= width and "Local 17%" in line
                if "/skill" in line:
                    assert "  /skill" in line, (width, line)
                if width >= 40:
                    assert "/skill" in line
                    assert (i18n.usage("/effort") in line) == (provider == "codex")
                if width >= 80:
                    assert "1,375/128,000 tokens" in line


def test_codex_welcome_and_toolbar_make_effort_discoverable(monkeypatch):
    from anaconda_harness import console_hints, i18n

    with i18n.using("en"), create_pipe_input() as source:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=source, output=DummyOutput())
        for provider in ("codex", "claude-code"):
            drawn = []
            monkeypatch.setattr(ui, "_print", lambda parts, **kw: drawn.extend(parts))
            ui.welcome("shop", ".", "gpt-small", provider=provider)
            assert ("/effort" in "".join(text for _, text in drawn)) == (provider == "codex")
            for width in (40, 72, 80, 100):
                parts = console_hints.idle_toolbar(width, provider, False, "Local 17% | ~1,375/128,000 tokens")
                status = "".join(text for _, text in parts)
                assert ("/effort" in status) == (provider == "codex")
                assert "/skill" in status and "Local 17%" in status and theme.cells(status) <= width


@pytest.mark.parametrize("width", [40, 72, 80, 100])
@pytest.mark.parametrize("provider", ["codex", "claude-code"])
def test_welcome_explains_active_choices_without_wrapping_them(monkeypatch, width, provider):
    from prompt_toolkit.data_structures import Size
    from anaconda_harness import i18n
    from anaconda_harness.model_ui import EFFORT_HINTS

    output = DummyOutput()
    output.get_size = lambda: Size(rows=24, columns=width)
    effort = "high" if provider == "codex" else None
    model = "gpt-6.3-astra" if effort else "claude-sonnet-4-6"
    monkeypatch.setattr(console_ui.motion, "reduced_motion", lambda: True)
    with i18n.using("en"), create_pipe_input() as source:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=source, output=output)
        drawn = []
        monkeypatch.setattr(ui, "_print", lambda parts, **kw: drawn.extend(parts))
        ui.welcome("shop", ".", model, provider=provider, effort=effort, skill="code-review")
        lines = "".join(text for _, text in drawn).splitlines()
    assert all(theme.cells(line) <= width and "…" not in line for line in lines)
    assert len(lines) + 6 <= 24
    assert any("Focus" in line and "code-review" in line for line in lines)
    assert any("Effort" in line and "high" in line for line in lines) == bool(effort)
    assert any("/effort" in line for line in lines) == bool(effort)
    assert any("Get started" in line for line in lines)
    if width >= 72:
        assert any(SKILL_HINTS["code-review"] in line for line in lines)
        if effort:
            assert any(EFFORT_HINTS[effort] in line for line in lines)


@pytest.mark.parametrize("width", [40, 72, 80, 100])
def test_skill_picker_pairs_the_saved_effort_with_its_model(session, monkeypatch, width):
    from prompt_toolkit.data_structures import Size

    output = DummyOutput()
    output.get_size = lambda: Size(rows=25, columns=width)
    session.inline_choices = True
    session.skill = "code-review"
    session.execute("/skill")
    with create_pipe_input() as source:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=source, output=output)
        monkeypatch.setattr(ui._session, "prompt", lambda **kw: "")
        ui.read("shop", ".", "gpt-6.3-astra", effort="max", skill=session.skill, picker=session.picker)
        lines = "".join(text for _, text in ui._message()).splitlines()
    assert all(theme.cells(line) <= width - 4 for line in lines)
    assert "Review skills" in lines[0] and "code-review" in lines[0]
    assert ("gpt-6.3-astra" in lines[0]) == (width >= 72)
    assert ("max" in lines[0]) == (width >= 72)


@pytest.mark.parametrize("width, height", [(18, 10), (20, 10), (24, 8), (40, 14)])
@pytest.mark.parametrize("language", ["en", "pt"])
def test_tiny_window_reserves_the_input_area(monkeypatch, width, height, language):
    from prompt_toolkit.data_structures import Size
    from anaconda_harness import i18n

    output = DummyOutput()
    output.get_size = lambda: Size(rows=height, columns=width)
    monkeypatch.setattr(console_ui.motion, "reduced_motion", lambda: True)
    with i18n.using(language), create_pipe_input() as source:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=source, output=output)
        drawn = []
        monkeypatch.setattr(ui, "_print", lambda parts, **kw: drawn.extend(parts))
        ui.welcome("shop", ".", "gpt-6.3-astra", effort="persistent", skill="code-review")
    lines = "".join(text for _, text in drawn).splitlines()
    assert "ANACONDA" in lines[0] and len(lines) <= height - 6
    assert all(theme.cells(line) <= width for line in lines)


def test_reopening_tui_recalls_confirmed_choices_but_respects_explicit_flags(tmp_path, catalog, monkeypatch):
    from anaconda_harness import cli, console_preferences

    profile = tmp_path / "profile"
    monkeypatch.setattr(terminal, "repository_context", lambda _: (None, None))

    def open_ui(*lines, options=()):
        ui = Mock(inline_choices=True)
        ui.read.side_effect = [*lines, "/exit"]
        monkeypatch.setattr(terminal, "interactive_console", lambda _: ui)
        assert cli.main(["--console", "--ledger-dir", str(profile), *options]) == 0
        first = ui.read.call_args_list[0]
        return first.args[2], first.kwargs["effort"], first.kwargs["skill"]

    open_ui("/effort", "2", "high", "/skill", "code-review", "/effort", "1", "")
    assert open_ui() == ("gpt-6.3-astra", "high", "code-review")
    assert open_ui(options=("--model", "other", "--skill", "context-builder")) == ("other", None, "context-builder")
    assert open_ui(options=("--effort", "xhigh")) == ("gpt-6.3-astra", "xhigh", "code-review")
    assert open_ui(options=("--effort", "persistent")) == ("gpt-6.3-astra", "persistent", "code-review")
    assert open_ui("/effort auto", "/skill off") == ("gpt-6.3-astra", "high", "code-review")
    assert open_ui() == ("gpt-6.3-astra", None, None)
    assert cli.main(["--ledger-dir", str(profile), "model", "temporary"]) == 0
    assert console_preferences.load(profile, "codex") == {"model": "gpt-6.3-astra", "effort": None, "skill": None}
    catalog.assert_called_once_with()


@pytest.mark.parametrize("answer, flags", [
    ("yes", []), ("", []), ("yes", ["--model", "other", "--skill", "context-builder"]),
])
def test_moved_choices_require_consent_and_apply_on_the_first_prompt(tmp_path, monkeypatch, capsys, answer, flags):
    import shutil
    from anaconda_harness import cli, console_preferences, i18n
    from anaconda_harness.review import DEFAULT_MODELS

    source, profile = tmp_path / "original", tmp_path / "copy"
    console_preferences.save_model(source, "codex", "gpt-small", "low")
    console_preferences.save_skill(source, "codex", "code-review")
    shutil.copytree(source, profile)
    ui = Mock(inline_choices=True)
    ui.confirm.return_value = answer
    ui.read.return_value = "/exit"
    monkeypatch.setattr(terminal, "interactive_console", lambda _: ui)
    monkeypatch.setattr(terminal, "repository_context", lambda _: (None, None))
    load = Mock(wraps=console_preferences.load)
    monkeypatch.setattr(console_preferences, "load", load)
    with i18n.using("en"):
        assert cli.main(["--console", "--ledger-dir", str(profile), *flags]) == 0
    ui.confirm.assert_called_once()
    prompt = ui.read.call_args
    expected = ("gpt-small", "low", "code-review") if answer else (DEFAULT_MODELS["codex"], None, None)
    if flags:
        expected = ("other", None, "context-builder")
    assert (prompt.args[2], prompt.kwargs["effort"], prompt.kwargs["skill"]) == expected
    assert ui.welcome.call_args.args[2] == expected[0]
    assert ui.welcome.call_args.kwargs["effort"] == expected[1]
    assert ui.welcome.call_args.kwargs["skill"] == expected[2]
    assert (terminal.moved_profile.origin(profile) is None) == bool(answer)
    assert "Could not load saved choices" not in capsys.readouterr().out
    if not answer:
        load.assert_not_called()


def test_remembered_provider_choices_and_explicit_options_are_independent(session, catalog):
    session.inline_choices = True
    session.execute("/effort")
    session.execute("2 high")
    session.execute("/skill code-review")
    session.execute("/provider claude-code")
    assert session.skill is None and session.effort is None
    session.execute("/model other-model")
    session.execute("/skill context-builder")
    session.execute("/provider codex")
    assert (session.model, session.effort, session.skill) == ("gpt-6.3-astra", "high", "code-review")
    session.execute("/provider claude-code")
    assert (session.model, session.effort, session.skill) == ("other-model", None, "context-builder")


@pytest.mark.parametrize("model, provider, expected", [
    ("gpt-small", "codex", "low"),
    ("other-model", "codex", None),
    ("gpt-small", "claude-code", None),
])
def test_resuming_keeps_effort_only_for_the_same_model_and_provider(
        session, catalog, monkeypatch, model, provider, expected):
    from anaconda_harness import terminal_dispatch

    saved = {"scope": ".", "model": model, "budget_tokens": 32000, "audit_id": None,
             "provider": provider, "blue": False, "skill": None, "use_sources": False, "stale": False}
    monkeypatch.setattr(terminal_dispatch, "resume", lambda *_: saved)
    session.inline_choices = True
    session.execute("/effort")
    session.execute("/resume")
    assert session.effort == expected
    assert not session.picker and not session.model_ids and not session.chat.history
    assert not session.data_dir.exists()


@pytest.mark.parametrize("saved_model, override, expected", [
    ("gpt-6.3-astra", None, "high"),
    ("other-model", None, None),
    ("other-model", "persistent", "persistent"),
    ("gpt-6.3-astra", "low", "low"),
])
def test_console_resume_uses_the_checkpoint_model_before_choosing_effort(
        tmp_path, monkeypatch, saved_model, override, expected):
    from anaconda_harness import cli, console_preferences, session_state
    from anaconda_harness.experiment_data import fixture_repository

    repo, profile = tmp_path / "shop", tmp_path / "profile"
    fixture_repository(repo, {"price.py": "total = 3\n"}, "base")
    session_state.checkpoint(profile, repo, ".", "gpt-6.3-astra", 32000, skill="code-review")
    console_preferences.save_model(profile, "codex", saved_model, "high")
    console_preferences.save_skill(profile, "codex", "context-builder")
    original = console_preferences.load(profile, "codex")
    ui = Mock(inline_choices=True)
    ui.read.return_value = "/exit"
    monkeypatch.setattr(terminal, "interactive_console", lambda _: ui)
    flags = ["--effort", override] if override else []
    assert cli.main(["--console", "--ledger-dir", str(profile), "--repo", str(repo), *flags, "resume"]) == 0
    assert ui.read.call_args.args[2] == "gpt-6.3-astra"
    assert ui.read.call_args.kwargs["skill"] == "code-review"
    assert ui.read.call_args.kwargs["effort"] == expected
    assert console_preferences.load(profile, "codex") == original


@pytest.mark.parametrize("options, expected", [
    ([], ("gpt-6.3-astra", "high", "code-review")),
    (["--model", "other-model"], ("other-model", None, "code-review")),
    (["--effort", "persistent"], ("gpt-6.3-astra", "persistent", "code-review")),
    (["--skill", "context-builder"], ("gpt-6.3-astra", "high", "context-builder")),
    (["--model", "other-model", "--effort", "low", "--skill", "context-builder"],
     ("other-model", "low", "context-builder")),
])
def test_console_without_a_checkpoint_falls_back_to_the_normal_startup_choices(
        tmp_path, monkeypatch, options, expected):
    from anaconda_harness import cli, console_preferences, terminal_dispatch

    profile = tmp_path / "profile"
    saved = {"model": "gpt-6.3-astra", "effort": "high", "skill": "code-review"}
    load = Mock(return_value=saved)
    monkeypatch.setattr(console_preferences, "load", load)
    monkeypatch.setattr(terminal.moved_profile, "offer", lambda _: True)
    monkeypatch.setattr(terminal_dispatch, "resume", Mock(side_effect=ValueError("No checkpoint")))
    ui = Mock(inline_choices=True)
    ui.read.return_value = "/exit"
    monkeypatch.setattr(terminal, "interactive_console", lambda _: ui)
    assert cli.main(["--console", "--ledger-dir", str(profile), *options, "resume"]) == 0
    ui.mark_error.assert_called_once_with(True)
    for view in (ui.welcome, ui.read):
        call = view.call_args
        assert (call.args[2], call.kwargs["effort"], call.kwargs["skill"]) == expected
    if all(flag in options for flag in ("--model", "--effort", "--skill")):
        load.assert_not_called()
    else:
        load.assert_called_once_with(profile, "codex")
    assert not profile.exists()


def test_console_rejects_incompatible_override_before_the_initial_request(tmp_path, monkeypatch):
    from anaconda_harness import cli, console_preferences

    profile = tmp_path / "profile"
    console_preferences.save_model(profile, "codex", "gpt-small", "low")
    monkeypatch.setattr(terminal, "interactive_console", lambda _: Mock(inline_choices=True))
    monkeypatch.setattr(terminal, "_initial_command", Mock(side_effect=AssertionError("invalid effort reached the request")))
    args = ["--console", "--ledger-dir", str(profile), "--effort", "persistent", "--prompt", "Write a test"]
    assert cli.main(args) == 1
    assert console_preferences.load(profile, "codex") == {"model": "gpt-small", "effort": "low"}


@pytest.mark.parametrize("options, model, effort, skill", [
    (["--model", "gpt-6.3-astra"], "gpt-6.3-astra", "high", "code-review"),
    (["--model", "gpt-6.3-astra", "--skill", "context-builder"], "gpt-6.3-astra", "high", "context-builder"),
    (["--model", "gpt-6.3-astra", "--effort", "low"], "gpt-6.3-astra", "low", "code-review"),
    (["--model", "other-model"], "other-model", None, "code-review"),
])
def test_startup_model_reuses_only_its_own_saved_effort(tmp_path, monkeypatch, options, model, effort, skill):
    from anaconda_harness import cli, console_preferences

    profile = tmp_path / "profile"
    console_preferences.save_model(profile, "codex", "gpt-6.3-astra", "high")
    console_preferences.save_skill(profile, "codex", "code-review")
    ui = Mock(inline_choices=True)
    ui.read.return_value = "/exit"
    monkeypatch.setattr(terminal, "repository_context", lambda _: (None, None))
    monkeypatch.setattr(terminal, "interactive_console", lambda _: ui)
    assert cli.main(["--console", "--ledger-dir", str(profile), *options]) == 0
    for view in (ui.welcome, ui.read):
        first = view.call_args
        assert (first.args[2], first.kwargs["effort"], first.kwargs["skill"]) == (model, effort, skill)
    assert console_preferences.load(profile, "codex") == {
        "model": "gpt-6.3-astra", "effort": "high", "skill": "code-review",
    }


@pytest.mark.parametrize("model, provider, remembered, expected", [
    ("gpt-6.3-astra", "codex", "gpt-6.3-astra", "persistent"),
    ("gpt-6.3-astra", "codex", "other-model", None),
    ("other-model", "claude-code", "other-model", None),
])
def test_live_resume_restores_only_the_checkpoint_models_own_effort(
        session, monkeypatch, capsys, model, provider, remembered, expected):
    from anaconda_harness import console_preferences, i18n, terminal_dispatch

    checkpoint = {"scope": ".", "model": model, "budget_tokens": 32000, "audit_id": None,
                  "provider": provider, "blue": False, "skill": "code-review", "use_sources": False, "stale": False}
    monkeypatch.setattr(terminal_dispatch, "resume", lambda *_: checkpoint)
    load = Mock(return_value={"model": remembered, "effort": "persistent" if remembered == "gpt-6.3-astra" else "high",
                              "skill": "context-builder"})
    monkeypatch.setattr(console_preferences, "load", load)
    session.inline_choices = True
    with i18n.using("en"):
        session.execute("/resume")
    assert (session.model, session.skill, session.effort) == (model, "code-review", expected)
    if provider == "codex":
        load.assert_called_once_with(session.data_dir, "codex")
    else:
        load.assert_not_called()
    out = capsys.readouterr().out
    assert "Session resumed" in out and ("24 hours" in out) == (expected == "persistent")
    assert not session.data_dir.exists()


@pytest.mark.parametrize("initial", ["low", None])
def test_same_model_resume_keeps_live_effort_including_auto(session, monkeypatch, initial):
    from anaconda_harness import console_preferences, terminal_dispatch

    saved = {"scope": ".", "model": session.model, "budget_tokens": 32000, "audit_id": None,
             "provider": "codex", "blue": False, "skill": None, "use_sources": False, "stale": False}
    monkeypatch.setattr(terminal_dispatch, "resume", lambda *_: saved)
    session.inline_choices = True
    session.effort = initial
    load = Mock(return_value={"model": session.model, "effort": "high"})
    monkeypatch.setattr(console_preferences, "load", load)
    session.execute("/resume")
    assert session.effort == initial
    load.assert_not_called()


def test_provider_round_trip_keeps_the_active_options_until_the_session_ends(tmp_path, monkeypatch):
    from anaconda_harness import cli, console_preferences

    profile = tmp_path / "profile"
    console_preferences.save_model(profile, "codex", "gpt-6.3-astra", "high")
    console_preferences.save_skill(profile, "codex", "code-review")
    console_preferences.save_model(profile, "claude-code", "other-model", None)
    console_preferences.save_skill(profile, "claude-code", "regression-review")
    ui = Mock(inline_choices=True)
    ui.read.side_effect = ["/provider claude-code", "/provider codex", "/exit", "/exit"]
    monkeypatch.setattr(terminal, "repository_context", lambda _: (None, None))
    monkeypatch.setattr(terminal, "interactive_console", lambda _: ui)
    args = ["--console", "--ledger-dir", str(profile)]
    flags = ["--model", "gpt-6.1-sol", "--effort", "xhigh", "--skill", "context-builder"]
    assert cli.main([*args, *flags]) == 0
    assert cli.main(args) == 0
    seen = [(call.args[2], call.kwargs["effort"], call.kwargs["skill"]) for call in ui.read.call_args_list]
    explicit = ("gpt-6.1-sol", "xhigh", "context-builder")
    assert seen == [explicit, ("other-model", None, "regression-review"), explicit,
                    ("gpt-6.3-astra", "high", "code-review")]


def test_later_tui_choices_supersede_the_initial_provider_options(session, monkeypatch):
    from anaconda_harness import console_preferences

    session.inline_choices = True
    session.skill = "code-review"
    monkeypatch.setattr(console_preferences, "save_model", Mock(side_effect=OSError("read only")))
    monkeypatch.setattr(console_preferences, "save_skill", Mock(side_effect=OSError("read only")))
    for command in ("/provider claude-code", "/provider codex", "/effort auto", "/skill off",
                    "/provider claude-code", "/provider codex"):
        session.execute(command)
    assert (session.model, session.effort, session.skill) == ("gpt-small", None, None)
    assert not session.data_dir.exists()
