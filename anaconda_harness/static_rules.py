"""Trusted Bandit-style rules dispatched by Python AST node type."""
from __future__ import annotations

import ast
from collections import defaultdict, deque
from dataclasses import dataclass
from itertools import chain
from typing import Callable


@dataclass(frozen=True)
class Rule:
    id: str
    name: str
    severity: str
    nodes: tuple[type, ...]
    observation: str
    recommendation: str
    matches: Callable

    def describe(self):
        return {"id": self.id, "name": self.name, "severity": self.severity,
                "node_types": [n.__name__ for n in self.nodes], "recommendation": self.recommendation}


def _mutable(node, path):
    return [d for d in [*node.args.defaults, *node.args.kw_defaults]
            if isinstance(d, (ast.List, ast.Dict, ast.Set, ast.ListComp, ast.DictComp, ast.SetComp))]


def _swallowed(node, path):
    return [node] if node.type is None and len(node.body) == 1 and isinstance(node.body[0], ast.Pass) else []


def _value_literal(node):
    if isinstance(node, ast.Constant):
        return type(node.value) in (int, float, complex, str, bytes)
    # A leading sign is a separate node, even for a numeric literal.
    return (isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd))
            and isinstance(node.operand, ast.Constant) and type(node.operand.value) in (int, float, complex))


def _identity_operands(node):
    left = node.left
    for op, right in zip(node.ops, node.comparators):
        if isinstance(op, (ast.Is, ast.IsNot)) and (_value_literal(left) or _value_literal(right)):
            return left, right
        left = right


def _identity(node, path):
    return [node] if _identity_operands(node) else []


def _assertion(node, path):
    condition = node.test
    if isinstance(condition, ast.Constant) and bool(condition.value):
        return []
    if isinstance(condition, ast.Name) and condition.id == "__debug__":
        return []
    filename = path.rsplit("/", 1)[-1]
    if "tests" in path.split("/") or filename.startswith("test_") or filename.endswith("_test.py"):
        return []
    return [node]


RULES = (
    Rule("ANA101", "Valor padrão mutável", "MEDIUM", (ast.FunctionDef, ast.AsyncFunctionDef),
         "O valor padrão da coleção é compartilhado entre chamadas.",
         "Se a coleção deve ser privada à chamada, use None e crie a coleção no corpo.", _mutable),
    Rule("ANA102", "Exceção silenciada", "MEDIUM", (ast.ExceptHandler,),
         "Um except sem tipo descarta a exceção com pass.",
         "Delimite a exceção esperada e registre ou trate o erro conforme o contrato.", _swallowed),
    Rule("ANA103", "Identidade de um literal", "LOW", (ast.Compare,),
         "A comparação usa identidade de objeto com um literal de valor.",
         "Verifique se o contrato exige comparar valores com == ou !=.", _identity),
    Rule("ANA104", "Validação removível", "LOW", (ast.Assert,),
         "O interpretador pode remover esta asserção com otimização.",
         "Se a condição é obrigatória em produção, valide-a explicitamente.", _assertion),
)
BY_ID = {rule.id: rule for rule in RULES}


def catalog():
    return [r.describe() for r in RULES]


def dispatch(rules):
    by_node = defaultdict(list)
    for rule in rules:
        for kind in rule.nodes:
            by_node[kind].append(rule)
    return by_node


def _empty_iterable(node):
    if isinstance(node, (ast.List, ast.Tuple)):
        return not node.elts
    if isinstance(node, ast.Dict):
        return not node.keys
    return isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)) and not node.value


def _simple_truth(node):
    if isinstance(node, ast.Constant):
        return bool(node.value)
    if _empty_iterable(node):
        return False
    if isinstance(node, ast.UnaryOp) and _value_literal(node):
        return bool(node.operand.value)
    return None


def _literal_truth(node):
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        value = _simple_truth(node.operand)
        return None if value is None else not value
    if isinstance(node, ast.BoolOp):
        stop_value = isinstance(node.op, ast.Or)
        for operand in node.values:
            value = _simple_truth(operand)
            if value is None or value is stop_value:
                return value
        return not stop_value
    return _simple_truth(node)


def _comprehension_children(node):
    # The iterable and earlier filters can still run even when no result can be produced.
    for index, clause in enumerate(node.generators):
        if _empty_iterable(clause.iter) or any(_literal_truth(test) is False for test in clause.ifs):
            yield from node.generators[:index + 1]
            return
    yield from ast.iter_child_nodes(node)


_EXITS = (ast.Return, ast.Raise, ast.Break, ast.Continue)


def _has_direct_exit(statements):
    return any(isinstance(stmt, _EXITS) for stmt in statements)


def _ends_suite(stmt):
    """Only conclude that the following statement cannot run from local syntax."""
    while isinstance(stmt, ast.If):
        truth = _literal_truth(stmt.test)
        if truth is not False and not _has_direct_exit(stmt.body):
            return False
        if truth is True:
            return True
        if len(stmt.orelse) != 1 or not isinstance(stmt.orelse[0], ast.If):
            return _has_direct_exit(stmt.orelse)
        stmt = stmt.orelse[0]

    if isinstance(stmt, (ast.Try, ast.TryStar)):
        return _has_direct_exit(stmt.finalbody)
    if isinstance(stmt, ast.Match):
        last = stmt.cases[-1]
        return (last.guard is None and isinstance(last.pattern, ast.MatchAs) and last.pattern.pattern is None
                and all(_has_direct_exit(case.body) for case in stmt.cases))
    if isinstance(stmt, ast.For) and isinstance(stmt.iter, (ast.List, ast.Tuple)):
        # A break or continue can still reach the next statement outside the loop.
        return (isinstance(stmt.body[0], (ast.Return, ast.Raise))
                and any(not isinstance(item, ast.Starred) for item in stmt.iter.elts))
    return isinstance(stmt, _EXITS)


def _reachable(statements, *, module=False):
    """Stop within this suite only. A handler, finally block or loop else is a separate suite."""
    remaining = iter(statements)
    for index, statement in enumerate(remaining):
        yield statement
        # An elif is the only statement in its parent's else suite. Avoid rescanning its tail.
        if index + 1 < len(statements) and _ends_suite(statement):
            if module:
                # Review top-level definitions independently of whether the file can be imported.
                definitions = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
                yield from (item for item in remaining if isinstance(item, definitions))
            return


def _possible_children(node):
    """Only prune a branch when the syntax itself fixes the outcome."""
    if isinstance(node, (ast.If, ast.While, ast.IfExp)):
        value = _literal_truth(node.test)
        if value is not None:
            yield node.test
            selected = node.body if value else node.orelse
            if isinstance(node, ast.IfExp):
                yield selected
            else:
                yield from _reachable(selected)
            return
    if isinstance(node, ast.For) and _empty_iterable(node.iter):
        yield node.iter
        yield from _reachable(node.orelse)
        return
    if isinstance(node, ast.Assert) and _literal_truth(node.test) is True:
        yield node.test
        return
    if isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
        yield from _comprehension_children(node)
        return
    if isinstance(node, ast.comprehension):
        if _empty_iterable(node.iter):
            yield node.iter
            return
        yield node.target
        yield node.iter
        for test in node.ifs:
            yield test
            if _literal_truth(test) is False:
                break
        return
    if isinstance(node, ast.BoolOp):
        stop_value = isinstance(node.op, ast.Or)
        for operand in node.values:
            yield operand
            if _literal_truth(operand) is stop_value:
                break
        return
    if isinstance(getattr(node, "body", None), list):
        for field, value in ast.iter_fields(node):
            if isinstance(value, ast.AST):
                yield value
            elif isinstance(value, list):
                if field in {"body", "orelse", "finalbody"}:
                    yield from _reachable(value, module=isinstance(node, ast.Module))
                else:
                    yield from (item for item in value if isinstance(item, ast.AST))
        return
    yield from ast.iter_child_nodes(node)


def review_nodes(tree):
    """Use the same breadth-first order for rule planning and dispatch."""
    pending = deque([tree])
    while pending:
        node = pending.popleft()
        yield node
        pending.extend(_possible_children(node))


def _supporting_lines(node, match):
    """Cite the parameter, handler or condition behind a multiline observation."""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and match.lineno != node.lineno:
        yield node.lineno, "definition"
        args = node.args
        positional = [*args.posonlyargs, *args.args]
        pairs = zip(positional[len(positional) - len(args.defaults):], args.defaults)
        for arg, default in chain(pairs, zip(args.kwonlyargs, args.kw_defaults)):
            if match is default:
                if arg.lineno != node.lineno:
                    yield arg.lineno, "definition"
                break
    if isinstance(node, ast.ExceptHandler):
        yield node.body[0].lineno, "context"
        return
    predicate = isinstance(node, ast.Assert)
    span = node.test if predicate else match
    for line in range(span.lineno, span.end_lineno + 1):
        yield line, "guard" if predicate else "context"


def _add_support(finding, lines, node, match):
    path = finding["path"]
    primary = finding["line"]
    partial = len(lines[primary - 1]) > 480
    references = []
    decisive = set()
    if isinstance(node, ast.Compare) and node.end_lineno - node.lineno > 8 and (pair := _identity_operands(node)):
        left, right = pair
        decisive.update((left.lineno, left.end_lineno, right.lineno, right.end_lineno))
        # Between the operands the only possible words outside comments are "is" and "not".
        for line in range(left.end_lineno + 1, right.lineno):
            code = lines[line - 1].partition("#")[0]
            if "is" in code or "not" in code:
                decisive.add(line)
    for line, role in _supporting_lines(node, match):
        if line == primary:
            continue
        text = lines[line - 1]
        if not text.strip():
            continue
        if text.splitlines() != [text] or len(path) > 2048:
            partial = True
            continue
        if len(text) > 480:
            partial = True
            start = max(0, len(text) - len(text.lstrip()) - 80)
            text = text[start:start + 480]
        if len(references) == 8:
            # Keep the identity comparison visible even when it is in the middle of a long chain.
            partial = True
            # At most four operand boundaries and two operator lines have priority.
            drop = next(i for i in reversed(range(len(references))) if references[i]["line"] not in decisive)
            references.pop(drop)
        references.append({"path": path, "line": line, "role": role, "quote": text})
    if references:
        finding["references"] = references
    if partial:
        finding["partial_evidence"] = True


def inspect_tree(path, source, tree, by_node, limit, *, candidates=None):
    from .python_bindings import physical_lines

    lines = physical_lines(source)
    findings, omitted = [], 0
    nodes = review_nodes(tree) if candidates is None else candidates
    for node in nodes:
        for rule in by_node.get(type(node), ()):
            for match in rule.matches(node, path):
                if len(findings) >= limit:
                    omitted += 1
                    continue
                line = match.lineno
                source_line = lines[line-1]
                bom = line == 1 and source_line.startswith("\ufeff")
                parsed_line = source_line[1:] if bom else source_line
                # AST columns are UTF-8 byte offsets in the text parsed without a leading BOM.
                column = len(parsed_line.encode("utf-8")[:match.col_offset].decode("utf-8")) + 1
                # Quotes index the original decoded line, where the BOM is still present.
                start = max(0, column + int(bom) - 81) if len(source_line) > 480 else 0
                findings.append({"rule_id": rule.id, "severity": rule.severity, "path": path,
                                 "line": line, "column": column, "quote": source_line[start:start + 480],
                                 "quote_start_column": start + 1,
                                 "observation": rule.observation, "recommendation": rule.recommendation})
                _add_support(findings[-1], lines, node, match)
    return sorted(findings, key=lambda f: (f["line"], f["column"], f["rule_id"])), omitted
