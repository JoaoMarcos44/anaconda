"""New pytest modules discovered by project configuration require real proof."""
import sys
from unittest.mock import Mock

import pytest

from anaconda_harness import rsi
from tests.test_rsi import Fakes, GENEROUS_BUDGET, SUITE_OK, ab, diff_level, environment, git
from tests.test_rsi_automatic_test_proof import _record_runs
from tests.test_rsi_local_preview import PRODUCTION_DIFF


CUSTOM_TEST = "tests/check_sum.py"
STANDARD_TEST = "tests/test_standard_sum.py"
HELPER = "tests/check_helper.py"
ALREADY_PASSES = (
    "from calc import soma\n"
    "def test_sum():\n"
    "    assert soma(1, 2) in (3, 4)\n"
)
REGRESSION = (
    "from calc import soma\n"
    "def test_sum():\n"
    "    assert soma(1, 2) == 4\n"
)
CHANGED_PARAMETERS = (
    "import pytest\n"
    "from calc import soma\n"
    "values = [1, 2] if soma(1, 2) == 3 else [2, 1]\n"
    "@pytest.mark.parametrize('value', values, ids=['first', 'second'])\n"
    "def test_sum(value):\n"
    "    assert soma(value, 0) == value + 1\n"
)
HELPER_SOURCE = "def add(a, b):\n    return a + b\n"


@pytest.mark.parametrize("required", [False, True])
def test_metrics_request_requires_a_real_failure_per_new_pytest_file(required):
    request = rsi.metrics_request(ab(5, 0.8, 0.5, 1000), require_red_green=required)
    assert "Em cada arquivo pytest novo, ao menos um caso precisa falhar na base durante a chamada." in request
    assert "Erros de coleta, preparação ou limpeza não comprovam a falha." in request


def _addition(path, source):
    lines = source.splitlines()
    return (f"diff --git a/{path} b/{path}\nnew file mode 100644\n--- /dev/null\n+++ b/{path}\n"
            f"@@ -0,0 +1,{len(lines)} @@\n" + "".join(f"+{line}\n" for line in lines))


@pytest.fixture
def custom_environment(environment):
    repo, _, _ = environment
    (repo / "pytest.ini").write_text("[pytest]\npython_files = check_*.py\n", encoding="utf-8")
    (repo / "tests/check_existing.py").write_text(
        "from calc import soma\n"
        "def test_existing_sum():\n"
        "    assert soma(0, 0) in (0, 1)\n", encoding="utf-8")
    git(repo, "add", "pytest.ini", "tests/check_existing.py")
    git(repo, "-c", "user.name=Tests", "-c", "user.email=tests@example.invalid",
        "commit", "-m", "Custom pytest discovery")
    return environment


def _cycle(custom_environment, additions, *, require_red_green=False, approve_patch=None, command_suite=None):
    repo, dev, profile = custom_environment
    diff = diff_level(complete=6, recall=0.85) + PRODUCTION_DIFF + additions
    fake = Fakes(diff)
    report = rsi.execute_cycle(repo, dev, generate_patch=fake.generate, evaluate=fake.evaluate,
                               approve_patch=approve_patch or (lambda *_: True), budget=GENEROUS_BUDGET,
                               data_dir=profile, require_red_green=require_red_green, command_suite=command_suite)
    cycle, = report.cycles
    assert not any((repo / path).exists() for path in (CUSTOM_TEST, STANDARD_TEST, HELPER))
    assert not git(repo, "status", "--porcelain")
    assert git(repo, "worktree", "list").count("\n") == 1
    return cycle, fake


@pytest.mark.parametrize("source,reason", [
    pytest.param(ALREADY_PASSES, rsi.RED_UNPROVEN, id="already-passes-on-base"),
    pytest.param(CHANGED_PARAMETERS, rsi.TEST_CASES_CHANGED, id="swapped-inputs-same-ids"),
])
def test_custom_discovered_tests_cannot_skip_red_or_change_inputs(custom_environment, source, reason):
    cycle, fake = _cycle(custom_environment, _addition(CUSTOM_TEST, source))
    assert cycle.state == "REJEITADO" and cycle.reasons == (reason,)
    assert cycle.candidate is None and len(fake.evaluations) == 1


def test_standard_test_cannot_hide_changed_custom_parameters(custom_environment):
    additions = _addition(STANDARD_TEST, REGRESSION) + _addition(CUSTOM_TEST, CHANGED_PARAMETERS)
    cycle, fake = _cycle(custom_environment, additions)
    assert cycle.state == "REJEITADO" and cycle.reasons == (rsi.TEST_CASES_CHANGED,)
    assert cycle.candidate is None and len(fake.evaluations) == 1


@pytest.mark.parametrize("include_helper", [False, True], ids=["test-only", "with-uncollected-helper"])
def test_custom_discovered_test_proves_real_red_and_green(custom_environment, monkeypatch, include_helper):
    calls = _record_runs(monkeypatch)
    additions = _addition(CUSTOM_TEST, REGRESSION)
    if include_helper:
        additions += _addition(HELPER, HELPER_SOURCE)
    cycle, fake = _cycle(custom_environment, additions)
    assert cycle.state == "VALIDADO" and cycle.reasons == ()
    assert cycle.candidate is not None and len(fake.evaluations) == 2
    proof = [call for call in calls if call[0] in ("red", "green") and CUSTOM_TEST in call[2]["case_files"]]
    assert [call[0] for call in proof] == ["red", "green"]
    red, green = (call[4] for call in proof)
    assert (red.code, green.code) == (1, 0)
    assert len(red.cases) == 1 and red.cases == green.cases


def test_helper_without_collectable_cases_is_not_a_required_test(custom_environment):
    cycle, fake = _cycle(custom_environment, _addition(HELPER, HELPER_SOURCE), require_red_green=True)
    assert cycle.state == "REJEITADO"
    assert cycle.reasons == (rsi.NEW_TEST_REQUIRED,)
    assert cycle.candidate is None and len(fake.evaluations) == 1


def test_passing_custom_file_is_not_hidden_by_another_files_red(custom_environment):
    additions = _addition(STANDARD_TEST, REGRESSION) + _addition(CUSTOM_TEST, ALREADY_PASSES)
    cycle, fake = _cycle(custom_environment, additions)
    assert cycle.state == "REJEITADO" and cycle.reasons == (rsi.RED_UNPROVEN,)
    assert cycle.reason_code == "red_unproven"
    assert cycle.candidate is None and len(fake.evaluations) == 1


@pytest.mark.parametrize("present_when", [3, 4], ids=["base-only", "candidate-only"])
@pytest.mark.parametrize("prefix", [REGRESSION, "from calc import soma\n"], ids=["one-common-case", "no-common-case"])
def test_cases_that_appear_only_on_one_side_change_the_proof(custom_environment, present_when, prefix):
    source = (prefix + f"if soma(1, 2) == {present_when}:\n"
              "    def test_additional_case():\n"
              "        assert True\n")
    cycle, fake = _cycle(custom_environment, _addition(CUSTOM_TEST, source))
    assert cycle.state == "REJEITADO" and cycle.reasons == (rsi.TEST_CASES_CHANGED,)
    assert cycle.reason_code == "test_cases_changed"
    assert cycle.candidate is None and len(fake.evaluations) == 1


def test_new_helper_imported_by_custom_test_is_available_for_red(custom_environment, monkeypatch):
    source = ("from calc import soma\n"
              "from check_helper import add\n"
              "def test_sum():\n"
              "    assert soma(add(1, 0), 2) == 4\n")
    calls = _record_runs(monkeypatch)
    additions = _addition(HELPER, HELPER_SOURCE) + _addition(CUSTOM_TEST, source)
    cycle, fake = _cycle(custom_environment, additions)
    assert cycle.state == "VALIDADO" and cycle.reasons == () and cycle.reason_code is None
    assert cycle.candidate is not None and len(fake.evaluations) == 2
    proof = [call for call in calls if CUSTOM_TEST in call[2].get("case_files", ())]
    assert any(call[0] == "red" and call[4].code == 1 for call in proof)
    assert any(call[0] == "green" and call[4].code == 0 for call in proof)


def test_declined_review_neither_applies_nor_executes_custom_proposal(custom_environment, monkeypatch):
    approve = Mock(return_value=False)
    apply = Mock(side_effect=AssertionError("patch unexpectedly applied"))
    execute = Mock(side_effect=AssertionError("proposal unexpectedly executed"))
    monkeypatch.setattr(rsi, "apply_patch", apply)
    monkeypatch.setattr(rsi, "execute", execute)
    addition = _addition(CUSTOM_TEST, REGRESSION)
    cycle, fake = _cycle(custom_environment, addition, approve_patch=approve)
    diff = diff_level(complete=6, recall=0.85) + PRODUCTION_DIFF + addition
    approve.assert_called_once_with(diff, rsi._sha(diff))
    apply.assert_not_called()
    execute.assert_not_called()
    assert cycle.state == "REJEITADO" and cycle.reasons == (rsi.REVIEW_REJECTED,)
    assert cycle.reason_code == "review_rejected"
    assert cycle.candidate is None and len(fake.evaluations) == 1


@pytest.mark.parametrize("path", [CUSTOM_TEST, HELPER])
def test_dynamic_discovery_never_expands_the_preapproved_path_scope(custom_environment, monkeypatch, path):
    repo, dev, profile = custom_environment
    approve = Mock(side_effect=AssertionError("out-of-scope changes reached review"))
    execute = Mock(side_effect=AssertionError("out-of-scope code ran"))
    monkeypatch.setattr(rsi, "execute", execute)
    fake = Fakes(PRODUCTION_DIFF + _addition(path, REGRESSION))
    report = rsi.execute_cycle(repo, dev, generate_patch=fake.generate, evaluate=fake.evaluate,
                               approve_patch=approve, budget=GENEROUS_BUDGET,
                               data_dir=profile, target_paths=("calc.py",))
    cycle, = report.cycles
    assert cycle.state == "REJEITADO" and cycle.candidate is None
    assert len(fake.evaluations) == 1 and not (repo / path).exists()
    approve.assert_not_called()
    execute.assert_not_called()


def test_helper_without_cases_does_not_require_red_in_automatic_mode(custom_environment):
    cycle, fake = _cycle(custom_environment, _addition(HELPER, HELPER_SOURCE))
    assert cycle.state == "VALIDADO" and cycle.reasons == () and cycle.reason_code is None
    assert cycle.candidate is not None and len(fake.evaluations) == 2


def test_custom_suite_selecting_an_old_test_does_not_hide_new_tests(custom_environment):
    suite = (sys.executable, "-m", "pytest", "-q", "tests/check_existing.py")
    cycle, fake = _cycle(custom_environment, _addition(CUSTOM_TEST, ALREADY_PASSES), command_suite=suite)
    assert cycle.state == "REJEITADO" and cycle.reasons == (rsi.RED_UNPROVEN,)
    assert cycle.candidate is None and len(fake.evaluations) == 1


def test_explicit_pytest_selector_collects_an_otherwise_undiscovered_module(custom_environment):
    path = "tests/verify_extra.py"
    suite = (sys.executable, "-m", "pytest", "-q", "tests/check_existing.py", f"{path}::test_sum")
    cycle, fake = _cycle(custom_environment, _addition(path, ALREADY_PASSES), command_suite=suite)
    assert cycle.state == "REJEITADO" and cycle.reasons == (rsi.RED_UNPROVEN,)
    assert cycle.candidate is None and len(fake.evaluations) == 1


@pytest.mark.parametrize("source,reason", [
    pytest.param(ALREADY_PASSES, rsi.RED_UNPROVEN, id="already-passes"),
    pytest.param(REGRESSION, None, id="real-red-green"),
])
def test_custom_test_is_proved_even_with_non_pytest_suite(custom_environment, monkeypatch, source, reason):
    calls = _record_runs(monkeypatch)
    cycle, fake = _cycle(custom_environment, _addition(CUSTOM_TEST, source), command_suite=SUITE_OK)
    proof = [call for call in calls if CUSTOM_TEST in call[2].get("case_files", ())]
    assert any(call[0] == "red" for call in proof)
    if reason:
        assert cycle.state == "REJEITADO" and cycle.reasons == (reason,)
        assert cycle.reason_code == "red_unproven"
        assert cycle.candidate is None and len(fake.evaluations) == 1
        assert not any(call[1] == SUITE_OK for call in calls)
    else:
        assert cycle.state == "VALIDADO" and cycle.reasons == () and cycle.reason_code is None
        assert cycle.candidate is not None and len(fake.evaluations) == 2
        assert any(call[0] == "red" and call[4].code == 1 for call in proof)
        assert any(call[0] == "green" and call[4].code == 0 for call in proof)
        assert any(call[1] == SUITE_OK and call[4].code == 0 for call in calls)
