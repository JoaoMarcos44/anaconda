"""The model's Markdown answer on a rich terminal: headings, lists, tables, emphasis and code blocks.

The answer is untrusted data. A marker (``**``, ````` ``` `````) is dropped only when a colour or the layout takes its
place, so ``NO_COLOR`` keeps them, and every other character stays visible. Pipes and files get the raw answer.
"""
from __future__ import annotations

import re

from . import theme
from .display import readable, safe_text
from .theme import Block, Line, Mode, Spans

_CITATION = re.compile(r"(?<![\w/.-])((?:[\w.-]+/)*[\w.-]+\.\w+:\d+)")
_FENCE = re.compile(r"( *)(`{3,}|~{3,}) *([^`]*)")
_HEADING = re.compile(r" {0,3}#{1,6} +(\S.*?)(?: +#+)? *")
_ITEM = re.compile(r"( *)([-*+]|\d{1,9}[.)]) +(\S.*)")
_INLINE = re.compile(r"(?<!`)(`{1,2})(?!`)(.+?)(?<!`)\1(?!`)|\*\*(?=\S)(.+?)(?<=\S)\*\*")
_TABLE_RULE = re.compile(r" *\|?(?: *:?-+:? *\|)+ *(?::?-+:? *)?")
_CELL = re.compile(r"(?:\\\||`[^`|]*`|[^|])*")
_MAX_INLINE = 2000  # a longer line is data, not prose: no emphasis, and no slow match on hostile text
_MAX_TABLE_ROWS = 200
_DIFF = {"+": "diff.add", "-": "diff.del", "@": "diff.hunk"}


def citation(text: str) -> str | None:
    """The first ``path:line`` of a line."""
    match = _CITATION.search(text)
    return match[1] if match else None


def _cited(text: str, style: str = "") -> list[tuple[str, str]]:
    return [("accent" if index % 2 else style, piece) for index, piece in enumerate(_CITATION.split(text)) if piece]


def _inline(text: str, m: Mode, style: str = "") -> list[tuple[str, str]]:
    """Styled parts: ``path:line`` and code in accent, strong text in bold."""
    if not m.color or len(text) > _MAX_INLINE:
        return _cited(text, style)
    parts, position = [], 0
    for match in _INLINE.finditer(text):
        parts += _cited(text[position:match.start()], style)
        parts += [("accent", match[2])] if match[1] else _inline(match[3], m, "title")
        position = match.end()
    return parts + _cited(text[position:], style)


def _row(line: str) -> list[str]:
    text = line.strip().removeprefix("|")
    cells = [match[0] for match in _CELL.finditer(text)]
    cells = [cell for index, cell in enumerate(cells) if cell or index and not cells[index - 1]]
    return [cell.strip().replace("\\|", "|") for cell in cells]


def _table(rows: list[list[str]], m: Mode) -> list[Block] | None:
    """Aligned columns, or None when the terminal is too narrow: the raw lines are better than a broken grid."""
    columns = max(map(len, rows))
    grid = [[_inline(cell, m, "title" if index == 0 else "") for cell in row + [""] * (columns - len(row))]
            for index, row in enumerate(rows)]
    size = [[theme.cells(safe_text("".join(text for _, text in cell))) for cell in row] for row in grid]
    widths = [max(row[column] for row in size) for column in range(columns)]
    if 2 + sum(widths) + 2 * (columns - 1) > m.width:
        return None
    blocks: list[Block] = []
    for index, (row, used) in enumerate(zip(grid, size)):
        parts = [("", "  ")]
        for column, cell in enumerate(row):
            parts += cell
            if column < columns - 1:
                parts.append(("", " " * (widths[column] - used[column] + 2)))
        blocks.append(Spans(tuple(parts), hang=2, data=True))
        if index == 0:
            rule = "  ".join(theme.glyph("rule", m) * width for width in widths)
            blocks.append(Spans((("", "  "), ("muted", rule)), hang=2, data=True))
    return blocks


def _prose(line: str, m: Mode) -> Block:
    if m.color and (heading := _HEADING.fullmatch(line)):
        return Spans((("", "  "), *_inline(heading[1], m, "title")), hang=2, data=True)
    if item := _ITEM.fullmatch(line):
        indent, mark, text = item.groups()
        mark = mark if mark[0].isdigit() else theme.glyph("bullet", m)
        lead = "  " + indent + mark + " "
        return Spans((("", "  " + indent), ("muted", mark), ("", " "), *_inline(text, m)), hang=len(lead), data=True)
    return Spans((("", "  "), *_inline(line, m)), hang=2, data=True)


def answer_blocks(answer: str, m: Mode) -> list[Block]:
    """Blocks for ``theme.emit``. The caller adds the header and the footer."""
    lines = readable(answer).split("\n")
    blocks: list[Block] = []
    fence, indent, diff, index = "", 0, False, 0
    while index < len(lines):
        line = lines[index]
        index += 1
        mark = _FENCE.fullmatch(line)
        if fence:
            if mark and mark[2].startswith(fence) and not mark[3].strip():
                if not m.color:
                    blocks.append(Line("  " + mark[2], "muted", hard=True))
                fence = ""
                continue
            code = line[min(indent, len(line) - len(line.lstrip(" "))):]
            blocks.append(Line("    " + code, _DIFF.get(code[:1], "") if diff else "", hard=True))
            continue
        if mark:
            fence, indent, name = mark[2], len(mark[1]), mark[3].strip()
            diff = name.casefold() in {"diff", "patch"}
            if not m.color:
                blocks.append(Line("  " + fence + name, "muted", hard=True))
            elif name:
                blocks.append(Line("  " + name, "muted", hard=True))
            continue
        if "|" in line and index < len(lines) and "|" in lines[index] and _TABLE_RULE.fullmatch(lines[index]):
            end = index + 1
            while end < len(lines) and "|" in lines[end] and end - index <= _MAX_TABLE_ROWS:
                end += 1
            table = _table([_row(line), *map(_row, lines[index + 1:end])], m)
            if table is not None:
                blocks += table
                index = end
                continue
        blocks.append(_prose(line, m))
    return blocks
