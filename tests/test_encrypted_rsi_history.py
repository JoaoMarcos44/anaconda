"""The RSI journal retains its exact entries when a profile moves from JSONL to SQLCipher."""
from contextlib import closing, nullcontext
from hashlib import sha256
import json
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlcipher3 import dbapi2 as driver

from anaconda_harness import cli, encrypted_profile, ledger, profile_cli, rsi
from tests.field_oracle import data_key, read_field


@pytest.fixture
def profile(tmp_path):
    return tmp_path / "Diário de São João #2"


@pytest.fixture
def password():
    return "Simulação d'été " + uuid4().hex


def _stored_lines(profile, password):
    """Open the same profile independently from the harness and check physical sequence keys."""
    database = profile / "review-ledger.sqlite3"
    with closing(driver.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
        db.set_key(password.encode("utf-8"))
        _, key = data_key(db, password)
        rows = db.execute("SELECT seq, line FROM anaconda_encrypted_journal ORDER BY seq").fetchall()
    assert [seq for seq, _ in rows] == list(range(len(rows)))
    assert all(line.startswith("ACF1:") and '"dados"' not in line for _, line in rows)
    return [read_field(key, line, "anaconda_encrypted_journal.line", (seq,)) for seq, line in rows]


def _read_chain(path, digests):
    assert rsi.verify_journal(path) == len(digests)
    with rsi.journal_stream(path) as stream:
        lines = list(stream)
    assert len(lines) == len(digests)
    previous = "0" * 64
    for seq, (line, expected) in enumerate(zip(lines, digests, strict=True)):
        entry = json.loads(line)
        assert entry["seq"] == seq and entry["anterior"] == previous
        assert entry.pop("hash") == expected
        body = json.dumps(entry, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        assert sha256(body.encode("utf-8")).hexdigest() == expected
        previous = expected
    return lines


@pytest.mark.parametrize(("separator", "last", "with_ledger"), [
    ("\n", "", True), ("\r\n", "\r\n", False), ("\r\n", "", True), ("\r\n", "\r", False),
], ids=["missing-final-lf", "crlf-journal-only", "crlf-missing-final-lf", "final-cr-only"])
def test_migrate_complete_entries_then_append_after_reopen(profile, password, separator, last, with_ledger):
    path = rsi.journal_path(profile)
    if with_ledger:
        patch_id = ledger.record_patch(profile, commit_base="a" * 40, request_sha256="b" * 64)
        proposal = ledger.patch_record(profile, patch_id)
    digests = [
        rsi.record(profile, "inicio", {"orcamento": {"max_ciclos": 1}}),
        rsi.record(profile, "base", {"nome": "Média de março ☕"}),
        rsi.record(profile, "ciclo", {"estado": "VALIDADO", "motivos": ["a\u2028b", "c\u2029d", "e\x85f"]}),
    ]
    # Preserve non-ASCII JSON as well as the physical line endings of an older writer.
    original = _read_chain(path, digests)
    lines = [json.dumps(json.loads(line), ensure_ascii=False, separators=(",", ":")) + separator for line in original]
    lines[-1] = lines[-1].removesuffix(separator) + last
    path.write_bytes("".join(lines).encode("utf-8"))
    assert _read_chain(path, digests) == lines
    if not with_ledger:
        assert not (profile / "review-ledger.sqlite3").exists()

    encrypted_profile.protect(profile, password)
    assert encrypted_profile.protected(profile) and not path.exists()
    assert _stored_lines(profile, password) == lines
    with encrypted_profile.unlock(profile, password):
        assert _read_chain(path, digests) == lines
        if with_ledger:
            assert ledger.patch_record(profile, patch_id) == proposal
    with encrypted_profile.unlock(profile, password):
        digests.append(rsi.record(profile, "fim", {"parada": "max_ciclos"}))
        current = _read_chain(path, digests)
        if not last.endswith("\n"):
            lines[-1] += "\n"
        assert current[:-1] == lines
        assert json.loads(current[-1])["dados"] == {"parada": "max_ciclos"}
    assert not path.exists() and _stored_lines(profile, password) == current
    with encrypted_profile.unlock(profile, password):
        assert _read_chain(path, digests) == current
    assert not path.exists()


def test_empty_protected_profile_starts_and_resumes_in_the_database(profile, password):
    encrypted_profile.protect(profile, password)
    path = rsi.journal_path(profile)
    with encrypted_profile.unlock(profile, password):
        assert rsi.verify_journal(path) == 0
        first = rsi.record(profile, "inicio", {"nota": "Índice inicial"})
        initial = _read_chain(path, [first])
    assert not path.exists() and _stored_lines(profile, password) == initial
    with encrypted_profile.unlock(profile, password):
        second = rsi.record(profile, "fim", {"parada": "prazo"})
        final = _read_chain(path, [first, second])
    assert final[:1] == initial and _stored_lines(profile, password) == final
    assert not path.exists()


@pytest.mark.parametrize("language", ["pt", "en"])
@pytest.mark.parametrize("protect", [False, True], ids=["jsonl", "sqlcipher"])
def test_status_reports_the_full_count_last_digest_and_ten_recent_entries(
    profile, password, capsys, monkeypatch, language, protect,
):
    prompts = []

    def type_password(prompt):
        prompts.append(prompt)
        return password

    monkeypatch.setenv("ANACONDA_LANG", language)
    monkeypatch.setattr(profile_cli, "_password", type_password)
    path = rsi.journal_path(profile)
    args = ["rsi", "status", "--format", "json", "--ledger-dir", str(profile)]
    summaries = []
    for number in range(11):
        state = "VALIDADO" if number % 2 else "REJEITADO"
        patch_id = f"patch_{number:032x}"
        digest = rsi.record(profile, "ciclo", {"patch_id": patch_id, "estado": state, "nota": "Somente no diário."})
        summaries.append({"seq": number, "tipo": "ciclo", "patch_id": patch_id, "detalhe": state})
    if protect:
        encrypted_profile.protect(profile, password)
    for attempt in (1, 2):
        if attempt == 2:
            with encrypted_profile.unlock(profile, password) if protect else nullcontext():
                digest = rsi.record(profile, "fim", {"parada": "max_ciclos"})
            summaries.append({"seq": 11, "tipo": "fim", "patch_id": "", "detalhe": "max_ciclos"})
        storage = profile / "review-ledger.sqlite3" if protect else path
        before = storage.read_bytes()
        assert cli.main(args) == 0
        out, err = capsys.readouterr()
        assert not err and json.loads(out) == {
            "status": "verified", "total": len(summaries), "last_sha256": digest, "recent": summaries[-10:],
        }
        assert len(prompts) == (attempt if protect else 0)
        assert storage.read_bytes() == before and path.exists() == (not protect)


def test_selected_run_and_checkpoint_survive_profile_conversion(profile, password, capsys, monkeypatch):
    rsi.record(profile, "inicio", {"orcamento": rsi.Budget(3, 500, 1, 60).to_record()})
    rsi.record(profile, "ciclo", {"estado": "REJEITADO", "tokens": 15, "motivos": ["hidden"]})
    checkpoint = rsi.record(profile, "fim", {"parada": "prazo", "ciclos": 1, "tokens": 15, "custo_usd": 0.01})
    rsi.record(profile, "inicio", {})
    tip = rsi.record(profile, "base", {"commit": "b" * 40, "suite": ["hidden"]})
    path = rsi.journal_path(profile)
    args = ["rsi", "status", "--ledger-dir", str(profile), "--format", "json", "--run", "0",
            "--checkpoint", f"2:{checkpoint}", "--limit", "1"]
    prompt = Mock(return_value=password)
    monkeypatch.setattr(profile_cli, "_password", prompt)
    assert cli.main(args) == 0
    expected = json.loads(capsys.readouterr().out)
    assert expected["run"]["state"] == "finished" and expected["run"]["tokens"] == 15
    assert expected["last_sha256"] == tip and expected["checkpoint"]["sha256"] == checkpoint
    prompt.assert_not_called()

    encrypted_profile.protect(profile, password)
    storage = profile / "review-ledger.sqlite3"
    before = storage.read_bytes()
    opened = Mock(wraps=rsi.journal_stream)
    monkeypatch.setattr(rsi, "journal_stream", opened)
    assert cli.main(args) == 0
    out, err = capsys.readouterr()
    assert not err and "hidden" not in out and json.loads(out) == expected
    prompt.assert_called_once()
    opened.assert_called_once()
    assert storage.read_bytes() == before and not path.exists()


def test_run_index_and_measurement_comparison_survive_profile_conversion(profile, password, capsys, monkeypatch):
    from tests.test_rsi_compare_cli import BASE, add_run

    saved = add_run(profile, "a", BASE)
    add_run(profile, "b", {**BASE, "bytes": 750})
    args = ["rsi", "status", "--ledger-dir", str(profile), "--format", "json", "--checkpoint", f"3:{saved}"]
    prompt = Mock(return_value=password)
    monkeypatch.setattr(profile_cli, "_password", prompt)

    def inspect():
        reports = []
        for view in [["--runs", "--limit", "1"], ["--runs", "--before", "4"], ["--compare", "2", "4"]]:
            assert cli.main([*args, *view]) == 0
            out, err = capsys.readouterr()
            assert not err and "private" not in out
            reports.append(json.loads(out))
        return reports

    expected = inspect()
    assert expected[0]["next_before"] == 4 and expected[1]["runs"][0]["start_seq"] == 0
    assert expected[2]["comparison"]["delta"]["bytes"] == 110
    prompt.assert_not_called()
    encrypted_profile.protect(profile, password)
    storage = profile / "review-ledger.sqlite3"
    before = storage.read_bytes()
    assert inspect() == expected and prompt.call_count == 3
    assert storage.read_bytes() == before and not rsi.journal_path(profile).exists()


def test_paired_counts_and_guard_survive_profile_conversion(profile, password, capsys, monkeypatch):
    from tests.test_rsi_pairing import BASE, CANDIDATE, CHANGES

    rsi.record(profile, "inicio", {"preservar_completos": True})
    rsi.record(profile, "base", {"metricas": BASE})
    rsi.record(profile, "ciclo", {
        "estado": "REJEITADO", "metricas_base": BASE, "metricas_candidato": CANDIDATE,
        "mudancas_casos": CHANGES, "motivos": ["private reason"],
    })
    rsi.record(profile, "fim", {"ciclos": 1, "parada": "max_ciclos"})
    args = ["rsi", "status", "--ledger-dir", str(profile), "--format", "json", "--run", "latest"]
    prompt = Mock(return_value=password)
    monkeypatch.setattr(profile_cli, "_password", prompt)

    def inspect():
        assert cli.main(args) == 0
        out, err = capsys.readouterr()
        assert not err and "private reason" not in out
        return json.loads(out)

    expected = inspect()
    assert expected["run"]["preserve_complete"] is True
    assert expected["run"]["recent"][0]["case_changes"] == CHANGES
    prompt.assert_not_called()
    encrypted_profile.protect(profile, password)
    storage = profile / "review-ledger.sqlite3"
    before = storage.read_bytes()
    assert inspect() == expected
    prompt.assert_called_once()
    assert storage.read_bytes() == before and not rsi.journal_path(profile).exists()
