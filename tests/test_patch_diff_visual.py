"""Diff reviews retain the original evidence while adding useful visual structure."""
from __future__ import annotations

import re
from types import SimpleNamespace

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


def proposal(diff, state="VALIDADO"):
    return SimpleNamespace(patch_id="patch_" + "c" * 32, state=state, response=None, reasons=[],
                           diff=diff, tests=None)


@pytest.mark.parametrize("width", [24, 38, 50, 80, 100])
@pytest.mark.parametrize("language", ["en", "pt"])
@pytest.mark.parametrize("documents", [False, True])
def test_review_actions_keep_one_complete_command_per_row(rich_tty, capsys, width, language, documents):
    from anaconda_harness import i18n, patch_kind

    rich_tty(width=width)
    with i18n.using(language):
        patch_ui._show_result(proposal(DIFF), patch_kind.DOCUMENTS if documents else patch_kind.CHANGE)
        out = capsys.readouterr().out
        commands = ["/patches", "/apply", "/discard"]
        if not documents:
            commands.insert(1, "/test")
        actions = [line.strip() for line in out.splitlines() if re.match(r"\s*/", line)]
        assert len(actions) == len(commands)
        for command, row in zip(commands, actions):
            usage = i18n.usage(command + " cccccccc")
            assert row == usage or row.startswith(usage + "  ")
            assert row.count("cccccccc") == 1
            if width >= 50:
                assert row[len(usage):].strip()
        assert all(theme.cells(row) <= width for row in out.splitlines())
        assert (i18n.usage("/test") + " " in out) != documents


def test_action_table_never_leaves_a_wrapped_description_between_commands(rich_tty):
    from anaconda_harness import i18n
    from anaconda_harness.terminal_views import patch_actions

    for lang in ("en", "pt"):
        with i18n.using(lang):
            for width in range(24, 87):
                mode = rich_tty(width=width)
                for reference in ("c" * 8, "patch_" + "c" * 32):
                    if width < theme.cells(i18n.usage("/discard") + " " + reference):
                        continue
                    actions = patch_actions(reference, documents=False, show_diff=True)
                    output = text(theme.render(actions, mode))
                    assert len(output.splitlines()) == 4, (lang, width, output)
                    assert all(theme.cells(row) <= width and reference in row for row in output.splitlines())


@pytest.mark.parametrize("width", [50, 80])
def test_review_commands_keep_the_full_id_when_short_ids_collide(rich_tty, capsys, width, monkeypatch, tmp_path):
    item = proposal(DIFF)
    other = "patch_" + "c" * 8 + "d" * 24
    monkeypatch.setattr(patch_ui, "matching_patch_ids", lambda *args: [item.patch_id, other])
    rich_tty(width=width)
    patch_ui._show_result(item, data_dir=tmp_path)
    out = capsys.readouterr().out
    commands = [line.strip() for line in out.splitlines() if re.match(r"\s*/", line)]
    assert len(commands) == 4
    for command, line in zip(("/patches", "/test", "/apply", "/discard"), commands):
        assert line.startswith(command + " " + item.patch_id)
    assert other not in out and all(theme.cells(row) <= width for row in out.splitlines())


def test_rejected_proposals_do_not_suggest_running_applying_or_discarding(rich_tty, capsys):
    rich_tty(width=50)
    patch_ui._show_result(proposal(DIFF, "REJEITADO"))
    out = capsys.readouterr().out
    assert not any(command in out for command in ("/test ", "/apply ", "/discard "))


def test_initial_proposal_shows_paths_once_and_keeps_the_code_and_git_metadata(rich_tty, capsys):
    rich_tty(width=80)
    patch_ui._show_result(proposal(DIFF))
    out = capsys.readouterr().out
    assert out.count("src/alpha.py") == out.count("other.txt") == 1
    assert "src/alpha.py  +3 -2" in out and "other.txt  +1 -1" in out
    assert "diff --git" not in out and "--- a/" not in out and "+++ b/" not in out
    assert "index 1111111..2222222 100644" in out and "@@ -9,3 +9,4 @@ function" in out
    assert "  10    -old" in out and "     10 +new" in out and "     11 +again" in out
    assert "\\ No newline at end of file" in out
    assert re.search(r"\+final\n\n +.*other\.txt", out)
    assert "/patches cccccccc" in out and "Nothing was applied" in out


@pytest.mark.parametrize("width", [40, 80])
def test_compact_proposal_keeps_header_like_code_and_new_file_status(rich_tty, capsys, width):
    rich_tty(width=width)
    diff = ("diff --git a/q.sql b/q.sql\n--- a/q.sql\n+++ b/q.sql\n@@ -1 +1 @@\n"
            "--- a/q.sql\n+++ b/q.sql\n"
            "diff --git a/new.py b/new.py\nnew file mode 100644\n--- /dev/null\n+++ b/new.py\n"
            "@@ -0,0 +1 @@\n+value = 1\n")
    patch_ui._show_result(proposal(diff))
    out = capsys.readouterr().out
    assert out.count("--- a/q.sql") == out.count("+++ b/q.sql") == 1
    assert "new file mode 100644" in out and "+value = 1" in out
    assert out.count("new.py") == 1 and "/dev/null" not in out
    assert "/patches cccccccc" in out
    assert all(theme.cells(line) <= width for line in out.splitlines())


def test_deleted_file_keeps_mode_and_removed_lines_in_a_proposal(rich_tty, capsys):
    rich_tty(width=40)
    diff = ("diff --git a/old.py b/old.py\ndeleted file mode 100644\n--- a/old.py\n+++ /dev/null\n"
            "@@ -1 +0,0 @@\n-old\n")
    patch_ui._show_result(proposal(diff))
    out = capsys.readouterr().out
    assert "deleted file mode 100644" in out and "old.py  +0 -1" in out
    assert "  1   -old" in out and "/dev/null" not in out
    assert "/patches cccccccc" in out


@pytest.mark.parametrize("rich, state", [(False, "VALIDADO"), (False, "REJEITADO"), (True, "REJEITADO")])
def test_redirected_and_rejected_results_keep_git_headers(rich, state, request, capsys):
    if rich:
        request.getfixturevalue("rich_tty")(width=80)
    assert theme.mode().rich == rich
    patch_ui._show_result(proposal(DIFF, state))
    out = capsys.readouterr().out
    assert "diff --git a/src/alpha.py b/src/alpha.py" in out and "--- a/src/alpha.py" in out
    assert "+++ b/other.txt" in out and "+final" in out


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
