"""Prepare bounded engineering hints from supplied source and an inventory."""
from __future__ import annotations

import ast
import io
import re
import tokenize
import unicodedata
from collections.abc import Iterable, Iterator

from . import architecture
from .privacy import display_path, privacy_flags
from .slicing import parse_source


MAX_PATHS = 8
MAX_SIGNATURE_BYTES = 8 * 1024
_TEST_TARGET = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_./-]*(?:::[A-Za-z0-9_\[\]-]+)*\Z")
_FUNCTION = (ast.FunctionDef, ast.AsyncFunctionDef)
_FLOW = (ast.If, ast.For, ast.AsyncFor, ast.While, ast.With, ast.AsyncWith,
         ast.Try, ast.TryStar, ast.ExceptHandler, ast.Match, ast.match_case)


def _safe_text(text: str, *, source: bool = False) -> bool:
    allowed = "\n\r\t" if source else ""
    return not any(char not in allowed and unicodedata.category(char) in {"Cc", "Cf", "Cs", "Zl", "Zp"}
                   for char in text)


def _safe_path(path: str) -> bool:
    return _safe_text(path) and display_path(path) == path


def is_test_path(path: str) -> bool:
    parts = path.split("/")
    name = parts[-1].casefold()
    return (any(part.casefold() in {"test", "tests"} for part in parts[:-1])
            or name.startswith("test_") or name.endswith("_test.py"))


def valid_test_target(target: str) -> bool:
    """Use the same relative pytest path grammar for suggestions and execution."""
    return bool(_TEST_TARGET.fullmatch(target)) and ".." not in target.partition("::")[0].split("/")


def _safe_source(path: str, source: str) -> bool:
    return _safe_path(path) and _safe_text(source, source=True) and not privacy_flags({path: source})


def dependency_paths(targets: dict[str, str], paths: list[str], scope: str) -> tuple[str, ...]:
    """Return up to eight uniquely resolved direct Python dependencies."""
    inventory = sorted(set(paths))
    sources = {path: source for path, source in targets.items() if _safe_source(path, source)}
    graph = architecture.analyze_imports(inventory, sources, scope)
    dependencies = {
        edge["target"] for edge in graph["edges"]
        if edge["source"] in sources and edge["target"] not in targets
        and edge["target"].casefold().endswith(".py")
        and _safe_path(edge["target"]) and not is_test_path(edge["target"])
    }
    return tuple(sorted(dependencies)[:MAX_PATHS])


def _signature(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    args = node.args
    positional = [*args.posonlyargs, *args.args]
    first_default = len(positional) - len(args.defaults)
    parts = []
    for index, arg in enumerate(positional):
        parts.append(arg.arg + ("=..." if index >= first_default else ""))
        if index + 1 == len(args.posonlyargs):
            parts.append("/")
    if args.vararg:
        parts.append("*" + args.vararg.arg)
    elif args.kwonlyargs:
        parts.append("*")
    for arg, default in zip(args.kwonlyargs, args.kw_defaults):
        parts.append(arg.arg + ("=..." if default is not None else ""))
    if args.kwarg:
        parts.append("**" + args.kwarg.arg)
    prefix = "async def " if isinstance(node, ast.AsyncFunctionDef) else "def "
    return prefix + node.name + "(" + ", ".join(parts) + "):"


def _definitions(body: Iterable[ast.AST], classes: tuple[ast.ClassDef, ...] = ()) -> Iterator[
        tuple[tuple[ast.ClassDef, ...], ast.FunctionDef | ast.AsyncFunctionDef]]:
    # Each elif nests one level deeper in the tree, so a long chain would exhaust recursion.
    pending = [(iter(body), classes)]
    while pending:
        nodes, classes = pending[-1]
        node = next(nodes, None)
        if node is None:
            pending.pop()
        elif isinstance(node, _FUNCTION):
            if not node.name.startswith("_") or classes and node.name == "__init__":
                yield classes, node
        elif isinstance(node, ast.ClassDef):
            if not node.name.startswith("_"):
                pending.append((iter(node.body), (*classes, node)))
        elif isinstance(node, _FLOW):
            pending.append((ast.iter_child_nodes(node), classes))


def _signature_tree(source: str) -> ast.Module:
    """Retry a deeply nested elif chain only for listing signatures in source order."""
    try:
        return parse_source(source)
    except RecursionError:
        if "elif" not in source:
            raise

    # Each elif adds an AST level. Sibling if blocks retain definition order and
    # lexical scope, but this copy must never be used for control flow analysis.
    lines = source.splitlines(keepends=True)
    for token in tokenize.generate_tokens(io.StringIO(source, newline=None).readline):
        if token.type == tokenize.NAME and token.string == "elif":
            row, column = token.start
            line = lines[row - 1]
            lines[row - 1] = line[:column] + "if  " + line[column + 4:]
    return parse_source("".join(lines))


def public_signatures(files: dict[str, str]) -> dict[str, str]:
    """Render public Python signatures without copying expressions or source bodies.

    The combined UTF-8 size of returned paths and signature text is at most 8 KiB.
    Output is sorted by path, and a signature is kept only if all its lines fit.
    """
    remaining = MAX_SIGNATURE_BYTES
    result = {}
    for path in sorted(files):
        source = files[path]
        if not path.casefold().endswith(".py") or not _safe_source(path, source):
            continue
        try:
            tree = _signature_tree(source)
        except (SyntaxError, ValueError, RecursionError, UnicodeError, OverflowError, tokenize.TokenError):
            continue
        lines: list[str] = []
        previous: tuple[ast.ClassDef, ...] = ()
        for classes, node in _definitions(tree.body):
            common = 0
            while common < min(len(previous), len(classes)) and previous[common] is classes[common]:
                common += 1
            addition = ["    " * index + "class " + cls.name + ":"
                        for index, cls in enumerate(classes) if index >= common]
            addition.append("    " * len(classes) + _signature(node))
            text = ("\n" if lines else "") + "\n".join(addition)
            size = len(text.encode("utf-8")) + (len(path.encode("utf-8")) if not lines else 0)
            if size <= remaining:
                lines.extend(addition)
                previous = classes
                remaining -= size
        if lines:
            result[path] = "\n".join(lines)
    return result


def _package(path: str) -> tuple[str, ...]:
    parts = path.split("/")[:-1]
    if parts and parts[0] == "src":
        parts = parts[1:]
    return tuple(part for part in parts if part.casefold() not in {"test", "tests"})


def suggested_tests(targets: tuple[str, ...], paths: list[str]) -> tuple[str, ...]:
    """Suggest existing inventory paths by module name without executing them."""
    names: dict[str, set[tuple[str, ...]]] = {}
    for target in targets:
        if not _safe_path(target) or not target.endswith(".py"):
            continue
        module = target.rsplit("/", 1)[-1][:-3]
        for name in (f"test_{module}.py", f"{module}_test.py"):
            names.setdefault(name, set()).add(_package(target))
    matches = []
    for path in set(paths):
        name = path.rsplit("/", 1)[-1]
        if name in names and path not in targets and valid_test_target(path) and _safe_path(path):
            matches.append((_package(path) not in names[name], path))
    return tuple(path for _, path in sorted(matches)[:MAX_PATHS])
