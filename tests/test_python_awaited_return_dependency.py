"""A returned awaited call can connect two explicit Python imports."""
import pytest

from anaconda_harness import conversation
from anaconda_harness.chat_prompt import _within_confirmed
from tests.test_python_return_dependency import APP, COST, TAX, project


QUESTION = "Por que checkout() em `shop/app.py` devolve 17?"
METHOD_QUESTION = "Explique o método `Cart.checkout` em `shop/app.py`."
APP_SOURCE = "from .cost import calc as total\nasync def checkout():\n    return await total()\n"
METHOD_SOURCE = ("from .cost import calc as total\nclass Cart:\n"
                 "    async def checkout(self):\n        return await total()\n")
COST_SOURCE = "from .tax import rate as fee\nasync def calc():\n    return await fee()\n"
GROUPED_COST = ("from .tax import (\n    unused,\n    rate as fee,\n)\n"
                "async def calc():\n    return await fee()\n")
TAX_SOURCE = "async def rate():\n    return 17\n"


def context(scope, question=QUESTION, budget=6000):
    return conversation._build_context(scope.revision(), budget, conversation._question_target(question),
                                       question=question)


@pytest.mark.parametrize("app,question,target_lines", [
    (APP_SOURCE, QUESTION, (1, 2, 3)),
    (METHOD_SOURCE, METHOD_QUESTION, (1, 2, 3, 4)),
], ids=["function", "method"])
def test_awaited_return_chain_keeps_aliases_and_definitions_as_a_budget_group(
        tmp_path, app, question, target_lines):
    scope = project(tmp_path, app=app, cost=GROUPED_COST, tax=TAX_SOURCE)
    result = context(scope, question)

    assert dict(result.lines_by_path) == {
        APP: target_lines,
        COST: (1, 3, 4, 5, 6),
        TAX: (1, 2),
    }
    assert "calc as total" in result.text and "rate as fee" in result.text
    assert "return 17" in result.text
    assert "unused" not in result.text and "unrelated padding" not in result.text

    fallback = result.fallback_context
    assert fallback and fallback.paths == (APP, COST)
    assert _within_confirmed(fallback, result)
    assert "rate as fee" in fallback.text and "unused" not in fallback.text
    assert "return 17" not in fallback.text
    assert context(scope, question, result.size_bytes).text == result.text
    smaller = context(scope, question, result.size_bytes - 1)
    assert smaller.paths == (APP, COST)
    assert "return 17" not in smaller.text


@pytest.mark.parametrize("app,cost,tax", [
    ("from .cost import calc as total\ndef checkout():\n    return total()\n", COST_SOURCE, TAX_SOURCE),
    (APP_SOURCE, "from .tax import rate as fee\ndef calc():\n    return fee()\n", TAX_SOURCE),
    (APP_SOURCE, COST_SOURCE, "def rate():\n    return 17\n"),
    ("from .cost import calc as total\ndef checkout():\n    return total()\n",
     "from .tax import rate as fee\ndef calc():\n    return fee()\n", TAX_SOURCE),
    ("from .cost import calc as total\nasync def checkout():\n    return total()\n", COST_SOURCE, TAX_SOURCE),
    (APP_SOURCE, "from .tax import rate as fee\nasync def calc():\n    return fee()\n", TAX_SOURCE),
    (APP_SOURCE, "from .tax import rate as fee\nasync def calc():\n    await fee()\n    return 31\n", TAX_SOURCE),
    (APP_SOURCE, COST_SOURCE, "async def rate():\n    yield 17\n"),
    (APP_SOURCE, "from .tax import rate as fee\nasync def calc(flag=False):\n"
                 "    if flag:\n        return await fee()\n    return 31\n", TAX_SOURCE),
], ids=["sync-caller", "sync-middle", "sync-leaf", "sync-chain-async-leaf",
        "caller-without-await", "middle-without-await", "await-without-return", "async-generator", "branch"])
def test_unproven_awaited_chain_does_not_select_the_leaf(tmp_path, app, cost, tax):
    result = context(project(tmp_path, app=app, cost=cost, tax=tax))

    assert set(result.paths) == {APP, COST}
    assert TAX not in dict(result.lines_by_path)


def test_a_parameter_shadowing_the_import_does_not_extend_the_chain(tmp_path):
    cost = ("from .tax import rate as fee\nasync def fallback():\n    return 31\n"
            "async def calc(fee=fallback):\n    return await fee()\n")
    result = context(project(tmp_path, app=APP_SOURCE, cost=cost, tax=TAX_SOURCE))

    assert set(result.paths) == {APP, COST}
    assert TAX not in dict(result.lines_by_path)


def test_a_parameter_shadowing_the_first_import_does_not_start_the_chain(tmp_path):
    app = "from .cost import calc as total\nasync def checkout(total):\n    return await total()\n"
    result = context(project(tmp_path, app=app, cost=COST_SOURCE, tax=TAX_SOURCE))

    assert set(result.paths) == {APP}
    assert COST not in dict(result.lines_by_path) and TAX not in dict(result.lines_by_path)
