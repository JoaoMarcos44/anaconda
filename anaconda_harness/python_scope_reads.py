"""Resolve class and nested scope reads in the Python symbol table."""
from __future__ import annotations

import ast
import symtable
import warnings

from .python_bindings import _SCOPES, _TRY, _definition_header, _header_loads, _private_name


def _unbound_class_reads(node: ast.ClassDef, names: set[str]) -> set[str]:
    """Find class-namespace reads that can fall through to the module."""
    if node.keywords or any(not isinstance(base, ast.Name) or base.id != "object" for base in node.bases):
        # A custom metaclass can prepare the namespace before the first statement.
        return names
    owner = node.name.lstrip("_")
    unbound = set()
    visits_left = None

    def identifier(name: str) -> str:
        return _private_name(name, owner)

    def record_read(value: ast.expr | None, bound: set[str]) -> bool:
        """Record reads at this point and report whether evaluation can fail."""
        if value is None or isinstance(value, ast.Constant):
            return False
        if isinstance(value, ast.Name):
            name = identifier(value.id)
            if name in names and name not in bound:
                unbound.add(name)
            return name not in bound
        reads = _header_loads((value,), include_nested_bodies=False, owner=owner, comprehension_reads=set())
        unbound.update((reads & names) - bound)
        return True

    def store(target: ast.expr, bound: set[str]):
        if isinstance(target, ast.Name):
            bound.add(identifier(target.id))
        elif isinstance(target, (ast.Tuple, ast.List)):
            for child in target.elts:
                store(child, bound)
        elif isinstance(target, ast.Starred):
            store(target.value, bound)
        else:
            record_read(target, bound)

    def common_bindings(first: set[str] | None, second: set[str] | None) -> set[str] | None:
        # An unreachable exit contributes no paths. Copy live bindings before further writes.
        if first is None:
            return second.copy() if second is not None else None
        return first if second is None else first & second

    def bindings_in_match(stmt: ast.Match, before: set[str]):
        raised = before if record_read(stmt.subject, before) else None
        normal, pending = None, before
        for case in stmt.cases:
            if pending is None:
                break
            pattern = case.pattern
            can_fail = isinstance(pattern, ast.MatchSequence)
            if can_fail:
                if len(pattern.patterns) != 1:
                    return None
                pattern, = pattern.patterns
                raised = common_bindings(raised, pending)
            if not isinstance(pattern, ast.MatchAs) or pattern.pattern is not None:
                return None
            matched = pending | {identifier(pattern.name)} if pattern.name is not None else pending
            next_case = pending if can_fail else None
            if case.guard is not None:
                record_read(case.guard, matched)
                if not isinstance(case.guard, ast.Constant):
                    raised = common_bindings(raised, matched)
                next_case = common_bindings(next_case, matched)
            exits = bindings_after(case.body, matched)
            if exits is None:
                return None
            normal = common_bindings(normal, exits[0])
            raised = common_bindings(raised, exits[1])
            pending = next_case
        return common_bindings(normal, pending), raised

    def bindings_in_try(stmt: ast.Try | ast.TryStar, before: set[str]):
        """Resolve the protected block and handlers before running any cleanup."""
        group = isinstance(stmt, ast.TryStar)
        if group and len(stmt.handlers) != 1:
            # Several except* handlers can execute in sequence.
            return None
        attempted = bindings_after(stmt.body, before)
        if attempted is None:
            return None
        completed, failed = attempted
        aftermath = bindings_after(stmt.orelse, completed)
        if aftermath is None or failed is None:
            return aftermath
        normal, raised = aftermath
        if not stmt.handlers:
            return normal, common_bindings(raised, failed)
        for handler in stmt.handlers:
            if handler.type is not None:
                record_read(handler.type, failed)
                # Matching can raise or leave the exception unhandled.
                raised = common_bindings(raised, failed)
            entry = failed | {identifier(handler.name)} if handler.name is not None else failed
            handled = bindings_after(handler.body, entry)
            if handled is None:
                return None
            if handler.name is not None:
                for exit_bindings in handled:
                    if exit_bindings is not None:
                        exit_bindings.discard(identifier(handler.name))
            completed, failed_in_handler = handled
            normal = common_bindings(normal, completed)
            raised = common_bindings(raised, failed_in_handler)
            if group:
                # A completed handler can still leave an unmatched subgroup to propagate.
                raised = common_bindings(raised, completed)
        return normal, raised

    def limit_replays():
        nonlocal visits_left
        if visits_left is None:
            # Each statement is visited at most once before the first replay.
            visits_left = 4 * sum(isinstance(item, ast.stmt) for item in ast.walk(node))

    def bindings_in_finally(statements: list[ast.stmt], normal: set[str] | None, raised: set[str] | None):
        from_normal = bindings_after(statements, normal)
        if from_normal is None:
            return None
        if normal == raised:
            from_exception = from_normal
        else:
            if normal is not None and raised is not None:
                limit_replays()
            from_exception = bindings_after(statements, raised)
        if from_exception is None:
            return None
        completed, raised_in_cleanup = from_normal
        # Cleanup can finish and resume the original exception or replace it with another.
        resumed, replaced = from_exception
        return completed, common_bindings(raised_in_cleanup, common_bindings(resumed, replaced))

    def bindings_in_for(stmt: ast.For, before: set[str]):
        record_read(stmt.iter, before)
        items = stmt.iter.elts if isinstance(stmt.iter, (ast.Tuple, ast.List, ast.Set)) else None
        if items == []:
            return bindings_after(stmt.orelse, before)
        once = items is not None and len(items) == 1 and not isinstance(items[0], ast.Starred)
        entry = before
        failed = None
        while True:
            current = entry.copy()
            store(stmt.target, current)
            body = bindings_after(stmt.body, current)
            if body is None:
                return None
            normal, error = body
            failed = common_bindings(failed, error)
            if once or normal is None or entry <= normal:
                break
            # Recheck only if a completed iteration actually cleared a binding.
            # Names in nested scopes and the loop's else cannot affect re-entry.
            limit_replays()
            entry = entry & normal
        if items is None or all(isinstance(item, ast.Starred) for item in items):
            normal = common_bindings(normal, before)
        after = bindings_after(stmt.orelse, normal)
        if after is None:
            return None
        # Obtaining an item can also fail, before or after a completed iteration.
        failed = common_bindings(failed, common_bindings(before, normal))
        return after[0], common_bindings(failed, after[1])

    def bindings_in_while(stmt: ast.While, before: set[str]):
        # A call can mutate the active class namespace, including through an alias.
        if any(isinstance(part, ast.Call) for part in ast.walk(stmt)):
            return None
        entry = before.copy()
        failed, breaks = None, None
        constant = isinstance(stmt.test, ast.Constant)
        while True:
            record_read(stmt.test, entry)
            if not constant:
                failed = common_bindings(failed, entry)
            if constant and not stmt.test.value:
                break
            controls = {ast.Break: None, ast.Continue: None}
            body = bindings_after(stmt.body, entry, controls)
            if body is None:
                return None
            normal, error = body
            failed = common_bindings(failed, error)
            breaks = common_bindings(breaks, controls[ast.Break])
            repeated = common_bindings(normal, controls[ast.Continue])
            if repeated is None or entry <= repeated:
                break
            # A later test or iteration may see a binding removed by the body.
            limit_replays()
            entry &= repeated
        normal = None if constant and stmt.test.value else entry
        after = bindings_after(stmt.orelse, normal)
        if after is None:
            return None
        return common_bindings(breaks, after[0]), common_bindings(failed, after[1])

    def bindings_in_with(stmt: ast.With, before: set[str]):
        entry = before.copy()
        suppressed = None
        for index, item in enumerate(stmt.items):
            record_read(item.context_expr, entry)
            target = item.optional_vars
            if index or (target is not None and not isinstance(target, ast.Name)):
                # A manager can suppress an error in a later entry or unpacking.
                suppressed = common_bindings(suppressed, entry)
            if target is not None:
                store(target, entry)
        body = bindings_after(stmt.body, entry)
        if body is None:
            return None
        normal = common_bindings(suppressed, common_bindings(*body))
        return normal, common_bindings(before, normal)

    def bindings_after(statements: list[ast.stmt], before: set[str] | None,
                       controls=None) -> tuple[set[str] | None, set[str] | None] | None:
        """Return guaranteed bindings on normal and exceptional exits, or fail on unsupported code."""
        nonlocal visits_left
        if before is None:
            return None, None
        bound = before.copy()
        raised = None
        for stmt in statements:
            if bound is None:
                break
            if visits_left is not None:
                if visits_left == 0:
                    return None
                visits_left -= 1
            if isinstance(stmt, ast.Assign):
                if record_read(stmt.value, bound) or any(not isinstance(t, ast.Name) for t in stmt.targets):
                    raised = common_bindings(raised, bound)
                for target in stmt.targets:
                    store(target, bound)
            elif isinstance(stmt, ast.AugAssign):
                # The target is read before the operation and written only on success.
                record_read(stmt.target, bound)
                record_read(stmt.value, bound)
                raised = common_bindings(raised, bound)
                if isinstance(stmt.target, ast.Name):
                    bound.add(identifier(stmt.target.id))
            elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                if stmt.value is not None:
                    if record_read(stmt.value, bound):
                        raised = common_bindings(raised, bound)
                    bound.add(identifier(stmt.target.id))
                if record_read(stmt.annotation, bound):
                    raised = common_bindings(raised, bound)
            elif isinstance(stmt, (ast.Import, ast.ImportFrom)):
                # An import can raise before binding any of its names.
                raised = common_bindings(raised, bound)
                bound.update(identifier(alias.asname or alias.name.partition(".")[0]) for alias in stmt.names)
            elif isinstance(stmt, ast.Delete) and all(isinstance(t, ast.Name) for t in stmt.targets):
                for target in stmt.targets:
                    name = identifier(target.id)
                    if name not in bound:
                        raised = common_bindings(raised, bound)
                    bound.discard(name)
            elif isinstance(stmt, _SCOPES):
                outer, inner, type_names = _definition_header(stmt)
                if type_names:
                    return None
                if stmt.decorator_list or isinstance(stmt, ast.ClassDef):
                    raised = common_bindings(raised, bound)
                for value in (*outer, *inner):
                    if record_read(value, bound):
                        raised = common_bindings(raised, bound)
                bound.add(identifier(stmt.name))
            elif isinstance(stmt, ast.If):
                record_read(stmt.test, bound)
                if not isinstance(stmt.test, ast.Constant):
                    raised = common_bindings(raised, bound)
                body_exit = bindings_after(stmt.body, bound, controls)
                else_exit = bindings_after(stmt.orelse, bound, controls)
                if body_exit is None or else_exit is None:
                    return None
                bound = common_bindings(body_exit[0], else_exit[0])
                raised = common_bindings(raised, common_bindings(body_exit[1], else_exit[1]))
                continue
            elif isinstance(stmt, (ast.Match, ast.For, ast.While, ast.With, *_TRY)):
                if isinstance(stmt, ast.Match):
                    exits = bindings_in_match(stmt, bound)
                elif isinstance(stmt, ast.For):
                    exits = bindings_in_for(stmt, bound)
                elif isinstance(stmt, ast.While):
                    exits = bindings_in_while(stmt, bound)
                elif isinstance(stmt, ast.With):
                    exits = bindings_in_with(stmt, bound)
                else:
                    exits = bindings_in_try(stmt, bound)
                    if exits is not None and stmt.finalbody:
                        exits = bindings_in_finally(stmt.finalbody, *exits)
                if exits is None:
                    return None
                bound, failed = exits
                raised = common_bindings(raised, failed)
            elif isinstance(stmt, (ast.Break, ast.Continue)):
                if controls is None:
                    return None
                controls[type(stmt)] = common_bindings(controls[type(stmt)], bound)
                bound = None
            elif isinstance(stmt, ast.Raise):
                record_read(stmt.exc, bound)
                record_read(stmt.cause, bound)
                raised = common_bindings(raised, bound)
                bound = None
            elif isinstance(stmt, ast.Expr):
                if record_read(stmt.value, bound):
                    raised = common_bindings(raised, bound)
            elif not isinstance(stmt, (ast.Pass, ast.Global, ast.Nonlocal)):
                return None
        return bound, raised

    # Even when ordering is unknown, a class-local read cannot fall through
    # to an enclosing function's homonym. Keep these possible module reads.
    initial = {"__module__", "__qualname__"}
    if ast.get_docstring(node, clean=False) is not None:
        initial.add("__doc__")
    return unbound if bindings_after(node.body, initial) is not None else names


def _nested_body_loads(source: str, node: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str] | None:
    nodes = list(ast.walk(node))
    if not getattr(node, "type_params", ()) and not any(item is not node and isinstance(item, _SCOPES) for item in nodes):
        return None
    # Generic aliases require separate name resolution.
    if any(getattr(item, "type_params", ()) for item in nodes if not isinstance(item, _SCOPES)):
        return None

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", SyntaxWarning)
            warnings.simplefilter("ignore", DeprecationWarning)
            module = symtable.symtable(source.removeprefix("\ufeff"), "<contract>", "exec")
    except (SyntaxError, ValueError, RecursionError, OverflowError):
        return None

    scopes = [scope for scope in module.get_children()
              if scope.get_name() == node.name and scope.get_lineno() == node.lineno]
    return _scope_body_loads(scopes[0], nodes) if len(scopes) == 1 else None


def _scope_body_loads(scope, nodes, owner="") -> set[str] | None:
    """Match each lexical scope to its definition, using the existing symbol table."""
    pending = [(scope, set(), owner)]
    definitions = {("class" if isinstance(item, ast.ClassDef) else "function", item.name, item.lineno): item
                   for item in nodes if isinstance(item, _SCOPES)}
    matched = set()
    result = set()
    while pending:
        scope, enclosing, owner = pending.pop()
        kind = scope.get_type()
        kind = getattr(kind, "value", kind)
        if kind == "class":
            owner = scope.get_name().lstrip("_")
        symbols = scope.get_symbols()
        local = {symbol.get_name() for symbol in symbols if symbol.is_local()}
        free = {symbol.get_name() for symbol in symbols if symbol.is_free()}
        global_symbols = {symbol.get_name(): symbol for symbol in symbols if symbol.is_global()}
        visible = (enclosing | local | free) - global_symbols.keys()
        key = (kind, scope.get_name(), scope.get_lineno())
        if key in definitions:
            if key in matched:
                return None
            matched.add(key)
            definition = definitions[key]
            inner_reads = set() if isinstance(definition, ast.ClassDef) else None
            owned = _header_loads(definition.body, include_nested_bodies=False, owner=owner,
                                  comprehension_reads=inner_reads)
            if inner_reads:
                result.update(inner_reads - enclosing)
            if isinstance(definition, ast.ClassDef) and (class_reads := owned & local):
                result.update(_unbound_class_reads(definition, class_reads))
            # Inlined comprehensions, structural annotations and augmented targets
            # can have real source reads without a corresponding reference flag.
            result.update(owned - visible)
        result.update(name for name, symbol in global_symbols.items() if symbol.is_referenced())
        pending.extend((child, enclosing if kind == "class" else visible, owner) for child in scope.get_children())

    if matched != definitions.keys():
        return None
    # Python also records an implicit __class__ reference for uses of super.
    if "__class__" in result and any(isinstance(item, ast.Name) and item.id == "super" for item in nodes):
        if any(isinstance(item, ast.Name) and item.id == "__class__" for item in nodes):
            return None
        result.discard("__class__")
    return result
