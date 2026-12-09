"""A bounded backwards slice of Python statements, using only committed text."""
from __future__ import annotations

import ast
import builtins
import re
import symtable
from collections import defaultdict
import warnings

from .privacy import privacy_flags
from .snapshot import inventory, read_inventory


def parse_source(source):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)
        warnings.simplefilter("ignore", DeprecationWarning)
        # Python accepts a UTF-8 BOM on disk, but ast.parse rejects it in decoded text.
        return ast.parse(source.removeprefix("\ufeff") if isinstance(source, str) else source)


def physical_lines(source: str) -> list[str]:
    """Use Python source newlines and keep physical line numbers identical to the Git blob."""
    normalized = source.replace("\r\n", "\n").replace("\r", "\n")
    return normalized.removesuffix("\n").split("\n") if normalized else []


def _module_bindings(tree: ast.Module) -> set[str]:
    """Collect bindings visible at module level, including conditional bindings."""
    names = set()
    pending = list(tree.body)
    while pending:
        node = pending.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
            continue
        if isinstance(node, (ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            continue
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            names.add(node.id)
        elif isinstance(node, ast.Import):
            names.update(alias.asname or alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if any(alias.name == "*" for alias in node.names):
                names.update(vars(builtins))
            names.update(alias.asname or alias.name for alias in node.names if alias.name != "*")
        elif isinstance(node, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)) and node.name:
            names.add(node.name)
        elif isinstance(node, ast.MatchMapping) and node.rest:
            names.add(node.rest)
        pending.extend(ast.iter_child_nodes(node))
    return names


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
        if isinstance(item, (ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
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


def _function_header(node: ast.FunctionDef | ast.AsyncFunctionDef) -> list[ast.AST | None]:
    args = node.args
    return [*node.decorator_list, *args.defaults, *args.kw_defaults, node.returns,
            *(arg.annotation for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs)),
            args.vararg.annotation if args.vararg else None,
            args.kwarg.annotation if args.kwarg else None,
            *getattr(node, "type_params", ())]


def _header_loads(expressions: list[ast.AST | None], *, include_nested_bodies=True) -> set[str]:
    """Find names evaluated outside lambda/comprehension-local scopes."""
    result = set()
    pending = [(expression, frozenset()) for expression in expressions if expression is not None]
    while pending:
        node, bound = pending.pop()
        if isinstance(node, ast.Name):
            if isinstance(node.ctx, ast.Load) and node.id not in bound:
                result.add(node.id)
        elif not include_nested_bodies and isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            pending.extend((expression, bound) for expression in _function_header(node) if expression is not None)
        elif not include_nested_bodies and isinstance(node, ast.ClassDef):
            pending.extend((expression, bound) for expression in (*node.decorator_list, *node.bases, *node.keywords))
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


def _nested_body_loads(source: str, node: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str] | None:
    nodes = list(ast.walk(node))
    if not any(item is not node and isinstance(item, _SCOPES) for item in nodes):
        return None
    # Type parameters and class-private names require separate name resolution.
    if any(getattr(item, "type_params", ()) for item in nodes):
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
            owned = _header_loads(definitions[key].body, include_nested_bodies=False)
            if kind == "class" and owned & local:
                # Class locals can still read the module before their first binding.
                return None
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


def contract_source(source, name, budget, slicing=True, *, include_module=True):
    """Keep an entire named definition, including decorators, early exits and mutations."""
    lines = physical_lines(source)
    full = dict(enumerate(lines, 1))
    tree = parse_source(source)
    definitions = [n for n in tree.body
                   if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name]
    if len(definitions) != 1:
        raise ValueError("Informe uma função Python de módulo com definição única.")
    node, = definitions
    start = min([node.lineno, *(d.lineno for d in node.decorator_list)])
    body = {i: full[i] for i in range(start, node.end_lineno + 1)}
    header_used = _header_loads(_function_header(node))
    bound, augmented_globals = _function_names(node)
    used = _nested_body_loads(source, node)
    if used is None:
        used = (_header_loads(node.body) - bound) | augmented_globals
    elif node.name in bound:
        used.discard(node.name)
    builtin_names = set(vars(builtins)) - _module_bindings(tree)
    external = sorted((used | header_used) - builtin_names)
    whole_size = len(source.encode("utf-8"))
    # Include module-level context for free names when it fits. A function is never cut mid-body.
    if (not slicing or (external and include_module)) and whole_size <= budget:
        return full, whole_size, external
    # Only CR, LF and CRLF advance Python source line numbers. Other Unicode separators are literal text.
    original_lines = re.findall(r"[^\r\n]*(?:\r\n|\r|\n|$)", source)
    body_size = sum(len(line.encode("utf-8")) for line in original_lines[start - 1:node.end_lineno])
    if slicing and body_size <= budget:
        return body, body_size, external
    return {}, 0, external


_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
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


def committed_slice(revision, line):
    path = revision.scope
    if not path.casefold().endswith(".py") or not revision.policy.includes(path):
        raise ValueError("Selecione um arquivo Python permitido pela política.")
    index = inventory(revision.location, path, permits=revision.policy.includes)
    if (index.repo, index.commit) != (revision.root, revision.commit):
        raise ValueError("O commit mudou durante o fatiamento.")
    if path not in index.entries:
        raise ValueError("Arquivo Python fora da seleção elegível.")
    source = read_inventory(index, [path]).files.get(path)
    if source is None or privacy_flags({path: source}):
        raise ValueError("O arquivo não está disponível para fatiamento após a verificação de privacidade.")
    return {"path": path, "commit": revision.commit, **slice_text(source, line)}
