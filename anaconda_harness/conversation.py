"""Text conversations with bounded history and a single in-memory Git context."""
from __future__ import annotations

import time
from collections.abc import Callable
from contextlib import nullcontext
from copy import copy
from dataclasses import dataclass, field
from functools import cached_property, partial
from pathlib import Path, PurePosixPath

from . import (
    changes_context, chat_context, chat_history, dependency_context, document_context, file_overview, folder_context, git_cache, howto_context, java_context, nested_functions, privacy, project_context,
    providers, question_focus, scope_lookup, snapshot as snapshots, type_context, word_context,
)
from .display import Cancelled, activity
from .ledger import conversation_receipt
from .locking import audit_lock
from .path_spelling import as_committed, in_scope as _in_scope
from .planning import inventory_order, plan
from .policy import ScopePolicy as ScopePolicy
from .privacy import privacy_flags as privacy_flags
from .provenance import require_identity
from .review import DEFAULT_MODELS as DEFAULT_MODELS, MAX_REPLY_BYTES
from .python_parsing import reuse_module_trees
from .slicing import committed_slice
from .snapshot import MAX_FILE_BYTES, SOURCE_EXTENSIONS, inventory, read_inventory as read_inventory

from .chat_context import (
    ChatSettings, GitScope, Revision, SourceContext, _DEPENDENCY_FLOOR as _DEPENDENCY_FLOOR, _FULL_HEADER,
    _GUIDE as _GUIDE, _OPAQUE_ARGUMENT as _OPAQUE_ARGUMENT, _dependency_block as _dependency_block,
    _json as _json, _merged_block as _merged_block, _numbered_source as _numbered_source, _refuse_secrets,
    _sized,
)
from .context_callers import (
    _called, _crowd_note, _definition_alone, _files_naming, _homonyms, _inferred_target, _name_note, _oversized_note, _with_called, _with_companions,
    _with_named_callers, _without_secrets,
)
from .context_files import (
    _capture_limit, _cited_data_files, _cited_path, _cited_scope, _data_blocks, _imported_names as _imported_names, _is_data,
    _whole_files_context, _with_referenced_data, _without_frames,
)
from .partial_sources import (
    _attach_citations, _named_in_file, _oversized_context, _overview, _usage_context, _with_compared,
    _with_notes, _with_oversized,
)
from .question_changes import asked_changes
from .question_target import (
    _AdjacentNames, _Frame, _InvalidTraceLine, _LANGUAGE_QUALIFIED_SUFFIXES, _NEW_JAVA_METHOD_PREFIX,
    _SOURCE_SUFFIXES, _TraceFrame, _frame_file as _frame_file, _frame_match as _frame_match,
    _guard_java_signature, _question_frames, _question_target, _reordered_caller, _single_symbol,
    quote_paths, separate_scripts,
)
from .question_usage import asked_usage
from .target_context import (
    _UnresolvedName, _WholeFile, _covered_imports as _covered_imports, _cross_file_context,
    _dependency_payload as _dependency_payload, _java_excerpt as _java_excerpt, _java_reference_context,
    _qualified_java_target, _resolve_named_targets, _single_target_context, _source_json,
    _with_dependencies as _with_dependencies, _without_sent_names as _without_sent_names, _with_python_support,
)

MAX_PAIRS = 8
MAX_HISTORY_BYTES = 1024 * 1024
MAX_QUESTION_BYTES = MAX_REPLY_BYTES

# Experimental C5 switch for slicing targets and dependencies by question focus.
# Disabled because development precision rose from 0.51 to 0.58 while complete cases fell from 25 to 21.
QUESTION_FOCUS = False
_OVERVIEW_FILES = 4


def _question_focus(context, index, path, source, name, question):
    """Keep the target statements the question points at; the context stays as is when nothing is proven."""
    if not (QUESTION_FOCUS and question) or context.reference_paths:
        return context
    from .focus_experiment import focused  # the switch is off by default
    return focused(context, index, path, source, name, question)


def _targeted_context(index, revision, budget, target, *, exact_java=False, scoped_java=False, question=""):
    """Return the captured context and the names that actually resolved in it."""
    filenames, functions = target
    adjacent = isinstance(functions, _AdjacentNames)
    cited_suffix = PurePosixPath(filenames[0]).suffix.casefold() if len(filenames) == 1 else ""
    language_qualified = (cited_suffix in _LANGUAGE_QUALIFIED_SUFFIXES
                          and len(functions) == 1 and "." in functions[0])
    qualified, mixed = (False, False) if language_qualified else _qualified_java_target(filenames, functions)
    available = index.entries
    names = index.resolution_paths
    if (not filenames and not qualified and len(functions) == 1 and index.scope in available
            and PurePosixPath(index.scope).suffix.casefold() in SOURCE_EXTENSIONS - {".py", ".java"}):
        filenames = (index.scope,)
    requested = set()
    for filename in filenames:
        literal = _cited_path(filename)
        matches = {p for p in (literal, f"{index.scope}/{literal}") if p in names}
        if not matches and "/" not in filename:
            matches = {p for p in names if PurePosixPath(p).name == literal}
        if not matches and snapshots.secret_name(literal):
            raise ValueError("O arquivo citado tem nome de credencial, como token ou password, e fica fora da leitura. "
                             "Cole na pergunta o trecho que pode ser enviado.")
        if len(matches) != 1:
            raise ValueError("Arquivo citado ausente ou ambíguo no escopo autorizado. Confira /indexar e /escopo.")
        path, = matches
        if path in index.size_limits and len(filenames) == 1 and functions and not scoped_java and (
                context := _oversized_context(index, revision, budget, path, functions)):
            return context, functions
        requested.add(path)
    if beyond := sorted(requested & index.size_limits.keys()):
        if not functions and (context := _overview(index, revision, budget, sorted(requested), question)):
            return context, functions
        raise _capture_limit(index.size_limits[beyond[0]], excerpt=not functions)
    extensions = (".java",) if qualified else (".py", ".java")
    paths = sorted(requested) if requested else [
        p for p in inventory_order(available, {}) if p.casefold().endswith(extensions)
    ]
    oversized = paths == [index.scope] and available[index.scope].size > MAX_FILE_BYTES
    naming = None if requested or not functions else _files_naming(index, paths, functions)
    if naming is not None:
        paths = list(naming)
        snapshot = snapshots.Snapshot(index.repo, index.commit, index.scope, naming, dict(index.skipped))
    else:
        snapshot = (snapshots.read_inventory(index, paths, exact_python=not exact_java, exact_java=exact_java)
                    if oversized else snapshots.read_inventory(index, paths))
    if not requested.issubset(snapshot.files):
        raise ValueError("Um arquivo citado ficou fora dos limites de captura. Confira /indexar e /escopo.")
    if qualified and not filenames and set(paths) - snapshot.files.keys():
        raise ValueError("O lote Java ficou incompleto. Cite o arquivo Java para localizar o método qualificado.")
    unresolved = None
    java_methods = {}
    python_trees = {}
    if functions and not language_qualified:
        try:
            java_methods, functions, python_trees = _resolve_named_targets(
                snapshot.files, revision.root, functions, requested)
        except ValueError as error:
            if adjacent:
                # Fall back to the cited file alone, reusing its snapshot and the file-only routing rules.
                functions = ()
                qualified = mixed = False
                question = ""
            elif (qualified or scoped_java or not filenames or len(requested) != 1 or len(functions) != 1
                  or not next(iter(requested)).casefold().endswith(".py")):
                raise
            else:
                # An unproven plain name in one cited Python file keeps the general whole-file answer.
                unresolved = error
    if scoped_java and functions and java_methods is None:
        raise ValueError("O JDK 17 ou superior é necessário para localizar os métodos Java existentes.")
    files = {p: snapshot.files[p] for p in sorted(requested)}
    _refuse_secrets(files)
    if (unresolved is not None or not java_methods and cited_suffix != ".py") and nested_functions.inside(files, functions) and (
            context := _nested_context(index, revision, budget, functions, question, *files)) is not None:
        return context, ()
    if (java_methods and not mixed and len(files) == len(functions) == 1
            and next(iter(files)).casefold().endswith(".java")
            and len(java_methods) > 1):
        # Only a lookup restricted to the target file proves its same-file dependency closure.
        java_methods = java_context.find_methods(files, functions, revision.root)
    if mixed:
        return _java_reference_context(files, revision, functions[0], budget, java_methods), functions
    full = None
    if oversized:
        budget = min(budget, MAX_FILE_BYTES)
    if not qualified and not oversized:
        text = _source_json(files, _FULL_HEADER)
        if len(text.encode("utf-8")) <= budget:
            if unresolved is None and not len(files) == len(functions) == 1:
                return _whole_files_context(index, revision, files, text, budget, question), functions
            full = _WholeFile(revision, *next(iter(files.items())), budget, text)
            if unresolved is not None:
                return full.context, functions
    if unresolved is not None:
        raise unresolved
    if len(files) == len(functions) == 1:
        if context := _named_in_file(revision, files, functions[0], budget, full):
            return context, functions
        context, proven = _single_target_context(files, revision, filenames, cited_suffix, functions[0], budget,
                                                 java_methods, full, adjacent)
        if context is not None:
            (path, source), = files.items()
            if not proven:
                return context, functions
            context = _cross_file_context(context, index, revision, path, source, functions[0], budget, question)
            if (path in python_trees and not oversized and "." not in functions[0]
                    and not question_focus.mentions_code(question, _SOURCE_SUFFIXES, callee=functions[0])):
                context = _with_python_support(context, path, source, functions[0], budget, python_trees[path])
            return _question_focus(context, index, path, source, functions[0], question), functions
    if filenames and not functions and (context := file_overview.select(revision, files, budget, question)):
        return context, functions
    if filenames and not functions and len(files) == 1 and next(iter(files)).casefold().endswith(".java"):
        raise ValueError("O arquivo Java completo excede o orçamento. Na pergunta, cite o arquivo e "
                         "indique um método como nomeDoMetodo() ou método `nomeDoMetodo`. "
                         "Você também pode aumentar /orcamento.")
    raise ValueError("O alvo completo excede o orçamento. Ajuste /orcamento antes de enviar.")


def _slice_context(revision: Revision, budget: int) -> SourceContext:
    excerpt = committed_slice(revision, revision.line)
    lines = [(row["line"], row["text"]) for row in excerpt["lines"]]
    text = chat_context._numbered_source("fatia", {"path": revision.scope, "lines": lines,
                                      "unresolved_names": excerpt["graph"]["unresolved_names"],
                                      "approximations": excerpt["graph"]["approximations"]})
    if _sized(text) > budget:
        raise ValueError("A fatia excede o orçamento de contexto. Ajuste /orcamento.")
    return SourceContext(revision, (revision.scope,), text, tuple(number for number, _ in lines))


def _with_cited_data(revision, budget, target, data_names, **options):
    """Cited data files follow the context the rest of the question selects, numbered and within the budget."""
    filenames, functions = target
    data_files, missing = _cited_data_files(revision, data_names)
    code = tuple(name for name in filenames if not _is_data(name))
    blocks = _data_blocks(data_files)
    note = "\n".join(f"arquivo citado não encontrado no escopo: {name}" for name in missing)
    data_text = "\n".join(block for _, block in blocks.values())
    data_rows = tuple((path, numbers) for path, (numbers, _) in blocks.items())
    if data_files and not code and isinstance(functions, _AdjacentNames):
        functions = ()  # A name beside a data file is a key in it, not a function.
    if data_files and not code and not functions:
        result = _attach_citations(SourceContext(revision, (), ""), note, data_text, data_rows)
        if result.size_bytes <= budget:
            return result
    else:
        # Numbered code already pays for the legend. Reserve only the added lines first.
        # A JSON context or an escape can add the full legend or just its escape sentence.
        reserve = sum(1 + len(part.encode("utf-8")) for part in (note, data_text) if part)
        while reserve < budget:
            context = _build_context(revision, budget - reserve, (code, functions), cited_paths=blocks.keys(), **options)
            result = _attach_citations(context, note, data_text, data_rows)
            if result.size_bytes <= budget:
                return result
            actual = result.size_bytes - context.size_bytes
            if actual <= reserve:
                break
            reserve = actual
    raise ValueError("Os dados citados excedem o orçamento. Ajuste /orcamento.")


def _build_context(revision: Revision, budget: int, target=((), ()), *, scoped_java=False,
                   question: str = "", previous: SourceContext | None = None,
                   plan_limit: int | None = None, cited_paths=(), names=(), other_subject=False) -> SourceContext:
    if revision.line is not None:
        return _slice_context(revision, budget)
    filenames, functions = target
    if (changes := asked_changes(question)) and not cited_paths:
        context = changes_context.select(revision, budget, changes, filenames, functions, question)
        if context is not None:
            return context
    data_names = [name for name in filenames if _is_data(name)]
    if data_names:
        return _with_cited_data(revision, budget, target, data_names, scoped_java=scoped_java, question=question)
    exact_python = (_single_symbol(functions) and "." not in functions[0]
                    and revision.scope.casefold().endswith(".py")
                    and (not filenames or len(filenames) == 1 and _cited_scope(filenames[0]) == revision.scope))
    exact_java = (not scoped_java and len(filenames) == len(functions) == 1 and "." in functions[0]
                  and revision.scope.casefold().endswith(".java") and _cited_scope(filenames[0]) == revision.scope)
    index = inventory(revision.location, revision.scope, permits=revision.policy.includes,
                      include_config=revision.include_config, exact_python=exact_python, exact_java=exact_java)
    if (index.repo, index.commit) != (revision.root, revision.commit):
        raise ValueError("O commit mudou durante a preparação. Repita a pergunta.")
    filenames, question = as_committed(index.resolution_paths, filenames, question)
    target = filenames, functions
    if index.scope in index.size_limits and (not filenames or scoped_java):
        asked = () if scoped_java else tuple(functions) or question_focus.named_words(question, _SOURCE_SUFFIXES)
        if asked and (context := _oversized_context(index, revision, budget, index.scope, asked)):
            return context
        if not asked and not scoped_java and (context := _overview(index, revision, budget, [index.scope], question)):
            return context
        raise _capture_limit(index.size_limits[index.scope], excerpt=not asked and not scoped_java)
    if not index.entries and not index.size_limits and snapshots.secret_name(index.scope):
        raise ValueError("O escopo tem nome de credencial, como token ou password, e fica fora da leitura. "
                         "Cole na pergunta o trecho que pode ser enviado.")
    if scoped_java and index.scope not in index.entries:
        raise ValueError("O arquivo Java selecionado está ausente ou fora dos limites de captura.")
    if not scoped_java and (context := _usage_context(index, revision, budget, filenames, question)) is not None:
        return context
    if question and not scoped_java and not any(target) and (
            context := document_context.select(revision, budget, question) or folder_context.select(index, revision, budget, question) or (previous is None or howto_context.asked_firmly(question)) and howto_context.select(index, revision, budget, question)):
        return context
    if question and not scoped_java and not functions and len(filenames) < 2 and not any(isinstance(name, _Frame) for name in filenames):
        cited = [path for path in index.resolution_paths if filenames and f"/{path}".endswith("/" + _cited_path(filenames[0]))]
        words = question.replace(filenames[0], " ") if filenames else question
        if (not filenames or len(cited) == 1) and (context := type_context.select(index, revision, budget, words, *cited)):
            return context
    started = time.monotonic()
    inferred = None if scoped_java else _inferred_target(index, question, target)
    if inferred is not None and time.monotonic() - started < chat_context._INFERENCE_SECONDS / 2:
        definition, companions = inferred
        try:
            context, _ = _targeted_context(index, revision, budget, ((definition.path,), (definition.name,)),
                                           question=question)
        except Exception:  # noqa: BLE001 - an implied target never fails a question the previous route answers
            context = None
        if context is not None:
            context = _with_referenced_data(_with_companions(context, companions, budget), revision, budget, cited_paths)
            if filenames:
                return context
            sent = (definition.name, *(companion.name for companion, *_ in companions if companion.path in context.paths))
            context = _with_compared(context, index, question, sent, budget)
            asked = question_focus.named_words(question, _SOURCE_SUFFIXES)
            return _with_oversized(
                context, index, (definition.name, *asked), [(definition.path, definition.leaf)], budget)
    if previous is not None and previous.paths and not any(target):
        # An unproven follow-up must not widen the selection to the entire scope. A name with a definition is proven.
        asked = () if filenames or cited_paths else question_focus.named_words(question, _SOURCE_SUFFIXES)
        again = None if filenames or cited_paths else partial(type_context.implied_function, question=question, sent=previous.text)
        return ((asked or again) and _homonyms_context(index, revision, budget, asked, question, lookup=_homonyms if asked else again)
                or other_subject and word_context.another_subject(index, revision, budget, question, previous) or previous)
    cited = target
    target = _without_frames(target, index.resolution_paths)
    if any(target):
        try:
            context, resolved = _targeted_context(index, revision, budget, target, exact_java=exact_java,
                                                  scoped_java=scoped_java, question=question)
        except _UnresolvedName:
            frames = tuple(name for name in cited[0] if isinstance(name, _Frame))
            java = any(path.casefold().endswith(".java") for path in index.entries)
            new_method = java and _NEW_JAVA_METHOD_PREFIX.search(question)
            # The class that the question writes tells `DBImpl::Get()` from the other methods called `Get`.
            lookups = () if scoped_java or filenames or new_method else (
                question_focus.as_written(question, functions), functions)
            for asked in dict.fromkeys(lookups):
                if (context := _homonyms_context(index, revision, budget, asked, question)) is not None:
                    return context
            if lookups and (context := _homonyms_context(index, revision, budget, functions, question, lookup=partial(
                    _called, question=question, required=java))) is not None:
                return context
            if lookups and (context := _nested_context(index, revision, budget, functions, question)) is not None:
                return context
            # Java and new-method proposals keep their hard errors: a missing name there may be a new method
            # only one cited Java file authorizes.
            if scoped_java or java or not functions or len(frames) != len(cited[0]) or _NEW_JAVA_METHOD_PREFIX.search(question):
                if not scoped_java and not filenames:
                    _oversized_note(index, functions, required=True)  # Say which file has it, when one does.
                raise
            return _unnamed_context(revision, budget, frames, question, cited_paths, names=functions)
        context = _with_named_callers(index, question, resolved, context, budget, previous=previous)
        context = _with_referenced_data(context, revision, budget, cited_paths)
        if not filenames and not scoped_java:
            context = _with_compared(context, index, question, resolved, budget)
        known = [(context.paths[0], scope_lookup.split(name)[1]) for name in resolved]
        return context if filenames or scoped_java else _with_oversized(context, index, resolved, known, budget)
    # Only the whole-file plan may drop files to make room for a long question.
    if plan_limit is not None:
        budget = min(budget, plan_limit)
    # An unresolved name may fall through to the whole-file plan. Explicit data already has a block.
    if cited_paths and not index.entries.keys() - cited_paths:
        return SourceContext(revision, (), "")
    names = tuple(names) or question_focus.named_words(question, _SOURCE_SUFFIXES)
    if not cited_paths and (context := _homonyms_context(index, revision, budget, names, question)
                            or _nested_context(index, revision, budget, names, question)
                            or not names and _homonyms_context(index, revision, budget, (), question, lookup=partial(
                                type_context.implied_function, question=question)) or None) is not None:
        return context
    general = project_context.kind(question) if question and not names and not cited_paths and not project_context.small(index, budget) else None
    if general == "overview" and (context := project_context.overview(index, revision, budget, question)):
        return context
    if (general is None and question and not cited_paths and not project_context.small(index, budget)
            and (context := word_context.select(index, revision, budget, question, names))):
        return context
    note = _oversized_note(index, names)
    order = [p for p in inventory_order(index.entries, {}) if p not in cited_paths and index.entries[p].size <= budget]
    about, large = [], scope_lookup.exceeds_capture(index, order)
    if general == "review":
        about, partial_note = project_context.review_files(index, order)
        note = "\n".join(filter(None, (partial_note, note)))
    elif large:
        # A capture holds a small part of a large scope: try the files the question is about before any other.
        ranking = scope_lookup.ranked(index, order, question, names)
        about, note = ranking.files, "\n".join(filter(None, (_name_note(ranking, names), note)))
        if ranking.absent and not about:
            # Nothing in the scope answers. Any other file would only cost tokens and suggest that it does.
            return _attach_citations(SourceContext(revision, (), ""), note, "", ())

    def render(files: dict[str, str]) -> str:
        return _source_json(files)

    if budget < len(render({}).encode("utf-8")):
        raise ValueError("O orçamento é insuficiente para incluir fontes. Consulte /orcamento.")
    selected, notes = {}, note
    for paths in filter(None, (about, order)):
        files = snapshots.read_inventory(index, paths).files
        # One file with a possible secret does not block a large scope: it stays out, and the model is told so.
        files, omitted = _without_secrets(files) if large or general else (files, "")
        notes = "\n".join(filter(None, (note, omitted)))
        available = budget - (len(notes.encode("utf-8")) + 1 if notes else 0)
        if available < len(render({}).encode("utf-8")):
            break
        rank = {path: position for position, path in enumerate(about)}
        selected, _ = plan(files, available, {}, render, scope=index.scope, rank=rank)
        if selected:
            break
    if not selected:
        # Every file is larger than the budget: outline the ones the question is about, or the first ones.
        paths = [p for p in inventory_order({**index.entries, **index.oversized}, {}) if p not in cited_paths]
        if ranking := scope_lookup.ranked(index, [p for p in paths if p in index.entries], question, names).files:
            paths = ranking
        if context := _overview(index, revision, budget, paths[:_OVERVIEW_FILES], question):
            return context
        raise ValueError("Nenhum arquivo elegível cabe no contexto. Ajuste /escopo ou /orcamento.")
    _refuse_secrets(selected)

    def fit_whole_files(limit):
        chosen = {}
        for path, source in selected.items():
            candidate = {**chosen, path: source}
            if len(render(candidate).encode("utf-8")) <= limit:
                chosen = candidate
        return SourceContext(revision, tuple(chosen), render(chosen)) if chosen else None

    context = SourceContext(revision, tuple(selected), render(selected),
                            fit_factory=fit_whole_files if len(selected) > 1 else None)
    return _attach_citations(context, notes, "", ()) if notes else context


def _nested_context(index, revision, budget, functions, question, path=None):
    """The function that declares the asked one inside, or None when that is not the reason why the name is unknown."""
    if len(functions) != 1:
        return None
    context = _homonyms_context(index, revision, budget, functions, question,
                                lookup=lambda index, names: nested_functions.holder(index, names[0], path))
    if context is None:
        return None
    noted = _attach_citations(context, f"função interna, declarada dentro de outra: {functions[0]}", "", ())
    return noted if noted.size_bytes <= budget else context


def _homonyms_context(index, revision, budget, names, question, *, lookup=_homonyms):
    """Each of the few definitions that share a name in a large scope, or None to keep the whole-file plan."""
    try:
        found = lookup(index, names)
    except Exception:  # noqa: BLE001 - a refinement over untrusted text: the whole-file plan answers instead
        return None
    if found is None:
        return None
    target, source, others, total = found
    # The first one is a file without a possible secret when there is any. Otherwise every definition is blocked.
    _refuse_secrets({target.path: source})
    try:
        context, _ = _targeted_context(index, revision, budget, ((target.path,), (target.name,)), question=question)
    except Exception:  # noqa: BLE001 - its dependencies are not proven and the whole file does not fit
        context = _definition_alone(revision, target, source, budget)
        context = context and _with_called(context, [target], source, budget)
    if context is None:
        # Found, but not even its signature fits. Other files would not answer.
        raise ValueError("O alvo completo excede o orçamento. Ajuste /orcamento antes de enviar.")
    context = _with_companions(context, others, budget)
    if total:
        noted = _attach_citations(context, _crowd_note(total, target.leaf), "", ())
        return noted if noted.size_bytes <= budget else context
    definitions = [(d.path, d.leaf) for d in (target, *(d for d, *_ in others))]
    return _with_notes(context, index, names, definitions, budget)


def _unnamed_context(revision, budget, frames, question, cited_paths=(), names=()):
    """An absent or ambiguous name is dropped: the frames alone answer first, then what a question naming nothing
    gets (inference, then the whole-scope plan). Both stay within the same authorized scope."""
    if frames:
        try:
            return _build_context(revision, budget, (frames, ()), question=question, cited_paths=cited_paths)
        except ValueError:
            pass  # The frames alone do not fit or resolve: the question is answered as if it named nothing.
    return _build_context(revision, budget, ((), ()), question=question, cited_paths=cited_paths, names=names)


def _messages(history: list[tuple[str, str]], question: str) -> list[dict]:
    return [*chat_history.messages(history), {"role": "user", "content": question}]


def _confirmed_rows(lines: tuple[int, ...], restorable: tuple[int, ...] | None) -> set[int]:
    allowed = set(lines)
    return allowed | set(restorable) if restorable else allowed


def _within_confirmed(base: SourceContext, confirmed: SourceContext) -> bool:
    """A fallback may only send files and lines the confirmed selection already covered (None = whole file)."""
    lines, restorable = dict(confirmed.lines_by_path), dict(confirmed.restorable)
    for path, rows in base.lines_by_path:
        if path not in lines:
            return False
        if lines[path] is None:
            continue
        if rows is None or not _confirmed_rows(lines[path], restorable.get(path)).issuperset(rows):
            return False
    return True


@dataclass
class Prompt:
    system: str
    sources: SourceContext | None
    messages: list[dict]
    history_bytes: int = field(default=0, init=False)
    excerpts: tuple[str, ...] = field(default=(), init=False, repr=False)

    @cached_property
    def text(self) -> str:
        return self._render(chat_context._json(msg) for msg in self.messages)

    def _render(self, lines) -> str:
        parts = [self.system]
        if self.sources:
            parts.append(self.sources.text)
        return "\n".join([*parts, *lines])

    def size(self) -> int:
        return len(self.text.encode("utf-8"))

    def fit_history(self, history: list[tuple[str, str]], budget: int, *, excerpts: tuple[str, ...] = ()) -> int:
        """Fit the required question and source first, then the newest whole turns."""
        if not history and not self.sources and not excerpts:
            return self.size()
        lines = list(map(chat_context._json, self.messages))
        start = 2 * len(history)
        size = len(self.system.encode("utf-8"))
        for line in lines[start:]:
            size += 1 + len(line.encode("utf-8"))
        if self.sources:
            size += self.sources.size_bytes + 1
            if size > budget and self.sources.fit_factory:
                candidate = self.sources.fit_factory(budget - (size - self.sources.size_bytes))
                if candidate and _within_confirmed(candidate, self.sources):
                    size += candidate.size_bytes - self.sources.size_bytes
                    self.sources = candidate
            while size > budget and (base := self.sources.fallback_context):
                if not _within_confirmed(base, self.sources):
                    break
                size += base.size_bytes - self.sources.size_bytes
                self.sources = base

        # Each JSON message includes a leading newline in the final wire text.
        required = size
        while start and size < budget:
            pair_size = len(lines[start - 2].encode("utf-8")) + len(lines[start - 1].encode("utf-8")) + 2
            if size + pair_size > budget:
                break
            size += pair_size
            start -= 2
        if start:
            del history[:start // 2]
            self.messages = self.messages[start:]
            del lines[:start]
        elif excerpts:
            # Older excerpts are ordinary history data. The current question, sources and full turns go first.
            self.excerpts = chat_history.fit_excerpts(excerpts, budget - size)
            if self.excerpts:
                message = chat_history.excerpt_message(self.excerpts)
                self.messages.insert(0, message)
                lines.insert(0, chat_context._json(message))
                size += 1 + len(lines[0].encode("utf-8"))
        self.history_bytes = size - required
        self.text = self._render(lines)
        return size

    def submit(self, settings: ChatSettings, *, authorized: bool = False, data_dir: Path | None = None) -> tuple[str, dict | None, dict]:
        provider = providers.get(settings.provider)
        if provider.needs_consent and not authorized:
            raise ValueError(f"Autorize explicitamente o envio da pergunta ao {provider.label}.")
        revision = self.sources.revision if self.sources else None
        profile = data_dir if data_dir is not None else revision.profile if revision else Path(".anaconda")
        selection_id = self.sources.selection_id if self.sources else None
        with conversation_receipt(profile, provider=provider.client, model=settings.model,
                                  commit=revision.commit if revision else None, selection_id=selection_id) as (receipt_id, execution):
            level = f" · {settings.effort}" if settings.effort else ""
            from .motion import HINT
            activity(f"Contacting {provider.destination} · {settings.model}{level} · {HINT}")
            reply = provider.complete(self.text, settings.model, authorized=authorized, blue=settings.blue,
                                      effort=settings.effort)
            execution.update(reply.execution, usage=reply.usage)
            if execution["identity_status"] == "mismatch":
                require_identity(settings.model, execution)
        return reply.text, reply.usage, {"attempt_id": receipt_id, "provider_execution": execution}


def source_budget(settings: ChatSettings, question: str) -> int:
    """Bytes left for source after instructions, the serialized question and one separator."""
    return settings.budget - Prompt(settings.instructions, None, _messages([], question)).size() - 1


@dataclass(frozen=True)
class PromptPreview:
    """Local wire sizes and selected locations, without any message or file contents."""
    prompt_bytes: int
    source_bytes: int
    history_bytes: int
    turns: int
    commit: str | None
    lines_by_path: tuple[tuple[str, tuple[int, ...] | None], ...]
    prompt_tokens: int | None = None
    excerpts: int = 0
    notes: tuple[str, ...] = ()


@dataclass
class Conversation:
    history: list[tuple[str, str]] = field(default_factory=list)
    context: SourceContext | None = None
    binding: tuple[ChatSettings, Revision | None] | None = None
    approved: bool = False
    target: tuple[tuple[str, ...], tuple[str, ...]] = ((), ())
    builds: int = 0
    hits: int = 0
    last_usage: dict | None = None
    last_prompt_bytes: int | None = None
    last_usage_source: str | None = None
    last_provider: str | None = None
    last_elapsed_ms: int | None = None
    last_history_window: tuple[int, int] | None = None  # prior turns sent, prior turns available
    excerpts: tuple[str, ...] = field(default=(), repr=False)

    _frames: tuple[_TraceFrame, ...] | None = field(default=None, init=False, repr=False)

    def compact(self, *, keep: int = 1, preview: bool = False) -> chat_history.Compaction:
        plan, excerpts = chat_history.compact(self.history, self.excerpts, keep=keep, max_pairs=MAX_PAIRS)
        if not preview and plan.summarized:
            self.excerpts = excerpts
            del self.history[:plan.summarized]
        return plan

    def clear(self, *, preserve_last_response: bool = False) -> None:
        self._frames = None
        self.binding = None
        self.target = ((), ())
        self.context = None
        if not preserve_last_response:
            self.last_usage = None
            self.last_prompt_bytes = None
            self.last_usage_source = None
            self.last_provider = None
            self.last_elapsed_ms = None
            self.last_history_window = None
        self.history.clear()
        self.excerpts = ()
        self.approved = False

    def _bind(self, settings: ChatSettings, revision: Revision | None, question: str) -> None:
        typed, in_scope = question, partial(_in_scope, revision)
        question = separate_scripts(quote_paths(question, in_scope), in_scope)
        target = _question_target(question, go_scope=revision.scope) if revision and revision.line is None else ((), ())
        if target[1] and _NEW_JAVA_METHOD_PREFIX.search(question) and any(
            not path.casefold().endswith(".java") for path in target[0]
        ):
            raise ValueError("Um método novo só é aceito em um único arquivo Java citado.")
        binding = (settings, revision)
        if revision and revision.line is None:
            previous_paths = self.context.paths if self.context and self.binding == binding else ()
            _guard_java_signature(question, target[0], (*previous_paths, revision.scope))
        scoped_java = False
        if (revision and revision.line is None and not target[0] and revision.scope.casefold().endswith(".java")
                and _NEW_JAVA_METHOD_PREFIX.search(question)):
            scoped_target = _question_target(question, java_scope=revision.scope)
            if scoped_target[0]:
                target, scoped_java = scoped_target, True
        paths, symbols = target
        # _Frame compares equal to the literal path and drops its line. Keep the
        # ordered trace separately so a new frame can select a different function.
        frames = tuple(_question_frames(question)) if any(isinstance(p, _Frame) for p in paths) else None
        # A pair of alternatives and two explicitly requested functions can spell the same names.
        last_symbols = self.target[1]
        same_symbols = symbols == last_symbols and _single_symbol(symbols) == _single_symbol(last_symbols)
        repeats_approved_symbols = self.approved and not paths and bool(symbols) and same_symbols
        # A pasted trace may spell the same path differently. Resolve the new
        # frames before deciding whether the approved evidence has changed.
        compare_traces = (self.approved and bool(frames) and bool(self._frames) and frames != self._frames
                          and not symbols and not self.target[1]
                          and all(isinstance(p, _Frame) for p in (*paths, *self.target[0])))
        last_question = separate_scripts(quote_paths(self.history[-1][0], in_scope), in_scope) if self.history else ""
        # The adjacent name can be a definition in this file or a caller elsewhere.
        # Resolve again before retaining an approval for the same names and path.
        compare_caller = (
            self.approved and self.binding == binding and len(paths) == 1 and paths == self.target[0]
            and not frames and not self._frames and _reordered_caller(last_symbols, symbols)
            and not question_focus.changed_mentions(question, last_question, _SOURCE_SUFFIXES)
        )
        same_target = paths == self.target[0] and same_symbols
        continue_turns = same_target or repeats_approved_symbols or compare_traces or compare_caller
        if self.binding != binding or (any(target) and not continue_turns):
            previous = self.binding[0] if self.binding else settings
            preserve = previous == settings or previous.provider != settings.provider
            self.clear(preserve_last_response=preserve)
            self.binding = binding
        if revision is None:
            return
        if not revision.policy.allow_send or not revision.policy.includes(revision.scope):
            raise ValueError("A política deste repositório bloqueia o contexto solicitado.")
        context, new_subject, other_subject = self.context, False, False
        resolve_again = compare_caller or (bool(paths) and frames != self._frames)
        if repeats_approved_symbols and context is not None:
            # A new caller can change the evidence even when the operator omits the approved path.
            target, frames = self.target, self._frames
        if context is None or not context.paths or resolve_again or (
            revision.line is None and (not any(target) or _single_symbol(symbols))
            and question_focus.changed_mentions(question, last_question, _SOURCE_SUFFIXES,
                                                explicit=symbols[0] if len(symbols) == 1 else None)
        ) or revision.line is None and any(asked(question) not in (None, asked(last_question))
                                           for asked in (asked_usage, asked_changes, type_context.asked_types, type_context.asked_bare, dependency_context.asked, folder_context.asked, howto_context.asked_firmly, document_context.asked)) or (
                other_subject := not any(target) and not any(self.target)
                and word_context.changes_subject(question, last_question, context.text)) or (
                new_subject := revision.line is None and not any(target) and project_context.changes_subject(question, context.text)):
            remaining = source_budget(settings, typed)
            # Keep the usual half-budget ceiling for untargeted sources.
            # A file chosen as the scope is a target, and so are the changes of a commit.
            chosen = any(target) or asked_changes(question) is not None or PurePosixPath(revision.scope).suffix.casefold() in SOURCE_EXTENSIONS
            available = remaining if chosen else (settings.budget - len(settings.instructions.encode("utf-8"))) // 2
            try:
                reuse = not any(target) or (self.approved and not resolve_again)
                with reuse_module_trees(), snapshots.reuse_question_blobs():
                    context = _build_context(revision, available, target, scoped_java=scoped_java, question=question,
                                             previous=self.context if reuse and not new_subject else None, plan_limit=remaining,
                                             other_subject=other_subject)
            except (Exception, KeyboardInterrupt):
                # Keep approval only if the new selection proved equivalent.
                if resolve_again and self.context is not None:
                    self.clear(preserve_last_response=True)
                    self.binding = binding
                raise
        if self.context is not None and (
            context.text != self.context.text or (compare_caller and context != self.context)
        ):
            # A new inferred selection needs its own history and confirmation, just like an explicit target.
            self.clear(preserve_last_response=True)
            self.binding = binding
        # Remember the latest spelling even when the evidence is unchanged.
        if self.context is None or resolve_again:
            self.target = target
            self._frames = frames
        if self.context is None:
            self.context = context
            self.builds += 1
        else:
            self.hits += 1
        if revision.line is None:
            _guard_java_signature(question, self.target[0], self.context.paths)

    def _prepare(self, question: str, settings: ChatSettings, source: GitScope | None):
        """Bind, fit and check the exact prompt before any confirmation or transport."""
        limit = min(settings.budget, MAX_QUESTION_BYTES)
        if len(question) > limit or len(question.encode("utf-8")) > limit:
            raise ValueError(f"A pergunta excede o orçamento de {limit} bytes UTF-8.")
        if not question.strip():
            raise ValueError("Digite uma pergunta.")
        revision = source.revision() if source else None
        try:
            self._bind(settings, revision, question)
        except _InvalidTraceLine:
            self.clear(preserve_last_response=True)
            raise
        history = self.history.copy()
        prompt = Prompt(settings.instructions, self.context, _messages(history, question))
        size = prompt.fit_history(history, settings.budget, excerpts=self.excerpts)
        if size > settings.budget:
            raise ValueError("O prompt excede o orçamento. Reduza a pergunta ou ajuste /orcamento.")
        if privacy.privacy_flags({str(i): msg["content"] for i, msg in enumerate(prompt.messages)}):
            raise ValueError("Uma mensagem contém um possível segredo. Edite a pergunta ou use /limpar.")
        return revision, history, prompt, size

    def preview(self, question: str, settings: ChatSettings, source: GitScope | None = None,
                *, count_tokens: Callable[[str], int] | None = None) -> PromptPreview:
        # Binding a different target clears history in place. Preserve the live turn, even on failure.
        trial = copy(self)
        trial.history = self.history.copy()
        revision, history, prompt, size = trial._prepare(question, settings, source)
        selected = prompt.sources
        return PromptPreview(size, selected.size_bytes if selected else 0, prompt.history_bytes, len(history),
                             revision.commit if revision else None, selected.lines_by_path if selected else (),
                             count_tokens(prompt.text) if count_tokens is not None else None, len(prompt.excerpts),
                             selected.notes if selected else ())

    def ask(self, question: str, settings: ChatSettings, source: GitScope | None = None,
            *, confirm: Callable[[SourceContext | None], bool] | None = None, data_dir: Path | None = None) -> dict:
        """Send one operator question. Only completed turns enter the history."""
        revision, history, prompt, size = self._prepare(question, settings, source)
        git_cache.forget_texts()  # the confirmation and the provider can take minutes
        authorized = self.approved
        if (self.context or providers.get(settings.provider).needs_consent) and not authorized:
            if confirm is None or not confirm(self.context):
                raise Cancelled("Cancelado. Nada foi enviado.")
            authorized = True
        with audit_lock(revision.profile) if revision else nullcontext():
            if source and source.revision() != revision:
                self.clear(preserve_last_response=True)
                raise ValueError("O contexto mudou. Repita a pergunta para conferir a nova seleção.")
            answer, usage, metadata = prompt.submit(settings, authorized=authorized, data_dir=data_dir)
        if not answer.strip() or len(answer.encode("utf-8")) > MAX_REPLY_BYTES:
            raise ValueError("O provedor devolveu uma resposta vazia ou grande demais.")
        self.approved = self.context is not None
        self.last_history_window = (len(history), len(self.history))
        # Keep the newest whole turns under both bounds, including multibyte text.
        recent = []
        remaining = MAX_HISTORY_BYTES
        if not privacy.privacy_flags({"answer": answer}):
            history.append((question, answer))
        for pair in reversed(history[-MAX_PAIRS:]):
            cost = len(pair[0].encode("utf-8")) + len(pair[1].encode("utf-8"))
            if cost > remaining:
                break
            recent.append(pair)
            remaining -= cost
        self.history = recent[::-1]
        self.excerpts = chat_history.fit_excerpts(prompt.excerpts, remaining)
        self.last_usage = usage
        self.last_prompt_bytes = size
        execution = metadata.get("provider_execution") or {}
        self.last_usage_source = execution.get("usage_source")
        self.last_provider = settings.provider
        elapsed = execution.get("elapsed_ms")
        self.last_elapsed_ms = elapsed if type(elapsed) is int and elapsed >= 0 else None
        return {"answer": answer, "model": settings.model, "provider": settings.provider,
                "commit": revision.commit if revision else None, "selected": list(prompt.sources.paths) if prompt.sources else [],
                **({"source_notes": list(prompt.sources.notes)} if prompt.sources and prompt.sources.notes else {}),
                "prompt_bytes": size, "provider_usage": usage, **metadata}
