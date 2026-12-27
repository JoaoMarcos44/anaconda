"""Infer whether scores can describe a selection when its line count is omitted."""
from itertools import combinations
import json
import math
from statistics import fmean
from unittest.mock import Mock

import pytest

from anaconda_harness import ledger, rsi, rsi_cases
from tests.test_rsi import call, environment, journal
from tests.test_rsi_cases import draft
from tests.test_rsi_checked_line_counts import local_command, measurement
from tests.test_rsi_local_preview import MARKER


def measured(essential_hits, relevant_hits, precision, *, reverse=False, size=100):
    data = measurement((essential_hits / 3, 1.0), reverse=reverse, size=size)
    case = next(row for row in data["casos"] if row["id"] == "private-one")
    arm = case["bracos"]["anaconda"]
    arm.update(recall_relevantes=relevant_hits / 4, precisao_relevantes=precision)
    assert "linhas" not in arm
    arms = [row["bracos"]["anaconda"] for row in data["casos"]]
    data["agregados"]["geral"]["anaconda"]["precisao_relevantes_media"] = fmean(
        item["precisao_relevantes"] for item in arms
    )
    return data


def possible_scores():
    """Enumerate every subset of 3 essential, 1 other relevant and 1 unrelated line."""
    essentials = {0, 1, 2}
    relevant = essentials | {3}
    result = set()
    for size in range(6):
        for selected in combinations(range(5), size):
            lines = set(selected)
            essential_hits = len(lines & essentials)
            relevant_hits = len(lines & relevant)
            precision = relevant_hits / size if size else 0.0
            result.add((essential_hits, relevant_hits, precision))
    return result


def test_missing_line_count_accepts_exactly_the_feasible_combinations(draft):
    checked = rsi_cases.inspect_cases(draft[0])
    possible = possible_scores()
    precisions = {hits / size for size in range(1, 6) for hits in range(size + 1)}
    precisions.update({math.nextafter(0.0, 1.0), math.nextafter(0.5, 0.0),
                       math.nextafter(0.5, 1.0), math.nextafter(1.0, 0.0)})
    for essential_hits in range(4):
        for relevant_hits in range(5):
            for precision in precisions:
                data = measured(essential_hits, relevant_hits, precision)
                if (essential_hits, relevant_hits, precision) in possible:
                    checked.validate_scores(data)
                else:
                    with pytest.raises(rsi.InconsistentMetrics):
                        checked.validate_scores(data)


@pytest.mark.parametrize("essential,relevant,precision,valid", [
    (0, 0, 0.0, True),
    (0, 0, 0.2, False),
    (2, 2, 0.0, False),
    (1, 1, 1 / 3, False),
    (1, 1, 0.3, False),
    (1, 1, 0.5, True),
    (1, 1, math.nextafter(0.5, 0.0), False),
    (1, 1, math.nextafter(0.5, 1.0), False),
    (1, 1, math.nextafter(0.0, 1.0), False),
    (3, 4, 1.0, True),
], ids=["empty", "positive-precision-without-hits", "zero-precision-with-hits",
        "not-enough-irrelevant-lines", "noninteger-denominator", "two-selected",
        "one-ulp-lower", "one-ulp-higher", "positive-subnormal", "all-relevant"])
def test_inferred_line_count_edge_cases(draft, essential, relevant, precision, valid):
    checked = rsi_cases.inspect_cases(draft[0])
    data = measured(essential, relevant, precision)
    if valid:
        checked.validate_scores(data)
    else:
        with pytest.raises(rsi.InconsistentMetrics) as caught:
            checked.validate_scores(data)
        assert "private" not in str(caught.value)


@pytest.mark.parametrize("precision,valid", [(2 / 3, True), (0.75, False)],
                         ids=["possible-improvement", "noninteger-denominator"])
def test_checked_cli_rejects_impossible_candidate_without_disclosing_cases(
        environment, draft, monkeypatch, precision, valid):
    repo, _, profile = environment
    folder, _, _ = draft
    rsi.seal_dataset(folder)
    baseline = measured(1, 1, 0.5)
    candidate = measured(2, 2, precision, reverse=True, size=75)

    def measure(_evaluator, checkout, _folder):
        source = (checkout / "calc.py").read_text(encoding="utf-8")
        assert source == ("def soma(a, b):\n    return a + b\n" if evaluate.call_count == 1
                          else f"def soma(a, b):\n    return a + b + 1  # {MARKER}\n")
        return baseline if evaluate.call_count == 1 else candidate

    evaluate = Mock(side_effect=measure)
    monkeypatch.setattr(rsi, "evaluate_with_ab", evaluate)
    blocked = Mock(side_effect=AssertionError("local evaluation must not send a provider request"))
    monkeypatch.setattr(rsi.implementation, "send", blocked)
    monkeypatch.setattr(rsi, "metrics_request", blocked)
    command, reply = local_command(repo, folder, profile, "--check-cases")
    code, out, err, _ = call(command, [reply])
    report = json.loads(out)
    assert code == (0 if valid else 1)
    assert report["status"] == ("validated" if valid else "rejected")
    if valid:
        assert report["candidate"] is not None
    else:
        assert report["reason"] == "inconsistent_metrics" and report["candidate"] is None
    assert "case_details" not in report and evaluate.call_count == 2
    blocked.assert_not_called()
    output = out + err + json.dumps(journal(profile)) + json.dumps(ledger.patches(profile))
    for private in ("private", "src/a.py", "src/b.py", "main.go", '"recall_relevantes"',
                    '"precisao_relevantes"', '"missing_lines"'):
        assert private not in output
