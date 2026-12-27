"""Exercise the real prompt after a resize, a command and changes of active context."""
import io

import pytest
from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output.vt100 import Vt100_Output
from prompt_toolkit.utils import get_cwidth

from anaconda_harness import console_ui, i18n, terminal


MODEL = "gpt-6.2-astra-modelo-longo"


@pytest.mark.parametrize("language", ("en", "pt"))
@pytest.mark.parametrize("repo", ["meu-repositorio", "\u5e97\u8217-loja-cafe\u0301"])
def test_plain_root_prompt_abbreviates_a_long_id_then_restores_it_on_resize(monkeypatch, language, repo):
    width = 34
    output = Vt100_Output(io.StringIO(), lambda: Size(rows=16, columns=width))
    with i18n.using(language), create_pipe_input() as source:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=source, output=output)
        monkeypatch.setattr(ui._session, "prompt", lambda **kwargs: "/help")
        assert ui.read(f"project/{repo}", ".", MODEL, effort=None) == "/help"
        narrow = None
        for width in (34, 80, 34):
            lines = "".join(text for _, text in ui._message()).splitlines()
            assert len(lines) == 2
            assert repo in lines[0] and "gpt-6" in lines[0]
            assert all(get_cwidth(line) <= width - 4 for line in lines)
            if width == 34:
                assert lines[0].endswith("\u2026") and MODEL not in lines[0]
                if narrow:
                    assert lines == narrow
                narrow = lines
            else:
                assert MODEL in lines[0] and "\u2026" not in lines[0]


@pytest.mark.parametrize("language", ("en", "pt"))
@pytest.mark.parametrize("skill,effort", [(None, "persistent"), ("code-review", None), ("code-review", "persistent")])
def test_active_pair_or_focus_keeps_its_extra_space(monkeypatch, language, skill, effort):
    output = Vt100_Output(io.StringIO(), lambda: Size(rows=16, columns=34))
    with i18n.using(language), create_pipe_input() as source:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=source, output=output)
        monkeypatch.setattr(ui._session, "prompt", lambda **kwargs: "")
        ui.read("meu-repositorio", ".", MODEL, effort=effort, skill=skill)
        lines = "".join(text for _, text in ui._message()).splitlines()
        assert all(get_cwidth(line) <= 30 for line in lines)
        assert "meu-repositorio" in lines[0] and MODEL in lines[1]
        if effort:
            assert lines[0].endswith(effort)
        if skill:
            assert skill in lines[2]


@pytest.mark.parametrize("scope,repo", [(".", "repository-long-enough-to-fill-the-first-line"), ("lib/checkout", "shop")])
def test_too_little_room_for_an_id_and_non_root_paths_keep_the_model(monkeypatch, scope, repo):
    output = Vt100_Output(io.StringIO(), lambda: Size(rows=16, columns=34))
    with i18n.using("en"), create_pipe_input() as source:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=source, output=output)
        monkeypatch.setattr(ui._session, "prompt", lambda **kwargs: "")
        ui.read(repo, scope, MODEL, effort=None)
        lines = "".join(text for _, text in ui._message()).splitlines()
        assert all(get_cwidth(line) <= 30 for line in lines)
        assert MODEL in lines[1]
        if scope != ".":
            assert scope in lines[0]
