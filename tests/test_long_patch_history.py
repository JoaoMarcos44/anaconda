"""A page of recent activity is not the full history of a project."""
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID

import pytest

from anaconda_harness import asked_actions, finding_patches, implementation, ledger, ledger_patches, patch_ui, stray_input
from anaconda_harness.experiment_data import fixture_repository


FINDING = "finding_" + "6" * 32
FIRST = "patch_" + "1" * 32
REPAIR = "patch_" + "2" * 32
AMBIGUOUS = "aabbccdd"


@pytest.fixture(scope="module")
def project(tmp_path_factory):
    root = tmp_path_factory.mktemp("patches")
    profile, repo = root / "profile", root / "repo"
    head = fixture_repository(repo, {"sample.py": "x = 1\n"}, "first")

    def new(digits, commit=head):
        with patch.object(ledger_patches, "uuid4", return_value=UUID(hex=digits)):
            return ledger.record_patch(profile, commit_base=commit, request_sha256="b" * 64)

    first = new(FIRST[6:])
    ledger.transition_patch(profile, first, "VALIDADO", outcomes={"achados": [FINDING]})
    repair = new(REPAIR[6:])
    ledger.transition_patch(profile, repair, "VALIDADO", outcomes={"corrige": first})
    older = new(AMBIGUOUS + "0" * 24)
    # Seal all filler rows in one transaction instead of syncing a thousand times.
    template = ledger.patch_record(profile, older)
    store = ledger_patches._store(profile)
    with store.connect() as conn, store.transaction(conn):
        for number in range(1000):
            ledger_patches._save_patch(conn, {**template, "id": f"patch_f{number:031x}"}, new=True)
    new(AMBIGUOUS + "1" * 24)
    other = new("3" * 32, "0" * 40)
    ledger.transition_patch(profile, other, "VALIDADO")
    return SimpleNamespace(repo=repo, data_dir=profile, head=head)


def test_short_id_remains_usable_beyond_the_last_thousand(project):
    assert len(ledger.patches(project.data_dir)) == 100
    assert implementation.resolve_id(project.data_dir, "11111111") == FIRST
    assert "/patches 11111111" in stray_input._patch(project, "11111111").text


def test_short_id_collision_across_pages_requires_the_full_id(project):
    with pytest.raises(ValueError, match="ambíguo"):
        implementation.resolve_id(project.data_dir, AMBIGUOUS)
    full = "patch_" + AMBIGUOUS + "0" * 24
    assert implementation.resolve_id(project.data_dir, full) == full
    assert "ambíguo" in stray_input._patch(project, AMBIGUOUS).text
    assert f"/patches {full}" in stray_input._patch(project, full[6:]).text


def test_discard_hint_can_be_used_even_with_a_collision(tmp_path, project):
    other = SimpleNamespace(repo=project.repo, data_dir=tmp_path)
    for digit in "01":
        with patch.object(ledger_patches, "uuid4", return_value=UUID(hex=AMBIGUOUS + digit * 24)):
            pid = ledger.record_patch(tmp_path, commit_base=project.head, request_sha256="b" * 64)
        ledger.transition_patch(tmp_path, pid, "VALIDADO")
    with pytest.raises(ValueError, match=f"Use /discard {pid} "):
        patch_ui._pending_patch(other, "/descartar")
    assert [r["estado"] for r in ledger.patches(tmp_path)] == ["VALIDADO", "VALIDADO"]


def test_pending_shortcuts_select_the_latest_valid_patch_on_this_commit(project):
    assert patch_ui._pending_patch(project, "/testar") == REPAIR
    assert asked_actions._patch(project, "VALIDADO")["id"] == REPAIR
    with pytest.raises(ValueError, match="22222222"):
        patch_ui._pending_patch(project, "/descartar")
    assert ledger.patch_record(project.data_dir, REPAIR)["estado"] == "VALIDADO"


def test_repair_stays_linked_to_its_finding_after_unrelated_activity(project):
    assert [p["id"] for p in finding_patches._of(project.data_dir, FINDING)] == [REPAIR, FIRST]
    note, = finding_patches.earlier(project.data_dir, [FINDING], project.head)
    assert "22222222" in note.text


def test_filtered_lookups_still_verify_the_returned_record(tmp_path):
    pid = ledger.record_patch(tmp_path, commit_base="a" * 40, request_sha256="b" * 64)
    ledger.transition_patch(tmp_path, pid, "VALIDADO", outcomes={"achados": [FINDING]})
    store = ledger_patches._store(tmp_path)
    with store.connect() as conn, store.transaction(conn):
        conn.execute("UPDATE anaconda_patches SET motivo='changed' WHERE id=?", (pid,))
    with pytest.raises(ValueError, match="integridade"):
        implementation.resolve_id(tmp_path, implementation.short_id(pid))
    with pytest.raises(ValueError, match="integridade"):
        ledger_patches.latest_patch(tmp_path, "VALIDADO")
    with pytest.raises(ValueError, match="integridade"):
        list(ledger_patches.finding_links(tmp_path))
    assert finding_patches._of(tmp_path, FINDING) == []


@pytest.mark.parametrize("loss", ["blank", "earlier", "invalid"])
def test_application_timestamps_are_verified_before_selecting_the_last_patch(tmp_path, monkeypatch, loss):
    import json

    head = "a" * 40

    def new(base):
        pid = ledger.record_patch(tmp_path, commit_base=base, request_sha256="b" * 64)
        ledger.transition_patch(tmp_path, pid, "VALIDADO")
        return pid

    latest = new(head)
    previous = new(head)
    other = new("c" * 40)
    stamps = iter(f"2026-02-03T12:0{minute}:00+00:00" for minute in range(3))
    monkeypatch.setattr(ledger_patches, "_now", lambda: next(stamps))
    for pid in (previous, latest, other):
        ledger.transition_patch(tmp_path, pid, "APLICADO")
    assert ledger_patches.latest_patch(tmp_path, "APLICADO", head)["id"] == latest
    assert ledger_patches.latest_patch(tmp_path, "APLICADO")["id"] == other

    transitions = ledger.patch_record(tmp_path, latest)["transicoes"]
    transitions[-1]["em"] = "2025-02-03T11:00:00+00:00"
    corrupted = {"earlier": json.dumps(transitions), "blank": "[]", "invalid": "["}[loss]
    store = ledger_patches._store(tmp_path)
    with store.connect() as conn, store.transaction(conn):
        conn.execute("UPDATE anaconda_patches SET transicoes=? WHERE id=?", (corrupted, latest))

    assert ledger_patches.latest_patch(tmp_path, "APLICADO", "c" * 40)["id"] == other
    with pytest.raises(ValueError, match="integridade"):
        ledger_patches.latest_patch(tmp_path, "APLICADO", head)
