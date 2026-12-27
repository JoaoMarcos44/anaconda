"""RSI proof must compare the parent test and each unittest subtest."""
import json
import sys
from types import SimpleNamespace

import pytest

from anaconda_harness import rsi, sandbox_git


TEST_FILE = "tests/test_amounts.py"
TARGETS = (TEST_FILE,)
COMMAND = (sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *TARGETS)
BASE_ROWS = [("entry", 1), ("total", 2)]
SOURCE = """\
import json
from pathlib import Path
import unittest

scenario = json.loads(Path('scenario.json').read_text(encoding='utf-8'))

class TestAmounts(unittest.TestCase):
    def test_amounts(self):
        visited = []
        for label, number in scenario['rows']:
            with self.subTest(msg=label, amount=number):
                visited.append([label, number])
                self.assertIn(number, (1, 2, 3))
                if scenario['fail_in_subtest']:
                    self.assertTrue(scenario['fixed'])
        Path('visited.json').write_text(json.dumps(visited), encoding='utf-8')
        if not scenario['fail_in_subtest']:
            self.assertTrue(scenario['fixed'])

if scenario['rename_parent']:
    TestAmounts.test_renamed = TestAmounts.test_amounts
    del TestAmounts.test_amounts
"""


def _run(folder, *, rows, fixed, rename_parent=False, fail_in_subtest=False, source=SOURCE):
    (folder / "tests").mkdir()
    (folder / TEST_FILE).write_text(source, encoding="utf-8")
    scenario = {"rows": rows, "fixed": fixed, "rename_parent": rename_parent,
                "fail_in_subtest": fail_in_subtest}
    (folder / "scenario.json").write_text(json.dumps(scenario), encoding="utf-8")
    return sandbox_git.execute_reviewed(list(COMMAND), folder, 60, must_pass=TARGETS,
                                        case_files=TARGETS, require_red=not fixed)


@pytest.fixture(scope="module")
def red_receipt(tmp_path_factory):
    result = _run(tmp_path_factory.mktemp("unittest-subtest-red"), rows=BASE_ROWS, fixed=False)
    assert result.timed_out is False and result.code == 1, result.output
    assert rsi._test_receipts(result, 1, TARGETS)
    return result


def _decision(monkeypatch, red, green):
    calls = []

    def test_patch(_ctx, _diff, command, **proof):
        calls.append((tuple(command), proof))
        return [], red if proof.get("require_red") else green

    monkeypatch.setattr(rsi, "_test_patch", test_patch)
    monkeypatch.setattr(rsi, "_check_manifest", lambda _ctx: None)
    context = SimpleNamespace(require_red_green=True, command_suite=COMMAND)
    reasons = rsi._test_candidate(context, "", TARGETS)
    assert calls == [
        (COMMAND, {"require_red": True, "must_pass": TARGETS, "case_files": TARGETS}),
        (COMMAND, {"must_pass": TARGETS, "case_files": TARGETS}),
    ]
    return reasons


@pytest.mark.parametrize("rows, rename_parent, equivalent", [
    pytest.param(BASE_ROWS, False, True, id="same-subtests"),
    pytest.param(list(reversed(BASE_ROWS)), False, True, id="reordered-subtests"),
    pytest.param(BASE_ROWS[:1], False, False, id="one-subtest-omitted"),
    pytest.param([], False, False, id="empty-loop"),
    pytest.param([*BASE_ROWS, BASE_ROWS[0]], False, False, id="repeated-extra-subtest"),
    pytest.param([("entry", 1), ("total", 3)], False, False, id="changed-value-same-count"),
    pytest.param([("entry", True), ("total", 2)], False, False, id="changed-type-same-count"),
    pytest.param([("entry", 1), ("other", 2)], False, False, id="changed-message-same-count"),
    pytest.param(BASE_ROWS, True, False, id="changed-parent-test"),
])
def test_rsi_compares_parent_and_subtest_identity(tmp_path, monkeypatch, red_receipt,
                                                   rows, rename_parent, equivalent):
    green = _run(tmp_path, rows=rows, fixed=True, rename_parent=rename_parent)
    assert green.timed_out is False and green.code == 0, green.output
    assert rsi._test_receipts(green, 0, TARGETS)
    assert _decision(monkeypatch, red_receipt, green) == ([] if equivalent else [rsi.TEST_CASES_CHANGED])
    assert (red_receipt.cases == green.cases) is equivalent


def test_a_failed_subtest_and_its_matching_pass_prove_red_green(tmp_path, monkeypatch):
    base = tmp_path / "base"
    candidate = tmp_path / "candidate"
    base.mkdir()
    candidate.mkdir()
    rows = [("entry", 1)]
    red = _run(base, rows=rows, fixed=False, fail_in_subtest=True)
    green = _run(candidate, rows=rows, fixed=True, fail_in_subtest=True)
    assert (red.code, red.timed_out, green.code, green.timed_out) == (1, False, 0, False), (red.output, green.output)
    assert rsi._test_receipts(red, 1, TARGETS)
    assert rsi._test_receipts(green, 0, TARGETS)
    assert red.cases == green.cases
    assert _decision(monkeypatch, red, green) == []


@pytest.mark.parametrize("changed", [False, True])
def test_unlabelled_subtests_still_compare_their_parameters(tmp_path, monkeypatch, changed):
    source = SOURCE.replace("msg=label, ", "")
    red = _run(tmp_path, rows=BASE_ROWS, fixed=False, source=source)
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    rows = [("entry", 1), ("total", 3)] if changed else BASE_ROWS
    green = _run(candidate, rows=rows, fixed=True, source=source)
    assert red.code == 1 and green.code == 0, (red.output, green.output)
    assert rsi._test_receipts(red, 1, TARGETS) and rsi._test_receipts(green, 0, TARGETS)
    assert _decision(monkeypatch, red, green) == ([rsi.TEST_CASES_CHANGED] if changed else [])


def test_distinct_subtests_all_run_after_a_failure(tmp_path, monkeypatch):
    red = _run(tmp_path, rows=BASE_ROWS, fixed=False, fail_in_subtest=True)
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    green = _run(candidate, rows=BASE_ROWS, fixed=True, fail_in_subtest=True)
    assert (red.code, green.code) == (1, 0), (red.output, green.output)
    assert "AttributeError" not in red.output and "AssertionError" in red.output, red.output
    for folder in (tmp_path, candidate):
        assert (folder / "visited.json").is_file(), (red.output, green.output)
        assert json.loads((folder / "visited.json").read_text(encoding="utf-8")) == [["entry", 1], ["total", 2]]
    assert rsi._test_receipts(red, 1, TARGETS) and rsi._test_receipts(green, 0, TARGETS)
    assert _decision(monkeypatch, red, green) == []
    assert red.cases == green.cases


@pytest.mark.parametrize("action", [
    "self.skipTest('not executed')",
    "pytest.skip('not executed')",
    "pytest.xfail('expected error')",
    "raise SystemExit(1)",
    "pytest.exit('interrupted', returncode=1)",
], ids=["skip-test", "skip", "xfail", "system-exit", "pytest-exit"])
def test_control_exceptions_inside_a_subtest_never_count_as_regression_evidence(tmp_path, action):
    source = "import pytest\n" + SOURCE.replace("self.assertIn(number, (1, 2, 3))", action)
    red = _run(tmp_path, rows=BASE_ROWS, fixed=False, source=source)
    assert not red.timed_out
    assert red.code == sandbox_git.UNPROVEN_CODE, red.output
    assert not rsi._test_receipts(red, 1, TARGETS)


def test_uncomparable_subtest_parameters_do_not_generate_red_evidence(tmp_path):
    source = SOURCE.replace("amount=number", "amount=object()")
    red = _run(tmp_path, rows=BASE_ROWS, fixed=False, source=source)
    assert not red.timed_out and red.code == sandbox_git.UNPROVEN_CODE, red.output
    assert not rsi._test_receipts(red, 1, TARGETS)
