"""The history keys must stay inside a visible menu, including on the first keystroke."""
from dataclasses import replace
import re

import pytest
from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput
from prompt_toolkit.utils import get_cwidth

from anaconda_harness import console_hints, console_ui, i18n, terminal
from anaconda_harness.choice_ui import Picker
from tests.test_console_choices import _prompt_timeout


UP, DOWN = "\x1b[5~", "\x1b[6~"
PREVIOUS, NEXT = "\x10", "\x0e"
LEVELS = ("auto", "low", "medium", "high")
MODELS = tuple(f"local-{n}" for n in range(1, 27))


def _catalog(kind="model"):
    items = LEVELS if kind == "effort" else MODELS
    models = kind in {"model", "effort-model"}
    return Picker(kind, "Local choices", "Select one", items, ("Local entry",) * len(items),
                  items[9] if kind != "effort" else "low", model="local-8" if kind == "effort" else "",
                  defaults=("low",) * len(items) if models else (),
                  model_levels=(LEVELS,) * len(items) if models else ())


def _text(parts):
    return "".join(value for _, value in parts)


def _read(picker, keys, *, prefix="", again=False, width=48, rows=14, resize=None, enter=True):
    output = DummyOutput()
    size = Size(rows=rows, columns=width)
    output.get_size = lambda: size
    with create_pipe_input() as source, _prompt_timeout(source):
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=source, output=output)
        app = ui._session.app
        app.ttimeoutlen = 0.04
        ui._session.history.append_string("/help")
        if again:
            ui.bring_back("recover this draft?")
        sent = []

        def ready(app):
            nonlocal size
            if sent or app.is_done or ui._session.default_buffer.text != prefix:
                return
            sent.append(_text(ui._message()))
            if resize:
                size = resize  # Input can arrive before the next resize poll.
            source.send_text(keys + ("\r" if enter else ""))

        app.after_render += ready
        source.send_text(prefix)
        answer = ui.read("shop", ".", MODELS[9], picker=picker, model_ids=MODELS)
        assert len(sent) == 1
        return answer, sent[0]


@pytest.mark.parametrize("key,expected", [(UP, "4"), (DOWN, "16"), (PREVIOUS, "9"), (NEXT, "11")])
@pytest.mark.parametrize("again", [False, True])
def test_menu_movement_cannot_recall_an_old_command_or_pending_question(key, expected, again):
    answer, frame = _read(_catalog(), key, again=again)
    assert "7-12/26" in frame
    assert answer == expected


@pytest.mark.parametrize("key,expected", [
    (UP * 4, "1"), (DOWN * 4, "26"), (UP + DOWN, "10"), (DOWN + UP, "10"),
    (UP * 2 + PREVIOUS, "26"), (DOWN * 3 + NEXT, "1"),
])
def test_page_keys_stop_at_the_edges_and_row_keys_still_wrap(key, expected):
    answer, _ = _read(_catalog(), key)
    assert answer == expected


@pytest.mark.parametrize("lang", ["pt", "en"])
@pytest.mark.parametrize("kind", ["model", "effort-model", "skill"])
@pytest.mark.parametrize("key,direction", [(UP, -1), (DOWN, 1)])
def test_page_uses_the_rows_actually_printed_with_wrapped_hints(lang, kind, key, direction):
    menu = replace(_catalog(kind), hints=("Uma descrição longa e local. " * 3,) * len(MODELS))
    with i18n.using(lang):
        answer, frame = _read(menu, key, prefix="12", width=36, rows=18)
    numbers = [int(n) for n in re.findall(r"(\d+)\. /?local-\d+", frame)]
    assert 12 in numbers and 1 < len(numbers) < 12
    assert numbers == list(range(numbers[0], numbers[-1] + 1))
    assert answer == str(12 + direction * len(numbers))


@pytest.mark.parametrize("size,expected", [(Size(6, 48), "11"), (Size(20, 48), "22")])
def test_input_between_resize_and_redraw_uses_the_new_size(size, expected):
    answer, frame = _read(_catalog(), DOWN, resize=size)
    assert "7-12/26" in frame
    assert answer == expected


@pytest.mark.parametrize("key,expected", [(UP, "auto"), (DOWN, "high"), (PREVIOUS, "low"), (NEXT, "high")])
def test_paired_navigation_keeps_the_model_and_only_changes_its_level(key, expected):
    menu = _catalog("effort-model")
    answer, _ = _read(menu, key, prefix="2 medium", again=True)
    assert answer == "2 " + expected
    assert menu.command(answer) == "/effort 2 " + expected


@pytest.mark.parametrize("kind,prefix,key,expected", [
    ("effort", "", UP, "1"), ("effort", "", DOWN, "4"), ("effort", "back", UP, "back"),
    ("skill", "off", DOWN, "off"), ("model", "99", UP, "99"), ("model", "00", DOWN, "00"),
    ("model", "0003", DOWN, "9"), ("model", "local-10", UP, "4"),
    ("model", "local-2", DOWN, "8"), ("model", "local-", UP, "26"),
    ("model", "local-", DOWN, "1"), ("effort-model", "2 ", UP, "2 auto"),
    ("effort-model", "2 ", DOWN, "2 high"), ("effort-model", "2 h", DOWN, "2 high"),
    ("effort-model", "2 3", UP, "2 auto"), ("effort-model", "2 bogus", UP, "2 bogus"),
    ("effort-model", "2 9", DOWN, "2 9"), ("effort-model", "auto", UP, "auto"),
])
def test_page_preserves_number_resolution_partial_inputs_and_actions(kind, prefix, key, expected):
    answer, _ = _read(_catalog(kind), key, prefix=prefix)
    assert answer == expected


def test_pending_model_has_priority_over_the_active_one_and_numeric_ids_are_not_row_numbers():
    menu = replace(_catalog("effort-model"), model=MODELS[17],
                   values=MODELS[:11] + ("24",) + MODELS[12:])
    answer, frame = _read(menu, UP)
    assert "15-20/26" in frame
    assert answer == "12"
    assert menu.command(answer) == "/effort 12"
    assert _read(menu, UP, prefix="12")[0] == "6"


@pytest.mark.parametrize("key", [UP, DOWN, PREVIOUS, NEXT])
@pytest.mark.parametrize("cancel", ["\x03", "\x1b"])
def test_paging_does_not_confirm_a_choice_before_enter(key, cancel):
    assert _read(_catalog(), key + cancel, enter=False, again=True)[0] == ""


@pytest.mark.parametrize("key", [PREVIOUS, UP])
def test_history_stays_accessible_without_an_open_picker(key):
    assert _read(None, key)[0] == "/help"
    assert _read(None, key, again=True)[0] == "recover this draft?"


@pytest.mark.parametrize("lang", ["en", "pt"])
def test_page_hint_only_uses_spare_room(lang):
    output = DummyOutput()
    with i18n.using(lang), create_pipe_input() as source:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=source, output=output)
        ui._picker = _catalog()
        for width in range(16, 144):
            output.get_size = lambda: Size(rows=14, columns=width)
            toolbar = _text(ui._toolbar())
            assert get_cwidth(toolbar) <= width
            if "Pg" in toolbar:
                assert "PgUp/PgDn" in toolbar and all(key in toolbar for key in ("Tab", "Enter", "Esc"))
            if width >= 110:
                assert "PgUp/PgDn" in toolbar
        help_view = _text(console_hints.quick_help_lines(76, 16, unicode=False))
        assert "PgUp/PgDn" in help_view
        assert ("Mudar de página no menu" if lang == "pt" else "Page through choices") in help_view


@pytest.mark.parametrize("key,expected", [(DOWN, "16"), (UP, "4")])
def test_page_key_already_queued_when_the_prompt_opens(key, expected):
    menu = _catalog()
    output = DummyOutput()
    output.get_size = lambda: Size(rows=14, columns=48)
    with create_pipe_input() as source, _prompt_timeout(source):
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=source, output=output)
        ui._session.history.append_string("/help")
        source.send_text(key + "\r")
        assert ui.read("shop", ".", MODELS[9], picker=menu, model_ids=MODELS) == expected


@pytest.mark.parametrize("key", [UP, PREVIOUS])
def test_question_replaces_the_model_list_and_reenables_history(key):
    menu = _catalog()
    question = "How do I run this?"
    assert not menu.accepts(question)
    assert _read(menu, key, prefix=question)[0] == "/help"


@pytest.mark.parametrize("key", [UP, DOWN, PREVIOUS, NEXT])
@pytest.mark.parametrize("prefix", ["３", "١", "0", "99"])
def test_unrecognized_numbers_cannot_become_a_different_selection(key, prefix):
    menu = _catalog()
    assert not menu.matches(prefix)
    assert _read(menu, key, prefix=prefix)[0] == prefix


def test_a_missing_current_level_does_not_change_the_pending_model():
    menu = replace(_catalog("effort"), current="unlisted", model="24", model_number=13)
    answer, frame = _read(menu, DOWN)
    assert "unlisted" in frame
    assert answer == "4"
    assert menu.command(answer) == "/effort 13 high"
