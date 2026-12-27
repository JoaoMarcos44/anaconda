"""Only user-facing code may reach the transient TUI, before the final review."""
from contextlib import nullcontext
from io import BytesIO
import json
import sys
from unittest.mock import Mock

import pytest

from anaconda_harness import claude_code, codex, implementation, patch_ui, prompt_privacy, terminal, theme
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.provenance import Reply
from anaconda_harness.review import ProviderError


MODEL = "example-1"
DIFF = ("diff --git a/cart.py b/cart.py\n--- a/cart.py\n+++ b/cart.py\n"
        "@@ -1,2 +1,2 @@\n def total(items):\n-    return 0\n+    return sum(items)\n")
HEADER = {"justificativa": "Total the items.", "arquivos_tocados": ["cart.py"], "testes_novos": [], "riscos": []}


def event(text, kind="item.completed", **item):
    return {"type": kind, "item": {"type": "agent_message", "text": text, **item}}


def stream(*events):
    return BytesIO(b"".join(json.dumps(event).encode() + b"\n" for event in events))


@pytest.fixture
def waiting():
    output = Mock(active=True, m=theme.Mode(rich=True, color=False, width=80))
    output.frames = []
    output.preview.side_effect = lambda parts: output.frames.append("".join(t for _, t in parts))
    return output


def test_codex_partial_patch_is_visible_before_turn_completed(waiting):
    from anaconda_harness import live_code

    text = json.dumps({**HEADER, "patch": DIFF})
    partial = text[:text.index("+    return")] + "+    ret"
    events = stream(event(partial, "item.updated", status="in_progress"), event(text, phase="final_answer"),
                    {"type": "turn.completed", "usage": {"input_tokens": 10}})
    seen = []

    class Observe:
        def readline(self, size):
            seen.append(list(waiting.frames))
            return events.readline(size)

    reply = Reply()
    with live_code.showing(waiting, patch=True):
        assert codex._read_events(Observe(), reply, preview=live_code.current())
    assert live_code.current() is None and reply.text == "" and reply.usage == {"input_tokens": 10}
    assert "cart.py" in seen[1][-1] and "-    return 0" in seen[1][-1] and "+    ret" not in seen[1][-1]
    assert "Draft" in seen[2][-1] and "+    return sum(items)" in seen[2][-1]
    assert all("justificativa" not in text and "Total the items" not in text for text in waiting.frames)
    assert "diff --git" not in seen[2][-1] and "@@" not in seen[2][-1]
    assert "+1 -1" in seen[2][-1] and "def total(items)" in seen[2][-1]


def test_preview_replaces_source_only_when_code_arrives_and_clears_stale_code(waiting):
    from anaconda_harness import live_code

    with live_code.showing(waiting, patch=True, source=("cart.py", ((2, "return 0"),))) as preview:
        partial = json.dumps(HEADER) + "\n<<<PATCH\n"
        preview.update(partial, complete=False)
        assert "Current code" in waiting.frames[-1] and "return 0" in waiting.frames[-1]
        preview.update(partial + DIFF + "PATCH>>>")
        assert "Draft" in waiting.frames[-1]
        preview.update("x" * (live_code.MAX_REPLY_BYTES + 1))
        assert waiting.frames[-1] == ""
        preview.update(partial + DIFF + "PATCH>>>")
        assert "Draft" in waiting.frames[-1]
        preview.update("invalid")
        assert waiting.frames[-1] == ""
    preview.update(partial + DIFF + "PATCH>>>")
    assert waiting.frames[-1] == ""


@pytest.mark.parametrize("wire", ["json", "block"])
@pytest.mark.parametrize("source", [None, ("cart.py", ((2, "return initial_value"),))], ids=["empty", "source"])
@pytest.mark.parametrize("delayed", [False, True], ids=["immediate", "queued"])
def test_replaced_patch_loses_old_lines_while_the_new_snapshot_is_incomplete(monkeypatch, wire, source, delayed):
    from types import SimpleNamespace
    from anaconda_harness import live_code
    from tests.test_waiting_preview import Screen, waiting

    def partial(diff, path="cart.py"):
        header = {**HEADER, "arquivos_tocados": [path]}
        if wire == "block":
            return json.dumps(header) + "\n<<<PATCH\n" + diff
        return json.dumps({**header, "patch": diff})[:-2]

    clock = 1.0
    monkeypatch.setattr(live_code, "time", SimpleNamespace(monotonic=lambda: clock))
    screen = Screen(columns=62)
    with waiting(screen) as progress, live_code.showing(progress, patch=True, source=source) as preview:
        def show(text):
            nonlocal clock
            clock += 0.01 if delayed else 1
            preview.update(text, complete=False)
            progress.tick()
            return "\n".join(screen.visible())

        assert "return sum(items)" in show(partial(DIFF))
        reset = show(partial(""))
        assert "return sum(items)" not in reset and "Draft" not in reset
        assert ("return initial_value" in reset) == bool(source)
        assert "return sum(items)" in show(partial(DIFF))
        same = show(partial(DIFF.partition("@@")[0]))
        assert "return sum(items)" not in same and ("return initial_value" in same) == bool(source)
        assert "return sum(items)" in show(partial(DIFF))
        other = DIFF.replace("cart.py", "tax.py")
        replaced = show(partial(other.partition("@@")[0], "tax.py"))
        assert "Draft" in replaced and "tax.py" in replaced
        assert all(word not in replaced for word in ("cart.py", "return", "Total the items", "---", "+++"))
        assert "return new_total" in show(partial(other.replace("sum(items)", "new_total"), "tax.py"))
    assert not screen.visible() and screen.cursor_visible
    assert not preview.source and not preview.source_path


def test_new_source_sample_has_the_same_line_numbers_as_the_prompt(tmp_path):
    repo = tmp_path / "shop"
    fixture_repository(repo, {"cart.py": "def total(items):\n    return 0\n"}, "base")
    prepared = implementation.prepare(repo, ".", tmp_path / "profile", "Sum the items.", target_paths=("cart.py",))
    assert prepared.source_sample == ("cart.py", ((1, "def total(items):"), (2, "    return 0")))


@pytest.mark.parametrize("request_text, expected", [
    ("Update cart.py:12 to use the new rate.", 12),
    ("Fix the total function in cart.py.", 22),
])
def test_source_preview_prioritizes_the_requested_line_or_function(tmp_path, request_text, expected):
    repo = tmp_path / "shop"
    lines = [f"item_{n} = {n}" for n in range(1, 22)] + ["def total(items):", "    return 0"]
    fixture_repository(repo, {"cart.py": "\n".join(lines) + "\n"}, "base")
    prepared = implementation.prepare(repo, ".", tmp_path / "profile", request_text, target_paths=("cart.py",))
    path, sample = prepared.source_sample
    assert path == "cart.py" and len(sample) == 7
    assert (expected, lines[expected - 1]) in sample
    assert all(lines[n - 1] == text for n, text in sample)


@pytest.mark.parametrize("reference", [
    "cart.py:18", r"shop\cart.py:18", r"C:\workspace\src\shop\cart.py:18:2",
    'File "src/shop/cart.py", line 18', "src/shop/cart.py(18,3)",
])
def test_current_code_follows_the_cited_target_in_a_multi_file_change(tmp_path, reference):
    repo = tmp_path / "shop"
    path = "src/shop/cart.py"
    lines = [f"item_{n} = {n}" for n in range(1, 28)]
    fixture_repository(repo, {"app.py": "def run(): pass\n", path: "\n".join(lines) + "\n"}, "base")
    prepared = implementation.prepare(repo, ".", tmp_path / "profile", f"Update app.py after fixing {reference}.",
                                      target_paths=("app.py", path))
    assert prepared.targets == ("app.py", path)
    selected, rows = prepared.source_sample
    assert selected == path and (18, "item_18 = 18") in rows
    assert len(rows) == 7 and all(lines[n - 1] == value for n, value in rows)


def test_source_preview_shows_the_requested_function_before_a_call_site():
    from anaconda_harness.patch_sources import preview_rows

    source = "def run():\n    return total()\n" + "\n" * 12 + "def total():\n    return 0\n"
    rows = preview_rows("cart.py", source, "Fix the total function in cart.py", None)
    assert (15, "def total():") in rows and len(rows) == 7
    rows = preview_rows("cart.py", source, "Fix the call to total at cart.py:2", None)
    assert (2, "    return total()") in rows


def test_source_preview_prefers_the_failing_python_frame_to_the_entry_point():
    from anaconda_harness.patch_sources import preview_source

    paths = ("app.py", "src/shop/cart.py")
    files = {path: "\n".join(f"item_{n} = {n}" for n in range(1, 24)) for path in paths}
    request = ('Fix this error\nTraceback (most recent call last):\n  File "app.py", line 3, in main\n'
               '  File "src/shop/cart.py", line 18, in total\nValueError: invalid price')
    path, rows = preview_source(files, request, {}, paths)
    assert path == paths[1] and (18, "item_18 = 18") in rows
    assert preview_source(files, request, {paths[1]: (4, 5)}, paths)[0] == paths[0]


@pytest.mark.parametrize("location", ["cart.py:18-20", "src/shop/cart.py: 18-20, 22"])
def test_preview_follows_a_cited_range_and_skips_out_of_bounds_locations(location):
    from anaconda_harness.patch_sources import preview_source

    files = {"first.py": "pass", "src/shop/cart.py": "\n".join(f"value = {n}" for n in range(1, 24))}
    path, rows = preview_source(files, f"Review first.py:602 and fix {location}", {}, tuple(files))
    assert path == "src/shop/cart.py" and (18, "value = 18") in rows


def test_preview_uses_only_authorized_targets_and_skips_an_ambiguous_basename():
    from anaconda_harness.patch_sources import preview_source

    files = {"main.py": "run()", "a/cart.py": "one", "b/cart.py": "two"}
    selected = preview_source(files, "Fix elsewhere.py:2 or cart.py:1", {}, ("main.py",))
    assert selected == ("main.py", ((1, "run()"),))
    assert preview_source({}, "Fix cart.py:1", {}, ()) is None
    assert preview_source(files, "Fix a/cart.py:1", {"a/cart.py": ()}, ("a/cart.py",)) is None


def test_preview_never_fills_gaps_from_outside_the_approved_excerpt():
    from anaconda_harness.patch_sources import preview_rows

    text = "\n".join(str(number) for number in range(1, 21))
    included = (1, 2, 3, 5, 6, 16, 17, 18, 19)
    rows = preview_rows("cart.py", text, "Edit cart.py:17", included)
    assert len(rows) == 7 and (17, "17") in rows
    assert all(number in included and value == str(number) for number, value in rows)
    assert not preview_rows("cart.py", text, "Edit cart.py:10", ())


def test_draft_only_renders_recent_numbered_rows_from_the_latest_file(waiting):
    from anaconda_harness import live_code

    second = ("diff --git a/tests/new.py b/tests/new.py\nnew file mode 100644\n--- /dev/null\n+++ b/tests/new.py\n"
              "@@ -0,0 +1,100 @@\n" + "".join(f"+value = {n}\n" for n in range(1, 101)))
    with live_code.showing(waiting, patch=True) as preview:
        preview.update(json.dumps({**HEADER, "patch": DIFF + second}))
    lines = waiting.frames[-1].splitlines()
    assert len(lines) == 8 and "tests/new.py" in lines[0] and "+100 -0" in lines[0]
    assert "94" in lines[1] and lines[-1].endswith("+value = 100")
    assert "cart.py" not in waiting.frames[-1]


@pytest.mark.parametrize("wire", ["json", "block"])
@pytest.mark.parametrize("delayed", [False, True])
def test_next_file_heading_replaces_old_code_before_its_first_line(monkeypatch, wire, delayed):
    from types import SimpleNamespace

    from anaconda_harness import live_code
    from tests.test_waiting_preview import Screen, waiting

    path = "shop/" + "nested/" * 8 + "discount.py"
    header = {**HEADER, "arquivos_tocados": ["cart.py", path]}
    second = f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -4 +4 @@\n"

    def partial(diff):
        if wire == "block":
            return json.dumps(header) + "\n<<<PATCH\n" + diff
        return json.dumps({**header, "patch": diff})[:-2]

    clock = 1.0
    monkeypatch.setattr(live_code, "time", SimpleNamespace(monotonic=lambda: clock))
    screen = Screen(columns=36)
    with waiting(screen) as progress, live_code.showing(progress, patch=True) as preview:
        preview.update(partial(DIFF), complete=False)
        assert "return sum(items)" in "".join(screen.visible())
        clock += 0.02 if delayed else 1
        preview.update(partial(DIFF + second + "-return pr"), complete=False)
        progress.tick()
        shown = "\n".join(screen.visible())
        assert "discount.py" in shown and "Draft" in shown
        assert all(value not in shown for value in ("cart.py", "sum(items)", "return pr", "@@", "---", "+++"))
        clock += 1
        preview.update(partial(DIFF + second + "-return price\n+return price - rebate\n"), complete=False)
        text = "\n".join(screen.visible())
        assert "discount.py" in text and "+1 -1" in text and "+return price - rebate" in text
    assert not screen.visible() and screen.cursor_visible


def test_an_inconsistent_pending_filename_drops_the_previous_draft(waiting):
    from anaconda_harness import live_code

    with live_code.showing(waiting, patch=True) as preview:
        preview.update(json.dumps({**HEADER, "patch": DIFF}))
        assert "cart.py" in waiting.frames[-1]
        preview.update(json.dumps({**HEADER, "patch": DIFF + "diff --git a/file.py b/not-the-same.py\n"}))
        assert waiting.frames[-1] == ""


def test_the_initial_file_keeps_its_source_while_only_metadata_is_available(waiting):
    from anaconda_harness import live_code

    first = json.dumps(HEADER) + "\n<<<PATCH\n" + DIFF.partition("@@")[0]
    with live_code.showing(waiting, patch=True, source=("cart.py", ((2, "return 0"),))) as preview:
        preview.update(first, complete=False)
        assert "Current code" in waiting.frames[-1] and "return 0" in waiting.frames[-1]


def test_preview_counts_code_lines_across_hunks_without_counting_metadata(waiting):
    from anaconda_harness import live_code

    diff = "diff --git a/cart.py b/cart.py\n--- a/cart.py\n+++ b/cart.py\n"
    for number in (10, 20, 30, 40):
        diff += f"@@ -{number} +{number} @@\n-old_{number}\n+new_{number}\n"
    diff += "\\ No newline at end of file\n"
    with live_code.showing(waiting, patch=True) as preview:
        preview.update(json.dumps({**HEADER, "patch": diff}))
    heading, *rows = waiting.frames[-1].splitlines()
    assert "+4 -4" in heading and "cart.py" in heading
    assert [row.split() for row in rows] == [
        ["10", "+new_10"], ["20", "-old_20"], ["20", "+new_20"], ["30", "-old_30"],
        ["30", "+new_30"], ["40", "-old_40"], ["40", "+new_40"],
    ]


@pytest.mark.parametrize("mode,change,label", [
    ("new file", "0000000..e69de29", "New file"),
    ("deleted file", "e69de29..0000000", "File removal"),
])
def test_empty_last_file_replaces_the_preceding_draft(waiting, mode, change, label):
    from anaconda_harness import live_code

    empty = f"diff --git a/empty.py b/empty.py\n{mode} mode 100644\nindex {change}\n"
    header = {**HEADER, "arquivos_tocados": ["cart.py", "empty.py"]}
    with live_code.showing(waiting, patch=True) as preview:
        preview.update(json.dumps({**HEADER, "patch": DIFF}))
        assert "cart.py" in waiting.frames[-1]
        preview.update(json.dumps({**header, "patch": DIFF + empty}))
    frame = waiting.frames[-1]
    assert "Draft" in frame and "empty.py" in frame and label in frame
    assert "cart.py" not in frame and "return" not in frame and "diff --git" not in frame


def test_private_noninteractive_and_nonfinal_events_never_render(waiting):
    from anaconda_harness import live_code

    with prompt_privacy.private_turn(), live_code.showing(waiting):
        assert live_code.current() is None
    with live_code.showing(Mock(active=False)):
        assert live_code.current() is None
    answer = "~~~python\nprint(123)\n~~~"
    with live_code.showing(waiting):
        events = stream(event(answer, type="reasoning"), event(answer, phase="commentary"),
                        event(answer, status="failed"), {"type": "turn.completed"})
        codex._read_events(events, Reply(), preview=live_code.current())
        private = stream(event(answer), {"type": "turn.completed"})
        codex._read_events(private, Reply(), stream_reply=True, preview=live_code.current())
    assert not any(waiting.frames)


def test_preview_does_not_change_transport_checks(waiting):
    from anaconda_harness import live_code

    with live_code.showing(waiting, patch=True):
        with pytest.raises(ProviderError) as error:
            codex._read_events(stream(event("invalid", type="tool_call", tool="shell")), Reply(),
                               preview=live_code.current())
        assert error.value.kind == "unexpected_output"
    assert not any(waiting.frames)


@pytest.mark.parametrize("tag,label", [
    ("python3", "Python"), ("ts", "TypeScript"), ("c++", "C++"),
    ("Rust", "Rust"), ("powershell", "PowerShell"), ("shell", "Shell"), ("json", "JSON"),
    ("yaml", "YAML"), ("unknown-language", ""), ("", ""),
])
def test_draft_identifies_its_copy_number_and_only_a_known_language(waiting, tag, label):
    from anaconda_harness import answer_ui, live_code

    answer = f"~~~text\nfirst\n~~~\n> ~~~{tag} title=ignored\n> second\n> ~~~"
    with live_code.showing(waiting) as preview:
        preview.update(answer)
    heading, row = waiting.frames[-1].splitlines()
    assert heading == "Draft code  #2" + (" · " + label if label else "")
    assert "first" not in row and row.strip() == "1  second"
    assert answer_ui.codes(answer) == ["first\n", "second\n"]


@pytest.mark.parametrize("tag", ["diff", "PATCH", "diff title=ignored"])
def test_chat_diff_uses_the_same_signs_and_styles_as_the_answer(waiting, tag):
    from anaconda_harness import answer_ui, live_code

    answer = f"~~~{tag}\n@@ -1 +1 @@\n-return before\n+return after\n~~~"
    with live_code.showing(waiting) as preview:
        preview.update(answer)
    parts = waiting.preview.call_args.args[0]
    assert waiting.frames[-1].splitlines()[0] == "Draft code  #1 · Diff"
    assert ("class:diff.hunk", "@@ -1 +1 @@") in parts
    assert ("class:diff.del", "-return before") in parts
    assert ("class:diff.add", "+return after") in parts
    rich = theme.Mode(rich=True, color=True)
    lines = answer_ui.answer_blocks(answer, rich)
    assert [part.style for part in lines[-3:]] == ["diff.hunk", "diff.del", "diff.add"]
    assert answer_ui.codes(answer) == ["@@ -1 +1 @@\n-return before\n+return after\n"]


@pytest.mark.parametrize("marker", ["```", "~~~"])
@pytest.mark.parametrize("quote", ["", "> "])
def test_draft_keeps_deeply_indented_literal_fences_in_the_same_block(waiting, marker, quote):
    from anaconda_harness import live_code

    rows = ["export function render() { /*", "    " + marker, "    hello",
            "    " + marker, "  */", '  return "ok";', "}"]
    answer = "\n".join([quote + marker + "ts", *(quote + row for row in rows), quote + marker, ""])
    with live_code.showing(waiting) as preview:
        preview.update(answer, complete=False)
    text = waiting.frames[-1]
    assert text.splitlines()[0] == "Draft code  #1 · TypeScript"
    assert text.count(marker) == 2 and "hello" in text and "render()" in text


def test_regular_draft_keeps_literal_operators_and_never_echoes_fence_metadata(waiting):
    from anaconda_harness import live_code

    waiting.m = theme.Mode(rich=True, color=False, unicode=False)
    with live_code.showing(waiting) as preview:
        preview.update("~~~py title=hidden\n-number\n+number\n~~~")
    heading, *_ = waiting.frames[-1].splitlines()
    assert heading == "Draft code  #1 | Python"
    assert not any("diff" in style for style, _ in waiting.preview.call_args.args[0])


@pytest.mark.parametrize("end", ["\n", "\r\n"])
@pytest.mark.parametrize("margin", ["", "> "])
def test_stream_loses_only_the_line_ending_until_the_next_complete_row(waiting, end, margin):
    from anaconda_harness import live_code

    response = (f"{margin}~~~py{end}{margin}if ready:{end}"
                f"{margin}\tprint('ok'){end}{margin}not yet")
    with live_code.showing(waiting) as preview:
        preview.update(response, complete=False)
    assert waiting.frames[-1].splitlines() == [
        "Draft code  #1 · Python", "   1  if ready:", "   2      print('ok')",
    ]


def test_chat_previews_only_code_and_escapes_terminal_sequences(waiting):
    from anaconda_harness import live_code

    answer = "Introduction not shown\n~~~python\nprint('hello')\x1b[2J\n~~~\nExplanation not shown."
    with live_code.showing(waiting):
        codex._read_events(stream(event(answer), {"type": "turn.completed"}), Reply(), preview=live_code.current())
    text = "".join(waiting.frames)
    assert "print('hello')" in text and "\\u001b" in text and "\x1b" not in text
    assert "Introduction" not in text and "Explanation" not in text and "~~~" not in text


def test_quoted_chat_preview_shows_only_completed_code_lines(waiting):
    from anaconda_harness import live_code

    response = "> Example\n> ```python\n> if ready:\n>     prin"
    with live_code.showing(waiting) as preview:
        preview.update(response, complete=False)
        assert waiting.frames and "if ready:" in waiting.frames[-1]
        assert "prin" not in waiting.frames[-1]
        preview.update(response + "t(123)\n> ```\nMore details")
        assert "2      print(123)" in waiting.frames[-1]
    assert all(word not in "".join(waiting.frames) for word in ("Example", "More details", ">", "```"))


def test_a_literal_backslash_n_does_not_finish_a_partial_patch_line(waiting):
    from anaconda_harness import live_code

    text = json.dumps({**HEADER, "patch": DIFF.replace("sum(items)", r"sum(items)  # \n still writing")})
    with live_code.showing(waiting, patch=True) as preview:
        preview.update(text.partition(" still writing")[0], complete=False)
        assert "sum(items)" not in "".join(waiting.frames)
        preview.update(text)
        assert r"sum(items)  # \n still writing" in waiting.frames[-1]


@pytest.mark.parametrize("replacement", [event("", status="failed"), {"type": "error", "message": "retry"}])
def test_codex_withdrawn_draft_disappears_before_the_next_message(waiting, replacement):
    from anaconda_harness import live_code

    draft = "~~~python\nprint(123)\n~~~"
    with live_code.showing(waiting):
        events = stream(event(draft), replacement, {"type": "turn.completed"})
        assert codex._read_events(events, Reply(), preview=live_code.current())
    assert "print(123)" in waiting.frames[0]
    assert waiting.frames[-1] == ""


@pytest.mark.parametrize("mode", ["chat", "patch"])
@pytest.mark.parametrize("wire", ["codex", "claude"])
def test_new_public_message_releases_the_previous_draft_before_any_text(waiting, mode, wire):
    from anaconda_harness import live_code

    def part(kind, **details):
        return {"type": "stream_event", "event": {"type": kind, "index": 0, **details}}

    new_message = part("message_start", message={"role": "assistant", "model": MODEL})
    is_patch = mode == "patch"
    source = ("cart.py", ((2, "return initial_value"),)) if is_patch else None
    first = _burst_update(101, patch=is_patch)
    if wire == "codex":
        events = stream(event(first, "item.updated"), {"type": "item.started", "item": {"type": "agent_message"}},
                        {"type": "turn.completed"})
    else:
        events = stream(new_message, part("content_block_start", content_block={"type": "text"}),
                        part("content_block_delta", delta={"type": "text_delta", "text": first}),
                        part("content_block_stop"), part("message_stop"), new_message,
                        {"type": "result", "subtype": "success", "is_error": False, "num_turns": 1,
                         "stop_reason": "end_turn", "result": "No changes.", "modelUsage": {MODEL: {}}})

    class Observe:
        def readline(self, size):
            line = events.readline(size)
            if b'"type": "turn.completed"' in line or b'"type": "result"' in line:
                assert any("101" in frame for frame in waiting.frames)
                assert "101" not in waiting.frames[-1]
                assert ("return initial_value" in waiting.frames[-1]) == is_patch
            return line

    reply = Reply()
    with live_code.showing(waiting, patch=is_patch, source=source) as preview:
        if wire == "codex":
            assert codex._read_events(Observe(), reply, preview=preview)
        else:
            claude_code._read_events(Observe(), MODEL, reply, preview=preview)
            assert reply.text == "No changes."


def test_claude_deltas_outside_an_assistant_message_stay_hidden(waiting):
    from anaconda_harness import live_code

    def part(kind, **details):
        return {"type": "stream_event", "event": {"type": kind, "index": 0, **details}}

    events = stream(
        part("message_start", message={"role": "assistant", "model": MODEL}),
        part("message_stop"),
        part("content_block_start", content_block={"type": "text", "text": ""}),
        part("content_block_delta", delta={"type": "text_delta", "text": "~~~python\nprint(123)\n~~~\n"}),
        {"type": "result", "subtype": "success", "is_error": False, "num_turns": 1, "stop_reason": "end_turn",
         "result": "Complete.", "modelUsage": {MODEL: {}}})
    reply = Reply()
    with live_code.showing(waiting):
        claude_code._read_events(events, MODEL, reply, preview=live_code.current())
    assert reply.text == "Complete." and not any(waiting.frames)


@pytest.mark.parametrize("patch", [False, True], ids=["chat", "patch"])
@pytest.mark.parametrize("content, empty_text", [
    ([], False),
    ([{"type": "thinking", "thinking": "not public"}], False),
    ([{"type": "redacted_thinking", "data": "not public"}], False),
    ([{"type": "text", "text": ""}], True),
], ids=["empty", "thinking", "redacted-thinking", "empty-text"])
def test_claude_message_without_text_clears_visible_and_pending_drafts(monkeypatch, patch, content, empty_text):
    from types import SimpleNamespace

    from anaconda_harness import live_code
    from tests.test_waiting_preview import Screen, waiting

    def part(kind, **details):
        return {"type": "stream_event", "event": {"type": kind, "index": 0, **details}}

    now = 1.0
    monkeypatch.setattr(live_code, "time", SimpleNamespace(monotonic=lambda: now))
    source = ("cart.py", ((2, "return initial_value"),)) if patch else None
    fragment = "\n+    return 102\n" if patch else "\nprint(102)\n"
    events = stream(
        part("message_start", message={"role": "assistant", "model": MODEL}),
        part("content_block_start", content_block={"type": "text"}),
        part("content_block_delta", delta={"type": "text_delta", "text": _burst_update(101, patch=patch)}),
        part("content_block_delta", delta={"type": "text_delta", "text": fragment}),
        part("content_block_stop"), part("message_stop"),
        {"type": "assistant", "message": {"model": MODEL, "content": content}},
        {"type": "result", "subtype": "success", "is_error": False, "num_turns": 1,
         "stop_reason": "end_turn", "result": "No changes."})
    screen = Screen(columns=80)

    class Observe:
        def readline(self, size):
            nonlocal now
            line = events.readline(size)
            if b'"type": "assistant"' in line:
                assert "101" in "\n".join(screen.visible())
            if b'"type": "result"' in line:
                now += 1
                progress.tick()
                shown = "\n".join(screen.visible())
                assert "101" not in shown and "102" not in shown and "not public" not in shown
            return line

    reply = Reply()
    with waiting(screen) as progress, live_code.showing(progress, patch=patch, source=source) as preview:
        if patch:
            assert "return initial_value" in "\n".join(screen.visible())
        if empty_text:
            with pytest.raises(ProviderError) as error:
                claude_code._read_events(Observe(), MODEL, reply, preview=preview)
            assert error.value.kind == "integrity_mismatch"
        else:
            claude_code._read_events(Observe(), MODEL, reply, preview=preview)
            assert reply.text == "No changes." and reply.execution["reported_model"] is None
    assert screen.visible() == [] and screen.cursor_visible


@pytest.mark.parametrize("patch", [True, False])
def test_sensitive_and_invalid_output_cannot_be_previewed(waiting, patch):
    from anaconda_harness import live_code

    value = 'password = "synthetic-value-password"'
    text = json.dumps({**HEADER, "patch": DIFF.replace("return sum(items)", value)}) if patch else f"~~~\n{value}\n~~~"
    with live_code.showing(waiting, patch=patch):
        events = stream(event("not code"), event(text), event("x" * 262145), {"type": "turn.completed"})
        assert codex._read_events(events, Reply(), preview=live_code.current())
    assert not any(waiting.frames)


@pytest.mark.parametrize("result", ["No changes.", "~~~python\nprint(202)\n~~~"], ids=["prose", "replacement"])
@pytest.mark.parametrize("blocks", [False, True], ids=["result-only", "multi-text"])
def test_claude_final_text_replaces_a_superseded_draft(waiting, blocks, result):
    from anaconda_harness import live_code

    def part(kind, **details):
        return {"type": "stream_event", "event": {"type": kind, "index": 0, **details}}

    content = [{"type": "text", "text": result[:4]}, {"type": "thinking", "thinking": "not public"},
               {"type": "text", "text": result[4:]}]
    assistant = {"type": "assistant", "message": {"model": MODEL, "content": content}}
    events = stream(
        part("message_start", message={"role": "assistant", "model": MODEL}),
        part("content_block_start", content_block={"type": "text"}),
        part("content_block_delta", delta={"type": "text_delta", "text": "~~~python\nprint(101)\n"}),
        part("content_block_stop"), part("message_stop"),
        *([assistant] if blocks else []),
        {"type": "result", "subtype": "success", "is_error": False, "num_turns": 1, "stop_reason": "end_turn",
         "result": result, "modelUsage": {MODEL: {}}})

    class Observe:
        def readline(self, size):
            line = events.readline(size)
            if blocks and b'"type": "result"' in line:
                assert "print(101)" not in waiting.frames[-1]
            return line

    reply = Reply()
    with live_code.showing(waiting) as preview:
        claude_code._read_events(Observe(), MODEL, reply, preview=preview)
        assert reply.text == result and "print(101)" in waiting.frames[0]
        assert "print(101)" not in waiting.frames[-1]
        assert ("print(202)" in waiting.frames[-1]) == ("print(202)" in result)
        assert "not public" not in "".join(waiting.frames) and "No changes." not in "".join(waiting.frames)


@pytest.mark.parametrize("patch", [False, True], ids=["chat", "patch"])
def test_claude_initial_text_block_displays_complete_lines_before_deltas(waiting, patch):
    from anaconda_harness import live_code

    def part(kind, **details):
        return {"type": "stream_event", "event": {"type": kind, "index": 0, **details}}

    partial = _burst_update(101, patch=patch)
    final = (json.dumps(HEADER) + "\n<<<PATCH\n" + DIFF + "PATCH>>>"
             if patch else "~~~python\nprint(102)\n~~~")
    events = stream(
        part("message_start", message={"role": "assistant", "model": MODEL}),
        part("content_block_start", content_block={"type": "text", "text": partial}),
        part("content_block_stop"), part("message_stop"),
        {"type": "assistant", "message": {"model": MODEL, "content": [{"type": "text", "text": final}]}},
        {"type": "result", "subtype": "success", "is_error": False, "num_turns": 1, "stop_reason": "end_turn",
         "result": final, "modelUsage": {MODEL: {}}})

    class Observe:
        def readline(self, size):
            line = events.readline(size)
            if b'"content_block_stop"' in line:
                assert waiting.frames and "101" in waiting.frames[-1]
                assert "unfinished" not in waiting.frames[-1]
            return line

    reply = Reply()
    with live_code.showing(waiting, patch=patch) as preview:
        claude_code._read_events(Observe(), MODEL, reply, preview=preview)
    assert reply.text == final and "101" not in waiting.frames[-1]
    assert ("sum(items)" if patch else "102") in waiting.frames[-1]


def test_claude_code_text_deltas_preview_only_finished_lines(waiting):
    from anaconda_harness import live_code

    def part(kind, **details):
        return {"type": "stream_event", "event": {"type": kind, "index": 0, **details}}

    partial = json.dumps(HEADER) + "\n<<<PATCH\n" + DIFF
    text = partial + "PATCH>>>"
    events = stream(
        part("message_start", message={"role": "assistant", "model": MODEL}),
        part("content_block_start", content_block={"type": "thinking", "thinking": ""}),
        part("content_block_delta", delta={"type": "thinking_delta", "thinking": "not public"}),
        part("content_block_stop"),
        part("content_block_start", content_block={"type": "text", "text": ""}),
        part("content_block_delta", delta={"type": "text_delta", "text": partial}),
        part("content_block_delta", delta={"type": "text_delta", "text": "PATCH>>>"}),
        part("content_block_stop"),
        {"type": "assistant", "message": {"model": MODEL, "content": [{"type": "text", "text": text}]}},
        {"type": "result", "subtype": "success", "is_error": False, "num_turns": 1, "stop_reason": "end_turn",
         "result": text, "modelUsage": {MODEL: {}}})
    reply = Reply()
    with live_code.showing(waiting, patch=True):
        claude_code._read_events(events, MODEL, reply, preview=live_code.current())
    assert reply.text == text
    assert "sum(items)" in waiting.frames[0] and "not public" not in "".join(waiting.frames)


@pytest.mark.parametrize("client", [codex, claude_code])
def test_native_reader_shows_intermediate_code_only_in_a_public_console(client, waiting, monkeypatch):
    """Run a synthetic client in a subprocess so capture() uses its normal reader thread."""
    from anaconda_harness import live_code

    script = r"""
import json, sys
from pathlib import Path

args = sys.argv[1:]
def emit(**event):
    print(json.dumps(event), flush=True)

if args == ["--version"]:
    print("2.1.300 (Claude Code)")
    sys.exit()
mode = sys.stdin.read()
partial = "~~~python\nprint(1)\n"
answer = partial + "print(2)\n~~~"
if "-p" in args:
    assert ("--include-partial-messages" in args) == (mode == "public")
    model = args[args.index("--model") + 1]
    if mode == "public":
        emit(type="stream_event", event={"type": "message_start", "message": {"role": "assistant", "model": model}})
        emit(type="stream_event", event={"type": "content_block_start", "index": 0, "content_block": {"type": "text"}})
        emit(type="stream_event", event={"type": "content_block_delta", "index": 0,
                                        "delta": {"type": "text_delta", "text": partial}})
    emit(type="assistant", message={"model": model, "content": [{"type": "text", "text": answer}]})
    emit(type="result", subtype="success", is_error=False, stop_reason="end_turn", num_turns=1,
         result=answer, modelUsage={model: {}})
else:
    if "-o" in args:
        Path(args[args.index("-o") + 1]).write_bytes(answer.encode())
    emit(type="item.updated", item={"type": "agent_message", "text": partial})
    emit(type="item.completed", item={"type": "agent_message", "text": answer})
    emit(type="turn.completed")
"""
    monkeypatch.setattr(client, "verified_binary", lambda: ([sys.executable, "-I", "-B", "-c", script], "a" * 64))
    monkeypatch.setattr(codex, "_login_status", lambda *args: True)
    monkeypatch.setattr(claude_code, "_check_auth", lambda *args: None)

    def request(mode):
        if client is codex:
            return codex.native(mode, MODEL, False)
        return claude_code.complete(mode, MODEL, authorized=True)

    with live_code.showing(waiting):
        public = request("public")
    first, final = waiting.frames
    assert "print(1)" in first and "print(2)" not in first
    assert "print(2)" in final and "print(2)" in public.text
    waiting.frames.clear()
    with prompt_privacy.private_turn(), live_code.showing(waiting):
        assert request("private").text == public.text
    assert request("plain").text == public.text
    assert waiting.frames == []


def test_live_patch_preview_precedes_validation_and_never_applies(tmp_path, waiting, monkeypatch, capsys):
    from anaconda_harness import live_code

    repo = tmp_path / "shop"
    source = "def total(items):\n    return 0\n"
    fixture_repository(repo, {"cart.py": source, "tests/test_cart.py": "def test_total(): pass\n"}, "base")
    session = terminal.Session(repo=repo, data_dir=tmp_path / "profile")
    preparation = implementation.prepare(repo, ".", session.data_dir, "Sum the cart items.",
                                         tests=("tests/test_cart.py",), target_paths=("cart.py",))
    monkeypatch.setattr(patch_ui, "_working", lambda _: nullcontext(waiting))
    original = implementation._evaluate

    def send(*args, **kwargs):
        assert live_code.current() is not None
        assert "Current code" in waiting.frames[-1] and "return 0" in waiting.frames[-1]
        return Reply(json.dumps({**HEADER, "patch": DIFF}), {}, {})

    def evaluate(prepared, raw):
        assert "Draft" in waiting.frames[-1] and "return sum(items)" in waiting.frames[-1]
        return original(prepared, raw)

    monkeypatch.setattr(implementation, "send", send)
    monkeypatch.setattr(implementation, "_evaluate", evaluate)
    result = patch_ui.offer_patch(session, preparation, authorized=True)
    assert result.state == "VALIDADO" and live_code.current() is None
    assert (repo / "cart.py").read_text() == source
    text = capsys.readouterr().out
    assert "Proposed diff" in text and "Nothing was applied" in text
    assert text.count("return sum(items)") == 1


def _burst_update(value, patch=False):
    if patch:
        return json.dumps(HEADER) + "\n<<<PATCH\n" + DIFF.replace("return sum(items)", f"return {value}") + "+ unfinished"
    return f"Example\n~~~python\nprint({value})\nunfinished"


@pytest.mark.parametrize("patch", [False, True], ids=["chat", "patch"])
@pytest.mark.parametrize("change", ["commentary", "new-turn", "empty-update", "empty-completion",
                                    "blank-update", "whitespace-update", "blank-completion",
                                    "pending-completion", "failed", "retry"])
def test_codex_withdrawal_clears_visible_and_pending_code_before_replacement(monkeypatch, patch, change):
    from types import SimpleNamespace

    from anaconda_harness import live_code
    from tests.test_waiting_preview import Screen, waiting

    now = 1.0
    monkeypatch.setattr(live_code, "time", SimpleNamespace(monotonic=lambda: now))
    screen = Screen(columns=80)

    def answer(value):
        if patch:
            return json.dumps({**HEADER, "patch": DIFF.replace("return sum(items)", f"return {value}")})
        return f"~~~python\nprint({value})\n~~~"

    hidden = answer(203)
    withdrawal = {
        "commentary": event(hidden, phase="commentary"),
        "new-turn": {"type": "turn.started"},
        "empty-update": event(None, "item.updated"),
        "empty-completion": event(None),
        "blank-update": event("", "item.updated"),
        "whitespace-update": event("  \n", "item.updated"),
        "blank-completion": event(""),
        "pending-completion": event(hidden, status="in_progress"),
        "failed": event(hidden, status="failed"),
        "retry": {"type": "error", "message": "retry"},
    }[change]
    final = answer(301)
    events = stream(event(_burst_update(101, patch), "item.updated"),
                    event(_burst_update(102, patch), "item.updated"), withdrawal,
                    event(final, phase="final_answer"), {"type": "turn.completed"})

    class Observe:
        def readline(self, size):
            nonlocal now
            line = events.readline(size)
            if b"102" in line:
                assert "101" in "\n".join(screen.visible())
            if b"301" in line:
                for elapsed in (0, 1):
                    if elapsed:
                        now += elapsed
                        progress.tick()
                    interim = "\n".join(screen.visible())
                    assert not any(value in interim for value in ("101", "102", "203")), interim
                    if patch and change == "new-turn":
                        assert "return initial_value" in interim
            if b"turn.completed" in line:
                assert "301" in "\n".join(screen.visible())
            return line

    source = ("cart.py", ((2, "return initial_value"),)) if patch else None
    reply = Reply()
    with waiting(screen) as progress, live_code.showing(progress, patch=patch, source=source) as preview:
        assert codex._read_events(Observe(), reply, file_reply=True, preview=preview)
    assert reply.text == final and not screen.visible() and screen.cursor_visible


@pytest.mark.parametrize("patch", [False, True], ids=["chat", "patch"])
def test_paused_codex_stream_shows_the_last_complete_row_of_a_burst(monkeypatch, patch):
    from types import SimpleNamespace

    from anaconda_harness import live_code
    from tests.test_waiting_preview import Screen, waiting

    now = 1.0
    monkeypatch.setattr(live_code, "time", SimpleNamespace(monotonic=lambda: now))
    screen = Screen()
    events = stream(*(event(_burst_update(value, patch), "item.updated") for value in (101, 102, 103)),
                    {"type": "turn.completed"})

    class Paused:
        def readline(self, size):
            nonlocal now
            line = events.readline(size)
            if b"turn.completed" in line:
                assert "101" in "".join(screen.visible())
                now += 1
                progress.tick()
                shown = "\n".join(screen.visible())
                assert "103" in shown and "101" not in shown and "102" not in shown, shown
                assert "unfinished" not in shown and "Example" not in shown
            else:
                now += 0.02
            return line

    with waiting(screen) as progress, live_code.showing(progress, patch=patch) as preview:
        assert codex._read_events(Paused(), Reply(), preview=preview)
    assert not screen.visible() and screen.cursor_visible


@pytest.mark.parametrize("outcome", ["cleared", "complete", "closed", "oversized", "sensitive", "new-message"])
def test_pending_code_cannot_overwrite_a_newer_result_or_reappear_after_exit(monkeypatch, outcome):
    from types import SimpleNamespace

    from anaconda_harness import live_code
    from tests.test_waiting_preview import Screen, waiting

    now = 1.0
    monkeypatch.setattr(live_code, "time", SimpleNamespace(monotonic=lambda: now))
    screen = Screen()
    with waiting(screen) as progress:
        with live_code.showing(progress) as preview:
            preview.update(_burst_update(101), complete=False)
            preview.update(_burst_update(102), complete=False)
            if outcome == "cleared":
                preview.clear()
            elif outcome == "new-message":
                preview.start_message()
                assert "101" not in "".join(screen.visible())
                preview.update(_burst_update(103), complete=False)
                assert "print(103)" in "".join(screen.visible())
            elif outcome == "complete":
                preview.update("~~~python\nprint(103)\n~~~")
            elif outcome == "oversized":
                preview.update("x" * (live_code.MAX_REPLY_BYTES + 1), complete=False)
            elif outcome == "sensitive":
                preview.update(_burst_update('password = "synthetic-value-password"'), complete=False)
            if outcome != "closed":
                now += 1
                progress.tick()
        now += 1
        progress.tick()
        shown = "".join(screen.visible())
        assert "102" not in shown and "synthetic-value" not in shown
        assert ("print(103)" in shown) == (outcome in ("complete", "new-message"))
        assert ("print(101)" in shown) == (outcome == "closed")
