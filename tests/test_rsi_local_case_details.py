"""Local diff case diagnostics are bounded, paired, and anonymous."""
from contextlib import contextmanager
from copy import deepcopy
from hashlib import sha256
import json
from statistics import fmean
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from anaconda_harness import cli, i18n, profile_cli, rsi
from tests.test_rsi import CASE_SECRET, ab, environment, journal
from tests.test_rsi_baseline_details import assert_private, measured_cases, write_detailed_cases
from tests.test_rsi_local_preview import PRODUCTION_DIFF


CANDIDATE_ERROR = "private-candidate-evaluator-error"


def _aggregate(data):
    arms = [row["bracos"]["anaconda"] for row in data["casos"]]
    total = {
        "casos": len(arms), "completos": sum(arm["completo"] for arm in arms),
        "falhas": sum("erro" in arm for arm in arms), "bytes_total": sum(arm["bytes"] for arm in arms),
        "recall_essenciais_medio": fmean(arm["recall_essenciais"] for arm in arms),
        "precisao_relevantes_media": fmean(arm["precisao_relevantes"] for arm in arms),
    }
    data["agregados"]["geral"]["anaconda"] = total
    data["agregados"]["por_linguagem"]["python"]["anaconda"] = dict(total)


def _candidate(baseline):
    data = deepcopy(baseline)
    changes = {
        "private-case-one": (0.25, 0.5, 16, False),
        "private-case-two": (1.0, 0.5, 48, False),
        "private-case-three": (0.25, 0.25, 28, False),
        "private-case-four": (0.5, 0.5, 80, False),
        "private-case-five": (0.75, 0.5, 48, True),
        "private-case-six": (0.5, 0.5, 48, False),
        "private-case-eight": (1.0, 1.0, 48, False),
    }
    for row in data["casos"]:
        if row["id"] not in changes:
            continue
        recall, precision, size, failed = changes[row["id"]]
        arm = row["bracos"]["anaconda"]
        arm.update(completo=recall == 1.0, recall_essenciais=recall,
                   precisao_relevantes=precision, bytes=size)
        arm.pop("erro", None)
        if failed:
            arm["erro"] = CANDIDATE_ERROR
    data["casos"] = data["casos"][4:] + data["casos"][:4]
    _aggregate(data)
    return data


def _side(missing, recall, precision, size, failed):
    return {"missing_lines": missing, "recall": recall, "precision": precision, "bytes": size, "failed": failed}


EXPECTED = {
    2: {"line": 2, "essential_lines": 4, "baseline": _side(4, 0.0, 0.0, 0, False),
        "candidate": _side(3, 0.25, 0.5, 16, False)},
    3: {"line": 3, "essential_lines": 4, "baseline": _side(4, 0.0, 0.0, 0, True),
        "candidate": _side(0, 1.0, 0.5, 48, False)},
    5: {"line": 5, "essential_lines": 4, "baseline": _side(2, 0.5, 0.5, 24, False),
        "candidate": _side(3, 0.25, 0.25, 28, False)},
    6: {"line": 6, "essential_lines": 8, "baseline": _side(4, 0.5, 0.25, 96, False),
        "candidate": _side(4, 0.5, 0.5, 80, False)},
    8: {"line": 8, "essential_lines": 8, "baseline": _side(2, 0.75, 0.75, 48, False),
        "candidate": _side(2, 0.75, 0.5, 48, True)},
    9: {"line": 9, "essential_lines": 4, "baseline": _side(0, 1.0, 0.5, 48, False),
        "candidate": _side(2, 0.5, 0.5, 48, False)},
    12: {"line": 12, "essential_lines": 10, "baseline": _side(2, 0.8, 1.0, 48, False),
         "candidate": _side(0, 1.0, 1.0, 48, False)},
}


def _command(repo, dataset, profile, diff, action="evaluate-diff", *extra, output="json"):
    return ["rsi", action, "--repo", str(repo), "--dev-set", str(dataset), "--scope", ".",
            "--target", "calc.py", "--diff-file", str(diff), "--ledger-dir", str(profile),
            "--format", output, *extra]


def _mock_local_execution(monkeypatch, baseline, candidate):
    @contextmanager
    def worktree(root, _commit):
        yield root

    evaluate = Mock(side_effect=[baseline, candidate])
    monkeypatch.setattr(rsi, "with_worktree", worktree)
    monkeypatch.setattr(rsi, "_test_candidate", Mock(return_value=[]))
    monkeypatch.setattr(rsi, "_apply_checked", Mock(return_value=[]))
    monkeypatch.setattr(rsi, "evaluate_with_ab", evaluate)
    monkeypatch.setattr(rsi.prompt_privacy, "read_line",
                        Mock(return_value="EXECUTAR " + sha256(PRODUCTION_DIFF.encode()).hexdigest()[:12]))
    blocked = Mock(side_effect=AssertionError("local evaluation must not contact a provider"))
    monkeypatch.setattr(rsi.implementation, "prepare", blocked)
    monkeypatch.setattr(rsi.implementation, "send", blocked)
    monkeypatch.setattr(rsi, "metrics_request", blocked)
    return evaluate, blocked


@pytest.fixture
def local_details(environment, tmp_path, monkeypatch):
    repo, _, profile = environment
    dataset = tmp_path / "checked-details"
    write_detailed_cases(dataset)
    baseline = measured_cases()
    candidate = _candidate(baseline)
    evaluate, blocked = _mock_local_execution(monkeypatch, baseline, candidate)
    diff = tmp_path / "candidate.diff"
    diff.write_bytes(PRODUCTION_DIFF.encode())
    return SimpleNamespace(repo=repo, dataset=dataset, profile=profile, diff=diff,
                           baseline=baseline, candidate=candidate, evaluate=evaluate, blocked=blocked)


def _assert_private(trial, output):
    if rsi.journal_path(trial.profile).exists():
        recorded = json.dumps(journal(trial.profile), ensure_ascii=False)
        assert "case_details" not in recorded and "missing_lines" not in recorded
        output += recorded
    assert_private(output)
    hidden = [CANDIDATE_ERROR, "x = 1", "private-unexpected-id", str(trial.dataset),
              trial.dataset.as_posix(), json.dumps(str(trial.dataset))[1:-1]]
    for value in hidden:
        assert value not in output
    trial.blocked.assert_not_called()


@pytest.mark.parametrize("language,action,flag,limit", [
    ("en", "evaluate-diff", "--show-cases", 100),
    ("pt", "avaliar-diff", "--mostrar-casos", 100),
    ("en", "evaluate-diff", "--mostrar-casos", 3),
    ("pt", "avaliar-diff", "--show-cases", 1),
])
def test_details_pair_by_identity_prioritize_changes_and_apply_limit(local_details, capsys, language, action, flag, limit):
    trial = local_details
    with i18n.using(language):
        code = cli.main(_command(trial.repo, trial.dataset, trial.profile, trial.diff, action, flag, str(limit)))
    out, err = capsys.readouterr()
    report = json.loads(out)
    assert code == 1 and report["status"] == "rejected" and report["reason"] == "complete_case_lost"
    assert report["provider_calls"] == report["tokens"] == report["cost_usd"] == 0
    details = report["case_details"]
    assert details == [EXPECTED[line] for line in (8, 9, 5, 2, 3, 6, 12)][:limit]
    assert all(type(row[side]["failed"]) is bool for row in details for side in ("baseline", "candidate"))
    assert trial.evaluate.call_count == 2
    _assert_private(trial, out + err)


@pytest.fixture
def improved_details(local_details):
    trial = local_details
    original = {row["id"]: row for row in trial.baseline["casos"]}
    for row in trial.candidate["casos"]:
        if row["id"] in {"private-case-three", "private-case-five", "private-case-six"}:
            row.update(deepcopy(original[row["id"]]))
    _aggregate(trial.candidate)
    return trial


@pytest.mark.parametrize("action,flag,limit", [
    ("evaluate-diff", "--show-cases", 100),
    ("avaliar-diff", "--mostrar-casos", 3),
])
def test_accepted_gain_reports_only_changed_cases_in_line_order(improved_details, capsys, action, flag, limit):
    trial = improved_details
    code = cli.main(_command(trial.repo, trial.dataset, trial.profile, trial.diff, action, flag, str(limit)))
    out, err = capsys.readouterr()
    report = json.loads(out)
    assert code == 0 and report["status"] == "validated"
    assert report["provider_calls"] == report["tokens"] == report["cost_usd"] == 0
    assert report["case_details"] == [EXPECTED[line] for line in (2, 3, 6, 12)][:limit]
    assert trial.evaluate.call_count == 2
    _assert_private(trial, out + err)


def test_precision_loss_precedes_gains_in_bounded_case_details(improved_details, capsys):
    trial = improved_details
    row = next(row for row in trial.candidate["casos"] if row["id"] == "private-case-six")
    row["bracos"]["anaconda"]["precisao_relevantes"] = 0.25
    _aggregate(trial.candidate)
    code = cli.main(_command(trial.repo, trial.dataset, trial.profile, trial.diff,
                             "evaluate-diff", "--show-cases", "1"))
    out, err = capsys.readouterr()
    report = json.loads(out)
    assert code == 1 and report["status"] == "rejected" and report["reason"] == "case_precision_lost"
    assert report["case_details"] == [{**EXPECTED[9], "candidate": _side(0, 1.0, 0.25, 48, False)}]
    assert trial.evaluate.call_count == 2
    _assert_private(trial, out + err)


@pytest.mark.parametrize("option", ["--preserve-complete", "--no-new-failures"])
def test_measured_rejection_still_shows_changes(local_details, capsys, option):
    trial = local_details
    code = cli.main(_command(trial.repo, trial.dataset, trial.profile, trial.diff,
                             "evaluate-diff", "--show-cases", "3", option))
    out, err = capsys.readouterr()
    report = json.loads(out)
    assert code == 1 and report["status"] == "rejected" and report["reason"] == "complete_case_lost"
    assert report["candidate"] is not None
    assert report["case_details"] == [EXPECTED[line] for line in (8, 9, 5)]
    assert trial.evaluate.call_count == 2
    _assert_private(trial, out + err)


def test_new_failure_precedes_partial_loss_in_local_case_details(local_details, capsys):
    trial = local_details
    row = next(row for row in trial.candidate["casos"] if row["id"] == "private-case-six")
    row["bracos"]["anaconda"].update(completo=True, recall_essenciais=1.0)
    _aggregate(trial.candidate)
    code = cli.main(_command(trial.repo, trial.dataset, trial.profile, trial.diff,
                             "evaluate-diff", "--show-cases", "3", "--no-new-failures"))
    out, err = capsys.readouterr()
    report = json.loads(out)
    assert code == 1 and report["status"] == "rejected" and report["reason"] == "new_case_failure"
    assert report["candidate"] is not None
    assert report["case_details"] == [EXPECTED[line] for line in (8, 5, 2)]
    assert trial.evaluate.call_count == 2
    _assert_private(trial, out + err)


def test_guard_rejection_still_shows_a_measured_change(local_details, capsys):
    trial = local_details
    candidate = deepcopy(trial.baseline)
    row = next(row for row in candidate["casos"] if row["id"] == "private-case-six")
    row["bracos"]["anaconda"].update(completo=False, recall_essenciais=0.5)
    _aggregate(candidate)
    trial.evaluate.side_effect = [trial.baseline, candidate]
    code = cli.main(_command(trial.repo, trial.dataset, trial.profile, trial.diff,
                             "avaliar-diff", "--mostrar-casos", "100"))
    out, err = capsys.readouterr()
    report = json.loads(out)
    assert code == 1 and report["status"] == "rejected" and report["reason"] == "guard_rejected"
    assert report["candidate"] is not None and report["case_details"] == [EXPECTED[9]]
    _assert_private(trial, out + err)


def test_identical_measurements_have_an_empty_list(local_details, capsys):
    trial = local_details
    candidate = deepcopy(trial.baseline)
    candidate["casos"].reverse()
    trial.evaluate.side_effect = [trial.baseline, candidate]
    code = cli.main(_command(trial.repo, trial.dataset, trial.profile, trial.diff,
                             "evaluate-diff", "--show-cases", "100"))
    out, err = capsys.readouterr()
    report = json.loads(out)
    assert code == 1 and report["status"] == "rejected"
    assert report["candidate"] is not None and report["case_details"] == []
    _assert_private(trial, out + err)


def test_text_distinguishes_a_tie_from_a_missing_measurement(local_details, capsys):
    trial = local_details
    trial.evaluate.side_effect = [trial.baseline, deepcopy(trial.baseline)]
    with i18n.using("pt"):
        code = cli.main(_command(trial.repo, trial.dataset, trial.profile, trial.diff,
                                 "avaliar-diff", "--mostrar-casos", "1", output="text"))
    out, err = capsys.readouterr()
    assert code == 1 and "As métricas de todos os casos permaneceram iguais." in out
    assert "casos.jsonl linha" not in out
    _assert_private(trial, out + err)


def test_invalid_numeric_score_is_rejected_before_computing_line_counts(local_details, capsys):
    trial = local_details
    trial.candidate["casos"][-1]["bracos"]["anaconda"]["recall_essenciais"] = CANDIDATE_ERROR
    code = cli.main(_command(trial.repo, trial.dataset, trial.profile, trial.diff,
                             "evaluate-diff", "--show-cases", "1"))
    out, err = capsys.readouterr()
    report = json.loads(out)
    assert code == 1 and report["reason"] == "inconsistent_metrics"
    assert "case_details" not in report and report["candidate"] is None
    _assert_private(trial, out + err)


def test_no_candidate_measurement_does_not_create_details(local_details, monkeypatch, capsys):
    trial = local_details
    monkeypatch.setattr(rsi, "_test_candidate", Mock(return_value=[rsi.SUITE_FAILED]))
    code = cli.main(_command(trial.repo, trial.dataset, trial.profile, trial.diff,
                             "evaluate-diff", "--show-cases", "100"))
    out, err = capsys.readouterr()
    report = json.loads(out)
    assert code == 1 and report["status"] == "rejected" and report["reason"] == "suite_failed"
    assert report["candidate"] is None and "case_details" not in report
    trial.evaluate.assert_called_once()
    _assert_private(trial, out + err)


@pytest.mark.parametrize("phase", ["baseline", "candidate"])
@pytest.mark.parametrize("mismatch", ["id", "language", "missing_id", "duplicate_id"])
def test_mismatched_measurements_never_expose_details(local_details, capsys, phase, mismatch):
    trial = local_details
    data = trial.baseline if phase == "baseline" else trial.candidate
    rows = data["casos"]
    if mismatch == "id":
        rows[0]["id"] = "private-unexpected-id"
    elif mismatch == "language":
        rows[0]["linguagem"] = "go"
    elif mismatch == "missing_id":
        del rows[0]["id"]
    else:
        rows[0]["id"] = rows[1]["id"]
    code = cli.main(_command(trial.repo, trial.dataset, trial.profile, trial.diff,
                             "evaluate-diff", "--show-cases", "100"))
    out, err = capsys.readouterr()
    report = json.loads(out)
    assert code == 1
    assert report["status"] == ("failed" if phase == "baseline" else "rejected")
    assert report["reason"] == ("case_mismatch" if phase == "baseline" else "inconsistent_metrics")
    assert "case_details" not in report
    assert "private-unexpected-id" not in out + err
    assert trial.evaluate.call_count == (1 if phase == "baseline" else 2)
    _assert_private(trial, out + err)


@pytest.mark.parametrize("action,flag,value", [
    ("evaluate-diff", "--show-cases", "0"),
    ("evaluate-diff", "--show-cases", "101"),
    ("avaliar-diff", "--mostrar-casos", "-1"),
    ("avaliar-diff", "--mostrar-casos", "1.5"),
    ("evaluate-diff", "--mostrar-casos", "abc"),
])
def test_invalid_limits_stop_before_profile_or_execution(tmp_path, monkeypatch, capsys, action, flag, value):
    blocked = Mock(side_effect=AssertionError("invalid limits must not start execution"))
    monkeypatch.setattr(profile_cli, "unlocked", blocked)
    monkeypatch.setattr(rsi, "with_worktree", blocked)
    monkeypatch.setattr(rsi, "evaluate_with_ab", blocked)
    monkeypatch.setattr(rsi.prompt_privacy, "read_line", blocked)
    args = _command(tmp_path / "repo", tmp_path / "data", tmp_path / "profile", tmp_path / "patch",
                    action, f"{flag}={value}")
    try:
        code = cli.main(args)
    except SystemExit as exc:
        code = exc.code
    capsys.readouterr()
    assert code == 2
    blocked.assert_not_called()
    assert not (tmp_path / "profile").exists()


@pytest.mark.parametrize("flag,extra", [("--show-cases", ()), ("--mostrar-casos", ("--previa",))])
def test_details_validate_dataset_before_opening_profile(environment, monkeypatch, tmp_path, capsys, flag, extra):
    repo, dataset, profile = environment
    diff = tmp_path / "candidate.diff"
    diff.write_bytes(PRODUCTION_DIFF.encode())
    blocked = Mock(side_effect=AssertionError("invalid dataset must not open profile or execute"))
    monkeypatch.setattr(profile_cli, "unlocked", blocked)
    monkeypatch.setattr(rsi, "with_worktree", blocked)
    monkeypatch.setattr(rsi, "evaluate_with_ab", blocked)
    monkeypatch.setattr(rsi.prompt_privacy, "read_line", blocked)
    code = cli.main(_command(repo, dataset, profile, diff, "evaluate-diff", flag, "1", *extra))
    out, err = capsys.readouterr()
    report = json.loads(out)
    assert code == 1 and report["status"] == "invalid" and report["reason"] == "invalid_record"
    assert "case_details" not in report and CASE_SECRET not in out + err and str(dataset) not in out + err
    blocked.assert_not_called()
    assert not profile.exists()


@pytest.mark.parametrize("action,flag", [
    ("evaluate-diff", "--show-cases"), ("avaliar-diff", "--mostrar-casos"),
])
def test_preview_checks_cases_without_execution_or_details(local_details, monkeypatch, capsys, action, flag):
    trial = local_details
    blocked = Mock(side_effect=AssertionError("preview must not execute or request approval"))
    monkeypatch.setattr(rsi, "with_worktree", blocked)
    monkeypatch.setattr(rsi, "_test_candidate", blocked)
    monkeypatch.setattr(rsi, "_apply_checked", blocked)
    monkeypatch.setattr(rsi.prompt_privacy, "read_line", blocked)
    code = cli.main(_command(trial.repo, trial.dataset, trial.profile, trial.diff,
                             action, flag, "100", "--preview"))
    out, err = capsys.readouterr()
    report = json.loads(out)
    assert code == 0 and report["status"] == "preview" and "case_details" not in report
    assert report["provider_calls"] == report["tokens"] == report["cost_usd"] == 0
    assert not trial.profile.exists()
    trial.evaluate.assert_not_called()
    blocked.assert_not_called()
    _assert_private(trial, out + err)


def test_without_option_keeps_legacy_unchecked_evaluation(environment, monkeypatch, tmp_path, capsys):
    repo, dataset, profile = environment
    diff = tmp_path / "candidate.diff"
    diff.write_bytes(PRODUCTION_DIFF.encode())
    evaluate, blocked = _mock_local_execution(monkeypatch, ab(5, 0.8, 0.5, 1000), ab(6, 0.85, 0.5, 1000))
    code = cli.main(_command(repo, dataset, profile, diff))
    out, err = capsys.readouterr()
    report = json.loads(out)
    assert code == 0 and report["status"] == "validated" and "case_details" not in report
    assert evaluate.call_count == 2 and CASE_SECRET not in out + err + json.dumps(journal(profile))
    blocked.assert_not_called()


@pytest.mark.parametrize("phase", ["baseline", "candidate"])
def test_impossible_recall_rejects_the_whole_comparison_even_outside_limit(local_details, capsys, phase):
    trial = local_details
    data = getattr(trial, phase)
    row = next(row for row in data["casos"] if row["id"] == "private-case-one")
    row["bracos"]["anaconda"]["recall_essenciais"] = 0.0625
    _aggregate(data)
    code = cli.main(_command(trial.repo, trial.dataset, trial.profile, trial.diff,
                             "evaluate-diff", "--show-cases", "1"))
    out, err = capsys.readouterr()
    report = json.loads(out)
    assert code == 1 and report["status"] == ("failed" if phase == "baseline" else "rejected")
    assert report["reason"] == "inconsistent_metrics" and "case_details" not in report
    assert trial.evaluate.call_count == (1 if phase == "baseline" else 2)
    _assert_private(trial, out + err)


def test_different_reference_scores_do_not_publish_case_comparisons(local_details, capsys):
    trial = local_details
    trial.candidate["casos"][0]["bracos"]["arquivo_alvo"]["bytes"] += 1
    code = cli.main(_command(trial.repo, trial.dataset, trial.profile, trial.diff,
                             "evaluate-diff", "--show-cases", "100"))
    out, err = capsys.readouterr()
    report = json.loads(out)
    assert code == 1 and report["reason"] == "scale_changed"
    assert report["candidate"] is None and "case_details" not in report
    _assert_private(trial, out + err)


@pytest.mark.parametrize("language,heading,base,candidate", [
    ("en", "casos.jsonl line", "Baseline metrics", "Candidate metrics"),
    ("pt", "casos.jsonl linha", "Métricas da base", "Métricas do candidato"),
])
def test_text_compares_both_sides_only_for_requested_cases(local_details, capsys, language, heading, base, candidate):
    trial = local_details
    with i18n.using(language):
        code = cli.main(_command(trial.repo, trial.dataset, trial.profile, trial.diff,
                                 "avaliar-diff", "--mostrar-casos", "2", output="text"))
    out, err = capsys.readouterr()
    assert code == 1 and out.count(heading) == 2
    with i18n.using(language):
        assert i18n.tr(rsi.COMPLETE_CASE_LOST) in out
    assert out.index(f"{heading} 8 ") < out.index(f"{heading} 9 ")
    displayed = out.split(f"{heading} 9 ")[1]
    assert "0 → 2" in displayed and "48 bytes" in displayed
    assert displayed.index(base) < displayed.index(candidate)
    _assert_private(trial, out + err)
