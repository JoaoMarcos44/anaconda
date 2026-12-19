"""Walk Python scopes, visiting calls and binding changes in evaluation order."""
from __future__ import annotations

import ast
from itertools import chain
from typing import TYPE_CHECKING

from .python_aliases import _MAX_ALIAS_LINES, _dotted_name, _import_lines
from .python_bindings import _scope_binding_counts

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
        self.consumed_at = None
        self.proof = ()
        self.deferred = deferred
        self.variables = {target.id for target in targets if isinstance(target, ast.Name)}
        if isinstance(outer, _IterationScope):
            self.consumed_at = outer.consumed_at
            self.proof = outer.proof
            self.variables.update(outer.variables)
            self.deferred |= outer.deferred
            outer = outer.outer
        self.outer = outer

    def __contains__(self, name):
        return name in self.variables or name in self.outer


def _comprehension_steps(node, outer, *, consumed_at=None, proof=()):
    """The first iterable runs outside the loop scope. Each target is assigned before filters and the body."""
    targets = _unpacked_targets(g.target for g in node.generators)
    inner = _IterationScope(outer, targets, deferred=isinstance(node, ast.GeneratorExp))
    if consumed_at is not None:
        inner.consumed_at = consumed_at
        inner.proof = frozenset((*proof, consumed_at.lineno))
    for i, generator in enumerate(node.generators):
        if i or consumed_at is None:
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
            elif scope and isinstance(item, ast.GeneratorExp) and isinstance(statement, (ast.Assign, ast.AnnAssign)):
                scope.has_generator = True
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


_LAZY = {"iter", "aiter", "enumerate", "zip", "map", "filter"}
_DRAIN = {"list", "tuple", "set", "frozenset", "dict", "sum", "min", "max", "sorted", "bytes", "bytearray"}
_CONSUMERS = _DRAIN | {"next", "all", "any"}


def _step_receiver(node, *, asynchronous=False):
    """Only a method call advances the iterator. Looking up the method does not."""
    if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute) or node.keywords:
        return None
    step, send = ("__anext__", "asend") if asynchronous else ("__next__", "send")
    if node.func.attr == step and not node.args:
        return node.func.value
    if node.func.attr == send and len(node.args) == 1:
        arg = node.args[0]
        if isinstance(arg, ast.Constant) and arg.value is None:
            return node.func.value
    return None


def _eager_nodes(statement):
    """Expressions evaluated even when a compound statement's body is skipped."""
    if isinstance(statement, (ast.Assign, ast.AnnAssign, ast.Expr, ast.Return)):
        pending = [statement.value] if statement.value else []
    elif isinstance(statement, ast.While):
        # The first test always runs. Subsequent tests may observe a loop write.
        pending = [statement.test]
    else:
        header, _ = _entry_parts(statement)
        pending = list(header)
    while pending:
        node = pending.pop()
        yield node
        if isinstance(node, ast.BoolOp):
            pending.append(node.values[0])
        elif isinstance(node, ast.Compare):
            pending.extend((node.left, node.comparators[0]))
        elif isinstance(node, ast.IfExp):
            pending.append(node.test)
        elif isinstance(node, _COMPREHENSION):
            if not isinstance(node, ast.GeneratorExp):
                yield node.generators[0]
            pending.append(node.generators[0].iter)
        elif not isinstance(node, _CALL_LEAVES):
            pending.extend(ast.iter_child_nodes(node))


def _chain_imports(function, scope):
    """Recognize only unambiguous absolute imports of itertools.chain."""
    counts = None
    for name, origins in (scope.module.imports | scope.imports).items():
        if len(origins) != 1 or name in scope.locals:
            continue
        origin = origins[0]
        node = origin.statement
        if isinstance(node, ast.Import) and origin.alias.name == "itertools":
            method = name + ".chain"
        elif (isinstance(node, ast.ImportFrom) and not node.level and node.module == "itertools"
              and origin.alias.name == "chain"):
            method = name
        else:
            continue
        if not origin.local and (name in scope.module.non_imports or method in scope.module.writes):
            continue
        if counts is None:
            counts, _ = _scope_binding_counts(function.body, [])
        if counts[name] == int(origin.local) and (method == name or not counts[method]):
            yield method, origin


class _StoredIterations:
    """Index iterator uses, then bind names in the same ordered walk as imports.

    A generator's first iterator is fixed at creation. Reads inside its body,
    including next(other_stream), still depend on the names at consumption.
    """

    def __init__(self, function, scope):
        self.streams = {}
        self.remaining = {}
        self.created = set()
        self.stores = {}
        self.reads = {}
        self.blocked = scope.locals | scope.imports.keys() | scope.module.imports.keys() | scope.module.non_imports
        self.chains = dict(_chain_imports(function, scope))
        for statement in function.body:
            if isinstance(statement, (ast.Assign, ast.AnnAssign)):
                if statement.value is None:
                    continue
                targets = statement.targets if isinstance(statement, ast.Assign) else (statement.target,)
                if all(isinstance(t, ast.Name) for t in targets):
                    # anext captures the iterator now, but only await executes its body.
                    step = self._async_step(statement.value)
                    sources = list(self._sources(step or statement.value))
                    self.created.update(value for value, _ in sources if isinstance(value, ast.GeneratorExp))
                    for target in targets:
                        self.stores[target] = sources, step is not None
                elif any(isinstance(t, (ast.Tuple, ast.List)) for t in targets):
                    # Successful unpacking consumes the iterator, including a starred remainder.
                    self._consume(statement.value, count=None)
            eager = set(_eager_nodes(statement))
            for item in _statement_nodes(statement, skip_comprehension_targets=True):
                if isinstance(item, ast.Call):
                    self._call_consumer(item, item in eager)
                elif isinstance(item, ast.YieldFrom):
                    self._consume(item.value, count=None if item in eager else 0)
                elif isinstance(item, ast.Await):
                    count = 1 if item in eager else 0
                    if isinstance(item.value, ast.Name):
                        self._consume(item.value, "await", count=count)
                    elif source := self._async_step(item.value):
                        name = "anext" if isinstance(item.value.func, ast.Name) else None
                        self._consume(source, name, count=count)
                elif isinstance(item, ast.Compare):
                    for op, value in zip(item.ops, item.comparators):
                        if isinstance(op, (ast.In, ast.NotIn)):
                            # A membership test must try at least the first item.
                            self._consume(value, count=1 if value in eager else 0)
                elif isinstance(item, (ast.For, ast.AsyncFor)):
                    count = 0
                    if item is statement:
                        count = 1 if any(isinstance(n, ast.Break) for n in ast.walk(item)) else None
                    self._consume(item.iter, count=count)
                elif isinstance(item, ast.comprehension):
                    self._consume(item.iter, count=None if item in eager else 0)
                elif isinstance(item, ast.Starred) and isinstance(item.ctx, ast.Load):
                    self._consume(item.value, count=None if item in eager else 0)
        pending = list(self.created)
        while pending:
            generator = pending.pop()
            first = generator.generators[0].iter
            if len(generator.generators) == 1:
                self.remaining[generator] = self._input_length(first)
            for source, _ in self._sources(first):
                self.reads.pop(source, None)
                if isinstance(source, ast.GeneratorExp):
                    self.created.add(source)
                    pending.append(source)

    def _builtin(self, node, names):
        return (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id in names and node.func.id not in self.blocked and "*" not in self.blocked and node.args)

    def _input_length(self, node):
        """Count literal inputs without walking the sequence or executing user code."""
        if isinstance(node, (ast.Tuple, ast.List)) and not any(isinstance(x, ast.Starred) for x in node.elts):
            return len(node.elts)
        if isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)):
            return len(node.value)
        if not self._builtin(node, ("range",)) or node.keywords or len(node.args) > 3:
            return None
        args = []
        for arg in node.args:
            negative = isinstance(arg, ast.UnaryOp) and isinstance(arg.op, ast.USub)
            value = arg.operand if negative else arg
            if not isinstance(value, ast.Constant) or type(value.value) is not int:
                return None
            args.append(-value.value if negative else value.value)
        try:
            return len(range(*args))
        except (ValueError, OverflowError):
            return None

    def _async_step(self, node):
        if self._builtin(node, ("anext",)):
            return node.args[0]
        return _step_receiver(node, asynchronous=True)

    def _call_consumer(self, call, eager):
        if self._builtin(call, _CONSUMERS):
            name = call.func.id
            if name not in ("min", "max") or len(call.args) == 1:
                count = None if name in _DRAIN else 1
                self._consume(call.args[0], name, count=count if eager else 0)
        elif receiver := _step_receiver(call):
            self._consume(receiver, count=1 if eager else 0)
        elif isinstance(call.func, ast.Attribute) and call.func.attr == "join" and not call.keywords:
            # An arbitrary object can have an unrelated join method.
            receiver = call.func.value
            if isinstance(receiver, ast.Constant) and isinstance(receiver.value, str) and len(call.args) == 1:
                self._consume(call.args[0], count=None if eager else 0)
            elif (isinstance(receiver, ast.Name) and receiver.id == "str"
                  and "str" not in self.blocked and "*" not in self.blocked and len(call.args) == 2):
                self._consume(call.args[1], "str", count=None if eager else 0)

    def _sources(self, value, limits=()):
        if isinstance(value, (ast.Name, ast.GeneratorExp)):
            yield value, limits
        elif self.chains and isinstance(value, ast.Call) and (origin := self.chains.get(_dotted_name(value.func))):
            if origin.local and origin.statement.end_lineno > value.lineno:
                return
            # Unlike zip, chain advances one input at a time. A partial read
            # must pass the preceding inputs before it can reach this one.
            skip = 0
            for arg in value.args:
                yield from self._sources(arg, (*limits, (arg, skip, origin)))
                size = self._input_length(arg)
                skip = None if skip is None or size is None else skip + size
        elif self._builtin(value, _LAZY):
            name = value.func.id
            args = value.args[1:] if name in ("map", "filter") else value.args
            if name not in ("zip", "map"):
                args = args[:1]
            if len(args) == 1:
                yield from self._sources(args[0], limits)
                return
            # zip and map stop at the shortest input. Inputs to its left advance once more.
            lengths = [(n, i) for i, arg in enumerate(args) if (n := self._input_length(arg)) is not None]
            strict = any(not (kw.arg == "strict" and isinstance(kw.value, ast.Constant) and kw.value.value is False)
                         for kw in value.keywords)
            length, first = min(lengths, default=(0, -1))
            for i, arg in enumerate(args):
                # A strict or unknown peer may change the number of reads.
                bound = None
                if not strict and first >= 0 and (len(lengths) == len(args) - 1 or length == 0 and i > first):
                    bound = length + (i < first)
                yield from self._sources(arg, (*limits, (arg, bound, None)))

    def _consume(self, value, consumer=None, *, count=0):
        # Zero means no guaranteed progress, None means a full traversal.
        if isinstance(value, ast.GeneratorExp):
            value = value.generators[0].iter
        for source, limits in self._sources(value):
            if isinstance(source, ast.Name):
                self.reads.setdefault(source, (consumer, count, limits))

    def _capture(self, value, limits, line):
        if isinstance(value, ast.GeneratorExp):
            yield value, ((), limits)
            for source, bounds in self._sources(value.generators[0].iter, limits):
                yield from self._capture(source, bounds, line)
        else:
            streams, _ = self.streams.get(value.id, ({}, False))
            for generator, (rows, bounds) in streams.items():
                if len(rows) < _MAX_ALIAS_LINES:
                    yield generator, ((*rows, line), limits + bounds)

    def store(self, target):
        captured = {}
        sources, pending = self.stores.get(target, ((), False))
        for value, limits in sources:
            if isinstance(value, ast.Name) and value.id in self.streams:
                pending |= self.streams[value.id][1]
            for generator, binding in self._capture(value, limits, target.lineno):
                # The first occurrence of a shared input is reached first.
                captured.setdefault(generator, binding)
        if captured:
            self.streams[target.id] = captured, pending
        else:
            self.streams.pop(target.id, None)

    def _take(self, generator, count, limits):
        """A wrapper and all its aliases share a finite allowance for each input."""
        remaining = self.remaining.get(generator)
        if remaining == 0:
            return False
        # Work from the outermost consumer inwards. A zip limit counts
        # every item, including those spent before chain reaches the stream.
        for arg, bound, origin in limits:
            available = self.remaining.setdefault((generator, arg), bound)
            if origin:
                if count is not None and available != 0:
                    if available is None:
                        return False
                    skipped = min(available, count)
                    self.remaining[generator, arg] -= skipped
                    count -= skipped
                    if not count:
                        return False
                continue
            if available == 0:
                return False
            if available is None:
                count = 0
            elif count is None or available < count:
                count = available
            if count:
                self.remaining[generator, arg] -= count
        if count is None:
            self.remaining[generator] = 0
        elif count and remaining is not None:
            self.remaining[generator] = max(0, remaining - count)
        return True

    def advance(self, node, local, shadowed, seen):
        consumer, count, limits = self.reads[node]
        captured, pending = self.streams.get(node.id, ({}, False))
        if pending != (consumer == "await"):
            return
        at, proof = node, ()
        if isinstance(shadowed, _IterationScope):
            if node.id in shadowed.variables or consumer in shadowed.variables:
                return
            if shadowed.consumed_at:
                at, proof = shadowed.consumed_at, (*shadowed.proof, node.lineno)
        for generator, (rows, bounds) in captured.items():
            inputs = limits + bounds
            if isinstance(shadowed, _IterationScope) and any(
                origin and (origin.alias.asname or origin.alias.name) in shadowed.variables for _, _, origin in limits
            ):
                continue
            if not self._take(generator, count, inputs):
                continue
            for _, _, origin in inputs:
                if origin:
                    rows = (*rows, *_import_lines(origin))
            if generator in seen or len(proof) + len(rows) > _MAX_ALIAS_LINES:
                continue
            seen.add(generator)
            yield from _comprehension_steps(generator, local, consumed_at=at, proof=(*proof, *rows))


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
    iterations = scope.iterations if scope else None
    seen = set() if iterations else None
    statements = iter(roots)
    pending = []
    while True:
        if pending:
            current, shadowed = pending.pop()
        else:
            current, shadowed = next(statements, None), local
            if current is None:
                return
            if iterations and not isinstance(current, ast.Expr):
                seen.clear()
        if iterations:
            if current in iterations.created:
                pending.append((current.generators[0].iter, shadowed))
                continue
            if current in iterations.reads:
                pending.extend(reversed(list(iterations.advance(current, local, shadowed, seen))))
                continue
            if isinstance(current, ast.Name) and isinstance(current.ctx, (ast.Store, ast.Del)):
                if not isinstance(shadowed, _IterationScope) or current.id not in shadowed.variables:
                    iterations.store(current)
            elif isinstance(current, ast.alias):
                iterations.streams.pop(current.asname or current.name.partition(".")[0], None)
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
