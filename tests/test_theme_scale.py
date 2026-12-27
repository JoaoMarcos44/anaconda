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
