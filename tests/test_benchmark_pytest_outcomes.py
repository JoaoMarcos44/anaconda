"""Observed pytest outcomes, parameters, skipped cases and subtests."""
import json
from pathlib import Path
import runpy

import pytest

from tests.benchmark_support import (
    CANDIDATE, EXTRA, FAILED, PASSED, REFERENCE, compare, main, output, receipt,
)
from tests.benchmark_support import oracle as oracle, real_pytest_run as real_pytest_run


@pytest.mark.parametrize(("case", "mode", "expected"), [
    ("alvo", "pass", 0),
    ("substituto", "pass", 2),
    ("substituto", "strict_xpass_additional", 1),
])
@pytest.mark.parametrize("hide_id", [False, True])
def test_real_pytest_requires_same_parameter_under_explicit_id(real_pytest_run, capsys, case, mode, expected, hide_id):
    run = real_pytest_run["run"]
    left, before, _ = run("base", REFERENCE, mode="fail", cases=("alvo",), ids=["id-estavel"], hide_id=hide_id)
    right, after, _ = run("candidato", CANDIDATE, mode=mode, cases=(case,), ids=["id-estavel"], hide_id=hide_id)
    module = real_pytest_run["module"].name
    target = module + "::test_parametrizado" + ("" if hide_id else "[id-estavel]")
    assert before["outcomes"][target] == "failed"
    assert after["outcomes"][target] == "passed"
    assert main([
        "--reference", REFERENCE, "--candidate", CANDIDATE, "--oracle", str(real_pytest_run["oracle"]),
        "--require-resolved", target, str(left), str(right),
    ]) == expected
    result = output(capsys)
    assert result["resolved_failures"] == ([target] if expected == 0 else [])
    assert result["unmet_required_resolutions"] == ([] if expected == 0 else [target])
    assert result["changed_parameters"] == ([target] if case != "alvo" else [])
    if expected == 1:
        assert result["new_failures"] == [module + "::test_sentinela"]


@pytest.mark.parametrize(("before", "after"), [(None, None), (None, "a" * 64), ("a" * 64, None)])
def test_parameter_recovery_requires_digest_from_both_arms(tmp_path, oracle, capsys, before, after):
    target = FAILED + "[id-estavel]"
    left = receipt(tmp_path, "base", REFERENCE, oracle, outcomes={target: "failed"},
                   sidecar_overrides={"parameter_digests": {target: before}})
    right = receipt(tmp_path, "candidate", CANDIDATE, oracle, outcomes={target: "passed"},
                    sidecar_overrides={"parameter_digests": {target: after}})
    assert compare(left, REFERENCE, right, CANDIDATE, oracle) == 2
    result = output(capsys)
    assert result["unconfirmed_parameter_recoveries"] == [target]
    assert result["unconfirmed_parameter_transitions"] == ([target] if (before is None) != (after is None) else [])
    assert result["changed_parameters"] == []
    assert result["resolved_failures"] == []


@pytest.mark.parametrize("state", ["passed", "failed"])
@pytest.mark.parametrize("regression", [False, True])
@pytest.mark.parametrize(("before", "after", "expected", "transition", "changed"), [
    ("a" * 64, None, 2, True, False),
    (None, "a" * 64, 2, True, False),
    ("a" * 64, "a" * 64, 0, False, False),
    ("a" * 64, "b" * 64, 2, False, True),
    (None, None, 0, False, False),
])
def test_shared_parameter_evidence_preserves_required_recovery_and_regression_priority(
    tmp_path, oracle, capsys, state, regression, before, after, expected, transition, changed,
):
    target = PASSED + "[id-estavel]"
    old_outcomes = {FAILED: "failed", target: state, EXTRA: "passed"}
    new_outcomes = {FAILED: "passed", target: state, EXTRA: "failed" if regression else "passed"}
    left = receipt(tmp_path, "base", REFERENCE, oracle, outcomes=old_outcomes,
                   sidecar_overrides={"parameter_digests": {FAILED: "c" * 64, target: before}})
    right = receipt(tmp_path, "candidate", CANDIDATE, oracle, outcomes=new_outcomes,
                    sidecar_overrides={"parameter_digests": {FAILED: "c" * 64, target: after}})
    assert main(["--reference", REFERENCE, "--candidate", CANDIDATE, "--oracle", str(oracle),
                 "--require-resolved", FAILED, str(left), str(right)]) == (1 if regression else expected)
    result = output(capsys)
    assert result["resolved_failures"] == [FAILED]
    assert result["unmet_required_resolutions"] == []
    assert result["changed_parameters"] == ([target] if changed else [])
    assert result["unconfirmed_parameter_transitions"] == ([target] if transition else [])
    assert result["unconfirmed_parameter_recoveries"] == []
    assert result["new_failures"] == ([EXTRA] if regression else [])


@pytest.mark.parametrize("missing", ["reference", "candidate", "both"])
@pytest.mark.parametrize("state", ["passed", "failed"])
def test_legacy_shared_parameter_evidence_without_recovery_remains_comparable(tmp_path, oracle, capsys,
                                                                              missing, state):
    target = FAILED + "[id-estavel]"
    outcomes = {target: state, PASSED: "passed"}
    left = receipt(tmp_path, "base", REFERENCE, oracle, outcomes=outcomes,
                   sidecar_overrides={"parameter_digests": {target: "a" * 64}},
                   drop_sidecar_fields=("parameter_digests",) if missing != "candidate" else ())
    right = receipt(tmp_path, "candidate", CANDIDATE, oracle, outcomes=outcomes,
                    sidecar_overrides={"parameter_digests": {target: None}},
                    drop_sidecar_fields=("parameter_digests",) if missing != "reference" else ())
    assert compare(left, REFERENCE, right, CANDIDATE, oracle) == 0
    result = output(capsys)
    assert result["unconfirmed_parameter_transitions"] == []
    assert result["unconfirmed_parameter_recoveries"] == []
    assert result["changed_parameters"] == []


@pytest.mark.parametrize("missing", ["reference", "candidate", "both"])
@pytest.mark.parametrize("regression", [False, True])
def test_legacy_receipts_cannot_prove_recovery_even_without_parameter_suffix(tmp_path, oracle, capsys,
                                                                             missing, regression):
    left = receipt(tmp_path, "base", REFERENCE, oracle, outcomes={FAILED: "failed", PASSED: "passed"},
                   drop_sidecar_fields=("parameter_digests",) if missing != "candidate" else ())
    right = receipt(tmp_path, "candidate", CANDIDATE, oracle,
                    outcomes={FAILED: "passed", PASSED: "failed" if regression else "passed"},
                    drop_sidecar_fields=("parameter_digests",) if missing != "reference" else ())
    assert compare(left, REFERENCE, right, CANDIDATE, oracle) == (1 if regression else 2)
    result = output(capsys)
    assert result["unconfirmed_parameter_recoveries"] == [FAILED]
    assert result["resolved_failures"] == []
    assert result["new_failures"] == ([PASSED] if regression else [])


@pytest.mark.parametrize("parameters", [None, {FAILED: "raw value"}, {FAILED: False}, {"foreign": None}])
def test_rejects_malformed_parameter_evidence(tmp_path, oracle, parameters):
    left = receipt(tmp_path, "base", REFERENCE, oracle)
    right = receipt(tmp_path, "candidate", CANDIDATE, oracle,
                    sidecar_overrides={"parameter_digests": parameters})
    assert compare(left, REFERENCE, right, CANDIDATE, oracle) == 2


def test_parameter_digest_preserves_types_and_tuple_boundaries():
    fingerprint = runpy.run_path(str(Path(__file__).resolve().parents[1] / "benchmarks/pytest_outcomes.py"))[
        "_parameter_digest"]

    class Opaque(str):
        def __repr__(self):
            raise AssertionError("arbitrary repr")

        def encode(self, *args, **kwargs):
            raise AssertionError("arbitrary encoder")

    assert fingerprint({"a": (b"\xff", ("\ud800", None)), "b": True}) == fingerprint(
        {"b": True, "a": (b"\xff", ("\ud800", None))})
    samples = (True, 1, 1.0, "1", b"1", ("1",), ("1", ()), ("ab", "c"), ("a", "bc"), 0.0, -0.0)
    digests = {fingerprint({"p": value}) for value in samples}
    assert len(digests) == len(samples) and None not in digests
    nested = ()
    for _ in range(20):
        nested = (nested,)
    for opaque in (Opaque("value"), ([1],), nested, 1 << (64 * 1024 * 8), b"*" * (64 * 1024)):
        assert fingerprint({"p": opaque}) is None


@pytest.mark.parametrize(("before", "after", "expected", "field"), [
    ("fail", "pass", 0, "resolved_failures"),
    ("pass", "fail", 1, "new_failures"),
    ("fail", "skip", 2, None),
    ("setup_error", "pass", 0, "resolved_failures"),
    ("pass", "setup_error", 1, "new_failures"),
    ("teardown_error", "pass", 0, "resolved_failures"),
    ("pass", "teardown_error", 1, "new_failures"),
])
def test_real_pytest_outcomes_match_comparison_contract(real_pytest_run, capsys, before, after, expected, field):
    run = real_pytest_run["run"]
    left, left_sidecar, left_exit = run("base", REFERENCE, mode=before)
    right, right_sidecar, right_exit = run("candidato", CANDIDATE, mode=after)
    target = real_pytest_run["module"].name + "::test_parametrizado[alvo]"
    sentinel = real_pytest_run["module"].name + "::test_sentinela"
    states = {
        "pass": "passed", "fail": "failed", "skip": "skipped",
        "setup_error": "error", "teardown_error": "error",
    }
    assert left_sidecar["outcomes"][target] == states[before]
    assert right_sidecar["outcomes"][target] == states[after]
    assert left_sidecar["outcomes"][sentinel] == "passed"
    assert right_sidecar["outcomes"][sentinel] == "passed"
    assert left_exit == int(before in ("fail", "setup_error", "teardown_error"))
    assert right_exit == int(after in ("fail", "setup_error", "teardown_error"))
    assert compare(left, REFERENCE, right, CANDIDATE, real_pytest_run["oracle"]) == expected
    if field is not None:
        assert target in output(capsys)[field]


@pytest.mark.parametrize(("before", "after", "expected", "additional"), [
    ("fail", "fail_teardown_error", 1, {"error": 1}),
    ("fail_teardown_error", "fail", 2, {}),
    ("fail", "setup_error", 2, {}),
    ("setup_error", "fail", 2, {}),
    ("teardown_error", "fail_teardown_error", 1, {"failed": 1}),
])
def test_real_pytest_failure_report_transitions(real_pytest_run, capsys, before, after, expected, additional):
    run = real_pytest_run["run"]
    left, left_sidecar, left_exit = run("base", REFERENCE, mode=before)
    right, right_sidecar, right_exit = run("candidato", CANDIDATE, mode=after)
    target = real_pytest_run["module"].name + "::test_parametrizado[alvo]"
    states = {"fail": "failed", "setup_error": "error", "teardown_error": "error", "fail_teardown_error": "error"}
    assert left_exit == right_exit == 1
    assert left_sidecar["outcomes"][target] == states[before]
    assert right_sidecar["outcomes"][target] == states[after]
    assert compare(left, REFERENCE, right, CANDIDATE, real_pytest_run["oracle"]) == expected
    assert output(capsys)["additional_failure_reports"] == ({target: additional} if additional else {})


def test_real_pytest_counts_additional_report_alongside_failure_phase_migration(real_pytest_run, capsys):
    run = real_pytest_run["run"]
    left, before, left_exit = run("reference", REFERENCE, mode="setup_error")
    right, after, right_exit = run("candidate", CANDIDATE, mode="fail_teardown_error")
    target = real_pytest_run["module"].name + "::test_parametrizado[alvo]"
    assert left_exit == right_exit == 1
    assert before["outcomes"][target] == after["outcomes"][target] == "error"
    assert before["phase_outcomes"][target] == {"setup": "failed", "teardown": "passed"}
    assert after["phase_outcomes"][target] == {"setup": "passed", "call": "failed", "teardown": "failed"}
    assert before["terminal_counts"]["error"] == after["terminal_counts"]["error"] == 1
    assert before["terminal_counts"].get("failed", 0) == 0
    assert after["terminal_counts"]["failed"] == 1

    assert compare(left, REFERENCE, right, CANDIDATE, real_pytest_run["oracle"]) == 1
    verdict = output(capsys)
    assert verdict["new_phase_failures"] == {}
    assert verdict["unconfirmed_phase_changes"] == [target]
    assert verdict["additional_failure_reports"] == {target: {"failed": 1}}


@pytest.mark.parametrize(("before_mode", "after_mode", "before_call", "after_call", "expected"), [
    ("pass", "fail", "xpassed_strict", "failed", 2),
    ("fail", "strict_xpass_additional", "failed", "xpassed_strict", 1),
])
def test_real_pytest_discloses_changed_failure_kind_in_same_phase(
    real_pytest_run, capsys, before_mode, after_mode, before_call, after_call, expected,
):
    class StrictOutcome:
        def pytest_collection_modifyitems(self, items):
            for item in items:
                if item.name == "test_parametrizado[alvo]":
                    item.add_marker(pytest.mark.xfail(strict=True, raises=ValueError, reason="known value error"))

        @pytest.fixture(autouse=True)
        def cleanup(self, request):
            yield
            if request.node.name in ("test_parametrizado[alvo]", "test_sentinela"):
                raise RuntimeError("persistent synthetic teardown error")

    run = real_pytest_run["run"]
    plugin = StrictOutcome()
    left, before, left_exit = run("reference", REFERENCE, mode=before_mode, plugins=[plugin])
    right, after, right_exit = run("candidate", CANDIDATE, mode=after_mode, plugins=[plugin])
    module = real_pytest_run["module"].name
    target = f"{module}::test_parametrizado[alvo]"
    sentinel = f"{module}::test_sentinela"
    assert left_exit == right_exit == 1
    assert before["outcomes"][target] == after["outcomes"][target] == "error"
    assert before["phase_outcomes"][target] == {"setup": "passed", "call": before_call, "teardown": "failed"}
    assert after["phase_outcomes"][target] == {"setup": "passed", "call": after_call, "teardown": "failed"}

    assert compare(left, REFERENCE, right, CANDIDATE, real_pytest_run["oracle"]) == expected
    verdict = output(capsys)
    assert verdict["reference"]["failure_reports"][target] == verdict["candidate"]["failure_reports"][target] == {
        "failed": 1, "error": 1,
    }
    assert verdict["unconfirmed_phase_changes"] == [target]
    assert verdict["additional_failure_reports"] == ({sentinel: {"failed": 1}} if expected == 1 else {})


@pytest.mark.parametrize(("before", "after", "status", "exit_code", "expected"), [
    ("teardown_skip", "setup_skip", "skipped", 0, 2),
    ("teardown_xfail", "setup_xfail", "xfailed", 0, 2),
    ("setup_error", "teardown_error", "error", 1, 2),
    ("teardown_error", "skip_teardown_error", "error", 1, 2),
    ("setup_skip", "setup_skip", "skipped", 0, 0),
    ("teardown_error", "teardown_error", "error", 1, 0),
    ("setup_skip", "pass", "skipped", 0, 0),
])
def test_real_pytest_discloses_lost_call_coverage_or_changed_failure_phase(
    real_pytest_run, capsys, before, after, status, exit_code, expected,
):
    run = real_pytest_run["run"]
    left, before_details, left_exit = run("base", REFERENCE, mode=before)
    right, after_details, right_exit = run("candidate", CANDIDATE, mode=after)
    target = real_pytest_run["module"].name + "::test_parametrizado[alvo]"
    assert left_exit == right_exit == exit_code
    assert before_details["outcomes"][target] == status
    assert after_details["outcomes"][target] == ("passed" if after == "pass" else status)
    assert compare(left, REFERENCE, right, CANDIDATE, real_pytest_run["oracle"]) == expected
    verdict = output(capsys)
    assert verdict["unconfirmed_phase_changes"] == ([target] if expected == 2 else [])


@pytest.mark.parametrize(("before", "after", "expected"), [
    ("failed", "passed", 0),
    ("failed", "failed", 2),
    ("passed", "passed", 2),
    ("passed", "failed", 1),
])
def test_operator_can_require_resolution_of_a_frozen_test_id(tmp_path, oracle, capsys, before, after, expected):
    left = receipt(tmp_path, "base", REFERENCE, oracle, outcomes={FAILED: before, PASSED: "passed"})
    right = receipt(tmp_path, "candidate", CANDIDATE, oracle, outcomes={FAILED: after, PASSED: "passed"})
    args = ["--reference", REFERENCE, "--candidate", CANDIDATE, "--oracle", str(oracle),
            "--require-resolved", FAILED, str(left), str(right)]
    assert main(args) == expected
    assert output(capsys)["unmet_required_resolutions"] == ([] if expected == 0 else [FAILED])


def test_real_pytest_can_require_distinct_revisions_for_promotion(real_pytest_run, capsys):
    run = real_pytest_run["run"]
    left, _, left_exit = run("reference", REFERENCE, mode="fail")
    same, _, same_exit = run("also_reference", REFERENCE)
    distinct, _, distinct_exit = run("candidate", CANDIDATE)
    assert (left_exit, same_exit, distinct_exit) == (1, 0, 0)
    required = real_pytest_run["module"].name + "::test_parametrizado[alvo]"
    args = ["--reference", REFERENCE, "--oracle", str(real_pytest_run["oracle"]), "--require-phase-evidence"]
    same_args = [*args, "--candidate", REFERENCE, str(left), str(same)]
    assert main(same_args) == 0
    assert output(capsys)["resolved_failures"] == [required]

    promotion = ["--require-distinct-revisions", "--require-resolved", required]
    assert main([*promotion, *same_args]) == 2
    captured = capsys.readouterr()
    assert not captured.out
    assert "revisões distintas" in captured.err

    assert main([*promotion, *args, "--candidate", CANDIDATE, str(left), str(distinct)]) == 0
    assert output(capsys)["resolved_failures"] == [required]


@pytest.mark.parametrize(("before", "after", "additional"), [
    ("pass", "fail", "failed"),
    ("pass", "setup_error", "error"),
    ("fail", "fail", None),
    ("fail", "pass", None),
], ids=["new-assertion", "second-fixture-error", "same-two-reports", "assertion-recovered"])
def test_real_pytest_counts_failures_under_a_persistent_teardown_error(real_pytest_run, capsys, before, after, additional):
    class BrokenCleanup:
        @pytest.fixture(autouse=True)
        def cleanup(self, request):
            yield
            if request.node.name == "test_parametrizado[alvo]":
                raise RuntimeError("persistent synthetic teardown error")

    run = real_pytest_run["run"]
    plugin = BrokenCleanup()
    left, old, left_exit = run("base", REFERENCE, mode=before, plugins=[plugin])
    right, new, right_exit = run("candidato", CANDIDATE, mode=after, plugins=[plugin])
    target = real_pytest_run["module"].name + "::test_parametrizado[alvo]"
    assert left_exit == right_exit == 1
    assert old["outcomes"][target] == new["outcomes"][target] == "error"
    assert compare(left, REFERENCE, right, CANDIDATE, real_pytest_run["oracle"]) == (1 if additional else 0)
    result = output(capsys)
    assert result.get("additional_failure_reports", {}) == ({target: {additional: 1}} if additional else {})
    assert result["shared_failures"] == [target]
    assert result["resolved_failures"] == []


def test_moved_assertion_is_detected_with_unchanged_suite_totals(tmp_path, oracle, capsys):
    def arm(name, commit, failing_call):
        return receipt(tmp_path, name, commit, oracle, outcomes={FAILED: "error", PASSED: "error"},
                       reported=[(failing_call, "failed"), (FAILED, "error"), (PASSED, "error")],
                       summary="1 failed, 2 errors in 0.42s",
                       sidecar_overrides={"terminal_counts": {"failed": 1, "error": 2}})

    left = arm("base", REFERENCE, FAILED)
    right = arm("candidato", CANDIDATE, PASSED)
    assert compare(left, REFERENCE, right, CANDIDATE, oracle) == 1
    result = output(capsys)
    assert result["additional_failure_reports"] == {PASSED: {"failed": 1}}
    assert result["resolved_failures"] == []


@pytest.mark.parametrize(("mode", "expected"), [("unittest_call_failure", 1), ("pass", 0)])
def test_real_pytest_detects_new_call_failure_when_subtest_recovers(real_pytest_run, capsys, mode, expected):
    if int(pytest.__version__.split(".", 1)[0]) < 9:
        pytest.skip("pytest 9 provides built-in unittest subtest reports")

    class BrokenCleanup:
        @pytest.fixture(autouse=True)
        def cleanup(self, request):
            yield
            if request.node.name == "test_unittest":
                raise RuntimeError("persistent synthetic teardown error")

    run = real_pytest_run["run"]
    cleanup = BrokenCleanup()
    left, before, left_exit = run("reference", REFERENCE, subtest="fail", plugins=[cleanup])
    right, after, right_exit = run("candidate", CANDIDATE, mode=mode, subtest="pass", plugins=[cleanup])
    target = real_pytest_run["module"].name + "::TestPai::test_unittest"
    assert left_exit == right_exit == 1
    assert before["outcomes"][target] == after["outcomes"][target] == "error"
    assert before["phase_outcomes"][target] == {"setup": "passed", "call": "passed", "teardown": "failed"}
    assert after["phase_outcomes"][target] == {
        "setup": "passed", "call": "failed" if expected else "passed", "teardown": "failed",
    }
    assert before["subtest_outcomes"][target] == ["failed"]
    assert after["subtest_outcomes"][target] == ["passed"]
    assert before["terminal_counts"]["failed"] == 1
    assert after["terminal_counts"].get("failed", 0) == expected

    args = ["--reference", REFERENCE, "--candidate", CANDIDATE, "--oracle", str(real_pytest_run["oracle"]),
            "--require-phase-evidence", str(left), str(right)]
    assert main(args) == expected
    result = output(capsys)
    assert result["new_phase_failures"] == ({target: {"call": "failed"}} if expected else {})
    assert result["additional_failure_reports"] == {}
    assert result["unconfirmed_phase_changes"] == []


@pytest.mark.parametrize("before", ["fail", "pass"])
def test_real_pytest_missing_parametrized_id_is_inconclusive(real_pytest_run, capsys, before):
    run = real_pytest_run["run"]
    left, old, _ = run("base", REFERENCE, mode=before)
    right, new, _ = run("candidato", CANDIDATE, cases=("outro",))
    target = real_pytest_run["module"].name + "::test_parametrizado[alvo]"
    assert target in old["collected"]
    assert target not in new["collected"]
    assert compare(left, REFERENCE, right, CANDIDATE, real_pytest_run["oracle"]) == 2
    observed = output(capsys)
    assert target in observed["removed_tests"]
    assert target not in observed.get("resolved_failures", [])


def test_real_pytest_deselection_is_inconclusive(real_pytest_run):
    run = real_pytest_run["run"]
    left, _, _ = run("base", REFERENCE)
    right, sidecar, code = run("candidato", CANDIDATE, extra_args=("-k", "sentinela"))
    sentinel = real_pytest_run["module"].name + "::test_sentinela"
    assert code == 0
    assert sidecar["outcomes"][sentinel] == "passed"
    assert compare(left, REFERENCE, right, CANDIDATE, real_pytest_run["oracle"]) == 2


def test_real_pytest_changed_assertion_cannot_bypass_oracle_with_same_nodeid(real_pytest_run):
    run = real_pytest_run["run"]
    left, old, _ = run("base", REFERENCE)
    module = real_pytest_run["module"]
    original = module.read_bytes()
    assert b'assert mode != "fail"' in original
    module.write_bytes(original.replace(b'assert mode != "fail"', b'assert mode not in ("fail",)'))
    right, new, _ = run("candidato", CANDIDATE)
    target = module.name + "::test_parametrizado[alvo]"
    assert target in old["collected"] and target in new["collected"]
    assert old["files"][module.name] != new["files"][module.name]
    assert compare(left, REFERENCE, right, CANDIDATE, real_pytest_run["oracle"]) == 2


def test_real_pytest_labeled_unittest_subtest_must_reappear_to_resolve(real_pytest_run, capsys):
    if int(pytest.__version__.split(".", 1)[0]) < 9:
        pytest.skip("pytest 9 provides built-in unittest subtest reports")
    run = real_pytest_run["run"]
    left, _, left_exit = run("base", REFERENCE, subtest="fail")
    fixed, _, fixed_exit = run("corrigido", CANDIDATE, subtest="pass")
    absent, absent_sidecar, absent_exit = run("ausente", CANDIDATE, subtest="absent")
    parent = real_pytest_run["module"].name + "::TestPai::test_unittest"
    assert (left_exit, fixed_exit, absent_exit) == (1, 0, 0)
    assert absent_sidecar["outcomes"][parent] == "passed"
    assert compare(left, REFERENCE, fixed, CANDIDATE, real_pytest_run["oracle"]) == 0
    assert parent in output(capsys)["resolved_failures"]
    assert compare(left, REFERENCE, absent, CANDIDATE, real_pytest_run["oracle"]) == 2
    captured = capsys.readouterr().out.strip()
    if captured:
        try:
            result = json.loads(captured)
        except json.JSONDecodeError:
            pass
        else:
            assert parent not in result.get("resolved_failures", [])


@pytest.mark.parametrize(("before", "after", "expected", "new_label"), [
    ({"frete": "fail", "saldo": "pass"}, {"frete": "pass", "saldo": "fail"}, 1, "saldo"),
    ({"frete": "fail"}, {"frete": "fail", "saldo": "fail"}, 1, "saldo"),
    ({"frete": "fail", "saldo": "pass"}, {"saldo": "pass", "frete": "fail"}, 0, None),
    ({"frete": "fail", "saldo": "pass"}, {"frete": "pass", "saldo": "pass"}, 0, None),
], ids=["failure-moved", "another-failure", "same-failure-reordered", "all-pass"])
def test_real_pytest_compares_each_labeled_subtest(real_pytest_run, capsys, before, after, expected, new_label):
    if int(pytest.__version__.split(".", 1)[0]) < 9:
        pytest.skip("pytest 9 provides built-in unittest subtest reports")
    run = real_pytest_run["run"]
    left, _, left_code = run("base", REFERENCE, subtest=before)
    right, _, right_code = run("candidato", CANDIDATE, subtest=after)
    assert left_code == 1 and right_code == int("fail" in after.values())
    assert compare(left, REFERENCE, right, CANDIDATE, real_pytest_run["oracle"]) == expected
    result = output(capsys)
    parent = real_pytest_run["module"].name + "::TestPai::test_unittest"
    if new_label:
        changed = result["new_subtest_failures"][parent]
        assert len(changed) == 1 and new_label in changed[0]
        assert parent not in result["resolved_failures"]
    elif right_code:
        assert parent in result["shared_failures"]
    else:
        assert parent in result["resolved_failures"]


def test_legacy_shared_failure_with_subtest_names_only_is_inconclusive(tmp_path, oracle):
    items = {FAILED: "failed", PASSED: "passed"}
    names = {"subtests": {FAILED: ["frete", "saldo"]}}
    left = receipt(tmp_path, "base", REFERENCE, oracle, outcomes=items, sidecar_overrides=names)
    right = receipt(tmp_path, "candidato", CANDIDATE, oracle, outcomes=items, sidecar_overrides=names)
    assert compare(left, REFERENCE, right, CANDIDATE, oracle) == 2


@pytest.mark.parametrize(("before", "after", "expected"), [
    ([["peso", "fail"], ["peso", "pass"]], [["peso", "pass"], ["peso", "fail"]], 2),
    ([["peso", "fail"], ["peso", "pass"]], [["peso", "fail"], ["peso", "fail"]], 1),
    ({"peso": "fail", "unidade": "pass"}, {"peso": "fail", "unidade": "skip"}, 2),
], ids=["ambiguous-duplicates", "more-duplicate-failures", "lost-subtest-under-failing-parent"])
def test_real_pytest_subtest_coverage_under_a_failing_parent(real_pytest_run, before, after, expected):
    if int(pytest.__version__.split(".", 1)[0]) < 9:
        pytest.skip("pytest 9 provides built-in unittest subtest reports")
    run = real_pytest_run["run"]
    left, _, left_code = run("base", REFERENCE, subtest=before)
    right, _, right_code = run("candidato", CANDIDATE, subtest=after)
    assert left_code == right_code == 1
    assert compare(left, REFERENCE, right, CANDIDATE, real_pytest_run["oracle"]) == expected


@pytest.mark.parametrize(("before", "after", "distinct", "required", "expected"), [
    ([('freight', 12), ('tax', 6)], [('discount', 4), ('tax', 6)], False, True, 2),
    ([('freight', 12), ('tax', 5)], [('discount', 4), ('insurance', 8)], False, True, 2),
    ([('freight', 12), ('tax', None)], [('discount', 4), ('insurance', 8)], False, True, 2),
    ([('freight', 12)], [('discount', 4), ('tax', 6)], False, True, 2),
    ([('freight', 12), ('tax', 6)], [('freight', 15), ('tax', 6)], True, True, 0),
    ([('freight', 15), ('tax', 6)], [('freight', 15), ('tax', 6)], False, False, 0),
], ids=["substituted-case", "both-failures-substituted", "failure-and-skip-substituted", "duplicated-label-on-candidate",
        "distinct-cases-fixed", "stable-duplicate-labels"])
def test_real_pytest_required_recovery_of_dynamic_subtests(real_pytest_run, capsys, before, after, distinct,
                                                           required, expected):
    if int(pytest.__version__.split(".", 1)[0]) < 9:
        pytest.skip("pytest 9 provides built-in unittest subtest reports")
    run = real_pytest_run["run"]
    left, before_detail, left_code = run("base", REFERENCE, prices=before, distinct_prices=distinct)
    right, after_detail, right_code = run("candidato", CANDIDATE, prices=after, distinct_prices=distinct)
    parent = real_pytest_run["module"].name + "::TestPai::test_unittest"
    assert left_code == int(required) and right_code == 0
    assert before_detail["complete"] and after_detail["complete"]
    labels = before_detail["subtests"][parent]
    candidate_labels = after_detail["subtests"][parent]
    assert len(labels) == len(before) and len(candidate_labels) == len(after)
    assert set(labels) == set(candidate_labels)
    assert len(set(labels)) == (len(before) if distinct else 1)

    args = ["--reference", REFERENCE, "--candidate", CANDIDATE, "--oracle", str(real_pytest_run["oracle"]),
            "--require-phase-evidence", str(left), str(right)]
    if required:
        args.extend(["--require-resolved", parent])
    exit_code = main(args)
    result = output(capsys)
    resolved = [parent] if required and expected == 0 else []
    assert (exit_code, result["resolved_failures"]) == (expected, resolved)
    assert result["ambiguous_subtests"] == ({parent: labels[:1]} if expected == 2 else {})
    assert result["unmet_required_resolutions"] == ([parent] if expected == 2 else [])
    assert result["missing_subtests"] == {}


@pytest.mark.parametrize("states", [{FAILED: []}, {FAILED: ["unknown"]}, {PASSED: ["passed"]},
                                    {FAILED: ["failed"]}, {FAILED: ["skipped"]}])
def test_subtest_evidence_must_agree_with_labels_and_parent(tmp_path, oracle, states):
    labels = {"subtests": {FAILED: ["valor"]}}
    left = receipt(tmp_path, "base", REFERENCE, oracle, sidecar_overrides=labels)
    right = receipt(tmp_path, "candidato", CANDIDATE, oracle,
                    sidecar_overrides={**labels, "subtest_outcomes": states})
    assert compare(left, REFERENCE, right, CANDIDATE, oracle) == 2


def test_historical_all_passed_subtests_remain_comparable(tmp_path, oracle):
    labels = {"subtests": {FAILED: ["valor"]}}
    left = receipt(tmp_path, "base", REFERENCE, oracle, sidecar_overrides=labels)
    right = receipt(tmp_path, "candidato", CANDIDATE, oracle, sidecar_overrides=labels)
    assert compare(left, REFERENCE, right, CANDIDATE, oracle) == 0
