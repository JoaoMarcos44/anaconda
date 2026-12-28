"""Compact text envelope for the source lines a conversation sends to the provider.

One legend opens the envelope. Each file block starts with `@@ caminho (papel)`; each content line is
`n|texto`, where n is the physical line number in that file; `…` stands alone at each gap between sent lines.
Headers, gap markers and label lines never start with a digit, and every character that `str.splitlines`
treats as a line break (and every other control character except tab) is written as `\\U{HEX}`. A literal
backslash followed by `U{` is written as `\\U{5C}`, so `unescape(escape(s)) == s` for every string.
"""
from __future__ import annotations

from dataclasses import dataclass
import re

# Keep the full guide to paths, roles and rows for annotated gaps and combined contexts.
LEGEND_HEAD = "Fontes: `@@ "
PYTHON_LEGEND = LEGEND_HEAD + "arquivo`, n|texto. `…` = linhas omitidas."
_FULL_LEGEND = LEGEND_HEAD + "caminho (papel)` abre arquivo; `n|` = linha n; `…` = linhas omitidas."
CHAIN_TARGET = "alvo sem análise de dependências"
_CHAIN_LEGEND = LEGEND_HEAD + "arquivo (tipo)`, n|texto"
_CHAIN_HEAD = re.compile(r"(?:(?!@@ )[^\n]*\n){0,2}@@ [^\n(]*\.py \(" + re.escape(CHAIN_TARGET) + r"\)\n", re.IGNORECASE)
_PYTHON_BLOCK = re.compile(r"@@ [^\n(]*\.py \([^\n]*\)\n", re.IGNORECASE)
_LEGEND_ESCAPE = " `\\U{hex}` = caractere U+hex."
GAP = "…"
UNRESOLVED = "sem definição: "
EXTERNAL = "nomes externos: "
AUXILIARY = "linhas candidatas auxiliares: "
FIELDS = "linhas de campo candidato: "
SLICE_UNRESOLVED = "nomes sem resolução: "
APPROXIMATIONS = "aproximações: "
_LABELS = (UNRESOLVED, EXTERNAL, AUXILIARY, FIELDS, SLICE_UNRESOLVED, APPROXIMATIONS)

# C0 except tab, DEL, C1 (includes U+0085), the Unicode line/paragraph separators, zero-width and bidi
# controls (Trojan Source), plus `\` before `U{`.
_ESCAPED = re.compile(r"[\x00-\x08\x0a-\x1f\x7f-\x9f\u200b-\u200f\u2028-\u202e\u2066-\u2069\ufeff]|\\(?=U\{)")
_ESCAPE = re.compile(r"\\U\{([0-9A-F]{1,6})\}")
_CONTENT = re.compile(r"(\d+)\|")


def escape(text: str) -> str:
    return _ESCAPED.sub(lambda match: "\\U{%X}" % ord(match.group()), text)


def unescape(text: str) -> str:
    return _ESCAPE.sub(lambda match: chr(int(match.group(1), 16)), text)


def _header_path(path: str) -> str:
    # `(` is escaped so the first ` (` of a header always ends the path: no path can be read as a prefix of another.
    return escape(path).replace("(", "\\U{28}")


def header(path: str, role: str) -> str:
    return f"@@ {_header_path(path)} ({escape(role)})"


def label(prefix: str, items) -> str:
    """Items are joined with `; `; a `;` inside an item is escaped so it cannot split it."""
    return prefix + "; ".join(escape(item).replace(";", "\\U{3B}") for item in items)


def spans(pairs) -> str:
    return ", ".join(f"{first}-{last}" for first, last in pairs)


def _assemble(head: str, meta, rows) -> str:
    out, previous = [head, *meta], None
    for number, text in sorted(rows):
        if previous is not None and number != previous + 1:
            out.append(GAP)
        out.append(f"{number}|{escape(text)}")
        previous = number
    return "\n".join(out)


def block(path: str, role: str, rows, meta=()) -> str:
    """`rows` are (number, text) pairs; `meta` are label lines built with `label`."""
    return _assemble(header(path, role), meta, rows)


def _envelope_line(line: str) -> bool:
    return line.startswith(("@@ ", "-|", *_LABELS)) or bool(_CONTENT.match(line.removeprefix("+")))


def legend(text: str) -> str:
    # A caller can follow a complete JSON file, even if it is the only numbered block.
    if text.startswith(LEGEND_HEAD):
        text = text.partition("\n")[2]
    head = _FULL_LEGEND
    block = _PYTHON_BLOCK.match(text)
    if block and "\n@@ " not in text:
        if _CONTENT.match(text, block.end()) or f"\n{GAP}\n" not in text:
            head = PYTHON_LEGEND
    elif CHAIN_TARGET in text and _CHAIN_HEAD.match(text):
        # A single test module can contain many noncontiguous calls. Always explain its gaps.
        head = PYTHON_LEGEND if f"\n{GAP}\n" in text else _CHAIN_LEGEND
    if r"\U{" not in text:
        return head
    escaped = any(_envelope_line(line) and _ESCAPE.search(line) for line in text.split("\n"))
    return head + (_LEGEND_ESCAPE if escaped else "")


def annotated(text: str, note: str, data: str = "") -> str:
    """Join notices and content before framing, as adding a notice can change the legend."""
    body = text.partition("\n")[2] if text.startswith(LEGEND_HEAD) else text
    return "\n".join(part for part in (note, body, data) if part)


def framed(text: str) -> str:
    """The text with one legend on top, rebuilt for its body, when it holds a block or a label line."""
    if text.startswith(LEGEND_HEAD):
        text = text.partition("\n")[2]
    if not text.startswith(("@@ ", UNRESOLVED)) and "\n@@ " not in text and "\n" + UNRESOLVED not in text:
        return text
    return legend(text) + "\n" + text


@dataclass(frozen=True)
class Block:
    path: str
    start: int  # index of the header in text.split("\n")
    end: int  # index after the block's last line
    head: str
    meta: tuple[str, ...]
    rows: dict[int, str]

    def render(self, rows=None, meta=None) -> str:
        meta = self.meta if meta is None else meta
        if rows is not None:
            meta = [line for line in map(lambda m: _sent_spans(m, rows), meta) if line]
        return _assemble(self.head, meta, self.rows.items() if rows is None else rows.items())


def _sent_spans(line: str, rows) -> str:
    """A candidate-range label keeps only ranges whose lines are all still sent; empty when none remain."""
    prefix = next((p for p in (AUXILIARY, FIELDS) if line.startswith(p)), None)
    if prefix is None:
        return line
    kept = [part for part in line[len(prefix):].split(", ")
            if all(n in rows for n in range(int(part.split("-")[0]), int(part.split("-")[1]) + 1))]
    return prefix + ", ".join(kept) if kept else ""


def blocks(text: str, paths) -> dict[str, Block]:
    """Blocks of the known `paths` in `text`, first occurrence each; a header names exactly one path."""
    heads = {_header_path(path): path for path in paths}
    lines = text.split("\n")
    found = {}
    i = 0
    while i < len(lines):
        line = lines[i]
        named, separator, _ = line[3:].partition(" (")
        path = heads.get(named) if line.startswith("@@ ") and separator and line.endswith(")") else None
        if path is None:
            i += 1
            continue
        start, meta, rows = i, [], {}
        i += 1
        while i < len(lines):
            line = lines[i]
            match = _CONTENT.match(line)
            if match:
                rows[int(match.group(1))] = unescape(line[match.end():])
            elif line.startswith(_LABELS):
                meta.append(line)
            elif line != GAP:
                break
            i += 1
        found.setdefault(path, Block(path, start, i, lines[start], tuple(meta), rows))
    return found


def replace(text: str, item: Block, rendered: str) -> str:
    lines = text.split("\n")
    return "\n".join([*lines[:item.start], rendered, *lines[item.end:]])
