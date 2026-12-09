"""Exercise bounded context for direct, unambiguous Python helpers."""

import pytest

from anaconda_harness.slicing import contract_source, contract_source_variants


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_direct_helper_fits_as_a_group_without_transitive_dependencies(newline):
    source = (
        "import math\n"
        "def leaf(valor):\n    return valor\n"
        "def helper(valor):\n    return leaf(valor)  # ação\n"
        + "# " + "x" * 1200 + "\n"
        + "def calcular(valor):\n    return helper(math.ceil(valor))\n"
    ).replace("\n", newline)
    original = source.splitlines(keepends=True)

    def selected(numbers):
        return {i: original[i - 1].rstrip("\r\n") for i in numbers}

    def size(numbers):
        return sum(len(original[i - 1].encode("utf-8")) for i in numbers)

    body = (7, 8)
    direct = (1, *body)
    expanded = (1, 4, 5, *body)
    budget = size(expanded)
    names = ["helper", "math"]

    assert contract_source(source, "calcular", budget, include_module=False) == (
        selected(body), size(body), names,
    )
    assert contract_source(source, "calcular", budget) == (selected(expanded), budget, names)
    assert contract_source(source, "calcular", budget - 1) == (selected(direct), size(direct), names)
    assert contract_source_variants(source, "calcular", budget) == (selected(body), selected(expanded), names)


@pytest.mark.parametrize(("module", "body"), [
    ("def helper(valor):\n    return valor\n", "def calcular(helper):\n    return helper(1)\n"),
    ("def helper(valor):\n    return valor\nhelper = substituto\n",
     "def calcular():\n    return helper(1)\n"),
    ("def helper(valor):\n    return valor\n", "def calcular():\n    global helper\n"
     "    helper = substituto\n    return helper(1)\n"),
    ("def helper(valor):\n    return valor\n", "def calcular():\n    class Atualiza:\n"
     "        global helper\n        helper = substituto\n    return helper(1)\n"),
    ("@decorador\ndef helper(valor):\n    return valor\n", "def calcular():\n    return helper(1)\n"),
    ("def helper(valor):\n    return valor\ndef helper(valor):\n    return valor + 1\n",
     "def calcular():\n    return helper(1)\n"),
    ("if ativo:\n    def helper(valor):\n        return valor\n", "def calcular():\n    return helper(1)\n"),
    ("from pacote import *\ndef helper(valor):\n    return valor\n", "def calcular():\n    return helper(1)\n"),
    ("def helper(valor):\n    return valor\n", "def calcular():\n    def interna(helper):\n"
     "        return helper(1)\n    return helper, interna\n"),
    ("def helper(valor):\n    return valor\n", "def calcular():\n"
     "    return helper, [helper(1) for helper in itens]\n"),
    ("def helper(valor):\n    return valor\n", "def calcular():\n    return helper, objeto.helper(1)\n"),
    ("def helper(valor):\n    return valor\ndef outro(valor):\n    return valor\n",
     "def calcular():\n    return helper(1), outro(2)\n"),
], ids=["parameter", "module-rebind", "global-rebind", "class-global-rebind", "decorated",
        "duplicate", "conditional", "wildcard", "nested-shadow", "comprehension-shadow",
        "attribute-call", "multiple-helpers"])
def test_unproven_direct_helper_does_not_expand_context(module, body):
    source = module + "# " + "x" * 1200 + "\n" + body
    first = len(module.splitlines()) + 2
    expected = dict(enumerate(body.splitlines(), first))
    rows, size, _ = contract_source(source, "calcular", 1000)
    assert rows == expected
    assert size == len(body.encode("utf-8"))
