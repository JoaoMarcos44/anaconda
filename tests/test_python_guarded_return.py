"""A guarded return may add one proven local dependency without widening the closure."""
import pytest

from anaconda_harness import conversation
from anaconda_harness.conversation import Revision
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.policy import ScopePolicy
from anaconda_harness.slicing import _conversation_source_variants


PATH = "shop/invoice.py"
QUESTION = "Explique target() em `shop/invoice.py`."
PADDING = "".join(f"# unrelated context {number} FORA_DO_RECORTE\n" for number in range(180))
TARGET = "def target(x):\n    return middle(x)\n"
MIDDLE = "def middle(x):\n    if x is None:\n        return 0\n    return leaf(x)\n"
LEAF = "def leaf(x):\n    return x * RATE\nRATE = 17\n"


def source(*, target=TARGET, middle=MIDDLE, leaf=LEAF, prefix="", newline="\n"):
    return (prefix + target + middle + leaf + PADDING).replace("\n", newline)


def revision(tmp_path, content):
    repo = tmp_path / "repo"
    commit = fixture_repository(repo, {PATH: content}, "Synthetic guarded return")
    return Revision(repo, repo, commit, ".", tmp_path / "profile", ScopePolicy())


def excerpt(revision, budget=16_000):
    return conversation._build_context(revision, budget, conversation._question_target(QUESTION))


@pytest.mark.parametrize("literal", ["0", "None", "'missing'", "False"])
@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
@pytest.mark.parametrize("documented", [False, True], ids=["undocumented", "docstrings"])
def test_guarded_return_keeps_the_leaf_and_its_state(tmp_path, literal, newline, documented):
    doc = '    """A documented function."""\n' if documented else ""
    target = f"def target(x):\n{doc}    return middle(x)\n"
    middle = f"def middle(x):\n{doc}    if x is None:\n        return {literal}\n    return leaf(x)\n"
    context = excerpt(revision(tmp_path, source(target=target, middle=middle, newline=newline)))

    assert "def target(x):" in context.text
    assert "def middle(x):" in context.text
    assert f"return {literal}" in context.text
    assert "def leaf(x):" in context.text
    assert "return x * RATE" in context.text and "RATE = 17" in context.text
    assert "FORA_DO_RECORTE" not in context.text


def test_guarded_leaf_and_state_share_a_budget_fallback(tmp_path):
    scope = revision(tmp_path, source())
    expanded = excerpt(scope)
    exact = excerpt(scope, expanded.size_bytes)
    smaller = excerpt(scope, expanded.size_bytes - 1)
    previous = expanded.fallback_context

    assert "def middle(x):" in expanded.text and "def leaf(x):" in expanded.text
    assert "def leaf(x):" in exact.text and "RATE = 17" in exact.text
    assert exact.size_bytes <= expanded.size_bytes
    assert "def target(x):" in smaller.text and "def middle(x):" in smaller.text
    assert "def leaf(x):" not in smaller.text and "RATE = 17" not in smaller.text
    assert smaller.size_bytes <= expanded.size_bytes - 1
    assert previous is not None and "def middle(x):" in previous.text
    smallest = excerpt(scope, previous.size_bytes - 1)
    assert "def target(x):" in smallest.text
    assert "def middle(x):" not in smallest.text and "def leaf(x):" not in smallest.text


def test_positional_parameters_can_have_different_names(tmp_path):
    target = "def target(value, /):\n    return middle(value)\n"
    context = excerpt(revision(tmp_path, source(target=target)))
    assert "def leaf(x):" in context.text and "RATE = 17" in context.text


@pytest.mark.parametrize("argument", ["None", "x + 1", "x if x else None", "x=x", "*[x]"])
def test_only_a_forwarded_parameter_can_extend_a_guarded_return(tmp_path, argument):
    target = f"def target(x):\n    return middle({argument})\n"
    context = excerpt(revision(tmp_path, source(target=target)))

    assert "def target(x):" in context.text and "def middle(x):" in context.text
    assert "def leaf(x):" not in context.text and "RATE = 17" not in context.text


@pytest.mark.parametrize("middle", [
    "def middle(x):\n    if leaf(x) is None:\n        return 0\n    return 1\n",
    "def middle(x):\n    if x is None:\n        return leaf(x)\n    return 0\n",
    "def middle(x):\n    if x is None:\n        return 0\n    return leaf(x) if x else 1\n",
    "def middle(x):\n    if x is None:\n        return 0\n    return False and leaf(x)\n",
    "def middle(x):\n    if x is None:\n        return 0\n    return lambda: leaf(x)\n",
    "def middle(x):\n    if x is None:\n        return 0\n    return [leaf(item) for item in x]\n",
    "def middle(x):\n    if x is None:\n        return 0\n    return leaf\n",
    "def middle(x):\n    if x is None:\n        return 0\n    else:\n        return leaf(x)\n",
    "def middle(x):\n    if x is not None:\n        return 0\n    return leaf(x)\n",
    "def middle(x):\n    if x is None:\n        return len([])\n    return leaf(x)\n",
    "def middle(x):\n    if x is None:\n        return 0\n    return leaf(None)\n",
    "def middle(x):\n    if x is None:\n        return 0\n    return 1 + leaf(x)\n",
], ids=["guard-call", "branch-call", "conditional", "short-circuit", "lambda", "comprehension",
        "reference", "else-branch", "other-test", "nonliteral-guard-return", "constant", "expression"])
def test_only_a_direct_return_after_the_guard_adds_the_leaf(tmp_path, middle):
    context = excerpt(revision(tmp_path, source(middle=middle)))

    assert "def middle(x):" in context.text
    assert "def leaf(x):" not in context.text and "RATE = 17" not in context.text


@pytest.mark.parametrize("middle,prefix", [
    ("def middle(x):\n    if flag is None:\n        return 0\n    return leaf(x)\n", "flag = None\n"),
    ("def middle(x, flag=None):\n    if flag is None:\n        return 0\n    return leaf(x)\n", ""),
], ids=["global-guard", "defaulted-other-parameter"])
def test_guard_must_use_the_forwarded_parameter(tmp_path, middle, prefix):
    context = excerpt(revision(tmp_path, source(middle=middle, prefix=prefix)))

    assert "def middle(" in context.text
    assert "def leaf(x):" not in context.text and "RATE = 17" not in context.text


@pytest.mark.parametrize("target", [
    "def target(x, middle=lambda value: value):\n    return middle(x)\n",
    "def target(x):\n    middle = lambda value: value\n    return middle(x)\n",
], ids=["parameter", "local-assignment"])
def test_a_shadowed_middle_does_not_link_module_functions(tmp_path, target):
    context = excerpt(revision(tmp_path, source(target=target)))

    assert "def target(" in context.text
    assert "def middle(x):" not in context.text and "def leaf(x):" not in context.text


@pytest.mark.parametrize("middle, leaf, prefix", [
    ("def middle(x, leaf=lambda value: value):\n    if x is None:\n        return 0\n    return leaf(x)\n",
     LEAF, ""),
    (MIDDLE, LEAF + "leaf = lambda value: value\n", ""),
    (MIDDLE, LEAF + "def leaf(x):\n    return 99\n", ""),
    ("def middle(x):\n    return 99\n" + MIDDLE, LEAF, ""),
    (MIDDLE, "@decorate\n" + LEAF, "def decorate(fn): return fn\n"),
    ("@decorate\n" + MIDDLE, LEAF, "def decorate(fn): return fn\n"),
    (MIDDLE, "async def leaf(x):\n    return x * RATE\nRATE = 17\n", ""),
], ids=["leaf-parameter", "leaf-rebound", "duplicate-leaf", "duplicate-middle", "decorated-leaf",
        "decorated-middle", "async-leaf"])
def test_ambiguous_or_shadowed_bindings_do_not_add_the_leaf(tmp_path, middle, leaf, prefix):
    context = excerpt(revision(tmp_path, source(middle=middle, leaf=leaf, prefix=prefix)))

    assert "def middle(" in context.text
    assert "return x * RATE" not in context.text and "RATE = 17" not in context.text


def test_the_general_closure_stays_at_one_helper_and_the_optional_leaf_stops_there(tmp_path):
    leaf = "def leaf(x):\n    return deeper(x)\ndef deeper(x):\n    return 'DEEP_MARKER'\n"
    content = source(leaf=leaf)
    rows, _, _, _, _ = _conversation_source_variants(content, "target", 16_000)
    general = "\n".join(rows.values())
    context = excerpt(revision(tmp_path, content))

    assert "def middle(x):" in general and "def leaf(x):" not in general
    assert "def leaf(x):" in context.text
    assert "def deeper(x):" not in context.text and "DEEP_MARKER" not in context.text


def test_existing_intermediate_assignment_still_adds_its_leaf(tmp_path):
    middle = "def middle(x):\n    value = leaf(x)\n    return value + 1\n"
    context = excerpt(revision(tmp_path, source(middle=middle)))

    assert "def middle(x):" in context.text
    assert "def leaf(x):" in context.text and "RATE = 17" in context.text
