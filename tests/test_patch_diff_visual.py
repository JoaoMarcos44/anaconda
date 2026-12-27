"""Diff reviews retain the original evidence while adding useful visual structure."""
from __future__ import annotations

import re

import pytest

from anaconda_harness import patch_ui, theme


DIFF = (
    "diff --git a/src/alpha.py b/src/alpha.py\n"
    "index 1111111..2222222 100644\n"
    "--- a/src/alpha.py\n"
    "+++ b/src/alpha.py\n"
    "@@ -9,3 +9,4 @@ function\n"
    " context\n"
    "-old\n"
    "+new\n"
    "+again\n"
    " tail\n"
    "@@ -20 +21 @@\n"
    "-last\n"
    "+final\n"
    "diff --git a/other.txt b/other.txt\n"
    "--- a/other.txt\n"
    "+++ b/other.txt\n"
    "@@ -1 +1 @@\n"
    "-before\n"
    "+after\n"
    "\\ No newline at end of file\n"
)


def capture_diff(diff, rich_tty, monkeypatch, *, width=80, unicode=True):
    mode = rich_tty(width=width, unicode=unicode)
    captured = []
    monkeypatch.setattr(theme, "emit_fragments", lambda fragments, **_kwargs: captured.extend(fragments))
    patch_ui._show_diff(diff)
    return mode, captured


def text(fragments):
    return "".join(value for _, value in fragments)


def styled(fragments, style):
    return "".join(value for name, value in fragments if name == f"class:{style}")


def test_file_summaries_line_numbers_and_original_headers(rich_tty, monkeypatch):
    mode, fragments = capture_diff(DIFF, rich_tty, monkeypatch)
    output = text(fragments)

    assert re.search(r"src/alpha\.py\s+\+3\s+-2", output)
    assert re.search(r"other\.txt\s+\+1\s+-1", output)
    assert "+3" in styled(fragments, "diff.add")
    assert "-2" in styled(fragments, "diff.del")
    for original in ("diff --git a/src/alpha.py b/src/alpha.py", "index 1111111..2222222 100644",
                     "--- a/src/alpha.py", "+++ b/src/alpha.py", "@@ -9,3 +9,4 @@ function",
                     "\\ No newline at end of file"):
        assert original in output

    numbered = {}
    for line in output.splitlines():
        match = re.fullmatch(r"  (.{2}) (.{2}) (.*)", line)
        if match:
            old, new, content = match.groups()
            numbered[content] = old.strip(), new.strip()
    assert {line: numbered[line] for line in (" context", "-old", "+new", "+again", " tail", "-last", "+final")} == {
        " context": ("9", "9"), "-old": ("10", ""), "+new": ("", "10"),
        "+again": ("", "11"), " tail": ("11", "12"), "-last": ("20", ""), "+final": ("", "21"),
    }
    assert patch_ui._diff_fragments(DIFF, mode) == fragments


def test_new_and_deleted_files_use_the_real_path_and_number_the_existing_side(rich_tty, monkeypatch):
    diff = (
        "diff --git a/new.txt b/new.txt\nnew file mode 100644\n--- /dev/null\n+++ b/new.txt\n"
        "@@ -0,0 +1,2 @@\n+one\n+two\n\\ No newline at end of file\n"
        "diff --git a/old.txt b/old.txt\ndeleted file mode 100644\n--- a/old.txt\n+++ /dev/null\n"
        "@@ -5 +0,0 @@\n-old\n"
    )
    _, fragments = capture_diff(diff, rich_tty, monkeypatch)
    output = text(fragments)

    assert re.search(r"new\.txt\s+\+2\s+-0", output)
    assert re.search(r"old\.txt\s+\+0\s+-1", output)
    assert "--- /dev/null" in output and "+++ /dev/null" in output
    assert re.search(r"^    1 \+one$", output, re.M)
    assert re.search(r"^  5   -old$", output, re.M)


@pytest.mark.parametrize("width", [8, 12, 30])
def test_narrow_ascii_and_no_color_preserve_content_and_escape_controls(width, rich_tty, monkeypatch):
    diff = (
        "--- a/example.py\n+++ b/example.py\n@@ -1 +1 @@\n"
        "-old\n+  a\x1b[2J\u202e\r!   \n"
    )
    _, fragments = capture_diff(diff, rich_tty, monkeypatch, width=width, unicode=False)
    output = text(fragments)

    assert all(theme.cells(line) <= width for line in output.splitlines())
    assert "\x1b" not in output and "\u202e" not in output and "\r" not in output
    assert "+  a\\u001b[2J\\u202e\\u000d!   " in styled(fragments, "diff.add")
    assert ":" in styled(fragments, "muted") and "┆" not in output


def test_partial_file_preview_and_headerless_diff_remain_readable(rich_tty, monkeypatch):
    diff = "diff --git a/demo b/demo\n--- a/demo\n+++ b/demo\n@@ -1 +1 @@\n-old\n+new"
    mode, fragments = capture_diff(diff, rich_tty, monkeypatch)
    assert "demo  +1 -1" in text(fragments)
    assert "+new" in styled(fragments, "diff.add")
    assert patch_ui._diff_fragments(diff, mode) == fragments

    _, loose = capture_diff("@@ -1 +1 @@\n+new\n-old\n", rich_tty, monkeypatch)
    assert "\n  +new\n" in text(loose)
    assert "\n  -old\n" in text(loose)


def test_final_unterminated_cr_is_escaped_but_crlf_is_normalized():
    assert patch_ui._lines("+one\r\n+two\r") == ["+one", "+two\r"]


def test_no_color_output_escapes_paths_and_keeps_large_numbers_at_minimum_width(rich_tty, capsys):
    rich_tty(width=8, unicode=False)
    diff = ("--- a/x\x1b[31m\n+++ b/x\x1b[31m\n@@ -123456789 +987654321 @@\n-old\n+new\n")
    patch_ui._show_diff(diff)
    output = capsys.readouterr().out

    assert "\x1b" not in output and "\u202e" not in output
    assert all(theme.cells(line) <= 8 for line in output.splitlines())
    unwrapped = output.replace("\n  :", "").replace("\n:", "")
    assert r"x\u001b[31m" in unwrapped
    assert "old 123456789" in unwrapped and "new 987654321" in unwrapped
