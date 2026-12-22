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


def test_single_pair_replays_the_original_commits_and_explains_the_lines(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    options = ["context-check", "--suite", "order", "--count-tokens"]
    with patch.object(Prompt, "submit", side_effect=AssertionError("transport")), \
         patch("socket.socket", side_effect=AssertionError("network")):
        assert experiment.main(options) == 0
        full = json.loads(capsys.readouterr().out)
        assert experiment.main([*options, "--pair", "reassignment"]) == 0
        replay = json.loads(capsys.readouterr().out)
    assert not list(tmp_path.iterdir())
    assert full["protocol"] == replay["protocol"] == "anaconda-python-order-v1"
    assert len(full["cases"]) == 12 and len({r["commit"] for r in full["cases"].values()}) == 12
    assert set(full["groups"]) == {"search", "calls", "callers", "prompt"}
    assert all(group["paired_controls"]["passed"] == 6 for group in full["groups"].values())
    assert replay["pair"]["name"] == "reassignment" and replay["model_calls"] == 0
    assert replay["pair"]["queries"]["calls"] == "calls:fechar_caixa"
    assert set(replay["cases"]) == {"reassignment_positive", "reassignment_negative"}
    for key, row in replay["cases"].items():
        expected = row.pop("expected")
        evidence = row.pop("evidence")
        assert row == full["cases"][key]
        assert expected == key.endswith("_positive")
        edge = evidence["checked_relation"]
        source = edge["source_path"]
        line = edge["source_line"]
        assert "billing.total()" in evidence["files"][source].splitlines()[line - 1]
        assert (line in evidence["selected_lines"].get(source, [])) is expected
        assert all(row[name] is expected for name in replay["groups"])
    assert replay["prompt_tokens"] == sum(row["prompt_tokens"] for row in replay["cases"].values())


def test_summary_preserves_omissions_for_a_limited_budget(capsys):
    options = ["context-check", "--suite", "order", "--budget-bytes", "1960"]
    assert experiment.main(options) == 0
    full = json.loads(capsys.readouterr().out)
    full.pop("cases")
    assert experiment.main([*options, "--summary"]) == 0
    assert json.loads(capsys.readouterr().out) == full
    missed = full["groups"]["prompt"]["paired_controls"]["missed"]
    assert missed and not full["groups"]["calls"]["paired_controls"]["missed"]
    assert experiment.main([*options, "--pair", missed[0]]) == 0
    row = json.loads(capsys.readouterr().out)["cases"][missed[0] + "_positive"]
    assert row["calls"] and row["expected"] and not row["prompt"]
    assert "loja/caixa.py" not in row["evidence"]["selected_lines"]


def test_replay_distinguishes_an_unrelated_destination_from_an_unknown_binding(capsys):
    assert experiment.main(["context-check", "--pair", "local_alias"]) == 0
    case = json.loads(capsys.readouterr().out)["cases"]["local_alias_negative"]
    assert case["evidence"]["destinations"]["search"] == [["loja/outro.py", 1]]
    assert not case["expected"] and not case["search"]


def test_list_and_validate_pairs_without_creating_a_repository(capsys):
    options = ["context-check", "--suite", "bindings"]
    with patch.object(experiment_calls, "fixture_repository", side_effect=AssertionError("Git")):
        assert experiment.main([*options, "--list-pairs"]) == 0
        catalog = json.loads(capsys.readouterr().out)
        assert "global_read" in catalog["pairs"] and len(catalog["pairs"]) == 10
        assert experiment.main([*options, "--pair", "unknown"]) == 1
        out, err = capsys.readouterr()
    assert not out and "global_read" in err and "Traceback" not in err


def test_replay_never_scores_a_truncated_relation_scan(tmp_path, monkeypatch):
    # A low limit can stop traversal with zero omitted *returned* links.
    monkeypatch.setattr("anaconda_harness.retrieval.MAX_RELATIONS", 1)
    with pytest.raises(ValueError, match="inconclusiva"):
        experiment_calls.check_callers(tmp_path, 3200, suite="bindings", pair="global_read")
