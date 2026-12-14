"""Bounded lexical and static Python-call retrieval over an authorized inventory."""
from __future__ import annotations

import ast
from bisect import bisect_right
from collections import defaultdict
import re
import unicodedata

from . import snapshot
from .architecture import _aliases, _lookup_module, _module, _relative_base
from .privacy import display_path, privacy_flags
from .reader import _safe_line
from .slicing import parse_source, physical_lines


MAX_QUERY_CHARS = 512
MAX_QUERY_TERMS = 32
MAX_PATH_CHARS = 4_096
MAX_RESULTS = 20
MAX_SNIPPET_CHARS = 240
MAX_AST_NODES = 20_000
MAX_RELATIONS = 2_048
MAX_RELATIONS_PER_RESULT = 16

_WORDS = re.compile(r"[^\W_]+(?:_[^\W_]+)*", re.UNICODE)
_PART_BOUNDARY = re.compile(r"_|(?<=[a-z0-9])(?=[A-Z])")
_IDENTIFIER = re.compile(r"\w+")
_FUNCTION = (ast.FunctionDef, ast.AsyncFunctionDef)
_SCOPE = (*_FUNCTION, ast.ClassDef, ast.Lambda)
_COMPREHENSION = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)


def _tokens(text: str) -> set[str]:
    result = set()
    for match in _WORDS.finditer(text):
        word = match.group()
        result.add(word.casefold())
        result.update(part.casefold() for part in _PART_BOUNDARY.split(word) if part)
    return result


def _first_span(line: str, terms: set[str]) -> tuple[int, int] | None:
    """Locate a whole word or a component without offsets into case-folded text."""
    for match in _WORDS.finditer(line):
        word = match.group()
        if word.casefold() in terms:
            return match.span()
        start = 0
        for boundary in _PART_BOUNDARY.finditer(word):
            if word[start:boundary.start()].casefold() in terms:
                return match.start() + start, match.start() + boundary.start()
            start = boundary.end()
        if word[start:].casefold() in terms:
            return match.start() + start, match.end()
    return None


def _snippet_offset(line: str, terms: set[str], exact: tuple[int, int] | None) -> int:
    if len(line) <= MAX_SNIPPET_CHARS:
        return 0
    span = exact or _first_span(line, terms)
    if span is None:
        return 0  # A path or relation alone matched.
    start, end = span
    if end <= MAX_SNIPPET_CHARS:
        return 0
    padding = max(0, (MAX_SNIPPET_CHARS - (end - start)) // 2)
    return min(len(line) - MAX_SNIPPET_CHARS, max(0, start - padding))


def _safe_path(path: str) -> bool:
    return display_path(path) == path and not any(
        unicodedata.category(char) in {"Cc", "Cf"} for char in path
    )


def _nodes_without_nested_scope(node: ast.AST, *, module_bindings=False, skip_comprehension_targets=False):
    """Walk a scope while treating nested functions, classes and lambdas as opaque."""
    pending = [node]
    while pending:
        current = pending.pop()
        yield current
        if current is not node and isinstance(current, _SCOPE):
            continue
        children = list(ast.iter_child_nodes(current))
        if isinstance(current, ast.comprehension) and (module_bindings or skip_comprehension_targets):
            children.remove(current.target)
        elif module_bindings and isinstance(current, ast.AnnAssign) and current.value is None:
            children.remove(current.target)
        pending.extend(reversed(children))


def _function_body_nodes(node: ast.FunctionDef | ast.AsyncFunctionDef, *, skip_comprehension_targets=False):
    for statement in node.body:
        if isinstance(statement, _SCOPE):
            yield statement
        else:
            yield from _nodes_without_nested_scope(statement, skip_comprehension_targets=skip_comprehension_targets)


def _named_binding(node: ast.AST) -> str | None:
    if isinstance(node, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)):
        return node.name
    if isinstance(node, ast.MatchMapping):
        return node.rest
    return None


def _function_locals(node: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    args = node.args
    names = {arg.arg for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs)}
    names.update(param.name for param in getattr(node, "type_params", ()))
    if args.vararg:
        names.add(args.vararg.arg)
    if args.kwarg:
        names.add(args.kwarg.arg)
    for item in _function_body_nodes(node, skip_comprehension_targets=True):
        if binding := _named_binding(item):
            names.add(binding)
        elif isinstance(item, ast.Name) and isinstance(item.ctx, (ast.Store, ast.Del)):
            names.add(item.id)
        elif item is not node and isinstance(item, (*_FUNCTION, ast.ClassDef)):
            names.add(item.name)
        elif isinstance(item, (ast.Global, ast.Nonlocal)):
            names.update(item.names)
        elif isinstance(item, ast.Import):
            names.update(alias.asname or alias.name.split(".")[0] for alias in item.names)
        elif isinstance(item, ast.ImportFrom):
            names.update(alias.asname or alias.name for alias in item.names)
    return names


def _function_calls(node: ast.FunctionDef | ast.AsyncFunctionDef, local: set[str]):
    """Yield calls with function and comprehension bindings that shadow module names."""
    pending = [(statement, local) for statement in reversed(node.body)]
    while pending:
        current, shadowed = pending.pop()
        if isinstance(current, _SCOPE):
            continue
        if isinstance(current, ast.Call):
            yield current, shadowed
        if isinstance(current, _COMPREHENSION):
            inner = shadowed | {item.id for generator in current.generators
                                for item in ast.walk(generator.target)
                                if isinstance(item, ast.Name) and isinstance(item.ctx, ast.Store)}
            children = []
            for child in ast.iter_child_nodes(current):
                if isinstance(child, ast.comprehension):
                    children.append((child.target, inner))
                    # Only the first iterable runs outside the comprehension's scope.
                    children.append((child.iter, shadowed if child is current.generators[0] else inner))
                    children.extend((condition, inner) for condition in child.ifs)
                else:
                    children.append((child, inner))
        else:
            children = [(child, shadowed) for child in ast.iter_child_nodes(current)]
        pending.extend(reversed(children))


def _module_bindings(path, tree, definitions, targets):
    """Resolve simple, unique module bindings; invalid or competing bindings stay unknown."""
    bindings = defaultdict(list)
    module = _module(path)
    wildcard = False

    def add(name, value):
        bindings[name].append(value)

    for statement in tree.body:
        if isinstance(statement, _FUNCTION):
            add(statement.name, ("definition", path, statement.name))
        elif isinstance(statement, ast.ClassDef):
            add(statement.name, None)
        elif isinstance(statement, ast.Import):
            for alias in statement.names:
                bound = alias.asname or alias.name.split(".")[0]
                dest = _lookup_module(targets, alias.name)[0] if alias.asname or "." not in alias.name else None
                add(bound, ("module", dest, "") if dest else None)
        elif isinstance(statement, ast.ImportFrom):
            base = _relative_base(path, module, statement)
            relative = bool(statement.level)
            parent, ambiguous = _lookup_module(targets, base, relative=relative) if base else (None, False)
            for alias in statement.names:
                if alias.name == "*":
                    wildcard = True
                    continue
                bound = alias.asname or alias.name
                options = []
                if base and not ambiguous:
                    if parent and (parent, alias.name) in definitions:
                        options.append(("definition", parent, alias.name))
                    child, _ = _lookup_module(targets, base + "." + alias.name, relative=relative)
                    if child:
                        options.append(("module", child, ""))
                add(bound, options[0] if len(options) == 1 else None)
        else:
            for item in _nodes_without_nested_scope(statement, module_bindings=True):
                if binding := _named_binding(item):
                    add(binding, None)
                elif isinstance(item, ast.Name) and isinstance(item.ctx, (ast.Store, ast.Del)):
                    add(item.id, None)
                elif isinstance(item, (ast.Import, ast.ImportFrom)):
                    for alias in item.names:
                        if alias.name == "*":
                            wildcard = True
                        else:
                            add(alias.asname or alias.name.split(".")[0], None)
                elif isinstance(item, (*_FUNCTION, ast.ClassDef)):
                    add(item.name, None)
    if wildcard:
        return {}
    return {name: values[0] for name, values in bindings.items()
            if len(values) == 1 and values[0] is not None}


def _parsed_python(files, scope):
    trees = {}
    definitions = {}
    functions = {}
    counts = {"python_parsed": 0, "python_syntax_errors": 0, "python_ast_limit": 0}
    remaining = MAX_AST_NODES
    for path, text in sorted(files.items()):
        if not path.casefold().endswith(".py"):
            continue
        if remaining <= 0:
            counts["python_ast_limit"] += 1
            continue
        try:
            tree = parse_source(text)
        except (SyntaxError, ValueError, RecursionError):
            counts["python_syntax_errors"] += 1
            continue
        used = 0
        for _ in ast.walk(tree):
            used += 1
            if used > remaining:
                break
        if used > remaining:
            counts["python_ast_limit"] += 1
            remaining = 0
            continue
        remaining -= used
        trees[path] = tree
        counts["python_parsed"] += 1
        nodes = [node for node in tree.body if isinstance(node, _FUNCTION)]
        functions[path] = nodes
        by_name = defaultdict(list)
        for node in nodes:
            by_name[node.name].append(node)
        for name, candidates in by_name.items():
            if len(candidates) == 1:
                definitions[(path, name)] = candidates[0]

    scope_directory = (scope.rpartition("/")[0] or ".") if scope in files else scope
    targets = defaultdict(set)
    for path in trees:
        for alias in _aliases(_module(path), scope_directory):
            targets[alias].add(path)
    bindings = {path: _module_bindings(path, tree, definitions, targets)
                for path, tree in trees.items()}
    return functions, definitions, bindings, counts


def search_index(index: snapshot.Inventory, query: str) -> dict:
    """Search an already-authorized HEAD inventory without executing source code.

    The caller is responsible for authorization and policy filtering when creating
    the inventory. Files with sensitive paths or privacy flags are withheld.
    """
    if (not isinstance(query, str) or not query.strip() or len(query) > MAX_QUERY_CHARS
            or any(unicodedata.category(char) in {"Cc", "Cf"} for char in query)):
        raise ValueError("Consulta inválida ou longa demais.")
    terms = _tokens(query)
    if not terms or len(terms) > MAX_QUERY_TERMS:
        raise ValueError("Consulta sem termos válidos ou com termos demais.")

    sized_paths = [path for path in index.entries if len(path) <= MAX_PATH_CHARS]
    path_limit = len(index.entries) - len(sized_paths)
    paths = sorted(path for path in sized_paths if _safe_path(path))
    privacy_path = len(sized_paths) - len(paths)
    batch = snapshot.read_inventory(index, paths)
    files = {}
    withheld = 0
    for path, text in sorted(batch.files.items()):
        if privacy_flags({path: text}):
            withheld += 1
        else:
            files[path] = text

    functions, definitions, bindings, parse_counts = _parsed_python(files, index.scope)
    lines_by_path = {path: physical_lines(text) for path, text in files.items()}
    candidates = {}
    seed_lines = defaultdict(list)
    for path, lines in lines_by_path.items():
        path_score = len(terms & _tokens(path))
        found = False
        for number, line in enumerate(lines, 1):
            line_score = len(terms & _tokens(line))
            if line_score:
                candidates[(path, number)] = {"lexical": 4 * line_score + path_score, "relations": set()}
                seed_lines[path].append(number)
                found = True
        if not found and path_score and lines:
            candidates[(path, 1)] = {"lexical": path_score, "relations": set()}
            seed_lines[path].append(1)

    seeded = set()
    for path, numbers in seed_lines.items():
        nodes = functions.get(path, [])
        starts = [min([item.lineno for item in node.decorator_list] + [node.lineno]) for node in nodes]
        nested = {}
        for number in numbers:
            position = bisect_right(starts, number) - 1
            if position < 0:
                continue
            function = nodes[position]
            if number > (function.end_lineno or function.lineno):
                continue
            if position not in nested:
                spans = sorted((item.lineno, item.end_lineno or item.lineno)
                               for item in _function_body_nodes(function)
                               if isinstance(item, _SCOPE))
                nested[position] = ([start for start, _ in spans], spans)
            nested_starts, spans = nested[position]
            nested_position = bisect_right(nested_starts, number) - 1
            if nested_position < 0 or number > spans[nested_position][1]:
                seeded.add((path, function.lineno, function.name))

    unresolved = 0
    examined_calls = 0
    relation_count = 0
    relations_limited = False
    unexamined_functions = 0
    for source, lineno, name in sorted(seeded):
        if relation_count >= MAX_RELATIONS:
            unexamined_functions += 1
            relations_limited = True
            continue
        node = definitions.get((source, name))
        if node is None or node.lineno != lineno:
            continue
        for item, local in _function_calls(node, _function_locals(node)):
            if relation_count >= MAX_RELATIONS:
                relations_limited = True
                break
            examined_calls += 1
            target = None
            if isinstance(item.func, ast.Name) and item.func.id not in local:
                binding = bindings[source].get(item.func.id)
                if binding and binding[0] == "definition":
                    target = (binding[1], binding[2])
            elif (isinstance(item.func, ast.Attribute) and isinstance(item.func.value, ast.Name)
                  and item.func.value.id not in local):
                binding = bindings[source].get(item.func.value.id)
                if binding and binding[0] == "module":
                    target = (binding[1], item.func.attr)
            if target and bindings[target[0]].get(target[1]) != ("definition", *target):
                target = None
            definition = definitions.get(target) if target else None
            if definition is None:
                unresolved += 1
                continue
            dest = (target[0], definition.lineno)
            row = candidates.setdefault(dest, {"lexical": 0, "relations": set()})
            relation = (source, item.lineno, *dest)
            if relation not in row["relations"]:
                row["relations"].add(relation)
                relation_count += 1

    words = _IDENTIFIER.findall(query)
    whole = words[0].casefold() if len(words) == 1 else None
    ranked = []
    for (path, line), value in candidates.items():
        exact = None
        if value["lexical"] and whole:
            matches = _IDENTIFIER.finditer(lines_by_path[path][line - 1])
            exact = next((m.span() for m in matches if m.group().casefold() == whole), None)
        score = value["lexical"] + (2 if value["relations"] else 0)
        ranked.append((exact is None, -score, path, line, exact))

    # Path and line uniquely identify a candidate. Materialize only the visible snippets.
    ranked.sort()
    returned = []
    for _, negative_score, path, line, exact in ranked[:MAX_RESULTS]:
        value = candidates[path, line]
        relations = sorted(value["relations"])[:MAX_RELATIONS_PER_RESULT]
        source_line = lines_by_path[path][line - 1]
        offset = _snippet_offset(source_line, terms, exact)
        returned.append({
            "path": path, "oid": index.entries[path].oid, "start_line": line, "end_line": line,
            "snippet": _safe_line(source_line[offset:offset + MAX_SNIPPET_CHARS]),
            "snippet_start_column": offset + 1,
            "snippet_truncated": len(source_line) > MAX_SNIPPET_CHARS,
            "exact_match": exact is not None,
            "score": -negative_score,
            "signals": {"lexical": value["lexical"], "structural": len(value["relations"])},
            "relations": [{"kind": "calls", "source_path": src, "source_line": src_line,
                           "target_path": dest, "target_line": dest_line}
                          for src, src_line, dest, dest_line in relations],
        })
    omitted_relations = relation_count - sum(len(row["relations"]) for row in returned)
    coverage = {
        "eligible_files": len(index.entries), "read_files": len(batch.files),
        "searchable_files": len(files), "withheld_files": withheld,
        "privacy_path": privacy_path, "path_limit": path_limit,
        "unread_files": len(index.entries) - path_limit - privacy_path - len(batch.files),
        "searchable_python": sum(path.casefold().endswith(".py") for path in files),
        "searchable_other": sum(not path.casefold().endswith(".py") for path in files),
        **parse_counts, "seeded_functions": len(seeded), "examined_calls": examined_calls,
        "unresolved_calls": unresolved, "relations": relation_count,
        "relations_limit_reached": relations_limited, "unexamined_functions": unexamined_functions,
        "omitted_relations": omitted_relations, "candidate_results": len(ranked),
        "returned_results": len(returned), "omitted_results": max(0, len(ranked) - MAX_RESULTS),
        "skipped": dict(sorted(batch.skipped.items())),
    }
    return {
        "mode": "offline_hybrid_search", "commit": index.commit,
        "scope": index.scope if _safe_path(index.scope) else "[caminho oculto]",
        "results": returned, "coverage": coverage,
        "limits": {"query_chars": MAX_QUERY_CHARS, "query_terms": MAX_QUERY_TERMS,
                   "path_chars": MAX_PATH_CHARS, "results": MAX_RESULTS, "snippet_chars": MAX_SNIPPET_CHARS,
                   "ast_nodes": MAX_AST_NODES, "relations": MAX_RELATIONS,
                   "relations_per_result": MAX_RELATIONS_PER_RESULT,
                   "files": snapshot.MAX_FILES, "file_bytes": snapshot.MAX_FILE_BYTES,
                   "total_bytes": snapshot.MAX_TOTAL_BYTES},
        "limitations": [
            "Fontes são limitadas ao inventário autorizado e aos blobs capturados do commit indicado.",
            "A análise estrutural considera chamadas diretas em funções Python de módulo e imports estáticos resolvidos de forma única.",
            "Resolução estática não prova execução; métodos, closures, imports dinâmicos e dependências externas não são modelados.",
            "O filtro de privacidade usa heurísticas e não garante a ausência de dados sensíveis.",
        ],
    }
