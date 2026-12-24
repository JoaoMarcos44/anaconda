"""Score comparable, externally supplied binary probabilities."""

from __future__ import annotations

from bisect import bisect_right
from itertools import chain
import math
from typing import Any


MAX_THRESHOLD_ROWS = 10_000


def _probability(value: Any) -> bool:
    return type(value) in (int, float) and 0 <= value <= 1 and math.isfinite(value)


def _at_threshold(threshold, labels, predictions):
    tp = fp = fn = tn = 0
    for observation_id, label in labels.items():
        if predictions[observation_id] >= threshold:
            tp += label
            fp += 1 - label
        else:
            fn += label
            tn += 1 - label
    return {
        "threshold": threshold, "tp": tp, "fp": fp, "fn": fn, "tn": tn,
        "precision": tp / (tp + fp) if tp + fp else None,
        "recall": tp / (tp + fn) if tp + fn else None,
        "f1": 2 * tp / (2 * tp + fp + fn) if 2 * tp + fp + fn else None,
    }


def score_calibration(value: Any, expected: dict[str, set[str]], group_ids: set[str]) -> dict[str, Any]:
    if not isinstance(value, dict) or value.keys() - {"thresholds"} != {"observations", "groups"}:
        raise ValueError("calibration must contain observations and groups")
    observations = value["observations"]
    groups = value["groups"]
    if not isinstance(observations, dict) or not observations:
        raise ValueError("calibration observations must be a non-empty object")
    if not isinstance(groups, dict) or groups.keys() != group_ids:
        raise ValueError("calibration groups must match the benchmark groups")

    thresholds = None
    if "thresholds" in value:
        thresholds = value["thresholds"]
        if (not isinstance(thresholds, list) or not 1 <= len(thresholds) <= 20
                or not all(_probability(item) for item in thresholds)
                or len(set(thresholds)) != len(thresholds)):
            raise ValueError("calibration thresholds must be 1 to 20 distinct finite numbers between 0 and 1")
        if len(groups) * len(thresholds) > MAX_THRESHOLD_ROWS:
            raise ValueError("calibration thresholds exceed the group-threshold report limit")

    labels = {}
    seen = set()
    for observation_id, observation in observations.items():
        if (not isinstance(observation_id, str) or not observation_id.strip()
                or not isinstance(observation, dict) or set(observation) != {"case", "finding"}):
            raise ValueError("each calibration observation needs an ID, case, and finding")
        case_id, finding_id = observation["case"], observation["finding"]
        if (not isinstance(case_id, str) or case_id not in expected
                or not isinstance(finding_id, str) or not finding_id.strip()):
            raise ValueError("calibration observations must refer to a known case and non-empty finding")
        pair = case_id, finding_id
        if pair in seen:
            raise ValueError("calibration contains a duplicate case and finding")
        seen.add(pair)
        labels[observation_id] = int(finding_id in expected[case_id])

    edges = [index / 10 for index in range(1, 10)]
    results = {}
    for group_id, predictions in groups.items():
        if not isinstance(predictions, dict) or predictions.keys() != labels.keys():
            raise ValueError("calibration groups must provide every observation exactly once")
        confidence: list[list[float]] = [[] for _ in range(10)]
        observed = [0] * 10
        for observation_id, label in labels.items():
            probability = predictions[observation_id]
            if not _probability(probability):
                raise ValueError("calibration probability must be a finite number between 0 and 1")
            index = bisect_right(edges, probability)
            confidence[index].append(probability)
            observed[index] += label

        count = len(labels)
        bins = []
        ece_terms = []
        for index, probabilities in enumerate(confidence):
            size = len(probabilities)
            mean_confidence = math.fsum(probabilities) / size if size else None
            observed_fraction = observed[index] / size if size else None
            if size:
                ece_terms.append(abs(math.fsum(chain(probabilities, (-observed[index],)))))
            bins.append({
                "lower": index / 10,
                "upper": (index + 1) / 10,
                "upper_inclusive": index == 9,
                "count": size,
                "observed_fraction": observed_fraction,
                "mean_confidence": mean_confidence,
            })
        squared_error = math.fsum((predictions[observation_id] - label) ** 2
                                  for observation_id, label in labels.items())
        results[group_id] = {"count": count, "brier_score": squared_error / count,
                             "ece": math.fsum(ece_terms) / count, "bins": bins}
        if thresholds is not None:
            results[group_id]["thresholds"] = [_at_threshold(t, labels, predictions) for t in thresholds]
    return results
