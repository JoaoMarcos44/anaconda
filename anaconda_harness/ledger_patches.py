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

from . import encrypted_fields, ledger_privacy, prompt_privacy
from .integrity import merkle
from .ledger_store import _create_tables, _has_table, _json, _missing, _now, _store
from .provenance import billing_metrics, measured_usage
from .review import ProviderError


_TRANSITIONS_PATCH = {
    "PROPOSTO": {"VALIDADO", "REJEITADO"},
    "VALIDADO": {"APLICADO", "DESCARTADO", "REJEITADO"},
}
_COLUMNS_JSON_PATCH = ("arquivos", "recibo_provedor", "desfechos", "transicoes", "selo")
_PROTECTED_FIELDS = {
    "arquivos": "anaconda_patches.arquivos",
    "recibo_provedor": "anaconda_patches.recibo_provedor",
    "desfechos": "anaconda_patches.desfechos",
    "motivo": "anaconda_patches.motivo",
    "transicoes": "anaconda_patches.transicoes",
}
_FAILURE_SEAL_PATCH = "Falha de integridade no registro do patch."
_INVALID_VERIFICATION = "Resultado de verificação incompatível com um patch aprovado nos testes."


def _hex(value, name: str, sizes=(64,)) -> str:
    if not isinstance(value, str) or len(value) not in sizes or any(c not in "0123456789abcdef" for c in value):
        raise ValueError(f"{name} deve ser hexadecimal minúsculo de {'/'.join(map(str, sizes))} caracteres.")
    return value


def _patch_files(files) -> list[str]:
    if not isinstance(files, (list, tuple)):
        raise ValueError("arquivos deve ser uma lista de caminhos relativos.")
    files = list(files)
    for path in files:
        if (not isinstance(path, str) or not path.strip() or "\\" in path or "\x00" in path
                or path.startswith("/") or ntpath.splitdrive(path)[0]
                or any(part in {"", ".", ".."} for part in path.split("/"))):
            raise ValueError("arquivos deve conter caminhos Git relativos sem travessia.")
        prompt_privacy.check(path)
    return files


def _check_diff(diff: str) -> None:
    # Code has different rules for nonliteral references such as senha = os.getenv(...).
    from .patch_prompt import SensitivePatch, sensitive_diff

    if sensitive_diff(diff) or (not diff.startswith("diff --git ") and prompt_privacy.sensitive(diff)):
        raise SensitivePatch()


def _check_payload(value, name: str) -> None:
    """Inspect the copy that will be stored, even when a caller bypasses the provider adapter."""
    if name == "recibo_provedor":
        ledger_privacy.check_receipt({"provider_execution": value})
        return
    if name != "desfechos":
        ledger_privacy.check_payload(value)
        return
    if isinstance(value, dict) and isinstance(value.get("diff"), str):
        value = value.copy()
        _check_diff(value.pop("diff"))
    ledger_privacy.check_patch_outcomes(value)


def _optional_json(value, name: str):
    if value is None:
        return None
    try:
        normalized = json.loads(_json(value))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} deve conter valores compatíveis com JSON.") from exc
    _check_payload(normalized, name)
    return normalized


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


def _patch_record(conn, row) -> dict:
    record = dict(row)
    for column, field in _PROTECTED_FIELDS.items():
        record[column] = encrypted_fields.unseal(conn, field, (record["id"],), record[column])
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
    for column, field in _PROTECTED_FIELDS.items():
        values[column] = encrypted_fields.seal(conn, field, (record["id"],), values[column])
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
                 files=(), rsi_start_sha256: str | None = None) -> str:
    """Record the initial PROPOSTO state before any action and return the patch ID."""
    created_at = _now()
    initial = {"estado": "PROPOSTO", "em": created_at}
    if rsi_start_sha256 is not None:
        initial["rsi_inicio_sha256"] = _hex(rsi_start_sha256, "rsi_inicio_sha256")
    record = {
        "id": "patch_" + uuid4().hex, "criado_em": created_at,
        "commit_base": _hex(commit_base, "commit_base", (40, 64)),
        "pedido_sha256": _hex(request_sha256, "pedido_sha256"),
        "diff_sha256": None if diff_sha256 is None else _hex(diff_sha256, "diff_sha256"),
        "arquivos": _patch_files(files), "estado": "PROPOSTO",
        "recibo_provedor": None, "desfechos": None, "motivo": None,
        "transicoes": [initial],
    }
    store = _store(data_dir)
    with store.connect() as conn, store.transaction(conn):
        store._checked_version(conn)
        _create_tables(conn)
        _save_patch(conn, record, new=True)
    return record["id"]


def _bound_receipt(record: dict) -> str | None:
    outcomes = record["desfechos"]
    if not isinstance(outcomes, dict) or "ultima_verificacao" not in outcomes:
        return None
    fields = ("diff", "pedido", "testes_solicitados", "arquivos_novos", "ultima_verificacao")
    inputs = {key: outcomes[key] for key in fields if key in outcomes}
    # Python equality alone equates a boolean with an integer exit status.
    return json.dumps([record["diff_sha256"], record["arquivos"], inputs], sort_keys=True)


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
    # Reading or discarding a legacy patch remains possible. Applying it still requires today's check.
    if state == "APLICADO" and isinstance(current["desfechos"], dict):
        original = current["desfechos"].get("diff")
        supplied = new["desfechos"] if outcomes is not None else None
        if isinstance(original, str) and (not isinstance(supplied, dict) or supplied.get("diff") != original):
            _check_diff(original)
    # Only record_verification can issue or replace a receipt for an exact reviewed revision.
    if _bound_receipt(current) != _bound_receipt(new):
        raise ValueError(_INVALID_VERIFICATION)
    if reason is not None:
        prompt_privacy.check(reason)
        new["motivo"] = reason
    new["estado"] = state
    new["transicoes"] = [*current["transicoes"], {"estado": state, "em": _now()}]
    return new


def _current_patch(conn, patch_id: str) -> dict:
    row = conn.execute("SELECT * FROM anaconda_patches WHERE id=?", (patch_id,)).fetchone()
    if row is None:
        raise ValueError(f"Patch desconhecido: {patch_id}")
    return _patch_record(conn, row)


def _check_base(outcomes: dict, files: list[str], base: int | None) -> None:
    from . import patch_kind

    kind = outcomes.get("pedido")
    tests = outcomes["testes_solicitados"]
    added = outcomes.get("arquivos_novos", [])
    diff = outcomes.get("diff", "")
    if (not isinstance(diff, str) or kind is not None and not isinstance(kind, str)
            or not all(isinstance(items, list) and all(isinstance(path, str) and path for path in items)
                       for items in (tests, added))):
        raise ValueError("Falha de integridade: metadados de testes inválidos.")
    _check_diff(diff)
    # Older records without a new-file list do not say whether the base had to run.
    if "arquivos_novos" in outcomes:
        from .implementation import _diff_files, _verification_targets

        targets, new_tests = _verification_targets(tests, added)
        only_tests = False
        if kind == patch_kind.TESTS:
            try:
                touched = _diff_files(diff) or files
            except ValueError:
                raise ValueError("Falha de integridade: metadados de testes inválidos.") from None
            only_tests = set(touched) <= set(new_tests)
        needs_base = bool(new_tests) and not only_tests
        if not targets or needs_base != (base is not None):
            raise ValueError(_INVALID_VERIFICATION)
    if base is not None and (base == 0) != (kind == patch_kind.SAME):
        raise ValueError(_INVALID_VERIFICATION)


def record_verification(data_dir: Path, patch_id: str, expected_root: str, *,
                        base: int | None, candidate: int) -> None:
    """Reseal a successful test-only run without changing state or granting approval."""
    if (type(candidate) is not int or candidate != 0
            or base is not None and (type(base) is not int or base not in (0, 1, 2))):
        raise ValueError(_INVALID_VERIFICATION)
    store = _store(data_dir)
    with store.connect() as conn, store.transaction(conn):
        store._checked_version(conn)
        current = _current_patch(conn, patch_id)
        outcomes = current["desfechos"] or {}
        if (current["estado"] != "VALIDADO" or current["selo"]["root"] != expected_root
                or not isinstance(outcomes, dict) or "testes_solicitados" not in outcomes):
            raise ValueError("O registro do patch mudou. Revise a proposta antes de testar de novo.")
        _check_base(outcomes, current["arquivos"], base)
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


def _reject_open_patch(data_dir: Path, patch_id: str, reason: str, **fields) -> bool:
    # An already decided patch needs no writer lock. Recheck under the lock if it still looks open.
    if patch_record(data_dir, patch_id)["estado"] != "PROPOSTO":
        return False
    return transition_patch(data_dir, patch_id, "REJEITADO", expected_state="PROPOSTO", reason=reason, **fields) is not None


def _recordable_measurements(values, name):
    """An unusable measurement must not mask the original failure or leave the patch open."""
    safe = {}
    for key, value in values.items():
        with suppress(ValueError):
            safe.update(_optional_json({key: value}, name))
    return safe or None


def _failed_measurements(execution, exc):
    """A failure can occur during transport or after a billed reply, before validating its diff."""
    if execution is None:
        return {}
    receipt = billing_metrics(execution)
    usage = measured_usage(execution.get("usage"))
    size = execution.get("prompt_bytes")
    if type(size) is int and size >= 0:
        receipt["prompt_bytes"] = size
    if isinstance(exc, (ProviderError, KeyboardInterrupt)):
        metadata = getattr(exc, "execution", None)
        receipt.update(billing_metrics(metadata))
        usage = measured_usage(getattr(exc, "usage", None)) or usage
        if usage is None and isinstance(metadata, dict):
            usage = measured_usage(metadata.get("usage"))
    return {"provider_receipt": _recordable_measurements(receipt, "recibo_provedor"),
            "outcomes": _recordable_measurements({"uso": usage}, "desfechos") if usage else None}


@contextmanager
def patch_attempt(data_dir: Path, *, commit_base: str, request_sha256: str, diff_sha256: str | None = None,
                  files=(), execution: dict | None = None, rsi_start_sha256: str | None = None):
    """Record intent before entering the block so an abrupt exit leaves a PROPOSTO patch."""
    patch_id = record_patch(data_dir, commit_base=commit_base, request_sha256=request_sha256,
                            diff_sha256=diff_sha256, files=files, rsi_start_sha256=rsi_start_sha256)
    try:
        yield patch_id
    except BaseException as exc:
        with suppress(LedgerError, OSError):  # the first failure tells the person more
            kind = type(exc).__name__
            if not kind.isidentifier() or prompt_privacy.sensitive(kind):
                kind = "Exception"
            _reject_open_patch(data_dir, patch_id, f"erro: {kind}", **_failed_measurements(execution, exc))
        raise
    if _reject_open_patch(data_dir, patch_id, "tentativa encerrada sem desfecho"):
        raise RuntimeError("Tentativa de patch encerrada sem desfecho.")


def _read_patches(data_dir: Path, sql: str, parameters: tuple, *, encrypted_sql: str | None = None) -> Iterator[dict]:
    """Read and verify one record at a time in a single snapshot."""
    store = _store(data_dir)
    if _missing(store):
        return
    with store.read_only() as conn:
        conn.execute("BEGIN")
        try:
            store._checked_version(conn)
            if not _has_table(conn, "anaconda_patches"):
                return
            if encrypted_sql is not None and encrypted_fields.active(conn):
                sql = encrypted_sql
            for row in conn.execute(sql, parameters):
                yield _patch_record(conn, row)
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


def patches_for_commit(data_dir: Path, commit: str) -> Iterator[dict]:
    """Stream verified attempts in creation order, including ones older than the recent page."""
    sql = "SELECT * FROM anaconda_patches WHERE commit_base=? ORDER BY rowid"
    return _read_patches(data_dir, sql, (commit,))


def matching_patch_ids(data_dir: Path, short: str) -> list[str]:
    """Find every match for an eight-digit ID, including collisions outside the recent page."""
    prefix = "patch_" + _hex(short, "ID", (8,))
    sql = "SELECT * FROM anaconda_patches WHERE id GLOB ? ORDER BY rowid DESC"
    return [record["id"] for record in _read_patches(data_dir, sql, (prefix + "*",))]


def latest_patch(data_dir: Path, state: str, commit: str | None = None) -> dict | None:
    """Filter by state and optionally commit before selecting the newest patch."""
    sql = ("SELECT * FROM anaconda_patches WHERE estado=? AND (? IS NULL OR commit_base=?) "
           "ORDER BY rowid DESC")
    params = (state, commit, commit)
    if state == "APLICADO":
        # Proposals can be applied out of order. Verify each timestamp before comparing it.
        return max(_read_patches(data_dir, sql, params), key=lambda row: row["transicoes"][-1]["em"], default=None)
    rows = list(_read_patches(data_dir, sql + " LIMIT 1", params))
    return rows[0] if rows else None


def finding_links(data_dir: Path) -> Iterator[dict]:
    """Keep only the verified fields used by the finding view, without retaining the diffs."""
    sql = """SELECT * FROM anaconda_patches
             WHERE instr(desfechos, '"achados"') OR instr(desfechos, '"corrige"')
             ORDER BY rowid DESC"""
    encrypted_sql = "SELECT * FROM anaconda_patches WHERE desfechos IS NOT NULL ORDER BY rowid DESC"
    for record in _read_patches(data_dir, sql, (), encrypted_sql=encrypted_sql):
        outcomes = record["desfechos"]
        if isinstance(outcomes, dict) and ("achados" in outcomes or "corrige" in outcomes):
            yield {**{key: record[key] for key in ("id", "criado_em", "estado", "commit_base")},
                   "desfechos": {key: outcomes[key] for key in ("achados", "corrige") if key in outcomes}}
