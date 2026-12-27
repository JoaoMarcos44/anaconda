"""RSI compares subtest inputs before pytest formats them for display."""
import pytest

from anaconda_harness import rsi, sandbox_git
from tests.test_rsi_subtest_identity import TARGETS, _decision, _run


NATIVE = pytest.mark.skipif(pytest.version_tuple[0] < 9, reason="native subtests require pytest 9")


def _exercise(tmp_path, native, expression, *, fixed, message="'total'"):
    parent = "def test_amount(subtests):\n" if native else (
        "class TestCase(unittest.TestCase):\n    def test_amount(self):\n")
    context = "subtests.test" if native else "self.subTest"
    source = (
        "import json, unittest\nfrom pathlib import Path\n"
        "fixed = json.loads(Path('scenario.json').read_text(encoding='utf-8'))['fixed']\n"
        + parent
        + f"        data = {expression}\n"
        + f"        with {context}(msg={message}, data=data):\n"
        + "            pass\n"
        + "        assert fixed\n"
    )
    return _run(tmp_path, rows=[], fixed=fixed, source=source)


@pytest.mark.parametrize("native", [False, pytest.param(True, marks=NATIVE)], ids=["unittest", "pytest"])
@pytest.mark.parametrize("value", ["object()", "{'more': [object()]}", "'z' * 70_000"])
def test_non_comparable_values_never_prove_a_regression(tmp_path, native, value):
    outcome = _exercise(tmp_path, native, value, fixed=False)
    assert (outcome.code, outcome.timed_out) == (sandbox_git.UNPROVEN_CODE, False), outcome.output
    assert not rsi._test_receipts(outcome, 1, TARGETS)


@pytest.mark.parametrize("native", [False, pytest.param(True, marks=NATIVE)], ids=["unittest", "pytest"])
@pytest.mark.parametrize("changed", [False, True])
def test_long_values_that_look_the_same_in_reports_remain_distinct(tmp_path, monkeypatch, native, changed):
    before, after = tmp_path / "before", tmp_path / "after"
    before.mkdir()
    after.mkdir()
    expression = "'a' * 2048 + ('A' if fixed else 'B') + 'b' * 2048" if changed else "'a' * 4097"
    red = _exercise(before, native, expression, fixed=False)
    green = _exercise(after, native, expression, fixed=True)
    assert (red.code, green.code) == (1, 0), (red.output, green.output)
    assert (red.cases != green.cases) is changed
    assert _decision(monkeypatch, red, green) == ([rsi.TEST_CASES_CHANGED] if changed else [])


def test_unittest_labels_keep_their_type_even_when_str_is_identical(tmp_path):
    red = _exercise(tmp_path, False, "10", fixed=False, message="1")
    after = tmp_path / "after"
    after.mkdir()
    green = _exercise(after, False, "10", fixed=True, message="'1'")
    assert (red.code, green.code) == (1, 0)
    assert red.cases != green.cases


@NATIVE
def test_unused_subtest_contexts_are_not_counted_as_executions(tmp_path):
    body = "def test_rows(subtests):\n    with subtests.test('row', value=2):\n        pass\n"
    unused = body.replace("    with", "    subtests.test('unused', value=object())\n    with")
    red = _run(tmp_path, rows=[], fixed=False, source=unused + "    assert False\n")
    after = tmp_path / "after"
    after.mkdir()
    green = _run(after, rows=[], fixed=True, source=body)
    assert (red.code, green.code) == (1, 0), (red.output, green.output)
    assert red.cases == green.cases and rsi._test_receipts(red, 1, TARGETS)


@pytest.mark.parametrize("native", [False, pytest.param(True, marks=NATIVE)], ids=["unittest", "pytest"])
def test_uncomparable_input_cannot_seal_a_passing_result_either(tmp_path, native):
    outcome = _exercise(tmp_path, native, "object()", fixed=True)
    assert not outcome.timed_out
    assert not rsi._test_receipts(outcome, 0, TARGETS)


@NATIVE
def test_no_evidence_if_a_subtest_report_has_no_observed_inputs(tmp_path):
    # The factory was saved before the test started, outside the measured call.
    source = (
        "import pytest\n"
        "make_subtest = pytest.Subtests.test\n"
        "def test_amount(subtests):\n"
        "    with make_subtest(subtests, 'row', amount=1):\n"
        "        pass\n"
        "    assert False\n"
    )
    result = _run(tmp_path, rows=[], fixed=False, source=source)
    assert (result.code, result.timed_out) == (sandbox_git.UNPROVEN_CODE, False), result.output
    assert not rsi._test_receipts(result, 1, TARGETS)


@NATIVE
def test_nested_cases_and_mutable_inputs_are_observed_at_entry(tmp_path):
    source = (
        "def test_amount(subtests):\n"
        "    data = [1]\n"
        "    with subtests.test('outer', column='price'):\n"
        "        with subtests.test('inner', data=data):\n"
        "            data.clear()\n"
    )
    red = _run(tmp_path, rows=[], fixed=False, source=source + "    assert False\n")
    after = tmp_path / "after"
    after.mkdir()
    green = _run(after, rows=[], fixed=True, source=source.replace("[1]", "[2]"))
    assert (red.code, green.code) == (1, 0), (red.output, green.output)
    assert rsi._test_receipts(red, 1, TARGETS) and rsi._test_receipts(green, 0, TARGETS)
    assert red.cases != green.cases
