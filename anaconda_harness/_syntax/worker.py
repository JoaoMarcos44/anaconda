"""Run one request or a batch with isolated, optional parsers."""
from __future__ import annotations

import json
import sys

from .common import _SKIPPED, _covered, _line_starts, _unresolved_entries


def _dependency_parser(suffix):
    from tree_sitter import Language, Parser

    if suffix == ".go":
        from tree_sitter_go import language
        from .go import _go_dependency_rows, _go_unresolved
        return Parser(Language(language())), _go_dependency_rows, _go_unresolved
    if suffix == ".rs":
        from tree_sitter_rust import language
        from .rust import _rust_dependency_rows, _rust_unresolved
        return Parser(Language(language())), _rust_dependency_rows, _rust_unresolved
    from tree_sitter_typescript import language_tsx, language_typescript
    from .typescript import _ts_dependency_rows, _ts_unresolved
    grammar = language_tsx() if suffix == ".tsx" else language_typescript()
    return Parser(Language(grammar)), (lambda _, *args: _ts_dependency_rows(*args)), _ts_unresolved


def _target_dependencies(source, suffix, root, starts, symbol, members, kinds):
    rows, unresolved = kinds
    selected = set() if root.has_error else rows(source, root, symbol, starts, frozenset(members))
    if not selected:
        return {"rows": [], "unresolved": []}
    nodes = list(_covered(root, selected, starts, _SKIPPED.get(suffix, {"import_statement"})))
    return {"rows": sorted(selected), "unresolved": _unresolved_entries(unresolved(nodes, root))}


def _dependencies(source, suffix, symbol, members=()):
    """Closure rows plus names it uses but the file does not define, as `[name, kind, origin]`."""
    parser, rows, unresolved = _dependency_parser(suffix)
    root, starts = parser.parse(source).root_node, _line_starts(source)
    return _target_dependencies(source, suffix, root, starts, symbol, members, (rows, unresolved))


def _optional_dependencies(source, suffix, symbol):
    """What `--deps-batch` would answer for the same target, or None when only that part fails."""
    try:
        return _dependencies(source, suffix, symbol)
    except (ValueError, RecursionError):
        return None


_EMPTY_DEPENDENCIES = {"rows": [], "unresolved": []}


def _dependency_group(suffix, source, targets):
    """Parse one source once and resolve each `[name, members]` target in it."""
    try:
        parser, rows, unresolved = _dependency_parser(suffix)
        root, starts = parser.parse(source).root_node, _line_starts(source)
    except (ValueError, RecursionError):
        return [_EMPTY_DEPENDENCIES] * len(targets)
    results = []
    for name, members in targets:
        try:
            results.append(_target_dependencies(source, suffix, root, starts, name.encode("utf-8"),
                                                [member.encode("utf-8") for member in members], (rows, unresolved)))
        except (ValueError, RecursionError):
            results.append(_EMPTY_DEPENDENCIES)
    return results


def _dependency_batch(groups):
    return [_dependency_group(suffix, source.encode("utf-8"), targets) for suffix, source, targets in groups]


def _check_insertions(suffix, source, names):
    if suffix == ".java":
        from tree_sitter import Language, Parser
        from tree_sitter_java import language
        parser = Parser(Language(language()))
    else:
        parser, _, _ = _dependency_parser(suffix)
    root = parser.parse(source.encode()).root_node
    if suffix in {".ts", ".tsx"}:
        from .typescript import check_insertions
        return check_insertions(root, names)
    from .insertions import check_insertions
    return check_insertions(root, suffix, names)


def main():
    if sys.argv[1] == "--check-insertions":
        sys.path.append(sys.argv[2])
        suffix, source, names = json.loads(sys.stdin.buffer.read())
        print(_check_insertions(suffix, source, names))
    elif sys.argv[1] == "--outline":
        from .outline import outline
        sys.path.extend(sys.argv[2:])
        groups = json.loads(sys.stdin.buffer.read())
        print(json.dumps([outline(suffix, text.encode("utf-8"), detailed=True) for suffix, text in groups],
                         separators=(",", ":")))
    elif sys.argv[1] == "--deps-batch":
        sys.path.extend(sys.argv[2:])
        print(json.dumps(_dependency_batch(json.loads(sys.stdin.buffer.read())), separators=(",", ":")))
    else:
        suffix, symbol, parser_path, *mode = sys.argv[1:]
        paired = mode[-1:] == ["--with-deps"]
        mode = mode[:-1] if paired else mode
        sys.path.append(parser_path)
        data, name = sys.stdin.buffer.read(), symbol.encode("utf-8")
        if mode == ["--deps"]:
            rows = _dependencies(data, suffix, name)
        elif suffix == ".go":
            from .go import _selected_go_lines
            rows = _selected_go_lines(data, name)
        elif suffix == ".rs":
            from .rust import _selected_rust_lines
            rows = _selected_rust_lines(data, name)
        else:
            from .typescript import _selected_lines
            rows = _selected_lines(data, name, suffix == ".tsx", relevant=mode == ["--relevant"])
        if paired:
            rows = [rows, _optional_dependencies(data, suffix, name)]
        print(json.dumps(rows, separators=(",", ":")))
