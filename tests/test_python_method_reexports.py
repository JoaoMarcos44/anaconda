"""A qualified method can use a package reexport just like a module function."""
import pytest

from anaconda_harness import conversation
from tests.test_python_reexport_dependency import APP, EXPORT, IMPLEMENTATION, PACKAGE, PADDING, project


QUESTION = "Explique o método `Cart.checkout` em `shop/app.py`."


def context(scope, budget=6000):
    target = conversation._question_target(QUESTION)
    return conversation._build_context(scope.revision(), budget, target, question=QUESTION)


@pytest.mark.parametrize("binding,call", [
    ("from shop import price", "price()"),
    ("from . import price as amount", "amount()"),
    ("import shop", "shop.price()"),
])
def test_method_keeps_the_reexport_and_the_called_definition_as_one_unit(tmp_path, binding, call):
    caller = f"{binding}\nclass Cart:\n    def checkout(self):\n        return {call}\n"
    scope = project(tmp_path, caller, extra={
        IMPLEMENTATION: "def total():\n    return 17\ndef unrelated(): return 99\n" + PADDING,
    })
    result = context(scope)
    assert dict(result.lines_by_path) == {APP: (1, 2, 3, 4), PACKAGE: (1,), IMPLEMENTATION: (1, 2)}
    assert "return 17" in result.text and EXPORT.strip() in result.text
    assert "unrelated" not in result.text
    assert context(scope, result.size_bytes).text == result.text
    assert context(scope, result.size_bytes - 1).paths == (APP,)


@pytest.mark.parametrize("body", [
    "def checkout(self, price): return price()",
    "def checkout(price): return price()",
    "def checkout(self): return self.price()",
    "def checkout(self): return price",
    "def checkout(self): return 41\n    def other(self): return price()",
    "def checkout(self):\n        price = lambda: 12\n        return price()",
    "def checkout(self): return [price() for price in self.items]",
])
def test_only_a_call_bound_to_the_module_import_counts(tmp_path, body):
    scope = project(tmp_path, f"from shop import price\nclass Cart:\n    {body}\n")
    result = context(scope)
    assert IMPLEMENTATION not in result.paths and "return 17" not in result.text


@pytest.mark.parametrize("package", [EXPORT + "price = lambda: 41\n", "from .calc import *\n"])
def test_method_does_not_follow_unproven_package_bindings(tmp_path, package):
    scope = project(tmp_path, "from shop import price\nclass Cart:\n    def checkout(self): return price()\n",
                    package=package)
    result = context(scope)
    assert IMPLEMENTATION not in result.paths and "return 17" not in result.text
