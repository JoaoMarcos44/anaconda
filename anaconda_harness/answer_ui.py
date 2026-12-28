"""The model's Markdown answer on a rich terminal: headings, lists, tables, emphasis and code blocks.

The answer is untrusted data. A marker (``**``, ````` ``` `````) is dropped only when a colour or the layout takes its
place, so ``NO_COLOR`` keeps them, and every other character stays visible. Pipes and files get the raw answer.
"""
from __future__ import annotations

import re
from collections.abc import Iterator
from functools import lru_cache
from typing import NamedTuple

from . import theme
from .display import readable, safe_text
from .theme import Block, Line, Mode, Spans

_CITATION = re.compile(r"(?<![\w/.-])((?:[\w.-]+/)*[\w.-]+\.\w+:\d+)")
_FENCE = re.compile(r"( *)(`{3,}|~{3,}) *([^`]*)")
_HEADING = re.compile(r" {0,3}#{1,6} +(\S.*?)(?: +#+)? *")
_ITEM = re.compile(r"( *)([-*+]|\d{1,9}[.)]) +(\S.*)")
# Avoid searching the rest of the line for every unmatched opener. A strong
# span ends after a non-space, and an emphasis span cannot end after a star.
_INLINE_END = re.compile(r"`|\)|\S\*\*|[^\s*]\*")
_INLINE = re.compile(r"(?<!`)(`{1,2})(?!`)(.+?)(?<!`)\1(?!`)|\*\*(?=\S)(.+?)(?<=\S)\*\*|"
                     r"(?<![\w*\\/])\*(?=[^\s*./\\])([^*\n`]{1,200}?)(?<=[^\s*])\*(?![\w*])|"
                     r"(?<![\w!\]])\[([^\[\]\n]{1,200})\]\((https?://[^\s()<>]{1,500})\)")
_QUOTE = re.compile(r" {0,3}((?:> ?){1,5})(.*)")
_BREAK = re.compile(r"\s*<br ?/?>\s*", re.IGNORECASE)
_TABLE_RULE = re.compile(r" *\|?(?: *:?-+:? *\|)+ *(?::?-+:? *)?")
_CELL = re.compile(r"((?:\\\||`[^`|]*`|[^|])*)(\||$)")
_MAX_INLINE = 2000  # a longer line is data, not prose: no emphasis, and no slow match on hostile text
_MAX_TABLE_ROWS = 200
_MIN_COLUMN = 12
_DIFF = {"+": "diff.add", "-": "diff.del", "@": "diff.hunk"}


def citation(text: str) -> str | None:
    """The first ``path:line`` of a line."""
    match = _CITATION.search(text)
    return match[1] if match else None


def _cited(text: str, style: str = "") -> list[tuple[str, str]]:
    return [("accent" if index % 2 else style, piece) for index, piece in enumerate(_CITATION.split(text)) if piece]


def _inline(text: str, m: Mode, style: str = "") -> list[tuple[str, str]]:
    """Styled parts: ``path:line`` and code in accent, strong text in bold."""
    if not m.color or len(text) > _MAX_INLINE or not _INLINE_END.search(text):
        return _cited(text, style)
    parts, position = [], 0
    for match in _INLINE.finditer(text):
        parts += _cited(text[position:match.start()], style)
        if match[1]:
            parts.append(("accent", match[2]))
        elif match[3]:
            parts += _inline(match[3], m, "title")
        elif match[4]:
            parts += _inline(match[4], m, style or "emphasis")
        else:
            parts += _cited(match[5], style) + ([("muted", f" ({match[6]})")] if match[6] != match[5] else [])
        position = match.end()
    return parts + _cited(text[position:], style)


def _row(line: str) -> list[str]:
    text = line.strip().removeprefix("|")
    text = text if text.endswith("\\|") else text.removesuffix("|")
    cells = []
    for match in _CELL.finditer(text):
        cells.append(match[1])
        if not match[2]:
            break  # the end of the line, and not a bar with an empty cell after it
    return [cell.strip().replace("\\|", "|") for cell in cells]


def _padded(parts: list, missing: int, right: bool) -> list:
    """The parts of a cell with the blanks that complete its column."""
    blank = [("", " " * missing)] if missing > 0 else []
    return [*blank, *parts] if right else [*parts, *blank]


def _table(rows: list[list[str]], m: Mode, right: tuple[bool, ...] = ()) -> list[Block]:
    """Aligned columns. When they do not fit, the text wraps inside its column or, with little room, each row becomes a short list."""
    columns = max(map(len, rows))
    rows = [[_BREAK.sub(" ", cell) for cell in row] for row in rows]
    grid = [[_inline(cell, m, "title" if index == 0 else "") for cell in row + [""] * (columns - len(row))]
            for index, row in enumerate(rows)]
    size = [[theme.cells(safe_text("".join(text for _, text in cell))) for cell in row] for row in grid]
    widths = [max(row[column] for row in size) for column in range(columns)]
    room = m.width - 2 - 2 * (columns - 1)
    if sum(widths) > room:
        return _wrapped(grid, narrower, m, right) if (narrower := _fitted(widths, room)) else _cards(rows, m)
    blocks: list[Block] = []
    right = (*right, *[False] * columns)
    for index, (row, used) in enumerate(zip(grid, size)):
        parts = [("", "  ")]
        for column, cell in enumerate(row):
            missing = widths[column] - used[column]
            parts += _padded(cell, missing if right[column] or column < columns - 1 else 0, right[column])
            if column < columns - 1:
                parts.append(("", "  "))
        blocks.append(Spans(tuple(parts), hang=2, data=True))
        if index == 0:
            rule = "  ".join(theme.glyph("rule", m) * width for width in widths)
            blocks.append(Spans((("", "  "), ("muted", rule)), hang=2, data=True))
    return blocks


def _fitted(widths: list[int], room: int) -> list[int] | None:
    """The widths after the widest columns gave up what is missing, or None when one would be too narrow to read."""
    low, high = 0, room
    while low < high:  # the largest limit that makes the columns fit
        limit = (low + high + 1) // 2
        low, high = (limit, high) if sum(min(width, limit) for width in widths) <= room else (low, limit - 1)
    return [min(width, low) for width in widths] if low >= _MIN_COLUMN else None


def _wrapped(grid, widths: list[int], m: Mode, right: tuple[bool, ...]) -> list[Block]:
    """A grid whose cells take as many lines as they need, with a blank line after a row that wrapped."""
    @lru_cache(maxsize=32)
    def wrap_cell(cell, width):
        clean = [(style, safe_text(text)) for style, text in cell]
        return [parts for _, parts in theme._lines(clean, width, width)]

    blocks: list[Block] = []
    right = (*right, *[False] * len(widths))
    for index, row in enumerate(grid):
        cells = [wrap_cell(tuple(cell), width) for cell, width in zip(row, widths)]
        height = max(map(len, cells))
        for number in range(height):
            parts: list[tuple[str, str]] = [("", "  ")]
            for column, (lines, width) in enumerate(zip(cells, widths)):
                line = lines[number] if number < len(lines) else []
                missing = width - sum(theme.cells(text) for _, text in line)
                parts += _padded(line, missing if right[column] or column < len(widths) - 1 else 0, right[column])
                if column < len(widths) - 1:
                    parts.append(("", "  "))
            blocks.append(Spans(tuple(parts), hang=2, data=True))
        if index == 0:
            rule = "  ".join(theme.glyph("rule", m) * width for width in widths)
            blocks.append(Spans((("", "  "), ("muted", rule)), hang=2, data=True))
        elif height > 1 and index < len(grid) - 1:
            blocks.append(Line(""))
    return blocks


def _cards(rows: list[list[str]], m: Mode) -> list[Block]:
    """One entry for each row, for a terminal where the columns do not fit: the first cell, and then `Header: cell`."""
    blocks: list[Block] = []
    header, *others = rows
    # The name of the first column, and the ones that no row fills, have no other place.
    if others and (unused := [name for column, name in enumerate(header) if name and (not column or not any(cell for row in others for cell in row[column:column + 1]))]):
        blocks.append(Spans((("", "  "), ("muted", " · ".join(unused))), hang=2, data=True))
    for index, row in enumerate(others or [header]):
        if index:
            blocks.append(Line(""))
        blocks.append(Spans((("", "  "), *_inline(row[0] if row else "", m, "title")), hang=2, data=True))
        for name, cell in zip([*header[1:], *[""] * len(row)], row[1:]):
            if cell:
                blocks.append(Spans((("", "    "), *([("muted", f"{name}: ")] if name and others else []), *_inline(cell, m)), hang=6, data=True))
    return blocks


def _quote(depth: int, text: str, m: Mode) -> list[Block]:
    """A quote with its bar on every line, also on the ones that wrap."""
    bar = "│ " * depth
    width = max(theme.MIN_VALUE, m.width - 2 - len(bar))
    lines = theme._lines([(style, safe_text(part)) for style, part in _inline(text, m)], width, width)
    return [Spans((("", "  "), ("muted", bar), *parts), hang=2 + len(bar), data=True) for _, parts in lines]


def _prose(line: str, m: Mode) -> Block:
    if m.color and (heading := _HEADING.fullmatch(line)):
        return Spans((("", "  "), *_inline(heading[1], m, "title")), hang=2, data=True)
    if item := _ITEM.fullmatch(line):
        indent, mark, text = item.groups()
        mark = mark if mark[0].isdigit() else theme.glyph("bullet", m)
        lead = "  " + indent + mark + " "
        return Spans((("", "  " + indent), ("muted", mark), ("", " "), *_inline(text, m)), hang=len(lead), data=True)
    return Spans((("", "  "), *_inline(line, m)), hang=2, data=True)


def _without_indent(line: str, columns: int) -> str:
    """The line without the blanks in front that belong to the list around its code block."""
    used = start = 0
    while used < columns and line[start:start + 1] in {" ", "\t"}:
        used += 1 if line[start] == " " else 4 - used % 4
        start += 1
    # A tab can straddle the list margin. Keep its remaining code columns.
    return " " * max(0, used - columns) + line[start:]


class CodeBlock(NamedTuple):
    fence: str
    name: str
    depth: int
    rows: list[str]
    closing: str
    list_prefix: str = ""

    @property
    def diff(self) -> bool:
        return self.name.partition(" ")[0].casefold() in {"diff", "patch"}

    @property
    def language(self) -> str:
        from .languages import fence_language

        return "Diff" if self.diff else fence_language(self.name)

    @property
    def text(self) -> str:
        return "\n".join(self.rows) + "\n" * bool(self.rows)


def _unquote(line: str, depth: int) -> str | None:
    """Remove only the opening fence's quote margin. Extra '>' characters are code."""
    for _ in range(depth):
        if not (prefix := re.match(r" {0,3}> ?", line)):
            return None
        line = line[prefix.end():]
    return line


def sections(answer: str) -> Iterator[str | CodeBlock]:
    """Share fence boundaries between display, live previews, copying and proposals."""
    lines = answer.replace("\r\n", "\n").split("\n")
    index = 0
    while index < len(lines):
        line = lines[index]
        index += 1
        quoted = _QUOTE.fullmatch(line)
        opening = readable(quoted[2] if quoted else line)
        item = _ITEM.fullmatch(opening)
        prefix = ""
        if item and item[2].isascii() and item.start(3) - item.end(2) <= 4:
            prefix, opening = opening[:item.start(3)], item[3]
        mark = _FENCE.fullmatch(opening)
        if not mark:
            yield line
            continue
        depth = quoted[1].count(">") if quoted else 0
        indent, fence, name = len(prefix) + len(mark[1]), mark[2], mark[3].strip()
        list_margin = " " * len(prefix)
        rows, closing = [], ""
        while index < len(lines):
            if index == len(lines) - 1 and answer.endswith("\n"):
                index += 1  # split's sentinel is not an additional code line
                break
            code = _unquote(lines[index], depth)
            if code is None:
                break  # Outside the quote. Reconsider this line as prose or another block.
            expanded = readable(code)
            end = _FENCE.fullmatch(expanded)
            if end and len(end[1]) <= indent + 3 and end[2].startswith(fence) and not end[3].strip():
                index += 1
                closing = end[2]
                break
            if list_margin and not expanded.startswith(list_margin) and expanded.strip(" "):
                break  # A sibling item or prose outside this list is not part of the code.
            index += 1
            rows.append(_without_indent(code, indent))
        yield CodeBlock(fence, name, depth, rows, closing, prefix)


def codes(answer: str) -> list[str]:
    """The code blocks of an answer, in the order that `answer_blocks` numbers them, with their tabs."""
    return [part.text for part in sections(answer) if isinstance(part, CodeBlock)]


def diff_style(row: str) -> str:
    return _DIFF.get(row[:1], "")


def _code_blocks(code: CodeBlock, m: Mode, copy_command: str, number: int) -> Iterator[Block]:
    margin = "  " + ("│ " if m.unicode and m.color else "> ") * code.depth
    label = f"{copy_command} {number}"
    prefix = code.list_prefix
    if m.color and prefix.strip() in {"-", "*", "+"}:
        prefix = prefix.replace(prefix.strip(), theme.glyph("bullet", m))
    if not m.color:
        if copy_command:
            yield Line(margin + label, "muted", hard=True)
        yield Line(margin + prefix + code.fence + code.name, "muted", hard=True)
    elif copy_command:
        yield Spans((("", margin), ("muted", prefix + (f"{code.name}  " if code.name else "")), ("muted", label)),
                    hang=len(margin), data=True)
    elif code.name or prefix:
        yield Line((margin + prefix + code.name).rstrip(), "muted", hard=True)
    diff = code.diff
    body = margin + " " * (len(prefix) or 2)
    for row in code.rows:
        yield Line(body + readable(row), diff_style(row) if diff else "", hard=True)
    if not m.color and code.closing:
        yield Line(margin + " " * len(prefix) + code.closing, "muted", hard=True)


def answer_blocks(answer: str, m: Mode, *, copy_command: str = "") -> list[Block]:
    """Blocks for ``theme.emit``. The caller adds the header and the footer. ``copy_command`` goes above each code block with its number."""
    lines = [readable(part) if isinstance(part, str) else part for part in sections(answer)]
    blocks: list[Block] = []
    index = number = 0
    while index < len(lines):
        line = lines[index]
        index += 1
        if isinstance(line, CodeBlock):
            number += 1
            blocks.extend(_code_blocks(line, m, copy_command, number))
            continue
        if ("|" in line and index < len(lines) and isinstance(lines[index], str)
                and "|" in lines[index] and _TABLE_RULE.fullmatch(lines[index])):
            end = index + 1
            while end < len(lines) and end - index <= _MAX_TABLE_ROWS and isinstance(lines[end], str) and "|" in lines[end]:
                end += 1
            right = tuple(rule.endswith(":") and not rule.startswith(":") for rule in _row(lines[index]))
            blocks += _table([_row(line), *map(_row, lines[index + 1:end])], m, right)
            index = end
            continue
        if m.color and m.unicode and (quoted := _QUOTE.fullmatch(line)):
            blocks += _quote(quoted[1].count(">"), quoted[2], m)
            continue
        blocks.append(_prose(line, m))
    return blocks
