"""Deferred unittest bodies must not count as completed test calls."""
import sys

import pytest

from anaconda_harness import sandbox_git
from tests.test_pytest_required_red import run


HEADER = """\
import functools
import inspect
import unittest
from pathlib import Path
from proof_state import FIXED, CONSUME

"""

ANCHOR = """\

def test_anchor():
    Path('anchor-ran').touch()
    assert FIXED
"""

GENERATOR = """\
class TestDeferred(unittest.TestCase):
    def test_deferred(self):
        Path('deferred-ran').touch()
        assert False
        yield 1
"""

RETURNED_GENERATOR = """\
class TestDeferred(unittest.TestCase):
    def test_deferred(self):
        def values():
            Path('deferred-ran').touch()
            yield 1
        return values()
"""

ASYNC_GENERATOR = """\
class TestDeferred(unittest.IsolatedAsyncioTestCase):
    async def test_deferred(self):
        Path('deferred-ran').touch()
        assert False
        yield 1
"""

RETURNED_ASYNC_GENERATOR = """\
class TestDeferred(unittest.TestCase):
    def test_deferred(self):
        async def values():
            Path('deferred-ran').touch()
            yield 1
        return values()
"""

DECORATED_COROUTINE = """\
def deferred(function):
    @functools.wraps(function)
    def wrapper(*args, **kwargs):
        return function(*args, **kwargs)
    return wrapper


class TestDeferred(unittest.TestCase):
    @deferred
    async def test_deferred(self):
        Path('deferred-ran').touch()
        assert False
"""


def _files(source, fixed, consume=False):
    return {
        "test_cases.py": HEADER + source,
        "proof_state.py": f"FIXED = {fixed!r}\nCONSUME = {consume!r}\n",
    }


@pytest.fixture(scope="module", params=[
    pytest.param(GENERATOR, id="generator-method"),
    pytest.param(RETURNED_GENERATOR, id="returned-generator"),
    pytest.param(ASYNC_GENERATOR, id="async-generator-method"),
    pytest.param(RETURNED_ASYNC_GENERATOR, id="returned-async-generator"),
    pytest.param(DECORATED_COROUTINE, id="sync-decorator-returns-coroutine"),
])
def deferred_results(request, tmp_path_factory):
    root = tmp_path_factory.mktemp("unittest-deferred")
    base, candidate = root / "base", root / "candidate"
    base.mkdir()
    candidate.mkdir()
    source = request.param + ANCHOR
    red = run(base, _files(source, False), targets=("test_cases.py",))
    green = run(candidate, _files(source, True), targets=("test_cases.py",), strict=False)
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "test_cases.py"]
    suite = sandbox_git.execute_reviewed(command, candidate, 60, require_complete=True)
    return red, green, suite, base, candidate


def test_deferred_case_cannot_prove_red(deferred_results):
    red, _, _, _, _ = deferred_results
    assert not red.timed_out and red.code == sandbox_git.UNPROVEN_CODE, red.output
    assert red.cases == ()


def test_deferred_case_cannot_prove_green(deferred_results):
    _, green, _, _, _ = deferred_results
    assert not green.timed_out and green.code == sandbox_git.UNPROVEN_CODE, green.output
    assert green.cases == ()


def test_deferred_case_cannot_complete_a_suite(deferred_results):
    _, _, suite, _, _ = deferred_results
    assert not suite.timed_out and suite.code == sandbox_git.UNPROVEN_CODE, suite.output
    assert suite.suite is None


def test_anchor_ran_but_deferred_body_did_not(deferred_results):
    _, _, _, base, candidate = deferred_results
    for folder in (base, candidate):
        assert (folder / "anchor-ran").is_file()
        assert not (folder / "deferred-ran").exists()


SYNC_CONTROL = """\
class TestControl(unittest.TestCase):
    def test_subject(self):
        Path('body-ran').touch()
        if CONSUME:
            def values():
                Path('generator-ran').touch()
                yield 1
            self.assertEqual(list(values()), [1])
        self.assertTrue(FIXED)
"""

ASYNC_CONTROL = """\
class TestControl(unittest.IsolatedAsyncioTestCase):
    async def test_subject(self):
        Path('body-ran').touch()
        if CONSUME:
            async def values():
                Path('generator-ran').touch()
                yield 1
            self.assertEqual([value async for value in values()], [1])
        self.assertTrue(FIXED)
"""

SYNC_DISPATCH = """\
class TestControl(unittest.TestCase):
    def _callTestMethod(self, method):
        self.assertTrue(inspect.ismethod(method))
        self.assertIs(method.__self__, self)
        self.assertEqual(tuple(inspect.signature(method).parameters), ())
        self.assertFalse(inspect.iscoroutinefunction(method))
        return super()._callTestMethod(method)

    def test_subject(self):
        Path('body-ran').touch()
        self.assertTrue(FIXED)
"""

ASYNC_DISPATCH = """\
class TestControl(unittest.IsolatedAsyncioTestCase):
    def _callTestMethod(self, method):
        self.assertTrue(inspect.ismethod(method))
        self.assertIs(method.__self__, self)
        self.assertEqual(tuple(inspect.signature(method).parameters), ())
        self.assertTrue(inspect.iscoroutinefunction(method))
        return super()._callTestMethod(method)

    async def test_subject(self):
        Path('body-ran').touch()
        self.assertTrue(FIXED)
"""


@pytest.fixture(scope="module", params=[
    pytest.param((SYNC_CONTROL, False), id="sync-method"),
    pytest.param((SYNC_CONTROL, True), id="sync-consumes-generator"),
    pytest.param((ASYNC_CONTROL, False), id="async-method"),
    pytest.param((ASYNC_CONTROL, True), id="async-consumes-generator"),
    pytest.param((SYNC_DISPATCH, False), id="sync-bound-dispatch"),
    pytest.param((ASYNC_DISPATCH, False), id="async-bound-dispatch"),
])
def control_results(request, tmp_path_factory):
    source, consume = request.param
    root = tmp_path_factory.mktemp("unittest-deferred-control")
    base, candidate = root / "base", root / "candidate"
    base.mkdir()
    candidate.mkdir()
    red = run(base, _files(source, False, consume), targets=("test_cases.py",))
    green = run(candidate, _files(source, True, consume), targets=("test_cases.py",), strict=False)
    return red, green, base, candidate, consume


def test_completed_method_proves_red_and_green(control_results):
    red, green, _, _, _ = control_results
    assert red.code == 1, red.output
    assert green.code == 0, green.output
    assert len(red.cases) == 1 and type(red.cases[0]) is bytes and len(red.cases[0]) == 32
    assert red.cases == green.cases


def test_completed_method_and_consumed_generator_actually_run(control_results):
    _, _, base, candidate, consume = control_results
    for folder in (base, candidate):
        assert (folder / "body-ran").is_file()
        assert (folder / "generator-ran").is_file() is consume
