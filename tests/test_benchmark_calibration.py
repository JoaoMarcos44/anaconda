"""Calibration of explicitly imported binary predictions, entirely offline."""

from __future__ import annotations

from copy import deepcopy
import json
import math
from unittest.mock import patch

import pytest

from anaconda_harness import cli, local_tools, terminal


@pytest.fixture
def trial():
    return {
        "metadata": {"synthetic": True},
        "cases": {
            "one": {"expected_findings": ["present-one", "present-two"]},
            "two": {"expected_findings": ["present-three"]},
        },
        "groups": {
            "A": {"one": ["present-one"], "two": []},
            "B": {"one": [], "two": ["present-three"]},
        },
        "calibration": {
            "observations": {
                "zero": {"case": "one", "finding": "absent-one"},
                "one": {"case": "one", "finding": "present-one"},
                "mid": {"case": "two", "finding": "absent-two"},
                "last": {"case": "one", "finding": "present-two"},
                "end": {"case": "two", "finding": "present-three"},
            },
            "groups": {
                "A": {"zero": 0, "one": 0.1, "mid": 0.4, "last": 0.9, "end": 1},
                "B": {"zero": 0.5, "one": 0.5, "mid": 0.5, "last": 0.5, "end": 0.5},
            },
        },
    }


def run_benchmark(tmp_path, trial):
    path = tmp_path / "input.json"
    path.write_text(json.dumps(trial), encoding="utf-8")
    return local_tools.benchmark(path)


def test_calibration_brier_ece_and_fixed_bins(tmp_path, trial):
    with patch("socket.socket", side_effect=AssertionError("must stay offline")), \
         patch("subprocess.run", side_effect=AssertionError("must not run a provider")):
        report = run_benchmark(tmp_path, trial)

    assert (report["mode"], report["identity_status"]) == ("offline_import", "not_observed")
    assert report["metadata"] == {"synthetic": True}
    a = report["groups"]["A"]
    assert {key: a[key] for key in ("tp", "fp", "fn", "precision", "recall")} == {
        "tp": 1, "fp": 0, "fn": 2, "precision": 1.0, "recall": 1 / 3,
    }
    calibration = a["calibration"]
    assert calibration["count"] == 5
    assert calibration["brier_score"] == pytest.approx(0.196)
    assert calibration["ece"] == pytest.approx(0.28)
    bins = calibration["bins"]
    assert len(bins) == 10
    assert [bin_["count"] for bin_ in bins] == [1, 1, 0, 0, 1, 0, 0, 0, 0, 2]
    assert [bin_["upper_inclusive"] for bin_ in bins] == [False] * 9 + [True]
    assert (bins[0]["lower"], bins[0]["upper"]) == (0, 0.1)
    assert (bins[-1]["lower"], bins[-1]["upper"]) == (0.9, 1)
    assert bins[1]["mean_confidence"] == pytest.approx(0.1)
    assert bins[1]["observed_fraction"] == pytest.approx(1)
    assert bins[2]["mean_confidence"] is bins[2]["observed_fraction"] is None
    assert bins[-1]["mean_confidence"] == pytest.approx(0.95)
    assert bins[-1]["observed_fraction"] == pytest.approx(1)
    b = report["groups"]["B"]["calibration"]
    assert b["brier_score"] == pytest.approx(0.25)
    assert b["ece"] == pytest.approx(0.1)
    assert b["bins"][5]["count"] == 5
    assert b["bins"][5]["observed_fraction"] == pytest.approx(0.6)


def test_absent_calibration_preserves_previous_contract(tmp_path, trial):
    del trial["calibration"]
    report = run_benchmark(tmp_path, trial)
    assert report == {
        "mode": "offline_import", "identity_status": "not_observed", "metadata": {"synthetic": True},
        "groups": {
            "A": {"tp": 1, "fp": 0, "fn": 2, "precision": 1.0, "recall": 1 / 3},
            "B": {"tp": 1, "fp": 0, "fn": 2, "precision": 1.0, "recall": 1 / 3},
        },
    }


def test_corpus_labels_are_used_for_calibration(tmp_path):
    corpus = local_tools.benchmark_cases()
    answers = {case: [] for case in corpus["cases"]}
    trial = {
        "corpus": corpus["corpus"], "corpus_sha256": corpus["corpus_sha256"],
        "groups": {"A": answers},
        "calibration": {
            "observations": {
                "positive": {"case": "intervalo", "finding": "limite-final-excluido"},
                "negative": {"case": "saldo", "finding": "alerta-sem-suporte"},
            },
            "groups": {"A": {"positive": 1, "negative": 0}},
        },
    }
    report = run_benchmark(tmp_path, trial)
    assert report["corpus_sha256"] == corpus["corpus_sha256"]
    assert report["identity_status"] == "not_observed"
    assert report["groups"]["A"]["calibration"]["brier_score"] == 0
    assert report["groups"]["A"]["calibration"]["ece"] == 0


@pytest.mark.parametrize("probability", [True, False, -0.1, 1.1, "0.5", None, math.nan, math.inf, -math.inf])
def test_invalid_probability_is_rejected(tmp_path, trial, probability):
    trial["calibration"]["groups"]["A"]["zero"] = probability
    with pytest.raises(ValueError, match="probability"):
        run_benchmark(tmp_path, trial)


@pytest.mark.parametrize("mutation", [
    "null", "empty", "unknown_field", "observations_empty", "observations_not_object",
    "blank_id", "invalid_observation", "unknown_case", "invalid_case", "blank_finding", "invalid_finding",
    "extra_observation_field", "duplicate_pair", "groups_not_object", "missing_group", "extra_group",
    "invalid_predictions", "missing_observation", "extra_observation",
])
def test_incomplete_ambiguous_or_noncomparable_data_are_rejected(tmp_path, trial, mutation):
    calibration = trial["calibration"]
    observations = calibration["observations"]
    groups = calibration["groups"]
    if mutation == "null":
        trial["calibration"] = None
    elif mutation == "empty":
        trial["calibration"] = {}
    elif mutation == "unknown_field":
        calibration["unknown"] = True
    elif mutation == "observations_empty":
        calibration["observations"] = {}
    elif mutation == "observations_not_object":
        calibration["observations"] = []
    elif mutation == "blank_id":
        observations[" "] = observations.pop("zero")
    elif mutation == "invalid_observation":
        observations["zero"] = []
    elif mutation == "unknown_case":
        observations["zero"]["case"] = "missing"
    elif mutation == "invalid_case":
        observations["zero"]["case"] = []
    elif mutation == "blank_finding":
        observations["zero"]["finding"] = " "
    elif mutation == "invalid_finding":
        observations["zero"]["finding"] = []
    elif mutation == "extra_observation_field":
        observations["zero"]["label"] = 1
    elif mutation == "duplicate_pair":
        observations["one"] = deepcopy(observations["zero"])
    elif mutation == "groups_not_object":
        calibration["groups"] = []
    elif mutation == "missing_group":
        del groups["B"]
    elif mutation == "extra_group":
        groups["C"] = deepcopy(groups["B"])
    elif mutation == "invalid_predictions":
        groups["A"] = []
    elif mutation == "missing_observation":
        del groups["A"]["zero"]
    else:
        groups["A"]["other"] = 0.5
    with pytest.raises(ValueError, match="calibration"):
        run_benchmark(tmp_path, trial)


def test_probabilities_at_floating_point_bin_boundaries(tmp_path, trial):
    observations = trial["calibration"]["observations"]
    observations.clear()
    probabilities = {}
    for index, value in enumerate((0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1)):
        key = str(index)
        observations[key] = {"case": "one", "finding": "candidate-" + key}
        probabilities[key] = value
    trial["calibration"]["groups"] = {"A": probabilities, "B": probabilities}
    bins = run_benchmark(tmp_path, trial)["groups"]["A"]["calibration"]["bins"]
    assert [bin_["count"] for bin_ in bins] == [1] * 9 + [2]


def test_float_just_below_boundary_is_not_rounded_into_next_bin(tmp_path, trial):
    probabilities = trial["calibration"]["groups"]["A"]
    probabilities.update(zero=math.nextafter(0.9, 0), one=0.9, mid=0.5, last=0.5, end=0.5)
    bins = run_benchmark(tmp_path, trial)["groups"]["A"]["calibration"]["bins"]
    assert (bins[8]["count"], bins[9]["count"]) == (1, 1)


def test_duplicate_prediction_keys_are_rejected(tmp_path):
    path = tmp_path / "duplicate.json"
    path.write_text(
        '{"cases":{"one":{"expected_findings":[]}},"groups":{"A":{"one":[]}},'
        '"calibration":{"observations":{"x":{"case":"one","finding":"a"}},'
        '"groups":{"A":{"x":0.4,"x":0.6}}}}', encoding="utf-8"
    )
    with pytest.raises(ValueError, match="duplicate JSON key"):
        local_tools.benchmark(path)


def test_calibration_obeys_the_benchmark_byte_limit(tmp_path, trial):
    path = tmp_path / "input.json"
    data = json.dumps(trial).encode("utf-8")
    path.write_bytes(data)
    with patch.object(local_tools, "MAX_BENCHMARK_BYTES", len(data)):
        assert local_tools.benchmark(path)["groups"]["A"]["calibration"]["count"] == 5
        path.write_bytes(data + b" ")
        with pytest.raises(ValueError, match="exceeds"):
            local_tools.benchmark(path)


def test_cli_and_interactive_benchmark_expose_calibration_offline(tmp_path, trial, capsys):
    path = tmp_path / "input.json"
    path.write_text(json.dumps(trial), encoding="utf-8")
    with patch("socket.socket", side_effect=AssertionError("must stay offline")), \
         patch("subprocess.run", side_effect=AssertionError("must not run a provider")):
        assert cli.main(["--benchmark", str(path)]) == 0
        stdout, stderr = capsys.readouterr()
        assert not stderr
        assert json.loads(stdout)["groups"]["A"]["calibration"]["ece"] == pytest.approx(0.28)
        assert terminal.session(command=("/benchmark", str(path))) == 0
        stdout, stderr = capsys.readouterr()
        assert not stderr
        assert "brier score" in stdout and "observed fraction" in stdout


def test_cli_rejects_invalid_probability_without_traceback(tmp_path, trial, capsys):
    trial["calibration"]["groups"]["A"]["zero"] = 2
    path = tmp_path / "input.json"
    path.write_text(json.dumps(trial), encoding="utf-8")
    assert cli.main(["--benchmark", str(path)]) == 1
    stdout, stderr = capsys.readouterr()
    assert not stdout
    assert "probability" in stderr and "Traceback" not in stderr
