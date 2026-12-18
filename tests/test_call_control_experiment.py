"""End-to-end caller discrimination, no providers or target code."""
import json
from unittest.mock import patch

import pytest

from anaconda_harness import experiment, experiment_calls
from anaconda_harness.conversation import Prompt


def test_offline_caller_checks_use_identical_inputs_and_measure_real_previews(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with patch.object(Prompt, "submit", side_effect=AssertionError("transport")), \
         patch("socket.socket", side_effect=AssertionError("network")):
        assert experiment.main(["context-check"]) == 0
        report = json.loads(capsys.readouterr().out)
        assert experiment.main(["context-check", "--budget-bytes", "3200"]) == 0
        assert json.loads(capsys.readouterr().out) == report
    assert not list(tmp_path.iterdir())
    assert report["synthetic"] and report["model_calls"] == 0 and report["mode"] == "offline_context"
    assert report["protocol"] == "anaconda-python-callers-v1"
    assert len(report["cases"]) == 20
    assert report["prompt_bytes"] == sum(case["prompt_bytes"] for case in report["cases"].values())
    assert set(report["groups"]) == {"prompt", "search"}
    for group in report["groups"].values():
        metrics = group["paired_controls"]
        assert metrics["missed"] == metrics["false_positives"] == []
        assert metrics["passed"] == metrics["pairs"] == 10
        assert metrics["precision"] == metrics["recall"] == 1
    for key, case in report["cases"].items():
        assert case["search"] == case["prompt"] == key.endswith("_positive")
        assert len(case["commit"]) == 40 and 0 < case["source_bytes"] < case["prompt_bytes"] <= 3200


def test_no_score_if_the_base_target_is_missing(tmp_path, monkeypatch):
    original = experiment_calls.search_index

    def missing(index, query):
        value = original(index, query)
        value["coverage"]["python_parsed"] -= 1
        return value

    monkeypatch.setattr(experiment_calls, "search_index", missing)
    with pytest.raises(ValueError, match="inconclusiva"):
        experiment_calls.check_callers(tmp_path, 3200)


def test_no_score_if_the_prompt_cannot_fit(capsys):
    assert experiment.main(["context-check", "--budget-bytes", "150"]) == 1
    out, err = capsys.readouterr()
    assert not out and "orçamento" in err and "Traceback" not in err


def test_small_budget_reports_omissions_separately_from_search(tmp_path):
    report = experiment_calls.check_callers(tmp_path, 1960)
    assert report["groups"]["prompt"]["paired_controls"]["missed"]
    assert report["groups"]["search"]["paired_controls"]["missed"] == []
    assert report["budget_bytes"] == 1960 and all(r["prompt_bytes"] <= 1960 for r in report["cases"].values())


def test_binding_controls_measure_both_search_directions_and_real_prompts(capsys):
    with patch.object(Prompt, "submit", side_effect=AssertionError("transport")), \
         patch("socket.socket", side_effect=AssertionError("network")):
        assert experiment.main(["context-check", "--suite", "bindings"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["protocol"] == "anaconda-python-bindings-v1"
    assert report["synthetic"] and report["model_calls"] == 0
    assert len(report["cases"]) == 20
    assert set(report["groups"]) == {"search", "calls", "callers", "prompt"}
    for group in report["groups"].values():
        metrics = group["paired_controls"]
        assert metrics["missed"] == metrics["false_positives"] == []
        assert metrics["passed"] == metrics["pairs"] == 10
    for key, case in report["cases"].items():
        assert all(case[group] == key.endswith("_positive") for group in report["groups"]), key
        assert 0 < case["source_bytes"] < case["prompt_bytes"] <= report["budget_bytes"]


def test_optional_token_measurement_distinguishes_per_prompt_estimates(capsys, monkeypatch):
    from anaconda_harness import experiment_tokens

    monkeypatch.setattr(experiment_tokens.importlib.util, "find_spec", lambda name: None)
    with patch.object(Prompt, "submit", side_effect=AssertionError("transport")), \
         patch("socket.socket", side_effect=AssertionError("network")):
        assert experiment.main(["context-check", "--count-tokens"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["tokens_estimated"] is True and report["token_method"] == "bytes/4"
    assert all(row["prompt_tokens"] == (row["prompt_bytes"] + 3) // 4 for row in report["cases"].values())
    assert report["prompt_tokens"] == sum(row["prompt_tokens"] for row in report["cases"].values())
