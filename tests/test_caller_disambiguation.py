"""Only remove a coincidental name when the cited call is demonstrably unrelated."""
import pytest

from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.experiment_data import fixture_repository


TARGET = "books/price.py"
BUY = "books/buy.py"
OTHER = "books/other.py"
QUERIES = ("Explain bundle_price in books/price.py and list its callers.",
           "Como funciona bundle_price em books/price.py e quem a chama?")
CALC = "COPIES = 3\ndef bundle_price(n):\n    return COPIES * n\n"
FIRST = "from .price import bundle_price\ndef cart(n):\n    return bundle_price(n)\n"


def fixtures(tmp_path, extra):
    repo = tmp_path / "store"
    entries = {TARGET: CALC, BUY: FIRST, "books/__init__.py": "", **extra}
    fixture_repository(repo, entries, "Bundles")
    return GitScope(repo, ".", tmp_path / "profile")


def sources(scope, question, budget=3000):
    _, _, prompt, _ = Conversation()._prepare(question, ChatSettings(budget=budget), scope)
    return prompt.sources


@pytest.mark.parametrize("question", QUERIES)
@pytest.mark.parametrize("code", [
    "def legacy(bundle_price, n):\n    return bundle_price(n)",
    "def legacy(n, bundle_price): return bundle_price(n)",
    "def legacy(bundle_price, /, n):\n    return bundle_price(n)",
    "async def legacy(n, *, bundle_price):\n    return bundle_price(n)",
    "def legacy(n, bundle_price):\n    return bundle_price(n) + bundle_price(1)",
    "def legacy(n, bundle_price: object):\n    return bundle_price(n)",
    "def legacy(n, bundle_price):\n    return n",
    "def legacy(\n    n,\n    bundle_price,\n):\n    return bundle_price(n)",
])
def test_parameter_is_local_even_when_the_file_also_imports_the_symbol(tmp_path, question, code):
    scope = fixtures(tmp_path, {OTHER: "from .price import bundle_price\n\n" + code + "\n"})
    for size in (3000, 32000):
        view = sources(scope, question, size)
        assert dict(view.lines_by_path) == {TARGET: (1, 2, 3), BUY: (1, 2, 3)}
        assert not view.notes


@pytest.mark.parametrize("name", ["bundle_price", "unit"])
def test_true_call_and_shadowed_argument_in_the_same_file_are_not_grouped(tmp_path, name):
    phrase = "bundle_price" if name == "bundle_price" else "bundle_price as unit"
    src = (f"from .price import {phrase}\n\ndef legacy(n, {name}):\n    return {name}(n)\n"
           f"\ndef for_label(n):\n    return {name}(n)\n")
    scope = fixtures(tmp_path, {OTHER: src})
    view = sources(scope, QUERIES[0])
    assert dict(view.lines_by_path)[OTHER] == (1, 6, 7)
    assert not view.notes


@pytest.mark.parametrize("other", [
    "def bundle_price(n): return n\ndef archive(n):\n    return bundle_price(n)\n",
    "from .old import bundle_price\ndef archive(n):\n    return bundle_price(n)\n",
    "from .old import bundle_price as imported\ndef archive(n):\n    return imported(n)\n",
    "from . import old\ndef archive(n):\n    return old.bundle_price(n)\n",
])
def test_proven_call_of_a_different_definition_is_not_a_caller_of_the_cited_one(tmp_path, other):
    extra = {OTHER: other}
    if "import" in other:
        extra["books/old.py"] = "def bundle_price(n): return n\n"
    scope = fixtures(tmp_path, extra)
    view = sources(scope, QUERIES[0])
    assert set(view.paths) == {TARGET, BUY} and not view.notes
    generic = sources(scope, "Who calls bundle_price()?")
    assert OTHER in generic.paths and "archive" in generic.text


@pytest.mark.parametrize("code", [
    "def other(n, box):\n    return box.bundle_price(n)",
    "def other(n, bundle_price=bundle_price):\n    return bundle_price(n)",
    "def other(n, bundle_price):\n    return bundle_price.bundle_price(n)",
    "def other(n, bundle_price, box):\n    return box.bundle_price(n)",
    "def other(n, bundle_price, cls):\n    return cls(bundle_price=n)",
    "def other(n, bundle_price):\n    from .unknown import bundle_price\n    return bundle_price(n)",
    "def other(n, bundle_price):\n    bundle_price = factory()\n    return bundle_price(n)",
    "def other(n):\n    return bundle_price(n)",
])
def test_ambiguous_attribute_default_keyword_or_binding_keeps_the_uncertainty_note(tmp_path, code):
    view = sources(fixtures(tmp_path, {OTHER: "from .unknown import bundle_price\n" + code + "\n"}), QUERIES[1])
    assert OTHER in view.paths
    assert any(OTHER in note for note in view.notes)
