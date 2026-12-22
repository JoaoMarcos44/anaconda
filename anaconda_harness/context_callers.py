"""Resolve inferred declarations and the callers relevant to the question."""
from __future__ import annotations

import time
from dataclasses import replace
from functools import cache
from itertools import chain

from . import chat_context, cross_file, privacy, question_focus, snapshot as snapshots
from .planning import inventory_order
from .slicing import physical_lines
from .snapshot import MAX_FILES, MAX_TOTAL_BYTES

from .chat_context import SourceContext, _merged_block
from .context_files import _check_deadline
from .question_target import _Frame, _SOURCE_SUFFIXES, _frame_match, _question_frames

_INFERENCE_SUFFIXES = (".py", ".java", ".ts", ".tsx", ".go", ".rs")
_INFERENCE_MAX_FILES = 128
_INFERENCE_MAX_BYTES = 4 * MAX_TOTAL_BYTES
_COMPANION_LINES = 40


def _read_all(index, paths):
    """Every given inventory file, read in capture-sized batches; None when any of them stays out."""
    files, batch, size = {}, [], 0
    for path in paths:
        entry = index.entries[path].size
        if batch and (len(batch) >= MAX_FILES or size + entry > MAX_TOTAL_BYTES):
            files.update(snapshots.read_inventory(index, batch).files)
            batch, size = [], 0
        batch.append(path)
        size += entry
    if batch:
        files.update(snapshots.read_inventory(index, batch).files)
    return files if files.keys() == set(paths) else None


def _companion_rows(source, companion, target, targets, question):
    """A caller of the target sends its call sites; any other named symbol its definition when short."""
    rows = question_focus.call_rows(source, companion, target.name, target_path=target.path,
                                    targets=targets, question=question)
    if rows:
        return rows
    lines = physical_lines(source)
    last = companion.last if companion.last - companion.first < _COMPANION_LINES else companion.signature_end
    return {n: lines[n - 1] for n in range(companion.first, last + 1) if lines[n - 1].strip()}


def _frame_rows(source, definition, line):
    lines = physical_lines(source)
    wanted = {*range(definition.first, definition.signature_end + 1),
              *range(line, min(definition.last, line + 5) + 1)}
    return {n: lines[n - 1] for n in sorted(wanted) if n <= len(lines) and lines[n - 1].strip()}


def _frame_target(index, question, deadline):
    """Innermost trace frame inside a function: (definition, [(caller definition, rows, source)]).

    Python prints the innermost frame last, other runtimes first. An absolute path matching only a bare file name
    is someone else's file, not this repository's.
    """
    frames = _question_frames(question)
    ordered = [f for f in frames if not f.python] + [f for f in reversed(frames) if f.python]
    located, sources, definitions = {}, {}, {}
    matches = {}
    available = index.resolution_paths
    for frame in ordered:
        _check_deadline(deadline)
        if frame.path not in matches:
            matches[frame.path] = _frame_match(frame.path, available)
        path, depth = matches[frame.path]
        if path is None or not path.casefold().endswith(_INFERENCE_SUFFIXES):
            continue
        if frame.path.startswith("/") and depth < 2:
            continue
        if path in index.size_limits:
            if not located:
                return None  # The explicit path route reports the size of the required target.
            continue
        if path not in sources:
            source = snapshots.read_inventory(index, [path]).files.get(path)
            sources[path] = source
            definitions[path] = question_focus.definitions(path, source) if source is not None else ()
        definition = question_focus.enclosing(definitions[path], frame.line)
        if definition is not None:
            # Recursion can repeat a definition. Keep the line nearest the failure.
            located.setdefault(definition, frame.line)
            if len(located) == 3:
                break  # One target and at most two callers.
    if not located:
        return None
    (target, _), *callers = located.items()
    return target, [(d, _frame_rows(sources[d.path], d, line), sources[d.path]) for d, line in callers]


def _named_in_scope(index, question, deadline, *, callee=None):
    """Unique definitions in mention order, files read and Python import targets, or None."""
    if not question_focus.mentions_code(question, _SOURCE_SUFFIXES, callee=callee):
        return None
    paths = [p for p in inventory_order(index.entries, {}) if p.casefold().endswith(_INFERENCE_SUFFIXES)]
    if (not paths or len(paths) > _INFERENCE_MAX_FILES
            or sum(index.entries[p].size for p in paths) > _INFERENCE_MAX_BYTES):
        return None
    files = _read_all(index, paths)
    if files is None:
        return None
    found = []
    for path, source in files.items():
        _check_deadline(deadline)
        found.extend(question_focus.definitions(path, source))
    _check_deadline(deadline)
    named = question_focus.named_definitions(question, found, _SOURCE_SUFFIXES, callee=callee)
    return (named, files, question_focus.PythonTargets(files, found, index.scope)) if named else None


def _named_target(index, question, deadline):
    """The first function or method the question names without a file, unique in the scope, and the others."""
    located = _named_in_scope(index, question, deadline)
    if located is None:
        return None
    (target, *others), files, targets = located
    return target, [(other, _companion_rows(files[other.path], other, target, targets, question), files[other.path])
                    for other in others]


def _inferred_target(index, question, target):
    """A target the question implies: a trace frame's enclosing function or a uniquely named definition.

    The inference is a refinement over untrusted text: any failure of its own, or its time budget running out,
    returns None so the question keeps its previous route.
    """
    filenames, functions = target
    if not question or functions:
        return None
    deadline = time.monotonic() + chat_context._INFERENCE_SECONDS
    try:
        if filenames and all(isinstance(name, _Frame) for name in filenames):
            return _frame_target(index, question, deadline)
        return None if filenames else _named_target(index, question, deadline)
    except Exception:  # noqa: BLE001 - see docstring: the previous route answers instead
        return None


def _with_named_callers(index, question, functions, context, budget, *, previous=None):
    """Explicit route: callers of the target the question names send their call sites (never other symbols).

    A refinement over untrusted text: an ambiguous name, any failure or the time budget leaves the context as is.
    """
    if len(functions) != 1 or not question or not context.paths or context.reference_paths:
        return context
    leaf = functions[0].replace("::", ".").rsplit(".", 1)[-1]
    try:
        # Python can check the caller's binding against the already selected file.
        callee = functions[0] if context.paths[0].casefold().endswith(".py") else None
        located = _named_in_scope(index, question, time.monotonic() + chat_context._INFERENCE_SECONDS, callee=callee)
        if located is None:
            # An unresolved mention does not supersede an approved caller.
            # Its underlying target must still match and the whole selection must fit.
            if (previous is not None and previous.base_context is not None
                    and previous.base_context.text == context.text and previous.size_bytes <= budget):
                return previous
            return context
        named, files, targets = located
        callers = [(definition, rows, files[definition.path]) for definition in named
                   if ((definition.path, definition.name) != (context.paths[0], callee) if callee
                       else definition.leaf != leaf)
                   for rows in (question_focus.call_rows(files[definition.path], definition, functions[0],
                                                         target_path=context.paths[0], targets=targets,
                                                         question=question),)
                   if rows]
        return _with_companions(context, callers, budget) if callers else context
    except Exception:  # noqa: BLE001 - see docstring: the explicit context answers on its own
        return context


def _join_companion(text, merged, path, rows, source, role):
    """Extend a tentative selection with lines from a source checked by _checked_companions."""
    known = merged.get(path, ())
    if known is None:
        return text
    if not rows:
        return None
    rows = cross_file.caller_rows(path, source, rows)
    if set(rows) <= set(known):
        return text
    if path in merged:
        joined = _merged_block(text, tuple(merged), path, rows)
        if joined is None:
            return None
        text, merged[path] = joined
        return text
    merged[path] = tuple(sorted(rows))
    return text + "\n" + chat_context._numbered_source(role, {"path": path, "lines": list(rows.items())})


def _checked_companions(companions):
    """Share a full source check across choices only within the current selection."""
    @cache
    def allowed(path, source):
        return not privacy.privacy_flags({path: source})

    for definition, site, source in companions:
        if not isinstance(site, question_focus.CallSite):
            site = question_focus.CallSite(site, {}, frozenset())
        if (allowed(definition.path, source)
                and all(allowed(path, package) for path, (_, package) in site.exports.items())):
            yield definition, site, source


def _try_companion(context, best, definition, source, exports, rows):
    """A caller and its reexports enter or leave together."""
    merged = dict(best.lines_by_path)
    prefix = best.text
    for path, (proof, package) in exports.items():
        prefix = _join_companion(prefix, merged, path, proof, package, "reexportação")
        if prefix is None:
            return None
    text = _join_companion(prefix, merged, definition.path, rows, source,
                           f"chamador ou símbolo citado: {definition.name}")
    if text is None or text == best.text:
        return None
    lines = merged[context.paths[0]] if context.lines else context.lines
    return SourceContext(context.revision, tuple(merged), text, lines, context, fallback_factory=lambda: best,
                         lines_by_path=tuple(merged.items()), restorable=context.restorable)


def _with_companions(context, companions, budget):
    """Prefer full results in mention order, then partial calls, then optional neighboring text."""
    best = context
    compact, expansions = [], []
    for definition, site, source in _checked_companions(companions):
        caller = definition, source, site.exports
        if site.optional:
            expansions.append((*caller, site.rows))
        candidate = _try_companion(context, best, *caller, site.required_rows())
        if candidate is None:
            continue
        if candidate.size_bytes > budget:
            if site.results:
                compact.append((*caller, site.required_rows(include_results=False)))
            continue
        if site.results:
            # A longer follow-up can shed a return without losing the approved call and its proof.
            reduced = _try_companion(context, best, *caller, site.required_rows(include_results=False))
            if reduced is not None:
                candidate = replace(candidate, fallback_factory=lambda previous=reduced: previous)
        best = candidate

    for choice in chain(compact, expansions):
        candidate = _try_companion(context, best, *choice)
        if candidate is not None and candidate.size_bytes <= budget:
            best = candidate
    return best
