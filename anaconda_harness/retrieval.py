"""Bounded lexical and static Python-call retrieval over an authorized inventory."""
from __future__ import annotations

import ast
import keyword
import re
import unicodedata
from bisect import bisect_right
from collections import defaultdict

from . import snapshot
from .architecture import _aliases, _module
from .privacy import display_path, privacy_flags
from .python_calls import _CallScope, _ImportIndex
from .python_flow import _FUNCTION, _SCOPE, _function_body_nodes, _function_calls
from .reader import LookupCache, _safe_line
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
    imports = _ImportIndex(targets, definitions, trees.get)
    bindings = {path: imports.bindings(path, tree) for path, tree in trees.items()}
    return functions, definitions, bindings, imports, counts


def _scope_start(node):
    """Include decorators in the scope of the declaration they introduce."""
    decorators = getattr(node, "decorator_list", ())
    return decorators[0].lineno if decorators else node.lineno


def _text_candidates(lines_by_path, functions, terms):
    """Seed the ordinary hybrid search with lexical hits, excluding hits inside nested scopes."""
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
        starts = [_scope_start(node) for node in nodes]
        nested = {}
        for number in numbers:
            position = bisect_right(starts, number) - 1
            if position < 0:
                continue
            function = nodes[position]
            if number > (function.end_lineno or function.lineno):
                continue
            if position not in nested:
                spans = sorted((_scope_start(item), item.end_lineno or item.lineno)
                               for item in _function_body_nodes(function)
                               if isinstance(item, _SCOPE))
                nested[position] = ([start for start, _ in spans], spans)
            nested_starts, spans = nested[position]
            nested_position = bisect_right(nested_starts, number) - 1
            if nested_position < 0 or number > spans[nested_position][1]:
                seeded.add((path, function.lineno, function.name))
    return candidates, seeded


def _named_callers(query, seeded, bindings):
    """Only a single function name can prioritize destinations in an ordinary text search."""
    name = query.strip().removesuffix("()")
    if not name.isidentifier():
        return set()
    wanted = unicodedata.normalize("NFKC", name).casefold()
    return {
        (path, line, fn) for path, line, fn in seeded
        if fn.casefold() == wanted and bindings[path].names.get(fn) == ("definition", path, fn)
    }


def _ordered(items, preferred):
    """Retain path and line order within each group before any display or work limit."""
    if not preferred:
        return sorted(items)
    return sorted(items, key=lambda item: (item not in preferred, item))


def _selector(query: str) -> tuple[str | None, str, bool]:
    """Recognize explicit call queries while leaving ordinary text searches intact."""
    token, colon, expression = query.strip().partition(":")
    direction = token.casefold()
    if not colon or direction not in {"calls", "callers"}:
        return None, query, False
    expression = expression.strip()
    prefix = expression.endswith("*")
    name = expression[:-1] if prefix else expression.removesuffix("()")
    if not name.isidentifier() or (not prefix and keyword.iskeyword(name)):
        raise ValueError("Use a Python function name or a prefix followed by *.")
    return direction, unicodedata.normalize("NFKC", name), prefix


def _call_span(line: str, hit: tuple[int, int] | None) -> tuple[int, int] | None:
    """AST columns count UTF-8 bytes. Only convert for a visible, truncated call site."""
    if not hit or len(line) <= MAX_SNIPPET_CHARS:
        return None
    start, end = hit
    # parse_source strips the BOM on the first line. physical_lines retains it for display.
    prefix = int(line.startswith("\ufeff"))
    raw = line[prefix:].encode("utf-8")
    return prefix + len(raw[:start].decode("utf-8")), prefix + len(raw[:end].decode("utf-8"))


def _search_bindings(index, files, cache):
    if cache is None:
        return _parsed_python(files, index.scope)
    key = index.repo, index.commit, index.scope, MAX_AST_NODES, tuple((p, index.entries[p]) for p in files)
    if cache.analysis is not None and cache.analysis[0] == key:
        cache.search_hits += 1
        return cache.analysis[1]
    parsed = _parsed_python(files, index.scope)
    cache.search_paths = frozenset(files)
    cache.analysis = key, parsed
    return parsed


def search_index(index: snapshot.Inventory, query: str, *, cache: LookupCache | None = None) -> dict:
    """Search an already-authorized HEAD inventory without executing source code.

    The caller is responsible for authorization and policy filtering when creating
    the inventory. Files with sensitive paths or privacy flags are withheld.
    """
    if (not isinstance(query, str) or not query.strip() or len(query) > MAX_QUERY_CHARS
            or any(unicodedata.category(char) in {"Cc", "Cf"} for char in query)):
        raise ValueError("Consulta inválida ou longa demais.")
    direction, query, prefix = _selector(query)
    terms = _tokens(query)
    if (not direction and not terms) or len(terms) > MAX_QUERY_TERMS:
        raise ValueError("Consulta sem termos válidos ou com termos demais.")

    sized_paths = [path for path in index.entries if len(path) <= MAX_PATH_CHARS]
    path_limit = len(index.entries) - len(sized_paths)
    paths = sorted(path for path in sized_paths if _safe_path(path))
    privacy_path = len(sized_paths) - len(paths)
    batch = snapshot.read_inventory(index, paths, cache=cache.blobs if cache is not None else None)
    files = {}
    withheld = 0
    for path, text in sorted(batch.files.items()):
        if privacy_flags({path: text}):
            withheld += 1
        else:
            files[path] = text
        if cache is not None:
            cache.keep(index, path, files.get(path))

    functions, definitions, bindings, imports, parse_counts = _search_bindings(index, files, cache)
    lines_by_path = {path: physical_lines(text) for path, text in files.items()}
    incoming = direction == "callers"
    if direction:
        # The opposite end of a relation need not spell the query, especially for aliases.
        stable = {(p, n) for p, n in definitions if bindings[p].names.get(n) == ("definition", p, n)}
        matched = {(p, n) for p, n in stable if (n.startswith(query) if prefix else n == query)}
        sources = stable if incoming and matched else matched
        seeded = {(p, definitions[p, n].lineno, n) for p, n in sources}
        candidates = {}
    else:
        candidates, seeded = _text_candidates(lines_by_path, functions, terms)

    named = _named_callers(query, seeded, bindings) if not direction else set()
    unresolved = unrelated = 0
    examined_calls = 0
    relation_count = 0
    relations_limited = False
    unexamined_functions = 0
    for source, lineno, name in _ordered(seeded, named):
        if relation_count >= MAX_RELATIONS:
            unexamined_functions += 1
            relations_limited = True
            continue
        node = definitions.get((source, name))
        if node is None or node.lineno != lineno:
            continue
        priority = (source, lineno, name) in named
        scope = _CallScope(bindings[source], source, node, imports)
        for item, local in _function_calls(node, scope):
            if relation_count >= MAX_RELATIONS:
                relations_limited = True
                break
            examined_calls += 1
            target = scope.function_target(item, local)
            if target and bindings[target[0]].names.get(target[1]) != ("definition", *target):
                target = None
            definition = definitions.get(target) if target else None
            if definition is None:
                unresolved += 1
                continue
            if incoming and target not in matched:
                unrelated += 1
                continue
            dest = (target[0], definition.lineno)
            key = (source, item.lineno) if incoming else dest
            row = candidates.setdefault(key, {"lexical": 0, "relations": set()})
            if incoming and "span" not in row:
                end = item.func.end_col_offset if item.func.end_lineno == item.lineno else item.col_offset
                row["span"] = item.col_offset, end
            relation = (source, item.lineno, *dest)
            if relation not in row["relations"]:
                row["relations"].add(relation)
                if priority:
                    row.setdefault("named", set()).add(relation)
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
        # Whole lexical hits still lead. A direct call from the requested function
        # is stronger evidence than a partial name such as checkout_preview.
        tier = 0 if exact else 1 if value.get("named") else 2
        ranked.append((tier, -score, path, line, exact))

    # Path and line uniquely identify a candidate. Materialize only the visible snippets.
    ranked.sort()
    returned = []
    for tier, negative_score, path, line, exact in ranked[:MAX_RESULTS]:
        value = candidates[path, line]
        relations = _ordered(value["relations"], value.get("named"))[:MAX_RELATIONS_PER_RESULT]
        source_line = lines_by_path[path][line - 1]
        offset = _snippet_offset(source_line, terms, exact or _call_span(source_line, value.get("span")))
        returned.append({
            "path": path, "oid": index.entries[path].oid, "start_line": line, "end_line": line,
            "snippet": _safe_line(source_line[offset:offset + MAX_SNIPPET_CHARS]),
            "snippet_start_column": offset + 1,
            "snippet_truncated": len(source_line) > MAX_SNIPPET_CHARS,
            "exact_match": exact is not None,
            **({"called_by_match": True} if tier == 1 else {}),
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
    if direction:
        coverage.update(matched_functions=len(matched), unrelated_calls=unrelated)
    return {
        "mode": "offline_hybrid_search", "commit": index.commit,
        **({"direction": direction} if direction else {}),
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


def search_locations(report: dict) -> dict:
    """Encode the ordered, already filtered hits and visible edges without copying source text."""
    paths = {}
    direction = report.get("direction", "text")
    incoming = direction == "callers"

    def point(path, line):
        return [paths.setdefault(path, len(paths)), line]

    results = []
    for hit in report["results"]:
        row = {"at": point(hit["path"], hit["start_line"])}
        for signal in ("exact_match", "called_by_match"):
            if hit.get(signal):
                row[signal] = True
        if hit["relations"]:
            # Incoming results are call sites. Other results are destinations.
            if incoming:
                row["calls"] = [point(edge["target_path"], edge["target_line"]) for edge in hit["relations"]]
            else:
                row["callers"] = [point(edge["source_path"], edge["source_line"]) for edge in hit["relations"]]
        results.append(row)
    return {
        "view": "anaconda-search-locations-v1", "commit": report["commit"], "scope": report["scope"],
        "direction": direction, "paths": list(paths), "results": results,
        "coverage": report["coverage"], "limits": report["limits"],
    }
