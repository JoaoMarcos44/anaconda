"""Show a file that does not fit the budget: its outline, and the whole functions that still fit.

Refusing the question left the person with a budget to guess. The outline keeps what a reader looks at first: imports,
constants, class headers and every signature. The functions that share words with the question come next, then the
short ones, so a smaller budget always sends a part of the same lines.
"""
from __future__ import annotations

import re
from bisect import bisect_right
from typing import NamedTuple

from . import chat_context, envelope, question_focus
from .chat_context import SourceContext
from .forensics import outlines
from .privacy import display_path
from .slicing import physical_lines

_MIN_BUDGET = 4_000
_HEAD = 60  # lines outside functions that go before anything else
_RUN = 40
_ROLE = "visão geral"
_COMMENT = re.compile(r"\s*(?:#(?!\s*(?:include|define|if|endif|else)\b)|//|/\*|\*|--|<!--)")
_QUOTES = re.compile(r"\s*[rRbBuU]{0,2}(\"\"\"|''')")


class _Body(NamedTuple):
    path: str
    lines: tuple[int, ...]
    rank: tuple
    function: bool
    name: str = ""


class _Outline(NamedTuple):
    path: str
    lines: list[str]
    base: list[int]
    bodies: list[_Body]
    code: set[int]  # every line that is not blank, a comment or documentation


def _without_docstrings(lines, numbers):
    """Python lines outside functions, keeping only the first line of each docstring."""
    kept, quote = [], None
    for n in numbers:
        text = lines[n - 1]
        if quote:
            if quote in text:
                quote = None
            continue
        if match := _QUOTES.match(text):
            kept.append(n)
            quote = None if match.group(1) in text[match.end():] else match.group(1)
        elif not _COMMENT.match(text):
            kept.append(n)
    return kept


def _spans(files, repo):
    """{path: [(name, first, end of the signature, last)]} of the functions, or of the declarations the grammar finds."""
    found = {path: [(d.name, d.start, d.signature_end, d.last) for d in question_focus.definitions(path, source)] for path, source in files.items()}
    if rest := {path: files[path] for path, rows in found.items() if not rows}:
        try:
            parsed = outlines(rest, repo)  # one process for all of them
        except Exception:  # noqa: BLE001 - the parser is optional, and the files may be beyond its limits
            return found
        for path in rest:
            for span in parsed[path].get("spans", ()):
                if not found[path] or span["line"] > found[path][-1][3]:  # the outermost declaration of each region
                    found[path].append((str(span.get("name") or ""), span["line"], span["line"], span["end_line"]))
    return found


def comment_above(lines, first):
    """The numbers of the lines of the comment that ends right above a line."""
    start = first
    while start > 1 and _COMMENT.match(lines[start - 2]):
        start -= 1
    return range(start, first)


def outlined(files, repo, terms):
    """The outline of each file."""
    spans = _spans(files, repo)
    return [_outline(path, source, spans[path], terms) for path, source in files.items()]


def _outline(path, source, spans, terms):
    lines = physical_lines(source)
    inside = {n for _, first, _, last in spans for n in range(first, last + 1)}
    outside = [n for n in range(1, len(lines) + 1) if n not in inside and lines[n - 1].strip()]
    if path.casefold().endswith(".py"):
        outside = _without_docstrings(lines, outside)
    else:
        outside = [n for n in outside if not _COMMENT.match(lines[n - 1])] or outside
    code, rest = {*outside, *(n for n in inside if lines[n - 1].strip())}, []
    if len(outside) > _HEAD + len(spans):
        # Long tables and constants would push the signatures out. Class headers stay: a definition follows them.
        headers = {max((n for n in outside if n < first), default=0) for _, first, _, _ in spans}
        rest = [n for position, n in enumerate(outside) if position >= _HEAD and n not in headers]
        outside = sorted({*outside} - {*rest})
    base, bodies = set(outside), []

    def body(numbers, name="", function=False):
        words = question_focus._words("\n".join(lines[n - 1] for n in numbers))
        related = sum(question_focus._mentions_focus(word, terms) for word in {name.rpartition(".")[2], *words})
        bodies.append(_Body(path, tuple(numbers), (-min(related, 3), len(numbers), numbers[0]), function, name))

    run = []
    for n in rest:
        if run and (n - run[-1] > 3 or len(run) == _RUN):
            body(run)
            run = []
        run.append(n)
    if run:
        body(run)
    for name, first, signature, last in spans:
        base.update(range(first, signature + 1))
        if signature < last and _QUOTES.match(lines[signature]):
            base.add(signature + 1)
        body(range(first, last + 1), name, function=True)
    return _Outline(path, lines, sorted(base), bodies, code)


# (whole functions or lines in the sources / all of them) follows each file.
SIGNATURES = "nem todas as funções destes arquivos vão inteiras, e das outras vai só a assinatura"
PARTIAL = "só uma parte das linhas destes arquivos"


def select(revision, files, budget, question):
    """The outline of the files with the whole functions that fit, or None when not even the outline does."""
    if budget < _MIN_BUDGET or not files:
        return None
    terms = question_focus.focus_terms(question, excluded=tuple(files))
    found = outlined(files, revision.root, terms)
    bodies = sorted((body for outline in found for body in outline.bodies), key=lambda body: body.rank)

    def context(whole, base=None):
        rows = {outline.path: set(outline.base if base is None else outline.base[:base]) for outline in found}
        for body in bodies[:whole]:
            rows[body.path].update(body.lines)
        blocks, by_path = [_notes(found, bodies[:whole], rows)], []
        for outline in found:
            numbers = sorted(n for n in rows[outline.path] if outline.lines[n - 1].strip())
            if numbers:
                blocks.append(chat_context._numbered_source(_ROLE, {
                    "path": outline.path, "lines": [(n, outline.lines[n - 1]) for n in numbers]}))
                by_path.append((outline.path, tuple(numbers)))
        paths = tuple(path for path, _ in by_path)
        return SourceContext(revision, paths, "\n".join(filter(None, blocks)), by_path[0][1] if len(by_path) == 1 else (),
                             lines_by_path=tuple(by_path), notes=tuple(blocks[0].splitlines()),
                             fit_factory=lambda limit: select(revision, files, limit, question))

    def largest(limit, build):
        return bisect_right(range(limit + 1), budget, key=lambda count: build(count).size_bytes) - 1

    whole = largest(len(bodies), context)
    if whole >= 0:
        return context(whole)
    # The outline alone is too long: keep its beginning.
    base = largest(max(len(outline.base) for outline in found), lambda count: context(0, count))
    return context(0, base) if base > 0 else None


def _notes(found, whole, rows):
    """What each file leaves out, for the model and for the confirmation."""
    signatures, parts = [], []
    for outline in found:
        shown = envelope.escape(display_path(outline.path))
        functions = sum(body.function for body in outline.bodies)
        sent = sum(body.function and body.path == outline.path for body in whole)
        code = len(rows[outline.path] & outline.code)
        outside = {n for body in outline.bodies if not body.function for n in body.lines} | {*outline.base}
        if sent < functions and rows[outline.path].issuperset(outside):
            signatures.append((shown, sent, functions))
        elif code < len(outline.code):
            parts.append((shown, code, len(outline.code)))
    if len(found) == 1:
        return "\n".join([f"arquivo maior que o orçamento, {sent} de {functions} funções inteiras e as outras só pela assinatura: {shown}"
                          for shown, sent, functions in signatures]
                         + [f"arquivo maior que o orçamento, {code} de {total} linhas nas fontes: {shown}" for shown, code, total in parts])
    # A line for each of many files takes room from the code, and hides the rest of the confirmation.
    return "\n".join(f"{title}: {', '.join(f'{shown} ({sent}/{total})' for shown, sent, total in rows)}"
                     for title, rows in ((SIGNATURES, signatures), (PARTIAL, parts)) if rows)

