"""Record patch states, validate transitions and verify stored patch history."""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager, suppress
import hmac
import json
import ntpath
from pathlib import Path
from uuid import uuid4

from review_ledger.models import LedgerError

from .integrity import merkle
from .ledger_store import _create_tables, _has_table, _json, _missing, _now, _store


_TRANSITIONS_PATCH = {
    "PROPOSTO": {"VALIDADO", "REJEITADO"},
    "VALIDADO": {"APLICADO", "DESCARTADO", "REJEITADO"},
}
_COLUMNS_JSON_PATCH = ("arquivos", "recibo_provedor", "desfechos", "transicoes", "selo")
_FAILURE_SEAL_PATCH = "Falha de integridade no registro do patch."


def _hex(value, name: str, sizes=(64,)) -> str:
    if not isinstance(value, str) or len(value) not in sizes or any(c not in "0123456789abcdef" for c in value):
        raise ValueError(f"{name} deve ser hexadecimal minúsculo de {'/'.join(map(str, sizes))} caracteres.")
    return value


def _patch_files(files) -> list[str]:
    if not isinstance(files, (list, tuple)):
        raise ValueError("arquivos deve ser uma lista de caminhos relativos.")
    for path in files:
        if (not isinstance(path, str) or not path.strip() or "\\" in path or "\x00" in path
                or path.startswith("/") or ntpath.splitdrive(path)[0]
                or any(part in {"", ".", ".."} for part in path.split("/"))):
            raise ValueError("arquivos deve conter caminhos Git relativos sem travessia.")
    return list(files)


def _optional_json(value, name: str):
    if value is None:
        return None
    try:
        return json.loads(_json(value))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} deve conter valores compatíveis com JSON.") from exc


def _patch_seal(record: dict) -> dict:
    header = {k: v for k, v in record.items() if k not in {"selo", "transicoes"}}
    return merkle([{"kind": "anaconda-patch-v1", **header}, *record["transicoes"]])


def verify_patch(record: dict) -> dict:
    """Recompute the record's Merkle seal and raise ValueError on mismatch."""
    seal = record.get("selo")
    try:
        expected = _patch_seal(record)
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(_FAILURE_SEAL_PATCH) from exc
    if (not isinstance(seal, dict) or not isinstance(seal.get("root"), str) or seal != expected
            or not hmac.compare_digest(seal["root"], expected["root"])):
        raise ValueError(_FAILURE_SEAL_PATCH)
    return {"status": "verified", **expected}


def _patch_record(row) -> dict:
    record = dict(row)
    try:
        for column in _COLUMNS_JSON_PATCH:
            if record[column] is not None:
                record[column] = json.loads(record[column])
    except (ValueError, RecursionError) as exc:
        raise ValueError(_FAILURE_SEAL_PATCH) from exc
    verify_patch(record)
    return record


def _save_patch(conn, record: dict, *, new: bool) -> dict:
    record = {**record, "selo": None}
    record["selo"] = _patch_seal(record)
    values = {k: (_json(v) if k in _COLUMNS_JSON_PATCH and v is not None else v) for k, v in record.items()}
    if new:
        columns = ",".join(values)
        conn.execute(f"INSERT INTO anaconda_patches ({columns}) VALUES ({','.join('?' for _ in values)})",
                     tuple(values.values()))
    else:
        fields = [k for k in values if k != "id"]
        conn.execute(f"UPDATE anaconda_patches SET {','.join(f'{k}=?' for k in fields)} WHERE id=?",
                     (*(values[k] for k in fields), record["id"]))
    return record


def record_patch(data_dir: Path, *, commit_base: str, request_sha256: str, diff_sha256: str | None = None,
                    files=()) -> str:
    """Record the initial PROPOSTO state before any action and return the patch ID."""
    created_at = _now()
    record = {
        "id": "patch_" + uuid4().hex, "criado_em": created_at,
        "commit_base": _hex(commit_base, "commit_base", (40, 64)),
        "pedido_sha256": _hex(request_sha256, "pedido_sha256"),
        "diff_sha256": None if diff_sha256 is None else _hex(diff_sha256, "diff_sha256"),
        "arquivos": _patch_files(files), "estado": "PROPOSTO",
        "recibo_provedor": None, "desfechos": None, "motivo": None,
        "transicoes": [{"estado": "PROPOSTO", "em": created_at}],
    }
    store = _store(data_dir)
    with store.connect() as conn, store.transaction(conn):
        store._checked_version(conn)
        _create_tables(conn)
        _save_patch(conn, record, new=True)
    return record["id"]


def _transition(current: dict, state: str, *, diff_sha256=None, files=None, provider_receipt=None,
               outcomes=None, reason=None) -> dict:
    if state not in _TRANSITIONS_PATCH.get(current["estado"], set()):
        raise ValueError(f"Transição de patch inválida: {current['estado']} → {state}.")
    if reason is not None and not isinstance(reason, str):
        raise ValueError("motivo deve ser texto.")
    new = dict(current)
    if diff_sha256 is not None:
        if current["diff_sha256"] not in (None, diff_sha256):
            raise ValueError("O diff do patch já foi registrado e não pode ser trocado.")
        new["diff_sha256"] = _hex(diff_sha256, "diff_sha256")
    if files is not None:
        new["arquivos"] = _patch_files(files)
    for field, value in (("recibo_provedor", provider_receipt), ("desfechos", outcomes)):
        if value is not None:
            new[field] = _optional_json(value, field)
    if reason is not None:
        new["motivo"] = reason
    new["estado"] = state
    new["transicoes"] = [*current["transicoes"], {"estado": state, "em": _now()}]
    return new


def _current_patch(conn, patch_id: str) -> dict:
    row = conn.execute("SELECT * FROM anaconda_patches WHERE id=?", (patch_id,)).fetchone()
    if row is None:
        raise ValueError(f"Patch desconhecido: {patch_id}")
    return _patch_record(row)


def record_verification(data_dir: Path, patch_id: str, expected_root: str, *,
                        base: int | None, candidate: int) -> None:
    """Reseal a successful test-only run without changing state or granting approval."""
    if (type(candidate) is not int or candidate != 0
            or base is not None and (type(base) is not int or base not in (0, 1, 2))):
        raise ValueError("Resultado de verificação incompatível com um patch aprovado nos testes.")
    store = _store(data_dir)
    with store.connect() as conn, store.transaction(conn):
        store._checked_version(conn)
        current = _current_patch(conn, patch_id)
        outcomes = current["desfechos"] or {}
        if (current["estado"] != "VALIDADO" or current["selo"]["root"] != expected_root
                or "testes_solicitados" not in outcomes):
            raise ValueError("O registro do patch mudou. Revise a proposta antes de testar de novo.")
        if base == 0 and not outcomes.get("pedido"):  # only a request that keeps the behavior has new tests that pass on the base
            raise ValueError("Resultado de verificação incompatível com um patch aprovado nos testes.")
        result = {"em": _now(), "base": base, "candidato": candidate}
        current["desfechos"] = {**outcomes, "ultima_verificacao": result}
        _save_patch(conn, current, new=False)


def transition_patch(data_dir: Path, patch_id: str, state: str, *, expected_state: str | None = None,
                       **fields) -> dict | None:
    """Timestamp and reseal a valid transition. Raise ValueError for an invalid transition."""
    store = _store(data_dir)
    with store.connect() as conn, store.transaction(conn):
        store._checked_version(conn)
        _create_tables(conn)
        current = _current_patch(conn, patch_id)
        if expected_state is not None and current["estado"] != expected_state:
            return None
        return _save_patch(conn, _transition(current, state, **fields), new=False)


@contextmanager
def patch_attempt(data_dir: Path, *, commit_base: str, request_sha256: str, diff_sha256: str | None = None,
                  files=()):
    """Record intent before entering the block so an abrupt exit leaves a PROPOSTO patch."""
    patch_id = record_patch(data_dir, commit_base=commit_base, request_sha256=request_sha256,
                               diff_sha256=diff_sha256, files=files)
    try:
        yield patch_id
    except BaseException as exc:
        with suppress(LedgerError, OSError):  # the first failure tells the person more
            transition_patch(data_dir, patch_id, "REJEITADO", expected_state="PROPOSTO",
                             reason=f"erro: {type(exc).__name__}")
        raise
    if transition_patch(data_dir, patch_id, "REJEITADO", expected_state="PROPOSTO",
                          reason="tentativa encerrada sem desfecho") is not None:
        raise RuntimeError("Tentativa de patch encerrada sem desfecho.")


def _read_patches(data_dir: Path, sql: str, parameters: tuple) -> Iterator[dict]:
    """Read and verify one record at a time in a single snapshot."""
    store = _store(data_dir)
    if _missing(store):
        return
    with store.connect() as conn:
        conn.execute("BEGIN")
        try:
            store._checked_version(conn)
            if not _has_table(conn, "anaconda_patches"):
                return
            for row in conn.execute(sql, parameters):
                yield _patch_record(row)
        finally:
            conn.rollback()


def patch_record(data_dir: Path, patch_id: str) -> dict:
    """Look up a patch by ID and verify its seal."""
    records = list(_read_patches(data_dir, "SELECT * FROM anaconda_patches WHERE id=?", (patch_id,)))
    if not records:
        raise ValueError(f"Patch desconhecido: {patch_id}")
    return records[0]


def patches(data_dir: Path, limit: int = 100) -> list[dict]:
    """List patches newest first without initializing an empty profile."""
    if type(limit) is not int or limit < 1:
        raise ValueError("limite deve ser inteiro positivo.")
    return list(_read_patches(data_dir, "SELECT * FROM anaconda_patches ORDER BY rowid DESC LIMIT ?", (limit,)))


def matching_patch_ids(data_dir: Path, short: str) -> list[str]:
    """Find every match for an eight-digit ID, including collisions outside the recent page."""
    prefix = "patch_" + _hex(short, "ID", (8,))
    sql = "SELECT * FROM anaconda_patches WHERE id GLOB ? ORDER BY rowid DESC"
    return [record["id"] for record in _read_patches(data_dir, sql, (prefix + "*",))]


def latest_patch(data_dir: Path, state: str, commit: str | None = None) -> dict | None:
    """Filter by state and optionally commit before selecting the newest patch."""
    sql = ("SELECT * FROM anaconda_patches WHERE estado=? AND (? IS NULL OR commit_base=?) "
           "ORDER BY rowid DESC LIMIT 1")
    rows = list(_read_patches(data_dir, sql, (state, commit, commit)))
    return rows[0] if rows else None


def finding_links(data_dir: Path) -> Iterator[dict]:
    """Keep only the verified fields used by the finding view, without retaining the diffs."""
    sql = """SELECT * FROM anaconda_patches
             WHERE instr(desfechos, '"achados"') OR instr(desfechos, '"corrige"')
             ORDER BY rowid DESC"""
    for record in _read_patches(data_dir, sql, ()):
        outcomes = record["desfechos"]
        if isinstance(outcomes, dict) and ("achados" in outcomes or "corrige" in outcomes):
            yield {**{key: record[key] for key in ("id", "criado_em", "estado", "commit_base")},
                   "desfechos": {key: outcomes[key] for key in ("achados", "corrige") if key in outcomes}}
