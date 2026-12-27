"""Local decisions and policies remain readable after renaming a protected project."""
import pytest

from anaconda_harness import encrypted_profile, ledger, moved_profile, policy, workflow
from anaconda_harness.experiment_data import fixture_repository

PASSWORD = "Exemplo local de duas lojas"
SOURCE = "src/lotes/total.py"
FILES = {SOURCE: "total = 5\n"}


def _save(profile, repo, commit, recommendation):
    return ledger.save(profile, {
        "repository": str(repo.resolve()), "commit": commit, "scope": "src", "model": "fixture",
        "findings": [{"path": SOURCE, "line": 1, "quote": "total = 5", "observation": "Conferir soma.",
                      "recommendation": recommendation}],
    })


def _stored(profile, root, rules, status):
    """The database connection has already opened the SQLCipher layer."""
    with ledger._store(profile).read_only() as conn:
        owner, allow, deny, send = conn.execute(
            "SELECT repository, allow_json, deny_json, allow_send FROM anaconda_scope_policy"
        ).fetchone()
        assert owner == policy.repository_key(str(root.resolve())) and send == int(rules.allow_send)
        assert rules.allow[0] not in allow and rules.deny[0] not in deny
        history = conn.execute("SELECT value FROM ledger_meta WHERE key=?", (moved_profile._MOVES,)).fetchone()[0]
        assert "loja-original" not in history and root.name not in history
        rows = conn.execute("SELECT finding_id, note FROM anaconda_finding_events ORDER BY sequence")
        for (finding_id, stored), event in zip(rows, status["history"], strict=True):
            assert finding_id == status["finding_id"] and event["note"] not in stored


def test_previous_policy_move_and_decision_are_protected_on_conversion_and_new_writes(tmp_path):
    original = tmp_path / "loja-original"
    commit = fixture_repository(original, FILES, "initial")
    profile = original / ".anaconda"
    previous = policy.set_policy(profile, original, ["src/lotes"], ["src/lotes/arquivo"], False)
    report = _save(profile, original, commit, "Comparar os dois totais.")
    finding = report["findings"][0]["finding_id"]
    first = workflow.transition(profile, finding, "UNDER_REVIEW", "Conferir os lotes antigos.", repository=original)
    branch = original.rename(tmp_path / "loja-intermediaria")
    profile = branch / ".anaconda"
    moved_profile.adopt(profile, moved_profile.origin(profile))
    encrypted_profile.protect(profile, PASSWORD)

    with encrypted_profile.unlock(profile, PASSWORD):
        _stored(profile, branch, previous, first)
        assert policy.policy_for(profile, branch) == previous
        assert workflow.status(profile, finding, repository=branch) == first

    final = branch.rename(tmp_path / "loja-final")
    profile = final / ".anaconda"
    with encrypted_profile.unlock(profile, PASSWORD):
        moved_profile.adopt(profile, moved_profile.origin(profile))
        assert policy.policy_for(profile, final) == previous
        updated = policy.set_policy(profile, final, ["src/lotes", "docs/lotes"], ["src/lotes/rascunho"], True)
        second = workflow.transition(profile, finding, "SUPPORTED", "Valores conferidos.", repository=final)
        assert second["history"][0] == first["history"][0]
        _stored(profile, final, updated, second)

    with encrypted_profile.unlock(profile, PASSWORD):
        key = policy.repository_key(str(final.resolve()))
        assert moved_profile.moves_of(profile) == {policy.repository_key(str(p.resolve())): key for p in (original, branch)}
        assert policy.policy_for(profile, final) == updated
        assert workflow.audit_decisions(profile, report) == {finding: second}
        assert workflow.status(profile, finding, repository=final) == second
        with pytest.raises(ValueError, match="outro repositório"):
            workflow.status(profile, finding, repository=original)


def test_reports_alone_identify_the_original_folder_and_the_latest_finding(tmp_path):
    original = tmp_path / "origem-dos-lotes"
    commit = fixture_repository(original, FILES, "initial")
    profile = original / ".anaconda"
    encrypted_profile.protect(profile, PASSWORD)
    with encrypted_profile.unlock(profile, PASSWORD):
        first = _save(profile, original, commit, "Conferir quantidade.")
        last = _save(profile, original, commit, "Conferir parcelas.")
    detail = last["findings"][0]
    finding = detail["finding_id"]
    assert first["findings"][0]["finding_id"] == finding and first["findings"][0] != detail

    final = original.rename(tmp_path / "destino")
    profile = final / ".anaconda"
    with encrypted_profile.unlock(profile, PASSWORD):
        origin = moved_profile.origin(profile)
        assert origin.base == str(original.resolve())
        moved_profile.adopt(profile, origin)
        short = finding.removeprefix("finding_")[:12]
        assert workflow.resolve_finding_id(profile, short, repository=final) == finding
        assert workflow.finding_detail(profile, finding) == detail
        assert ledger.load(profile, first["audit_id"]) == first
        with ledger._store(profile).read_only() as conn:
            report, item, identity = conn.execute(
                "SELECT report_json, finding_json, identity_json FROM anaconda_audits "
                "JOIN anaconda_audit_findings USING(audit_id) JOIN anaconda_findings USING(finding_id) "
                "WHERE audit_id=? AND finding_id=?", (last["audit_id"], finding)
            ).fetchone()
            assert original.name not in report and SOURCE not in item and SOURCE not in identity
