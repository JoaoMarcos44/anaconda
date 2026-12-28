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
from .python_bindings import _scope_binding_counts
from .python_flow import (
    _FUNCTION, _IterationScope, _StoredIterations, _function_body_nodes, _function_locals, _named_binding,
    _nodes_without_nested_scope,
)


def _returns_local_helper(path, source, parts, rows, *, awaited):
    """Prove an argument-free call to a captured default or a nested function in a direct return."""
    from .python_bindings import physical_lines
    from .source_layout import lean_rows

    expected = ast.AsyncFunctionDef if awaited else ast.FunctionDef

    def callable_without_arguments(node):
        if not isinstance(node, expected) or node.decorator_list:
            return False
        args = node.args
        return (len(args.defaults) == len(args.posonlyargs) + len(args.args)
                and None not in args.kw_defaults)

    _, _, tree, bindings, function, _, _ = parts
    if not callable_without_arguments(function) or bindings[function.name] != 1:
        return False
    body = function.body[1:] if ast.get_docstring(function, clean=False) is not None else function.body
    if len(body) not in (1, 2) or not isinstance(body[-1], ast.Return):
        return False
    call = body[-1].value
    if awaited:
        if not isinstance(call, ast.Await):
            return False
        call = call.value
    if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Name) or call.args or call.keywords:
        return False
    name = call.func.id
    if len(body) == 2:
        helper = body[0]
        if not isinstance(helper, expected) or helper.name != name:
            return False
    else:
        args = function.args
        defaults = chain(zip((*args.posonlyargs, *args.args), args.defaults), zip(args.kwonlyargs, args.kw_defaults))
        default = next((value for param, value in defaults if param.arg == name), None)
        if not isinstance(default, ast.Name) or bindings[default.id] != 1:
            return False
        helper = next((node for node in tree.body if isinstance(node, expected)
                       and node.name == default.id and node.end_lineno < function.lineno), None)
    if not callable_without_arguments(helper) or any(
            isinstance(node, (ast.Yield, ast.YieldFrom)) for node in _function_body_nodes(helper)):
        return False
    # Introspection can replace a function's code or default arguments without rebinding its name.
    if any(isinstance(node, ast.Attribute) and node.attr in {"__defaults__", "__kwdefaults__", "__code__"}
           and isinstance(node.value, ast.Name) and node.value.id in (function.name, helper.name)
           for node in ast.walk(tree)):
        return False
    lines = physical_lines(source)
    required = {n: lines[n - 1] for node in (function, helper) for n in range(node.lineno, node.end_lineno + 1)}
    return lean_rows(path, source, required).items() <= dict(rows).items()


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


def _package_bindings(tree):
    """Names a package can supply instead of its equally named submodule."""
    if tree is None:
        return {"*"}
    counts, _ = _scope_binding_counts(tree.body, [])
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.level == 1 and not node.module:
            # A package exposing its own child with `from . import child` is unambiguous.
            for alias in node.names:
                if alias.name != "*" and alias.asname in (None, alias.name):
                    counts[alias.name] -= 1
    return {name for name, count in counts.items() if count}


def _module_bindings(path, tree, definitions, targets, package_binds):
    """Resolve simple, unique module bindings; invalid or competing bindings stay unknown."""
    bindings = {}
    non_imports = set()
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
        else:
            non_imports.add(name)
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
                    if child and parent and parent != path and package_binds(parent, alias.name):
                        options.clear()
                    elif child:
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
        result = _import_origins(tree, {}, writes, {}, {})
        result.non_imports.add("*")
        return result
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
    result.non_imports = non_imports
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
    replacement: tuple[ast.Assign | ast.AnnAssign, _Import, _Import] | None = None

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
        self.member_sources = {}
        self.replacements = {}
        self.has_generator = False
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
                if isinstance(statement.value, ast.Attribute):
                    targets = statement.targets if isinstance(statement, ast.Assign) else (statement.target,)
                    if len(targets) == 1 and isinstance(targets[0], ast.Attribute):
                        self.member_sources[targets[0]] = statement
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
        self.iterations = _StoredIterations(function, self) if self.has_generator else None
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

    def enter_body(self, statement):
        """Apply possible changes once, before any path that could observe a body write."""
        if self.branches and statement in self.branches.changes:
            for name in self.branches.enter(statement, self.visible_binding):
                self.copies.pop(name, None)
                self.locals.add(name)
        for target in self.pending_writes.get(statement, ()):
            self.record_member(target, self.locals)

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

    def _member_copy(self, target, key):
        """A direct module-to-module store captures the function at the time of the write."""
        statement = self.member_sources.get(target)
        if not statement or key in self.changed:
            return
        source = statement.value
        if not isinstance(source.value, ast.Name) or not isinstance(target.value, ast.Name):
            return
        left, right = target.value.id, source.value.id
        if self.copied(left) or self.copied(right) or self.shadowed(_dotted_name(source), self.locals, statement):
            return
        receiver = self.origin(left, statement)
        origin = self.origin(right, statement)
        binding = self.resolve(right, statement)
        if not receiver or not origin or not binding or binding[0] != "module":
            return
        site = binding[1], source.attr
        if site in self.index and not self.index.export(site) and not self.overwritten(*site):
            self.replacements[key] = _CallLink(site, replacement=(statement, receiver, origin))

    def record_member(self, target, shadowed):
        member = _dotted_name(target)
        root = member.partition(".")[0]
        if not member or (member in self.locals and not self.replacements):
            return
        if root in shadowed:
            if self.branches and not (isinstance(shadowed, _IterationScope) and root in shadowed.variables):
                for binding in self.branches.possible.get(root, ()):
                    key = _written_member(member, lambda name: binding if name == root else None)
                    if key:
                        self.replacements.pop(key, None)
                        _first_write(self.changed, key, (target.lineno, target.col_offset))
            return
        # A copied name can refer to a different module at the next statement.
        # Track the change by object identity across later uses of the same spelling.
        if root not in self.copies and root not in self.reused_imports:
            self.locals.add(member)
        if key := _written_member(member, lambda name: self._binding(name, target)):
            self.replacements.pop(key, None)
            if self.member_sources:
                self._member_copy(target, key)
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
        if isinstance(local, _IterationScope) and local.consumed_at:
            call = local.consumed_at
        if isinstance(func, ast.Name) and func.id not in local:
            name = func.id
            binding = self.resolve(name, call)
            if not binding or binding[0] != "definition":
                return _NO_LINK
            site = binding[1], binding[2]
        elif isinstance(func, ast.Attribute):
            name = _dotted_name(func.value)
            binding = self.resolve(name, call)
            if not binding or binding[0] != "module":
                return _NO_LINK
            site = binding[1], func.attr
            if site in self.replacements and not self.shadowed(name, local, call):
                return self.replacements[site]
            if self.shadowed(f"{name}.{func.attr}", local, call) or self.overwritten(*site):
                return _NO_LINK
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


def _direct_exports(path, tree, definitions, targets, package_binds):
    """Resolve one forwarding module. Its imports may only refer to real definitions."""
    module = _module(path)
    if not module or tree is None:
        return {}
    # Passing the underlying definitions here, without the index, also stops import cycles.
    bindings = _module_bindings(path, tree, definitions, targets, package_binds)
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
        self._package_names = {}

    def package_binds(self, path, name):
        if path not in self._package_names:
            self._package_names[path] = _package_bindings(self._load_tree(path))
        names = self._package_names[path]
        return name in names or "*" in names

    def export(self, site):
        if site is None or site in self._definitions:
            return None
        path, name = site
        if path not in self._exports:
            tree = self._load_tree(path)
            self._exports[path] = _direct_exports(path, tree, self._definitions, self.modules, self.package_binds)
        return self._exports[path].get(name)

    def __contains__(self, site):
        return site in self._definitions or self.export(site) is not None

    def bindings(self, path, tree):
        return _module_bindings(path, tree, self, self.modules, self.package_binds)
