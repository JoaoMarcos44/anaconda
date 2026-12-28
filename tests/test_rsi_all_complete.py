"""A baseline can require every essential line in every ANACONDA case."""
from copy import deepcopy
import json
from statistics import fmean
from unittest.mock import Mock

import pytest

from anaconda_harness import i18n, rsi
from tests.test_rsi import CASE_SECRET, environment
from tests.test_rsi_baseline import arguments, baseline
from tests.test_rsi_baseline_details import BASELINE_FIELDS, assert_private, detailed


def scores(detailed, *, partial=False):
    """All references keep the original failures and partial results."""
    data = detailed.evaluation
    arms = [row["bracos"]["anaconda"] for row in data["casos"]]
    for score in arms:
        score.pop("erro", None)
        score.update(recall_essenciais=1.0, completo=True, precisao_relevantes=1.0, bytes=90)
    if partial:
        # Leave just one essential line out of a four-line case.
        arms[-1].update(recall_essenciais=0.75, completo=False)
    for group in (data["agregados"]["geral"], *data["agregados"]["por_linguagem"].values()):
        group["anaconda"].update(falhas=0, completos=len(arms) - int(partial), bytes_total=90 * len(arms),
                                recall_essenciais_medio=fmean(arm["recall_essenciais"] for arm in arms),
                                precisao_relevantes_media=1.0)
        assert group["arquivo_alvo"]["falhas"] == 2


@pytest.mark.parametrize("command,flag,language", [
    ("baseline", "--require-all-complete", "en"),
    ("base", "--exigir-todos-completos", "pt"),
    ("base", "--require-all-complete", "pt"),
    ("baseline", "--exigir-todos-completos", "en"),
])
@pytest.mark.parametrize("extra", [(), ("--require-zero-failures", "--show-cases", "1")])
def test_one_missing_essential_line_is_enough(detailed, capsys, command, flag, language, extra):
    scores(detailed, partial=True)
    detailed.evaluation["orcamento_bytes"] = 8000
    args = arguments(detailed.repo, detailed.dataset, command, flag, "--budget-bytes", "8000", *extra)
    with i18n.using(language):
        code = rsi.main_cli(args)
    out, err = capsys.readouterr()
    report = json.loads(out)
    assert code == 1 and report["status"] == "failed" and report["reason"] == "incomplete_cases"
    assert ("linha essencial" if language == "pt" else "essential line") in report["message"]
    assert report["metrics"] == rsi.Metrics.from_ab(detailed.evaluation).to_record()
    assert report["metrics"]["completos"] == report["metrics"]["casos"] - 1
    assert report["metrics"]["falhas"] == 0 and report["budget_bytes"] == 8000
    assert report["manifest_sha256"] == rsi.verify_seal(detailed.dataset)
    assert report["commit"] == rsi._head(detailed.repo)
    fields = BASELINE_FIELDS | {"message", "reason", "budget_bytes"}
    if extra:
        fields.add("case_details")
        item, = report["case_details"]
        assert item["line"] == 2 and item["missing_lines"] == 1 and not item["failed"]
    assert set(report) == fields
    assert_private(out + err)
    assert not detailed.profile.exists()


@pytest.mark.parametrize("partial", [False, True])
def test_existing_modes_and_complete_results_keep_the_baseline_schema(detailed, capsys, partial):
    scores(detailed, partial=partial)
    results = []
    for options in ((), ("--require-zero-failures",), ("--require-all-complete",)):
        code = rsi.main_cli(arguments(detailed.repo, detailed.dataset, "baseline", *options))
        out, err = capsys.readouterr()
        assert_private(out + err)
        report = json.loads(out)
        if partial and "--require-all-complete" in options:
            assert code == 1 and report.pop("reason") == "incomplete_cases"
            assert report.pop("message") and report["status"] == "failed"
            report["status"] = "measured"
        else:
            assert code == 0
        assert set(report) == BASELINE_FIELDS and report["status"] == "measured"
        results.append(report)
    assert results[0] == results[1] == results[2]
    assert not detailed.profile.exists()


@pytest.mark.parametrize("more", [(), ("--exigir-zero-falhas",)])
def test_execution_failures_take_priority_over_incomplete_cases(detailed, capsys, more):
    code = rsi.main_cli(arguments(detailed.repo, detailed.dataset, "base", "--exigir-todos-completos", *more))
    out, err = capsys.readouterr()
    report = json.loads(out)
    assert code == 1 and report["reason"] == "case_failures" and report["metrics"]["falhas"] == 2
    assert_private(out + err)


@pytest.mark.parametrize("language", ["en", "pt"])
def test_text_and_help_explain_missing_essential_lines(detailed, capsys, language):
    scores(detailed, partial=True)
    args = arguments(detailed.repo, detailed.dataset, "baseline", "--require-all-complete")
    args[args.index("json")] = "text"
    with i18n.using(language):
        with pytest.raises(SystemExit) as stopped:
            rsi.main_cli(["base", "--help"])
        help_text = " ".join(capsys.readouterr().out.split())
        assert stopped.value.code == 0
        assert "--require-all-complete" in help_text and "--exigir-todos-completos" in help_text
        assert rsi.main_cli(args) == 1
        out, err = capsys.readouterr()
        assert i18n.tr("Baseline metrics") in out
        assert i18n.tr("Local measurement complete. No proposal or journal entry was created.") not in out
    phrase = "linha essencial" if language == "pt" else "essential line"
    assert phrase in out and phrase in help_text
    assert_private(out + err)


def test_complete_check_validates_before_consent_and_still_requires_it(baseline, detailed, capsys, monkeypatch):
    read = Mock(return_value="no")
    monkeypatch.setattr(rsi.prompt_privacy, "read_line", read)
    for dataset, status in [(baseline.dev, "invalid"), (detailed.dataset, "cancelled")]:
        code = rsi.main_cli(arguments(baseline.repo, dataset, "baseline", "--require-all-complete"))
        out, err = capsys.readouterr()
        report = json.loads(out)
        assert code == 1 and report["status"] == status and "metrics" not in report
        assert CASE_SECRET not in out + err
        assert_private(out + err)
        if status == "invalid":
            read.assert_not_called()
    read.assert_called_once()
    detailed.evaluate.assert_not_called()
    assert not baseline.profile.exists()


def test_inconsistent_case_report_never_gets_a_completeness_decision(detailed, capsys):
    scores(detailed, partial=True)
    detailed.evaluation["agregados"]["geral"]["anaconda"]["completos"] += 1
    code = rsi.main_cli(arguments(detailed.repo, detailed.dataset, "baseline", "--require-all-complete"))
    out, err = capsys.readouterr()
    report = json.loads(out)
    assert code == 1 and report["reason"] == "inconsistent_metrics"
    assert "metrics" not in report and "case_details" not in report
    assert_private(out + err)


@pytest.mark.parametrize("language,command,repeat,strict", [
    ("pt", "base", "--medicoes", "--exigir-todos-completos"),
    ("en", "baseline", "--measurements", "--require-all-complete"),
])
@pytest.mark.parametrize("result", ["complete", "partial", "failed", "unstable"])
def test_repeated_measurements_must_agree_before_deciding_completeness(
    detailed, capsys, language, command, repeat, strict, result,
):
    if result != "failed":
        scores(detailed, partial=result == "partial")
    if result == "unstable":
        first = deepcopy(detailed.evaluation)
        scores(detailed, partial=True)
        detailed.evaluate.side_effect = [first, detailed.evaluation]
    args = arguments(detailed.repo, detailed.dataset, command, strict, repeat, "2", "--show-cases", "1")
    with i18n.using(language):
        code = rsi.main_cli(args)
    out, err = capsys.readouterr()
    report = json.loads(out)
    assert_private(out + err)
    assert not detailed.profile.exists() and detailed.evaluate.call_count == 2
    assert code == int(result != "complete")
    assert report["status"] == ("measured" if result == "complete" else "failed")
    if result == "unstable":
        assert report["reason"] == "unstable_measurement"
        assert "metrics" not in report and "case_details" not in report
        return
    assert report.get("reason") == {"failed": "case_failures", "partial": "incomplete_cases"}.get(result)
    assert report["measurements"] == 2 and len(report["case_details"]) == 1
    assert report["metrics"] == rsi.Metrics.from_ab(detailed.evaluation).to_record()
