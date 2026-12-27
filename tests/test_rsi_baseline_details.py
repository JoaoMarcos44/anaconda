"""Baseline case diagnostics expose bounded, anonymous measurements only."""
from difflib import ndiff
import json
import re
from statistics import fmean
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from anaconda_harness import i18n, rsi
from tests.test_ab_context import write_root
from tests.test_rsi import CASE_SECRET, environment
from tests.test_rsi_baseline import accepted, arguments, baseline


PRIVATE_ERROR = "private-evaluator-error-from-source"
PRIVATE_QUERY = "private-query-text"
PRIVATE_SOURCE = "private-source.py"

# The physical lines include blank lines in casos.jsonl. All recall and precision
# values can result from integer selections of the marked essential lines.
CASES = [
    ("private-case-one", 2, 4, 0.0, 0.0, 0, False),
    ("private-case-two", 3, 4, 0.0, 0.0, 0, True),
    ("private-case-three", 5, 4, 0.5, 0.5, 24, False),
    ("private-case-four", 6, 8, 0.5, 0.25, 96, False),
    ("private-case-five", 8, 8, 0.75, 0.75, 48, False),
    ("private-case-six", 9, 4, 1.0, 0.5, 48, False),
    ("private-case-seven", 10, 8, 0.5, 0.25, 96, False),
    ("private-case-eight", 12, 10, 0.8, 1.0, 48, False),
    ("private-case-nine", 14, 4, 0.0, 0.0, 0, True),
]

EXPECTED_DETAILS = [
    {"line": 3, "essential_lines": 4, "missing_lines": 4, "recall": 0.0,
     "precision": 0.0, "bytes": 0, "failed": True},
    {"line": 14, "essential_lines": 4, "missing_lines": 4, "recall": 0.0,
     "precision": 0.0, "bytes": 0, "failed": True},
    {"line": 2, "essential_lines": 4, "missing_lines": 4, "recall": 0.0,
     "precision": 0.0, "bytes": 0, "failed": False},
    {"line": 6, "essential_lines": 8, "missing_lines": 4, "recall": 0.5,
     "precision": 0.25, "bytes": 96, "failed": False},
    {"line": 10, "essential_lines": 8, "missing_lines": 4, "recall": 0.5,
     "precision": 0.25, "bytes": 96, "failed": False},
    {"line": 5, "essential_lines": 4, "missing_lines": 2, "recall": 0.5,
     "precision": 0.5, "bytes": 24, "failed": False},
    {"line": 8, "essential_lines": 8, "missing_lines": 2, "recall": 0.75,
     "precision": 0.75, "bytes": 48, "failed": False},
    {"line": 12, "essential_lines": 10, "missing_lines": 2, "recall": 0.8,
     "precision": 1.0, "bytes": 48, "failed": False},
    {"line": 9, "essential_lines": 4, "missing_lines": 0, "recall": 1.0,
     "precision": 0.5, "bytes": 48, "failed": False},
]

BASELINE_FIELDS = {
    "status", "schema_version", "source", "commit", "manifest_sha256",
    "evaluator_sha256", "reference_sha256", "metrics",
}


def measured_cases():
    rows = []
    for name, _, _, recall, precision, size, failed in CASES:
        arm = {"completo": recall == 1.0, "recall_essenciais": recall,
               "precisao_relevantes": precision, "bytes": size}
        if failed:
            # A failure is the presence of the field, even if its value is empty.
            arm["erro"] = PRIVATE_ERROR if name == "private-case-two" else ""
        rows.append({"id": name, "linguagem": "python", "defeito": "private-defect",
                     "bracos": {"anaconda": arm, "arquivo_alvo": dict(arm)}})
    arms = [row["bracos"]["anaconda"] for row in rows]
    aggregate = {
        "casos": len(arms), "completos": sum(arm["completo"] for arm in arms),
        "falhas": sum("erro" in arm for arm in arms), "bytes_total": sum(arm["bytes"] for arm in arms),
        "recall_essenciais_medio": fmean(arm["recall_essenciais"] for arm in arms),
        "precisao_relevantes_media": fmean(arm["precisao_relevantes"] for arm in arms),
    }
    groups = {"anaconda": aggregate, "arquivo_alvo": dict(aggregate)}
    return {"casos": rows[::-1], "agregados": {"geral": groups, "por_linguagem": {"python": groups}}}


def write_detailed_cases(dataset):
    inputs = [(name, "python", PRIVATE_SOURCE, "x = 1\n" * 20, PRIVATE_QUERY, "private-symbol",
               list(range(1, essential + 1)), [])
              for name, _, essential, _, _, _, _ in CASES]
    write_root(dataset, inputs)
    records = (dataset / "casos.jsonl").read_text(encoding="utf-8").splitlines()
    physical = []
    for record, (_, line, *_) in zip(records, CASES, strict=True):
        while len(physical) + 1 < line:
            physical.append(" ")
        physical.append(record)
    (dataset / "casos.jsonl").write_text("\n".join(physical) + "\n", encoding="utf-8")
    rsi.seal_dataset(dataset)


@pytest.fixture
def detailed(baseline, tmp_path, monkeypatch):
    dataset = tmp_path / "case-details"
    write_detailed_cases(dataset)
    evaluation = measured_cases()
    evaluate = Mock(return_value=evaluation)
    monkeypatch.setattr(rsi, "evaluate_with_ab", evaluate)
    accepted(monkeypatch, baseline.repo)
    return SimpleNamespace(repo=baseline.repo, dataset=dataset, profile=baseline.profile,
                           evaluation=evaluation, evaluate=evaluate)


def assert_private(output):
    for value in (PRIVATE_ERROR, PRIVATE_QUERY, PRIVATE_SOURCE, "private-symbol", "private-defect",
                  *(case[0] for case in CASES)):
        assert value not in output


@pytest.mark.parametrize("language,action,flag,limit", [
    ("en", "baseline", "--show-cases", 100),
    ("pt", "base", "--mostrar-casos", 100),
    ("en", "baseline", "--mostrar-casos", 3),
    ("pt", "base", "--show-cases", 1),
])
def test_details_use_physical_lines_sorted_and_limited(detailed, capsys, language, action, flag, limit):
    with i18n.using(language):
        code = rsi.main_cli(arguments(detailed.repo, detailed.dataset, action, flag, str(limit)))
    out, err = capsys.readouterr()
    assert code == 0
    report = json.loads(out)
    assert report["status"] == "measured"
    assert set(report) == BASELINE_FIELDS | {"case_details"}
    assert report["case_details"] == EXPECTED_DETAILS[:limit]
    assert all(type(row["failed"]) is bool for row in report["case_details"])
    assert_private(out + err)
    detailed.evaluate.assert_called_once()
    assert not detailed.profile.exists()


@pytest.mark.parametrize("options", [[], ["--check-cases"]])
def test_details_are_absent_without_an_explicit_request(detailed, capsys, options):
    code = rsi.main_cli(arguments(detailed.repo, detailed.dataset, "baseline", *options))
    out, err = capsys.readouterr()
    assert code == 0
    report = json.loads(out)
    assert report["status"] == "measured"
    assert set(report) == BASELINE_FIELDS
    assert_private(out + err)


@pytest.mark.parametrize("flag,value", [
    ("--show-cases", "0"), ("--show-cases", "101"), ("--show-cases", "-1"),
    ("--mostrar-casos", "1.5"), ("--mostrar-casos", "abc"),
])
def test_invalid_limits_are_refused_before_confirmation(baseline, monkeypatch, capsys, flag, value):
    read = Mock(side_effect=AssertionError("unexpected confirmation"))
    worktree = Mock(side_effect=AssertionError("unexpected worktree"))
    monkeypatch.setattr(rsi.prompt_privacy, "read_line", read)
    monkeypatch.setattr(rsi, "with_worktree", worktree)
    try:
        code = rsi.main_cli(arguments(baseline.repo, baseline.dev, "baseline", f"{flag}={value}"))
    except SystemExit as exc:
        code = exc.code
    capsys.readouterr()
    assert code == 2
    read.assert_not_called()
    worktree.assert_not_called()
    assert not baseline.fake.evaluations


@pytest.mark.parametrize("flag", ["--show-cases", "--mostrar-casos"])
def test_details_validate_the_dataset_before_confirmation(baseline, monkeypatch, capsys, flag):
    read = Mock(side_effect=AssertionError("unexpected confirmation"))
    worktree = Mock(side_effect=AssertionError("unexpected worktree"))
    monkeypatch.setattr(rsi.prompt_privacy, "read_line", read)
    monkeypatch.setattr(rsi, "with_worktree", worktree)
    code = rsi.main_cli(arguments(baseline.repo, baseline.dev, "baseline", flag, "1"))
    out, err = capsys.readouterr()
    assert code == 1
    report = json.loads(out)
    assert report["status"] == "invalid" and report["reason"] == "invalid_record"
    assert "case_details" not in report
    assert CASE_SECRET not in out + err and str(baseline.dev) not in out + err
    read.assert_not_called()
    worktree.assert_not_called()
    assert not baseline.fake.evaluations


@pytest.mark.parametrize("mismatch", ["id", "language", "missing_id", "duplicate_id"])
def test_details_reject_wrong_evaluator_identity(detailed, capsys, mismatch):
    rows = detailed.evaluation["casos"]
    if mismatch == "id":
        rows[0]["id"] = "private-unexpected-id"
    elif mismatch == "language":
        rows[0]["linguagem"] = "go"
    elif mismatch == "missing_id":
        del rows[0]["id"]
    else:
        rows[0]["id"] = rows[1]["id"]
    code = rsi.main_cli(arguments(detailed.repo, detailed.dataset, "baseline", "--show-cases", "100"))
    out, err = capsys.readouterr()
    assert code == 1
    report = json.loads(out)
    assert report["status"] == "failed" and report["reason"] == "case_mismatch"
    assert "case_details" not in report
    assert "private-unexpected-id" not in out + err
    assert_private(out + err)
    detailed.evaluate.assert_called_once()


def test_details_never_invent_a_count_from_an_impossible_recall(detailed, capsys):
    # A quarter line cannot be selected. Even the aggregate agrees with this bad measurement.
    rows = detailed.evaluation["casos"]
    rows[-1]["bracos"]["anaconda"]["recall_essenciais"] = 0.0625
    aggregate = detailed.evaluation["agregados"]["geral"]["anaconda"]
    aggregate["recall_essenciais_medio"] = fmean(row["bracos"]["anaconda"]["recall_essenciais"] for row in rows)
    code = rsi.main_cli(arguments(detailed.repo, detailed.dataset, "base", "--mostrar-casos", "1"))
    out, err = capsys.readouterr()
    report = json.loads(out)
    assert code == 1 and report["status"] == "failed"
    assert report["reason"] == "inconsistent_metrics" and "case_details" not in report
    assert_private(out + err)


@pytest.mark.parametrize("language,action,flag", [
    ("en", "baseline", "--show-cases"), ("pt", "base", "--mostrar-casos"),
])
def test_text_adds_anonymous_case_diagnostics(detailed, capsys, language, action, flag):
    base = [action, "--repo", str(detailed.repo), "--dev-set", str(detailed.dataset)]
    with i18n.using(language):
        assert rsi.main_cli(base) == 0
        without, first_err = capsys.readouterr()
        assert rsi.main_cli([*base, flag, "1"]) == 0
        with_details, second_err = capsys.readouterr()
    added = "\n".join(line[2:] for line in ndiff(without.splitlines(), with_details.splitlines())
                      if line.startswith("+ "))
    assert added.strip()
    # Check displayed quantities without coupling the test to translated labels or layout.
    for quantity in (3, 4, 0):
        assert re.search(rf"(?<!\d){quantity}(?!\d)", added)
    assert_private(without + first_err + with_details + second_err)
