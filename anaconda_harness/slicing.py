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


_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
_LOOPS = (ast.For, ast.AsyncFor, ast.While)
_TRY = (ast.Try, ast.TryStar)
_BLOCKS = {"body", "orelse", "handlers", "finalbody", "cases"}


class StatementGraph:
    def __init__(self, tree):
        items = sorted((n for n in ast.walk(tree) if isinstance(n, (ast.stmt, ast.ExceptHandler))),
                       key=lambda n: (n.lineno, n.col_offset, n.end_lineno, n.end_col_offset))
        if len(items) > 2048:
            raise ValueError("O arquivo excede o limite de 2048 instruções para fatiamento.")
        self.ids = {n: i for i, n in enumerate(items)}
        self.nodes = items
        self.pred = defaultdict(set)
        self.parent, self.owner, self.reads, self.defs, self.end = {}, {}, {}, {}, {}
        self.parameters = {}
        self.approximate = set()
        self.entries = set()
        self.entries.update(self._suite(tree.body, (), None, None, None))

    def _header(self, node, i):
        fields = []
        for name, value in ast.iter_fields(node):
            if name in _BLOCKS:
                continue
            fields.extend(value if isinstance(value, list) else [value])
        expressions = [n for f in fields if isinstance(f, ast.AST) for n in ast.walk(f)]
        self.reads[i] = {n.id for n in expressions if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
        self.defs[i] = {n.id for n in expressions if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del))}
        if isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name):
            self.reads[i].add(node.target.id)
        if isinstance(node, _SCOPES):
            self.defs[i].add(node.name)
            args = getattr(node, "args", None)
            self.parameters[i] = {n.arg for n in ast.walk(args) if isinstance(n, ast.arg)} if args else set()
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            self.defs[i].update(a.asname or a.name.split(".")[0] for a in node.names)
        if isinstance(node, ast.ExceptHandler) and node.name:
            self.defs[i].add(node.name)
        compound = any(isinstance(getattr(node, field, None), list) for field in _BLOCKS)
        self.end[i] = (max([node.lineno, *(n.end_lineno for n in expressions if getattr(n, "end_lineno", None))])
                       if compound else node.end_lineno)

    def _suite(self, body, after, parent, owner, loop):
        following = after
        for node in reversed(body):
            i = self.ids[node]
            self.parent[i], self.owner[i] = parent, owner
            self._header(node, i)
            targets = following
            if isinstance(node, _SCOPES):
                self.entries.update(self._suite(node.body, (), i, i, None))
            elif isinstance(node, ast.If):
                targets = (*self._suite(node.body, following, i, owner, loop),
                           *self._suite(node.orelse, following, i, owner, loop))
            elif isinstance(node, _LOOPS):
                targets = (*self._suite(node.body, (i,), i, owner, (following, (i,))),
                           *self._suite(node.orelse, following, i, owner, loop))
            elif isinstance(node, (ast.With, ast.AsyncWith, ast.ExceptHandler)):
                targets = self._suite(node.body, following, i, owner, loop)
            elif isinstance(node, _TRY):
                self.approximate.add("exception_flow")
                tail = self._suite(node.finalbody, following, i, owner, loop)
                normal = self._suite(node.orelse, tail, i, owner, loop)
                targets = list(self._suite(node.body, normal, i, owner, loop))
                for handler in node.handlers:
                    targets.extend(self._suite([handler], tail, i, owner, loop))
            elif isinstance(node, ast.Match):
                self.approximate.add("match_guards")
                targets = list(following)
                for case in node.cases:
                    targets.extend(self._suite(case.body, following, i, owner, loop))
            elif isinstance(node, (ast.Return, ast.Raise)):
                targets = ()
            elif isinstance(node, (ast.Break, ast.Continue)) and loop:
                targets = loop[int(isinstance(node, ast.Continue))]
            for target in targets:
                self.pred[target].add(i)
            following = (i,)
        return following

    def slice(self, line):
        criteria = [i for i, n in enumerate(self.nodes) if n.lineno <= line <= self.end[i]]
        if not criteria:
            raise ValueError("Escolha uma linha que contenha uma instrução Python.")
        selected, edges, unresolved = set(), set(), set()
        pending = list(criteria)
        global_defs = defaultdict(set)
        for i, names in self.defs.items():
            if self.owner[i] is None:
                for name in names:
                    global_defs[name].add(i)
        steps = 0
        while pending:
            target = pending.pop()
            if target in selected:
                continue
            selected.add(target)
            parent = self.parent[target]
            if parent is not None:
                relation = "contains" if parent == self.owner[target] else "controls"
                edges.add((parent, target, relation))
                pending.append(parent)
            for name in sorted(self.reads[target]):
                origins, visited = set(), set()
                previous = list(self.pred[target])
                entry = target in self.entries or not previous
                while previous:
                    node = previous.pop()
                    if node in visited:
                        continue
                    visited.add(node)
                    steps += 1
                    if steps > 150_000:
                        raise ValueError("O fatiamento excedeu o limite de fluxo. Selecione um escopo menor.")
                    if name in self.defs[node]:
                        origins.add(node)
                    if name not in self.defs[node] or isinstance(self.nodes[node], (ast.For, ast.AsyncFor)):
                        entry |= node in self.entries or not self.pred[node]
                        previous.extend(self.pred[node])
                owner = self.owner[target]
                if entry and owner is not None:
                    if name in self.parameters[owner]:
                        origins.add(owner)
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
        for target in selected:
            edges.update((p, target, "flow") for p in self.pred[target] if p in selected)
        numbers = sorted({n for i in selected for n in range(self.nodes[i].lineno, self.end[i] + 1)})
        return numbers, {"nodes": [{"id": i, "type": type(self.nodes[i]).__name__, "line": self.nodes[i].lineno,
                                     "end_line": self.end[i]} for i in sorted(selected)],
                         "edges": [{"from": a, "to": b, "kind": k} for a, b, k in sorted(edges)],
                         "unresolved_names": sorted(unresolved), "approximations": sorted(self.approximate | {"intraprocedural_names", "no_alias_or_heap_tracking"})}


def slice_text(source, line):
    lines = physical_lines(source)
    if type(line) is not int or not 1 <= line <= len(lines):
        raise ValueError("Linha de fatiamento fora do arquivo.")
    try:
        numbers, graph = StatementGraph(parse_source(source)).slice(line)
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
