"""Python call resolution shared by search and source selection."""
from __future__ import annotations

import ast
from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass, field
from functools import cached_property
from itertools import chain

from .architecture import _lookup_module, _module, _relative_base
from .python_bindings import _scope_binding_counts

_FUNCTION = (ast.FunctionDef, ast.AsyncFunctionDef)
_SCOPE = (*_FUNCTION, ast.ClassDef, ast.Lambda)
_CALL_LEAVES = (*_SCOPE, ast.Name, ast.Constant)
_COMPREHENSION = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)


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


def _comprehension_steps(node, outer):
    """The first iterable runs outside the loop scope. Each target is assigned before filters and the body."""
    targets = _unpacked_targets(g.target for g in node.generators)
    inner = outer | {target.id for target in targets if isinstance(target, ast.Name)}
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


def _function_body_nodes(node: ast.FunctionDef | ast.AsyncFunctionDef, *, skip_comprehension_targets=False,
                         skip_direct_imports=False):
    for statement in node.body:
        if skip_direct_imports and isinstance(statement, (ast.Import, ast.ImportFrom)):
            continue
        if isinstance(statement, _SCOPE):
            yield statement
        else:
            yield from _nodes_without_nested_scope(statement, skip_comprehension_targets=skip_comprehension_targets)


def _named_binding(node: ast.AST) -> str | None:
    if isinstance(node, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)):
        return node.name
    if isinstance(node, ast.MatchMapping):
        return node.rest
    return None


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


def _imported_module(name, targets, *, relative=False):
    """A static import needs a unique module and no conflicting package along the way."""
    path, _ = _lookup_module(targets, name, relative=relative)
    if path is None:
        return None
    while "." in name:
        name = name.rpartition(".")[0]
        parent, ambiguous = _lookup_module(targets, name, relative=relative)
        if ambiguous:
            return None
        if parent:
            package, _, filename = parent.rpartition("/")
            if filename != "__init__.py" or not path.startswith(package + "/"):
                return None
    return path


def _first_write(positions, key, location):
    if key not in positions or location < positions[key]:
        positions[key] = location


def _function_locals(node: ast.FunctionDef | ast.AsyncFunctionDef, *, import_writes=None, tracked=()) -> set[str]:
    """With import tracking, collect attribute writes separately and leave direct imports to the resolver."""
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
    for item in _function_body_nodes(node, skip_comprehension_targets=True, skip_direct_imports=import_writes is not None):
        if binding := _named_binding(item):
            names.add(binding)
        elif isinstance(item, (ast.Name, ast.Attribute)) and isinstance(item.ctx, (ast.Store, ast.Del)):
            member = isinstance(item, ast.Attribute)
            if import_writes is not None and (member or item.id in tracked):
                if ordered is None:
                    ordered = _ordered_targets(node)
                if item in ordered:
                    continue
            name = _dotted_name(item) if member else item.id
            names.add(name)
            if member and import_writes is not None:
                _first_write(import_writes, name, (item.lineno, item.col_offset))
        elif item is not node and isinstance(item, (*_FUNCTION, ast.ClassDef)):
            names.add(item.name)
        elif isinstance(item, ast.Nonlocal):
            names.update(item.names)
        elif isinstance(item, ast.Import):
            names.update(alias.asname or alias.name.split(".")[0] for alias in item.names)
        elif isinstance(item, ast.ImportFrom):
            names.update(alias.asname or alias.name for alias in item.names)
    return names


def _function_calls(node: ast.FunctionDef | ast.AsyncFunctionDef, scope: _CallScope | None, *, receiver=None):
    """Yield calls with function and comprehension bindings that shadow module names."""
    local = scope.locals if scope else _function_locals(node)
    # A method receiver can still be shadowed by an iteration variable.
    local.discard(receiver)
    tracked = scope.rebindings if scope else ()
    pending = [(statement, local) for statement in reversed(node.body)]
    while pending:
        current, shadowed = pending.pop()
        if scope and scope.assignments and current in scope.assignments:
            scope.record_assignment(current)
        if tracked:
            if isinstance(current, ast.Name) and isinstance(current.ctx, (ast.Store, ast.Del)):
                if current.id in tracked and current.id not in shadowed:
                    local.add(current.id)
            elif isinstance(current, (ast.Import, ast.ImportFrom)):
                # A later direct import rebinds its own name, without restoring changed attributes.
                for alias in current.names:
                    name = alias.asname or alias.name.partition(".")[0]
                    if name in tracked:
                        local.discard(name)
        # Names, constants and operators cannot contain a call or a member write.
        if not current._fields or isinstance(current, _CALL_LEAVES):
            continue
        if isinstance(current, ast.Call):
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


# A prompt must be able to show every step that justifies a copied binding.
_MAX_ALIAS_LINES = 16


@dataclass(frozen=True)
class _Copy:
    binding: tuple[str, str, str]
    origin: _Import | None
    rows: tuple[int, ...] = ()
    member_at: ast.AST | None = None


def _assignments(block, *bindings):
    """Consider only direct, uniquely bound names with a simple name or member as the source."""
    candidates = {}
    earlier = set()
    for node in block.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
        elif isinstance(node, ast.AnnAssign):
            target = node.target
        else:
            continue
        if not isinstance(target, ast.Name) or not isinstance(node.value, (ast.Name, ast.Attribute)):
            continue
        # Most assignments copy ordinary values. Avoid a second scope walk for those functions.
        name = _dotted_name(node.value)
        parent = name.rpartition(".")[0]
        if name and (name in earlier or parent in earlier or any(name in b or parent in b for b in bindings)):
            candidates[node] = target.id
            earlier.add(target.id)
    if not candidates:
        return {}
    counts, external = _scope_binding_counts(block.body, [])
    if counts["*"]:
        return {}
    for node in block.body:
        if isinstance(node, ast.Nonlocal):
            external.update(node.names)
    return {node: name for node, name in candidates.items() if counts[name] == 1 and name not in external}


def _copy_value(statement, lookup):
    """A namespace stays live. Copying a member instead captures its value at the assignment."""
    name = _dotted_name(statement.value)
    source = lookup(name)
    if source is None and "." in name:
        prefix, _, member = name.rpartition(".")
        owner = lookup(prefix)
        if owner and owner.binding[0] == "module":
            source = _Copy(("definition", owner.binding[1], member), owner.origin, owner.rows, statement)
    if source is None or len(source.rows) + statement.end_lineno - statement.lineno + 1 > _MAX_ALIAS_LINES:
        return None
    rows = (*source.rows, *range(statement.lineno, statement.end_lineno + 1))
    return _Copy(source.binding, source.origin, rows, source.member_at)


@dataclass
class _Bindings:
    names: dict[str, tuple[str, str, str]]
    writes: dict[str, tuple[int, int]]
    imports: dict[str, list[_Import]]
    copies: dict[str, _Copy] = field(default_factory=dict)

    def _binding(self, name):
        if alias := self.copies.get(name):
            return alias.binding
        return self.names.get(name)

    @cached_property
    def changed(self):
        return _written_members(self.writes, self._binding)

    def collect_copies(self, tree):
        assignments = _assignments(tree, self.names)
        if not assignments:
            return
        # Module code runs in order. A later declaration cannot back an earlier copy.
        available = {}

        def lookup(name):
            prefix = name
            while "." in prefix:
                first = self.writes.get(prefix)
                if first and first < (statement.lineno, statement.col_offset):
                    return None
                prefix = prefix.rpartition(".")[0]
            return available.get(name)

        for statement in tree.body:
            if isinstance(statement, _FUNCTION):
                if binding := self.names.get(statement.name):
                    available[statement.name] = _Copy(binding, None)
            elif isinstance(statement, (ast.Import, ast.ImportFrom)):
                for part in statement.names:
                    name = part.asname or part.name
                    if binding := self.names.get(name):
                        available[name] = _Copy(binding, _Import(binding, statement, part, False))
            elif statement in assignments:
                if value := _copy_value(statement, lookup):
                    name = assignments[statement]
                    self.copies[name] = available[name] = value

        # Include writes through other copies of the same module before checking captures.
        for name, value in list(self.copies.items()):
            if value.binding[0] != "definition" or not value.origin:
                continue
            capture = value.member_at or value.origin.statement
            first = self.changed.get(value.binding[1:])
            if first and first < (capture.lineno, capture.col_offset):
                del self.copies[name]


def _module_bindings(path, tree, definitions, targets):
    """Resolve simple, unique module bindings; invalid or competing bindings stay unknown."""
    bindings = {}
    packages = defaultdict(list)
    writes = {}
    module = _module(path)
    wildcard = False

    def add(name, value):
        # Repeated imports can name the same external object. Never coalesce
        # definitions in this file, conflicting imports or unresolved bindings.
        if name in bindings and (not value or value[1] == path or bindings[name] != value):
            value = None
        bindings[name] = value

    for statement in tree.body:
        # Function writes are handled by _function_locals and _function_calls. Folding them
        # into the import here would hide calls made before a later assignment.
        if isinstance(tree, _FUNCTION) and not isinstance(statement, (ast.Import, ast.ImportFrom)):
            continue
        if isinstance(statement, _FUNCTION):
            add(statement.name, ("definition", path, statement.name))
        elif isinstance(statement, ast.ClassDef):
            add(statement.name, None)
        elif isinstance(statement, ast.Import):
            for alias in statement.names:
                if not alias.asname:
                    packages[alias.name.partition(".")[0]].append(alias.name)
                else:
                    dest = _imported_module(alias.name, targets)
                    add(alias.asname, ("module", dest, "") if dest else None)
        elif isinstance(statement, ast.ImportFrom):
            base = _relative_base(path, module, statement)
            relative = bool(statement.level)
            parent, ambiguous = _lookup_module(targets, base, relative=relative) if base else (None, False)
            if parent and _imported_module(base, targets, relative=relative) is None:
                ambiguous = True
            for alias in statement.names:
                if alias.name == "*":
                    wildcard = True
                    continue
                bound = alias.asname or alias.name
                options = []
                if base and not ambiguous:
                    if parent and (parent, alias.name) in definitions:
                        options.append(("definition", parent, alias.name))
                    child = _imported_module(base + "." + alias.name, targets, relative=relative)
                    if child:
                        options.append(("module", child, ""))
                add(bound, options[0] if len(options) == 1 else None)
        else:
            for item in _nodes_without_nested_scope(statement, module_bindings=True):
                if binding := _named_binding(item):
                    add(binding, None)
                elif isinstance(item, ast.Name) and isinstance(item.ctx, (ast.Store, ast.Del)):
                    add(item.id, None)
                elif isinstance(item, ast.Attribute) and isinstance(item.ctx, (ast.Store, ast.Del)):
                    _first_write(writes, _dotted_name(item), (item.lineno, item.col_offset))
                elif isinstance(item, (ast.Import, ast.ImportFrom)):
                    for alias in item.names:
                        if alias.name == "*":
                            wildcard = True
                        else:
                            add(alias.asname or alias.name.split(".")[0], None)
                elif isinstance(item, (*_FUNCTION, ast.ClassDef)):
                    add(item.name, None)
    if wildcard:
        return _Bindings({}, writes, _import_origins(tree, {}))
    # Imports of sibling modules can share a package. Any other binding of
    # that root makes the entire chain uncertain.
    for root, modules in packages.items():
        if root in bindings:
            del bindings[root]
            continue
        for name in modules:
            dest = _imported_module(name, targets)
            if dest:
                add(name, ("module", dest, ""))
    unique = {name: value for name, value in bindings.items() if value is not None}
    result = _Bindings(unique, writes, _import_origins(tree, unique))
    if isinstance(tree, ast.Module):
        result.collect_copies(tree)
    return result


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


def _import_origins(block, names):
    """Retain the origin of each import, including unresolved names that rule out an outer binding."""
    local = isinstance(block, _FUNCTION)
    imports = {}
    for node in block.body:
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        for alias in node.names:
            name = alias.asname or alias.name
            imports.setdefault(name, []).append(_Import(names.get(name), node, alias, local))
            # A dotted import also binds its root, never the bare name of its last component.
            if "." in name:
                imports.setdefault(name.partition(".")[0], [_Import(None, node, alias, local)])
    return imports


def _written_members(writes, resolve, shadowed=()):
    """Key an attribute write by its imported file and member, independent of alias spelling."""
    modified = {}
    for name, location in writes.items():
        if "." not in name or name.partition(".")[0] in shadowed:
            continue
        prefix = name.rpartition(".")[0]
        while prefix:
            binding = resolve(prefix)
            if binding:
                _, path, owner = binding
                member = name[len(prefix) + 1:]
                _first_write(modified, (path, f"{owner}.{member}" if owner else member), location)
                break
            prefix = prefix.rpartition(".")[0]
    return modified


class _CallScope:
    """Resolve calls against the same imports and member changes for search and prompt selection."""

    def __init__(self, module, path, function, index):
        self.module = module
        self.exports = index.exports
        self.copies = {}
        has_import = False
        self.rebindings = set()
        for statement in function.body:
            if isinstance(statement, ast.Global):
                # A dotted import names the full module but binds its root in the global scope.
                self.rebindings.update(n for n in statement.names
                                       if n in module.names or n in module.imports or n in module.copies)
            elif isinstance(statement, (ast.Import, ast.ImportFrom)):
                has_import = True
        self.imports = index.bindings(path, function).imports if has_import else {}
        self.assignments = _assignments(function, module.names, module.copies, self.imports)
        self.rebindings.update(self.imports)
        writes = {}
        self.locals = _function_locals(function, import_writes=writes, tracked=self.rebindings)
        self.rebindings.difference_update(self.locals)
        self.changed = _written_members(writes, self._binding, self.locals)
        # Conditional writes through a local alias cannot be keyed by module until it is bound.
        self.pending_writes = {}
        if self.assignments:
            for member, position in writes.items():
                root = member.partition(".")[0]
                if root in self.locals:
                    self.pending_writes.setdefault(root, {})[member] = position
        # Until the first import, even an attribute write on a parameter belongs
        # to the argument. The import statement releases its root in _function_calls.
        self.locals.update(name for name in self.imports if "." not in name)

    def copied(self, name):
        if name in self.copies:
            return self.copies[name]
        if name not in self.imports and name not in self.locals:
            return self.module.copies.get(name)
        return None

    def record_assignment(self, statement):
        def lookup(name):
            if self.shadowed(name, self.locals):
                return None
            if alias := self.copied(name):
                return alias
            binding = self.resolve(name, statement)
            if binding:
                return _Copy(binding, self.origin(name, statement))
            return None

        value = _copy_value(statement, lookup)
        if not value:
            return
        if value.member_at is statement and self.overwritten(*value.binding[1:]):
            return
        name = self.assignments[statement]
        self.copies[name] = value
        self.locals.discard(name)
        if pending := self.pending_writes.get(name):
            self._record_writes(pending)

    def _record_writes(self, writes):
        for key, location in _written_members(writes, self._binding).items():
            _first_write(self.changed, key, location)

    def record_member(self, target, shadowed):
        # Record ordered writes once, both by spelling and by the imported object's identity.
        member = _dotted_name(target)
        if not member or member in self.locals or member.partition(".")[0] in shadowed:
            return
        self.locals.add(member)
        self._record_writes({member: (target.lineno, target.col_offset)})

    def origin(self, name, call=None):
        if alias := self.copied(name):
            return alias.origin
        local = name.partition(".")[0] in self.imports
        origins = (self.imports if local else self.module.imports).get(name)
        if not origins:
            return None
        if not local or call is None or len(origins) == 1:
            return origins[-1]
        # A second import captures the object again. Use the one in effect at
        # the call, retaining a later first import to shadow any outer name.
        end = bisect_right(origins, (call.lineno, call.col_offset),
                           key=lambda o: (o.statement.end_lineno, o.statement.end_col_offset))
        return origins[max(0, end - 1)]

    def _binding(self, name, call=None):
        if alias := self.copied(name):
            return alias.binding
        if name.partition(".")[0] in self.imports:
            origin = self.origin(name, call)
            return origin.at(call) if origin else None
        return self.module.names.get(name)

    def resolve(self, name, call):
        if alias := self.copied(name):
            return alias.binding
        binding = self._binding(name, call)
        if not binding or binding[0] != "definition":
            return binding
        origin = self.origin(name, call)
        if origin is None:
            return binding
        # A direct import keeps the object bound at that statement. A subsequent
        # assignment to the module attribute doesn't change the imported object.
        key = binding[1], binding[2]
        if origin.local and key in self.module.changed:
            return None
        first = (self.changed if origin.local else self.module.changed).get(key)
        if first and first < (origin.statement.lineno, origin.statement.col_offset):
            return None
        return binding

    def shadowed(self, name, local):
        """Local imports replace the outer spelling, even if the two modules differ."""
        local_root = name.partition(".")[0] in self.imports
        while name:
            if name in local or name in self.locals:
                return True
            if name in self.module.writes:
                # Importing the same dotted module again doesn't restore a replaced package member.
                origin = self.origin(name)
                if not local_root or (origin and origin.binding and origin.binding == self.module.names.get(name)):
                    return True
            name = name.rpartition(".")[0]
        return False

    def overwritten(self, path, member, *, captured=""):
        while member and member != captured:
            if (path, member) in self.changed or (path, member) in self.module.changed:
                return True
            member = member.rpartition(".")[0]
        return False

    def function_target(self, call, local):
        """Resolve the name at the call site before following any package export."""
        func = call.func
        if isinstance(func, ast.Name) and func.id not in local:
            name = func.id
            binding = self.resolve(name, call)
            if not binding or binding[0] != "definition":
                return None
            site = binding[1], binding[2]
        elif isinstance(func, ast.Attribute):
            name = _dotted_name(func.value)
            binding = self.resolve(name, call)
            if (not binding or binding[0] != "module" or self.shadowed(f"{name}.{func.attr}", local)
                    or self.overwritten(binding[1], func.attr)):
                return None
            site = binding[1], func.attr
        else:
            return None
        # A package boundary must not reset the proof budget.
        if (exported := self.exports.get(site)) and exported.rows:
            alias = self.copied(name)
            if alias and len(alias.rows) + len(exported.rows) > _MAX_ALIAS_LINES:
                return None
        return site


@dataclass(frozen=True)
class _Export:
    target: tuple[str, str]
    origin: _Import
    rows: tuple[int, ...] = ()


def _package_exports(packages, definitions, targets):
    """Follow one package boundary, using only imports from actual definitions."""
    exports = {}
    for path, tree in packages:
        module = _module(path)
        if not module:
            continue
        bindings = _module_bindings(path, tree, definitions, targets)
        for name in chain(bindings.names, bindings.copies):
            kind, source, leaf = bindings._binding(name)
            target = source, leaf
            if (kind != "definition" or source == path or target not in definitions
                    or f"{module}.{name}" in targets or (path, name) in bindings.changed):
                continue
            if alias := bindings.copies.get(name):
                # collect_copies already checked writes at the capture statement.
                if alias.origin:
                    exports[path, name] = _Export(target, alias.origin, alias.rows)
                continue
            origin = bindings.imports[name][-1]
            statement = origin.statement
            changed = bindings.changed.get(target)
            if not changed or changed >= (statement.lineno, statement.col_offset):
                exports[path, name] = _Export(target, origin)
    return exports


class _ImportIndex:
    """Resolve module and function imports against the same authorized set of definitions."""

    def __init__(self, modules, definitions, packages):
        self.modules = modules
        self.exports = _package_exports(packages, definitions, modules)
        self.names = self.exports.keys() | definitions

    def bindings(self, path, tree):
        return _module_bindings(path, tree, self.names, self.modules)
