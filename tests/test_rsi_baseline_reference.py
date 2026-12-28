"""A standalone baseline can require the same reference arms without opening a profile."""
from copy import deepcopy
import json
from unittest.mock import Mock

import pytest

from anaconda_harness import i18n, rsi
from tests.test_rsi import CASE_SECRET, environment
from tests.test_rsi_baseline import accepted, arguments, baseline
from tests.test_rsi_baseline_details import assert_private, detailed
from tests.test_rsi_reference_pin import PRIVATE_REFERENCE, measurement, swap_references


def invoke(argv, capsys, expected=0):
    try:
        code = rsi.main_cli(argv)
    except SystemExit as exc:
        code = exc.code
    out, notice = capsys.readouterr()
    assert code == expected
    assert CASE_SECRET not in out + notice and PRIVATE_REFERENCE not in out + notice
    return out, notice


@pytest.mark.parametrize("action,flag", [("base", "--referencias-sha256"), ("baseline", "--reference-sha256")])
@pytest.mark.parametrize("language", ["en", "pt"])
def test_pin_in_notice_before_consent_and_in_results_after_measurement(baseline, monkeypatch, capsys,
                                                                      action, flag, language):
    before = measurement()
    current = measurement(6)
    current["casos"].reverse()
    evaluate = Mock(side_effect=[before, current, deepcopy(current)])
    monkeypatch.setattr(rsi, "evaluate_with_ab", evaluate)
    answer = accepted(monkeypatch, baseline.repo)
    args = arguments(baseline.repo, baseline.dev, action)
    with i18n.using(language):
        original = json.loads(invoke(args, capsys)[0])
        pin = original["reference_sha256"]
        assert "expected_reference_sha256" not in original and "reference_check" not in original
        out, notice = invoke([*args, flag, pin.upper(), "--measurements", "2"], capsys)
    report = json.loads(out)
    assert notice.index(pin) < notice.index("MEDIR ")
    assert ("pending" if language == "en" else "pendente") in notice
    assert report["status"] == "measured" and report["measurements"] == 2
    assert report["expected_reference_sha256"] == pin == report["reference_sha256"]
    assert report["reference_check"] == "verified"
    assert report["metrics"]["completos"] > original["metrics"]["completos"]
    assert evaluate.call_count == 3 and answer.call_count == 2
    baseline.unexpected.assert_not_called()
    assert not baseline.profile.exists()


@pytest.mark.parametrize("change", ["redistributed", "budget", "language", "defect"])
def test_pin_rejects_reference_drift_including_identical_aggregate_scores(baseline, monkeypatch, capsys, change):
    original = measurement()
    data = swap_references(original) if change == "redistributed" else deepcopy(original)
    if change == "budget":
        data["orcamento_bytes"] = 6000
    elif change == "language":
        for row in data["casos"]:
            row["linguagem"] = "rs"
        totals = data["agregados"]["por_linguagem"]
        totals["rs"] = totals.pop("py")
    elif change == "defect":
        data["casos"][0]["defeito"] = "private-change-do-not-print"
    assert data["agregados"]["geral"] == original["agregados"]["geral"]
    pin = rsi._reference_digest(original)
    assert pin != rsi._reference_digest(data)
    evaluate = Mock(return_value=data)
    monkeypatch.setattr(rsi, "evaluate_with_ab", evaluate)
    accepted(monkeypatch, baseline.repo)
    args = arguments(baseline.repo, baseline.dev, "base", "--reference-sha256", pin)
    out, notice = invoke(args, capsys, 1)
    assert "private-change-do-not-print" not in out + notice
    report = json.loads(out)
    assert set(report) == {"status", "message", "reason"}
    assert report["status"] == "failed" and report["reason"] == "reference_mismatch"
    evaluate.assert_called_once()
    baseline.unexpected.assert_not_called()
    assert not baseline.profile.exists()


@pytest.mark.parametrize("language,expected", [
    ("pt", "A base corresponde aos resultados de referência esperados."),
    ("en", "The baseline matches the expected reference results."),
])
def test_text_verification_is_shown_only_after_a_stable_measurement(baseline, monkeypatch, capsys, language, expected):
    data = measurement()
    pin = rsi._reference_digest(data)
    monkeypatch.setattr(rsi, "evaluate_with_ab", Mock(side_effect=[data, swap_references(data)]))
    accepted(monkeypatch, baseline.repo)
    args = ["base", "--repo", str(baseline.repo), "--dev-set", str(baseline.dev), "--referencias-sha256", pin]
    with i18n.using(language):
        out, err = invoke(args, capsys)
        assert expected in out and expected not in err and pin in out and pin in err
        out, err = invoke(args, capsys, 1)
        assert expected not in out + err
        assert ("diverge" if language == "pt" else "does not match") in out
        assert pin in err and pin not in out


@pytest.mark.parametrize("invalid", ["", "a" * 63, "a" * 65, "g" * 64, "Ａ" * 64, "a" * 63 + " "])
def test_bad_pin_fails_before_consent_or_checkout(baseline, monkeypatch, capsys, invalid):
    blocked = Mock(side_effect=AssertionError("unexpected execution"))
    monkeypatch.setattr(rsi.prompt_privacy, "read_line", blocked)
    monkeypatch.setattr(rsi, "with_worktree", blocked)
    argv = arguments(baseline.repo, baseline.dev, "base", "--reference-sha256=" + invalid)
    with i18n.using("en"):
        out, err = invoke(argv, capsys, 2)
    assert not out and "64 hexadecimal digits" in err
    assert not baseline.profile.exists()
    blocked.assert_not_called()


def test_refusal_still_cancels_a_pinned_measurement(baseline, monkeypatch, capsys):
    pin = "a" * 64
    monkeypatch.setattr(rsi.prompt_privacy, "read_line", Mock(return_value=""))
    args = arguments(baseline.repo, baseline.dev, "base", "--reference-sha256", pin)
    out, err = invoke(args, capsys, 1)
    assert json.loads(out)["status"] == "cancelled"
    assert pin in err and "verified" not in out
    assert not baseline.fake.evaluations and not baseline.profile.exists()


def test_unstable_repetition_does_not_claim_reference_verification(baseline, monkeypatch, capsys):
    data = measurement()
    pin = rsi._reference_digest(data)
    monkeypatch.setattr(rsi, "evaluate_with_ab", Mock(side_effect=[data, measurement(6)]))
    accepted(monkeypatch, baseline.repo)
    args = arguments(baseline.repo, baseline.dev, "baseline", "--reference-sha256", pin, "--medicoes", "2")
    out, _ = invoke(args, capsys, 1)
    report = json.loads(out)
    assert report["reason"] == "unstable_measurement" and "reference_check" not in report


@pytest.mark.parametrize("flag", ["--require-zero-failures", "--exigir-todos-completos"])
def test_matching_references_never_relax_quality_checks(detailed, capsys, flag):
    pin = rsi._reference_digest(detailed.evaluation)
    args = arguments(detailed.repo, detailed.dataset, "base", "--reference-sha256", pin, flag, "--show-cases", "1")
    out, err = invoke(args, capsys, 1)
    assert_private(out + err)
    report = json.loads(out)
    assert report["status"] == "failed" and report["reason"] == "case_failures"
    assert len(report["case_details"]) == 1 and report["reference_check"] == "verified"
    assert report["metrics"]["falhas"] == 2 and not detailed.profile.exists()


def test_wrong_reference_discloses_no_metrics_or_individual_cases(detailed, capsys):
    pin = "a" * 64
    assert pin != rsi._reference_digest(detailed.evaluation)
    args = arguments(detailed.repo, detailed.dataset, "base", "--reference-sha256", pin, "--mostrar-casos", "100")
    out, err = invoke(args, capsys, 1)
    assert_private(out + err)
    report = json.loads(out)
    assert report["reason"] == "reference_mismatch"
    assert set(report) == {"status", "reason", "message"}
    assert not detailed.profile.exists()
