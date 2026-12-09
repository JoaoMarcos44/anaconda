"""Bounded excerpts for unambiguous overloaded Python helpers."""

import pytest

from anaconda_harness.slicing import contract_source, contract_source_variants


@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
@pytest.mark.parametrize(("overload_import", "decorator", "keyword"), [
    ("from typing import overload", "overload", "def"),
    ("from typing import overload as signature", "signature", "def"),
    ("import typing", "typing.overload", "async def"),
    ("import typing as t", "t.overload", "def"),
])
def test_overloaded_helper_includes_only_implementation_at_exact_budget(newline, overload_import, decorator, keyword):
    prefix = f"{overload_import}\nimport math\n"
    signatures = "".join(f"@{decorator}\n{keyword} helper(value: {kind}): ...\n"
                         for kind in ("int", "str", "float"))
    implementation = f"{keyword} helper(value):\n    return value  # ação 🌱\n"
    padding = "# " + "x" * 1200 + "\n"
    target = "def calcular(value):\n    return helper(math.ceil(value))\n"
    source = (prefix + signatures + implementation + padding + target).replace("\n", newline)
    lines = source.splitlines(keepends=True)
    helper_start = len((prefix + signatures).splitlines()) + 1
    target_start = len((prefix + signatures + implementation + padding).splitlines()) + 1
    body = tuple(range(target_start, target_start + len(target.splitlines())))
    direct = (2, *body)
    expanded = (2, *range(helper_start, helper_start + len(implementation.splitlines())), *body)

    def rows(numbers):
        return {number: lines[number - 1].rstrip("\r\n") for number in numbers}

    def size(numbers):
        return sum(len(lines[number - 1].encode("utf-8")) for number in numbers)

    names = ["helper", "math"]
    budget = size(expanded)
    assert contract_source(source, "calcular", budget, include_module=False) == (rows(body), size(body), names)
    assert contract_source(source, "calcular", budget) == (rows(expanded), budget, names)
    assert contract_source(source, "calcular", budget - 1) == (rows(direct), size(direct), names)
    assert contract_source_variants(source, "calcular", budget) == (rows(body), rows(expanded), names)


@pytest.mark.parametrize(("prefix", "signatures", "implementation", "suffix", "target"), [
    ("from typing import overload\noverload = decorate\n", "@overload\ndef helper(x): ...\n",
     "def helper(x): return x\n", "", "def calcular(): return helper(1)\n"),
    ("from typing import overload\n", "@overload\ndef helper(x): ...\n",
     "def helper(x): return x\n", "overload = decorate\n", "def calcular(): return helper(1)\n"),
    ("import typing as t\nt.overload = decorate\n", "@t.overload\ndef helper(x): ...\n",
     "def helper(x): return x\n", "", "def calcular(): return helper(1)\n"),
    ("from typing import overload\n", "@overload\ndef helper(x): ...\n",
     "def helper(x): return x\n", "def helper(x): return x + 1\n", "def calcular(): return helper(1)\n"),
    ("from typing import overload\n", "@overload\ndef helper(x): ...\n",
     "def helper(x): return x\n", "if flag:\n    helper = substitute\n", "def calcular(): return helper(1)\n"),
    ("from typing import overload\n", "@overload\ndef helper(x): ...\nflag = True\n",
     "def helper(x): return x\n", "", "def calcular(): return helper(1)\n"),
    ("from typing import overload\n", "@overload\ndef helper(x): ...\n",
     "@decorate\ndef helper(x): return x\n", "", "def calcular(): return helper(1)\n"),
    ("from typing import overload\n", "@overload\ndef helper(x): ...\n",
     "def helper(x): ...\n", "", "def calcular(): return helper(1)\n"),
    ("from typing import overload\n", "@overload\ndef helper(x): ...\n",
     "def helper(x): return x\n", "", "def calcular(helper): return helper(1)\n"),
    ("from typing import overload\n", "@overload\ndef helper(x): ...\n",
     "def helper(x): return x\n", "", "def calcular():\n    helper = substitute\n    return helper(1)\n"),
    ("from typing import overload\n", "@overload\ndef helper(x): ...\n",
     "def helper(x): return x\n", "def outro(x): return x\n", "def calcular(): return helper(1) + outro(2)\n"),
], ids=["alias-rebound-before", "alias-rebound-after", "attribute-rebound", "second-implementation",
        "conditional-rebind", "noncontiguous", "decorated-implementation", "placeholder-implementation",
        "parameter-shadow", "local-shadow", "multiple-helpers"])
def test_ambiguous_overloaded_helper_does_not_expand(prefix, signatures, implementation, suffix, target):
    module = prefix + signatures + implementation + suffix
    source = module + "# " + "x" * 1200 + "\n" + target
    first = len(module.splitlines()) + 2
    expected = dict(enumerate(target.splitlines(), first))
    rows, size, _ = contract_source(source, "calcular", 1000)
    assert rows == expected
    assert size == len(target.encode("utf-8"))


def test_unproven_overload_does_not_hide_another_unambiguous_helper():
    module = ("from typing import overload\noverload = decorate\n"
              "@overload\ndef helper(x): ...\n"
              "def helper(x): return x\n"
              "def outro(x): return x + 1\n")
    target = "def calcular(): return helper(1) + outro(2)\n"
    source = module + "# " + "x" * 1200 + "\n" + target
    target_line = len(module.splitlines()) + 2
    rows, size, names = contract_source(source, "calcular", 1000)
    assert rows == {6: "def outro(x): return x + 1", target_line: target.rstrip("\n")}
    assert size == len(("def outro(x): return x + 1\n" + target).encode("utf-8"))
    assert names == ["helper", "outro"]
