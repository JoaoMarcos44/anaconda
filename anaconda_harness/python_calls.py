"""Python call resolution shared by search and source selection."""
from __future__ import annotations

import ast
from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass
from itertools import chain
from typing import NamedTuple

from .architecture import _lookup_module, _module, _relative_base
from .python_aliases import (
    _MAX_ALIAS_LINES, _Bindings, _BranchImports, _Copy, _Import, _ModuleStep, _assignments,
    _copy_candidates, _copy_names, _copy_value, _dotted_name, _first_write, _written_member,
)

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

    def __init__(self, outer, targets):
        self.variables = {target.id for target in targets if isinstance(target, ast.Name)}
        if isinstance(outer, _IterationScope):
            self.variables.update(outer.variables)
            outer = outer.outer
        self.outer = outer

    def __contains__(self, name):
        return name in self.variables or name in self.outer


def _comprehension_steps(node, outer):
    """The first iterable runs outside the loop scope. Each target is assigned before filters and the body."""
    targets = _unpacked_targets(g.target for g in node.generators)
    inner = _IterationScope(outer, targets)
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


def _function_calls(node: ast.FunctionDef | ast.AsyncFunctionDef, scope: _CallScope | None, *, receiver=None):
    """Yield calls with function and comprehension bindings that shadow module names."""
    local = scope.locals if scope else _function_locals(node)
    # A method receiver can still be shadowed by an iteration variable.
    local.discard(receiver)
    tracked = scope.rebindings if scope else ()
    pending = [(statement, local) for statement in reversed(node.body)]
    while pending:
        current, shadowed = pending.pop()
        if scope:
            if scope.assignments and current in scope.assignments:
                scope.record_assignment(current)
                continue
            if scope.branches and current in scope.branches.changes:
                for name in scope.branches.enter(current, scope.visible_binding):
                    scope.copies.pop(name, None)
                    local.add(name)
            # A loop may revisit an earlier call. Invalidate possible writes for
            # the whole compound statement, using the bindings at its entry.
            if scope.pending_writes and current in scope.pending_writes:
                for target in scope.pending_writes[current]:
                    scope.record_member(target, shadowed)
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


def _module_bindings(path, tree, definitions, targets):
    """Resolve simple, unique module bindings; invalid or competing bindings stay unknown."""
    bindings = {}
    packages = defaultdict(list)
    steps = defaultdict(_ModuleStep)
    # A name can carry a module or function only after a definition, import or copy.
    tracked = set()
    sources = {}
    parents = {}
    writes = {}
    module = _module(path)
    wildcard = False

    def add(name, value, part=None):
        if part is not None:
            sources[part] = value
        if value:
            tracked.add(name)
        # Repeated imports can name the same external object. Never coalesce
        # definitions in this file, conflicting imports or unresolved bindings.
        if name in bindings and (not value or value[1] == path or bindings[name] != value):
            value = None
        bindings[name] = value

    def shadow(name):
        if name in tracked:
            steps[statement].rebound.add(name)
        add(name, None)

    for statement in tree.body:
        # Function writes are handled by _function_locals and _function_calls. Folding them
        # into the import here would hide calls made before a later assignment.
        if isinstance(tree, _FUNCTION) and not isinstance(statement, (ast.Import, ast.ImportFrom)):
            continue
        if isinstance(statement, _FUNCTION):
            add(statement.name, ("definition", path, statement.name))
        elif isinstance(statement, ast.ClassDef):
            shadow(statement.name)
        elif isinstance(statement, ast.Import):
            for alias in statement.names:
                if not alias.asname:
                    root = alias.name.partition(".")[0]
                    tracked.add(root)
                    packages[root].append(alias)
                else:
                    dest = _imported_module(alias.name, targets)
                    add(alias.asname, ("module", dest, "") if dest else None, alias)
        elif isinstance(statement, ast.ImportFrom):
            base = _relative_base(path, module, statement)
            relative = bool(statement.level)
            parent, ambiguous = _lookup_module(targets, base, relative=relative) if base else (None, False)
            if parent and _imported_module(base, targets, relative=relative) is None:
                ambiguous = True
            if parent and not ambiguous:
                # A sibling import loads the same module even when the name is a constant.
                parents[statement] = parent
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
                add(bound, options[0] if len(options) == 1 else None, alias)
        else:
            for item in _nodes_without_nested_scope(statement, module_bindings=True):
                if tracked and isinstance(item, (ast.Assign, ast.AnnAssign)) and (names := _copy_names(item)):
                    source = _dotted_name(item.value)
                    if source.partition(".")[0] in tracked:
                        tracked.update(names)
                        if item is not statement:
                            steps[statement].branches.extend((name, source) for name in names)
                if binding := _named_binding(item):
                    shadow(binding)
                elif isinstance(item, ast.Name) and isinstance(item.ctx, (ast.Store, ast.Del)):
                    shadow(item.id)
                elif isinstance(item, ast.Attribute) and isinstance(item.ctx, (ast.Store, ast.Del)):
                    member, position = _dotted_name(item), (item.lineno, item.col_offset)
                    _first_write(writes, member, position)
                    if member.partition(".")[0] in tracked:
                        _first_write(steps[statement].writes, member, position)
                elif isinstance(item, (ast.Import, ast.ImportFrom)):
                    for alias in item.names:
                        if alias.name == "*":
                            wildcard = True
                        else:
                            shadow(alias.asname or alias.name.split(".")[0])
                elif isinstance(item, (*_FUNCTION, ast.ClassDef)):
                    shadow(item.name)
    if wildcard:
        return _import_origins(tree, {}, writes, {}, {})
    # Imports of sibling modules can share a package. Any other binding of
    # that root makes the entire chain uncertain.
    competing_roots = set()
    for root, parts in packages.items():
        competing = root in bindings
        if competing:
            del bindings[root]
            if any("." in part.name for part in parts):
                competing_roots.add(root)
        for part in parts:
            dest = _imported_module(part.name, targets)
            sources[part] = ("module", dest, "") if dest else None
            if dest and not competing:
                add(part.name, sources[part])
    unique = {name: value for name, value in bindings.items() if value is not None}
    result = _import_origins(tree, unique, writes, sources, parents, competing_roots)
    if isinstance(tree, ast.Module) and steps:
        result.collect_copies(tree, steps, sources)
    return result


def _import_origins(block, names, writes, sources, parents, competing_roots=()):
    """Retain the origin of each import, including unresolved names that rule out an outer binding."""
    local = isinstance(block, _FUNCTION)
    result = _Bindings(names, writes, {})
    for node in block.body:
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        for alias in node.names:
            name = alias.asname or alias.name
            # A function reaches its direct imports in order. A module's final
            # bindings cannot tell us which object was visible between them.
            # Keep competing package roots conservative for dotted imports.
            ordered = local and "." not in name and name not in competing_roots
            origin = _Import(sources.get(alias) if ordered else names.get(name), node, alias, local)
            result.imports.setdefault(name, []).append(origin)
            if source := sources.get(alias):
                result.first_load.setdefault(source[1], origin)
            if parent := parents.get(node):
                result.first_load.setdefault(parent, origin)
            # A dotted import also binds its root, never the bare name of its last component.
            if "." in name:
                result.imports.setdefault(name.partition(".")[0], [_Import(None, node, alias, local)])
    return result


@dataclass(frozen=True)
class _Export:
    target: tuple[str, str]
    origin: _Import
    rows: tuple[int, ...] = ()


class _CallLink(NamedTuple):
    """A resolved name and the source evidence for one explicit reexport."""
    site: tuple[str, str] | None
    export: _Export | None = None
    first_load: _Import | None = None

    @property
    def target(self):
        return self.export.target if self.export else self.site


_NO_LINK = _CallLink(None)


class _CallScope:
    """Resolve calls against the same imports and member changes for search and prompt selection."""

    def __init__(self, module, path, function, index):
        self.module = module
        self.index = index
        self.copies = {}
        has_import = False
        assignments = []
        self.rebindings = set()
        for statement in function.body:
            if isinstance(statement, ast.Global):
                # A dotted import names the full module but binds its root in the global scope.
                self.rebindings.update(n for n in statement.names
                                       if n in module.names or n in module.imports or n in module.copies)
            elif isinstance(statement, (ast.Import, ast.ImportFrom)):
                has_import = True
            elif isinstance(statement, (ast.Assign, ast.AnnAssign)):
                assignments.append(statement)
        local = index.bindings(path, function) if has_import else None
        self.imports = local.imports if local else {}
        self.first_load = local.first_load if local else None
        self.path = path
        self.rebindings.update(self.imports)
        self.changed = {}
        self.pending_writes = {}
        candidates, aliases = (_copy_candidates(assignments, self.imports, module.names, module.copies)
                               if assignments else ((), ()))
        self.branches = _BranchImports(self.imports.keys() | aliases) if self.imports or aliases else None
        self.locals = _function_locals(function, scope=self)
        if self.branches and not self.branches.changes:
            self.branches = None
        conditional = self.branches.stores if self.branches else {}
        self.assignments = (_assignments(function, candidates, aliases, self.imports, conditional.values())
                            if candidates else {})
        self.reused_imports = set(conditional.values())
        if self.imports:
            self.reused_imports.update(t.id for t in self.assignments if t.id in self.imports)
            for name, origins in self.imports.items():
                if len(origins) > 1 and any(o.binding != origins[0].binding for o in origins[1:]):
                    self.reused_imports.add(name)
        self._last_assignment = self._last_value = self._last_possible = None
        self.rebindings.difference_update(self.locals)
        # Until the first import, even an attribute write on a parameter belongs
        # to the argument. The import statement releases its root in _function_calls.
        self.locals.update(name for name in self.imports if "." not in name)

    def copied(self, name):
        if name in self.copies:
            return self.copies[name]
        if name not in self.imports and name not in self.locals:
            return self.module.copies.get(name)
        return None

    def visible_binding(self, name, statement):
        if not self.shadowed(name, self.locals, statement):
            return self._binding(name, statement)
        return None

    def record_assignment(self, target):
        statement = self.assignments[target]

        def lookup(name):
            if self.shadowed(name, self.locals, statement):
                return None
            if alias := self.copied(name):
                return alias
            binding = self.resolve(name, statement)
            if binding:
                return _Copy(binding, self.origin(name, statement))
            return None

        name = target.id
        # Simple name stores of one statement are consecutive. Evaluate once before
        # the first store, even when that store replaces a name used on the right.
        if statement is not self._last_assignment:
            self._last_value = _copy_value(statement, lookup) if statement else None
            if self.branches:
                self._last_possible = self.branches.possible.get(_dotted_name(statement.value)) if statement else None
            self._last_assignment = statement
        value = self._last_value
        if self.branches:
            if self._last_possible:
                self.branches.possible[name] = self._last_possible.copy()
            else:
                self.branches.possible.pop(name, None)
        if not value or (value.member_at is statement and self.overwritten(*value.binding[1:])):
            self.copies.pop(name, None)
            self.locals.add(name)
            return
        self.copies[name] = value
        self.locals.discard(name)

    def record_member(self, target, shadowed):
        member = _dotted_name(target)
        root = member.partition(".")[0]
        if not member or member in self.locals:
            return
        if root in shadowed:
            if self.branches and not (isinstance(shadowed, _IterationScope) and root in shadowed.variables):
                for binding in self.branches.possible.get(root, ()):
                    key = _written_member(member, lambda name: binding if name == root else None)
                    if key:
                        _first_write(self.changed, key, (target.lineno, target.col_offset))
            return
        # A copied name can refer to a different module at the next statement.
        # Track the change by object identity across later uses of the same spelling.
        if root not in self.copies and root not in self.reused_imports:
            self.locals.add(member)
        if key := _written_member(member, lambda name: self._binding(name, target)):
            _first_write(self.changed, key, (target.lineno, target.col_offset))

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
        """Calls require a complete proof. Member writes only need the identity from _binding."""
        if alias := self.copied(name):
            return alias.binding if alias.rows is not None else None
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

    def shadowed(self, name, local, call):
        """Local imports replace the outer spelling, even if the two modules differ."""
        local_root = name.partition(".")[0] in self.imports
        while name:
            if name in local or name in self.locals:
                return True
            if name in self.module.writes:
                # Importing the same dotted module again doesn't restore a replaced package member.
                origin = self.origin(name, call)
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
        return self.function_link(call, local).target

    def function_link(self, call, local) -> _CallLink:
        """Return the call site and any forwarding or earlier load needed to justify it."""
        func = call.func
        if isinstance(func, ast.Name) and func.id not in local:
            name = func.id
            binding = self.resolve(name, call)
            if not binding or binding[0] != "definition":
                return _NO_LINK
            site = binding[1], binding[2]
        elif isinstance(func, ast.Attribute):
            name = _dotted_name(func.value)
            binding = self.resolve(name, call)
            if (not binding or binding[0] != "module" or self.shadowed(f"{name}.{func.attr}", local, call)
                    or self.overwritten(binding[1], func.attr)):
                return _NO_LINK
            site = binding[1], func.attr
        else:
            return _NO_LINK

        exported = self.index.export(site)
        if not exported:
            return _CallLink(site)
        # A module boundary must not reset the proof budget.
        if exported.rows:
            alias = self.copied(name)
            if alias and len(alias.rows) + len(exported.rows) > _MAX_ALIAS_LINES:
                return _NO_LINK
        if exported.target not in self.module.changed and exported.target not in self.changed:
            return _CallLink(site, exported)
        # Importing a child first initializes its package and captures its exports.
        path = site[0]
        if path.endswith("/__init__.py") and exported.target[0].startswith(path.removesuffix("__init__.py")):
            return _CallLink(site, exported)
        # An explicit import of any name loads the forwarding module once. A later
        # import sees that captured value even after the implementation has changed.
        first = self.module.first_load.get(path) or (self.first_load and self.first_load.get(path))
        if not first or (first.local and exported.target in self.module.changed):
            return _NO_LINK
        write = (self.changed if first.local else self.module.changed).get(exported.target)
        if write and write < (first.statement.lineno, first.statement.col_offset):
            return _NO_LINK
        return _CallLink(site, exported, first)


def _direct_exports(path, tree, definitions, targets):
    """Resolve one forwarding module. Its imports may only refer to real definitions."""
    module = _module(path)
    if not module or tree is None:
        return {}
    # Passing the underlying definitions here, without the index, also stops import cycles.
    bindings = _module_bindings(path, tree, definitions, targets)
    exports = {}
    for name in chain(bindings.names, bindings.copies):
        kind, source, leaf = bindings._binding(name)
        target = source, leaf
        if (kind != "definition" or source == path or target not in definitions
                or f"{module}.{name}" in targets or (path, name) in bindings.changed):
            continue
        if alias := bindings.copies.get(name):
            # collect_copies already checked writes at the capture statement.
            if alias.origin and alias.rows is not None:
                exports[name] = _Export(target, alias.origin, alias.rows)
            continue
        origin = bindings.imports[name][-1]
        statement = origin.statement
        changed = bindings.changed.get(target)
        if not changed or changed >= (statement.lineno, statement.col_offset):
            exports[name] = _Export(target, origin)
    return exports


class _ImportIndex:
    """Resolve imports against one authorized inventory, including explicit reexports."""

    def __init__(self, modules, definitions, load_tree):
        self.modules = modules
        self._definitions = definitions
        self._load_tree = load_tree
        self._exports = {}

    def export(self, site):
        if site is None or site in self._definitions:
            return None
        path, name = site
        if path not in self._exports:
            tree = self._load_tree(path)
            self._exports[path] = _direct_exports(path, tree, self._definitions, self.modules)
        return self._exports[path].get(name)

    def __contains__(self, site):
        return site in self._definitions or self.export(site) is not None

    def bindings(self, path, tree):
        return _module_bindings(path, tree, self, self.modules)
