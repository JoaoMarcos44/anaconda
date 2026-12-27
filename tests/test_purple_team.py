"""Paired context challenges, with synthetic Python text and no transport."""
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from anaconda_harness import experiment
from anaconda_harness.conversation import Prompt


def _output(capsys, *args, code=0):
    with patch.object(Prompt, "submit", side_effect=AssertionError("provider")), \
         patch("socket.socket", side_effect=AssertionError("network")):
        assert experiment.main(["purple-team", *args]) == code
    out, err = capsys.readouterr()
    assert not err
    return out


def _run(capsys, *args, code=0):
    return json.loads(_output(capsys, *args, code=code))


def test_catalog_does_not_need_git_and_describes_both_roles(capsys):
    with patch("subprocess.Popen", side_effect=AssertionError("process")):
        catalog = _run(capsys, "--list")
    assert catalog["protocol"] == "anaconda-python-purple-v1"
    assert "Git" in catalog["prerequisites"] and catalog["cleanup"]
    scenarios = catalog["scenarios"]
    assert "two-callers" in scenarios and "local-rebinding" in scenarios
    assert all(s["red"] and s["blue"] for s in scenarios.values())


def test_offline_matrix_checks_both_roles_and_cleans_up(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    report = _run(capsys, "--strict")
    assert not list(tmp_path.iterdir())
    assert report["synthetic"] and report["model_calls"] == 0
    assert report["status"] == "passed" and report["replay"] == {}
    assert report["budgets"] == [2400, 3050, 5400]
    assert set(report["groups"]) == {"search", "calls", "callers", "prompt_2400", "prompt_3050", "prompt_5400"}
    assert not report["budget_changes"]
    for result in report["groups"].values():
        assert result["tp"] == result["tn"] == len(report["scenarios"]) == 8
        assert result["precision"] == result["recall"] == 1
        assert result["missed"] == result["false_positives"] == []
    assert "prompt_tokens" not in report["groups"]["prompt_2400"]


def test_pair_separates_search_from_budget_and_preserves_replay_inputs(capsys):
    args = ["--scenario", "local-rebinding", "--budget-bytes", "3200", "--budget-bytes", "1960", "--count-tokens"]
    report = _run(capsys, *args)
    assert _run(capsys, *args, "--strict", code=3) == report
    assert report["status"] == "failed" and report["budgets"] == [1960, 3200]
    assert report["groups"]["prompt_1960"]["missed"] == ["local-rebinding"]
    assert not report["groups"]["search"]["missed"] and not report["groups"]["prompt_3200"]["missed"]
    assert report["budget_changes"][0]["recoveries"]["missed"] == ["local-rebinding"]
    command = report["replay"]["local-rebinding"].split()
    assert command[:2] == ["anaconda-experiment", "purple-team"]
    assert _run(capsys, *command[2:]) == report
    details = report["evidence"]["controls"]
    assert details["positive"]["commit"] != details["negative"]["commit"]
    assert details["positive"]["destinations"]["calls"] == [["shop/calc.py", 1]]
    assert details["negative"]["destinations"]["calls"] == []
    assert "shop/app.py" not in details["positive"]["previews"]["1960"]["selected_lines"]
    assert "shop/app.py" in details["positive"]["previews"]["3200"]["selected_lines"]
    for budget in ("1960", "3200"):
        rows = [case["previews"][budget] for case in details.values()]
        assert sum(r["prompt_tokens"] for r in rows) == report["groups"]["prompt_" + budget]["prompt_tokens"]
        assert all(0 < r["prompt_bytes"] <= int(budget) for r in rows)


def test_budget_guard_keeps_both_callers_and_restores_the_label(capsys):
    result = _run(capsys, "--scenario", "two-callers")
    previews = result["evidence"]["controls"]["positive"]["previews"]
    for budget, row in previews.items():
        lines = row["selected_lines"]
        assert 2 in lines["shop/app.py"] and 3 in lines["shop/cart.py"]
        assert (4 in lines["shop/cart.py"]) is (budget == "5400")


@pytest.mark.parametrize("args", [
    ["--budget-bytes", "150"],
    ["--budget-bytes", "2400", "--budget-bytes", "2400"],
    ["--scenario", "not-in-catalog"],
])
def test_invalid_or_incomplete_run_returns_no_score(args, capsys, tmp_path, monkeypatch):
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    assert experiment.main(["purple-team", *args]) == 1
    out, err = capsys.readouterr()
    assert not out and "ANACONDA" in err and "Traceback" not in err
    assert not list(tmp_path.iterdir())


def test_reference_tracks_missing_import_evidence_even_when_recall_is_unchanged(tmp_path, capsys, monkeypatch):
    from dataclasses import replace
    from anaconda_harness.conversation import Conversation

    options = ["--scenario", "package-export", "--budget-bytes", "3050", "--count-tokens"]
    baseline = tmp_path / "baseline.json"
    original = _run(capsys, *options)
    baseline.write_text(json.dumps(original), encoding="utf-8")
    preview = Conversation.preview

    def without_import(*args, **kwargs):
        view = preview(*args, **kwargs)
        lines = tuple(row for row in view.lines_by_path if row[0] != "shop/__init__.py")
        return replace(view, lines_by_path=lines)

    with monkeypatch.context() as m:
        m.setattr(Conversation, "preview", without_import)
        failed = _run(capsys, *options, "--baseline", str(baseline), "--strict", code=3)
    assert failed["groups"]["prompt_3050"]["recall"] == 1
    changes = failed["comparison"]["changes"]
    assert changes == {"prompt_3050": {"regressions": {"incomplete_evidence": ["package-export"]}}}
    baseline.write_text(json.dumps(failed), encoding="utf-8")
    repaired = _run(capsys, *options, "--baseline", str(baseline), "--strict")
    assert repaired["comparison"]["baseline_sha256"] == failed["report_sha256"]
    assert repaired["comparison"]["changes"]["prompt_3050"]["recoveries"]["incomplete_evidence"] == ["package-export"]
    assert repaired["comparison"]["cost_delta"]["prompt_3050"] == {"prompt_bytes": 0, "prompt_tokens": 0}


def test_rejects_damaged_reports_and_incompatible_baselines(tmp_path, capsys):
    baseline = tmp_path / "baseline.json"
    options = ["--scenario", "loop-shadow", "--budget-bytes", "2400"]
    original = _run(capsys, *options)
    baseline.write_text(json.dumps(original), encoding="utf-8")
    for change in (["--budget-bytes", "3200"], ["--count-tokens"]):
        assert experiment.main(["purple-team", *options, *change, "--baseline", str(baseline)]) == 1
        out, err = capsys.readouterr()
        assert not out and "incompatível" in err
    original["groups"]["prompt_2400"]["missed"] = ["loop-shadow"]
    for invalid in (json.dumps(original), "[]", '{"mode":0,"mode":0}', "[" * 1500):
        baseline.write_text(invalid, encoding="utf-8")
        assert experiment.main(["purple-team", *options, "--baseline", str(baseline)]) == 1
        out, err = capsys.readouterr()
        assert not out and "inválid" in err and "Traceback" not in err


def test_comprehension_write_stops_the_call_through_both_aliases(capsys):
    report = _run(capsys, "--scenario", "comprehension-write", "--strict")
    controls = report["evidence"]["controls"]
    assert "alias.unit" in controls["positive"]["call"] and "alias.total" in controls["negative"]["call"]
    for role, case in controls.items():
        assert all(bool(edges) == (role == "positive") for edges in case["destinations"].values())
        assert all(row["caller"] == (role == "positive") for row in case["previews"].values())


def test_missing_caller_does_not_count_as_recovered_proof(capsys, monkeypatch):
    from dataclasses import replace
    from anaconda_harness.conversation import Conversation

    preview = Conversation.preview

    def lose_caller(self, question, settings, *args, **kwargs):
        view = preview(self, question, settings, *args, **kwargs)
        removed = "shop/app.py" if settings.budget == 3050 else "shop/__init__.py"
        return replace(view, lines_by_path=tuple(row for row in view.lines_by_path if row[0] != removed))

    monkeypatch.setattr(Conversation, "preview", lose_caller)
    result = _run(capsys, "--scenario", "package-export", "--budget-bytes", "2400", "--budget-bytes", "3050")
    assert result["budget_changes"] == [{
        "from_bytes": 2400, "to_bytes": 3050, "regressions": {"missed": ["package-export"]},
    }]


def test_published_reference_identifies_real_omissions_and_wrong_destinations(capsys):
    reference = Path(__file__).resolve().parents[1] / "benchmarks" / "purple-team-5de9aa7.json"
    report = _run(capsys, "--baseline", str(reference), "--strict")
    changes = report["comparison"]["changes"]
    assert changes["calls"]["recoveries"]["false_positives"] == ["comprehension-write"]
    assert changes["prompt_3050"]["recoveries"]["missed"] == [
        "local-rebinding", "member-order", "package-export", "two-callers", "unicode-window",
    ]
    assert all("regressions" not in group for group in changes.values())


def test_regression_suite_reproduces_four_historical_misses_and_one_partial_result(capsys):
    options = ["--suite", "regressions"]
    with patch("subprocess.Popen", side_effect=AssertionError("process")):
        catalog = _run(capsys, *options, "--list")
    reference = Path(__file__).resolve().parents[1] / "benchmarks" / "purple-team-04f459c.json"
    report = _run(capsys, *options, "--baseline", str(reference), "--strict")
    assert report["suite"] == "regressions" and report["scenarios"] == list(catalog["scenarios"])
    assert all(row["tp"] == row["tn"] == 4 for row in report["groups"].values())
    changes = report["comparison"]["changes"]
    assert changes["calls"]["recoveries"]["missed"] == ["manager-entry"]
    assert changes["prompt_2400"]["recoveries"]["missed"] == sorted(report["scenarios"])
    assert changes["prompt_5400"]["recoveries"]["incomplete_evidence"] == ["clipped-result"]
    assert experiment.main(["purple-team", "--baseline", str(reference)]) == 1
    out, err = capsys.readouterr()
    assert not out and "incompatível" in err


def test_clipped_result_checks_the_return_outside_the_normal_window(capsys):
    report = _run(capsys, "--suite", "regressions", "--scenario", "clipped-result", "--strict")
    controls = report["evidence"]["controls"]
    positive = controls["positive"]
    last = positive["required_lines"][-1]
    assert last["text"].strip() == "return amount, title" and last["line"] > positive["caller_line"] + 6
    for budget, preview in positive["previews"].items():
        lines = preview["selected_lines"]["shop/app.py"]
        if budget == "2400":
            assert lines and not any(positive["caller_line"] < n < last["line"] for n in lines)
        assert lines is None or (positive["caller_line"] in lines and last["line"] in lines)
        assert not controls["negative"]["previews"][budget]["caller"]


def test_regression_replay_keeps_the_suite_and_budgets(capsys):
    options = ["--suite", "regressions", "--scenario", "manager-entry", "--count-tokens",
               "--budget-bytes", "1960", "--budget-bytes", "3200"]
    report = _run(capsys, *options, "--strict", code=3)
    assert report["budget_changes"][0]["recoveries"]["missed"] == ["manager-entry"]
    assert _run(capsys, *report["replay"]["manager-entry"].split()[2:]) == report


def test_text_summary_shows_failure_cost_method_and_a_full_json_replay(capsys, monkeypatch):
    from anaconda_harness import experiment_tokens

    def estimate():
        return lambda text: -(-len(text.encode()) // 4), "bytes/4"

    monkeypatch.setattr(experiment_tokens, "token_counter", estimate)
    args = ["--suite", "regressions", "--scenario", "manager-entry", "--count-tokens", "--budget-bytes", "1960"]
    text = _output(capsys, *args, "--format", "text", "--strict", code=3)
    assert "failed" in text and "Estimated tokens" in text and "bytes/4" in text
    assert "missed calls" in text and "shop/app.py:3" in text and "shop/app.py:4" in text
    command = text.splitlines()[-1].split()
    assert command[:2] == ["anaconda-experiment", "purple-team"]
    replay = _run(capsys, *command[2:])
    assert replay["groups"]["prompt_1960"]["missed"] == ["manager-entry"]
    assert str(replay["groups"]["prompt_1960"]["prompt_tokens"]) in text
    assert "evidence" in replay and "selected_lines" not in text


def test_text_catalog_and_comparison_show_the_paired_challenge_and_its_recovery(capsys):
    args = ["--suite", "regressions", "--format", "text"]
    with patch("subprocess.Popen", side_effect=AssertionError("process")):
        catalog = _output(capsys, *args, "--list")
    assert all(label in catalog for label in ("Red", "Blue", "clipped-result", "Git"))
    reference = Path(__file__).resolve().parents[1] / "benchmarks" / "purple-team-04f459c.json"
    text = _output(capsys, *args, "--baseline", str(reference), "--strict")
    assert "passed" in text and "0 model calls" in text
    assert any("Fixed incomplete evidence" in line and "clipped-result" in line for line in text.splitlines())
    assert "bytes" in text and "tokens" not in text.lower()


def test_assignment_suite_recovers_missing_calls_and_excludes_changed_members(capsys):
    reference = Path(__file__).resolve().parents[1] / "benchmarks" / "purple-team-1c4574c.json"
    options = ["--suite", "aliases"]
    report = _run(capsys, *options, "--baseline", str(reference), "--strict")
    assert report["suite"] == "aliases" and len(report["scenarios"]) == 8
    for name, group in report["groups"].items():
        assert group["tp"] == group["tn"] == 8
        changes = report["comparison"]["changes"][name]
        assert changes == {"recoveries": {
            "missed": sorted(set(report["scenarios"]) - {"write-through-copy"}),
            "false_positives": ["write-through-copy"],
        }}

    detail = _run(capsys, *options, "--scenario", "copy-reexport", "--budget-bytes", "2400", "--strict")
    pair = detail["evidence"]["controls"]
    preview = pair["positive"]["previews"]["2400"]
    assert not preview["missing_lines"] and not pair["negative"]["previews"]["2400"]["caller"]
    assert set(preview["selected_lines"]["shop/app.py"]) >= {1, 2, 3, 5}
    assert 1 in preview["selected_lines"]["shop/__init__.py"]


def test_growth_limit_checks_each_budget_and_allows_the_exact_increase(capsys):
    reference = Path(__file__).resolve().parents[1] / "benchmarks" / "purple-team-04f459c.json"
    args = ["--suite", "regressions", "--baseline", str(reference), "--strict"]
    measured = _run(capsys, *args)
    delta = measured["comparison"]["cost_delta"]
    growth = max(row["prompt_bytes"] for row in delta.values())
    assert growth > 0 and min(row["prompt_bytes"] for row in delta.values()) < 0
    exact = _run(capsys, *args, "--max-byte-growth", str(growth))
    assert exact["status"] == "passed" and exact["comparison"]["exceeded"] == {}
    limited = _run(capsys, *args, "--max-byte-growth", str(growth - 1), code=3)
    assert limited["status"] == "failed" and limited["groups"] == measured["groups"]
    assert limited["comparison"]["exceeded"] == {
        budget: ["prompt_bytes"] for budget, row in delta.items() if row["prompt_bytes"] == growth
    }
    summary = _output(capsys, *args, "--max-byte-growth", "0", "--format", "text", code=3)
    assert "Over limit" in summary and "bytes" in summary


def test_token_growth_is_independent_of_bytes_and_refuses_estimates(tmp_path, capsys, monkeypatch):
    from anaconda_harness import experiment_tokens

    args = ["--scenario", "alias-switch", "--budget-bytes", "3050", "--strict"]
    path = tmp_path / "reference.json"
    monkeypatch.setattr(experiment_tokens, "token_counter", lambda: (lambda text: len(text.split()), "test:words"))
    path.write_text(json.dumps(_run(capsys, *args, "--count-tokens")), encoding="utf-8")
    compare = [*args, "--baseline", str(path), "--max-token-growth", "1", "--max-byte-growth", "0"]
    # Two controls at this budget. One additional token per prompt exceeds the group limit by one.
    monkeypatch.setattr(experiment_tokens, "token_counter", lambda: (lambda text: len(text.split()) + 1, "test:words"))
    report = _run(capsys, *compare, code=3)
    assert report["comparison"]["cost_delta"]["prompt_3050"] == {"prompt_bytes": 0, "prompt_tokens": 2}
    assert report["comparison"]["exceeded"] == {"prompt_3050": ["prompt_tokens"]}
    monkeypatch.setattr(experiment_tokens, "token_counter", lambda: (lambda text: len(text) // 4, "bytes/4"))
    with patch("subprocess.Popen", side_effect=AssertionError("process")):
        assert experiment.main(["purple-team", *compare]) == 1
    out, err = capsys.readouterr()
    assert not out and "--max-byte-growth" in err


@pytest.mark.parametrize("options", [
    ("--max-byte-growth", "0"),
    ("--max-token-growth", "-1", "--baseline", "unread.json"),
    ("--list", "--max-byte-growth", "10"),
    ("--max-pair-byte-growth", "0"),
    ("--max-pair-token-growth", "-1", "--baseline", "unread.json"),
    ("--list", "--max-pair-token-growth", "10"),
])
def test_invalid_cost_limits_do_not_run_fixtures(options, capsys):
    with patch("subprocess.Popen", side_effect=AssertionError("process")):
        assert experiment.main(["purple-team", *options]) == 1
    out, err = capsys.readouterr()
    assert not out and "growth" in err


def test_combined_catalog_has_distinct_ids_and_exact_scenario_replay(capsys):
    with patch("subprocess.Popen", side_effect=AssertionError("process")):
        suites = [_run(capsys, "--list", "--suite", name)["scenarios"]
                  for name in ("core", "regressions", "aliases", "labels", "exports", "lifetime",
                               "locals", "spacing", "chains", "imports", "returns", "facades", "reimports",
                               "branches", "headers")]
        combined = _run(capsys, "--list", "--suite", "all")["scenarios"]
        assert list(combined) == [key for suite in suites for key in suite]
        assert sum(map(len, suites)) == len(combined)
        assert combined == {key: value for suite in suites for key, value in suite.items()}

    result = _run(capsys, "--suite", "all", "--scenario", "copy-local", "--budget-bytes", "1960")
    replay = result["replay"]["copy-local"].split()
    assert _run(capsys, *replay[2:]) == result


@pytest.mark.parametrize("override", [
    ["--suite", "aliases"], ["--budget-bytes", "2400"], ["--count-tokens"],
])
def test_incompatible_growth_reference_stops_before_creating_repos(capsys, override):
    reference = Path(__file__).resolve().parents[1] / "benchmarks" / "purple-team-04f459c.json"
    with patch("anaconda_harness.experiment_purple.fixture_repository", side_effect=AssertionError("fixture")):
        assert experiment.main(["purple-team", "--suite", "regressions", "--baseline", str(reference),
                                "--max-byte-growth", "0", *override]) == 1
    out, err = capsys.readouterr()
    assert not out and "incompatível" in err


def test_growth_comparison_still_checks_fixture_identity_after_settings_match(tmp_path, capsys):
    from anaconda_harness.integrity import digest

    args = ["--scenario", "alias-switch", "--budget-bytes", "2400"]
    report = _run(capsys, *args)
    report.pop("report_sha256")
    report["inputs_sha256"] = "0" * 64
    report["report_sha256"] = digest(report)
    path = tmp_path / "different-inputs.json"
    path.write_text(json.dumps(report), encoding="utf-8")
    assert experiment.main(["purple-team", *args, "--baseline", str(path), "--max-byte-growth", "0"]) == 1
    out, err = capsys.readouterr()
    assert not out and "incompatível" in err


def test_receipt_reference_separates_missed_calls_missing_proof_and_surplus(capsys):
    reference = Path(__file__).resolve().parents[1] / "benchmarks" / "purple-team-498584c.json"
    report = _run(capsys, "--suite", "labels", "--baseline", str(reference), "--strict")
    for group in report["groups"].values():
        assert group["tp"] == group["tn"] == 5
    changes = report["comparison"]["changes"]
    assert changes["prompt_2400"]["recoveries"] == {
        "missed": ["mixed-labels", "returned-labels", "unused-labels"],
        "incomplete_evidence": ["requested-label"],
    }
    assert changes["prompt_3050"]["recoveries"] == {
        "extra_evidence": ["mixed-labels", "unused-labels"],
        "incomplete_evidence": ["requested-label"],
    }
    assert report["comparison"]["cost_delta"]["prompt_3050"]["prompt_bytes"] < 0
    assert "extra_evidence" not in report["groups"]["search"]


def test_extra_line_fails_the_pair_even_when_call_metrics_are_perfect(capsys, monkeypatch):
    from dataclasses import replace
    from anaconda_harness.conversation import Conversation

    args = ["--suite", "labels", "--scenario", "mixed-labels", "--budget-bytes", "3050"]
    preview = Conversation.preview

    def add_heading(*args, **kwargs):
        view = preview(*args, **kwargs)
        rows = tuple((path, tuple(sorted((4, *numbers))) if path == "shop/app.py" else numbers)
                     for path, numbers in view.lines_by_path)
        return replace(view, lines_by_path=rows)

    monkeypatch.setattr(Conversation, "preview", add_heading)
    report = _run(capsys, *args, "--strict", code=3)
    group = report["groups"]["prompt_3050"]
    assert group["precision"] == group["recall"] == 1
    assert group["extra_evidence"] == ["mixed-labels"] and not group["incomplete_evidence"]
    positive = report["evidence"]["controls"]["positive"]["previews"]["3050"]
    assert positive["extra_lines"] == [["shop/app.py", 4]]
    assert _run(capsys, *report["replay"]["mixed-labels"].split()[2:]) == report
    summary = _output(capsys, *args, "--format", "text")
    assert "Extra" in summary and "unnecessary lines  mixed-labels" in summary


def test_export_suite_varies_only_the_package_and_checks_all_binding_lines(capsys):
    args = ["--suite", "exports", "--strict"]
    reference = Path(__file__).resolve().parents[1] / "benchmarks" / "purple-team-84dbee7.json"
    report = _run(capsys, *args, "--baseline", str(reference))
    for name, group in report["groups"].items():
        assert group["tp"] == group["tn"] == 4
        assert report["comparison"]["changes"][name] == {
            "recoveries": {"missed": sorted(report["scenarios"])},
        }
    evidence = _run(capsys, *args, "--scenario", "export-namespace")["evidence"]
    positive, negative = (evidence["controls"][role] for role in ("positive", "negative"))
    assert positive["call"] == negative["call"] and positive["commit"] != negative["commit"]
    for budget, row in positive["previews"].items():
        assert row["selected_lines"]["shop/__init__.py"] == [1, 2, 4, 5, 6]
        assert "shop/__init__.py" not in negative["previews"][budget]["selected_lines"]


def test_pair_costs_locate_the_growing_receipt_inside_a_cheaper_budget(capsys):
    path = Path(__file__).resolve().parents[1] / "benchmarks" / "purple-team-498584c-pairs.json"
    args = ["--suite", "labels", "--baseline", str(path), "--max-pair-byte-growth", "155", "--strict"]
    report = _run(capsys, *args, code=3)
    comparison = report["comparison"]
    for name, pairs in report["pair_costs"].items():
        assert sum(p["prompt_bytes"] for p in pairs.values()) == report["groups"][name]["prompt_bytes"]
        assert list(pairs) == report["scenarios"]
    assert comparison["cost_delta"]["prompt_3050"]["prompt_bytes"] < 0
    assert comparison["pair_cost_delta"]["prompt_3050"]["requested-label"] == {"prompt_bytes": 156}
    assert comparison["pairs_exceeded"]["prompt_3050"] == {"requested-label": ["prompt_bytes"]}
    summary = _output(capsys, *args, "--format", "text", code=3)
    assert "requested-label  +156 bytes  Over limit  bytes" in summary


def test_equal_total_tokens_can_hide_opposing_pair_changes(tmp_path, capsys, monkeypatch):
    from anaconda_harness import experiment_tokens

    def counter(text):
        adjustment = 7 if "Basket summary " in text else -7 if "Green Hill " in text else 0
        return len(text.split()) + adjustment

    args = ["--suite", "labels", "--budget-bytes", "5400", "--strict"]
    monkeypatch.setattr(experiment_tokens, "token_counter", lambda: (lambda text: len(text.split()), "test:words"))
    reference = _run(capsys, *args, "--count-tokens", "--breakdown")
    path = tmp_path / "base.json"
    path.write_text(json.dumps(reference), encoding="utf-8")
    monkeypatch.setattr(experiment_tokens, "token_counter", lambda: (counter, "test:words"))
    options = [*args, "--baseline", str(path), "--max-token-growth", "0", "--max-pair-token-growth"]
    limited = _run(capsys, *options, "6", code=3)
    comparison = limited["comparison"]
    assert comparison["cost_delta"]["prompt_5400"] == {"prompt_bytes": 0, "prompt_tokens": 0}
    assert comparison["exceeded"] == {}
    assert comparison["pairs_exceeded"] == {"prompt_5400": {"requested-label": ["prompt_tokens"]}}
    assert comparison["pair_cost_delta"]["prompt_5400"]["returned-labels"]["prompt_tokens"] == -7
    assert _run(capsys, *options, "7")["status"] == "passed"
    assert _run(capsys, *args, "--baseline", str(path), "--max-token-growth", "0")["status"] == "passed"
    monkeypatch.setattr(experiment_tokens, "token_counter", lambda: (len, "bytes/4"))
    with patch("subprocess.Popen", side_effect=AssertionError("process")):
        assert experiment.main(["purple-team", *args, "--baseline", str(path), "--max-pair-token-growth", "7"]) == 1
    out, err = capsys.readouterr()
    assert not out and "--max-pair-byte-growth" in err


def test_invalid_pair_costs_stop_before_creating_repositories(tmp_path, capsys):
    from anaconda_harness.integrity import digest

    original = Path(__file__).resolve().parents[1] / "benchmarks" / "purple-team-498584c-pairs.json"
    path = tmp_path / "base.json"
    for change in ("omitted", "extra", "missing", "boolean", "negative", "wrong sum", "unknown metric"):
        ref = json.loads(original.read_text(encoding="utf-8"))
        pairs = ref["pair_costs"]["prompt_3050"]
        if change == "omitted":
            del ref["pair_costs"]
        elif change == "extra":
            pairs["unknown"] = {"prompt_bytes": 0}
        elif change == "missing":
            del pairs["mixed-labels"]
        elif change == "unknown metric":
            pairs["mixed-labels"]["prompt_tokens"] = 1
        else:
            pairs["mixed-labels"]["prompt_bytes"] = {"boolean": True, "negative": -1, "wrong sum": 18}[change]
        ref.pop("report_sha256")
        ref["report_sha256"] = digest(ref)
        path.write_text(json.dumps(ref), encoding="utf-8")
        with patch("subprocess.Popen", side_effect=AssertionError("process")):
            assert experiment.main(["purple-team", "--suite", "labels", "--baseline", str(path), "--breakdown"]) == 1
        out, err = capsys.readouterr()
        assert not out and "--breakdown" in err


def test_breakdown_replay_keeps_both_individual_preview_costs(capsys):
    args = ["--scenario", "local-rebinding", "--budget-bytes", "1960", "--breakdown", "--count-tokens"]
    report = _run(capsys, *args)
    assert _run(capsys, *report["replay"]["local-rebinding"].split()[2:]) == report
    previews = [c["previews"]["1960"] for c in report["evidence"]["controls"].values()]
    assert report["pair_costs"]["prompt_1960"]["local-rebinding"] == {
        k: sum(p[k] for p in previews) for k in ("prompt_bytes", "prompt_tokens")
    }


def test_lifetime_suite_keeps_earlier_captures_and_writes_after_rebinding(capsys):
    reference = Path(__file__).resolve().parents[1] / "benchmarks" / "purple-team-2e0db54.json"
    args = ["--suite", "lifetime", "--strict", "--breakdown"]
    report = _run(capsys, *args, "--baseline", str(reference))
    for key, group in report["groups"].items():
        assert group["tp"] == group["tn"] == 6
        assert report["comparison"]["changes"][key] == {"recoveries": {
            "missed": ["capture-before-release", "later-client-import", "retired-import", "retired-namespace"],
            "false_positives": ["retired-write", "reused-module-name"],
        }}
    for pairs in report["comparison"]["pair_cost_delta"].values():
        assert pairs["retired-write"]["prompt_bytes"] < 0 < pairs["retired-import"]["prompt_bytes"]
    replay = _run(capsys, *args, "--scenario", "later-client-import")
    for preview in replay["evidence"]["controls"]["positive"]["previews"].values():
        assert preview["selected_lines"]["shop/app.py"] == [1, 2, 4]


def test_repeated_scenarios_keep_every_failure_regardless_of_option_order(capsys, tmp_path):
    args = ["--budget-bytes", "2060", "--breakdown", "--strict"]
    failing, passing = (["--scenario", name] for name in ("local-rebinding", "alias-switch"))
    alone = _run(capsys, *args, *failing, code=3)
    other = _run(capsys, *args, *passing)
    selected = _run(capsys, *args, *failing, *passing, code=3)
    assert _run(capsys, *args, *passing, *failing, code=3) == selected
    assert selected["scenarios"] == ["alias-switch", "local-rebinding"]
    assert selected["replay"] == alone["replay"]
    assert selected["groups"]["prompt_2060"]["missed"] == ["local-rebinding"]
    assert selected["groups"]["prompt_2060"]["prompt_bytes"] == sum(
        r["groups"]["prompt_2060"]["prompt_bytes"] for r in (alone, other)
    )
    ref = tmp_path / "subset.json"
    ref.write_text(json.dumps(selected), encoding="utf-8")
    report = _run(capsys, *args, *passing, *failing, "--baseline", str(ref), "--max-pair-byte-growth", "0", code=3)
    assert report["comparison"]["changes"] == {} and report["comparison"]["pairs_exceeded"] == {}
    with patch("subprocess.Popen", side_effect=AssertionError("process")):
        assert experiment.main(["purple-team", *args, *passing, "--baseline", str(ref)]) == 1
    out, err = capsys.readouterr()
    assert not out and "incompatível" in err


@pytest.mark.parametrize("invalid", ["unknown-pair", "alias-switch"])
def test_invalid_or_duplicate_scenario_in_a_list_stops_before_git(invalid, capsys):
    with patch("subprocess.Popen", side_effect=AssertionError("process")):
        assert experiment.main(["purple-team", "--scenario", invalid, "--scenario", "alias-switch"]) == 1
    out, err = capsys.readouterr()
    assert not out and "ANACONDA" in err


def test_replay_subset_spans_suites_without_running_unrequested_pairs(capsys, monkeypatch):
    from anaconda_harness import experiment_purple

    fixture = experiment_purple.fixture_repository
    calls = []

    def record(repo, files, message):
        calls.append(repo)
        return fixture(repo, files, message)

    monkeypatch.setattr(experiment_purple, "fixture_repository", record)
    report = _run(capsys, "--suite", "all", "--scenario", "retired-write", "--scenario", "copy-local", "--strict")
    assert len(calls) == 4 and all(not repo.exists() for repo in calls)
    assert report["scenarios"] == ["copy-local", "retired-write"]
    assert all(group["tp"] == group["tn"] == 2 for group in report["groups"].values())


def test_text_replay_shows_the_first_caller_that_fits_each_budget(capsys):
    text = _output(capsys, "--format", "text", "--scenario", "two-callers",
                   "--budget-bytes", "2080", "--budget-bytes", "2100", "--budget-bytes", "2400")
    first, rest = text.split("prompt_2100")
    second, full = rest.split("prompt_2400")
    assert "shop/app.py:1-2" in first and "Missing  shop/cart.py:1,3" in first
    assert "shop/cart.py:1-3,5" in second and "shop/app.py:1-2" not in second
    assert "shop/cart.py:1-3,5" in full and "shop/app.py:1-2" in full
    assert "shop/calc.py (full)" in text


def test_full_caller_pair_fits_exactly_at_the_recorded_byte_boundary(capsys):
    report = _run(capsys, "--scenario", "two-callers", "--budget-bytes", "2207", "--budget-bytes", "2208")
    controls = report["evidence"]["controls"]
    previews = controls["positive"]["previews"]
    both = {"shop/calc.py": None, "shop/cart.py": [1, 2, 3, 5], "shop/app.py": [1, 2]}
    assert previews["2208"]["selected_lines"] == both
    assert previews["2208"]["prompt_bytes"] == 2208
    assert previews["2207"]["prompt_bytes"] <= 2207
    assert previews["2207"]["selected_lines"] != both
    for budget, row in controls["negative"]["previews"].items():
        assert row["prompt_bytes"] == 2085 <= int(budget)
        assert row["selected_lines"] == {"shop/calc.py": None, "shop/cart.py": [1, 2, 3, 5]}
    assert report["model_calls"] == 0


def test_locals_suite_resolves_the_value_before_and_after_each_rebinding(capsys):
    reference = Path(__file__).resolve().parents[1] / "benchmarks" / "purple-team-6cd5721.json"
    options = ["--suite", "locals", "--breakdown", "--strict"]
    report = _run(capsys, *options, "--baseline", str(reference))
    for name, group in report["groups"].items():
        assert group["tp"] == group["tn"] == 6
        assert report["comparison"]["changes"][name] == {"recoveries": {
            "missed": ["last-local", "rename-local", "result-local", "saved-local"],
            "false_positives": ["redirected-write", "released-write"],
        }}
    example = _run(capsys, *options, "--scenario", "last-local")
    for view in example["evidence"]["controls"]["positive"]["previews"].values():
        assert view["selected_lines"]["shop/app.py"] == [1, 2, 4, 5]


def test_spacing_suite_detects_missing_results_and_surplus_despite_perfect_call_counts(capsys):
    reference = Path(__file__).resolve().parents[1] / "benchmarks" / "purple-team-cec3587.json"
    report = _run(capsys, "--suite", "spacing", "--breakdown", "--strict", "--baseline", str(reference))
    for name, group in report["groups"].items():
        assert group["tp"] == group["tn"] == 5
        if name.startswith("prompt_"):
            assert report["comparison"]["changes"][name] == {"recoveries": {
                "incomplete_evidence": ["blank-gap", "comment-gap", "spaced-label"],
                "extra_evidence": ["comment-weight", "spaced-label"],
            }}
            assert report["comparison"]["cost_delta"][name]["prompt_bytes"] < 0
        else:
            assert name not in report["comparison"]["changes"]


def test_tight_spacing_budget_distinguishes_a_partial_caller_from_a_miss(capsys):
    result = _run(capsys, "--suite", "spacing", "--scenario", "comment-weight",
                  "--budget-bytes", "2050", "--budget-bytes", "2400", "--strict", code=3)
    small = result["groups"]["prompt_2050"]
    assert small["tp"] == small["tn"] == 1 and not small["missed"]
    assert small["incomplete_evidence"] == ["comment-weight"] and not small["extra_evidence"]
    assert result["budget_changes"][0]["recoveries"] == {"incomplete_evidence": ["comment-weight"]}
    assert not result["groups"]["prompt_2400"]["incomplete_evidence"]


def test_chain_suite_keeps_the_shared_value_and_rejects_an_overwritten_member(capsys):
    reference = Path(__file__).resolve().parents[1] / "benchmarks" / "purple-team-7d1de9a.json"
    args = ["--suite", "chains", "--strict", "--breakdown"]
    report = _run(capsys, *args, "--baseline", str(reference))
    for name, group in report["groups"].items():
        assert group["tp"] == group["tn"] == 6
        assert report["comparison"]["changes"][name] == {"recoveries": {
            "missed": ["chain-capture", "chain-export", "chain-local", "chain-module", "chain-source"],
            "false_positives": ["chain-write"],
        }}
    export = _run(capsys, *args, "--scenario", "chain-export")
    for preview in export["evidence"]["controls"]["positive"]["previews"].values():
        assert preview["selected_lines"]["shop/__init__.py"] == [1, 2]


def test_import_suite_keeps_a_saved_value_and_uses_the_active_import(capsys):
    reference = Path(__file__).resolve().parents[1] / "benchmarks" / "purple-team-65c2652.json"
    args = ["--suite", "imports", "--strict", "--breakdown"]
    report = _run(capsys, *args, "--baseline", str(reference))
    for name, group in report["groups"].items():
        assert group["tp"] == group["tn"] == 8
        assert report["comparison"]["changes"][name] == {"recoveries": {
            "missed": ["import-between", "import-conditional", "import-delete", "import-earlier",
                       "import-self", "import-window"],
            "false_positives": ["import-conditional", "import-write"],
        }}
    restored = _run(capsys, *args, "--scenario", "import-restore")
    for preview in restored["evidence"]["controls"]["positive"]["previews"].values():
        assert {1, 5, 6} <= set(preview["selected_lines"]["shop/app.py"])


def test_returns_suite_recovers_line_evidence_at_unchanged_call_counts(capsys):
    reference = Path(__file__).resolve().parents[1] / "benchmarks" / "purple-team-17e5348.json"
    report = _run(capsys, "--repeat", str(reference), "--baseline", str(reference), "--strict")
    assert all(row["tp"] == row["tn"] == 6 for row in report["groups"].values())
    assert report["comparison"]["changes"] == {
        f"prompt_{cap}": {"recoveries": {"incomplete_evidence": [
            "return-between", "return-four", "return-mixed", "return-two", "return-used",
        ]}} for cap in report["budgets"]
    }
    used = _run(capsys, "--suite", "returns", "--scenario", "return-used", "--strict")
    for row in used["evidence"]["controls"]["positive"]["previews"].values():
        assert row["selected_lines"]["shop/app.py"] == [1, 2, 3, 5, 14]


def test_facades_suite_records_the_public_import_without_siblings(capsys):
    reference = Path(__file__).resolve().parents[1] / "benchmarks" / "purple-team-7de3e7f.json"
    report = _run(capsys, "--repeat", str(reference), "--baseline", str(reference), "--strict")
    for key, group in report["groups"].items():
        assert group["tp"] == group["tn"] == 7 and group["fp"] == group["fn"] == 0
        assert report["comparison"]["changes"][key] == {"recoveries": {"missed": sorted(report["scenarios"])}}
    split = _run(capsys, "--suite", "facades", "--scenario", "facade-split", "--strict")
    for row in split["evidence"]["controls"]["positive"]["previews"].values():
        assert row["selected_lines"]["shop/api.py"] == [1, 3, 4]
        assert row["selected_lines"]["shop/app.py"] == [1, 2]


def test_reimports_recover_calls_and_exclude_changes_through_a_second_name(capsys):
    reference = Path(__file__).resolve().parents[1] / "benchmarks" / "purple-team-448ae0f.json"
    report = _run(capsys, "--repeat", str(reference), "--baseline", str(reference), "--strict")
    assert report["suite"] == "reimports" and len(report["scenarios"]) == 8
    for name, row in report["groups"].items():
        assert row["tp"] == row["tn"] == 8 and not row.get("incomplete_evidence")
        assert report["comparison"]["changes"][name] == {"recoveries": {
            "missed": ["switch-captured", "switch-first", "switch-latest", "switch-member",
                       "switch-restore", "switch-same-name"],
            "false_positives": ["switch-after", "switch-write"],
        }}


def test_branches_recover_direct_calls_and_exclude_members_with_a_possible_change(capsys):
    reference = Path(__file__).resolve().parents[1] / "benchmarks" / "purple-team-e1d8a5e.json"
    report = _run(capsys, "--repeat", str(reference), "--baseline", str(reference), "--strict")
    assert report["suite"] == "branches" and len(report["scenarios"]) == 8
    for key, group in report["groups"].items():
        assert group["tp"] == group["tn"] == 8 and not group.get("incomplete_evidence")
        assert report["comparison"]["changes"][key] == {"recoveries": {
            "missed": ["branch-before", "branch-capture", "branch-import", "branch-reset"],
            "false_positives": ["branch-copy", "branch-iteration", "branch-temp", "branch-write"],
        }}


def test_headers_preserve_calls_before_the_body_and_respect_prior_changes(capsys):
    reference = Path(__file__).resolve().parents[1] / "benchmarks" / "purple-team-5c9b915.json"
    report = _run(capsys, "--repeat", str(reference), "--baseline", str(reference), "--strict")
    assert report["suite"] == "headers" and len(report["scenarios"]) == 7
    for key, group in report["groups"].items():
        assert group["tp"] == group["tn"] == 7 and not group.get("incomplete_evidence")
        assert report["comparison"]["changes"][key] == {"recoveries": {
            "missed": ["header-delete", "header-earlier", "header-import", "header-iterable",
                       "header-manager", "header-managers", "header-match"],
        }}
