"""Use the available rows on short terminals without hiding the input or the frame."""
from io import StringIO

import pytest
from prompt_toolkit.data_structures import Size
from prompt_toolkit.document import Document
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output.vt100 import Vt100_Output
from prompt_toolkit.utils import get_cwidth

from anaconda_harness import console_ui, i18n, motion, terminal, theme


@pytest.mark.parametrize("lang", ["pt", "en"])
@pytest.mark.parametrize("columns", [23, 24, 30, 40])
@pytest.mark.parametrize("repo,scope", [("work", "."), ("shop", "components/forms/" * 4)])
@pytest.mark.parametrize("skill", ["code-review", "responsible-disclosure"])
def test_model_pair_and_skill_survive_short_resizes_when_they_fit(monkeypatch, lang, columns, repo, scope, skill):
    rows = 12
    output = Vt100_Output(StringIO(), lambda: Size(rows=rows, columns=columns))
    model, effort = "gpt-6.3-astra", "persistent"
    with i18n.using(lang), create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=output)
        monkeypatch.setattr(ui._session, "prompt", lambda **kw: "/help")
        monkeypatch.setattr(motion, "intro_allowed", lambda _: False)
        drawn = []
        monkeypatch.setattr(ui, "_print", lambda parts, **kw: drawn.extend(parts))
        session = dict(effort=effort, skill=skill)
        assert ui.read(repo, scope, model, **session) == "/help"
        initial = None
        for rows in (12, 11, 10, 9, 8, 7, 12):
            drawn.clear()
            ui.welcome(repo, scope, model, **session)
            intro = "".join(value for _, value in drawn).strip().splitlines()
            lines = "".join(value for _, value in ui._message()).splitlines()
            assert len(intro) + len(lines) + 4 <= rows
            assert all(get_cwidth(line) <= columns for line in intro)
            assert all(get_cwidth(line) <= columns - 4 for line in lines)
            assert len(lines) >= 2 and lines[-1].strip()
            header = "\n".join(lines[:-1])
            assert header.count(model) == 1 and header.count(effort) == 1
            if rows >= 10 or (rows == 9 and skill == "code-review"):
                assert "".join(header.split()).count(skill) == 1
            if rows == 12:
                if initial is not None:
                    assert lines == initial
                initial = lines


@pytest.mark.parametrize("rows", [8, 9, 10, 11])
def test_no_level_is_invented_for_an_unpaired_id_on_a_short_terminal(rows, monkeypatch):
    output = Vt100_Output(StringIO(), lambda: Size(rows=rows, columns=23))
    with i18n.using("en"), create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=output)
        monkeypatch.setattr(ui._session, "prompt", lambda **kw: "")
        ui.read("library", "src/orders", "claude-sonnet-4-6", skill="code-review", effort=None)
        lines = "".join(value for _, value in ui._message()).splitlines()
        assert "claude-sonnet-4-6" in lines[1]
        assert all(get_cwidth(line) <= 19 for line in lines)
        assert len(lines) + 5 <= rows
        if rows >= 9:
            assert "code-review" in lines[2]


@pytest.mark.parametrize("lang", ["pt", "en"])
@pytest.mark.parametrize("repo,scope,columns,skill", [
    ("work", ".", 38, "responsible-disclosure"),  # model fits the first row
    ("store", ".", 39, "code-review"),  # Windows reserves the last column of a 40-cell console
    ("\u5e97\u8217-cafe\u0301", ".", 40, "code-review"),
    ("shipping-repository-name", ".", 52, "code-review"),  # model on its own
    ("shop", "engineering/ui/" * 5, 48, "code-review"),  # /skill fits exactly after the pair
    ("shop", "engineering/ui/" * 5, 65, "responsible-disclosure"),
])
def test_short_resizes_keep_a_complete_focus_without_moving_the_editor(monkeypatch, lang, repo, scope, columns, skill):
    rows = 8
    output = Vt100_Output(StringIO(), lambda: Size(rows=rows, columns=columns))
    with i18n.using(lang), create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=output)
        monkeypatch.setattr(ui._session, "prompt", lambda **kw: "/help")
        assert ui.read(repo, scope, "gpt-6.3-astra", effort="persistent", skill=skill) == "/help"
        draft = ui._session.default_buffer
        draft.reset(Document("quest\u00e3o local", cursor_position=3))
        previous = None
        for rows in (8, 7, 8, 12, 7):
            lines = "".join(text for _, text in ui._message()).splitlines()
            assert len(lines) + 4 + int(rows >= 8) <= rows
            assert lines[-1].strip()
            assert all(get_cwidth(line) <= columns - 4 for line in lines)
            label = "\n".join(lines[:-1])
            for value in (repo, "gpt-6.3-astra", "persistent", skill):
                assert label.count(value) == 1
            assert (draft.text, draft.cursor_position) == ("quest\u00e3o local", 3)
            if rows <= 8:
                if previous:
                    assert lines[:-1] == previous
                previous = lines[:-1]


@pytest.mark.parametrize("columns,visible", [(47, False), (48, True), (49, True)])
def test_inline_focus_keeps_its_slash_and_never_clips_the_pair(monkeypatch, columns, visible):
    output = Vt100_Output(StringIO(), lambda: Size(rows=8, columns=columns))
    with i18n.using("en"), create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=output)
        monkeypatch.setattr(ui._session, "prompt", lambda **kw: "")
        ui.read("shop", "engineering/ui/" * 5, "gpt-6.3-astra", effort="persistent", skill="code-review")
        first, second, draft = "".join(value for _, value in ui._message()).splitlines()
        assert first.endswith("engineering/ui/")
        assert all(text in second for text in ("gpt-6.3-astra", "persistent"))
        assert second.endswith("/code-review" if visible else "persistent")
        assert all(get_cwidth(line) <= columns - 4 for line in (first, second, draft))


@pytest.mark.parametrize("repo,scope,columns,expected", [
    ("store", ".", 22, "store persistent"),
    ("store", ".", 23, "store persistent"),
    ("store", ".", 24, "store · persistent"),
    ("店名e\u0301", ".", 22, "店名e\u0301 persistent"),
    ("app", "ui", 25, "app · ui persistent"),
    ("app", "ui", 27, "app · ui · persistent"),
    ("store", ".", 21, "store persistent"),
    ("store", ".", 20, "store persistent"),
    ("store", ".", 19, "…ore persistent"),
    ("店舗店", ".", 19, "…店 persistent"),
])
def test_smallest_two_line_header_keeps_folder_and_level_together(monkeypatch, repo, scope, columns, expected):
    rows = 7
    output = Vt100_Output(StringIO(), lambda: Size(rows=rows, columns=columns))
    with i18n.using("en"), create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=output)
        monkeypatch.setattr(ui._session, "prompt", lambda **kw: "")
        drawn = []
        monkeypatch.setattr(ui, "_print", lambda parts, **kw: drawn.extend(parts))
        args = (repo, scope, "gpt-6.3-astra")
        ui.read(*args, effort="persistent")
        draft = ui._session.default_buffer
        draft.reset(Document("/helX", cursor_position=4))
        for rows in (7, 8, 7):
            drawn.clear()
            ui.welcome(*args, effort="persistent")
            intro = "".join(value for _, value in drawn).strip()
            if rows == 7:
                assert not drawn
            else:
                assert "ANACONDA" in intro
            lines = "".join(text for _, text in ui._message()).splitlines()
            first, second, prompt = lines
            assert first.endswith(expected)
            assert second.strip() == "gpt-6.3-astra"
            assert prompt.strip() and all(get_cwidth(line) <= columns - 4 for line in lines)
            assert (draft.text, draft.cursor_position) == ("/helX", 4)


@pytest.mark.parametrize("columns", [23, 24, 25, 26, 27, 28, 29])
@pytest.mark.parametrize("effort", ["high", "persistent"])
def test_splitting_the_model_keeps_both_ends_of_the_authorized_path(monkeypatch, columns, effort):
    rows = 7
    output = Vt100_Output(StringIO(), lambda: Size(rows=rows, columns=columns))
    with i18n.using("en"), create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=output)
        monkeypatch.setattr(ui._session, "prompt", lambda **kw: "")
        ui.read("shop", "engineering/ui/" * 5, "gpt-6.3-astra", effort=effort, skill="code-review")
        for rows in (7, 8, 12, 7):
            lines = "".join(text for _, text in ui._message()).splitlines()
            header = "\n".join(lines[:-1])
            for value in ("shop", "…", "ui/", "gpt-6.3-astra", effort):
                assert header.count(value) == 1
            assert len(lines) + 4 <= rows and all(get_cwidth(line) <= columns - 4 for line in lines)
            if rows == 12:
                assert "code-review" in header


@pytest.mark.parametrize("repo, rows, newlines", [
    ("shop", 11, 2),  # a compact model leaves the usual gap
    ("shop", 10, 1),
    ("repository-with-a-long-name", 11, 1),  # two full context rows
    ("repository-with-a-long-name", 10, 0),
])
def test_notice_can_use_the_gap_after_the_title(monkeypatch, repo, rows, newlines):
    output = Vt100_Output(StringIO(), lambda: Size(rows=rows, columns=24))
    mode = theme.Mode(rich=True, width=23)
    monkeypatch.setattr(theme, "mode", lambda *_: mode)
    with i18n.using("en"), create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=output)
        monkeypatch.setattr(ui._session, "prompt", lambda **kw: "")
        drawn = []
        monkeypatch.setattr(ui, "_print", lambda parts, end="\n": drawn.append("".join(v for _, v in parts) + end))
        warning = "This repository has no commits. Create an initial commit before inspecting sources."
        notices = [terminal.Note(warning, "warn")]
        args = (repo, ".", "gpt-6.3-astra")
        ui.welcome(*args, notices=notices)
        ui.read(*args)
        title = "".join(drawn)
        assert title.count("ANACONDA") == (1 if newlines else 0)
        assert title.count("\n") == newlines
        notice = theme.render_text(notices, mode)
        assert " ".join(notice.split()).endswith(warning)
        prompt = "".join(text for _, text in ui._message()).splitlines()
        assert len((title + notice).splitlines()) + len(prompt) + 3 <= rows
