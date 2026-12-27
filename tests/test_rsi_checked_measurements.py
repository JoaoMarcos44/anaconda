"""The checked cases must be the ones the evaluator actually measured."""
import json
from unittest.mock import Mock

import pytest

from anaconda_harness import rsi
from tests.test_rsi import ab, args_cycle, call, environment, journal
from tests.test_rsi_cases import draft
from tests.test_rsi_local_preview import PRODUCTION_DIFF


def measurement(pairs):
    count = len(pairs)
    data = ab(count, 1.0, 1.0, 200, cases=count)
    del data["agregados"]["por_linguagem"]
    for row, (name, language) in zip(data["casos"], pairs, strict=True):
        row.update(id=name, linguagem=language)
        for key in ("id", "linguagem"):
            if row[key] is None:
                del row[key]
    return data


PAIRS = [("private-one", "python"), ("private-two", "go")]


@pytest.mark.parametrize("pairs,success", [
    (PAIRS[::-1], True),
    (PAIRS[:1], False),
    (PAIRS + [("private-three", "java")], False),
    ([PAIRS[0], ("private-other", "go")], False),
    ([("private-one", "go"), ("private-two", "python")], False),
    ([PAIRS[0], ("private-two", None)], False),
    ([PAIRS[0], PAIRS[0]], False),
])
def test_checked_baseline_matches_case_languages_by_id(environment, draft, monkeypatch, pairs, success):
    repo, _, profile = environment
    folder, _, _ = draft
    rsi.seal_dataset(folder)
    monkeypatch.setattr(rsi, "evaluate_with_ab", Mock(return_value=measurement(pairs)))
    command = ["rsi", "base", "--repo", str(repo), "--dev-set", str(folder), "--format", "json", "--validar-casos"]
    code, out, err, _ = call(command, ["MEDIR " + rsi._head(repo)[:12]])
    assert code == (0 if success else 1)
    report = json.loads(out)
    assert report["status"] == ("measured" if success else "failed")
    if not success:
        assert report["reason"] == "case_mismatch"
    assert "private-" not in out + err and not profile.exists()


@pytest.mark.parametrize("check", [True, False])
def test_anonymous_legacy_measurement_only_works_without_case_validation(environment, monkeypatch, check):
    from anaconda_harness.rsi_example import create_example

    repo, _, _ = environment
    folder = repo.parent / "demo"
    create_example(folder)
    rsi.seal_dataset(folder)
    monkeypatch.setattr(rsi, "evaluate_with_ab", Mock(return_value=measurement([(None, "python")])))
    command = ["rsi", "baseline", "--repo", str(repo), "--dev-set", str(folder), "--format", "json"]
    code, out, _, _ = call(command + (["--check-cases"] if check else []), ["MEDIR " + rsi._head(repo)[:12]])
    assert code == int(check)
    assert json.loads(out)["status"] == ("failed" if check else "measured")


@pytest.mark.parametrize("action", ["cycle", "evaluate-diff"])
def test_checked_cycle_rejects_the_wrong_baseline_before_a_proposal(environment, draft, monkeypatch, action):
    repo, _, profile = environment
    folder, _, _ = draft
    rsi.seal_dataset(folder)
    wrong = measurement([("private-one", "go"), ("private-two", "python")])
    monkeypatch.setattr(rsi, "evaluate_with_ab", Mock(return_value=wrong))
    blocked = Mock(side_effect=AssertionError("no proposal after a mismatched baseline"))
    monkeypatch.setattr(rsi.implementation, "send", blocked)
    monkeypatch.setattr(rsi, "metrics_request", blocked)
    if action == "cycle":
        args = args_cycle((repo, folder, profile), "--authorized", "--check-cases")
        reply = "RSI"
    else:
        diff = repo.parent / "local.diff"
        diff.write_bytes(PRODUCTION_DIFF.encode())
        args = ["rsi", action, "--repo", str(repo), "--dev-set", str(folder), "--scope", ".",
                "--target", "calc.py", "--diff-file", str(diff), "--check-cases", "--ledger-dir", str(profile),
                "--format", "json"]
        reply = "EXECUTAR " + rsi._sha(PRODUCTION_DIFF)[:12]
    code, output, err, _ = call(args, [reply])
    assert code == 1
    if action == "evaluate-diff":
        assert json.loads(output)["reason"] == "case_mismatch"
    else:
        assert "checked dataset" in output + err
    assert [entry["tipo"] for entry in journal(profile)] == ["inicio", "abortado"]
    assert "private-" not in output + err + json.dumps(journal(profile))
    blocked.assert_not_called()


def test_checked_candidate_cannot_replace_a_case_after_a_valid_baseline(environment, draft, monkeypatch):
    repo, _, profile = environment
    folder, _, _ = draft
    rsi.seal_dataset(folder)
    diff = repo.parent / "local.diff"
    diff.write_bytes(PRODUCTION_DIFF.encode())
    data = [measurement(PAIRS[::-1]), measurement([PAIRS[0], ("private-other", "go")])]
    monkeypatch.setattr(rsi, "evaluate_with_ab", Mock(side_effect=data))
    args = ["rsi", "evaluate-diff", "--repo", str(repo), "--dev-set", str(folder), "--scope", ".",
            "--target", "calc.py", "--diff-file", str(diff), "--check-cases", "--ledger-dir", str(profile),
            "--format", "json"]
    code, output, err, _ = call(args, ["EXECUTAR " + rsi._sha(PRODUCTION_DIFF)[:12]])
    report = json.loads(output)
    assert code == 1 and report["status"] == "rejected"
    assert report["reason"] == "inconsistent_metrics" and report["candidate"] is None
    assert "private-" not in output + err + json.dumps(journal(profile))
