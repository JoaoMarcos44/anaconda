"""Gather dependencies for one declaration or member of a Python target."""
from __future__ import annotations

import ast
import builtins
import re
import symtable
import warnings
from bisect import bisect_left
from collections import defaultdict
from copy import copy
from typing import NamedTuple

from ._syntax.common import _bounded_writers

from .python_aliases import _first_write
from .python_bindings import (
    _SCOPES, _annotation_expressions, _concrete_definition, _definition_header, _header_loads, _module_bindings,
    _helper_receiver, _item_accesses, _literal_key, _scope_binding_counts,
    _shared_import_spans, _standalone_span, parse_source, physical_lines,
)
from .python_flow import _CollectionAliases, _ItemPaths, _unpacked_targets, _view_owner
from .python_scope_reads import _scope_body_loads


class _Unproven(Exception):
    """A target or one of its same-file dependencies has no unique, isolated definition."""


def _target_closure(source, name, *, expand_initializers=True):
    """Return the target and its same-file dependencies, or None if they cannot be proven."""
    try:
        rows, used, *_ = _closure_parts(source, name, expand_initializers=expand_initializers)
        return rows, used
    except (_Unproven, SyntaxError, ValueError, RecursionError, OverflowError):
        return None


def _parsed(source, tree=None):
    """Reuse the selected tree and reject wildcard imports."""
    lines = physical_lines(source)
    tree = tree or parse_source(source)
    bindings = _module_bindings(tree, lines)
    if "*" in bindings:
        raise _Unproven
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)
        warnings.simplefilter("ignore", DeprecationWarning)
        table = symtable.symtable(source.removeprefix("﻿"), "<closure>", "exec")
    return lines, tree, bindings, table


def _closure_parts(source, name, *, expand_initializers=True):
    """Closure rows, external names, module tree, bindings, target node and its class (or None)."""
    lines, tree, bindings, table = _parsed(source)
    owner, _, member = name.rpartition(".")
    closure = _ModuleClosure(tree, bindings, lines, table, expand_initializers=expand_initializers)
    if owner:
        index, klass = _unique_class(tree, bindings, owner)
        position, method = _unique_member(klass, member)
        closure.skip = index
        used = _method_closure(closure, klass, position, method, closure.scope(klass))
        node = method
    else:
        klass = None
        node = _concrete_definition(tree, [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                                           and n.name == name], bindings)
        if node is None:
            raise _Unproven
        scope = closure.scope(node)
        closure.skip = tree.body.index(node)
        closure.rows.update(_isolated_lines(tree.body, closure.skip))
        used = _global_names(scope, node) | _signature_names(node)
        closure.resolve(used, reader=node)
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


def _global_names(scope, node, owner=""):
    """Module names read or written by a scope and every lambda, comprehension, closure or class nested in it."""
    result, pending = set(), [scope]
    has_class = False
    while pending:
        current = pending.pop()
        has_class = has_class or current.get_type() == "class"
        result.update(symbol.get_name() for symbol in current.get_symbols() if symbol.is_global())
        pending.extend(current.get_children())
    if has_class:
        # A class-local symbol can still read a module value before its first store.
        # Keep global writes as well as the reads used by the bounded slicer.
        result.update(_scope_body_loads(scope, list(ast.walk(node)), owner.lstrip("_")) or ())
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


_BLOCKS = (ast.If, ast.For, ast.While)


def _block_parts(statement):
    """Use the same reachable branches for assignment targets and immediate calls."""
    match statement:
        case ast.If(test=ast.Constant(value=test)) | ast.While(test=ast.Constant(value=test)):
            return (statement.body, []) if test else ([], statement.orelse)
        case ast.For(iter=ast.List(elts=[]) | ast.Tuple(elts=[])):
            return [], statement.orelse
    return statement.body, statement.orelse


def _mutated_roots(statement):
    """Module names whose value a top-level statement changes in place."""
    roots, targets = set(), []
    match statement:
        case ast.If() | ast.For() | ast.While():
            # Calls in a block need a known receiver, checked by _stored_mutations.
            body, otherwise = _block_parts(statement)
            for node in body + otherwise:
                if not isinstance(node, ast.Expr):
                    roots.update(_mutated_roots(node))
            if body and isinstance(statement, ast.For):
                targets = [statement.target]
        case ast.Assign(targets=items) | ast.Delete(targets=items):
            targets = items
        case ast.AnnAssign(value=None):
            return roots
        case ast.AugAssign(target=item) | ast.AnnAssign(target=item):
            targets = [item]
        case ast.Expr(value=ast.Call(func=ast.Attribute() as item)):
            targets = [item]
    # In other[fees[0]] = value, only other is written.
    for target in _unpacked_targets(targets):
        if isinstance(target, (ast.Attribute, ast.Subscript)):
            while isinstance(target, (ast.Attribute, ast.Subscript)):
                target = target.value
            if isinstance(target, ast.Name):
                roots.add(target.id)
    return roots


def _initializer_names(statement):
    if isinstance(statement, _SCOPES):
        return _signature_names(statement)
    return _block_names(statement, frozenset())


def _block_names(statement, bound):
    """A loop body sees its new targets. Its iterable can still read their previous values."""
    if isinstance(statement, ast.For):
        names = _header_loads([statement.iter, statement.target], bound=bound)
        inner = bound | {node.id for node in _unpacked_targets([statement.target]) if isinstance(node, ast.Name)}
    elif isinstance(statement, (ast.If, ast.While)):
        names = _header_loads([statement.test], bound=bound)
        inner = bound
    else:
        return _header_loads([statement], bound=bound)
    body, otherwise = _block_parts(statement)
    for child in body:
        names.update(_block_names(child, inner))
    for child in otherwise:
        names.update(_block_names(child, bound))
    return names


class _Alias(NamedTuple):
    """Alias paths are name-specific. Write logs belong to the shared object."""

    writes: list
    path: tuple = ()
    stored: list | None = None  # Tracked only for a known built-in container.
    mutator: list | None = None  # A bound method retains the receiver's log.
    items: _ItemPaths | None = None
    key: ast.Constant | None = None

    def record(self, index, name, statement):
        entry = index, name, self.path
        self.writes.append(entry)
        if self.items:
            self.items.observe(statement)
        elif self.stored is not None and self.stored is not self.writes:
            self.stored.append(entry)


_MUTATORS = {
    "add", "append", "clear", "difference_update", "discard", "extend", "insert", "intersection_update",
    "pop", "popitem", "remove", "reverse", "setdefault", "sort", "symmetric_difference_update", "update",
}
_CONTAINERS = {"list", "dict", "set", "bytearray"}
_MUTABLE_LITERALS = (ast.List, ast.Dict, ast.Set, ast.ListComp, ast.DictComp, ast.SetComp)
_IN_PLACE_OPERANDS = _CONTAINERS | {"frozenset", "tuple", "bytes", "int", "str"}


def _constructor(value, kinds=_CONTAINERS):
    if isinstance(value, ast.Call) and isinstance(value.func, ast.Name) and value.func.id in kinds:
        return value.func.id


def _mutable_container(value, defined):
    return isinstance(value, _MUTABLE_LITERALS) or bool((name := _constructor(value)) and not defined.get(name))


def _literal_items(value, aliases, defined, *, nested=True):
    if isinstance(value, (ast.List, ast.Tuple)) and not any(isinstance(item, ast.Starred) for item in value.elts):
        pairs = enumerate(value.elts)
    elif isinstance(value, ast.Dict):
        keys = list(map(_literal_key, value.keys))
        if not all(keys):
            return
        pairs = {key.value: item for key, item in zip(keys, value.values)}.items()
    else:
        return
    items, children = {}, {}
    for key, item in pairs:
        if ref := aliases.slot(item):
            items[key], child = ref
            if nested and child:
                children[key] = child
        elif _mutable_container(item, defined):
            items[key] = []
            if nested and (child := _literal_items(item, aliases, defined, nested=False)):
                children[key] = child
    return _ItemPaths(value, items, children) if items else None


def _immediate_values(statement):
    if isinstance(statement, (ast.Assign, ast.AnnAssign, ast.Expr)):
        yield statement.value
    elif isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
        yield from statement.args.defaults
        yield from statement.args.kw_defaults
    elif isinstance(statement, _BLOCKS):
        yield statement.iter if isinstance(statement, ast.For) else statement.test
        body, otherwise = _block_parts(statement)
        for child in body + otherwise:
            # A conditional setup may attempt an optional import before the write.
            for step in child.body if isinstance(child, ast.Try) else (child,):
                yield from _immediate_values(step)


def _stored_mutations(aliases, statement, index, defined, counts, helpers):
    """Track immediate writes, keeping the receiver that was captured before a later rebinding."""
    # A loop target or a conditional assignment can replace a name inside the block.
    rebound = {name for name, count in counts.items() if count} if isinstance(statement, _BLOCKS) else ()
    for value in _immediate_values(statement):
        if not isinstance(value, ast.Call):
            continue
        func = value.func
        if isinstance(func, ast.Name):
            if func.id in rebound:
                continue
            method = aliases.get(func.id)
            if method and method.mutator is not None:
                method.mutator.append((index, func.id, method.path))
                continue
            receiver = _helper_receiver(value, helpers)
        elif isinstance(func, ast.Attribute) and func.attr in _MUTATORS:
            receiver = func.value
            if isinstance(receiver, ast.NamedExpr):
                receiver = receiver.value
            elif isinstance(receiver, ast.Name) and receiver.id in rebound:
                continue
            elif (isinstance(receiver, ast.Call) and isinstance(receiver.func, ast.Attribute)
                  and receiver.func.attr == "setdefault"):
                # buckets.setdefault(key, []).append(item) initializes the dictionary.
                receiver = receiver.func.value
            elif isinstance(receiver, ast.Call):
                receiver = _helper_receiver(receiver, helpers, returned=True)
            elif isinstance(receiver, ast.Name) and receiver.id in _CONTAINERS and not defined.get(receiver.id):
                receiver = value.args[0] if value.args else None
            elif isinstance(statement, ast.Expr) and isinstance(receiver, ast.Name):
                continue  # Covered by _mutated_roots.
        else:
            continue
        if isinstance(receiver, ast.Name) and receiver.id not in rebound:
            alias = aliases.get(receiver.id)
            if alias and alias.stored is not None:
                alias.stored.append((index, receiver.id, alias.path))
        elif link := aliases.item(receiver, rebound):
            link.record(index)


def _assignment_alias(aliases, value, index, defined):
    if isinstance(value, ast.IfExp):
        value = aliases.choice(value) or value
    if isinstance(value, ast.Name):
        previous = aliases.setdefault(value.id, _Alias([]))
        return previous._replace(path=(index, previous.path))
    if key := _literal_key(value):
        return _Alias([], (index,), key=key)
    if link := aliases.item(value):
        return _Alias(link.writes, (index, *link.links), stored=link.writes, items=link.child)
    if isinstance(value, ast.Attribute) and value.attr in _MUTATORS:
        if link := aliases.item(value.value):
            return _Alias([], (index, *link.links), mutator=link.writes)
        if isinstance(value.value, ast.Name) and (receiver := aliases.get(value.value.id)):
            if receiver.stored is not None:
                return _Alias([], (index, receiver.path), mutator=receiver.stored)
    if _mutable_container(value, defined):
        return _Alias([], (index,), stored=[], items=_literal_items(value, aliases, defined))
    if isinstance(value, ast.Tuple) and (items := _literal_items(value, aliases, defined)):
        return _Alias([], (index,), items=items)
    if isinstance(value, ast.Call):
        if items := aliases.shallow(value):
            return _Alias([], (index,), stored=[], items=copy(items))
        if ref := aliases.identity(value):
            parent, helper = ref
            return parent._replace(path=(index, (helper,), parent.path))


def _builtin_operand(value, aliases, defined):
    """A reflected operator on a dict view or a custom value can replace the object."""
    if isinstance(value, ast.Name):
        alias = aliases.get(value.id)
        return alias is not None and alias.stored is not None
    if isinstance(value, (*_MUTABLE_LITERALS, ast.Tuple, ast.Constant)):
        return True
    name = _constructor(value, _IN_PLACE_OPERANDS)
    return name is not None and not defined.get(name)


def _assignment_links(aliases, targets, value, index, defined):
    if all(isinstance(t, ast.Name) for t in targets):
        link = _assignment_alias(aliases, value, index, defined)
        if link is None and len(targets) > 1:
            link = _Alias([])
        return {t.id: link for t in targets} if link else {}
    # A swap needs both previous values to execute, even when only one is mutated.
    if (len(targets) == 1 and isinstance(targets[0], (ast.Tuple, ast.List))
            and isinstance(value, (ast.Tuple, ast.List)) and len(targets[0].elts) == len(value.elts)
            and all(isinstance(t, ast.Name) for t in (*targets[0].elts, *value.elts))):
        sources = [aliases.get(item.id) for item in value.elts]
        if all(src and src.stored is not None for src in sources):
            path = (index, *(src.path for src in sources))
            return {t.id: src._replace(path=path) for t, src in zip(targets[0].elts, sources)}
    return {}


def _update_aliases(aliases, statement, counts, index, defined):
    """Read the right-hand side before replacing any of the previous aliases."""
    if not counts:
        return
    updates = {}
    if isinstance(statement, ast.AugAssign) and isinstance(statement.target, ast.Name):
        root = statement.target.id
        alias = aliases.get(root)
        if (alias and alias.stored is not None and counts[root] == 1
                and isinstance(statement.op, (ast.Add, ast.Mult, ast.Sub, ast.BitOr, ast.BitAnd, ast.BitXor))
                and _builtin_operand(statement.value, aliases, defined)):
            alias.record(index, root, statement)
            updates[root] = alias
    elif isinstance(statement, (ast.Assign, ast.AnnAssign, ast.Expr)) and statement.value is not None:
        value = statement.value
        if not isinstance(statement, ast.Expr):
            targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target]
            updates = _assignment_links(aliases, targets, value, index, defined)
        if isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute):
            receiver = value.func.value
            if isinstance(receiver, ast.NamedExpr) and isinstance(receiver.value, ast.Name):
                root = receiver.target.id
                previous = aliases.get(receiver.value.id)
                if previous and previous.stored is not None and counts[root] == 1:
                    updates[root] = previous._replace(path=(index, previous.path))
    for name, count in counts.items():
        if count:
            aliases.pop(name, None)
    aliases.update(updates)


class _ModuleClosure:
    """Collect module statements: transitive for state and initializers, depth one for called definitions."""

    def __init__(self, tree, bindings, lines, table, *, expand_initializers=True):
        self.expand_initializers = expand_initializers
        self.table, self.children = table, {}
        self.tree, self.bindings, self.lines, self.skip = tree, bindings, lines, None
        self.import_spans = _shared_import_spans(tree.body, bindings)
        self.rows, self.resolved = set(), set()
        self.defining, self.mutating = defaultdict(list), defaultdict(list)
        self.inputs = defaultdict(list)
        self.processed, self.helpers, self.containers = {}, {}, {}
        self.helper_reads = set()
        self.shallow = {"bool", "len"} - bindings.keys()
        aliases = _CollectionAliases(self.helpers, bindings)
        self.projections = aliases.projections
        for index, statement in enumerate(tree.body):
            counts, _ = _scope_binding_counts([statement], [])
            if isinstance(statement, ast.FunctionDef) and bindings[statement.name] == 1:
                aliases.define(statement, index, _MUTATORS)
            if aliases and (self.containers or isinstance(statement, (ast.Assign, ast.AnnAssign, *_SCOPES))):
                for value in _immediate_values(statement):
                    self.capture_inputs(index, value, aliases)
            if not isinstance(statement, _SCOPES) and not aliases.item_call(statement, _MUTATORS):
                for root in _mutated_roots(statement):
                    self.mutating[root].append(index)
                    if root in aliases and not counts[root]:
                        aliases[root].record(index, root, statement)
            if aliases:
                _stored_mutations(aliases, statement, index, self.defining, counts, self.helpers)
            _update_aliases(aliases, statement, counts, index, self.defining)
            for bound, count in counts.items():
                self.defining[bound].extend([index] * count)
                if (alias := aliases.get(bound)) and alias.items:
                    self.containers[bound] = alias
                else:
                    self.containers.pop(bound, None)
        self.shared = {name: alias.writes for name, alias in aliases.items() if alias.writes}
        self.stored = {name: alias.stored for name, alias in aliases.items() if alias.stored}

    def item_inputs(self, reader, names):
        def is_mapping(name):
            return name in self.containers and self.containers[name].items.mapping

        accesses = _item_accesses(reader, self.shallow, is_mapping)
        for name in accesses.keys() & self.containers.keys() & names:
            parent = self.containers[name]
            yield from parent.items.reads(accesses[name], parent.stored)

    def capture_inputs(self, index, value, aliases):
        """A module-level call or lookup sees the collection as it was at that statement."""
        if self.containers:
            value = aliases.reader(self.tree.body[index], value)
            if value is None:
                return
        if isinstance(value, ast.Subscript):
            inputs = [value.value]
        elif isinstance(value, ast.Call):
            inputs = [*value.args, *(keyword.value for keyword in value.keywords)]
            if isinstance(value.func, ast.Attribute):
                inputs.append(value.func.value)
        else:
            inputs = ()
        logs = []
        for item in inputs:
            owner = _view_owner(item) or item
            if isinstance(owner, ast.Name) and owner.id in aliases:
                logs.append(aliases[owner.id].stored)
        if self.containers and not isinstance(value, ast.Name):
            logs.extend(self.item_inputs(value, self.containers.keys()))
        for log in logs:
            if log:
                self.inputs[index].append(log)

    def scope(self, node, parent=None):
        """Index each symbol table once, even for a target with many direct helpers."""
        table = self.table if parent is None else parent
        if table not in self.children:
            scopes = defaultdict(list)
            for child in table.get_children():
                scopes[child.get_name(), child.get_lineno()].append(child)
            self.children[table] = scopes
        found = self.children[table].get((node.name, node.lineno), ())
        if len(found) != 1:
            raise _Unproven
        return found[0]

    def reads(self, names, state_only, reader=None):
        if self.skip is not None and reader is self.tree.body[self.skip]:
            names = set(names)
            self.defer_writes(reader, names)
        for name in names:
            yield name, state_only
            if name in self.stored:
                yield from self.shared_dependencies(self.stored[name])
        if reader is not None and not self.containers.keys().isdisjoint(names):
            for writes in self.item_inputs(reader, names):
                yield from self.shared_dependencies(writes)

    def resolve(self, names, *, state_only=False, reader=None):
        pending = list(self.reads(names, state_only, reader))
        pending.extend(self.captured(self.skip))
        while pending:
            name, state_only = pending.pop()
            if name in self.resolved or not self.bindings[name]:
                continue
            indices = self.defining.get(name, [])
            if len(indices) != self.bindings[name]:
                raise _Unproven
            statements = [self.tree.body[index] for index in indices]
            if state_only and any(isinstance(item, _SCOPES) for item in statements):
                continue
            self.resolved.add(name)
            # The latest capture covers earlier prefixes of the same log. Output stays in source order.
            for index in reversed(dict.fromkeys([*indices, *self.mutating.get(name, ())])):
                if index != self.skip:
                    pending.extend(self.include(index))
            if name in self.shared:
                pending.extend(self.shared_dependencies(self.shared[name], name))

    def captured(self, index):
        for writes in self.inputs.get(index, ()):
            yield from self.shared_dependencies(writes, before=index)

    def shared_dependencies(self, writes, direct=None, *, before=None):
        if isinstance(writes, dict):
            # Save the map once, even for many snapshots of a large container.
            limit = len(self.tree.body) if before is None else before
            if self.processed.get(id(writes), 0) < limit:
                self.processed[id(writes)] = limit
                for log in writes.values():
                    yield from self.shared_dependencies(log, before=before)
        else:
            for name in self.write_names(writes, direct, before):
                yield name, not self.expand_initializers

    def write_names(self, writes, direct, before):
        """Follow only the unseen prefix, even when reads arrive out of order."""
        start = self.processed.get(id(writes), 0)
        end = len(writes) if before is None else bisect_left(writes, (before,))
        if start >= end:
            return
        self.processed[id(writes)] = end
        linked, receivers = set(), defaultdict(set)
        for offset in range(start, end):
            index, alias, path = writes[offset]
            if alias == direct:
                continue
            receivers[index].add(alias)
            paths = [path]
            while paths:
                path = paths.pop()
                if not path or path[0] in linked:
                    continue
                link = path[0]
                linked.add(link)
                self.rows.update(_isolated_lines(self.tree.body, link))
                if len(path) == 1:
                    yield from self.initializer_names(link)
                paths.extend(path[1:])
        for index, aliases in receivers.items():
            self.rows.update(_isolated_lines(self.tree.body, index))
            yield from (name for name, _ in self.captured(index))
            for name in self.initializer_names(index) - aliases:
                helper = self.helpers.get(name)
                if helper and helper.forwarded:
                    yield helper.forwarded
                if not helper or helper.position is not None or helper.receiver.id not in aliases:
                    yield name
                    continue
                # The recorded path already identifies the global at the call.
                if helper.index in self.helper_reads:
                    continue
                self.helper_reads.add(helper.index)
                node = self.tree.body[helper.index]
                self.rows.update(_isolated_lines(self.tree.body, helper.index))
                yield from self.initializer_names(helper.index)
                yield from _global_names(self.scope(node), node) - {helper.receiver.id}

    def defer_writes(self, statement, names):
        body = self.tree.body
        for name, pos in _ItemPaths.declarations(statement, self.containers, self.bindings, self.defining, body):
            self.rows.update(_isolated_lines(body, pos))
            names.discard(name)

    def initializer_names(self, index):
        statement = self.tree.body[index]
        names = _initializer_names(statement)
        if statement in self.projections:
            name, getter = self.projections[statement]
            self.rows.update(_isolated_lines(self.tree.body, getter.index))
            names.discard(name)
            names.add(getter.receiver.id)
        if names:
            self.defer_writes(statement, names)
        for name in names & _CONTAINERS:
            # Calls made before the first module binding use the builtin. Keep other reads,
            # including any deferred reads that can still refer to the later definition.
            indices = self.defining.get(name)
            if indices and indices[0] > index and len(indices) == self.bindings[name]:
                uses = {node for node in ast.walk(statement) if isinstance(node, ast.Name) and node.id == name}
                for value in _immediate_values(statement):
                    if isinstance(value, ast.Call):
                        func = value.func
                        uses.discard(func.value if isinstance(func, ast.Attribute) else func)
                if not uses:
                    names.discard(name)
        return names

    def include(self, index):
        """Always follow state and signatures. Only bound calls from helpers or a smaller fallback."""
        statement = self.tree.body[index]
        self.rows.update(self.import_spans.get(index) or _isolated_lines(self.tree.body, index))
        yield from self.captured(index)
        if isinstance(statement, _SCOPES):
            scope = self.scope(statement)
            yield from self.reads(_global_names(scope, statement), True, statement)
            for name in _signature_names(statement):
                yield name, False
        else:
            for name in self.initializer_names(index):
                yield name, not self.expand_initializers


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
    """Methods assigning the requested receiver attributes, unless too many methods write them."""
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
        used = _global_names(closure.scope(node, class_scope), node, klass.name)
        closure.resolve(used, state_only=node.name != "__init__", reader=node)
    for index in sorted(lean - whole - {position}):
        node = klass.body[index]
        _isolated_lines(klass.body, index)
        rows, names = _lean_writer(node, instance, closure.lines)
        closure.rows.update(rows)
        closure.resolve(_signature_names(node) - members.keys())
        used = _global_names(closure.scope(node, class_scope), node, klass.name)
        closure.resolve(names & used, state_only=node.name != "__init__")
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
    used = _global_names(closure.scope(method, class_scope), method, klass.name)
    closure.resolve(header | signature | used, reader=method)
    return header | signature | used


def _member_rows(source, owner, names):
    """Class header plus only the named members: methods with their closure, attributes by what defines them."""
    lines, tree, bindings, table = _parsed(source)
    index, klass = _unique_class(tree, bindings, owner)
    closure = _ModuleClosure(tree, bindings, lines, table)
    closure.skip = index
    class_scope = closure.scope(klass)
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


def _proven_members(source, owner, names):
    try:
        return _member_rows(source, owner, names)
    except _CLOSURE_ERRORS:
        return None


def _definition_rows(source, name):
    lines, tree, bindings, table = _parsed(source)
    if not name.isidentifier() or not bindings[name] or name in _import_origins(tree):
        return {}
    closure = _ModuleClosure(tree, bindings, lines, table)
    defining = [tree.body[index] for index in closure.defining.get(name, ())]
    if any(isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) for item in defining):
        return (_target_closure(source, name) or ({},))[0]
    closure.resolve({name})
    return {line: lines[line - 1] for line in sorted(closure.rows)}


def _import_origins(tree, bindings=None):
    """Merge equal imports, excluding names that also have a non-import binding."""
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
            pending.extend(c for c in ast.iter_child_nodes(statement)
                           if isinstance(c, (ast.stmt, ast.ExceptHandler, ast.match_case)))
    merged = {name: _merged_import(entries) for name, entries in found.items()
              if bindings is None or bindings[name] == len(entries)}
    return {name: entry for name, entry in merged.items() if entry is not None}


def _merged_import(entries):
    if len({entry[:2] for entry in entries}) != 1:
        return None
    kind, origin, _ = entries[0]
    if kind == "from":
        return entries[0] if len(set(entries)) == 1 else None
    return kind, origin, frozenset().union(*(entry[2] for entry in entries))


def _unresolved_names(tree, bindings, node, klass, used):
    imports = _import_origins(tree, bindings)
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
    elif isinstance(item.value, ast.Name) and (entry := imports.get(item.value.id)) and entry[0] == "from":
        # The inventory distinguishes a submodule from an object in the parent module.
        root = item.value.id
        changed = context.writes.get((root, item.attr))
        if (root not in used or not isinstance(item.ctx, ast.Load) or bindings[root] != 1
                or bindings[f"{root}.{item.attr}"] or (changed and changed <= (item.lineno, item.col_offset))):
            return None
        return f"{entry[2]}.{item.attr}", _kind(item, item.attr, context), entry[1]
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
        self.types, self.called, self.writes = set(), set(), {}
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
        if (isinstance(item, ast.Attribute) and isinstance(item.value, ast.Name)
                and isinstance(item.ctx, (ast.Store, ast.Del))):
            _first_write(self.writes, (item.value.id, item.attr), (item.lineno, item.col_offset))
        elif isinstance(item, ast.arg):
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
