"""Only an unmodified imported binding identifies a Python dependency."""
import pytest

from anaconda_harness import cross_file, slicing


def origins(source):
    result = slicing.target_closure_dependencies(source, "checkout")
    assert result is not None
    rows, _, unresolved = result
    return rows, unresolved


def candidates(unresolved, *paths):
    entries = {"order.py", *paths}
    requests = [cross_file.Unresolved(*item) for item in unresolved]
    found, omitted = cross_file.resolve("order.py", requests, entries, ".")
    return {(item.name, item.kind, item.options) for item in found}, omitted


@pytest.mark.parametrize("source,rebound", [
    ("from fees import charge\ncharge = lambda value: value * 2\n"
     "def checkout(value):\n    return charge(value)\n", "charge = lambda value: value * 2"),
    ("from fees import charge as compute\ncompute = lambda value: value * 2\n"
     "def checkout(value):\n    return compute(value)\n", "compute = lambda value: value * 2"),
    ("import textops as content\ncontent = 'abc'\n"
     "def checkout():\n    return content.upper()\n", "content = 'abc'"),
    ("from config import RATE\nRATE = 2\n"
     "def checkout(value):\n    return value * RATE\n", "RATE = 2"),
])
def test_rebound_global_is_not_attributed_to_the_original_import(source, rebound):
    rows, unresolved = origins(source)

    assert rebound in rows.values()
    assert unresolved == ()
    assert candidates(unresolved, "fees.py", "textops.py", "config.py") == (set(), [])


@pytest.mark.parametrize("source, expected, path", [
    ("from fees import charge\ndef checkout(value): return charge(value)\n",
     ("charge", "chamada", "fees"), "fees.py"),
    ("from fees import charge as compute\ndef checkout(value): return compute(value)\n",
     ("charge", "chamada", "fees"), "fees.py"),
    ("import textops as content\ndef checkout(): return content.upper()\n",
     ("upper", "chamada", "textops"), "textops.py"),
    ("from config import RATE\ndef checkout(value): return value * RATE\n",
     ("RATE", "constante", "config"), "config.py"),
])
def test_unmodified_import_still_resolves_to_its_definition(source, expected, path):
    _, unresolved = origins(source)

    assert unresolved == (expected,)
    found, omitted = candidates(unresolved, path)
    assert found == {(expected[0], expected[1], ((path, expected[0]),))}
    assert omitted == []


def test_rebinding_one_import_does_not_hide_a_distinct_import():
    source = ("from fees import charge\nfrom config import RATE\n"
              "charge = lambda value: value * 2\n"
              "def checkout(value): return charge(value) + RATE\n")
    _, unresolved = origins(source)

    assert unresolved == (("RATE", "constante", "config"),)
    found, omitted = candidates(unresolved, "fees.py", "config.py")
    assert found == {("RATE", "constante", (("config.py", "RATE"),))}
    assert omitted == []


@pytest.mark.parametrize("statement, call, expected, path", [
    ("from fees import charge\n" * 2, "charge(value)", ("charge", "chamada", "fees"), "fees.py"),
    ("from fees import charge as compute\n" * 2, "compute(value)",
     ("charge", "chamada", "fees"), "fees.py"),
    ("import textops as content\n" * 2, "content.upper()",
     ("upper", "chamada", "textops"), "textops.py"),
])
def test_identical_repeated_imports_still_have_one_origin(statement, call, expected, path):
    _, unresolved = origins(statement + f"def checkout(value): return {call}\n")

    assert unresolved == (expected,)
    found, omitted = candidates(unresolved, path)
    assert found == {(expected[0], expected[1], ((path, expected[0]),))}
    assert omitted == []


@pytest.mark.parametrize("nested", [
    "try:\n    metadata = 1\nexcept ValueError:\n    {binding}\n",
    "try:\n    metadata = 1\nexcept* ValueError:\n    {binding}\n",
    "match mode:\n    case 42:\n        {binding}\n",
])
@pytest.mark.parametrize("binding,stable", [
    ("from fees import charge", True),
    ("from fees_alt import charge", False),
    ("charge = lambda value: value", False),
])
def test_compound_statements_preserve_only_identical_origins(nested, binding, stable):
    source = ("from fees import charge\n" + nested.format(binding=binding)
              + "def checkout(value): return charge(value)\n")
    _, unresolved = origins(source)
    matches = tuple(item for item in unresolved if item[0] == "charge")
    if stable:
        assert matches == (("charge", "chamada", "fees"),)
        found, omitted = candidates(matches, "fees.py", "fees_alt.py")
        assert found == {("charge", "chamada", (("fees.py", "charge"),))}
        assert omitted == []
    else:
        assert matches == ()


def test_dotted_imports_with_a_shared_root_keep_their_specific_modules():
    source = ("import shop.calc\nimport shop.shipping\n"
              "def checkout(value): return shop.calc.charge(value)\n")
    _, unresolved = origins(source)

    assert unresolved == (("charge", "chamada", "shop.calc"),)
    found, omitted = candidates(unresolved, "shop/calc.py", "shop/shipping.py")
    assert found == {("charge", "chamada", (("shop/calc.py", "charge"),))}
    assert omitted == []


@pytest.mark.parametrize("statement, call", [
    ("from fees import charge\nfrom tax import charge\n", "charge(value)"),
    ("from fees import charge as compute\nfrom tax import other as compute\n", "compute(value)"),
    ("import fees as source\nimport tax as source\n", "source.charge(value)"),
])
def test_conflicting_imports_do_not_claim_an_origin(statement, call):
    _, unresolved = origins(statement + f"def checkout(value): return {call}\n")

    assert unresolved == ()
    assert candidates(unresolved, "fees.py", "tax.py") == (set(), [])


@pytest.mark.parametrize("statement, call, expected", [
    ("from fees import charge\ncharge: object\n", "charge(value)", ("charge", "chamada", "fees")),
    ("from fees import charge as compute\ncompute: object\n", "compute(value)",
     ("charge", "chamada", "fees")),
])
def test_annotation_without_a_value_does_not_replace_the_import(statement, call, expected):
    _, unresolved = origins(statement + f"def checkout(value): return {call}\n")

    assert unresolved == (expected,)
    found, omitted = candidates(unresolved, "fees.py")
    assert found == {("charge", "chamada", (("fees.py", "charge"),))}
    assert omitted == []


@pytest.mark.parametrize("target", [
    "def checkout(charge): return charge(1)\n",
    "def checkout(value):\n    charge = lambda item: item * 2\n    return charge(value)\n",
])
def test_function_local_names_do_not_use_the_outer_import(target):
    _, unresolved = origins("from fees import charge\n" + target)

    assert unresolved == ()
    assert candidates(unresolved, "fees.py") == (set(), [])
