"""Only a proven imported module may supply the next returned function."""
import pytest

from anaconda_harness import conversation, cross_file
from anaconda_harness.chat_prompt import _within_confirmed
from tests.test_python_return_dependency import APP, COST, TAX, PADDING, project


APP_SOURCE = "from . import cost as prices\ndef checkout():\n    return prices.calc()\n"
COST_SOURCE = "from . import tax as fees\ndef calc():\n    return fees.rate()\n"
TAX_SOURCE = "def rate():\n    return 17\n"


@pytest.fixture
def visited(monkeypatch):
    visited, read = [], cross_file.read_inventory

    def checked(index, paths, **kwargs):
        visited.extend(paths)
        return read(index, paths, **kwargs)

    monkeypatch.setattr(cross_file, "read_inventory", checked)
    return visited


def _context(scope, budget=6000, name="checkout"):
    question = f"Explain the result of {name}() in shop/app.py."
    return conversation._build_context(scope.revision(), budget, conversation._question_target(question),
                                       question=question)


@pytest.mark.parametrize("asynchronous", [True, False])
@pytest.mark.parametrize("app,cost", [
    (APP_SOURCE, COST_SOURCE),
    (APP_SOURCE, "from .tax import rate as fee\ndef calc():\n    return fee()\n"),
    ("from .cost import calc\ndef checkout():\n    return calc()\n", COST_SOURCE),
    ("from . import cost\ndef checkout():\n    return cost.calc()\n",
     "from . import tax\ndef calc():\n    return tax.rate()\n"),
    (APP_SOURCE, "import shop.tax as fees\ndef calc():\n    return fees.rate()\n"),
], ids=["two-modules", "module-name", "name-module", "unaliased", "absolute-module"])
def test_module_returns_keep_binding_lines_and_fit_the_approved_window(tmp_path, asynchronous, app, cost):
    def transform(source):
        if asynchronous:
            return source.replace("def ", "async def ").replace("return ", "return await ")
        return source

    tax = TAX_SOURCE.replace("def ", "async def ") if asynchronous else TAX_SOURCE
    scope = project(tmp_path, app=transform(app), cost=transform(cost), tax=tax)
    selected = _context(scope)
    assert dict(selected.lines_by_path) == {APP: (1, 2, 3), COST: (1, 2, 3), TAX: (1, 2)}
    assert "return 17" in selected.text and "unrelated padding" not in selected.text
    assert _context(scope, selected.size_bytes).text == selected.text
    smaller = _context(scope, selected.size_bytes - 1)
    assert smaller.paths == (APP, COST) and "return 17" not in smaller.text
    assert _within_confirmed(smaller, selected)


def test_method_on_the_caller_side_keeps_the_awaited_leaf(tmp_path):
    app = "from . import cost as prices\nclass Cart:\n    async def checkout(self):\n        return await prices.calc()\n"
    cost = "from .tax import (\n    unused,\n    rate as fee,\n)\nasync def calc():\n    return await fee()\n"
    scope = project(tmp_path, app=app, cost=cost, tax="async def rate():\n    return 17\n")
    selected = _context(scope, name="Cart.checkout")
    assert dict(selected.lines_by_path) == {APP: (1, 2, 3, 4), COST: (1, 3, 4, 5, 6), TAX: (1, 2)}
    assert "unused" not in selected.text
    assert selected.fallback_context.paths == (APP, COST)
    assert _within_confirmed(selected.fallback_context, selected)


def test_module_return_chain_stays_minimal_with_a_large_budget(tmp_path):
    app = APP_SOURCE.replace("def ", "async def ").replace("return ", "return await ")
    cost = COST_SOURCE.replace("def ", "async def ").replace("return ", "return await ")
    tax = TAX_SOURCE.replace("def ", "async def ")
    selected = _context(project(tmp_path, app=app, cost=cost, tax=tax), 32000)

    assert dict(selected.lines_by_path) == {APP: (1, 2, 3), COST: (1, 2, 3), TAX: (1, 2)}
    assert "return 17" in selected.text and "unrelated padding" not in selected.text
    assert selected.size_bytes <= 32000


@pytest.mark.parametrize("write,expected", [
    ("", (APP, COST, TAX)),
    ("mirror.rate = None\n", (APP, COST)),
], ids=["unchanged", "member-written-through-alias"])
def test_member_write_through_another_alias_stops_the_chain(tmp_path, write, expected):
    cost = "from . import tax as fees, tax as mirror\n" + write + "def calc():\n    return fees.rate()\n"
    selected = _context(project(tmp_path, app=APP_SOURCE, cost=cost))

    assert selected.paths == expected
    assert ("return 17" in selected.text) is (TAX in expected)


def test_qualified_call_uses_the_imported_module_not_a_homonym(tmp_path):
    app = "from . import other as prices\nasync def checkout():\n    return await prices.calc()\n"
    cost = "from . import tax as fees\nasync def calc():\n    return await fees.rate()\n"
    tax = "async def rate():\n    return 17\n"
    other = "shop/other.py"
    selected = _context(project(tmp_path, app=app, cost=cost, tax=tax,
                                extra={other: "async def calc():\n    return 73\n" + PADDING}))

    assert selected.paths == (APP, other)
    assert dict(selected.lines_by_path) == {APP: (1, 2, 3), other: (1, 2)}
    assert "return 73" in selected.text and "return 17" not in selected.text


def test_method_receiver_does_not_select_an_imported_homonym(tmp_path):
    app = ("from . import cost as prices\nclass Cart:\n"
           "    async def checkout(self):\n        return await self.calc()\n"
           "    async def calc(self):\n        return 41\n")
    cost = "from . import tax as fees\nasync def calc():\n    return await fees.rate()\n"
    selected = _context(project(tmp_path, app=app, cost=cost, tax="async def rate():\n    return 17\n"),
                        name="Cart.checkout")

    assert selected.paths == (APP,)
    assert "return await self.calc()" in selected.text and "return 41" in selected.text
    assert "return 17" not in selected.text


@pytest.mark.parametrize("cost", [
    "from . import tax as fees\ndef calc(fees):\n    return fees.rate()\n",
    "from . import tax as fees\nfees = fallback\ndef calc():\n    return fees.rate()\n",
    "from . import tax as fees\nfees.rate = other\ndef calc():\n    return fees.rate()\n",
    "from . import tax as fees\ndef calc():\n    fees = other\n    return fees.rate()\n",
    "from . import tax as fees\ndef calc():\n    return fees.sub.rate()\n",
    "from . import tax as fees\ndef calc():\n    return factory().rate()\n",
    "from . import tax as fees\ndef calc():\n    return self.rate()\n",
    "from . import tax as fees\nfrom . import other as fees\ndef calc():\n    return fees.rate()\n",
    "from . import tax as fees\nasync def calc():\n    return fees.rate()\n",
    "from . import tax as fees\n@wrapper\ndef calc():\n    return fees.rate()\n",
])
def test_missing_or_rebound_module_never_reads_a_third_file(tmp_path, cost, visited):
    scope = project(tmp_path, app=APP_SOURCE, cost=cost)
    result = _context(scope)
    assert TAX not in visited
    assert result.paths == (APP, COST) and "return 17" not in result.text


@pytest.mark.parametrize("other", ["shop/tax/__init__.py", "shop/__init__.py"])
def test_ambiguous_modules_and_competing_package_attributes_stay_out(tmp_path, other):
    scope = project(tmp_path, app=APP_SOURCE, cost=COST_SOURCE, extra={other: "tax = object()\n" + PADDING})
    result = _context(scope)
    assert TAX not in result.paths and "return 17" not in result.text


def test_module_chain_keeps_the_existing_limit_and_privacy_checks(tmp_path, monkeypatch):
    scope = project(tmp_path, app=APP_SOURCE, cost=COST_SOURCE)
    checks = []
    original = cross_file.privacy_flags

    def flags(files):
        checks.extend(files)
        return [TAX] if TAX in files else original(files)

    monkeypatch.setattr(cross_file, "privacy_flags", flags)
    result = _context(scope)
    assert checks.count(TAX) == 1 and result.paths == (APP, COST)
    assert "return 17" not in result.text
    checks.clear()
    monkeypatch.setattr(cross_file, "MAX_FILES", 1)
    assert _context(scope).paths == (APP, COST)
    assert TAX not in checks


def test_parameter_shadowing_a_module_in_the_caller_does_not_select_it(tmp_path, visited):
    app = "from . import cost as prices\ndef checkout(prices):\n    return prices.calc()\n"
    selected = _context(project(tmp_path, app=app, cost=COST_SOURCE))

    assert selected.paths == (APP,)
    assert TAX not in visited and "return 17" not in selected.text


@pytest.mark.parametrize("app", [
    "from . import cost as prices\nprices.calc = other\ndef checkout():\n    return prices.calc()\n",
    "from . import cost as prices\ndef checkout():\n    return prices.other.calc()\n",
    "from . import cost as prices\ndef checkout():\n    return factory().calc()\n",
    "from . import cost as prices\ndef checkout():\n    return 1 + prices.calc()\n",
    "from . import cost as prices\nasync def checkout():\n    return await prices.calc()\n",
    "from . import cost as prices\ndef checkout():\n    return prices.calc\n",
])
def test_unproven_callers_never_fetch_the_last_module(tmp_path, app, visited):
    scope = project(tmp_path, app=app, cost=COST_SOURCE)
    selected = _context(scope)
    assert TAX not in visited and TAX not in selected.paths
    assert "return 17" not in selected.text


@pytest.mark.parametrize("selected", [(1, 2), (2, 3)])
def test_module_chain_requires_visible_proof_before_reading_the_last_module(tmp_path, visited, selected):
    revision = project(tmp_path, app=APP_SOURCE, cost=COST_SOURCE).revision()
    rows = [(line, APP_SOURCE.splitlines()[line - 1]) for line in selected]
    block = conversation._numbered_source("alvo", {"path": APP, "lines": rows})
    target = conversation.SourceContext(revision, (APP,), block, selected)
    result = conversation._cross_file_context(
        target, conversation._index(revision), revision, APP, APP_SOURCE + PADDING,
        "checkout", 6000, "What does checkout() in shop/app.py return?")
    assert TAX not in visited and result.paths == (APP, COST)
    assert set(dict(result.lines_by_path)[APP]) <= set(selected)
