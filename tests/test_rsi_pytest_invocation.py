"""RSI receipts require the collected pytest function to run exactly once."""
import sys
from types import SimpleNamespace

import pytest

from anaconda_harness import rsi, sandbox_git
from tests.test_pytest_required_red import run


TARGETS = ("test_cases.py",)
COMMAND = (sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *TARGETS)
MODES = (
    "delegate", "direct", "consume-green", "replace-red", "replace-green",
    "twice-red", "twice-green", "before", "after",
)

TEST_SOURCE = """\
import pytest
from proof_state import FIXED, MODE, mark

@pytest.fixture
def quantity():
    return 7

def check(name, quantity):
    mark('body:' + name + ':' + str(quantity))
    assert quantity == 7
    if MODE not in ('before', 'after'):
        assert FIXED, 'failure in the collected test'

def test_function(quantity):
    check('test_function', quantity)

class TestClass:
    def test_method(self, quantity):
        check('test_method', quantity)
"""

PLUGIN_SOURCE = """\
import pytest
from proof_state import FIXED, MODE, mark

def invoke(item):
    arguments = {name: item.funcargs[name] for name in item._fixtureinfo.argnames}
    return item.obj(**arguments)

def replacement(item):
    quantity = item.funcargs['quantity']
    mark('replacement:' + item.name + ':' + str(quantity))
    assert quantity == 7
    assert FIXED, 'failure in the replacement'

@pytest.hookimpl(tryfirst=True)
def pytest_pyfunc_call(pyfuncitem):
    name = pyfuncitem.name
    mark('hook:' + name)
    if MODE == 'delegate':
        return None
    if MODE in ('consume-green', 'replace-green', 'twice-green') and not FIXED:
        return None
    if MODE == 'twice-red' and FIXED:
        return None
    if MODE == 'consume-green':
        return True
    if MODE in ('replace-red', 'replace-green'):
        replacement(pyfuncitem)
        return True
    if MODE == 'before' and not FIXED:
        mark('plugin-before:' + name)
        raise AssertionError('plugin failed before the test')
    if MODE in ('twice-red', 'twice-green'):
        try:
            invoke(pyfuncitem)
        except AssertionError:
            mark('caught-first:' + name)
        invoke(pyfuncitem)
        return True
    invoke(pyfuncitem)
    if MODE == 'after' and not FIXED:
        mark('plugin-after:' + name)
        raise AssertionError('plugin failed after the test')
    return True
"""


def _files(mode, fixed):
    state = f"""\
from pathlib import Path
MODE = {mode!r}
FIXED = {fixed!r}

def mark(event):
    with Path('events.log').open('a', encoding='utf-8') as stream:
        stream.write(event + '\\n')
"""
    return {"pytest.ini": "[pytest]\n", "conftest.py": PLUGIN_SOURCE,
            "proof_state.py": state, "test_cases.py": TEST_SOURCE}


def _events(folder):
    path = folder / "events.log"
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def _expected_events(mode, fixed):
    events = []
    for name in ("test_function", "test_method"):
        events.append("hook:" + name)
        if mode == "consume-green" and fixed:
            continue
        if mode == "replace-red" or (mode == "replace-green" and fixed):
            events.append("replacement:" + name + ":7")
            continue
        if mode == "before" and not fixed:
            events.append("plugin-before:" + name)
            continue
        events.append("body:" + name + ":7")
        if mode == "twice-red" and not fixed:
            events.extend(("caught-first:" + name, "body:" + name + ":7"))
        if mode == "twice-green" and fixed:
            events.append("body:" + name + ":7")
        if mode == "after" and not fixed:
            events.append("plugin-after:" + name)
    return events


def _red_is_proven(mode):
    return mode in ("delegate", "direct", "consume-green", "replace-green", "twice-green")


def _green_is_proven(mode):
    return mode not in ("consume-green", "replace-red", "replace-green", "twice-green")


@pytest.fixture(scope="module", params=MODES)
def invocation(request, tmp_path_factory):
    mode = request.param
    root = tmp_path_factory.mktemp("pytest-invocation")
    before, after = root / "before", root / "after"
    before.mkdir()
    after.mkdir()
    red = run(before, _files(mode, False), targets=TARGETS)
    green = run(after, _files(mode, True), targets=TARGETS, strict=False)
    return mode, before, after, red, green


def test_markers_show_exactly_what_each_plugin_executed(invocation):
    mode, before, after, _, _ = invocation
    assert (before / TARGETS[0]).read_text(encoding="utf-8") == TEST_SOURCE
    assert (after / TARGETS[0]).read_text(encoding="utf-8") == TEST_SOURCE
    assert _events(before) == _expected_events(mode, False)
    assert _events(after) == _expected_events(mode, True)


def test_red_and_green_receipts_require_the_collected_function(invocation):
    mode, _, _, red, green = invocation
    assert (red.code, red.timed_out) == (1 if _red_is_proven(mode) else sandbox_git.UNPROVEN_CODE, False), red.output
    assert (green.code, green.timed_out) == (0 if _green_is_proven(mode) else sandbox_git.UNPROVEN_CODE, False), green.output
    if _red_is_proven(mode):
        assert rsi._test_receipts(red, 1, TARGETS)
    else:
        assert red.cases == ()
    if _green_is_proven(mode):
        assert rsi._test_receipts(green, 0, TARGETS)
    else:
        assert green.cases == ()
    if _red_is_proven(mode) and _green_is_proven(mode):
        assert red.cases == green.cases


def test_rsi_rejects_unproven_red_or_green(invocation, monkeypatch):
    mode, _, _, red, green = invocation
    calls = []

    def test_patch(_ctx, _diff, command, **proof):
        calls.append((tuple(command), proof))
        return [], red if proof.get("require_red") else green

    monkeypatch.setattr(rsi, "_test_patch", test_patch)
    monkeypatch.setattr(rsi, "_check_manifest", lambda _ctx: None)
    context = SimpleNamespace(require_red_green=True, command_suite=COMMAND)
    decision = rsi._test_candidate(context, "", TARGETS)
    expected = ([rsi.RED_UNPROVEN] if not _red_is_proven(mode) else
                [rsi.GREEN_UNPROVEN] if not _green_is_proven(mode) else [])
    assert decision == expected
    assert calls[0] == (COMMAND, {"require_red": True, "must_pass": TARGETS, "case_files": TARGETS})
    assert len(calls) == (2 if _red_is_proven(mode) else 1)
    if len(calls) == 2:
        assert calls[1] == (COMMAND, {"must_pass": TARGETS, "case_files": TARGETS})


@pytest.mark.parametrize("mode", MODES)
def test_complete_suite_requires_each_collected_function_once(tmp_path, mode):
    for name, source in _files(mode, True).items():
        (tmp_path / name).write_text(source, encoding="utf-8")
    collected = sandbox_git.execute_reviewed(list(COMMAND), tmp_path, 60,
                                             require_complete=True, collect_suite=True)
    assert (collected.code, collected.timed_out) == (0, False), collected.output
    assert collected.suite is not None and len(collected.suite.collected) == 2
    assert collected.suite.skipped == frozenset() and _events(tmp_path) == []
    executed = sandbox_git.execute_reviewed(list(COMMAND), tmp_path, 60, require_complete=True)
    assert not executed.timed_out
    assert _events(tmp_path) == _expected_events(mode, True)
    if _green_is_proven(mode):
        assert executed.code == 0 and executed.suite == collected.suite, executed.output
    else:
        assert executed.code == sandbox_git.UNPROVEN_CODE and executed.suite is None, executed.output


@pytest.mark.parametrize("mode", ["before", "after"])
def test_complete_suite_rejects_a_plugin_failure(tmp_path, mode):
    for name, source in _files(mode, False).items():
        (tmp_path / name).write_text(source, encoding="utf-8")
    outcome = sandbox_git.execute_reviewed(list(COMMAND), tmp_path, 60, require_complete=True)
    assert _events(tmp_path) == _expected_events(mode, False)
    assert (outcome.code, outcome.timed_out, outcome.suite) == (sandbox_git.UNPROVEN_CODE, False, None), outcome.output


_HOOK = """\
import pytest
from proof_state import MODE, mark

def substitute():
    mark("substitute")

@pytest.fixture(autouse=True)
def prepare(request):
    if MODE == "fixture":
        request.node.obj = substitute

@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_call(item):
    try:
        result = yield
    except AssertionError:
        if MODE == "hide":
            mark("hidden")
            return None
        if MODE == "change":
            mark("changed")
            raise AssertionError("different error") from None
        raise
    if MODE == "after":
        mark("outer")
        raise AssertionError("error after a passing test")
    if MODE == "repeat" and not hasattr(item, "repeated"):
        item.repeated = True
        item.ihook.pytest_runtest_call(item=item)
    return result
"""


@pytest.mark.parametrize("mode,red,events", [
    ("fixture", False, ["substitute"]),
    ("hide", False, ["body", "hidden"]),
    ("change", True, ["body", "changed"]),
    ("after", True, ["body", "outer"]),
    ("repeat", False, ["body", "body"]),
    ("control-pass", False, ["body"]),
    ("control-fail", True, ["body"]),
])
def test_fixture_and_outer_hook_must_preserve_the_observed_call(tmp_path, mode, red, events):
    files = _files(mode, not red)
    files["conftest.py"] = _HOOK
    files["test_cases.py"] = (
        "from proof_state import MODE, mark\n"
        "def test_function():\n"
        "    mark('body')\n"
        "    assert MODE not in ('hide', 'change', 'control-fail')\n"
    )
    checked = run(tmp_path, files, targets=TARGETS, strict=red)
    assert _events(tmp_path) == events
    if mode.startswith("control"):
        assert checked.code == int(red) and rsi._test_receipts(checked, int(red), TARGETS), checked.output
    else:
        assert checked.code == sandbox_git.UNPROVEN_CODE and checked.cases == (), checked.output
