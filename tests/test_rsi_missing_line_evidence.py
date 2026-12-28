"""Check legacy scores when neither selected-line count nor relevant recall is reported."""
from itertools import combinations
import json
import math
from statistics import fmean
from unittest.mock import Mock

import pytest

from anaconda_harness import ledger, rsi, rsi_cases
from tests.test_rsi import call, environment, journal
from tests.test_rsi_cases import draft, write_rows
from tests.test_rsi_checked_line_counts import local_command, measurement


def legacy_measurement(essential_hits, precision, *, essential_count=3, reverse=False, size=100):
    data = measurement((essential_hits / essential_count, 1.0), reverse=reverse, size=size)
    arm = next(row for row in data["casos"] if row["id"] == "private-one")["bracos"]["anaconda"]
    arm["precisao_relevantes"] = precision
    assert "linhas" not in arm and "recall_relevantes" not in arm
    arms = [row["bracos"]["anaconda"] for row in data["casos"]]
    data["agregados"]["geral"]["anaconda"]["precisao_relevantes_media"] = fmean(
        item["precisao_relevantes"] for item in arms
    )
    return data


def possible_scores(essential_count, relevant_count, source_count):
    """Enumerate all selections of essential, other relevant and unrelated lines."""
    essentials = set(range(essential_count))
    relevant = set(range(relevant_count))
    result = set()
    for size in range(source_count + 1):
        for selection in combinations(range(source_count), size):
            selected = set(selection)
            hits = len(selected & essentials)
            precision = len(selected & relevant) / size if size else 0.0
            result.add((hits, precision))
    return result


@pytest.mark.parametrize("essential_count,relevant_count,source_count", [
    (essential, relevant, source)
    for source in range(1, 5)
    for relevant in range(1, source + 1)
    for essential in range(1, relevant + 1)
] + [(3, 4, 5)])
def test_legacy_scores_match_all_small_line_selections(draft, essential_count, relevant_count, source_count):
    folder, cases, oracles = draft
    cases[0]["files"] = ["src/a.py"]
    oracles[0]["essenciais"] = {"src/a.py": list(range(1, essential_count + 1))}
    oracles[0]["relevantes"] = {"src/a.py": list(range(essential_count + 1, relevant_count + 1))}
    (folder / "casos" / "private-one" / "src" / "a.py").write_text("x\n" * source_count, encoding="utf-8")
    write_rows(folder / "casos.jsonl", cases)
    write_rows(folder / "gabarito.jsonl", oracles)
    checked = rsi_cases.inspect_cases(folder)
    possible = possible_scores(essential_count, relevant_count, source_count)
    precisions = {hits / size for size in range(1, source_count + 1) for hits in range(size + 1)}
    precisions.update({math.nextafter(0.0, 1.0), math.nextafter(0.5, 0.0),
                       math.nextafter(0.5, 1.0), math.nextafter(1.0, 0.0), round(2 / 3, 3)})
    for essential_hits in range(essential_count + 1):
        for precision in sorted(precisions):
            data = legacy_measurement(essential_hits, precision, essential_count=essential_count)
            if (essential_hits, precision) in possible:
                checked.validate_scores(data)
            else:
                with pytest.raises(rsi.InconsistentMetrics):
                    checked.validate_scores(data)


@pytest.mark.parametrize("hits,precision,valid", [
    (0, 0.0, True),
    (0, 0.5, True),
    (0, 1.0, True),
    (0, 1 / 3, False),
    (1, 0.0, False),
    (1, 0.5, True),
    (1, 1 / 3, False),
    (2, 2 / 3, True),
    (2, round(2 / 3, 3), False),
    (2, math.nextafter(2 / 3, 0.0), False),
    (2, math.nextafter(2 / 3, 1.0), False),
    (3, 0.75, True),
    (3, 0.8, True),
    (3, 0.6, False),
])
def test_legacy_score_boundaries_and_rounding(draft, hits, precision, valid):
    checked = rsi_cases.inspect_cases(draft[0])
    data = legacy_measurement(hits, precision)
    if valid:
        checked.validate_scores(data)
    else:
        with pytest.raises(rsi.InconsistentMetrics):
            checked.validate_scores(data)


def test_checked_cli_rejects_impossible_legacy_candidate(environment, draft, monkeypatch):
    _reject_legacy_candidate(environment, draft, monkeypatch, hits=1, precision=0.0, size=75)


def test_checked_cli_rejects_missing_separators_in_legacy_candidate(environment, draft, monkeypatch):
    # Four selected lines need three separators even if the text is empty.
    _reject_legacy_candidate(environment, draft, monkeypatch, hits=3, precision=0.75, size=2)


def _reject_legacy_candidate(environment, draft, monkeypatch, *, hits, precision, size):
    repo, _, profile = environment
    folder, _, _ = draft
    rsi.seal_dataset(folder)
    baseline = legacy_measurement(0, 0.0)
    candidate = legacy_measurement(hits, precision, reverse=True, size=size)
    evaluate = Mock(side_effect=[baseline, candidate])
    monkeypatch.setattr(rsi, "evaluate_with_ab", evaluate)
    monkeypatch.setattr(rsi, "_test_candidate", Mock(return_value=[]))
    monkeypatch.setattr(rsi, "_apply_checked", Mock(return_value=[]))
    blocked = Mock(side_effect=AssertionError("a local candidate must not send a request"))
    monkeypatch.setattr(rsi.implementation, "send", blocked)
    monkeypatch.setattr(rsi, "metrics_request", blocked)
    command, reply = local_command(repo, folder, profile, "--check-cases")
    code, out, err, _ = call(command, [reply])
    report = json.loads(out)
    assert code == 1 and report["status"] == "rejected"
    assert report["reason"] == "inconsistent_metrics" and report["candidate"] is None
    assert evaluate.call_count == 2
    blocked.assert_not_called()
    patch, = ledger.patches(profile)
    assert [event["estado"] for event in patch["transicoes"]] == ["PROPOSTO", "REJEITADO"]
    output = out + err + json.dumps(journal(profile)) + json.dumps(patch)
    assert "private" not in output
