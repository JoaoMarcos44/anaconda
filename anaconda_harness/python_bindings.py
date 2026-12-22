"""Class, module and nested bindings in Python excerpts."""
from __future__ import annotations

import ast
import builtins
import symtable
import warnings
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from itertools import chain, islice
from typing import NamedTuple

from .python_parsing import parse_module


def parse_source(source, *, mode="exec"):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)
        warnings.simplefilter("ignore", DeprecationWarning)
        # Python accepts a UTF-8 BOM on disk, but ast.parse rejects it in decoded text.
        if mode == "exec" and isinstance(source, str):
            return parse_module(source.removeprefix("\ufeff"))
        return ast.parse(source, mode=mode)


def physical_lines(source: str) -> list[str]:
    """Use Python source newlines and keep physical line numbers identical to the Git blob."""
    normalized = source.replace("\r\n", "\n").replace("\r", "\n")
    return normalized.removesuffix("\n").split("\n") if normalized else []


def _module_bindings(tree: ast.Module, lines: list[str]) -> Counter[str]:
    """Count module-level bindings and direct attribute writes, including conditional ones."""
    classes = []
    names, _ = _scope_binding_counts(tree.body, classes)
    while classes:
        node = classes.pop()
        start = node.decorator_list[0].lineno if node.decorator_list else node.lineno
        text = "\n".join(lines[start - 1:node.end_lineno])
        # Unicode can normalize to an ASCII identifier. Keep it on the AST path.
        if text.isascii() and "global" not in text and "TYPE_CHECKING" not in text:
            continue
        local, declared_global = _scope_binding_counts(node.body, classes)
        for name, count in local.items():
            # An attribute write can target the module alias through the class lookup.
            if count and (name in declared_global or name.endswith(".TYPE_CHECKING")):
                names[name] += count
    return names


def _scope_binding_counts(body, classes):
    """Count one lexical scope, queuing immediately executed class bodies separately."""
    names = Counter()
    declared_global = set()
    pending = list(body)
    while pending:
        node = pending.pop()
        if isinstance(node, _SCOPES):
            names[node.name] += 1
            if isinstance(node, ast.ClassDef):
                classes.append(node)
            outer, _, _ = _definition_header(node)
            pending.extend(expression for expression in outer if expression is not None)
            continue
        if isinstance(node, ast.Lambda):
            pending.extend(default for default in (*node.args.defaults, *node.args.kw_defaults) if default is not None)
            continue
        if isinstance(node, ast.comprehension):
            # Iteration targets stay local. Assignment expressions can bind in the enclosing scope.
            pending.extend((node.iter, *node.ifs))
            continue
        if isinstance(node, ast.AnnAssign) and node.value is None and isinstance(node.target, ast.Name):
            # Keep the declared name for builtin filtering without counting a runtime binding.
            names.setdefault(node.target.id, 0)
            pending.append(node.annotation)
            continue
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            names[node.id] += 1
        elif (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
              and isinstance(node.ctx, (ast.Store, ast.Del))):
            names[f"{node.value.id}.{node.attr}"] += 1
        elif isinstance(node, ast.Global):
            declared_global.update(node.names)
        elif isinstance(node, ast.Import):
            names.update(alias.asname or alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if any(alias.name == "*" for alias in node.names):
                names.update(vars(builtins).keys())
                names["*"] += 1
            names.update(alias.asname or alias.name for alias in node.names if alias.name != "*")
        elif isinstance(node, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)) and node.name:
            names[node.name] += 1
        elif isinstance(node, ast.MatchMapping) and node.rest:
            names[node.rest] += 1
        pending.extend(ast.iter_child_nodes(node))
    return names, declared_global


def _parameters(args):
    return (arg for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg) if arg)


def _function_names(node: ast.FunctionDef | ast.AsyncFunctionDef) -> tuple[set[str], set[str]]:
    """Collect local bindings and direct global reads from augmented assignments."""
    names = {node.name, *(arg.arg for arg in _parameters(node.args))}
    globals_declared = set()
    augmented = set()
    pending = list(node.body)
    while pending:
        item = pending.pop()
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(item.name)
            continue
        if isinstance(item, ast.Lambda):
            pending.extend(default for default in (*item.args.defaults, *item.args.kw_defaults) if default is not None)
            continue
        if isinstance(item, ast.comprehension):
            # Only assignment expressions can bind names outside the comprehension.
            pending.extend((item.iter, *item.ifs))
            continue
        if isinstance(item, ast.Name) and isinstance(item.ctx, (ast.Store, ast.Del)):
            names.add(item.id)
        elif isinstance(item, ast.AugAssign) and isinstance(item.target, ast.Name):
            augmented.add(item.target.id)
        elif isinstance(item, ast.Global):
            globals_declared.update(item.names)
        elif isinstance(item, ast.Import):
            names.update(alias.asname or alias.name.split(".")[0] for alias in item.names)
        elif isinstance(item, ast.ImportFrom):
            names.update(alias.asname or alias.name for alias in item.names if alias.name != "*")
        elif isinstance(item, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)) and item.name:
            names.add(item.name)
        elif isinstance(item, ast.MatchMapping) and item.rest:
            names.add(item.rest)
        pending.extend(ast.iter_child_nodes(item))
    return names - globals_declared, augmented & globals_declared


class _ReceiverBinding(NamedTuple):
    index: int
    returns: bool
    receiver: ast.Name
    position: int | None
    key: ast.Constant | None
    forwarded: str | None
    single_lookup: bool


def _receiver_binding(node, index, mutators, helpers):
    """A direct receiver, one local lookup or a call to a known synchronous mutator."""
    args = node.args
    if node.decorator_list or args.vararg or args.kwarg or len(node.body) > 2 or getattr(node, "type_params", ()):
        return
    names = [arg.arg for arg in _parameters(args)]
    local = forwarded = key = None
    if len(node.body) == 2:
        match node.body[0]:
            case ast.Assign(targets=[ast.Name(id=local)], value=ast.Subscript() as lookup):
                pass
            case _:
                return
    returns = False
    match node.body[-1]:
        case ast.Return(value=ast.Name() | ast.Subscript()) as result:
            returns, receiver = True, result.value
        case ast.Expr(value=ast.Call() as call) | ast.Return(value=ast.Call() as call):
            func = call.func
            if isinstance(func, ast.Attribute) and func.attr in mutators:
                receiver = func.value
            elif (not local and isinstance(func, ast.Name) and func.id not in names
                  and (other := helpers.get(func.id)) and other.position is not None and not other.forwarded):
                forwarded, receiver = func.id, _helper_receiver(call, helpers)
            else:
                return
        case _:
            return
    if local:
        if not isinstance(receiver, ast.Name) or receiver.id != local:
            return
        receiver = lookup
    if isinstance(receiver, ast.Subscript) and (key := _literal_key(receiver.slice)):
        receiver = receiver.value
    if not isinstance(receiver, ast.Name) or any(
            isinstance(n, (ast.Yield, ast.YieldFrom, ast.NamedExpr)) for n in ast.walk(node.body[-1])):
        return
    pos = names.index(receiver.id) if receiver.id in names else None
    if pos is None and (key is not None or forwarded):
        return
    single = key is not None and not forwarded and sum(
        isinstance(n, ast.Name) and n.id == receiver.id for n in ast.walk(node)
    ) == 1
    return _ReceiverBinding(index, returns, receiver, pos, key, forwarded, single)


def _helper_receiver(call, helpers, *, returned=False):
    if not isinstance(call.func, ast.Name) or not (helper := helpers.get(call.func.id)):
        return
    if helper.returns != returned or any(isinstance(arg, ast.Starred) for arg in call.args):
        return
    if helper.position is None:
        return helper.receiver
    if helper.position < len(call.args):
        value = call.args[helper.position]
    else:
        value = next((kw.value for kw in call.keywords if kw.arg == helper.receiver.id), None)
    if value is not None and helper.key is not None:
        return ast.Subscript(value=value, slice=helper.key, ctx=ast.Load())
    return value


def _literal_key(node):
    if isinstance(node, ast.Constant):
        return node
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        if isinstance(node.operand, ast.Constant) and type(node.operand.value) is int:
            return ast.Constant(value=-node.operand.value)


def _definition_header(node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
    """Separate expressions in the defining scope from those in the type-parameter scope."""
    type_params = getattr(node, "type_params", ())
    if isinstance(node, ast.ClassDef):
        outer = node.decorator_list
        inner = [*node.bases, *node.keywords, *type_params]
    else:
        args = node.args
        outer = [*node.decorator_list, *args.defaults, *args.kw_defaults]
        inner = [node.returns, *(arg.annotation for arg in _parameters(args)), *type_params]
    return outer, inner, {param.name for param in type_params}


def _private_name(name: str, owner: str) -> str:
    """Match the symbol table spelling inside a class and its methods."""
    if owner and name.startswith("__") and not name.endswith("__"):
        return f"_{owner}{name}"
    return name


_SIZE = object()  # A path that reads the child itself but no particular grandchild.


class _ItemAccesses:
    """Separate a literal lookup from a read of all values or a check of keys alone."""

    def __init__(self, shallow, is_mapping):
        self.shallow, self.is_mapping = shallow, is_mapping
        self.by_name: dict[str, set | None] = {}

    def split(self, node, bound):
        """Return the receiver, optional value key and expressions still evaluated."""
        zero = isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mult)
        if zero:
            weight, node = (node.left, node.right) if isinstance(node.right, ast.Call) else (node.right, node.left)
            if not (isinstance(weight, ast.Constant) and type(weight.value) is int
                    and weight.value == 0 and isinstance(node, ast.Call)):
                return
        match node:
            case ast.Subscript(value=base, slice=index, ctx=ast.Load()) if (key := _literal_key(index)):
                if isinstance(base, ast.Name):
                    return base.id, (key.value,), ()
                if (isinstance(base, ast.Subscript) and isinstance(base.value, ast.Name)
                        and (outer := _literal_key(base.slice))):
                    return base.value.id, (outer.value, key.value), ()
            case ast.Call(func=ast.Name(id=fn), args=[arg], keywords=[]) if fn in self.shallow and fn not in bound:
                if isinstance(arg, ast.Name):
                    return arg.id, None, (node.func,)
                if isinstance(arg, ast.Subscript) and isinstance(arg.value, ast.Name) and (key := _literal_key(arg.slice)):
                    return arg.value.id, None if zero else (key.value, _SIZE), (node.func,)
            case ast.Call(func=ast.Attribute(value=ast.Name(id=name), attr=method), keywords=[]) if not zero:
                if self.is_mapping(name):
                    if method == "keys" and not node.args:
                        return name, None, ()
                    if method == "get" and node.args and isinstance(node.args[0], ast.Constant):
                        return name, (node.args[0].value,), node.args[1:]
            case ast.Compare(left=item, ops=[ast.In() | ast.NotIn()], comparators=[ast.Name(id=name)]):
                if self.is_mapping(name):
                    return name, None, (item,)


def _header_loads(expressions: Iterable[ast.AST | None], *, bound=frozenset(), include_nested_bodies=True,
                  owner: str = "", comprehension_reads: set[str] | None = None,
                  accesses: _ItemAccesses | None = None) -> set[str]:
    """Find nonlocal reads. An optional access map records literal keys or None for a whole value."""
    result = set()
    pending = [(expression, bound) for expression in expressions if expression is not None]
    while pending:
        node, bound = pending.pop()
        if isinstance(node, ast.Name):
            if isinstance(node.ctx, ast.Load) and (name := _private_name(node.id, owner)) not in bound:
                result.add(name)
                if accesses is not None:
                    accesses.by_name[name] = None
        elif accesses is not None and (parts := accesses.split(node, bound)):
            receiver, key, rest = parts
            if (name := _private_name(receiver, owner)) not in bound:
                result.add(name)
                if key is not None and (keys := accesses.by_name.setdefault(name, set())) is not None:
                    keys.add(key)
            pending.extend((expression, bound) for expression in rest)
        elif (not include_nested_bodies or accesses is not None) and isinstance(node, _SCOPES):
            outer, inner, type_names = _definition_header(node)
            pending.extend((expression, bound) for expression in outer if expression is not None)
            type_bound = bound | type_names
            pending.extend((expression, type_bound) for expression in inner if expression is not None)
            if include_nested_bodies:
                # A default can read the module item that its parameter shadows in the body.
                body_bound = type_bound if isinstance(node, ast.ClassDef) else type_bound | _function_names(node)[0]
                pending.extend((statement, body_bound) for statement in node.body)
        elif not include_nested_bodies and isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name):
            result.add(_private_name(node.target.id, owner))
            pending.append((node.value, bound))
        elif isinstance(node, ast.Lambda):
            args = node.args
            if include_nested_bodies:
                names = {arg.arg for arg in _parameters(args)}
                pending.append((node.body, bound | names))
            pending.extend((default, bound) for default in (*args.defaults, *args.kw_defaults) if default is not None)
        elif isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            generators = node.generators
            pending.append((generators[0].iter, bound))
            names = {_private_name(name.id, owner) for generator in generators for name in ast.walk(generator.target)
                     if isinstance(name, ast.Name) and isinstance(name.ctx, ast.Store)}
            inner = bound | names
            body = []
            for index, generator in enumerate(generators):
                body.append(generator.target)
                if index:
                    body.append(generator.iter)
                body.extend(generator.ifs)
            body.extend((node.key, node.value) if isinstance(node, ast.DictComp) else (node.elt,))
            if comprehension_reads is None:
                pending.extend((value, inner) for value in body)
            else:
                # Only the first iterable runs in the class namespace, even when
                # the compiler inlines a comprehension into the class body.
                comprehension_reads.update(_header_loads(body, bound=inner, include_nested_bodies=False, owner=owner))
        else:
            pending.extend((child, bound) for child in ast.iter_child_nodes(node))
    return result


def _item_accesses(reader, shallow, is_mapping):
    """Module-level defaults are evaluated separately, before the function runs."""
    accesses = _ItemAccesses(shallow, is_mapping)
    if isinstance(reader, (ast.FunctionDef, ast.AsyncFunctionDef)):
        local, _ = _function_names(reader)
        _header_loads(reader.body, bound=local, accesses=accesses)
    else:
        _header_loads([reader], accesses=accesses)
    return accesses.by_name


def _annotation_expressions(expressions: list[ast.AST | None]) -> Iterator[ast.AST | None]:
    """Inspect quoted annotations within per-expression and per-definition limits."""
    remaining_chars = 8192
    max_nodes = 256
    for expression in expressions:
        if not (isinstance(expression, ast.Constant) and isinstance(expression.value, str)):
            yield expression
            continue
        text = expression.value
        if not text or len(text) > min(4096, remaining_chars):
            continue
        remaining_chars -= len(text)
        try:
            parsed = parse_source(text, mode="eval")
        except (SyntaxError, ValueError, RecursionError, OverflowError):
            continue
        if sum(1 for _ in islice(ast.walk(parsed), max_nodes + 1)) <= max_nodes:
            yield parsed.body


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

    def bindings_after(statements: list[ast.stmt], before: set[str] | None) -> tuple[set[str] | None, set[str] | None] | None:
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
                body_exit = bindings_after(stmt.body, bound)
                else_exit = bindings_after(stmt.orelse, bound)
                if body_exit is None or else_exit is None:
                    return None
                bound = common_bindings(body_exit[0], else_exit[0])
                raised = common_bindings(raised, common_bindings(body_exit[1], else_exit[1]))
                continue
            elif isinstance(stmt, (ast.Match, ast.For, ast.With, *_TRY)):
                if isinstance(stmt, ast.Match):
                    exits = bindings_in_match(stmt, bound)
                elif isinstance(stmt, ast.For):
                    exits = bindings_in_for(stmt, bound)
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


def _unambiguous_import_spans(
    tree: ast.Module, module_bindings: Counter[str], external: list[str]
) -> Iterator[range]:
    """Yield spans that support external names without exposing a competing import."""
    if not external or "*" in module_bindings:
        return
    needed = set(external)
    candidates = []
    ambiguous_lines = set()
    for statement in tree.body:
        if not isinstance(statement, (ast.Import, ast.ImportFrom)):
            continue
        bindings = needed.intersection(alias.asname or alias.name.partition(".")[0] for alias in statement.names)
        if not bindings:
            continue
        span = range(statement.lineno, statement.end_lineno + 1)
        if any(module_bindings[name] != 1 for name in bindings):
            ambiguous_lines.update(span)
        else:
            candidates.append(span)
    # A shared physical line can expose a competing import even when this one is unique.
    yield from (span for span in candidates if ambiguous_lines.isdisjoint(span))


def _standalone_span(statements, index):
    statement = statements[index]
    following = statements[index + 1:index + 2]
    if statement.col_offset or any(node.lineno == statement.end_lineno for node in following):
        return None
    return range(statement.lineno, statement.end_lineno + 1)


def _type_checking_import_groups(
    tree: ast.Module, module_bindings: Counter[str], annotation_names: set[str]
) -> Iterator[Iterable[int]]:
    """Keep each imports-only TYPE_CHECKING block together with its guard import."""
    if not annotation_names or "*" in module_bindings:
        return
    guard_imports = {}
    for index, statement in enumerate(tree.body):
        match statement:
            case ast.ImportFrom(module="typing", level=0, names=aliases):
                if not any(alias.name == "TYPE_CHECKING" and alias.asname is None for alias in aliases):
                    continue
                guards = ["TYPE_CHECKING"]
            case ast.Import(names=aliases):
                attributes = [f"{alias.asname or alias.name}.TYPE_CHECKING" for alias in aliases if alias.name == "typing"]
                guards = [name for name in attributes if not module_bindings[name]]
            case ast.If(test=test, body=imports, orelse=[]):
                match test:
                    case ast.Name(id="TYPE_CHECKING"):
                        guard = "TYPE_CHECKING"
                    case ast.Attribute(value=ast.Name(id=name), attr="TYPE_CHECKING"):
                        guard = f"{name}.TYPE_CHECKING"
                    case _:
                        continue
                guard_import = guard_imports.get(guard)
                if guard_import is None or not all(isinstance(node, (ast.Import, ast.ImportFrom)) for node in imports):
                    continue
                bound = {alias.asname or alias.name.partition(".")[0] for node in imports for alias in node.names}
                if annotation_names.isdisjoint(bound) or any(module_bindings[name] != 1 for name in bound):
                    continue
                yield chain(guard_import, range(statement.lineno, statement.end_lineno + 1))
                continue
            case _:
                continue
        if not guards or any(module_bindings[alias.asname or alias.name.partition(".")[0]] != 1 for alias in aliases):
            continue
        if (span := _standalone_span(tree.body, index)) is not None:
            guard_imports.update(dict.fromkeys(guards, span))


def _member_imports(statement, bindings, module, member):
    if isinstance(statement, ast.Import):
        for alias in statement.names:
            name = alias.asname or alias.name
            attribute = f"{name}.{member}"
            if alias.name == module and bindings[name] == 1 and not bindings[attribute]:
                yield attribute
    elif isinstance(statement, ast.ImportFrom) and statement.level == 0 and statement.module == module:
        for alias in statement.names:
            name = alias.asname or alias.name
            if alias.name == member and bindings[name] == 1:
                yield name


def _reference_name(node):
    match node:
        case ast.Name(id=name):
            return name
        case ast.Attribute(value=ast.Name(id=name), attr=attribute):
            return f"{name}.{attribute}"
    return None


def _module_assignment_spans(
    tree: ast.Module, module_bindings: Counter[str], external: list[str]
) -> Iterator[Iterable[int]]:
    """Yield safe, stand-alone assignments that explain an external name."""
    needed = {name for name in external if module_bindings[name] == 1}
    if not needed or "*" in module_bindings:
        return
    typevar_imports = {}
    for index, statement in enumerate(tree.body):
        match statement:
            case ast.Import() | ast.ImportFrom():
                names = tuple(_member_imports(statement, module_bindings, "typing", "TypeVar"))
                if names and (span := _standalone_span(tree.body, index)) is not None:
                    typevar_imports.update(dict.fromkeys(names, span))
                continue
            case ast.Assign(targets=[ast.Name(id=name)], value=value) if name in needed:
                pass
            case _:
                continue
        span = _standalone_span(tree.body, index)
        if span is None:
            continue
        match value:
            case ast.Constant():
                pass
            case ast.Tuple(elts=items) if all(isinstance(item, ast.Constant) for item in items):
                pass
            case ast.Call(func=ast.Name(id="object"), args=[], keywords=[]) if not module_bindings["object"]:
                pass
            case ast.Call(func=factory, args=[ast.Constant(value=declared)], keywords=[]) if declared == name:
                if (import_span := typevar_imports.get(_reference_name(factory))) is not None:
                    yield chain(import_span, span)
                continue
            case _:
                continue
        yield span


def _stable_module_reference(tree, name):
    for parent in ast.walk(tree):
        if (isinstance(parent, ast.Attribute) and isinstance(parent.value, ast.Name)
                and parent.value.id == name and (parent.attr != "MappingProxyType"
                                                  or isinstance(parent.ctx, (ast.Store, ast.Del)))):
            return False
        for child in ast.iter_child_nodes(parent):
            if (isinstance(child, ast.Name) and child.id == name and isinstance(child.ctx, ast.Load)
                    and not (isinstance(parent, ast.Attribute) and parent.value is child)):
                return False
    return True


def _stable_mapping_factory(tree, factory):
    if isinstance(factory, ast.Attribute) and isinstance(factory.value, ast.Name):
        return _stable_module_reference(tree, factory.value.id)
    if isinstance(factory, ast.Name):
        return all(_stable_module_reference(tree, alias.asname or alias.name)
                   for statement in ast.walk(tree) if isinstance(statement, ast.Import)
                   for alias in statement.names if alias.name == "types")
    return False


def _literal_mapping_groups(tree, module_bindings, external):
    """Yield proven MappingProxyType literal assignments with their factory imports."""
    needed = {name for name in external if module_bindings[name] == 1}
    if not needed or "*" in module_bindings:
        return
    factories = {}
    for index, statement in enumerate(tree.body):
        if isinstance(statement, (ast.Import, ast.ImportFrom)):
            names = tuple(_member_imports(statement, module_bindings, "types", "MappingProxyType"))
            if names and (span := _standalone_span(tree.body, index)) is not None:
                factories.update(dict.fromkeys(names, span))
            continue
        if not factories:
            continue
        match statement:
            case ast.Assign(targets=[ast.Name(id=name)], value=value) if name in needed:
                pass
            case ast.AnnAssign(target=ast.Name(id=name), value=value) if name in needed:
                pass
            case _:
                continue
        match value:
            case ast.Call(func=factory, args=[ast.Dict(keys=keys, values=values)], keywords=[]):
                if not all(isinstance(item, ast.Constant) for item in chain(keys, values)):
                    continue
                import_span = factories.get(_reference_name(factory))
                span = _standalone_span(tree.body, index)
                if import_span is not None and span is not None and _stable_mapping_factory(tree, factory):
                    yield chain(import_span, span)


def _direct_helper_spans(tree, node, module_bindings, bound, external):
    """Yield one uniquely bound module function called in the target's own scope."""
    if "*" in module_bindings:
        return
    candidates = {}
    definitions = defaultdict(list)
    overload_imports = {}
    needed = set(external)
    for index, statement in enumerate(tree.body):
        if isinstance(statement, (ast.Import, ast.ImportFrom)):
            overload_imports.update((name, index) for name in _member_imports(statement, module_bindings,
                                                                              "typing", "overload"))
        if (isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)) and statement is not node
                and statement.name in needed):
            definitions[statement.name].append((index, statement))
    for name, entries in definitions.items():
        if module_bindings[name] != len(entries):
            continue
        first = entries[0][0]
        proven = {reference for _, definition in entries for decorator in definition.decorator_list
                  if (reference := _reference_name(decorator)) is not None
                  and overload_imports.get(reference, len(tree.body)) < first}
        implementation = _concrete_definition(tree, [definition for _, definition in entries], module_bindings,
                                              first=first, proven=proven)
        if implementation is not None and not implementation.decorator_list:
            if (span := _standalone_span(tree.body, entries[-1][0])) is not None:
                candidates[name] = span
    if not candidates:
        return

    blocked = set(bound)
    calls = set()
    pending = list(node.body)
    while pending:
        item = pending.pop()
        if isinstance(item, _SCOPES):
            blocked.update(name for child in ast.walk(item) if isinstance(child, ast.Global) for name in child.names)
            continue
        if isinstance(item, (ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            continue
        if isinstance(item, ast.Global):
            blocked.update(item.names)
        elif isinstance(item, ast.Call) and isinstance(item.func, ast.Name) and item.func.id in candidates:
            calls.add(item.func.id)
        pending.extend(ast.iter_child_nodes(item))
    calls.difference_update(blocked)
    if len(calls) == 1:
        yield candidates[calls.pop()]


def _is_placeholder(node):
    """Recognize a function body containing only a docstring, pass or ellipsis."""
    body = node.body[1:] if ast.get_docstring(node, clean=False) is not None else node.body
    return all(isinstance(stmt, ast.Pass) or (
        isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and stmt.value.value is Ellipsis
    ) for stmt in body)


def _concrete_definition(tree, definitions, bindings, *, first=None, proven=None):
    if not definitions:
        return None
    *signatures, implementation = definitions
    if not signatures and not implementation.decorator_list:
        return implementation
    if first is None:
        first = tree.body.index(definitions[0])
    if proven is None:
        proven = set()
        if "*" not in bindings:
            for statement in tree.body[:first]:
                proven.update(_member_imports(statement, bindings, "typing", "overload"))

    if not signatures:
        has_overload = any(_reference_name(decorator) in proven for decorator in implementation.decorator_list)
        return None if has_overload else implementation
    if (tree.body[first:first + len(definitions)] != definitions or implementation.decorator_list
            or bindings[implementation.name] != len(definitions) or _is_placeholder(implementation)):
        return None
    if all(len(node.decorator_list) == 1 and _reference_name(node.decorator_list[0]) in proven and _is_placeholder(node)
           for node in signatures):
        return implementation
    return None


_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
_TRY = (ast.Try, ast.TryStar)
