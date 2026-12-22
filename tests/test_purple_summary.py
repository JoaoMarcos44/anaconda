"""Compare measured choices without rerunning a saved Purple Team exercise."""
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from anaconda_harness import experiment


@pytest.mark.parametrize("options", [
    ("--baseline", "absent.json"), ("--budget-bytes", "0"), ("--count-tokens",),
])
def test_listing_cannot_report_success_for_unperformed_measurements(capsys, options):
    with patch("subprocess.Popen", side_effect=AssertionError("process")), \
         patch("socket.socket", side_effect=AssertionError("network")):
        assert experiment.main(["purple-team", "--list", "--strict", *options]) == 1
    out, err = capsys.readouterr()
    assert not out and "--list" in err and options[0] in err


def _output(capsys, *args, fmt="compact", code=0):
    with patch("socket.socket", side_effect=AssertionError("network")), \
         patch("anaconda_harness.conversation.Prompt.submit", side_effect=AssertionError("model")):
        assert experiment.main(["purple-team", "--strict", "--format", fmt, *args]) == code
    out, err = capsys.readouterr()
    if code == 1:
        assert not out and "ANACONDA" in err
        return err
    assert not err
    return out


def test_compact_keeps_strict_failures_separate_from_the_lowest_passing_budget(tmp_path, capsys):
    raw = _output(capsys, "--suite", "spacing", "--scenario", "comment-weight", "--breakdown",
                  "--budget-bytes", "2050", "--budget-bytes", "2400", "--budget-bytes", "3050",
                  fmt="json", code=3)
    report = json.loads(raw)
    path = tmp_path / "saved.json"
    path.write_text(raw, encoding="utf-8")
    with patch("subprocess.Popen", side_effect=AssertionError("process")), \
         patch("anaconda_harness.experiment_tokens.token_counter", side_effect=AssertionError("counter")):
        args = ["--from-report", str(path)]
        out = _output(capsys, *args, code=3)
        view = json.loads(out)
        assert len(out) < len(raw) and len(out.splitlines()) == 1
        assert view["status"] == "failed" and view["source_report_sha256"] == report["report_sha256"]
        assert view["pairs"] == 1 and view["scenarios"] == ["comment-weight"]
        assert view["issues"] == {"prompt_2050": {"incomplete_evidence": ["comment-weight"]}}
        assert view["passing_budgets"] == [2400, 3050] and view["lowest_cost_budget"] == 2400
        assert view["cost_metric"] == "prompt_bytes"
        assert view["totals"]["2400"] == {"prompt_bytes": report["groups"]["prompt_2400"]["prompt_bytes"]}
        assert not ({"pair_costs", "evidence", "replay"} & view.keys())
        for fmt in ("text", "html"):
            rendered = _output(capsys, *args, fmt=fmt, code=3)
            assert "2,400, 3,050" in rendered and "2 previews at 2,400 bytes per prompt" in rendered
        path.write_text(out, encoding="utf-8")
        assert "--from-report" in _output(capsys, *args, code=1)
        assert "--baseline" in _output(capsys, "--baseline", str(path), code=1)
        assert "compact" in _output(capsys, "--list", code=1)


def test_pair_limit_blocks_a_budget_despite_aggregate_savings(capsys):
    reference = Path(__file__).resolve().parents[1] / "benchmarks" / "purple-team-498584c-pairs.json"
    view = json.loads(_output(capsys, "--suite", "labels", "--baseline", str(reference),
                              "--max-byte-growth", "0", "--max-pair-byte-growth", "155", code=3))
    assert not view["passing_budgets"] and view["lowest_cost_budget"] is None
    changes = view["comparison"]
    assert changes["exceeded"] == {"prompt_2400": ["prompt_bytes"]}
    assert changes["cost_delta"]["prompt_3050"]["prompt_bytes"] < 0
    assert changes["over_limit_deltas"]["prompt_3050"] == {"requested-label": {"prompt_bytes": 156}}
    assert "pair_cost_delta" not in changes


def test_budget_ranking_uses_measured_tokens_and_never_infers_untested_budgets():
    from anaconda_harness.purple_summary import compact

    # These totals intentionally rank bytes and tokens in opposite orders.
    report = {
        "scenarios": ["two-callers"], "budgets": [2150, 2400, 3100], "model_calls": 0, "synthetic": True,
        "status": "failed", "report_sha256": "a" * 64, "tokens_estimated": False, "token_method": "test:words",
        "groups": {
            "prompt_2150": {"prompt_bytes": 3900, "prompt_tokens": 910},
            "prompt_2400": {"prompt_bytes": 3700, "prompt_tokens": 880, "missed": ["two-callers"]},
            "prompt_3100": {"prompt_bytes": 3950, "prompt_tokens": 890},
        },
    }
    view = compact(report)
    assert view["passing_budgets"] == [2150, 3100] and view["lowest_cost_budget"] == 3100
    assert view["cost_metric"] == "prompt_tokens"
    report.update(tokens_estimated=True, token_method="bytes/4")
    assert compact(report)["cost_metric"] == "prompt_bytes" and compact(report)["lowest_cost_budget"] == 2150
    report["groups"]["calls"] = {"false_positives": ["two-callers"]}
    view = compact(report)
    assert view["issues"]["calls"] == {"false_positives": ["two-callers"]}
    assert view["passing_budgets"] == [] and view["lowest_cost_budget"] is None


def test_budgets_that_cannot_fit_the_question_do_not_create_repositories(capsys):
    from anaconda_harness import experiment_purple

    with patch.object(experiment_purple, "fixture_repository", wraps=experiment_purple.fixture_repository) as create:
        error = _output(capsys, "--budget-bytes", "2400", "--budget-bytes", "150", fmt="json", code=1)
        create.assert_not_called()
        assert "150" in error and "alias-switch" in error
