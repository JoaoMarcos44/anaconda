"""Pair pre-recorded positive and negative observations of the same label."""
from __future__ import annotations

import re


_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}")
# A compact input may repeat the same pairs across many groups. Bound the expanded report.
_MAX_COMPARISONS = 100_000


def _pairs(value, expected, groups):
    if (not isinstance(value, dict) or value.keys() - {"pairs", "baseline"}
            or not isinstance(value.get("pairs"), dict) or not value["pairs"]):
        raise ValueError("paired_controls exige pairs e aceita uma referência opcional em baseline.")
    if "baseline" in value and (not isinstance(value["baseline"], str) or len(value["baseline"]) > 80
                                or value["baseline"] not in groups):
        raise ValueError("paired_controls.baseline deve indicar um grupo avaliado.")
    pairs = value["pairs"]
    if len(pairs) * len(groups) > _MAX_COMPARISONS:
        raise ValueError(f"paired_controls excede {_MAX_COMPARISONS} comparações de par e grupo.")

    seen = set()
    checked = {}
    for key, pair in pairs.items():
        if (not isinstance(key, str) or not _ID.fullmatch(key) or not isinstance(pair, dict)
                or pair.keys() != {"positive", "negative", "finding"}
                or not all(isinstance(item, str) for item in pair.values())):
            raise ValueError("Cada par de paired_controls exige ID, positive, negative e finding.")
        positive, negative, finding = pair["positive"], pair["negative"], pair["finding"]
        if (positive not in expected or negative not in expected
                or finding not in expected[positive] or finding in expected[negative]):
            raise ValueError(f"paired_controls diverge do gabarito no par {key}.")
        for case in (positive, negative):
            observation = case, finding
            if observation in seen:
                raise ValueError(f"paired_controls repete uma observação no par {key}.")
            seen.add(observation)
        checked[key] = positive, negative, finding
    return checked


def _difference(current, other):
    return {key: sorted(set(current[key]) - set(other[key])) for key in ("missed", "false_positives")}


def classification(count, missed, false_positives):
    """Summarize one positive and one negative observation per distinct pair."""
    tp, fp = count - len(missed), len(false_positives)
    return {
        "tp": tp, "fp": fp, "tn": count - fp, "fn": len(missed),
        "precision": tp / (tp + fp) if tp + fp else None, "recall": tp / count,
    }


def score_controls(value, expected: dict[str, set[str]], groups: dict[str, dict[str, set[str]]]) -> dict:
    """Use only complete groups validated by the ordinary benchmark."""
    pairs = _pairs(value, expected, groups)
    count = len(pairs)
    results = {}
    for group, observations in groups.items():
        missed, false_positives = set(), set()
        for key, (positive, negative, finding) in pairs.items():
            if finding not in observations[positive]:
                missed.add(key)
            if finding in observations[negative]:
                false_positives.add(key)
        passed = count - len(missed | false_positives)
        results[group] = {
            "pairs": count, "passed": passed, **classification(count, missed, false_positives),
            "false_positive_rate": len(false_positives) / count, "pass_rate": passed / count,
            "missed": sorted(missed), "false_positives": sorted(false_positives),
        }
    if "baseline" in value:
        baseline = value["baseline"]
        reference = results[baseline]
        for group, metrics in results.items():
            if group != baseline:
                metrics.update(compared_to=baseline, regressions=_difference(metrics, reference),
                               recoveries=_difference(reference, metrics))
    return results
