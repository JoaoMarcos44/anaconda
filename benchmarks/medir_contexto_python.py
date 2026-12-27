"""Reproduce the original Python context comparisons or the separate method cohort offline."""
import argparse
import json
from pathlib import Path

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


def method_cases():
    app, package, calc = "shop/app.py", "shop/__init__.py", "shop/calc.py"
    query = "Explique o método `Cart.checkout` em `shop/app.py`."
    import_line = "from shop import price"
    for name, binding, args, body, calls_export in (
        ("qualified-import", import_line, "self", "price()", True),
        ("qualified-relative", "from . import price as amount", "self", "amount()", True),
        ("qualified-module", "import shop", "self", "shop.price()", True),
        ("parameter", import_line, "self, price", "price()", False),
        ("receiver", import_line, "price", "price()", False),
        ("attribute", import_line, "self", "self.price()", False),
        ("comprehension", import_line, "self", "[price() for price in self.items]", False),
        ("other-method", import_line, "self", "41\n    def other(self): return price()", False),
    ):
        caller = f"{binding}\nclass Cart:\n    def checkout({args}):\n        return {body}\n"
        files = {app: caller + PADDING, package: "from .calc import total as price\n",
                 calc: "def total():\n    return 17\ndef unrelated(): return 99\n" + PADDING}
        required = {app: [2, 3, 4]}
        if calls_export:
            required = {app: [1, 2, 3, 4], package: [1], calc: [1, 2]}
        yield _case(name, query, "Cart.checkout", files, required)


def measure(*, methods=False):
    def estimate(text):
        return (len(text.encode("utf-8")) + 3) // 4

    samples = method_cases() if methods else cases()
    results = [ab.measure_case(case, BUDGET, estimate) for case in samples]
    data = {"orcamento_bytes": BUDGET, "casos": results, "agregados": ab.aggregate(results)}
    metrics = Metrics.from_ab(data)
    check_breakdown(data)
    return {"referencias_sha256": _reference_digest(data), "metricas": metrics.to_record(), **data}


def _coordinates(pairs):
    lines = {}
    for path, number in sorted(pairs):
        lines.setdefault(path, []).append(number)
    return lines


def _export(folder, samples):
    from anaconda_harness.rsi import _check_separation
    from anaconda_harness.rsi_example import _write_dataset

    _check_separation(Path(__file__).resolve().parents[1], folder)
    data, records, answers = {}, [], []
    for case in samples:
        data.update({f"casos/{case.id}/{name}": text for name, text in case.files.items()})
        records.append({"id": case.id, "language": case.language, "files": list(case.files),
                        "query": case.query, "target": {"file": case.target_file, "symbol": case.target_symbol}})
        answers.append({"id": case.id, "defeito": case.defect, "essenciais": _coordinates(case.essential),
                        "relevantes": _coordinates(case.relevant)})
    for name, rows in (("casos.jsonl", records), ("gabarito.jsonl", answers)):
        data[name] = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
    _write_dataset(folder, data)
    return {"status": "created", "cases": len(records), "sealed": False}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--methods", action="store_true", help="Measure qualified methods separately.")
    parser.add_argument("--export", type=Path, metavar="DIR", help="Write the selected dataset without measuring it.")
    args = parser.parse_args(argv)
    if args.export is not None:
        try:
            result = _export(args.export, method_cases() if args.methods else cases())
        except ValueError as error:
            parser.error(str(error))
    else:
        result = measure(methods=args.methods)
    print(json.dumps(result, ensure_ascii=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
