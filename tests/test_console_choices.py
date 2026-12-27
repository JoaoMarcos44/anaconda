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


@pytest.fixture
def catalog(monkeypatch):
    models = [
        {"id": "gpt-small", "reasoning_efforts": ["low", "medium"], "default_reasoning_effort": "medium"},
        {"id": "gpt-6.3-astra", "reasoning_efforts": ["high", "xhigh", "persistent"],
         "default_reasoning_effort": "high", "context_window": 128000},
    ]
    lookup = Mock(return_value={"models": models})
    monkeypatch.setattr(codex_models, "catalog", lookup)
    return lookup


@pytest.fixture
def session(tmp_path, monkeypatch):
    state = terminal.Session(data_dir=tmp_path / "profile", model="gpt-small", effort="low")
    state.chat.history.append(("keep", "this"))
    monkeypatch.setattr(state, "ask", Mock(side_effect=AssertionError("menu choice reached the provider")))
    return state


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
def test_compact_picker_description_follows_its_option_without_active_value(session, catalog, kind, choice):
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
        mode = theme.Mode(rich=True, color=False, unicode=False, width=36)
        lines = "".join(text for _, text in console_hints.picker_lines(picker, choice, mode, 36, 16)).splitlines()
    assert all(theme.cells(line) <= 36 and "\x1b" not in line for line in lines)
    label = "/" + name if kind == "skill" else name
    row = next(i for i, line in enumerate(lines) if f"{number}. {label}" in line)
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


def test_console_rejects_incompatible_override_before_the_initial_request(tmp_path, monkeypatch):
    from anaconda_harness import cli, console_preferences

    profile = tmp_path / "profile"
    console_preferences.save_model(profile, "codex", "gpt-small", "low")
    monkeypatch.setattr(terminal, "interactive_console", lambda _: Mock(inline_choices=True))
    monkeypatch.setattr(terminal, "_initial_command", Mock(side_effect=AssertionError("invalid effort reached the request")))
    args = ["--console", "--ledger-dir", str(profile), "--effort", "persistent", "--prompt", "Write a test"]
    assert cli.main(args) == 1
    assert console_preferences.load(profile, "codex") == {"model": "gpt-small", "effort": "low"}


def test_skill_picker_warns_about_an_existing_conversation(session):
    session.inline_choices = True
    session.execute("/skill")
    assert "new chat" in session.picker.guide
    session.execute("")
    assert session.chat.history == [("keep", "this")]


def test_choices_do_not_leave_isolated_numbers_in_scrollback(session, catalog):
    session.inline_choices = True
    with create_pipe_input() as source:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=source, output=DummyOutput())
        for entry, transient in (("/effort", False), ("2", True), ("back", True), ("2", True), ("high", True),
                                 ("/skill", False), ("off", True),
                                 ("/skill", False), ("4", True), ("/skill", False), ("/help effort", False)):
            source.send_text(entry + "\r")
            line = ui.read("shop", ".", session.model, picker=session.picker, model_ids=session.model_ids)
            assert ui._session.app.erase_when_done == transient
            session.execute(line)
    assert session.model == "gpt-6.3-astra" and session.effort == "high" and session.skill == "code-review"


@pytest.mark.parametrize("width,height", [(26, 8), (40, 12), (72, 16), (80, 22)])
def test_small_screen_always_keeps_the_chosen_row_in_view(session, catalog, width, height):
    from anaconda_harness import console_hints, i18n

    session.inline_choices = True
    with i18n.using("en"):
        for command in ("/effort", "2", "/skill"):
            session.execute(command)
            picker = session.picker
            text = str(len(picker.values))
            parts = console_hints.picker_lines(picker, text, theme.Mode(rich=True), width - 4, height)
            lines = "".join(s for _, s in parts).splitlines()
            assert len(lines) <= height - 5 and all(theme.cells(line) <= width - 4 for line in lines)
            assert any(f"{text}. " in line and picker.values[-1][:5] in line for line in lines)


@pytest.mark.parametrize("language", ["en", "pt"])
@pytest.mark.parametrize("width,height", [(24, 10), (28, 14), (32, 16), (40, 16), (80, 24)])
def test_effort_step_identifies_the_pending_model_before_confirmation(session, catalog, language, width, height):
    from anaconda_harness import console_hints, i18n

    session.inline_choices = True
    with i18n.using(language):
        session.execute("/effort 2")
        parts = console_hints.picker_lines(session.picker, "3", theme.Mode(rich=True), width - 4, height)
        lines = "".join(text for _, text in parts).splitlines()
        assert lines[0].startswith("2/2") and i18n.tr("Effort").casefold() in lines[0].casefold()
    assert "gpt-6.3-astra" in " ".join(lines[:2])
    assert any("3. xhigh" in line for line in lines)
    assert len(lines) <= height - 5 and all(theme.cells(line) <= width - 4 for line in lines)
    assert session.model == "gpt-small" and session.effort == "low" and session.chat.history
    session.ask.assert_not_called()


@pytest.mark.parametrize("unicode", [True, False], ids=["unicode", "ascii"])
@pytest.mark.parametrize("command,height", [("/effort 2", 10), ("/skill", 9)])
def test_narrow_picker_shows_each_complete_english_purpose(session, catalog, unicode, command, height):
    from anaconda_harness import console_hints, i18n
    from anaconda_harness.model_ui import EFFORT_HINTS

    catalog.return_value["models"][1]["reasoning_efforts"] = list(codex_models.EFFORTS)
    session.inline_choices = True
    with i18n.using("en"):
        session.execute(command)
        picker = session.picker
        hints = SKILL_HINTS if picker.kind == "skill" else EFFORT_HINTS
        mode = theme.Mode(rich=True, color=False, unicode=unicode, width=20)
        for number, name in enumerate(picker.values, 1):
            parts = console_hints.picker_lines(picker, str(number), mode, 20, height)
            lines = "".join(text for _, text in parts).splitlines()
            assert len(lines) <= height - 5 and all(theme.cells(line) <= 20 and "\x1b" not in line for line in lines)
            shown = " ".join(text.strip() for style, text in parts if style == "class:info")
            assert shown == hints[name]
    session.ask.assert_not_called()


@pytest.mark.parametrize("unicode,mark", [(True, "…"), (False, ".")])
def test_hint_reduced_to_one_row_signals_truncation(session, unicode, mark):
    from anaconda_harness import console_hints

    session.inline_choices = True
    session.execute("/skill")
    frame = console_hints.picker_lines(session.picker, "4", theme.Mode(rich=True, unicode=unicode), 20, 8)
    hint, = (text for style, text in frame if style == "class:info")
    assert hint.startswith("Review edge cases") and hint.endswith(mark) and theme.cells(hint) <= 20


@pytest.mark.parametrize("unicode", [True, False], ids=["unicode", "ascii"])
def test_narrow_single_option_page_uses_compact_number(session, catalog, unicode):
    import re
    from anaconda_harness import console_hints, i18n

    session.inline_choices = True
    with i18n.using("en"):
        session.execute("/effort 2")
        mode = theme.Mode(rich=True, color=False, unicode=unicode, width=20)
        lines = "".join(text for _, text in console_hints.picker_lines(session.picker, "3", mode, 20, 10)).splitlines()
    options = [line for line in lines if re.search(r"(?<!\d)\d+\.\s+(?:auto|high|xhigh|persistent)(?:\s|$)", line)]
    assert len(options) == 1 and "3. xhigh" in options[0]
    assert "3/4" in lines[0] and "3-3/4" not in lines[0]
    assert all(theme.cells(line) <= 20 and "\x1b" not in line for line in lines)
    session.ask.assert_not_called()


@pytest.mark.parametrize("width", [20, 21, 22])
def test_variant_cut_does_not_leave_a_fragment_of_the_middle_word(session, catalog, width):
    from anaconda_harness import console_hints

    catalog.return_value["models"][1]["id"] = "gpt-5.3-codex-spark"
    session.inline_choices = True
    session.execute("/effort")
    parts = console_hints.picker_lines(session.picker, "2", theme.Mode(rich=True), width, 16)
    assert "2. gpt-5.3…-spark" in "".join(text for _, text in parts)


@pytest.mark.parametrize("command", ["/models", "/effort"])
@pytest.mark.parametrize("unicode,mark", [(True, "…"), (False, ".")])
def test_narrow_catalog_keeps_model_variants_distinct_without_changing_selection(session, catalog, command, unicode, mark):
    from anaconda_harness import console_hints

    variants = ("gpt-example-shared-2026-mini", "gpt-example-shared-2026-spark")
    for item, name in zip(catalog.return_value["models"], variants):
        item["id"] = name
    session.inline_choices = True
    session.execute(command)
    mode = theme.Mode(rich=True, width=20, unicode=unicode)
    for width in (20, 24, 28):
        parts = console_hints.picker_lines(session.picker, "2", mode, width, 18)
        lines = "".join(text for _, text in parts).splitlines()
        assert all(theme.cells(row) <= width for row in lines)
        for number, tail in enumerate(("-mini", "-spark"), 1):
            row, = (row for row in lines if f"{number}. gpt-" in row)
            assert row.endswith(tail) and mark in row
    session.execute("2")
    if command == "/effort":
        assert session.picker.kind == "effort" and session.picker.model == variants[1]
        session.execute("high")
    assert session.model == variants[1]
    session.ask.assert_not_called()


@pytest.mark.parametrize("unicode,mark", [(True, "…"), (False, ".")])
def test_compact_effort_header_keeps_the_distinguishing_model_suffix(session, catalog, unicode, mark):
    from anaconda_harness import console_hints

    model = "gpt-example-long-shared-prefix-2026-advanced"
    catalog.return_value["models"][1]["id"] = model
    session.inline_choices = True
    session.execute("/effort 2")
    mode = theme.Mode(rich=True, unicode=unicode)
    frame = console_hints.picker_lines(session.picker, "2", mode, 24, 15)
    lines = "".join(text for _, text in frame).splitlines()
    assert lines[1].startswith(mark) and lines[1].endswith("2026-advanced")
    assert len(lines) <= 10 and all(theme.cells(line) <= 24 for line in lines)
    assert any("2. high" in line for line in lines)
    full = console_hints.picker_lines(session.picker, "2", mode, 88, 15)
    assert model in "".join(text for _, text in full).splitlines()[0]
    assert session.model == "gpt-small" and session.picker.model == model


def test_persistence_failure_does_not_undo_a_valid_choice(session, monkeypatch, capsys):
    from anaconda_harness import console_preferences

    session.inline_choices = True
    monkeypatch.setattr(console_preferences, "save_model", Mock(side_effect=OSError("internal detail")))
    session.execute("/effort high")
    text = capsys.readouterr().out
    assert session.effort == "high" and session.chat.history
    assert "this session" in text and "internal detail" not in text


@pytest.mark.parametrize("width", [28, 40, 80, 100])
def test_compact_menu_keyboard_and_width(session, catalog, width, monkeypatch):
    from prompt_toolkit.data_structures import Size

    monkeypatch.setattr(console_ui.motion, "reduced_motion", lambda: True)
    output = DummyOutput()
    output.get_size = lambda: Size(rows=16, columns=width)
    with create_pipe_input() as source:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=source, output=output)
        def choose(keys):
            frames = []
            def collect(app):
                if not app.is_done:
                    frames.append("".join(part for _, part in ui._message()))
            ui._session.app.before_render += collect
            source.send_text(keys)
            try:
                line = ui.read("shop", ".", session.model, picker=session.picker, model_ids=session.model_ids)
            finally:
                ui._session.app.before_render -= collect
            assert frames
            assert all(theme.cells(line) <= width - 4 for frame in frames for line in frame.splitlines())
            assert all(len(frame.splitlines()) <= 12 for frame in frames)
            session.execute(line)
            return line
        session.execute("/effort")
        assert choose("\x1b[B\r") == "2"  # move from the active model
        assert choose("\x1b[B\x1b[B\x1b[B\r") == "3"
        assert session.model == "gpt-6.3-astra" and session.effort == "xhigh"
        session.execute("/skill")
        assert choose("\x1b[A\r") == str(len(SKILLS))
        assert session.skill == tuple(SKILLS)[-1]
        session.execute("/skill")
        assert choose("\x03") == ""
        assert session.picker is None


@pytest.mark.parametrize("commands, keys, expected", [
    (("/skill regression-review", "/skill"), "\x1b[B", str(tuple(SKILLS).index("regression-review") + 2)),
    (("/skill regression-review", "/skill"), "\x1b[A", str(tuple(SKILLS).index("regression-review"))),
    (("/effort", "1"), "\x1b[B", "3"),
    (("/effort", "2"), "hi\t", "high"),
    (("/effort", "2"), "HIG\t", "high"),
    (("/effort", "2"), "ba\t", "back"),
    (("/skill",), "code-r\t", "code-review"),
    (("/skill",), "of\t", "off"),
    (("/effort",), "gpt-6\t", "gpt-6.3-astra"),
    (("/models",), "gpt-s\t", "gpt-small"),
    (("/effort",), "2 hi\t", "2 high"),
    (("/models",), "gpt-small med\t", "gpt-small medium"),
    (("/skill",), "/his\t", "/history"),
])
def test_picker_keys_use_the_visible_options(session, catalog, commands, keys, expected):
    session.inline_choices = True
    for command in commands:
        session.execute(command)
    with create_pipe_input() as source:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=source, output=DummyOutput())
        load_paths = Mock(return_value=())
        source.send_text(keys + "\r")
        line = ui.read("shop", ".", session.model, picker=session.picker, model_ids=session.model_ids,
                       model_efforts=session.model_efforts, load_paths=load_paths)
        load_paths.assert_not_called()
        assert line == expected
    assert catalog.call_count <= 1


@pytest.mark.parametrize("keys, expected", [("\x7f", "back"), ("hig\x03", ""), ("hig\x1b", "")])
def test_level_shortcuts_work_in_the_prompt(session, catalog, keys, expected):
    session.inline_choices = True
    session.execute("/effort")
    session.execute("2")
    with create_pipe_input() as source:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=source, output=DummyOutput())
        ui._session.app.ttimeoutlen = 0.05
        timeout = threading.Timer(3, lambda: source.send_text("timeout\r"))
        timeout.start()
        try:
            source.send_text(keys)
            line = ui.read("shop", ".", session.model, picker=session.picker, model_ids=session.model_ids)
        finally:
            timeout.cancel()
            timeout.join()
    assert line == expected
    session.execute(line)
    assert (session.picker.kind if session.picker else None) == ("effort-model" if expected else None)
    assert session.model == "gpt-small" and session.effort == "low" and session.chat.history


def _prefix_regression_open(session, catalog, kind):
    session.inline_choices = True
    session.skill = "context-builder"
    catalog.return_value["models"][1]["reasoning_efforts"] = [
        "minimal", "medium", "high", "xhigh", "persistent",
    ]
    before = (session.model, session.effort, session.skill, tuple(session.chat.history))
    for command in {
        "model": ("/models",), "effort-model": ("/effort",),
        "effort": ("/effort", "2"), "skill": ("/skill",),
    }[kind]:
        session.execute(command)
    assert session.picker.kind == kind
    assert (session.model, session.effort, session.skill, tuple(session.chat.history)) == before
    return before


@contextmanager
def _prompt_timeout(source):
    timeout = threading.Timer(4, lambda: source.send_text("\x03\x03"))
    timeout.start()
    try:
        yield
    finally:
        timeout.cancel()
        timeout.join()


@pytest.mark.parametrize("start,end", [(28, 78), (78, 28)])
def test_idle_effort_picker_redraws_if_resized_before_the_first_poll(session, catalog, start, end):
    from prompt_toolkit.data_structures import Size

    session.inline_choices = True
    session.execute("/effort 2")
    output = DummyOutput()
    size = Size(rows=16, columns=start)
    output.get_size = lambda: size
    screens = []

    def resize():
        nonlocal size
        size = Size(rows=16, columns=end)

    with patch.object(console_ui.motion, "reduced_motion", return_value=True), create_pipe_input() as source:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=source, output=output)
        app = ui._session.app
        app.terminal_size_polling_interval = 0.2

        def observe(app):
            if app.is_done:
                return
            if not screens:
                app.loop.call_later(0.04, resize)
                app.loop.call_later(0.8, lambda: app.exit(result="stale"))
            screens.append("".join(text for _, text in ui._message()).splitlines())
            if size.columns == end:
                app.exit(result="")

        app.after_render += observe
        with _prompt_timeout(source):
            result = ui.read("shop", ".", session.model, picker=session.picker, model_ids=session.model_ids)
    assert result == ""
    assert "gpt-6.3-astra" in screens[0][int(start == 28)]
    assert "gpt-6.3-astra" in screens[-1][int(end == 28)]
    assert all(theme.cells(line) <= end - 4 for line in screens[-1])
    assert not session.data_dir.exists() and session.model == "gpt-small"


def _prefix_regression_read(session, prefix, action):
    from prompt_toolkit.data_structures import Size

    output = DummyOutput()
    output.get_size = lambda: Size(rows=16, columns=40)
    samples = []
    with patch.object(console_ui.motion, "reduced_motion", return_value=True), create_pipe_input() as source:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=source, output=output)
        ui._session.history.append_string("/help")
        ui._session.app.ttimeoutlen = 0.05
        stage = 0

        def observe(app):
            nonlocal stage
            if app.is_done:
                return
            buffer = ui._session.default_buffer
            view = "".join(text for _, text in ui._message())
            toolbar = "".join(text for _, text in ui._toolbar())
            if stage == 0 and buffer.text == prefix:
                samples.append((buffer.text, buffer.complete_state is not None, view, toolbar))
                stage = 1
                if action == "render":
                    app.exit(result="")
                else:
                    source.send_text({"tab": "\t", "up": "\x1b[A\r", "down": "\x1b[B\r", "enter": "\r"}[action])
            elif stage == 1 and action == "tab" and (
                buffer.complete_state is not None or buffer.text != prefix
            ):
                samples.append((buffer.text, buffer.complete_state is not None, view, toolbar))
                stage = 2
                app.exit(result="")

        ui._session.app.after_render += observe
        try:
            with _prompt_timeout(source):
                source.send_text(prefix)
                line = ui.read("shop", ".", session.model, picker=session.picker, model_ids=session.model_ids,
                               model_efforts=session.model_efforts, effort=session.effort, skill=session.skill)
        finally:
            ui._session.app.after_render -= observe
    assert samples, "prefix was not rendered"
    return line, samples


@pytest.mark.parametrize("kind,prefix,description", [
    ("model", "gpt-6.3", "128,000 tokens"),
    ("effort-model", "gpt-6.3", "128,000 tokens"),
    ("effort", "hig", "Trace a bug or plan a multi-file change."),
    ("skill", "code-r", SKILL_HINTS["code-review"]),
])
def test_prefix_regression_unique_description_follows_the_match_at_40_by_16(session, catalog, kind, prefix, description):
    before = _prefix_regression_open(session, catalog, kind)
    line, samples = _prefix_regression_read(session, prefix, "render")
    assert line == ""
    view = samples[0][2]
    assert all(theme.cells(row) <= 36 for row in view.splitlines())
    assert description in " ".join(view.split())
    session.execute(line)
    assert session.picker is None and (session.model, session.effort, session.skill, tuple(session.chat.history)) == before
    session.ask.assert_not_called()


@pytest.mark.parametrize("kind,prefix", [
    ("model", "gpt-6.3"), ("effort-model", "gpt-6.3"), ("effort", "hig"), ("skill", "code-r"),
])
@pytest.mark.parametrize("arrow", ["up", "down"])
def test_prefix_regression_arrows_do_not_recall_command_history(session, catalog, kind, prefix, arrow):
    before = _prefix_regression_open(session, catalog, kind)
    line, _ = _prefix_regression_read(session, prefix, arrow)
    assert line != "/help"
    assert (session.model, session.effort, session.skill, tuple(session.chat.history)) == before
    session.ask.assert_not_called()


@pytest.mark.parametrize("kind,prefix", [
    ("model", "gpt-"), ("effort-model", "gpt-"), ("effort", "m"), ("skill", "re"),
])
def test_prefix_regression_ambiguous_tab_stays_in_the_picker(session, catalog, kind, prefix):
    before = _prefix_regression_open(session, catalog, kind)
    matches = [value for value in session.picker.values if value.casefold().startswith(prefix)]
    assert len(matches) > 1
    line, samples = _prefix_regression_read(session, prefix, "tab")
    assert line == "" and len(samples) >= 2, "Tab did not update the visible picker"
    _, completion_menu_open, view, toolbar = samples[-1]
    assert not completion_menu_open, "Tab opened a second completion list"
    assert all(key in toolbar for key in ("Tab", "Enter", "Esc"))
    assert theme.cells(toolbar) <= 40
    assert any(value in view for value in matches)
    session.execute(line)
    assert session.picker is None and (session.model, session.effort, session.skill, tuple(session.chat.history)) == before
    session.ask.assert_not_called()


def test_prefix_regression_model_prefix_enter_never_reaches_chat(session, catalog):
    before = _prefix_regression_open(session, catalog, "model")
    line, _ = _prefix_regression_read(session, "gpt-6.3", "enter")
    assert (session.model, session.effort, session.skill, tuple(session.chat.history)) == before
    try:
        session.execute(line)
    except ValueError:
        pass  # A partial ID may be rejected locally.
    session.ask.assert_not_called()


def test_prefix_regression_plain_text_can_leave_model_picker(session, catalog):
    before = _prefix_regression_open(session, catalog, "model")
    session.ask.side_effect = None
    line, _ = _prefix_regression_read(session, "hello", "enter")
    session.execute(line)
    session.ask.assert_called_once_with("hello")
    assert session.picker is None and (session.model, session.effort, session.skill, tuple(session.chat.history)) == before


@pytest.mark.parametrize("kind,prefix,expected", [
    ("skill", "CODE-R", "code-review"), ("model", "gpt-6.3", "gpt-6.3-astra"),
    ("effort-model", "GPT-6.3", "gpt-6.3-astra"), ("effort", "hig", "high"),
])
def test_unique_picker_prefix_confirms_only_the_shown_choice(session, catalog, kind, prefix, expected):
    _prefix_regression_open(session, catalog, kind)
    session.execute(prefix)
    if kind == "effort-model":
        assert session.picker.kind == "effort" and session.picker.model == expected
        assert session.model == "gpt-small" and session.chat.history
    else:
        assert session.picker is None
        assert {"skill": session.skill, "model": session.model, "effort": session.effort}[kind] == expected
    session.ask.assert_not_called()


@pytest.mark.parametrize("kind,prefix", [
    ("model", "gpt-"), ("effort-model", "gpt-"), ("skill", "re"), ("effort", "m"),
])
def test_ambiguous_prefix_needs_a_choice_before_enter(session, catalog, kind, prefix):
    before = _prefix_regression_open(session, catalog, kind)
    with pytest.raises(ValueError, match="Tab"):
        session.execute(prefix)
    assert session.picker.kind == kind and not session.data_dir.exists()
    assert (session.model, session.effort, session.skill, tuple(session.chat.history)) == before
    session.ask.assert_not_called()


@pytest.mark.parametrize("kind,keys,expected", [
    ("skill", "re\t\t", "regression-review"),
    ("skill", "re\t\t\t", "responsible-disclosure"),
    ("effort", "m\t\t", "medium"), ("effort-model", "2 m\t\t", "2 medium"),
    ("model", "gpt-\t\t", "gpt-6.3-astra"),
    ("model", "gpt-\x1b[Z", "gpt-6.3-astra"),
    ("model", "gpt-\t\x1b[D\t", "gpt-small"),
    ("skill", "re\t\x1b[Z", "responsible-disclosure"),
    ("skill", "re\tc\t", "redirect-credentialsc"),
])
def test_tab_cycles_the_matching_picker_options_locally(session, catalog, kind, keys, expected):
    before = _prefix_regression_open(session, catalog, kind)
    with create_pipe_input() as source, _prompt_timeout(source):
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=source, output=DummyOutput())
        source.send_text(keys + "\r")
        line = ui.read("shop", ".", session.model, picker=session.picker, model_ids=session.model_ids,
                       model_efforts=session.model_efforts)
    assert line == expected
    assert (session.model, session.effort, session.skill, tuple(session.chat.history)) == before
    session.ask.assert_not_called()


@pytest.mark.parametrize("kind,prefix", [
    ("skill", "re"), ("effort", "m"), ("model", "gpt"), ("effort-model", "gpt-"),
])
def test_picker_toolbar_offers_tab_instead_of_enter_for_ambiguous_text(session, catalog, kind, prefix):
    from prompt_toolkit.data_structures import Size

    _prefix_regression_open(session, catalog, kind)
    output = DummyOutput()
    output.get_size = lambda: Size(rows=16, columns=40)
    with create_pipe_input() as source:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=source, output=output)
        ui._picker = session.picker
        ui._session.default_buffer.reset(Document(prefix, cursor_position=len(prefix)))
        bar = "".join(text for _, text in ui._toolbar())
    assert "Tab" in bar and "Esc" in bar and "Enter" not in bar
    assert theme.cells(bar) <= 40


@pytest.mark.parametrize("command, typed, expected", [
    ("/skill", "off", "Enter Clear focus"),
    ("/skill", "of", "Tab off"),
    ("/skill", "code-reivew", "No matching skill"),
    ("/effort 2", "BACK", "Enter Back to models"),
    ("/effort 2", "ba", "Tab back"),
    ("/effort 2", "hgh", "No matching level"),
])
def test_compact_menu_follows_special_actions_and_typos(session, catalog, command, typed, expected):
    from prompt_toolkit.data_structures import Size

    session.inline_choices = True
    session.execute(command)
    output = DummyOutput()
    output.get_size = lambda: Size(rows=16, columns=40)
    with create_pipe_input() as source:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=source, output=output)
        ui._picker = session.picker
        ui._session.default_buffer.reset(Document(typed))
        bar = "".join(value for _, value in ui._toolbar())
        menu = " ".join("".join(value for _, value in ui._message()).split())
    assert expected in bar and "Esc" in bar and "Select" not in bar
    assert theme.cells(bar) <= 40
    assert session.picker.hints[0] not in menu
    assert session.chat.history and not session.data_dir.exists()
    session.ask.assert_not_called()


@pytest.mark.parametrize("typed", ["2 hig", "2 HIGH", "gpt-6.3 hig"])
def test_combined_choice_previews_the_level_it_will_save(session, catalog, typed):
    from anaconda_harness import console_preferences
    from anaconda_harness.model_ui import EFFORT_HINTS

    before = _prefix_regression_open(session, catalog, "effort-model")
    line, samples = _prefix_regression_read(session, typed, "enter")
    _, menu_open, view, toolbar = samples[0]
    assert not menu_open and "Enter" in toolbar and "gpt-6.3-astra" in view
    assert EFFORT_HINTS["high"] in " ".join(view.split())
    assert (session.model, session.effort, session.skill, tuple(session.chat.history)) == before
    assert not session.data_dir.exists()
    session.execute(line)
    assert console_preferences.load(session.data_dir, "codex") == {"model": "gpt-6.3-astra", "effort": "high"}
    assert session.picker is None and not session.chat.history
    catalog.assert_called_once_with()
    session.ask.assert_not_called()


@pytest.mark.parametrize("typed, direction, result", [
    ("2 ", "down", "2 auto"), ("2 ", "up", "2 persistent"),
    ("2 m", "up", "2 medium"), ("2 m", "down", "2 minimal"),
    ("2 high", "down", "2 xhigh"), ("gpt-6.3 high", "up", "gpt-6.3 medium"),
])
def test_arrows_in_the_second_word_keep_the_model_and_move_between_its_levels(
        session, catalog, typed, direction, result):
    before = _prefix_regression_open(session, catalog, "effort-model")
    line, samples = _prefix_regression_read(session, typed, direction)
    assert line == result
    if typed == "2 m":
        assert "Tab" in samples[0][3] and "Enter" not in samples[0][3]
        with pytest.raises(ValueError, match="Tab"):
            session.execute(typed)
    assert (session.model, session.effort, session.skill, tuple(session.chat.history)) == before
    session.execute(line)
    assert session.model == "gpt-6.3-astra" and (session.effort or "auto") == result.split()[1]
    session.ask.assert_not_called()


@pytest.mark.parametrize("kind,typed,warning", [
    ("model", "gpt-missing", "No matching model"),
    ("effort-model", "gpt-missing", "No matching model"),
    ("effort-model", "hgh", "No matching model"),
    ("effort-model", "high", "No matching level"),
    ("effort-model", "1 high", "No matching level"),
    ("effort-model", "2 low", "No matching level"),
])
def test_unavailable_choices_never_offer_confirmation_or_promise_a_chat_change(session, catalog, kind, typed, warning):
    before = _prefix_regression_open(session, catalog, kind)
    line, samples = _prefix_regression_read(session, typed, "enter")
    _, _, view, toolbar = samples[0]
    assert warning in toolbar and "Enter" not in toolbar and "Esc" in toolbar
    assert "Changing effort" not in view and "Changing models" not in view
    with pytest.raises(ValueError):
        session.execute(line)
    assert session.picker.kind == kind and not session.data_dir.exists()
    assert (session.model, session.effort, session.skill, tuple(session.chat.history)) == before
    session.ask.assert_not_called()


@pytest.mark.parametrize("typed", ["2", "2 ", "gpt-6.3"])
def test_first_step_explains_that_enter_opens_the_effort_list(session, catalog, typed):
    before = _prefix_regression_open(session, catalog, "effort-model")
    line, samples = _prefix_regression_read(session, typed, "enter")
    toolbar = samples[0][3]
    assert "Enter Choose effort" in toolbar and "Esc" in toolbar and theme.cells(toolbar) <= 40
    session.execute(line)
    assert session.picker.kind == "effort" and session.picker.model == "gpt-6.3-astra"
    assert (session.model, session.effort, session.skill, tuple(session.chat.history)) == before
    session.ask.assert_not_called()


@pytest.mark.parametrize("typed", ["medium", "AUTO"])
def test_effort_shortcut_describes_the_level_for_the_current_model(session, catalog, typed):
    from anaconda_harness.model_ui import EFFORT_HINTS

    _prefix_regression_open(session, catalog, "effort-model")
    line, samples = _prefix_regression_read(session, typed, "enter")
    _, _, view, toolbar = samples[0]
    assert "Enter Select" in toolbar and "Esc" in toolbar
    assert EFFORT_HINTS[typed.casefold()] in " ".join(view.split())
    assert "Changing effort keeps this chat." in view
    session.execute(line)
    assert session.model == "gpt-small" and (session.effort or "auto") == typed.casefold()
    assert session.chat.history and session.picker is None
    session.ask.assert_not_called()


def test_unknown_combined_level_keeps_the_menu_open_and_does_not_offer_confirmation(session, catalog):
    _prefix_regression_open(session, catalog, "effort-model")
    line, samples = _prefix_regression_read(session, "2 low", "enter")
    bar = samples[0][3]
    assert "No matching level" in bar and "Enter" not in bar and "Esc" in bar
    with pytest.raises(ValueError, match="supported level"):
        session.execute(line)
    assert session.picker.kind == "effort-model" and session.chat.history and not session.data_dir.exists()
    session.ask.assert_not_called()


@pytest.mark.parametrize("line", [
    "gpt-6.3-astra is available?", "gpt- models support this?", "a short question",
])
def test_model_question_after_listing_stays_a_question(session, catalog, line):
    catalog.return_value["models"][0]["id"] = "alpha"
    session.ask.side_effect = None
    session.execute("/models")
    session.execute(line)
    session.ask.assert_called_once_with(line)
    assert session.picker is None and session.model == "gpt-small" and session.chat.history


@pytest.mark.parametrize("keys,expected", [("\x1b[A\r", "1"), ("\x1b[B\r", "3")])
def test_back_from_effort_keeps_the_provisional_row_and_moves_from_it(session, catalog, keys, expected):
    from anaconda_harness import console_hints

    session.inline_choices = True
    catalog.return_value["models"].append({"id": "gpt-third", "reasoning_efforts": ["low"]})
    session.execute("/effort")
    session.execute("2")
    session.execute("back")
    menu = session.picker
    assert menu.kind == "effort-model" and menu.current == "gpt-small"
    mode = theme.Mode(rich=True)
    lines = "".join(s for _, s in console_hints.picker_lines(menu, "", mode, 36, 16))
    assert "* 1. gpt-small" in lines and "▸ 2. gpt-6.3-astra" in lines
    assert "128,000 tokens" in lines
    with create_pipe_input() as source, _prompt_timeout(source):
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=source, output=DummyOutput())
        source.send_text(keys)
        assert ui.read("shop", ".", session.model, picker=menu, model_ids=session.model_ids) == expected
    assert session.chat.history and not session.data_dir.exists()
    session.execute("")
    assert session.picker is None and (session.model, session.effort) == ("gpt-small", "low")
    session.execute("/effort")
    fresh = "".join(s for _, s in console_hints.picker_lines(session.picker, "", mode, 36, 16))
    assert "* 1. gpt-small" in fresh and "▸ 2." not in fresh
    catalog.assert_called_once_with()


def test_going_back_to_a_distant_model_keeps_it_visible_but_only_confirmation_saves(session, catalog):
    from anaconda_harness import console_hints, console_preferences

    session.inline_choices = True
    catalog.return_value["models"].extend(
        {"id": f"gpt-{n}", "reasoning_efforts": ["low", "high"]} for n in range(3, 22)
    )
    session.execute("/effort 19")
    session.execute("back")
    for width, height in ((36, 12), (76, 22)):
        parts = console_hints.picker_lines(session.picker, "", theme.Mode(rich=True), width, height)
        assert "▸ 19. gpt-19" in "".join(s for _, s in parts)
    assert session.chat.history and not session.data_dir.exists()
    session.execute("19")
    session.execute("high")
    assert console_preferences.load(session.data_dir, "codex") == {"model": "gpt-19", "effort": "high"}
    assert not session.chat.history and session.picker is None
    catalog.assert_called_once_with()


@pytest.mark.parametrize("width", [24, 28, 32, 40, 48, 56, 72, 80, 120])
def test_keyboard_can_discover_backspace_even_in_a_narrow_effort_menu(session, catalog, width):
    from prompt_toolkit.data_structures import Size

    session.inline_choices = True
    session.execute("/effort 2")
    output = DummyOutput()
    output.get_size = lambda: Size(rows=16, columns=width)
    with create_pipe_input() as source:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=source, output=output)
        ui._picker = session.picker
        bar = "".join(text for _, text in ui._toolbar())
        assert all(key in bar for key in ("Backspace", "Enter", "Esc"))
        assert theme.cells(bar) <= width
        ui._session.default_buffer.reset(Document("hi"))
        assert "Backspace" not in "".join(text for _, text in ui._toolbar())


@pytest.mark.parametrize("kind", ["skill", "model", "effort-model", "effort"])
@pytest.mark.parametrize("width", [40, 72, 80])
def test_empty_picker_shows_navigation_and_accepts_numbers_or_names(session, catalog, kind, width):
    from prompt_toolkit.data_structures import Size

    _prefix_regression_open(session, catalog, kind)
    output = DummyOutput()
    output.get_size = lambda: Size(rows=16, columns=width)
    with create_pipe_input() as source:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=source, output=output)
        ui._picker = session.picker
        placeholder = "".join(text for _, text in ui._placeholder())
        bar = "".join(text for _, text in ui._toolbar())
        assert "name" in placeholder.lower() and "number" in placeholder.lower()
        assert all(key in bar for key in ("↑↓", "Enter", "Esc"))
        assert theme.cells(bar) <= width
        if width >= 72:
            assert "Tab" in bar
        if kind == "effort-model" and width == 40:
            assert "Effort low" in "".join(text for _, text in ui._message()).splitlines()[0]


def test_keyboard_help_explains_forward_and_reverse_menu_completion(session, capsys):
    session.execute("/help keys")
    guide = capsys.readouterr().out
    assert "Tab" in guide and "Shift+Tab" in guide and "previous match" in guide
    assert "Backspace" in guide and "empty effort prompt" in guide
    session.ask.assert_not_called()


@pytest.mark.parametrize("line,expected", [
    ("skills code-r", ["code-review"]), ("skill code-r", ["code-review"]),
    ("effort hig", ["high"]), ("effort 2 x", ["xhigh"]),
    ("effort needed for this", []), ("skills needed for this", []), ("read this", []),
])
def test_bare_menu_completions_stay_narrow(session, catalog, line, expected):
    session.execute("/models")
    completer = console_ui._ConsoleCompleter(terminal.completion_commands())
    completer.model_ids = session.model_ids
    completer.model_efforts = session.model_efforts
    completer.current_model = "gpt-6.3-astra"
    completer.load_paths = Mock(side_effect=AssertionError("unexpected path lookup"))
    event = CompleteEvent(completion_requested=True)
    assert [c.text for c in completer.get_completions(Document(line), event)] == expected
