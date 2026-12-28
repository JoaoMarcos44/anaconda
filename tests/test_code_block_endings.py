"""Open code blocks preserve real lines across display, preview and copying."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from anaconda_harness import answer_ui, live_code, terminal_chat, theme


ROWS = ["```js", "x", "```"]


@pytest.fixture(params=[
    (ending, blanks, quote)
    for ending in ("\n", "\r\n")
    for blanks in (0, 1)
    for quote in ("", "> ")
])
def example(request):
    ending, blanks, quote = request.param
    lines = ["~~~go", "fmt.Println(1)", "~~~", quote + "````markdown",
             *(quote + row for row in ROWS), *([quote] * blanks)]
    return ending.join(lines) + ending, ROWS + [""] * blanks, quote


def preview_lines(text, *, complete):
    mode = theme.Mode(rich=True, color=False, unicode=True, width=80)
    preview = live_code.Preview(SimpleNamespace(m=mode), patch=False)
    parts = preview._parts(text, complete)
    assert parts is not None
    return "".join(value for _, value in parts).splitlines()


def expected_preview(rows):
    return ["Draft code  #2 · Markdown", *(f"{number:>4}  {row}" for number, row in enumerate(rows, 1))]


def test_open_block_rows_preserve_only_real_lines(example):
    answer, rows, _ = example
    blocks = [part for part in answer_ui.sections(answer) if isinstance(part, answer_ui.CodeBlock)]
    assert len(blocks) == 2 and blocks[0].text == "fmt.Println(1)\n"
    assert blocks[1].rows == rows and not blocks[1].closing
    assert answer_ui.codes(answer) == ["fmt.Println(1)\n", "\n".join(rows) + "\n"]


def test_complete_answer_displays_only_the_real_code_rows(example):
    answer, rows, quote = example
    mode = theme.Mode(rich=True, color=True, unicode=True, width=80)
    blocks = answer_ui.answer_blocks(answer, mode, copy_command="/copy")
    prefix = "  │   " if quote else "    "
    assert [block.text for block in blocks if isinstance(block, theme.Line)] == [
        "    fmt.Println(1)", *(prefix + row for row in rows),
    ]
    assert len(blocks) == len(rows) + 3


def test_copy_of_open_block_has_no_extra_newline(example, monkeypatch):
    answer, rows, _ = example
    copied = []
    monkeypatch.setattr(terminal_chat.clipboard, "copy", lambda text: copied.append(text) or True)
    terminal_chat.copy_answer(SimpleNamespace(last_answer=answer), "2")
    assert copied == ["\n".join(rows) + "\n"]


def test_partial_preview_keeps_every_complete_row_including_empty_rows(example):
    answer, rows, _ = example
    assert preview_lines(answer, complete=False) == expected_preview(rows)


def test_complete_preview_keeps_only_real_rows(example):
    answer, rows, _ = example
    assert preview_lines(answer, complete=True) == expected_preview(rows)


def test_a_closed_outer_fence_preserves_the_same_rows(example):
    answer, rows, quote = example
    answer += quote + "````"
    blocks = [part for part in answer_ui.sections(answer) if isinstance(part, answer_ui.CodeBlock)]
    assert blocks[1].closing == "````" and blocks[1].rows == rows
    assert answer_ui.codes(answer)[1] == "\n".join(rows) + "\n"
    assert preview_lines(answer, complete=True) == expected_preview(rows)


@pytest.mark.parametrize("ending", ["\n", "\r\n"])
@pytest.mark.parametrize("body", ["", "\n", "\n\n", "\t\n"])
def test_open_fence_without_visible_code_keeps_exact_blank_rows(ending, body):
    answer = ("```python\n" + body).replace("\n", ending)
    assert answer_ui.codes(answer) == [body]
    preview = live_code.Preview(SimpleNamespace(m=theme.Mode(rich=True, color=False, unicode=True, width=80)), patch=False)
    assert preview._parts(answer, True) == preview._parts(answer, False) == []


def test_only_closed_blocks_are_eligible_for_application():
    from anaconda_harness import apply_answer

    answer = "```python\nx = 1\n```\n```python\ny = 2\n"
    assert answer_ui.codes(answer) == ["x = 1\n", "y = 2\n"]
    assert apply_answer._blocks(answer, complete=True) == [(".py", "x = 1\n", ""), (".py", "", "")]
    assert apply_answer._blocks(answer + "```\n", complete=True)[1] == (".py", "y = 2\n", "")


@pytest.mark.parametrize("ending", ["\n", "\r\n"])
def test_a_final_line_without_lf_is_complete_only_for_the_final_answer(ending):
    answer = ending.join(["~~~go", "fmt.Println(1)", "~~~", "````markdown",
                          *ROWS, "unfinished"])
    assert answer_ui.codes(answer)[1] == "\n".join([*ROWS, "unfinished"]) + "\n"
    assert preview_lines(answer, complete=True) == expected_preview([*ROWS, "unfinished"])
    assert preview_lines(answer, complete=False) == expected_preview(ROWS)
