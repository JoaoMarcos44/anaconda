"""Exercise mapping and helper evidence at the serialized conversation boundary."""

import ast

import pytest

from anaconda_harness import conversation
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope, Prompt, SourceContext
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.slicing import contract_source


PATH = "src/sample.py"
QUESTION = f"Confira calcular() no arquivo {PATH}."


def contexts(tmp_path, source, selections, external):
    repo = tmp_path / "repo"
    fixture_repository(repo, {PATH: source}, "Mapping context fixture")
    scope = GitScope(repo, PATH, tmp_path / "profile")
    revision = scope.revision()
    lines = source.splitlines()
    result = {}
    tree = ast.parse(source)
    for name, numbers in selections.items():
        # R7/R3(b): a name whose def, class or module assignment is on the sent rows is not external.
        sent = {node.name for node in tree.body
                if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.lineno in numbers}
        sent |= {target.id for node in tree.body if isinstance(node, ast.Assign) and node.lineno in numbers
                 for target in node.targets if isinstance(target, ast.Name)}
        payload = {"path": PATH, "lines": [(n, lines[n - 1]) for n in numbers],
                   "external_names": [item for item in external if item not in sent]}
        text = conversation._numbered_source("alvo", payload)
        result[name] = SourceContext(revision, (PATH,), text, tuple(numbers))
    return scope, result


def wire_size(context):
    return Prompt(ChatSettings().instructions, context, conversation._messages([], QUESTION)).size()


def send(monkeypatch, scope, budget):
    sent = []

    def submit(prompt, settings, *, authorized, data_dir):
        sent.append((prompt.text, prompt.sources))
        return "Resposta local.", None, {}

    monkeypatch.setattr(Prompt, "submit", submit)
    result = Conversation().ask(QUESTION, ChatSettings(budget=budget), scope, confirm=lambda _: True)
    assert len(sent) == 1
    text, selected = sent[0]
    assert selected.text in text
    assert result["prompt_bytes"] == len(text.encode("utf-8")) <= budget
    return selected


def test_wire_preserves_original_import_at_the_233_byte_boundary(tmp_path, monkeypatch):
    source = ('from types import MappingProxyType\n'
              'from decimal import Decimal\n'
              'ESCAPES = MappingProxyType({"x": "X"})\n'
              'raise RuntimeError("source must not execute")\n'
              '# ' + 'z' * 1500 + '\n'
              'def calcular(key):\n'
              '    return ESCAPES[key], Decimal(3)\n')
    selections = {"body": (6, 7), "module": (2, 6, 7), "mapping": (1, 2, 3, 6, 7)}
    scope, choices = contexts(tmp_path, source, selections, ["Decimal", "ESCAPES"])
    assert choices["module"].size_bytes == 233
    assert choices["mapping"].size_bytes == 302  # R3(b): ESCAPES is defined on sent line 3

    selected = send(monkeypatch, scope, wire_size(choices["module"]))
    assert selected.lines == selections["module"]
    assert selected.text == choices["module"].text


@pytest.mark.parametrize(("boundary", "offset", "expected"), [
    ("both", 0, "both"),
    ("both", -1, "helper"),
    ("helper", 0, "helper"),
    ("helper", -1, "module"),
    ("module", 0, "module"),
    ("module", -1, "body"),
])
def test_wire_keeps_helper_and_mapping_groups_at_each_boundary(tmp_path, monkeypatch, boundary, offset, expected):
    source = ('import math\n'
              'from types import MappingProxyType\n'
              'ESCAPES = MappingProxyType({"x": "X"})\n'
              'def helper(value):\n'
              '    return value\n'
              '# ' + 'z' * 1500 + '\n'
              'def calcular(key):\n'
              '    return helper(math.ceil(1.5)), ESCAPES[key]\n')
    selections = {"body": (7, 8), "module": (1, 7, 8), "helper": (1, 4, 5, 7, 8),
                  "both": (1, 2, 3, 4, 5, 7, 8)}
    scope, choices = contexts(tmp_path, source, selections, ["ESCAPES", "helper", "math"])
    assert all(wire_size(choices[a]) < wire_size(choices[b])
               for a, b in (("body", "module"), ("module", "helper"), ("helper", "both")))

    selected = send(monkeypatch, scope, wire_size(choices[boundary]) + offset)
    assert selected.lines == selections[expected]
    assert selected.text == choices[expected].text


def test_raw_budget_keeps_existing_helper_before_mapping():
    source = ('import math\n'
              'from types import MappingProxyType\n'
              'ESCAPES = MappingProxyType({"x": "X"})\n'
              'def helper(value):\n'
              '    return value\n'
              '# ' + 'z' * 1500 + '\n'
              'def calcular(key):\n'
              '    return helper(math.ceil(1.5)), ESCAPES[key]\n')
    lines = source.splitlines(keepends=True)
    selected = (1, 4, 5, 7, 8)
    budget = sum(len(lines[n - 1].encode("utf-8")) for n in selected)
    rows, size, names = contract_source(source, "calcular", budget)
    assert tuple(rows) == selected and size == budget
    assert names == ["ESCAPES", "helper", "math"]


@pytest.mark.parametrize(("offset", "expected"), [(0, "mapping"), (-1, "helper")])
def test_mapping_fallback_uses_serialized_size(tmp_path, monkeypatch, offset, expected):
    source = ('from types import MappingProxyType as p\nX=p({})\n'
              'def h(v):\n    return v\n'
              'def calcular(v):\n' + '    v += 1\n' * 21 + '    return h(v), X\n'
              '# ' + 'z' * 3000 + '\n')
    body = tuple(range(5, 28))
    selections = {"body": body, "helper": (3, 4, *body), "mapping": (1, 2, 3, 4, *body)}
    scope, choices = contexts(tmp_path, source, selections, ["X", "h"])
    assert wire_size(choices["body"]) < wire_size(choices["helper"]) < wire_size(choices["mapping"])

    selected = send(monkeypatch, scope, wire_size(choices["mapping"]) + offset)
    assert selected.lines == selections[expected]
    assert selected.text == choices[expected].text
