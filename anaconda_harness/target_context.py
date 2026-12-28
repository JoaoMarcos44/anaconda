"""Select declaration excerpts and attach their cross-file dependencies."""
from __future__ import annotations

import ast
import time
from dataclasses import dataclass, replace
from functools import cached_property
from pathlib import PurePosixPath

from . import lazy_re as re
from . import chat_context, cross_file, envelope, java_context
from .languages import SCRIPT_SUFFIXES
from .review import ProviderError
from .slicing import (
    _additional_python_rows, _bounded_source_variants, _conversation_source_variants, parse_source, physical_lines,
)
from .python_aliases import _flat_kind, _registration_targets
from .python_bindings import (
    _definition_header, _function_names, _header_loads, _module_bindings, _parameters, _scope_binding_counts,
)
from .python_closure import _BLOCKS, _immediate_values
from .python_flow import _LAZY
from .python_parsing import identifier_form, parse_module
from .typescript_context import go_excerpt_variants, rust_excerpt, typescript_excerpt_variants

from .chat_context import (
    Revision, SourceContext, _DEPENDENCY_FLOOR, _DEPENDENCY_SLACK, _FULL_HEADER, _TARGET_ROLE, _WHOLE_ROLE,
    _dependency_block, _merged_block, _meta, _sized,
)
from .question_mentions import _ascii
from .question_target import _AdjacentNames, _EXPLICIT_FREE_FUNCTION_SUFFIXES


def _source_json(files, header="Fontes Git em JSON"):
    # The paths' extensions name the language; the guide already asks for code in the target's language.
    return header + "\n" + chat_context._json(files)


def _java_excerpt(files, path, methods, name, *, include_candidates=False, compact_imports=False):
    declarations = methods.get(name, ())
    compact_spans = getattr(methods, "compact_imports", ())
    if compact_imports and (len(declarations) != 1 or not getattr(methods, "compact_proven", False)):
        return {}
    spans = ([*compact_spans, *declarations] if compact_imports
             else [*methods.get("-", ()), *declarations])
    if include_candidates:
        spans.extend((*methods.get("+", ()), *methods.get("=", ())))
    if not declarations:
        return {}
    original = physical_lines(files[path])
    if any(last > len(original) for _, last in spans):
        return {}
    return {line: original[line - 1] for line in sorted({line for first, last in spans for line in range(first, last + 1)})}


def _may_declare_java(source, name):
    """A file that spells no part of the name, escapes or hidden characters cannot declare it."""
    parts = ["".join(char for char in part if char.isprintable()) for part in name.split(".")]
    return "\\u" in source or any(part in source for part in parts) or any(
        not char.isprintable() and not char.isspace() for char in source)


class _UnresolvedName(ValueError):
    """The named function or method is absent or ambiguous in the authorized scope."""


def _resolve_named_targets(files, root, functions, requested):
    """Resolve names and keep the matching Python trees for optional same-file evidence."""
    if any(not name.isascii() for name in functions) and all(path.casefold().endswith(".py") for path in files):
        functions = type(functions)(map(identifier_form, functions))
    python_trees = {}
    resolved = {name: set() for name in functions}
    java_sources = {p: s for p, s in files.items() if p.casefold().endswith(".java")}
    if not requested and len(functions) == 1:
        # An unrelated Java file needs no runtime. A single possible file goes straight to closure mode.
        java_sources = {p: s for p, s in java_sources.items() if _may_declare_java(s, functions[0])}
    java_methods = java_context.find_methods(java_sources, functions, root) if java_sources else {}
    if java_methods:
        if not requested:
            # A broken file that cannot declare any of the names has no bearing on the answer.
            java_methods = {path: methods for path, methods in java_methods.items() if methods is not None
                            or any(_may_declare_java(java_sources[path], name) for name in functions)}
        if any(methods is None for methods in java_methods.values()):
            raise ValueError("Um arquivo Java do lote contém erro de sintaxe. Cite um arquivo válido, "
                             "corrija o commit ou ajuste /escopo.")
        for path, methods in java_methods.items():
            for name in resolved.keys() & methods.keys():
                resolved[name].add(path)
    if "." in functions[0]:
        if java_methods is None:
            raise ValueError("O JDK 17 ou superior é necessário para localizar um método Java qualificado.")
        if any((0, 0) in methods.get(functions[0], ()) for methods in java_methods.values()):
            raise ValueError("Método Java qualificado tem classe declarante duplicada. Confira a classe ou cite outro arquivo Java.")
        matches = resolved[functions[0]]
        if len(matches) != 1:
            raise ValueError("Método Java qualificado ausente ou ambíguo. Confira a classe ou cite o arquivo Java.")
        requested.update(matches)
        return java_methods, functions, python_trees
    for path, source in files.items():
        if not path.casefold().endswith(".py"):
            continue
        try:
            tree = parse_source(source)
        except (SyntaxError, ValueError, RecursionError, OverflowError):
            continue
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in resolved:
                resolved[node.name].add(path)
                python_trees[path] = tree
    if isinstance(functions, _AdjacentNames) and len(functions) > 1:
        selected = next((name for name in functions if resolved[name]), functions[0])
        functions = (selected,)
        resolved = {selected: resolved[selected]}
    named_files = bool(requested)
    # Explicit files can still supply full source when Java methods could not be indexed.
    if named_files and not java_methods and not any(path.casefold().endswith(".py") for path in requested):
        return java_methods, functions, python_trees
    for paths in resolved.values():
        if not paths or (not named_files and len(paths) != 1):
            if java_methods is None:
                raise ValueError("O JDK 17 ou superior é necessário para localizar um método Java. Cite o arquivo para usar a fonte completa.")
            if named_files and java_methods:
                raise ValueError("Função ou método ausente nos arquivos citados. Confira o nome ou cite outro arquivo.")
            raise _UnresolvedName("Função ou método ausente ou ambíguo no lote permitido. Cite o arquivo ou ajuste /escopo.")
        requested.update(paths)
    return java_methods, functions, python_trees


class _MissingTarget(ValueError):
    """The cited target is absent or unproven, so the whole file must not stand in for it."""


def _target_context_variants(revision, path, source, expansions, budget):
    expansions = [cross_file.lean_rows(path, source, lines) for lines in expansions]

    def render(lines):
        return chat_context._numbered_source(_TARGET_ROLE, {"path": path, "lines": list(lines.items())})

    # Each expansion is a complete closure, widest first; the bare target never stands in for a wider one.
    # Narrower variants are subsets of the widest, so an empty widest means the target was not proven.
    if not expansions[0]:
        return None
    for lines in expansions:
        context = SourceContext(revision, (path,), render(lines), tuple(lines))
        if context.size_bytes <= budget:
            return context
    return None


def _definition_lines(source, names):
    """Index only names needed by the external-name labels across all prompt variants."""
    lines = {name: set() for name in names}
    if not lines:
        return lines
    try:
        tree = parse_module(source)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return lines
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name in lines:
            lines[node.name].add(node.lineno)
    for node in tree.body:
        targets = (node.targets if isinstance(node, ast.Assign)
                   else [node.target] if isinstance(node, ast.AnnAssign) else [])
        for target in targets:
            if isinstance(target, ast.Name) and target.id in lines:
                lines[target.id].add(node.lineno)
    return lines


def _unique_module_function(source, name):
    """A wildcard before the definition cannot replace it. A later wildcard may do so."""
    tree = parse_source(source)
    bindings = _module_bindings(tree, physical_lines(source))
    if bindings[name] != 1:
        return False
    for item in tree.body:
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name == name:
            return "*" not in bindings or not any(
                isinstance(node, ast.ImportFrom) and node.lineno > item.lineno
                and any(alias.name == "*" for alias in node.names) for node in ast.walk(tree)
            )
    return False


def _python_target_context(revision, path, source, name, budget):
    variants = _conversation_source_variants(source, name, budget)
    context = _render_python_variants(revision, path, source, variants, budget)
    # The raw source can fit before either its numbered closure or the whole JSON file does.
    if (context is None and "." not in name
            and len(source.encode("utf-8")) <= budget
            and len(_source_json({path: source}, _FULL_HEADER).encode("utf-8")) > budget
            and (variants[0] or _unique_module_function(source, name))):
        bounded = _bounded_source_variants(source, name, budget, keep_state=bool(variants[0]))
        context = _render_python_variants(revision, path, source, bounded, budget)
        # If every line belongs to the closure, the plain JSON format can fit the
        # complete setup without pulling in any unrelated source or changing the guide.
        if variants[0] and len(variants[0]) == len(physical_lines(source)):
            text = _source_json({path: source})
            size = len(text.encode("utf-8"))
            if size <= budget:
                fallback = context if context and context.size_bytes < size else None
                return SourceContext(revision, (path,), text, base_context=fallback)
    return context


def _render_python_variants(revision, path, source, variants, budget):
    body, module, helper, mapping, external = variants
    if not body:
        return None
    # The slicer shares the widest row set with tiers that need no separate fallback.
    with_mapping = cross_file.lean_rows(path, source, mapping)
    rows, with_module, with_helper = (
        with_mapping if lines is mapping else cross_file.lean_rows(path, source, lines)
        for lines in (body, module, helper)
    )

    definitions = _definition_lines(source, external)

    def render(lines):
        missing = [name for name in external if not any(n in lines for n in definitions[name])]
        return chat_context._numbered_source(_TARGET_ROLE, {"path": path, "lines": list(lines.items()),
                                               "external_names": missing})

    base = SourceContext(revision, (path,), render(rows), tuple(rows))
    if rows == with_helper and rows == with_mapping:
        return base if base.size_bytes <= budget else None

    if rows == with_helper:
        expanded = base
    else:
        fallback_factory = None
        if with_module != rows and with_module != with_helper:
            def fallback_factory():
                module = SourceContext(revision, (path,), render(with_module), tuple(with_module), base)
                return module if module.size_bytes < helper_size else base

        expanded = SourceContext(revision, (path,), render(with_helper), tuple(with_helper), base, fallback_factory)
    helper_size = expanded.size_bytes
    if with_mapping != with_helper:
        helper = expanded

        def mapping_fallback():
            candidate = helper
            while candidate is not None and candidate.size_bytes >= mapping_size:
                candidate = candidate.fallback_context
            return candidate

        expanded = SourceContext(revision, (path,), render(with_mapping), tuple(with_mapping), helper, mapping_fallback)
        mapping_size = expanded.size_bytes
        while expanded is not None:
            if expanded.size_bytes <= budget:
                return expanded
            expanded = expanded.fallback_context
        return None

    expanded_size = helper_size
    if expanded_size <= budget:
        return expanded
    fallback = expanded.fallback_context
    if fallback and fallback.size_bytes <= budget:
        return fallback
    return base if base.size_bytes <= budget else None


def _typescript_target_context(revision, path, source, name, budget):
    _, relevant, with_imports = typescript_excerpt_variants(source, path, name, revision.root, relevant=True)
    return _target_context_variants(revision, path, source, (with_imports, relevant), budget)


def _go_target_context(revision, path, source, name, budget):
    rows, with_imports = go_excerpt_variants(source, name, revision.root)
    if "." in name and not rows:
        raise _MissingTarget("Método Go qualificado não pôde ser comprovado. Confira o receiver e o método "
                             "ou a disponibilidade do parser Go.")
    if not with_imports:
        return None
    return _target_context_variants(revision, path, source, (with_imports,), budget)


def _rust_target_context(revision, path, source, name, budget):
    rows = rust_excerpt(source, name, revision.root)
    return _target_context_variants(revision, path, source, (rows,), budget)


_FILE_TARGET_CONTEXT = {
    ".go": _go_target_context,
    ".rs": _rust_target_context,
    **dict.fromkeys(SCRIPT_SUFFIXES, _typescript_target_context),
}


def _java_target_context(files, revision, path, name, budget, java_methods):
    def render(lines, candidates=(), fields=()):
        payload = {"path": path, "lines": list(lines.items())}
        note = ""
        if candidates:
            payload["auxiliary_candidate_lines"] = candidates
            note = ("As linhas candidatas auxiliares são declarações candidatas por nome e aridade. "
                    "Verifique a compatibilidade dos tipos antes de concluir a vinculação.\n")
        if fields:
            payload["field_candidate_lines"] = fields
            note += "As linhas de campo candidato mostram um campo literal candidato pelo identificador retornado.\n"
        return note + chat_context._numbered_source(_TARGET_ROLE, payload)

    methods = (java_methods or {}).get(path, {})

    def excerpt(**options):
        return cross_file.lean_rows(path, files[path], _java_excerpt(files, path, methods, name, **options))

    rows = excerpt()
    text = render(rows)
    base_context = None
    candidates, fields = methods.get("+", ()), methods.get("=", ())
    if rows and (candidates or fields) and _sized(text) <= budget:
        with_candidates = excerpt(include_candidates=True)
        expanded = render(with_candidates, candidates, fields)
        if with_candidates and _sized(expanded) <= budget:
            base_context = SourceContext(revision, (path,), text, tuple(rows))
            rows, text = with_candidates, expanded
    if rows and _sized(text) <= budget:
        return SourceContext(revision, (path,), text, tuple(rows), base_context)
    if len(files) == 1:
        reduced = excerpt(compact_imports=True)
        if reduced and reduced.keys() <= rows.keys():
            text = render(reduced)
            if _sized(text) <= budget:
                return SourceContext(revision, (path,), text, tuple(reduced))
    return None


def _java_reference_context(files, revision, name, budget, java_methods):
    java_path = next(path for path in files if path.casefold().endswith(".java"))
    python_path = next(path for path in files if path.casefold().endswith(".py"))
    reference = _source_json({python_path: files[python_path]},
                             "Referência Python integral do commit em JSON (apenas referência)")
    java_budget = budget - len(("\n" + reference).encode("utf-8"))
    java = _java_target_context(files, revision, java_path, name, java_budget, java_methods)
    if java is None:
        raise ValueError("O alvo completo excede o orçamento. Ajuste /orcamento antes de enviar.")

    def combined(context, base=None):
        return SourceContext(revision, (java_path, python_path), context.text + "\n" + reference,
                             context.lines, base_context=base, reference_paths=(python_path,))

    base = combined(java.base_context) if java.base_context else None
    return combined(java, base)


def _qualified_java_target(filenames, functions):
    qualified = any("." in name for name in functions)
    mixed = (qualified and len(filenames) == 2
             and {PurePosixPath(path).suffix.casefold() for path in filenames} == {".java", ".py"})
    if qualified and (len(functions) != 1 or len(filenames) > 1 and not mixed):
        raise ValueError("Informe um método Java qualificado e cite no máximo um arquivo Java por pergunta.")
    return qualified, mixed


def _excerpt_context(files, revision, filenames, cited_suffix, name, budget, java_methods):
    (path, source), = files.items()
    if path.casefold().endswith(".py"):
        return _python_target_context(revision, path, source, name, budget)
    suffix = PurePosixPath(path).suffix.casefold()
    file_context = _FILE_TARGET_CONTEXT.get(suffix)
    if len(filenames) == 1 and file_context is not None and (
        suffix not in _EXPLICIT_FREE_FUNCTION_SUFFIXES or cited_suffix == suffix
    ):
        return file_context(revision, path, source, name, budget)
    return _java_target_context(files, revision, path, name, budget, java_methods)


def _single_target_context(files, revision, filenames, cited_suffix, name, budget, java_methods, full, adjacent):
    """Prefer the proven excerpt; the whole file wins when the excerpt fails or is not smaller.

    Returns (context, proven): only a proven target is worth a dependency analysis.
    """
    try:
        context = _excerpt_context(files, revision, filenames, cited_suffix, name, budget, java_methods)
    except (SyntaxError, ValueError, RecursionError, OverflowError) as error:
        if full is None or (isinstance(error, _MissingTarget) and not adjacent):
            raise
        return full.context, False
    if full is not None and (context is None or not full.prefers_excerpt(context, name)):
        return full.context, context is not None
    return context, context is not None


def _dependency_payload(context, path, omitted):
    """Names, kinds and paths already head each dependency block; only unresolved names are listed."""
    if not omitted:
        return context.text
    missing = _meta({"unresolved_dependencies": [{"name": item.name, "kind": item.kind, "reason": item.reason}
                                                 for item in omitted]})
    target = envelope.blocks(context.text, context.paths).get(path)
    if target is not None:
        return envelope.replace(context.text, target, target.render(meta=(*missing, *target.meta)))
    # The target went as a whole JSON file: its unresolved names follow it on their own label line.
    return "\n".join([context.text, *missing])


_ALIASED_IMPORT = re.compile(r"\bas\b")


def _covered_imports(path, source, rows, dependencies):
    """Sent import lines whose names are defined in the sent dependency blocks or not used by the sent rows.

    A statement goes when at least one name has a block and every name without one appears on no other sent
    line. External, side-effect, wildcard and aliased imports always stay. Go imports name packages, never a
    dependency block, so Go is left alone.
    """
    suffix = PurePosixPath(path).suffix.casefold()
    layout = cross_file._layout(suffix, source) if dependencies and source and suffix != ".go" else None
    if layout is None:
        return set()
    # For a reexport the caller's import is the evidence joining the two modules.
    defined = {name for item in dependencies if not item.together for name, _ in item.names}
    lines = physical_lines(source)
    import_lines = {n for numbers, _ in layout.imports for n in numbers}
    used = set(re.findall(r"[\w$]+", "\n".join(text for n, text in rows.items() if n not in import_lines)))
    covered = set()
    for numbers, names in layout.imports:
        # A dependency definition cannot show a local binding or an import guard.
        if numbers[0] in layout.scoped_imports:
            continue
        if not names or not names & defined or (names - defined) & used:
            continue
        if any(n > len(lines) or _ALIASED_IMPORT.search(lines[n - 1]) for n in numbers):
            continue
        covered.update(n for n in numbers if n in rows)
    return covered


def _without_sent_names(text, path, selected, *, local=()):
    """`nomes externos` of the target block lists only names no selected dependency block defines."""
    target = envelope.blocks(text, (path,)).get(path)
    defined = set(local) | {name for item in selected for name, _ in item.names}
    if target is None or not defined:
        return text
    meta = []
    for line in target.meta:
        if line.startswith(envelope.EXTERNAL):
            names = [envelope.unescape(item) for item in line[len(envelope.EXTERNAL):].split("; ")]
            kept = [name for name in names if name not in defined]
            if kept:
                meta.append(envelope.label(envelope.EXTERNAL, kept))
        else:
            meta.append(line)
    return envelope.replace(text, target, target.render(meta=tuple(meta))) if tuple(meta) != target.meta else text


def _with_dependencies(context, path, selected, omitted, base, source=None):
    """The cited block keeps its rows except imports the dependency blocks cover; each dependency follows."""
    blocks = [_dependency_block(item) for item in selected]
    text = _without_sent_names(_dependency_payload(context, path, omitted), path, selected)
    target_lines, lines, restorable = context.lines_by_path[0], context.lines, ()
    target = envelope.blocks(text, context.paths).get(path)
    covered = _covered_imports(path, source, target.rows, selected) if target is not None else set()
    if covered:
        rows = {n: value for n, value in target.rows.items() if n not in covered}
        text = envelope.replace(text, target, target.render(rows=rows))
        lines = tuple(rows)
        target_lines, restorable = (path, lines), ((path, tuple(sorted(covered))),)
    return SourceContext(
        context.revision, (path, *(item.path for item in selected)), "\n".join([text, *blocks]), lines, base,
        lines_by_path=(target_lines, *((item.path, tuple(n for n, _ in item.rows)) for item in selected)),
        restorable=restorable)


def _with_local_rows(context, path, rows, limit, *, defined=()):
    """Same-file producer rows join the target block (never a second block for the path); the plain target is the fallback."""
    joined = _merged_block(context.text, context.paths, path, rows) if rows else None
    if joined is None or len(joined[1]) == len(dict(context.lines_by_path).get(path) or ()):
        return context
    text, lines = joined
    if defined:
        text = _without_sent_names(text, path, (), local=defined)
    restorable = []
    for name, covered in context.restorable:
        if name == path:
            covered = tuple(n for n in covered if n not in rows)
        if covered:
            restorable.append((name, covered))
    candidate = SourceContext(context.revision, context.paths, text, lines, context,
                              lines_by_path=((path, lines), *context.lines_by_path[1:]),
                              restorable=tuple(restorable))
    return candidate if candidate.size_bytes <= limit else context


def _with_python_support(context, path, source, name, budget, tree):
    """Add a complete group only if it fits alongside the original selection."""
    if context.paths != (path,) or not context.lines or context.reference_paths:
        return context
    bounded = len(source.encode("utf-8")) > budget
    rows, defined = _additional_python_rows(source, name, set(context.lines), tree, bounded=bounded)
    if not rows:
        return context
    rows = cross_file.lean_rows(path, source, rows)
    return _with_local_rows(context, path, rows, budget, defined=defined)


_SHOW_IMPORTS = re.compile(
    r"(?:^|[.,;:!?]\s*|\b(?:and|e)\s+)(?:(?:also|tambem|please|por favor)\s+)?"
    r"(?:(?:show(?:\s+me)?|include|keep)\s+(?:the\s+)?"
    r"(?:imports|import\s+(?:lines?|statements?)|import(?=\s*(?:[.,!?;:](?:\s|$)|$)))"
    r"|(?:mostre|inclua|mantenha)\s+(?:(?:o|a|os|as)\s+)?(?:linhas?\s+d(?:e|os?|as?)\s+)?(?:imports?|importacao|importacoes))"
    r"(?=$|\s|[.,;:!?](?:\s|$))"
)


def _requested_imports(context, original, question, limit):
    """Offer the already selected import rows alongside the definitions, with the compact version as fallback."""
    if not context.restorable or not _SHOW_IMPORTS.search(_ascii(question.casefold())):
        return context
    # Only the single-file selections omit covered imports. Never read extra source lines here.
    (path, numbers), = context.restorable
    rows = envelope.blocks(original.text, original.paths)[path].rows
    text, lines = _merged_block(context.text, context.paths, path, {n: rows[n] for n in numbers})
    candidate = replace(context, text=text, base_context=context, restorable=(),
                        lines=lines if context.lines else (),
                        lines_by_path=((path, lines), *context.lines_by_path[1:]))
    return candidate if candidate.size_bytes <= limit else context


def _cross_file_context(context, index, revision, path, source, name, budget, question=""):
    """Add files defining names the target uses; the fallback chain drops them before shrinking the target."""
    if context.paths != (path,) or context.reference_paths or not cross_file.has_candidates(path, index.entries):
        return context
    whole = len(_source_json({path: source}, _FULL_HEADER).encode("utf-8"))
    limit = min(budget, max(int(whole * _DEPENDENCY_SLACK), whole + _DEPENDENCY_FLOOR))
    smallest = cross_file.Dependency("", ((1, ""),), ())
    if _with_dependencies(context, path, [smallest], [], None, source).size_bytes > limit:
        return context
    try:
        with cross_file.question_cache():
            unresolved = cross_file.unresolved_names(path, source, name, revision.root)
            if unresolved is None:
                return context
            dependencies, omitted = cross_file.collect(index, path, source, unresolved, revision.root, name=name,
                                                       question=question, target_rows=context.lines_by_path[0][1],
                                                       deadline=time.monotonic() + chat_context._INFERENCE_SECONDS)
            local = cross_file.value_producers(index, path, source, name, unresolved).local_rows
    except (OSError, ValueError, SyntaxError, RecursionError, OverflowError, ProviderError):
        # Dependencies are a bonus: a Git, parser or provider failure leaves the proven target alone.
        return context
    context = _with_local_rows(context, path, local, limit)

    def left_out(selected):
        return [*omitted, *(cross_file.Omission(n, kind, cross_file.BUDGET)
                            for item in dependencies if item not in selected for n, kind in item.names)]

    def render(selected, base):
        return _with_dependencies(context, path, selected, left_out(selected), base, source)

    fitted = _fit_dependencies(context, dependencies, limit, render)
    if fitted is not context and len(dependencies) == 1:
        if origin := dependencies[0].caller_import:
            fitted = _with_local_rows(fitted, path, dict(origin), limit)
        elif expanded := dependencies[0].expanded:
            trial = _with_dependencies(context, path, expanded, omitted, fitted, source)
            if trial.size_bytes <= limit:
                fitted = trial
    return _requested_imports(fitted, context, question, limit)


def _fit_dependencies(context, dependencies, limit, render):
    """Each accepted trial is itself the next link in the fallback chain."""
    groups = {}
    for item in dependencies:
        groups.setdefault(item.together or frozenset((item.path,)), []).append(item)
    selected = []
    for paths, group in groups.items():
        if len(paths) != len(group):
            continue
        trial = render([*selected, *group], context)
        if trial.size_bytes <= limit:
            selected.extend(group)
            context = trial
    return context


_NAMESPACE_READS = {"globals", "vars", "eval", "exec", "getattr", "__globals__", "__dict__", "__import__", "modules"}
_READ_METHODS = {"copy", "count", "get", "index", "items", "keys", "values", "issubset", "issuperset", "isdisjoint"}


def _call_inputs(value, readers):
    """Names an eager call could modify, excluding delayed and statically skipped expressions."""
    pending = [value]
    while pending:
        node = pending.pop()
        match node:
            case ast.GeneratorExp() | ast.Lambda():
                continue
            case ast.ListComp() | ast.SetComp() | ast.DictComp():
                # A loop variable can hide an outer collection with the same name.
                free = _header_loads([node])
                for part in ast.iter_child_nodes(node):
                    yield from free.intersection(_call_inputs(part, readers))
            case ast.IfExp(test=ast.Constant(value=flag)):
                pending.append(node.body if flag else node.orelse)
            case ast.BoolOp():
                for part in node.values:
                    pending.append(part)
                    if isinstance(part, ast.Constant) and bool(part.value) == isinstance(node.op, ast.Or):
                        break
            case ast.Call(func=ast.Name(id=fn)) if fn in readers:
                pending.extend(ast.iter_child_nodes(node))
            case ast.Call(func=ast.Attribute(value=receiver, attr=method)):
                # A shallow copy or the result of a lookup is not the flat container itself.
                if method not in _READ_METHODS and not (
                    isinstance(receiver, ast.Call) and isinstance(receiver.func, ast.Attribute)
                    and receiver.func.attr in {"copy", "get"}
                ):
                    yield from _header_loads([node])
                else:
                    pending.extend(ast.iter_child_nodes(node))
            case ast.Call():
                yield from _header_loads([node])
            case _:
                pending.extend(ast.iter_child_nodes(node))


def _omits_collection_setup(tree, kept, source, target_name):
    """Prefer a fitting whole file over losing a write through an indirect call."""
    roots = {s.value: kind for s in tree.body if s.lineno in kept and isinstance(s, (ast.Assign, ast.AnnAssign))
             and (kind := _flat_kind(s.value))}
    if not roots:
        return False
    bindings = _module_bindings(tree, physical_lines(source))
    roots = {v: kind for v, kind in roots.items() if not isinstance(v, ast.Call) or v.func.id not in bindings}
    readers = (_LAZY | {"len", "bool"}) - bindings.keys()
    kinds, writers = {}, set()
    deleted = {t.id for s in tree.body if isinstance(s, ast.Delete) for t in s.targets if isinstance(t, ast.Name)}
    captured, deferred = {}, {}
    changed, live = set(), set()

    def objects(names):
        for name in names:
            yield from captured.get(name, ())
            for free in deferred.get(name, ()):
                yield from captured.get(free, ())

    for statement in tree.body:
        retained = statement.lineno in kept
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
            free = _header_loads(statement.body, bound=_function_names(statement)[0])
            writes = _registration_targets(statement, writers) if retained else {}
            if writes and writes.items() <= kinds.items():
                # A registration can be used by another writer and deleted after setup.
                if bindings[statement.name] == 1 + (statement.name in deleted):
                    writers.add(statement.name)
            elif retained and statement.name == target_name:
                live.update(free)
            if (bindings[statement.name] == 1 and not statement.decorator_list and len(statement.body) == 1
                    and isinstance(statement.body[0], (ast.Expr, ast.Return))
                    and not any(_call_inputs(statement.body[0], readers))):
                readers.add(statement.name)
            # Defaults capture at definition time. Globals are read when the helper runs.
            outer = _definition_header(statement)[0]
            if not retained:
                for arg in outer:
                    if arg is not None:
                        changed.update(objects(_call_inputs(arg, readers)))
            captured[statement.name] = set(objects(_header_loads(outer)))
            deferred[statement.name] = free
            continue
        if not retained and isinstance(statement, _BLOCKS):
            # A loop target or local assignment can replace the receiver inside the block.
            rebound, _ = _scope_binding_counts([statement], [])
            for value in _immediate_values(statement):
                if value is not None:
                    changed.update(objects(n for n in _call_inputs(value, readers) if not rebound[n]))
            continue
        if not isinstance(statement, (ast.Assign, ast.AnnAssign, ast.Expr)) or statement.value is None:
            continue
        value = statement.value
        if retained:
            # A saved total sees only the writes before that statement.
            if changed and not changed.isdisjoint(objects(_header_loads([value]))):
                return True
        else:
            changed.update(objects(_call_inputs(value, readers)))
        if isinstance(statement, ast.Expr):
            continue
        refs, late = set(), set()
        if value in roots:
            refs.add(value)
        elif isinstance(value, ast.Name):
            refs, late = captured.get(value.id, ()), deferred.get(value.id, ())
        elif isinstance(value, ast.Lambda):
            args = value.args
            refs.update(objects(_header_loads([*args.defaults, *args.kw_defaults])))
            late = _header_loads([value.body], bound={arg.arg for arg in _parameters(args)})
        elif isinstance(value, ast.GeneratorExp):
            late = _header_loads([value])
        elif (isinstance(value, ast.Call) and isinstance(value.func, ast.Name)
              and value.func.id in _LAZY and value.func.id not in bindings):
            # map() captures its arguments now, but runs its callable on consumption.
            refs.update(objects(_header_loads([value])))
        elif not retained and isinstance(value, (ast.List, ast.Tuple, ast.Dict, ast.Attribute)):
            refs.update(objects(_header_loads([value])))
        targets = statement.targets if isinstance(statement, ast.Assign) else (statement.target,)
        for target in targets:
            if isinstance(target, ast.Name):
                if value in roots and bindings[target.id] == 1:
                    kinds[target.id] = roots[value]
                captured[target.id], deferred[target.id] = refs, late
    return not changed.isdisjoint(objects(live))


def _can_omit_python_rows(tree, kept, removed, *, cheaper_than_json):
    """Do not trade setup, comments or a helper's dependencies for a smaller numbered file."""
    uncovered = removed.copy()
    omitted_names = set()
    for node in tree.body:
        # Multiple statements can start on the same physical line.
        if node.lineno not in removed:
            continue
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            outer, inner, _ = _definition_header(node)
            if any(inner) or node.decorator_list or (any(outer) and not cheaper_than_json):
                return False
            omitted_names.add(node.name)
        elif isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            if not cheaper_than_json and not isinstance(node.value, ast.Constant):
                return False
            omitted_names.add(node.targets[0].id)
        elif (cheaper_than_json and isinstance(node, ast.Assign) and len(node.targets) == 1
              and isinstance(target := node.targets[0], ast.Subscript) and isinstance(target.value, ast.Name)
              and target.value.id in omitted_names):
            pass  # Both the local container and the assignment were left out.
        elif (cheaper_than_json and isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name)
              and node.target.id in omitted_names):
            pass
        elif (cheaper_than_json and isinstance(node, (ast.If, ast.For)) and not node.orelse
              and all(isinstance(item, (ast.Expr, ast.Assign)) and isinstance(item.value, ast.Call)
                      for item in node.body)):
            pass  # The same eager-call check applies inside the initializer.
        elif not (cheaper_than_json and isinstance(node, ast.Expr)
                  and isinstance(node.value, (ast.Call, ast.ListComp, ast.BoolOp, ast.IfExp, ast.Tuple))):
            return False
        uncovered.difference_update(range(node.lineno, node.end_lineno + 1))
    if uncovered:
        return False

    # The closure stops at one level of calls. A retained helper can refer to a
    # second function, or look up a name dynamically instead of loading it.
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Name, ast.Attribute)) or node.lineno not in kept:
            continue
        name = node.id if isinstance(node, ast.Name) else node.attr
        if name in omitted_names or name in _NAMESPACE_READS:
            return False
    return True


@dataclass(frozen=True)
class _WholeFile:
    """The cited file as JSON or a numbered block without structure-only lines."""
    revision: Revision
    path: str
    source: str
    budget: int
    json_text: str

    @property
    def json_bytes(self) -> int:
        return len(self.json_text.encode("utf-8"))

    def prefers_excerpt(self, target: SourceContext, name: str) -> bool:
        saving = self.json_bytes - target.size_bytes
        if not self.path.casefold().endswith(".py"):
            return saving > 0
        tree, kept = parse_source(self.source), set(target.lines)
        if _omits_collection_setup(tree, kept, self.source, name):
            return False
        # Small savings can come from the legend alone. Do not switch formats for the same evidence.
        if saving >= len(envelope.PYTHON_LEGEND.encode("utf-8")):
            return True
        # Compare the rendered alternatives and check dependencies even when the whole file is JSON.
        if target.size_bytes >= self.context.size_bytes:
            return False
        whole = set(self.context.lines or range(1, len(physical_lines(self.source)) + 1))
        return kept < whole and _can_omit_python_rows(tree, kept, whole - kept, cheaper_than_json=saving > 0)

    @cached_property
    def context(self) -> SourceContext:
        lines = physical_lines(self.source)
        rows = cross_file.lean_rows(self.path, self.source, dict(enumerate(lines, 1)), keep_comments=True)
        # Numbering costs bytes: it only pays when some line actually stays out.
        if rows and len(rows) < len(lines) and sum(len(text.encode("utf-8")) for text in rows.values()) <= self.budget:
            text = chat_context._numbered_source(_WHOLE_ROLE, {"path": self.path, "lines": list(rows.items())})
            if _sized(text) <= self.budget:
                return SourceContext(self.revision, (self.path,), text, tuple(rows))
        return SourceContext(self.revision, (self.path,), self.json_text)
