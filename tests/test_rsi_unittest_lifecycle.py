"""Only failures in executed unittest methods can establish RSI RED."""
import sys

import pytest

from anaconda_harness import sandbox_git
from tests.test_pytest_required_red import run


SYNC_SOURCE = """\
import unittest
from pathlib import Path
from proof_state import FIXED, MODE


class TestLifecycle(unittest.TestCase):
    def setUp(self):
        if MODE in ('cleanup', 'method-and-cleanup', 'cleanup-subtest'):
            self.addCleanup(self.cleanup_resource)
        if MODE == 'setup':
            self.assertTrue(FIXED, 'setup failed')
        if MODE == 'setup-subtest':
            with self.subTest(stage='prepare'):
                self.assertTrue(FIXED, 'setup subtest failed')
        if MODE == 'setup-skip' and not FIXED:
            self.skipTest('setup skipped')

    def tearDown(self):
        if MODE == 'teardown':
            self.assertTrue(FIXED, 'teardown failed')
        if MODE == 'teardown-subtest':
            with self.subTest(stage='release'):
                self.assertTrue(FIXED, 'teardown subtest failed')

    def cleanup_resource(self):
        if MODE == 'cleanup-subtest':
            with self.subTest(stage='cleanup'):
                self.assertTrue(FIXED, 'cleanup subtest failed')
            return
        self.assertTrue(FIXED, 'cleanup failed')

    def test_case(self):
        Path('method-ran').touch()
        if MODE in ('method', 'method-and-cleanup'):
            self.assertTrue(FIXED, 'method failed')
        if MODE == 'subtest':
            with self.subTest(value=1):
                self.assertTrue(FIXED, 'subtest failed')
        if MODE == 'subtest-skip':
            with self.subTest(value=1):
                if not FIXED:
                    self.skipTest('subtest skipped')
            self.assertTrue(FIXED, 'method failed')
"""


ASYNC_SOURCE = """\
import unittest
from pathlib import Path
from proof_state import FIXED, MODE


class TestAsyncLifecycle(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        if MODE == 'async-cleanup':
            self.addAsyncCleanup(self.cleanup_resource)
        if MODE == 'async-setup':
            self.assertTrue(FIXED, 'async setup failed')

    async def asyncTearDown(self):
        if MODE == 'async-teardown':
            self.assertTrue(FIXED, 'async teardown failed')

    async def cleanup_resource(self):
        self.assertTrue(FIXED, 'async cleanup failed')

    async def test_case(self):
        Path('method-ran').touch()
        if MODE == 'async-method':
            self.assertTrue(FIXED, 'async method failed')
"""


@pytest.fixture(scope="module", params=[
    pytest.param(("setup", False, False, False), id="setup"),
    pytest.param(("teardown", False, False, True), id="teardown"),
    pytest.param(("cleanup", False, False, True), id="cleanup"),
    pytest.param(("setup-skip", False, False, False), id="setup-skip"),
    pytest.param(("method-and-cleanup", False, False, True), id="method-and-cleanup"),
    pytest.param(("setup-subtest", False, False, False), id="setup-subtest"),
    pytest.param(("teardown-subtest", False, False, True), id="teardown-subtest"),
    pytest.param(("cleanup-subtest", False, False, True), id="cleanup-subtest"),
    pytest.param(("subtest-skip", False, False, True), id="skipped-subtest-and-method-failure"),
    pytest.param(("method", False, True, True), id="method-failure"),
    pytest.param(("subtest", False, True, True), id="subtest-failure"),
    pytest.param(("async-setup", True, False, False), id="async-setup"),
    pytest.param(("async-teardown", True, False, True), id="async-teardown"),
    pytest.param(("async-cleanup", True, False, True), id="async-cleanup"),
    pytest.param(("async-method", True, True, True), id="async-method-failure"),
])
def lifecycle_results(request, tmp_path_factory):
    mode, asynchronous, proves_red, method_ran = request.param
    root = tmp_path_factory.mktemp("unittest-lifecycle")
    base, candidate = root / "base", root / "candidate"
    base.mkdir()
    candidate.mkdir()
    source = ASYNC_SOURCE if asynchronous else SYNC_SOURCE

    def files(fixed):
        return {
            "test_cases.py": source,
            "proof_state.py": f"FIXED = {fixed!r}\nMODE = {mode!r}\n",
        }

    red = run(base, files(False), targets=("test_cases.py",))
    green = run(candidate, files(True), targets=("test_cases.py",), strict=False)
    return proves_red, method_ran, red, green, base, candidate


def test_lifecycle_red_requires_a_completed_test_failure(lifecycle_results):
    proves_red, _, red, _, _, _ = lifecycle_results
    assert red.code == (1 if proves_red else sandbox_git.UNPROVEN_CODE), red.output


def test_lifecycle_green_completes(lifecycle_results):
    _, _, _, green, _, _ = lifecycle_results
    assert green.code == 0, green.output


def test_lifecycle_receipts_only_match_a_valid_red(lifecycle_results):
    proves_red, _, red, green, _, _ = lifecycle_results
    assert len(green.cases) == 1
    assert type(green.cases[0]) is bytes and len(green.cases[0]) == 32
    if proves_red:
        assert red.cases == green.cases
    else:
        assert red.cases == ()


def test_lifecycle_records_whether_the_method_actually_ran(lifecycle_results):
    _, method_ran, _, _, base, candidate = lifecycle_results
    assert (base / "method-ran").is_file() is method_ran
    assert (candidate / "method-ran").is_file()


@pytest.mark.parametrize("dispatch, strict, ran", [
    ("run-success", False, False),
    ("dispatch-success", False, False),
    ("dispatch-assertion", True, False),
    ("after-method", True, True),
    ("after-run", True, True),
    ("different-method", True, False),
    ("different-dispatch", True, False),
    ("call-twice", False, True),
    ("swallowed-error", False, True),
    ("expected-failure", True, True),
    ("unexpected-success", True, True),
])
def test_unittest_dispatch_cannot_stand_in_for_the_collected_method(tmp_path, dispatch, strict, ran):
    source = f"""\
import unittest
from pathlib import Path
MODE = {dispatch!r}


class TestDispatch(unittest.TestCase):
    def run(self, result=None):
        if MODE == 'run-success':
            result.startTest(self)
            result.addSuccess(self)
            result.stopTest(self)
            return result
        if MODE == 'different-dispatch':
            self._testMethodName = 'other'
        completed = super().run(result)
        if MODE == 'after-run':
            self.fail('failure after successful run')
        return completed

    def _callTestMethod(self, method):
        if MODE == 'dispatch-success':
            return
        if MODE == 'dispatch-assertion':
            self.fail('failure before dispatch')
        if MODE == 'different-method':
            return super()._callTestMethod(self.other)
        if MODE == 'swallowed-error':
            try:
                return super()._callTestMethod(method)
            except AssertionError:
                return
        super()._callTestMethod(method)
        if MODE == 'after-method':
            self.fail('failure after dispatch')
        if MODE == 'call-twice':
            super()._callTestMethod(method)

    def other(self):
        self.fail('helper failed in place of test')

    def test_subject(self):
        Path('method-ran').touch()
        if MODE == 'swallowed-error':
            self.fail('failure not reported by dispatcher')
        if MODE == 'expected-failure':
            self.fail('expected failure')

    if MODE in ('expected-failure', 'unexpected-success'):
        test_subject = unittest.expectedFailure(test_subject)
"""
    outcome = run(tmp_path, {"test_cases.py": source}, strict=strict)
    assert (tmp_path / "method-ran").is_file() is ran
    assert outcome.code == sandbox_git.UNPROVEN_CODE, outcome.output
    assert outcome.cases == ()


def test_custom_dispatch_can_prove_red_and_green_when_it_invokes_the_test(tmp_path):
    source = """\
import unittest
from proof_state import FIXED

class TestCustom(unittest.TestCase):
    def _callTestMethod(self, method):
        self.assertEqual(method.__name__, 'test_actual')
        return super()._callTestMethod(method)

    def test_actual(self):
        self.assertTrue(FIXED)
"""
    def check(folder, fixed):
        folder.mkdir()
        return run(folder, {"test_cases.py": source, "proof_state.py": f"FIXED = {fixed!r}"},
                   targets=("test_cases.py",), strict=not fixed)

    red = check(tmp_path / "base", False)
    green = check(tmp_path / "candidate", True)
    assert red.code == 1 and green.code == 0
    assert len(red.cases) == 1 and len(red.cases[0]) == 32
    assert red.cases == green.cases


@pytest.mark.parametrize("mode,count", [("normal", 1), ("missing", 0), ("twice", 2), ("replaced", 0)])
def test_complete_suite_requires_exactly_one_call_to_the_collected_unittest(tmp_path, mode, count):
    file = tmp_path / "test_methods.py"
    file.write_text(f"""\
import unittest
from pathlib import Path
MODE = {mode!r}

def test_anchor():
    assert True

class TestSuite(unittest.TestCase):
    def _callTestMethod(self, method):
        if MODE == 'missing':
            return
        if MODE == 'replaced':
            return super()._callTestMethod(self.helper)
        super()._callTestMethod(method)
        if MODE == 'twice':
            super()._callTestMethod(method)

    def helper(self):
        Path('helper-ran').touch()

    def test_counted(self):
        with Path('called').open('a', encoding='utf-8') as stream:
            stream.write('x')
""", encoding="utf-8")
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", file.name]
    collected = sandbox_git.execute_reviewed(command, tmp_path, 60, require_complete=True, collect_suite=True)
    assert collected.code == 0 and not collected.timed_out and len(collected.suite.collected) == 2
    assert collected.suite.skipped == frozenset() and not (tmp_path / "called").exists()
    executed = sandbox_git.execute_reviewed(command, tmp_path, 60, require_complete=True)
    assert not executed.timed_out
    actual = tmp_path / "called"
    assert (actual.read_text(encoding="utf-8") if actual.exists() else "") == "x" * count
    assert (tmp_path / "helper-ran").exists() is (mode == "replaced")
    if mode == "normal":
        assert executed.code == 0 and executed.suite == collected.suite
    else:
        assert executed.code == sandbox_git.UNPROVEN_CODE and executed.suite is None
