"""Contract tests for comparing independently attested pytest runs."""
import hashlib

import pytest

from tests.benchmark_support import (
    BASE_TEST, CANDIDATE, COLLECTOR_SHA, EXTRA, FAILED, FILES, NEW_ID, NEW_TEST, OLD, PASSED, REFERENCE,
    compare, main, make_oracle, output, receipt,
)
from tests.benchmark_support import oracle as oracle


def test_latest_reference_exposes_reintroduced_failure_and_only_new_modules(tmp_path, oracle, capsys):
    old_outcomes = {FAILED: "failed", PASSED: "passed", EXTRA: "passed"}
    reference_outcomes = {FAILED: "passed", PASSED: "passed", EXTRA: "passed", NEW_ID: "passed"}
    candidate_outcomes = {**reference_outcomes, FAILED: "failed"}
    old = receipt(tmp_path, "original", OLD, oracle, outcomes=old_outcomes)
    reference = receipt(
        tmp_path, "validado", REFERENCE, oracle,
        tests=(BASE_TEST, NEW_TEST), outcomes=reference_outcomes,
    )
    candidate = receipt(
        tmp_path, "candidato", CANDIDATE, oracle,
        tests=(BASE_TEST, NEW_TEST), outcomes=candidate_outcomes,
    )

    assert compare(old, OLD, candidate, CANDIDATE, oracle) == 0
    historical = output(capsys)
    assert historical["added_test_modules"] == [NEW_TEST]
    assert historical["added_tests"] == [NEW_ID]
    assert historical["shared_failures"] == [FAILED]

    assert compare(reference, REFERENCE, candidate, CANDIDATE, oracle) == 1
    incremental = output(capsys)
    assert incremental["reference"]["commit"] == REFERENCE
    assert incremental["candidate"]["commit"] == CANDIDATE
    assert incremental["new_failures"] == [FAILED]
    assert incremental["added_test_modules"] == []

    assert compare(old, OLD, reference, REFERENCE, oracle) == 0
    fixed = output(capsys)
    assert fixed["resolved_failures"] == [FAILED]
    assert fixed["new_failures"] == []


@pytest.mark.parametrize("problem", ["reference_sha", "candidate_sha", "missing_module", "changed_log", "partial"])
def test_incomparable_runs_produce_no_approval(tmp_path, oracle, problem):
    full_outcomes = {FAILED: "passed", PASSED: "passed", NEW_ID: "passed"}
    base = receipt(
        tmp_path, "base", REFERENCE, oracle,
        tests=(BASE_TEST, NEW_TEST), outcomes=full_outcomes,
    )
    missing = problem == "missing_module"
    modules = (BASE_TEST,) if missing else (BASE_TEST, NEW_TEST)
    outcomes = {FAILED: "passed", PASSED: "passed"} if missing else full_outcomes
    candidate = receipt(
        tmp_path, "candidato", CANDIDATE, oracle, tests=modules, outcomes=outcomes,
        prefix="stopping after 1 failures" if problem == "partial" else "",
    )
    if problem == "changed_log":
        candidate.with_suffix(".log").write_bytes(b"3 passed in 0.10s\n")
    assert compare(
        base, OLD if problem == "reference_sha" else REFERENCE,
        candidate, OLD if problem == "candidate_sha" else CANDIDATE, oracle,
    ) == 2


def test_historical_windows_log_keeps_both_hashes(tmp_path, oracle, capsys):
    left = receipt(tmp_path, "base", REFERENCE, oracle)
    right = receipt(tmp_path, "candidato", CANDIDATE, oracle, newline="\r\n")
    path = right.with_suffix(".log")
    path.write_bytes(path.read_bytes().replace(b"\r\n", b"\r\r\n"))
    assert compare(left, REFERENCE, right, CANDIDATE, oracle) == 0
    observed = output(capsys)["candidate"]
    assert observed["hash_representation"] == "before_windows_newline_translation"
    assert observed["stored_log_sha256"] != observed["declared_log_sha256"]


@pytest.mark.parametrize("state", ["failed", "error", "xpassed_strict"])
def test_all_failures_are_compared_in_both_directions(tmp_path, oracle, capsys, state):
    left = receipt(tmp_path, "base", REFERENCE, oracle, outcomes={FAILED: "passed"})
    right = receipt(tmp_path, "candidato", CANDIDATE, oracle, outcomes={FAILED: state})
    assert compare(left, REFERENCE, right, CANDIDATE, oracle) == 1
    assert output(capsys)["new_failures"] == [FAILED]
    assert compare(right, CANDIDATE, left, REFERENCE, oracle) == 0
    assert output(capsys)["resolved_failures"] == [FAILED]


@pytest.mark.parametrize("partial", ["base", "candidato"])
def test_deselected_cases_make_either_run_inconclusive(tmp_path, oracle, partial):
    summary = "2 passed, 1 deselected in 0.42s"
    outcomes = {FAILED: "passed", PASSED: "passed"}
    left = receipt(
        tmp_path, "base", REFERENCE, oracle, outcomes=outcomes,
        summary=summary if partial == "base" else None,
    )
    right = receipt(
        tmp_path, "candidato", CANDIDATE, oracle, outcomes=outcomes,
        summary=summary if partial == "candidato" else None,
    )
    assert compare(left, REFERENCE, right, CANDIDATE, oracle) == 2


@pytest.mark.parametrize("state", ["passed", "skipped", "xfailed", "xpassed"])
def test_unchanged_nonfailure_outcomes_are_comparable(tmp_path, oracle, capsys, state):
    outcomes = {FAILED: state, PASSED: "passed"}
    left = receipt(tmp_path, "base", REFERENCE, oracle, outcomes=outcomes)
    right = receipt(tmp_path, "candidato", CANDIDATE, oracle, outcomes=outcomes)
    assert compare(left, REFERENCE, right, CANDIDATE, oracle) == 0
    assert output(capsys)["new_failures"] == []


def test_two_suites_with_only_skipped_tests_are_inconclusive(tmp_path, oracle):
    left = receipt(tmp_path, "base", REFERENCE, oracle, outcomes={FAILED: "skipped"})
    right = receipt(tmp_path, "candidato", CANDIDATE, oracle, outcomes={FAILED: "skipped"})
    assert compare(left, REFERENCE, right, CANDIDATE, oracle) == 2


@pytest.mark.parametrize("state", ["failed", "error", "xpassed_strict"])
def test_unchanged_failures_remain_shared(tmp_path, oracle, capsys, state):
    left = receipt(tmp_path, "base", REFERENCE, oracle, outcomes={FAILED: state})
    right = receipt(tmp_path, "candidato", CANDIDATE, oracle, outcomes={FAILED: state})
    assert compare(left, REFERENCE, right, CANDIDATE, oracle) == 0
    assert output(capsys)["shared_failures"] == [FAILED]


@pytest.mark.parametrize("failure", ["failed", "error", "xpassed_strict"])
@pytest.mark.parametrize("nonpassing", ["skipped", "xfailed", "xpassed"])
def test_failure_cannot_be_resolved_by_a_nonpassing_outcome(tmp_path, oracle, failure, nonpassing):
    left = receipt(tmp_path, "base", REFERENCE, oracle, outcomes={FAILED: failure, PASSED: "passed"})
    right = receipt(tmp_path, "candidato", CANDIDATE, oracle, outcomes={FAILED: nonpassing, PASSED: "passed"})
    assert compare(left, REFERENCE, right, CANDIDATE, oracle) == 2


@pytest.mark.parametrize("state", ["skipped", "xfailed", "xpassed"])
def test_losing_a_previously_passed_outcome_is_inconclusive(tmp_path, oracle, state):
    left = receipt(tmp_path, "base", REFERENCE, oracle, outcomes={FAILED: "passed", PASSED: "passed"})
    right = receipt(tmp_path, "candidato", CANDIDATE, oracle, outcomes={FAILED: state, PASSED: "passed"})
    assert compare(left, REFERENCE, right, CANDIDATE, oracle) == 2


def test_new_passing_id_is_reported_and_can_be_compared(tmp_path, oracle, capsys):
    left = receipt(tmp_path, "base", REFERENCE, oracle, outcomes={PASSED: "passed"})
    right = receipt(
        tmp_path, "candidato", CANDIDATE, oracle,
        outcomes={PASSED: "passed", EXTRA: "passed"},
    )
    assert compare(left, REFERENCE, right, CANDIDATE, oracle) == 0
    observed = output(capsys)
    assert observed["added_tests"] == [EXTRA]
    assert observed["removed_tests"] == []


@pytest.mark.parametrize("previous", ["passed", "failed", "error", "xpassed_strict"])
def test_missing_id_is_reported_and_never_counted_as_resolved(tmp_path, oracle, capsys, previous):
    left = receipt(
        tmp_path, "base", REFERENCE, oracle,
        outcomes={FAILED: previous, PASSED: "passed"},
    )
    right = receipt(tmp_path, "candidato", CANDIDATE, oracle, outcomes={PASSED: "passed"})
    assert compare(left, REFERENCE, right, CANDIDATE, oracle) == 2
    observed = output(capsys)
    assert observed["removed_tests"] == [FAILED]
    assert observed["added_tests"] == []
    assert FAILED not in observed.get("resolved_failures", [])


def test_renamed_id_reports_both_sides_and_does_not_resolve_failure(tmp_path, oracle, capsys):
    left = receipt(tmp_path, "base", REFERENCE, oracle, outcomes={FAILED: "failed", PASSED: "passed"})
    right = receipt(tmp_path, "candidato", CANDIDATE, oracle, outcomes={EXTRA: "passed", PASSED: "passed"})
    assert compare(left, REFERENCE, right, CANDIDATE, oracle) == 2
    observed = output(capsys)
    assert observed["removed_tests"] == [FAILED]
    assert observed["added_tests"] == [EXTRA]
    assert FAILED not in observed.get("resolved_failures", [])


@pytest.mark.parametrize("missing", ["reference", "candidate", "both"])
def test_legacy_receipts_without_outcome_sidecars_are_inconclusive(tmp_path, oracle, missing):
    left = receipt(tmp_path, "base", REFERENCE, oracle)
    right = receipt(tmp_path, "candidato", CANDIDATE, oracle)
    if missing in ("reference", "both"):
        left.with_suffix(".outcomes.json").unlink()
    if missing in ("candidate", "both"):
        right.with_suffix(".outcomes.json").unlink()
    assert compare(left, REFERENCE, right, CANDIDATE, oracle) == 2


def test_oracle_argument_is_required_even_when_receipts_exist(tmp_path, oracle):
    left = receipt(tmp_path, "base", REFERENCE, oracle)
    right = receipt(tmp_path, "candidato", CANDIDATE, oracle)
    try:
        code = main(["--reference", REFERENCE, "--candidate", CANDIDATE, str(left), str(right)])
    except SystemExit as exc:
        code = exc.code
    assert code == 2


@pytest.mark.parametrize("marker", ["missing", "wrong", "after"])
def test_log_must_bind_sidecar_bytes_before_summary(tmp_path, oracle, marker):
    left = receipt(tmp_path, "base", REFERENCE, oracle)
    right = receipt(tmp_path, "candidato", CANDIDATE, oracle, marker=marker)
    assert compare(left, REFERENCE, right, CANDIDATE, oracle) == 2


def test_sidecar_whitespace_tampering_breaks_the_log_digest(tmp_path, oracle):
    left = receipt(tmp_path, "base", REFERENCE, oracle)
    right = receipt(tmp_path, "candidato", CANDIDATE, oracle)
    sidecar = right.with_suffix(".outcomes.json")
    sidecar.write_bytes(sidecar.read_bytes() + b" \n")
    assert compare(left, REFERENCE, right, CANDIDATE, oracle) == 2


@pytest.mark.parametrize("raw_sidecar", [b"{invalid json", b"null\n", b"[]\n"])
def test_malformed_sidecar_is_inconclusive_even_when_its_bytes_are_bound(tmp_path, oracle, raw_sidecar):
    left = receipt(tmp_path, "base", REFERENCE, oracle)
    right = receipt(tmp_path, "candidato", CANDIDATE, oracle, raw_sidecar=raw_sidecar)
    assert compare(left, REFERENCE, right, CANDIDATE, oracle) == 2


def test_oracle_whitespace_tampering_breaks_both_sidecar_digests(tmp_path, oracle):
    left = receipt(tmp_path, "base", REFERENCE, oracle)
    right = receipt(tmp_path, "candidato", CANDIDATE, oracle)
    oracle.write_bytes(oracle.read_bytes() + b" \n")
    assert compare(left, REFERENCE, right, CANDIDATE, oracle) == 2


@pytest.mark.parametrize("raw_oracle", [b"{invalid json", b"null\n", b"[]\n"])
def test_malformed_oracle_is_inconclusive_even_when_its_bytes_are_bound(tmp_path, raw_oracle):
    oracle = tmp_path / "oracle.json"
    oracle.write_bytes(raw_oracle)
    left = receipt(tmp_path, "base", REFERENCE, oracle)
    right = receipt(tmp_path, "candidato", CANDIDATE, oracle)
    assert compare(left, REFERENCE, right, CANDIDATE, oracle) == 2


def test_missing_oracle_is_inconclusive(tmp_path, oracle):
    left = receipt(tmp_path, "base", REFERENCE, oracle)
    right = receipt(tmp_path, "candidato", CANDIDATE, oracle)
    oracle.unlink()
    assert compare(left, REFERENCE, right, CANDIDATE, oracle) == 2


@pytest.mark.parametrize("side", ["reference", "candidate"])
def test_missing_log_is_inconclusive(tmp_path, oracle, side):
    left = receipt(tmp_path, "base", REFERENCE, oracle)
    right = receipt(tmp_path, "candidato", CANDIDATE, oracle)
    (left if side == "reference" else right).with_suffix(".log").unlink()
    assert compare(left, REFERENCE, right, CANDIDATE, oracle) == 2


@pytest.mark.parametrize("field", [
    "version", "commit", "oracle_sha256", "collector_sha256", "files",
    "collected", "outcomes", "complete", "exit_code",
])
def test_each_sidecar_field_is_required(tmp_path, oracle, field):
    left = receipt(tmp_path, "base", REFERENCE, oracle)
    right = receipt(
        tmp_path, "candidato", CANDIDATE, oracle, drop_sidecar_fields=(field,),
    )
    assert compare(left, REFERENCE, right, CANDIDATE, oracle) == 2


@pytest.mark.parametrize("overrides", [
    {"version": 2},
    {"commit": OLD},
    {"oracle_sha256": "0" * 64},
    {"collector_sha256": "0" * 64},
    {"files": {**FILES, BASE_TEST: "0" * 64}},
    {"collected": [FAILED, PASSED, EXTRA, EXTRA]},
    {"collected": [FAILED, PASSED]},
    {"outcomes": {FAILED: "passed", PASSED: "passed"}},
    {"outcomes": {FAILED: "passed", PASSED: "passed", EXTRA: "unknown"}},
    {"complete": False},
    {"exit_code": 1},
])
def test_invalid_sidecar_is_inconclusive_even_with_a_matching_marker(tmp_path, oracle, overrides):
    left = receipt(tmp_path, "base", REFERENCE, oracle)
    right = receipt(tmp_path, "candidato", CANDIDATE, oracle, sidecar_overrides=overrides)
    assert compare(left, REFERENCE, right, CANDIDATE, oracle) == 2


@pytest.mark.parametrize("overrides", [
    {"collector_sha256": "0" * 64},
    {"files": {**FILES, BASE_TEST: hashlib.sha256(b"def test_selecao():\n    assert 0 == 1\n").hexdigest()}},
])
def test_two_matching_sidecars_cannot_override_the_independent_oracle(tmp_path, oracle, overrides):
    left = receipt(tmp_path, "base", REFERENCE, oracle, sidecar_overrides=overrides)
    right = receipt(tmp_path, "candidato", CANDIDATE, oracle, sidecar_overrides=overrides)
    assert compare(left, REFERENCE, right, CANDIDATE, oracle) == 2


@pytest.mark.parametrize("oracle_data", [
    {"collector_sha256": COLLECTOR_SHA, "files": FILES},
    {"version": 2, "collector_sha256": COLLECTOR_SHA, "files": FILES},
    {"version": 1, "files": FILES},
    {"version": 1, "collector_sha256": "invalid", "files": FILES},
    {"version": 1, "collector_sha256": COLLECTOR_SHA},
    {"version": 1, "collector_sha256": COLLECTOR_SHA, "files": {BASE_TEST: "invalid"}},
])
def test_invalid_oracle_is_inconclusive_even_when_its_bytes_are_bound(tmp_path, oracle_data):
    oracle = make_oracle(tmp_path, oracle_data)
    left = receipt(tmp_path, "base", REFERENCE, oracle)
    right = receipt(tmp_path, "candidato", CANDIDATE, oracle)
    assert compare(left, REFERENCE, right, CANDIDATE, oracle) == 2


@pytest.mark.parametrize("reported", [
    [],
    [(PASSED, "failed")],
    [(FAILED, "error")],
])
def test_failed_outcome_requires_a_matching_failed_log_line(tmp_path, oracle, reported):
    left = receipt(tmp_path, "base", REFERENCE, oracle, outcomes={FAILED: "passed"})
    right = receipt(
        tmp_path, "candidato", CANDIDATE, oracle,
        outcomes={FAILED: "failed"}, reported=reported,
    )
    assert compare(left, REFERENCE, right, CANDIDATE, oracle) == 2


@pytest.mark.parametrize("reported", [
    [],
    [(PASSED, "error")],
    [(FAILED, "failed")],
])
def test_error_outcome_requires_a_matching_error_log_line(tmp_path, oracle, reported):
    left = receipt(tmp_path, "base", REFERENCE, oracle, outcomes={FAILED: "passed"})
    right = receipt(
        tmp_path, "candidato", CANDIDATE, oracle,
        outcomes={FAILED: "error"}, reported=reported,
    )
    assert compare(left, REFERENCE, right, CANDIDATE, oracle) == 2


def test_log_must_not_report_a_failure_absent_from_outcomes(tmp_path, oracle):
    left = receipt(tmp_path, "base", REFERENCE, oracle, outcomes={FAILED: "passed"})
    right = receipt(
        tmp_path, "candidato", CANDIDATE, oracle,
        outcomes={FAILED: "passed"}, reported=[(FAILED, "failed")],
    )
    assert compare(left, REFERENCE, right, CANDIDATE, oracle) == 2


def test_sidecar_exit_code_must_agree_with_receipt(tmp_path, oracle):
    left = receipt(tmp_path, "base", REFERENCE, oracle)
    right = receipt(
        tmp_path, "candidato", CANDIDATE, oracle, metadata_overrides={"exit_code": 1},
    )
    assert compare(left, REFERENCE, right, CANDIDATE, oracle) == 2


@pytest.mark.parametrize(("state", "invalid_exit"), [
    ("failed", 0), ("error", 0), ("xpassed_strict", 0), ("passed", 1),
    ("skipped", 1), ("xfailed", 1), ("xpassed", 1),
])
def test_exit_codes_must_agree_with_outcomes_even_when_receipts_match(tmp_path, oracle, state, invalid_exit):
    left = receipt(tmp_path, "base", REFERENCE, oracle, outcomes={FAILED: "passed"})
    right = receipt(
        tmp_path, "candidato", CANDIDATE, oracle, outcomes={FAILED: state},
        sidecar_overrides={"exit_code": invalid_exit}, metadata_overrides={"exit_code": invalid_exit},
    )
    assert compare(left, REFERENCE, right, CANDIDATE, oracle) == 2


def test_collected_ids_must_belong_to_declared_modules(tmp_path, oracle):
    left = receipt(tmp_path, "base", REFERENCE, oracle, outcomes={PASSED: "passed"})
    right = receipt(
        tmp_path, "candidato", CANDIDATE, oracle,
        outcomes={PASSED: "passed", NEW_ID: "passed"}, tests=(BASE_TEST,),
    )
    assert compare(left, REFERENCE, right, CANDIDATE, oracle) == 2


def test_declared_module_without_collected_items_is_inconclusive(tmp_path, oracle):
    left = receipt(tmp_path, "base", REFERENCE, oracle)
    right = receipt(tmp_path, "candidato", CANDIDATE, oracle, tests=(BASE_TEST, NEW_TEST))
    assert compare(left, REFERENCE, right, CANDIDATE, oracle) == 2
