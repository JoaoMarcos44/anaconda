"""Exercise local diffs through the real RSI pytest executor."""
from hashlib import sha256
import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from anaconda_harness import cli, ledger, policy, rsi, snapshot
from tests.test_rsi import CASE_SECRET, FILES, ab, environment, git, journal
from tests.test_rsi_local_preview import MARKER, NEW_TEST, NEW_TEST_DIFF, PRODUCTION_DIFF, _files


DIFF = PRODUCTION_DIFF + NEW_TEST_DIFF
REPLACEMENT = DIFF.replace("return a + b + 1", "return a + b + 2").replace(
    "assert soma(1, 2) == 4", "assert soma(1, 2) == 5"
)
EXPECTED_CALC = f"def soma(a, b):\n    return a + b + 1  # {MARKER}\n"
EXPECTED_TEST = f"from calc import soma\ndef test_soma():\n    assert soma(1, 2) == 4  # {MARKER}\n"


@pytest.fixture
def local_execution(environment, monkeypatch, capsys):
    repo, dev, profile = environment

    def run(*, complete=6, response=None, replace_on_confirmation=False, diff=DIFF):
        diff_file = repo.parent / "candidate.diff"
        payload = diff.encode("utf-8")
        digest = sha256(payload).hexdigest()
        diff_file.write_bytes(payload)
        before_repo = _files(repo, exclude_git=True)
        before_dev = _files(dev)
        before_head = git(repo, "rev-parse", "HEAD")
        before_status = git(repo, "status", "--porcelain")
        before_worktrees = git(repo, "worktree", "list", "--porcelain")
        prompts, evaluations = [], []

        def evaluate(evaluator, worktree, dev_set):
            assert prompts
            worktree = Path(worktree)
            assert not Path(evaluator).resolve().is_relative_to(worktree.resolve())
            assert Path(dev_set) == dev
            test = worktree / NEW_TEST
            evaluations.append(((worktree / "calc.py").read_text("utf-8"),
                                test.read_text("utf-8") if test.exists() else None))
            n = 5 if len(evaluations) == 1 else complete
            return ab(n, 0.85 if n == 6 else 0.8, 0.5, 1000)

        def confirm(prompt):
            assert not evaluations
            captured = capsys.readouterr()
            prompts.append(captured.out + captured.err + prompt)
            if replace_on_confirmation:
                diff_file.write_bytes(REPLACEMENT.encode("utf-8"))
            return response if response is not None else f"EXECUTAR {digest[:12]}"

        def block_send(*_args, **_kwargs):
            pytest.fail("A local diff must not send a provider request")

        monkeypatch.setattr(rsi, "evaluate_with_ab", evaluate)
        monkeypatch.setattr(rsi.prompt_privacy, "read_line", confirm)
        monkeypatch.setattr(rsi.implementation, "send", block_send)
        args = ["rsi", "evaluate-diff", "--repo", str(repo), "--scope", ".",
                "--target", "calc.py", "--dev-set", str(dev), "--ledger-dir", str(profile),
                "--diff-file", str(diff_file), "--require-red-green"]
        code = cli.main(args)
        capsys.readouterr()

        assert len(prompts) == 1 and f"EXECUTAR {digest[:12]}" in prompts[0]
        assert git(repo, "rev-parse", "HEAD") == before_head
        assert git(repo, "status", "--porcelain") == before_status
        assert git(repo, "worktree", "list", "--porcelain") == before_worktrees
        assert _files(repo, exclude_git=True) == before_repo
        assert _files(dev) == before_dev
        assert diff_file.read_bytes() == (REPLACEMENT.encode("utf-8") if replace_on_confirmation else payload)
        if replace_on_confirmation:
            assert sha256(diff_file.read_bytes()).hexdigest() != digest
        return code, evaluations, digest

    return run


def assert_recorded_cycle(profile, state, digest, candidate_complete, diff=DIFF):
    entries = journal(profile)
    assert rsi.verify_journal(rsi.journal_path(profile)) == len(entries) == 4
    assert [entry["tipo"] for entry in entries] == ["inicio", "base", "ciclo", "fim"]
    assert entries[0]["dados"]["exigir_red_green"] is True
    cycle = entries[2]["dados"]
    assert cycle["estado"] == state and cycle["diff_sha256"] == digest
    assert cycle["fonte"] == "local_diff"
    assert cycle["metricas_base"]["completos"] == 5
    candidate = cycle["metricas_candidato"]
    assert (candidate["completos"] if candidate is not None else None) == candidate_complete
    assert cycle["tokens"] == cycle["custo_usd"] == cycle["chamadas_provedor"] == 0
    assert entries[-1]["dados"]["tokens"] == entries[-1]["dados"]["custo_usd"] == 0
    patch = ledger.patch_record(profile, cycle["patch_id"])
    assert patch["estado"] == state and patch["diff_sha256"] == digest
    assert patch["desfechos"]["diff"] == diff
    assert patch["desfechos"]["fonte"] == "local_diff"
    assert patch["desfechos"]["tokens"] == patch["desfechos"]["custo_usd"] == 0
    return cycle


@pytest.mark.parametrize("replace_on_confirmation", [False, True], ids=["stable", "file-replaced"])
def test_local_diff_executes_the_confirmed_red_green_candidate(environment, local_execution,
                                                               replace_on_confirmation):
    code, evaluations, digest = local_execution(replace_on_confirmation=replace_on_confirmation)
    assert code == 0
    assert evaluations == [(FILES["calc.py"], None), (EXPECTED_CALC, EXPECTED_TEST)]
    assert_recorded_cycle(environment[2], "VALIDADO", digest, 6)


def test_local_diff_executes_a_small_change_in_an_oversized_source(environment, local_execution):
    repo, _, profile = environment
    prefix = "#" + "x" * snapshot.MAX_FILE_BYTES + "\n"
    (repo / "calc.py").write_bytes((prefix + FILES["calc.py"]).encode())
    git(repo, "add", "--", "calc.py")
    git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-m", "large file")
    diff = DIFF.replace("@@ -1,2 +1,2 @@", "@@ -2,2 +2,2 @@")
    code, evaluations, digest = local_execution(diff=diff)
    assert code == 0
    assert evaluations == [(prefix + FILES["calc.py"], None), (prefix + EXPECTED_CALC, EXPECTED_TEST)]
    assert_recorded_cycle(profile, "VALIDADO", digest, 6, diff=diff)


def test_local_diff_rejects_tied_metrics(environment, local_execution):
    code, evaluations, digest = local_execution(complete=5)
    assert code == 1
    assert evaluations == [(FILES["calc.py"], None), (EXPECTED_CALC, EXPECTED_TEST)]
    assert_recorded_cycle(environment[2], "REJEITADO", digest, 5)


@pytest.mark.parametrize("expected,reason", [(3, rsi.RED_UNPROVEN), (5, rsi.GREEN_UNPROVEN)],
                         ids=["no-red", "no-green"])
def test_local_diff_requires_real_red_and_green(environment, local_execution, expected, reason):
    diff = DIFF.replace("assert soma(1, 2) == 4", f"assert soma(1, 2) == {expected}")
    code, evaluations, digest = local_execution(diff=diff)
    assert code == 1 and evaluations == [(FILES["calc.py"], None)]
    cycle = assert_recorded_cycle(environment[2], "REJEITADO", digest, None, diff=diff)
    assert cycle["motivos"] == [reason]


@pytest.mark.parametrize("response", ["NAO", "EXECUTAR 000000000000"], ids=["declined", "wrong-digest"])
def test_local_diff_refusal_precedes_baseline_and_journal(environment, local_execution, response):
    code, evaluations, digest = local_execution(response=response)
    assert digest[:12] != "000000000000"
    assert code == 1 and evaluations == []
    assert not rsi.journal_path(environment[2]).exists()


def _command(environment):
    repo, dev, profile = environment
    path = repo.parent / "candidate.diff"
    path.write_bytes(PRODUCTION_DIFF.encode())
    return ["rsi", "evaluate-diff", "--repo", str(repo), "--scope", ".", "--target", "calc.py",
            "--diff-file", str(path), "--ledger-dir", str(profile), "--dev-set", str(dev), "--format", "json"]


@pytest.mark.parametrize("change", ["head", "manifest", "policy"])
def test_changed_inputs_after_review_prevent_execution_and_journal(environment, monkeypatch, capsys, change):
    repo, dev, profile = environment

    def answer(_prompt):
        if change == "policy":
            policy.set_policy(profile, repo, ["."], ["calc.py"], allow_send=False)
        elif change == "manifest":
            (dev / "casos.jsonl").write_bytes(b"{}\n")
            rsi.seal_dataset(dev)
        else:
            git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                "commit", "--allow-empty", "-m", "new head")
        return "EXECUTAR " + sha256(PRODUCTION_DIFF.encode()).hexdigest()[:12]

    monkeypatch.setattr(rsi.prompt_privacy, "read_line", answer)
    blocked = Mock(side_effect=AssertionError("should not run after inputs changed"))
    monkeypatch.setattr(rsi, "with_worktree", blocked)
    monkeypatch.setattr(rsi, "execute_cycle", blocked)
    code = cli.main(_command(environment))
    out, err = capsys.readouterr()
    assert code == 1 and json.loads(out)["status"] == "invalid"
    assert MARKER in err and MARKER not in out
    assert not rsi.journal_path(profile).exists()
    blocked.assert_not_called()


def test_local_evaluation_json_and_verified_history_share_the_confirmed_diff(environment, monkeypatch, capsys):
    repo, _, profile = environment
    policy.set_policy(profile, repo, ["."], [], allow_send=False)
    digest = sha256(PRODUCTION_DIFF.encode()).hexdigest()
    monkeypatch.setattr(rsi.prompt_privacy, "read_line", lambda _: "EXECUTAR " + digest[:12])
    monkeypatch.setattr(rsi, "evaluate_with_ab", Mock(side_effect=[
        ab(5, 0.8, 0.5, 1000), ab(6, 0.85, 0.5, 1000),
    ]))
    blocked = Mock(side_effect=AssertionError("unexpected provider request"))
    monkeypatch.setattr(rsi, "metrics_request", blocked)
    monkeypatch.setattr(rsi.implementation, "send", blocked)
    assert cli.main([*_command(environment), "--diff-sha256", digest, "--preserve-complete"]) == 0
    out, err = capsys.readouterr()
    result = json.loads(out)
    assert result["status"] == "validated" and result["state"] == "VALIDADO"
    assert result["delta"]["completos"] == 1 and result["case_changes"]["completed"] == 1
    assert result["source"] == "local_diff" and result["diff_sha256"] == digest
    assert result["provider_calls"] == result["tokens"] == result["cost_usd"] == 0
    assert digest in err and MARKER in err and MARKER not in out
    assert CASE_SECRET not in out + err and not git(repo, "status", "--porcelain")
    blocked.assert_not_called()
    assert cli.main(["rsi", "status", "--ledger-dir", str(profile), "--run", "latest",
                     "--attempts", "--format", "json"]) == 0
    out, err = capsys.readouterr()
    run = json.loads(out)["run"]
    assert not err and MARKER not in out
    assert run["source"] == "local_diff" and run["diff_sha256"] == digest
    assert run["budget"] == {"max_ciclos": 1, "prazo_s": 7200.0}
    attempt, = run["attempts"]["recent"]
    assert attempt["patch_id"] == result["patch_id"] and attempt["provider_calls"] == 0
    assert cli.main(["rsi", "status", "--ledger-dir", str(profile), "--compare",
                     str(run["start_seq"]), str(attempt["cycle_seq"]), "--format", "json"]) == 0
    out, err = capsys.readouterr()
    comparison = json.loads(out)["comparison"]
    assert not err and MARKER not in out and CASE_SECRET not in out
    assert "diff_sha256" not in comparison["from"]
    assert comparison["to"]["source"] == "local_diff" and comparison["to"]["diff_sha256"] == digest
    assert comparison["to"]["patch_id"] == attempt["patch_id"]


def test_local_baseline_does_not_repeat_evaluator_exceptions(environment, monkeypatch, capsys):
    digest = sha256(PRODUCTION_DIFF.encode()).hexdigest()
    monkeypatch.setattr(rsi.prompt_privacy, "read_line", lambda _: "EXECUTAR " + digest[:12])
    monkeypatch.setattr(rsi, "evaluate_with_ab", Mock(side_effect=KeyError(CASE_SECRET)))
    assert cli.main(_command(environment)) == 1
    out, err = capsys.readouterr()
    assert json.loads(out)["status"] == "failed"
    assert CASE_SECRET not in out + err
    assert journal(environment[2])[-1]["tipo"] == "abortado"


def test_generator_still_requires_a_budget(environment):
    repo, dev, profile = environment
    blocked = Mock(side_effect=AssertionError("unexpected execution"))
    with pytest.raises(ValueError, match="provider budget"):
        rsi.execute_cycle(repo, dev, generate_patch=blocked, evaluate=blocked,
                          approve_patch=blocked, budget=None, data_dir=profile)
    assert not profile.exists()
    blocked.assert_not_called()


@pytest.mark.parametrize("reason,code", [
    (rsi.RED_UNPROVEN, "red_unproven"), (rsi.GREEN_UNPROVEN, "green_unproven"),
    (rsi.SUITE_FAILED, "suite_failed"), (rsi.COMPLETE_CASE_LOST, "complete_case_lost"),
    ("untrusted " + MARKER, "invalid_patch"),
])
def test_local_rejection_json_uses_reason_codes_only(environment, monkeypatch, capsys, reason, code):
    digest = sha256(PRODUCTION_DIFF.encode()).hexdigest()
    monkeypatch.setattr(rsi.prompt_privacy, "read_line", lambda _: "EXECUTAR " + digest[:12])
    cycle = rsi.CycleResult("patch_" + "a" * 32, "REJEITADO", (reason,), None)
    report = rsi.Report(rsi.Metrics(1, 1.0, 1.0, 10), (cycle,), "max_ciclos", 0, 0.0)
    monkeypatch.setattr(rsi, "execute_cycle", Mock(return_value=report))
    assert cli.main(_command(environment)) == 1
    out, err = capsys.readouterr()
    data = json.loads(out)
    assert data["status"] == "rejected" and data["reason"] == code
    assert MARKER in err and MARKER not in out


def test_local_diff_can_reject_a_new_failure_despite_an_equal_total(environment, monkeypatch, capsys):
    args = [*_command(environment), "--sem-novas-falhas", "--preserve-complete"]
    assert cli.main([*args, "--preview"]) == 0
    assert json.loads(capsys.readouterr().out)["no_new_failures"] is True
    assert not environment[2].exists()
    before = ab(5, 0.8, 0.5, 1000, failures=1)
    after = ab(6, 0.8, 0.5, 1000, failures=1)
    rows = after["casos"]
    rows[8]["bracos"]["anaconda"]["erro"] = rows[9]["bracos"]["anaconda"].pop("erro")
    digest = sha256(PRODUCTION_DIFF.encode()).hexdigest()
    monkeypatch.setattr(rsi.prompt_privacy, "read_line", lambda _: "EXECUTAR " + digest[:12])
    monkeypatch.setattr(rsi, "evaluate_with_ab", Mock(side_effect=[before, after]))
    assert cli.main(args) == 1
    out, _ = capsys.readouterr()
    data = json.loads(out)
    assert data["status"] == "rejected" and data["reason"] == "new_case_failure"
    assert data["delta"]["falhas"] == 0 and data["delta"]["completos"] == 1
    assert data["case_changes"] == {"completed": 1, "lost": 0, "new_failures": 1, "recovered": 1}
    assert CASE_SECRET not in out and MARKER not in out
