"""Deterministic work bounds for large unbroken terminal output."""
import pytest

from anaconda_harness import theme


@pytest.mark.parametrize("hard", [False, True])
def test_large_token_work_is_bounded(monkeypatch, hard):
    token = ("abc/界e\u0301\\" * 4096) + "end"
    measured = 0
    char_cells = theme._char_cells

    def count(char):
        nonlocal measured
        measured += 1
        assert measured <= 8 * len(token)
        return char_cells(char)

    with monkeypatch.context() as patch:
        patch.setattr(theme, "_char_cells", count)
        lines = theme.wrap(token, 17, hard=hard)
    assert "".join(lines) == token
    assert all(0 < theme.cells(line) <= 17 for line in lines)


@pytest.mark.parametrize("hard", [False, True])
def test_long_combining_sequence_stays_on_its_base(hard):
    first = "a" + "\u0301" * 1024
    text = first + "bcdefgh界"
    fragments = theme.render([theme.Line(text, hard=hard, data=True)], theme.Mode(True, width=8))
    lines = "".join(t for _, t in fragments).splitlines()
    assert lines == [first + "bcdefgh", ("┆" if hard else "") + "界"]


@pytest.mark.parametrize("count", [12, 18, 4096])
def test_mixed_break_spaces_do_not_hide_the_rest_of_a_line(count):
    mode = theme.Mode(True, width=8)
    block = theme.Line("A" + "\u3000" * 3 + " " * count + "B", data=True)
    assert theme.render_text([block], mode) == "A\nB\n"
    block = theme.Line(" " * count + "abcdefghi", data=True)
    assert theme.render_text([block], mode) == "abcdefgh\n    i\n"


@pytest.mark.parametrize("width", [40, 80, 100, 512, 2048])
def test_a_paragraph_of_short_words_has_linear_measurement_cost(monkeypatch, width):
    words = ["na", "a\u0301", "\u754c", "na\u00e7\u00e3o", "de", "e", "do"] * 2000
    paragraph = " ".join(words)
    char_cells = theme._char_cells
    visits = 0

    def count(char):
        nonlocal visits
        visits += 1
        assert visits <= 3 * len(paragraph)
        return char_cells(char)

    with monkeypatch.context() as patch:
        patch.setattr(theme, "_char_cells", count)
        lines = theme.wrap(paragraph, width)
    assert " ".join(lines) == paragraph
    assert all(0 < theme.cells(line) <= width for line in lines)
    for current, following in zip(lines, lines[1:]):
        assert theme.cells(current + " " + following.split()[0]) > width


def test_ascii_cells_match_the_terminal_including_controls():
    from prompt_toolkit.utils import get_cwidth

    for code in range(128):
        text = "a" + chr(code) + "b"
        assert theme.cells(text) == get_cwidth(text), code
    assert theme.cells("") == 0


@pytest.mark.parametrize("text,width,expected", [
    ("a  b   c", 5, ["a  b", " c"]),
    ("  a b  \n  c", 5, ["  a b", "  c"]),
    ("tag x y z  ", 9, ["tag x y z"]),
    ("  paragraph\n\n   ", 40, ["  paragraph", "", "   "]),
    ("\u2022 one/two/three/four last", 12, ["\u2022 one/two/", "three/four", "last"]),
    ("\u2022 " + "a\u0301" * 15 + " end", 12, ["\u2022 " + "a\u0301" * 10, "a\u0301" * 5 + " end"]),
])
def test_short_words_preserve_indentation_and_long_bullets(text, width, expected):
    assert theme.wrap(text, width) == expected


@pytest.mark.parametrize("length", [4094, 4095, 4096, 4097, 8192, 13013])
def test_word_batches_keep_empty_tokens_paths_and_indentation(length):
    for fragment in ("x", " ", "\u754c", "a\u0301", "pkg/"):
        paragraph = " start  " + fragment * length + "   mid " + "a  b " * length + " end  "
        assert list(theme._words(paragraph)) == paragraph.split(" ")


@pytest.mark.parametrize("width", [1, 2, 8, 17, 80, 4096])
def test_hard_wrapping_does_not_measure_the_first_character_of_every_line_twice(monkeypatch, width):
    text = "\u00e1a\u0301\u754c \u7247\u4eee\u540d\t" * 1200
    measure = theme._char_cells
    count = 0

    def visit(char):
        nonlocal count
        count += 1
        return measure(char)

    with monkeypatch.context() as patch:
        patch.setattr(theme, "_char_cells", visit)
        lines = theme.wrap(text, width, hard=True)
    assert count <= len(text)
    assert "".join(lines) == text
    assert all(row and (theme.cells(row) <= width or len(row) == 1) for row in lines)
    for left, right in zip(lines, lines[1:]):
        assert theme.cells(left + right[0]) > width


@pytest.mark.parametrize("width,text,expected", [
    (1, "\u754c\n\n\u30ef ", ["\u754c", "", "\u30ef", " "]),
    (2, "a\u0301\u0301\u30ad\u0308ab", ["a\u0301\u0301", "\u30ad\u0308", "ab"]),
    (3, " \u754c\u0308 \u754c \n", [" \u754c\u0308", " \u754c", " ", ""]),
    (4, "a\u0301bc\u00f1\x00d", ["a\u0301bc\u00f1\x00", "d"]),
])
def test_hard_wrap_preserves_literal_cells_spaces_and_empty_lines(width, text, expected):
    assert theme.wrap(text, width, hard=True) == expected
