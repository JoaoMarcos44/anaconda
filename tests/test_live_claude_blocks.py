"""Public Claude text blocks share one live Markdown answer."""
from __future__ import annotations

import itertools
import json
from types import SimpleNamespace

import pytest

from anaconda_harness import answer_ui, claude_code, live_code, prompt_privacy, terminal_chat, theme
from anaconda_harness.provenance import Reply


MODEL = "example-1"
THINKING = "synthetic-thinking-not-public"
REDACTED = "synthetic-redacted-not-public"


class Waiting:
    active = True
    m = theme.Mode(rich=True, color=True, unicode=True, width=80)

    def __init__(self):
        self.frames = []
        self.pending = None

    def preview(self, parts):
        self.frames.append(list(parts))
        self.pending = None

    def defer_preview(self, callback):
        self.pending = callback


class Tape:
    """Snapshot the visible frame before each synthetic event is delivered."""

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


@pytest.fixture
def waiting(monkeypatch):
    clock = itertools.count(1)
    monkeypatch.setattr(live_code, "time", SimpleNamespace(monotonic=lambda: next(clock)))
    return Waiting()


def part(kind, index=None, **data):
    event = {"type": kind, **data}
    if index is not None:
        event["index"] = index
    return {"type": "stream_event", "event": event}


def start_message():
    return part("message_start", message={"role": "assistant", "model": MODEL})


def text_block(index, text):
    return [
        part("content_block_start", index, content_block={"type": "text", "text": ""}),
        part("content_block_delta", index, delta={"type": "text_delta", "text": text}),
        part("content_block_stop", index),
    ]


def hidden_blocks():
    return [
        part("content_block_start", 1, content_block={"type": "thinking", "thinking": ""}),
        part("content_block_delta", 1, delta={"type": "thinking_delta", "thinking": THINKING}),
        part("content_block_stop", 1),
        part("content_block_start", 2, content_block={"type": "redacted_thinking", "data": REDACTED}),
        part("content_block_stop", 2),
    ]


def assistant(content):
    return {"type": "assistant", "message": {"model": MODEL, "content": content}}


def result(text):
    return {"type": "result", "subtype": "success", "is_error": False, "num_turns": 1,
            "stop_reason": "end_turn", "result": text, "modelUsage": {MODEL: {}}}


def events_for_blocks(first, second=None):
    content = [{"type": "text", "text": first}, {"type": "thinking", "thinking": THINKING},
               {"type": "redacted_thinking", "data": REDACTED}]
    events = [start_message(), *text_block(0, first), *hidden_blocks()]
    if second is not None:
        events += text_block(3, second)
        content.append({"type": "text", "text": second})
    text = first + (second or "")
    return [*events, part("message_stop"), assistant(content), result(text)]


def run(events, waiting, *, retries=0, patch=False):
    tape, reply = Tape(events, waiting), Reply()
    with live_code.showing(waiting, patch=patch) as preview:
        assert preview is not None
        claude_code._read_events(tape, MODEL, reply, retries=retries, preview=preview)
    return tape, reply


def before(tape, kind):
    position = next(i for i, event in enumerate(tape.events) if event["type"] == kind)
    return tape.before[position]


def frame_text(frame):
    return "".join(text for _, text in frame)


def assert_frame(frame, heading, rows):
    assert frame_text(frame).splitlines() == [
        heading, *(f"{number:>4}  {row}" for number, row in enumerate(rows, 1)),
    ]


def assert_hidden(waiting):
    text = "".join(frame_text(frame) for frame in waiting.frames)
    assert THINKING not in text and REDACTED not in text
    assert "thinking_delta" not in text and "stream_event" not in text


def assert_copy(monkeypatch, reply, number, expected):
    copied = []
    monkeypatch.setattr(terminal_chat.clipboard, "copy", lambda text: copied.append(text) or True)
    terminal_chat.copy_answer(SimpleNamespace(last_answer=reply.text), str(number))
    assert copied == [expected]


def test_two_streamed_text_blocks_keep_the_final_copy_number_and_diff_styles(waiting, monkeypatch):
    first = "~~~python\nprint(1)\n~~~\n"
    second = "~~~diff\n-old\n+new\n~~~\n"
    tape, reply = run(events_for_blocks(first, second), waiting)

    assert reply.text == first + second
    assert answer_ui.codes(reply.text) == ["print(1)\n", "-old\n+new\n"]
    assert_copy(monkeypatch, reply, 2, "-old\n+new\n")
    assert_hidden(waiting)
    for frame in (before(tape, "assistant"), before(tape, "result"), waiting.frames[-1]):
        assert_frame(frame, "Draft code  #2 · Diff", ["-old", "+new"])
        assert ("class:diff.del", "-old") in frame
        assert ("class:diff.add", "+new") in frame


def test_a_code_fence_split_between_text_blocks_remains_one_python_block(waiting, monkeypatch):
    first, second = "~~~python\nprint(1)\n", "print(2)\n~~~\n"
    tape, reply = run(events_for_blocks(first, second), waiting)

    assert reply.text == first + second
    assert answer_ui.codes(reply.text) == ["print(1)\nprint(2)\n"]
    assert_copy(monkeypatch, reply, 1, "print(1)\nprint(2)\n")
    assert_hidden(waiting)
    for frame in (before(tape, "assistant"), before(tape, "result"), waiting.frames[-1]):
        assert_frame(frame, "Draft code  #1 · Python", ["print(1)", "print(2)"])


def test_one_text_block_keeps_its_number_and_excludes_nonpublic_blocks(waiting, monkeypatch):
    text = "~~~python\nprint(1)\n~~~\n~~~diff\n-old\n+new\n~~~\n"
    tape, reply = run(events_for_blocks(text), waiting)

    assert reply.text == text
    assert_copy(monkeypatch, reply, 2, "-old\n+new\n")
    assert_hidden(waiting)
    for frame in (before(tape, "assistant"), before(tape, "result"), waiting.frames[-1]):
        assert_frame(frame, "Draft code  #2 · Diff", ["-old", "+new"])


@pytest.mark.parametrize("restart", ["new-message", "retry"])
def test_a_new_message_or_retry_discards_the_previous_text(waiting, monkeypatch, restart):
    old = "~~~python\nprint(1)\n~~~\n"
    new = "~~~go\nfunc main() {}\n~~~\n"
    prefix = [start_message(), *text_block(0, old), part("message_stop")]
    if restart == "retry":
        prefix.append({"type": "system", "subtype": "api_retry"})
    second_start = len(prefix) + 1
    events = [*prefix, start_message(), *text_block(0, new), part("message_stop"),
              assistant([{"type": "text", "text": new}]), result(new)]
    tape, reply = run(events, waiting, retries=1)

    assert "print(1)" not in frame_text(tape.before[second_start])
    assert reply.text == new
    assert_copy(monkeypatch, reply, 1, "func main() {}\n")
    for frame in (before(tape, "assistant"), before(tape, "result"), waiting.frames[-1]):
        assert_frame(frame, "Draft code  #1 · Go", ["func main() {}"])


def test_initial_block_text_and_deltas_share_a_fence(waiting):
    first, second = "~~~python\nprint(", "42)\n~~~\n"
    events = [start_message(), *text_block(0, first),
              part("content_block_start", 1, content_block={"type": "text", "text": second}),
              part("content_block_stop", 1), part("message_stop"),
              assistant([{"type": "text", "text": first}, {"type": "text", "text": second}]),
              result(first + second)]
    tape, reply = run(events, waiting)
    assert_frame(before(tape, "assistant"), "Draft code  #1 · Python", ["print(42)"])
    assert answer_ui.codes(reply.text) == ["print(42)\n"]


@pytest.mark.parametrize("chunk", ["x", "界"])
def test_an_oversized_message_cannot_resume_its_preview_at_a_later_block(waiting, chunk):
    line = chunk * (live_code.MAX_REPLY_BYTES // len(chunk.encode("utf-8")) + 1)
    events = [start_message(), *text_block(0, line), *text_block(1, "~~~python\nprint(42)\n~~~\n"),
              part("message_stop"), assistant([{"type": "text", "text": "No code."}]), result("No code.")]
    _, reply = run(events, waiting)
    assert reply.text == "No code." and not any(waiting.frames)


def text_delta(index, text):
    return part("content_block_delta", index, delta={"type": "text_delta", "text": text})


@pytest.mark.parametrize("split", [False, True], ids=["same-delta", "split-deltas"])
def test_patch_json_newline_updates_preview_before_assistant_and_result(waiting, split):
    diff = ("diff --git a/cart.py b/cart.py\n--- a/cart.py\n+++ b/cart.py\n"
            "@@ -1,2 +1,2 @@\n def total(items):\n-    return 0\n+    return sum(items)\n")
    response = json.dumps({"justificativa": "Total the items.", "arquivos_tocados": ["cart.py"],
                           "testes_novos": [], "riscos": [], "patch": diff})
    position = response.rfind(r"\n")
    assert position >= 0
    events = [start_message(),
              part("content_block_start", 0, content_block={"type": "text", "text": ""}),
              text_delta(0, response[:position])]
    before_separator = len(events)
    if split:
        events += [text_delta(0, "\\"), text_delta(0, "n")]
    else:
        events.append(text_delta(0, r"\n"))
    after_separator = len(events)
    events += [text_delta(0, response[position + 2:]), part("content_block_stop", 0),
               part("message_stop"), assistant([{"type": "text", "text": response}]), result(response)]
    tape, reply = run(events, waiting, patch=True)

    assert reply.text == response
    previous = frame_text(tape.before[before_separator])
    assert "-    return 0" in previous and "+    return sum(items)" not in previous
    if split:
        assert "+    return sum(items)" not in frame_text(tape.before[before_separator + 1])
    for frame in (tape.before[after_separator], before(tape, "assistant"), before(tape, "result")):
        text = frame_text(frame)
        assert "cart.py" in text and "+1 -1" in text
        assert "-    return 0" in text and "+    return sum(items)" in text
        assert ("class:diff.add", "+    return sum(items)") in frame


def test_literal_backslash_n_does_not_complete_a_partial_json_diff_line(waiting):
    diff = ("diff --git a/cart.py b/cart.py\n--- a/cart.py\n+++ b/cart.py\n"
            "@@ -1,2 +1,2 @@\n def total(items):\n-    return 0\n"
            "+    return sum(items)  # \\n still writing\n")
    response = json.dumps({"justificativa": "Total the items.", "arquivos_tocados": ["cart.py"],
                           "testes_novos": [], "riscos": [], "patch": diff})
    prefix, separator, _ = response.partition(" still writing")
    assert separator
    events = [start_message(), *text_block(0, prefix), part("message_stop"),
              assistant([{"type": "text", "text": response}]), result(response)]
    tape, reply = run(events, waiting, patch=True)

    assert reply.text == response
    partial = frame_text(before(tape, "assistant"))
    assert "-    return 0" in partial and "+    return sum(items)" not in partial
    assert r"+    return sum(items)  # \n still writing" in frame_text(before(tape, "result"))


@pytest.mark.parametrize("restart", ["new-message", "retry"])
@pytest.mark.parametrize("chunk", ["x", "界"])
def test_preview_recovers_after_oversized_message_and_new_message(waiting, restart, chunk):
    oversized = chunk * (live_code.MAX_REPLY_BYTES // len(chunk.encode("utf-8")) + 1)
    rejected = "~~~python\nprint(666)\n~~~\n"
    accepted = "~~~python\nprint(42)\n~~~\n"
    prefix = [start_message(), *text_block(0, oversized), *text_block(1, rejected), part("message_stop")]
    if restart == "retry":
        prefix.append({"type": "system", "subtype": "api_retry"})
    second_start = len(prefix)
    events = [*prefix, start_message(), *text_block(0, accepted), part("message_stop"),
              assistant([{"type": "text", "text": accepted}]), result(accepted)]
    tape, reply = run(events, waiting, retries=1)

    assert reply.text == accepted
    assert not any("666" in frame_text(frame) for frame in waiting.frames)
    assert not any("666" in frame_text(frame) for frame in tape.before[:second_start])
    for frame in (before(tape, "assistant"), before(tape, "result")):
        assert_frame(frame, "Draft code  #1 · Python", ["print(42)"])


def test_hidden_fences_and_delta_after_message_stop_never_become_preview(waiting):
    first = "~~~python\nprint(1)\n~~~\n"
    second = "~~~diff\n-old\n+new\n~~~\n"
    thinking = "~~~python\nprint(9001)\n~~~\n"
    redacted = "~~~python\nprint(9002)\n~~~\n"
    rogue = "~~~python\nprint(9003)\n~~~\n"
    events = [
        start_message(), *text_block(0, first),
        part("content_block_start", 1, content_block={"type": "thinking", "thinking": ""}),
        part("content_block_delta", 1, delta={"type": "thinking_delta", "thinking": thinking}),
        part("content_block_stop", 1),
        part("content_block_start", 2, content_block={"type": "redacted_thinking", "data": redacted}),
        part("content_block_stop", 2), *text_block(3, second), part("message_stop"),
    ]
    rogue_position = len(events)
    events += [
        text_delta(3, rogue), *text_block(4, rogue),
        assistant([{"type": "text", "text": first}, {"type": "thinking", "thinking": thinking},
                   {"type": "redacted_thinking", "data": redacted}, {"type": "text", "text": second}]),
        result(first + second),
    ]
    tape, reply = run(events, waiting)

    assert reply.text == first + second
    assert tape.before[rogue_position] == before(tape, "assistant")
    assert all(marker not in "".join(frame_text(frame) for frame in waiting.frames)
               for marker in ("9001", "9002", "9003"))
    for frame in (before(tape, "assistant"), before(tape, "result")):
        assert_frame(frame, "Draft code  #2 · Diff", ["-old", "+new"])


@pytest.mark.parametrize("extra", ["", "x"], ids=["exact-budget", "over-budget"])
def test_the_byte_limit_covers_all_blocks_of_one_message(waiting, monkeypatch, extra):
    first = "Résumé 界\n"
    second = "~~~python\nprint(43)\n~~~\n"
    limit = len((first + second).encode("utf-8"))
    monkeypatch.setattr(claude_code, "MAX_REPLY_BYTES", limit)
    # Keep the fence at the start of a line even on the oversized path.
    part_one = extra + first
    assert answer_ui.codes(part_one + second) == ["print(43)\n"]
    assert len(part_one + second) < limit
    events = [start_message(), *text_block(0, part_one), *text_block(1, second),
              part("message_stop"), result("No changes.")]
    tape, reply = run(events, waiting)
    assert reply.text == "No changes."
    if extra:
        assert not any(waiting.frames)
    else:
        assert_frame(before(tape, "result"), "Draft code  #1 · Python", ["print(43)"])
    assert not waiting.frames[-1]


@pytest.mark.parametrize("resolved", ["none", "retry", "assistant"])
def test_a_new_draft_alone_cannot_confirm_divergent_final_text(waiting, resolved):
    from anaconda_harness.review import ProviderError

    old = "~~~python\nprint(10)\n~~~\n"
    new = "~~~python\nprint(20)\n~~~\n"
    events = [assistant([{"type": "text", "text": old}])]
    if resolved == "retry":
        events.append({"type": "system", "subtype": "api_retry"})
    events += [start_message(), *text_block(0, new), part("message_stop")]
    if resolved == "assistant":
        events.append(assistant([{"type": "text", "text": new}]))
    events.append(result(new) | {"modelUsage": {}})
    if resolved == "none":
        with pytest.raises(ProviderError) as error:
            run(events, waiting)
        assert error.value.kind == "integrity_mismatch"
        return
    _, reply = run(events, waiting, retries=1)
    assert reply.text == new
    assert reply.execution["reported_model"] == (MODEL if resolved == "assistant" else None)


def test_private_turn_does_not_create_a_preview(waiting):
    text = "~~~python\nprint(1)\n~~~\n"
    tape = Tape([assistant([{"type": "text", "text": text}]), result(text)], waiting)
    reply = Reply()
    with prompt_privacy.private_turn(), live_code.showing(waiting) as preview:
        assert preview is None and live_code.current() is None
        claude_code._read_events(tape, MODEL, reply, preview=preview)
    assert reply.text == text and waiting.frames == []
