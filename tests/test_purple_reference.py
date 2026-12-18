"""A matching digest alone cannot establish that saved paired scores agree."""
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from anaconda_harness import experiment
from anaconda_harness.integrity import digest


_REFERENCE = Path(__file__).resolve().parents[1] / "benchmarks" / "purple-team-498584c.json"


def _reject(capsys, *args):
    with patch("subprocess.Popen", side_effect=AssertionError("process")), \
         patch("socket.socket", side_effect=AssertionError("network")):
        assert experiment.main(["purple-team", *args]) == 1
    out, err = capsys.readouterr()
    assert not out and "ANACONDA" in err and "Traceback" not in err


@pytest.mark.parametrize("field, value", [
    ("missed", ["unused-labels"]), ("false_positives", ["visible-locals"]),
    ("tp", True), ("tn", 6), ("precision", 0.25), ("recall", False),
    ("incomplete_evidence", ["mixed-labels"]), ("extra_evidence", ["unused-labels"]),
    ("prompt_bytes", 24001), ("prompt_tokens", 5000),
])
def test_contradictory_group_fails_before_git(tmp_path, capsys, field, value):
    report = json.loads(_REFERENCE.read_text(encoding="utf-8"))
    report["groups"]["prompt_2400"][field] = value
    report.pop("report_sha256")
    report["report_sha256"] = digest(report)
    path = tmp_path / "reference.json"
    path.write_text(json.dumps(report), encoding="utf-8")
    _reject(capsys, "--suite", "labels", "--baseline", str(path))


def test_expected_digest_identifies_the_external_reference_before_measurement(capsys, tmp_path):
    saved = json.loads(_REFERENCE.read_text(encoding="utf-8"))
    pin = saved.pop("report_sha256")
    args = ["--suite", "labels", "--baseline-sha256", pin]
    _reject(capsys, *args)
    _reject(capsys, *args, "--list")
    _reject(capsys, *args, "--baseline", str(_REFERENCE.with_name("purple-team-498584c-pairs.json")))
    _reject(capsys, "--baseline", str(_REFERENCE), "--baseline-sha256", pin[:12])
    saved["report_sha256"] = pin
    path = tmp_path / "different-layout.json"
    path.write_text(json.dumps(saved, sort_keys=True), encoding="utf-8")
    assert experiment.main(["purple-team", *args, "--baseline", str(path), "--strict"]) == 0
    out, err = capsys.readouterr()
    assert not err and json.loads(out)["comparison"]["baseline_sha256"] == pin


def test_undefined_precision_and_budget_recoveries_are_valid_references(capsys):
    path = _REFERENCE.with_name("purple-team-04f459c.json")
    ref = json.loads(path.read_text(encoding="utf-8"))
    assert ref["groups"]["prompt_2400"]["precision"] is None
    assert ref["budget_changes"]
    assert experiment.main(["purple-team", "--suite", "regressions", "--baseline", str(path),
                            "--baseline-sha256", ref["report_sha256"], "--strict"]) == 0
    out, err = capsys.readouterr()
    assert not err and json.loads(out)["status"] == "passed"


@pytest.mark.parametrize("field, value", [
    ("synthetic", False), ("model_calls", True), ("status", "passed"), ("replay", {}),
    ("budget_changes", []),
])
def test_reference_header_cannot_disagree_with_the_observations(tmp_path, capsys, field, value):
    report = json.loads(_REFERENCE.read_text(encoding="utf-8"))
    assert report[field] != value
    report[field] = value
    report.pop("report_sha256")
    report["report_sha256"] = digest(report)
    path = tmp_path / "reference.json"
    path.write_text(json.dumps(report), encoding="utf-8")
    _reject(capsys, "--suite", "labels", "--baseline", str(path))


@pytest.mark.parametrize("budget", ["-1", str(2**63)])
def test_impossible_checkpoint_budget_is_rejected_before_git(capsys, budget):
    _reject(capsys, "--scenario", "alias-switch", "--budget-bytes", budget)
