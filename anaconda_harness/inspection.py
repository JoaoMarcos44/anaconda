"""Offline, repository-scoped inspection and export of saved audits."""
from __future__ import annotations

import os
from pathlib import Path
import re
import tempfile

from . import moved_profile
from .bounded_io import discard, publish_new
from .claims import claim_graph
from .integrity import BROKEN_EVIDENCE
from .ledger import _store, _verified_report, load
from .ledger_store import _audit_metadata
from .path_spelling import directory_scope
from .reporting import markdown
from .provenance import evidence_reference
from .snapshot import _scope
from .workflow import _has_table, _missing, audit_decisions


class OutsideAuthorizedDirectory(ValueError):
    """A saved report or its linked case belongs outside the selected directory."""


def _repository_key(repository) -> str:
    try:
        value = os.fspath(repository)
        if not isinstance(value, str) or not value.strip():
            raise ValueError("repository must be a local path")
        return os.path.normcase(str(Path(value).resolve()))
    except TypeError as exc:
        raise ValueError("repository must be a local path") from exc


def _current_key(data_dir: Path, repository) -> str:
    """The folder of a saved report, or the one where that project is now."""
    key = _repository_key(repository)
    return moved_profile.moves_of(data_dir).get(key, key)


def _directory(repo, directory) -> str:
    root, location = Path(repo).resolve(), Path(directory).resolve()
    try:
        return directory_scope(root, location)
    except ValueError as exc:
        raise ValueError("O diretório está fora do repositório da auditoria.") from exc


def check_report_paths(report, boundary: str) -> None:
    """Check the Git paths a saved report can expose inside a directory."""
    if boundary == ".":
        return

    def check(path):
        path = _scope(path)
        if path != boundary and not path.startswith(boundary + "/"):
            raise OutsideAuthorizedDirectory("A auditoria ultrapassa o diretório autorizado.")

    def paths(value):
        if not isinstance(value, list):
            raise ValueError("Caminhos da auditoria inválidos.")
        for path in value:
            check(path)

    check(report.get("scope"))
    coverage = report.get("coverage") or {}
    context = report.get("context_selection") or {}
    if not isinstance(coverage, dict) or not isinstance(context, dict):
        raise ValueError("Contexto da auditoria inválido.")
    for key in ("submitted", "scanned"):
        if key in coverage:
            paths(coverage[key])
    for key in ("digests", "git_blobs", "scanned_git_blobs"):
        if key in coverage:
            if not isinstance(coverage[key], dict):
                raise ValueError("Caminhos da auditoria inválidos.")
            paths(list(coverage[key]))
    if "forensics" in report:
        evidence = report["forensics"]
        if not isinstance(evidence, dict) or not isinstance(evidence.get("files"), list):
            raise ValueError("Inventário de fontes inválido.")
        for row in evidence["files"]:
            if not isinstance(row, dict) or not isinstance(row.get("path"), str):
                raise ValueError("Referência de fonte inválida.")
            check(row["path"])
    for key in ("targets", "configs", "selected"):
        if key in context:
            paths(context[key])
    for key in ("origins", "dependencies", "omissions"):
        if key in context:
            if not isinstance(context[key], list):
                raise ValueError("Contexto da auditoria inválido.")
            for item in context[key]:
                if not isinstance(item, dict):
                    raise ValueError("Contexto da auditoria inválido.")
                for field in ("path", "source", "target"):
                    if field in item:
                        check(item[field])
    for finding in report["findings"]:
        check(finding["path"])
        for reference in finding.get("references", []):
            check(reference["path"])


def _report_in_directory(data_dir, repo, report, directory) -> None:
    if directory is None or (boundary := _directory(repo, directory)) == ".":
        return
    check_report_paths(report, boundary)
    if report.get("investigation_id"):
        from .investigations import resume
        resume(data_dir, Path(directory), report["investigation_id"])


def _related_reports_in_directory(data_dir, repo, finding_ids, directory) -> None:
    if not finding_ids or directory is None or _directory(repo, directory) == ".":
        return
    store = _store(data_dir)
    if _missing(store):
        raise ValueError("Achado não encontrado no diretório autorizado.")
    ids = set()
    with store.connect() as conn:
        conn.execute("BEGIN")
        try:
            store._checked_version(conn)
            if not _has_table(conn, "anaconda_audit_findings"):
                raise ValueError("Achado não encontrado no diretório autorizado.")
            for offset in range(0, len(finding_ids), 32):
                batch = finding_ids[offset:offset + 32]
                placeholders = ",".join("?" for _ in batch)
                ids.update(row[0] for row in conn.execute(
                    f"SELECT DISTINCT audit_id FROM anaconda_audit_findings WHERE finding_id IN ({placeholders})", batch))
        finally:
            conn.rollback()
    if not ids:
        raise ValueError("Achado não encontrado no diretório autorizado.")
    for audit_id in ids:
        linked = load(data_dir, audit_id)
        if _current_key(data_dir, linked["repository"]) != _repository_key(repo):
            raise ValueError("O repositório não corresponde à auditoria registrada.")
        _report_in_directory(data_dir, repo, linked, directory)


def repository_report(data_dir: Path, repo, audit_id: str, *, directory=None) -> dict:
    repository = _repository_key(repo)
    report = load(data_dir, audit_id)
    if _current_key(data_dir, report["repository"]) != repository:
        raise ValueError("O repositório não corresponde à auditoria registrada.")
    _report_in_directory(data_dir, repo, report, directory)
    _related_reports_in_directory(data_dir, repo, [finding["finding_id"] for finding in report["findings"]], directory)
    return report


def history(data_dir: Path, repo, limit: int = 20, *, directory=None, include_selection=False,
            include_rule_ids=False, scope: str = ".", audit_prefix: str = "") -> list[dict]:
    """Return the latest matching repository audits, filtering before applying the page limit."""
    repository = _repository_key(repo)
    if type(limit) is not int or limit < 1:
        raise ValueError("limit must be a positive integer")
    store = _store(data_dir)
    if _missing(store):
        return []
    with store.connect() as conn:
        conn.execute("BEGIN")
        try:
            store._checked_version(conn)
            if not _has_table(conn, "anaconda_audits"):
                return []
            result, moved = [], moved_profile.moves(conn)
            rows = conn.execute("SELECT audit_id, report_json FROM anaconda_audits ORDER BY rowid DESC")
            for row in rows:
                if not isinstance(row["audit_id"], str):
                    raise ValueError(BROKEN_EVIDENCE)
                if not row["audit_id"].startswith(audit_prefix):
                    continue
                metadata = _audit_metadata(row["report_json"])
                key = _repository_key(metadata["repository"])
                if moved.get(key, key) != repository:
                    continue
                report = _verified_report(conn, row["audit_id"], metadata)
                location = str(report.get("scope") or ".")
                if scope != "." and location != scope and not location.startswith(scope + "/"):
                    continue
                if directory is not None and _directory(repo, directory) != ".":
                    try:
                        _report_in_directory(data_dir, repo, report, directory)
                        finding_ids = [finding["finding_id"] for finding in report["findings"]]
                        _related_reports_in_directory(data_dir, repo, finding_ids, directory)
                    except OutsideAuthorizedDirectory:
                        continue
                entry = {key: report.get(key) for key in (
                    "repository", "commit", "scope", "provider", "model", "started_at", "finished_at")}
                if include_selection:
                    selection = report.get("selection_status")
                    entry["selection_status"] = (selection if isinstance(selection, str)
                                                 and selection in {"partial", "selected_scope"} else None)
                if include_rule_ids and isinstance(report.get("rule_ids"), list):
                    entry["rule_ids"] = report["rule_ids"]
                result.append({"audit_id": row["audit_id"], **entry, "finding_count": len(report["findings"])})
                if len(result) == limit:
                    break
            return result
        finally:
            conn.rollback()


def _finding_states(data_dir: Path, report: dict) -> list[dict]:
    decisions = audit_decisions(data_dir, report)
    return [{"finding_id": finding["finding_id"], "hypothesis": finding["observation"],
             "state": decisions[finding["finding_id"]]["state"]}
            for finding in report["findings"]]


def require_finding_directory(data_dir: Path, repo, finding_id: str, *, directory=None) -> None:
    """Restrict shared finding histories to reports inside the selected directory."""
    _related_reports_in_directory(data_dir, repo, [finding_id], directory)


def inspect_report(data_dir: Path, repo, audit_id: str, kind: str, *, directory=None) -> dict:
    """Return a JSON-safe local view without inferring behavioral correctness."""
    if not isinstance(kind, str) or kind not in {"findings", "evidencias", "tokens", "critico"}:
        raise ValueError("Tipo de inspeção inválido.")
    report = repository_report(data_dir, repo, audit_id, directory=directory)
    result = {"audit_id": report["audit_id"], "repository": report["repository"], "kind": kind}
    if kind == "findings":
        result["findings"] = _finding_states(data_dir, report)
    elif kind == "evidencias":
        provenance = evidence_reference(report)
        if provenance is not None:
            result["provenance"] = provenance
        result["evidencias"] = [{**{key: finding[key] for key in ("finding_id", "path", "line", "quote")},
                                 **({"references": finding["references"]} if "references" in finding else {})}
                                for finding in report["findings"]]
    elif kind == "tokens":
        usage = report.get("provider_usage")
        usage = usage if isinstance(usage, dict) else {}
        values = {key: usage.get(key) if type(usage.get(key)) is int and usage[key] >= 0 else None
                  for key in ("input_tokens", "cached_input_tokens", "output_tokens")}
        for key in ("cache_creation_input_tokens", "cache_write_input_tokens", "reasoning_output_tokens"):
            if type(usage.get(key)) is int and usage[key] >= 0:
                values[key] = usage[key]
        if "provider_execution" in report:
            result["provider_execution"] = report["provider_execution"]
        result.update(provider=report.get("provider"), model=report.get("model"),
                      available=any(value is not None for value in values.values()), provider_usage=values,
                      notice="Valores ausentes ou inválidos estão indisponíveis; nenhuma estimativa foi feita.")
    else:
        method = report.get("evidence_check")
        recorded = method == "literal_source_line"
        coverage = report.get("coverage")
        coverage = coverage if isinstance(coverage, dict) else {}
        submitted = coverage.get("submitted")
        scanned = coverage.get("scanned")
        analyzed = coverage.get("analyzed_bytes")
        selection = report.get("selection_status")
        questions = [
            "O contexto e os contratos sustentam a hipótese ou existe outra explicação?",
            "Que evidência independente ou teste autorizado poderia distinguir as explicações?",
            "As limitações e omissões da auditoria afetam esta conclusão?",
        ]
        graph = claim_graph(data_dir, audit_id, _expected_report=report)
        nodes = {node["id"]: node for node in graph["nodes"]}
        owners = {edge["from"]: edge["to"] for edge in graph["edges"] if edge["relation"] == "alternative_to"}
        findings = []
        for finding in report["findings"]:
            fid = finding["finding_id"]
            findings.append({"finding_id": fid, "hypothesis": finding["observation"], "state": nodes[fid]["state"],
                             "questions": list(questions), "records": [], "human_decisions": []})
        by_id = {f["finding_id"]: f for f in findings}
        for edge in graph["edges"]:
            target = edge["to"]
            finding = by_id.get(owners.get(target, target))
            if finding is None:
                continue
            source = nodes[edge["from"]]
            if source["kind"] == "human_decision":
                finding["human_decisions"].append(source)
            elif source["id"].startswith("record:"):
                finding["records"].append({**source, "relation": edge["relation"], "target": target})
        for finding in findings:
            independent = [r for r in finding["records"] if r["kind"] == "independent_review"
                           and r["target"] == finding["finding_id"]]
            finding["independent_reviews"] = [{"relation": r["relation"], "source": r["source"], "reason": r["text"]}
                                               for r in independent]
        check_notice = ("A conferência literal registrada não confirma a hipótese e não foi repetida nesta consulta."
                        if recorded else
                        "Não há registro de conferência literal; esta consulta não executa verificação da fonte.")
        limitations = report.get("limitations")
        result.update(
            evidence_check={"method": method, "recorded": recorded,
                            "notice": check_notice},
            findings=findings,
            limitations=limitations if isinstance(limitations, list) else [],
            limitations_recorded=isinstance(limitations, list),
            coverage={"submitted_count": len(submitted) if isinstance(submitted, list) else None,
                      "skipped": coverage.get("skipped") if isinstance(coverage.get("skipped"), dict) else None,
                      "scanned_count": (len(scanned) if isinstance(scanned, list)
                                        and all(isinstance(path, str) for path in scanned) else None),
                      "analyzed_bytes": analyzed if type(analyzed) is int and analyzed >= 0 else None,
                      "selection_status": (selection if isinstance(selection, str)
                                           and selection in {"partial", "selected_scope"} else None)},
            notice="Os estados são declarações manuais do operador; esta inspeção não confirma comportamento nem usa outro modelo.",
        )
    return result


def audit_markdown(data_dir: Path, report: dict, *, investigation: dict | None = None,
                   include_investigation: bool = True, screen: bool = False) -> str:
    """Render the saved audit and a single Ledger graph snapshot as inert Markdown."""
    if not isinstance(report, dict) or not isinstance(report.get("audit_id"), str):
        raise ValueError("O dossiê exige uma auditoria salva.")
    stored = load(data_dir, report["audit_id"])
    if stored != report:
        raise ValueError("A auditoria fornecida diverge do registro salvo.")
    if include_investigation and investigation is None and report.get("investigation_id"):
        from .investigations import get
        investigation = get(data_dir, report["investigation_id"])
    graph = claim_graph(data_dir, report["audit_id"], _expected_report=report)
    nodes = {node["id"]: node for node in graph["nodes"]}
    decisions = {finding["finding_id"]: {"state": nodes[finding["finding_id"]]["state"], "history": []}
                 for finding in report["findings"]}
    for edge in graph["edges"]:
        if edge["relation"] == "assesses" and edge["to"] in decisions:
            event = nodes[edge["from"]]
            if event["kind"] == "human_decision":
                decisions[edge["to"]]["history"].append({key: event[key] for key in ("from", "to", "note", "timestamp")})
    return markdown(report, decisions=decisions, graph=graph, investigation=investigation, screen=screen)


# Windows sends what is written to `nul.md` or `con` to a device, and no file appears.
_DEVICE = re.compile(r"(?i)(?:con|prn|aux|nul|com[0-9\u00b9\u00b2\u00b3]|lpt[0-9\u00b9\u00b2\u00b3])[ ]*(?:[.:].*)?$")


def write_markdown(content: str, out_path) -> str:
    """Atomically publish UTF-8 Markdown without replacing an existing path."""
    if not isinstance(content, str):
        raise ValueError("O conteúdo Markdown deve ser texto.")
    encoded = content.encode("utf-8")
    target = Path(out_path).absolute()
    if os.name == "nt" and _DEVICE.match(target.name):
        raise ValueError(f"{target.name} é um nome reservado do Windows. Escolha outro nome para o arquivo.")
    if target.is_dir():
        raise ValueError(f"{target} é uma pasta. Informe também o nome do arquivo.")
    if not target.parent.is_dir():
        raise ValueError(f"A pasta {target.parent} não existe. Crie a pasta ou escolha outro caminho para o arquivo.")
    try:
        fd, temporary = tempfile.mkstemp(prefix=".anaconda-export-", dir=target.parent)
    except (PermissionError, FileNotFoundError):  # the protected folders of Windows answer that nothing is there
        raise ValueError(f"Sem permissão para gravar em {target.parent}. Escolha outra pasta.") from None
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        publish_new(Path(temporary), target)
    finally:
        discard(temporary)
    return str(target.resolve())


def export_report(data_dir: Path, repo, audit_id: str, out_path, *, directory=None) -> dict:
    """Write a complete local Markdown file without replacing an existing path."""
    report = repository_report(data_dir, repo, audit_id, directory=directory)
    path = write_markdown(audit_markdown(data_dir, report), out_path)
    return {"audit_id": report["audit_id"], "repository": report["repository"],
            "path": path}
