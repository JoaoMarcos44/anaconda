"""Resolve inferred declarations and the callers relevant to the question."""
from __future__ import annotations

import time
from bisect import bisect_right
from collections import Counter
from dataclasses import replace
from functools import cache
from itertools import chain
from pathlib import PurePosixPath

from . import lazy_re as re
from . import chat_context, cross_file, envelope, privacy, question_focus, scope_lookup, snapshot as snapshots
from .languages import SCRIPT_SUFFIXES
from .other_definitions import ALONE_SUFFIXES
from .planning import inventory_order
from .slicing import physical_lines
from .source_layout import _masked
from .snapshot import MAX_FILES, MAX_TOTAL_BYTES

from .chat_context import SourceContext, _merged_block
from .context_files import _check_deadline
from .question_target import _Frame, _SOURCE_SUFFIXES, _frame_match, _question_frames

_INFERENCE_SUFFIXES = (".py", ".java", ".go", ".rs", *SCRIPT_SUFFIXES, *sorted(ALONE_SUFFIXES))
_INFERENCE_MAX_FILES = 128
_INFERENCE_MAX_BYTES = 4 * MAX_TOTAL_BYTES
_COMPANION_LINES = 40
_MAX_HOMONYMS = 6
_PLACES_EACH = 3  # of each name, when a question has several with many definitions
_MAX_OVERLOADS = 24
_MAX_SIGNATURES = 30
_CROWD_FILES = 64
_TINY_SCOPE = 4_096
_HOMONYM_LINES = 120


def _batches(index, paths):
    """The paths in lists that fit one capture each."""
    batch, size = [], 0
    for path in paths:
        entry = index.entries[path].size
        if batch and (len(batch) >= MAX_FILES or size + entry > MAX_TOTAL_BYTES):
            yield batch
            batch, size = [], 0
        batch.append(path)
        size += entry
    if batch:
        yield batch


def _read_all(index, paths):
    """Every given inventory file, read in capture-sized batches; None when any of them stays out."""
    files = {}
    for batch in _batches(index, paths):
        files.update(snapshots.read_inventory(index, batch).files)
    return files if files.keys() == set(paths) else None


def _files_naming(index, paths, functions):
    """In a scope larger than one capture, the text of every file that may define one of the functions; else None."""
    if not scope_lookup.exceeds_capture(index, paths):
        return None
    chosen = scope_lookup.narrowed(index, paths, functions, fits=lambda found: _within_inference(index, found))
    return None if chosen is None else _read_all(index, chosen)


def _homonyms(index, names):
    """The definitions with the asked names, when one capture cannot show them: (first, its source, the others, total).

    That is a scope larger than one capture or a file above its limit. A name alone does not say which definition the
    question means. Each answers with its own path, so none is guessed.
    """
    paths = [p for p in inventory_order(index.entries, {}) if p.casefold().endswith(_INFERENCE_SUFFIXES)]
    large = scope_lookup.oversized_texts(index, names) if names else {}
    if scope_lookup.exceeds_capture(index, paths):
        files = _files_naming(index, paths, names) if names else None
        if files is None and names:
            return _crowd_of(index, paths, names)
    else:
        files = _read_all(index, paths) or {} if large else None
    if files is None:
        return None
    files = {**files, **large}
    return _chosen(_definitions(files), files, names)


def _crowd_note(total, name):
    """What the sources leave out. A negative total counts only the files that were read."""
    if total > 0:
        return f"nome com {total} definições, aqui só as primeiras e a assinatura de outras (cite o arquivo): {name}"
    if -total > _MAX_HOMONYMS:
        return f"nome com pelo menos {-total} definições, aqui só as primeiras e a assinatura de outras (cite o arquivo): {name}"
    return f"nome escrito em muitos arquivos, pode haver outra definição fora das fontes (cite o arquivo): {name}"


def _crowd_of(index, paths, names):
    """The first definitions of a name that more files declare than the limits let this lookup read."""
    from .usage_context import _is_test
    homes = [path for path, declares in scope_lookup.files_naming(index, paths, names) or () if declares]
    chosen = []
    for path in sorted(homes, key=lambda path: (_is_test(path), path.count("/"), path)):
        if len(chosen) == _CROWD_FILES or not _within_inference(index, [*chosen, path]):
            break
        chosen.append(path)
    if not chosen or not (files := _read_all(index, chosen)):
        return None
    found = _crowd(_definitions(files), files, names)
    return found and (*found[:3], -found[3])  # There may be more in the files that were not read.


def _called(index, functions, question, *, required):
    """What `_homonyms` answers, for a scope that fits one capture. Java stays out: the JDK already looked for the name.

    When the answer is not `required`, a tiny scope and a name that is not a function keep the whole files.
    """
    paths = [p for p in inventory_order(index.entries, {}) if p.casefold().endswith(_INFERENCE_SUFFIXES) and not p.casefold().endswith(".java")]
    if not question or scope_lookup.exceeds_capture(index, paths) or not (files := _read_all(index, paths)):
        return None
    found, names = _definitions(files), question_focus.named_words(question)
    known = bool(names) and all(_named(found, name) for name in names)
    if not required and (not known or sum(map(len, files.values())) <= _TINY_SCOPE):
        return None
    for asked in (names if known else (), question_focus.as_written(question, functions), functions):
        if asked and (chosen := _chosen(found, files, asked)):
            return chosen
    return None


def _chosen(found, files, names):
    chosen, crowded, total = [], False, 0
    for name in names:
        same = [d for d in _named(found, name) if d not in chosen]
        if not _too_many([*chosen, *same]):
            chosen += same
        else:
            crowded = True
    if crowded and len(names) > 1:
        # Together they are too many to send. Each name keeps its first places, so none of them is silently left out.
        chosen = list(dict.fromkeys(d for name in names for d in _first_places(_named(found, name))))
        total = {scope_lookup.split(name)[1]: count for name in names if (count := len(_named(found, name))) > _PLACES_EACH}
    if not chosen:
        return _crowd(found, files, names)
    blocked = {d.path for d in chosen if privacy.privacy_flags({d.path: files[d.path]})}
    from .usage_context import _is_test
    target, *others = sorted(chosen, key=lambda d: (d.path in blocked, _is_test(d.path)))  # a helper of the tests is rarely the one asked about
    return target, files[target.path], _as_companions(others, files), total


def _crowd(found, files, names):
    """A name with many definitions: the first ones, outside the tests, and only the signature of the next ones.

    A Java method keeps its error, which asks for the file.
    """
    from .usage_context import _is_test
    same = list(dict.fromkeys(d for name in names for d in _named(found, name)))
    if not same or any(d.path.casefold().endswith(".java") for d in same):
        return None
    blocked = {path for path in {d.path for d in same} if privacy.privacy_flags({path: files[path]})}
    target, *others = sorted(same, key=lambda d: (d.path in blocked, _is_test(d.path), d.path.count("/"), d.path, d.first))
    others = [d for d in others if d.path not in blocked]
    whole = [(d, _definition_rows(files[d.path], d), files[d.path]) for d in others[:_MAX_HOMONYMS - 1]]
    signatures = [(d, _definition_rows(files[d.path], d, 0), files[d.path]) for d in others[_MAX_HOMONYMS - 1:_MAX_SIGNATURES]]
    return target, files[target.path], [*whole, *signatures], len(same)


def _first_places(definitions):
    """A few definitions of one name: outside the tests, from the file with more of them, which is where it belongs."""
    from .usage_context import _is_test
    here = Counter(d.path for d in definitions)
    return sorted(definitions, key=lambda d: (_is_test(d.path), -here[d.path], d.path.count("/"), d.path, d.first))[:_PLACES_EACH]


def _first_of_many(files, name):
    """(the first definitions of a name with many, outside the tests, and how many there are) or None."""
    same = [d for d in _named(_definitions(files), name, exact=True) if not privacy.privacy_flags({d.path: files[d.path]})]
    return (_as_companions(_first_places(same), files), len(same)) if same else None


def _too_many(definitions):
    """Whether these homonyms do not tell which one is asked. The overloads of a method are one answer."""
    return len({(d.path, d.name) for d in definitions}) > _MAX_HOMONYMS or len(definitions) > _MAX_OVERLOADS


def _definitions(files):
    return [d for path, source in files.items() for d in question_focus.definitions(path, source)]


def _named(found, name, *, exact=False):
    """The definitions with this name: the exact spelling, or `totalPedido` for `total_pedido` when none has it.

    `name()` more often means the function of a module than a method, so functions come first.
    """
    owner, leaf = scope_lookup.split(name)
    same = [d for d in found if d.leaf == leaf and (not owner or d.owner == owner)]
    same = same if same or exact else [d for d in found if question_focus.same_name(d.leaf, leaf)
                    and (not owner or question_focus.same_name(d.owner, owner))]
    return sorted(same, key=lambda d: bool(d.owner))


def _as_companions(definitions, files):
    return [(d, _definition_rows(files[d.path], d, _HOMONYM_LINES), files[d.path]) for d in definitions]


def _companions_named(files, names):
    """The definitions of the names in these files, unless there are too many to tell apart."""
    defined = _definitions(files)
    found = list(dict.fromkeys(d for name in names for d in _named(defined, name, exact=True)))
    return [] if _too_many(found) else _as_companions(found, files)


def _oversized_definitions(index, path, names):
    """(first, its source, the others) for names that a file above the capture limit defines, or None."""
    files = scope_lookup.oversized_texts(index, path=path)
    chosen, found = [], _definitions(files)
    for name in names:
        same = _named(found, name)
        if not name.rpartition(".")[0] and any(not d.owner for d in same):
            same = [d for d in same if not d.owner]
        if not same or _too_many([*chosen, *same]):
            return None
        chosen += [d for d in same if d not in chosen]
    if not chosen:
        return None
    return chosen[0], files[path], _as_companions(chosen[1:], files)


_CALL = re.compile(r"(?:(?P<owner>[\w$]+)[ \t]*(?:\?\.|\.|->|::)[ \t]*)?(?P<name>[A-Za-z_$][\w$]*[?!]?)(?=[ \t]*(?:<[^<>()]*>[ \t]*)?\()")
_BARE = re.compile(r"(?:(?P<owner>[\w$]+)[ \t]*(?:&?\.|::)[ \t]*)?(?P<name>[a-z_]\w*[?!]?)")  # Ruby needs no parenthesis.
_SELF = frozenset({"this", "$this", "self", "Self", "super", "static", "cls"})
_MAX_CALLED = 8
_CALLED_LINES = 40
_CALLED_BYTES = 6_000


def _with_called(context, chosen, source, budget):
    """Add the short functions of the same file that the chosen definitions call, found by the name.

    It is for a definition without a dependency analysis: the helper next to it usually explains what it does.
    """
    path = chosen[0].path
    suffix = PurePosixPath(path).suffix.casefold()
    rows = _masked(suffix, source)
    if not rows or context is None or context.notes:  # A definition cut by the budget has no room for its helpers.
        return context
    called, by_name = {}, {}
    for item in question_focus.definitions(path, source):
        by_name.setdefault(item.leaf, []).append(item)
    for target in chosen:
        for match in (match for row in rows[target.first - 1:target.last] if len(row) <= 2_000
                      for match in (_BARE if suffix == ".rb" else _CALL).finditer(row)):
            owner = match["owner"] or ""
            # In Ruby the receiver can be a call too: `size.zero?` calls `size`.
            for owner, name in (("", owner), (owner, match["name"])) if owner and suffix == ".rb" else ((owner, match["name"]),):
                owners = ("", target.owner) if not owner else (target.owner,) if owner in _SELF else (owner,)
                for item in by_name.get(name, ()):
                    if item.owner in owners and item not in chosen:
                        called.setdefault(item)
    companions = [(item, _definition_rows(source, item, _CALLED_LINES), source) for item in list(called)[:_MAX_CALLED]]
    return _with_companions(context, companions, min(budget, context.size_bytes + _CALLED_BYTES)) if companions else context


_TYPE_WORDS = "class|struct|union|interface|enum|trait|object|record|module|extension|protocol|actor|mixin"


def _definition_alone(revision, definition, source, budget):
    """The definition itself when its dependencies cannot be proven and the whole file cannot go."""
    chat_context._refuse_secrets({definition.path: source})
    lines = physical_lines(source)
    header = {}
    outside = re.compile(rf"::\s*~?\s*{re.escape(definition.leaf)}(?!\w)")  # C++ writes the class in the name itself.
    if definition.owner and not any(outside.search(line) for line in lines[definition.first - 1:definition.signature_end]):
        owner = re.escape(definition.owner)
        opening = re.compile(rf"\b(?:{_TYPE_WORDS})\s+(?:\w+(?:::|\.))*`?{owner}\b(?!::)|\bimpl\b.*\b{owner}\b")
        above = next((n for n in range(definition.first - 1, 0, -1) if opening.search(lines[n - 1])), None)
        header = {above: lines[above - 1]} if above is not None else {}
    body = sorted({**header, **_definition_rows(source, definition, len(lines) + 1)}.items())

    def first(count):
        # The confirmation shows the note, so the person also knows that the end of the function stays out.
        note = "" if count == len(body) else (
            f"definição acima do orçamento, {count} de {len(body)} linhas nas fontes: {definition.name} em {_shown(definition.path)}")
        block = chat_context._numbered_source(f"definição sem análise de dependências: {definition.name}",
                                              {"path": definition.path, "lines": body[:count]})
        return SourceContext(revision, (definition.path,), f"{note}\n{block}" if note else block,
                             tuple(n for n, _ in body[:count]), notes=(note,) if note else ())

    if (context := first(len(body))).size_bytes <= budget:
        return context
    # The longest beginning that fits, at least the whole signature.
    signature = sum(n <= definition.signature_end for n, _ in body)
    count = bisect_right(range(len(body)), budget, key=lambda count: first(count).size_bytes) - 1
    return first(count) if count >= signature else None


def _shown(path):
    """A path in a line of ours: a file name can hold a line break, a control character or a credential."""
    return envelope.escape(privacy.display_path(path))


def _oversized_note(index, names, *, sent=(), required=False):
    """Tell that a definition with an asked name stays out because its file is too large.

    It is an error when no other file writes the name or when the question cannot do without it.
    """
    if (home := scope_lookup.oversized_home(index, names, sent)) is None:
        return ""
    name, path, declared_elsewhere, written_elsewhere = home
    size = -(-index.oversized[path].size // 1024)
    if written_elsewhere and not required:
        which = "outra definição" if declared_elsewhere else "definição"
        return f"{which} fora das fontes, em arquivo de {size} KiB: {name} em {_shown(path)}"
    raise ValueError(f"`{name}` está em {_shown(path)}, de {size} KiB. Um arquivo acima de "
                     f"{index.size_limits[path] // 1024} KiB só entra como recorte de uma função, até "
                     f"{scope_lookup.MAX_EXCERPT_FILE_BYTES // 1024} KiB. Pergunte por uma função ou um método dele.")


def _same_name_note(definitions):
    """The sources carry every definition of a repeated name. The question can cite a file to choose one."""
    paths = {}
    for path, leaf in definitions:
        paths.setdefault(leaf, []).append(path)
    repeated = [(leaf, len(found)) for leaf, found in paths.items() if len(set(found)) > 1]
    return "\n".join(f"{n} definições com o mesmo nome (cite o arquivo para escolher uma): {leaf}" for leaf, n in repeated)


def _name_note(ranking, names):
    """Tell the model that the asked name is absent, or too common for the sources to say which one is meant."""
    named = ", ".join(names[:3])
    if ranking.absent:
        return f"nome não encontrado nos arquivos do escopo: {named}"
    if ranking.homes > _MAX_HOMONYMS:
        return f"nome definido em {ranking.homes} arquivos do escopo, aqui só parte deles (cite o arquivo): {named}"
    return ""


def _without_secrets(files):
    """The files without a possible secret and a line naming the others."""
    flagged = [path for path, text in files.items() if privacy.privacy_flags({path: text})]
    if not flagged:
        return files, ""
    named = ", ".join(map(_shown, flagged[:3])) + (f" e mais {len(flagged) - 3}" if len(flagged) > 3 else "")
    return ({path: text for path, text in files.items() if path not in flagged},
            f"{chat_context.WITHHELD_FILES}: {named}")


def _definition_rows(source, definition, limit=_COMPANION_LINES):
    """The whole definition when short, otherwise its signature."""
    lines = physical_lines(source)
    last = definition.last if definition.last - definition.first < limit else definition.signature_end
    return {n: lines[n - 1] for n in range(definition.start, last + 1) if lines[n - 1].strip()}


def _companion_rows(source, companion, target, targets, question):
    """A caller of the target sends its call sites; any other named symbol its definition when short."""
    rows = question_focus.call_rows(source, companion, target.name, target_path=target.path,
                                    targets=targets, question=question)
    return rows or _definition_rows(source, companion)


def _frame_rows(source, definition, line):
    lines = physical_lines(source)
    wanted = {*range(definition.start, definition.signature_end + 1),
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
        if path not in sources:
            if path in index.size_limits:
                source = scope_lookup.oversized_texts(index, path=path).get(path)
                if source is None and not located:
                    return None  # The explicit path route reports the size of the required target.
            else:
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


def _within_inference(index, paths):
    return (len(paths) <= _INFERENCE_MAX_FILES
            and sum(index.entries[p].size for p in paths) <= _INFERENCE_MAX_BYTES)


def _python_targets(index, files, found, deadline):
    """A text filter cannot rule out a competing module or a package that supplies its own attribute."""
    modules = [path for path in files if path.casefold().endswith(".py")]
    if not modules:
        return question_focus.PythonTargets(files, found, index.scope)
    parents = {path.removesuffix("/__init__.py").rpartition("/")[0] + "/__init__.py" for path in modules}
    pending = sorted((parents & index.entries.keys()) - files.keys())
    if pending and len(files) + len(pending) <= _INFERENCE_MAX_FILES:
        size = sum((index.entries.get(path) or index.oversized[path]).size for path in chain(files, pending))
        if size <= _INFERENCE_MAX_BYTES:
            # Only the import proof sees these extra files. A missing package body leaves the call unproven.
            files = files.copy()
            for batch in _batches(index, pending):
                try:
                    files.update(snapshots.read_inventory(index, batch, deadline=deadline).files)
                except (OSError, ValueError):
                    break
    return question_focus.PythonTargets(files, found, index.scope, module_paths=index.resolution_paths)


def _named_in_scope(index, question, deadline, *, callee=None, target_path=None):
    """Unique definitions in mention order, files read and Python import targets, or None."""
    if not question_focus.mentions_code(question, _SOURCE_SUFFIXES, callee=callee):
        return None
    paths = [p for p in inventory_order(index.entries, {}) if p.casefold().endswith(_INFERENCE_SUFFIXES)]
    if paths and not _within_inference(index, paths):
        # Every file that writes one of the names is read, so a single definition is the only one in the scope.
        names = question_focus.named_words(question, _SOURCE_SUFFIXES)
        paths = scope_lookup.narrowed(index, paths, names, fits=lambda chosen: _within_inference(index, chosen),
                                      keep=target_path, deadline=deadline)
    if not paths:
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
    return (named, files, _python_targets(index, files, found, deadline)) if named else None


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
        located = _named_in_scope(index, question, time.monotonic() + chat_context._INFERENCE_SECONDS, callee=callee,
                                  target_path=context.paths[0])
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
    block = chat_context._numbered_source(role, {"path": path, "lines": list(rows.items())})
    return f"{text}\n{block}" if text else block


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


def _try_companion(context, best, definition, source, exports, rows, role=None):
    """A caller and its reexports enter or leave together."""
    merged = dict(best.lines_by_path)
    prefix = best.text
    for path, (proof, package) in exports.items():
        prefix = _join_companion(prefix, merged, path, proof, package, "reexportação")
        if prefix is None:
            return None
    text = _join_companion(prefix, merged, definition.path, rows, source,
                           role or f"chamador ou símbolo citado: {definition.name}")
    if text is None or text == best.text:
        return None
    lines = merged[context.paths[0]] if context.lines else context.lines
    return SourceContext(context.revision, tuple(merged), text, lines, context, fallback_factory=lambda: best,
                         lines_by_path=tuple(merged.items()), restorable=context.restorable, notes=best.notes)


def _with_companions(context, companions, budget, role=None, *, fits=None):
    """Prefer full results in mention order, then partial calls, then optional neighboring text.

    `fits` can check the final framing and notices before an excerpt displaces later choices.
    """
    best = context
    compact, expansions = [], []
    for definition, site, source in _checked_companions(companions):
        caller = definition, source, site.exports
        if site.optional:
            expansions.append((*caller, site.rows))
        candidate = _try_companion(context, best, *caller, site.required_rows(), role)
        if candidate is None:
            continue
        if candidate.size_bytes > budget or (fits is not None and not fits(candidate)):
            if site.results:
                compact.append((*caller, site.required_rows(include_results=False)))
            continue
        if site.results:
            # A longer follow-up can shed a return without losing the approved call and its proof.
            reduced = _try_companion(context, best, *caller, site.required_rows(include_results=False), role)
            if reduced is not None:
                candidate = replace(candidate, fallback_factory=lambda previous=reduced: previous)
        best = candidate

    for choice in chain(compact, expansions):
        candidate = _try_companion(context, best, *choice, role)
        if candidate is not None and candidate.size_bytes <= budget and (fits is None or fits(candidate)):
            best = candidate
    return best
