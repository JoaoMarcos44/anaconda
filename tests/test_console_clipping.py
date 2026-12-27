"""Clipping a long scope must not copy or cache every intermediate label."""
import pytest
from prompt_toolkit.utils import get_cwidth

from anaconda_harness import console_hints as hints


def _text(fragments):
    return "".join(text for _, text in fragments)


@pytest.mark.parametrize("width", [-2, 0])
@pytest.mark.parametrize("mark", [".", "\u2026"])
def test_empty_columns_have_no_room_even_for_a_marker(width, mark):
    value = "a/long/name"
    fragments = [("path", value)]
    assert hints.fit_left(fragments, width, ellipsis=mark) == []
    assert _text(hints.fit_fragments(fragments, width, ellipsis=mark)) == ""
    for left in (False, True):
        assert hints.cut_right(value, width, left=left, ellipsis=mark) == ""


@pytest.mark.parametrize("left", [False, True])
def test_cropping_a_combining_sequence_takes_linear_work(monkeypatch, left):
    word = "e" + "\u0301" * 4096
    path = ("middle/" + word) if left else (word + "/middle")
    visited = 0

    def measured(text):
        nonlocal visited
        visited += len(text)
        assert visited <= len(path) * 4
        return get_cwidth(text)

    with monkeypatch.context() as patch:
        patch.setattr(hints, "get_cwidth", measured)
        result = hints.cut_right(path, 3, left=left, ellipsis=".")
    assert result == ("./" + word if left else word + "/.")


@pytest.mark.parametrize("mark", [".", "\u2026"])
def test_clipping_does_not_move_a_discarded_glyphs_accent_onto_the_marker(mark):
    parts = [("dir", "src/\u754c"), ("accent", "\u0301"), ("leaf", "abc")]
    assert hints.fit_left(parts, 4, ellipsis=mark) == [("class:muted", mark), ("leaf", "abc")]
    assert hints.cut_right(_text(parts), 4, left=True, ellipsis=mark) == mark + "abc"
    assert hints.fit_left(parts, 6, ellipsis=mark) == [
        ("class:muted", mark), ("dir", "\u754c"), ("accent", "\u0301"), ("leaf", "abc")
    ]


@pytest.mark.parametrize("mark", [".", "\u2026"])
def test_styled_and_plain_clipping_agree_when_each_cell_has_its_own_style(mark):
    word = "root/sources/\u0142\u00f3d\u017a/\u65e5\u672c/loja/e\u0301.c"
    parts = [(str(index), char) for index, char in enumerate(word)]
    for width in range(1, get_cwidth(word) + 3):
        for left, clip in ((True, hints.fit_left), (False, hints.fit_fragments)):
            fitted = clip(parts, width, ellipsis=mark)
            result = hints.cut_right(word, width, left=left, ellipsis=mark)
            assert get_cwidth(result) <= width
            assert _text(fitted) == result
            if get_cwidth(word) <= width:
                assert fitted == parts
            elif left:
                assert fitted[0] == ("class:muted", mark)
                assert all(parts[int(s)] == (s, t) for s, t in fitted[1:])
            else:
                assert result.endswith(mark)


@pytest.mark.parametrize("left", [False, True])
def test_cropping_does_not_measure_every_partial_path_as_a_new_string(monkeypatch, left):
    seen = set()

    def measured(text):
        if len(text) > 1:
            seen.add(text)
        return get_cwidth(text)

    monkeypatch.setattr(hints, "get_cwidth", measured)
    name = "cart/prices/seasonal/local/pricing.py"
    hints.cut_right(name, 25, left=left)
    assert seen <= {name}


def test_prefix_keeps_an_accent_in_the_next_style_even_with_no_more_visible_cells():
    parts = [("path", "fe"), ("name", "\u0301rias.txt")]
    result = hints.fit_fragments(parts, 3, ellipsis=".")
    assert result == [("path", "fe"), ("name", "\u0301.")]
    assert _text(result) == hints.cut_right(_text(parts), 3, ellipsis=".")


@pytest.mark.parametrize("left", [False, True])
def test_one_column_is_for_the_marker_alone_when_clipping(left):
    parts = [("accent", "\u0301"), ("path", "abcdef"), ("accent", "\u0301")]
    fitted = hints.fit_left(parts, 1) if left else hints.fit_fragments(parts, 1)
    assert _text(fitted) == hints.cut_right(_text(parts), 1, left=left) == "\u2026"
