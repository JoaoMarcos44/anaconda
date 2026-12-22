"""Track data flow between statements in a Python function."""
from __future__ import annotations

import ast
import re
from collections import defaultdict

from .python_bindings import _SCOPES, _TRY, _header_loads

_LOOPS = (ast.For, ast.AsyncFor, ast.While)
_CONTEXTS = (ast.With, ast.AsyncWith)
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


def _literal(node):
    if isinstance(node, ast.Constant):
        return True
    if isinstance(node, ast.UnaryOp) and isinstance(node.operand, ast.Constant):
        value = node.operand.value
        return (isinstance(node.op, ast.Not)
                or isinstance(node.op, (ast.UAdd, ast.USub)) and type(value) in (int, float, complex, bool)
                or isinstance(node.op, ast.Invert) and type(value) in (int, bool))
    return False


def _may_raise(node):
    """Whether evaluating a statement can raise before its normal completion."""
    if isinstance(node, (ast.Pass, ast.Break, ast.Continue, *_TRY)):
        return False
    if isinstance(node, ast.Return) and (node.value is None or _literal(node.value)):
        return False
    if isinstance(node, ast.Expr) and _literal(node.value):
        return False
    return not (isinstance(node, ast.Assign) and _literal(node.value)
                and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name))


def _partial_entry(node):
    """An entered manager can suppress failure in a later entry or a complex target."""
    return len(node.items) > 1 or any(item.optional_vars is not None and not isinstance(item.optional_vars, ast.Name)
                                      for item in node.items)


def _partial_binding(node):
    """Whether a failing statement can already have bound some of its names."""
    if isinstance(node, _CONTEXTS) and _partial_entry(node):
        return True
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        return len(node.names) > 1
    if isinstance(node, (ast.For, ast.AsyncFor, ast.match_case)):
        return True
    if isinstance(node, (ast.Assign, ast.AnnAssign)):
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        if len(targets) != 1 or not isinstance(targets[0], ast.Name):
            return True
    fields = (value for field, value in ast.iter_fields(node) if field not in _BLOCKS)
    return any(isinstance(child, ast.NamedExpr) for value in fields
               for root in (value if isinstance(value, list) else [value]) if isinstance(root, ast.AST)
               for child in ast.walk(root))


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
        # Incoming suppression paths: (source, binding optional, binding not completed, cleanup exit).
        self.suppressed = defaultdict(set)
        self.contexts, self.finally_blocks = {}, {}
        self.unreachable = set()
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
        self._reachable(tree.body)
        self._suppression_paths()
        del self.contexts, self.finally_blocks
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

    def _reachable(self, body):
        """Mark statements after a suite's unconditional exit, retaining separately selectable scopes."""
        def suite(statements, active):
            for node in statements:
                i = self.ids[node]
                if not active:
                    self.unreachable.add(i)
                if isinstance(node, _SCOPES):
                    suite(node.body, True)
                elif isinstance(node, ast.If):
                    left, right = suite(node.body, active), suite(node.orelse, active)
                    active = left or right
                elif isinstance(node, _LOOPS):
                    suite(node.body, active)
                    suite(node.orelse, active)
                elif isinstance(node, _CONTEXTS):
                    falls_through = suite(node.body, active)
                    if active and not falls_through:
                        active = _partial_entry(node) or any(
                            self.ids[child] not in self.unreachable and _may_raise(child) for child in _executed(node.body)
                        )
                elif isinstance(node, _TRY):
                    normal = suite(node.body, active)
                    handlers = []
                    for handler in node.handlers:
                        if not active:
                            self.unreachable.add(self.ids[handler])
                        handlers.append(suite(handler.body, active))
                    normal = suite(node.orelse, normal)
                    final = suite(node.finalbody, active)
                    active = final and (normal or any(handlers))
                elif isinstance(node, ast.Match):
                    ends = []
                    for case in node.cases:
                        if not active:
                            self.unreachable.add(self.ids[case])
                        ends.append(suite(case.body, active))
                    active = any(ends) or (active and not _irrefutable(node.cases[-1]))
                elif isinstance(node, (ast.Return, ast.Raise, ast.Break, ast.Continue)):
                    active = False
            return active

        suite(body, True)

    def _suppression_paths(self):
        """Connect body failures to the continuation of a manager that may suppress them."""
        for i, following in self.contexts.items():
            if i in self.unreachable or not following:
                continue
            node = self.nodes[i]
            body = {self.ids[child] for child in _executed(node.body)}

            def add(source, weak=False, skip=False):
                if source in self.unreachable:
                    return
                paths = {(source, weak, skip, None)}
                parent = self.parent[source]
                while parent is not None and parent != i:
                    if parent in self.finally_blocks:
                        members, exits = self.finally_blocks[parent]
                        if source not in members:
                            paths = {(end, False, False, end) for end in exits if end not in self.unreachable}
                        else:
                            paths = {(end, w, s, end) for end, w, s, _ in paths}
                    parent = self.parent[parent]
                for target in following:
                    self.suppressed[target].update(paths)

            for source in body:
                child = self.nodes[source]
                if _may_raise(child):
                    add(source, weak=True, skip=not _partial_binding(child))
                if source in self.contexts:
                    nested = {self.ids[n] for n in _executed(child.body)}
                    ends = {p for target in self.contexts[source] for p in self.pred[target] if p in nested}
                    ends.update(self.ids[n] for n in _jumps(child.body) if not isinstance(n, ast.Raise))
                    for end in ends:
                        add(end)
            if _partial_entry(node):
                for target in following:
                    self.suppressed[target].add((i, True, False, None))
            if len(node.items) > 1:
                ends = {p for target in following for p in self.pred[target] if p in body}
                ends.update(self.ids[n] for n in _jumps(node.body) if not isinstance(n, ast.Raise))
                for end in ends:
                    add(end)

    def _incoming(self, node, target, name, cleanup=None):
        """Predecessors of node with whether each edge is weak, and the definitions of name raised into node."""
        # A weak edge out of a for header unbinds only its loop target; out of a case clause, any capture.
        include_dead = target in self.unreachable
        edges = [(p, (p, node) in self.weak and name in self.loop_targets.get(p, {name}), False, cleanup)
                 for p in self.pred[node] if include_dead or p not in self.unreachable]
        edges.extend(self.suppressed.get(node, ()))
        inside, bound, header = self.raises.get(node, (False, {}, None))
        # A suppressed exception exposes the state seen by its own cleanup, never that of an unrelated try.
        if header is not None and (inside is None or target in inside or cleanup in inside):
            # Exception edges are weak, so a walk through them reaches every raising statement and then the try.
            if header not in self.pred[node]:
                edges.append((header, False, False, None))
            return edges, (p for p in bound.get(name, ()) if include_dead or p not in self.unreachable)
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
            elif isinstance(node, (*_CONTEXTS, ast.ExceptHandler)):
                if isinstance(node, _CONTEXTS):
                    self.contexts[i] = following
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
                if node.finalbody:
                    members = {self.ids[n] for n in _executed(node.finalbody)}
                    exits = {p for target in (*following, *resumes) for p in self.pred[target] if p in members}
                    self.finally_blocks[i] = members, exits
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
            found.extend(jump for jump in self.jumps[sibling]
                         if target in self.unreachable or jump not in self.unreachable)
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
                    node, weak, skip, cleanup = previous.pop()
                    # A definition reached along a weak edge (case failure, loop exit, exception) or bound only
                    # conditionally by its statement may not have happened.
                    passes = skip or name not in self.defs[node] or name in self.maybe[node] or weak
                    state = node, passes, skip, cleanup
                    if state in visited:
                        continue
                    visited.add(state)
                    steps += 1
                    if steps > 150_000:
                        raise ValueError("O fatiamento excedeu o limite de fluxo. Selecione um escopo menor.")
                    if not skip and name in self.defs[node]:
                        origins.add(node)
                    if passes:
                        incoming, raised = self._incoming(node, target, name, cleanup)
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
        approximations = self.approximate | {"intraprocedural_names", "no_alias_or_heap_tracking"}
        if any(isinstance(self.nodes[i], _CONTEXTS) for i in selected):
            approximations.add("exception_flow")
        return numbers, {"nodes": [{"id": i, "type": type(self.nodes[i]).__name__, "line": _span(self.nodes[i])[0],
                                     "end_line": self.end[i]} for i in sorted(selected)],
                         "edges": [{"from": a, "to": b, "kind": k} for a, b, k in sorted(edges)],
                         "unresolved_names": sorted(unresolved), "approximations": sorted(approximations)}
