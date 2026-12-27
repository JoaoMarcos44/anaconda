"""F1 is a local view of keyboard shortcuts, separate from command submission."""
from io import StringIO
from pathlib import Path

import pytest
from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output.vt100 import Vt100_Output
from prompt_toolkit.utils import get_cwidth

from anaconda_harness import console_hints, console_ui, i18n, terminal
from anaconda_harness.choice_ui import Picker
from tests.test_console_choices import _prompt_timeout

F1 = "\x1bOP"


def _text(parts):
    return "".join(value for _, value in parts)


def _console(pipe, *, size=lambda: Size(rows=20, columns=80)):
    output = Vt100_Output(StringIO(), size)
    return console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=output)


@pytest.mark.parametrize("lang", ["pt", "en"])
@pytest.mark.parametrize("unicode", [False, True])
def test_shortcuts_fit_without_broken_commands_or_partial_instructions(lang, unicode):
    with i18n.using(lang):
        topic = i18n.usage("/help keys")
        for width in range(1, 135):
            for rows in (4, 6, 7, 8, 9, 10, 11, 18):
                view = _text(console_hints.quick_help_lines(width, rows, unicode=unicode))
                lines = view.rstrip().splitlines()
                assert len(lines) <= max(1, rows - 5)
                assert all(get_cwidth(line) <= width for line in lines)
                assert "\u2026" not in view and "\ufffd" not in view
                assert "/" not in view or topic in view
                if width >= 18:
                    assert topic in view
                if width >= 36 and rows >= 12:
                    assert ("Ajuda r\u00e1pida" if lang == "pt" else "Quick help") in view
                    assert "Tab" in view and "Ctrl+C" in view and "Ctrl+L" in view
                    assert i18n.tr("Exit on an empty line") in view and "Ctrl+D" in view
                    assert ("\u2191\u2193" in view) == unicode
                    assert i18n.tr("History") in view


@pytest.mark.parametrize("lang", ["en", "pt"])
def test_f1_appears_only_when_it_wont_displace_controls_or_the_budget(lang):
    with i18n.using(lang):
        for width in range(24, 141):
            for indicator in ("", i18n.tr("Local 17% | ~1,375/128,000 tokens")):
                plain = _text(console_hints.idle_toolbar(width, "codex", True, indicator))
                shown = _text(console_hints.idle_toolbar(width, "codex", True, indicator, quick_help=True))
                assert get_cwidth(shown) <= width
                if "F1" in shown:
                    assert shown.count("F1 \u00b7 ") == 1
                    assert shown.replace("F1 \u00b7 ", "").split() == plain.split()
                    assert shown.endswith(plain.rstrip().split()[-1] + " ")
                else:
                    assert shown == plain
                if width >= 110:
                    assert "F1" in shown


@pytest.mark.parametrize("f1", [F1, "\x1b[11~", "\x1b[[A"])
@pytest.mark.parametrize("close", ["\r", "\n", F1, "\x1b"])
def test_quick_help_never_submits_a_draft_and_keeps_the_insertion_point(f1, close):
    with i18n.using("en"), create_pipe_input() as pipe, _prompt_timeout(pipe):
        ui = _console(pipe)
        history = ui._session.history
        history.append_string("/help")
        seen = []

        def observe(_):
            buffer = ui._session.default_buffer
            if "Quick help" in _text(ui._message()):
                seen.append((buffer.text, buffer.cursor_position, history.get_strings(), _text(ui._toolbar())))

        ui._session.app.key_processor.after_key_press += observe
        pipe.send_text("/helX\x1b[D" + f1 + close + "p\x1b[C\x7f\r")
        assert ui.read("store", ".", "model") == "/help"
        assert len(seen) == 1 and seen[0][:3] == ("/helX", 4, ["/help"])
        assert "Esc" in seen[0][3]
        assert "Quick help" not in _text(ui._message())


@pytest.mark.parametrize("lang", ["en", "pt"])
def test_resizing_the_guide_keeps_the_draft_in_place_until_typing_resumes(lang):
    size = Size(rows=24, columns=120)
    with i18n.using(lang), create_pipe_input() as pipe, _prompt_timeout(pipe):
        ui = _console(pipe, size=lambda: size)
        steps = []
        topic = i18n.usage("/help keys")

        def check(_):
            nonlocal size
            if topic not in _text(ui._message()):
                return
            for size in (Size(24, 120), Size(7, 24), Size(12, 40), Size(24, 120)):
                steps.append((size, _text(ui._message()).splitlines(), _text(ui._toolbar()),
                              ui._session.default_buffer.text))

        ui._session.app.key_processor.after_key_press += check
        pipe.send_text("/he" + F1 + "lp\r")
        assert ui.read("store", ".", "model") == "/help"
        assert len(steps) == 4
        for size, lines, toolbar, text in steps:
            assert topic in lines[0]
            assert all(get_cwidth(line) <= size.columns - 4 for line in lines)
            assert len(lines) <= size.rows - 4
            assert get_cwidth(toolbar) <= size.columns and text == "/he"
        pipe.send_text("/read file.py\r")
        assert ui.read("store", ".", "model") == "/read file.py"
        assert ui._session.history.get_strings() == ["/help", "/read file.py"]


def test_help_never_replaces_masked_input_or_its_warning():
    with i18n.using("en"), create_pipe_input() as pipe, _prompt_timeout(pipe):
        ui = _console(pipe)
        masked = []

        def check(_):
            if ui._session.masked:
                masked.append((_text(ui._toolbar()), _text(ui._message())))

        ui._session.app.key_processor.after_key_press += check
        pipe.send_text(F1 + "password=sample-only" + F1 + "\x03/help\r")
        assert ui.read("repo", ".", "model") == "/help"
        assert masked and all("Possible sensitive data" in hint and "Quick help" not in msg for hint, msg in masked)
        assert ui._session.history.get_strings() == ["/help"]


@pytest.mark.parametrize("kind", ["picker", "repositories", "models"])
def test_f1_does_not_consume_the_next_selection_or_replace_the_menu(kind):
    with i18n.using("en"), create_pipe_input() as pipe, _prompt_timeout(pipe):
        ui = _console(pipe)
        if kind == "picker":
            args = dict(picker=Picker("model", "Pick", "", ("alpha", "beta"), ("one", "two"), "alpha"))
        elif kind == "repositories":
            args = dict(repository_choices=(Path("shop"), Path("inventory")))
        else:
            args = dict(choosing_model=True, model_ids=("alpha", "beta"))
        pipe.send_text("2" + F1 + "\r")
        assert ui.read("repo", ".", "alpha", **args) == "2"
        assert "Quick help" not in _text(ui._message())


def test_confirmation_prompt_keeps_its_own_keys():
    with i18n.using("en"), create_pipe_input() as pipe, _prompt_timeout(pipe):
        ui = _console(pipe)
        pipe.send_text(F1 + "no\r")
        assert ui.confirm("Continue? ") == "no"


@pytest.mark.parametrize("sequence", ["\x03" + F1 + "\x03", "/help" + F1 + "\x03"])
def test_ctrl_c_still_clears_the_draft_and_opening_help_disarms_a_previous_exit(sequence):
    with i18n.using("en"), create_pipe_input() as pipe, _prompt_timeout(pipe):
        ui = _console(pipe)
        pipe.send_text(sequence + "/status\r")
        assert ui.read("repo", ".", "model") == "/status"
        assert ui._session.history.get_strings() == ["/status"]


def test_quick_help_returns_to_a_recalled_draft_without_recording_it():
    with i18n.using("en"), create_pipe_input() as pipe, _prompt_timeout(pipe):
        ui = _console(pipe)
        assert ui.bring_back("where is checkout?")
        pipe.send_text("\x1b[A" + F1 + "\r!\r")
        assert ui.read("repo", ".", "model") == "where is checkout?!"
        assert ui._session.history.get_strings() == []


def test_f1_does_not_change_an_open_completion_or_its_enter_key(monkeypatch):
    from prompt_toolkit.buffer import CompletionState
    from prompt_toolkit.completion import Completion
    from prompt_toolkit.document import Document

    with i18n.using("en"), create_pipe_input() as pipe, _prompt_timeout(pipe):
        ui = _console(pipe)
        session = ui._session
        original = session.prompt
        observed = []

        def open_menu(*, pre_run):
            def prepare():
                pre_run()
                buffer = session.default_buffer
                buffer.document = Document("/he")
                options = [Completion("/help", start_position=-3), Completion("/help keys", start_position=-3)]
                buffer.complete_state = CompletionState(buffer.document, options)
                buffer.go_to_completion(1)
                pipe.send_text(F1 + "\r")
            return original(pre_run=prepare)

        def inspect(_):
            if session.default_buffer.complete_state is not None:
                observed.append(_text(ui._message()))

        session.app.key_processor.after_key_press += inspect
        monkeypatch.setattr(session, "prompt", open_menu)
        assert ui.read("repo", ".", "model") == "/help keys"
        assert observed and not any("Quick help" in frame for frame in observed)
        assert session.history.get_strings() == ["/help keys"]


@pytest.mark.parametrize("lang, title", [("pt", "Ajuda r\u00e1pida"), ("en", "Quick help")])
def test_f1_is_discoverable_in_the_keyboard_guide_without_an_extra_row(lang, title, rich_tty, tmp_path, capsys):
    for width in (38, 48, 80, 120):
        rich_tty(width=width)
        with i18n.using(lang):
            terminal.Session(data_dir=tmp_path / "profile").execute("/help keys")
            lines = capsys.readouterr().out.splitlines()
            assert "F1 " + title in lines[0]
            assert len(lines) <= (13 if width < 68 else 19)
            assert all(get_cwidth(line) <= width for line in lines)
    assert not (tmp_path / "profile").exists()
