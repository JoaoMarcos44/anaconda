"""Keep Python import and assignment evidence at the point where a name was copied."""
from __future__ import annotations

import ast
from dataclasses import dataclass, field

from .python_bindings import _definition_header, _parameters, _scope_binding_counts


def _dotted_name(node: ast.AST) -> str:
    """The written chain of names, never a guess about the result of a call or subscript."""
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return ""
    parts.append(node.id)
    return ".".join(reversed(parts))


def _flat_kind(value):
    """Return a candidate builtin type. The caller checks for shadowed constructors."""
    match value:
        case ast.Call(func=ast.Name(id="list" | "dict" | "set"), args=[], keywords=options):
            if all(option.arg and isinstance(option.value, ast.Constant) for option in options):
                return value.func.id
        case ast.Call(func=ast.Name(id="list" | "set"), args=[ast.List(elts=items) | ast.Tuple(elts=items)], keywords=[]):
            if all(isinstance(item, ast.Constant) for item in items):
                return value.func.id
        case ast.List(elts=items) | ast.Set(elts=items):
            if all(isinstance(item, ast.Constant) for item in items):
                return "list" if isinstance(value, ast.List) else "set"
        case ast.Dict(keys=keys, values=values):
            if all(isinstance(item, ast.Constant) for item in (*keys, *values)):
                return "dict"


def _registration_targets(node, writers=()):
    """Identify functions that only store their inputs, without reading earlier values."""
    if not isinstance(node, ast.FunctionDef):
        return {}
    outer, inner, _ = _definition_header(node)
    if any(outer) or any(inner):
        # An annotation or a default can already depend on the contents.
        return {}
    params = {p.arg for p in _parameters(node.args)}
    targets = {}
    for statement in node.body:
        match statement:
            case ast.Assign(targets=[ast.Subscript(value=ast.Name(id=name), slice=key)], value=value):
                # A list store also depends on its previous size.
                args, kind = (key, value), "dict"
            case ast.Expr(value=ast.Call(func=ast.Attribute(value=ast.Name(id=name), attr="add" | "append" as method),
                                         args=[value], keywords=[])):
                args = (value,)
                kind = "list" if method == "append" else "set"
            case ast.Expr(value=ast.Call(func=ast.Name(id=name), args=args, keywords=[])) if name in writers:
                kind = None
            case _:
                return {}
        if name in params or not all(isinstance(v, ast.Name) and v.id in params for v in args):
            return {}
        if kind and targets.setdefault(name, kind) != kind:
            return {}
    return targets


def _flat_declarations(node, captured, bindings, defining, body):
    """An eager read uses its logged prefix. A registration doesn't consume earlier calls."""
    writes = _registration_targets(node)
    names = set(writes)
    if captured:
        # Another reference in the signature or body may still see later edits.
        live = {n.id for n in ast.walk(node) if isinstance(n, ast.Name) and n not in captured}
        names.update({n.id for n in captured} - live)
    for name in names:
        indices = defining.get(name)
        if not indices or len(indices) != 1 or bindings[name] != 1:
            continue
        pos = indices[0]
        if body[pos].lineno >= node.lineno:
            continue
        match body[pos]:
            case ast.Assign(targets=[ast.Name()], value=value) if kind := _flat_kind(value):
                if isinstance(value, ast.Call) and value.func.id in bindings:
                    continue
                if name not in writes or writes[name] == kind:
                    yield name, pos


def _first_write(positions, key, location):
    if key not in positions or location < positions[key]:
        positions[key] = location


@dataclass(frozen=True)
class _Import:
    binding: tuple[str, str, str] | None
    statement: ast.Import | ast.ImportFrom
    alias: ast.alias
    local: bool

    def at(self, call):
        node = self.statement
        if self.local and call is not None and (node.end_lineno, node.end_col_offset) > (call.lineno, call.col_offset):
            return None
        return self.binding


def _import_lines(origin):
    # Keep the header, the binding used here and a standalone closing parenthesis.
    # Unrelated names can crowd out the caller.
    node, alias = origin.statement, origin.alias
    numbers = {node.lineno, *range(node.lineno + 1, node.names[0].lineno),
               *range(alias.lineno, alias.end_lineno + 1)}
    if node.end_lineno > node.names[-1].end_lineno:
        numbers.add(node.end_lineno)
    return numbers


# A prompt must be able to show every step that justifies a copied binding.
_MAX_ALIAS_LINES = 16


@dataclass(frozen=True)
class _Copy:
    binding: tuple[str, str, str]
    origin: _Import | None
    # None retains an identity for writes after the complete proof no longer fits.
    rows: tuple[int, ...] | None = ()
    member_at: ast.AST | None = None


def _copy_names(node):
    """A chained assignment shares one value. Unpacking and member stores have different semantics."""
    if isinstance(node, ast.Assign):
        targets = node.targets
    elif isinstance(node, ast.AnnAssign):
        targets = (node.target,)
    else:
        return ()
    if not isinstance(node.value, (ast.Name, ast.Attribute)):
        return ()
    if len(targets) == 1:
        return (targets[0].id,) if isinstance(targets[0], ast.Name) else ()
    if all(isinstance(target, ast.Name) for target in targets):
        return tuple(target.id for target in targets)
    return ()


def _copy_candidates(statements, *bindings):
    """Find direct copies before classifying branch assignments to the same names."""
    candidates = set()
    earlier = set()
    for node in statements:
        targets = _copy_names(node)
        if not targets:
            continue
        # Most assignments copy ordinary values. Avoid a second scope walk for those functions.
        name = _dotted_name(node.value)
        parent = name.rpartition(".")[0]
        if name and (name in earlier or parent in earlier or any(name in b or parent in b for b in bindings)):
            candidates.add(node)
            earlier.update(targets)
    return candidates, earlier


def _assignments(block, candidates, earlier, imports, conditional):
    """Index stores by target so the caller sees the old value throughout the right-hand side."""
    counts, external = _scope_binding_counts(block.body, [])
    if counts["*"]:
        return {}
    # The ordered walk invalidates these names on entry to their compound statement.
    counts.subtract(conditional)
    # Track a name only if the ordered walk can account for every write. A loop,
    # unpacking or another unhandled binding leaves a nonzero count.
    # A direct local import is another ordered store. Only subtract imports
    # when every origin resolves. A dotted package root can be ambiguous.
    for name in earlier.intersection(imports):
        origins = imports[name]
        if all(origin.binding for origin in origins):
            counts[name] -= len(origins)
    stores = {}
    for node in block.body:
        if isinstance(node, ast.Nonlocal):
            external.update(node.names)
        if isinstance(node, (ast.Assign, ast.Delete)):
            targets = node.targets
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign)) and node.value is not None:
            targets = (node.target,)
        else:
            continue
        for target in targets:
            if isinstance(target, ast.Name) and target.id in earlier:
                counts[target.id] -= 1
                stores[target] = node if node in candidates else None
    return {target: source for target, source in stores.items()
            if not counts[target.id] and target.id not in external}


def _copy_value(statement, lookup):
    """A namespace stays live. Copying a member instead captures its value at the assignment."""
    name = _dotted_name(statement.value)
    source = lookup(name)
    if source is None and "." in name:
        prefix, _, member = name.rpartition(".")
        owner = lookup(prefix)
        if owner and owner.binding[0] == "module":
            source = _Copy(("definition", owner.binding[1], member), owner.origin, owner.rows, statement)
    if source is None:
        return None
    rows = None
    if source.rows is not None and len(source.rows) + statement.end_lineno - statement.lineno + 1 <= _MAX_ALIAS_LINES:
        rows = (*source.rows, *range(statement.lineno, statement.end_lineno + 1))
    return _Copy(source.binding, source.origin, rows, source.member_at)


def _written_member(name, resolve):
    """Key a write by its imported file and member, independent of alias spelling."""
    prefix = name.rpartition(".")[0]
    while prefix:
        binding = resolve(prefix)
        if binding:
            _, path, owner = binding
            member = name[len(prefix) + 1:]
            return path, f"{owner}.{member}" if owner else member
        prefix = prefix.rpartition(".")[0]
    return None


@dataclass
class _BranchImports:
    """An uncertain binding can invalidate a member, but can never establish a call."""
    watched: set[str]
    stores: dict[ast.AST, str] = field(default_factory=dict)
    changes: dict[ast.stmt, list] = field(default_factory=dict)
    possible: dict[str, set] = field(default_factory=dict)

    def add(self, statement, target, name, source):
        if target is not None:
            self.stores[target] = name
        self.changes.setdefault(statement, []).append((name, source))

    def enter(self, statement, lookup):
        """Retain the incoming object and any replacements from the alternative paths."""
        names = set()
        for name, source in self.changes[statement]:
            names.add(name)
            options = self.possible.setdefault(name, set())
            if previous := lookup(name, statement):
                options.add(previous)
            if isinstance(source, str):
                options.update(self.possible.get(source, ()))
                source = lookup(source, statement)
            if source:
                options.add(source)
        return names


@dataclass
class _ModuleStep:
    """Effects of one top-level statement, including nested control flow."""
    rebound: set[str] = field(default_factory=set)
    writes: dict[str, tuple[int, int]] = field(default_factory=dict)
    branches: list[tuple[str, str]] = field(default_factory=list)


@dataclass
class _Bindings:
    names: dict[str, tuple[str, str, str]]
    writes: dict[str, tuple[int, int]]
    imports: dict[str, list[_Import]]
    # A user-defined global can hide a builtin even without a project call target.
    non_imports: set[str] = field(default_factory=set)
    first_load: dict[str, _Import] = field(default_factory=dict)
    copies: dict[str, _Copy] = field(default_factory=dict)
    changed: dict[tuple[str, str], tuple[int, int]] = field(default_factory=dict)

    def _binding(self, name):
        if alias := self.copies.get(name):
            return alias.binding
        return self.names.get(name)

    def collect_copies(self, tree, steps, sources):
        """Only export stable names. A temporary name can still supply a value or modify a module."""
        assignments = {node: names for node in steps if (names := _copy_names(node))}
        if not assignments and not self.writes:
            return
        state = _ModuleState(self)
        for statement in tree.body:
            if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
                state.forget(statement.name)
                if binding := self.names.get(statement.name):
                    state.active[statement.name] = _Copy(binding, None)
            elif isinstance(statement, (ast.Import, ast.ImportFrom)):
                for part in statement.names:
                    state.import_name(statement, part, sources.get(part))
            elif step := steps.get(statement):
                state.apply(statement, step, assignments.get(statement, ()))

        candidates = [name for names in assignments.values() for name in names if name in state.active]
        if candidates:
            counts, external = _scope_binding_counts(tree.body, [])
            for name in candidates:
                if counts[name] == 1 and name not in external:
                    self.copies[name] = state.active[name]


class _ModuleState:
    """Names visible while evaluating the module body, before its final bindings are known."""

    def __init__(self, module):
        self.module = module
        self.active = {}
        self.dotted = {}
        # A conditional binding cannot prove a call, but can still carry a member write.
        self.possible = {}

    def forget(self, name):
        self.active.pop(name, None)
        self.possible.pop(name, None)
        for path in self.dotted.pop(name, ()):
            self.active.pop(path, None)

    def import_name(self, statement, part, binding):
        name = part.asname or part.name
        if "." in name:
            # An unaliased dotted import replaces a competing root but retains its siblings.
            root = name.partition(".")[0]
            if root not in self.module.names:
                self.active.pop(root, None)
            self.possible.pop(root, None)
            self.dotted.setdefault(root, set()).add(name)
        elif part.asname or isinstance(statement, ast.ImportFrom):
            self.forget(name)
        self.active.pop(name, None)
        self.possible.pop(name, None)
        if binding and (binding[0] != "definition" or binding[1:] not in self.module.changed):
            self.active[name] = _Copy(binding, _Import(binding, statement, part, False))

    def _lookup(self, name, statement):
        prefix = name
        while "." in prefix:
            first = self.module.writes.get(prefix)
            if first and first < (statement.lineno, statement.col_offset):
                return None
            prefix = prefix.rpartition(".")[0]
        return self.active.get(name)

    def _binding(self, name):
        alias = self.active.get(name)
        return alias.binding if alias else None

    def _remember_module(self, target, source):
        paths = self.possible.get(source, frozenset())
        binding = self._binding(source)
        if binding and binding[0] == "module":
            paths = paths | {binding[1]}
        if paths:
            self.possible[target] = self.possible.get(target, frozenset()) | paths

    def _record_writes(self, writes):
        changed = self.module.changed
        for name, position in writes.items():
            if key := _written_member(name, self._binding):
                _first_write(changed, key, position)
            root, _, member = name.partition(".")
            for path in self.possible.get(root, ()):
                _first_write(changed, (path, member), position)

    def apply(self, statement, step, targets):
        conditional = isinstance(statement, (ast.If, ast.Match, ast.For, ast.AsyncFor, ast.While,
                                             ast.Try, ast.TryStar, ast.With, ast.AsyncWith))
        if conditional and self.module.writes:
            for name in step.rebound:
                self._remember_module(name, name)
            for name, source in step.branches:
                self._remember_module(name, source)
        if step.writes:
            self._record_writes(step.writes)
        # Evaluate the right side before invalidating a spelling on the left.
        value = possible = None
        if targets:
            value = _copy_value(statement, lambda name: self._lookup(name, statement))
            possible = self.possible.get(_dotted_name(statement.value))
        for name in step.rebound:
            paths = self.possible.get(name) if conditional else None
            self.forget(name)
            if paths:
                self.possible[name] = paths
        if value and (value.member_at is not statement or value.binding[1:] not in self.module.changed):
            for target in targets:
                self.active[target] = value
        elif possible:
            for target in targets:
                self.possible[target] = possible
