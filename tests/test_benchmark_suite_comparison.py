"""Contract tests for comparing independently attested pytest runs."""
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import runpy
import stat
import sys
from types import SimpleNamespace

import pytest


main = runpy.run_path(str(Path(__file__).resolve().parents[1] / "benchmarks/compare_pytest.py"))["main"]
OLD, REFERENCE, CANDIDATE = "1" * 40, "2" * 40, "3" * 40
BASE_TEST = "tests/test_recibo.py"
NEW_TEST = "tests/test_historico.py"
FAILED = BASE_TEST + "::test_selecao"
PASSED = BASE_TEST + "::test_validacao"
EXTRA = BASE_TEST + "::test_extra"
NEW_ID = NEW_TEST + "::test_historico"
COLLECTOR_SHA = hashlib.sha256(b"independent collector fixture v1\n").hexdigest()
FILES = {
    BASE_TEST: hashlib.sha256(b"def test_selecao():\n    assert 1 == 1\n").hexdigest(),
    NEW_TEST: hashlib.sha256(b"def test_historico():\n    assert True\n").hexdigest(),
}
FAILURE_STATES = {"failed", "error", "xpassed_strict"}


def sha256(raw):
    return hashlib.sha256(raw).hexdigest()


def make_oracle(folder, data=None):
    path = folder / "oracle.json"
    if data is None:
        data = {"version": 1, "collector_sha256": COLLECTOR_SHA, "files": FILES}
    path.write_bytes((json.dumps(data, indent=2) + "\n").encode("utf-8"))
    return path


@pytest.fixture
def oracle(tmp_path):
    return make_oracle(tmp_path)


def pytest_summary(outcomes):
    counts = Counter("failed" if state == "xpassed_strict" else state for state in outcomes.values())
    parts = []
    for state in ("failed", "error", "passed", "skipped", "xfailed", "xpassed"):
        if counts[state]:
            label = "errors" if state == "error" and counts[state] != 1 else state
            parts.append(f"{counts[state]} {label}")
    return ", ".join(parts) + " in 0.42s"


def receipt(
    folder,
    name,
    commit,
    oracle_path,
    *,
    outcomes=None,
    tests=(BASE_TEST,),
    summary=None,
    prefix="",
    reported=None,
    marker="before",
    newline="\n",
    sidecar_overrides=None,
    drop_sidecar_fields=(),
    metadata_overrides=None,
    raw_sidecar=None,
):
    if outcomes is None:
        outcomes = {FAILED: "passed", PASSED: "passed", EXTRA: "passed"}
    outcomes = dict(outcomes)
    exit_code = int(any(state in FAILURE_STATES for state in outcomes.values()))
    sidecar = {
        "version": 1,
        "commit": commit,
        "oracle_sha256": sha256(oracle_path.read_bytes()),
        "collector_sha256": COLLECTOR_SHA,
        "files": dict(FILES),
        "collected": list(outcomes),
        "outcomes": outcomes,
        "parameter_digests": {},
        "complete": True,
        "exit_code": exit_code,
    }
    if sidecar_overrides:
        sidecar.update(sidecar_overrides)
    for field in drop_sidecar_fields:
        sidecar.pop(field)

    path = folder / (name + ".json")
    sidecar_raw = raw_sidecar if raw_sidecar is not None else (json.dumps(sidecar, indent=2) + "\n").encode("utf-8")
    path.with_suffix(".outcomes.json").write_bytes(sidecar_raw)
    marker_line = "ANACONDA_RSI_OUTCOMES_SHA256 " + sha256(sidecar_raw)
    if marker == "wrong":
        marker_line = "ANACONDA_RSI_OUTCOMES_SHA256 " + "0" * 64

    if reported is None:
        reported = [(nodeid, state) for nodeid, state in outcomes.items() if state in FAILURE_STATES]
    report_lines = []
    for nodeid, state in reported:
        if state == "error":
            report_lines.append(f"ERROR {nodeid} - RuntimeError: fixture")
        elif state == "xpassed_strict":
            report_lines.append(f"FAILED {nodeid} - [XPASS(strict)] fixture")
        else:
            report_lines.append(f"FAILED {nodeid} - AssertionError: fixture")

    if summary is None:
        summary = pytest_summary(outcomes)
    lines = []
    if prefix:
        lines.append(prefix)
    if marker in ("before", "wrong"):
        lines.append(marker_line)
    if report_lines:
        lines.append("======== short test summary info ========")
        lines.extend(report_lines)
    lines.append(summary)
    if marker == "after":
        lines.append(marker_line)
    log_raw = (newline.join(lines) + newline).encode("utf-8")
    path.with_suffix(".log").write_bytes(log_raw)
    metadata = {
        "tests": list(tests),
        "commit": commit,
        "exit_code": exit_code,
        "log_sha256": sha256(log_raw),
        "elapsed_s": 0.42,
        "summary": summary,
    }
    if metadata_overrides:
        metadata.update(metadata_overrides)
    path.write_bytes((json.dumps(metadata, indent=2) + "\n").encode("utf-8"))
    return path


def compare(left, left_sha, right, right_sha, oracle_path):
    return main([
        "--reference", left_sha, "--candidate", right_sha,
        "--oracle", str(oracle_path), str(left), str(right),
    ])


def output(capsys):
    return json.loads(capsys.readouterr().out)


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


@pytest.fixture
def real_pytest_run(tmp_path, monkeypatch):
    """Build actual pytest evidence while keeping the oracle and test code fixed."""
    module = tmp_path / "test_rsi_live_contract.py"
    module.write_bytes(b'''import json
from pathlib import Path
import unittest

import pytest


def state():
    return json.loads((Path(__file__).parent / "synthetic_state.json").read_text(encoding="utf-8"))


@pytest.fixture
def lifecycle(request):
    mode = state()["mode"] if request.node.callspec.params["case"] == "alvo" else "pass"
    if mode == "setup_error":
        raise RuntimeError("synthetic setup error")
    if mode == "setup_skip":
        pytest.skip("synthetic setup skip")
    if mode == "setup_xfail":
        pytest.xfail("synthetic setup limitation")
    yield
    if mode in ("teardown_error", "fail_teardown_error", "skip_teardown_error"):
        raise RuntimeError("synthetic teardown error")
    if mode == "teardown_skip":
        pytest.skip("synthetic teardown skip")
    if mode == "teardown_xfail":
        pytest.xfail("synthetic teardown limitation")


@pytest.mark.parametrize("case", state()["cases"], ids=[pytest.HIDDEN_PARAM] if state()["hide_id"] else state()["ids"])
def test_parametrizado(case, lifecycle):
    if case != "alvo":
        return
    mode = state()["mode"]
    if mode in ("skip", "skip_teardown_error"):
        pytest.skip("synthetic skip")
    if mode == "shared_exception":
        raise RuntimeError("private synthetic exception message")
    if mode == "shared_custom_exception":
        class PrivateSyntheticException(RuntimeError):
            pass
        raise PrivateSyntheticException("private synthetic exception message")
    if mode in ("shared_assertion_40", "shared_assertion_41"):
        assert (40 if mode == "shared_assertion_40" else 41) == 50, "private assertion message"
    if mode in ("site_total", "site_total_41", "site_currency"):
        currency = "USD" if mode == "site_currency" else "BRL"
        total = 41 if mode == "site_total_41" else 40
        assert currency == "BRL", "private currency assertion"
        assert total == 50, "private total assertion"
    assert mode != "fail" and mode != "fail_teardown_error", "synthetic failure"


def test_sentinela(request):
    mode = state()["mode"]
    if mode.startswith("pytest_subtest_"):
        with request.getfixturevalue("subtests").test(label="stable"):
            assert False, "private subtest message"
        if mode == "pytest_subtest_assertion":
            raise AssertionError("private parent assertion")
        if mode == "pytest_subtest_exception":
            raise RuntimeError("private parent exception")
    assert mode not in ("strict_xpass_additional", "shared_assertion_40", "shared_pass", "site_total", "site_pass"), "independent assertion failure"


class TestPai(unittest.TestCase):
    def test_unittest(self):
        data = state()
        if data["prices"] is not None:
            expected = {"freight": 15, "discount": 4, "tax": 6, "insurance": 8}
            for name, amount in data["prices"]:
                label = name if data["distinct_prices"] else "price in cents"
                with self.subTest(label=label):
                    if amount is None:
                        self.skipTest("synthetic price unavailable")
                    self.assertEqual(amount, expected[name])
            return
        subtest = data["subtest"]
        if isinstance(subtest, str):
            subtest = {} if subtest == "absent" else {"etiqueta_estavel": subtest}
        rows = subtest.items() if isinstance(subtest, dict) else subtest
        for label, state_name in rows:
            with self.subTest(label=label):
                if state_name == "skip":
                    self.skipTest("synthetic skipped subtest")
                self.assertEqual(state_name, "pass")
        self.assertNotEqual(data["mode"], "unittest_call_failure")
''')
    ini = tmp_path / "pytest.ini"
    ini.write_bytes(b"[pytest]\n")
    collector_path = Path(__file__).resolve().parents[1] / "benchmarks/pytest_outcomes.py"
    manifest = {
        "version": 1,
        "collector_sha256": sha256(collector_path.read_bytes()),
        "files": {
            module.name: sha256(module.read_bytes()),
            ini.name: sha256(ini.read_bytes()),
        },
    }
    oracle = tmp_path / "real_oracle.json"
    oracle.write_bytes((json.dumps(manifest, indent=2) + "\n").encode("utf-8"))
    original_oracle = oracle.read_bytes()
    state_file = tmp_path / "synthetic_state.json"

    def forget_test_module():
        for name, loaded in tuple(sys.modules.items()):
            module_file = getattr(loaded, "__dict__", {}).get("__file__")
            if (
                isinstance(module_file, str)
                and Path(module_file).name == module.name
                and Path(module_file).resolve() == module.resolve()
            ):
                sys.modules.pop(name, None)

    def run(name, commit, *, mode="pass", cases=("alvo", "outro"), ids=None, hide_id=False, subtest="absent", prices=None,
            distinct_prices=False, extra_args=(), plugins=()):
        state_file.write_bytes(json.dumps({
            "mode": mode, "cases": list(cases), "ids": ids, "hide_id": hide_id, "subtest": subtest,
            "prices": prices, "distinct_prices": distinct_prices,
        }).encode("utf-8"))
        spec = importlib.util.spec_from_file_location("_rsi_live_collector", collector_path)
        assert spec is not None and spec.loader is not None
        collector = importlib.util.module_from_spec(spec)
        stream = io.StringIO()
        record = tmp_path / (name + ".json")
        log = record.with_suffix(".log")
        pytest_log = tmp_path / (name + ".pytest-logging.log")
        sidecar = record.with_suffix(".outcomes.json")
        args = [
            str(module),
            "--rootdir", str(tmp_path),
            "--confcutdir", str(tmp_path),
            "-c", str(ini),
            "--log-file", str(pytest_log),
            "-p", "no:cacheprovider",
            "--import-mode=importlib",
            "--capture=sys",
            "-q",
            "-rfE",
            "--color=no",
            "--rsi-outcomes", str(sidecar),
            "--rsi-revision", commit,
            "--rsi-oracle", str(oracle),
            *extra_args,
        ]
        forget_test_module()
        current_test = os.environ.get("PYTEST_CURRENT_TEST")
        try:
            with monkeypatch.context() as env, redirect_stdout(stream), redirect_stderr(stream):
                env.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
                env.delenv("PYTEST_ADDOPTS", raising=False)
                env.delenv("PYTEST_PLUGINS", raising=False)
                if current_test is not None:
                    env.setenv("PYTEST_CURRENT_TEST", current_test)
                env.setitem(sys.modules, spec.name, collector)
                spec.loader.exec_module(collector)
                code = int(pytest.main(args, plugins=[collector, *plugins]))
        finally:
            forget_test_module()

        terminal = stream.getvalue()
        nonempty_lines = [line for line in terminal.splitlines() if line.strip()]
        assert nonempty_lines, terminal
        summary = nonempty_lines[-1]
        elapsed = re.search(r"\bin ([0-9.]+)s\b", summary)
        assert elapsed is not None
        sidecar_bytes = sidecar.read_bytes()
        marker = "ANACONDA_RSI_OUTCOMES_SHA256 " + sha256(sidecar_bytes)
        assert marker in terminal.splitlines()
        log_bytes = terminal.encode("utf-8")
        log.write_bytes(log_bytes)
        record.write_bytes((json.dumps({
            "tests": [module.name],
            "commit": commit,
            "exit_code": code,
            "log_sha256": sha256(log_bytes),
            "elapsed_s": float(elapsed.group(1)),
            "summary": summary,
        }, indent=2) + "\n").encode("utf-8"))
        assert oracle.read_bytes() == original_oracle
        return record, json.loads(sidecar_bytes), code

    return {"run": run, "oracle": oracle, "module": module}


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


def test_strict_comparison_requires_phase_evidence_for_both_arms(tmp_path, oracle, capsys):
    left = receipt(tmp_path, "base", REFERENCE, oracle)
    right = receipt(tmp_path, "candidate", CANDIDATE, oracle)
    assert main(["--reference", REFERENCE, "--candidate", CANDIDATE, "--oracle", str(oracle),
                 "--require-phase-evidence", str(left), str(right)]) == 2
    assert "fase" in capsys.readouterr().err


@pytest.mark.parametrize(("before", "after", "expected"), [
    ("shared_assertion_40", "shared_exception", 2),
    ("shared_assertion_40", "shared_assertion_41", 0),
    ("shared_pass", "shared_exception", 1),
])
def test_strict_comparison_distinguishes_shared_call_failures(real_pytest_run, capsys, before, after, expected):
    run = real_pytest_run["run"]
    left, old, _ = run("reference", REFERENCE, mode=before)
    right, new, _ = run("candidate", CANDIDATE, mode=after)
    module = real_pytest_run["module"].name
    target = f"{module}::test_parametrizado[alvo]"
    required = f"{module}::test_sentinela"
    assert old["outcomes"][required] == "failed" and new["outcomes"][required] == "passed"
    assert main(["--reference", REFERENCE, "--candidate", CANDIDATE, "--oracle", str(real_pytest_run["oracle"]),
                 "--require-phase-evidence", "--require-distinct-revisions", "--require-resolved", required,
                 str(left), str(right)]) == expected
    result = output(capsys)
    assert result["resolved_failures"] == [required]
    assert result["new_failures"] == ([target] if expected == 1 else [])
    assert result["unconfirmed_call_failures"] == ([target] if expected == 2 else [])
    assert "private synthetic exception message" not in json.dumps(result)
    assert "private assertion message" not in json.dumps(result)
    assert "private synthetic exception message" not in json.dumps(new)
    assert "private assertion message" not in json.dumps(old)


def test_strict_comparison_cannot_confirm_custom_shared_exceptions(real_pytest_run, capsys):
    run = real_pytest_run["run"]
    left, old, _ = run("reference", REFERENCE, mode="shared_custom_exception")
    right, new, _ = run("candidate", CANDIDATE, mode="shared_custom_exception")
    target = real_pytest_run["module"].name + "::test_parametrizado[alvo]"
    assert main(["--reference", REFERENCE, "--candidate", CANDIDATE, "--oracle", str(real_pytest_run["oracle"]),
                 "--require-phase-evidence", str(left), str(right)]) == 2
    result = output(capsys)
    assert result["unconfirmed_call_failures"] == [target]
    for payload in (old, new, result):
        assert "PrivateSyntheticException" not in json.dumps(payload)
        assert "private synthetic exception message" not in json.dumps(payload)


@pytest.mark.parametrize(("before", "after", "expected"), [
    ("site_total", "site_currency", 2),
    ("site_total", "site_total_41", 0),
    ("site_pass", "site_currency", 1),
])
def test_strict_shared_assertion_must_identify_the_same_site(real_pytest_run, capsys, before, after, expected):
    run = real_pytest_run["run"]
    left, old, _ = run("reference", REFERENCE, mode=before)
    right, new, _ = run("candidate", CANDIDATE, mode=after)
    module = real_pytest_run["module"].name
    target = module + "::test_parametrizado[alvo]"
    required = module + "::test_sentinela"
    assert main(["--reference", REFERENCE, "--candidate", CANDIDATE, "--oracle", str(real_pytest_run["oracle"]),
                 "--require-phase-evidence", "--require-distinct-revisions", "--require-resolved", required,
                 str(left), str(right)]) == expected
    result = output(capsys)
    assert result["resolved_failures"] == [required]
    assert result["new_failures"] == ([target] if expected == 1 else [])
    assert result["unconfirmed_call_failures"] == ([target] if expected == 2 else [])
    for payload in (old, new, result):
        text = json.dumps(payload)
        assert "private currency assertion" not in text
        assert "private total assertion" not in text


@pytest.mark.parametrize("missing", ["reference", "candidate", "both"])
@pytest.mark.parametrize("regression", [False, True])
def test_strict_shared_assertions_require_site_evidence_but_normal_accepts_legacy(
    tmp_path, oracle, capsys, missing, regression,
):
    passing = {"setup": "passed", "call": "passed", "teardown": "passed"}
    failing = {"setup": "passed", "call": "failed", "teardown": "passed"}
    old_details = {"phase_outcomes": {FAILED: failing, PASSED: passing}, "call_failure_kinds": {FAILED: "assertion"}}
    new_details = {"phase_outcomes": {FAILED: failing, PASSED: failing if regression else passing},
                   "call_failure_kinds": {FAILED: "assertion", **({PASSED: "assertion"} if regression else {})}}
    if missing == "candidate":
        old_details["assertion_site_digests"] = {FAILED: "a" * 64}
    if missing == "reference":
        new_details["assertion_site_digests"] = {FAILED: "a" * 64, **({PASSED: "b" * 64} if regression else {})}
    left = receipt(tmp_path, "base", REFERENCE, oracle, outcomes={FAILED: "failed", PASSED: "passed"},
                   sidecar_overrides=old_details)
    right = receipt(tmp_path, "candidate", CANDIDATE, oracle,
                    outcomes={FAILED: "failed", PASSED: "failed" if regression else "passed"},
                    sidecar_overrides=new_details)
    assert compare(left, REFERENCE, right, CANDIDATE, oracle) == (1 if regression else 0)
    output(capsys)
    assert main(["--reference", REFERENCE, "--candidate", CANDIDATE, "--oracle", str(oracle),
                 "--require-phase-evidence", str(left), str(right)]) == (1 if regression else 2)
    assert output(capsys)["unconfirmed_call_failures"] == [FAILED]


@pytest.mark.parametrize("sites", [None, {}, {FAILED: "raw source"}, {FAILED: False},
                                   {FAILED: "a" * 64, PASSED: "b" * 64}])
def test_rejects_malformed_assertion_site_digests(tmp_path, oracle, sites):
    phases = {FAILED: {"setup": "passed", "call": "failed", "teardown": "passed"}}
    base = {"phase_outcomes": phases, "call_failure_kinds": {FAILED: "assertion"}}
    left = receipt(tmp_path, "base", REFERENCE, oracle, outcomes={FAILED: "failed"}, sidecar_overrides=base)
    right = receipt(tmp_path, "candidate", CANDIDATE, oracle, outcomes={FAILED: "failed"},
                    sidecar_overrides={**base, "assertion_site_digests": sites})
    assert compare(left, REFERENCE, right, CANDIDATE, oracle) == 2


def test_assertion_site_fingerprint_ignores_blank_lines_but_not_changed_structure(tmp_path):
    fingerprint = runpy.run_path(str(Path(__file__).resolve().parents[1] / "benchmarks/pytest_outcomes.py"))[
        "_assertion_site"]
    root = tmp_path.resolve()
    source = root / "example.py"
    cache = {}
    source.write_text("def check():\n    assert amount_a == 50\n", encoding="utf-8")
    original = fingerprint(root, str(source), 2, cache)
    assert re.fullmatch(r"[a-f0-9]{64}", original)
    source.write_text("\n\ndef check():\n\n    assert amount_a == 50\n", encoding="utf-8")
    assert fingerprint(root, str(source), 5, cache) == original
    source.write_text("def check():\n    assert amount_a == 50\n", encoding="utf-8")
    observed = source.stat()
    source.write_text("def check():\n    assert amount_b == 50\n", encoding="utf-8")
    os.utime(source, ns=(observed.st_atime_ns, observed.st_mtime_ns))
    assert fingerprint(root, str(source), 2, cache) != original
    other = root / "different.py"
    other.write_bytes(source.read_bytes())
    assert fingerprint(root, str(other), 2, cache) != fingerprint(root, str(source), 2, cache)


def test_assertion_site_fingerprint_rejects_ambiguous_or_unavailable_source(tmp_path, monkeypatch):
    fingerprint = runpy.run_path(str(Path(__file__).resolve().parents[1] / "benchmarks/pytest_outcomes.py"))[
        "_assertion_site"]
    root = (tmp_path / "root").resolve()
    root.mkdir()
    source = root / "example.py"
    outside = tmp_path / "outside.py"
    outside.write_text("assert value\n", encoding="utf-8")
    cache = {}
    original_open = os.open

    def confined_open(path, *args, **kwargs):
        assert Path(path).resolve().is_relative_to(root)
        return original_open(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "open", confined_open)
        assert fingerprint(root, str(outside), 1, cache) is None
        assert fingerprint(root, "../outside.py", 1, cache) is None
        assert fingerprint(root, "<string>", 1, cache) is None
        link = root / "external.py"
        try:
            link.symlink_to(outside)
        except OSError:
            pass
        else:
            assert fingerprint(root, str(link), 1, cache) is None
        source.write_text("assert one; assert two\n", encoding="utf-8")
        assert fingerprint(root, str(source), 1, cache) is None
        source.write_text("raise AssertionError(); assert other\n", encoding="utf-8")
        assert fingerprint(root, str(source), 1, cache) is None
        source.write_text("this is not valid Python !\n", encoding="utf-8")
        assert fingerprint(root, str(source), 1, cache) is None
        source.write_bytes(b" " * (256 * 1024 + 1))
        assert fingerprint(root, str(source), 1, cache) is None


@pytest.mark.parametrize(("file_mode", "size"), [(stat.S_IFIFO, 1), (stat.S_IFREG, 256 * 1024 + 1)])
def test_assertion_site_rejects_special_or_oversized_file_before_open(tmp_path, monkeypatch, file_mode, size):
    fingerprint = runpy.run_path(str(Path(__file__).resolve().parents[1] / "benchmarks/pytest_outcomes.py"))[
        "_assertion_site"]
    root = tmp_path.resolve()
    source = root / "example.py"
    source.write_text("assert value\n", encoding="utf-8")
    original_stat = Path.stat

    def simulated_stat(path, *args, **kwargs):
        if path == source:
            return SimpleNamespace(st_mode=file_mode, st_size=size)
        return original_stat(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "stat", simulated_stat)
        patch.setattr(os, "open", lambda *args, **kwargs: pytest.fail("unexpected special-file open"))
        assert fingerprint(root, str(source), 1, {}) is None


@pytest.mark.parametrize("case", ["regular", "not_regular", "too_large", "fstat_error", "fdopen_error", "read_error"])
def test_assertion_site_uses_safe_flags_and_closes_descriptor(tmp_path, monkeypatch, case):
    fingerprint = runpy.run_path(str(Path(__file__).resolve().parents[1] / "benchmarks/pytest_outcomes.py"))[
        "_assertion_site"]
    root = tmp_path.resolve()
    source = root / "example.py"
    source.write_text("assert value\n", encoding="utf-8")
    original_open, original_fstat, original_fdopen = os.open, os.fstat, os.fdopen
    opened = []
    simulated_nonblock = not hasattr(os, "O_NONBLOCK")
    nonblock_flag = getattr(os, "O_NONBLOCK", 1 << 29)

    def tracked_open(path, flags, *args, **kwargs):
        actual_flags = flags & ~nonblock_flag if simulated_nonblock else flags
        fd = original_open(path, actual_flags, *args, **kwargs)
        opened.append((fd, flags))
        return fd

    def simulated_fstat(fd):
        if opened and fd == opened[-1][0]:
            if case == "not_regular":
                return SimpleNamespace(st_mode=stat.S_IFIFO, st_size=0)
            if case == "too_large":
                return SimpleNamespace(st_mode=stat.S_IFREG, st_size=256 * 1024 + 1)
            if case == "fstat_error":
                raise OSError("synthetic fstat error")
        return original_fstat(fd)

    class FailedRead:
        def __init__(self, stream):
            self.stream = stream

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.stream.close()

        def read(self, size):
            raise OSError("synthetic read error")

    def simulated_fdopen(fd, *args, **kwargs):
        if case == "fdopen_error":
            raise OSError("synthetic fdopen error")
        stream = original_fdopen(fd, *args, **kwargs)
        return FailedRead(stream) if case == "read_error" else stream

    with monkeypatch.context() as patch:
        if simulated_nonblock:
            patch.setattr(os, "O_NONBLOCK", nonblock_flag, raising=False)
        patch.setattr(os, "open", tracked_open)
        patch.setattr(os, "fstat", simulated_fstat)
        patch.setattr(os, "fdopen", simulated_fdopen)
        result = fingerprint(root, str(source), 1, {})
    assert (result is not None) == (case == "regular")
    assert len(opened) == 1
    fd, flags = opened[0]
    assert flags & nonblock_flag == nonblock_flag
    assert flags & getattr(os, "O_BINARY", 0) == getattr(os, "O_BINARY", 0)
    assert flags & getattr(os, "O_NOFOLLOW", 0) == getattr(os, "O_NOFOLLOW", 0)
    with pytest.raises(OSError):
        original_fstat(fd)


@pytest.mark.parametrize(("before", "after", "old_kind", "new_kind", "expected"), [
    ("pytest_subtest_only", "pytest_subtest_only", "subtests", "subtests", 0),
    ("pytest_subtest_only", "pytest_subtest_assertion", "subtests", "assertion", 2),
    ("pytest_subtest_only", "pytest_subtest_exception", "subtests", None, 2),
    ("pytest_subtest_assertion", "pytest_subtest_exception", "assertion", None, 2),
])
def test_strict_call_kinds_distinguish_subtest_aggregate_and_parent_exception(
    real_pytest_run, capsys, before, after, old_kind, new_kind, expected,
):
    if int(pytest.__version__.split(".", 1)[0]) < 9:
        pytest.skip("pytest 9 provides built-in subtests")
    run = real_pytest_run["run"]
    left, old, _ = run("reference", REFERENCE, mode=before)
    right, new, _ = run("candidate", CANDIDATE, mode=after)
    target = real_pytest_run["module"].name + "::test_sentinela"
    assert old["call_failure_kinds"][target] == old_kind
    assert new["call_failure_kinds"][target] == new_kind
    assert old["subtest_outcomes"][target] == new["subtest_outcomes"][target] == ["failed"]
    assert main(["--reference", REFERENCE, "--candidate", CANDIDATE, "--oracle", str(real_pytest_run["oracle"]),
                 "--require-phase-evidence", str(left), str(right)]) == expected
    result = output(capsys)
    assert result["unconfirmed_call_failures"] == ([target] if expected else [])
    for payload in (old, new, result):
        assert "private subtest message" not in json.dumps(payload)
        assert "private parent assertion" not in json.dumps(payload)
        assert "private parent exception" not in json.dumps(payload)


@pytest.mark.parametrize("missing", ["reference", "candidate", "both"])
@pytest.mark.parametrize("regression", [False, True])
def test_strict_shared_call_failures_require_evidence_but_normal_accepts_legacy(tmp_path, oracle, capsys,
                                                                                  missing, regression):
    passing = {"setup": "passed", "call": "passed", "teardown": "passed"}
    failing = {"setup": "passed", "call": "failed", "teardown": "passed"}
    old_details = {"phase_outcomes": {FAILED: failing, PASSED: passing}}
    new_details = {"phase_outcomes": {FAILED: failing, PASSED: failing if regression else passing}}
    if missing == "candidate":
        old_details["call_failure_kinds"] = {FAILED: "assertion"}
    if missing == "reference":
        new_details["call_failure_kinds"] = {FAILED: "assertion", **({PASSED: "assertion"} if regression else {})}
    left = receipt(tmp_path, "base", REFERENCE, oracle, outcomes={FAILED: "failed", PASSED: "passed"},
                   sidecar_overrides=old_details)
    right = receipt(tmp_path, "candidate", CANDIDATE, oracle,
                    outcomes={FAILED: "failed", PASSED: "failed" if regression else "passed"},
                    sidecar_overrides=new_details)
    assert compare(left, REFERENCE, right, CANDIDATE, oracle) == (1 if regression else 0)
    output(capsys)
    assert main(["--reference", REFERENCE, "--candidate", CANDIDATE, "--oracle", str(oracle),
                 "--require-phase-evidence", str(left), str(right)]) == (1 if regression else 2)
    assert output(capsys)["unconfirmed_call_failures"] == [FAILED]


@pytest.mark.parametrize("kinds", [None, {}, {FAILED: "private message"}, {FAILED: 1},
                                   {FAILED: "assertion", PASSED: "assertion"}, {FAILED: "subtests"}])
def test_rejects_malformed_call_failure_kinds(tmp_path, oracle, kinds):
    phases = {FAILED: {"setup": "passed", "call": "failed", "teardown": "passed"}}
    left = receipt(tmp_path, "base", REFERENCE, oracle, outcomes={FAILED: "failed"},
                   sidecar_overrides={"phase_outcomes": phases})
    right = receipt(tmp_path, "candidate", CANDIDATE, oracle, outcomes={FAILED: "failed"},
                    sidecar_overrides={"phase_outcomes": phases, "call_failure_kinds": kinds})
    assert compare(left, REFERENCE, right, CANDIDATE, oracle) == 2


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
