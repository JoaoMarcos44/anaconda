"""Checked measurements must be possible for each case's essential line count."""
import json
from itertools import combinations
from statistics import fmean
from unittest.mock import Mock

import pytest

from anaconda_harness import ledger, rsi, rsi_cases
from anaconda_harness.implementation import validated_diff
from tests.test_rsi import args_cycle, call, environment, journal
from tests.test_rsi_cases import draft
from tests.test_rsi_checked_measurements import PAIRS, measurement as paired_measurement
from tests.test_rsi_local_preview import PRODUCTION_DIFF


def measurement(recalls, *, reverse=False, size=100):
    """Keep all evaluator aggregates consistent with the individual results."""
    data = paired_measurement(PAIRS)
    # Simulate a selection containing only essential hits, or an empty selection.
    # The second case has no other relevant line from which to earn precision.
    for row, recall in zip(data["casos"], recalls, strict=True):
        row["bracos"]["anaconda"].update(
            completo=recall == 1, recall_essenciais=recall, precisao_relevantes=1.0 if recall else 0.0, bytes=size,
        )
    overall = data["agregados"]["geral"]["anaconda"]
    overall.update(completos=sum(recall == 1 for recall in recalls),
                   precisao_relevantes_media=fmean(row["bracos"]["anaconda"]["precisao_relevantes"]
                                                   for row in data["casos"]),
                   recall_essenciais_medio=fmean(recalls), bytes_total=size * len(recalls))
    if reverse:
        data["casos"].reverse()
    return data


def assert_private(text):
    for private in ("private", "src/a.py", "src/b.py", "main.go", '"missing_lines"'):
        assert private not in text


def test_missing_the_only_relevant_line_cannot_earn_perfect_precision(draft):
    data = measurement((1.0, 0.0))
    data["casos"][1]["bracos"]["anaconda"]["precisao_relevantes"] = 1.0
    data["agregados"]["geral"]["anaconda"]["precisao_relevantes_media"] = 1.0
    with pytest.raises(rsi.InconsistentMetrics):
        rsi_cases.inspect_cases(draft[0]).validate_scores(data)


@pytest.mark.parametrize("full_report", [False, True], ids=["precision-only", "with-relevant-recall"])
def test_all_scores_correspond_to_a_possible_subset_of_the_source_lines(draft, full_report):
    # The first fixture has three essential lines, one extra relevant line, and one unrelated line.
    checked = rsi_cases.inspect_cases(draft[0])
    essential = {1, 2, 3}
    relevant = essential | {4}
    for selected in range(6):
        possible = set()
        for lines in combinations(range(1, 6), selected):
            essential_hits = len(essential.intersection(lines))
            relevant_hits = len(relevant.intersection(lines))
            possible.add((essential_hits, relevant_hits))
        for hits in range(4):
            for matches in range(selected + 1):
                data = measurement((hits / 3, 0.0))
                arm = data["casos"][0]["bracos"]["anaconda"]
                arm.update(linhas=selected, precisao_relevantes=matches / selected if selected else 0.0)
                if full_report:
                    arm["recall_relevantes"] = matches / 4
                if (hits, matches) in possible:
                    details = checked.details(data, 2)
                    assert len(details) == 2
                    assert next(item for item in details if item["line"] == 1)["missing_lines"] == 3 - hits
                else:
                    with pytest.raises(rsi.InconsistentMetrics):
                        checked.details(data, 2)


@pytest.mark.parametrize("overrides", [
    {"linhas": True}, {"linhas": -1}, {"linhas": 4.0}, {"linhas": "4"}, {"linhas": 6},
    pytest.param({"linhas": 10**400}, id="huge-count"),
    {"linhas": 0, "precisao_relevantes": 1.0},
    {"precisao_relevantes": 0.7499999999999999},
    {"recall_relevantes": 0.5}, {"recall_relevantes": 0.7499999999999999},
    {"recall_relevantes": None}, {"recall_relevantes": False}, {"recall_relevantes": "private"},
])
def test_malformed_or_contradictory_line_reports_fail_without_exposing_values(draft, overrides):
    checked = rsi_cases.inspect_cases(draft[0])
    data = measurement((2 / 3, 1.0))
    arm = data["casos"][0]["bracos"]["anaconda"]
    arm.update(linhas=4, precisao_relevantes=0.75, recall_relevantes=0.75)
    arm.update(overrides)
    with pytest.raises(rsi.InconsistentMetrics) as caught:
        checked.details(data, 1)
    assert_private(str(caught.value))


@pytest.mark.parametrize("relevant,valid", [
    (0.25, False), (0.5, True), (0.75, True), (1.0, False), (2 / 3, False),
])
def test_relevant_recall_without_selected_count_still_uses_the_checked_union(draft, relevant, valid):
    checked = rsi_cases.inspect_cases(draft[0])
    data = measurement((2 / 3, 1.0))
    data["casos"][0]["bracos"]["anaconda"]["recall_relevantes"] = relevant
    if valid:
        assert len(checked.details(data, 2)) == 2
    else:
        with pytest.raises(rsi.InconsistentMetrics):
            checked.details(data, 2)


def local_command(repo, folder, profile, flag):
    diff = repo.parent / "candidate.diff"
    diff.write_bytes(PRODUCTION_DIFF.encode())
    command = ["rsi", "evaluate-diff", "--repo", str(repo), "--dev-set", str(folder),
               "--scope", ".", "--target", "calc.py", "--diff-file", str(diff),
               "--ledger-dir", str(profile), "--format", "json", flag]
    return command, "EXECUTAR " + rsi._sha(PRODUCTION_DIFF)[:12]


@pytest.mark.parametrize("flag", ["--check-cases", "--validar-casos"])
@pytest.mark.parametrize("recalls,valid,reverse", [
    ((0.0, 0.0), True, False),
    ((1 / 3, 1.0), True, True),
    ((2 / 3, 0.0), True, True),
    ((1.0, 1.0), True, False),
    ((0.5, 0.0), False, False),
    ((0.5, 1.0), False, True),
    ((2 / 3, 0.5), False, False),
    ((1.0, 2 / 3), False, True),
], ids=["zero-hits", "one-of-three", "two-of-three-reordered", "all-hits",
        "half-of-three", "half-of-three-reordered", "half-of-one", "two-thirds-of-one-reordered"])
def test_checked_baseline_accepts_only_possible_recalls(environment, draft, monkeypatch, flag, recalls, valid, reverse):
    repo, _, profile = environment
    folder, _, _ = draft
    rsi.seal_dataset(folder)
    evaluate = Mock(return_value=measurement(recalls, reverse=reverse))
    monkeypatch.setattr(rsi, "evaluate_with_ab", evaluate)
    command = ["rsi", "baseline", "--repo", str(repo), "--dev-set", str(folder), "--format", "json", flag]
    code, out, err, _ = call(command, ["MEDIR " + rsi._head(repo)[:12]])
    report = json.loads(out)
    assert code == (0 if valid else 1)
    assert report["status"] == ("measured" if valid else "failed")
    if not valid:
        assert report["reason"] == "inconsistent_metrics"
    assert "case_details" not in report and not profile.exists()
    evaluate.assert_called_once()
    assert_private(out + err)


@pytest.mark.parametrize("action,flag", [("cycle", "--check-cases"), ("evaluate-diff", "--validar-casos")])
def test_impossible_baseline_stops_before_a_proposal(environment, draft, monkeypatch, action, flag):
    repo, _, profile = environment
    folder, _, _ = draft
    rsi.seal_dataset(folder)
    evaluate = Mock(return_value=measurement((0.5, 1.0), reverse=True))
    monkeypatch.setattr(rsi, "evaluate_with_ab", evaluate)
    blocked = Mock(side_effect=AssertionError("no request or candidate after an invalid baseline"))
    monkeypatch.setattr(rsi, "metrics_request", blocked)
    monkeypatch.setattr(rsi.implementation, "send", blocked)
    monkeypatch.setattr(rsi, "patch_attempt", blocked)
    if action == "cycle":
        command = args_cycle((repo, folder, profile), "--authorized", flag)
        reply = "RSI"
    else:
        command, reply = local_command(repo, folder, profile, flag)
    code, out, err, _ = call(command, [reply])
    assert code == 1
    if action == "evaluate-diff":
        report = json.loads(out)
        assert report["status"] == "failed" and report["reason"] == "inconsistent_metrics"
    entries = journal(profile)
    assert [entry["tipo"] for entry in entries] == ["inicio", "abortado"]
    evaluate.assert_called_once()
    blocked.assert_not_called()
    assert_private(out + err + json.dumps(entries))


@pytest.mark.parametrize("flag", ["--check-cases", "--validar-casos"])
@pytest.mark.parametrize("recalls,valid", [
    ((2 / 3, 1.0), True),
    ((0.5, 1.0), False),
    ((2 / 3, 0.5), False),
    ((1.0, 2 / 3), False),
], ids=["possible", "half-of-three", "half-of-one", "two-thirds-of-one"])
def test_candidate_with_impossible_recall_is_rejected_before_validation(
        environment, draft, monkeypatch, flag, recalls, valid):
    repo, _, profile = environment
    folder, _, _ = draft
    rsi.seal_dataset(folder)
    evaluate = Mock(side_effect=[measurement((1 / 3, 0.0)), measurement(recalls, reverse=True, size=75)])
    monkeypatch.setattr(rsi, "evaluate_with_ab", evaluate)
    monkeypatch.setattr(rsi, "_test_candidate", Mock(return_value=[]))
    monkeypatch.setattr(rsi, "_apply_checked", Mock(return_value=[]))
    blocked = Mock(side_effect=AssertionError("a local candidate must not send a request"))
    monkeypatch.setattr(rsi.implementation, "send", blocked)
    monkeypatch.setattr(rsi, "metrics_request", blocked)
    command, reply = local_command(repo, folder, profile, flag)
    code, out, err, _ = call(command, [reply])
    report = json.loads(out)
    assert code == (0 if valid else 1)
    assert report["status"] == ("validated" if valid else "rejected")
    patch, = ledger.patches(profile)
    states = [event["estado"] for event in patch["transicoes"]]
    if valid:
        assert report["candidate"] is not None and states == ["PROPOSTO", "VALIDADO"]
    else:
        assert report["reason"] == "inconsistent_metrics" and report["candidate"] is None
        assert states == ["PROPOSTO", "REJEITADO"]
        with pytest.raises(ValueError, match="rejeitado"):
            validated_diff(profile, patch["id"])
    assert "case_details" not in report and evaluate.call_count == 2
    blocked.assert_not_called()
    assert_private(out + err + json.dumps(journal(profile)) + json.dumps(patch))
