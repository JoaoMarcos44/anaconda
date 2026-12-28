"""A resized terminal must still show the line that changed, not just its gutter."""
import pytest

from anaconda_harness import motion, patch_ui, theme
from tests.test_waiting_preview import Screen, waiting


def _draft(mode, numbers=(100, 110, 120, 130), before="old", after="new"):
    patch = "diff --git a/b.py b/b.py\n--- a/b.py\n+++ b/b.py\n"
    for number in numbers:
        patch += f"@@ -{number} +{number} @@\n-{before}\n+{after}\n"
    return [("class:brand", "Draft  "), *patch_ui._diff_fragments(patch, mode, preview=True)]


def text(parts):
    return "".join(value for _, value in parts)


@pytest.mark.parametrize("unicode", [True, False])
@pytest.mark.parametrize("columns", [9, 10, 11, 12, 13, 14, 15])
def test_reflow_keeps_the_number_sign_and_complete_short_edit(columns, unicode):
    mode = theme.Mode(width=80, rich=True, unicode=unicode)
    fragments = _draft(mode)
    before = tuple(fragments)
    wide = motion._preview_lines(fragments, 80, 24, mode)
    header, *rows = motion._preview_lines(fragments, columns, 24, mode)
    assert "b.py" in text(header)
    assert len(rows) == 7
    for row, number, sign in zip(rows, (100, 110, 110, 120, 120, 130, 130), "+-+-+-+", strict=True):
        body, style = ("+new", "class:diff.add") if sign == "+" else ("-old", "class:diff.del")
        assert text(row).split() == [str(number), body]
        assert (style, body) in row and row[0][0] == "class:muted"
        assert theme.cells(text(row)) < columns
    assert tuple(fragments) == before
    assert motion._preview_lines(fragments, 80, 24, mode) == wide


@pytest.mark.parametrize("columns", [6, 7, 8, 9, 10, 11])
def test_a_line_number_is_never_clipped_into_a_different_number(columns):
    mode = theme.Mode(width=100, rich=True)
    parts = _draft(mode, numbers=(123456,), before="旧", after="新")
    header, old, new = motion._preview_lines(parts, columns, 20, mode)
    for row, body in [(old, "-旧"), (new, "+新")]:
        assert text(row).split() in ([body], ["123456", body])
        assert theme.cells(text(row)) < columns


@pytest.mark.parametrize("columns", [2, 3, 4, 5])
@pytest.mark.parametrize("unicode", [True, False])
def test_even_one_available_cell_keeps_the_edit_sign(columns, unicode):
    mode = theme.Mode(width=80, rich=True, unicode=unicode)
    parts = _draft(mode, numbers=(123456,), before="旧価格", after="新価格")
    _, old, new = motion._preview_lines(parts, columns, 5, mode)
    for row, sign, style in [(old, "-", "class:diff.del"), (new, "+", "class:diff.add")]:
        assert text(row).startswith(sign) and theme.cells(text(row)) < columns
        assert any(tone == style and value.startswith(sign) for tone, value in row)


@pytest.mark.parametrize("columns", [2, 4, 7, 9, 14])
def test_blank_source_rows_keep_a_whole_number_or_stay_blank(columns):
    from anaconda_harness.live_code import _code

    mode = theme.Mode(width=80, rich=True)
    parts = _code("Draft code", [(123456, ""), (123457, "pass")])
    wide = motion._preview_lines(parts, 80, 6, mode)
    _, blank, statement = motion._preview_lines(parts, columns, 6, mode)
    assert text(blank).strip() == ("123456" if columns >= 7 else "")
    assert theme.cells(text(blank)) < columns and theme.cells(text(statement)) < columns
    assert motion._preview_lines(parts, 80, 6, mode) == wide


@pytest.mark.parametrize("columns", [12, 13, 14, 15])
def test_unequal_number_widths_keep_the_changed_tail(columns):
    mode = theme.Mode(width=80, rich=True)
    shared = "invoice.products." * 4
    diff = ("diff --git a/b.py b/b.py\n--- a/b.py\n+++ b/b.py\n"
            f"@@ -9 +10000 @@\n-{shared}old\n+{shared}new\n")
    parts = patch_ui._diff_fragments(diff, mode, preview=True)
    original = tuple(parts)
    _, old, new = motion._preview_lines(parts, columns, 4, mode)
    for row, number, tail in [(old, "9", "old"), (new, "10000", "new")]:
        assert text(row).split()[0] == number
        assert text(row).endswith(tail) and theme.cells(text(row)) < columns
    assert tuple(parts) == original


def test_context_rows_preserve_both_positions_or_only_the_source_text():
    mode = theme.Mode(width=80, rich=True)
    diff = ("diff --git a/b.py b/b.py\n--- a/b.py\n+++ b/b.py\n"
            "@@ -98,2 +1199,2 @@\n abc\n-old\n+new\n")
    parts = patch_ui._diff_fragments(diff, mode, preview=True)
    for columns in (5, 8, 11, 12, 13, 14, 15, 18):
        _, context, old, new = motion._preview_lines(parts, columns, 5, mode)
        assert text(context).split() == (["98", "1199", "abc"] if columns >= 13 else ["abc"])
        assert text(old).endswith("-old") and text(new).endswith("+new")
        assert all(theme.cells(text(row)) < columns for row in (context, old, new))


def test_resizing_without_new_events_restores_the_original_code_and_cleans_up():
    screen = Screen(columns=80, rows=24)
    screen.lines, screen.row = ["earlier", ""], 1
    with waiting(screen) as progress:
        progress.preview(_draft(progress.m))
        original = screen.visible()[:-1]
        screen.columns = 12
        progress.tick()
        assert [s.split() for s in screen.visible()[2:-1]] == [s.split() for s in original[2:]]
        assert not screen.cursor_visible
        screen.columns = 80
        progress.tick()
        assert screen.visible()[:-1] == original
    assert screen.visible() == ["earlier"] and screen.cursor_visible
