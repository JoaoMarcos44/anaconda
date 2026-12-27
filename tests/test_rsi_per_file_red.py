"""Each new pytest file must contain a real baseline regression."""
import sys

import pytest

from anaconda_harness import rsi, sandbox_git
from tests.test_rsi import BASE, SUITE_OK, diff_level, environment
from tests.test_rsi_automatic_test_proof import _record_runs, _run_cycle
from tests.test_rsi_red_green import NEW_TEST, SECOND_TEST, addition


def _add_file(path, source):
    lines = source.splitlines()
    return (f"diff --git a/{path} b/{path}\nnew file mode 100644\n--- /dev/null\n+++ b/{path}\n"
            f"@@ -0,0 +1,{len(lines)} @@\n" + "".join(f"+{line}\n" for line in lines))


def _regression(path, kind, *, extra=False):
    if kind == "plain" and not extra:
        return addition(path, "test_regression")

    source = "import json\nfrom pathlib import Path\n"
    level = "json.loads(Path('nivel.json').read_text(encoding='utf-8'))['completos']"
    if kind == "plain":
        source += f"def test_regression():\n    assert {level} == 6\n"
    elif kind == "parameter":
        source += (
            "import pytest\n"
            "@pytest.mark.parametrize('expected', [5, 6], ids=['passes', 'fails'])\n"
            f"def test_regression(expected):\n    assert {level} >= expected\n"
        )
    else:
        source += (
            "import unittest\n"
            "class TestRegression(unittest.TestCase):\n"
            "    def test_regression(self):\n"
            f"        level = {level}\n"
            "        for expected in (5, 6):\n"
            "            with self.subTest(expected=expected):\n"
            "                self.assertGreaterEqual(level, expected)\n"
        )
    if extra:
        source += "\ndef test_extra_already_passing():\n    assert True\n"
    return _add_file(path, source)


def _already_green(path):
    return addition(path, "test_already_green").replace(" == 6", " >= 5")


def _receipts_by_file(calls, phase, expected_code):
    receipts = {}
    for call in calls:
        if call[0] != phase:
            continue
        targets, result = call[2]["case_files"], call[4]
        assert set(targets) <= set(call[2]["must_pass"])
        assert result.code == expected_code and not result.timed_out, result.output
        assert len(targets) == len(result.cases)
        for path, receipt in zip(targets, result.cases):
            assert type(receipt) is bytes and len(receipt) == 32
            if path in receipts:
                assert receipts[path] == receipt
            receipts[path] = receipt
    return receipts


@pytest.mark.parametrize("red_first", [True, False], ids=["regression-first", "green-first"])
@pytest.mark.parametrize("options,kind", [
    pytest.param({}, "plain", id="automatic-plain"),
    pytest.param({}, "parameter", id="automatic-parameter"),
    pytest.param({}, "subtest", id="automatic-subtest"),
    pytest.param({"require_red_green": True}, "plain", id="explicit-plain"),
])
def test_an_already_green_new_file_cannot_ride_alongside_a_regression(
        environment, monkeypatch, red_first, options, kind):
    red = _regression(NEW_TEST, kind)
    green = _already_green(SECOND_TEST)
    additions = red + green if red_first else green + red
    calls = _record_runs(monkeypatch)
    cycle, fake = _run_cycle(environment, diff_level(complete=6, recall=0.85) + additions,
                             options, suite=SUITE_OK)

    assert cycle.state == "REJEITADO" and cycle.reasons == (rsi.RED_UNPROVEN,)
    assert cycle.candidate is None and len(fake.evaluations) == 1
    assert calls and all(call[0] == "red" and call[3] == BASE["completos"] for call in calls)
    assert not (environment[0] / NEW_TEST).exists()
    assert not (environment[0] / SECOND_TEST).exists()


@pytest.mark.parametrize("kind,extra", [
    pytest.param("plain", False, id="two-regressions"),
    pytest.param("plain", True, id="passing-sibling-in-same-file"),
    pytest.param("parameter", True, id="passing-parameter-and-sibling"),
    pytest.param("subtest", True, id="passing-subtest-and-sibling"),
])
def test_each_file_with_a_real_regression_can_prove_matching_red_and_green(
        environment, monkeypatch, kind, extra):
    additions = _regression(NEW_TEST, kind, extra=extra) + _regression(SECOND_TEST, "plain")
    calls = _record_runs(monkeypatch)
    cycle, fake = _run_cycle(environment, diff_level(complete=6, recall=0.85) + additions,
                             {}, suite=SUITE_OK)

    assert cycle.state == "VALIDADO" and cycle.reasons == () and cycle.candidate is not None
    assert len(fake.evaluations) == 2
    assert calls[-1][0] == "suite"
    red = _receipts_by_file(calls, "red", 1)
    green = _receipts_by_file(calls, "green", 0)
    assert set(red) == {NEW_TEST, SECOND_TEST} and red == green
    assert all(call[3] == BASE["completos"] for call in calls if call[0] == "red")
    assert all(call[3] == 6 for call in calls if call[0] == "green")
    assert not (environment[0] / NEW_TEST).exists()
    assert not (environment[0] / SECOND_TEST).exists()


@pytest.mark.parametrize("flag", [0, 1, None, "true", True])
def test_per_file_proof_requires_explicit_red_mode_before_launch(tmp_path, monkeypatch, flag):
    def unexpected_launch(*args, **kwargs):
        pytest.fail("an invalid proof request cannot start a process")

    monkeypatch.setattr(sandbox_git, "_execute_isolated", unexpected_launch)
    with pytest.raises(ValueError, match="require_each_red"):
        sandbox_git.execute_reviewed([sys.executable, "-m", "pytest"], tmp_path, 10,
                                     require_each_red=flag)
