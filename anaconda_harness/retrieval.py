"""Bounded text, declarations, import references and Python calls over an authorized inventory."""
from __future__ import annotations

import ast
import unicodedata
from bisect import bisect_right
from collections import Counter, defaultdict
from dataclasses import replace
from operator import itemgetter
from typing import NotRequired, TypedDict

from . import lazy_re as re
from . import forensics, name_definitions, name_imports, python_callers, scope_lookup, snapshot, text_search
from ._syntax.outline import supports_definitions, supports_imports
from .architecture import _aliases, _module
from .commands import MAX_QUERY_CHARS, search_selector
from .languages import SCRIPT_SUFFIXES, language_rounds
from .privacy import display_path, privacy_flags
from .python_calls import _CallScope, _ImportIndex
from .python_flow import _FUNCTION, _SCOPE, _function_body_nodes, _function_calls
from .reader import LookupCache, _safe_line
from .review_order import is_test
from .slicing import parse_source, physical_lines

MAX_QUERY_TERMS = 32
MAX_PATH_CHARS = 4_096
MAX_RESULTS = 20
MAX_SNIPPET_CHARS = 240
MAX_AST_NODES = 20_000
MAX_LARGE_AST_NODES = 100_000
MAX_LARGE_FILES = 4
MAX_RELATIONS = 2_048
MAX_RELATIONS_PER_RESULT = 16

_WORDS = re.compile(r"[^\W_]+(?:_[^\W_]+)*", re.UNICODE)
_IDENTIFIER = re.compile(r"\w+")


def _components(word: str):
    """Parts of a compound name, including case transitions next to accented letters."""
    start = 0
    for i, char in enumerate(word):
        if char == "_":
            yield start, i
            start = i + 1
        elif i and char.isupper() and (word[i - 1].islower() or word[i - 1].isdecimal()):
            yield start, i
            start = i
    if start:
        yield start, len(word)


def _tokens(text: str) -> set[str]:
    result = set()
    for match in _WORDS.finditer(unicodedata.normalize("NFC", text)):
        word = match.group()
        result.add(word.casefold())
        for start, end in _components(word):
            result.add(word[start:end].casefold())
    return result


def _first_span(line: str, terms: set[str]) -> tuple[int, int] | None:
    """Locate a whole word or a component without offsets into case-folded text."""
    for match in _WORDS.finditer(line):
        word = match.group()
        if word.casefold() in terms:
            return match.span()
        for start, end in _components(word):
            if word[start:end].casefold() in terms:
                return match.start() + start, match.start() + end
    return None


def _source_span(line: str, normalized: str, span: tuple[int, int]) -> tuple[int, int]:
    """Map NFC columns back to the source, which can mix composed and decomposed letters."""
    start, end = (len(unicodedata.normalize("NFD", normalized[:n])) for n in span)
    units = left = right = 0
    while units < end:
        if units <= start:
            left = right
        units += len(unicodedata.normalize("NFD", line[right]))
        right += 1
    return left, right


def _snippet_offset(line: str, terms: set[str], exact: tuple[int, int] | None, call: tuple[int, int] | None) -> int:
    if len(line) <= MAX_SNIPPET_CHARS:
        return 0
    span = call  # AST columns already refer to the original source.
    if span is None:
        normalized = unicodedata.normalize("NFC", line)
        span = exact or _first_span(normalized, terms)
        if span and normalized != line:
            span = _source_span(line, normalized, span)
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


def _search_inventory(index):
    """Apply path and batch restrictions before any reader can request a blob, including whole-scope fallbacks."""
    long = {path for path in index.entries if len(path) > MAX_PATH_CHARS}
    hidden = {path for path in index.entries if path not in long and not _safe_path(path)}
    large = {} if index.source_batch is not None else {
        path: entry for path, entry in index.oversized.items()
        if path in index.size_limits and len(path) <= MAX_PATH_CHARS and _safe_path(path)
    }
    if long or hidden or len(large) != len(index.oversized):
        entries = {p: entry for p, entry in index.entries.items() if p not in long and p not in hidden}
        index = replace(index, entries=entries, oversized=large, size_limits={p: index.size_limits[p] for p in large})
    return index, long, hidden


def _selection(index):
    return {**({"language_filter": list(index.language_filter)} if index.language_filter else {}),
            **({"source_batch": index.source_batch} if index.source_batch is not None else {})}


def _python_trees(files):
    trees = {}
    counts = {"python_parsed": 0, "python_syntax_errors": 0, "python_ast_limit": 0}
    # A file above the capture limit has its own allowance, so it does not take the one of the others.
    allowances = {False: MAX_AST_NODES, True: MAX_LARGE_AST_NODES}
    for path, text in files.items():
        large = len(text) > snapshot.MAX_FILE_BYTES
        remaining = allowances[large]
        if not path.casefold().endswith(".py"):
            continue
        if remaining <= 0:
            counts["python_ast_limit"] += 1
            continue
        try:
            tree = parse_source(text)
        except (SyntaxError, ValueError, RecursionError, MemoryError):
            counts["python_syntax_errors"] += 1
            continue
        used = 0
        for _ in ast.walk(tree):
            used += 1
            if used > remaining:
                break
        if used > remaining:
            counts["python_ast_limit"] += 1
            allowances[large] = 0
            continue
        allowances[large] -= used
        trees[path] = tree
        counts["python_parsed"] += 1
    return trees, counts


def _python_references(files, _scope, _module_paths):
    trees, counts = _python_trees(files)
    return {path: forensics.python_outline(tree) for path, tree in trees.items()}, counts


def _parsed_python(files, scope, module_paths):
    trees, counts = _python_trees(files)
    functions, definitions = {}, {}
    for path, tree in trees.items():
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
    # A competing module need not spell the query or fit in this capture.
    for path in module_paths:
        for alias in _aliases(_module(path), scope_directory):
            targets[alias].add(path)
    imports = _ImportIndex(targets, definitions, trees.get)
    bindings = {path: imports.bindings(path, tree) for path, tree in trees.items()}
    return functions, definitions, bindings, imports, counts, trees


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
        has_functions = bool(functions.get(path))
        found = False
        previous, line_score = None, 0
        for number, line in enumerate(lines, 1):
            if line != previous:
                line_score = len(terms & _tokens(line))
                previous = line
            if line_score:
                candidates[path, number] = 4 * line_score + path_score
                if has_functions:
                    seed_lines[path].append(number)
                found = True
        if not found and path_score and lines:
            candidates[path, 1] = path_score
            if has_functions:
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


def _call_span(line: str, hit: tuple[int, int] | None) -> tuple[int, int] | None:
    """AST columns count UTF-8 bytes. Only convert for a visible, truncated call site."""
    if not hit or len(line) <= MAX_SNIPPET_CHARS:
        return None
    start, end = hit
    # parse_source strips the BOM on the first line. physical_lines retains it for display.
    prefix = int(line.startswith("\ufeff"))
    raw = line[prefix:].encode("utf-8")
    return prefix + len(raw[:start].decode("utf-8")), prefix + len(raw[:end].decode("utf-8"))


def _query_names(query):
    """`Conta::total` is one name, whose class has to be in the same file. Other queries are separate words."""
    owner, separator, member = query.partition("::")
    return [f"{owner}.{member}"] if separator and _IDENTIFIER.fullmatch(member) else _IDENTIFIER.findall(query)


def _entry(index, path):
    return index.entries.get(path) or index.oversized[path]


def _large_files(index, query, requested_path):
    """The files above the capture limit that write the query, declarations first, or the one chosen as the scope."""
    if index.source_batch is not None:
        return {}
    if index.scope in index.oversized:
        return scope_lookup.oversized_texts(index, path=index.scope)
    words = _query_names(query)
    texts = {path: text for path, text in scope_lookup.oversized_texts(index, words).items() if requested_path in (None, path)}
    ordered = sorted(texts, key=lambda path: (not scope_lookup.declares(path, texts[path], words), path))
    return {path: texts[path] for path in ordered[:MAX_LARGE_FILES]}


def _search_python(index, files, cache, analyze):
    module_paths = (frozenset(p for p in index.resolution_paths if p.casefold().endswith(".py"))
                    if analyze is _parsed_python else ())
    if cache is None:
        return analyze(files, index.scope, module_paths)
    key = (analyze, index.repo, index.commit, index.scope, MAX_AST_NODES, module_paths,
           tuple((p, _entry(index, p)) for p in files))
    if cache.analysis is not None and cache.analysis[0] == key:
        cache.search_hits += 1
        return cache.analysis[1]
    parsed = analyze(files, index.scope, module_paths)
    cache.search_paths = frozenset(files)
    cache.analysis = key, parsed
    return parsed


def _source_locations(index, files, query, prefix, requested_path, cache, *, python_refs=None, trees=None):
    """Match declarations or literal module operands only in privacy-cleared sources."""
    modules = python_refs is not None
    eligible = {p: text for p, text in files.items() if (requested_path is None or p == requested_path)
                and (modules or not p.casefold().endswith(".py"))}
    sources = {p: text for p, text in eligible.items() if not p.casefold().endswith(".py")
               and (not modules or supports_imports(p, text))}
    keys = {p: (index.repo, index.commit, p, _entry(index, p)) for p in sources}
    previous = cache.declarations if cache is not None else {}
    outlines = {p: previous[key] for p, key in keys.items() if key in previous}
    missing = {p: text for p, text in sources.items() if p not in outlines}
    if missing:
        for path, info in forensics.outlines(missing, index.repo).items():
            if info["mode"] in {"tree_sitter", "python_ast"}:
                outlines[path] = info
    if cache is not None:
        # One cleared batch at most. A missing parser or failed parse can be retried.
        cache.declarations = {keys[p]: info for p, info in outlines.items()}
    if modules:
        outlines.update({p: info for p, info in python_refs.items() if p in eligible})
    elif trees:
        for path, tree in trees.items():
            if requested_path is None or path == requested_path:
                outlines[path] = {"spans": [s for s in forensics.python_outline(tree)["spans"]
                                             if s["kind"] in {"method", "class"}]}
    locations, methods = defaultdict(list), set()
    qualified = not modules and "::" in query
    missing_key = "import_files_unavailable" if modules else "definition_files_unavailable"
    gaps = {missing_key: Counter(eligible.keys() - outlines.keys())}
    if qualified:
        member = query.partition("::")[2]
        gaps["methods_without_owner"] = ownerless = Counter()
    for path, info in outlines.items():
        for span in info.get("imports" if modules else "spans", ()):
            name = span["module" if modules else "name"]
            if qualified:
                if not span.get("owner"):
                    if span["kind"] == "method" and (name.startswith(member) if prefix else name == member):
                        ownerless[path] += 1
                    continue
                name = span["owner"] + "::" + name
            elif not modules and path.casefold().endswith(".py") and span["kind"] == "method":
                # Preserve unqualified Python function lookup for calls: and callers:. The hint names the methods.
                if span.get("owner") and (name.startswith(query) if prefix else name == query):
                    methods.add(f"{span['owner']}::{name}")
                continue
            if (name.startswith(query) if prefix else name == query):
                line = span.get("name_line", span["line"])
                if not modules and "name_line" not in span and path in files:
                    line = _name_line(files[path], line, span["name"])
                locations[path, line].append(name if modules else span["kind"])
    if methods:
        gaps["qualified_methods"] = sorted(methods)[:MAX_RESULTS]
    return locations, gaps


def _name_line(source, line, name):
    """The line with the name. A C function often has its type on the line above."""
    lines = physical_lines(source)
    return next((n for n in range(line, min(line + 6, len(lines) + 1)) if name in lines[n - 1]), line)


def _gap_counts(gaps):
    return {key: sum(value.values()) if isinstance(value, Counter) else value for key, value in gaps.items()}


def _whole_scope_definitions(index, files, captured, query, prefix, requested_path, locations, gaps):
    """Add the declarations that the grammars did not see to `locations`: outside the capture or without a grammar."""
    if index.source_batch is not None:
        return None
    found = name_definitions.find(index, query, prefix=prefix, path=requested_path)
    answered = {path for path, _ in locations}
    for (path, line), kinds in found.locations.items():
        # Python files of the capture were parsed already. A file that was withheld there stays out.
        if path not in captured or path in files and path not in answered and not path.casefold().endswith(".py"):
            locations[path, line] += kinds
            files[path] = found.texts[path]
            gaps.get("methods_without_owner", Counter()).pop(path, None)
    if found.complete:  # The grammars are optional, and this reader answers for its languages without them.
        missing = gaps["definition_files_unavailable"]
        for path in [path for path in missing if name_definitions.understood(path)]:
            del missing[path]
    return found


def _whole_scope_imports(index, files, captured, query, prefix, requested_path, locations, gaps):
    """Add the imports outside the capture, in files without a grammar and in `require("module")` to `locations`."""
    if index.source_batch is not None:
        return None
    missing = gaps["import_files_unavailable"]
    found = name_imports.find(index, query, prefix=prefix, path=requested_path, skip=captured)
    for path in [path for path in files if requested_path in (None, path) and not path.casefold().endswith(".py")]:
        if name_imports.understood(path) and (path in missing or path.casefold().endswith(SCRIPT_SUFFIXES)):
            missing.pop(path, None)
            found.references.extend((path, line, module) for line, module in name_imports.references(path, files[path]) or ()
                                    if (module.startswith(query) if prefix else module == query) and module not in locations.get((path, line), ()))
    for path, line, module in found.references:
        locations[path, line].append(module)
        files.setdefault(path, found.texts.get(path))
    return found


def _whole_scope_text(index, captured, terms, candidates, lines_by_path):
    """Add the lines with the terms in the files outside the capture. Their functions are not analyzed."""
    if index.source_batch is not None:
        return None
    found = text_search.find(index, terms, _tokens, skip=captured)
    candidates.update(found.scores)
    lines_by_path.update(found.lines)
    return found


def _whole_scope_callers(index, paths, query, prefix, requested_path, *, outgoing=False):
    """The callers, or the calls of a function, in every Python file of the scope, or None to use one bounded capture."""
    large = [path for path, entry in index.oversized.items() if entry.size <= scope_lookup.MAX_EXCERPT_FILE_BYTES]
    search = python_callers.outgoing if outgoing else python_callers.find
    return search(index, paths, large, query, prefix=prefix, path=requested_path)


_UNRELATED = 0
_PATH_OF = itemgetter(5)  # of a ranked result
_DECLARATION = re.compile(r"[ \t]*(?:(?:export|default|public|private|protected|internal|static|final|abstract|async|override|virtual|open|suspend|inline|unsafe|extern|const|"
                          r"pub(?:\([^()]*\))?|partial|sealed|data|readonly|declare|#\[[^\]]*\]|@[\w.]+(?:\([^()]*\))?)[ \t]+)*"
                          r"(?:def|class|func|function\*?|fn|fun|struct|interface|enum|trait|type|record|object|module|protocol|namespace|macro_rules!|#[ \t]*define)[ \t]+"
                          r"(?:\([^()]*\)[ \t]*|<[^<>]*>[ \t]*|[\w$]+[.:]+)?([A-Za-z_$][\w$]*)")


def _declares(line, name):
    """Whether a line declares the name after a word such as `def`, `func` or `class`, or is a method or a C function with that name."""
    if len(line) > MAX_SNIPPET_CHARS * 4:
        return False
    if match := _DECLARATION.match(line):
        return match[1] == name
    head, opened, rest = line.partition("(")
    words = head.split()
    # `public static Total of(int value) {` and `int total(int value)`: a type before the name, and a body or nothing after it.
    return bool(opened and len(words) > 1 and words[-1].lstrip("*&") == name and not re.search(r"[=.;:\"'?+\-/|!]|\b(?:return|new|throw|else|await|yield|case|in|not|and|or|if|while|for)\b", head)
                and re.search(r"\)[^;()]*\{?[ \t]*$|,[ \t]*$|\([ \t]*$", line) and not line.rstrip().endswith(";") and rest is not None)


def _caller_bodies(calls):
    """(path, priority, links) for each body that writes the name. A link is (call, target, target line)."""
    definitions = calls.sources.definitions

    def links(resolver, spelled):
        for call, target in resolver.calls():
            if target in calls.matched:
                yield call, target, definitions[target].lineno
            else:
                yield call, None, None if target is None and calls.writes(call, spelled) else _UNRELATED

    for path, spelled, resolver in calls.bodies():
        yield path, False, links(resolver, spelled)


def _function_bodies(ordered, named, definitions, bindings, imports):
    """The same for module functions chosen by name, inside one capture."""
    def links(source, lineno, name):
        node = definitions.get((source, name))
        if node is None or node.lineno != lineno:
            return
        scope = _CallScope(bindings[source], source, node, imports)
        for call, local in _function_calls(node, scope):
            target = scope.function_target(call, local)
            if target and (target[0] not in bindings or bindings[target[0]].names.get(target[1]) != ("definition", *target)):
                target = None
            definition = definitions.get(target) if target else None
            yield call, target, None if definition is None else definition.lineno

    for row in ordered:
        yield row[0], row in named, links(*row)


class _SearchLinks(TypedDict):
    relations: set[tuple[str, int, str, int]]
    named: NotRequired[set[tuple[str, int, str, int]]]
    span: NotRequired[tuple[int, int]]


_METHOD_CALLERS = re.compile(r"\s*callers:\s*([^\W\d][\w$]*)(?:\.|::)([^\W\d][\w$]*)(?:\(\))?\s*", re.IGNORECASE)


def _method_callers(index, owner, name, path_limit, privacy_path):
    """`callers:Shop.close`: the proof of Python calls covers module functions, so a method answers by its name."""
    from . import name_uses  # lazy: it reads the definitions of every language
    uses = name_uses.find(index, name, owner=owner)
    count = len(index.entries)
    zeros = dict.fromkeys(("relations", "unresolved_calls", "matched_functions", "candidate_results", "returned_results"), 0)
    return {"mode": "offline_hybrid_search", "commit": index.commit, "direction": "callers",
            "scope": index.scope if _safe_path(index.scope) else "[caminho oculto]", "results": [],
            **({"uses": uses} if uses else {}),
            "coverage": {"eligible_files": count + path_limit + privacy_path, "read_files": count, "searchable_files": count,
                         "privacy_path": privacy_path, "path_limit": path_limit, "withheld_files": 0,
                         "skipped": dict(sorted(index.skipped.items())), **zeros, **_selection(index)},
            "limits": {"query_chars": MAX_QUERY_CHARS, "results": name_uses.MAX_ROWS},
            "limitations": ["Os usos de um método são achados pelo nome, sem prova do tipo do objeto."]}


def _name_match(text, word, typed, compound):
    """Exact span, declaration and compound hit depend on the spelling alone."""
    if not text:
        return None, False, False
    text = unicodedata.normalize("NFC", text)
    matches = _IDENTIFIER.finditer(text)
    if word:
        for match in matches:
            if match.group().casefold() == word:
                return match.span(), _declares(text, typed), False
        return None, False, False
    return None, False, any(m.group().casefold() in compound for m in matches)


def _rank_candidates(candidates, links_by_line, lines_by_path, query, direction, prefix, position):
    words = _IDENTIFIER.findall(query)
    typed = words[0] if len(words) == 1 and not direction else ""
    word = typed.casefold()
    # In a large scope code comes before tests. A complete compound name still comes before its parts.
    later, compound = {}, set()
    if position and not direction:
        later = {path: (is_test(path), position.get(path, len(position))) for path in lines_by_path}
        if not word:
            compound = {name.casefold() for name in words if len(_tokens(name)) > 1}

    ranked = []
    previous = None
    exact, declares, names_it = None, False, False
    direct = direction in {"defs", "imports"} and not prefix
    for key, lexical in candidates.items():
        path, line = key
        # Repeated lines share their spelling, never their score, location or calls.
        text = lines_by_path[path][line - 1] if lexical and (word or compound) else None
        if text != previous:
            exact, declares, names_it = _name_match(text, word, typed, compound)
            previous = text

        links = links_by_line.get(key)
        score = lexical + (2 if links else 0)
        # Whole lexical hits lead, followed by direct calls from the requested function, then partial names.
        if exact or direct:
            tier = 0
        elif names_it or links and links.get("named"):
            tier = 1
        else:
            tier = 2
        test, order = later.get(path, (False, 0))
        ranked.append((tier, test, not declares, -score, order, path, line, exact))
    ranked.sort()
    return ranked


def search_index(index: snapshot.Inventory, query: str, *, cache: LookupCache | None = None, page: int = 1) -> dict:
    """Search an already-authorized HEAD inventory without executing source code. Each page has `MAX_RESULTS` results.

    The caller is responsible for authorization and policy filtering when creating
    the inventory. Files with sensitive paths or privacy flags are withheld.
    """
    if (not isinstance(query, str) or not query.strip() or len(query) > MAX_QUERY_CHARS
            or any(unicodedata.category(char) in {"Cc", "Cf"} for char in query)):
        raise ValueError("Consulta inválida ou longa demais.")
    index, long, hidden = _search_inventory(index)
    path_limit, privacy_path = len(long), len(hidden)
    if method := _METHOD_CALLERS.fullmatch(query):
        return _method_callers(index, *method.groups(), path_limit, privacy_path)
    direction, query, prefix, requested_path = search_selector(query.strip())
    if not direction:
        query = unicodedata.normalize("NFC", query)
        words = query.split()
        # Repeating one name still asks for that name and its direct callees.
        if len(words) > 1 and len({word.casefold() for word in words}) == 1:
            query = words[0]
    if requested_path is not None:
        if direction == "imports":
            valid_type = supports_imports(requested_path)
            error = "Use um caminho Git relativo de uma linguagem com busca de importações."
        elif direction == "defs":
            valid_type = supports_definitions(requested_path)
            error = "Use um caminho Git relativo de uma linguagem com busca de definições."
        else:
            valid_type = requested_path.casefold().endswith(".py")
            error = "Use um caminho Git relativo para o arquivo Python."
        try:
            canonical = snapshot._scope(requested_path)
        except ValueError:
            raise ValueError(error) from None
        if canonical != requested_path or not valid_type or not _safe_path(requested_path):
            raise ValueError(error)
    terms = _tokens(query)
    if (not direction and not terms) or len(terms) > MAX_QUERY_TERMS:
        raise ValueError("Consulta sem termos válidos ou com termos demais.")

    # Preserve this order in the AST budget and its cache key as well as the blob budget.
    paths = sorted(index.entries, key=lambda path: (path != requested_path, path))
    if direction in {"defs", "imports"}:
        rounds = language_rounds(paths)
        paths.sort(key=lambda path: (path != requested_path, direction == "imports" and not supports_imports(path),
                                     rounds[path]))
    incoming = direction == "callers"
    calls = whole = declared = None
    position = {}
    exceeded = scope_lookup.exceeds_capture(index, paths)
    if incoming and exceeded:
        calls = whole = _whole_scope_callers(index, paths, query, prefix, requested_path)
    elif direction == "calls" and exceeded:
        whole = _whole_scope_callers(index, paths, query, prefix, requested_path, outgoing=True)
    if whole is None:
        if exceeded:
            # One capture cannot hold the scope: read the files that write the query first, declarations ahead of uses.
            about = scope_lookup.ranked(index, paths, query, _query_names(query), relevant=0).files
            position = {path: n for n, path in enumerate(about)}
            paths.sort(key=lambda path: (path != requested_path, position.get(path, len(position))))
        batch = snapshot.read_inventory(index, paths, cache=cache.blobs if cache is not None else None)
        files = {}
        withheld = 0
        for path in paths:
            if path not in batch.files:
                continue
            text = batch.files[path]
            if privacy_flags({path: text}):
                withheld += 1
            else:
                files[path] = text
            if cache is not None:
                cache.keep(index, path, files.get(path))
        large = _large_files(index, query, requested_path)
        for path, text in large.items():
            if privacy_flags({path: text}):
                withheld += 1
            else:
                files[path] = text
    else:
        files, large, withheld = whole.sources.texts, whole.sources.large, len(whole.sources.withheld)
        matched, parse_counts = whole.matched, whole.sources.counts
    lines_by_path = {path: physical_lines(text) for path, text in files.items()}
    candidates: dict[tuple[str, int], int] = {}
    seeded: set[tuple[str, int, str]] = set()
    if whole is not None:
        view = whole.sources
        definitions, bindings, imports = view.definitions, view.bindings, view.imports
        seeded = set() if incoming else {(p, definitions[p, n].lineno, n) for p, n in matched}
    elif direction == "imports":
        python_refs, parse_counts = _search_python(index, files, cache, _python_references)
        locations, gaps = _source_locations(index, files, query, prefix, requested_path, cache,
                                            python_refs=python_refs)
        captured = batch.files.keys() | large.keys()
        declared = _whole_scope_imports(index, files, captured, query, prefix, requested_path, locations, gaps)
        withheld += len(declared.withheld) if declared else 0
        lines_by_path.update({path: physical_lines(files[path]) for path, _ in locations if path not in lines_by_path})
        candidates = dict.fromkeys(locations, 0)
    else:
        functions, definitions, bindings, imports, parse_counts, trees = _search_python(index, files, cache, _parsed_python)
    if whole is None and direction in {"defs", "calls", "callers"}:
        # The opposite end of a relation need not spell the query, especially for aliases.
        stable = {(p, n) for p, n in definitions if bindings[p].names.get(n) == ("definition", p, n)}
        matched = {(p, n) for p, n in stable
                   if (requested_path is None or p == requested_path)
                   and (n.startswith(query) if prefix else n == query)}
        if direction == "defs":
            locations, gaps = _source_locations(index, files, query, prefix, requested_path, cache, trees=trees)
            for p, n in matched:
                locations[p, definitions[p, n].lineno].append("function")
            declared = _whole_scope_definitions(index, files, batch.files.keys() | large.keys(), query, prefix, requested_path,
                                                locations, gaps)
            withheld += len(declared.withheld - batch.files.keys() - large.keys()) if declared else 0
            lines_by_path.update({path: physical_lines(files[path]) for path, _ in locations if path not in lines_by_path})
            candidates = dict.fromkeys(locations, 0)
        elif incoming:
            view = python_callers.Files(files, trees, definitions, bindings, imports)
            calls = python_callers.Callers.among(view, matched, query, prefix=prefix)
        else:
            seeded = {(p, definitions[p, n].lineno, n) for p, n in matched}
    elif not direction:
        candidates, seeded = _text_candidates(lines_by_path, functions, terms)
        # When one capture holds the scope, its binary files were read too. Only the larger files are left.
        cut = batch.skipped.keys() & {"file_limit", "total_size"}
        captured = (batch.files.keys() if cut else index.entries.keys()) | large.keys()
        declared = _whole_scope_text(index, captured, terms, candidates, lines_by_path)
        withheld += len(declared.withheld) if declared else 0

    if calls is not None:
        bodies = _caller_bodies(calls)
    elif direction == "imports":
        bodies = iter(())
    else:
        named = _named_callers(query, seeded, bindings) if not direction else set()
        bodies = _function_bodies(_ordered(seeded, named), named, definitions, bindings, imports)
    unresolved = unrelated = 0
    examined_calls = 0
    relation_count = 0
    # A dense search can have hundreds of thousands of lexical hits. Only linked lines need sets.
    links_by_line: dict[tuple[str, int], _SearchLinks] = {}
    relations_limited = False
    functions_found = unexamined_functions = 0
    for source, priority, links in bodies:
        functions_found += 1
        if relation_count >= MAX_RELATIONS:
            unexamined_functions += 1
            relations_limited = True
            continue
        for item, target, target_line in links:
            if relation_count >= MAX_RELATIONS:
                relations_limited = True
                break
            examined_calls += 1
            if target_line is None:
                unresolved += 1
                continue
            if target_line == _UNRELATED:
                unrelated += 1
                continue
            dest = (target[0], target_line)
            key = (source, item.lineno) if incoming else dest
            candidates.setdefault(key, 0)
            row = links_by_line.setdefault(key, {"relations": set()})
            if incoming and "span" not in row:
                end = item.func.end_col_offset if item.func.end_lineno == item.lineno else item.col_offset
                row["span"] = item.col_offset, end
            relation = (source, item.lineno, *dest)
            if relation not in row["relations"]:
                row["relations"].add(relation)
                if priority:
                    row.setdefault("named", set()).add(relation)
                relation_count += 1

    # Path and line uniquely identify a candidate. Materialize only the visible snippets.
    ranked = _rank_candidates(candidates, links_by_line, lines_by_path, query, direction, prefix, position)
    returned = []
    omitted_relations = relation_count
    first = text_search.spread(ranked, MAX_RESULTS, _PATH_OF) if position and not direction else ranked[:MAX_RESULTS]
    if page > 1 and first != ranked[:MAX_RESULTS]:
        taken = set(first)
        ranked = first + [item for item in ranked if item not in taken]
    before = (page - 1) * MAX_RESULTS
    shown = ranked[before:before + MAX_RESULTS] if page > 1 else first
    for tier, _, uses, negative_score, _, path, line, exact in shown:
        value = links_by_line.get((path, line), {"relations": set()})
        relations = _ordered(value["relations"], value.get("named"))[:MAX_RELATIONS_PER_RESULT]
        omitted_relations -= len(relations)
        source_line = lines_by_path[path][line - 1]
        offset = _snippet_offset(source_line, terms, exact, _call_span(source_line, value.get("span")))
        returned.append({
            "path": path, "oid": _entry(index, path).oid, "start_line": line, "end_line": line,
            **({"declaration_kinds": sorted(set(locations[path, line]))} if direction == "defs" else {}),
            **({"import_modules": sorted(set(locations[path, line]))} if direction == "imports" else {}),
            "snippet": _safe_line(source_line[offset:offset + MAX_SNIPPET_CHARS]),
            "snippet_start_column": offset + 1,
            "snippet_truncated": len(source_line) > MAX_SNIPPET_CHARS,
            "exact_match": tier == 0,
            **({"called_by_match": True} if tier == 1 else {}),
            **({} if uses else {"declares": True}),
            "score": -negative_score,
            "signals": {"lexical": candidates[path, line], "structural": len(value["relations"])},
            "relations": [{"kind": "calls", "source_path": src, "source_line": src_line,
                           "target_path": dest, "target_line": dest_line}
                          for src, src_line, dest, dest_line in relations],
        })
    whole_names = False
    if whole is None:
        skipped = dict(batch.skipped)
        # A caller search reads Python only, and every file of it.
        eligible, read = len(index.entries) + path_limit + privacy_path + len(large), len(batch.files) + len(large)
        unread = len(index.entries) - len(batch.files)
        if not direction and declared is not None:
            skipped = Counter(skipped) | declared.skipped  # a binary file of the capture was looked into again
        if not direction and declared is not None and not declared.complete:
            beyond = declared.read - index.entries.keys()
            eligible, read = eligible + len(beyond), read + len(declared.read) - sum(declared.skipped.values())
            unread -= len(declared.read) - len(beyond)
            whole_names = True
        reads = supports_imports if direction == "imports" else supports_definitions
        if declared is not None and declared.complete and not any(map(reads, declared.others - batch.files.keys())):
            # Every file that writes the name was read, whatever the limits of the capture.
            entries = name_definitions.readable(index)
            large = entries.keys() - index.entries.keys()
            skipped = {reason: n for reason, n in skipped.items() if reason not in {"file_limit", "total_size"}}
            eligible, unread = len(entries) + path_limit + privacy_path, 0
            read = len(entries) - (0 if direction else skipped.get("binary", 0) + skipped.get("encoding", 0))
            whole_names = True
    else:
        skipped = Counter(index.skipped) + Counter(whole.sources.skipped.values())
        path_limit, privacy_path = (sum(p.casefold().endswith(".py") for p in group) for group in (long, hidden))
        eligible = len(whole.sources.entries) + len(large) + path_limit + privacy_path
        read = len(whole.sources.entries) + len(large) - len(whole.sources.skipped)
        unread = 0
    if large:
        skipped["file_size"] -= len(large)
        if not skipped["file_size"]:
            del skipped["file_size"]
    coverage = {
        "eligible_files": eligible, "read_files": read,
        "searchable_files": len(files) if whole is None and not whole_names else read - withheld, "withheld_files": withheld,
        "privacy_path": privacy_path, "path_limit": path_limit, "unread_files": unread,
        "searchable_python": sum(path.casefold().endswith(".py") for path in files) if whole is None else read - withheld,
        "searchable_other": sum(not path.casefold().endswith(".py") for path in files),
        **parse_counts, "seeded_functions": functions_found, "examined_calls": examined_calls,
        "unresolved_calls": unresolved, "relations": relation_count,
        "relations_limit_reached": relations_limited, "unexamined_functions": unexamined_functions,
        "omitted_relations": omitted_relations, "candidate_results": len(ranked),
        "returned_results": len(returned), "omitted_results": max(0, len(ranked) - len(returned)),
        **({"results_before": min(before, len(ranked))} if page > 1 else {}),
        "skipped": dict(sorted(skipped.items())), **_selection(index),
    }
    if direction == "imports":
        coverage.update(matched_imports=sum(map(len, locations.values())), **_gap_counts(gaps))
    elif direction:
        coverage.update(matched_functions=len(matched), unrelated_calls=unrelated)
    elif declared is not None and any(path.casefold().endswith(".py") for path in declared.read):
        coverage["relation_files"] = sum(path.casefold().endswith(".py") for path in files)  # calls are checked in the capture
    if direction == "defs":
        coverage.update(matched_functions=sum(kind in {"function", "method"} for kinds in locations.values()
                                               for kind in kinds),
                        matched_declarations=sum(map(len, locations.values())), **_gap_counts(gaps))
        if declared is not None and declared.methods and not locations:
            coverage["qualified_methods"] = sorted(declared.methods.union(coverage.get("qualified_methods", ())))[:MAX_RESULTS]
    uses = None
    if incoming and not matched and not prefix and requested_path is None and index.source_batch is None:
        from . import name_uses  # lazy: it reads the definitions of every language
        uses = name_uses.find(index, query)
    more = {}
    if not direction and before + len(shown) < len(ranked):
        files_left, others = text_search.elsewhere(ranked[before:] if before else ranked, shown, _PATH_OF)
        more = {"more_results": {"files": files_left, "other_files": others}}
    return {
        "mode": "offline_hybrid_search", "commit": index.commit, **more,
        **({"uses": uses} if uses else {}),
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
            "A busca por importações identifica referências literais sem resolver destinos ou confirmar execução.",
            "As relações de chamada consideram funções Python de módulo e imports estáticos resolvidos de forma única.",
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
