"""Trusted Bandit-style rules dispatched by Python AST node type."""
from __future__ import annotations

import ast
from collections import defaultdict
from dataclasses import dataclass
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


def _identity(node, path):
    left = node.left
    for op, right in zip(node.ops, node.comparators):
        if isinstance(op, (ast.Is, ast.IsNot)) and any(
            isinstance(x, ast.Constant) and type(x.value) in (int, float, complex, str, bytes) for x in (left, right)
        ):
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


def inspect_tree(path, source, tree, by_node, limit):
    lines = physical_lines(source)
    findings, omitted = [], 0
    for node in ast.walk(tree):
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
    return sorted(findings, key=lambda f: (f["line"], f["column"], f["rule_id"])), omitted
