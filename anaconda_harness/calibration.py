"""Score comparable, externally supplied binary probabilities."""

from __future__ import annotations

from bisect import bisect_right
import math
from typing import Any


def score_calibration(value: Any, expected: dict[str, set[str]], group_ids: set[str]) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != {"observations", "groups"}:
        raise ValueError("calibration must contain observations and groups")
    observations = value["observations"]
    groups = value["groups"]
    if not isinstance(observations, dict) or not observations:
        raise ValueError("calibration observations must be a non-empty object")
    if not isinstance(groups, dict) or groups.keys() != group_ids:
        raise ValueError("calibration groups must match the benchmark groups")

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
        counts = [0] * 10
        confidence = [0.0] * 10
        observed = [0] * 10
        squared_error = 0.0
        for observation_id, label in labels.items():
            probability = predictions[observation_id]
            if (isinstance(probability, bool) or not isinstance(probability, (int, float))
                    or not 0 <= probability <= 1 or not math.isfinite(probability)):
                raise ValueError("calibration probability must be a finite number between 0 and 1")
            index = bisect_right(edges, probability)
            counts[index] += 1
            confidence[index] += probability
            observed[index] += label
            squared_error += (probability - label) ** 2

        count = len(labels)
        bins = []
        ece = 0.0
        for index, size in enumerate(counts):
            mean_confidence = confidence[index] / size if size else None
            observed_fraction = observed[index] / size if size else None
            if size:
                ece += size * abs(mean_confidence - observed_fraction) / count
            bins.append({
                "lower": index / 10,
                "upper": (index + 1) / 10,
                "upper_inclusive": index == 9,
                "count": size,
                "observed_fraction": observed_fraction,
                "mean_confidence": mean_confidence,
            })
        results[group_id] = {"count": count, "brier_score": squared_error / count, "ece": ece, "bins": bins}
    return results
