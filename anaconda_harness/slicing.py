"""A bounded backwards slice of Python statements, using only committed text."""
from __future__ import annotations

import ast
import builtins
import re
import symtable
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from itertools import chain, islice
import warnings

from .java_context import find_methods
from .privacy import privacy_flags
from .snapshot import inventory, read_inventory
from .typescript_context import _bounded_writers


def parse_source(source, *, mode="exec"):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)
        warnings.simplefilter("ignore", DeprecationWarning)
        # Python accepts a UTF-8 BOM on disk, but ast.parse rejects it in decoded text.
        if mode == "exec" and isinstance(source, str):
            source = source.removeprefix("\ufeff")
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


def _function_names(node: ast.FunctionDef | ast.AsyncFunctionDef) -> tuple[set[str], set[str]]:
    """Collect local bindings and direct global reads from augmented assignments."""
    args = node.args
    names = {node.name, *(arg.arg for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs))}
    if args.vararg:
        names.add(args.vararg.arg)
    if args.kwarg:
        names.add(args.kwarg.arg)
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


def _definition_header(node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
    """Separate expressions in the defining scope from those in the type-parameter scope."""
    type_params = getattr(node, "type_params", ())
    if isinstance(node, ast.ClassDef):
        outer = node.decorator_list
        inner = [*node.bases, *node.keywords, *type_params]
    else:
        args = node.args
        outer = [*node.decorator_list, *args.defaults, *args.kw_defaults]
        inner = [node.returns, *(arg.annotation for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs)),
                 args.vararg.annotation if args.vararg else None,
                 args.kwarg.annotation if args.kwarg else None, *type_params]
    return outer, inner, {param.name for param in type_params}


def _header_loads(expressions: Iterable[ast.AST | None], *, bound=frozenset(), include_nested_bodies=True) -> set[str]:
    """Find name reads from outside the local expression scopes."""
    result = set()
    pending = [(expression, bound) for expression in expressions if expression is not None]
    while pending:
        node, bound = pending.pop()
        if isinstance(node, ast.Name):
            if isinstance(node.ctx, ast.Load) and node.id not in bound:
                result.add(node.id)
        elif not include_nested_bodies and isinstance(node, _SCOPES):
            outer, inner, type_names = _definition_header(node)
            pending.extend((expression, bound) for expression in outer if expression is not None)
            type_bound = bound | type_names
            pending.extend((expression, type_bound) for expression in inner if expression is not None)
        elif not include_nested_bodies and isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name):
            result.add(node.target.id)
            pending.append((node.value, bound))
        elif isinstance(node, ast.Lambda):
            args = node.args
            if include_nested_bodies:
                names = {arg.arg for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs)}
                if args.vararg:
                    names.add(args.vararg.arg)
                if args.kwarg:
                    names.add(args.kwarg.arg)
                pending.append((node.body, bound | names))
            pending.extend((default, bound) for default in (*args.defaults, *args.kw_defaults) if default is not None)
        elif isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            generators = node.generators
            pending.append((generators[0].iter, bound))
            names = {name.id for generator in generators for name in ast.walk(generator.target)
                     if isinstance(name, ast.Name) and isinstance(name.ctx, ast.Store)}
            inner = bound | names
            for index, generator in enumerate(generators):
                pending.append((generator.target, inner))
                if index:
                    pending.append((generator.iter, inner))
                pending.extend((condition, inner) for condition in generator.ifs)
            values = (node.key, node.value) if isinstance(node, ast.DictComp) else (node.elt,)
            pending.extend((value, inner) for value in values)
        else:
            pending.extend((child, bound) for child in ast.iter_child_nodes(node))
    return result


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


def _unbound_class_reads(node: ast.ClassDef, names: set[str]) -> set[str] | None:
    """Find simple class-namespace reads that can fall through to the module."""
    # A custom namespace or compiler-supplied class attributes can already contain a name.
    if node.bases or node.keywords or any(name.startswith("__") and name.endswith("__") for name in names):
        return None
    unbound = set()
    visits_left = None

    def record_read(value: ast.expr | None, bound: set[str]) -> bool:
        if value is None or isinstance(value, ast.Constant):
            return True
        if not isinstance(value, ast.Name):
            return False
        if value.id in names and value.id not in bound:
            unbound.add(value.id)
        return True

    def record_raise(value: ast.expr | None, bound: set[str]) -> bool:
        if not isinstance(value, ast.Call):
            return record_read(value, bound)
        operands = (value.func, *value.args, *(keyword.value for keyword in value.keywords))
        return all(record_read(operand, bound) for operand in operands)

    def common_bindings(first: set[str] | None, second: set[str] | None) -> set[str] | None:
        # An unreachable exit contributes no paths. Copy live bindings before further writes.
        if first is None:
            return second.copy() if second is not None else None
        return first if second is None else first & second

    def bindings_in_match(stmt: ast.Match, before: set[str]):
        if not record_read(stmt.subject, before):
            return None
        raised = before if isinstance(stmt.subject, ast.Name) and stmt.subject.id not in before else None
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
            matched = pending | {pattern.name} if pattern.name is not None else pending
            next_case = pending if can_fail else None
            if case.guard is not None:
                if not record_read(case.guard, matched):
                    return None
                if isinstance(case.guard, ast.Name):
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
            types = handler.type.elts if isinstance(handler.type, ast.Tuple) else (handler.type,)
            if not all(record_read(exception_type, failed) for exception_type in types):
                return None
            if handler.type is not None:
                # Matching can raise or leave the exception unhandled.
                raised = common_bindings(raised, failed)
            entry = failed | {handler.name} if handler.name is not None else failed
            handled = bindings_after(handler.body, entry)
            if handled is None:
                return None
            if handler.name is not None:
                for exit_bindings in handled:
                    if exit_bindings is not None:
                        exit_bindings.discard(handler.name)
            completed, failed_in_handler = handled
            normal = common_bindings(normal, completed)
            raised = common_bindings(raised, failed_in_handler)
            if group:
                # A completed handler can still leave an unmatched subgroup to propagate.
                raised = common_bindings(raised, completed)
        return normal, raised

    def bindings_in_finally(statements: list[ast.stmt], normal: set[str] | None, raised: set[str] | None):
        nonlocal visits_left
        from_normal = bindings_after(statements, normal)
        if from_normal is None:
            return None
        if normal == raised:
            from_exception = from_normal
        else:
            if visits_left is None and normal is not None and raised is not None:
                # Until the first replay, each statement can be visited at most once.
                visits_left = 4 * sum(isinstance(item, ast.stmt) for item in ast.walk(node))
            from_exception = bindings_after(statements, raised)
        if from_exception is None:
            return None
        completed, raised_in_cleanup = from_normal
        # Cleanup can finish and resume the original exception or replace it with another.
        resumed, replaced = from_exception
        return completed, common_bindings(raised_in_cleanup, common_bindings(resumed, replaced))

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
            reads = ()
            writes = ()
            if isinstance(stmt, ast.Assign) and all(isinstance(t, ast.Name) for t in stmt.targets):
                reads = (stmt.value,)
                writes = tuple(target.id for target in stmt.targets)
            elif isinstance(stmt, (ast.Import, ast.ImportFrom)):
                # An import can raise before binding any of its names.
                raised = common_bindings(raised, bound)
                writes = tuple(alias.asname or alias.name.partition(".")[0] for alias in stmt.names)
            elif isinstance(stmt, ast.Delete) and all(isinstance(t, ast.Name) for t in stmt.targets):
                for target in stmt.targets:
                    if target.id not in bound:
                        raised = common_bindings(raised, bound)
                    bound.discard(target.id)
            elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                # Decorators and deferred annotations or type bounds have different evaluation rules.
                annotated = stmt.returns is not None or any(
                    isinstance(arg, ast.arg) and arg.annotation is not None for arg in ast.iter_child_nodes(stmt.args)
                )
                if stmt.decorator_list or annotated or getattr(stmt, "type_params", ()):
                    return None
                reads = (*stmt.args.defaults, *stmt.args.kw_defaults)
                writes = (stmt.name,)
            elif isinstance(stmt, ast.If):
                if not record_read(stmt.test, bound):
                    return None
                if isinstance(stmt.test, ast.Name):
                    raised = common_bindings(raised, bound)
                body_exit = bindings_after(stmt.body, bound)
                else_exit = bindings_after(stmt.orelse, bound)
                if body_exit is None or else_exit is None:
                    return None
                bound = common_bindings(body_exit[0], else_exit[0])
                raised = common_bindings(raised, common_bindings(body_exit[1], else_exit[1]))
                continue
            elif isinstance(stmt, ast.Match):
                match_exit = bindings_in_match(stmt, bound)
                if match_exit is None:
                    return None
                bound, failed = match_exit
                raised = common_bindings(raised, failed)
                continue
            elif isinstance(stmt, _TRY):
                try_exit = bindings_in_try(stmt, bound)
                if try_exit is not None and stmt.finalbody:
                    try_exit = bindings_in_finally(stmt.finalbody, *try_exit)
                if try_exit is None:
                    return None
                bound, failed = try_exit
                raised = common_bindings(raised, failed)
                continue
            elif isinstance(stmt, ast.Raise):
                if not all(record_raise(value, bound) for value in (stmt.exc, stmt.cause)):
                    return None
                raised = common_bindings(raised, bound)
                bound = None
                continue
            elif isinstance(stmt, ast.Expr):
                reads = (stmt.value,)
            elif not isinstance(stmt, (ast.Pass, ast.Global, ast.Nonlocal)):
                return None
            if not all(record_read(value, bound) for value in reads):
                return None
            if any(isinstance(value, ast.Name) and value.id not in bound for value in reads):
                raised = common_bindings(raised, bound)
            bound.update(writes)
        return bound, raised

    return unbound if bindings_after(node.body, set()) is not None else None


def _nested_body_loads(source: str, node: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str] | None:
    nodes = list(ast.walk(node))
    if not getattr(node, "type_params", ()) and not any(item is not node and isinstance(item, _SCOPES) for item in nodes):
        return None
    # Generic aliases and class-private names require separate name resolution.
    if any(getattr(item, "type_params", ()) for item in nodes if not isinstance(item, _SCOPES)):
        return None
    if any(isinstance(item, ast.ClassDef) for item in nodes) and any(
        isinstance(item, ast.Name) and item.id.startswith("__") and not item.id.endswith("__") for item in nodes
    ):
        return None

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", SyntaxWarning)
            warnings.simplefilter("ignore", DeprecationWarning)
            module = symtable.symtable(source.removeprefix("\ufeff"), "<contract>", "exec")
    except (SyntaxError, ValueError, RecursionError, OverflowError):
        return None

    pending = [(scope, set()) for scope in module.get_children()
               if scope.get_name() == node.name and scope.get_lineno() == node.lineno]
    if len(pending) != 1:
        return None

    definitions = {("class" if isinstance(item, ast.ClassDef) else "function", item.name, item.lineno): item
                   for item in nodes if isinstance(item, _SCOPES)}
    matched = set()
    result = set()
    while pending:
        scope, enclosing = pending.pop()
        kind = scope.get_type()
        kind = getattr(kind, "value", kind)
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
            owned = _header_loads(definition.body, include_nested_bodies=False)
            if isinstance(definition, ast.ClassDef) and (class_reads := owned & local):
                unbound = _unbound_class_reads(definition, class_reads)
                if unbound is None:
                    return None
                result.update(unbound)
            # Inlined comprehensions, structural annotations and augmented targets
            # can have real source reads without a corresponding reference flag.
            result.update(owned - visible)
        result.update(name for name, symbol in global_symbols.items() if symbol.is_referenced())
        pending.extend((child, enclosing if kind == "class" else visible) for child in scope.get_children())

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


def contract_source(source, name, budget, slicing=True, *, include_module=True):
    """Keep an entire named definition, including decorators, early exits and mutations."""
    rows, size, external, _ = _contract_source(source, name, budget, slicing, include_module=include_module)
    return rows, size, external


def contract_source_variants(source, name, budget):
    """Return the definition and its import-augmented slice from one lexical analysis."""
    expanded, _, external, body = _contract_source(source, name, budget, True, include_module=True, allow_full=False)
    return body, expanded, external


def _conversation_source_variants(source, name, budget):
    """The whole-file fallback fits: send the full same-file closure or nothing. Otherwise keep the bounded slice."""
    if "." in name or len(source.encode("utf-8")) <= budget:
        rows, external = _target_closure(source, name) or ({}, [])
        return rows, rows, rows, rows, external
    module, helper = {}, {}
    expanded, _, external, body = _contract_source(source, name, budget, True, include_module=True,
                                                   allow_full=False, module_variant=module, helper_variant=helper)
    return body, module or expanded, helper or expanded, expanded, external


def _contract_source(source, name, budget, slicing, *, include_module, allow_full=True, module_variant=None,
                     helper_variant=None):
    lines = physical_lines(source)
    full = dict(enumerate(lines, 1))
    tree = parse_source(source)
    definitions = [n for n in tree.body
                   if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name]
    module_bindings = _module_bindings(tree, lines)
    node = _concrete_definition(tree, definitions, module_bindings)
    if node is None:
        raise ValueError("Informe uma função Python de módulo com definição única.")
    start = min([node.lineno, *(d.lineno for d in node.decorator_list)])
    body = {i: full[i] for i in range(start, node.end_lineno + 1)}
    outer, inner, type_names = _definition_header(node)
    annotation_names = _header_loads(_annotation_expressions(inner), bound=type_names)
    header_used = _header_loads(outer) | annotation_names
    bound, augmented_globals = _function_names(node)
    used = _nested_body_loads(source, node)
    if used is None:
        used = (_header_loads(node.body) - bound) | augmented_globals
    elif node.name in bound:
        used.discard(node.name)
    builtin_names = set(vars(builtins)) - module_bindings.keys()
    external = sorted((used | header_used) - builtin_names)
    whole_size = len(source.encode("utf-8"))
    # Include module-level context for free names when it fits. A function is never cut mid-body.
    if allow_full and (not slicing or (external and include_module)) and whole_size <= budget:
        return full, whole_size, external, body
    # Only CR, LF and CRLF advance Python source line numbers. Other Unicode separators are literal text.
    original_lines = re.findall(r"[^\r\n]*(?:\r\n|\r|\n|$)", source)
    body_size = sum(len(line.encode("utf-8")) for line in original_lines[start - 1:node.end_lineno])
    if not (slicing and body_size <= budget):
        return {}, 0, external, {}
    if include_module:
        imports = {}
        module_spans = chain(_unambiguous_import_spans(tree, module_bindings, external),
                             _type_checking_import_groups(tree, module_bindings, annotation_names),
                             _module_assignment_spans(tree, module_bindings, external))
        helper_spans = _direct_helper_spans(tree, node, module_bindings, bound, external)
        for helper, spans in ((False, module_spans), (True, helper_spans)):
            for span in spans:
                added = [line for line in span if line not in imports]
                evidence_size = sum(len(original_lines[line - 1].encode("utf-8")) for line in added)
                if body_size + evidence_size <= budget:
                    if helper and added and module_variant is not None:
                        module_variant.update(sorted({**imports, **body}.items()))
                    imports.update((line, full[line]) for line in added)
                    body_size += evidence_size
        for span in _literal_mapping_groups(tree, module_bindings, external):
            added = [line for line in span if line not in imports]
            evidence_size = sum(len(original_lines[line - 1].encode("utf-8")) for line in added)
            if body_size + evidence_size <= budget:
                if added and module_variant is not None and not module_variant:
                    module_variant.update(sorted({**imports, **body}.items()))
                if added and helper_variant is not None and not helper_variant:
                    helper_variant.update(sorted({**imports, **body}.items()))
                imports.update((line, full[line]) for line in added)
                body_size += evidence_size
        if imports:
            return dict(sorted({**imports, **body}.items())), body_size, external, body
    return body, body_size, external, body


class _Unproven(Exception):
    """A target or one of its same-file dependencies has no unique, isolated definition."""


def _target_closure(source, name):
    """Return the target rows with every same-file dependency, or None when anything stays unproven."""
    try:
        return _closure_rows(source, name)
    except (_Unproven, SyntaxError, ValueError, RecursionError, OverflowError):
        return None


def _closure_rows(source, name):
    rows, used, *_ = _closure_parts(source, name)
    return rows, used


def _parsed(source):
    """Physical lines, module tree, bindings and symbol table; unproven with a wildcard import."""
    lines = physical_lines(source)
    tree = parse_source(source)
    bindings = _module_bindings(tree, lines)
    if "*" in bindings:
        raise _Unproven
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)
        warnings.simplefilter("ignore", DeprecationWarning)
        table = symtable.symtable(source.removeprefix("﻿"), "<closure>", "exec")
    return lines, tree, bindings, table


def _closure_parts(source, name):
    """Closure rows, external names, module tree, bindings, target node and its class (or None)."""
    lines, tree, bindings, table = _parsed(source)
    owner, _, member = name.rpartition(".")
    closure = _ModuleClosure(tree, bindings, lines)
    if owner:
        index, klass = _unique_class(tree, bindings, owner)
        position, method = _unique_member(klass, member)
        closure.skip = index
        used = _method_closure(closure, klass, position, method, _child_scope(table, klass))
        node = method
    else:
        klass = None
        node = _concrete_definition(tree, [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                                           and n.name == name], bindings)
        if node is None:
            raise _Unproven
        scope = _child_scope(table, node)
        closure.skip = tree.body.index(node)
        closure.rows.update(_isolated_lines(tree.body, closure.skip))
        used = _global_names(scope) | _signature_names(node)
        closure.resolve(used)
    builtin_names = set(vars(builtins)) - bindings.keys()
    rows = {line: lines[line - 1] for line in sorted(closure.rows)}
    return rows, sorted(used - builtin_names), tree, bindings, node, klass, used


def _unique_class(tree, bindings, name):
    found = [(index, node) for index, node in enumerate(tree.body) if isinstance(node, ast.ClassDef) and node.name == name]
    if len(found) != 1 or bindings[name] != 1:
        raise _Unproven
    return found[0]


def _unique_member(klass, name):
    members = _member_bindings(klass)
    found = [(index, node) for index, node in enumerate(klass.body)
             if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name]
    if len(found) != 1 or len(members.get(name, ())) != 1:
        raise _Unproven
    return found[0]


def _member_bindings(klass):
    result = defaultdict(list)
    for index, statement in enumerate(klass.body):
        counts, _ = _scope_binding_counts([statement], [])
        for bound, count in counts.items():
            if count:
                result[bound].append(index)
    return result


def _child_scope(table, node):
    found = [child for child in table.get_children()
             if child.get_name() == node.name and child.get_lineno() == node.lineno]
    if len(found) != 1:
        raise _Unproven
    return found[0]


def _global_names(scope):
    """Module names read or written by a scope and every lambda, comprehension, closure or class nested in it."""
    result, pending = set(), [scope]
    while pending:
        current = pending.pop()
        result.update(symbol.get_name() for symbol in current.get_symbols() if symbol.is_global())
        pending.extend(current.get_children())
    return result


def _signature_names(node):
    outer, inner, type_names = _definition_header(node)
    return _header_loads(outer) | _header_loads(_annotation_expressions(inner), bound=type_names)


def _node_lines(node):
    start = min([node.lineno, *(decorator.lineno for decorator in getattr(node, "decorator_list", ()))])
    return range(start, node.end_lineno + 1)


def _isolated_lines(statements, index):
    """Lines of one statement that shares no physical line with its neighbours."""
    lines = _node_lines(statements[index])
    before, after = statements[index - 1] if index else None, statements[index + 1:index + 2]
    if (before is not None and before.end_lineno >= lines.start) or any(n.lineno <= lines.stop - 1 for n in after):
        raise _Unproven
    return lines


def _load_names(node):
    return {item.id for item in ast.walk(node) if isinstance(item, ast.Name) and isinstance(item.ctx, ast.Load)}


def _mutated_roots(statement):
    """Module names whose value a top-level statement changes in place."""
    targets = []
    match statement:
        case ast.Assign(targets=items) | ast.Delete(targets=items):
            targets = items
        case ast.AugAssign(target=item) | ast.AnnAssign(target=item):
            targets = [item]
        case ast.Expr(value=ast.Call(func=ast.Attribute() as item)):
            targets = [item]
    roots = set()
    for target in targets:
        if isinstance(target, (ast.Attribute, ast.Subscript)):
            while isinstance(target, (ast.Attribute, ast.Subscript)):
                target = target.value
            if isinstance(target, ast.Name):
                roots.add(target.id)
    return roots


class _ModuleClosure:
    """Collect module statements: transitive for state and initializers, depth one for called definitions."""

    def __init__(self, tree, bindings, lines):
        self.tree, self.bindings, self.lines, self.skip = tree, bindings, lines, None
        self.rows, self.resolved = set(), set()
        self.defining, self.mutating = defaultdict(list), defaultdict(list)
        for index, statement in enumerate(tree.body):
            counts, _ = _scope_binding_counts([statement], [])
            for bound, count in counts.items():
                self.defining[bound].extend([index] * count)
            if not isinstance(statement, _SCOPES):
                for root in _mutated_roots(statement):
                    self.mutating[root].append(index)

    def resolve(self, names, *, state_only=False):
        pending = list(names)
        while pending:
            name = pending.pop()
            if name in self.resolved or not self.bindings[name]:
                continue
            indices = self.defining.get(name, [])
            if len(indices) != self.bindings[name]:
                raise _Unproven
            statements = [self.tree.body[index] for index in indices]
            if state_only and any(isinstance(item, _SCOPES) for item in statements):
                continue
            self.resolved.add(name)
            for index in dict.fromkeys([*indices, *self.mutating.get(name, ())]):
                if index != self.skip:
                    pending.extend(self.include(index))

    def include(self, index):
        """Add one module statement and return the names it needs transitively."""
        statement = self.tree.body[index]
        self.rows.update(_isolated_lines(self.tree.body, index))
        if isinstance(statement, _SCOPES):
            self.resolve(_load_names(statement) - _signature_names(statement), state_only=True)
            return _signature_names(statement)
        return _load_names(statement)


_BODY_FIELDS = ("body", "orelse", "handlers", "finalbody", "cases")
_OPENING = re.compile(r"(?:else|finally)\s*:")


def _start(node):
    return node.pattern.lineno if isinstance(node, ast.match_case) else _node_lines(node).start


def _opening(start, end, lines):
    """Header lines start..end without the blank or comment-only lines that trail them."""
    while end > start and lines[end - 1].strip()[:1] in ("", "#"):
        end -= 1
    return range(start, end + 1)


def _header_parts(node, lines):
    """Header lines of a compound node (definition, block, handler or case) and the expressions in them."""
    first = next(block for field in _BODY_FIELDS if (block := getattr(node, field, None)))[0]
    line = node.pattern.lineno if isinstance(node, ast.match_case) else node.lineno
    rows = _opening(_start(node), max(line, _start(first) - 1), lines)
    values = [value for field, value in ast.iter_fields(node) if field not in _BODY_FIELDS]
    return rows, [item for value in values for item in (value if isinstance(value, list) else [value])
                  if isinstance(item, ast.AST)]


def _header_lines(node, lines):
    return _header_parts(node, lines)[0]


def _receiver_attributes(klass, method):
    args = method.args
    receivers = {klass.name, *(arg.arg for arg in (*args.posonlyargs, *args.args)[:1])}
    return {item.attr for item in ast.walk(method)
            if isinstance(item, ast.Attribute) and isinstance(item.value, ast.Name) and item.value.id in receivers}


def _written_attributes(node):
    if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) or not node.args.args:
        return set()
    receiver = node.args.args[0].arg
    return {item.attr for item in ast.walk(node) if isinstance(item, ast.Attribute)
            and isinstance(item.ctx, (ast.Store, ast.Del)) and isinstance(item.value, ast.Name)
            and item.value.id == receiver}


def _attribute_writers(klass, attributes, position):
    """Methods that assign one of the given attributes on their receiver, unless the class has too many writers."""
    return _bounded_writers([(index, _written_attributes(node)) for index, node in enumerate(klass.body)
                             if index != position], attributes)


def _writes(node, receiver, attributes):
    return any(isinstance(item, ast.Attribute) and isinstance(item.ctx, (ast.Store, ast.Del))
               and isinstance(item.value, ast.Name) and item.value.id == receiver and item.attr in attributes
               for item in ast.walk(node))


def _keyword_line(block, lines):
    """The `else:`/`finally:` line that opens a block, when it stands alone above the block."""
    for number in range(_start(block[0]) - 1, 0, -1):
        text = lines[number - 1].strip()
        if _OPENING.match(text):
            return [(range(number, number + 1), [])]
        if text and not text.startswith("#"):
            break
    return []


def _write_parts(nodes, receiver, attributes, lines):
    """Statements writing the attributes, whole, with the header of every block around them."""
    for node in nodes:
        if not _writes(node, receiver, attributes):
            continue
        if not any(getattr(node, field, None) for field in _BODY_FIELDS):
            yield _node_lines(node), [node]
            continue
        yield _header_parts(node, lines)
        for field in _BODY_FIELDS:
            block = getattr(node, field, None)
            if block and field in ("orelse", "finalbody") and _writes(ast.Module(block, []), receiver, attributes):
                yield from _keyword_line(block, lines)
            yield from _write_parts(block or (), receiver, attributes, lines)


def _lean_writer(method, attributes, lines):
    """Signature rows of a writer plus its statements writing the attributes, and the names those read."""
    rows, names = set(_header_lines(method, lines)), set()
    for part_rows, nodes in _write_parts(method.body, method.args.args[0].arg, attributes, lines):
        rows.update(part_rows)
        names.update(name for node in nodes for name in _load_names(node))
    return rows, names


def _member_state(closure, klass, class_scope, attributes, position):
    """Class members the attributes name, whole; methods writing the instance ones reduced to those writes."""
    members = _member_bindings(klass)
    instance = {name for name in attributes if name not in members}
    whole = {index for name in attributes for index in members.get(name, ())}
    lean = set(_attribute_writers(klass, instance, position)) if instance else set()
    for index in members.get("__init__", ()) if instance else ():
        (lean if _written_attributes(klass.body[index]) & instance else whole).add(index)
    whole.discard(position)
    for index in sorted(whole):
        node = klass.body[index]
        closure.rows.update(_isolated_lines(klass.body, index))
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            closure.resolve(_load_names(node) - members.keys())
            continue
        closure.resolve(_signature_names(node) - members.keys())
        # Constructors initialize fields: follow them like state. Other members are called: depth one.
        closure.resolve(_global_names(_child_scope(class_scope, node)), state_only=node.name != "__init__")
    for index in sorted(lean - whole - {position}):
        node = klass.body[index]
        _isolated_lines(klass.body, index)
        rows, names = _lean_writer(node, instance, closure.lines)
        closure.rows.update(rows)
        closure.resolve(_signature_names(node) - members.keys())
        closure.resolve(names & _global_names(_child_scope(class_scope, node)), state_only=node.name != "__init__")
    return members


def _method_closure(closure, klass, position, method, class_scope):
    """Class header, members the method reaches through its receiver, field writes and module context."""
    if _standalone_span(closure.tree.body, closure.skip) is None:
        raise _Unproven
    closure.rows.update(_header_lines(klass, closure.lines))
    closure.rows.update(_isolated_lines(klass.body, position))
    members = _member_state(closure, klass, class_scope, _receiver_attributes(klass, method), position)
    header = _signature_names(klass)
    signature = _signature_names(method) - members.keys()
    used = _global_names(_child_scope(class_scope, method))
    closure.resolve(header | signature | used)
    return header | signature | used


def _member_rows(source, owner, names):
    """Class header plus only the named members: methods with their closure, attributes by what defines them."""
    lines, tree, bindings, table = _parsed(source)
    index, klass = _unique_class(tree, bindings, owner)
    closure = _ModuleClosure(tree, bindings, lines)
    closure.skip = index
    class_scope = _child_scope(table, klass)
    members = _member_bindings(klass)
    written = set().union(*map(_written_attributes, klass.body))
    methods = {name for name in names if any(isinstance(klass.body[i], (ast.FunctionDef, ast.AsyncFunctionDef))
                                             for i in members.get(name, ()))}
    attributes = names - methods
    if any(name not in members and name not in written for name in attributes):
        raise _Unproven
    for name in sorted(methods):
        position, method = _unique_member(klass, name)
        _method_closure(closure, klass, position, method, class_scope)
    if attributes:
        if _standalone_span(tree.body, index) is None:
            raise _Unproven
        closure.rows.update(_header_lines(klass, lines))
        closure.resolve(_signature_names(klass))
        _member_state(closure, klass, class_scope, attributes, None)
    return {line: lines[line - 1] for line in sorted(closure.rows)}


_CLOSURE_ERRORS = (_Unproven, SyntaxError, ValueError, RecursionError, OverflowError)


def target_closure_dependencies(source, name):
    """Target closure plus (nome, espécie, origem) for every name the target uses that this file does not define."""
    try:
        rows, external, tree, bindings, node, klass, used = _closure_parts(source, name)
        return rows, external, _unresolved_names(tree, bindings, node, klass, used)
    except _CLOSURE_ERRORS:
        return None


def dependency_rows(source, name, membros: frozenset[str] | None = None):
    """A function, Classe.membro, class (only `membros` when given and proven) or module constant with its
    same-file closure; {} when unproven."""
    if "." in name:
        rows = (_target_closure(source, name) or ({},))[0]
        owner, _, member = name.rpartition(".")
        return rows or _proven_members(source, owner, frozenset({member})) or {}
    if membros:
        rows = _proven_members(source, name, frozenset(membros))
        if rows:
            return rows
    try:
        return _definition_rows(source, name)
    except _CLOSURE_ERRORS:
        return {}


def _proven_members(source, owner, names):
    try:
        return _member_rows(source, owner, names)
    except _CLOSURE_ERRORS:
        return None


def _definition_rows(source, name):
    lines = physical_lines(source)
    tree = parse_source(source)
    bindings = _module_bindings(tree, lines)
    if "*" in bindings or not name.isidentifier() or not bindings[name] or name in _import_origins(tree):
        return {}
    closure = _ModuleClosure(tree, bindings, lines)
    defining = [tree.body[index] for index in closure.defining.get(name, ())]
    if any(isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) for item in defining):
        return (_target_closure(source, name) or ({},))[0]
    closure.resolve({name})
    return {line: lines[line - 1] for line in sorted(closure.rows)}


def _import_origins(tree):
    """Module-level import bindings: name -> ("from", origem, nome original) or ("module", base, caminhos)."""
    found = defaultdict(list)
    pending = list(tree.body)
    while pending:
        statement = pending.pop()
        if isinstance(statement, ast.ImportFrom):
            origin = "." * statement.level + (statement.module or "")
            for alias in statement.names:
                found[alias.asname or alias.name].append(("from", origin, alias.name))
        elif isinstance(statement, ast.Import):
            for alias in statement.names:
                parts = alias.name.split(".")
                paths = (frozenset({alias.name}) if alias.asname
                         else frozenset(".".join(parts[:end]) for end in range(1, len(parts) + 1)))
                found[alias.asname or parts[0]].append(("module", alias.name if alias.asname else parts[0], paths))
        elif not isinstance(statement, _SCOPES):
            pending.extend(child for child in ast.iter_child_nodes(statement) if isinstance(child, ast.stmt))
    merged = {name: _merged_import(entries) for name, entries in found.items()}
    return {name: entry for name, entry in merged.items() if entry is not None}


def _merged_import(entries):
    if len({entry[:2] for entry in entries}) != 1:
        return None
    kind, origin, _ = entries[0]
    if kind == "from":
        return entries[0] if len(set(entries)) == 1 else None
    return kind, origin, frozenset().union(*(entry[2] for entry in entries))


def _unresolved_names(tree, bindings, node, klass, used):
    imports = _import_origins(tree)
    context = _UsageContext(node, klass)
    roots = [node, *(klass.bases + klass.keywords + klass.decorator_list if klass else ())]
    items = sorted({id(item): item for root in roots for item in ast.walk(root)
                    if isinstance(item, (ast.Name, ast.Attribute))}.values(),
                   key=lambda item: (item.lineno, item.col_offset, -item.end_col_offset))
    found = []
    for item in items:
        entry = (_name_entry(item, imports, bindings, used, context)
                 or _member_entry(item, imports, bindings, used, context))
        if entry and entry not in found:
            found.append(entry)
    return tuple(found)


def _free_name(name, bindings):
    return not bindings[name] and name not in vars(builtins) and not (name.startswith("__") and name.endswith("__"))


def _kind(item, name, context):
    if id(item) in context.types:
        return "tipo"
    if id(item) in context.called:
        return "tipo" if name[:1].isupper() and not name.isupper() else "chamada"
    return "constante" if name.isupper() and len(name) > 1 else "referência"


def _name_entry(item, imports, bindings, used, context):
    if isinstance(item, ast.Name):
        if not isinstance(item.ctx, ast.Load) or item.id not in used:
            return None
        origin = _name_origin(item.id, imports, bindings)
    else:
        origin = _module_member(item, imports, used)
    if origin is None:
        return None
    name, source = origin
    return name, _kind(item, name, context), source


def _name_origin(name, imports, bindings):
    entry = imports.get(name)
    if entry is not None:
        return (entry[2], entry[1]) if entry[0] == "from" else None
    return (name, "") if _free_name(name, bindings) else None


def _module_member(item, imports, used):
    """`m.f` or `pkg.mod.f` reached through `import m`/`import pkg.mod`: (f, "pkg.mod")."""
    parts, root = [], item
    while isinstance(root, ast.Attribute):
        parts.insert(0, root.attr)
        root = root.value
    entry = imports.get(root.id) if isinstance(root, ast.Name) and root.id in used else None
    if entry is None or entry[0] != "module":
        return None
    path, paths = entry[1], entry[2]
    for part in parts[:-1]:
        if f"{path}.{part}" not in paths:
            return None
        path = f"{path}.{part}"
    return None if f"{path}.{parts[-1]}" in paths else (parts[-1], path)


def _member_entry(item, imports, bindings, used, context):
    if not isinstance(item, ast.Attribute) or id(item) not in context.called:
        return None
    expression = context.receiver_type(item.value)
    if expression is None:
        return None
    if isinstance(expression, ast.Name):
        origin = _name_origin(expression.id, imports, bindings)
    else:
        origin = _module_member(expression, imports, imports.keys())
    if origin is None:
        return None
    return f"{origin[0]}.{item.attr}", "membro", origin[1]


def _type_reference(expression):
    """`T`, `m.T`, `T | None` or `Optional[T]` reduced to the `T`/`m.T` expression."""
    match expression:
        case ast.Name() | ast.Attribute():
            return expression
        case ast.BinOp(op=ast.BitOr(), left=left, right=ast.Constant(value=None)) \
             | ast.BinOp(op=ast.BitOr(), left=ast.Constant(value=None), right=left):
            return _type_reference(left)
        case ast.Subscript(value=ast.Name(id="Optional") | ast.Attribute(attr="Optional"), slice=inner):
            return _type_reference(inner)
    return None


def _constructed_type(value):
    if isinstance(value, ast.Call) and isinstance(value.func, (ast.Name, ast.Attribute)):
        name = value.func.id if isinstance(value.func, ast.Name) else value.func.attr
        if name[:1].isupper() and not name.isupper():
            return value.func
    return None


def _merge_types(pairs):
    """name -> type expression, dropping names that receive two different types."""
    result, dropped = {}, set()
    for name, expression in pairs:
        if expression is None or name in dropped:
            continue
        if name in result and ast.dump(result[name]) != ast.dump(expression):
            dropped.add(name)
            del result[name]
            continue
        result[name] = expression
    return result


class _UsageContext:
    """How the target uses each expression: type positions, calls and receivers with a known type."""

    def __init__(self, node, klass):
        self.types, self.called = set(), set()
        for item in ast.walk(node):
            self._mark(item)
        if klass is not None:
            for base in klass.bases:
                self.types.update(id(part) for part in ast.walk(base))
        self.locals = _merge_types(self._local_types(node))
        self.fields = _merge_types(_field_types(klass)) if klass is not None else {}
        self.receiver = _first_parameter(node) if klass is not None else None

    def _mark(self, item):
        annotations = []
        if isinstance(item, ast.arg):
            annotations.append(item.annotation)
        elif isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
            annotations.append(item.returns)
        elif isinstance(item, ast.AnnAssign):
            annotations.append(item.annotation)
        elif isinstance(item, ast.Call):
            self.called.add(id(item.func))
            if isinstance(item.func, ast.Name) and item.func.id in {"isinstance", "issubclass"} and len(item.args) == 2:
                annotations.append(item.args[1])
        for annotation in filter(None, annotations):
            self.types.update(id(part) for part in ast.walk(annotation))

    def _local_types(self, node):
        arguments = node.args
        for arg in (*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs):
            yield arg.arg, _type_reference(arg.annotation) if arg.annotation else None
        for item in ast.walk(node):
            if isinstance(item, ast.Assign) and len(item.targets) == 1 and isinstance(item.targets[0], ast.Name):
                yield item.targets[0].id, _constructed_type(item.value)

    def receiver_type(self, value):
        if isinstance(value, ast.Name):
            return self.locals.get(value.id)
        if isinstance(value, ast.Attribute) and isinstance(value.value, ast.Name) and value.value.id == self.receiver:
            return self.fields.get(value.attr)
        return None


def _first_parameter(node):
    arguments = (*node.args.posonlyargs, *node.args.args)
    return arguments[0].arg if arguments else None


def _field_types(klass):
    """Attribute types from class annotations and from `__init__` (annotated, typed parameter or construction)."""
    for statement in klass.body:
        if isinstance(statement, ast.AnnAssign) and isinstance(statement.target, ast.Name):
            yield statement.target.id, _type_reference(statement.annotation)
    for init in (s for s in klass.body if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef)) and s.name == "__init__"):
        receiver = _first_parameter(init)
        parameters = {arg.arg: _type_reference(arg.annotation) for arg in (*init.args.args, *init.args.kwonlyargs)
                      if arg.annotation}
        for item in ast.walk(init):
            yield from _init_assignment_types(item, receiver, parameters)


def _init_assignment_types(item, receiver, parameters):
    if isinstance(item, ast.AnnAssign):
        targets, value, annotated = [item.target], item.value, _type_reference(item.annotation)
    elif isinstance(item, ast.Assign):
        targets, value, annotated = item.targets, item.value, None
    else:
        return
    for target in targets:
        if isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) and target.value.id == receiver:
            parameter = parameters.get(value.id) if isinstance(value, ast.Name) else None
            yield target.attr, annotated or parameter or _constructed_type(value)


_SCOPES =(ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
_LOOPS = (ast.For, ast.AsyncFor, ast.While)
_TRY = (ast.Try, ast.TryStar)
_BLOCKS = {"body", "orelse", "handlers", "finalbody", "cases"}


def _header_bindings(expressions):
    """Find the names a statement binds as (certain, conditional), skipping lambda- and comprehension-local targets.

    A walrus that a short-circuit, a conditional expression, a chained comparison or a comprehension may skip
    binds its name only conditionally, unless the name is also bound certainly.
    """
    certain, conditional = set(), set()
    # Each item carries whether it is inside a lambda, inside a comprehension and where evaluation may be skipped.
    pending = [(expression, False, False, False) for expression in expressions]
    while pending:
        node, in_lambda, in_comprehension, skippable = pending.pop()
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            if not (in_lambda or in_comprehension):
                certain.add(node.id)
        elif isinstance(node, ast.NamedExpr):
            # PEP 572: assignment expressions in comprehensions bind in the enclosing scope.
            if not in_lambda and isinstance(node.target, ast.Name):
                (conditional if skippable else certain).add(node.target.id)
            pending.append((node.value, in_lambda, in_comprehension, skippable))
        elif isinstance(node, (ast.BoolOp, ast.IfExp, ast.Compare)):
            # Only the first operand, the condition or the leftmost comparison always runs.
            if isinstance(node, ast.BoolOp):
                always, rest = node.values[:1], node.values[1:]
            elif isinstance(node, ast.IfExp):
                always, rest = [node.test], [node.body, node.orelse]
            else:
                always, rest = [node.left, *node.comparators[:1]], node.comparators[1:]
            pending.extend((child, in_lambda, in_comprehension, skippable) for child in always)
            pending.extend((child, in_lambda, in_comprehension, True) for child in rest)
        elif isinstance(node, ast.Lambda):
            args = node.args
            pending.extend((default, in_lambda, in_comprehension, skippable)
                           for default in (*args.defaults, *args.kw_defaults) if default is not None)
            pending.append((node.body, True, in_comprehension, skippable))
        elif isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            first, *_ = node.generators
            pending.append((first.iter, in_lambda, in_comprehension, skippable))
            # The rest may run zero times.
            pending.extend((child, in_lambda, True, True) for child in ast.iter_child_nodes(node) if child is not first)
            pending.extend((child, in_lambda, True, True) for child in ast.iter_child_nodes(first) if child is not first.iter)
        else:
            pending.extend((child, in_lambda, in_comprehension, skippable) for child in ast.iter_child_nodes(node))
    return certain, conditional - certain


def _introducer_lines(tree, lines):
    """Map each statement of an else/finally block to the physical line of that block's keyword."""
    result = {}
    for node in ast.walk(tree):
        if not isinstance(node, (ast.If, *_LOOPS, *_TRY)):
            continue
        handlers = getattr(node, "handlers", [])
        blocks = [("else", node.orelse, (handlers or node.body)[-1])]
        if isinstance(node, _TRY):
            blocks.append(("finally", node.finalbody, (node.orelse or handlers or node.body)[-1]))
        for keyword, block, previous in blocks:
            if not block:
                continue
            # After the full extent of the previous block only blank lines, comments and the keyword line come
            # before the first statement. An elif line does not match: its nested If already carries that line.
            gap = range(previous.end_lineno + 1, block[0].lineno + 1)
            found = [n for n in gap if re.match(rf"[ \t\f]*{keyword}\b", lines[n - 1])]
            result.update(dict.fromkeys(block, found[0]) if found else {})
    return result


def _span(node):
    """Position of a statement or except clause; a case clause's header is its pattern and guard."""
    if isinstance(node, ast.match_case):
        last = node.guard or node.pattern
        return node.pattern.lineno, node.pattern.col_offset, last.end_lineno, last.end_col_offset
    return node.lineno, node.col_offset, node.end_lineno, node.end_col_offset


def _irrefutable(case):
    """A case without guard whose pattern is a wildcard or a bare capture, possibly behind as/or."""
    pattern = None if case.guard else case.pattern
    while isinstance(pattern, (ast.MatchAs, ast.MatchOr)):
        if isinstance(pattern, ast.MatchOr):
            pattern = pattern.patterns[-1]
        elif pattern.pattern is None:
            return True
        else:
            pattern = pattern.pattern
    return False


def _executed(block):
    """Statements, except clauses and case clauses run in block's scope; nested function and class bodies are skipped."""
    result, pending = [], list(block)
    while pending:
        node = pending.pop()
        result.append(node)
        if not isinstance(node, _SCOPES):
            pending.extend(child for field in _BLOCKS for child in getattr(node, field, ()))
    return result


def _jumps(block):
    """Return, raise, break and continue statements in block that can skip what follows it, at any depth.

    Nested function and class bodies are skipped; break and continue inside a loop nested in block keep their target.
    """
    found, pending = [], [(node, False) for node in block]
    while pending:
        node, looped = pending.pop()
        if isinstance(node, (ast.Return, ast.Raise)) or (isinstance(node, (ast.Break, ast.Continue)) and not looped):
            found.append(node)
        if not isinstance(node, _SCOPES):
            pending.extend((child, looped or (field == "body" and isinstance(node, _LOOPS)))
                           for field in _BLOCKS for child in getattr(node, field, ()))
    return found


def _escapes(block):
    """Kinds of return, break and continue statements that leave block; loops nested in it keep their own jumps."""
    return {type(node) for node in _jumps(block)} - {ast.Raise}


class StatementGraph:
    def __init__(self, tree, lines=()):
        items = sorted((n for n in ast.walk(tree) if isinstance(n, (ast.stmt, ast.ExceptHandler, ast.match_case))),
                       key=_span)
        if sum(not isinstance(n, ast.match_case) for n in items) > 2048:
            raise ValueError("O arquivo excede o limite de 2048 instruções para fatiamento.")
        self.ids = {n: i for i, n in enumerate(items)}
        self.nodes = items
        self.pred = defaultdict(set)
        # Edges along which the predecessor's bindings may not have happened: a case clause's failure (its captures)
        # and the exit of a for loop (its target, see loop_targets; an exhausted iterable does not rebind it).
        self.weak = set()
        self.loop_targets = {}
        # Exception flow into an except clause or finally block, indexed by name: (None or the statements inside
        # the finally block whose reads may follow it, name -> statements of the try that may raise after binding
        # it, the try statement). Every predecessor of those statements is another of them or the try statement.
        self.raises = {}
        # Each case clause's immediately preceding case of the same match, which must fail first.
        self.previous_case = {}
        self.parent, self.owner, self.reads, self.defs, self.end = {}, {}, {}, {}, {}
        # The names in defs that the statement binds only conditionally, so the walk continues behind it.
        self.maybe = {}
        self.parameters = {}
        # Each statement's previous sibling in its suite (an else suite starts after a pseudo sibling holding the
        # jumps of the block it follows), and the jump statements each sibling holds, computed on demand.
        self.previous, self.jumps = {}, {}
        self.approximate = set()
        self.entries = set()
        self.entries.update(self._suite(tree.body, (), None, None, None))
        self.introducers = {self.ids[n]: line for n, line in (_introducer_lines(tree, lines) if lines else {}).items()}
        # Decorators belong to the definition: its excerpt and its criterion range start at the first one.
        self.start = {i: n.decorator_list[0].lineno if getattr(n, "decorator_list", None) else _span(n)[0]
                      for i, n in enumerate(items)}

    def _header(self, node, i):
        fields = []
        for name, value in ast.iter_fields(node):
            if name in _BLOCKS:
                continue
            fields.extend(value if isinstance(value, list) else [value])
        roots = [f for f in fields if isinstance(f, ast.AST)]
        expressions = [n for f in roots for n in ast.walk(f)]
        self.reads[i] = _header_loads(roots)
        self.defs[i], conditional = _header_bindings(roots)
        if isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name):
            self.reads[i].add(node.target.id)
        if isinstance(node, _SCOPES):
            self.defs[i].add(node.name)
            args = getattr(node, "args", None)
            self.parameters[i] = ({n.arg for n in (*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg) if n}
                                  if args else set())
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            self.defs[i].update(a.asname or a.name.split(".")[0] for a in node.names)
        if isinstance(node, ast.ExceptHandler) and node.name:
            self.defs[i].add(node.name)
        self.maybe[i] = conditional - self.defs[i]
        self.defs[i] |= conditional
        compound = any(isinstance(getattr(node, field, None), list) for field in _BLOCKS)
        self.end[i] = (max([node.lineno, *(n.end_lineno for n in expressions if getattr(n, "end_lineno", None))])
                       if compound else node.end_lineno)

    def _case(self, case, i):
        pattern = list(ast.walk(case.pattern))
        captures = {n.name for n in pattern if isinstance(n, (ast.MatchAs, ast.MatchStar)) and n.name}
        captures.update(n.rest for n in pattern if isinstance(n, ast.MatchMapping) and n.rest)
        guard = [case.guard] if case.guard else []
        # The guard runs after the pattern bound its captures, so it reads them from the pattern itself.
        self.reads[i] = _header_loads([case.pattern]) | (_header_loads(guard) - captures)
        certain, conditional = _header_bindings(guard)
        self.defs[i] = captures | certain | conditional
        self.maybe[i] = conditional - captures - certain
        self.end[i] = _span(case)[2]

    def _bound(self, sources):
        """Index statements by the names they bind."""
        result = defaultdict(set)
        for s in sources:
            for name in self.defs[s]:
                result[name].add(s)
        return dict(result)

    def _exception_edges(self, node, i):
        """Let every statement run by the try body, at any depth, raise into the handlers and the finally block."""
        body = [self.ids[n] for n in _executed(node.body)]
        bound = self._bound(body)
        for handler in node.handlers:
            self.raises[self.ids[handler]] = (None, bound, i)
        if node.finalbody:
            # After an exception the finally block re-raises, so only reads inside it see that state, unless
            # the block returns or jumps away and swallows the exception.
            inside = None if _escapes(node.finalbody) else frozenset(self.ids[n] for n in _executed(node.finalbody))
            sources = body + [self.ids[n] for n in _executed([*node.handlers, *node.orelse])]
            self.raises[self.ids[node.finalbody[0]]] = (inside, self._bound(sources), i)

    def _incoming(self, node, target, name):
        """Predecessors of node with whether each edge is weak, and the definitions of name raised into node."""
        # A weak edge out of a for header unbinds only its loop target; out of a case clause, any capture.
        edges = [(p, (p, node) in self.weak and name in self.loop_targets.get(p, {name})) for p in self.pred[node]]
        inside, bound, header = self.raises.get(node, (False, {}, None))
        if inside is None or (inside and target in inside):
            # Exception edges are weak, so a walk through them reaches every raising statement and then the try.
            if header not in self.pred[node]:
                edges.append((header, False))
            return edges, bound.get(name, ())
        return edges, ()

    def _suite(self, body, after, parent, owner, loop, skipped=()):
        """Link body's statements; skipped are the jumps of the block before it that bypass the whole suite."""
        following = after
        lead = None
        if skipped:
            # The pseudo sibling's negative id cannot clash with a statement's; the parent owns one such suite.
            lead = ~parent
            self.jumps[lead] = tuple(self.ids[n] for n in skipped)
        previous = [lead, *(self.ids[n] for n in body[:-1])]
        for node, before in zip(reversed(body), reversed(previous)):
            i = self.ids[node]
            self.parent[i], self.owner[i], self.previous[i] = parent, owner, before
            self._header(node, i)
            targets = following
            if isinstance(node, _SCOPES):
                self.entries.update(self._suite(node.body, (), i, i, None))
            elif isinstance(node, ast.If):
                targets = (*self._suite(node.body, following, i, owner, loop),
                           *self._suite(node.orelse, following, i, owner, loop))
            elif isinstance(node, _LOOPS):
                broken = [n for n in _jumps(node.body) if not isinstance(n, ast.Continue)] if node.orelse else ()
                entered = self._suite(node.body, (i,), i, owner, (following, (i,)))
                leaving = self._suite(node.orelse, following, i, owner, loop, broken)
                if not isinstance(node, ast.While):
                    self.loop_targets[i] = _header_bindings([node.target])[0]
                    self.weak.update((i, t) for t in leaving)
                targets = (*entered, *leaving)
            elif isinstance(node, (ast.With, ast.AsyncWith, ast.ExceptHandler)):
                targets = self._suite(node.body, following, i, owner, loop)
            elif isinstance(node, _TRY):
                self.approximate.add("exception_flow")
                # A break or continue of an enclosing loop runs the finally block before reaching its target.
                jumps = _escapes([*node.body, *node.handlers, *node.orelse]) if node.finalbody and loop else ()
                resumes = (*(loop[0] if ast.Break in jumps else ()), *(loop[1] if ast.Continue in jumps else ()))
                tail = self._suite(node.finalbody, (*following, *resumes), i, owner, loop)
                normal = self._suite(node.orelse, tail, i, owner, loop, _jumps(node.body) if node.orelse else ())
                targets = list(self._suite(node.body, normal, i, owner, loop))
                for handler in node.handlers:
                    targets.extend(self._suite([handler], tail, i, owner, loop))
                self._exception_edges(node, i)
            elif isinstance(node, ast.Match):
                self.approximate.add("match_guards")
                cases = [self.ids[case] for case in node.cases]
                # A case is tried after every earlier case failed; the last one may be irrefutable.
                targets = () if _irrefutable(node.cases[-1]) else following
                for case, c in zip(reversed(node.cases), reversed(cases)):
                    self.parent[c], self.owner[c] = i, owner
                    if c != cases[0]:
                        self.previous_case[c] = cases[cases.index(c) - 1]
                    self._case(case, c)
                    for target in self._suite(case.body, following, c, owner, loop):
                        self.pred[target].add(c)
                    for target in targets:
                        self.pred[target].add(c)
                        self.weak.add((c, target))
                    targets = (c,)
            elif isinstance(node, (ast.Return, ast.Raise)):
                targets = ()
            elif isinstance(node, (ast.Break, ast.Continue)) and loop:
                targets = loop[int(isinstance(node, ast.Continue))]
            for target in targets:
                self.pred[target].add(i)
            following = (i,)
        return following

    def _skipping(self, target, taken):
        """Jumps of target's earlier siblings that no earlier call took; taken records the siblings already visited."""
        found, sibling = [], self.previous.get(target)
        # A visited sibling had every sibling before it visited too, so the walk stops there.
        while sibling is not None and sibling not in taken:
            taken.add(sibling)
            if sibling not in self.jumps:
                self.jumps[sibling] = tuple(self.ids[n] for n in _jumps([self.nodes[sibling]]))
            found.extend(self.jumps[sibling])
            sibling = self.previous.get(sibling)
        return found

    def _enclosing_origins(self, scope, name, bindings, declarations):
        """Resolve a free name in the functions around scope; class bodies are invisible to nested scopes."""
        hops = 0
        scope = self.owner[scope]
        while scope is not None:
            hops += 1
            kind, _ = declarations.get((scope, name), (None, ()))
            if not isinstance(self.nodes[scope], ast.ClassDef) and kind is not ast.Nonlocal:
                if kind is ast.Global:
                    break
                if name in self.parameters[scope]:
                    return {scope}, hops
                if bindings.get((scope, name)):
                    return set(bindings[scope, name]), hops
            scope = self.owner[scope]
        return None, hops

    def slice(self, line):
        criteria = [i for i in range(len(self.nodes)) if self.start[i] <= line <= self.end[i]]
        if not criteria:
            raise ValueError("Escolha uma linha que contenha uma instrução Python.")
        selected, edges, unresolved = set(), set(), set()
        pending = list(criteria)
        # Statements that earlier jumps may skip. Scopes selected only to hold their contents, and their ancestors,
        # are not: a guard outside the function says nothing about running the function's body.
        armed, examined, taken = set(criteria), set(), set()
        global_defs = defaultdict(set)
        for i, names in self.defs.items():
            if self.owner[i] is None:
                for name in names:
                    global_defs[name].add(i)
        # Per scope: statements binding each name, and global/nonlocal declarations (kind, statements).
        bindings, declarations = defaultdict(set), {}
        for i, names in self.defs.items():
            for name in names:
                bindings[self.owner[i], name].add(i)
        for i, node in enumerate(self.nodes):
            if isinstance(node, (ast.Global, ast.Nonlocal)):
                for name in node.names:
                    declarations.setdefault((self.owner[i], name), (type(node), set()))[1].add(i)
        steps = 0
        while pending:
            target = pending.pop()
            if target in armed and target not in examined:
                examined.add(target)
                # Each jump guards the first statement that reaches it; later siblings inherit it unrecorded.
                for jump in self._skipping(target, taken):
                    edges.add((jump, target, "controls"))
                    armed.add(jump)
                    pending.append(jump)
                if self.parent[target] not in (None, self.owner[target]):
                    armed.add(self.parent[target])
                    pending.append(self.parent[target])
            if target in selected:
                continue
            selected.add(target)
            parent = self.parent[target]
            if parent is not None:
                relation = "contains" if parent == self.owner[target] else "controls"
                edges.add((parent, target, relation))
                pending.append(parent)
            if target in self.previous_case:
                edges.add((self.previous_case[target], target, "controls"))
                pending.append(self.previous_case[target])
            for name in sorted(self.reads[target]):
                origins, visited = set(), set()
                previous, raised = self._incoming(target, target, name)
                origins.update(raised)
                entry = target in self.entries or not previous
                while previous:
                    node, weak = previous.pop()
                    # A definition reached along a weak edge (case failure, loop exit, exception) or bound only
                    # conditionally by its statement may not have happened.
                    passes = name not in self.defs[node] or name in self.maybe[node] or weak
                    if (node, True) in visited or (node, passes) in visited:
                        continue
                    visited.add((node, passes))
                    steps += 1
                    if steps > 150_000:
                        raise ValueError("O fatiamento excedeu o limite de fluxo. Selecione um escopo menor.")
                    if name in self.defs[node]:
                        origins.add(node)
                    if passes:
                        incoming, raised = self._incoming(node, target, name)
                        origins.update(raised)
                        entry |= node in self.entries or not incoming
                        previous.extend(incoming)
                owner = self.owner[target]
                if entry and owner is not None:
                    kind, declared = declarations.get((owner, name), (None, ()))
                    for declaration in declared:
                        edges.add((declaration, target, "data"))
                        pending.append(declaration)
                    local = kind is None and (name in self.parameters[owner] or bool(bindings.get((owner, name))))
                    outer = None
                    if kind is ast.Nonlocal or not (kind or local):
                        outer, hops = self._enclosing_origins(owner, name, bindings, declarations)
                        steps += hops
                        if steps > 150_000:
                            raise ValueError("O fatiamento excedeu o limite de fluxo. Selecione um escopo menor.")
                    if outer is not None:
                        origins.update(outer)
                    elif local and name in self.parameters[owner]:
                        origins.add(owner)
                    elif local and not isinstance(self.nodes[owner], ast.ClassDef):
                        # A name bound in the function is local to it: Python never looks outward for it.
                        unresolved.add(name)
                    else:
                        globals_found = global_defs[name] - {target}
                        origins.update(globals_found)
                        if not globals_found:
                            unresolved.add(name)
                if not origins or (entry and owner is None):
                    unresolved.add(name)
                for origin in origins:
                    edges.add((origin, target, "data"))
                    pending.append(origin)
                    # A function that is only the parameter's owner does not run because of what precedes its definition.
                    if name not in self.parameters.get(origin, ()):
                        armed.add(origin)
        for target in selected:
            edges.update((p, target, "flow") for p in self.pred[target] if p in selected)
        numbers = {n for i in selected for n in range(self.start[i], self.end[i] + 1)}
        numbers = sorted(numbers | {self.introducers[i] for i in selected if i in self.introducers})
        return numbers, {"nodes": [{"id": i, "type": type(self.nodes[i]).__name__, "line": _span(self.nodes[i])[0],
                                     "end_line": self.end[i]} for i in sorted(selected)],
                         "edges": [{"from": a, "to": b, "kind": k} for a, b, k in sorted(edges)],
                         "unresolved_names": sorted(unresolved), "approximations": sorted(self.approximate | {"intraprocedural_names", "no_alias_or_heap_tracking"})}


def slice_text(source, line):
    lines = physical_lines(source)
    if type(line) is not int or not 1 <= line <= len(lines):
        raise ValueError("Linha de fatiamento fora do arquivo.")
    try:
        numbers, graph = StatementGraph(parse_source(source), lines).slice(line)
    except (SyntaxError, RecursionError):
        raise ValueError("O arquivo não pôde ser analisado como Python.") from None
    selected = [{"line": n, "text": lines[n-1]} for n in numbers]
    return {"criterion": line, "lines": selected, "graph": graph,
            "source_bytes": len(source.encode("utf-8")),
            "selected_text_bytes": sum(len(row["text"].encode("utf-8")) for row in selected)}


def slice_java_text(source, line, path, repo):
    lines = physical_lines(source)
    if type(line) is not int or not 1 <= line <= len(lines):
        raise ValueError("Linha de fatiamento fora do arquivo.")
    parsed = find_methods({path: source}, (), repo, all_methods=True)
    if parsed is None:
        raise ValueError("O JDK 17 ou superior é necessário para fatiar Java.")
    methods = parsed[path]
    if methods is None:
        raise ValueError("O arquivo não pôde ser analisado como Java.")
    candidates = [(kind, span) for kind in ("*", "~") for span in methods.get(kind, ())
                  if span[0] <= line <= span[1]]
    if len(candidates) != 1:
        raise ValueError("Escolha uma linha em um único método Java; linha fora ou ambígua.")
    kind, span = candidates[0]
    if kind == "~" or methods.get("^"):
        raise ValueError("O método ou os imports compartilham linha com outro código; não é possível isolá-los.")
    spans = [*methods.get("-", ()), span]
    if any(last > len(lines) for _, last in spans):
        raise ValueError("A análise Java retornou linhas fora do arquivo.")
    numbers = sorted({number for first, last in spans for number in range(first, last + 1)})
    selected = [{"line": n, "text": lines[n - 1]} for n in numbers]
    return {"criterion": line, "lines": selected,
            "graph": {"nodes": [], "edges": [], "unresolved_names": [],
                      "approximations": ["java_method_without_dependency_analysis"]},
            "source_bytes": len(source.encode("utf-8")),
            "selected_text_bytes": sum(len(row["text"].encode("utf-8")) for row in selected)}


def committed_slice(revision, line):
    path = revision.scope
    if not path.casefold().endswith((".py", ".java")) or not revision.policy.includes(path):
        raise ValueError("Selecione um arquivo Python ou Java permitido pela política.")
    exact_java = path.casefold().endswith(".java")
    index = inventory(revision.location, path, permits=revision.policy.includes, exact_java=exact_java)
    if (index.repo, index.commit) != (revision.root, revision.commit):
        raise ValueError("O commit mudou durante o fatiamento.")
    if path not in index.entries:
        raise ValueError("Arquivo fora da seleção elegível.")
    source = read_inventory(index, [path], exact_java=exact_java).files.get(path)
    if source is None or privacy_flags({path: source}):
        raise ValueError("O arquivo não está disponível para fatiamento após a verificação de privacidade.")
    result = (slice_java_text(source, line, path, revision.root) if exact_java
              else slice_text(source, line))
    return {"path": path, "commit": revision.commit, **result}
