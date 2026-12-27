"""Measure or export the independent Python context cohorts offline."""
import argparse
import json
from pathlib import Path

from anaconda_harness.rsi import _reference_digest
from anaconda_harness.rsi_metrics import Metrics, check_breakdown
from benchmarks import ab_contexto as ab


BUDGET = 32_000
MAX_BUDGET = 2**31 - 1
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


def return_cases():
    """Independent positives and controls for returned Python calls."""
    app, cost, tax = "shop/app.py", "shop/cost.py", "shop/tax.py"
    target = "from .cost import calc\ndef checkout(): return calc()\n"
    middle = "from .tax import rate\ndef calc(): return rate()\n"
    leaf = "def rate(): return 17\n"
    method = "from .cost import calc\nclass Cart:\n    def checkout(self): return calc()\n"
    renamed = "from shop.cost import calc as total\ndef checkout(): return total()\n"
    grouped = "from .tax import (\n    unused,\n    rate as fee,\n)\ndef calc(): return fee()\n"
    shadow = "from .cost import calc\ndef checkout(calc): return calc()\n"
    local = "from .tax import rate\ndef calc(rate=lambda: 23): return rate()\n"
    branch = "from .tax import rate\ndef calc(flag=False):\n    if flag:\n        return rate()\n    return 31\n"
    for key, caller, helper, needed in (
        ("yes-relative", target, middle, {app: [1, 2], cost: [1, 2], tax: [1]}),
        ("yes-alias", renamed, grouped, {app: [1, 2], cost: [1, 3, 4, 5], tax: [1]}),
        ("yes-method", method, middle, {app: [1, 2, 3], cost: [1, 2], tax: [1]}),
        ("no-caller-shadow", shadow, middle, {app: [2]}),
        ("no-helper-shadow", target, local, {app: [2], cost: [2]}),
        ("no-branch", target, branch, {app: [2], cost: [2, 3, 5]}),
    ):
        symbol = "Cart.checkout" if caller == method else "checkout"
        files = {app: caller + PADDING, cost: helper + PADDING, tax: leaf + "unused = 99\n" + PADDING}
        yield _case("chain-" + key, f"Explique o retorno de `{symbol}` em `{app}`.", symbol, files, needed)

    path = "shop/invoice.py"
    for key, argument, parameter, guard, fallback, last in (
        ("yes-number", "value", "amount", "is None", "0", 9),
        ("yes-text", "value", "amount", "is None", "'ausente'", 9),
        ("yes-positional", "value", "amount, /", "is None", "False", 9),
        ("no-none", "None", "amount", "is None", "0", 5),
        ("no-shadow", "value", "amount, scale=lambda x: 23", "is None", "0", 6),
        ("no-other-guard", "value", "amount", "is not None", "23", 5),
    ):
        source = (f"def invoice(value):\n    return price({argument})\n"
                  f"def price({parameter}):\n    if amount {guard}:\n        return {fallback}\n"
                  "    return scale(amount)\ndef scale(n):\n    return n * RATE\nRATE = 17\n")
        query = "Explique o retorno de invoice() em `shop/invoice.py` para o valor 2."
        yield _case("guard-" + key, query, "invoice", {path: source + PADDING}, {path: range(1, last + 1)})


def awaited_cases():
    """Independent positives and controls for returned awaited Python calls."""
    app, cost, tax, fallback = "shop/app.py", "shop/cost.py", "shop/tax.py", "shop/fallback.py"
    target = "from .cost import calc\nasync def checkout():\n    return await calc()\n"
    middle = "from .tax import rate\nasync def calc():\n    return await rate()\nunused = 0\n"
    leaf = "async def rate():\n    return 17\nunused = 99\n"
    alias = "from shop.cost import calc as total\nasync def checkout():\n    return await total()\n"
    grouped = ("from .tax import (\n    unused,\n    rate as fee,\n)\n"
               "async def calc():\n    return await fee()\nunused = 0\n")
    method = "from .cost import calc\nclass Cart:\n    async def checkout(self):\n        return await calc()\n"
    module = "from . import cost as pricing\nasync def checkout():\n    return await pricing.calc()\n"
    module_middle = "from . import tax as levies\nasync def calc():\n    return await levies.rate()\nunused = 0\n"
    grouped_target = ("from .cost import (\n    unused,\n    calc as total,\n)\n"
                      "async def checkout():\n    return await total()\n")
    method_module = ("from . import cost as pricing\nclass Cart:\n"
                     "    async def checkout(self):\n        return await pricing.calc()\n")
    caller_param = ("from .cost import calc\nasync def fallback():\n    return 23\n"
                    "async def checkout(calc=fallback):\n    return await calc()\n")
    middle_param = ("from .tax import rate\nasync def fallback():\n    return 29\n"
                    "async def calc(rate=fallback):\n    return await rate()\nunused = 0\n")
    caller_local = ("from .cost import calc\nasync def checkout():\n    async def calc():\n"
                    "        return 31\n    return await calc()\n")
    middle_local = ("from .tax import rate\nasync def calc():\n    async def rate():\n"
                    "        return 37\n    return await rate()\nunused = 0\n")
    method_attribute = ("from .cost import calc\nclass Cart:\n    async def checkout(self):\n"
                        "        return await self.calc()\n    async def calc(self):\n        return 41\n")
    other_module = "from . import fallback as service\nasync def checkout():\n    return await service.calc()\n"
    for key, caller, helper, needed in (
        ("yes-relative", target, middle, {app: [1, 2, 3], cost: [1, 2, 3], tax: [1, 2]}),
        ("yes-alias", alias, grouped, {app: [1, 2, 3], cost: [1, 3, 4, 5, 6], tax: [1, 2]}),
        ("yes-method", method, middle, {app: [1, 2, 3, 4], cost: [1, 2, 3], tax: [1, 2]}),
        ("yes-module", module, module_middle, {app: [1, 2, 3], cost: [1, 2, 3], tax: [1, 2]}),
        ("yes-grouped-caller", grouped_target, middle,
         {app: [1, 3, 4, 5, 6], cost: [1, 2, 3], tax: [1, 2]}),
        ("yes-method-module", method_module, grouped,
         {app: [1, 2, 3, 4], cost: [1, 3, 4, 5, 6], tax: [1, 2]}),
        ("no-caller-param", caller_param, middle, {app: [2, 3, 4, 5]}),
        ("no-middle-param", target, middle_param, {app: [1, 2, 3], cost: [2, 3, 4, 5]}),
        ("no-caller-local", caller_local, middle, {app: [2, 3, 4, 5]}),
        ("no-middle-local", target, middle_local, {app: [1, 2, 3], cost: [2, 3, 4, 5]}),
        ("no-method-attribute", method_attribute, middle, {app: [2, 3, 4, 5, 6]}),
        ("no-module-homonym", other_module, middle, {app: [1, 2, 3], fallback: [1, 2]}),
    ):
        symbol = "Cart.checkout" if "method" in key else "checkout"
        call = "Cart().checkout()" if symbol == "Cart.checkout" else "checkout()"
        files = {app: caller + PADDING, cost: helper + PADDING, tax: leaf + PADDING}
        if key == "no-module-homonym":
            files[fallback] = "async def calc():\n    return 43\n" + PADDING
        query = f"Explique o valor retornado por `{symbol}` em `{app}` ao executar `await {call}`."
        yield _case("await-" + key, query, symbol, files, needed)


def _samples(methods, returns, awaited):
    if sum(map(bool, (methods, returns, awaited))) > 1:
        raise ValueError("Choose one Python context cohort.")
    if awaited:
        return awaited_cases()
    if returns:
        return return_cases()
    return method_cases() if methods else cases()


def measure(*, methods=False, returns=False, awaited=False, budget_bytes=BUDGET):
    if type(budget_bytes) is not int or not 1 <= budget_bytes <= MAX_BUDGET:
        raise ValueError(f"Choose a byte budget from 1 to {MAX_BUDGET}.")

    def estimate(text):
        return (len(text.encode("utf-8")) + 3) // 4

    samples = _samples(methods, returns, awaited)
    results = [ab.measure_case(case, budget_bytes, estimate) for case in samples]
    data = {"orcamento_bytes": budget_bytes, "casos": results, "agregados": ab.aggregate(results)}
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


def _budget_argument(value):
    # This script also runs against older checkouts without the RSI CLI budget option.
    if not (value.isascii() and value.isdecimal() and len(value) <= 10 and 1 <= int(value) <= MAX_BUDGET):
        raise argparse.ArgumentTypeError(f"Choose a byte budget from 1 to {MAX_BUDGET}.")
    return int(value)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    cohort = parser.add_mutually_exclusive_group()
    cohort.add_argument("--methods", action="store_true", help="Select qualified methods.")
    cohort.add_argument("--returns", action="store_true", help="Select returned calls and their negative controls.")
    cohort.add_argument("--awaited", action="store_true", help="Select awaited Python calls and their controls.")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--export", type=Path, metavar="DIR", help="Write the selected dataset without measuring it.")
    action.add_argument("--budget-bytes", "--orcamento-bytes", type=_budget_argument, default=BUDGET, metavar="N",
                        help=f"Limit each prompt to N UTF-8 bytes (default: {BUDGET}).")
    args = parser.parse_args(argv)
    if args.export is not None:
        try:
            result = _export(args.export, _samples(args.methods, args.returns, args.awaited))
        except ValueError as error:
            parser.error(str(error))
    else:
        result = measure(methods=args.methods, returns=args.returns, awaited=args.awaited,
                         budget_bytes=args.budget_bytes)
    print(json.dumps(result, ensure_ascii=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
