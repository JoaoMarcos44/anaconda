"""Test safe rejection codes in summaries of RSI runs."""
from hashlib import sha256
import json

import pytest

from anaconda_harness import rsi
from tests.test_rsi import CASE_SECRET, ab, call, environment, journal
from tests.test_rsi_history import METRICS, PATCH, collect, cycle, entry
from tests.test_rsi_local_execution import DIFF
from tests.test_rsi_local_preview import MARKER


PRIVATE = "private-diagnostic-not-for-status-8917"


KNOWN_REASONS = [
    (rsi.NEW_TEST_REQUIRED, "new_test_required"),
    (rsi.RED_UNPROVEN, "red_unproven"),
    (rsi.GREEN_UNPROVEN, "green_unproven"),
    (rsi.TEST_CASES_CHANGED, "test_cases_changed"),
    (rsi.SUITE_FAILED, "suite_failed"),
    (rsi.SCALE_CHANGED, "scale_changed"),
    (rsi.PROMPT_BUDGET_MISMATCH, "budget_mismatch"),
    (rsi.EVALUATOR_FAILED, "evaluator_failed"),
    (rsi.METRICS_INCONSISTENT, "inconsistent_metrics"),
    (rsi.OUTSIDE_WORKTREE, "outside_worktree"),
    (rsi.COMPLETE_CASE_LOST, "complete_case_lost"),
    (rsi.NEW_CASE_FAILURE, "new_case_failure"),
    (rsi.CASE_RECALL_LOST, "case_recall_lost"),
    (rsi.REVIEW_REJECTED, "review_rejected"),
    (rsi.TIME_EXPIRED, "deadline"),
]

BASE = rsi.Metrics(5, 0.8, 0.5, 1000, failures=0, cases=10)
GUARD_REJECTIONS = [
    (rsi.Metrics(5, 0.8, 0.5, 1000, failures=0, cases=9), "número de casos mudou"),
    (rsi.Metrics(5, 0.8, 0.5, 1000, failures=1, cases=10), "falhas do braço aumentaram"),
    (rsi.Metrics(4, 0.8, 0.5, 1000, failures=0, cases=10), "completos piorou"),
    (rsi.Metrics(5, 0.7, 0.5, 1000, failures=0, cases=10), "recall essencial piorou"),
    (rsi.Metrics(6, 0.9, 0.1, 1000, failures=0, cases=10), "precisão média piorou"),
    (BASE, "sem melhora estrita em (completos, recall essencial, precisão, -bytes)"),
]


def _write_run(profile, *cycles):
    rsi.record(profile, "inicio", {})
    for data in cycles:
        rsi.record(profile, "ciclo", data)
    rsi.record(profile, "fim", {"ciclos": len(cycles), "parada": "max_ciclos"})


def _status(profile, output_format):
    args = ["rsi", "status", "--ledger-dir", str(profile), "--run", "latest", "--format", output_format]
    code, output, error, _ = call(args)
    assert code == 0 and not error
    return output


def _assert_status_reason(profile, expected, forbidden):
    output_json = _status(profile, "json")
    output_text = _status(profile, "text")
    data = json.loads(output_json)
    assert data["status"] == "verified"
    row, = data["run"]["recent"]
    assert row["reason"] == expected
    assert expected in output_text
    for value in forbidden:
        assert value not in json.dumps(data, ensure_ascii=False)
        assert value not in output_text


@pytest.mark.parametrize("reason,expected", KNOWN_REASONS)
def test_fixed_rejection_codes_match_local_result_in_json_and_text(tmp_path, reason, expected):
    decision = rsi.CycleResult(PATCH, "REJEITADO", (reason,), None)
    assert decision.reason_code == expected
    data = cycle(1, "REJEITADO", motivos=[reason, PRIVATE], metricas_candidato=None, diff=PRIVATE)["dados"]
    _write_run(tmp_path, data)
    _assert_status_reason(tmp_path, decision.reason_code, (PRIVATE, reason))


@pytest.mark.parametrize("candidate,expected_message", GUARD_REJECTIONS)
@pytest.mark.parametrize("record_candidate", [True, False], ids=["candidate", "legacy-no-candidate"])
def test_guard_rejections_use_the_same_code_in_json_and_text(tmp_path, candidate, expected_message,
                                                            record_candidate):
    accepted, reason = rsi.Guard().decide(BASE, candidate)
    assert not accepted and reason == expected_message
    decision = rsi.CycleResult(PATCH, "REJEITADO", (reason,), candidate)
    assert decision.reason_code == "guard_rejected"
    data = cycle(1, "REJEITADO", motivos=[reason, PRIVATE],
                 metricas_candidato=candidate.to_record() if record_candidate else None, diff=PRIVATE)["dados"]
    _write_run(tmp_path, data)
    _assert_status_reason(tmp_path, decision.reason_code, (PRIVATE, reason))


@pytest.mark.parametrize("motivos", [
    None, [], "", PRIVATE, {}, [None], [True], [42], [[]], [{}], [PRIVATE],
    [PRIVATE, rsi.RED_UNPROVEN], [rsi.RED_UNPROVEN + " " + PRIVATE],
    [" " + rsi.RED_UNPROVEN], [rsi.RED_UNPROVEN.upper()],
])
@pytest.mark.parametrize("candidate", [None, METRICS], ids=["no-candidate", "candidate"])
def test_unknown_or_malformed_first_reasons_do_not_create_a_code(motivos, candidate):
    result = collect([entry(0, "inicio"), cycle(1, "REJEITADO", motivos=motivos,
                                               metricas_candidato=candidate)])
    row, = result["recent"]
    assert "reason" not in row
    assert PRIVATE not in json.dumps(result, ensure_ascii=False)


def test_first_known_reason_wins_even_when_a_different_reason_follows():
    result = collect([entry(0, "inicio"), cycle(1, "REJEITADO",
                                               motivos=[rsi.GREEN_UNPROVEN, rsi.RED_UNPROVEN, PRIVATE])])
    assert result["recent"][0]["reason"] == "green_unproven"
    assert PRIVATE not in json.dumps(result, ensure_ascii=False)


def test_legacy_entries_and_validated_cycles_omit_reason_and_free_diagnostics(tmp_path):
    missing = cycle(1, "REJEITADO", diff=PRIVATE)["dados"]
    unknown = cycle(2, "REJEITADO", motivos=[PRIVATE, rsi.RED_UNPROVEN], diff=PRIVATE)["dados"]
    invalid = cycle(3, "REJEITADO", motivos=[{}], diff=PRIVATE)["dados"]
    validated = cycle(4, "VALIDADO", motivos=[rsi.RED_UNPROVEN, PRIVATE], diff=PRIVATE)["dados"]
    _write_run(tmp_path, missing, unknown, invalid, validated)

    output_json = _status(tmp_path, "json")
    output_text = _status(tmp_path, "text")
    data = json.loads(output_json)
    rows = data["run"]["recent"]
    assert [row["state"] for row in rows] == ["REJEITADO", "REJEITADO", "REJEITADO", "VALIDADO"]
    assert all("reason" not in row for row in rows)
    assert "red_unproven" not in output_text
    assert PRIVATE not in output_json + output_text


@pytest.mark.parametrize("asserted,expected", [
    (3, "red_unproven"), (5, "green_unproven"), (4, "guard_rejected"),
])
def test_evaluate_diff_and_verified_history_agree(environment, monkeypatch, asserted, expected):
    repo, dev, profile = environment
    diff_file = repo.parent / "candidate.diff"
    diff = DIFF.replace("assert soma(1, 2) == 4", f"assert soma(1, 2) == {asserted}")
    diff_file.write_bytes(diff.encode())
    digest = sha256(diff.encode()).hexdigest()
    monkeypatch.setattr(rsi.prompt_privacy, "read_line", lambda _: "EXECUTAR " + digest[:12])
    monkeypatch.setattr(rsi, "evaluate_with_ab", lambda *_: ab(5, 0.8, 0.5, 1000))

    args = ["rsi", "evaluate-diff", "--repo", str(repo), "--scope", ".", "--target", "calc.py",
            "--dev-set", str(dev), "--ledger-dir", str(profile), "--diff-file", str(diff_file),
            "--require-red-green", "--format", "json"]
    code, output, _, _ = call(args)
    assert code == 1
    result = json.loads(output)
    assert result["status"] == "rejected" and result["reason"] == expected
    recorded, = [item["dados"] for item in journal(profile) if item["tipo"] == "ciclo"]
    assert recorded["estado"] == "REJEITADO" and recorded["motivos"]
    _assert_status_reason(profile, result["reason"], (CASE_SECRET, MARKER))
