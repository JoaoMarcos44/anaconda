"""Large model menus should format their columns once and keep redraws local to the visible page."""
from collections import Counter
from dataclasses import replace
import gc
import weakref

import pytest
from prompt_toolkit.data_structures import Size
from prompt_toolkit.document import Document
from prompt_toolkit.input import DummyInput, create_pipe_input
from prompt_toolkit.output import DummyOutput
from prompt_toolkit.utils import get_cwidth

from anaconda_harness import console_hints, console_ui, i18n, terminal, theme
from anaconda_harness.choice_ui import Picker
from tests.test_console_choices import _prompt_timeout


class _Rows(tuple):
    def __new__(cls, label, values, scans):
        item = super().__new__(cls, values)
        item.label, item.scans = label, scans
        return item

    def __iter__(self):
        self.scans[self.label] += 1
        return super().__iter__()

    def __contains__(self, name):
        self.scans[self.label] += 1
        return super().__contains__(name)

    def index(self, name):
        self.scans[self.label] += 1
        return super().index(name)


def _menu(scans, count=2048, *, windows=True):
    ids = _Rows("names", (f"local-similar-family-{i:05}-long-shared-suffix" for i in range(count)), scans)
    levels = ("auto", "low", "medium", "high")
    capacities = (("128,000 tokens", "max 256,000"), ("64,000 tokens", ""))
    return Picker("effort-model", "Choose a model", "Select one", ids,
                  _Rows("hints", ("low, medium (default), high",) * count, scans), ids[-2], model=ids[-1],
                  defaults=_Rows("defaults", ("medium",) * count, scans),
                  windows=_Rows("windows", capacities * (count // 2), scans) if windows else (),
                  model_levels=_Rows("efforts", (levels,) * count, scans))


def _ui():
    return console_ui._ConsoleUI(terminal.completion_commands(), input=DummyInput(), output=DummyOutput())


@pytest.mark.parametrize("width", [25, 40, 95, 144])
@pytest.mark.parametrize("windows", [True, False])
def test_moving_between_visible_rows_does_not_rescan_the_catalog(width, windows):
    scans = Counter()
    ui = _ui()
    ui._picker = _menu(scans, windows=windows)
    ui._output.get_size = lambda: Size(rows=21, columns=width)
    first = ui._picker_page(ui._mode())
    assert first.index == 2047 and scans["names"] and scans["hints"]
    scans.clear()
    for text, expected in [("2047", 2046), ("1", 0), ("2014 medium", 2013), ("92", 91), ("", 2047)]:
        ui._session.default_buffer.reset(document=Document(text))
        page = ui._picker_page(ui._mode())
        assert page.index == expected and page.size > 0
        assert ui._message()[:len(page.lines)] == page.lines
        assert ui._toolbar()
    assert not scans


@pytest.mark.parametrize("lang", ["pt", "en"])
def test_layout_matches_a_fresh_menu_across_input_resize_and_locale_changes(lang):
    ui = _ui()
    original = _menu(Counter(), 32)
    ui._picker = original
    for language in (lang, "en" if lang == "pt" else "pt"):
        with i18n.using(language):
            for columns, rows, glyphs in [(120, 24, True), (38, 9, True), (38, 22, False), (120, 24, False)]:
                ui._output.get_size = lambda: Size(rows, columns)
                mode = theme.Mode(rich=True, width=columns, unicode=glyphs)
                for text in ("", "1", "2", "3 high", "5 low", "8 unknown", "999", "12", ""):
                    ui._session.default_buffer.reset(document=Document(text))
                    page = ui._picker_page(mode)
                    available = min(theme.MAX_WIDTH, columns - 4)
                    expected = console_hints.picker_lines(original, text, mode, available, rows,
                                                          model_label=ui._context[2], framed=True)
                    assert expected == page.lines
                    assert all(get_cwidth(s) <= available for s in _text(page.lines).splitlines())
                    page.lines.append(("", "changed"))
                    assert ui._picker_page(mode).lines == expected


def _text(parts):
    return "".join(text for _, text in parts)


def test_catalog_replacement_at_same_width_never_shows_previous_values():
    ui = _ui()
    ui._output.get_size = lambda: Size(22, 132)
    old = ui._picker = _menu(Counter(), 32)
    frame = _text(ui._picker_page(ui._mode()).lines)
    assert old.values[-1] in frame
    new = replace(old, values=tuple(v.replace("similar", "another") for v in old.values),
                  current="unlisted", model="", windows=())
    ui._picker = new
    frame = _text(ui._picker_page(ui._mode()).lines)
    assert new.values[0] in frame and "similar" not in frame and "128,000" not in frame


def test_a_closed_menu_does_not_retain_the_catalog_after_an_ordinary_prompt():
    with create_pipe_input() as pipe, _prompt_timeout(pipe):
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=DummyOutput())
        picker = _menu(Counter(), 64)
        previous = weakref.ref(picker)
        pipe.send_text("\x03")
        assert ui.read("local", ".", "current", picker=picker) == ""
        del picker
        pipe.send_text("/help\r")
        assert ui.read("local", ".", "current") == "/help"
        gc.collect()
        assert previous() is None


@pytest.mark.parametrize("width", [25, 40])
def test_moving_between_efforts_reuses_the_disambiguated_model_name(width):
    scans = Counter()
    ids = _menu(scans).values
    levels = ("auto", "low", "medium", "high")
    menu = Picker("effort", "Choose effort", "Select one", levels, ("Level",) * 4, "low",
                  model=ids[1266], model_ids=ids)
    ui = _ui()
    ui._picker = menu
    ui._output.get_size = lambda: Size(rows=18, columns=width)
    first = ui._picker_page(ui._mode())
    model_line = _text(first.lines).splitlines()[1]
    assert model_line.strip() and scans["names"] > 0
    scans.clear()
    for index in (3, 2, 1, 0, 3):
        ui._session.default_buffer.reset(document=Document(str(index + 1)))
        page = ui._picker_page(ui._mode())
        assert page.index == index and _text(page.lines).splitlines()[1] == model_line
    assert not scans
