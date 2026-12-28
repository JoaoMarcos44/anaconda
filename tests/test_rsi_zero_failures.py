"""A local baseline can require zero ANACONDA case errors without hiding diagnostics."""
import json
from unittest.mock import Mock

import pytest

from anaconda_harness import i18n, rsi
from tests.test_rsi import CASE_SECRET, environment
from tests.test_rsi_baseline import arguments, baseline
from tests.test_rsi_baseline_details import (BASELINE_FIELDS, EXPECTED_DETAILS, assert_private, detailed)


@pytest.mark.parametrize("language,command,option", [
    ("en", "baseline", "--require-zero-failures"),
    ("pt", "base", "--exigir-zero-falhas"),
    ("en", "base", "--exigir-zero-falhas"),
    ("pt", "baseline", "--require-zero-failures"),
])
@pytest.mark.parametrize("more", [(), ("--check-cases",), ("--show-cases", "1")])
def test_failure_count_controls_the_exit_code_even_when_diagnostics_are_limited(
        detailed, capsys, language, command, option, more):
    args = arguments(detailed.repo, detailed.dataset, command, option, *more)
    with i18n.using(language):
        code = rsi.main_cli(args)
    out, err = capsys.readouterr()
    assert code == 1
    report = json.loads(out)
    assert report["status"] == "failed" and report["reason"] == "case_failures"
    assert ("Base rejeitada" if language == "pt" else "Baseline rejected") in report["message"]
    assert report["metrics"] == rsi.Metrics.from_ab(detailed.evaluation).to_record()
    assert report["metrics"]["falhas"] == 2
    fields = BASELINE_FIELDS | {"message", "reason"}
    if "--show-cases" in more:
        fields.add("case_details")
        assert report["case_details"] == EXPECTED_DETAILS[:1]
    assert set(report) == fields
    assert report["commit"] == rsi._head(detailed.repo)
    assert report["manifest_sha256"] == rsi.verify_seal(detailed.dataset)
    assert_private(out + err)
    detailed.evaluate.assert_called_once()
    assert not detailed.profile.exists()


@pytest.mark.parametrize("language", ["pt", "en"])
def test_rejected_measurement_in_text_shows_counts_and_no_success_message(detailed, capsys, language):
    args = arguments(detailed.repo, detailed.dataset, "baseline", "--require-zero-failures", "--show-cases", "1")
    args[args.index("json")] = "text"
    with i18n.using(language):
        code = rsi.main_cli(args)
        out, err = capsys.readouterr()
        assert i18n.tr("failures 2") in out and i18n.tr("Baseline metrics") in out
        assert i18n.tr("Local measurement complete. No proposal or journal entry was created.") not in out
    assert code == 1
    assert ("Base rejeitada" if language == "pt" else "Baseline rejected") in out
    assert "casos.jsonl" in out
    assert_private(out + err)
    assert not detailed.profile.exists()


def test_incomplete_recall_and_reference_errors_are_not_anaconda_execution_failures(detailed, capsys):
    evaluation = detailed.evaluation
    for case in evaluation["casos"]:
        case["bracos"]["anaconda"].pop("erro", None)
    for group in [evaluation["agregados"]["geral"], *evaluation["agregados"]["por_linguagem"].values()]:
        group["anaconda"]["falhas"] = 0
        assert group["arquivo_alvo"]["falhas"] == 2
    results = []
    for extra in (["--require-zero-failures"], ["--check-cases"]):
        code = rsi.main_cli(arguments(detailed.repo, detailed.dataset, "baseline", *extra))
        out, err = capsys.readouterr()
        assert code == 0
        assert_private(out + err)
        report = json.loads(out)
        assert set(report) == BASELINE_FIELDS and report["status"] == "measured"
        assert report["metrics"]["falhas"] == 0
        assert report["metrics"]["completos"] < report["metrics"]["casos"]
        results.append(report)
    assert results[0] == results[1]
    assert not detailed.profile.exists()


def test_zero_failure_check_validates_sealed_cases_before_confirmation(baseline, monkeypatch, capsys):
    read = Mock(side_effect=AssertionError("unexpected confirmation"))
    monkeypatch.setattr(rsi.prompt_privacy, "read_line", read)
    code = rsi.main_cli(arguments(baseline.repo, baseline.dev, "base", "--exigir-zero-falhas"))
    out, err = capsys.readouterr()
    report = json.loads(out)
    assert code == 1 and report["status"] == "invalid" and report["reason"] == "invalid_record"
    assert "metrics" not in report and CASE_SECRET not in out + err and str(baseline.dev) not in out + err
    read.assert_not_called()
    assert not baseline.fake.evaluations and not baseline.profile.exists()


def test_zero_failure_check_still_requires_commit_confirmation(detailed, monkeypatch, capsys):
    read = Mock(return_value="no")
    monkeypatch.setattr(rsi.prompt_privacy, "read_line", read)
    code = rsi.main_cli(arguments(detailed.repo, detailed.dataset, "baseline", "--require-zero-failures"))
    out, err = capsys.readouterr()
    report = json.loads(out)
    assert code == 1 and report["status"] == "cancelled"
    assert "metrics" not in report
    read.assert_called_once()
    detailed.evaluate.assert_not_called()
    assert_private(out + err)
    assert not detailed.profile.exists()


@pytest.mark.parametrize("invalid", ["mismatch", "inconsistent"])
def test_invalid_measurements_are_rejected_before_reporting_case_failures(detailed, capsys, invalid):
    if invalid == "mismatch":
        detailed.evaluation["casos"][0]["id"] = "unexpected-private-id"
    else:
        detailed.evaluation["agregados"]["geral"]["anaconda"]["falhas"] = 0
    code = rsi.main_cli(arguments(detailed.repo, detailed.dataset, "baseline", "--require-zero-failures"))
    out, err = capsys.readouterr()
    report = json.loads(out)
    assert code == 1 and report["status"] == "failed"
    assert report["reason"] == ("case_mismatch" if invalid == "mismatch" else "inconsistent_metrics")
    assert "metrics" not in report and "case_details" not in report
    assert "unexpected-private-id" not in out + err
    assert_private(out + err)
    assert not detailed.profile.exists()


@pytest.mark.parametrize("language, fragment", [("pt", "sair com c\u00f3digo 1"), ("en", "exit with code 1")])
def test_baseline_help_explains_the_local_exit_code(language, fragment, capsys):
    with i18n.using(language), pytest.raises(SystemExit) as stopped:
        rsi.main_cli(["base", "--help"])
    out = " ".join(capsys.readouterr().out.split())
    assert stopped.value.code == 0
    assert "--require-zero-failures" in out and "--exigir-zero-falhas" in out
    assert fragment in out


@pytest.mark.parametrize("reported, reason", [(8000, "case_failures"), (3000, "budget_mismatch")])
def test_budget_must_match_before_case_errors_are_reported(detailed, capsys, reported, reason):
    detailed.evaluation["orcamento_bytes"] = reported
    code = rsi.main_cli(arguments(detailed.repo, detailed.dataset, "base", "--exigir-zero-falhas",
                                  "--orcamento-bytes", "8000", "--mostrar-casos", "1"))
    out, err = capsys.readouterr()
    report = json.loads(out)
    assert code == 1 and report["reason"] == reason and report["status"] == "failed"
    if reported == 8000:
        assert report["budget_bytes"] == 8000
        assert report["case_details"] == EXPECTED_DETAILS[:1] and report["metrics"]["falhas"] == 2
    else:
        assert "case_details" not in report and "metrics" not in report
    assert_private(out + err)
    assert not detailed.profile.exists()


def test_even_one_empty_case_error_fails_the_strict_baseline(detailed, capsys):
    data = detailed.evaluation
    arms = [case["bracos"]["anaconda"] for case in data["casos"]]
    for arm in arms:
        if arm.get("erro"):
            del arm["erro"]
    assert [arm["erro"] for arm in arms if "erro" in arm] == [""]
    for group in [data["agregados"]["geral"], *data["agregados"]["por_linguagem"].values()]:
        group["anaconda"]["falhas"] = 1
    code = rsi.main_cli(arguments(detailed.repo, detailed.dataset, "base", "--exigir-zero-falhas"))
    out, err = capsys.readouterr()
    report = json.loads(out)
    assert code == 1 and report["reason"] == "case_failures"
    assert report["metrics"]["falhas"] == 1 and "case_details" not in report
    assert_private(out + err)
