"""Resolve caller targets and retain the source lines that support a call."""
from __future__ import annotations

import ast
import io
import re
import tokenize
from collections import Counter
from dataclasses import dataclass
from functools import cached_property
from itertools import chain
from pathlib import PurePosixPath

from . import envelope
from .architecture import _aliases, _module
from .python_aliases import _dotted_name, _import_lines
from .python_calls import _CallScope, _ImportIndex
from .python_flow import _IterationScope, _function_calls
from .question_mentions import mentioned_locals
from .slicing import _first_parameter, _scope_binding_counts, parse_source
from .source_layout import _MAX_LINE, _PARSE_ERRORS, _masked, _normalized, caller_rows


class _CallerFile:
    """Walk the current caller file once, stopping at the last function actually requested."""

    def __init__(self, source):
        self.source = source
        self.tree = parse_source(source)
        self.lines = source.split("\n")
        self._pending = ast.walk(self.tree)
        self._found = {}

    def function(self, caller):
        key = caller.leaf, caller.last
        if key not in self._found:
            for node in self._pending:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    here = node.name, node.end_lineno
                    self._found.setdefault(here, node)
                    if here == key:
                        break
        return self._found.get(key)

    @cached_property
    def bindings(self):
        return _scope_binding_counts(self.tree.body, [])[0]


class PythonTargets:
    """Module names and their definitions from the same authorized lookup as the caller."""

    def __init__(self, files, found, scope, *, module_paths=None):
        self.files = files
        self.modules = {}
        self.definitions = set()
        self.owners = {}
        self._verified = {}
        self._caller_bindings = {}
        self._caller_file = None
        for path in files if module_paths is None else module_paths:
            if path.casefold().endswith(".py"):
                for name in _aliases(_module(path), scope):
                    self.modules.setdefault(name, set()).add(path)
        for item in found:
            if item.path.casefold().endswith(".py"):
                self.definitions.add((item.path, item.owner or item.name))
                self.owners.setdefault(item.leaf, set()).add((item.path, item.owner))

    @cached_property
    def imports(self):
        files = self.files

        def load_tree(path):
            source = files.get(path)
            if source is None or ("import" not in source and not path.endswith("/__init__.py")):
                return None
            try:
                return parse_source(source)
            except _PARSE_ERRORS:
                return None

        return _ImportIndex(self.modules, self.definitions, load_tree)

    @cached_property
    def definition_counts(self):
        """Number of distinct paths that can supply each top-level name."""
        return Counter(name for _, name in self.definitions)

    def caller_file(self, source):
        # Callers are visited file by file. Do not keep another tree for every path.
        if self._caller_file is None or self._caller_file.source != source:
            self._caller_file = _CallerFile(source)
        return self._caller_file

    def module_bindings(self, path, tree):
        """Share the module map across callers in one question."""
        if path not in self._caller_bindings:
            self._caller_bindings[path] = self.imports.bindings(path, tree)
        return self._caller_bindings[path]

    def call_scope(self, path, tree, function):
        return _CallScope(self.module_bindings(path, tree), path, function, self.imports)

    def has_binding(self, path, owner, leaf):
        """Check each requested declaration once against this inventory."""
        key = path, owner, leaf
        if key not in self._verified:
            self._verified[key] = self._check_binding(path, owner, leaf)
        return self._verified[key]

    def _check_binding(self, path, owner, leaf):
        if (path, owner) not in self.owners.get(leaf, ()):
            return False
        tree = parse_source(self.files[path])
        classes = []
        bindings, _ = _scope_binding_counts(tree.body, classes)
        if bindings["*"] or bindings[owner or leaf] != 1:
            return False
        if not owner:
            return True
        cls = next(node for node in classes if node.name == owner)
        members, _ = _scope_binding_counts(cls.body, [])
        return members[leaf] == 1 and not bindings[f"{owner}.{leaf}"]


def _method_receiver(function):
    """The first positional argument identifies the instance or class unless rebound."""
    name = _first_parameter(function)
    if not name:
        return None
    for decorator in function.decorator_list:
        if ((isinstance(decorator, ast.Name) and decorator.id == "staticmethod")
                or (isinstance(decorator, ast.Attribute) and decorator.attr == "staticmethod")):
            return None
    bindings, _ = _scope_binding_counts(function.body, [])
    return None if bindings[name] else name


def _method_call_binding(func, path, owner, leaf, target_path):
    """A receiver name and the import it needs, or None when it is unrelated."""
    if not isinstance(func, ast.Attribute) or func.attr != leaf:
        return None
    receiver = func.value.func if isinstance(func.value, ast.Call) else func.value
    if isinstance(receiver, ast.Name):
        return receiver.id, ("definition", target_path, owner), path == target_path and receiver.id == owner
    if isinstance(receiver, ast.Attribute) and receiver.attr == owner and (name := _dotted_name(receiver.value)):
        return name, ("module", target_path, ""), False
    return None


def _python_caller(source, caller, targets):
    try:
        module = targets.caller_file(source) if targets is not None else _CallerFile(source)
    except _PARSE_ERRORS:
        return None, None
    return module, module.function(caller)


def module_test_calls(path, source, uses, targets, links):
    """Resolve unconditional module-level calls and assertions without entering nested scopes."""
    try:
        tree = links.caller_file(_normalized(source)).tree
    except _PARSE_ERRORS:
        return set()
    wanted = {(d.path, d.leaf) for d in targets if not d.owner and links.has_binding(d.path, "", d.leaf)}
    bindings = links.module_bindings(path, tree)
    hits = set()
    for statement in tree.body:
        if not isinstance(statement, (ast.Assert, ast.Expr)):
            continue
        value = statement.test if isinstance(statement, ast.Assert) else statement.value
        # Later comparisons short-circuit. The first two operands are evaluated together.
        operands = (value.left, value.comparators[0]) if isinstance(value, ast.Compare) else (value,)
        for call in operands:
            if not isinstance(call, ast.Call) or call.func.end_lineno not in uses:
                continue
            func = call.func
            name = _dotted_name(func.value) if isinstance(func, ast.Attribute) else _dotted_name(func)
            binding = bindings.names.get(name)
            if not binding:
                continue
            if isinstance(func, ast.Name) and binding[0] == "definition":
                target = binding[1:]
            elif isinstance(func, ast.Attribute) and binding[0] == "module":
                target = binding[1], func.attr
            else:
                continue
            if target not in wanted or target in bindings.changed:
                continue
            if any(origin.binding == binding and origin.statement.end_lineno < call.lineno
                   for origin in bindings.imports.get(name, ())):
                hits.add(func.end_lineno)
    return hits


def only_parameter_mentions(source, caller, lines, uses, words, targets=None, *, declarations_only=False):
    """Every matching token must be a parameter or a read of that parameter inside the body."""
    if min(uses) > caller.signature_end or declarations_only and max(uses) > caller.signature_end:
        return False
    _, function = _python_caller(_normalized(source), caller, targets)
    if function is None:
        return False
    args = function.args
    params = [a for a in (*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg)
              if a and a.arg in words]
    if not params:
        return False
    local = {p.arg for p in params}
    known = Counter((p.lineno, p.arg) for p in params)
    occurrences = Counter((n, word) for n in uses for word in re.findall(r"\w+", lines[n - 1]) if word in words)
    if declarations_only:
        return known == occurrences
    for statement in function.body:
        for node in ast.walk(statement):
            if isinstance(node, (ast.Import, ast.ImportFrom, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                return False
            if isinstance(node, ast.Name) and node.id in local:
                if not isinstance(node.ctx, ast.Load):
                    return False
                known[node.lineno, node.id] += 1
    # Keep uncertain uses, including attributes, keyword labels, defaults or a different alias on the same line.
    return known == occurrences


def _python_calls(module, function, lines, caller, owner, leaf, target_path, targets, direct=None):
    """Inspect only the named function's own calls, using the same shadowing rules as search."""
    python_target = targets and target_path and target_path.casefold().endswith(".py")
    candidates = targets.owners.get(leaf, ()) if python_target else ()
    if python_target and not owner and (target_path, "") not in candidates:
        # A plain name prefers the module function. A whole-file fallback
        # can still identify a method if only one class defines that name.
        owners = [name for path, name in candidates if path == target_path]
        if len(owners) != 1:
            return {}, set(), {}
        owner, = owners
    if python_target and not targets.has_binding(target_path, owner, leaf):
        return {}, set(), {}
    parameter = None
    if owner and caller.path == target_path and caller.owner == owner:
        parameter = _method_receiver(function)
    scope = None
    if python_target:
        scope = targets.call_scope(caller.path, module.tree, function)
    # A unique free function may appear as a bare call in a file with no competing binding.
    allow_bare = False
    if scope and not owner and caller.path != target_path and not scope.origin(leaf):
        bindings = module.bindings
        allow_bare = not (bindings[leaf] or bindings["*"]) and targets.definition_counts[leaf] == 1
    calls, evidence, exports = {}, set(), {}
    target_member = f"{owner}.{leaf}" if owner else leaf

    def add_call(call, local):
        # An ordinary call has no gap between its source and execution.
        calls.setdefault(call, call.lineno)
        if isinstance(local, _IterationScope) and local.consumed_at:
            calls[call] = max(calls[call], local.consumed_at.lineno)
            evidence.update(local.proof)

    for call, shadowed in _function_calls(function, scope, receiver=parameter):
        func = call.func
        at = shadowed.consumed_at if isinstance(shadowed, _IterationScope) and shadowed.consumed_at else call
        # Only collect import evidence for a call that can enter the prompt.
        if len(lines[call.lineno - 1]) > _MAX_LINE or len(lines[func.end_lineno - 1]) > _MAX_LINE:
            continue
        if scope is None:
            if (isinstance(func, ast.Name) and func.id == leaf and func.id not in shadowed
                    or isinstance(func, ast.Attribute) and func.attr == leaf):
                add_call(call, shadowed)
            continue
        if not owner:
            link = scope.function_link(call, shadowed)
            bare = (allow_bare and isinstance(func, ast.Name) and func.id == leaf
                    and leaf not in shadowed and not scope.copied(leaf))
            if link.target != (target_path, leaf) and not bare:
                continue
            name = func.id if isinstance(func, ast.Name) else _dotted_name(func.value)
            origin = scope.origin(name, at)
            alias = scope.copied(name)
            if alias:
                evidence.update(alias.rows)
            if origin and (alias or link.export or isinstance(func, ast.Attribute)
                           or name != leaf or name in scope.reused_imports):
                evidence.update(_import_lines(origin))
            elif origin and direct is not None and caller.path != target_path and link.target == (target_path, leaf):
                # A plain import can explain the connection, but is not required to read a bare call.
                node = origin.statement
                if isinstance(node, ast.ImportFrom) and len(node.names) == 1 and node.lineno == node.end_lineno:
                    text = lines[node.lineno - 1]
                    if len(text) <= _MAX_LINE and ";" not in text:
                        direct[node.lineno] = text
            if link.replacement:
                statement, receiver, source = link.replacement
                evidence.update(range(statement.lineno, statement.end_lineno + 1))
                evidence.update(_import_lines(receiver))
                evidence.update(_import_lines(source))
            if link.first_load:
                evidence.update(_import_lines(link.first_load))
            if exported := link.export:
                proof = exports.setdefault(link.site[0], set())
                proof.update(_import_lines(exported.origin))
                proof.update(exported.rows)
            add_call(call, shadowed)
            continue
        if (parameter and isinstance(func, ast.Attribute) and func.attr == leaf
                and isinstance(func.value, ast.Name) and func.value.id == parameter):
            if not scope.shadowed(f"{parameter}.{leaf}", shadowed, at) and not scope.overwritten(target_path, target_member):
                add_call(call, shadowed)
            continue
        resolution = _method_call_binding(func, caller.path, owner, leaf, target_path)
        if resolution is None:
            continue
        name, expected, same_module = resolution
        origin = scope.origin(name, at)
        if not origin and not same_module:
            continue
        member = target_member if expected[0] == "module" else leaf
        captured = owner if origin and expected[0] == "definition" else ""
        if (scope.overwritten(target_path, target_member, captured=captured)
                or scope.shadowed(f"{name}.{member}", shadowed, at)):
            continue
        if origin:
            if scope.resolve(name, at) != expected:
                continue
            evidence.update(_import_lines(origin))
            if alias := scope.copied(name):
                evidence.update(alias.rows)
        add_call(call, shadowed)
    return calls, evidence, exports


def _python_call_window(call, lines, last, after):
    """Keep the usual window for short calls. Long ones must still show the callee."""
    window = range(call.lineno, min(last, call.lineno + after) + 1)
    if call.end_lineno in window:
        return window
    # In a chain the method can occur far from both ends of the expression.
    base = call.func.value if isinstance(call.func, ast.Attribute) else call.func
    anchors = (call.func.end_lineno, call.lineno, base.lineno)

    def cost(numbers):
        # The header is constant. Line numbers, gaps and the escape legend can change.
        pairs = ((n, lines[n - 1]) for n in numbers if lines[n - 1].strip())
        return len(envelope.framed(envelope.block("", "", pairs)).encode("utf-8"))

    budget = cost(window)
    rows = set()
    for n in chain(anchors, (call.end_lineno, call.end_lineno - 1), window):
        if len(rows) == len(window):
            break
        if n in rows or not lines[n - 1].strip() or len(lines[n - 1]) > _MAX_LINE:
            continue
        if n in anchors or cost(rows | {n}) <= budget:
            rows.add(n)
    return rows


def _has_python_comment(lines):
    """A Markdown heading or URL fragment inside a string is part of the literal."""
    if not any("#" in line for line in lines):
        return False
    text = "\n".join(lines)
    try:
        tokens = tokenize.generate_tokens(io.StringIO(text).readline)
        return any(token.type == tokenize.COMMENT for token in tokens)
    except (SyntaxError, ValueError, RecursionError, MemoryError, tokenize.TokenError):
        return True


def _assigned_name(node):
    if isinstance(node, ast.Assign) and len(node.targets) == 1:
        target = node.targets[0]
    elif isinstance(node, ast.AnnAssign) and isinstance(node.annotation, ast.Name):
        target = node.target
    else:
        return None
    return target if isinstance(target, ast.Name) else None


def _literal_target(node):
    target = _assigned_name(node)
    if target is not None and isinstance(node.value, ast.Constant) and isinstance(node.value.value, (str, bytes)):
        return target
    return None


def _literal_assignments(function, rows, lines, gaps):
    """Inspect the entire statement even when the caller window ends inside it."""
    for position, node in enumerate(function.body):
        if node.lineno not in rows:
            continue
        target = _literal_target(node)
        if (node.lineno in gaps and node.lineno == node.end_lineno and isinstance(node, ast.Assign)
                and isinstance(node.value, ast.Constant)):
            target = _assigned_name(node)
        if target is None:
            continue
        value = node.value
        # AST columns count UTF-8 bytes. Leave shared lines and possible inline notes intact.
        numbers = range(node.lineno, node.end_lineno + 1)
        if (rows[node.lineno].encode("utf-8")[:node.col_offset].strip()
                or lines[node.end_lineno - 1].encode("utf-8")[node.end_col_offset:].strip()
                or len(numbers) > 1 and _has_python_comment(lines[node.lineno - 1:node.end_lineno])):
            continue
        size = value.end_col_offset - value.col_offset
        size += sum(len(lines[n - 1].encode("utf-8")) + 1 for n in range(value.lineno, value.end_lineno))
        yield target, numbers, size, position


def _direct_result(before, after, calls, lines, replaced=()):
    """Require the directly assigned value to survive until a one-line return."""
    assigned = _assigned_name(before)
    if (assigned is None or before.value not in calls
            or not isinstance(after, ast.Return) or after.lineno != after.end_lineno):
        return None
    if assigned.id in replaced:
        return None
    line = lines[after.lineno - 1].encode("utf-8")
    if line[:after.col_offset].strip() or line[after.end_col_offset:].strip():
        return None
    # Only a directly returned name counts. A local inside a comprehension can have the same spelling.
    values = after.value.elts if isinstance(after.value, ast.Tuple) else (after.value,)
    if any(isinstance(n, ast.Name) and n.id == assigned.id for n in values):
        return after.lineno
    return None


def _call_results(body, rows, lines, calls, after, code_bytes):
    """Recover short results across gaps and recognize simple returns we can omit as a last resort."""
    added, removable = set(), set()
    for index, result in enumerate(body):
        if not index or after < 1 or not isinstance(result, ast.Return):
            continue
        # Count statements across blank lines and comments. Reserve one slot for
        # the return and keep the original window bound even if a label is omitted.
        position = index - 1
        before = body[position]
        replaced = []
        while position and index - position < after:
            target = _literal_target(before)
            if target is None or before.lineno != before.end_lineno:
                break
            replaced.append(target.id)
            position -= 1
            before = body[position]
        # Multi-line statements have their own window rules.
        if before.lineno not in rows or before.lineno != before.end_lineno:
            continue
        number = _direct_result(before, result, calls, lines, replaced)
        if not number:
            continue
        if number in rows:
            # Never remove another call, an assignment expression or an intervening computation.
            values = result.value.elts if isinstance(result.value, ast.Tuple) else (result.value,)
            if all(isinstance(value, (ast.Name, ast.Constant)) for value in values):
                removable.add(number)
        elif len(lines[number - 1].encode("utf-8")) <= min(code_bytes, _MAX_LINE):
            rows[number] = lines[number - 1]
            added.add(number)
    return added, frozenset(removable)


def _result_after_literal(body, position, calls, lines):
    if position == 0 or position + 1 >= len(body):
        return None
    before, literal, after = body[position - 1:position + 2]
    if after.lineno == literal.end_lineno + 1:
        return _direct_result(before, after, calls, lines, (_assigned_name(literal).id,))
    return None


def _python_caller_rows(function, rows, lines, calls, question, after):
    """Keep the call and its result when neighboring strings outweigh the rest of the visible code."""
    # A generator's window can contain unrelated statements before it is read.
    gaps = {n for call, end in calls.items() if end > call.end_lineno
            for n in range(call.end_lineno + 1, min(end, call.lineno + after + 1))}
    candidates = list(_literal_assignments(function, rows, lines, gaps))
    covered = {n for _, numbers, _, _ in candidates for n in numbers}
    code_bytes = sum(len(text.encode("utf-8")) for n, text in rows.items() if n not in covered and text.strip())
    call_sites = set(calls)
    optional, results = _call_results(function.body, rows, lines, call_sites, after, code_bytes)
    # Several short labels can crowd out the entire caller. An already oversized
    # literal must not cause us to drop an ordinary short label beside it.
    small_bytes = sum(size for _, numbers, size, _ in candidates if len(numbers) == 1 and size <= code_bytes)
    large = {target: (numbers, position) for target, numbers, size, position in candidates
             if size > code_bytes or (len(numbers) == 1 and small_bytes > code_bytes)}
    intervening = {target: (numbers, position) for target, numbers, _, position in candidates
                   if target.lineno in gaps and len(numbers) == 1 and isinstance(function.body[position], ast.Assign)}
    reducible = intervening | large
    if not reducible:
        return rows, frozenset(optional), results

    # Preserve visible state changes and code that can inspect its own locals.
    references, external = set(), set()
    for item in ast.walk(function):
        if isinstance(item, ast.Name) and item not in reducible:
            references.add(item.id)
        elif isinstance(item, (ast.Global, ast.Nonlocal)):
            external.update(item.names)
    if references & {"locals", "vars", "eval", "exec", "dir"}:
        return rows, frozenset(optional), results
    if question:
        references.update(mentioned_locals(question, function.name))
    unused = set()
    for target, (numbers, position) in reducible.items():
        if target.id in external or target not in large and target.id in references:
            continue
        if len(numbers) > 1:
            visible = [n for n in numbers if n in rows]
            result = _result_after_literal(function.body, position, call_sites, lines)
            if result and result not in rows:
                text = lines[result - 1]
                replaced = sum(len(rows[n].encode("utf-8")) for n in visible)
                if len(text.encode("utf-8")) <= min(code_bytes, replaced, _MAX_LINE):
                    # The replacement must never displace a call when the prompt barely fits.
                    rows[result] = text
                    optional.add(result)
                    unused.update(visible)
                    continue
            if len(visible) < len(numbers):
                # A partial literal cannot be restored without exceeding the line window.
                unused.update(visible)
                continue
        # Multi-line text stays visible whenever it fits. Drop its entire span as one fallback.
        if len(numbers) > 1 or target.id in references:
            optional.update(numbers)
        else:
            unused.update(numbers)
    return {n: rows[n] for n in rows if n not in unused}, frozenset(optional), results


def _owner_header(tree, function, owner, lines):
    """A simple one-line class declaration for this exact method, without comments or executable bases."""
    for cls in tree.body:
        if isinstance(cls, ast.ClassDef) and cls.name == owner and function in cls.body:
            text = lines[cls.lineno - 1]
            if len(text) <= _MAX_LINE and re.fullmatch(r"[ \t]*class[ \t]+\w+[ \t]*(?:\([\w., \t]*\)[ \t]*)?:[ \t]*", text):
                return cls.lineno, text
            break
    return None


@dataclass(frozen=True)
class CallSite:
    """The caller, its import proof, optional text and results to drop only as a last resort."""
    rows: dict[int, str]
    exports: dict[str, tuple[dict[int, str], str]]
    optional: frozenset[int]
    results: frozenset[int] = frozenset()
    direct_imports: tuple[tuple[int, str], ...] = ()
    owner_header: tuple[int, str] | None = None
    call_lines: frozenset[int] = frozenset()

    def required_rows(self, *, include_results=True):
        omit = self.optional if include_results else self.optional | self.results
        if not omit:
            return self.rows
        return {n: text for n, text in self.rows.items() if n not in omit}


def call_rows(source, caller, callee, after=5, *, target_path=None, targets=None, question="",
              with_direct_imports=False, with_call_lines=False):
    """Keep mandatory alias evidence in the call rows. Plain imports can be requested separately."""
    owner, _, callee_leaf = callee.replace("::", ".").rpartition(".")
    source = _normalized(source)
    wanted = set(range(caller.start, caller.signature_end + 1))
    exports = {}
    direct = {} if with_direct_imports else None
    function = None
    if caller.path.casefold().endswith(".py"):
        module, function = _python_caller(source, caller, targets)
        if function is None:
            return {}
        lines = module.lines
        calls, imports, exports = _python_calls(module, function, lines, caller, owner, callee_leaf,
                                                target_path, targets, direct)
        wanted.update(imports)
        for call in calls:
            wanted.update(_python_call_window(call, lines, caller.last, after))
    else:
        lines = source.split("\n")
        masked = _masked(PurePosixPath(caller.path).suffix.casefold(), source)
        if masked is None or caller.body_columns is None:
            return {}
        pattern = re.compile(rf"(?<![\w$]){re.escape(callee_leaf)}[ \t]*(?:<[^()<>]*>[ \t]*)?!?\(")
        left, right = caller.body_columns
        calls = [n for n in range(caller.signature_end, caller.last + 1)
                 if len(lines[n - 1]) <= _MAX_LINE and pattern.search(
                     masked[n - 1], left + 1 if n == caller.signature_end else 0,
                     right if n == caller.last else len(lines[n - 1]))]
        for n in calls:
            wanted.update(range(n, min(caller.last, n + after) + 1))
    if not calls:
        return {}
    rows = {n: lines[n - 1] for n in sorted(wanted)}
    optional = results = frozenset()
    if function is not None:
        # A standalone comment will not be sent. Do not let it inflate the allowance for literals.
        if any(text.lstrip().startswith("#") for text in rows.values()):
            rows = caller_rows(caller.path, source, rows)
        rows, optional, results = _python_caller_rows(function, rows, lines, calls, question, after)
    # Blank lines participate in a complete literal span. Keep them when restoring it.
    rows = {n: rows[n] for n in sorted(rows) if rows[n].strip() or n in optional}
    header = None
    if function and caller.owner and with_direct_imports:
        header = _owner_header(module.tree, function, caller.owner, lines)
    # A reference or alias assignment can precede the call. In a wrapped
    # attribute chain the callee is on the last line of the function expression.
    locations = frozenset(call.func.end_lineno for call in calls) if function and with_call_lines else frozenset()
    if not exports and not optional and not results and not direct and not header and not locations:
        return rows
    links = {}
    for path, numbers in exports.items():
        text = targets.files[path]
        original = _normalized(text).split("\n")
        links[path] = ({n: original[n - 1] for n in sorted(numbers) if original[n - 1].strip()}, text)
    return CallSite(rows, links, optional, results, tuple(sorted(direct.items())) if direct else (), header, locations)
