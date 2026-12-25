"""The C5 experiment: slice the target and its dependencies by the focus of the question. `conversation` has its switch."""
from __future__ import annotations

from . import envelope, question_focus, snapshot as snapshots
from .chat_context import SourceContext


def _runs(numbers, order):
    """Ranges of consecutive sent rows, written as `a–b`."""
    position = {n: i for i, n in enumerate(order)}
    runs = []
    for number in numbers:
        if runs and position[number] == position[runs[-1][1]] + 1:
            runs[-1][1] = number
        else:
            runs.append([number, number])
    return ", ".join(str(a) if a == b else f"{a}–{b}" for a, b in runs)


def focused(context, index, path, source, name, question):
    """Keep the target statements the question points at; the context stays as is when nothing is proven."""
    terms = question_focus.focus_terms(question, (name, *context.paths))
    text_lines = context.text.split("\n")
    blocks = envelope.blocks(context.text, context.paths)
    if not terms or path not in blocks or set(blocks) != set(context.paths):
        return context
    others = [p for p in blocks if p != path]
    try:
        sources = {path: source, **(snapshots.read_inventory(index, others).files if others else {})}
        payloads = {p: (sources[p], blocks[p].rows) for p in blocks}
        focus = question_focus.question_focus(path, name, terms, payloads)
    except (OSError, ValueError, KeyError, IndexError, SyntaxError, RecursionError):
        # The focus is a refinement: an unreadable dependency or an unexpected layout keeps the C4 context.
        return context
    if focus is None or path not in focus.rows or all(focus.rows.get(p) == payloads[p][1] for p in blocks):
        return context
    rendered, starts = [], {item.start: item for item in blocks.values()}
    i = 0
    while i < len(text_lines):
        current = starts.get(i)
        if current is None:
            rendered.append(text_lines[i])
            i += 1
            continue
        i = current.end
        if current.path not in focus.rows:
            continue
        if current.path == path and focus.omitted:
            rendered.append("Corpo do alvo recortado pelo foco da pergunta: linhas omitidas "
                            + _runs(focus.omitted, sorted(payloads[path][1])) + ".")
        rendered.append(current.render(rows=focus.rows[current.path]))
    paths = tuple(p for p in context.paths if p in focus.rows)
    return SourceContext(context.revision, paths, "\n".join(rendered), tuple(focus.rows[path]),
                         context.base_context, lines_by_path=tuple((p, tuple(focus.rows[p])) for p in paths))
