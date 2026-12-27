"""Line-based slices and source windows using only committed text."""
from __future__ import annotations

import ast
import builtins
import re
from itertools import chain

from .java_context import find_methods
from .languages import language_for
from .privacy import privacy_flags
from .snapshot import MAX_EXCERPT_FILE_BYTES, inventory, oversized_text, read_inventory

from .python_bindings import (
    _annotation_expressions, _concrete_definition, _definition_header, _direct_helper_spans, _function_names,
    _header_loads, _literal_mapping_groups, _module_assignment_spans, _module_bindings,
    _scope_binding_counts as _scope_binding_counts, _type_checking_import_groups, _unambiguous_import_spans,
    parse_source, physical_lines,
)
from .python_closure import (
    _CLOSURE_ERRORS, _closure_parts, _definition_rows, _first_parameter as _first_parameter, _proven_members,
    _ModuleClosure, _global_names, _parsed, _signature_names, _target_closure, _unresolved_names,
)
from .python_scope_reads import _nested_body_loads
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


def _forwarded_parameter(node):
    """A single positional parameter passed unchanged in the final return call."""
    args = node.args
    positional = [*args.posonlyargs, *args.args]
    if len(positional) != 1 or args.vararg or args.kwarg or args.kwonlyargs:
        return None
    match node.body[-1]:
        case ast.Return(value=ast.Call(func=ast.Name(), args=[ast.Name(id=name)], keywords=[])):
            if name == positional[0].arg:
                return name
    return None


def _guarded_forward(caller, node, guard):
    """Only extend caller(x) → helper(x) → leaf(x) past a literal None-case return."""
    match guard:
        case ast.If(test=ast.Compare(left=ast.Name(id=name), ops=[ast.Is()], comparators=[ast.Constant(value=None)]),
                    body=[ast.Return(value=ast.Constant())], orelse=[]):
            return _forwarded_parameter(node) == name and _forwarded_parameter(caller) is not None
    return False


def _returned_helper(node, definitions, *, caller=None):
    """One local callee contributing to a return, with a narrow guard allowed on the second hop."""
    if node is None or node.decorator_list or getattr(node, "type_params", ()):
        return None
    body = node.body[1:] if ast.get_docstring(node, clean=False) is not None else node.body
    if not body or not isinstance(body[-1], ast.Return):
        return None
    if caller is not None and len(body) == 2 and _guarded_forward(caller, node, body[0]):
        body = body[1:]
    assigned = None
    if len(body) != 1:
        if caller is None or len(body) != 2:
            return None
        first, returned = body
        if isinstance(first, ast.Assign) and len(first.targets) == 1:
            target = first.targets[0]
        elif isinstance(first, ast.AnnAssign):
            target = first.target
        else:
            return None
        if (not isinstance(target, ast.Name) or not isinstance(first.value, ast.Call)
                or not isinstance(first.value.func, ast.Name) or target.id not in _value_reads(returned)):
            return None
        assigned = first.value.func.id
        # A local variable annotation is not evaluated, even when it contains a call.
        body = [first.value, returned]
    calls = set()
    for child in chain.from_iterable(map(ast.walk, body)):
        if (isinstance(child, (ast.IfExp, ast.BoolOp, ast.Lambda, ast.comprehension, ast.NamedExpr,
                               ast.Yield, ast.YieldFrom)) or isinstance(child, ast.Compare) and len(child.ops) > 1):
            return None
        if isinstance(child, ast.Call) and isinstance(child.func, ast.Name) and child.func.id in definitions:
            calls.add(child.func.id)
    if not calls:
        return None
    calls.difference_update(_function_names(node)[0])
    if len(calls) == 1 and (assigned is None or assigned in calls):
        helper = definitions[calls.pop()]
        if not helper.decorator_list:
            return helper
    return None


def _value_reads(reader):
    """A store into a receiver does not by itself consume its prior contents."""
    stores = {node.value for node in ast.walk(reader)
              if isinstance(node, (ast.Attribute, ast.Subscript)) and isinstance(node.ctx, ast.Store)}
    for node in ast.walk(reader):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node not in stores:
            yield node.id
        elif isinstance(node, ast.AugAssign):
            value = node.target
            if isinstance(value, (ast.Attribute, ast.Subscript)):
                value = value.value
            if isinstance(value, ast.Name):
                yield value.id


def _additional_python_rows(source, name, selected, tree, *, bounded):
    """Optional module setup and one missing return dependency for an already selected target."""
    try:
        definitions = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
        target = definitions.get(name)
        if target is None or target.lineno not in selected:
            return {}, set()
        helper = _returned_helper(target, definitions)
        if helper is not None and helper.lineno not in selected:
            # Never rebuild a subset of a direct helper tier that was already dropped.
            return {}, set()
        leaf = _returned_helper(helper, definitions, caller=target)
        if leaf is not None and leaf.lineno in selected:
            leaf = None
        # Only the bounded tier can lack the ordinary module state of the direct readers.
        assignments = {}
        if bounded:
            for node in tree.body:
                if node.lineno in selected:
                    continue
                if isinstance(node, ast.Assign):
                    assignments.update((t.id, node.lineno) for t in node.targets if isinstance(t, ast.Name))
                elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
                    assignments[node.target.id] = node.lineno
        reads = {reader: assignments.keys() & set(_value_reads(reader))
                 for reader in (target, helper) if reader and assignments}
        if leaf is None and not any(reads.values()):
            return {}, set()
        lines, tree, bindings, table = _parsed(source, tree)
        if bindings[name] != 1:
            return {}, set()
        if helper and bindings[helper.name] != 1:
            helper = leaf = None
        closure = _ModuleClosure(tree, bindings, lines, table)
        for reader in (target, helper):
            if not reads.get(reader):
                continue
            used = _global_names(closure.scope(reader), reader) | _signature_names(reader)
            needed = {n for n in used & reads[reader] if bindings[n] == 1}
            if needed:
                closure.skip = tree.body.index(reader)
                closure.resolve(needed, state_only=True, reader=reader)
        if leaf is not None and bindings[leaf.name] == 1:
            closure.skip = tree.body.index(target)
            closure.resolve({leaf.name})
        rows = {n: lines[n - 1] for n in sorted(closure.rows)}
        sent = {name for name, line in assignments.items() if line in rows}
        return rows, sent
    except _CLOSURE_ERRORS:
        return {}, set()


def target_closure_dependencies(source, name):
    """Target closure plus (name, kind, origin) for every name the target uses that this file does not define."""
    try:
        rows, external, tree, bindings, node, klass, used = _closure_parts(source, name)
        return rows, external, _unresolved_names(tree, bindings, node, klass, used)
    except _CLOSURE_ERRORS:
        return None


def compared_function_rows(source, names):
    """Combine proven, local definitions without silently dropping either operand."""
    rows = {}
    try:
        for name in names:
            selected, _, tree, bindings, node, owner, used = _closure_parts(source, name)
            if (bindings[name] != 1 or "*" in bindings or node.decorator_list
                    or _unresolved_names(tree, bindings, node, owner, used)):
                return {}
            rows.update(selected)
    except _CLOSURE_ERRORS:
        return {}
    return dict(sorted(rows.items()))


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


def _source_slice(source, line, path, repo):
    """Prefer the innermost complete declaration. Otherwise expose an explicit text window."""
    from .forensics import outlines

    lines = physical_lines(source)
    if type(line) is not int or not 1 <= line <= len(lines):
        raise ValueError("Linha de fatiamento fora do arquivo.")
    info = outlines({path: source}, repo)[path]
    candidates = [span for span in info["spans"] if span["line"] <= line <= span["end_line"]]
    span = min(candidates, key=lambda entry: entry["end_line"] - entry["line"], default=None)
    if span and span.get("isolated", True):
        first, last = span["line"], span["end_line"]
        mode = info["mode"]
        approximation = ("function_without_dependency_analysis" if span["kind"] in {"function", "method"}
                         else "declaration_without_dependency_analysis")
    else:
        first, last = max(1, line - 4), min(len(lines), line + 4)
        mode, approximation = "text", "text_window_without_dependency_analysis"
    selected = [{"line": n, "text": lines[n - 1]} for n in range(first, last + 1)]
    return {"criterion": line, "lines": selected, "mode": mode, "language": language_for(path),
            "graph": {"nodes": [], "edges": [], "unresolved_names": [], "approximations": [approximation]},
            "source_bytes": len(source.encode("utf-8")),
            "selected_text_bytes": sum(len(row["text"].encode("utf-8")) for row in selected)}


def committed_slice(revision, line):
    path = revision.scope
    if not language_for(path) or not revision.policy.includes(path):
        raise ValueError("Selecione um arquivo de código-fonte permitido pela política.")
    exact_java = path.casefold().endswith(".java")
    index = inventory(revision.location, path, permits=revision.policy.includes, exact_java=exact_java)
    if (index.repo, index.commit) != (revision.root, revision.commit):
        raise ValueError("O commit mudou durante o fatiamento.")
    if path not in index.entries and path not in index.oversized:
        raise ValueError("Arquivo fora da seleção elegível.")
    if path in index.oversized:
        source, reason = oversized_text(index, path, MAX_EXCERPT_FILE_BYTES)
        if reason == "file_size":
            raise ValueError(f"O arquivo passa de {MAX_EXCERPT_FILE_BYTES // 1024} KiB e não aceita fatiamento. Use /ler {path}:{line}.")
    else:
        source = read_inventory(index, [path], exact_java=exact_java).files.get(path)
    if source is None or privacy_flags({path: source}):
        raise ValueError("O arquivo não está disponível para fatiamento após a verificação de privacidade.")
    if exact_java:
        result = slice_java_text(source, line, path, revision.root)
    elif path.casefold().endswith(".py"):
        result = slice_text(source, line)
    else:
        result = _source_slice(source, line, path, revision.root)
    return {"path": path, "commit": revision.commit, **result}
