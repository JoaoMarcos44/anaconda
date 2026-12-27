"""Exercise optional RED/GREEN proof for a reviewed RSI proposal."""
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from anaconda_harness import i18n, ledger, rsi, sandbox_git
from anaconda_harness.sandbox_git import Outcome
from tests.rsi_suite_support import PASSED_SUITE
from tests.test_rsi import (BASE, Fakes, GENEROUS_BUDGET, SUITE_OK, args_cycle, call,
                            diff_level, environment, git, journal)


NEW_TEST = "tests/test_proof_new.py"
SECOND_TEST = "tests/test_proof_more.py"
PRIVATE_ID = "test_private_case_9876"
PRIVATE_OUTPUT = "private_pytest_output_4d2c"
DIGEST = b"\x13" * 32
OTHER_DIGEST = b"\x27" * 32
DEFAULT_SUITE = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests"]


def addition(path, name=PRIVATE_ID, *, change_parameter=False):
    source = "import json\nfrom pathlib import Path\n"
    level = "json.loads(Path('nivel.json').read_text())['completos']"
    if change_parameter:
        source += ("import pytest\n"
                   f"@pytest.mark.parametrize('value', [{level}], ids=['same-id'])\n"
                   f"def {name}(value):\n    assert value == 6\n")
    else:
        source += f"def {name}():\n    assert {level} == 6\n"
    lines = source.splitlines()
    return (f"diff --git a/{path} b/{path}\nnew file mode 100644\n--- /dev/null\n+++ b/{path}\n"
            f"@@ -0,0 +1,{len(lines)} @@\n" + "".join(f"+{line}\n" for line in lines))


PROPOSAL = diff_level(complete=6, recall=0.85) + addition(NEW_TEST)


def outcome(code, *, cases=(DIGEST,), timeout=False):
    return Outcome(code, PRIVATE_OUTPUT, 0.01, timeout, cases=cases)


def run_proof(environment, monkeypatch, *, red=None, green=None, suite=SUITE_OK,
              approve=True, diff=PROPOSAL, tests=(NEW_TEST,), cycles=1):
    repo, dev, profile = environment
    fake = Fakes(diff)
    reviewed, calls = [], []
    red = red if red is not None else outcome(1)
    green = green if green is not None else outcome(0)

    def review(proposed, digest):
        reviewed.append((proposed, digest, approve))
        return approve

    def execute(command, cwd, timeout_s, **kwargs):
        assert reviewed and reviewed[-1][2] is True
        phase = "red" if kwargs.get("require_red") is True else "green" if kwargs.get("case_files") else "suite"
        if kwargs.get("collect_suite"):
            phase = "collection"
        worktree = Path(cwd)
        marker = worktree / "prior-check.txt"
        assert not marker.exists()
        marker.write_text(phase, encoding="utf-8")
        calls.append({"phase": phase, "command": list(command), "kwargs": dict(kwargs),
                      "complete": json.loads((worktree / "nivel.json").read_text("utf-8"))["completos"],
                      "test_files": {name: (worktree / name).is_file() for name in tests}})
        return red if phase == "red" else green if phase == "green" else PASSED_SUITE

    monkeypatch.setattr(rsi, "execute", execute)
    budget = rsi.Budget(cycles, GENEROUS_BUDGET.max_tokens, GENEROUS_BUDGET.max_cost_usd,
                        GENEROUS_BUDGET.timeout_s)
    report = rsi.execute_cycle(repo, dev, generate_patch=fake.generate, evaluate=fake.evaluate,
                               approve_patch=review, budget=budget, data_dir=profile,
                               command_suite=suite, require_red_green=True)
    return report, fake, reviewed, calls


def assert_proof_receipts(call_record, expected_tests):
    kwargs = call_record["kwargs"]
    assert set(expected_tests) <= set(kwargs.get("must_pass", ()))
    assert set(kwargs.get("case_files", ())) == set(expected_tests)
    assert len(kwargs.get("case_files", ())) == len(expected_tests)
    assert call_record["command"][1:3] == ["-m", "pytest"]
    assert all(call_record["test_files"].values())


def test_default_suite_runs_unchanged_after_targeted_green(environment, monkeypatch):
    report, fake, reviewed, calls = run_proof(environment, monkeypatch, suite=None)
    [cycle] = report.cycles
    assert cycle.state == "VALIDADO" and cycle.candidate is not None
    assert reviewed == [(PROPOSAL, rsi._sha(PROPOSAL), True)]
    assert [item["phase"] for item in calls] == ["red", "green", "suite", "collection"]
    red, green, suite, collection = calls
    assert red["kwargs"]["require_red"] is True
    assert_proof_receipts(red, (NEW_TEST,))
    assert_proof_receipts(green, (NEW_TEST,))
    assert red["complete"] == BASE["completos"] and green["complete"] == 6
    assert red["command"] == green["command"] == [*DEFAULT_SUITE[:-1], NEW_TEST]
    assert suite["command"] == DEFAULT_SUITE
    assert suite["kwargs"] == {"require_complete": True}
    assert collection["command"] == DEFAULT_SUITE
    assert collection["kwargs"] == {"require_complete": True, "collect_suite": True, "added_tests": (NEW_TEST,)}
    assert collection["test_files"] == {NEW_TEST: False} and collection["complete"] == BASE["completos"]
    assert len(fake.evaluations) == 2
    assert all("RED" in request and "GREEN" in request for request in fake.requests)
    assert journal(environment[2])[0]["dados"]["exigir_red_green"] is True
    assert ledger.patch_record(environment[2], cycle.patch_id)["estado"] == "VALIDADO"
    assert PRIVATE_ID not in json.dumps(journal(environment[2]))
    assert PRIVATE_OUTPUT not in json.dumps(journal(environment[2]))
    assert all(PRIVATE_ID not in request and PRIVATE_OUTPUT not in request for request in fake.requests)


def test_custom_suite_runs_unchanged_after_dedicated_green(environment, monkeypatch):
    custom = (sys.executable, "-c", "pass")
    report, fake, _, calls = run_proof(environment, monkeypatch, suite=custom)
    assert report.cycles[0].state == "VALIDADO"
    assert [item["phase"] for item in calls] == ["red", "green", "suite"]
    assert_proof_receipts(calls[0], (NEW_TEST,))
    assert_proof_receipts(calls[1], (NEW_TEST,))
    assert NEW_TEST in calls[1]["command"]
    assert calls[2]["command"] == list(custom)
    assert calls[2]["complete"] == 6 and len(fake.evaluations) == 2


def test_a_suite_identical_to_the_directed_command_only_runs_once_on_the_candidate(environment, monkeypatch):
    suite = (*DEFAULT_SUITE[:-1], NEW_TEST)
    report, _, _, calls = run_proof(environment, monkeypatch, suite=suite)
    assert report.cycles[0].state == "VALIDADO"
    assert [item["phase"] for item in calls] == ["red", "green"]
    assert all(item["command"] == list(suite) for item in calls)


def test_declining_the_review_does_not_apply_or_execute_any_part(environment, monkeypatch):
    with patch.object(rsi, "apply_patch", wraps=rsi.apply_patch) as apply:
        report, fake, reviewed, calls = run_proof(environment, monkeypatch, approve=False)
    assert reviewed == [(PROPOSAL, rsi._sha(PROPOSAL), False)]
    assert report.cycles[0].state == "REJEITADO" and report.cycles[0].candidate is None
    apply.assert_not_called()
    assert calls == [] and len(fake.evaluations) == 1


def test_red_and_green_share_the_original_deadline(environment, monkeypatch):
    repo, dev, profile = environment
    fake = Fakes(PROPOSAL)
    times = []
    now = 50

    def execute(command, cwd, timeout_s, **kwargs):
        nonlocal now
        times.append(timeout_s)
        now += 7
        return outcome(1 if kwargs.get("require_red") else 0)

    monkeypatch.setattr(rsi, "execute", execute)
    report = rsi.execute_cycle(repo, dev, generate_patch=fake.generate, evaluate=fake.evaluate,
                               approve_patch=lambda *_: True, budget=GENEROUS_BUDGET, data_dir=profile,
                               command_suite=SUITE_OK, require_red_green=True, clock=lambda: now, deadline=60)
    assert times == [10, 3] and len(fake.evaluations) == 1
    assert report.cycles[0].reasons == (rsi.TIME_EXPIRED,) and report.stop == "prazo"


def test_patch_without_a_new_pytest_file_cannot_prove_red_green(environment, monkeypatch):
    report, fake, _, calls = run_proof(environment, monkeypatch, diff=diff_level(complete=6), tests=())
    assert report.cycles[0].state == "REJEITADO" and report.cycles[0].candidate is None
    assert calls == [] and len(fake.evaluations) == 1


@pytest.mark.parametrize("red", [
    outcome(0), outcome(2, cases=(None,)), outcome(5, cases=()),
    outcome(sandbox_git.UNPROVEN_CODE, cases=(DIGEST,)), outcome(sandbox_git.UNFINISHED_CODE, cases=()),
    outcome(1, timeout=True), outcome(1, cases=()), outcome(1, cases=(None,)),
    outcome(1, cases=(b"",)), outcome(1, cases=(b"x" * 31,)),
    outcome(1, cases=(DIGEST, OTHER_DIGEST)),
], ids=["red-passed", "collection-error", "no-tests", "skip-or-unproven", "unfinished",
        "timeout", "receipt-missing", "uncollected", "receipt-empty", "receipt-short", "extra-receipt"])
def test_unproven_red_stops_before_green(monkeypatch, red):
    ctx = SimpleNamespace(require_red_green=True, command_suite=SUITE_OK)
    run = Mock(return_value=([], red))
    monkeypatch.setattr(rsi, "_test_patch", run)
    assert rsi._test_candidate(ctx, PROPOSAL, (NEW_TEST,)) == [rsi.RED_UNPROVEN]
    run.assert_called_once()
    assert run.call_args.kwargs["require_red"] is True


@pytest.mark.parametrize("green", [
    outcome(1), outcome(2, cases=(None,)), outcome(sandbox_git.UNPROVEN_CODE),
    outcome(sandbox_git.UNFINISHED_CODE, cases=()), outcome(0, timeout=True),
    outcome(0, cases=()), outcome(0, cases=(None,)), outcome(0, cases=(b"",)),
    outcome(0, cases=(b"x" * 31,)), outcome(0, cases=(OTHER_DIGEST,)),
    outcome(0, cases=(DIGEST, OTHER_DIGEST)),
], ids=["green-failed", "collection-error", "skip-or-unproven", "unfinished", "timeout",
        "receipt-missing", "uncollected", "receipt-empty", "receipt-short", "cases-changed", "extra-receipt"])
def test_unproven_green_stops_before_the_custom_suite(monkeypatch, green):
    ctx = SimpleNamespace(require_red_green=True, command_suite=SUITE_OK)
    run = Mock(side_effect=[([], outcome(1)), ([], green)])
    monkeypatch.setattr(rsi, "_test_patch", run)
    monkeypatch.setattr(rsi, "_check_manifest", lambda _: None)
    reason = rsi.TEST_CASES_CHANGED if green.cases == (OTHER_DIGEST,) else rsi.GREEN_UNPROVEN
    assert rsi._test_candidate(ctx, PROPOSAL, (NEW_TEST,)) == [reason]
    assert run.call_count == 2


def test_all_new_files_need_matching_receipts(environment, monkeypatch):
    proposal = PROPOSAL + addition(SECOND_TEST, "test_private_case_other")
    red = outcome(1, cases=(DIGEST, OTHER_DIGEST))
    green = outcome(0, cases=(DIGEST, b"\x39" * 32))
    report, fake, _, calls = run_proof(environment, monkeypatch, diff=proposal,
                                       tests=(NEW_TEST, SECOND_TEST), red=red, green=green)
    assert report.cycles[0].state == "REJEITADO" and report.cycles[0].candidate is None
    assert [item["phase"] for item in calls] == ["red", "green"]
    assert_proof_receipts(calls[0], (NEW_TEST, SECOND_TEST))
    assert_proof_receipts(calls[1], (NEW_TEST, SECOND_TEST))
    assert len(fake.evaluations) == 1


def test_proof_output_and_case_names_do_not_reach_later_prompts_or_journal(environment, monkeypatch):
    report, fake, _, calls = run_proof(environment, monkeypatch,
                                       red=outcome(sandbox_git.UNPROVEN_CODE), cycles=2)
    assert [cycle.state for cycle in report.cycles] == ["REJEITADO", "REJEITADO"]
    assert [item["phase"] for item in calls] == ["red", "red"]
    assert len(fake.evaluations) == 1 and len(fake.requests) == 2
    text = json.dumps(journal(environment[2])) + "\n" + "\n".join(fake.requests)
    assert PRIVATE_ID not in text and PRIVATE_OUTPUT not in text


def test_default_mode_keeps_existing_behavior_without_a_new_test(environment, monkeypatch):
    repo, dev, profile = environment
    fake = Fakes(diff_level(complete=6, recall=0.85))
    calls = []

    def execute(command, cwd, timeout_s, **kwargs):
        calls.append((list(command), kwargs))
        return outcome(0, cases=())

    monkeypatch.setattr(rsi, "execute", execute)
    report = rsi.execute_cycle(repo, dev, generate_patch=fake.generate, evaluate=fake.evaluate,
                               approve_patch=lambda *_: True, budget=GENEROUS_BUDGET, data_dir=profile,
                               command_suite=SUITE_OK)
    assert report.cycles[0].state == "VALIDADO"
    assert len(calls) == 1 and calls[0][0] == list(SUITE_OK)
    assert not calls[0][1].get("require_red") and not calls[0][1].get("case_files")
    assert len(fake.evaluations) == 2


@pytest.mark.parametrize("require_red_green", [False, True], ids=["suite-only", "after-red-green"])
def test_a_skipped_pytest_suite_does_not_validate_a_candidate(environment, require_red_green):
    repo, dev, profile = environment
    (repo / "tests/test_base.py").write_text(
        "import pytest\n@pytest.mark.skip(reason='not run')\ndef test_base():\n    pass\n", encoding="utf-8")
    git(repo, "add", "tests/test_base.py")
    git(repo, "-c", "user.name=Tests", "-c", "user.email=tests@example.invalid", "commit", "-m", "Skip suite")
    proposal = PROPOSAL if require_red_green else diff_level(complete=6)
    fake = Fakes(proposal)
    suite = (sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests/test_base.py")
    report = rsi.execute_cycle(repo, dev, generate_patch=fake.generate, evaluate=fake.evaluate,
                               approve_patch=lambda *_: True, budget=GENEROUS_BUDGET, data_dir=profile,
                               command_suite=suite, require_red_green=require_red_green)
    cycle, = report.cycles
    assert cycle.state == "REJEITADO" and cycle.reasons == (rsi.SUITE_FAILED,)
    assert len(fake.evaluations) == 1


@pytest.mark.parametrize(("language", "flag"), [("en", "--require-red-green"), ("pt", "--exigir-red-green")])
def test_cli_flags_enable_the_same_option(environment, language, flag):
    report = rsi.Report(rsi.Metrics(5, 0.8, 0.5, 1000), (), "max_ciclos", 0, 0.0)
    args = args_cycle(environment, "--max-output", "1000", flag, "--preserve-complete")
    with i18n.using(language), patch.object(rsi, "execute_cycle", return_value=report) as execute:
        code, output, error, prompts = call([*args, "--preview", "--format", "json"])
        assert code == 0 and not error and not prompts
        data = json.loads(output)
        assert data["preserve_complete"] is True and data["require_red_green"] is True
        assert not environment[2].exists()
        execute.assert_not_called()
        code, output, error, _ = call([*args, "--authorized"], ["RSI"])
    assert code == 0 and not error
    assert "RED" in output and "GREEN" in output
    assert execute.call_args.kwargs["require_red_green"] is True
    assert execute.call_args.kwargs["preserve_complete"] is True


@pytest.mark.parametrize("value", [None, 0, 1, "false", [], {}])
def test_invalid_proof_option_has_no_side_effects(tmp_path, value):
    profile = tmp_path / "profile"
    with pytest.raises(ValueError, match="require_red_green"):
        rsi.execute_cycle(tmp_path, tmp_path, generate_patch=None, evaluate=None, approve_patch=None,
                          budget=GENEROUS_BUDGET, data_dir=profile, require_red_green=value)
    assert not profile.exists()


@pytest.mark.parametrize("change_parameter", [False, True], ids=["same-input", "same-id-new-input"])
def test_real_cycle_compares_parameters_before_running_the_candidate_evaluator(environment, change_parameter):
    repo, dev, profile = environment
    diff = diff_level(complete=6, recall=0.85) + addition(NEW_TEST, change_parameter=change_parameter)
    fake = Fakes(diff)
    report = rsi.execute_cycle(repo, dev, generate_patch=fake.generate, evaluate=fake.evaluate,
                               approve_patch=lambda *_: True, budget=GENEROUS_BUDGET,
                               data_dir=profile, require_red_green=True)
    cycle, = report.cycles
    assert cycle.state == ("REJEITADO" if change_parameter else "VALIDADO")
    assert len(fake.evaluations) == (1 if change_parameter else 2)
    if change_parameter:
        assert cycle.reasons == (rsi.TEST_CASES_CHANGED,)
    assert not (repo / NEW_TEST).exists()
    assert not any(worktree.exists() for _, worktree in fake.evaluations)
    code, output, error, _ = call(["rsi", "status", "--run", "latest", "--format", "json",
                                   "--ledger-dir", str(profile)])
    assert code == 0 and not error and json.loads(output)["run"]["require_red_green"] is True
    assert PRIVATE_ID not in output and "same-id" not in output


def test_real_pytest_failure_and_fix_have_the_same_complete_case_receipt(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "value.txt").write_text("base", encoding="utf-8")
    test = tmp_path / NEW_TEST
    test.write_text("from pathlib import Path\n\n"
                    "def test_regression():\n"
                    "    assert Path('value.txt').read_text(encoding='utf-8') == 'fixed'\n", encoding="utf-8")
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", NEW_TEST]
    targets = (NEW_TEST,)
    red = sandbox_git.execute_reviewed(command, tmp_path, 60, require_red=True,
                                       must_pass=targets, case_files=targets)
    (tmp_path / "value.txt").write_text("fixed", encoding="utf-8")
    green = sandbox_git.execute_reviewed(command, tmp_path, 60, must_pass=targets, case_files=targets)
    assert (red.code, red.timed_out, green.code, green.timed_out) == (1, False, 0, False)
    assert len(red.cases) == 1 and len(red.cases[0]) == 32
    assert red.cases == green.cases


@pytest.mark.parametrize("old_failure", [False, True], ids=["custom-discovery", "existing-regression"])
def test_default_suite_runs_separately_from_targeted_proof(environment, old_failure):
    repo, dev, profile = environment
    (repo / "pytest.ini").write_text("[pytest]\npython_files = test_*.py\n", encoding="utf-8")
    if old_failure:
        (repo / "tests/test_base.py").write_text(
            "import json\nfrom pathlib import Path\n"
            "def test_base():\n    assert json.loads(Path('nivel.json').read_text())['completos'] == 5\n",
            encoding="utf-8")
    git(repo, "add", "pytest.ini", "tests/test_base.py")
    git(repo, "-c", "user.name=Tests", "-c", "user.email=tests@example.invalid", "commit", "-m", "Discovery")
    path = NEW_TEST if old_failure else "tests/proof_test.py"
    fake = Fakes(diff_level(complete=6, recall=0.85) + addition(path))
    report = rsi.execute_cycle(repo, dev, generate_patch=fake.generate, evaluate=fake.evaluate,
                               approve_patch=lambda *_: True, budget=GENEROUS_BUDGET,
                               data_dir=profile, require_red_green=True)
    cycle, = report.cycles
    assert cycle.reasons == ((rsi.SUITE_FAILED,) if old_failure else ())
    assert cycle.state == ("REJEITADO" if old_failure else "VALIDADO")
    assert len(fake.evaluations) == (1 if old_failure else 2)


def test_pytest_exit_one_without_a_failed_test_is_not_red(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / NEW_TEST).write_text("import pytest\npytest.exit('not a test failure', returncode=1)\n",
                                    encoding="utf-8")
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", NEW_TEST]
    result = sandbox_git.execute_reviewed(command, tmp_path, 60, require_red=True,
                                          must_pass=(NEW_TEST,), case_files=(NEW_TEST,))
    assert result.timed_out is False and result.code != 1
