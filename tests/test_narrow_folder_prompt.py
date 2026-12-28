"""A narrow prompt can use its spare height to avoid clipping the active folder."""
from io import StringIO

import pytest
from prompt_toolkit.data_structures import Size
from prompt_toolkit.document import Document
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output.vt100 import Vt100_Output
from prompt_toolkit.utils import get_cwidth

from anaconda_harness import console_ui, i18n, terminal


@pytest.mark.parametrize("charset", ["ascii", "utf-8"])
@pytest.mark.parametrize("language", ["pt", "en"])
@pytest.mark.parametrize("repo", ["repo", "store", "service-api", "a" * 14])
def test_folder_model_and_level_survive_narrow_resizes_with_spare_rows(
        monkeypatch, charset, language, repo):
    cols, rows = 18, 24
    output = Vt100_Output(StringIO(), lambda: Size(rows=rows, columns=cols))
    monkeypatch.setattr(output, "encoding", lambda: charset)
    model = "gpt-6.3-astra"
    with i18n.using(language), create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=output)
        monkeypatch.setattr(ui._session, "prompt", lambda **kw: "")
        ui.read(repo, ".", model, effort="persistent")
        draft = ui._session.default_buffer
        draft.reset(Document("/helX", cursor_position=4))
        for rows in (24, 10, 9, 8, 7, 8, 9, 10, 24):
            for cols in (18, 19, 20, 22, 24, 27, 29, 30, 52, 18):
                lines = "".join(value for _, value in ui._message()).splitlines()
                header = "\n".join(lines[:-1])
                assert lines[-1].strip()
                assert len(lines) + 4 + int(rows >= 8) <= rows
                assert all(get_cwidth(line) <= cols - 4 for line in lines), (cols, lines)
                assert header.count("persistent") == 1
                assert header.count(model) == 1, (rows, cols, lines)
                if rows >= 9 or get_cwidth(repo) + 1 + len("persistent") <= cols - 4:
                    assert repo in lines[0], (rows, cols, lines)
                if charset == "ascii":
                    assert header.isascii()
                assert (draft.text, draft.cursor_position) == ("/helX", 4)


@pytest.mark.parametrize("repo", ["\u5e97\u8217", "e\u0301quipe", "\u6771\u4eac/ui-\u8ca9\u58f2"])
def test_a_complete_wide_or_combining_basename_needs_no_placeholder(monkeypatch, repo):
    output = Vt100_Output(StringIO(), lambda: Size(rows=12, columns=18))
    with i18n.using("pt"), create_pipe_input() as pipe:
        ui = console_ui._ConsoleUI(terminal.completion_commands(), input=pipe, output=output)
        monkeypatch.setattr(ui._session, "prompt", lambda **kw: "")
        ui.read(repo, ".", "gpt-6.3-astra", effort="persistent")
        lines = "".join(value for _, value in ui._message()).splitlines()
        assert repo.rsplit("/", 1)[-1] in lines[0]
        assert lines[1].strip() == "gpt-6.3-astra" and lines[2].strip() == "persistent"
        assert all(get_cwidth(line) <= 14 for line in lines)
