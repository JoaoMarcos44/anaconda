"""The cost of a comparison is independent of how a client splits its decimal estimates."""
import json

import pytest

from anaconda_harness import experiment
from anaconda_harness.experiment_data import digest
from anaconda_harness.provenance import Reply, begin


@pytest.mark.parametrize("old_plan", [False, True])
def test_equally_priced_arms_and_historical_journal_verification(tmp_path, old_plan):
    model = "fixture"
    catalog = {"entries": [{"model": model, "transport": "claude-code", "status": "eligible"}]}
    design = experiment.plan(catalog, [model], "development", 1, 7, 320)
    if old_plan:
        design["metrics_version"] = "provider-usage-v2"
        design["design_sha256"] = digest({k: v for k, v in design.items() if k != "design_sha256"})
    schedule = iter(experiment.schedule(design))
    prices = {"conventional": iter((0.1, 0.2)), "anaconda": iter((0.3,))}
    answer = json.dumps({"verdict": "satisfied", "explanation": "Simulação", "citations": []})

    def transport(model, provider, prompt):
        trial = next(schedule)
        details = begin("claude-code-cli", model, {})
        details.update(reported_model=model, estimated_cost_usd=next(prices[trial["arm"]], 0.0))
        return Reply(answer, {"input_tokens": 0, "output_tokens": 0}, details)

    journal = tmp_path / "synthetic.jsonl"
    result = experiment.run(design, tmp_path, journal, design["planned_trials"], transport=transport)
    assert result["state"] == "completed"
    assert experiment.verify_journal(journal, result["run_integrity"]["root"])["status"] == "verified"
    groups = result["groups"][model]
    assert groups["anaconda"]["estimated_cost_usd"]["total"] == 0.3
    expected = 0.1 + 0.2 if old_plan else 0.3
    assert groups["conventional"]["estimated_cost_usd"]["total"] == expected
    paired = result["paired"][model]
    assert paired["complete_pairs"] == len(design["cases"])
    assert paired["anaconda_minus_conventional"]["estimated_cost_usd"] == 0.3 - expected
