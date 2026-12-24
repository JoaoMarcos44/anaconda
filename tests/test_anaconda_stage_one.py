"""Verify the index, scoped planning and privacy gate through the public CLI."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import subprocess
from unittest.mock import patch

import pytest

from anaconda_harness import repository_actions
from anaconda_harness import cli
from anaconda_harness.provenance import Reply
from anaconda_harness.ledger import recent_attempts


@pytest.fixture
def workspace(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args):
        subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=True)

    git("init", "-q")
    def commit(files):
        for name, body in files.items():
            p = repo / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(body, encoding="utf-8", newline="\n")
        git("add", ".")
        git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
            "-c", "core.hooksPath=", "-c", "commit.gpgsign=false", "commit", "-qm", "fixture")

    def run(*args, ok=True):
        output, error = StringIO(), StringIO()
        with redirect_stdout(output), redirect_stderr(error):
            code = cli.main(["--repo", str(repo), "--authorized", "--ledger-dir", str(tmp_path / "data"), *args])
        if ok:
            assert code == 0, error.getvalue()
            return json.loads(output.getvalue())
        assert code != 0
        return error.getvalue()

    return commit, run, tmp_path / "data"


def test_index_covers_all_candidates_and_audits_rotate(workspace):
    commit, run, data = workspace
    commit({f"src/a{i:02d}.py": f"value = {i}\n" for i in range(34)})
    with patch.object(repository_actions.codex, "review", side_effect=AssertionError):
        index = run("--scope", "src", "--index")
    assert index["eligible_count"] == 34 and len(index["files"]) == 34
    assert all(set(item) == {"path", "oid", "bytes"} for item in index["files"])
    assert not data.exists()
    answer = {"summary": "fixture", "limitations": [], "findings": []}
    with patch.object(repository_actions.codex, "review", return_value=Reply(json.dumps(answer), None, {"reported_model": cli.DEFAULT_MODEL})):
        first = run("--scope", "src")["coverage"]["submitted"]
    second = run("--scope", "src", "--plan")["selected"]
    assert len(first) == 32 and len(set(first) | set(second)) == 34


def test_persisted_rules_apply_to_inventory_plan_and_outbound(workspace):
    commit, run, _ = workspace
    commit({"src/a.py": "ok = 1", "src/private/b.py": "blocked = 1", "other/a.py": "other = 1"})
    policy = run("--set-policy", "--allow-path", "src", "--deny-path", "src/private", "--send-mode", "deny")
    assert policy["policy"]["configured"]
    assert run("--policy")["policy"] == policy["policy"]
    with patch.object(repository_actions.codex, "review", side_effect=AssertionError):
        index = run("--scope", "src", "--index")
        assert [item["path"] for item in index["files"]] == ["src/a.py"]
        assert index["skipped"]["policy"] == 1
        assert run("--scope", "src", "--plan")["selected"] == ["src/a.py"]
        assert run("--scope", "src", "--privacy")["allowed_to_send"] is False
        assert "política" in run("--scope", "src", ok=False).lower()
        assert "política" in run("--scope", "other", "--index", ok=False).lower()


def test_flagged_source_never_reaches_provider_or_report(workspace):
    commit, run, data = workspace
    marker = "-----BEGIN PRIVATE KEY-----"
    commit({"a.py": '# synthetic header only\nheader = "' + marker + '"\n'})
    with patch.object(repository_actions.codex, "review", side_effect=AssertionError):
        privacy = run("--scope", ".", "--privacy")
        assert privacy["flags"] == [{"path": "a.py", "line": 2, "rule": "private_key_header"}]
        assert not privacy["allowed_to_send"] and marker not in str(privacy)
        message = run("--scope", ".", ok=False)
    assert marker not in message and "privacidade" in message.lower()
    assert not (data / "review-ledger.sqlite3").exists()


def test_preview_binds_scope_commit_destination_and_prompt(workspace):
    commit, run, data = workspace
    source = "valor = 10\n"
    commit({"src/a.py": source, "outside.py": "other = 0\n"})
    options = ("--scope", "src", "--provider", "claude-code", "--model", "fixture", "--skill", "code-review")
    plan = run(*options, "--plan")
    preview = run(*options, "--privacy")
    assert preview["allowed_to_send"] and not data.exists()
    assert (plan["provider"], plan["skill"]) == ("claude-code-cli", "code-review")
    assert plan["planning"]["prompt_reserve_bytes"] == len(repository_actions.claude_code.audit_prompt(
        {"src/a.py": source}, skill="code-review").encode("utf-8"))
    approval = ("--expect-selection", preview["selection_id"])
    answer = {"summary": "Revisão sintética.", "limitations": [], "findings": []}
    with patch.object(repository_actions.codex, "review", side_effect=AssertionError), \
         patch.object(repository_actions.claude_code, "review", return_value=Reply(json.dumps(answer), {"input_tokens": 7}, {"reported_model": "fixture"})) as provider:
        for change in (("--scope", "."), ("--provider", "codex"), ("--model", "other"),
                       ("--skill", "evidence-review")):
            assert "prévia" in run(*options, *change, *approval, ok=False)
        assert "Codex" in run(*options, "--blue", ok=False)
        assert run(*options, "--compare=", ok=False)
        provider.assert_not_called()
        report = run(*options, *approval)
        provider.assert_called_once_with({"src/a.py": source}, "fixture", skill="code-review", authorized=True)
        assert report["selection_id"] == preview["selection_id"]
        assert report["provider_usage"] == {"input_tokens": 7}
        commit({"src/a.py": "valor = 11\n"})
        assert "prévia" in run(*options, *approval, ok=False)
        assert provider.call_count == 1


def test_both_providers_use_privacy_policy_and_evidence_verification(workspace):
    commit, run, data = workspace
    commit({"a.py": "x = 1\n"})
    options = ("--scope", ".", "--provider", "claude-code")
    invalid = {"summary": "Revisão sintética.", "limitations": [], "findings": [
        {"path": "a.py", "line": 1, "quote": "x = 2", "observation": "outro valor",
         "recommendation": "conferir o valor"}]}
    with patch.object(repository_actions.claude_code, "review", return_value=Reply(json.dumps(invalid), None, {"reported_model": cli.DEFAULT_MODELS["claude-code"]})) as provider:
        assert "citação" in run(*options, ok=False)
        failed, = recent_attempts(data)
        assert failed["state"] == "failed" and failed["audit_id"] is None
        commit({"a.py": '# -----BEGIN PRIVATE KEY-----\n'})
        assert "privacidade" in run(*options, ok=False)
        run("--set-policy", "--allow-path", ".", "--send-mode", "deny")
        assert "política" in run(*options, ok=False)
        assert provider.call_count == 1
        assert recent_attempts(data) == [failed]
