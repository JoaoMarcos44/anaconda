"""Offline calibration thresholds and floating-point accuracy."""

from copy import deepcopy
import json
import math
from unittest.mock import patch

import pytest

from anaconda_harness import cli, local_tools
from anaconda_harness.calibration import score_calibration


@pytest.fixture
def trial():
    return {
        "metadata": {"synthetic": True},
        "cases": {
            "calculation": {"expected_findings": ["addition", "unobserved"]},
            "inventory": {"expected_findings": ["shortage"]},
        },
        "groups": {
            "A": {"calculation": ["unobserved"], "inventory": []},
            "B": {"calculation": [], "inventory": ["shortage"]},
        },
        "calibration": {
            "observations": {
                "add": {"case": "calculation", "finding": "addition"},
                "overflow": {"case": "calculation", "finding": "overflow"},
                "short": {"case": "inventory", "finding": "shortage"},
                "surplus": {"case": "inventory", "finding": "surplus"},
            },
            "groups": {
                "A": {"add": 1, "overflow": 0.5, "short": 0.5, "surplus": 0},
                "B": {"add": 0.5, "overflow": 1, "short": 0, "surplus": 0},
            },
        },
    }


def calibration_for_probabilities(probabilities, positive=()):
    observations = {
        str(index): {"case": "synthetic", "finding": str(index)}
        for index in range(len(probabilities))
    }
    predictions = {str(index): probability for index, probability in enumerate(probabilities)}
    return score_calibration(
        {"observations": observations, "groups": {"A": predictions}},
        {"synthetic": {str(index) for index in positive}}, {"A"},
    )["A"]


def test_brier_score_is_precise_and_independent_of_observation_order():
    probabilities = [1.0] + [1e-8] * 100
    forward = calibration_for_probabilities(probabilities)["brier_score"]
    backward = calibration_for_probabilities(list(reversed(probabilities)))["brier_score"]
    expected = math.fsum(probability ** 2 for probability in probabilities) / len(probabilities)
    assert forward == backward == expected


def test_bin_mean_confidence_is_precise_and_independent_of_observation_order():
    probabilities = [0.09] + [1e-18] * 100
    forward = calibration_for_probabilities(probabilities)["bins"][0]["mean_confidence"]
    backward = calibration_for_probabilities(list(reversed(probabilities)))["bins"][0]["mean_confidence"]
    expected = math.fsum(probabilities) / len(probabilities)
    assert forward == backward == expected


def test_ece_is_precise_and_independent_of_observation_order():
    probabilities = [0.09] + [1e-18] * 100
    forward = calibration_for_probabilities(probabilities)["ece"]
    backward = calibration_for_probabilities(list(reversed(probabilities)))["ece"]
    mean_confidence = math.fsum(probabilities) / len(probabilities)
    expected = len(probabilities) * mean_confidence / len(probabilities)
    assert forward == backward == expected


@pytest.mark.parametrize("reverse", [False, True])
def test_ece_retains_residual_when_bin_means_round_to_the_same_float(reverse):
    below_one = math.nextafter(1.0, 0.0)
    probabilities = [1.0, below_one]
    if reverse:
        probabilities.reverse()
    result = calibration_for_probabilities(probabilities, positive=(0, 1))
    assert result["bins"][-1]["mean_confidence"] == 1.0
    assert result["bins"][-1]["observed_fraction"] == 1.0
    assert result["ece"] == (1.0 - below_one) / 2 > 0


def test_ece_residuals_can_cancel_exactly_within_one_bin():
    result = calibration_for_probabilities([0.5, 0.5], positive=(0,))
    assert result["ece"] == 0.0


def test_ece_takes_absolute_value_before_combining_bins():
    result = calibration_for_probabilities([0.0, 1.0], positive=(0,))
    assert result["ece"] == 1.0


def test_thresholds_compare_only_labeled_observations_and_preserve_order(trial):
    trial["calibration"]["thresholds"] = [0.5, 1, 0, 0.75]
    with patch("socket.socket", side_effect=AssertionError("must stay offline")), \
         patch("subprocess.run", side_effect=AssertionError("must not run a provider")):
        report = local_tools.score(trial)

    a = report["groups"]["A"]["calibration"]["thresholds"]
    b = report["groups"]["B"]["calibration"]["thresholds"]
    assert a == [
        {"threshold": 0.5, "tp": 2, "fp": 1, "fn": 0, "tn": 1,
         "precision": 2 / 3, "recall": 1, "f1": 4 / 5},
        {"threshold": 1, "tp": 1, "fp": 0, "fn": 1, "tn": 2,
         "precision": 1, "recall": 1 / 2, "f1": 2 / 3},
        {"threshold": 0, "tp": 2, "fp": 2, "fn": 0, "tn": 0,
         "precision": 1 / 2, "recall": 1, "f1": 2 / 3},
        {"threshold": 0.75, "tp": 1, "fp": 0, "fn": 1, "tn": 2,
         "precision": 1, "recall": 1 / 2, "f1": 2 / 3},
    ]
    assert b[0] == {"threshold": 0.5, "tp": 1, "fp": 1, "fn": 1, "tn": 1,
                    "precision": 1 / 2, "recall": 1 / 2, "f1": 1 / 2}
    assert [row["threshold"] for row in b] == [0.5, 1, 0, 0.75]


def test_zero_denominators_and_zero_f1_are_distinct(trial):
    trial["cases"]["calculation"]["expected_findings"] = []
    trial["cases"]["inventory"]["expected_findings"] = []
    trial["calibration"]["thresholds"] = [1, 0]
    for probabilities in trial["calibration"]["groups"].values():
        probabilities.update({key: 0 for key in probabilities})
    rows = local_tools.score(trial)["groups"]["A"]["calibration"]["thresholds"]
    assert rows == [
        {"threshold": 1, "tp": 0, "fp": 0, "fn": 0, "tn": 4,
         "precision": None, "recall": None, "f1": None},
        {"threshold": 0, "tp": 0, "fp": 4, "fn": 0, "tn": 0,
         "precision": 0, "recall": None, "f1": 0},
    ]


def test_no_predicted_positive_still_has_zero_f1_when_false_negatives_exist(trial):
    trial["calibration"]["thresholds"] = [1]
    trial["calibration"]["groups"]["A"].update({key: 0 for key in trial["calibration"]["observations"]})
    row = local_tools.score(trial)["groups"]["A"]["calibration"]["thresholds"][0]
    assert row == {"threshold": 1, "tp": 0, "fp": 0, "fn": 2, "tn": 2,
                   "precision": None, "recall": 0, "f1": 0}


def test_threshold_limit_accepts_twenty_distinct_values(trial):
    thresholds = [index / 19 for index in range(20)][::-1]
    trial["calibration"]["thresholds"] = thresholds
    rows = local_tools.score(trial)["groups"]["A"]["calibration"]["thresholds"]
    assert [row["threshold"] for row in rows] == thresholds


def test_threshold_report_size_is_bounded_across_groups():
    thresholds = [index / 19 for index in range(20)]
    predictions = {str(index): {"x": 0} for index in range(500)}
    calibration = {
        "observations": {"x": {"case": "synthetic", "finding": "absent"}},
        "groups": predictions,
        "thresholds": thresholds,
    }
    result = score_calibration(calibration, {"synthetic": set()}, set(predictions))
    assert sum(len(group["thresholds"]) for group in result.values()) == 10_000

    predictions["extra"] = {"x": 0}
    with pytest.raises(ValueError, match="threshold"):
        score_calibration(calibration, {"synthetic": set()}, set(predictions))


@pytest.mark.parametrize("thresholds", [
    None, [], {}, "0.5", 0.5, [None], [True], [False], ["0.5"], [[]],
    [-0.01], [1.01], [math.nan], [math.inf], [-math.inf], [10 ** 400],
    [0.5, 0.5], [1, 1.0], [0, -0.0], [index / 20 for index in range(21)],
])
def test_invalid_thresholds_are_rejected(trial, thresholds):
    trial["calibration"]["thresholds"] = thresholds
    with pytest.raises(ValueError, match="threshold"):
        local_tools.score(trial)


def test_absent_thresholds_leave_the_calibration_contract_unchanged(trial):
    original = deepcopy(trial)
    report = local_tools.score(trial)
    for group in report["groups"].values():
        assert set(group["calibration"]) == {"count", "brier_score", "ece", "bins"}
    assert trial == original


def test_cli_benchmark_returns_thresholds_without_network_or_provider(tmp_path, trial, capsys):
    trial["calibration"]["thresholds"] = [0.5]
    path = tmp_path / "synthetic.json"
    path.write_text(json.dumps(trial), encoding="utf-8")
    with patch("socket.socket", side_effect=AssertionError("must stay offline")), \
         patch("subprocess.run", side_effect=AssertionError("must not run a provider")):
        assert cli.main(["--benchmark", str(path)]) == 0
    stdout, stderr = capsys.readouterr()
    assert not stderr
    assert json.loads(stdout)["groups"]["A"]["calibration"]["thresholds"][0]["tp"] == 2


def test_cli_benchmark_rejects_invalid_threshold_without_traceback(tmp_path, trial, capsys):
    trial["calibration"]["thresholds"] = [True]
    path = tmp_path / "synthetic.json"
    path.write_text(json.dumps(trial), encoding="utf-8")
    assert cli.main(["--benchmark", str(path)]) == 1
    stdout, stderr = capsys.readouterr()
    assert not stdout
    assert "threshold" in stderr and "Traceback" not in stderr
