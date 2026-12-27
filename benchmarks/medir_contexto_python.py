"""Reproduce the 19 synthetic Python context comparisons without a provider."""
import json

from anaconda_harness.rsi import _reference_digest
from anaconda_harness.rsi_metrics import Metrics, check_breakdown
from benchmarks import ab_contexto as ab


BUDGET = 32_000
PADDING = "".join(f"# Unrelated line {i} about delivery estimates and billing records.\n" for i in range(180))


def _case(name, query, symbol, files, essential):
    lines = frozenset((path, number) for path, numbers in essential.items() for number in numbers)
    return ab.Case(name, "python", files, query, next(iter(files)), symbol, "", lines, frozenset())


def cases():
    price = "shop/prices.py"
    source = "TAX = 2\ndef subtotal(n): return n * 3\ndef total(n): return subtotal(n) + TAX\n"
    for i, query in enumerate((
        "Compare subtotal() e total() em `shop/prices.py`.",
        "Compare `subtotal` and `total` in `shop/prices.py`.",
        "Explique subtotal() e total() em `shop/prices.py`.",
    )):
        yield _case(f"dupla-{i}", query, "total", {price: source + PADDING}, {price: [1, 2, 3]})

    invoice, implementation = "tests/test_invoice.py", "shop/totals.py"
    for i, args in enumerate(("", "total")):
        test = f"from shop.totals import total\ndef test_discount({args}):\n    assert total(100) == 90\n"
        module = "DISCOUNT = 0.15\ndef total(n): return n * (1 - DISCOUNT)\n"
        required = {invoice: [1, 2, 3]}
        if not args:
            required[implementation] = [1, 2]
        yield _case(f"assert-{i}", "tests/test_invoice.py:3: AssertionError", "test_discount",
                    {invoice: test, implementation: module + PADDING}, required)

    app, package, calc = "shop/app.py", "shop/__init__.py", "shop/calc.py"
    export = "from .calc import total as price\n"
    caller = "from shop import price\ndef checkout(): return price()\n"
    for i, (binding, code) in enumerate((
        (export, caller),
        (export + "price = lambda: 99\n", caller),
        (export, "from . import price as amount\ndef checkout(): return amount()\n"),
        (export, "from shop import price\ndef checkout(price): return price()\n"),
        (export, "import shop\ndef checkout(): return shop.price()\n"),
        (export, "from shop.calc import total as price\ndef checkout(): return price()\n"),
    )):
        files = {app: code + PADDING, package: binding, calc: "def total(): return 17\n" + PADDING}
        # Preserve the original label for export-3, including its shadowed import.
        required = {app: [1, 2]}
        if i in {0, 2, 4}:
            required[package] = [1]
        if i in {0, 2, 4, 5}:
            required[calc] = [1]
        yield _case(f"export-{i}", "Por que checkout() em `shop/app.py` devolve 17?", "checkout", files, required)

    keys = "shop/names.py"
    for i, params in enumerate(("raw", "raw, strip_prefix")):
        code = (f"def find_key(raw):\n    return normalize(raw)\ndef normalize({params}):\n"
                "    clean = strip_prefix(raw)\n    return clean.casefold()\n"
                'def strip_prefix(raw):\n    return raw.removeprefix("SKU-")\n')
        yield _case(f"helper-{i}", "Por que find_key() em `shop/names.py` remove SKU-?", "find_key",
                    {keys: code + PADDING}, {keys: range(1, 6 if i else 8)})

    independent = ("VAT = 0.10\nRETAIL = 1.30\nWHOLESALE = 1.15\n"
                   "def retail(n): return n * RETAIL + VAT\ndef wholesale(n): return n * WHOLESALE + VAT\n")
    for i, query in enumerate((
        "Compare retail() e wholesale() em `shop/prices.py`.",
        "Compare `retail` and `wholesale` in `shop/prices.py`.",
        "Compare retail() com `wholesale` em `shop/prices.py`.",
        "Explique retail() e wholesale() em `shop/prices.py`.",
        "Compare `retail()` and `wholesale()` in `shop/prices.py`.",
        "Compare wholesale() e retail() em `shop/prices.py`.",
    )):
        yield _case(f"indep-{i}", query, "retail", {price: independent + PADDING}, {price: [1, 2, 3, 4, 5]})


def measure():
    def estimate(text):
        return (len(text.encode("utf-8")) + 3) // 4

    results = [ab.measure_case(case, BUDGET, estimate) for case in cases()]
    data = {"orcamento_bytes": BUDGET, "casos": results, "agregados": ab.aggregate(results)}
    metrics = Metrics.from_ab(data)
    check_breakdown(data)
    return {"referencias_sha256": _reference_digest(data), "metricas": metrics.to_record(), **data}


if __name__ == "__main__":
    print(json.dumps(measure(), ensure_ascii=True, indent=2))
