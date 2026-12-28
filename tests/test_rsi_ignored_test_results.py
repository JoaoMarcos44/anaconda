"""Ignored test return values cannot establish completed RSI evidence."""
import sys

import pytest

from anaconda_harness import sandbox_git
from tests.test_pytest_required_red import run


HEADER = """\
import unittest
from pathlib import Path
from proof_state import FIXED


def test_anchor():
    Path('anchor-ran').touch()
    assert FIXED

"""


def _source(kind, value):
    body = (
        "        Path('ignored-ran').touch()\n"
        "        answer, expected = 1, 2\n"
        f"        return {value}\n"
    )
    if kind == "pytest":
        return HEADER + "def test_ignored():\n" + "\n".join(
            line[4:] for line in body.splitlines()) + "\n"
    base = "IsolatedAsyncioTestCase" if kind == "async" else "TestCase"
    asynchronous = "async " if kind == "async" else ""
    return HEADER + f"class TestIgnored(unittest.{base}):\n    {asynchronous}def test_ignored(self):\n" + body


def _files(source, fixed, warning_filter):
    options = {
        "default": "",
        "ini": "filterwarnings = ignore\n",
        "addopts": "addopts = -o filterwarnings=ignore\n",
    }
    return {
        "test_cases.py": source,
        "proof_state.py": f"FIXED = {fixed!r}\n",
        "pytest.ini": "[pytest]\n" + options[warning_filter],
    }


def _full_suite(folder):
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "test_cases.py"]
    return sandbox_git.execute_reviewed(command, folder, 60, require_complete=True)


def _observed(folder, *names):
    return tuple((folder / name).is_file() for name in names)


@pytest.fixture(scope="module", params=[
    pytest.param(("pytest", "answer == expected", "ini"), id="pytest-false-with-ini-filter"),
    pytest.param(("pytest", "'ignored'", "default"), id="pytest-other-value"),
    pytest.param(("unittest", "answer == expected", "addopts"), id="unittest-false-with-addopts-filter"),
    pytest.param(("unittest", "42", "default"), id="unittest-other-value"),
    pytest.param(("async", "answer == expected", "ini"), id="async-false-with-ini-filter"),
    pytest.param(("async", "42", "default"), id="async-other-value"),
])
def ignored_results(request, tmp_path_factory):
    kind, value, warning_filter = request.param
    source = _source(kind, value)
    root = tmp_path_factory.mktemp("ignored-test-result")
    base, candidate = root / "base", root / "candidate"
    base.mkdir()
    candidate.mkdir()

    red = run(base, _files(source, False, warning_filter), targets=("test_cases.py",))
    red_observed = _observed(base, "anchor-ran", "ignored-ran")
    green = run(candidate, _files(source, True, warning_filter), targets=("test_cases.py",), strict=False)
    green_observed = _observed(candidate, "anchor-ran", "ignored-ran")
    suite = _full_suite(candidate)
    return red, green, suite, red_observed, green_observed


def test_ignored_result_cannot_prove_red(ignored_results):
    red, _, _, _, _ = ignored_results
    assert not red.timed_out and red.code == sandbox_git.UNPROVEN_CODE, red.output
    assert red.cases == ()


def test_ignored_result_cannot_prove_green(ignored_results):
    _, green, _, _, _ = ignored_results
    assert not green.timed_out and green.code == sandbox_git.UNPROVEN_CODE, green.output
    assert green.cases == ()


def test_ignored_result_cannot_complete_a_suite(ignored_results):
    _, _, suite, _, _ = ignored_results
    assert not suite.timed_out and suite.code == sandbox_git.UNPROVEN_CODE, suite.output
    assert suite.suite is None


def test_anchor_and_ignored_result_both_ran(ignored_results):
    _, _, _, red_observed, green_observed = ignored_results
    assert red_observed == (True, True)
    assert green_observed == (True, True)


CONTROLS = HEADER + """\
def test_pytest_assert():
    Path('pytest-assert').touch()
    assert 1 == 1


def test_pytest_none():
    Path('pytest-none').touch()
    return None


class TestControls(unittest.TestCase):
    def test_assert(self):
        Path('unittest-assert').touch()
        self.assertEqual(1, 1)

    def test_none(self):
        Path('unittest-none').touch()
        return None


class TestAsyncControls(unittest.IsolatedAsyncioTestCase):
    async def test_assert(self):
        Path('async-assert').touch()
        self.assertEqual(1, 1)

    async def test_none(self):
        Path('async-none').touch()
        return None
"""


@pytest.fixture(scope="module")
def control_results(tmp_path_factory):
    root = tmp_path_factory.mktemp("ignored-test-control")
    base, candidate = root / "base", root / "candidate"
    base.mkdir()
    candidate.mkdir()
    markers = ("anchor-ran", "pytest-assert", "pytest-none", "unittest-assert", "unittest-none",
               "async-assert", "async-none")
    red = run(base, _files(CONTROLS, False, "ini"), targets=("test_cases.py",))
    red_observed = _observed(base, *markers)
    green = run(candidate, _files(CONTROLS, True, "ini"), targets=("test_cases.py",), strict=False)
    green_observed = _observed(candidate, *markers)
    suite = _full_suite(candidate)
    return red, green, suite, red_observed, green_observed


def test_real_assertions_and_none_returns_prove_red_and_green(control_results):
    red, green, _, _, _ = control_results
    assert red.code == 1, red.output
    assert green.code == 0, green.output
    assert len(red.cases) == 1 and type(red.cases[0]) is bytes and len(red.cases[0]) == 32
    assert red.cases == green.cases


def test_real_assertions_and_none_returns_complete_a_suite(control_results):
    _, _, suite, _, _ = control_results
    assert not suite.timed_out and suite.code == 0, suite.output
    assert suite.suite is not None and len(suite.suite.collected) == 7


def test_real_assertions_and_none_returns_actually_ran(control_results):
    _, _, _, red_observed, green_observed = control_results
    assert red_observed == (True,) * 7
    assert green_observed == (True,) * 7
