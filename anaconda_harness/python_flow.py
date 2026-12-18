"""Walk Python scopes, visiting calls and binding changes in evaluation order."""
from __future__ import annotations

import ast
from itertools import chain
from typing import TYPE_CHECKING

from .python_aliases import _dotted_name

if TYPE_CHECKING:
    from .python_calls import _CallScope

_FUNCTION = (ast.FunctionDef, ast.AsyncFunctionDef)
_SCOPE = (*_FUNCTION, ast.ClassDef, ast.Lambda)
_CALL_LEAVES = (*_SCOPE, ast.Name, ast.Constant)
_COMPREHENSION = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
_COMPOUND = (ast.If, ast.Match, ast.For, ast.AsyncFor, ast.While, ast.Try, ast.TryStar, ast.With, ast.AsyncWith)


def _unpacked_targets(targets):
    """Unpack assignments without entering an attribute receiver or a subscript expression."""
    pending = list(targets)
    while pending:
        target = pending.pop()
        if isinstance(target, (ast.List, ast.Tuple)):
            pending.extend(target.elts)
        elif isinstance(target, ast.Starred):
            pending.append(target.value)
        else:
            yield target


def _ordered_targets(function):
    """Only direct statements have a known order. Keep writes in nested control flow conservative."""
    targets = []
    for statement in function.body:
        if isinstance(statement, (ast.Assign, ast.Delete)):
            targets.extend(statement.targets)
        elif isinstance(statement, (ast.AnnAssign, ast.AugAssign, ast.For, ast.AsyncFor)):
            targets.append(statement.target)
        elif isinstance(statement, (ast.With, ast.AsyncWith)):
            # Each withitem visits its context expression, then binds its target before the next item.
            targets.extend(item.optional_vars for item in statement.items if item.optional_vars is not None)
    return set(_unpacked_targets(targets))


class _IterationScope:
    """Keep iteration variables separate from names hidden by the containing function."""

    def __init__(self, outer, targets, *, deferred):
        self.deferred = deferred
        self.variables = {target.id for target in targets if isinstance(target, ast.Name)}
        if isinstance(outer, _IterationScope):
            self.variables.update(outer.variables)
            self.deferred |= outer.deferred
            outer = outer.outer
        self.outer = outer

    def __contains__(self, name):
        return name in self.variables or name in self.outer


def _comprehension_steps(node, outer):
    """The first iterable runs outside the loop scope. Each target is assigned before filters and the body."""
    targets = _unpacked_targets(g.target for g in node.generators)
    inner = _IterationScope(outer, targets, deferred=isinstance(node, ast.GeneratorExp))
    for i, generator in enumerate(node.generators):
        yield generator.iter, inner if i else outer
        yield generator.target, inner
        for condition in generator.ifs:
            yield condition, inner
    if isinstance(node, ast.DictComp):
        yield node.key, inner
        yield node.value, inner
    else:
        yield node.elt, inner


def _nodes_without_nested_scope(node: ast.AST, *, module_bindings=False, skip_comprehension_targets=False):
    """Walk a scope while treating nested functions, classes and lambdas as opaque."""
    pending = [(node, frozenset())]
    while pending:
        current, iteration = pending.pop()
        if iteration and isinstance(current, (ast.Name, ast.Attribute)) and isinstance(current.ctx, ast.Store):
            if _dotted_name(current).partition(".")[0] in iteration:
                continue
        yield current
        if not current._fields or (current is not node and isinstance(current, _CALL_LEAVES)):
            continue
        if module_bindings and isinstance(current, _COMPREHENSION):
            pending.extend(reversed(list(_comprehension_steps(current, iteration))))
            continue
        children = list(ast.iter_child_nodes(current))
        if isinstance(current, ast.comprehension) and skip_comprehension_targets:
            children.remove(current.target)
        elif isinstance(current, ast.AnnAssign) and current.value is None:
            # A bare local annotation binds its name. An attribute annotation evaluates
            # the receiver without writing the attribute, even inside a function.
            if isinstance(current.target, ast.Attribute):
                children[0] = current.target.value
            elif module_bindings and isinstance(current.target, ast.Name):
                children.remove(current.target)
        pending.extend((child, iteration) for child in reversed(children))


def _statement_nodes(statement, *, skip_comprehension_targets=False):
    if isinstance(statement, _SCOPE):
        return (statement,)
    return _nodes_without_nested_scope(statement, skip_comprehension_targets=skip_comprehension_targets)


def _function_body_nodes(node: ast.FunctionDef | ast.AsyncFunctionDef):
    for statement in node.body:
        yield from _statement_nodes(statement)


def _named_binding(node: ast.AST) -> str | None:
    if isinstance(node, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)):
        return node.name
    if isinstance(node, ast.MatchMapping):
        return node.rest
    return None


def _branch_imports(scope, statement, item):
    """An import inside a branch can supply a temporary name used later in that branch."""
    resolved = None
    for part in item.names:
        name = part.asname or part.name
        if "." not in name and name != "*":
            if resolved is None:
                resolved = scope.index.bindings(scope.path, ast.Module(body=[item], type_ignores=[])).names
            target = part if name in scope.branches.watched else None
            scope.branches.add(statement, target, name, resolved.get(name))


def _function_locals(node: ast.FunctionDef | ast.AsyncFunctionDef, *, scope=None) -> set[str]:
    """Collect lexical bindings and the stores that need processing in statement order."""
    tracked = scope.rebindings if scope else ()
    branches = scope.branches if scope else None
    conditional = branches.stores if branches else ()
    args = node.args
    names = {arg.arg for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs)}
    if args.vararg:
        names.add(args.vararg.arg)
    if args.kwarg:
        names.add(args.kwarg.arg)
    # A direct import can replace a parameter. Keep that name in the ordered walk
    # unless an additional binding below makes its value uncertain.
    names.difference_update(tracked)
    names.update(param.name for param in getattr(node, "type_params", ()))
    ordered = None
    # Ordinary local names shadow the module throughout a function, including before assignment.
    # Direct imports and explicit globals have an independent binding that we can follow in order.
    for statement in node.body:
        if scope and isinstance(statement, (ast.Import, ast.ImportFrom)):
            continue
        branch = branches and isinstance(statement, _COMPOUND)
        for item in _statement_nodes(statement, skip_comprehension_targets=True):
            if branch and isinstance(item, (ast.Assign, ast.AnnAssign)) and item.value is not None:
                targets = item.targets if isinstance(item, ast.Assign) else (item.target,)
                source = _dotted_name(item.value)
                for target in targets:
                    if not isinstance(target, ast.Name):
                        continue
                    if target.id in branches.watched:
                        branches.add(statement, target, target.id, source or None)
                    elif source and (source in branches.watched or scope.module._binding(source)):
                        branches.add(statement, None, target.id, source)
            elif binding := _named_binding(item):
                names.add(binding)
            elif isinstance(item, (ast.Name, ast.Attribute)) and isinstance(item.ctx, (ast.Store, ast.Del)):
                member = isinstance(item, ast.Attribute)
                if scope and (member or item.id in tracked):
                    if ordered is None:
                        ordered = _ordered_targets(node)
                    if item in ordered or item in conditional:
                        continue
                    if member:
                        scope.pending_writes.setdefault(statement, []).append(item)
                        continue
                names.add(_dotted_name(item) if member else item.id)
            elif isinstance(item, (*_FUNCTION, ast.ClassDef)):
                names.add(item.name)
            elif isinstance(item, ast.Nonlocal):
                names.update(item.names)
            elif isinstance(item, (ast.Import, ast.ImportFrom)):
                if branch:
                    _branch_imports(scope, statement, item)
                names.update(alias.asname or alias.name.partition(".")[0] for alias in item.names if alias not in conditional)
    return names


def _entry_parts(statement):
    """Separate expressions evaluated once from any repeatable or alternative paths."""
    if isinstance(statement, ast.If):
        return (statement.test,), chain(statement.body, statement.orelse)
    if isinstance(statement, ast.Match):
        return (statement.subject,), statement.cases
    if isinstance(statement, (ast.For, ast.AsyncFor)):
        return (statement.iter,), chain((statement.target,), statement.body, statement.orelse)
    if isinstance(statement, (ast.With, ast.AsyncWith)):
        # Each manager and its optional binding run before the next context expression.
        return statement.items, statement.body
    # A while condition can see a write from an earlier iteration.
    return (), (statement,)


def _function_calls(node: ast.FunctionDef | ast.AsyncFunctionDef, scope: _CallScope | None, *, receiver=None):
    """Yield calls with function and comprehension bindings that shadow module names."""
    local = scope.locals if scope else _function_locals(node)
    # A method receiver can still be shadowed by an iteration variable.
    local.discard(receiver)
    if not scope or not (scope.branches or scope.pending_writes):
        yield from _walk_calls(node.body, local, scope)
        return
    changes = scope.branches.changes if scope.branches else {}
    for statement in node.body:
        if statement not in scope.pending_writes and statement not in changes:
            yield from _walk_calls((statement,), local, scope)
            continue
        header, body = _entry_parts(statement)
        # Only the first iterable of a generator runs immediately. Keep sibling calls
        # in the current scope, but account for possible writes by an eager consumer.
        deferred = []
        yield from _walk_calls(header, local, scope, deferred=deferred)
        scope.enter_body(statement)
        yield from deferred
        yield from _walk_calls(body, local, scope)


def _walk_calls(roots, local, scope, *, deferred=None):
    tracked = scope.rebindings if scope else ()
    statements = iter(roots)
    pending = []
    while True:
        if pending:
            current, shadowed = pending.pop()
        else:
            current, shadowed = next(statements, None), local
            if current is None:
                return
        if scope and scope.assignments and current in scope.assignments:
            scope.record_assignment(current)
            continue
        if tracked:
            if isinstance(current, ast.Name) and isinstance(current.ctx, (ast.Store, ast.Del)):
                if current.id in tracked and current.id not in shadowed:
                    local.add(current.id)
            elif isinstance(current, (ast.Import, ast.ImportFrom)):
                # A later direct import rebinds its own name, without restoring changed attributes.
                for alias in current.names:
                    name = alias.asname or alias.name.partition(".")[0]
                    if name in tracked and (not scope.branches or alias not in scope.branches.stores):
                        scope.copies.pop(name, None)
                        if scope.branches:
                            scope.branches.possible.pop(name, None)
                        local.discard(name)
        # Names, constants and operators cannot contain a call or a member write.
        if not current._fields or isinstance(current, _CALL_LEAVES):
            continue
        if isinstance(current, ast.Call):
            if deferred is not None and isinstance(shadowed, _IterationScope) and shadowed.deferred:
                deferred.append((current, shadowed))
            else:
                yield current, shadowed
        elif scope and isinstance(current, ast.Attribute) and isinstance(current.ctx, (ast.Store, ast.Del)):
            scope.record_member(current, shadowed)
        # Python evaluates the input before binding a target. Use that order for writes
        # through imported aliases, including tuple unpacking and loop targets.
        if isinstance(current, ast.Assign):
            children = [(child, shadowed) for child in (current.value, *current.targets)]
        elif isinstance(current, ast.AnnAssign):
            # Local annotation expressions never run. A bare attribute only evaluates its receiver.
            target = current.target
            if current.value is None:
                if isinstance(target, ast.Name):
                    continue
                children = [(target.value if isinstance(target, ast.Attribute) else target, shadowed)]
            else:
                children = [(current.value, shadowed), (target, shadowed)]
        elif isinstance(current, ast.AugAssign) and _dotted_name(current.target):
            # Delay only a simple member write. A complex receiver or index can itself
            # call a function before the right-hand side runs, as in items[f()] += g().
            children = [(current.value, shadowed), (current.target, shadowed)]
        elif isinstance(current, (ast.For, ast.AsyncFor)):
            children = [(child, shadowed) for child in (current.iter, current.target, *current.body, *current.orelse)]
        elif isinstance(current, _COMPREHENSION):
            children = list(_comprehension_steps(current, shadowed))
        else:
            children = [(child, shadowed) for child in ast.iter_child_nodes(current)]
        pending.extend(reversed(children))
