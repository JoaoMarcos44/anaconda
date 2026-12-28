"""The local runner must prove that the requested batch finished, even when pytest returns zero."""
import json
from pathlib import Path
import runpy
import subprocess
import sys
from types import SimpleNamespace

import pytest


_RUNNER = Path(__file__).resolve().parents[1] / "tools" / "run_local_tests.py"
_PASS = "def test_ok(): pass\n"
_ABORT = "import pytest\npytest.exit('interrupted', returncode=0)\n"
_RESET = "def pytest_sessionfinish(session): session.exitstatus = 0\n"


@pytest.fixture
def batch(tmp_path, monkeypatch):
    # The child runs real pytest against an independent synthetic checkout. Linux child
    # supervision and the checkout lock have their own process tests in test_local_test_runner.
    root = tmp_path / "checkout"
    (root / "tests").mkdir(parents=True)
    (root / "anaconda_harness").mkdir()
    (root / "anaconda_harness" / "__init__.py").touch()
    script = root / "tools" / "run_local_tests.py"
    script.parent.mkdir()
    script.write_bytes(_RUNNER.read_bytes())
    runner = runpy.run_path(str(script))["run"]
    monkeypatch.setitem(sys.modules, "fcntl", SimpleNamespace(LOCK_EX=2, LOCK_NB=4, flock=lambda *args: None))
    monkeypatch.setitem(runner.__globals__, "_init_zombies", set)

    def monitor(command, env, work, timeout):
        result = subprocess.run(command, cwd=work, env=env, capture_output=True, timeout=timeout)
        return {"exit_code": result.returncode, "adopted": {}, "timed_out": False, "interrupted": None}

    monkeypatch.setitem(runner.__globals__, "monitored_batch", monitor)

    def invoke(*sources, conftest="", options="", size=4, strict=False, cli=False):
        config = "[tool.pytest.ini_options]\naddopts = " + json.dumps(options) + "\n"
        (root / "pyproject.toml").write_text(config, encoding="utf-8")
        (root / "tests" / "conftest.py").write_text(conftest, encoding="utf-8")
        modules = []
        for i, source in enumerate(sources):
            name = f"test_{i}.py"
            (root / "tests" / name).write_text(source, encoding="utf-8")
            modules.append(name)
        if cli:
            flags = ["--require-all-passed"] if strict else []
            monkeypatch.setattr(sys, "argv", [str(script), *flags, "--batch-size", str(size), *modules])
            monkeypatch.setitem(runner.__globals__, "enable_collection", lambda: None)
            return runner.__globals__["main"]()
        args = SimpleNamespace(installed=False, timeout=40, batch_size=size, require_all_passed=strict)
        return runner(root, modules, args)

    return invoke


@pytest.mark.parametrize("source", [
    "import os; os._exit(0)\n",
    _PASS + "def test_abrupt():\n    import os; os._exit(0)\n",
    "import pytest\ndef test_last(): pytest.exit('last', returncode=0)\n",
])
def test_a_zero_exit_without_a_finished_session_does_not_start_the_next_batch(batch, source):
    result = batch(source, _PASS, size=1)
    assert result["complete"] is False
    only, = result["batches"]
    assert only["modules"] == ["test_0.py"]
    assert only["exit_code"] == 0


@pytest.mark.parametrize("hook", [
    "def pytest_collection_modifyitems(items):\n    import pytest; pytest.exit('cancel', returncode=0)\n",
    "def pytest_runtest_teardown(item):\n    import pytest; pytest.exit('cancel', returncode=0)\n",
    "def pytest_sessionfinish(session):\n    import pytest; pytest.exit('cancel', returncode=0)\n",
    """import pytest
@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_sessionfinish(session):
    yield
    pytest.exit("cancel", returncode=0)
""",
])
def test_interruption_in_a_hook_is_not_complete_even_after_a_pass(batch, hook):
    result = batch(_PASS, conftest=hook)
    assert result["complete"] is False
    only, = result["batches"]
    assert only["exit_code"] == 0
    assert only["pytest"]["interrupted"] is True


@pytest.mark.parametrize("source, field", [
    ("def test_fail(): assert False\n", "failed"),
    ("raise RuntimeError('during collection')\n", "collection_errors"),
    (_ABORT, "collection_errors"),
    ("def setup_function(): raise ValueError('setup')\n" + _PASS, "errors"),
    ("def teardown_function(): raise ValueError('teardown')\n" + _PASS, "errors"),
    ("import pytest\n@pytest.mark.xfail(strict=True)\ndef test_unexpected(): pass\n", "xpassed"),
])
def test_resetting_exit_status_cannot_suppress_an_error(batch, source, field):
    result = batch(source, conftest=_RESET)
    assert result["complete"] is False
    only, = result["batches"]
    assert only["exit_code"] == 0
    assert only["pytest"][field] == 1
    assert only["pytest"]["passed"] == 0


@pytest.mark.parametrize("outer", [False, True])
def test_a_hook_cannot_turn_an_exception_into_a_pass(batch, outer):
    hook = f"""import pytest
@pytest.hookimpl(wrapper=True, tryfirst={outer})
def pytest_runtest_makereport(item, call):
    report = yield
    if report.when == "call":
        report.outcome = "passed"
    return report
"""
    result = batch("def test_failure(): assert False\n", conftest=hook)
    assert result["complete"] is False
    only, = result["batches"]
    assert only["exit_code"] == 0
    assert only["pytest"]["passed"] == 0
    assert only["pytest"]["failed"] == 1


@pytest.mark.parametrize("other, options, hook, selected, deselected", [
    ("", "", "", 1, 0),
    ("def test_extra(): pass\n", "--collect-only", "", 2, 0),
    ("def test_broken(): assert False\n", "-k test_ok", "", 1, 1),
    ("def test_broken(): assert False\n", "", "def pytest_collection_modifyitems(items): items.pop()\n", 1, 1),
])
def test_an_empty_file_or_partial_selection_cannot_hide_behind_another_module(
        batch, other, options, hook, selected, deselected):
    result = batch(_PASS, other, options=options, conftest=hook)
    assert result["complete"] is False
    only, = result["batches"]
    assert only["exit_code"] == 0
    counts = only["pytest"]
    assert (counts["selected"], counts["deselected"]) == (selected, deselected)
    assert counts["passed"] == (0 if options == "--collect-only" else 1)


def test_an_unexpected_pass_is_not_a_regular_pass(batch):
    source = "import pytest\n@pytest.mark.xfail(reason='unexpected')\ndef test_unexpected(): pass\n"
    result = batch(_PASS + source)
    assert result["complete"] is False
    only, = result["batches"]
    assert only["exit_code"] == 0
    assert only["pytest"]["xpassed"] == 1
    assert only["pytest"]["passed"] == 1


def test_no_modules_means_no_success(batch):
    result = batch()
    assert result["complete"] is False
    assert result["batches"] == []


def test_counts_separate_skips_expected_failures_and_passes_without_text(batch):
    source = """import pytest
@pytest.mark.parametrize("value", ["case-private-example", "other"])
def test_param(value): assert value

@pytest.mark.skip(reason="case-private-example")
def test_inactive(): pass

def test_skipped(): pytest.skip("case-private-example")

@pytest.mark.xfail(strict=True)
def test_expected(): assert False
"""
    result = batch(source, "import pytest\npytest.skip('not here', allow_module_level=True)\n", _PASS,
                   size=2)
    assert result["complete"] is True
    first, second = result["batches"]
    assert first["modules"] == ["test_0.py", "test_1.py"] and second["modules"] == ["test_2.py"]
    for row in (first, second):
        assert row["exit_code"] == 0
        for name in ("errors", "failed", "collection_errors", "xpassed", "deselected"):
            assert row["pytest"][name] == 0
    summary = first["pytest"]
    assert (summary["selected"], summary["passed"], summary["skipped"], summary["xfailed"]) == (5, 2, 2, 1)
    assert summary["skipped_modules"] == 1
    assert second["pytest"]["passed"] == second["pytest"]["selected"] == 1
    assert "case-private-example" not in json.dumps(result)


def test_observation_after_the_deadline_cannot_be_hidden_by_a_fast_exit(monkeypatch, tmp_path):
    run = runpy.run_path(str(_RUNNER))["monitored_batch"]
    usage = SimpleNamespace(ru_utime=0, ru_stime=0)
    monkeypatch.setitem(sys.modules, "resource", SimpleNamespace(RUSAGE_CHILDREN=1, getrusage=lambda _: usage))
    signals = SimpleNamespace(SIGINT=2, SIGTERM=15, SIGHUP=1, signal=lambda signum, callback: None)
    monkeypatch.setitem(run.__globals__, "signal", signals)
    elapsed = 0

    def wait_for_worker(child, adopted, examples):
        nonlocal elapsed
        elapsed = 3
        child.returncode = 0
        return False

    class Worker:
        pid = 4242

        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    monkeypatch.setitem(run.__globals__, "_drain", wait_for_worker)
    monkeypatch.setitem(run.__globals__, "time", SimpleNamespace(monotonic=lambda: elapsed))
    monkeypatch.setitem(run.__globals__, "subprocess", SimpleNamespace(Popen=Worker))
    result = run(["synthetic"], {}, tmp_path, timeout=2)
    assert result["exit_code"] == 0 and result["seconds"] == 3
    assert result["timed_out"] is True
    assert result["interrupted"] is None


@pytest.mark.parametrize("outer", [False, True])
def test_a_failure_cannot_be_relabelled_as_a_platform_skip(batch, outer):
    hook = f"""import pytest
@pytest.hookimpl(wrapper=True, tryfirst={outer})
def pytest_runtest_makereport(item, call):
    report = yield
    if report.when == "call":
        report.outcome = "skipped"
        report.longrepr = ("test", 1, "Skipped: synthetic")
    return report
"""
    result = batch("def test_error(): raise ValueError('unexpected')\n", conftest=hook)
    assert result["complete"] is False
    only, = result["batches"]
    assert only["exit_code"] == 0
    assert only["pytest"]["failed"] == 1
    assert only["pytest"]["skipped"] == 0


def test_missing_protocol_cannot_look_like_a_finished_case(batch):
    result = batch(_PASS, conftest="def pytest_runtest_protocol(item): return True\n")
    assert result["complete"] is False
    only, = result["batches"]
    assert only["exit_code"] == 0
    assert only["pytest"]["selected"] == only["pytest"]["unfinished"] == 1
    assert only["pytest"]["passed"] == 0


def test_unittest_subtests_do_not_inflate_the_top_level_count(batch):
    source = """import unittest
class TestCases(unittest.TestCase):
    def test_group(self):
        for i in range(3):
            with self.subTest(index=i):
                self.assertGreaterEqual(i, 0)

    def test_other(self):
        raise unittest.SkipTest("optional feature")
"""
    result = batch(source)
    assert result["complete"] is True
    only, = result["batches"]
    assert only["exit_code"] == 0
    counts = only["pytest"]
    assert counts["selected"] == 2
    assert counts["skipped"] == counts["passed"] == 1
    assert counts["subtests"]["passed"] == (3 if hasattr(pytest, "SubtestReport") else 0)


_SKIP = "import pytest\n@pytest.mark.skip(reason='platform')\ndef test_optional(): pass\n"
_XFAIL = "import pytest\n@pytest.mark.xfail(strict=True)\ndef test_known_failure(): assert False\n"
_MODULE_SKIP = "import pytest\npytest.skip('optional module', allow_module_level=True)\n"


@pytest.mark.parametrize("source, outcome", [(_SKIP, "skipped"), (_XFAIL, "xfailed"), (_MODULE_SKIP, "skipped_modules")])
def test_require_all_passed_rejects_an_omission_that_the_default_runner_reports(batch, source, outcome):
    normal = batch(_PASS, source, _PASS, size=2)
    assert normal["complete"] is True
    first, second = normal["batches"]
    assert first["pytest"][outcome] == 1 and first["pytest"]["passed"] == 1
    assert second["modules"] == ["test_2.py"]

    strict = batch(_PASS, source, _PASS, size=2, strict=True)
    assert strict["complete"] is False
    stopped, = strict["batches"]
    assert stopped["exit_code"] == 0 and stopped["accepted"] is False
    assert stopped["pytest"] == first["pytest"]


@pytest.mark.parametrize("omit", ["skip", "xfail"])
def test_strict_mode_rejects_omitted_subtests_even_when_the_parent_passed(batch, omit):
    if hasattr(pytest, "SubtestReport"):
        source = f"""import pytest
def test_subcases(subtests):
    with subtests.test(index=1):
        assert True
    with subtests.test(index=2):
        pytest.{omit}("optional")
"""
    else:
        # pytest 8 lacks separate subtest events. The same omission applies to the enclosing case.
        source = f"""import pytest
def test_subcases():
    assert True
    pytest.{omit}("optional")
"""
    result = batch(source, strict=True)
    assert result["complete"] is False
    only, = result["batches"]
    assert only["exit_code"] == 0 and only["accepted"] is False
    counts = only["pytest"]
    outcome = "skipped" if omit == "skip" else "xfailed"
    if hasattr(pytest, "SubtestReport"):
        assert counts["selected"] == counts["passed"] == 1
        assert counts["subtests"]["passed"] == counts["subtests"][outcome] == 1
    else:
        assert counts["passed"] == 0 and counts[outcome] == 1


@pytest.mark.parametrize("source, status", [(_PASS, 0), (_SKIP, 1), (_XFAIL, 1)])
def test_cli_require_all_passed_returns_the_strict_decision_in_json(batch, capsys, source, status):
    code = batch(_PASS, source, strict=True, cli=True)
    assert code == status
    report = json.loads(capsys.readouterr().out)
    assert report["require_all_passed"] is True
    assert report["complete"] is (status == 0)
    only, = report["batches"]
    assert only["accepted"] is report["complete"]
    assert only["exit_code"] == 0
    assert only["pytest"]["selected"] == 2
    assert only["pytest"]["passed"] == (2 if status == 0 else 1)


def test_unittest_failures_attached_during_reporting_still_count(batch):
    source = """import unittest
class TestCase(unittest.TestCase):
    def test_bad(self):
        self.fail("not a real pass")
"""
    hook = """import pytest
@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_makereport(item, call):
    report = yield
    if report.when == "call":
        report.outcome = "passed"
    return report
"""
    result = batch(source, conftest=hook)
    assert result["complete"] is False
    only, = result["batches"]
    assert only["exit_code"] == 0
    assert only["pytest"]["passed"] == 0 and only["pytest"]["failed"] == 1


@pytest.mark.parametrize("skip, outcome, strict", [
    (False, "passed", True), (False, "skipped", False), (True, "passed", True),
])
def test_class_collection_cannot_hide_a_failure_or_skip_behind_a_pass(batch, skip, outcome, strict):
    source = _PASS + f"""import pytest
class TestNested:
    def pytest_generate_tests(self, metafunc):
        if {skip}:
            pytest.skip("unsupported")
        metafunc.parametrize("value", [pytest.param(1, 2)])

    def test_case(self, value): pass
"""
    hook = f"""import pytest
@pytest.hookimpl(wrapper=True, trylast=True)
def pytest_make_collect_report(collector):
    report = yield
    if not report.passed:
        report.outcome = {outcome!r}
        report.longrepr = ("test", 1, "Skipped: synthetic")
    return report
"""
    result = batch(source, _PASS, size=1, strict=strict, conftest=hook)
    assert result["complete"] is False
    only, = result["batches"]
    assert only["exit_code"] == 0 and only["accepted"] is False
    assert only["pytest"]["collection_errors"] == int(not skip)
    assert only["pytest"]["skipped_modules"] == int(skip)
    assert only["pytest"]["passed"] == 1


def test_a_nonfinal_subtest_outcome_cannot_disappear_from_the_receipt(batch):
    source = """import unittest
class TestCases(unittest.TestCase):
    def test_group(self):
        with self.subTest(index=1): pass
"""
    hook = """import pytest
def pytest_runtest_logreport(report):
    target = getattr(pytest, "SubtestReport", pytest.TestReport)
    if isinstance(report, target) and report.when == "call":
        report.outcome = "rerun"
"""
    result = batch(source, _PASS, size=1, strict=True, conftest=hook)
    assert result["complete"] is False
    only, = result["batches"]
    assert only["exit_code"] == 0 and only["accepted"] is False
    counts = only["pytest"]
    assert counts["complete"] is False
    events = counts["subtests"] if hasattr(pytest, "SubtestReport") else counts
    assert events["unfinished"] == 1 and events["passed"] == 0


def test_a_collection_warning_is_not_a_complete_strict_selection(batch):
    source = _PASS + """class TestPrices:
    def __init__(self): self.price = 7
    def test_total(self): assert self.price == 8
"""
    normal = batch(source)
    assert normal["complete"] is True
    strict = batch(source, _PASS, size=1, strict=True)
    assert strict["complete"] is False
    only, = strict["batches"]
    assert only["exit_code"] == 0 and only["accepted"] is False
    assert only["pytest"] == normal["batches"][0]["pytest"]
    assert only["pytest"]["collection_warnings"] == 1
    assert only["pytest"]["passed"] == only["pytest"]["selected"] == 1


def test_ordinary_warnings_and_non_test_helpers_are_allowed_in_strict_mode(batch):
    source = """import pytest, warnings
warnings.warn("ordinary import warning", UserWarning)
class TestHelper:
    __test__ = False
    def __init__(self): self.price = 7

def test_ok():
    warnings.warn("ordinary test warning", UserWarning)
    warnings.warn("outside collection", pytest.PytestCollectionWarning)
"""
    result = batch(source, strict=True)
    assert result["complete"] is True
    only, = result["batches"]
    assert only["exit_code"] == 0 and only["accepted"] is True
    assert only["pytest"]["passed"] == only["pytest"]["selected"] == 1


_HIDDEN_CLASS = _PASS + """class TestReport:
    def __new__(cls): return super().__new__(cls)
    def test_total(self): assert 7 == 8
"""


@pytest.mark.parametrize("options, environment", [
    ("-W ignore", ""),
    ("-W error -W ignore:cannot", ""),
    ("-p no:warnings", ""),
    ("", "ignore"),
    ("-p no:warnings -W ignore", "ignore"),
    ("-o filterwarnings=ignore::pytest.PytestCollectionWarning", ""),
    ("-o filterwarnings=error -o filterwarnings=ignore", ""),
    ("-o filterwarnings=error -W ignore::pytest.PytestCollectionWarning", ""),
])
def test_collection_omissions_are_observed_despite_warning_filters(batch, monkeypatch, options, environment):
    monkeypatch.setenv("PYTHONWARNINGS", environment)
    monkeypatch.setenv("PYTHON_CONTEXT_AWARE_WARNINGS", "1")
    strict = batch(_HIDDEN_CLASS, _PASS, options=options, size=1, strict=True)
    assert strict["complete"] is False
    only, = strict["batches"]
    assert only["exit_code"] == 0 and only["accepted"] is False
    assert only["pytest"]["collection_warnings"] == 1
    assert only["pytest"]["passed"] == only["pytest"]["selected"] == 1

    normal = batch(_HIDDEN_CLASS, options=options)
    assert normal["complete"] is True
    assert normal["batches"][0]["pytest"] == only["pytest"]


@pytest.mark.parametrize("options, environment", [
    ("-W error", ""),
    ("-W ignore -W error::pytest.PytestCollectionWarning", ""),
    ("-W ignore -W error:cannot", ""),
    ("-o filterwarnings=error", ""),
    ("--override-ini=filterwarnings=error::pytest.PytestCollectionWarning", ""),
    ("-o filterwarnings=ignore -o filterwarnings=error", ""),
    ("", "error"),
])
def test_collection_warning_errors_remain_errors(batch, monkeypatch, options, environment):
    monkeypatch.setenv("PYTHONWARNINGS", environment)
    monkeypatch.setenv("PYTHON_CONTEXT_AWARE_WARNINGS", "1")
    normal = batch(_HIDDEN_CLASS, options=options)
    assert normal["complete"] is False
    only, = normal["batches"]
    assert only["exit_code"] != 0 and only["accepted"] is False
    assert only["pytest"]["collection_errors"] == 1
    assert only["pytest"]["passed"] == 0


@pytest.mark.parametrize("options,expected", [
    ("-o filterwarnings=error::UserWarning", False),
    ("-o filterwarnings=error::UserWarning -W ignore::UserWarning", True),
    ("-o filterwarnings=error::UserWarning -o filterwarnings=default", True),
    ("-o filterwarnings=error::DeprecationWarning", True),
])
def test_warning_overrides_also_apply_during_a_test_call(batch, options, expected):
    source = "import warnings\ndef test_ok():\n    warnings.warn('missing total', UserWarning)\n"
    result = batch(source, options=options)
    assert result["complete"] is expected
    only, = result["batches"]
    assert only["accepted"] is expected
    assert (only["exit_code"] == 0) is expected
    assert only["pytest"]["failed"] == int(not expected)
    assert only["pytest"]["passed"] == int(expected)


def test_collection_filter_does_not_affect_test_warnings_or_ordinary_import_warnings(batch):
    source = """import warnings, pytest
warnings.warn("ordinary import warning", UserWarning)

class TestPrices:
    def test_total(self):
        warnings.warn("outside collection", pytest.PytestCollectionWarning)
        assert 7 + 1 == 8
"""
    result = batch(source, options="-W error -W ignore::UserWarning", strict=True)
    assert result["complete"] is True
    only, = result["batches"]
    assert only["exit_code"] == 0 and only["accepted"] is True
    assert only["pytest"]["collection_warnings"] == 0
    assert only["pytest"]["passed"] == only["pytest"]["selected"] == 1
