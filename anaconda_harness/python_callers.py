"""Find the Python call sites of a name across a whole authorized scope.

A capture reads at most 32 files and 96 KiB because its text may go into a prompt. A caller search stays on this
machine, so it scans every Python file of the scope for the name and parses only the files that write it. The scan
keeps no source and stores nothing on disk: reading the blobs again takes less time than checking a saved index.
"""
from __future__ import annotations

import ast
import re
import time
import unicodedata
from bisect import bisect_left
from collections import defaultdict
from collections.abc import Iterator
from itertools import chain
from typing import NamedTuple

from . import scope_lookup, snapshot
from .architecture import _aliases, _imports, _module
from .privacy import privacy_flags
from .python_calls import _CallScope, _ImportIndex
from .python_flow import _FUNCTION, _IterationScope, _function_body_nodes, _function_calls, _function_locals
from .slicing import parse_source, physical_lines

MAX_SECONDS = 10.0
MAX_NODES = 2_000_000
_MAX_NAMES = 12
_MAX_ROUNDS = 3
_IMPORT = (ast.Import, ast.ImportFrom)


class Origin(NamedTuple):
    """A body that can call something, with the functions around it from the outside in."""
    node: ast.FunctionDef | ast.AsyncFunctionDef
    outer: tuple[ast.FunctionDef | ast.AsyncFunctionDef, ...] = ()
    in_class: bool = False
    # Names of the class around code that runs in its body. None marks an ordinary function.
    bound: frozenset[str] | None = None


_DECLARATION = (*_IMPORT, *_FUNCTION, ast.ClassDef)


def _function(name, body, at, args=None):
    """Give the syntax walker statements that are not in a function."""
    args = args or ast.arguments(posonlyargs=[], args=[], kwonlyargs=[], kw_defaults=[], defaults=[])
    return ast.FunctionDef(name=name, args=args, body=body, decorator_list=[], returns=None, type_params=[],
                           lineno=at, col_offset=0, end_lineno=max((n.end_lineno or n.lineno for n in body), default=at),
                           end_col_offset=0)


def _expressions(name, values):
    return _function(name, [ast.copy_location(ast.Expr(value=value), value) for value in values],
                     min(value.lineno for value in values))


def _header(node):
    """Decorators, defaults and base classes run where the declaration is, before its body."""
    if isinstance(node, ast.ClassDef):
        return [*node.decorator_list, *node.bases, *(keyword.value for keyword in node.keywords)]
    defaults = [*node.args.defaults, *(value for value in node.args.kw_defaults if value is not None)]
    return defaults if isinstance(node, ast.Lambda) else [*node.decorator_list, *defaults]


def _class_names(statements, body):
    names = set(_function_locals(body))
    for item in statements:
        if isinstance(item, _IMPORT):
            names.update(alias.asname or alias.name.partition(".")[0] for alias in item.names)
        elif isinstance(item, _DECLARATION):
            names.add(item.name)
    return frozenset(names)


def _statements(name, statements, at):
    # The module bindings and `_class_names` know the imports and declarations.
    return _function(name, [item for item in statements if not isinstance(item, _DECLARATION)], at)


def origins(tree: ast.Module) -> Iterator[Origin]:
    """Every function, method and lambda of a file, and the code that runs outside them."""
    yield Origin(_statements("<module>", tree.body, 1), bound=frozenset())
    pending = [(node, (), False, frozenset()) for node in tree.body]
    while pending:
        node, outer, in_class, bound = pending.pop()
        if not isinstance(node, (*_FUNCTION, ast.ClassDef, ast.Lambda)):
            pending += ((child, outer, in_class, bound) for child in ast.iter_child_nodes(node))
            continue
        if header := _header(node):
            yield Origin(_expressions("<header>", header), outer, in_class, bound)
            pending += ((value, outer, in_class, bound) for value in header)
        if isinstance(node, ast.ClassDef):
            body = _statements(f"<class {node.name}>", node.body, node.lineno)
            names = _class_names(node.body, body)
            yield Origin(body, outer, True, names)
            pending += ((item, outer, True, names) for item in node.body)
            continue
        function = node
        if isinstance(node, ast.Lambda):
            function = _function("<lambda>", [ast.copy_location(ast.Return(value=node.body), node.body)],
                                 node.lineno, node.args)
        yield Origin(function, outer, in_class)
        # A method does not see the names of its class.
        pending += ((item, (*outer, function), in_class, frozenset()) for item in function.body)


def _root(func):
    while isinstance(func, ast.Attribute):
        func = func.value
    return func.id if isinstance(func, ast.Name) else None


class Resolver:
    """Resolve the calls of one origin, adding the enclosing functions and the imports inside a branch."""

    def __init__(self, origin: Origin, path, module, imports, replaced):
        self.origin, self.path, self.imports, self.replaced = origin, path, imports, replaced
        self.scope = _CallScope(module, path, origin.node, imports)
        self.chain = (*origin.outer, origin.node)
        self.names = {node: frozenset(_function_locals(node)) for node in self.chain}
        self.found = {}
        # A name of the function around this one hides the module, unless this function imports it again.
        closure = frozenset().union(*(self.names[node] for node in origin.outer), origin.bound or ())
        self.scope.locals.update(closure - self.scope.imports.keys())

    def calls(self) -> Iterator[tuple[ast.Call, tuple[str, str] | None]]:
        for call, local in _function_calls(self.origin.node, self.scope):
            root = _root(call.func)
            if self.origin.in_class and root and root.startswith("__") and not root.endswith("__"):
                yield call, None  # Python changes a private name inside a class.
                continue
            target = self.scope.function_target(call, local)
            if target is None and root and not (isinstance(local, _IterationScope) and root in local.variables):
                target = self._imported(call.func, root)
            elif target and self.origin.outer and target[1] in self.replaced:
                target = None  # The function around this one may have replaced it through another name.
            yield call, target

    def _imported(self, func, root):
        """A name that only imports bind, all to the same object, is that object wherever the call runs."""
        member = isinstance(func, ast.Attribute)
        if member and not isinstance(func.value, ast.Name):
            return None
        if root not in self.found:
            self.found[root] = self._import(root)
        binding = self.found[root]
        if binding is None or (binding[0] == "definition") == member:
            return None
        site = (binding[1], func.attr) if member else binding[1:]
        exported = self.imports.export(site)
        target = exported.target if exported else site
        return None if {site[1], target[1]} & self.replaced else target

    def _import(self, root):
        owner = next((node for node in reversed(self.chain) if root in self.names[node]), None)
        if owner is None or (self.origin.bound is not None and owner is self.origin.node):
            return None
        arguments = owner.args
        parameters = (*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs, arguments.vararg, arguments.kwarg)
        if any(item is not None and item.arg == root for item in parameters):
            return None
        if owner is self.origin.node and root in self.scope.imports:
            return None  # The ordered walk already followed the imports outside a branch.
        found = set()
        for item in _function_body_nodes(owner):
            if isinstance(item, _IMPORT):
                names = [alias for alias in item.names if (alias.asname or alias.name.partition(".")[0]) == root]
                if any("." in alias.name and not alias.asname for alias in names):
                    return None
                if names:
                    block = ast.Module(body=[item], type_ignores=[])
                    found.add(self.imports.bindings(self.path, block).names.get(root))
            elif self._binds(item, root):
                return None
        if len(found) != 1 or any(isinstance(item, (ast.Global, ast.Nonlocal)) and root in item.names
                                  for item in ast.walk(self.chain[0])):
            return None
        return found.pop()

    @staticmethod
    def _binds(item, name):
        if isinstance(item, ast.Name):
            return item.id == name and isinstance(item.ctx, (ast.Store, ast.Del))
        if isinstance(item, (*_FUNCTION, ast.ClassDef, ast.ExceptHandler, ast.MatchAs, ast.MatchStar)):
            return item.name == name
        return isinstance(item, ast.MatchMapping) and item.rest == name


def _normalized(text):
    """Python compares identifiers in this form."""
    return text if text.isascii() else unicodedata.normalize("NFKC", text)


def _replaced(tree):
    """The attributes a file assigns or deletes. One of them may be a function of an imported module."""
    return frozenset(node.attr for node in ast.walk(tree)
                     if isinstance(node, ast.Attribute) and isinstance(node.ctx, (ast.Store, ast.Del)))


class _Definitions:
    """The functions of the parsed files. A package file is read on demand, since its names compete with modules."""

    def __init__(self, sources):
        self.sources, self.nodes, self.known = sources, {}, set()

    def add(self, path, tree):
        self.known.add(path)
        names = defaultdict(list)
        for node in tree.body if tree else ():
            if isinstance(node, _FUNCTION):
                names[node.name].append(node)
        self.nodes.update({(path, name): nodes[0] for name, nodes in names.items() if len(nodes) == 1})

    def __contains__(self, site):
        if site[0] not in self.known and site[0].endswith("__init__.py"):
            self.sources.load(site[0])
        return site in self.nodes

    def __iter__(self):
        return iter(self.nodes)

    def __getitem__(self, site):
        return self.nodes[site]

    def get(self, site):
        return self.nodes.get(site)


def _linked(sources, path, matched):
    """The names of a file that stand for one of the matched functions."""
    bindings = sources.bindings[path]
    for name in chain(bindings.names, bindings.copies):
        binding = bindings._binding(name)
        if binding and binding[0] == "definition":
            exported = sources.imports.export(binding[1:])
            if (exported.target if exported else binding[1:]) in matched:
                yield name


class ScopeSources:
    """The files of the scope that write a name, with the bindings a call search needs."""

    def __init__(self, index: snapshot.Inventory, paths: list[str], large: list[str]):
        self.index = index
        self.entries = {p: index.entries[p] for p in paths if p.casefold().endswith(".py")}
        self.large = {p: index.oversized[p] for p in large if p.casefold().endswith(".py")}
        self.deadline = time.monotonic() + MAX_SECONDS
        self.nodes = MAX_NODES
        self.texts, self.trees, self.bindings = {}, {}, {}
        self.withheld, self.skipped = set(), {}
        self.counts = {"python_parsed": 0, "python_syntax_errors": 0, "python_ast_limit": 0}
        targets = defaultdict(set)
        directory = (index.scope.rpartition("/")[0] or ".") if index.scope in self.entries else index.scope
        for path in chain(self.entries, self.large):
            for alias in _aliases(_module(path), directory):
                targets[alias].add(path)
        self.definitions = _Definitions(self)
        self.imports = _ImportIndex(targets, self.definitions, self.trees.get)

    def _keep(self, path, contents):
        text, reason = snapshot.text_of(contents)
        if text is None:
            self.skipped[path] = reason
        elif privacy_flags({path: text}):
            self.withheld.add(path)
        else:
            self.texts[path] = text
            self._parse(path, text)

    def _parse(self, path, text):
        tree = None
        if self.nodes <= 0 or time.monotonic() > self.deadline:
            self.counts["python_ast_limit"] += 1
        else:
            try:
                tree = parse_source(text)
            except (SyntaxError, ValueError, RecursionError, MemoryError):
                self.counts["python_syntax_errors"] += 1
        if tree is not None:
            self.nodes -= sum(1 for _ in ast.walk(tree))
            self.counts["python_parsed"] += 1
            self.trees[path] = tree
        self.definitions.add(path, tree)

    def load(self, path):
        """Read one file that does not write the name."""
        self.definitions.known.add(path)
        entry = self.entries.get(path) or self.large.get(path)
        if entry and path not in self.withheld and path not in self.skipped:
            for _, contents in snapshot.scan(self.index, {path: entry}, self.deadline):
                self._keep(path, contents)

    def scan(self, names, *, prefix=False):
        """Parse the files that write one of the names and were not parsed yet."""
        spelled = b"|".join(re.escape(name.encode("utf-8")) for name in sorted(names))
        written = re.compile(rb"(?<![\w$])(?:" + spelled + rb")" + (b"" if prefix else rb"(?!\w)"))
        seen = self.definitions.known | self.withheld | self.skipped.keys()
        pending = {p: entry for p, entry in chain(self.entries.items(), self.large.items()) if p not in seen}
        for path, contents in snapshot.scan(self.index, pending, self.deadline):
            if written.search(contents) or not contents.isascii() and written.search(
                    _normalized(contents.decode("utf-8", "replace")).encode("utf-8")):
                self._keep(path, contents)
        self._bind()

    def _bind(self):
        # A file read in this round can supply a definition or a forwarded name to the earlier ones.
        self.imports = _ImportIndex(self.imports.modules, self.definitions, self.trees.get)
        self.bindings = {path: self.imports.bindings(path, tree) for path, tree in list(self.trees.items())}

    def load_imports(self, paths):
        """Read the modules that these files import, and what a package file forwards from its own modules."""
        pending, seen = list(paths), set(paths)
        for _ in range(_MAX_ROUNDS):
            targets = {target for path in pending if path in self.trees
                       for _, target in _imports(path, _module(path), self.trees[path], self.imports.modules)[0]} - seen
            for path in sorted(targets - self.definitions.known):
                self.load(path)
            seen |= targets
            pending = [path for path in targets if path.endswith("__init__.py")]
        self._bind()

    def matched(self, name, *, prefix=False, path=None):
        return {(p, n) for p, n in self.definitions if path in (None, p)
                and (n.startswith(name) if prefix else n == name)
                and self.bindings[p].names.get(n) == ("definition", p, n)}


class Files(NamedTuple):
    """The same view over files that were already read and parsed."""
    texts: dict[str, str]
    trees: dict[str, ast.Module]
    definitions: dict[tuple[str, str], ast.FunctionDef | ast.AsyncFunctionDef]
    bindings: dict
    imports: _ImportIndex


class Callers(NamedTuple):
    sources: ScopeSources | Files
    matched: set[tuple[str, str]]
    names: set[str]
    prefix: bool
    every: bool = False  # Also visit the bodies that write none of the names, to count their calls.

    @classmethod
    def among(cls, files: Files, matched: set[tuple[str, str]], name: str, *, prefix: bool) -> Callers:
        """The callers inside files that were already read."""
        forwarded = {alias for path in files.bindings for alias in _linked(files, path, matched)}
        return cls(files, matched, {name} | forwarded, prefix, every=True)

    def _spelled(self, path: str, tree: ast.Module) -> set[str]:
        """Every name that can stand for a matched function in one file."""
        local = {alias.asname for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
                 for alias in node.names if alias.asname and alias.name in self.names}
        return self.names | local | set(_linked(self.sources, path, self.matched))

    def bodies(self) -> Iterator[tuple[str, set[str], Resolver]]:
        """The bodies that can hold a caller, in path and line order, with the names that matter in each file."""
        sources = self.sources
        for path in sorted(sources.bindings) if self.matched else ():
            tree = sources.trees[path]
            spelled = self._spelled(path, tree)
            names = "|".join(map(re.escape, sorted(spelled)))
            written = re.compile(rf"(?<!\w)(?:{names})" + ("" if self.prefix else r"(?!\w)"))
            lines = physical_lines(sources.texts[path])
            marked = [number for number, line in enumerate(lines, 1) if written.search(_normalized(line))]
            if not marked and not self.every:
                continue
            replaced = _replaced(tree)
            for origin in sorted(origins(tree), key=lambda item: item.node.lineno):
                first = bisect_left(marked, origin.node.lineno)
                if self.every or first < len(marked) and marked[first] <= (origin.node.end_lineno or origin.node.lineno):
                    yield path, spelled, Resolver(origin, path, sources.bindings[path], sources.imports, replaced)

    def writes(self, call: ast.Call, names: set[str]) -> bool:
        """Whether a call without a proven target still uses one of the names."""
        func = call.func
        name = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else ""
        return name in names or self.prefix and any(map(name.startswith, self.names))


def find(index: snapshot.Inventory, paths: list[str], large: list[str], name: str, *, prefix: bool = False,
         path: str | None = None) -> Callers | None:
    """Search the whole scope. None when it is too large to scan or the scan ran out of time."""
    if not scope_lookup._scannable({p: index.entries[p] for p in paths}):
        return None
    sources = ScopeSources(index, paths, large)
    try:
        sources.scan({name}, prefix=prefix)
        matched, names = sources.matched(name, prefix=prefix, path=path), {name}
        for _ in range(_MAX_ROUNDS):
            # A module can forward the function under a new name. Its callers write only that name.
            aliases = {alias for p in sources.bindings for alias in _linked(sources, p, matched)
                       if not (alias.startswith(name) if prefix else alias == name)} - names
            if not aliases or len(names) + len(aliases) > _MAX_NAMES:
                break
            names |= aliases
            sources.scan(aliases)
    except ValueError:
        return None  # The bounded capture still answers.
    return Callers(sources, matched, names, prefix)


def outgoing(index: snapshot.Inventory, paths: list[str], large: list[str], name: str, *, prefix: bool = False,
             path: str | None = None) -> Callers | None:
    """The functions with a name and the modules that their files import, wherever they are in the scope."""
    if not scope_lookup._scannable({p: index.entries[p] for p in paths}):
        return None
    sources = ScopeSources(index, paths, large)
    try:
        sources.scan({name}, prefix=prefix)
        matched = sources.matched(name, prefix=prefix, path=path)
        sources.load_imports(sorted({p for p, _ in matched}))
    except ValueError:
        return None
    return Callers(sources, matched, {name}, prefix)
