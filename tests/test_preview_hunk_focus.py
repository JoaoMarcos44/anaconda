"""Live diff previews keep replacement pairs inside their original hunks."""

import json

import pytest

from anaconda_harness import live_code, motion, theme
from tests.test_waiting_preview import Screen, waiting


PREFIXES = tuple(f"{name}.total." * 5 for name in ("apples", "bananas", "cherries", "dates"))
FILE_HEADER = "diff --git a/b.py b/b.py\n--- a/b.py\n+++ b/b.py\n"
NO_NEWLINE = "\\ No newline at end of file\n"


def _response(hunks):
    return json.dumps({
        "justificativa": "Update the totals.",
        "arquivos_tocados": ["b.py"],
        "testes_novos": [],
        "riscos": [],
        "patch": FILE_HEADER + hunks,
    })


def _block(first_old_prefix=None):
    old = [prefix + f"old_{index}" for index, prefix in enumerate(PREFIXES)]
    if first_old_prefix is not None:
        old[0] = first_old_prefix + "old_0"
    new = [prefix + f"new_{index}" for index, prefix in enumerate(PREFIXES)]
    hunks = "@@ -50,4 +50,4 @@\n" + "".join(f"-{line}\n" for line in old)
    hunks += NO_NEWLINE + "".join(f"+{line}\n" for line in new) + NO_NEWLINE
    return hunks, old, new


def _body(row, style):
    return "".join(text for tone, text in row if tone == style)


def _screen_code(screen):
    return screen.visible()[1:-1]


def test_lone_removal_in_previous_hunk_does_not_steal_a_replacement():
    prefix = PREFIXES[0]
    hunks = ("@@ -1 +1,0 @@\n-unrelated\n"
             f"@@ -10 +9 @@\n-{prefix}old\n" + NO_NEWLINE
             + f"+{prefix}new\n" + NO_NEWLINE)
    response = _response(hunks)
    screen = Screen(columns=30)
    with waiting(screen) as progress:
        preview = live_code.Preview(progress, patch=True)
        parts = preview._parts(response, True)
        assert parts
        wide_before = motion._preview_lines(parts, 100, 24, progress.m)
        preview.update(response)

        shown = _screen_code(screen)
        assert len(shown) == 3
        assert shown[0].endswith("-unrelated")
        assert shown[1].endswith("old") and shown[2].endswith("new")
        assert all(theme.cells(row) < 30 for row in shown)
        assert not any("@@" in row or "No newline" in row for row in screen.visible())

        narrow = motion._preview_lines(parts, 30, 24, progress.m)[1:]
        assert _body(narrow[0], "class:diff.del") == "-unrelated"
        assert _body(narrow[1], "class:diff.del").endswith("old")
        assert _body(narrow[2], "class:diff.add").endswith("new")
        assert motion._preview_lines(parts, 100, 24, progress.m) == wide_before
        assert [_body(row, style) for row, style in zip(
            wide_before[1:], ("class:diff.del", "class:diff.del", "class:diff.add"), strict=True
        )] == ["-unrelated", "-" + prefix + "old", "+" + prefix + "new"]


def test_seven_recent_rows_keep_their_original_four_pairs_and_restore_on_resize():
    hunks, old, new = _block()
    response = _response(hunks)
    screen = Screen(columns=30)
    with waiting(screen) as progress:
        preview = live_code.Preview(progress, patch=True)
        parts = preview._parts(response, True)
        assert parts
        wide_before = motion._preview_lines(parts, 100, 24, progress.m)
        preview.update(response)

        shown = _screen_code(screen)
        narrow = motion._preview_lines(parts, 30, 24, progress.m)[1:]
        expected = [("-", f"old_{index}") for index in range(1, 4)]
        expected += [("+", f"new_{index}") for index in range(4)]
        assert len(shown) == len(narrow) == len(expected) == 7
        for line, row, (sign, tail) in zip(shown, narrow, expected, strict=True):
            style = "class:diff.del" if sign == "-" else "class:diff.add"
            assert _body(row, style).startswith(sign)
            assert _body(row, style).endswith(tail) and line.endswith(tail)
            assert theme.cells(line) < 30
        assert not any("No newline" in line for line in screen.visible())

        screen.columns = 100
        progress.tick()
        originals = ["-" + value for value in old[1:]] + ["+" + value for value in new]
        assert all(line.endswith(value) for line, value in zip(_screen_code(screen), originals, strict=True))
        assert motion._preview_lines(parts, 100, 24, progress.m) == wide_before
        screen.columns = 30
        progress.tick()
        assert _screen_code(screen) == shown


@pytest.mark.parametrize("boundary", ["hunk", "context"])
def test_unpaired_lines_keep_their_prefix_across_a_boundary(boundary):
    prefix = PREFIXES[0]
    if boundary == "hunk":
        hunks = f"@@ -3 +3,0 @@\n-{prefix}old\n@@ -10,0 +10 @@\n+{prefix}new\n"
    else:
        hunks = f"@@ -3,2 +3,2 @@\n-{prefix}old\n unchanged\n+{prefix}new\n"
    response = _response(hunks)
    screen = Screen(columns=30)
    with waiting(screen) as progress:
        preview = live_code.Preview(progress, patch=True)
        parts = preview._parts(response, True)
        assert parts
        preview.update(response)
        shown = _screen_code(screen)
        rows = motion._preview_lines(parts, 30, 24, progress.m)[1:]
        assert len(shown) == len(rows) == (2 if boundary == "hunk" else 3)
        if boundary == "context":
            assert "unchanged" in shown[1]
        for row, sign, style, tail in (
            (rows[0], "-", "class:diff.del", "old"),
            (rows[-1], "+", "class:diff.add", "new"),
        ):
            body = _body(row, style)
            assert body.startswith(sign + prefix[:10])
            assert body.endswith("…") and tail not in body


@pytest.mark.parametrize("language", ["diff", "patch"])
def test_chat_diff_uses_the_replacement_outside_the_visible_window(language):
    hunks, old, new = _block()
    text = f"```{language}\n" + hunks.replace(NO_NEWLINE, "") + "```\n"
    screen = Screen(columns=30)
    with waiting(screen) as progress:
        live_code.Preview(progress, patch=False).update(text)
        shown = _screen_code(screen)
        values = ["-" + value for value in old[1:]] + ["+" + value for value in new]
        assert len(shown) == 7
        for line, value in zip(shown, values, strict=True):
            assert line.split()[1].startswith(value[0]) and line.endswith(value[-5:])
        screen.columns = 100
        progress.tick()
        assert all(line.endswith(value) for line, value in zip(_screen_code(screen), values, strict=True))


def test_changing_only_an_offscreen_partner_redraws_the_preview(monkeypatch):
    initial, _, _ = _block()
    changed, _, _ = _block(first_old_prefix="zucchini.total." * 5)
    screen = Screen(columns=30)
    writes = []
    write = screen.write

    def record(text):
        writes.append(text)
        write(text)

    monkeypatch.setattr(screen, "write", record)
    with waiting(screen) as progress:
        preview = live_code.Preview(progress, patch=True)
        preview.update(_response(initial))
        before = _screen_code(screen)
        assert len(before) == 7
        writes.clear()

        preview.update(_response(changed))
        after = _screen_code(screen)
        assert any("b.py" in text for text in writes)
        assert len(after) == 7
        assert before[3].endswith("new_0")
        assert "+apples.total." in after[3] and "new_0" not in after[3]
        assert before[:3] + before[4:] == after[:3] + after[4:]
