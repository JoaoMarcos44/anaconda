"""Offline exports use only synthetic records and never invoke a provider."""
from contextlib import contextmanager
import errno
import io
import json
import os
from pathlib import Path
import socket
import stat
import subprocess
from types import SimpleNamespace
from uuid import uuid4

import pytest

from anaconda_harness import bounded_io, claims, cli, experiment, inspection, ledger, workflow


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("export must not start a process or open a connection")

    monkeypatch.setattr(subprocess, "Popen", unexpected)
    monkeypatch.setattr(socket, "socket", unexpected)


@pytest.fixture
def marker():
    return "Offline" + uuid4().hex[:18]


@pytest.fixture
def audit(tmp_path):
    profile = tmp_path / "history"
    report = ledger.save(profile, {
        "repository": str(tmp_path / "repo"), "commit": "a" * 40, "scope": "src", "model": "fixture",
        "summary": "Relatório sintético",
        "findings": [{"path": "src/test.py", "line": 1, "quote": "return total",
                      "observation": "Total calculado.", "recommendation": "Conferir o arredondamento."}],
    })
    return profile, report


def _record(report):
    return {"id": "public", "finding_id": report["findings"][0]["finding_id"], "kind": "reviewer_note",
            "relation": "supports", "source": "revisor", "text": "Revisão local",
            "receipt": {"status": "inconclusive", "reason": "Conferir o contrato",
                        "artifacts": [{"reference": "docs/tabela.txt", "sha256": "c" * 64}]}}


def _import(tmp_path, profile, report, *records):
    batch = tmp_path / "receipts.json"
    batch.write_text(json.dumps({"audit_id": report["audit_id"], "commit": report["commit"], "records": records}),
                     encoding="utf-8")
    return claims.claim_graph(profile, report["audit_id"], batch)


@pytest.mark.parametrize("field", ["text", "source", "reason", "reference", "id"])
def test_private_import_does_not_persist_any_record(tmp_path, audit, marker, field):
    profile, report = audit
    store = ledger._store(profile)
    entry = _record(report)
    entry["id"] = "other"
    if field == "reference":
        entry["receipt"]["artifacts"][0]["reference"] = "docs/token%3D" + marker
    elif field == "reason":
        entry["receipt"]["reason"] = marker + "@example.invalid"
    else:
        entry[field] = marker + "@example.invalid"
    before = store.path.read_bytes()
    with pytest.raises(ValueError) as failure:
        _import(tmp_path, profile, report, _record(report), entry)
    assert marker not in str(failure.value)
    assert store.path.read_bytes() == before
    graph = claims.claim_graph(profile, report["audit_id"])
    assert not any(node["id"].startswith("record:") for node in graph["nodes"])


@pytest.mark.parametrize("field", ["note", "timestamp", "text", "receipt", "record_key"])
def test_reread_old_evidence_before_markdown_or_json(tmp_path, audit, marker, field, capsys):
    profile, report = audit
    audit_id, fid = report["audit_id"], report["findings"][0]["finding_id"]
    original = _record(report)
    _import(tmp_path, profile, report, original)
    workflow.transition(profile, fid, "UNDER_REVIEW", "Revisão pública")
    store = ledger._store(profile)
    private = marker + "@example.invalid"
    with store.connect() as db, store.transaction(db):
        if field == "note":
            db.execute("UPDATE anaconda_finding_events SET note=?", (private,))
        elif field == "timestamp":
            db.execute("UPDATE anaconda_finding_events SET timestamp=?", (private,))
        elif field == "record_key":
            db.execute("UPDATE anaconda_claim_records SET record_key=?", (private,))
        else:
            if field == "text":
                original["text"] = private
            else:
                original["receipt"]["artifacts"][0]["reference"] = private
            db.execute("UPDATE anaconda_claim_records SET record_json=?", (json.dumps(original),))
    before = store.path.read_bytes()
    output = tmp_path / "document.md"
    with pytest.raises(ValueError) as failure:
        inspection.export_report(profile, report["repository"], audit_id, output)
    assert marker not in str(failure.value) and not output.exists()
    assert not list(tmp_path.glob(".anaconda-export-*"))
    commands = [["--claims", audit_id], ["--report", audit_id, "--format", "markdown"]]
    if field in {"note", "timestamp"}:
        commands.append(["--status", fid])
        with pytest.raises(ValueError) as failure:
            workflow.transition(profile, fid, "SUPPORTED", "Atualização pública")
        assert marker not in str(failure.value)
    for options in commands:
        assert cli.main(["--ledger-dir", str(profile), *options]) == 1
        out, err = capsys.readouterr()
        assert not out and err and marker not in err
    assert store.path.read_bytes() == before
    assert ledger.load(profile, audit_id) == report


def test_public_history_and_receipts_still_round_trip(tmp_path, audit, capsys):
    profile, report = audit
    record = _record(report)
    record["text"] = "Como remover minha senha antiga?"
    workflow.transition(profile, record["finding_id"], "UNDER_REVIEW", "Conferir tabela de preços")
    graph = _import(tmp_path, profile, report, record)
    assert cli.main(["--ledger-dir", str(profile), "--claims", report["audit_id"]]) == 0
    out, err = capsys.readouterr()
    assert not err and json.loads(out) == graph
    output = tmp_path / "documento.md"
    inspection.export_report(profile, report["repository"], report["audit_id"], output)
    content = output.read_text("utf-8")
    assert record["text"] in content and "Conferir tabela de preços" in content
    assert r"docs/tabela\.txt" in content and graph["graph_seal"]["root"] in content


@pytest.mark.parametrize("language", ["pt", "en"])
@pytest.mark.parametrize("format_name", ["html", "json", "compact"])
@pytest.mark.parametrize("option", ["--from-report", "--baseline", "--repeat"])
def test_missing_measurement_keeps_private_path_out_of_errors(
        tmp_path, marker, monkeypatch, capsys, language, format_name, option):
    monkeypatch.setenv("ANACONDA_LANG", language)
    path = tmp_path / (marker + "@example.invalid") / "medição.json"
    assert experiment.main(["purple-team", "--format", format_name, option, str(path)]) == 1
    out, err = capsys.readouterr()
    assert not out and marker not in err
    assert "[caminho oculto]" in err
    assert ("Arquivo não encontrado" if language == "pt" else "File not found") in err


@pytest.mark.parametrize("format_name", ["html", "json"])
def test_saved_public_measurement_has_no_input_filename(tmp_path, marker, capsys, format_name):
    path = tmp_path / (marker + "@example.invalid.json")
    source = Path(__file__).resolve().parents[1] / "benchmarks" / "purple-team-498584c-pairs.json"
    payload = json.loads(source.read_bytes())
    path.write_bytes(source.read_bytes())
    assert experiment.main(["purple-team", "--format", format_name, "--from-report", str(path)]) == 0
    out, err = capsys.readouterr()
    assert not err and marker not in out
    if format_name == "html":
        assert "<html" in out and payload["report_sha256"] in out
    else:
        assert json.loads(out) == payload


@pytest.mark.parametrize("format_name", ["html", "json"])
def test_private_measurement_field_is_never_rendered(tmp_path, marker, capsys, format_name):
    from anaconda_harness.integrity import digest

    source = Path(__file__).resolve().parents[1] / "benchmarks" / "purple-team-498584c-pairs.json"
    payload = json.loads(source.read_bytes())
    del payload["report_sha256"]
    payload["scenarios"][0] = marker + "@example.invalid"
    payload["report_sha256"] = digest(payload)
    path = tmp_path / "medição.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    assert experiment.main(["purple-team", "--format", format_name, "--from-report", str(path)]) == 1
    out, err = capsys.readouterr()
    assert not out and err and marker not in err


@pytest.mark.parametrize("reason", ["missing", "folder", "permission", "existing", "publish"])
def test_markdown_errors_hide_both_paths_and_preserve_other_files(tmp_path, marker, monkeypatch, reason):
    folder = tmp_path / ("token%3D" + marker)
    if reason != "missing":
        folder.mkdir()
    path = folder if reason == "folder" else folder / "export.md"
    expected = ValueError
    if reason == "permission":
        def refuse(**kwargs):
            raise PermissionError(errno.EACCES, "synthetic")

        monkeypatch.setattr(inspection.tempfile, "mkstemp", refuse)
    if reason == "existing":
        path.write_bytes(b"original")
        expected = FileExistsError
    if reason == "publish":
        def refuse_link(old, new):
            raise OSError(errno.EIO, "synthetic", str(old), None, str(new))

        monkeypatch.setattr(inspection, "publish_new", refuse_link)
        expected = OSError
    before = list(tmp_path.rglob("*"))
    with pytest.raises(expected) as failure:
        inspection.write_markdown("Teste", path)
    assert marker not in str(failure.value) and "[caminho oculto]" in str(failure.value)
    assert list(tmp_path.rglob("*")) == before
    if reason == "existing":
        assert path.read_bytes() == b"original"


def _without_links(*args):
    raise OSError(errno.ENOTSUP, "disk without links")


def test_copy_preserves_private_permissions_even_with_permissive_umask(tmp_path, monkeypatch):
    output = tmp_path / "relatório.md"
    monkeypatch.setattr(bounded_io, "os", SimpleNamespace(**{**vars(os), "name": "posix", "link": _without_links}))
    original = os.umask(0o022)
    try:
        inspection.write_markdown("Informação local", output)
    finally:
        os.umask(original)
    assert output.read_bytes() == "Informação local".encode()
    if os.name == "posix":
        assert stat.S_IMODE(output.stat().st_mode) == 0o600
    with pytest.raises(FileExistsError):
        inspection.write_markdown("outro", output)
    assert output.read_bytes() == "Informação local".encode()


@pytest.mark.parametrize("stage", ["temporary", "copy"])
@pytest.mark.parametrize("failure", ["short", "close", "interrupt"])
def test_interrupted_publication_is_never_reported_as_success(tmp_path, monkeypatch, stage, failure):
    output = tmp_path / "relatório.md"
    sibling = tmp_path / ".anaconda-export-older"
    sibling.write_bytes(b"original")
    fdopen, file_open = os.fdopen, io.open
    partial = []

    @contextmanager
    def incomplete(stream):
        with stream:
            def write(data):
                partial.append(data[:3])
                return stream.write(data[:3] if failure == "short" else data)
            yield SimpleNamespace(write=write, flush=stream.flush, fileno=stream.fileno, close=stream.close)
        if failure == "close":
            raise OSError("synthetic close")
        if failure == "interrupt":
            raise KeyboardInterrupt("synthetic close")

    def open_file(path, mode="r", *args, **kwargs):
        stream = file_open(path, mode, *args, **kwargs)
        return incomplete(stream) if mode == "xb" else stream

    with monkeypatch.context() as patch:
        if stage == "temporary":
            patch.setattr(inspection.os, "fdopen", lambda *args, **kw: incomplete(fdopen(*args, **kw)))
        else:
            patch.setattr(bounded_io, "os", SimpleNamespace(**{**vars(os), "name": "posix", "link": _without_links}))
            patch.setattr(io, "open", open_file)
        with pytest.raises(KeyboardInterrupt if failure == "interrupt" else OSError):
            inspection.write_markdown("Publicação completa", output)
    assert partial == [b"Pub"]
    assert list(tmp_path.iterdir()) == [sibling] and sibling.read_bytes() == b"original"
    inspection.write_markdown("Segunda tentativa", output)
    assert output.read_bytes() == b"Segunda tentativa"


def test_wrapping_the_temporary_descriptor_can_fail(tmp_path, monkeypatch):
    descriptors = []

    def interrupted(descriptor, *args, **kwargs):
        descriptors.append(descriptor)
        raise OSError("synthetic fdopen")

    with monkeypatch.context() as patch:
        patch.setattr(inspection.os, "fdopen", interrupted)
        with pytest.raises(OSError, match="synthetic fdopen"):
            inspection.write_markdown("Teste", tmp_path / "report.md")
    descriptor, = descriptors
    try:
        with pytest.raises(OSError) as error:
            os.fstat(descriptor)
        assert error.value.errno == errno.EBADF
    finally:
        try:
            os.close(descriptor)
        except OSError:
            pass
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("mode", ["investigation", "linked"])
@pytest.mark.parametrize("field", ["hypothesis", "history", "key", "receipt", "argument"])
def test_case_supplements_are_checked_before_markdown_escaping(audit, marker, mode, field):
    from anaconda_harness.reporting import investigation_markdown

    profile, report = audit
    case = {"hypothesis": "Conferir total", "revisions": []}
    private = marker + "@example.invalid"
    if field == "hypothesis":
        case["hypothesis"] = private
    elif field == "history":
        case["revisions"].append({"memo": "token%3D" + marker})
    elif field == "key":
        case["revisions"].append({private: "revisão"})
    elif field == "receipt":
        case["provider_receipts"] = [{"provider_execution": {"notes": [private]}}]
    else:
        case["revisions"].append({"args": ("program", "--password", marker)})
    before = json.dumps(case)
    with pytest.raises(ValueError) as failure:
        if mode == "investigation":
            investigation_markdown(case)
        else:
            inspection.audit_markdown(profile, report, investigation=case)
    assert marker not in str(failure.value) and json.dumps(case) == before


def test_a_typed_execution_id_and_counter_are_data_only_in_their_own_fields():
    from anaconda_harness.reporting import investigation_markdown

    identifier = "12345678-1234-4111-8acb-cafeabcdabcd"
    execution = {"invocation_id": identifier, "usage": {"input_tokens": 12345678901}}
    case = {"hypothesis": "Como trocar a senha?", "provider_receipts": [{"provider_execution": execution}]}
    before = json.dumps(case)
    result = investigation_markdown(case)
    assert identifier in result.replace("\\", "") and "12345678901" in result
    assert json.dumps(case) == before
    case["appendix"] = execution
    with pytest.raises(ValueError):
        investigation_markdown(case)


@pytest.mark.parametrize("path", ["public report.json", "subpasta/medição.json"])
def test_public_missing_measurement_paths_are_still_actionable(tmp_path, path, capsys):
    target = tmp_path / path
    assert experiment.main(["purple-team", "--format", "html", "--from-report", str(target)]) == 1
    out, err = capsys.readouterr()
    assert not out and target.name in err


@pytest.mark.parametrize("language", ["pt", "en"])
def test_duplicate_evidence_field_cannot_appear_in_json_diagnostics(tmp_path, marker, audit, monkeypatch, capsys, language):
    profile, report = audit
    path = tmp_path / "lote.json"
    key = json.dumps(marker + "@example.invalid")
    path.write_text('{"records":[{' + key + ':0,' + key + ':1}]}', encoding="utf-8")
    monkeypatch.setenv("ANACONDA_LANG", language)
    before = ledger._store(profile).path.read_bytes()
    code = cli.main(["--ledger-dir", str(profile), "--claims", report["audit_id"], "--evidence-file", str(path)])
    out, err = capsys.readouterr()
    assert code == 1 and not out and "JSON" in err and marker not in err
    assert ledger._store(profile).path.read_bytes() == before


def test_unavailable_evidence_path_in_a_direct_export_is_masked(tmp_path, marker, audit):
    profile, report = audit
    path = tmp_path / (marker + "@example.invalid.json")
    with pytest.raises(FileNotFoundError) as failure:
        claims.claim_graph(profile, report["audit_id"], path)
    assert marker not in str(failure.value) and "[caminho oculto]" in str(failure.value)
