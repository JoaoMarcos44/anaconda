"""A bounded backwards slice of Python statements, using only committed text."""
from __future__ import annotations

import ast
import builtins
import re
from itertools import chain

from .java_context import find_methods
from .privacy import privacy_flags
from .snapshot import inventory, read_inventory

from .python_bindings import (
    _annotation_expressions, _concrete_definition, _definition_header, _direct_helper_spans, _function_names,
    _header_loads, _literal_mapping_groups, _module_assignment_spans, _module_bindings, _nested_body_loads,
    _scope_binding_counts as _scope_binding_counts, _type_checking_import_groups, _unambiguous_import_spans,
    parse_source, physical_lines,
)
from .python_closure import (
    _CLOSURE_ERRORS, _closure_parts, _definition_rows, _first_parameter as _first_parameter, _proven_members,
    _target_closure, _unresolved_names,
)
from .statement_graph import StatementGraph


def contract_source(source, name, budget, slicing=True, *, include_module=True):
    """Keep an entire named definition, including decorators, early exits and mutations."""
    rows, size, external, _ = _contract_source(source, name, budget, slicing, include_module=include_module)
    return rows, size, external


def contract_source_variants(source, name, budget):
    """Return the definition and its import-augmented slice from one lexical analysis."""
    expanded, _, external, body = _contract_source(source, name, budget, True, include_module=True, allow_full=False)
    return body, expanded, external


def _conversation_source_variants(source, name, budget):
    """Try the full same-file closure when the raw file fits. Rendering checks the serialized size."""
    if "." in name or len(source.encode("utf-8")) <= budget:
        rows, external = _target_closure(source, name) or ({}, [])
        return rows, rows, rows, rows, external
    return _bounded_source_variants(source, name, budget)


def _bounded_source_variants(source, name, budget, *, keep_state=False):
    module, helper = {}, {}
    expanded, _, external, body = _contract_source(source, name, budget, True, include_module=True,
                                                   allow_full=False, module_variant=module, helper_variant=helper)
    if keep_state:
        # Prefer the proven direct helpers and module state before falling back to the bounded slice.
        direct, _ = _target_closure(source, name, expand_initializers=False) or ({}, [])
        expanded = direct or expanded
    return body, module or expanded, helper or expanded, expanded, external


def _contract_source(source, name, budget, slicing, *, include_module, allow_full=True, module_variant=None,
                     helper_variant=None):
    lines = physical_lines(source)
    full = dict(enumerate(lines, 1))
    tree = parse_source(source)
    definitions = [n for n in tree.body
                   if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name]
    module_bindings = _module_bindings(tree, lines)
    node = _concrete_definition(tree, definitions, module_bindings)
    if node is None:
        raise ValueError("Informe uma função Python de módulo com definição única.")
    start = min([node.lineno, *(d.lineno for d in node.decorator_list)])
    body = {i: full[i] for i in range(start, node.end_lineno + 1)}
    outer, inner, type_names = _definition_header(node)
    annotation_names = _header_loads(_annotation_expressions(inner), bound=type_names)
    header_used = _header_loads(outer) | annotation_names
    bound, augmented_globals = _function_names(node)
    used = _nested_body_loads(source, node)
    if used is None:
        used = (_header_loads(node.body) - bound) | augmented_globals
    elif node.name in bound:
        used.discard(node.name)
    builtin_names = set(vars(builtins)) - module_bindings.keys()
    external = sorted((used | header_used) - builtin_names)
    whole_size = len(source.encode("utf-8"))
    # Include module-level context for free names when it fits. A function is never cut mid-body.
    if allow_full and (not slicing or (external and include_module)) and whole_size <= budget:
        return full, whole_size, external, body
    # Only CR, LF and CRLF advance Python source line numbers. Other Unicode separators are literal text.
    original_lines = re.findall(r"[^\r\n]*(?:\r\n|\r|\n|$)", source)
    body_size = sum(len(line.encode("utf-8")) for line in original_lines[start - 1:node.end_lineno])
    if not (slicing and body_size <= budget):
        return {}, 0, external, {}
    if include_module:
        imports = {}
        module_spans = chain(_unambiguous_import_spans(tree, module_bindings, external),
                             _type_checking_import_groups(tree, module_bindings, annotation_names),
                             _module_assignment_spans(tree, module_bindings, external))
        helper_spans = _direct_helper_spans(tree, node, module_bindings, bound, external)
        for helper, spans in ((False, module_spans), (True, helper_spans)):
            for span in spans:
                added = [line for line in span if line not in imports]
                evidence_size = sum(len(original_lines[line - 1].encode("utf-8")) for line in added)
                if body_size + evidence_size <= budget:
                    if helper and added and module_variant is not None:
                        module_variant.update(sorted({**imports, **body}.items()))
                    imports.update((line, full[line]) for line in added)
                    body_size += evidence_size
        for span in _literal_mapping_groups(tree, module_bindings, external):
            added = [line for line in span if line not in imports]
            evidence_size = sum(len(original_lines[line - 1].encode("utf-8")) for line in added)
            if body_size + evidence_size <= budget:
                if added and module_variant is not None and not module_variant:
                    module_variant.update(sorted({**imports, **body}.items()))
                if added and helper_variant is not None and not helper_variant:
                    helper_variant.update(sorted({**imports, **body}.items()))
                imports.update((line, full[line]) for line in added)
                body_size += evidence_size
        if imports:
            return dict(sorted({**imports, **body}.items())), body_size, external, body
    return body, body_size, external, body


def target_closure_dependencies(source, name):
    """Target closure plus (name, kind, origin) for every name the target uses that this file does not define."""
    try:
        rows, external, tree, bindings, node, klass, used = _closure_parts(source, name)
        return rows, external, _unresolved_names(tree, bindings, node, klass, used)
    except _CLOSURE_ERRORS:
        return None


def dependency_rows(source, name, members: frozenset[str] | None = None):
    """A function, Class.member, class (only `members` when given and proven) or module constant with its
    same-file closure; {} when unproven."""
    if "." in name:
        rows = (_target_closure(source, name) or ({},))[0]
        owner, _, member = name.rpartition(".")
        return rows or _proven_members(source, owner, frozenset({member})) or {}
    if members:
        rows = _proven_members(source, name, frozenset(members))
        if rows:
            return rows
    try:
        return _definition_rows(source, name)
    except _CLOSURE_ERRORS:
        return {}


def slice_text(source, line):
    lines = physical_lines(source)
    if type(line) is not int or not 1 <= line <= len(lines):
        raise ValueError("Linha de fatiamento fora do arquivo.")
    try:
        numbers, graph = StatementGraph(parse_source(source), lines).slice(line)
    except (SyntaxError, RecursionError):
        raise ValueError("O arquivo não pôde ser analisado como Python.") from None
    selected = [{"line": n, "text": lines[n-1]} for n in numbers]
    return {"criterion": line, "lines": selected, "graph": graph,
            "source_bytes": len(source.encode("utf-8")),
            "selected_text_bytes": sum(len(row["text"].encode("utf-8")) for row in selected)}


def slice_java_text(source, line, path, repo):
    lines = physical_lines(source)
    if type(line) is not int or not 1 <= line <= len(lines):
        raise ValueError("Linha de fatiamento fora do arquivo.")
    parsed = find_methods({path: source}, (), repo, all_methods=True)
    if parsed is None:
        raise ValueError("O JDK 17 ou superior é necessário para fatiar Java.")
    methods = parsed[path]
    if methods is None:
        raise ValueError("O arquivo não pôde ser analisado como Java.")
    candidates = [(kind, span) for kind in ("*", "~") for span in methods.get(kind, ())
                  if span[0] <= line <= span[1]]
    if len(candidates) != 1:
        raise ValueError("Escolha uma linha em um único método Java; linha fora ou ambígua.")
    kind, span = candidates[0]
    if kind == "~" or methods.get("^"):
        raise ValueError("O método ou os imports compartilham linha com outro código; não é possível isolá-los.")
    spans = [*methods.get("-", ()), span]
    if any(last > len(lines) for _, last in spans):
        raise ValueError("A análise Java retornou linhas fora do arquivo.")
    numbers = sorted({number for first, last in spans for number in range(first, last + 1)})
    selected = [{"line": n, "text": lines[n - 1]} for n in numbers]
    return {"criterion": line, "lines": selected,
            "graph": {"nodes": [], "edges": [], "unresolved_names": [],
                      "approximations": ["java_method_without_dependency_analysis"]},
            "source_bytes": len(source.encode("utf-8")),
            "selected_text_bytes": sum(len(row["text"].encode("utf-8")) for row in selected)}


def committed_slice(revision, line):
    path = revision.scope
    if not path.casefold().endswith((".py", ".java")) or not revision.policy.includes(path):
        raise ValueError("Selecione um arquivo Python ou Java permitido pela política.")
    exact_java = path.casefold().endswith(".java")
    index = inventory(revision.location, path, permits=revision.policy.includes, exact_java=exact_java)
    if (index.repo, index.commit) != (revision.root, revision.commit):
        raise ValueError("O commit mudou durante o fatiamento.")
    if path not in index.entries:
        raise ValueError("Arquivo fora da seleção elegível.")
    source = read_inventory(index, [path], exact_java=exact_java).files.get(path)
    if source is None or privacy_flags({path: source}):
        raise ValueError("O arquivo não está disponível para fatiamento após a verificação de privacidade.")
    result = (slice_java_text(source, line, path, revision.root) if exact_java
              else slice_text(source, line))
    return {"path": path, "commit": revision.commit, **result}
