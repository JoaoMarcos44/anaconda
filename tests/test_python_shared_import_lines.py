"""An import cannot be removed independently of code on the same physical line."""
import pytest

from anaconda_harness import envelope
from anaconda_harness.source_layout import dependency_rows, lean_rows
from tests.test_python_scoped_imports import TARGET, _context
from tests.test_python_target_closure import FILLER, _closure


@pytest.mark.parametrize("header", [
    "from .sale import price; RATE = 7",
    "RATE = 7; from .sale import price",
    "from .sale import (\n    price,\n); RATE = 7",
    "from .sale import price; from decimal import Decimal",
])
def test_sending_the_definition_does_not_remove_adjacent_code(tmp_path, header):
    expression = "Decimal(price(amount))" if "Decimal" in header else "price(amount) * RATE"
    source = f"{header}\n\ndef total(amount):\n    return {expression}\n"
    context = _context(tmp_path, source, {"pkg/sale.py": "def price(amount): return 15\n"}, 16000)

    assert context.paths == (TARGET, "pkg/sale.py")
    rows = envelope.blocks(context.text, context.paths)[TARGET].rows
    for n, line in enumerate(header.splitlines(), 1):
        assert rows[n] == line
    assert tuple(rows) == dict(context.lines_by_path)[TARGET]
    assert "return 15" in context.text


@pytest.mark.parametrize("statement", [
    "import os; RATE = 7",
    "RATE = 7; import os",
    "from math import (\n    sqrt,\n); RATE = 7",
    "from pathlib import Path; UNIT = 'µs'",
])
def test_lean_and_dependency_rows_retain_code_next_to_unused_imports(statement):
    binding = "UNIT" if "UNIT" in statement else "RATE"
    source = f"{statement}\ndef quote(): return {binding}\n"
    rows = dict(enumerate(source.splitlines(), 1))
    assert lean_rows(TARGET, source, rows) == rows
    assert dependency_rows(TARGET, source, rows, {"quote"}) == rows


@pytest.mark.parametrize("statement", ["import os", "import os;", "import os  # tools; tooling"])
def test_a_standalone_unused_import_still_drops(statement):
    source = f"{statement}\nRATE = 7\n"
    rows = dict(enumerate(source.splitlines(), 1))
    assert lean_rows(TARGET, source, rows) == {2: "RATE = 7"}
    assert dependency_rows(TARGET, source, rows, {"RATE"}) == {2: "RATE = 7"}


@pytest.mark.parametrize("header", [
    "from .sale import price; price = 9",
    "price = 9; from .sale import price",
    "from .sale import price; RATE = compute()",
    "from .sale import price; RATE = 7; mutate()",
    "from .sale import price; from .other import price",
    "from .sale import price; from .other import *",
    "RATE = 1; RATE = 7",
    "RATE = 1; unrelated = 7",
])
def test_shared_import_does_not_prove_ambiguous_or_effectful_module_statements(header):
    source = header + "\n" + FILLER + "def total(amount):\n    return price(amount) * RATE\n"
    rows, _ = _closure(source, "total")
    assert rows == {}


def test_import_shared_with_code_still_counts_as_a_use_of_another_import():
    source = "import decimal\nimport os; RATE = decimal.Decimal('1.5')\ndef quote(): return RATE\n"
    rows = dict(enumerate(source.splitlines(), 1))
    assert lean_rows(TARGET, source, rows) == rows


@pytest.mark.parametrize("eol", ["\n", "\r\n"])
def test_multiline_import_and_an_adjacent_literal_form_one_physical_group(eol):
    header = "NOME = 'café'; from .sale import (\n    price as get_price,\n); RATE = 7"
    source = header + "\n" + FILLER + "def total(amount):\n    return NOME, get_price(amount) * RATE\n"
    rows, _ = _closure(source.replace("\n", eol), "total")
    assert {n: rows[n] for n in (1, 2, 3)} == dict(enumerate(header.splitlines(), 1))
    assert len(rows) == 5
