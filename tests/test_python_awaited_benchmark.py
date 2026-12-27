"""Contract for the independent awaited-return benchmark and its semantic labels."""
import ast
import asyncio
from collections import Counter
import json
from pathlib import Path
import sys
from types import ModuleType

import pytest

from anaconda_harness.rsi_cases import check_cases


APP = "shop/app.py"
COST = "shop/cost.py"
TAX = "shop/tax.py"
FALLBACK = "shop/fallback.py"

# These line labels describe the value returned by the synthetic program, independently
# of what the context selector currently chooses to include.
ORACLES = {
    "await-yes-relative": {
        APP: {1: "from .cost import calc", 2: "async def checkout():", 3: "return await calc()"},
        COST: {1: "from .tax import rate", 2: "async def calc():", 3: "return await rate()"},
        TAX: {1: "async def rate():", 2: "return 17"},
    },
    "await-yes-alias": {
        APP: {1: "from shop.cost import calc as total", 2: "async def checkout():", 3: "return await total()"},
        COST: {1: "from .tax import (", 3: "rate as fee,", 4: ")", 5: "async def calc():", 6: "return await fee()"},
        TAX: {1: "async def rate():", 2: "return 17"},
    },
    "await-yes-method": {
        APP: {1: "from .cost import calc", 2: "class Cart:", 3: "async def checkout(self):", 4: "return await calc()"},
        COST: {1: "from .tax import rate", 2: "async def calc():", 3: "return await rate()"},
        TAX: {1: "async def rate():", 2: "return 17"},
    },
    "await-yes-module": {
        APP: {1: "from . import cost as pricing", 2: "async def checkout():", 3: "return await pricing.calc()"},
        COST: {1: "from . import tax as levies", 2: "async def calc():", 3: "return await levies.rate()"},
        TAX: {1: "async def rate():", 2: "return 17"},
    },
    "await-yes-grouped-caller": {
        APP: {1: "from .cost import (", 3: "calc as total,", 4: ")", 5: "async def checkout():", 6: "return await total()"},
        COST: {1: "from .tax import rate", 2: "async def calc():", 3: "return await rate()"},
        TAX: {1: "async def rate():", 2: "return 17"},
    },
    "await-yes-method-module": {
        APP: {1: "from . import cost as pricing", 2: "class Cart:", 3: "async def checkout(self):", 4: "return await pricing.calc()"},
        COST: {1: "from .tax import (", 3: "rate as fee,", 4: ")", 5: "async def calc():", 6: "return await fee()"},
        TAX: {1: "async def rate():", 2: "return 17"},
    },
    "await-no-caller-param": {
        APP: {2: "async def fallback():", 3: "return 23", 4: "async def checkout(calc=fallback):", 5: "return await calc()"},
    },
    "await-no-middle-param": {
        APP: {1: "from .cost import calc", 2: "async def checkout():", 3: "return await calc()"},
        COST: {2: "async def fallback():", 3: "return 29", 4: "async def calc(rate=fallback):", 5: "return await rate()"},
    },
    "await-no-caller-local": {
        APP: {2: "async def checkout():", 3: "async def calc():", 4: "return 31", 5: "return await calc()"},
    },
    "await-no-middle-local": {
        APP: {1: "from .cost import calc", 2: "async def checkout():", 3: "return await calc()"},
        COST: {2: "async def calc():", 3: "async def rate():", 4: "return 37", 5: "return await rate()"},
    },
    "await-no-method-attribute": {
        APP: {2: "class Cart:", 3: "async def checkout(self):", 4: "return await self.calc()", 5: "async def calc(self):", 6: "return 41"},
    },
    "await-no-module-homonym": {
        APP: {1: "from . import fallback as service", 2: "async def checkout():", 3: "return await service.calc()"},
        FALLBACK: {1: "async def calc():", 2: "return 43"},
    },
}


@pytest.fixture
def probe(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from benchmarks import medir_contexto_python

    return medir_contexto_python


def test_awaited_cases_are_balanced_repeatable_and_separate(probe):
    cases = list(probe.awaited_cases())
    again = list(probe.awaited_cases())
    assert cases == again
    assert [list(case.files) for case in cases] == [list(case.files) for case in again]
    assert [case.id for case in cases] == list(ORACLES)
    assert len(cases) == len({case.id for case in cases}) == 12

    other_groups = [probe.cases(), probe.method_cases(), probe.return_cases()]
    other_ids = {case.id for group in other_groups for case in group}
    assert {case.id for case in cases}.isdisjoint(other_ids)
    assert Counter(case.id.split("-")[1] for case in cases) == {"yes": 6, "no": 6}


def test_awaited_case_labels_match_independent_line_oracles(probe):
    for case in probe.awaited_cases():
        expected = ORACLES[case.id]
        assert case.language == "python"
        assert case.target_file == APP == next(iter(case.files))
        symbol = "Cart.checkout" if "method" in case.id else "checkout"
        assert case.target_symbol == symbol and symbol in case.query and "await" in case.query
        assert case.defect == "" and not case.relevant
        assert case.essential == frozenset(
            (path, number) for path, lines in expected.items() for number in lines
        )
        for path, lines in expected.items():
            source = case.files[path].splitlines()
            assert {number: source[number - 1].strip() for number in lines} == lines
        for path, source in case.files.items():
            assert source.endswith(probe.PADDING)
            ast.parse(source, filename=path)


@pytest.mark.parametrize(
    ("case_id", "expected_value"),
    [
        ("await-yes-relative", 17),
        ("await-yes-alias", 17),
        ("await-yes-method", 17),
        ("await-yes-module", 17),
        ("await-yes-grouped-caller", 17),
        ("await-yes-method-module", 17),
        ("await-no-caller-param", 23),
        ("await-no-middle-param", 29),
        ("await-no-caller-local", 31),
        ("await-no-middle-local", 37),
        ("await-no-method-attribute", 41),
        ("await-no-module-homonym", 43),
    ],
)
def test_synthetic_awaited_calls_return_the_expected_value(probe, monkeypatch, case_id, expected_value):
    case = next(case for case in probe.awaited_cases() if case.id == case_id)
    package = ModuleType("shop")
    package.__path__ = []
    monkeypatch.setitem(sys.modules, "shop", package)
    modules = {}
    for path in case.files:
        name = Path(path).stem
        module = ModuleType(f"shop.{name}")
        module.__package__ = "shop"
        modules[path] = module
        monkeypatch.setitem(sys.modules, module.__name__, module)
        setattr(package, name, module)
    for path in (TAX, COST, FALLBACK, APP):
        if path in modules:
            exec(compile(case.files[path], path, "exec"), modules[path].__dict__)

    app = modules[APP]
    call = app.Cart().checkout if case.target_symbol == "Cart.checkout" else app.checkout
    assert asyncio.run(call()) == expected_value


@pytest.mark.parametrize(
    ("case_id", "excluded_import", "unrelated_path", "homonym"),
    [
        ("await-no-caller-param", (APP, 1), COST, "async def calc()"),
        ("await-no-middle-param", (COST, 1), TAX, "async def rate()"),
        ("await-no-caller-local", (APP, 1), COST, "async def calc()"),
        ("await-no-middle-local", (COST, 1), TAX, "async def rate()"),
        ("await-no-method-attribute", (APP, 1), COST, "async def calc()"),
    ],
)
def test_shadowed_or_other_receiver_imports_are_not_essential(
    probe, case_id, excluded_import, unrelated_path, homonym
):
    case = next(case for case in probe.awaited_cases() if case.id == case_id)
    assert case.files[excluded_import[0]].splitlines()[excluded_import[1] - 1].startswith("from ")
    assert excluded_import not in case.essential
    assert homonym in case.files[unrelated_path]
    assert all(path != unrelated_path for path, _ in case.essential)


def test_module_homonym_is_not_the_awaited_callable(probe):
    case = next(case for case in probe.awaited_cases() if case.id == "await-no-module-homonym")
    assert "async def calc()" in case.files[COST] and "async def calc()" in case.files[FALLBACK]
    assert {path for path, _ in case.essential} == {APP, FALLBACK}


def test_export_preserves_the_independent_awaited_labels(probe, tmp_path, capsys, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("export ran a measurement")

    monkeypatch.setattr(probe.ab, "measure_case", unexpected)
    folder = tmp_path / "awaited"
    assert probe.main(["--awaited", "--export", str(folder)]) == 0
    assert json.loads(capsys.readouterr().out) == {"status": "created", "cases": 12, "sealed": False}
    assert probe.ab.load_cases(folder) == list(probe.awaited_cases())
    labels = sum(len(lines) for case in ORACLES.values() for lines in case.values())
    assert check_cases(folder) == {"cases": 12, "languages": 1, "files": 37,
                                   "essential_lines": labels, "relevant_lines": labels}


@pytest.mark.parametrize("other", ["methods", "returns"])
@pytest.mark.parametrize("export", [True, False])
def test_awaited_cannot_be_mixed_with_another_cohort(probe, tmp_path, monkeypatch, other, export):
    def unexpected(*args, **kwargs):
        pytest.fail("mixed cohorts must be rejected before export or measurement")

    monkeypatch.setattr(probe, "_export", unexpected)
    monkeypatch.setattr(probe.ab, "measure_case", unexpected)
    destination = tmp_path / "awaited"
    with pytest.raises(ValueError, match="Choose one Python context cohort"):
        probe.measure(awaited=True, **{other: True})
    args = ["--awaited", "--" + other]
    if export:
        args.extend(["--export", str(destination)])
    with pytest.raises(SystemExit) as error:
        probe.main(args)
    assert error.value.code == 2
    assert not destination.exists()
