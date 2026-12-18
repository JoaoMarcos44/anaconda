"""Inspect saved measurements and revisit limits without starting a new experiment."""
from contextlib import ExitStack
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from anaconda_harness import experiment
from anaconda_harness.integrity import digest


def _read(capsys, *args, code=0, archived=False):
    with ExitStack() as stack:
        for name in ("socket.socket", "anaconda_harness.conversation.Prompt.submit"):
            stack.enter_context(patch(name, side_effect=AssertionError(name)))
        if archived:
            for name in ("subprocess.Popen", "anaconda_harness.experiment_tokens.token_counter",
                         "anaconda_harness.conversation.Conversation.preview"):
                stack.enter_context(patch(name, side_effect=AssertionError(name)))
        assert experiment.main(["purple-team", *args]) == code
    out, err = capsys.readouterr()
    if code == 1:
        assert not out and "ANACONDA" in err and "Traceback" not in err
        return err
    assert not err
    return out


def _store(path, value):
    saved = {k: v for k, v in value.items() if k != "report_sha256"}
    saved["report_sha256"] = digest(saved)
    path.write_text(json.dumps(saved), encoding="utf-8")
    return saved["report_sha256"]


@pytest.mark.parametrize("name", ["alias-switch", "two-callers"])
def test_reopen_single_scenario_reproduces_all_formats_without_git_or_counter(tmp_path, capsys, name):
    args = ["--scenario", name, "--budget-bytes", "2080", "--budget-bytes", "2208", "--count-tokens", "--strict"]
    code = 3 if name == "two-callers" else 0
    path = tmp_path / "result.json"
    original = _read(capsys, *args, code=code)
    path.write_text(original, encoding="utf-8")
    stamp = json.loads(original)["report_sha256"]
    saved = ["--from-report", str(path), "--report-sha256", stamp, "--strict"]
    for mode in ("json", "text", "html", "compact"):
        actual = _read(capsys, *saved, "--format", mode, code=code, archived=True)
        assert actual == (original if mode == "json" else _read(capsys, *args, "--format", mode, code=code))


def test_archived_comparison_repeats_pair_growth_without_any_fixture(tmp_path, capsys):
    reference = Path(__file__).resolve().parents[1] / "benchmarks" / "purple-team-498584c-pairs.json"
    baseline = json.loads(reference.read_text(encoding="utf-8"))
    path = tmp_path / "new.json"
    args = ["--suite", "labels", "--breakdown"]
    path.write_text(_read(capsys, *args), encoding="utf-8")
    options = ["--baseline", str(reference), "--baseline-sha256", baseline["report_sha256"],
               "--max-pair-byte-growth", "155", "--strict"]
    expected = _read(capsys, *args, *options, code=3)
    recorded = _read(capsys, "--from-report", str(path), *options, archived=True, code=3)
    assert recorded == expected
    assert json.loads(recorded)["comparison"]["pairs_exceeded"]["prompt_3050"] == {"requested-label": ["prompt_bytes"]}


def test_archived_controls_reject_false_evidence_and_incompatible_settings(tmp_path, capsys):
    path = tmp_path / "saved.json"
    data = _read(capsys, "--scenario", "alias-switch", "--budget-bytes", "2400")
    path.write_text(data, encoding="utf-8")
    replay = ["--from-report", str(path)]
    for options in (["--suite", "core"], ["--count-tokens"], ["--budget-bytes", "2400"],
                    ["--report-sha256", "0" * 64], ["--breakdown"],
                    ["--max-token-growth", "0", "--baseline", str(path)]):
        _read(capsys, *replay, *options, code=1, archived=True)
    _read(capsys, "--report-sha256", "0" * 64, code=1, archived=True)
    for field, value in (("caller", False), ("prompt_bytes", 1), ("selected_lines", {"shop/app.py": [27]})):
        report = json.loads(data)
        report["evidence"]["controls"]["positive"]["previews"]["2400"][field] = value
        _store(path, report)
        _read(capsys, *replay, code=1, archived=True)
    report = json.loads(data)
    report["evidence"]["controls"]["positive"]["destinations"]["search"] = []
    _store(path, report)
    _read(capsys, *replay, code=1, archived=True)


def test_archived_estimates_cannot_enforce_measured_token_growth(tmp_path, capsys):
    path = tmp_path / "estimated.json"
    with patch("anaconda_harness.experiment_tokens.token_counter",
               return_value=(lambda s: len(s.encode()) // 4, "bytes/4")):
        result = _read(capsys, "--scenario", "alias-switch", "--count-tokens", "--breakdown")
    path.write_text(result, encoding="utf-8")
    replay = ["--from-report", str(path), "--baseline", str(path)]
    _read(capsys, *replay, "--max-pair-token-growth", "0", code=1, archived=True)
    result = json.loads(_read(capsys, *replay, "--max-pair-byte-growth", "0", archived=True))
    assert result["tokens_estimated"] and not result["comparison"]["pairs_exceeded"]
    _store(path, result)
    _read(capsys, "--from-report", str(path), code=1, archived=True)


def test_reference_cannot_report_growth_against_a_total_its_own_previews_disprove(tmp_path, capsys):
    path = tmp_path / "reference.json"
    args = ["--scenario", "alias-switch", "--budget-bytes", "2400"]
    raw = json.loads(_read(capsys, *args))
    raw["groups"]["prompt_2400"]["prompt_bytes"] -= 33
    _store(path, raw)
    _read(capsys, *args, "--baseline", str(path), "--max-byte-growth", "0", code=1, archived=True)


def test_a_shorter_negative_control_does_not_require_nonexistent_positive_proof(tmp_path, capsys):
    from dataclasses import replace
    from anaconda_harness.purple_scenarios import scenarios_for

    catalog = scenarios_for("exports")
    package = "shop/__init__.py"
    scenario = replace(catalog["assigned-export"], negative_extras=((package, "from .other import total as price\n"),))
    path = tmp_path / "reference.json"
    args = ["--suite", "exports", "--scenario", "assigned-export", "--budget-bytes", "2400"]
    with patch.dict(catalog, {"assigned-export": scenario}):
        raw = _read(capsys, *args, "--strict")
        controls = json.loads(raw)["evidence"]["controls"]
        for role, expected in (("positive", [1, 2]), ("negative", [1])):
            assert [row["line"] for row in controls[role]["required_lines"] if row["path"] == package] == expected
        path.write_text(raw, encoding="utf-8")
        assert _read(capsys, "--from-report", str(path), archived=True) == raw

    invalid = replace(scenario, proof=((package, 3),))
    with patch.dict(catalog, {"assigned-export": invalid}):
        _read(capsys, *args, archived=True, code=1)
