"""Case identity must survive identical-looking labels and interrupted collection."""
import pytest

from anaconda_harness import implementation, patch_kind
from tests.test_patch_verification_strict import _CHANGE, _NEW, _OK, _RED, _UNPROVEN, _addition, _review


def _param(value, *, label="'stable'", body="assert VALUE == 2 and data is not None", prefix=""):
    return ("import pytest\nfrom calc import VALUE\n" + prefix +
            f"@pytest.mark.parametrize('data', [pytest.param({value}, id={label})])\n"
            f"def test_amount(data):\n    {body}\n")


def _changed_case(tmp_path, source, *, existing=None, kind=patch_kind.CHANGE):
    reasons, codes = _review(tmp_path, source, existing=existing, kind=kind)
    assert codes == {"testes_base": 0 if kind == patch_kind.SAME else 1, "testes": _UNPROVEN}
    assert len(reasons) == 1 and "casos" in reasons[0] and "sem GREEN" in reasons[0]


@pytest.mark.parametrize("label", ["'stable'", "pytest.HIDDEN_PARAM"])
def test_a_fixed_or_hidden_label_cannot_replace_the_failing_input(tmp_path, label):
    _changed_case(tmp_path, _param("VALUE", label=label, body="assert data == 2"))


@pytest.mark.parametrize("left, right", [
    ("True", "1"), ("1", "1.0"), ("-0.0", "0.0"), ("'abc'", "b'abc'"),
    ("b'abc'", "b'abd'"), ("('ab', 'c')", "('a', 'bc')"), ("(1, 2)", "[1, 2]"),
    ("[1, 2]", "[2, 1]"), ("{'item': [1, (2, 3)]}", "{'item': [1, (2, 4)]}"),
    ("{1: 'x'}", "{'1': 'x'}"), ("{'north', 'south'}", "{'north', 'east'}"),
])
def test_the_same_parameter_label_must_mean_the_same_typed_value(tmp_path, left, right):
    _changed_case(tmp_path, _param(f"{left} if VALUE == 1 else {right}"))


@pytest.mark.parametrize("base, candidate", [("Color.RED", "Color.BLUE"), ("Color.RED", "Other.RED"),
                                            ("Color.RED", "1")])
def test_enum_members_include_the_enum_type_without_using_custom_display(tmp_path, base, candidate):
    declarations = (
        "from enum import IntEnum\n"
        "class Color(IntEnum):\n    RED = 1\n    BLUE = 2\n"
        "    def __repr__(self):\n        raise RuntimeError('do not format')\n"
        "    def __str__(self):\n        raise RuntimeError('do not display')\n"
        "class Other(IntEnum):\n    RED = 1\n")
    _changed_case(tmp_path, _param(f"{base} if VALUE == 1 else {candidate}", prefix=declarations))


def test_reordered_inputs_cannot_trade_ids_even_if_the_pool_is_unchanged(tmp_path):
    _changed_case(tmp_path, "import pytest\nfrom calc import VALUE\n"
                  "@pytest.mark.parametrize('n', [10,20] if VALUE == 1 else [20,10], ids=['left','right'])\n"
                  "def test_row(n):\n    assert n in (10, 20) and VALUE == 2\n")


@pytest.mark.parametrize("reorder", [False, True])
def test_cases_may_move_but_the_order_inside_each_mapping_must_remain_stable(tmp_path, reorder):
    source = (
        "import pytest\nfrom enum import Enum\nfrom calc import VALUE\n"
        "class Kind(Enum):\n    COLD = 'cold'\n"
        "data = [(1, -0.0), b'abc', Kind.COLD, frozenset({'a','b'})]\n"
        f"row = {{'v':data,'k':True}} if VALUE == 1 or not {reorder} else {{'k':True,'v':data}}\n"
        "rows = [pytest.param(row,id='nested'),pytest.param('ok',id='plain')]\n"
        "@pytest.mark.parametrize('row', rows if VALUE == 1 else rows[::-1])\n"
        "def test_row(row):\n    assert row == 'ok' or row['v'][2] is Kind.COLD and VALUE == 2\n")
    if reorder:
        _changed_case(tmp_path, source)
    else:
        assert _review(tmp_path, source) == ([], {"testes_base": 1, "testes": 0})


def test_a_parameter_change_is_not_a_refactor_even_when_both_sides_pass(tmp_path):
    _changed_case(tmp_path, _param("VALUE", body="assert data in (1, 2)"), kind=patch_kind.SAME)


@pytest.mark.parametrize("framework", [
    "unittest",
    pytest.param("pytest", marks=pytest.mark.skipif(pytest.version_tuple[0] < 9,
                                                 reason="pytest 9 provides the native subtests fixture")),
])
@pytest.mark.parametrize("candidate, equivalent", [
    ([], False),
    ([("entry", True), ("entry", 1), ("total", 2)], False),
    ([("other", 1), ("entry", 1), ("total", 2)], False),
    ([("entry", 1), ("total", 2)], False),
    ([("total", 2), ("entry", 1), ("entry", 1)], True),
], ids=["missing", "type", "label", "repetition", "reordered"])
def test_new_subtests_keep_their_labels_typed_values_and_multiplicity(tmp_path, framework, candidate, equivalent):
    if framework == "unittest":
        setup = "import unittest\nclass TestCase(unittest.TestCase):\n    def test_amount(self):\n"
        subtest = "self.subTest"
    else:
        setup = "def test_amount(subtests):\n"
        subtest = "subtests.test"
    source = ("from calc import VALUE\n"
              f"rows = [('entry', 1), ('entry', 1), ('total', 2)] if VALUE == 1 else {candidate}\n"
              + setup + "        for label, number in rows:\n"
              f"            with {subtest}(msg=label, number=number):\n"
              "                assert VALUE == 2\n")
    if equivalent:
        assert _review(tmp_path, source) == ([], {"testes_base": 1, "testes": 0})
    else:
        _changed_case(tmp_path, source)


def test_different_failed_cases_do_not_qualify_as_the_same_repair_evidence(tmp_path):
    source = _param("42", label="str(VALUE)", body="assert data == 43")
    _changed_case(tmp_path, source)
    assert not implementation.failed_on_base_and_candidate({
        "testes_base": {"codigo": 1, "estourou_prazo": False},
        "testes": {"codigo": _UNPROVEN, "estourou_prazo": False}})


def test_an_unchanged_failure_still_has_both_real_exit_codes(tmp_path):
    source = _param("42", body="assert data == 43")
    reasons, codes = _review(tmp_path, source)
    assert codes == {"testes_base": 1, "testes": 1}
    assert len(reasons) == 1 and "testes reprovados" in reasons[0]


def test_duplicate_collection_ids_cannot_collapse_to_one_passing_case(tmp_path):
    hooks = (
        "import pytest\nfrom calc import VALUE\n@pytest.hookimpl(tryfirst=True)\n"
        "def pytest_pycollect_makeitem(collector, name, obj):\n"
        "    if name == 'test_value' and VALUE == 1:\n"
        "        return [pytest.Function.from_parent(collector, name=name, callobj=obj) for i in range(2)]\n")
    reasons, codes = _review(tmp_path, _RED, existing={"tests/conftest.py": hooks})
    assert codes == {"testes_base": _UNPROVEN}
    assert len(reasons) == 1 and "RED" in reasons[0]


_IMPORT = "from discount import rate\n\ndef test_rate():\n    assert rate == 3\n"
_MODULE = _CHANGE + _addition("discount.py", "rate = 3\n")


@pytest.mark.parametrize("step", ["stop_collection", "drop_item", "stop_running"])
def test_a_real_import_error_does_not_excuse_an_interrupted_or_trimmed_collection(tmp_path, step):
    other = _OK
    existing = {}
    if step == "stop_running":
        other = ("import pytest\nfrom calc import VALUE\ndef test_other():\n"
                 "    if VALUE == 1:\n        raise pytest.Session.Interrupted('cancelled')\n    assert VALUE == 2\n")
        existing["pytest.ini"] = "[pytest]\naddopts = --continue-on-collection-errors\n"
    else:
        action = "raise session.Interrupted('cancelled')" if step == "stop_collection" else "items.pop()"
        existing["tests/conftest.py"] = ("from calc import VALUE\ndef pytest_collection_modifyitems(session,items):\n"
                                        f"    if VALUE == 1:\n        {action}\n")
    reasons, codes = _review(tmp_path, {_NEW: _IMPORT, "tests/test_other.py": other}, change=_MODULE, existing=existing)
    assert codes == {"testes_base": _UNPROVEN}
    assert len(reasons) == 1 and "RED" in reasons[0]


@pytest.mark.parametrize("options, expected", [("", 2), ("--continue-on-collection-errors", 1)])
def test_an_actual_missing_module_still_allows_red_and_a_matching_candidate(tmp_path, options, expected):
    files = {_NEW: _IMPORT, "tests/test_other.py": _OK}
    existing = {"pytest.ini": f"[pytest]\naddopts = {options}\n"}
    result = _review(tmp_path, files, change=_MODULE, existing=existing)
    assert result == ([], {"testes_base": expected, "testes": 0})


_RECORD = ("from dataclasses import dataclass\nfrom pathlib import PurePath, PurePosixPath, PureWindowsPath\n"
           "@dataclass(frozen=True)\nclass Entry:\n    path: PurePath\n    prices: tuple\n")


@pytest.mark.parametrize("value", [
    "PurePath('shop', str(VALUE))",
    "PureWindowsPath('path') if VALUE == 1 else PurePosixPath('path')",
    "Entry(PurePath('shop'), (VALUE, 2))",
])
def test_nested_value_and_path_type_are_part_of_the_case(tmp_path, value):
    _changed_case(tmp_path, _param(value, prefix=_RECORD))


@pytest.mark.parametrize("candidate", ["root / 'prices.json'", "root / 'other.json'", "Path('prices.json')"],
                         ids=["same-file", "different-file", "relative"])
def test_absolute_parameter_in_a_disposable_checkout_is_compared_by_location(tmp_path, candidate):
    prefix = "from pathlib import Path\nroot = Path(__file__).parent.parent\n"
    source = _param(f"root / 'prices.json' if VALUE == 1 else {candidate}", prefix=prefix)
    if candidate == "root / 'prices.json'":
        assert _review(tmp_path, source) == ([], {"testes_base": 1, "testes": 0})
    else:
        _changed_case(tmp_path, source)


def test_ordinary_frozen_records_and_paths_do_not_need_custom_display(tmp_path):
    prefix = _RECORD + ("    def __repr__(self):\n        raise RuntimeError('display not permitted')\n"
                        "    def __str__(self):\n        raise RuntimeError('display not permitted')\n")
    source = _param("Entry(PurePath('shop'), (1, 2))", prefix=prefix, body="assert data.prices == (1, 2)")
    assert _review(tmp_path, source, kind=patch_kind.SAME) == ([], {"testes_base": 0, "testes": 0})


_OPAQUE = (
    "touches = []\nclass Custom:\n"
    "    def __repr__(self):\n        touches.append('format')\n        return 'private_sample'\n"
    "    def __getattribute__(self, name):\n        touches.append(name)\n        return object.__getattribute__(self, name)\n")


@pytest.mark.parametrize("declarations, expression, body", [
    (_OPAQUE, "Custom()", "assert touches == []"),
    ("row = []\nrow.append(row)\n", "row", "assert data[0] is data"),
    ("", "b'x' * 100000", "assert len(data) == 100000"),
])
def test_opaque_cyclic_and_excessive_parameters_cannot_certify_equivalence(tmp_path, declarations, expression, body):
    source = _param(expression, prefix=declarations, body=body)
    reasons, codes = _review(tmp_path, source, kind=patch_kind.SAME)
    assert codes == {"testes_base": 0, "testes": _UNPROVEN}
    assert len(reasons) == 1 and "parâmetros" in reasons[0] and "sem GREEN" in reasons[0]
    assert "private_sample" not in reasons[0]


@pytest.mark.parametrize("mode", ["existing", "new-tests-only", "missing-import"])
def test_opaque_parameters_do_not_restrict_runs_without_comparable_inputs(tmp_path, mode):
    source = _param("Custom()", prefix=_OPAQUE, body="assert touches == []")
    if mode == "existing":
        result = _review(tmp_path, tests=("tests/test_existing.py",), existing={"tests/test_existing.py": source})
    elif mode == "new-tests-only":
        result = _review(tmp_path, source, change="", kind=patch_kind.TESTS)
    else:
        result = _review(tmp_path, "from discount import rate\n" + source, change=_MODULE)
    expected = {"testes_base": 2} if mode == "missing-import" else {}
    assert result == ([], {**expected, "testes": 0})


def test_a_missing_module_cannot_hide_another_files_changed_parameters(tmp_path):
    files = {_NEW: _IMPORT, "tests/test_other.py": _param("VALUE", body="assert data == 2")}
    reasons, codes = _review(tmp_path, files, change=_MODULE)
    assert codes == {"testes_base": 2, "testes": _UNPROVEN}
    assert len(reasons) == 1 and "casos" in reasons[0]


def test_an_empty_digest_is_not_proof_of_a_collection_error(tmp_path, monkeypatch):
    from anaconda_harness import sandbox_git
    original = sandbox_git._execute_isolated
    observed = []

    def zeroed(command, cwd, *args):
        result = original(command, cwd, *args)
        if not observed:
            path, = cwd.glob(".anaconda-cases-*")
            assert path.stat().st_size == 32
            path.write_bytes(bytes(32))
        observed.append(result.code)
        return result

    monkeypatch.setattr(sandbox_git, "_execute_isolated", zeroed)
    reasons, codes = _review(tmp_path, _RED)
    assert codes == {"testes_base": _UNPROVEN} and len(observed) == 1
    assert len(reasons) == 1 and "RED" in reasons[0]


def test_stable_fixture_label_cannot_hide_a_parameter_change(tmp_path):
    source = ("import pytest\nfrom calc import VALUE\n"
              "@pytest.fixture(params=[VALUE], ids=['fixed'])\ndef amount(request):\n    return request.param\n"
              "def test_amount(amount):\n    assert amount == 2\n")
    _changed_case(tmp_path, source)


@pytest.mark.parametrize("language, text", [
    ("pt", "não foi possível comprovar os parâmetros dos testes novos (sem GREEN)"),
    ("en", "the new test parameters could not be verified (no GREEN)"),
])
def test_inconclusive_case_message_uses_the_interface_language(language, text):
    from anaconda_harness import i18n
    with i18n.using(language):
        assert i18n.tr("não foi possível comprovar os parâmetros dos testes novos (sem GREEN)") == text


def test_collection_hooks_can_change_an_otherwise_constant_input(tmp_path):
    hooks = ("from calc import VALUE\ndef pytest_collection_modifyitems(items):\n"
             "    for item in items:\n        item.callspec.params['data'] = VALUE\n")
    _changed_case(tmp_path, _param("9", body="assert data == 2"), existing={"tests/conftest.py": hooks})


def test_parameter_identity_is_captured_before_the_test_consumes_mutable_data(tmp_path):
    _changed_case(tmp_path, _param("[VALUE]", body="assert data.pop() == 2"))


@pytest.mark.parametrize("selector, expected", [("test_value", 0), ("test_missing", _UNPROVEN)])
def test_a_selector_and_the_whole_new_file_require_both_but_run_each_case_once(tmp_path, selector, expected):
    source = _RED + _OK + (
        "\ncounts = {}\ndef setup_function(function):\n"
        "    counts[function.__name__] = counts.get(function.__name__, 0) + 1\n"
        "    assert counts[function.__name__] == 1\n")
    reasons, codes = _review(tmp_path, source, tests=("./" + _NEW + "::" + selector,))
    assert codes == {"testes_base": 1, "testes": expected}
    if expected:
        assert len(reasons) == 1 and "sem GREEN" in reasons[0]
    else:
        assert reasons == []


def test_a_mapping_parameter_keeps_the_order_observable_by_the_test(tmp_path):
    row = "{'first': 1, 'last': 2} if VALUE == 1 else {'last': 2, 'first': 1}"
    _changed_case(tmp_path, _param(row, body="assert next(iter(data)) == 'last'"))


def test_failed_cases_with_opaque_inputs_do_not_certify_the_same_repair(tmp_path):
    source = _param("Custom()", prefix=_OPAQUE, body="assert VALUE == 3")
    reasons, codes = _review(tmp_path, source)
    assert codes == {"testes_base": 1, "testes": _UNPROVEN}
    assert len(reasons) == 1 and "parâmetros" in reasons[0] and "sem GREEN" in reasons[0]


def test_undeclared_dataclass_attributes_cannot_change_the_failing_input(tmp_path):
    record = ("from dataclasses import dataclass\n@dataclass\nclass Order:\n    public: int\n"
              "row = Order(3)\nrow.runtime_value = VALUE\n")
    source = _param("row", prefix=record, body="assert data.runtime_value == 2")
    reasons, codes = _review(tmp_path, source)
    assert codes == {"testes_base": 1, "testes": _UNPROVEN}
    assert len(reasons) == 1 and "sem GREEN" in reasons[0]


@pytest.mark.parametrize("options", ["", "slots=True", "frozen=True", "frozen=True, slots=True"])
def test_normal_dataclass_fields_remain_comparable_without_invoking_repr(tmp_path, options):
    record = (f"from dataclasses import dataclass\n@dataclass({options})\nclass Order:\n    public: int\n"
              "    def __repr__(self):\n        raise AssertionError('no repr')\n")
    source = _param("Order(2)", prefix=record, body="assert data.public == 2 and VALUE == 2")
    assert _review(tmp_path, source) == ([], {"testes_base": 1, "testes": 0})

@pytest.mark.parametrize("value", ["[]", "{'n': 3}", "{1, 2}"])
def test_independent_and_shared_mutable_inputs_are_different_cases(tmp_path, value):
    prefix = f"row = {value}\n"
    expression = f"[row, row] if VALUE == 1 else [row, {value}]"
    _changed_case(tmp_path, _param(expression, prefix=prefix, body="assert data[0] is not data[1]"))


def test_preserving_the_same_mutable_alias_is_a_valid_correction(tmp_path):
    source = _param("[row, row]", prefix="row = [1]\n", body="assert data[0] is data[1] and VALUE == 2")
    assert _review(tmp_path, source) == ([], {"testes_base": 1, "testes": 0})


def test_runtime_state_of_an_enum_must_not_mask_a_change_in_input(tmp_path):
    prefix = "from enum import Enum\nclass Currency(Enum):\n    EUR = 1\nCurrency.EUR.rate = VALUE\n"
    source = _param("Currency.EUR", prefix=prefix, body="assert data.rate == 2")
    reasons, codes = _review(tmp_path, source)
    assert codes == {"testes_base": 1, "testes": _UNPROVEN}
    assert len(reasons) == 1 and "sem GREEN" in reasons[0]


def test_changed_identity_of_a_mutable_record_is_visible_to_the_test(tmp_path):
    prefix = "from dataclasses import dataclass\n@dataclass\nclass Purchase:\n    price: int\nrow = Purchase(2)\n"
    source = _param("[row, row] if VALUE == 1 else [row, Purchase(2)]", prefix=prefix,
                    body="assert data[0] is not data[1]")
    _changed_case(tmp_path, source)
