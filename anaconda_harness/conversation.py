"""Text conversations with bounded history and a single in-memory Git context."""
from __future__ import annotations

import time
from collections.abc import Callable
from contextlib import nullcontext, suppress
from copy import copy
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path, PurePosixPath

from . import (
    asked_actions, changes_context, chat_context, chat_history, dependency_context, document_context, error_places, file_overview, folder_context, follow_up, git_cache, howto_context, java_context, line_context, name_history, nested_functions, plain_names, project_context,
    git_batch, prompt_privacy, providers, question_focus, scope_lookup, snapshot as snapshots, type_context, value_lines, word_context,
)
from .chat_history import MAX_HISTORY_BYTES
from .chat_prompt import Prompt, PromptPreview, _messages, _within_confirmed as _within_confirmed, source_budget
from .display import Cancelled
from .engineering_context import is_test_path
from .locking import audit_lock
from .path_spelling import as_committed, in_scope as _in_scope
from .planning import inventory_order, plan
from .policy import ScopePolicy as ScopePolicy
from .privacy import privacy_flags as privacy_flags
from .review import DEFAULT_MODELS as DEFAULT_MODELS, MAX_REPLY_BYTES
from .python_parsing import reuse_module_trees
from .slicing import committed_slice, compared_function_rows
from .snapshot import MAX_FILE_BYTES, SOURCE_EXTENSIONS, inventory, read_inventory as read_inventory

from .chat_context import (
    ChatSettings, GitScope, Revision, SourceContext, _DEPENDENCY_FLOOR as _DEPENDENCY_FLOOR, _FULL_HEADER,
    _GUIDE as _GUIDE, _OPAQUE_ARGUMENT as _OPAQUE_ARGUMENT, _dependency_block as _dependency_block,
    _json as _json, _merged_block as _merged_block, _numbered_source as _numbered_source, _refuse_secrets,
    _sized,
)
from .context_callers import (
    _called, _chosen, _definitions, _files_naming, _homonyms, _inferred_target, _name_note, _named, _oversized_note,
    _with_called, _with_companions, _with_named_callers, _without_secrets,
)
from .context_files import (
    _capture_limit, _cited_data_files, _cited_path, _cited_scope, _data_blocks, _imported_names as _imported_names, _is_data,
    _whole_files_context, _with_referenced_data, _without_frames,
)
from .partial_sources import (
    _attach_citations, _large_review, _named_in_file, _oversized_context, _overview, _plain_name, _usage_context, _with_compared,
    _with_oversized, _with_same_names,
)
from .question_changes import asked_changes
from .question_target import (
    _AdjacentNames, _ComparedNames, _Frame, _InvalidTraceLine, _LANGUAGE_QUALIFIED_SUFFIXES, _NEW_JAVA_METHOD_PREFIX,
    _SOURCE_SUFFIXES, _frame_file as _frame_file, _frame_match as _frame_match,
    _guard_java_signature, _question_target, _reordered_caller, _single_symbol,
    quote_paths, separate_scripts,
)
from .question_usage import packaged_name, usage_key
from .target_context import (
    _UnresolvedName, _WholeFile, _covered_imports as _covered_imports, _cross_file_context,
    _dependency_payload as _dependency_payload, _java_excerpt as _java_excerpt, _java_reference_context,
    _qualified_java_target, _resolve_named_targets, _single_target_context, _source_json, _target_context_variants,
    _with_dependencies as _with_dependencies, _without_sent_names as _without_sent_names, _with_python_support,
)

MAX_PAIRS = 8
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


def _targeted_context(index, revision, budget, target, *, exact_java=False, scoped_java=False, question="", declared=True):
    """Return the captured context and the names that actually resolved in it.

    With ``declared``, the methods that a cited file declares are the last resort, and it asks for each of them here once.
    """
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
            from .cited_files import refusal  # only an error needs it
            raise refusal(index, revision, literal, matches)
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
            elif (qualified or scoped_java or not filenames or len(requested) != 1
                  or not next(iter(requested)).casefold().endswith(".py")):
                raise
            else:
                # Unproven plain names in one cited Python file keep the general whole-file answer.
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
        if unresolved is None and isinstance(functions, _ComparedNames) and len(files) == 1:
            (path, source), = files.items()
            rows = compared_function_rows(source, functions)
            if rows and (pair := _target_context_variants(revision, path, source, [rows], budget)):
                if pair.size_bytes < _sized(text):
                    return pair, functions
        if len(text.encode("utf-8")) <= budget:
            if unresolved is None and not len(files) == len(functions) == 1:
                return _whole_files_context(index, revision, files, text, budget, question), functions
            full = _WholeFile(revision, *next(iter(files.items())), budget, text)
            if unresolved is not None:
                return full.context, functions
    if unresolved is not None:
        if not declared:
            raise unresolved
        return _declared_context(index, revision, budget, files, functions, question, unresolved), ()
    if len(files) == len(functions) == 1:
        if context := _named_in_file(revision, files, functions[0], budget, full):
            return context, functions
        context, proven = _single_target_context(files, revision, filenames, cited_suffix, functions[0], budget,
                                                 java_methods, full, adjacent)
        if context is not None:
            (path, source), = files.items()
            if not proven:
                return context, functions
            methods = (java_methods or {}).get(path)
            if isinstance(methods, java_context.SyntaxMethods):
                # Only supplement the exact lines the grammar identified, using the existing same-file heuristic.
                chosen = [d for d in question_focus.definitions(path, source) if functions[0] in (d.leaf, d.name)
                          and (d.first, d.last) in methods.get(functions[0], ())]
                if chosen:
                    context = _with_called(context, chosen, source, budget)
            else:
                context = _cross_file_context(context, index, revision, path, source, functions[0], budget, question)
            if (path in python_trees and not oversized and "." not in functions[0]
                    and not question_focus.mentions_code(question, _SOURCE_SUFFIXES, callee=functions[0])):
                context = _with_python_support(context, path, source, functions[0], budget, python_trees[path])
            return _question_focus(context, index, path, source, functions[0], question), functions
    if len(filenames) == 1 and not functions and declared and (name := _plain_name(question, filenames[0], files)):
        with suppress(Exception):  # an implied name never fails a question that the outline of the file answers
            return _targeted_context(index, revision, budget, (filenames, (name,)), question=question)
    if filenames and not functions and (context := file_overview.select(revision, files, budget, question)):
        return context, functions
    if filenames and not functions and len(files) == 1 and next(iter(files)).casefold().endswith(".java"):
        raise ValueError("O arquivo Java completo excede o orçamento. Na pergunta, cite o arquivo e "
                         "indique um método como nomeDoMetodo() ou método `nomeDoMetodo`. "
                         "Você também pode aumentar /orcamento.")
    exceeds = ValueError("O alvo completo excede o orçamento. Ajuste /orcamento antes de enviar.")
    # The parser of a language finds the functions of a module and says when they do not fit. It does not look for the methods of a class.
    if filenames and functions and declared and not scoped_java and (len(functions) > 1 or cited_suffix != ".java" and not any(
            not found.owner for found in _named(_definitions(files), functions[0]))):
        return _declared_context(index, revision, budget, files, functions, question, exceeds), ()
    raise exceeds


def _declared_context(index, revision, budget, files, functions, question, error):
    """The functions and methods that a cited file larger than the budget declares, each class with its own. Raise ``error`` when nothing here tells."""
    found = _definitions(files)
    context = _homonyms_context(index, revision, budget, functions, question, lookup=lambda _, names: _chosen(found, files, names))
    absent = [name for name in functions if not _named(found, name)]
    if context is None:
        raise _UnresolvedName("Função ou método ausente nos arquivos citados. Confira o nome ou cite outro arquivo.") if found and absent else error
    if absent:
        noted = _attach_citations(context, f"nome ausente do arquivo citado: {', '.join(absent[:3])}", "", ())
        context = noted if noted.size_bytes <= budget else context
    return context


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


def _index(revision):
    return inventory(revision.location, revision.scope, permits=revision.policy.includes, include_config=revision.include_config)


@git_batch.for_question()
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
    if not cited_paths and (context := error_places.select(index, revision, budget, question)) is not None:
        return context
    if not scoped_java and not cited_paths and (context := _history_context(index, revision, budget, question, filenames)) is not None:
        return context
    if question and not scoped_java and not cited_paths and (context := line_context.select(index, revision, budget, question)) is not None:
        return context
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
        if (not filenames and not scoped_java and len(resolved) == 1 and context.paths and is_test_path(context.paths[0])
                and (outside := _homonyms_context(index, revision, budget, functions, question)) is not None and not is_test_path(outside.paths[0])):
            return outside  # only a helper of the tests is a plain function, and the project has methods with this name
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
    general = project_context.kind(question) if question and not names and not cited_paths and not project_context.small(index, budget) and not value_lines.asked(question) else None
    if general == "overview" and (context := project_context.overview(index, revision, budget, question)):
        return context
    if (general is None and question and not cited_paths and not project_context.small(index, budget)
            and (context := word_context.select(index, revision, budget, question, names))):
        return context
    note = _oversized_note(index, names)
    order = [p for p in inventory_order(index.entries, {}) if p not in cited_paths and index.entries[p].size <= budget]
    about, large = [], scope_lookup.exceeds_capture(index, order)
    if general == "review" and (context := _large_review(index, revision, budget, question, project_context.review_with_large(index, budget))):
        return context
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


def _history_context(index, revision, budget, question, filenames):
    try:
        return name_history.select(index, revision, budget, question, filenames)
    except Exception:  # noqa: BLE001 - a clone without history or a slow one: the usual routes answer instead
        return None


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
    return _with_same_names(index, revision, budget, names, found, lambda target: _targeted_context(
        index, revision, budget, ((target.path,), (target.name,)), question=question, declared=False)[0])


def _unnamed_context(revision, budget, frames, question, cited_paths=(), names=()):
    """An absent or ambiguous name is dropped: the frames alone answer first, then what a question naming nothing
    gets (inference, then the whole-scope plan). Both stay within the same authorized scope."""
    if frames:
        try:
            return _build_context(revision, budget, (frames, ()), question=question, cited_paths=cited_paths)
        except ValueError:
            pass  # The frames alone do not fit or resolve: the question is answered as if it named nothing.
    return _build_context(revision, budget, ((), ()), question=question, cited_paths=cited_paths, names=names)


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
    subject: follow_up.Subject | None = field(default=None, repr=False)  # what `quem chama?` asks about

    _meant: dict[str, str] = field(default_factory=dict, init=False, repr=False)  # the last questions, with the names that the search used
    _frames: line_context.Locations | None = field(default=None, init=False, repr=False)

    def compact(self, *, keep: int = 1, preview: bool = False) -> chat_history.Compaction:
        plan, excerpts = chat_history.compact(self.history, self.excerpts, keep=keep, max_pairs=MAX_PAIRS,
                                              max_bytes=MAX_HISTORY_BYTES)
        if not preview and plan.summarized:
            self.excerpts = excerpts
            del self.history[:plan.summarized]
            self.forget_old_questions()
        return plan

    def forget_old_questions(self) -> None:
        self._meant = {q: self._meant[q] for q, _ in self.history if q in self._meant}

    def clear(self, *, preserve_last_response: bool = False) -> None:
        self._frames = self.subject = None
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
        self._meant = {}
        self.excerpts = ()
        self.approved = False

    def _bind(self, settings: ChatSettings, revision: Revision | None, question: str) -> None:
        typed, in_scope = question, partial(_in_scope, revision)
        if revision and revision.line is None:
            question = error_places.marked(question, lambda: _index(revision), lambda: revision)
            question = asked_actions.without_new_file(question, lambda: _index(revision).resolution_paths)
        question = separate_scripts(quote_paths(question, in_scope), in_scope)
        about, last_subject, declared = None, self.subject, lambda name: plain_names.declared(_index(revision), name)
        if revision and revision.line is None:
            question = line_context.marked(question, self.context if self.binding == (settings, revision) else None)
            if self.binding == (settings, revision) and (whole := follow_up.completed(question, last_subject, declared)) != question:
                question, about, said = whole, last_subject, (self.history.copy(), self.excerpts)
            question = plain_names.quoted(question, lambda: _index(revision))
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
        # Equal paths can name different frames or line ranges.
        frames = line_context.locations(question, paths)
        # A pair of alternatives and two explicitly requested functions can spell the same names.
        last_symbols = self.target[1]
        same_symbols = (symbols == last_symbols and _single_symbol(symbols) == _single_symbol(last_symbols)
                        and isinstance(symbols, _ComparedNames) == isinstance(last_symbols, _ComparedNames))
        repeats_approved_symbols = (self.approved and not paths and bool(symbols) and same_symbols
                                     and not (self.target[0] and packaged_name(question)))
        # A pasted trace may spell the same path differently. Resolve the new
        # frames before deciding whether the approved evidence has changed.
        compare_traces = (self.approved and bool(frames) and bool(self._frames) and frames != self._frames
                          and not symbols and not self.target[1]
                          and all(isinstance(p, _Frame) for p in (*paths, *self.target[0])))
        last_typed = self.history[-1][0] if self.history else ""
        last_question = self._meant.get(last_typed) or separate_scripts(quote_paths(last_typed, in_scope), in_scope)
        if revision and revision.line is None and last_typed not in self._meant:
            last_question = plain_names.quoted(line_context.marked(last_question), lambda: _index(revision))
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
                                           for asked in (partial(usage_key, sources=context.text), error_places.asked, asked_changes, name_history.asked, type_context.asked_types, type_context.asked_bare, dependency_context.asked, folder_context.asked, howto_context.asked_firmly, document_context.asked)) or (
                other_subject := not any(target) and not any(self.target)
                and word_context.changes_subject(question, last_question, context.text)) or (
                new_subject := revision.line is None and not any(target) and project_context.changes_subject(question, context.text)):
            remaining = source_budget(settings, typed)
            # Keep the usual half-budget ceiling for untargeted sources.
            # A file chosen as the scope is a target, and so are the changes of a commit.
            chosen = any(target) or error_places.asked(question) or asked_changes(question) is not None or PurePosixPath(revision.scope).suffix.casefold() in SOURCE_EXTENSIONS
            available = remaining if chosen else (settings.budget - len(settings.instructions.encode("utf-8"))) // 2
            try:
                reuse = not any(target) or (self.approved and not resolve_again)
                with reuse_module_trees(), snapshots.reuse_question_blobs():
                    context = _build_context(revision, available, target, scoped_java=scoped_java, question=question,
                                             previous=self.context if reuse and not new_subject else None, plan_limit=remaining,
                                             other_subject=other_subject)
                if about and self.context is not None and follow_up.adds_nothing(context, self.context):
                    context = self.context
                if about and context is not self.context:  # the history may not go with the new sources, and the question has no name
                    context = _attach_citations(context, follow_up.note(about), "", ())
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
        rebuilt = self.context is None
        if rebuilt:
            self.context = context
            self.builds += 1
        else:
            self.hits += 1
        if revision.line is None:
            _guard_java_signature(question, self.target[0], self.context.paths)
            if about and not self.history:
                # The same subject with other sources: what was said about it still goes, after a new confirmation.
                self.history, self.excerpts = said
            self.subject = about or follow_up.subject(question, target, self.context, last_subject, rebuilt, declared)
            self._meant = dict([*self._meant.items(), (typed, question)][-MAX_PAIRS:])

    def _prepare(self, question: str, settings: ChatSettings, source: GitScope | None):
        """Bind, fit and check the exact prompt before any confirmation or transport."""
        limit = min(settings.budget, MAX_QUESTION_BYTES)
        if len(question) > limit or len(question.encode("utf-8")) > limit:
            raise ValueError(f"A pergunta excede o orçamento de {limit} bytes UTF-8.")
        if not question.strip():
            raise ValueError("Digite uma pergunta.")
        prompt_privacy.check(question)
        bound = False
        try:
            with git_batch.for_question() if source is not None else nullcontext():
                revision = source.revision() if source else None
                self._bind(settings, revision, question)
                bound = True
        except (Exception, KeyboardInterrupt) as exc:
            if bound or isinstance(exc, _InvalidTraceLine):
                self.clear(preserve_last_response=True)
            raise
        history = self.history.copy()
        prompt = Prompt(settings.instructions, self.context, _messages(history, question))
        size = prompt.fit_history(history, settings.budget, excerpts=self.excerpts)
        if size > settings.budget:
            raise ValueError("O prompt excede o orçamento. Reduza a pergunta ou ajuste /orcamento.")
        prompt_privacy.check_messages(prompt.messages)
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
        reply = prompt_privacy.reply(answer)
        if not reply.get("answer_withheld"):
            history.append((question, answer))
        self.history, self.excerpts = chat_history.fit_storage(
            history, prompt.excerpts, max_pairs=MAX_PAIRS, max_bytes=MAX_HISTORY_BYTES)
        self.forget_old_questions()
        self.last_usage = usage
        self.last_prompt_bytes = size
        execution = metadata.get("provider_execution") or {}
        self.last_usage_source = execution.get("usage_source")
        self.last_provider = settings.provider
        elapsed = execution.get("elapsed_ms")
        self.last_elapsed_ms = elapsed if type(elapsed) is int and elapsed >= 0 else None
        return {**reply, "model": settings.model, "provider": settings.provider,
                "commit": revision.commit if revision else None, "selected": list(prompt.sources.paths) if prompt.sources else [],
                **({"source_notes": list(prompt.sources.notes)} if prompt.sources and prompt.sources.notes else {}),
                "prompt_bytes": size, "provider_usage": usage, **metadata}
