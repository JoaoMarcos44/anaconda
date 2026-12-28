"""Use the available rows on short terminals without hiding the input or the frame."""
from io import StringIO

import pytest
from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output.vt100 import Vt100_Output
from prompt_toolkit.utils import get_cwidth

from anaconda_harness import console_ui, i18n, motion, terminal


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
            if rows >= 8:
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
