"""One renderer, two modes: the visual language of the ANACONDA terminal.

Modes (resolved per stream, at call time, by :func:`mode`):

* ``rich``: the stream is a real TTY and ``TERM`` is not ``dumb``. Nothing else
  turns it on: ``FORCE_COLOR`` is ignored, so pipes, files, StringIO, capsys and
  redirect_stdout are always ``plain`` (no ANSI, no prompt_toolkit, no human views).
* ``plain``: everything else.
* ``color``: rich and ``NO_COLOR`` unset or empty (rich without colour keeps the layout).
* ``unicode``: the stream encoding encodes every glyph; otherwise ASCII fallbacks.
* ``width``: ``min(shutil.get_terminal_size().columns, 100)`` (honours ``COLUMNS``), one less on Windows.

Blocks (frozen dataclasses). Every string a block receives goes through
``display.safe_text`` (idempotent). Note and Line keep newlines. On Item, Note and
Line, ``data=True`` skips translation while preserving escaping and wrapping. Plain output is
the exact text the legacy ``print()`` calls produced:

=====================================  ==========================================
block                                  plain output (one ``print`` each)
=====================================  ==========================================
``Title(text, note="", lead=True,      level 1: ``"\\n" + text`` (+ ``" · " + note``),
level=1)``                             no leading newline when ``lead=False``.
                                       level 2: ``text`` (+ ``" · " + note``), never
                                       a leading newline, whatever ``lead`` says
``Field(label, value, indent="",       ``f"{indent}{label}: {value}"`` (tone: "",
tone="")``                             ok, warn, error, info, muted; rich only)
``Item(text, indent="  ")``            ``f"{indent}- {text}"``
``Note(text, kind="")``                ``text`` (kind: "", ok, warn, error, info)
``Line(text, style="", hard=False)``   ``text`` (style: any token, e.g. diff.add)
``Commands(rows, column=29,            ``f"{indent}{usage:<column} {description}"``
indent="  ", stack=False,              per ``(usage, description)`` row; with
fixed=False)``                         ``stack``, a usage of ``column`` chars or
                                       more prints alone and the description
                                       goes below, at the description column
``Spans(parts, hang=0)``               ``"".join(text for style, text in parts)``
                                       (parts: ``(token, text)``; rich wraps with
                                       ``hang`` cells of continuation indent)
``Meter(used, total, label="",         nothing: meters exist only in rich mode
indent="  ")``
=====================================  ==========================================

Rich layout (no rendered line exceeds ``mode.width`` cells, down to 8 columns;
data is never truncated, it wraps):

* ``Title`` level 1: blank line (``lead``), ``▸`` marker, bold text, note muted.
  Level 2 (subtitle): no marker, bold, no colon, note (e.g. a count) muted on the
  same line; a blank line before it when ``lead`` and the previous block is not a
  Title. Put the content under it with ``Item`` or ``Field(indent="  ")``.
* ``Field``: no colon; labels muted (``label`` token). Every Field with the same
  indent in one ``render``/``emit`` call shares one value column (the widest label,
  capped at 22 cells and at 2/5 of the width), even when Items, Notes, Lines, Meters or level-2 Titles sit
  between them; a level-1 Title starts a new alignment scope. A label over the cap
  goes on its own line and the value below, at the value column. ``tone`` ok,
  warn, error or info puts a coloured ``✓``/``!``/``✗``/``•`` glued to the value
  (it never wraps alone): this is the one rule for a state glyph on a value
  (``Rótulo  ✓ valor``). Conclusions are ``Note(kind=...)`` on their own line.
* ``Item``: ``  • text`` with a muted bullet, hanging indent.
* ``Note``: coloured glyph + default text, hanging indent.
* ``Line``: prose, wrapped by word; continuation lines keep the text's leading
  indent. ``hard=True`` (code, diffs, test output) breaks by cell, keeps every
  character and the line style, and starts each continuation with a muted ``┆``
  (ASCII ``:``) in the sign column, so it never reads as a context line.
* ``Commands``: usage name in ``accent``, parameters muted, description in the
  default colour. Column 1 is ``min(column, longest usage)``, or exactly
  ``column`` with ``fixed=True`` (one column for several tables); a usage that
  does not fit prints alone and its description goes below, at column 2. Below
  24 cells of description everything stacks, unless ``compact=True`` and every
  short description fits its column.
* ``Meter``: ``▕███░░░░░░░▏ 7%``, placed at the value column of the last Field
  before it (else at its ``indent``); the fill is accent, warn from 80% and error
  from 100%. Omitted when the bar does not fit the width.

Public API: ``Mode`` (``Mode(rich, color=False, unicode=True, width=100)``),
``mode(stream=None)``, the blocks above,
``render(blocks, m) -> list[(style, text)]`` (prefer it in tests to check styles),
``render_text(blocks, m) -> str``, ``emit(*blocks, stream=None, flush=False)``,
``emit_fragments(fragments, stream=None, flush=False)`` (print fragments made with
``render`` or by hand from our own tokens; flushes the stream before coloured
output so ``print()`` and ``emit`` never reorder), ``wrap(text, width, *, hard=False)
-> list[str]`` (word wrap by cells; ``hard`` breaks by cell; nothing is dropped),
``cells(text) -> int`` (terminal cells), ``glyph(name, m)``, ``STYLE`` (the single
prompt_toolkit ``Style`` with every token) and ``TOKENS``.
prompt_toolkit is imported lazily, only on the rich path.

Tests force rich mode with the ``rich_tty`` fixture of ``tests/conftest.py`` (it
patches ``theme._is_tty``; it does not use FORCE_COLOR)::

    def test_x(rich_tty, capsys):            # rich, no colour, 80 columns
        rich_tty(width=40)                   # reconfigure: color=, width=, unicode=
        ...                                  # returns the matching Mode

    @pytest.mark.parametrize("rich_tty", [{"width": 40, "color": True}], indirect=True)
    def test_y(rich_tty): ...
"""
from __future__ import annotations

import os
import shutil
import sys
from dataclasses import dataclass, replace
from functools import lru_cache
from typing import Iterable, TextIO

from .display import safe_text
from .i18n import tr, tr_field, usage as tr_usage

MAX_WIDTH = 100
MIN_WIDTH = 8
FIELD_LABEL_CAP = 22
METER_CELLS = 10
MIN_DESCRIPTION = 24  # below this, command tables stack usage over description
MIN_VALUE = 8  # fewer cells than this after the label column: the value goes below the label
METER_WARN = 0.8
_GLUE = "\xa0"  # keeps a state glyph on the same line as its value while wrapping

TOKENS: dict[str, str] = {
    "brand": "bold ansigreen",
    "title": "bold",
    "accent": "ansigreen",
    "emphasis": "italic",
    "label": "ansibrightblack",
    "muted": "ansibrightblack",
    "ok": "ansigreen",
    "warn": "ansiyellow",
    "error": "ansired",
    "info": "ansicyan",
    "diff.add": "ansigreen",
    "diff.del": "ansired",
    "diff.hunk": "ansicyan",
    # Brand and progress gradient; contrast >= 3:1 on #0c0c0c and #ffffff (see tests)
    "scale.0": "#0e7a4b",
    "scale.1": "#23985a",
    "scale.2": "#4a9e4f",
    "scale.3": "#8a9a2e",
    "scale.4": "#a8862a",
}
SCALE_COUNT = 5


def scales(n: int) -> list[str]:
    """``n`` gradient tokens from ``scale.0`` to ``scale.4``."""
    return [f"scale.{i * SCALE_COUNT // max(n, 1)}" for i in range(n)]

# Bars with their own background: hex fg+bg pairs, contrast >= 4.5:1 (see tests).
BAR_STYLES: dict[str, str] = {
    "prompt": "bold ansigreen",
    "frame.border": "ansibrightblack",
    "bottom-toolbar": "noreverse #d0dbd3 bg:#1c2420",
    "bottom-toolbar.key": "noreverse bold #7ee2a0 bg:#1c2420",
    "bottom-toolbar.value": "noreverse bold #ffffff bg:#1c2420",
    "bottom-toolbar.muted": "noreverse #9aa8a0 bg:#1c2420",
    "completion-menu.completion": "#d0dbd3 bg:#1c2420",
    "completion-menu.completion.current": "bold #0b1a10 bg:#7ee2a0",
    "completion-menu.meta.completion": "#a7b4ac bg:#24302a",
    "completion-menu.meta.completion.current": "#0b1a10 bg:#7ee2a0",
}

_GLYPHS: dict[str, tuple[str, str]] = {
    "bullet": ("•", "-"), "dot": ("·", "|"), "rule": ("─", "-"), "prompt": ("›", ">"),
    "crow": ("🐦‍⬛", "('v')"),
    "ok": ("✓", "ok"), "error": ("✗", "x"), "warn": ("!", "!"), "info": ("•", "-"),
    "ellipsis": ("…", "..."), "marker": ("▸", ">"), "diamond": ("◆", ">"),
    "meter.full": ("█", "#"), "meter.empty": ("░", "."), "meter.left": ("▕", "["),
    "meter.right": ("▏", "]"), "cont": ("┆", ":"),
}
_UNICODE_SAMPLE = "".join(pair[0] for pair in _GLYPHS.values()) + "┌┐└┘◢•▼◣╲╱▀▄▌▐▖▗▘▙▛▜▝▟▪"
_STATES = ("ok", "warn", "error", "info")


@lru_cache(maxsize=1)
def _style():
    from prompt_toolkit.styles import Style
    return Style.from_dict({**TOKENS, **BAR_STYLES})


@lru_cache(maxsize=1)
def _mono_style():
    """1-bit colour (NO_COLOR): the bars keep reverse video instead of their own background."""
    from prompt_toolkit.styles import Style
    mono = {key: "reverse bold" if key.endswith((".key", ".value")) else "reverse"
            for key in BAR_STYLES if key.startswith("bottom-toolbar")}
    # Without colour the selected completion would look like the others.
    mono.update({"completion-menu.completion.current": "reverse bold",
                 "completion-menu.meta.completion.current": "reverse bold"})
    return Style.from_dict({**TOKENS, **BAR_STYLES, **mono})


def style_for(no_color: bool):
    """The prompt style: ``STYLE``, or its reverse-video bar variant without colour."""
    return _mono_style() if no_color else _style()


def __getattr__(name: str):
    if name == "STYLE":  # lazy: importing theme must not import prompt_toolkit
        return _style()
    raise AttributeError(name)


@dataclass(frozen=True)
class Mode:
    rich: bool
    color: bool = False
    unicode: bool = True
    width: int = MAX_WIDTH


def _is_tty(stream) -> bool:
    try:
        return bool(stream.isatty())
    except (AttributeError, OSError, ValueError):
        return False


def supports_glyphs(encoding: str | None) -> bool:
    """Check the character set shared by text streams and prompt_toolkit outputs."""
    if not encoding:
        return True  # in-memory text streams accept any str
    try:
        _UNICODE_SAMPLE.encode(encoding)
    except (UnicodeEncodeError, LookupError):
        return False
    return True


def _encodes_glyphs(stream) -> bool:
    return supports_glyphs(getattr(stream, "encoding", None))


def mode(stream: TextIO | None = None) -> Mode:
    """Resolve the display mode for ``stream`` (default: ``sys.stdout`` right now)."""
    stream = sys.stdout if stream is None else stream
    dumb = os.environ.get("TERM", "").strip().casefold() == "dumb"
    rich = _is_tty(stream) and not dumb
    color = rich and not os.environ.get("NO_COLOR")
    # A Windows console may start a new line after its last column, which leaves a blank line in the text.
    columns = shutil.get_terminal_size().columns - (sys.platform == "win32")
    width = max(MIN_WIDTH, min(columns, MAX_WIDTH))
    return Mode(rich=rich, color=color, unicode=_encodes_glyphs(stream), width=width)


def glyph(name: str, m: Mode) -> str:
    """Unicode glyph, or its ASCII fallback when the stream cannot encode it."""
    unicode, ascii_ = _GLYPHS[name]
    return unicode if m.unicode else ascii_


# ---------------------------------------------------------------- blocks


@dataclass(frozen=True)
class Title:
    text: object
    note: object = ""
    lead: bool = True
    level: int = 1  # 2: subtitle (rich: no marker; plain: no leading newline)


@dataclass(frozen=True)
class Field:
    label: object
    value: object
    indent: str = ""
    tone: str = ""  # rich only: ok/warn/error/info add a coloured glyph; muted dims the value
    data: bool = False  # a value from a record or a file: only the label follows the interface language
    hard: bool = False  # wrap literal values by cell so spaces inside a path survive a line break


@dataclass(frozen=True)
class Item:
    text: object
    indent: str = "  "
    data: bool = False


@dataclass(frozen=True)
class Note:
    text: object
    kind: str = ""
    data: bool = False


@dataclass(frozen=True)
class Line:
    text: object
    style: str = ""
    hard: bool = False  # rich: break by cell with a continuation marker (code, diffs)
    data: bool = False


@dataclass(frozen=True)
class Commands:
    rows: tuple[tuple[object, object], ...]
    column: int = 29
    indent: str = "  "
    stack: bool = False  # plain: a usage that fills the column no longer glues to its description
    fixed: bool = False  # rich: column 1 is exactly ``column`` (align several tables)
    data: bool = False  # numbered model IDs in the first column are not command syntax
    compact: bool = False  # allow a narrower column when all descriptions fit


@dataclass(frozen=True)
class Spans:
    """One line of styled parts ``(token, text)``; tokens come from our code, never from data."""
    parts: tuple[tuple[str, object], ...]
    hang: int = 0
    data: bool = False  # source code, an answer or a quote: shown as it is in every interface language


@dataclass(frozen=True)
class Meter:
    used: float
    total: float
    label: object = ""
    indent: str = "  "


Block = Title | Field | Item | Note | Line | Commands | Meter | Spans
Fragments = list[tuple[str, str]]
_NL = ("", "\n")


# ---------------------------------------------------------------- text helpers


@lru_cache(maxsize=4096)
def _char_cells(char: str) -> int:
    from wcwidth import wcwidth  # prompt_toolkit's own measure, without importing prompt_toolkit
    return max(0, wcwidth(char))  # control characters measure -1, as in prompt_toolkit.utils.get_cwidth


def cells(text: str) -> int:
    """Terminal cells taken by ``text`` (the same count as ``prompt_toolkit.utils.get_cwidth``)."""
    if text.isascii() and text.isprintable():
        return len(text)
    return sum(_char_cells(char) for char in text)


def _cell_end(text: str, start: int, limit: int) -> int:
    """Advance by cells without copying the remaining suffix on each line."""
    used = 0
    for index in range(start, len(text)):
        used += _char_cells(text[index])
        if used > limit and index > start:
            return index
    return len(text)


def _split_cells(text: str, limit: int) -> tuple[str, str]:
    end = _cell_end(text, 0, limit)
    return text[:end], text[end:]


def _hard_wrap(text: str, width: int) -> list[str]:
    lines = []
    for para in text.split("\n"):
        # A single code point occupies at most two terminal cells.
        if len(para) * 2 <= width:
            lines.append(para)
            continue
        if para.isascii() and para.isprintable():
            lines.extend(para[i:i + width] for i in range(0, len(para), width))
            continue
        start = used = 0
        for index, size in enumerate(map(_char_cells, para)):
            used += size
            # An overwide character must still advance on a one-column line.
            if used > width and index > start:
                lines.append(para[start:index])
                start, used = index, size
        lines.append(para[start:])
    return lines


def _word_end(word: str, start: int, width: int) -> int:
    """Break at a path separator or a hyphen between words on a half-full line."""
    end = _cell_end(word, start, width)
    if end == len(word):
        return end
    slash = max(word.rfind("/", start, end), word.rfind("\\", start, end)) + 1
    if slash > start and cells(word[start:slash]) * 2 >= width:
        return slash
    dash = word.rfind("-", start, end)
    if dash > start and word[dash - 1].isalpha() and word[dash + 1].isalpha():
        if cells(word[start:dash + 1]) * 2 >= width:
            return dash + 1
    return end


def _words(text: str) -> Iterable[str]:
    """Split on literal spaces without allocating every word of a long paragraph at once."""
    start = 0
    while (end := text.find(" ", start + 4096)) >= 0:
        yield from text[start:end].split(" ")
        start = end + 1
    yield from text[start:].split(" ")


def _word_wrap(text: str, width: int) -> list[str]:
    lines: list[str] = []
    for para in text.split("\n"):
        start = len(lines)
        parts: list[str] = []
        used = 0
        for word in _words(para):
            # Measure only the new word. Empty parts represent literal spaces.
            size = cells(word)
            needed = used + (1 if parts else 0) + size
            if needed <= width:
                parts.append(word)
                used = needed
                continue
            current = " ".join(parts)
            if trimmed := current.strip():
                if size > width and width - used > 8 and cells(trimmed) == 1:
                    # A bullet keeps the beginning of a word that no line can hold.
                    end = _word_end(word, 0, width - used - 1)
                    current = f"{current} {word[:end]}"
                    word = word[end:]
                lines.append(current.rstrip())
            if size > width:
                offset = 0
                while (end := _word_end(word, offset, width)) < len(word):
                    lines.append(word[offset:end])
                    offset = end
                word = word[offset:]
                size = cells(word)
            parts = [word]
            used = size
        current = " ".join(parts)
        if current.strip() or len(lines) == start:
            lines.append(current)
    return lines


def wrap(text: str, width: int, *, hard: bool = False) -> list[str]:
    """Wrap ``text`` to ``width`` cells, one list item per line, per ``\\n`` paragraph.

    By word (spaces at a break are dropped; a word wider than ``width`` breaks by
    cell), or by cell with ``hard=True`` (every character kept). Nothing else is dropped.
    """
    width = max(1, width)
    return (_hard_wrap if hard else _word_wrap)(text, width)


def _pad(text: str, width: int) -> str:
    return text + " " * max(0, width - cells(text))


def _runs(styles: list[str], text: str, start: int) -> Fragments:
    out: Fragments = []
    run = 0
    for offset in range(1, len(text)):
        if styles[start + offset] != styles[start + run]:
            out.append((styles[start + run], text[run:offset]))
            run = offset
    if text:
        out.append((styles[start + run], text[run:]))
    return out


def _lines(parts: Fragments, first: int, cont: int, *, para: int | None = None,
           hard: bool = False) -> list[tuple[str, Fragments]]:
    """Wrap styled ``parts`` into lines ``(kind, fragments)`` without newlines.

    ``kind`` is ``first`` (the first line), ``para`` (first line of a later ``\\n``
    paragraph) or ``cont`` (a wrapped continuation); each kind gets its own width.
    """
    widths = {"first": first, "cont": cont, "para": cont if para is None else para}
    text = "".join(t for _, t in parts)
    styles = [style for style, t in parts for _ in t]
    out: list[tuple[str, Fragments]] = []
    offset = 0
    for index, paragraph in enumerate(text.split("\n")):
        cursor, kind = 0, "first" if index == 0 else "para"
        while True:
            avail = max(1, widths[kind])
            if hard:
                line, start = paragraph[cursor:_cell_end(paragraph, cursor, avail)], cursor
            else:
                # A bullet may need to look ahead one more line to decide
                # whether a word fits. Count cells, including zero-width marks.
                visible = cursor
                while visible < len(paragraph) and paragraph[visible] == " ":
                    visible += 1
                end = _cell_end(paragraph, visible, 2 * avail + 2)
                line = _word_wrap(paragraph[cursor:end], avail)[0]
                start = paragraph.find(line, cursor) if line else cursor
            if kind == "cont" and not line:
                break
            out.append((kind, _runs(styles, line, offset + start)))
            cursor = start + len(line)
            while not hard and cursor < len(paragraph) and paragraph[cursor].isspace():
                cursor += 1
            if cursor >= len(paragraph):
                break
            kind = "cont"
        offset += len(paragraph) + 1
    return out


def _hang(prefix: Fragments, prefix_cells: int, text: str, style: str, width: int,
          *, hard: bool = False) -> Fragments:
    """First line after ``prefix``; continuation lines indented to ``prefix_cells``."""
    if width - prefix_cells < MIN_VALUE:
        prefix_cells = min(prefix_cells, max(0, width - MIN_VALUE))
    avail = max(1, width - prefix_cells)
    if prefix and cells("".join(t for _, t in prefix)) > prefix_cells:
        out, first = [*prefix, _NL], False
    else:
        out, first = list(prefix), True
    for index, (_, frags) in enumerate(_lines([(style, text)], avail, avail, hard=hard)):
        if not (index == 0 and first):
            out.append(("", " " * prefix_cells))
        out += [*frags, _NL]
    return out


# ---------------------------------------------------------------- plain


def _plain(block: Block) -> list[str]:
    s = safe_text
    if isinstance(block, Title):
        text = s(block.text) + (f" · {s(block.note)}" if block.note else "")
        return ["", text] if block.lead and block.level < 2 else [text]
    if isinstance(block, Field):
        return [f"{block.indent}{s(block.label)}: {s(block.value)}"]
    if isinstance(block, Item):
        return [f"{block.indent}- {s(block.text)}"]
    if isinstance(block, (Note, Line)):
        return [s(block.text, keep_newlines=True)]
    if isinstance(block, Commands):
        lines = []
        for usage, description in block.rows:
            usage, description = s(usage), s(description)
            if block.stack and len(usage) >= block.column:
                lines += [f"{block.indent}{usage}", f"{block.indent}{'':<{block.column}} {description}"]
            else:
                lines.append(f"{block.indent}{usage:<{block.column}} {description}")
        return lines
    if isinstance(block, Spans):
        return ["".join(s(text) for _, text in block.parts)]
    if isinstance(block, Meter):
        return []
    raise TypeError(f"bloco desconhecido: {type(block).__name__}")


# ---------------------------------------------------------------- rich


def _rich_title(block: Title, m: Mode, *, after_title: bool = False) -> Fragments:
    text = safe_text(block.text)
    note = safe_text(block.note) if block.note else ""
    if block.level >= 2:
        out: Fragments = [_NL] if block.lead and not after_title else []
        if note and cells(text) + 2 + cells(note) <= m.width:
            return out + [("class:title", text), ("class:muted", "  " + note), _NL]
        out += _hang([], 0, text, "class:title", m.width)
        return out + (_hang([], 0, note, "class:muted", m.width) if note else [])
    marker = glyph("marker", m)
    out = [_NL] if block.lead else []
    prefix = [("class:accent", marker + " ")]
    width = cells(marker) + 1
    if note and cells(text) + 2 + cells(note) <= m.width - width:
        return out + prefix + [("class:title", text), ("class:muted", "  " + note), _NL]
    out += _hang(prefix, width, text, "class:title", m.width)
    if note:
        out += _hang([], width, note, "class:muted", m.width)
    return out


def _field_columns(blocks: list, start: int, m: Mode) -> dict[str, int]:
    """Label column per indent for the alignment scope that starts at ``start``."""
    widest: dict[str, int] = {}
    for index in range(start, len(blocks)):
        block = blocks[index]
        if index > start and isinstance(block, Title) and block.level < 2:
            break
        if isinstance(block, Field):
            widest[block.indent] = max(widest.get(block.indent, 0), cells(safe_text(block.label)))
    return {indent: min(max(4, min(FIELD_LABEL_CAP, (m.width - len(indent)) * 2 // 5)), width)
            for indent, width in widest.items()}


def _rich_field(field: Field, column: int, m: Mode) -> Fragments:
    indent, label = field.indent, safe_text(field.label)
    parts: Fragments = []
    mark_style = f"class:{field.tone}"
    if field.tone in _STATES:
        parts.append((mark_style, glyph(field.tone, m) + _GLUE))
    parts.append(("class:muted" if field.tone == "muted" else "", safe_text(field.value)))
    value_x = len(indent) + column + 2
    if cells(label) <= column and m.width - value_x >= MIN_VALUE:
        out: Fragments = [("", indent), ("class:label", _pad(label, column + 2))]
        first = True
    else:  # long label or narrow terminal: label alone, value below at the value column
        out = _hang([("", indent)], len(indent), label, "class:label", m.width)
        value_x = min(value_x, max(0, m.width - MIN_VALUE))
        first = False
    avail = m.width - value_x
    for index, (_, frags) in enumerate(_lines(parts, avail, avail, hard=field.hard)):
        if index or not first:
            out.append(("", " " * value_x))
        out += [(style, text.replace(_GLUE, " ") if style == mark_style else text) for style, text in frags]
        out.append(_NL)
    return out


def _rich_item(block: Item, m: Mode) -> Fragments:
    bullet = glyph("bullet", m)
    prefix = [("", block.indent), ("class:muted", bullet + " ")]
    return _hang(prefix, len(block.indent) + cells(bullet) + 1, safe_text(block.text), "", m.width)


def _rich_note(block: Note, m: Mode) -> Fragments:
    text = safe_text(block.text, keep_newlines=True)
    if block.kind not in _STATES:
        return _hang([], 0, text, "", m.width)
    mark = glyph(block.kind, m)
    return _hang([(f"class:{block.kind}", mark + " ")], cells(mark) + 1, text, "", m.width)


def _rich_line(block: Line, m: Mode) -> Fragments:
    style = f"class:{block.style}" if block.style else ""
    text = safe_text(block.text, keep_newlines=True)
    out: Fragments = []
    if block.hard:
        marker = glyph("cont", m)
        width = cells(marker)
        for kind, frags in _lines([(style, text)], m.width, m.width - width, para=m.width, hard=True):
            out += ([("class:muted", marker)] if kind == "cont" else []) + [*frags, _NL]
        return out
    lead = min(len(text) - len(text.lstrip(" ")), m.width // 2)
    for kind, frags in _lines([(style, text)], m.width, m.width - lead, para=m.width):
        out += ([("", " " * lead)] if kind == "cont" else []) + [*frags, _NL]
    return out


def _usage_fragments(usage: str) -> Fragments:
    name, _, params = usage.partition(" ")
    return [("class:accent", name)] + ([("class:muted", " " + params)] if params else [])


def _rich_commands(block: Commands, m: Mode) -> Fragments:
    rows = [(safe_text(u), safe_text(d)) for u, d in block.rows]
    if not rows:
        return []
    indent = block.indent
    column = block.column if block.fixed else min(block.column, max(cells(usage) for usage, _ in rows))
    desc_x = len(indent) + column + 2
    room = m.width - desc_x
    stacked = room < MIN_DESCRIPTION and (not block.compact or any(cells(text) > room for _, text in rows))
    out: Fragments = []
    for usage, description in rows:
        fits = cells(usage) <= column and cells(indent) + cells(usage) <= m.width
        if not stacked and fits:
            prefix = [("", indent), *_usage_fragments(usage), ("", " " * (column - cells(usage) + 2))]
            out += _hang(prefix, desc_x, description, "", m.width)
            continue
        for index, line in enumerate(wrap(usage, m.width - len(indent))):
            frags = _usage_fragments(line) if index == 0 else [("class:muted", line)]
            out += [("", indent), *frags, _NL]
        desc_indent = len(indent) + 2 if stacked else desc_x
        out += _hang([("", " " * desc_indent)], desc_indent, description, "", m.width)
    return out


def percent(used: float, total: float) -> int:
    """The rounded share shown beside a meter and in the toolbar. 100% only when nothing is left."""
    share = round(100 * max(0.0, used / total)) if total > 0 else 0
    return 99 if share == 100 and used < total else share


def _rich_meter(block: Meter, m: Mode, value_x: int | None = None) -> Fragments:
    raw = 0.0 if block.total <= 0 else max(0.0, block.used / block.total)
    full = round(min(1.0, raw) * METER_CELLS)
    tone = "error" if raw >= 1 else "warn" if raw >= METER_WARN else "accent"
    bar = [("class:muted", glyph("meter.left", m)),
           (f"class:{tone}", glyph("meter.full", m) * full),
           ("class:muted", glyph("meter.empty", m) * (METER_CELLS - full)),
           ("class:muted", glyph("meter.right", m)),
           ("" if tone == "accent" else f"class:{tone}", f" {percent(block.used, block.total)}%")]
    bar_cells = sum(cells(t) for _, t in bar)
    if bar_cells > m.width:
        return []  # a meter is decoration: plain mode never shows it either
    x = len(block.indent) if value_x is None else value_x
    if x + bar_cells > m.width:
        x = max(0, m.width - bar_cells)
    label = safe_text(block.label)
    if label and x + cells(label) + 2 + bar_cells <= m.width:
        return [("", " " * x), ("class:label", label + "  "), *bar, _NL]
    out: Fragments = []
    if label:
        label_x = min(x, max(0, m.width - MIN_VALUE))
        out = _hang([("", " " * label_x)], label_x, label, "class:label", m.width)
    return out + [("", " " * x), *bar, _NL]


def _rich_spans(block: Spans, m: Mode) -> Fragments:
    parts = [(f"class:{style}" if style else "", safe_text(text)) for style, text in block.parts]
    hang = max(0, min(block.hang, m.width - MIN_VALUE))
    out: Fragments = []
    for kind, frags in _lines(parts, m.width, m.width - hang):
        out += ([("", " " * hang)] if kind == "cont" else []) + [*frags, _NL]
    return out


_RICH = {Item: _rich_item, Note: _rich_note, Line: _rich_line, Commands: _rich_commands, Spans: _rich_spans}


_DATA_STYLES = {"", "accent"}  # paths, IDs and code in a Spans line


def _localized(block: Block) -> Block:
    """The block with our own messages in the interface language (see ``i18n``)."""
    if isinstance(block, Field):
        label, value = (tr(block.label), block.value) if block.data else tr_field(block.label, block.value)
        return replace(block, label=label, value=value)
    if isinstance(block, Title):
        return replace(block, text=tr(block.text), note=tr(block.note) if block.note else "")
    if isinstance(block, (Item, Note, Line)):
        if block.data or isinstance(block, Line) and block.hard:
            return block
        return replace(block, text=tr(block.text))
    if isinstance(block, Commands):
        return replace(block, rows=tuple((usage if block.data else tr_usage(tr(usage)), tr(text))
                                         for usage, text in block.rows))
    if isinstance(block, Meter):
        return replace(block, label=tr(block.label))
    if isinstance(block, Spans) and not block.data:
        return replace(block, parts=tuple(
            (style, tr_usage(str(text)) if style == "brand" else text if style in _DATA_STYLES else tr(text))
            for style, text in block.parts))
    return block


def render(blocks: Iterable[Block], m: Mode) -> Fragments:
    """Fragments ``(style, text)`` for ``blocks``; every line ends with ``\\n``."""
    blocks = list(map(_localized, blocks))
    if not m.rich:
        return [("", line + "\n") for block in blocks for line in _plain(block)]
    out: Fragments = []
    columns: dict[str, int] = {}
    value_x: int | None = None
    previous = None
    for index, block in enumerate(blocks):
        if index == 0 or (isinstance(block, Title) and block.level < 2):
            columns, value_x = _field_columns(blocks, index, m), None
        if isinstance(block, Field):
            out += _rich_field(block, columns[block.indent], m)
            value_x = len(block.indent) + columns[block.indent] + 2
        elif isinstance(block, Meter):
            out += _rich_meter(block, m, value_x)
        elif isinstance(block, Title):
            out += _rich_title(block, m, after_title=isinstance(previous, Title))
        elif type(block) in _RICH:
            out += _RICH[type(block)](block, m)
        else:
            raise TypeError(f"bloco desconhecido: {type(block).__name__}")
        previous = block
    return out


def render_text(blocks: Iterable[Block], m: Mode) -> str:
    """The rendered text without styles (what a colourless terminal shows)."""
    return "".join(text for _, text in render(blocks, m))


def _color_output(stream, m: Mode):
    """A prompt_toolkit Output for ``stream``, or None when colour cannot be shown safely."""
    from prompt_toolkit.data_structures import Size
    from prompt_toolkit.output import ColorDepth
    from prompt_toolkit.output.defaults import create_output
    from prompt_toolkit.output.vt100 import Vt100_Output

    try:
        real_terminal = os.isatty(stream.fileno())
    except (AttributeError, OSError, ValueError):
        real_terminal = False
    if real_terminal:
        try:
            return create_output(stdout=stream)
        except Exception:  # noqa: BLE001 - e.g. no console buffer on Windows: fall back to text
            return None
    # Only tests get here: rich mode needs a TTY, so this is a stream with a patched isatty.
    return Vt100_Output(stream, lambda: Size(rows=24, columns=m.width),
                        default_color_depth=ColorDepth.from_env() or ColorDepth.DEPTH_8_BIT)


def emit_fragments(fragments: Fragments, stream: TextIO | None = None, flush: bool = False) -> None:
    """Print ``(style, text)`` fragments to ``stream`` (default: ``sys.stdout`` resolved now).

    Styles must come from our own tokens (``class:...``); text must already be safe.
    Colour goes through prompt_toolkit; anything else prints the bare text.
    """
    stream = sys.stdout if stream is None else stream
    if not fragments:
        return
    from .motion import finish_pending
    finish_pending(stream)
    m = mode(stream)
    if m.color:
        output = _color_output(stream, m)
        if output is not None:
            from prompt_toolkit.formatted_text import FormattedText
            from prompt_toolkit.shortcuts import print_formatted_text
            try:  # earlier print() text still in Python's buffer must come out first
                stream.flush()
            except (AttributeError, OSError, ValueError):
                pass
            print_formatted_text(FormattedText(fragments), end="", output=output,
                                 style=_style(), flush=flush,
                                 include_default_pygments_style=False)
            return
    print("".join(text for _, text in fragments), end="", file=stream, flush=flush)


def emit(*blocks: Block, stream: TextIO | None = None, flush: bool = False) -> None:
    """Print ``blocks`` to ``stream`` (default: ``sys.stdout`` resolved now)."""
    stream = sys.stdout if stream is None else stream
    emit_fragments(render(blocks, mode(stream)), stream=stream, flush=flush)
