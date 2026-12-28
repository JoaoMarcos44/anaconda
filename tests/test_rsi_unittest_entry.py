"""Compare unittest subtest labels and parameters as they were on entry."""
import pytest

from anaconda_harness import rsi, sandbox_git
from tests.test_rsi_subtest_identity import TARGETS, _decision, _run


HEADER = """\
import json
from pathlib import Path
import unittest

fixed = json.loads(Path('scenario.json').read_text(encoding='utf-8'))['fixed']

class TestCase(unittest.TestCase):
    def test_entry(self):
"""


def _receipts(tmp_path, source):
    before = tmp_path / "before"
    after = tmp_path / "after"
    before.mkdir()
    after.mkdir()
    red = _run(before, rows=[], fixed=False, source=HEADER + source)
    green = _run(after, rows=[], fixed=True, source=HEADER + source)
    assert (red.code, red.timed_out, green.code, green.timed_out) == (1, False, 0, False), (
        red.output, green.output)
    assert rsi._test_receipts(red, 1, TARGETS)
    assert rsi._test_receipts(green, 0, TARGETS)
    return red, green


@pytest.mark.parametrize("label", [False, True], ids=["parameter", "label"])
@pytest.mark.parametrize("same_entry", [False, True], ids=["different-entry", "same-entry"])
def test_mutations_do_not_change_subtest_entry_identity(tmp_path, monkeypatch, label, same_entry):
    initial = "[1]" if same_entry else "([2] if fixed else [1])"
    final = "([2] if fixed else [3])" if same_entry else "[]"
    argument = "msg=value" if label else "value=value"
    source = (
        f"        value = {initial}\n"
        f"        with self.subTest({argument}):\n"
        f"            value[:] = {final}\n"
        "        assert fixed\n"
    )
    red, green = _receipts(tmp_path, source)
    assert (red.cases == green.cases) is same_entry
    assert _decision(monkeypatch, red, green) == ([] if same_entry else [rsi.TEST_CASES_CHANGED])


def test_nested_subtests_record_each_entry_before_mutation(tmp_path, monkeypatch):
    source = (
        "        outer = [2] if fixed else [1]\n"
        "        inner = [4] if fixed else [3]\n"
        "        with self.subTest(msg=outer, group=outer):\n"
        "            with self.subTest(msg=inner, item=inner):\n"
        "                outer.clear()\n"
        "                inner.clear()\n"
        "        assert fixed\n"
    )
    red, green = _receipts(tmp_path, source)
    assert red.cases != green.cases
    assert _decision(monkeypatch, red, green) == [rsi.TEST_CASES_CHANGED]


def test_unused_subtest_context_does_not_create_an_entry(tmp_path, monkeypatch):
    source = (
        "        unused = [2] if fixed else [1]\n"
        "        self.subTest(msg=unused, item=unused)\n"
        "        with self.subTest(msg='used', item=[1]):\n"
        "            pass\n"
        "        assert fixed\n"
    )
    red, green = _receipts(tmp_path, source)
    assert red.cases == green.cases
    assert _decision(monkeypatch, red, green) == []


def test_failed_subtest_retains_entry_identity(tmp_path, monkeypatch):
    source = (
        "        value = [1]\n"
        "        with self.subTest(value=value):\n"
        "            value[:] = [2] if fixed else [3]\n"
        "            self.assertTrue(fixed)\n"
    )
    red, green = _receipts(tmp_path, source)
    assert red.cases == green.cases
    assert _decision(monkeypatch, red, green) == []


@pytest.mark.parametrize("fixed", [False, True], ids=["red", "green"])
def test_unobserved_unittest_entry_cannot_establish_a_match(tmp_path, fixed):
    source = HEADER.replace("class TestCase", "saved = unittest.TestCase.subTest\n\nclass TestCase") + (
        "        with saved(self, value=[1]):\n"
        "            pass\n"
        "        assert fixed\n"
    )
    result = _run(tmp_path, rows=[], fixed=fixed, source=source)
    assert not result.timed_out
    assert not rsi._test_receipts(result, int(not fixed), TARGETS)
    if not fixed:
        assert result.code == sandbox_git.UNPROVEN_CODE, result.output
