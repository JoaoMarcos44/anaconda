"""Nested unittest subtests retain their entry identities when an inner assertion fails."""
import json

import pytest

from anaconda_harness import rsi
from tests.test_rsi_subtest_identity import TARGETS, _decision, _run


FIRST = ("first batch", "north", 1, True)
SECOND = ("second batch", "south", 2, True)
BASE_ROWS = [FIRST, SECOND]
SOURCE = """\
import json
import unittest
from contextlib import nullcontext
from pathlib import Path

scenario = json.loads(Path('scenario.json').read_text(encoding='utf-8'))

class TestNested(unittest.TestCase):
    def test_nested(self):
        visited = []
        for label, group, value, has_outer in scenario['rows']:
            outer = self.subTest(msg=label, group=group) if has_outer else nullcontext()
            with outer:
                if has_outer:
                    visited.append(['outer', label, group])
                # The omitted outer's inherited group stays on the inner subtest.
                params = {'value': value}
                if not has_outer:
                    params['group'] = group
                with self.subTest(msg='case', **params):
                    visited.append(['inner', group, value])
                    if value == 2:
                        visited.append(['assertion', scenario['fixed']])
                        self.assertTrue(scenario['fixed'], 'inner assertion')
        Path('visited.json').write_text(json.dumps(visited), encoding='utf-8')
"""


def _expected_visits(rows, fixed):
    visited = []
    for label, group, value, has_outer in rows:
        if has_outer:
            visited.append(["outer", label, group])
        visited.append(["inner", group, value])
        if value == 2:
            visited.append(["assertion", fixed])
    return visited


@pytest.fixture(scope="module")
def nested_red(tmp_path_factory):
    folder = tmp_path_factory.mktemp("nested-unittest-red")
    result = _run(folder, rows=BASE_ROWS, fixed=False, source=SOURCE)
    assert not result.timed_out and result.code == 1, result.output
    assert rsi._test_receipts(result, 1, TARGETS)
    assert json.loads((folder / "visited.json").read_text(encoding="utf-8")) == _expected_visits(
        BASE_ROWS, False,
    )
    return result


@pytest.mark.parametrize("rows,equivalent", [
    pytest.param(BASE_ROWS, True, id="same-entry-order"),
    pytest.param(list(reversed(BASE_ROWS)), True, id="reordered-entries"),
    pytest.param([FIRST, ("second batch", "south", 2, False)], False,
                 id="removed-outer-with-same-inherited-parameters"),
    pytest.param([FIRST, ("different label", "south", 2, True)], False,
                 id="changed-outer-label-with-same-inherited-parameters"),
    pytest.param([FIRST, ("second batch", "west", 2, True)], False,
                 id="changed-outer-parameter"),
    pytest.param([*BASE_ROWS, SECOND], False, id="duplicated-subtest"),
])
def test_nested_red_and_green_compare_every_entered_subtest(tmp_path, monkeypatch, nested_red, rows, equivalent):
    green = _run(tmp_path, rows=rows, fixed=True, source=SOURCE)
    assert not green.timed_out and green.code == 0, green.output
    assert rsi._test_receipts(green, 0, TARGETS)
    assert json.loads((tmp_path / "visited.json").read_text(encoding="utf-8")) == _expected_visits(rows, True)
    assert (nested_red.cases == green.cases) is equivalent
    assert _decision(monkeypatch, nested_red, green) == ([] if equivalent else [rsi.TEST_CASES_CHANGED])


DEEP_SOURCE = """\
import json
from pathlib import Path
import unittest

scenario = json.loads(Path('scenario.json').read_text(encoding='utf-8'))

class TestNested(unittest.TestCase):
    def test_nested(self):
        visits = []
        with self.subTest(msg='outer'):
            with self.subTest(msg=scenario['rows'][0]):
                for value in (1, 2):
                    with self.subTest(value=value):
                        visits.append(value)
                        self.assertTrue(scenario['fixed'])
        Path('visited.json').write_text(json.dumps(visits), encoding='utf-8')
"""


@pytest.mark.parametrize("label", ["group", "replacement"])
def test_several_failing_children_record_each_enclosing_block_once(tmp_path, label):
    base, candidate = tmp_path / "base", tmp_path / "candidate"
    base.mkdir()
    candidate.mkdir()
    red = _run(base, rows=["group"], fixed=False, source=DEEP_SOURCE)
    green = _run(candidate, rows=[label], fixed=True, source=DEEP_SOURCE)
    assert not red.timed_out and not green.timed_out
    assert (red.code, green.code) == (1, 0), (red.output, green.output)
    for folder in (base, candidate):
        assert json.loads((folder / "visited.json").read_text(encoding="utf-8")) == [1, 2]
    assert rsi._test_receipts(red, 1, TARGETS) and rsi._test_receipts(green, 0, TARGETS)
    assert (red.cases == green.cases) is (label == "group")


def test_a_suppressed_enclosing_label_must_still_be_comparable(tmp_path):
    from anaconda_harness import sandbox_git

    source = DEEP_SOURCE.replace("msg='outer'", "msg=object()")
    red = _run(tmp_path, rows=["group"], fixed=False, source=source)
    assert json.loads((tmp_path / "visited.json").read_text(encoding="utf-8")) == [1, 2]
    assert not red.timed_out and red.code == sandbox_git.UNPROVEN_CODE, red.output
    assert not rsi._test_receipts(red, 1, TARGETS)


@pytest.mark.parametrize("skipped", [1, 2], ids=["skip-then-fail", "fail-then-skip"])
def test_a_skipped_sibling_prevents_nested_red_evidence(tmp_path, skipped):
    from anaconda_harness import sandbox_git

    source = DEEP_SOURCE.replace(
        "self.assertTrue(scenario['fixed'])",
        f"if value == {skipped}: self.skipTest('incomplete')\n                        self.fail('child failed')",
    )
    red = _run(tmp_path, rows=["group"], fixed=False, source=source)
    assert not red.timed_out and red.code == sandbox_git.UNPROVEN_CODE, red.output
    assert json.loads((tmp_path / "visited.json").read_text(encoding="utf-8")) == [1, 2]
    assert red.cases == () and not rsi._test_receipts(red, 1, TARGETS)
