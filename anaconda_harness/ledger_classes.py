"""Attach catalog labels to saved findings and look them up in either direction."""
from __future__ import annotations

from pathlib import Path

from .ledger_store import _has_table, _missing, _now, _store


_ORIGINS_CLASS = ("lente", "humano")


def _create_class_table(conn) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS anaconda_finding_classes (
        finding_id TEXT NOT NULL REFERENCES anaconda_findings(finding_id),
        scheme TEXT NOT NULL CHECK (scheme IN ('cwe','capec','vrt')),
        class_id TEXT NOT NULL,
        origin TEXT NOT NULL CHECK (origin IN ('lente','humano')),
        criado_em TEXT NOT NULL,
        PRIMARY KEY (finding_id, scheme, class_id)
    )""")
    conn.execute("""CREATE INDEX IF NOT EXISTS anaconda_finding_classes_by_class
        ON anaconda_finding_classes(scheme, class_id)""")


def _finding_known(conn, finding_id: str) -> bool:
    return _has_table(conn, "anaconda_findings") and conn.execute(
        "SELECT 1 FROM anaconda_findings WHERE finding_id = ?", (finding_id,)).fetchone() is not None


def classify_finding(data_dir: Path, finding_id: str, scheme: str, class_id: str, origin: str) -> dict:
    """Label a saved finding with a catalog class; repeating an existing label keeps the first record."""
    from .classes import normalize
    if origin not in _ORIGINS_CLASS:
        raise ValueError("A origem da classe deve ser lente ou humano.")
    scheme, class_id = normalize(class_id, scheme)
    if not isinstance(finding_id, str) or not finding_id.startswith("finding_"):
        raise ValueError(f"Achado desconhecido: {str(finding_id)[:80]}")
    store = _store(data_dir)
    if _missing(store):
        raise ValueError(f"Achado desconhecido: {finding_id[:80]}")
    with store.connect() as conn, store.transaction(conn):
        store._checked_version(conn)
        if not _finding_known(conn, finding_id):
            raise ValueError(f"Achado desconhecido: {finding_id[:80]}")
        _create_class_table(conn)
        conn.execute("INSERT OR IGNORE INTO anaconda_finding_classes VALUES (?, ?, ?, ?, ?)",
                     (finding_id, scheme, class_id, origin, _now()))
        row = conn.execute("""SELECT finding_id, scheme, class_id, origin, criado_em FROM anaconda_finding_classes
            WHERE finding_id = ? AND scheme = ? AND class_id = ?""", (finding_id, scheme, class_id)).fetchone()
    return dict(zip(("finding_id", "scheme", "class_id", "origin", "criado_em"), row))


def _read_classes(data_dir: Path, sql: str, parameters: tuple) -> list[tuple]:
    store = _store(data_dir)
    if _missing(store):
        return []
    with store.connect() as conn:
        conn.execute("BEGIN")
        try:
            store._checked_version(conn)
            if not _has_table(conn, "anaconda_finding_classes"):
                return []
            return [tuple(row) for row in conn.execute(sql, parameters)]
        finally:
            conn.rollback()


def finding_classes(data_dir: Path, finding_id: str) -> list[dict]:
    """Classes of one finding ordered by scheme and id, without initializing an empty profile."""
    lines = _read_classes(data_dir, """SELECT finding_id, scheme, class_id, origin, criado_em
        FROM anaconda_finding_classes WHERE finding_id = ? ORDER BY scheme, class_id""", (finding_id,))
    return [dict(zip(("finding_id", "scheme", "class_id", "origin", "criado_em"), row)) for row in lines]


def classes_by_finding(data_dir: Path, finding_ids) -> dict[str, list[dict]]:
    """Map each labeled finding among finding_ids to its classes; unlabeled findings are absent."""
    result = {}
    for finding_id in dict.fromkeys(finding_ids):
        classes = finding_classes(data_dir, finding_id)
        if classes:
            result[finding_id] = classes
    return result


def findings_for_class(data_dir: Path, scheme: str, class_id: str) -> list[str]:
    """Finding ids labeled with one catalog class."""
    from .classes import normalize
    scheme, class_id = normalize(class_id, scheme)
    return [row[0] for row in _read_classes(data_dir, """SELECT finding_id FROM anaconda_finding_classes
        WHERE scheme = ? AND class_id = ? ORDER BY finding_id""", (scheme, class_id))]
