"""An adopted profile must keep the case, the saved position and the original charges together."""
import os
import shutil

import pytest
from review_ledger.models import LedgerError

from anaconda_harness import investigations, ledger, moved_profile, policy, session_state
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.terminal import Session


FILES = {"src/parcelas.py": "".join(f"parcela_{n} = {n}\n" for n in range(1, 126)),
         "outro/base.py": "externo = 1\n"}
OBJECTIVE = "Conferir as próximas parcelas."
NEXT_ACTION = "Verificar o fechamento do mês."


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / "loja"
    fixture_repository(root, FILES, "Loja")
    profile = root / ".anaconda"
    case = investigations.create(profile, root / "src", "src", authorized=True, hypothesis="Há arredondamento.",
                                 contract="Somar valores exatos.", budgets={"total_tokens": 100, "provider_calls": 2})
    investigations.update(profile, root, case["id"], {
        "type": "pause", "stop_reason": "Intervalo", "next_action": NEXT_ACTION,
    }, request_id="pause")
    writer = Session(repo=root / "src", scope="src", data_dir=profile, budget=5700)
    writer.execute(f"/caso {case['id']}")
    writer.execute("/ler src/parcelas.py")
    writer.execute("/checkpoint objetivo " + OBJECTIVE)
    monkeypatch.setattr(Session, "ask", lambda *a, **kw: pytest.fail("unexpected conversation"))
    monkeypatch.setattr(Session, "audit", lambda *a, **kw: pytest.fail("unexpected audit"))
    return root, profile, case


def move_and_adopt(root, new):
    root.rename(new)
    profile = new / ".anaconda"
    before = ledger._store(profile).path.read_bytes()
    with pytest.raises(LedgerError) as caught:
        session_state.resume(profile, new)
    assert caught.value.code == "profile_mismatch"
    assert ledger._store(profile).path.read_bytes() == before
    origin = moved_profile.origin(profile)
    assert origin is not None
    moved_profile.adopt(profile, origin)
    return new, profile


def report(root, profile, case, *, provider="codex-exec", usage=None, **extra):
    return ledger.save(profile, {
        "repository": str(root.resolve()), "scope": "src", "commit": case["commit"], "model": "fixture",
        "provider": provider, "policy": case["policy"], "method": "static_inspection", "findings": [],
        "investigation_id": case["id"], "coverage": {"source_bytes": 9}, "provider_execution": {"provider_calls": 1},
        "provider_usage": usage, **extra,
    })


def test_checkpoint_and_pending_receipts_follow_two_accepted_moves(project, tmp_path, capsys):
    root, profile, case = project
    iid = case["id"]
    first = report(root, profile, case, usage={"input_tokens": 9, "output_tokens": 3, "cached_input_tokens": 7})
    original = investigations.get(profile, iid)
    assert original["unlinked_audits"] == [first["audit_id"]]
    assert original["budget_status"]["total_tokens"]["remaining"] == 88
    root, profile = move_and_adopt(root, tmp_path / "segunda loja")
    middle = investigations.get(profile, iid)
    assert middle["repository"] == os.path.normcase(str(root.resolve()))
    assert middle["budget_status"] == original["budget_status"]
    second = report(root, profile, case, provider="claude-code-cli",
                    usage={"input_tokens": 2, "output_tokens": 5, "cached_input_tokens": 3,
                           "cache_creation_input_tokens": 20})
    root, profile = move_and_adopt(root, tmp_path / "terceira loja")
    saved = ledger._store(profile).path.read_bytes()
    session = Session(repo=root / "src", data_dir=profile)
    capsys.readouterr()
    session.execute("/retomar")
    shown = capsys.readouterr().out
    assert OBJECTIVE in shown and NEXT_ACTION in shown and "linha 61" in shown and "parcela_" not in shown
    assert (session.investigation_id, session.scope, session.budget) == (iid, "src", 5700)
    assert [row["id"] for row in investigations.list_for_repo(profile, root / "src")] == [iid]
    assert investigations.list_for_repo(profile, root / "outro") == []
    before = investigations.resume(profile, root, iid)
    assert before["status"] == "paused" and before["revisions"] == original["revisions"]
    assert before["unlinked_audits"] == [first["audit_id"], second["audit_id"]]
    assert before["budget_status"]["total_tokens"] == {
        "limit": 100, "known": 42, "unknown_receipts": 0, "remaining": 58,
    }
    assert before["budget_status"]["provider_calls"] == {
        "limit": 2, "known": 2, "unknown_receipts": 0, "remaining": 0,
    }
    assert ledger._store(profile).path.read_bytes() == saved
    session.execute("/mais")
    page = capsys.readouterr().out
    assert "parcela_61 = 61" in page and "parcela_60 = 60" not in page and "parcela_121" not in page
    session.execute("/caso-retomar")
    session.execute("/caso-retomar")
    active = investigations.audit_context(profile, root / "src", iid)
    assert active["budget_status"] == before["budget_status"]
    after = investigations.get(profile, iid)
    assert [row["audit_id"] for row in after["audits"]] == before["unlinked_audits"]
    assert after["unlinked_audits"] == [] and after["status"] == "active"
    assert [row["event"]["type"] for row in after["revisions"]] == [
        "create", "pause", "link_audit", "link_audit", "resume",
    ]
    for sealed in (first, second):
        assert ledger.load(profile, sealed["audit_id"]) == sealed
    session.execute("/checkpoint")
    restored = session_state.resume(profile, root)
    assert restored["objective"] == OBJECTIVE and restored["page"]["next_line"] == 121


def test_adopted_copy_distinguishes_the_original_and_other_baselines(project, tmp_path):
    root, profile, case = project
    iid = case["id"]
    pending = report(root, profile, case)
    destination = tmp_path / "cópia"
    shutil.copytree(root, destination)
    copied = destination / ".anaconda"
    moved_profile.adopt(copied, moved_profile.origin(copied))
    other = tmp_path / "outra"
    assert fixture_repository(other, FILES, "Loja") == case["commit"]
    unrelated = [
        report(other, copied, case), report(destination, copied, case, scope="outro"),
        report(destination, copied, case, commit="b" * 40),
        report(destination, copied, case, policy={}),
        report(destination, copied, case, coverage={"scanned": ["outro/base.py"]}),
    ]
    for outside in (other, root):
        assert investigations.list_for_repo(copied, outside) == []
        with pytest.raises(ValueError, match="repository differs"):
            investigations.resume(copied, outside, iid)
    # The original still exists. Creating there with the adopted profile must not move a new case to the copy.
    db = ledger._store(copied).path
    before = db.read_bytes()
    with pytest.raises(ValueError, match="repository differs"):
        investigations.create(copied, root, "src", authorized=True, hypothesis="Arquivo original.", contract="Somar.")
    assert db.read_bytes() == before
    with pytest.raises(ValueError, match="authoriz"):
        investigations.resume(copied, destination / "outro", iid)
    saved = investigations.resume(copied, destination, iid)
    assert saved["unlinked_audits"] == [pending["audit_id"]]
    assert saved["budget_status"]["total_tokens"] == {
        "limit": 100, "known": 0, "unknown_receipts": 1, "remaining": None,
    }
    for item in unrelated:
        with pytest.raises(ValueError):
            investigations.link_audit(copied, destination, iid, item["audit_id"], request_id=item["audit_id"])
    assert investigations.resume(copied, destination, iid) == saved
    investigations.link_audit(copied, destination, iid, pending["audit_id"], request_id="recover")
    assert investigations.get(copied, iid)["budget_status"] == saved["budget_status"]
    assert investigations.resume(profile, root, iid)["unlinked_audits"] == [pending["audit_id"]]


def test_after_adoption_a_policy_change_still_hides_the_goal_and_the_page(project, tmp_path, capsys):
    root, _, case = project
    root, profile = move_and_adopt(root, tmp_path / "nova")
    policy.set_policy(profile, root, ["src"], ["src/parcelas.py"], False)
    current = Session(repo=root, data_dir=profile)
    capsys.readouterr()
    current.execute("/resume")
    assert current.investigation_id == case["id"] and current.page is None
    current.execute("/more")
    shown = capsys.readouterr().out
    assert "política" in shown and "Nenhuma página seguinte" in shown
    assert all(text not in shown for text in (OBJECTIVE, NEXT_ACTION, "parcela_61"))
    before = investigations.get(profile, case["id"])
    with pytest.raises(ValueError, match="desatualizado"):
        current.execute("/caso-retomar")
    assert investigations.get(profile, case["id"]) == before


def test_recover_a_paid_attempt_once_after_moving_with_a_pending_report(project, tmp_path):
    root, profile, case = project
    iid = case["id"]
    investigations.update(profile, root, iid, {"type": "resume"}, request_id="active")
    stamp = "2026-01-01T00:00:00+00:00"
    execution = {"requested_model": "fixture", "prompt_bytes": 31, "elapsed_ms": 7, "provider_calls": 1}
    with ledger.audit_attempt(profile, selection_id="selection", commit=case["commit"], provider="codex-exec",
                              model="fixture", started_at=stamp, execution=execution) as attempt:
        investigations.register_attempt(profile, root, iid, attempt, request_id=attempt)
        saved = ledger.save(profile, {
            "repository": str(root.resolve()), "scope": "src", "commit": case["commit"], "model": "fixture",
            "provider": "codex-exec", "policy": case["policy"], "method": "static_inspection", "findings": [],
            "investigation_id": iid, "coverage": {"source_bytes": 17}, "provider_execution": execution,
            "selection_id": "selection", "started_at": stamp, "finished_at": stamp,
            "provider_usage": {"input_tokens": 15, "cached_input_tokens": 12, "output_tokens": 8},
        }, attempt_id=attempt)
    expected = investigations.get(profile, iid)["budget_status"]
    root, profile = move_and_adopt(root, tmp_path / "loja nova")
    current = Session(repo=root / "src", data_dir=profile)
    current.execute("/resume")
    assert investigations.get(profile, iid)["unlinked_audits"] == [saved["audit_id"]]
    current.execute("/case-resume")
    current.execute("/case-resume")
    recovered = investigations.resume(profile, root, iid)
    assert recovered["budget_status"] == expected and recovered["unlinked_audits"] == []
    assert recovered["attempts"][0]["audit_id"] == saved["audit_id"]
    for name, known in (("attempts", 1), ("provider_calls", 1), ("total_tokens", 23), ("prompt_bytes", 31)):
        assert recovered["budget_status"][name]["known"] == known
        assert recovered["budget_status"][name]["unknown_receipts"] == 0


def test_a_private_intermediate_folder_is_never_written_and_a_public_move_keeps_the_case(project, tmp_path, capsys):
    from uuid import uuid4
    from anaconda_harness.prompt_privacy import SensitivePrompt

    root, profile, case = project
    marker = uuid4().hex
    hidden = root.rename(tmp_path / ("senha=" + marker))
    profile = hidden / ".anaconda"
    moved_profile.adopt(profile, moved_profile.origin(profile))
    db = ledger._store(profile).path
    before = db.read_bytes()
    capsys.readouterr()
    for operation in (
        lambda: Session(repo=hidden, data_dir=profile).execute("/retomar"),
        lambda: investigations.get(profile, case["id"]),
        lambda: investigations.update(profile, hidden, case["id"], {"type": "resume"}, request_id="resume"),
    ):
        with pytest.raises(SensitivePrompt) as caught:
            operation()
        assert marker not in repr(caught.value)
    assert db.read_bytes() == before
    output = capsys.readouterr()
    assert marker not in output.out + output.err
    for path in profile.rglob("*"):
        if path.is_file():
            assert marker.encode() not in path.read_bytes()
    root, profile = move_and_adopt(hidden, tmp_path / "loja final")
    restored = session_state.resume(profile, root / "src")
    assert restored["objective"] == OBJECTIVE and restored["investigation_status"] == "paused"
    assert restored["page"]["path"] == "src/parcelas.py"
