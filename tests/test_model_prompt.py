"""Model selection hints in the interactive prompt."""

import threading

import pytest
from prompt_toolkit.data_structures import Size
from prompt_toolkit.document import Document
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput
from prompt_toolkit.utils import get_cwidth

from anaconda_harness import console_ui, terminal


MODELS = tuple(f"model-{index:02}" for index in range(1, 11))


class Output(DummyOutput):
    def __init__(self, width):
        self.width = width

    def get_size(self):
        return Size(rows=24, columns=self.width)


def inspect_prompt(monkeypatch, *, text="", width=80, choosing=True, models=MODELS, interrupt=False):
    with create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=Output(width))

        frames = []

        def prompt(*, pre_run=None):
            assert pre_run == ui._session.default_buffer.load_history_if_not_yet_loaded
            ui._session.default_buffer.reset(document=Document(text))
            if interrupt:
                ui._ctrl_c.press(has_text=False)
            frames.append((ui._placeholder(), ui._toolbar(), ui._message()))
            return text

        monkeypatch.setattr(ui._session, "prompt", prompt)
        assert ui.read("repo", ".", "model", choosing_model=choosing, model_ids=models) == text
        frame, = frames
        return frame


def line(fragments):
    return "".join(text for _, text in fragments)


@pytest.mark.parametrize("charset", ["ascii", "utf-8"])
@pytest.mark.parametrize("effort", ["none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra", "persistent"])
def test_resize_keeps_the_effort_whole_and_uses_the_terminals_separator(monkeypatch, charset, effort):
    output = Output(80)
    monkeypatch.setattr(output, "encoding", lambda: charset)
    separator = " | " if charset == "ascii" else " · "
    ellipsis = "." if charset == "ascii" else "…"
    model = "gpt-6.3-astra"
    with create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=output)
        monkeypatch.setattr(ui._session, "prompt", lambda **kwargs: "")
        ui.read("repo", ".", model, effort=effort)
        for width in range(18, 81):
            output.width = width
            header = line(ui._message()).splitlines()[0]
            assert "repo" in header and get_cwidth(header) <= width - 4
            if charset == "ascii":
                assert header.isascii()
            assert not any(header.endswith(" " + effort[:end] + ellipsis) for end in range(1, len(effort)))
            assert "." + ellipsis not in header and "-" + ellipsis not in header
            if width >= 19 + len(effort):  # Frame, repository and room for a five-cell model prefix.
                assert effort in header.split(), (width, header)
            if width >= 27 + len(effort):
                assert model in header, (width, header)
        assert header.endswith(model + separator + effort)
        ui.read("repo", ".", model)
        assert line(ui._message()).splitlines()[0].endswith(model)


def test_model_prompt_explains_number_and_enter_only_with_an_active_list(monkeypatch):
    placeholder, _, _ = inspect_prompt(monkeypatch)
    assert "number" in line(placeholder).lower() and "Enter" in line(placeholder)
    for choosing, models in ((False, MODELS), (True, ())):
        placeholder, _, _ = inspect_prompt(monkeypatch, choosing=choosing, models=models)
        assert line(placeholder) == console_ui._PLACEHOLDER


@pytest.mark.parametrize(("text", "expected"), [
    ("1", "model-01"), (" 0002 ", "model-02"), ("10", "model-10"),
    ("0", None), ("11", None), ("9" * 5000, None),
])
def test_number_previews_selection_or_invalid_number(monkeypatch, text, expected):
    _, toolbar, _ = inspect_prompt(monkeypatch, text=text)
    hint = line(toolbar)
    if expected is None:
        assert "invalid" in hint.lower() and "number" in hint.lower()
    else:
        assert expected in hint and "Enter" in hint
        assert "select" in hint.lower()


@pytest.mark.parametrize("text", ["1a", "１２", "/help", "/model 1 high"])
def test_other_input_keeps_its_normal_toolbar(monkeypatch, text):
    _, actual, _ = inspect_prompt(monkeypatch, text=text)
    _, normal, _ = inspect_prompt(monkeypatch, text=text, choosing=False)
    assert actual == normal


def test_numeric_toolbar_requires_active_mode_and_models(monkeypatch):
    _, normal, _ = inspect_prompt(monkeypatch, text="1", choosing=False)
    _, empty, _ = inspect_prompt(monkeypatch, text="1", models=())
    assert normal == empty
    assert "model-01" not in line(normal)


@pytest.mark.parametrize("width", [18, 24, 40, 80])
def test_model_hints_fit_the_terminal(monkeypatch, width):
    placeholder, _, message = inspect_prompt(monkeypatch, width=width)
    prompt = line(message).splitlines()[-1]
    assert get_cwidth(prompt + line(placeholder)) <= width - 4
    assert "Enter" in line(placeholder)
    for text, expected in (("1", "model-01"), ("0", "Invalid")):
        _, toolbar, _ = inspect_prompt(monkeypatch, width=width, text=text)
        assert expected in line(toolbar) and get_cwidth(line(toolbar)) <= width


def test_model_name_is_safe_in_the_toolbar(monkeypatch):
    _, toolbar, _ = inspect_prompt(monkeypatch, text="1", models=("model-\x1b[2J",))
    hint = line(toolbar)
    assert "\\u001b" in hint and "\x1b" not in hint


def test_portuguese_choice_hints_preserve_identifiers(monkeypatch):
    from pathlib import Path
    from anaconda_harness import console_hints, i18n

    with i18n.using("pt"):
        _, toolbar, _ = inspect_prompt(monkeypatch, text="1", models=("Answer",))
        assert "Enter seleciona Answer" in line(toolbar)
        assert "Enter seleciona Answer" in line(console_hints.choice_toolbar(80, "1", (Path("Answer"),), ()))
        assert "Invalid" not in line(console_hints.choice_toolbar(80, "2", (Path("Answer"),), ()))
        for width in (22, 80):
            hint = line(console_hints.development_toolbar(width, "implement", ""))
            assert "Enter" in hint and "Prepare patch" not in hint and get_cwidth(hint) <= width
        for action, short in (("explore", "Arquivos"), ("read", "Ler"), ("preview", "Prévia")):
            assert short in line(console_hints.development_toolbar(18, action, ""))


@pytest.mark.parametrize("width", [22, 40, 80])
def test_repository_choice_previews_the_checkout_instead_of_a_cached_model(monkeypatch, width):
    from pathlib import Path

    with create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=Output(width))
        paths = tuple(Path("Projects") / f"shop-{n:02}" for n in range(1, 22))

        def prompt(*, pre_run=None):
            assert pre_run == ui._session.default_buffer.load_history_if_not_yet_loaded
            assert "Enter" in line(ui._placeholder())
            for text, expected in (("21", "shop-21"), ("22", "Invalid")):
                ui._session.default_buffer.reset(document=Document(text))
                hint = line(ui._toolbar())
                assert expected in hint and get_cwidth(hint) <= width
            return ui._session.default_buffer.text

        monkeypatch.setattr(ui._session, "prompt", prompt)
        assert ui.read("repo", ".", "model", repository_choices=paths, model_ids=MODELS) == "22"


def test_ctrl_c_hint_has_priority(monkeypatch):
    placeholder, _, _ = inspect_prompt(monkeypatch, interrupt=True)
    assert "Ctrl+C" in line(placeholder) and "exit" in line(placeholder)


def test_two_digits_wait_for_enter_and_preview_each_number(monkeypatch):
    monkeypatch.setattr(console_ui.motion, "reduced_motion", lambda: True)
    with create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=Output(80))
        previews = {}

        def observe(app):
            text = app.current_buffer.text
            if not app.is_done and text in {"1", "10"} and text not in previews:
                previews[text] = line(ui._toolbar())
                pipe.send_text("0" if text == "1" else "\r")

        ui._session.app.after_render += observe
        pipe.send_text("1")
        timeout = threading.Timer(3, lambda: pipe.send_text("\r"))
        timeout.start()
        try:
            assert ui.read("repo", ".", "model", choosing_model=True, model_ids=MODELS) == "10"
        finally:
            timeout.cancel()
            timeout.join()
        assert "model-01" in previews["1"] and "model-10" in previews["10"]


def test_ctrl_c_still_clears_model_input():
    with create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=Output(80))
        pipe.send_text("1\x0310\r")
        assert ui.read("repo", ".", "model", choosing_model=True, model_ids=MODELS) == "10"
