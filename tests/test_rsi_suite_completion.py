"""A zero process status alone cannot approve an incomplete RSI pytest run."""
import json
import sys

import pytest

from anaconda_harness import ledger, rsi, sandbox_git
from tests.test_rsi import Fakes, GENEROUS_BUDGET, diff_level, environment, git, journal
from tests.test_rsi_red_green import NEW_TEST, PROPOSAL


PASS = "def test_ok(): pass\n"
PRIVATE = "synthetic-incomplete-suite-9327"


def _check(environment, source, *, proof=False, options="", hook="", accepted=False, suite=None):
    repo, dev, profile = environment
    (repo / "tests/test_base.py").write_text("import sys, pytest\n" + source, encoding="utf-8")
    (repo / "pytest.ini").write_text(f"[pytest]\naddopts = {options}\n", encoding="utf-8")
    (repo / "tests/conftest.py").write_text(hook, encoding="utf-8")
    git(repo, "add", "tests", "pytest.ini")
    git(repo, "-c", "user.name=Tests", "-c", "user.email=tests@example.invalid", "commit", "-m", "Existing suite")
    fake = Fakes(PROPOSAL if proof else diff_level(complete=6, recall=0.85))
    report = rsi.execute_cycle(repo, dev, generate_patch=fake.generate, evaluate=fake.evaluate,
                               approve_patch=lambda *_: True, budget=GENEROUS_BUDGET, data_dir=profile,
                               command_suite=suite, require_red_green=proof)
    result, = report.cycles
    entries = journal(profile)
    patch = ledger.patch_record(profile, result.patch_id)
    assert result.state == entries[-2]["dados"]["estado"] == patch["estado"] == (
        "VALIDADO" if accepted else "REJEITADO")
    assert result.reasons == (() if accepted else (rsi.SUITE_FAILED,))
    assert result.reason_code == (None if accepted else "suite_failed")
    assert len(fake.evaluations) == (2 if accepted else 1)
    assert (result.candidate is not None) is accepted
    assert PRIVATE not in json.dumps(entries) + json.dumps(patch)
    assert not (repo / NEW_TEST).exists() and not git(repo, "status", "--porcelain")
    assert git(repo, "worktree", "list").count("\n") == 1


@pytest.mark.parametrize("proof", [False, True], ids=["default", "after-directed-green"])
def test_zero_exit_in_existing_test_is_not_a_finished_suite(environment, proof):
    source = PASS + f"def test_interrupted(): pytest.exit({PRIVATE!r}, returncode=0)\n"
    _check(environment, source, proof=proof)


@pytest.mark.parametrize("source,options,hook", [
    (PASS, "--collect-only", ""),
    (PASS + "def test_required(): assert False\n", "-k test_ok", ""),
    (PASS + "def test_hidden(): assert False\n", "",
     "def pytest_sessionfinish(session): session.exitstatus = 0\n"),
    (PASS, "", "def pytest_sessionfinish(session):\n    import pytest\n    pytest.exit('early', returncode=0)\n"),
    (PASS + "def test_skipped(): pytest.skip('unfinished')\n", "", ""),
    (PASS + "@pytest.mark.skip(reason='not run')\ndef test_missing(): assert False\n", "", ""),
    (PASS + "def test_hidden(): assert False\n", "",
     "def pytest_collection_modifyitems(items): items.pop()\n"),
    (PASS + "def test_hidden(): assert False\n", "",
     "import pytest\n@pytest.hookimpl(wrapper=True)\ndef pytest_runtest_makereport(item, call):\n"
     "    report = yield\n    report.outcome = 'passed'\n    return report\n"),
    (PASS + "@pytest.mark.xfail\ndef test_broken(): assert False\n", "", ""),
    (PASS + "@pytest.mark.xfail\ndef test_xpassed(): pass\n", "", ""),
    ("@pytest.mark.skipif(True, reason='other platform')\n" + PASS, "", ""),
], ids=["only-collected", "deselected", "hidden-failure", "interrupted-finish", "skipped-call",
        "unconditional-skip", "dropped-case", "masked-call", "expected-failure", "unexpected-pass",
        "no-executed-tests"])
def test_incomplete_or_masked_suite_does_not_reach_measurement(environment, source, options, hook):
    _check(environment, source, options=options, hook=hook)


def test_declared_platform_skip_with_a_real_pass_is_cross_platform(environment):
    source = (PASS + "@pytest.mark.skipif(sys.platform != 'other-platform', reason='conditional')\n"
              "def test_other_platform(): assert False\n")
    _check(environment, source, accepted=True)


def test_custom_pytest_command_cannot_approve_collection_only(environment):
    _check(environment, PASS, suite=(sys.executable, "-m", "pytest", "--collect-only", "tests"))


@pytest.mark.parametrize("value", [0, 1, None, "true", []])
def test_complete_suite_mode_requires_an_explicit_boolean(tmp_path, value):
    with pytest.raises(ValueError, match="require_complete"):
        sandbox_git.execute_reviewed([sys.executable, "-m", "pytest"], tmp_path, 60, require_complete=value)


@pytest.mark.parametrize("cmd,options", [
    ([sys.executable, "-c", "pass"], {}),
    ([sys.executable, "-m", "pytest"], {"must_pass": ("tests",)}),
])
def test_complete_suite_mode_is_separate_from_targeted_receipts(tmp_path, cmd, options):
    with pytest.raises(ValueError, match="require_complete"):
        sandbox_git.execute_reviewed(cmd, tmp_path, 60, require_complete=True, **options)
