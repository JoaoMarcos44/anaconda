"""Check report payloads after opening only SQLCipher, and again via the normal profile session."""
from contextlib import closing, contextmanager, nullcontext
from hashlib import sha256
import json
import os
import sqlite3
from uuid import uuid4

import pytest
from sqlcipher3 import dbapi2 as driver

from anaconda_harness import claims, encrypted_profile, inspection, ledger


@contextmanager
def _database(profile, password):
    """Read through the native driver independently of the harness field decoder."""
    uri = (profile / "review-ledger.sqlite3").as_uri() + "?mode=ro"
    with closing((driver if password else sqlite3).connect(uri, uri=True)) as db:
        if password:
            db.set_key(password.encode())
        yield db


def _field(value, marker, password):
    if password:
        protected = value.startswith("ACF1:") and marker not in value
        assert protected
    else:
        assert marker in value and isinstance(json.loads(value), (list, dict))


def _report(repo):
    return {
        "repository": str(repo.resolve()), "commit": "a" * 40, "scope": "src", "model": "synthetic",
        "summary": "Total mensal da loja",
        "findings": [{"path": "src/total.py", "line": 1, "quote": "quantidade = 17",
                      "observation": "Quantidade por lote", "recommendation": "Conferir unidades"}],
    }


def _claim(path, profile, report, text):
    finding, = report["findings"]
    record = {"id": "receipt", "kind": "reviewer_note", "source": "local", "text": text,
              "relation": "supports", "finding_id": finding["finding_id"]}
    batch = {"audit_id": report["audit_id"], "commit": report["commit"], "records": [record]}
    path.write_text(json.dumps(batch), encoding="utf-8")
    graph = claims.claim_graph(profile, report["audit_id"], path)
    note, = [node for node in graph["nodes"] if node["id"] == "record:receipt"]
    assert note["text"] == text
    return graph


@pytest.mark.parametrize("mode", ["sqlite", "fresh", "migrate"])
def test_shared_finding_and_reused_record_key_keep_each_reports_own_evidence(tmp_path, mode):
    profile, repo = tmp_path / "Histórico #2", tmp_path / "loja"
    repo.mkdir()
    password = None if mode == "sqlite" else uuid4().hex
    batch = tmp_path / "notes.json"
    body = _report(repo)
    if mode == "fresh":
        encrypted_profile.protect(profile, password)
    with encrypted_profile.unlock(profile, password) if mode == "fresh" else nullcontext():
        first = ledger.save(profile, body)
        original = _claim(batch, profile, first, "Registro do primeiro lote")
    if mode == "migrate":
        encrypted_profile.protect(profile, password)

    body["commit"] = "b" * 40
    body["findings"][0]["recommendation"] = "Conferir a soma"
    with encrypted_profile.unlock(profile, password) if password else nullcontext():
        later = ledger.save(profile, body)
        second = _claim(batch, profile, later, "Registro do segundo lote")
        assert claims.claim_graph(profile, later["audit_id"], batch) == second
    batch.unlink()
    ids = first["audit_id"], later["audit_id"]
    fid = first["findings"][0]["finding_id"]
    assert ids[0] != ids[1] and later["findings"][0]["finding_id"] == fid
    with _database(profile, password) as db:
        audits = db.execute("SELECT audit_id, report_json FROM anaconda_audits ORDER BY rowid").fetchall()
        assert tuple(row[0] for row in audits) == ids
        for _, value in audits:
            _field(value, body["summary"], password)
        identity, = db.execute("SELECT finding_id, identity_json FROM anaconda_findings")
        assert identity[0] == fid
        _field(identity[1], "quantidade = 17", password)
        links = db.execute("SELECT audit_id, finding_id, finding_json FROM anaconda_audit_findings ORDER BY rowid")
        records = db.execute("SELECT audit_id, record_key, record_json FROM anaconda_claim_records ORDER BY rowid")
        for audit, link, record in zip(ids, links, records, strict=True):
            assert link[:2] == (audit, fid) and record[:2] == (audit, "receipt")
            _field(link[2], "Quantidade por lote", password)
            _field(record[2], "Registro do", password)

    with encrypted_profile.unlock(profile, password) if password else nullcontext():
        assert [row["audit_id"] for row in inspection.history(profile, repo)] == list(reversed(ids))
        for report, graph in ((first, original), (later, second)):
            assert ledger.load(profile, report["audit_id"]) == report
            assert claims.claim_graph(profile, report["audit_id"], expected_root=graph["graph_seal"]["root"]) == graph


@pytest.mark.parametrize("mode", ["sqlite", "fresh", "migrate"])
def test_open_and_finished_receipts_remain_searchable_by_id(tmp_path, mode):
    profile = tmp_path / "profile"
    password = None if mode == "sqlite" else uuid4().hex
    if mode == "fresh":
        encrypted_profile.protect(profile, password)
    with encrypted_profile.unlock(profile, password) if mode == "fresh" else nullcontext():
        with ledger.conversation_receipt(profile, provider="fixture", model="synthetic",
                                         commit=None, selection_id=None) as (chat, execution):
            started, = ledger.recent_attempts(profile, chat)
            assert started["state"] == "started"
            with _database(profile, password if mode == "fresh" else None) as db:
                receipt, = db.execute("SELECT receipt_id, data_json FROM anaconda_provider_receipts")
                assert receipt[0] == chat
                _field(receipt[1], chat, password if mode == "fresh" else None)
            execution.update(provider_calls=1, elapsed_ms=27)
        binding = dict(provider="fixture", model="synthetic", selection_id="b" * 64, commit="a" * 40,
                       started_at="2025-01-02T00:00:00Z")
        with ledger.audit_attempt(profile, **binding) as completed:
            report = ledger.save(profile, {**_report(tmp_path), **binding, "finished_at": "2025-01-02T00:01:00Z"},
                                 attempt_id=completed)
        with pytest.raises(KeyboardInterrupt), ledger.audit_attempt(profile, **binding, execution={}) as interrupted:
            raise KeyboardInterrupt
        expected = ledger.recent_attempts(profile)
    if mode == "migrate":
        encrypted_profile.protect(profile, password)
    with _database(profile, password) as db:
        receipts = db.execute("SELECT receipt_id, audit_attempt_id, data_json FROM anaconda_provider_receipts")
        links = {}
        for key, audit, payload in receipts:
            links[key] = audit
            _field(payload, "receipt_seal", password)
        assert links == {chat: None, completed: completed, interrupted: interrupted}

    with encrypted_profile.unlock(profile, password) if password else nullcontext():
        assert ledger.recent_attempts(profile) == expected
        rows = {row["attempt_id"]: row for row in expected}
        assert set(rows) == {chat, completed, interrupted}
        assert rows[chat]["state"] == "completed" and rows[chat]["provider_execution"]["elapsed_ms"] == 27
        assert rows[completed]["state"] == "completed" and rows[completed]["audit_id"] == report["audit_id"]
        assert rows[interrupted]["state"] == "interrupted" and rows[interrupted]["audit_id"] is None
        for key, row in rows.items():
            assert ledger.recent_attempts(profile, key) == [row] and row["receipt_seal"]["root"]


@pytest.mark.parametrize("ambiguous", [False, True])
def test_converted_legacy_id_is_reused_only_for_a_consistent_observation(tmp_path, ambiguous):
    profile, password = tmp_path / "legacy", uuid4().hex
    body = _report(tmp_path)
    ledger.save(profile, {**body, "findings": []})
    finding, = body["findings"]
    identity = json.dumps([os.path.normcase(body["repository"]), finding["path"], finding["line"], finding["quote"]],
                          ensure_ascii=False, separators=(",", ":"))
    fid = "finding_" + sha256(identity.encode()).hexdigest()
    metadata = {k: v for k, v in body.items() if k != "findings"}
    with closing(sqlite3.connect(profile / "review-ledger.sqlite3")) as db, db:
        db.execute("INSERT INTO anaconda_findings VALUES (?, ?)", (fid, identity))
        for audit in ("early", "recent"):
            row = {**finding, "finding_id": fid}
            if ambiguous and audit == "recent":
                row["observation"] = "Estimativa por semana"
            db.execute("INSERT INTO anaconda_audits VALUES (?, ?)", (audit, json.dumps(metadata)))
            db.execute("INSERT INTO anaconda_audit_findings VALUES (?, ?, ?, ?)", (audit, fid, 0, json.dumps(row)))
    encrypted_profile.protect(profile, password)
    with _database(profile, password) as db:
        identity, = db.execute("SELECT identity_json FROM anaconda_findings WHERE finding_id=?", (fid,))
        _field(identity[0], finding["quote"], password)
        rows = db.execute("SELECT finding_json FROM anaconda_audit_findings WHERE finding_id=?", (fid,)).fetchall()
        assert len(rows) == 2
        for value, in rows:
            _field(value, finding["quote"], password)
    with encrypted_profile.unlock(profile, password):
        saved = ledger.save(profile, body)
        assert (saved["findings"][0]["finding_id"] != fid) == ambiguous
        assert ledger.load(profile, "early")["findings"] == [{**finding, "finding_id": fid}]
        assert ledger.load(profile, saved["audit_id"]) == saved
