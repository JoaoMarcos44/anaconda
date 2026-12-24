"""Compare positive and negative evidence on the same local benchmark."""
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from anaconda_harness import cli, local_tools, terminal
from anaconda_harness.conversation import ChatSettings
from anaconda_harness.review import SKILLS, render_prompt


@pytest.fixture
def trial():
    return {
        "cases": {
            "sent": {"expected_findings": ["receipt"]},
            "draft": {"expected_findings": []},
            "saved": {"expected_findings": ["backup"]},
            "open": {"expected_findings": []},
        },
        "groups": {
            "candidate": {"sent": ["receipt"], "draft": ["receipt"], "saved": [], "open": []},
            "original": {"sent": [], "draft": [], "saved": ["backup"], "open": ["backup"]},
        },
        "paired_controls": {
            "baseline": "original",
            "pairs": {
                "delivery": {"positive": "sent", "negative": "draft", "finding": "receipt"},
                "storage": {"positive": "saved", "negative": "open", "finding": "backup"},
            },
        },
    }


def test_same_aggregate_does_not_hide_swapped_errors(trial):
    groups = local_tools.score(trial)["groups"]
    assert groups["candidate"]["precision"] == groups["original"]["precision"] == 0.5
    assert groups["candidate"]["paired_controls"] == {
        "pairs": 2, "passed": 0, "tp": 1, "fp": 1, "tn": 1, "fn": 1,
        "precision": 0.5, "recall": 0.5, "false_positive_rate": 0.5, "pass_rate": 0,
        "missed": ["storage"], "false_positives": ["delivery"],
        "compared_to": "original",
        "regressions": {"missed": ["storage"], "false_positives": ["delivery"]},
        "recoveries": {"missed": ["delivery"], "false_positives": ["storage"]},
    }
    assert "compared_to" not in groups["original"]["paired_controls"]


def test_pair_can_fail_both_controls_and_unrelated_labels_remain_visible(trial):
    del trial["paired_controls"]["baseline"]
    trial["groups"]["candidate"] = {"sent": [], "draft": ["receipt"], "saved": ["backup"], "open": ["other"]}
    group = local_tools.score(trial)["groups"]["candidate"]
    assert group["fp"] == 2
    controls = group["paired_controls"]
    assert controls["missed"] == controls["false_positives"] == ["delivery"]
    assert controls["passed"] == 1 and controls["pass_rate"] == 0.5
    assert "regressions" not in controls


def test_no_alert_is_not_perfect_precision(trial):
    trial["groups"]["candidate"] = {case: [] for case in trial["cases"]}
    controls = local_tools.score(trial)["groups"]["candidate"]["paired_controls"]
    assert controls["precision"] is None and controls["recall"] == 0
    assert controls["missed"] == ["delivery", "storage"] and controls["false_positives"] == []
    assert controls["passed"] == 0


def test_case_may_be_used_for_different_labels(trial):
    cases = trial["cases"]
    cases["sent"]["expected_findings"].append("backup")
    trial["paired_controls"]["pairs"]["storage"].update(positive="sent", negative="draft")
    trial["groups"]["candidate"]["sent"] = ["receipt", "backup"]
    pairs = local_tools.score(trial)["groups"]["candidate"]["paired_controls"]
    assert pairs["tp"] == 2 and pairs["fp"] == 1 and pairs["passed"] == 1


@pytest.mark.parametrize("change", [
    None, [], {}, {"pairs": {}}, {"pairs": True}, {"baseline": None}, {"baseline": "unknown"},
    {"baseline": []}, {"unexpected": True},
])
def test_controls_must_be_complete(trial, change):
    if isinstance(change, dict) and change:
        trial["paired_controls"].update(change)
    else:
        trial["paired_controls"] = change
    with pytest.raises(ValueError, match="paired_controls"):
        local_tools.score(trial)


@pytest.mark.parametrize("change", [
    {"positive": "missing"}, {"negative": "missing"}, {"positive": []}, {"negative": 1},
    {"positive": "draft"}, {"negative": "sent"}, {"finding": "unknown"}, {"finding": ""},
    {"finding": {}}, {"other": 1},
])
def test_invalid_control_is_rejected(trial, change):
    trial["paired_controls"]["pairs"]["delivery"].update(change)
    with pytest.raises(ValueError, match="paired_controls"):
        local_tools.score(trial)


@pytest.mark.parametrize("which", ["positive", "negative", "both"])
def test_duplicate_observation_does_not_inflate_a_score(trial, which):
    pair = trial["paired_controls"]["pairs"]["delivery"]
    trial["cases"]["second"] = {"expected_findings": ["receipt"] if which == "negative" else []}
    for group in trial["groups"].values():
        group["second"] = []
    other = dict(pair)
    if which != "both":
        other["negative" if which == "positive" else "positive"] = "second"
    trial["paired_controls"]["pairs"]["extra"] = other
    with pytest.raises(ValueError, match="paired_controls"):
        local_tools.score(trial)


def test_absence_of_an_observation_is_never_a_negative(trial):
    group = trial["groups"]["candidate"]
    del group["draft"]
    with pytest.raises(ValueError, match="case mismatch"):
        local_tools.score(trial)
    group["draft"] = None
    with pytest.raises(ValueError, match="list"):
        local_tools.score(trial)


@pytest.mark.parametrize("key", ["", " ", "x\ny", "x" * 81])
def test_control_ids_are_short_labels(trial, key):
    pairs = trial["paired_controls"]["pairs"]
    pairs[key] = pairs.pop("delivery")
    with pytest.raises(ValueError, match="paired_controls"):
        local_tools.score(trial)


def test_report_expansion_is_bounded(trial):
    with patch("anaconda_harness.paired_controls._MAX_COMPARISONS", 3):
        with pytest.raises(ValueError, match="paired_controls"):
            local_tools.score(trial)
        del trial["groups"]["candidate"]
        assert local_tools.score(trial)["groups"]["original"]["paired_controls"]["pairs"] == 2


def test_pairing_also_accepts_calibrated_probabilities(trial):
    trial["calibration"] = {
        "observations": {"a": {"case": "sent", "finding": "receipt"}},
        "groups": {"original": {"a": 0.25}, "candidate": {"a": 0.75}},
    }
    group = local_tools.score(trial)["groups"]["candidate"]
    assert group["calibration"]["brier_score"] == 0.0625
    assert group["paired_controls"]["false_positives"] == ["delivery"]


def test_control_uses_the_installed_ground_truth(tmp_path):
    corpus = local_tools.benchmark_cases()
    data = {
        "corpus": corpus["corpus"], "corpus_sha256": corpus["corpus_sha256"],
        "groups": {"A": {name: [] for name in corpus["cases"]}},
        "paired_controls": {"pairs": {"bounds": {
            "positive": "intervalo", "negative": "saldo", "finding": "limite-final-excluido",
        }}},
    }
    path = tmp_path / "result.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    result = local_tools.benchmark(path)
    assert result["groups"]["A"]["paired_controls"]["missed"] == ["bounds"]


def test_opt_in_skill_is_shared_and_does_not_change_default_prompts(capsys):
    assert cli.main(["--skills"]) == 0
    skills = json.loads(capsys.readouterr().out)
    skill = "paired-evidence"
    focus = skills[skill]
    assert focus == SKILLS[skill]
    assert "inconclusive" in focus and "negative" in focus
    assert focus in ChatSettings(skill=skill).instructions and focus not in ChatSettings().instructions
    assert focus in render_prompt({}, skill=skill) and focus not in render_prompt({})
    assert terminal.session(command=("/skill", skill)) == 0


def test_offline_example_via_cli_and_console(capsys):
    path = Path(__file__).resolve().parents[1] / "benchmarks" / "controles-pareados.json"
    with patch("socket.socket", side_effect=AssertionError("network")), \
         patch("subprocess.Popen", side_effect=AssertionError("process")):
        assert cli.main(["--benchmark", str(path)]) == 0
        groups = json.loads(capsys.readouterr().out)["groups"]
        assert groups["revisao"]["paired_controls"]["passed"] == 2
        assert groups["referencia"]["paired_controls"]["passed"] == 0
        assert terminal.session(command=("/benchmark", str(path))) == 0
        out, err = capsys.readouterr()
        assert "paired controls" in out and not err
