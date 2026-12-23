"""The game keeps its shape while its colours show direction and food pickups."""

import pytest

from anaconda_harness import motion, theme


_CASES = ((True, False, 24, 5), (True, True, 12, 3), (False, False, 8, 5), (False, True, 4, 3))
_BLOCKS = " ▘▝▀▖▌▞▛▗▚▐▜▄▙▟█"
_FOOD = "▪*"


def _cycle(unicode, compact, period):
    mode = theme.Mode(rich=True, color=True, unicode=unicode)
    return ["".join(cell for _, cell in motion.snake_frame(tick, mode, compact=compact))
            for tick in range(period)]


def _squares(text):
    return {
        (2 * column + bit % 2, bit // 2)
        for column, cell in enumerate(text.replace("▪", " "))
        for bit in range(4)
        if _BLOCKS.index(cell) & (1 << bit)
    }


def _ends(frames, tick, unicode):
    text = frames[tick % len(frames)]
    if not unicode:
        head = text.index("o")
        body = [column for column, cell in enumerate(text) if cell in "#o"]
        return head, max(body, key=lambda column: abs(column - head))
    current = _squares(text)
    before = _squares(frames[(tick - 1) % len(frames)])
    after = _squares(frames[(tick + 1) % len(frames)])
    head, = current - before
    tail, = current - after
    return head[0] // 2, tail[0] // 2


@pytest.mark.parametrize("unicode,compact,period,width", _CASES)
def test_game_width_and_cycle_are_unchanged(unicode, compact, period, width):
    frames = _cycle(unicode, compact, period)
    assert len(set(frames)) == period
    for color in (False, True):
        mode = theme.Mode(rich=True, color=color, unicode=unicode)
        for tick, expected in enumerate(frames):
            frame = motion.snake_frame(tick, mode, compact=compact)
            assert "".join(cell for _, cell in frame) == expected
            assert theme.cells(expected) == width
            assert unicode or expected.isascii()
            assert frame == motion.snake_frame(tick + period, mode, compact=compact)


@pytest.mark.parametrize("unicode,compact,period,width", _CASES)
def test_direction_is_visible_from_dark_tail_to_bright_head(unicode, compact, period, width):
    frames = _cycle(unicode, compact, period)
    mode = theme.Mode(rich=True, color=True, unicode=unicode)
    saw_head = saw_tail = False
    for tick in range(period):
        frame = motion.snake_frame(tick, mode, compact=compact)
        head, tail = _ends(frames, tick, unicode)
        head_style, tail_style = frame[head][0], frame[tail][0]
        if head_style != "class:scale.4":
            assert head_style == "class:scale.2"
            saw_head = True
        if tail != head and tail_style != "class:scale.4":
            assert tail_style == "class:scale.0"
            saw_tail = True
        assert all(style.removeprefix("class:") in theme.TOKENS for style, _ in frame)
    assert saw_head and saw_tail


@pytest.mark.parametrize("unicode,compact,period,width", _CASES)
def test_pickup_sends_one_brief_gold_glint_from_head_toward_tail(unicode, compact, period, width):
    frames = _cycle(unicode, compact, period)
    mode = theme.Mode(rich=True, color=True, unicode=unicode)
    events = {
        tick for tick, text in enumerate(frames)
        if any(cell in _FOOD for cell in frames[tick - 1]) and not any(cell in _FOOD for cell in text)
    }
    assert len(events) == 2
    saw_continuation = False
    saw_unlit_frame = False
    for tick in range(period):
        frame = motion.snake_frame(tick, mode, compact=compact)
        glints = [column for column, (style, cell) in enumerate(frame)
                  if style == "class:scale.4" and cell not in _FOOD + " "]
        age = next((age for age in range(3) if (tick - age) % period in events), None)
        expected_glint = age == 0 if compact and not unicode else age is not None
        assert len(glints) == int(expected_glint)
        saw_unlit_frame |= not glints
        assert all(style == "class:scale.4" for style, cell in frame if cell in _FOOD)
        head, tail = _ends(frames, tick, unicode)
        if tick in events:
            assert glints == [head]
        elif age == 1 and glints:
            assert glints[0] != head
            saw_continuation = True
        elif age == 2 and glints:
            assert glints == [tail]
    assert saw_unlit_frame
    assert saw_continuation or (compact and not unicode)
