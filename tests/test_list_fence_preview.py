"""Codex previews and numbered copies agree for fences opened in list items."""
from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from anaconda_harness import answer_ui, codex, live_code, terminal_chat, theme
from anaconda_harness.provenance import Reply


class Tape:
    """Record the visible preview before the next synthetic Codex event."""

    def __init__(self, events, waiting):
        self.events = events
        self.waiting = waiting
        self.before = []
        self.index = 0

    def readline(self, limit):
        if self.index == len(self.events):
            return b""
        self.before.append(list(self.waiting.frames[-1]) if self.waiting.frames else [])
        event = self.events[self.index]
        self.index += 1
        line = json.dumps(event).encode("utf-8") + b"\n"
        assert len(line) <= limit
        return line


def message(kind, text, status):
    return {"type": kind, "item": {"id": "message-1", "type": "agent_message",
                                    "phase": "final_answer", "status": status, "text": text}}


def stream_answer(partial, final):
    waiting = Mock(active=True, m=theme.Mode(rich=True, color=True, unicode=True, width=80))
    waiting.frames = []
    waiting.preview.side_effect = lambda parts: waiting.frames.append(list(parts))
    events = [
        {"type": "turn.started"},
        {"type": "item.started", "item": {"id": "message-1", "type": "agent_message",
                                            "phase": "final_answer", "status": "in_progress"}},
        message("item.updated", partial, "in_progress"),
        message("item.completed", final, "completed"),
        {"type": "turn.completed"},
    ]
    tape, reply = Tape(events, waiting), Reply()
    with live_code.showing(waiting) as preview:
        assert preview is not None
        assert codex._read_events(tape, reply, file_reply=True, preview=preview)
    assert reply.text == final
    return tape.before[3], tape.before[4], reply, waiting.m


def frame_lines(frame):
    return "".join(text for _, text in frame).splitlines()


def copy_blocks(monkeypatch, reply, count):
    copied = []
    monkeypatch.setattr(terminal_chat.clipboard, "copy", lambda text: copied.append(text) or True)
    for number in range(1, count + 1):
        terminal_chat.copy_answer(SimpleNamespace(last_answer=reply.text), str(number))
    return copied


@pytest.mark.parametrize(("marker", "fence", "ending"), [
    ("-", "```", "\n"),
    ("1.", "~~~", "\r\n"),
    ("12)", "```", "\n"),
])
@pytest.mark.parametrize("kind", ["python", "diff"])
def test_list_opening_streams_and_copies_the_right_numbered_block(monkeypatch, marker, fence, ending, kind):
    rows = (["def f():", "    return 1", "", "print(f())"] if kind == "python"
            else ["@@ -1 +1 @@", "-old", "+new"])
    indent = " " * (len(marker) + 1)
    lines = ["~~~go", "fmt.Println(1)", "~~~", marker + " " + fence + kind,
             *(indent + row for row in rows), indent + fence, "After list prose.", ""]
    partial = ending.join(lines)
    final = partial + ending.join(["~~~sh", "echo done", "~~~"])
    draft, completed, reply, mode = stream_answer(partial, final)

    label = "Python" if kind == "python" else "Diff"
    assert frame_lines(draft) == [
        f"Draft code  #2 · {label}", *(f"{number:>4}  {row}" for number, row in enumerate(rows, 1)),
    ]
    if kind == "diff":
        assert ("class:diff.hunk", "@@ -1 +1 @@") in draft
        assert ("class:diff.del", "-old") in draft and ("class:diff.add", "+new") in draft
    assert "After list prose." not in "\n".join(frame_lines(draft))
    assert frame_lines(completed) == ["Draft code  #3 · Shell", "   1  echo done"]

    expected = ["fmt.Println(1)\n", "\n".join(rows) + "\n", "echo done\n"]
    assert answer_ui.codes(reply.text) == expected
    assert copy_blocks(monkeypatch, reply, 3) == expected
    rendered = theme.render_text(answer_ui.answer_blocks(reply.text, mode, copy_command="/copy"), mode)
    assert all(rendered.count(f"/copy {number}") == 1 for number in (1, 2, 3))
    assert "After list prose." in rendered


@pytest.mark.parametrize("prose", ["-not-a-list ```python", "1234567890. ```python"])
def test_invalid_list_prefix_does_not_create_a_code_block(monkeypatch, prose):
    partial = "~~~go\nfmt.Println(1)\n~~~\n" + prose + "\nPlain prose.\n"
    final = partial + "~~~sh\necho done\n~~~"
    draft, completed, reply, _ = stream_answer(partial, final)

    assert frame_lines(draft) == ["Draft code  #1 · Go", "   1  fmt.Println(1)"]
    assert frame_lines(completed) == ["Draft code  #2 · Shell", "   1  echo done"]
    expected = ["fmt.Println(1)\n", "echo done\n"]
    assert answer_ui.codes(reply.text) == expected
    assert copy_blocks(monkeypatch, reply, 2) == expected


@pytest.mark.parametrize("marker", ["-", "+", "*", "1.", "23)", "123456789."])
@pytest.mark.parametrize("quote", ["", "> ", "> > "])
@pytest.mark.parametrize("color", [False, True])
def test_list_marker_language_and_source_survive_display_and_proposals(marker, quote, color):
    from anaconda_harness import apply_answer

    indent = " " * (len(marker) + 1)
    rows = ["def f():", "    return 1", "", "print(f())"]
    answer = "\n".join([
        quote + "src/demo.py:", quote + marker + " ~~~python",
        *(quote + indent + row for row in rows), quote + indent + "~~~", "Outside prose.",
    ])
    expected = "\n".join(rows) + "\n"
    assert answer_ui.codes(answer) == [expected]
    assert apply_answer._blocks(answer, complete=True) == [(".py", expected, "src/demo.py")]
    mode = theme.Mode(rich=True, color=color, unicode=True, width=80)
    output = theme.render_text(answer_ui.answer_blocks(answer, mode, copy_command="/copy"), mode)
    assert output.count("/copy 1") == 1 and "/copy 2" not in output
    assert output.count("Outside prose.") == output.count("return 1") == 1
    label = "•" if color and not marker[0].isdigit() else marker
    assert any(label + " " + ("python" if color else "~~~python") in line for line in output.splitlines()), output
    assert output.count("~~~") == (0 if color else 2)


@pytest.mark.parametrize("prefix,indent", [("  - ", "    "), ("1.  ", "    "), ("-\t", "\t")])
def test_numbered_copy_preserves_tabs_inside_code_and_literal_list_fences(prefix, indent):
    rows = ["def f():", "\treturn 1", "- ~~~python", "    ~~~"]
    answer = "\n".join([prefix + "~~~markdown", *(indent + row for row in rows), indent + "~~~"])
    assert answer_ui.codes(answer) == ["\n".join(rows) + "\n"]


def test_an_unclosed_list_fence_stops_before_the_next_item():
    from anaconda_harness import apply_answer

    answer = "- ~~~python\n  first = 1\n- ~~~python\n  second = 2\n  ~~~\nAfter."
    assert answer_ui.codes(answer) == ["first = 1\n", "second = 2\n"]
    assert apply_answer._blocks(answer, complete=True) == [(".py", "", ""), (".py", "second = 2\n", "")]


def test_unindented_prose_after_an_open_list_fence_is_never_copied():
    answer = "1. ~~~python\n   first = 1\n\nAn explanation.\n"
    assert answer_ui.codes(answer) == ["first = 1\n\n"]


@pytest.mark.parametrize("prefix", ["-     ", "2.     ", "a) ", "5: ", "6."])
def test_literal_or_malformed_marker_is_prose(prefix):
    answer = prefix + "~~~python\n  not a code block\n"
    assert answer_ui.codes(answer) == []


@pytest.mark.parametrize("color", [True, False])
@pytest.mark.parametrize("marker", ["12)", "123456789.", "  +"])
def test_code_rows_align_with_the_label_after_a_long_list_marker(marker, color):
    indent = " " * (len(marker) + 1)
    answer = "\n".join([marker + " ~~~python", indent + "def f():", indent + "    return 1", indent + "~~~"])
    mode = theme.Mode(rich=True, color=color, unicode=True, width=64)
    lines = theme.render_text(answer_ui.answer_blocks(answer, mode, copy_command="/copy"), mode).splitlines()
    title, = (line for line in lines if "python" in line)
    first, = (line for line in lines if "def f():" in line)
    last, = (line for line in lines if "return 1" in line)
    margin = title.index("python" if color else "~~~python")
    assert margin == 2 + len(indent)
    assert first.index("def f():") == margin and last.index("return 1") == margin + 4, lines
    if not color:
        assert lines[-1] == " " * margin + "~~~"


@pytest.mark.parametrize("marker", ["+", "9."])
def test_language_free_list_marker_is_visible_without_a_copy_command(marker):
    margin = " " * (len(marker) + 1)
    answer = f"{marker} ~~~\n{margin}text\n{margin}~~~"
    mode = theme.Mode(rich=True, color=True, unicode=True, width=64)
    lines = theme.render_text(answer_ui.answer_blocks(answer, mode), mode).splitlines()
    assert [line.strip() for line in lines] == ["•" if marker == "+" else marker, "text"]
