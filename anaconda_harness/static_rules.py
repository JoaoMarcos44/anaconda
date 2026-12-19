"""Trusted Bandit-style rules dispatched by Python AST node type."""
from __future__ import annotations

import ast
from collections import defaultdict, deque
from dataclasses import dataclass
from itertools import chain
from typing import Callable

from .slicing import physical_lines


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


def _identity(node, path):
    left = node.left
    for op, right in zip(node.ops, node.comparators):
        if isinstance(op, (ast.Is, ast.IsNot)) and (_value_literal(left) or _value_literal(right)):
            return [node]
        left = right
    return []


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
                yield from selected
            return
    if isinstance(node, ast.For) and _empty_iterable(node.iter):
        yield node.iter
        yield from node.orelse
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
            # Retain the end of the expression even if its middle is too long.
            references.pop()
            partial = True
        references.append({"path": path, "line": line, "role": role, "quote": text})
    if references:
        finding["references"] = references
    if partial:
        finding["partial_evidence"] = True


def inspect_tree(path, source, tree, by_node, limit):
    lines = physical_lines(source)
    findings, omitted = [], 0
    for node in review_nodes(tree):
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
