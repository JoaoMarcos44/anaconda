"""Exercise bounded context for direct, unambiguous Python helpers."""

import pytest

from anaconda_harness.slicing import _target_closure, contract_source, contract_source_variants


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


@pytest.mark.parametrize("setup", [
    "def put(items, n): items.append(n)\ndef save(items, n): put(items, n)\nsave(fees[0], 16)",
    "def put(items, n): items.append(n)\ndef save(items, n): return put(items, n)\nsave(fees[0], 16)",
    "def put(n, *, items): items.append(n)\ndef save(dst, n): put(n, items=dst)\nsave(n=16, dst=fees[0])",
    "def save(groups, n):\n    current = groups[0]\n    current.append(n)\nsave(fees, 16)",
    "def current(groups): return groups[0]\ncurrent(fees).append(16)",
    "def current(groups): return groups[0]\ncurrent(groups=fees).append(16)",
    "def current(groups): return groups[0]\nitems = current(fees)\nitems.append(16)",
])
@pytest.mark.parametrize("snapshot", [False, True])
def test_immediate_helper_uses_the_argument_bound_at_the_call(setup, snapshot):
    source = "fees = [[], []]\n" + setup + "\n"
    if snapshot:
        source += "amount = sum(fees[0])\nfees[0].append(300)\ndef due(): return amount\n"
    else:
        source += "def due(): return sum(fees[0])\n"
    rows, _ = _target_closure(source, "due")
    assert rows == {i: text for i, text in enumerate(source.splitlines(), 1) if "300" not in text}


@pytest.mark.parametrize("setup", [
    "def save(dst, n, put=lambda *args: None): put(dst, n)\nsave(fees[0], 900)",
    "def save(dst, n): put([], n)\nsave(fees[0], 900)",
    "def save(dst, n): put(dst.copy(), n)\nsave(fees[0], 900)",
    "def save(dst, n): put(dst, n)\nsave(fees[1], 900)",
    "def save(dst, n): yield put(dst, n)\nsave(fees[0], 900)",
    "def save(dst, n):\n    if False: put(dst, n)\nsave(fees[0], 900)",
    "def save(dst, n):\n    dst = []\n    put(dst, n)\nsave(fees[0], 900)",
    "def save(dst, n):\n    current = dst[1]\n    current.append(n)\nsave(fees, 900)",
    "def current(groups): return groups[1]\ncurrent(fees).append(900)",
    "def current(groups): return groups[0].copy()\ncurrent(fees).append(900)",
])
def test_unrelated_or_deferred_helpers_do_not_pull_in_other_writes(setup):
    source = ("fees = [[], []]\ndef put(items, n): items.append(n)\n" + setup
              + "\ndef due(): return sum(fees[0])\n")
    rows, _ = _target_closure(source, "due")
    assert set(rows) == {1, len(source.splitlines())}


@pytest.mark.parametrize("order", [False, True])
@pytest.mark.parametrize("statement", [
    "put(items, n)", "return put(items, n)", "put(n=n, target=items)",
])
def test_direct_forwarding_uses_the_definitions_bound_when_called(statement, order):
    declarations = [f"def post(items, n): {statement}", "def put(target, n): target.append(n)"]
    if order:
        declarations.reverse()
    source = ("fees = [[[], []]]\n" + "\n".join(declarations) + "\n"
              "post(fees[0][1], 900)\npost(fees[0][0], 19)\ndef due(): return sum(fees[0][0])\n")
    rows, _ = _target_closure(source, "due")
    assert rows == {i: s for i, s in enumerate(source.splitlines(), 1) if "900" not in s}


@pytest.mark.parametrize("helper", [
    "def put(items, n): yield items.append(n)",
    "async def put(items, n): items.append(n)",
    "def put(items, n): return items.copy()",
    "def put(items, n): items.append(n)\nput = lambda *args: None",
    "def put(items, n): post(items, n)",
])
def test_forwarding_stays_bounded_for_unknown_deferred_and_recursive_helpers(helper):
    source = ("fees = [[]]\ndef post(items, n): put(items, n)\n" + helper
              + "\npost(fees[0], 900)\ndef due(): return sum(fees[0])\n")
    rows, _ = _target_closure(source, "due")
    assert set(rows) == {1, len(source.splitlines())}


@pytest.mark.parametrize("statement,uses_neighbor", [
    ("dst.append(n)", False), ("dst.extend(buckets[1])", True),
    ("dst.append(n + sum(buckets[1]))", True),
])
@pytest.mark.parametrize("args", ["fees[0], 5", "buckets=fees[0], n=5"])
def test_argument_projection_preserves_other_reads_in_the_function(statement, uses_neighbor, args):
    source = ("fees = [[[], []]]\nfees[0][1].append(73)\n"
              "def post(buckets, n):\n    dst = buckets[0]\n"
              f"    {statement}\npost({args})\ndef due(): return sum(fees[0][0])\n")
    rows, _ = _target_closure(source, "due")
    assert rows == {i: s for i, s in enumerate(source.splitlines(), 1) if uses_neighbor or i != 2}
