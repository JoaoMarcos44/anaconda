"""Bounded Python function complexity from the ASTs selected for local review."""
import ast


MAX_FUNCTIONS = 128
MAX_NAME = 240
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
_DECISIONS = (ast.If, ast.For, ast.AsyncFor, ast.While, ast.ExceptHandler, ast.IfExp, ast.Assert)


def _irrefutable(pattern):
    """Capture and wildcard patterns, including equivalent as/or forms, always match."""
    if isinstance(pattern, ast.MatchAs):
        return pattern.pattern is None or _irrefutable(pattern.pattern)
    if isinstance(pattern, ast.MatchOr):
        return any(_irrefutable(item) for item in pattern.patterns)
    return False


def _functions(path, tree):
    # Each stack entry carries its lexical name and current function; class bodies
    # and lambda bodies do not belong to an enclosing function's control flow.
    stack = [(tree, (), None)]
    functions = []
    while stack:
        node, names, owner = stack.pop()
        if isinstance(node, _FUNCTIONS):
            names = (*names, node.name)
            name = ".".join(names)
            truncated = len(name) > MAX_NAME
            owner = {"path": path, "name": name[:MAX_NAME - 3] + "..." if truncated else name,
                     "name_truncated": truncated, "line": node.lineno, "end_line": node.end_lineno,
                     "physical_lines": node.end_lineno - node.lineno + 1, "complexity": 1}
            functions.append(owner)
            children = node.body
        elif isinstance(node, ast.ClassDef):
            names = (*names, node.name)
            owner = None
            children = node.body
        elif isinstance(node, ast.Lambda):
            continue
        else:
            if owner is not None:
                if isinstance(node, _DECISIONS):
                    owner["complexity"] += 1
                elif isinstance(node, ast.BoolOp):
                    owner["complexity"] += len(node.values) - 1
                elif isinstance(node, ast.comprehension):
                    owner["complexity"] += 1 + len(node.ifs)
                elif isinstance(node, ast.match_case) and (node.guard is not None or not _irrefutable(node.pattern)):
                    owner["complexity"] += 1
            children = list(ast.iter_child_nodes(node))
        stack.extend((child, names, owner) for child in reversed(children))
    return functions


def summarize_complexity(paths, trees):
    """Count body decisions per def/async def; signatures and nested scopes are excluded.

    Base 1; add one for if/elif, for/async for, while, each except/except*,
    conditional expression, assert, comprehension generator and filter, and each
    match case except an unguarded irrefutable case. Add one per and/or operator.
    """
    functions = [item for path in paths for item in _functions(path, trees[path])]
    functions.sort(key=lambda item: (-item["complexity"], item["path"], item["line"], item["name"]))
    return {"convention": "python-ast-v1", "functions": functions[:MAX_FUNCTIONS],
            "total": len(functions), "omitted": max(0, len(functions) - MAX_FUNCTIONS), "limit": MAX_FUNCTIONS}
