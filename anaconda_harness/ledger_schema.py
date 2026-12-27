"""Tables of the local ledger, as numbered migrations for each group of records.

A group is created the first time it is written. `migrate` runs the steps a database does not have yet and records
the version in the same transaction, so a new column needs one new step at the end of its group and no other change.
Never edit or reorder a published step. A database from before the version table starts at zero, so every step must
accept the tables it creates or changes already being there.
"""
from __future__ import annotations

from typing import NamedTuple

from review_ledger.models import LedgerError


class _Column(NamedTuple):
    """Add a column to a table that may already have it."""
    table: str
    name: str
    declaration: str

    def __call__(self, conn) -> None:
        if self.name not in {row[1] for row in conn.execute(f"PRAGMA table_info({self.table})")}:
            conn.execute(f"ALTER TABLE {self.table} ADD COLUMN {self.name} {self.declaration}")


Step = str | _Column

_AUDITS = (
    """CREATE TABLE IF NOT EXISTS anaconda_audits (
        audit_id TEXT PRIMARY KEY,
        report_json TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS anaconda_audit_seals (
        audit_id TEXT PRIMARY KEY REFERENCES anaconda_audits(audit_id),
        root TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS anaconda_attempts (
        attempt_id TEXT PRIMARY KEY,
        selection_id TEXT NOT NULL,
        commit_oid TEXT NOT NULL,
        provider TEXT NOT NULL,
        model TEXT NOT NULL,
        started_at TEXT NOT NULL,
        finished_at TEXT,
        state TEXT NOT NULL CHECK (state IN ('started','completed','failed','interrupted','refused')),
        audit_id TEXT UNIQUE REFERENCES anaconda_audits(audit_id),
        CHECK ((state = 'started') = (finished_at IS NULL)),
        CHECK ((state = 'completed') = (audit_id IS NOT NULL))
    )""",
    """CREATE TABLE IF NOT EXISTS anaconda_provider_receipts (
        receipt_id TEXT PRIMARY KEY,
        audit_attempt_id TEXT UNIQUE REFERENCES anaconda_attempts(attempt_id),
        started_at TEXT NOT NULL,
        data_json TEXT NOT NULL
    )""",
    """CREATE INDEX IF NOT EXISTS anaconda_receipts_by_start ON anaconda_provider_receipts(started_at)""",
    """CREATE TABLE IF NOT EXISTS anaconda_findings (
        finding_id TEXT PRIMARY KEY,
        identity_json TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS anaconda_audit_findings (
        audit_id TEXT NOT NULL REFERENCES anaconda_audits(audit_id),
        finding_id TEXT NOT NULL REFERENCES anaconda_findings(finding_id),
        position INTEGER NOT NULL CHECK (position >= 0),
        finding_json TEXT NOT NULL,
        PRIMARY KEY (audit_id, finding_id),
        UNIQUE (audit_id, position)
    )""",
    """CREATE INDEX IF NOT EXISTS anaconda_audit_findings_by_finding
        ON anaconda_audit_findings(finding_id)""",
    """CREATE TABLE IF NOT EXISTS anaconda_coverage (
        repository TEXT NOT NULL,
        path TEXT NOT NULL,
        digest TEXT NOT NULL,
        PRIMARY KEY (repository, path)
    )""",
    """CREATE TABLE IF NOT EXISTS anaconda_git_blobs (
        repository TEXT NOT NULL,
        path TEXT NOT NULL,
        oid TEXT NOT NULL,
        digest TEXT NOT NULL,
        PRIMARY KEY (repository, path)
    )""",
    """CREATE TABLE IF NOT EXISTS anaconda_patches (
        id TEXT PRIMARY KEY,
        criado_em TEXT NOT NULL,
        commit_base TEXT NOT NULL,
        pedido_sha256 TEXT NOT NULL,
        diff_sha256 TEXT,
        arquivos TEXT NOT NULL,
        estado TEXT NOT NULL CHECK (estado IN ('PROPOSTO','VALIDADO','REJEITADO','APLICADO','DESCARTADO')),
        recibo_provedor TEXT,
        desfechos TEXT,
        motivo TEXT,
        transicoes TEXT NOT NULL,
        selo TEXT NOT NULL
    )""",
)

_CLAIMS = (
    """CREATE TABLE IF NOT EXISTS anaconda_claim_records (
        audit_id TEXT NOT NULL REFERENCES anaconda_audits(audit_id), record_key TEXT NOT NULL,
        record_json TEXT NOT NULL, PRIMARY KEY(audit_id, record_key)
    )""",
)

_FINDING_EVENTS = (
    """CREATE TABLE IF NOT EXISTS anaconda_finding_events (
        sequence INTEGER PRIMARY KEY,
        finding_id TEXT NOT NULL REFERENCES anaconda_findings(finding_id),
        from_state TEXT NOT NULL,
        to_state TEXT NOT NULL,
        note TEXT NOT NULL,
        timestamp TEXT NOT NULL
    )""",
    """CREATE INDEX IF NOT EXISTS anaconda_finding_events_by_finding
        ON anaconda_finding_events(finding_id, sequence)""",
)

_INVESTIGATIONS = (
    """CREATE TABLE IF NOT EXISTS anaconda_investigations (
        investigation_id TEXT PRIMARY KEY, repository TEXT NOT NULL, state_json TEXT NOT NULL
    )""",
    """CREATE INDEX IF NOT EXISTS anaconda_investigations_repo
        ON anaconda_investigations(repository)""",
    """CREATE TABLE IF NOT EXISTS anaconda_investigation_revisions (
        investigation_id TEXT NOT NULL REFERENCES anaconda_investigations(investigation_id),
        revision INTEGER NOT NULL, request_id TEXT NOT NULL, event_json TEXT NOT NULL,
        recorded_at TEXT NOT NULL, checkpoint_json TEXT NOT NULL, PRIMARY KEY(investigation_id, revision),
        UNIQUE(investigation_id, request_id)
    )""",
)

_POLICY = (
    """CREATE TABLE IF NOT EXISTS anaconda_scope_policy (
        repository TEXT PRIMARY KEY,
        allow_json TEXT NOT NULL,
        deny_json TEXT NOT NULL,
        allow_send INTEGER NOT NULL CHECK (allow_send IN (0, 1))
    )""",
)

_CLASSES = (
    """CREATE TABLE IF NOT EXISTS anaconda_finding_classes (
        finding_id TEXT NOT NULL REFERENCES anaconda_findings(finding_id),
        scheme TEXT NOT NULL CHECK (scheme IN ('cwe','capec','vrt')),
        class_id TEXT NOT NULL,
        origin TEXT NOT NULL CHECK (origin IN ('lente','humano')),
        criado_em TEXT NOT NULL,
        PRIMARY KEY (finding_id, scheme, class_id)
    )""",
    """CREATE INDEX IF NOT EXISTS anaconda_finding_classes_by_class
        ON anaconda_finding_classes(scheme, class_id)""",
)

_SESSION = (
    """CREATE TABLE IF NOT EXISTS anaconda_session_state (
        repository TEXT PRIMARY KEY, commit_id TEXT NOT NULL, scope TEXT NOT NULL,
        model TEXT NOT NULL, budget_tokens INTEGER NOT NULL, audit_id TEXT,
        updated_at TEXT NOT NULL
    )""",
    *(_Column("anaconda_session_state", *column) for column in (
        ("blue", "INTEGER NOT NULL DEFAULT 0"),
        ("provider", "TEXT NOT NULL DEFAULT 'codex'"),
        ("skill", "TEXT"),
        ("slice_line", "INTEGER"),
        ("include_config", "INTEGER NOT NULL DEFAULT 0"),
        ("use_sources", "INTEGER NOT NULL DEFAULT 1"),
        ("investigation_id", "TEXT"),
        ("read_path", "TEXT"),
        ("read_next_line", "INTEGER"),
        ("objective", "TEXT"),
        ("sources_declined", "INTEGER NOT NULL DEFAULT 0"),
    )),
)

MIGRATIONS: dict[str, tuple[Step, ...]] = {
    "audits": _AUDITS, "claims": _CLAIMS, "finding_events": _FINDING_EVENTS, "investigations": _INVESTIGATIONS,
    "policy": _POLICY, "classes": _CLASSES, "session": _SESSION,
}


def writable_version(conn, group: str) -> int:
    """Check a recorded version before changing rows, even when no migration is needed."""
    row = conn.execute("SELECT version FROM anaconda_schema_versions WHERE component = ?", (group,)).fetchone()
    version = row[0] if row else 0
    if type(version) is not int or version < 0:
        raise LedgerError("storage_corrupt", "O registro de versão do histórico está danificado. Restaure uma cópia do perfil.")
    if version > len(MIGRATIONS[group]):
        raise LedgerError("newer_schema", "Este histórico foi gravado por uma versão mais nova do ANACONDA. "
                                          "Execute anaconda update antes de gravar nele.")
    return version


def migrate(conn, group: str) -> None:
    """Bring one group of tables up to date. The caller holds the write transaction."""
    steps = MIGRATIONS[group]
    conn.execute("""CREATE TABLE IF NOT EXISTS anaconda_schema_versions (
        component TEXT PRIMARY KEY, version INTEGER NOT NULL CHECK (version >= 0)
    )""")
    version = writable_version(conn, group)
    if version == len(steps):
        return
    for step in steps[version:]:
        if isinstance(step, str):
            conn.execute(step)
        else:
            step(conn)
    conn.execute("""INSERT INTO anaconda_schema_versions (component, version) VALUES (?, ?)
        ON CONFLICT(component) DO UPDATE SET version = excluded.version""", (group, len(steps)))
