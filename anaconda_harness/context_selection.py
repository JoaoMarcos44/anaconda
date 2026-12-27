"""Assemble supplemental and fallback contexts for a conversation."""
from __future__ import annotations

from . import name_history, nested_functions
from .chat_context import SourceContext
from .context_callers import _chosen, _definitions, _homonyms, _named
from .context_files import _cited_data_files, _data_blocks, _is_data
from .partial_sources import _attach_citations, _with_same_names
from .question_target import _AdjacentNames
from .target_context import _UnresolvedName, _source_json


def declared_context(index, revision, budget, files, functions, question, error, targeted_context):
    """The functions and methods that a cited file larger than the budget declares, each class with its own. Raise ``error`` when nothing here tells."""
    found = _definitions(files)
    context = homonyms_context(index, revision, budget, functions, question, targeted_context,
                               lookup=lambda _, names: _chosen(found, files, names))
    absent = [name for name in functions if not _named(found, name)]
    if context is None:
        raise _UnresolvedName("Função ou método ausente nos arquivos citados. Confira o nome ou cite outro arquivo.") if found and absent else error
    if absent:
        noted = _attach_citations(context, f"nome ausente do arquivo citado: {', '.join(absent[:3])}", "", ())
        context = noted if noted.size_bytes <= budget else context
    return context


def with_cited_data(revision, budget, target, data_names, build_context, /, **options):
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
            context = build_context(revision, budget - reserve, (code, functions), cited_paths=blocks.keys(), **options)
            result = _attach_citations(context, note, data_text, data_rows)
            if result.size_bytes <= budget:
                return result
            actual = result.size_bytes - context.size_bytes
            if actual <= reserve:
                break
            reserve = actual
    raise ValueError("Os dados citados excedem o orçamento. Ajuste /orcamento.")


def history_context(index, revision, budget, question, filenames):
    try:
        return name_history.select(index, revision, budget, question, filenames)
    except Exception:  # noqa: BLE001 - a clone without history or a slow one: the usual routes answer instead
        return None


def nested_context(index, revision, budget, functions, question, path, targeted_context):
    """The function that declares the asked one inside, or None when that is not the reason why the name is unknown."""
    if len(functions) != 1:
        return None
    context = homonyms_context(index, revision, budget, functions, question, targeted_context,
                               lookup=lambda index, names: nested_functions.holder(index, names[0], path))
    if context is None:
        return None
    noted = _attach_citations(context, f"função interna, declarada dentro de outra: {functions[0]}", "", ())
    return noted if noted.size_bytes <= budget else context


def homonyms_context(index, revision, budget, names, question, targeted_context, *, lookup=_homonyms):
    """Each of the few definitions that share a name in a large scope, or None to keep the whole-file plan."""
    try:
        found = lookup(index, names)
    except Exception:  # noqa: BLE001 - a refinement over untrusted text: the whole-file plan answers instead
        return None
    if found is None:
        return None
    return _with_same_names(index, revision, budget, names, found, lambda target: targeted_context(
        index, revision, budget, ((target.path,), (target.name,)), question=question, declared=False)[0])


def unnamed_context(revision, budget, frames, question, cited_paths, names, build_context):
    """An absent or ambiguous name is dropped: the frames alone answer first, then what a question naming nothing
    gets (inference, then the whole-scope plan). Both stay within the same authorized scope."""
    if frames:
        try:
            return build_context(revision, budget, (frames, ()), question=question, cited_paths=cited_paths)
        except ValueError:
            pass  # The frames alone do not fit or resolve: the question is answered as if it named nothing.
    return build_context(revision, budget, ((), ()), question=question, cited_paths=cited_paths, names=names)


def whole_file_context(revision, selected, notes):
    def fit_whole_files(limit):
        chosen = {}
        for path, source in selected.items():
            candidate = {**chosen, path: source}
            if len(_source_json(candidate).encode("utf-8")) <= limit:
                chosen = candidate
        return SourceContext(revision, tuple(chosen), _source_json(chosen)) if chosen else None

    context = SourceContext(revision, tuple(selected), _source_json(selected),
                            fit_factory=fit_whole_files if len(selected) > 1 else None)
    return _attach_citations(context, notes, "", ()) if notes else context
