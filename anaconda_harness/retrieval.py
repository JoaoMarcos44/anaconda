"""Bounded lexical and static Python-call retrieval over an authorized inventory."""
from __future__ import annotations

import ast
from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass
from functools import cached_property
import keyword
import re
import unicodedata

from . import snapshot
from .architecture import _aliases, _lookup_module, _module, _relative_base
from .privacy import display_path, privacy_flags
from .reader import _safe_line
from .slicing import parse_source, physical_lines


MAX_QUERY_CHARS = 512
MAX_QUERY_TERMS = 32
MAX_PATH_CHARS = 4_096
MAX_RESULTS = 20
MAX_SNIPPET_CHARS = 240
MAX_AST_NODES = 20_000
MAX_RELATIONS = 2_048
MAX_RELATIONS_PER_RESULT = 16

_WORDS = re.compile(r"[^\W_]+(?:_[^\W_]+)*", re.UNICODE)
_PART_BOUNDARY = re.compile(r"_|(?<=[a-z0-9])(?=[A-Z])")
_IDENTIFIER = re.compile(r"\w+")
_FUNCTION = (ast.FunctionDef, ast.AsyncFunctionDef)
_SCOPE = (*_FUNCTION, ast.ClassDef, ast.Lambda)
_CALL_LEAVES = (*_SCOPE, ast.Name, ast.Constant)
_COMPREHENSION = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)


def _tokens(text: str) -> set[str]:
    result = set()
    for match in _WORDS.finditer(text):
        word = match.group()
        result.add(word.casefold())
        result.update(part.casefold() for part in _PART_BOUNDARY.split(word) if part)
    return result


def _first_span(line: str, terms: set[str]) -> tuple[int, int] | None:
    """Locate a whole word or a component without offsets into case-folded text."""
    for match in _WORDS.finditer(line):
        word = match.group()
        if word.casefold() in terms:
            return match.span()
        start = 0
        for boundary in _PART_BOUNDARY.finditer(word):
            if word[start:boundary.start()].casefold() in terms:
                return match.start() + start, match.start() + boundary.start()
            start = boundary.end()
        if word[start:].casefold() in terms:
            return match.start() + start, match.end()
    return None


def _snippet_offset(line: str, terms: set[str], exact: tuple[int, int] | None) -> int:
    if len(line) <= MAX_SNIPPET_CHARS:
        return 0
    span = exact or _first_span(line, terms)
    if span is None:
        return 0  # A path or relation alone matched.
    start, end = span
    if end <= MAX_SNIPPET_CHARS:
        return 0
    padding = max(0, (MAX_SNIPPET_CHARS - (end - start)) // 2)
    return min(len(line) - MAX_SNIPPET_CHARS, max(0, start - padding))


def _safe_path(path: str) -> bool:
    return display_path(path) == path and not any(
        unicodedata.category(char) in {"Cc", "Cf"} for char in path
    )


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


@dataclass
class _Bindings:
    names: dict[str, tuple[str, str, str]]
    writes: dict[str, tuple[int, int]]
    imports: dict[str, list[_Import]]

    @cached_property
    def changed(self):
        return _written_members(self.writes, self.names.get)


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
    return _Bindings(unique, writes, _import_origins(tree, unique))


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
        has_import = False
        self.rebindings = set()
        for statement in function.body:
            if isinstance(statement, ast.Global):
                # A dotted import names the full module but binds its root in the global scope.
                self.rebindings.update(n for n in statement.names if n in module.names or n in module.imports)
            elif isinstance(statement, (ast.Import, ast.ImportFrom)):
                has_import = True
        self.imports = index.bindings(path, function).imports if has_import else {}
        self.rebindings.update(self.imports)
        writes = {}
        self.locals = _function_locals(function, import_writes=writes, tracked=self.rebindings)
        self.rebindings.difference_update(self.locals)
        self.changed = _written_members(writes, self._binding, self.locals)
        # Until the first import, even an attribute write on a parameter belongs
        # to the argument. The import statement releases its root in _function_calls.
        self.locals.update(name for name in self.imports if "." not in name)

    def record_member(self, target, shadowed):
        # Record ordered writes once, both by spelling and by the imported object's identity.
        member = _dotted_name(target)
        if not member or member in self.locals or member.partition(".")[0] in shadowed:
            return
        self.locals.add(member)
        writes = {member: (target.lineno, target.col_offset)}
        for key, location in _written_members(writes, self._binding).items():
            _first_write(self.changed, key, location)

    def origin(self, name, call=None):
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
        if name.partition(".")[0] in self.imports:
            origin = self.origin(name, call)
            return origin.at(call) if origin else None
        return self.module.names.get(name)

    def resolve(self, name, call):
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
            binding = self.resolve(func.id, call)
            if binding and binding[0] == "definition":
                return binding[1], binding[2]
        elif isinstance(func, ast.Attribute):
            receiver = _dotted_name(func.value)
            binding = self.resolve(receiver, call)
            if (binding and binding[0] == "module" and not self.shadowed(f"{receiver}.{func.attr}", local)
                    and not self.overwritten(binding[1], func.attr)):
                return binding[1], func.attr
        return None


@dataclass(frozen=True)
class _Export:
    target: tuple[str, str]
    origin: _Import


def _package_exports(packages, definitions, targets):
    """One explicit import from a real definition. Never follow a chain or traverse an import cycle."""
    exports = {}
    for path, tree in packages:
        module = _module(path)
        if not module:
            continue
        bindings = _module_bindings(path, tree, definitions, targets)
        for name, (kind, source, leaf) in bindings.names.items():
            if kind != "definition" or source == path or f"{module}.{name}" in targets:
                continue
            origin = bindings.imports[name][-1]
            statement = origin.statement
            changed = bindings.changed.get((source, leaf))
            if (path, name) in bindings.changed or (changed and changed < (statement.lineno, statement.col_offset)):
                continue
            exports[path, name] = _Export((source, leaf), origin)
    return exports


class _ImportIndex:
    """Resolve module and function imports against the same authorized set of definitions."""

    def __init__(self, modules, definitions, packages):
        self.modules = modules
        self.exports = _package_exports(packages, definitions, modules)
        self.names = self.exports.keys() | definitions

    def bindings(self, path, tree):
        return _module_bindings(path, tree, self.names, self.modules)


def _parsed_python(files, scope):
    trees = {}
    definitions = {}
    functions = {}
    counts = {"python_parsed": 0, "python_syntax_errors": 0, "python_ast_limit": 0}
    remaining = MAX_AST_NODES
    for path, text in sorted(files.items()):
        if not path.casefold().endswith(".py"):
            continue
        if remaining <= 0:
            counts["python_ast_limit"] += 1
            continue
        try:
            tree = parse_source(text)
        except (SyntaxError, ValueError, RecursionError):
            counts["python_syntax_errors"] += 1
            continue
        used = 0
        for _ in ast.walk(tree):
            used += 1
            if used > remaining:
                break
        if used > remaining:
            counts["python_ast_limit"] += 1
            remaining = 0
            continue
        remaining -= used
        trees[path] = tree
        counts["python_parsed"] += 1
        nodes = [node for node in tree.body if isinstance(node, _FUNCTION)]
        functions[path] = nodes
        by_name = defaultdict(list)
        for node in nodes:
            by_name[node.name].append(node)
        for name, candidates in by_name.items():
            if len(candidates) == 1:
                definitions[(path, name)] = candidates[0]

    scope_directory = (scope.rpartition("/")[0] or ".") if scope in files else scope
    targets = defaultdict(set)
    for path in trees:
        for alias in _aliases(_module(path), scope_directory):
            targets[alias].add(path)
    packages = ((path, tree) for path, tree in trees.items() if path.endswith("/__init__.py"))
    imports = _ImportIndex(targets, definitions, packages)
    bindings = {path: imports.bindings(path, tree) for path, tree in trees.items()}
    return functions, definitions, bindings, imports, counts


def _text_candidates(lines_by_path, functions, terms):
    """Seed the ordinary hybrid search with lexical hits, excluding hits inside nested scopes."""
    candidates = {}
    seed_lines = defaultdict(list)
    for path, lines in lines_by_path.items():
        path_score = len(terms & _tokens(path))
        found = False
        for number, line in enumerate(lines, 1):
            line_score = len(terms & _tokens(line))
            if line_score:
                candidates[(path, number)] = {"lexical": 4 * line_score + path_score, "relations": set()}
                seed_lines[path].append(number)
                found = True
        if not found and path_score and lines:
            candidates[(path, 1)] = {"lexical": path_score, "relations": set()}
            seed_lines[path].append(1)

    seeded = set()
    for path, numbers in seed_lines.items():
        nodes = functions.get(path, [])
        starts = [min([item.lineno for item in node.decorator_list] + [node.lineno]) for node in nodes]
        nested = {}
        for number in numbers:
            position = bisect_right(starts, number) - 1
            if position < 0:
                continue
            function = nodes[position]
            if number > (function.end_lineno or function.lineno):
                continue
            if position not in nested:
                spans = sorted((item.lineno, item.end_lineno or item.lineno)
                               for item in _function_body_nodes(function)
                               if isinstance(item, _SCOPE))
                nested[position] = ([start for start, _ in spans], spans)
            nested_starts, spans = nested[position]
            nested_position = bisect_right(nested_starts, number) - 1
            if nested_position < 0 or number > spans[nested_position][1]:
                seeded.add((path, function.lineno, function.name))
    return candidates, seeded


def _selector(query: str) -> tuple[str | None, str, bool]:
    """Recognize explicit call queries while leaving ordinary text searches intact."""
    token, colon, expression = query.strip().partition(":")
    direction = token.casefold()
    if not colon or direction not in {"calls", "callers"}:
        return None, query, False
    expression = expression.strip()
    prefix = expression.endswith("*")
    name = expression[:-1] if prefix else expression.removesuffix("()")
    if not name.isidentifier() or (not prefix and keyword.iskeyword(name)):
        raise ValueError("Use a Python function name or a prefix followed by *.")
    return direction, unicodedata.normalize("NFKC", name), prefix


def _call_span(line: str, hit: tuple[int, int] | None) -> tuple[int, int] | None:
    """AST columns count UTF-8 bytes. Only convert for a visible, truncated call site."""
    if not hit or len(line) <= MAX_SNIPPET_CHARS:
        return None
    start, end = hit
    # parse_source strips the BOM on the first line. physical_lines retains it for display.
    prefix = int(line.startswith("\ufeff"))
    raw = line[prefix:].encode("utf-8")
    return prefix + len(raw[:start].decode("utf-8")), prefix + len(raw[:end].decode("utf-8"))


def search_index(index: snapshot.Inventory, query: str) -> dict:
    """Search an already-authorized HEAD inventory without executing source code.

    The caller is responsible for authorization and policy filtering when creating
    the inventory. Files with sensitive paths or privacy flags are withheld.
    """
    if (not isinstance(query, str) or not query.strip() or len(query) > MAX_QUERY_CHARS
            or any(unicodedata.category(char) in {"Cc", "Cf"} for char in query)):
        raise ValueError("Consulta inválida ou longa demais.")
    direction, query, prefix = _selector(query)
    terms = _tokens(query)
    if (not direction and not terms) or len(terms) > MAX_QUERY_TERMS:
        raise ValueError("Consulta sem termos válidos ou com termos demais.")

    sized_paths = [path for path in index.entries if len(path) <= MAX_PATH_CHARS]
    path_limit = len(index.entries) - len(sized_paths)
    paths = sorted(path for path in sized_paths if _safe_path(path))
    privacy_path = len(sized_paths) - len(paths)
    batch = snapshot.read_inventory(index, paths)
    files = {}
    withheld = 0
    for path, text in sorted(batch.files.items()):
        if privacy_flags({path: text}):
            withheld += 1
        else:
            files[path] = text

    functions, definitions, bindings, imports, parse_counts = _parsed_python(files, index.scope)
    lines_by_path = {path: physical_lines(text) for path, text in files.items()}
    incoming = direction == "callers"
    if direction:
        # The opposite end of a relation need not spell the query, especially for aliases.
        stable = {(p, n) for p, n in definitions if bindings[p].names.get(n) == ("definition", p, n)}
        matched = {(p, n) for p, n in stable if (n.startswith(query) if prefix else n == query)}
        sources = stable if incoming and matched else matched
        seeded = {(p, definitions[p, n].lineno, n) for p, n in sources}
        candidates = {}
    else:
        candidates, seeded = _text_candidates(lines_by_path, functions, terms)

    unresolved = unrelated = 0
    examined_calls = 0
    relation_count = 0
    relations_limited = False
    unexamined_functions = 0
    for source, lineno, name in sorted(seeded):
        if relation_count >= MAX_RELATIONS:
            unexamined_functions += 1
            relations_limited = True
            continue
        node = definitions.get((source, name))
        if node is None or node.lineno != lineno:
            continue
        scope = _CallScope(bindings[source], source, node, imports)
        for item, local in _function_calls(node, scope):
            if relation_count >= MAX_RELATIONS:
                relations_limited = True
                break
            examined_calls += 1
            target = scope.function_target(item, local)
            if export := imports.exports.get(target):
                target = export.target
            if target and bindings[target[0]].names.get(target[1]) != ("definition", *target):
                target = None
            definition = definitions.get(target) if target else None
            if definition is None:
                unresolved += 1
                continue
            if incoming and target not in matched:
                unrelated += 1
                continue
            dest = (target[0], definition.lineno)
            key = (source, item.lineno) if incoming else dest
            row = candidates.setdefault(key, {"lexical": 0, "relations": set()})
            if incoming and "span" not in row:
                end = item.func.end_col_offset if item.func.end_lineno == item.lineno else item.col_offset
                row["span"] = item.col_offset, end
            relation = (source, item.lineno, *dest)
            if relation not in row["relations"]:
                row["relations"].add(relation)
                relation_count += 1

    words = _IDENTIFIER.findall(query)
    whole = words[0].casefold() if len(words) == 1 else None
    ranked = []
    for (path, line), value in candidates.items():
        exact = None
        if value["lexical"] and whole:
            matches = _IDENTIFIER.finditer(lines_by_path[path][line - 1])
            exact = next((m.span() for m in matches if m.group().casefold() == whole), None)
        score = value["lexical"] + (2 if value["relations"] else 0)
        ranked.append((exact is None, -score, path, line, exact))

    # Path and line uniquely identify a candidate. Materialize only the visible snippets.
    ranked.sort()
    returned = []
    for _, negative_score, path, line, exact in ranked[:MAX_RESULTS]:
        value = candidates[path, line]
        relations = sorted(value["relations"])[:MAX_RELATIONS_PER_RESULT]
        source_line = lines_by_path[path][line - 1]
        offset = _snippet_offset(source_line, terms, exact or _call_span(source_line, value.get("span")))
        returned.append({
            "path": path, "oid": index.entries[path].oid, "start_line": line, "end_line": line,
            "snippet": _safe_line(source_line[offset:offset + MAX_SNIPPET_CHARS]),
            "snippet_start_column": offset + 1,
            "snippet_truncated": len(source_line) > MAX_SNIPPET_CHARS,
            "exact_match": exact is not None,
            "score": -negative_score,
            "signals": {"lexical": value["lexical"], "structural": len(value["relations"])},
            "relations": [{"kind": "calls", "source_path": src, "source_line": src_line,
                           "target_path": dest, "target_line": dest_line}
                          for src, src_line, dest, dest_line in relations],
        })
    omitted_relations = relation_count - sum(len(row["relations"]) for row in returned)
    coverage = {
        "eligible_files": len(index.entries), "read_files": len(batch.files),
        "searchable_files": len(files), "withheld_files": withheld,
        "privacy_path": privacy_path, "path_limit": path_limit,
        "unread_files": len(index.entries) - path_limit - privacy_path - len(batch.files),
        "searchable_python": sum(path.casefold().endswith(".py") for path in files),
        "searchable_other": sum(not path.casefold().endswith(".py") for path in files),
        **parse_counts, "seeded_functions": len(seeded), "examined_calls": examined_calls,
        "unresolved_calls": unresolved, "relations": relation_count,
        "relations_limit_reached": relations_limited, "unexamined_functions": unexamined_functions,
        "omitted_relations": omitted_relations, "candidate_results": len(ranked),
        "returned_results": len(returned), "omitted_results": max(0, len(ranked) - MAX_RESULTS),
        "skipped": dict(sorted(batch.skipped.items())),
    }
    if direction:
        coverage.update(matched_functions=len(matched), unrelated_calls=unrelated)
    return {
        "mode": "offline_hybrid_search", "commit": index.commit,
        **({"direction": direction} if direction else {}),
        "scope": index.scope if _safe_path(index.scope) else "[caminho oculto]",
        "results": returned, "coverage": coverage,
        "limits": {"query_chars": MAX_QUERY_CHARS, "query_terms": MAX_QUERY_TERMS,
                   "path_chars": MAX_PATH_CHARS, "results": MAX_RESULTS, "snippet_chars": MAX_SNIPPET_CHARS,
                   "ast_nodes": MAX_AST_NODES, "relations": MAX_RELATIONS,
                   "relations_per_result": MAX_RELATIONS_PER_RESULT,
                   "files": snapshot.MAX_FILES, "file_bytes": snapshot.MAX_FILE_BYTES,
                   "total_bytes": snapshot.MAX_TOTAL_BYTES},
        "limitations": [
            "Fontes são limitadas ao inventário autorizado e aos blobs capturados do commit indicado.",
            "A análise estrutural considera chamadas diretas em funções Python de módulo e imports estáticos resolvidos de forma única.",
            "Resolução estática não prova execução; métodos, closures, imports dinâmicos e dependências externas não são modelados.",
            "O filtro de privacidade usa heurísticas e não garante a ausência de dados sensíveis.",
        ],
    }
