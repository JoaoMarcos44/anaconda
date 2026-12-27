"""Pin the repository revision across offline RSI planning and execution."""
import json
from unittest.mock import Mock

import pytest

from anaconda_harness import profile_cli, rsi
from tests.test_rsi import environment, git
from tests.test_rsi_baseline import accepted, arguments, baseline
from tests.test_rsi_focus import planning


def test_local_baseline_accepts_the_pinned_revision_and_manifest(baseline, monkeypatch, capsys):
    repo, dev = baseline.repo, baseline.dev
    commit = rsi._head(repo)
    accepted(monkeypatch, repo)
    assert rsi.main_cli(arguments(repo, dev, "base", "--commit-esperado", commit.upper(),
                                  "--manifest-sha256", rsi.verify_seal(dev))) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "measured" and result["commit"] == commit
    assert len(baseline.fake.evaluations) == 1


@pytest.mark.parametrize("action", ["baseline", "cycle", "ciclo", "evaluate-diff"])
def test_stale_pin_stops_before_profile_prompt_or_worktree(environment, monkeypatch, capsys, action):
    repo, dev, profile = environment
    old = rsi._head(repo)
    git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
        "commit", "--allow-empty", "-m", "move HEAD after preview")
    blocked = Mock(side_effect=AssertionError("stale preview must not proceed"))
    monkeypatch.setattr(profile_cli, "unlocked", blocked)
    monkeypatch.setattr(rsi.prompt_privacy, "read_line", blocked)
    monkeypatch.setattr(rsi.implementation, "prepare", blocked)
    monkeypatch.setattr(rsi, "with_worktree", blocked)
    args = [action, "--repo", str(repo), "--dev-set", str(dev), "--expected-commit", old]
    if action != "baseline":
        args.extend(["--scope", ".", "--ledger-dir", str(profile)])
    if action == "evaluate-diff":
        args.extend(["--diff-file", "never-open.diff", "--target", "calc.py"])
    if action == "ciclo":
        args.append("--authorized")
    else:
        args.extend(["--format", "json"])
    if action == "cycle":
        args.append("--preview")
    assert rsi.main_cli(args) == 1
    out, err = capsys.readouterr()
    if action == "ciclo":
        assert "--expected-commit" in err
    else:
        data = json.loads(out)
        assert data["status"] == "invalid" and "--expected-commit" in data["message"]
    assert old not in out + err and not profile.exists()
    blocked.assert_not_called()


@pytest.mark.parametrize("length", [40, 64])
def test_prepared_selection_must_still_match_the_pin(planning, monkeypatch, capsys, length):
    repo, profile, prepare, plan = planning
    pin = plan.commit = "a" * length
    monkeypatch.setattr(rsi, "_head", lambda _: pin)
    args = ["cycle", "--preview", "--repo", str(repo), "--scope", "pkg", "--ledger-dir", str(profile),
            "--expected-commit", pin.upper(), "--format", "json"]
    assert rsi.main_cli(args) == 0
    assert json.loads(capsys.readouterr().out)["commit"] == pin
    plan.commit = "b" * length
    assert rsi.main_cli(args) == 1
    output = capsys.readouterr().out
    assert json.loads(output)["status"] == "invalid" and "--expected-commit" in output
    assert prepare.call_count == 2 and plan.prompt not in output and not profile.exists()
    rsi.implementation.send.assert_not_called()
    rsi.execute_cycle.assert_not_called()


@pytest.mark.parametrize("action", ["base", "cycle", "avaliar-diff"])
def test_pin_requires_a_full_object_id(action, tmp_path, capsys):
    args = [action, "--repo", str(tmp_path), "--dev-set", str(tmp_path), "--expected-commit", "ABC123"]
    with pytest.raises(SystemExit) as error:
        rsi.main_cli(args)
    assert error.value.code == 2
    assert "40 or 64" in capsys.readouterr().err
