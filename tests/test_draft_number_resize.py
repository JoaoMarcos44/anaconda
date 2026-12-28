"""The live code block number remains identifiable after a terminal resize."""

import re

import pytest

from anaconda_harness import i18n, live_code, motion, theme
from tests.test_waiting_preview import Screen, waiting


def _draft(number, tag):
    earlier = "".join(f"~~~\nprevious_{index}\n~~~\n" for index in range(1, number))
    body = "-before\n+after\n" if tag == "diff" else "print(123)\n"
    return earlier + f"~~~{tag}\n" + body + "unfinished"


def _text(row):
    return "".join(value for _, value in row)


def _numbers(heading):
    return re.findall(r"#(\d+)", heading)


@pytest.mark.parametrize("locale", ["en", "pt"])
@pytest.mark.parametrize("tag", ["", "python", "diff"], ids=["no-language", "python", "diff"])
@pytest.mark.parametrize("number", [2, 12])
def test_draft_number_survives_resize_and_restores_the_original_preview(locale, tag, number):
    screen = Screen(columns=80)
    with i18n.using(locale), waiting(screen) as progress:
        preview = live_code.Preview(progress, patch=False)
        preview.update(_draft(number, tag), complete=False)
        original_parts = tuple(progress._preview)
        original_edits = getattr(progress._preview, "edits", None)
        wide = motion._preview_lines(progress._preview, 80, 24, progress.m)
        wide_screen = screen.visible()[:-1]

        assert len(wide) == (3 if tag == "diff" else 2)
        assert _text(wide[0]).startswith(i18n.tr("Draft code"))
        assert _numbers(_text(wide[0])) == [str(number)]
        if tag:
            assert _text(wide[0]).endswith("Diff" if tag == "diff" else "Python")
        else:
            assert _text(wide[0]).endswith(f"#{number}")
        assert _numbers(wide_screen[0]) == [str(number)]

        for columns in (12, 6, 4):
            screen.columns = columns
            progress.tick()
            framed = motion._preview_lines(progress._preview, columns, 24, progress.m)
            assert len(framed) == len(wide)
            assert _numbers(_text(framed[0])) == [str(number)]
            assert screen.visible()[0] == _text(framed[0])
            assert all(theme.cells(_text(row)) < columns for row in framed)
            assert all(theme.cells(line) < columns for line in screen.visible())

        screen.columns = 80
        progress.tick()
        assert screen.visible()[:-1] == wide_screen
        assert motion._preview_lines(progress._preview, 80, 24, progress.m) == wide
        assert tuple(progress._preview) == original_parts
        assert getattr(progress._preview, "edits", None) == original_edits
    assert not screen.visible() and screen.cursor_visible


@pytest.mark.parametrize("locale", ["en", "pt"])
@pytest.mark.parametrize("tag", ["", "python", "diff"], ids=["no-language", "python", "diff"])
@pytest.mark.parametrize("number", [2, 12])
def test_tiny_widths_show_the_whole_number_or_no_number(locale, tag, number):
    screen = Screen(columns=80)
    with i18n.using(locale), waiting(screen) as progress:
        preview = live_code.Preview(progress, patch=False)
        preview.update(_draft(number, tag), complete=False)
        original_parts = tuple(progress._preview)
        original_edits = getattr(progress._preview, "edits", None)
        for columns in range(2, 16):
            framed = motion._preview_lines(progress._preview, columns, 24, progress.m)
            assert len(framed) == (3 if tag == "diff" else 2)
            heading = _text(framed[0])
            assert all(theme.cells(_text(row)) < columns for row in framed)
            if columns - 1 >= theme.cells(f"#{number}"):
                assert _numbers(heading) == [str(number)], (columns, heading)
            else:
                assert "#" not in heading and not any(char.isdecimal() for char in heading), (columns, heading)
        assert tuple(progress._preview) == original_parts
        assert getattr(progress._preview, "edits", None) == original_edits


@pytest.mark.parametrize("locale", ["en", "pt"])
@pytest.mark.parametrize("tag", ["", "python", "diff"], ids=["no-language", "python", "diff"])
def test_replaced_stream_updates_block_number_while_narrow(locale, tag):
    screen = Screen(columns=12)
    with i18n.using(locale), waiting(screen) as progress:
        preview = live_code.Preview(progress, patch=False)
        preview.update(_draft(2, tag), complete=False)
        assert _numbers(screen.visible()[0]) == ["2"]

        preview.update(_draft(12, tag), complete=False)
        progress.tick()
        assert _numbers(screen.visible()[0]) == ["12"]
        screen.columns = 80
        progress.tick()
        assert _numbers(screen.visible()[0]) == ["12"]
        screen.columns = 12
        progress.tick()
        assert _numbers(screen.visible()[0]) == ["12"]


@pytest.mark.parametrize("locale", ["en", "pt"])
@pytest.mark.parametrize("unicode", [True, False])
def test_compact_heading_retains_the_language_tone_and_exact_id_when_they_fit(locale, unicode):
    mode = theme.Mode(width=80, rich=True, unicode=unicode)
    with i18n.using(locale):
        dot = theme.glyph("dot", mode)
        title = i18n.tr("Draft code") + "  #128 " + dot + " Python"
        compact = i18n.tr("Draft") + " #128 " + dot + " Python"
        parts = [("class:brand", title), ("", "\n"), ("", "pass\n")]
        for label in (title, compact, "#128", "…" if unicode else "."):
            columns = theme.cells(label) + 1
            header, = motion._preview_lines(parts, columns, 2, mode)
            assert header == [("class:brand", label)]


@pytest.mark.parametrize("prefix", ["Draft code  #pending", "Draft code  #23a", "Status  #12"])
def test_other_headings_do_not_invent_a_copy_number(prefix):
    mode = theme.Mode(width=80, rich=True)
    styled = [("class:brand", prefix), ("", "\n")]
    header, = motion._preview_lines(styled, 7, 2, mode)
    assert "#" not in _text(header) and _text(header).startswith(prefix[:4])
