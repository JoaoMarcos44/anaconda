"""A question about a caller and a call search should agree on the imported Python package."""
import pytest

from anaconda_harness.conversation import ChatSettings, Conversation, GitScope, Prompt
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.retrieval import search_index
from anaconda_harness.snapshot import inventory

REPORT = "store/analytics/reports.py"
PRICE = "store/price.py"
OTHER = "src/store/price.py"
QUESTION = "Explain report() in store/analytics/reports.py"
TOTAL = "def total(units):\n    return units * 21\n"


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def reject(*args, **kwargs):
        pytest.fail("A code preview must stay local")

    monkeypatch.setattr(Prompt, "submit", reject)


def project(tmp_path, files):
    repo = tmp_path / "repo"
    fixture_repository(repo, files, "Prices and reports")
    return GitScope(repo, ".", tmp_path / "profile")


def preview(scope, question=QUESTION):
    prompts = []
    view = Conversation().preview(question, ChatSettings(), scope, count_tokens=lambda text: prompts.append(text) or 0)
    text, = prompts
    return view.lines_by_path, text


def locations(index, query):
    return [(row["path"], row["start_line"]) for row in search_index(index, query)["results"]]


@pytest.mark.parametrize("statement, expression, question", [
    ("from .. import price as rates", "rates.total", QUESTION),
    ("from .. import price", "price.total", r"Explique report() em `store\analytics\reports.py`."),
    ("from ..price import total as amount", "amount", QUESTION),
    ("from . import price as rates", "rates.total", "Explique report() em store/analytics/reports.py."),
])
def test_relative_import_selects_the_physical_package(tmp_path, statement, expression, question):
    target = "store/analytics/price.py" if statement.startswith("from . ") else PRICE
    other = "src/" + target
    scope = project(tmp_path, {
        "store/__init__.py": "", "store/analytics/__init__.py": "", "src/store/__init__.py": "",
        REPORT: f"{statement}\n\ndef report(units):\n    return {expression}(units)\n",
        target: TOTAL + "def other(): return 0\n", other: "def total(units): return 999\n",
    })
    index = inventory(scope.location, ".")
    assert locations(index, "defs:total") == [(other, 1), (target, 1)]
    assert locations(index, f"defs:total@{target}") == [(target, 1)]
    assert locations(index, f"calls:report@{REPORT}") == [(target, 1)]
    assert locations(index, f"callers:total@{target}") == [(REPORT, 4)]
    assert locations(index, f"callers:total@{other}") == []
    paths, text = preview(scope, question)
    assert paths == ((REPORT, (1, 3, 4)), (target, (1, 2)))
    assert statement in text and "return units * 21" in text
    assert "999" not in text and "def other" not in text and "sem definição" not in text


@pytest.mark.parametrize("collision", [
    {OTHER: "def subtotal(units): return units\n"},
    {"store.py": "title = 'Store'\n"},
    {"src/store/__init__.py": ""},
    {"store/price/__init__.py": ""},
])
def test_absolute_import_requires_one_module_even_if_only_one_declares_total(tmp_path, collision):
    scope = project(tmp_path, {
        REPORT: "from store.price import total\n\ndef report(units):\n    return total(units)\n",
        PRICE: TOTAL, **collision,
    })
    index = inventory(scope.location, ".")
    assert locations(index, "defs:total") == [(PRICE, 1)]
    assert locations(index, "calls:report") == []
    paths, text = preview(scope)
    assert paths == ((REPORT, (1, 3, 4)),)
    assert "from store.price import total" in text and "return units * 21" not in text


@pytest.mark.parametrize("statement", ["from store import price as rates", "from store import price"])
def test_unique_absolute_import_can_use_the_source_root(tmp_path, statement):
    alias = statement.split()[-1]
    scope = project(tmp_path, {
        REPORT: f"{statement}\n\ndef report(units):\n    return {alias}.total(units)\n",
        OTHER: TOTAL,
    })
    paths, text = preview(scope)
    assert paths == ((REPORT, (1, 3, 4)), (OTHER, (1, 2)))
    assert "sem definição" not in text


@pytest.mark.parametrize("params, files", [
    ("units", {OTHER: TOTAL}),
    ("units", {"store/price/__init__.py": TOTAL, PRICE: TOTAL}),
    ("units, rates", {PRICE: TOTAL}),
])
def test_missing_ambiguous_or_shadowed_module_does_not_add_a_definition(tmp_path, params, files):
    scope = project(tmp_path, {
        REPORT: f"from .. import price as rates\n\ndef report({params}):\n    return rates.total(units)\n",
        **files,
    })
    paths, text = preview(scope)
    assert [path for path, _ in paths] == [REPORT]
    assert "return units * 21" not in text


def test_imported_object_keeps_its_own_definition(tmp_path):
    scope = project(tmp_path, {
        REPORT: "from ..objects import rates\n\ndef report(units):\n    return rates.total(units)\n",
        "store/objects.py": "class Rates:\n    def total(self, units): return units * 3\nrates = Rates()\n",
        PRICE: TOTAL,
    })
    paths, text = preview(scope)
    assert [path for path, _ in paths] == [REPORT, "store/objects.py"]
    assert "rates = Rates()" in text and "sem definição" not in text


def test_qualified_constant_keeps_priority_under_the_file_limit(tmp_path):
    scope = project(tmp_path, {
        REPORT: ("from .. import price, monthly, yearly, config\n\ndef report(units):\n"
                 "    return price.total(units) + monthly.total(units) + yearly.total(units) + config.FEE\n"),
        PRICE: TOTAL, "store/monthly.py": "def total(units): return units * 12\n",
        "store/yearly.py": "def total(units): return units * 365\n", "store/config.py": "FEE = 4\n",
    })
    paths, text = preview(scope)
    assert [path for path, _ in paths] == [REPORT, "store/config.py", PRICE, "store/monthly.py"]
    assert "FEE = 4" in text and "units * 365" not in text
    assert "yearly.total (chamada, limite de arquivos)" in text


def test_tight_budget_and_file_scope_keep_the_target_and_import(tmp_path):
    scope = project(tmp_path, {
        REPORT: "from .. import price as rates\n\ndef report(units):\n    return rates.total(units)\n",
        PRICE: TOTAL, OTHER: "def total(units): return 999\n",
    })
    chat = Conversation()
    full = chat.preview(QUESTION, ChatSettings(), scope)
    assert full.lines_by_path == ((REPORT, (1, 3, 4)), (PRICE, (1, 2)))
    tight = chat.preview(QUESTION, ChatSettings(budget=full.prompt_bytes - 1), scope)
    assert tight.lines_by_path == ((REPORT, (1, 3, 4)),)
    selected, text = preview(GitScope(scope.location, REPORT, scope.profile))
    assert selected == ((REPORT, (1, 3, 4)),)
    assert "rates.total(units)" in text and "return units * 21" not in text and "999" not in text


@pytest.mark.parametrize("change", ["rates.total = replacement", "del rates.total"])
def test_local_attribute_changes_do_not_keep_the_previous_callable(tmp_path, change):
    scope = project(tmp_path, {
        REPORT: ("from .. import price as rates\n\ndef report(units, replacement):\n"
                 f"    {change}\n    return rates.total(units)\n"),
        PRICE: TOTAL,
    })
    assert locations(inventory(scope.location, "."), "calls:report") == []
    selected, text = preview(scope)
    assert selected == ((REPORT, (1, 3, 4, 5)),)
    assert "return units * 21" not in text


@pytest.mark.parametrize("package", [
    "from .discount import prices as price\n",
    "class Rates:\n    def total(self, units): return units * 5\nprice = Rates()\n",
    "class price:\n    @staticmethod\n    def total(units): return units * 5\n",
])
def test_package_export_competes_with_an_equally_named_submodule(tmp_path, package):
    scope = project(tmp_path, {
        REPORT: "from .. import price as rates\n\ndef report(units):\n    return rates.total(units)\n",
        PRICE: TOTAL, "store/__init__.py": package,
        "store/discount.py": "class Rates:\n    def total(self, units): return units * 4\nprices = Rates()\n",
    })
    selected, text = preview(scope)
    assert PRICE not in dict(selected) and "return units * 21" not in text
    assert locations(inventory(scope.location, "."), "calls:report") == []


@pytest.mark.parametrize("package", ["from . import price\n", "from . import price as price\n", "price: object\n"])
def test_package_can_expose_its_own_submodule(tmp_path, package):
    scope = project(tmp_path, {
        REPORT: "from .. import price\n\ndef report(units):\n    return price.total(units)\n",
        PRICE: TOTAL, "store/__init__.py": package,
    })
    assert locations(inventory(scope.location, "."), "calls:report") == [(PRICE, 1)]
    assert preview(scope)[0] == ((REPORT, (1, 3, 4)), (PRICE, (1, 2)))


def test_call_before_the_replacement_keeps_the_definition(tmp_path):
    scope = project(tmp_path, {
        REPORT: ("from .. import price as rates\n\ndef report(units, replacement):\n"
                 "    value = rates.total(units)\n    rates.total = replacement\n    return value\n"),
        PRICE: TOTAL,
    })
    assert locations(inventory(scope.location, "."), "calls:report") == [(PRICE, 1)]
    assert preview(scope)[0] == ((REPORT, (1, 3, 4, 5, 6)), (PRICE, (1, 2)))


@pytest.mark.parametrize("imports, expression", [
    ("from ..west import price as w\nfrom ..east import price as e", "w.total(units) - e.total(units)"),
    ("from ..west.price import total as w\nfrom ..east.price import total as e", "w(units) - e(units)"),
    ("import store.west.price as w\nimport store.east.price as e", "w.total(units) - e.total(units)"),
])
def test_two_homonyms_with_distinct_import_aliases_keep_both_definitions(tmp_path, imports, expression):
    west, east = "store/west/price.py", "store/east/price.py"
    scope = project(tmp_path, {
        REPORT: f"{imports}\n\ndef report(units):\n    return {expression}\n",
        west: TOTAL, east: "def total(units): return units * 17\n", PRICE: "def total(units): return 999\n",
    })
    index = inventory(scope.location, ".")
    assert locations(index, "calls:report") == [(east, 1), (west, 1)]
    paths, text = preview(scope)
    assert paths == ((REPORT, (1, 2, 4, 5)), (west, (1, 2)), (east, (1,)))
    assert "return units * 21" in text and "return units * 17" in text
    assert "999" not in text and "sem definição" not in text


def test_one_imported_total_does_not_cover_a_different_import_when_the_limit_is_hit(tmp_path):
    scope = project(tmp_path, {
        REPORT: ("from ..west.price import total as western\nfrom ..east.price import total\n"
                 "from ..config import FEE\nfrom ..dates import DAYS\n\ndef report(units):\n"
                 "    return (western(units) - total(units)) * DAYS + FEE\n"),
        "store/west/price.py": TOTAL, "store/east/price.py": "def total(units): return units * 17\n",
        "store/config.py": "FEE = 4\n", "store/dates.py": "DAYS = 7\n",
    })
    paths, text = preview(scope)
    assert [p for p, _ in paths] == [REPORT, "store/dates.py", "store/config.py", "store/west/price.py"]
    assert "from ..west.price import total as western" in text and "from ..east.price import total" in text
    assert "return units * 21" in text and "return units * 17" not in text
