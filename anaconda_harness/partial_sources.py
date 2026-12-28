"""Attach what a selection leaves out, and select a part of the files that cannot go whole."""
from __future__ import annotations

from dataclasses import replace
from functools import partial
from pathlib import PurePosixPath

from . import lazy_re as re
from . import dependency_context, envelope, file_overview, question_focus, scope_lookup, snapshot as snapshots, usage_context
from .chat_context import _refuse_secrets
from .context_callers import (
    _INFERENCE_SUFFIXES, _MAX_OVERLOADS, _companions_named, _crowd_note, _definition_alone, _definition_rows, _files_naming, _first_of_many, _named,
    _oversized_definitions, _oversized_note, _read_all, _same_name_note, _shown, _with_called, _with_companions, _without_secrets,
)
from .context_files import _cited_path
from .other_definitions import ALONE_SUFFIXES
from .question_target import _Frame
from .question_focus import named_words
from .question_usage import asked_usage, asks_about_tests, asks_comparison, cited_subject
from .snapshot import MAX_FILE_BYTES
from .target_context import _FILE_TARGET_CONTEXT, _excerpt_context

_NOTE_BYTES = 256  # room for the line that says what the sources leave out


# The word next to "função" or "method", or right before "em ARQUIVO". The name of the file is a NUL here.
_PLAIN = re.compile(r"\b(?:fun[çc][ãa]o|m[ée]todo|function|method|funci[óo]n|func|fn)[ \t]{1,3}[\"'“‘]?(?P<after>[^\W\d]\w{0,79})"
                    r"|\b(?P<before>[^\W\d]\w{0,79})[\"'”’]?[ \t]{1,3}(?:function|method)\b"
                    r"|\b(?P<here>[^\W\d]\w{0,79})[\"'”’]?[ \t]{1,3}(?:em|no|na|do|da|de|in|from|of|en|del|dans)[ \t]{1,3}(?:(?:o|the|el|le)[ \t]{1,3})?(?:(?:arquivo|file|archivo|fichier)[ \t]{1,3})?[\"'`“‘]?\0",
                    re.IGNORECASE)


def _attach_citations(context, note, data_text, data_rows):
    """Keep required blocks and absence notes on every smaller approved selection."""
    if context is None:
        return None
    # A budget reduction can remove part of a previously selected call chain.
    current = note(context) if callable(note) else note
    body = context.text.partition("\n")[2] if context.text.startswith(envelope.LEGEND_HEAD) else context.text
    text = "\n".join(part for part in (current, body, data_text) if part)
    rows = (*context.lines_by_path, *data_rows)

    def fallback():
        return _attach_citations(context.fallback_context, note, data_text, data_rows)

    def fit(limit):
        return _attach_citations(context.fit_factory(limit - overhead), note, data_text, data_rows)

    result = replace(context, text=text, paths=tuple(path for path, _ in rows), lines_by_path=rows,
                     notes=(*current.splitlines(), *context.notes),
                     base_context=None, fallback_factory=fallback if context.may_reduce else None,
                     fit_factory=fit if context.fit_factory else None)
    overhead = result.size_bytes - context.size_bytes
    return result


def _overview(index, revision, budget, paths, question):
    """The outline of files that do not fit whole. One with a possible secret refuses the question, as when it fits."""
    files = {}
    for path in paths:
        captured = (snapshots.read_inventory(index, [path]).files if path in index.entries
                    else scope_lookup.oversized_texts(index, path=path))
        files.update(captured)
    _refuse_secrets(files)
    return file_overview.select(revision, files, min(budget, MAX_FILE_BYTES), question)


def _large_review(index, revision, budget, question, paths):
    """The outline and the functions of the large files that a review of the project cannot take whole, or None when it has none."""
    files = {}
    for path in paths:
        files |= snapshots.read_inventory(index, [path]).files if path in index.entries else scope_lookup.oversized_texts(index, path=path)
    files, note = _without_secrets(files)
    context = file_overview.select(revision, files, min(budget - len(note.encode("utf-8")) - 1, MAX_FILE_BYTES), question) if files else None
    return _attach_citations(context, note, "", ()) if context and note else context


def _usage_context(index, revision, budget, filenames, question):
    """The places that use a name, when the question asks for them and the scope answers; None keeps the usual routes."""
    if len(filenames) < 2 and not any(isinstance(f, _Frame) for f in filenames):
        try:
            context = dependency_context.select(index, revision, budget, question, *filenames)
        except Exception:  # noqa: BLE001 - as below
            context = None
        if context is not None:
            return context
    if (asked := asked_usage(question)) is None or len(filenames) > 1 or any(isinstance(f, _Frame) for f in filenames):
        return None
    name, written_as_code = asked
    path = None
    if filenames:
        literal = _cited_path(filenames[0])
        matches = {p for p in (literal, f"{index.scope}/{literal}") if p in index.resolution_paths} or {
            p for p in index.resolution_paths if "/" not in literal and PurePosixPath(p).name == literal}
        if len(matches) != 1:
            return None  # The usual route says which file is absent or ambiguous.
        path, = matches
    explain = None
    if filenames and len(question) <= 600 and _EXPLANATION.match(question):
        if _MODULE_SCOPE.search(question.replace(filenames[0], "\0")):
            explain = "file"
        elif _focus_candidate(question, filenames[0]) == name or cited_subject(question) == name:
            explain = "function"
    try:
        selected = usage_context.select(index, revision, budget - _NOTE_BYTES, name, path, declared=not written_as_code,
                                       tests=asks_about_tests(question), explain=explain, defer_notes=True)
    except Exception:  # noqa: BLE001 - a refinement over untrusted text: the usual routes answer instead
        return None
    if selected is None:
        return None
    context, note = selected
    if callable(note):
        # Reserve the initial space for labels even on smaller excerpts.
        note = partial(note, limit=budget - context.size_bytes)
    return _attach_citations(context, note, "", ())


def _oversized_context(index, revision, budget, path, names):
    """The lines of the named definitions when their file is above the capture limit, or None."""
    if (found := _oversized_definitions(index, path, names)) is None:
        return None
    target, source, others = found
    _refuse_secrets({path: source})
    budget, suffix, context = min(budget, MAX_FILE_BYTES), PurePosixPath(path).suffix.casefold(), None
    if suffix == ".py" or suffix in _FILE_TARGET_CONTEXT:
        try:
            context = _excerpt_context({path: source}, revision, (path,), suffix, target.name, budget, None)
        except (SyntaxError, ValueError, RecursionError, OverflowError, MemoryError):
            context = None  # Without a proven excerpt the definition goes alone.
    proven, context = context is not None, context or _definition_alone(revision, target, source, budget)
    context = context and _with_companions(context, others, budget)
    return context if proven or context is None else _with_called(context, [target, *(d for d, *_ in others)], source, budget)


def _named_in_file(revision, files, name, budget, full=None):
    """The definitions with this name in the one cited file, when no parser of the language proves an excerpt."""
    (path, source), = files.items()
    if PurePosixPath(path).suffix.casefold() not in ALONE_SUFFIXES:
        return None
    found = _named(question_focus.definitions(path, source), name, exact=True)
    context = _definition_alone(revision, found[0], source, budget) if found else None
    if context is None:
        return None
    others = [(other, _definition_rows(source, other), source) for other in found[1:_MAX_OVERLOADS]]
    context = _with_called(_with_companions(context, others, budget), found[:_MAX_OVERLOADS], source, budget)
    return full.context if full is not None and full.context.size_bytes <= context.size_bytes else context


_EXPLANATION = re.compile(
    r"^\s*(?:explain|how|why|what does|explique|explica|como|por que|o que)\b", re.I)
_BROADER_REQUEST = re.compile(
    r"[.?!;]\s*\S|\n|\b(?:whole|entire|all|every|full|overview|summari[sz]e|rest|other|imports?|"
    r"remaining|demais|tod[oa]s?|inteir[oa]|complet[oa]|geral|resum[oa]|restante|outr[oa]s?|importa[^\W\d]*)\b", re.I)
# "The file shop.py" is a citation. "How the file is organized" asks about the module.
_MODULE_SCOPE = re.compile(
    r"\b(?:(?:the|this|that)[ \t]+(?:file|module)|(?:o|do|no|este|esse|deste|desse|neste|nesse)[ \t]+(?:arquivo|m[óo]dulo))"
    r"\b(?![ \t]*[\"'`“‘]?\0)|\b(?:file|module) (?:structure|layout|organi[sz]ation|purpose|overview)\b", re.I)
_FOCUS_SUFFIXES = {".py", ".ts", ".tsx", ".java", ".go", ".rs"}


def _focus_candidate(question, filename):
    """A single code-like name beside a cited file or function label in a short explanation request."""
    if (len(question) > 600 or isinstance(filename, _Frame)
            or PurePosixPath(filename).suffix.casefold() not in _FOCUS_SUFFIXES or not _EXPLANATION.match(question)):
        return None
    text = question.replace(filename, "\0")
    if _BROADER_REQUEST.search(text) or _MODULE_SCOPE.search(text) or asks_comparison(question):
        return None
    words = named_words(text)
    if len(words) != 1 or not words[0].isidentifier():
        return None
    name, = words
    return name if any(m[m.lastgroup] == name for m in _PLAIN.finditer(text)) else None


def _focused_name(question, filename, files):
    """Keep the file route unless the question names exactly one definition in the captured text."""
    if not (name := _focus_candidate(question, filename)) or asked_usage(question):
        return None
    (path, source), = files.items()
    # A second definition can have an ordinary name such as total. Do not hide it,
    # or pick a winner when different owners declare the same method.
    mentioned = set(re.findall(r"\w+", question.replace(filename, "\0")))
    matches = [d.leaf for d in question_focus.definitions(path, source) if d.leaf in mentioned]
    return name if matches == [name] else None


def _plain_name(question, filename, files):
    """A word such as `vender` in "o que faz vender em loja.ts?" or "a função vender", when this file declares it, or None."""
    text = question.replace(filename, "\0")
    asked = dict.fromkeys(match[match.lastgroup] for match in _PLAIN.finditer(text))
    if not asked:
        return None
    declared = {d.leaf for path, source in files.items() for d in question_focus.definitions(path, source)}
    return next((word for word in asked if word in declared), None)


def _with_same_names(index, revision, budget, names, found, targeted):
    """The first of the definitions that share a name, as `targeted` shows it, with the others and what stayed out."""
    target, source, others, total = found
    # The first one is a file without a possible secret when there is any. Otherwise every definition is blocked.
    _refuse_secrets({target.path: source})
    alone = lambda: _with_called(_definition_alone(revision, target, source, budget), [target], source, budget)  # noqa: E731
    try:
        first = targeted(target)
    except Exception:  # noqa: BLE001 - its dependencies are not proven and the whole file does not fit
        first = alone()
    if first is None:
        # Found, but not even its signature fits. Other files would not answer.
        raise ValueError("O alvo completo excede o orçamento. Ajuste /orcamento antes de enviar.")
    context = _with_companions(first, others, budget)
    if total:
        counts = total if isinstance(total, dict) else {target.leaf: total}
        noted = _attach_citations(context, "\n".join(_crowd_note(count, name) for name, count in counts.items()), "", ())
        return noted if noted.size_bytes <= budget else context
    if left := _left_out(context, others):
        # What the first one uses explains less than another definition, which may be the one that the question means.
        simple = _definition_alone(revision, target, source, budget)
        less = simple and _with_companions(simple, others, budget)
        if less and len(_left_out(less, others)) < len(left):
            context, left = less, _left_out(less, others)
        context = _with_companions(context, [(d, _definition_rows(text, d, 0), text) for d, _, text in left], budget)
        left = _left_out(context, others)
    context = _with_notes(context, index, names, [(d.path, d.leaf) for d in (target, *(d for d, *_ in others))], budget)
    noted = _attach_citations(context, "\n".join(f"outra definição fora das fontes, acima do orçamento: {d.name} em {_shown(d.path)}" for d, *_ in left), "", ()) if left else context
    return noted if noted.size_bytes <= budget else context


def _left_out(context, others):
    sent = {path: rows for path, rows in context.lines_by_path}
    return [item for item in others if item[0].path not in sent or sent[item[0].path] is not None and item[0].first not in sent[item[0].path]]


def _with_compared(context, index, question, resolved, budget):
    """The other names of a comparison: "compare total() com `Caixa.fechar`" cannot be answered with one of them."""
    known = {scope_lookup.split(name)[1] for name in resolved}
    others = [name for name in named_words(question) if scope_lookup.split(name)[1] not in known]
    if not others or not asks_comparison(question):
        return context
    paths = [path for path in index.entries if path.casefold().endswith(_INFERENCE_SUFFIXES)]
    files = (_files_naming if scope_lookup.exceeds_capture(index, paths) else lambda *found: _read_all(*found[:2]))(
        index, paths, others) or {}
    companions = _companions_named(files, others)
    noted = context
    for name in others if not companions else ():
        # Too many places declare this name to send them all: the first ones, and the count.
        if found := _first_of_many(files, name):
            companions += found[0]
            noted = _attach_citations(noted, _crowd_note(found[1], name), "", ())
    return _with_companions(noted if noted.size_bytes <= budget else context, companions, budget)


def _with_oversized(context, index, names, known, budget):
    """Add the definitions of the same names in files too large to capture: `known` ones are not the only ones."""
    if not index.oversized:
        return context
    files = {path: text for path, text in scope_lookup.oversized_texts(index, names).items() if path not in context.paths}
    companions = _companions_named(files, names)
    return _with_notes(_with_companions(context, companions, budget), index, names,
                       [*known, *((d.path, d.leaf) for d, *_ in companions)], budget)


def _with_notes(context, index, names, definitions, budget):
    """Say when a name repeats among the sent (path, name) definitions and when another one had to stay out."""
    try:
        outside = _oversized_note(index, names, sent=context.paths)
    except ValueError:
        outside = ""  # The context already has a definition.
    repeated = _same_name_note(found for found in definitions if found[0] in context.paths)
    note = "\n".join(filter(None, (repeated, outside)))
    noted = _attach_citations(context, note, "", ()) if note else context
    return noted if noted.size_bytes <= budget else context
