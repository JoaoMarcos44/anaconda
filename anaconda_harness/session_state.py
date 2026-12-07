"""Local operator checkpoints; restoring never starts or promotes a review."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
import re
import sqlite3
import time

from review_ledger.models import LedgerError
from review_ledger.storage import MIN_SQLITE_VERSION, now

from . import policy, snapshot
from .ledger import _store


def _validate(scope: str, model: str, budget_tokens: int, audit_id: str | None) -> str:
    scope = snapshot._scope(scope)
    if not isinstance(model, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,119}", model):
        raise ValueError("invalid model identifier")
    if type(budget_tokens) is not int or not 0 <= budget_tokens < 2**63:
        raise ValueError("budget must be a nonnegative SQLite integer")
    if audit_id is not None and (not isinstance(audit_id, str) or not audit_id.strip()
                                 or len(audit_id) > 128 or "\x00" in audit_id):
        raise ValueError("invalid audit ID")
    return scope


def _repository(repo: Path):
    env = snapshot._environment()
    deadline = time.monotonic() + snapshot.TIMEOUT_SECONDS
    location, root = snapshot._repository(repo, env, deadline)
    return location, root, env, deadline


def _check_scope(data_dir: Path, location: Path, root: Path, scope: str) -> None:
    if not (root / scope).is_relative_to(location):
        raise ValueError("scope exceeds the requested repository directory")
    if not policy.policy_for(data_dir, root).includes(scope):
        raise ValueError("scope is not permitted by repository policy")


def _head(root: Path, scope: str, env: dict[str, str], deadline: float) -> str:
    raw = snapshot._run(root, ["rev-parse", "--verify", "HEAD^{commit}"], env, deadline).strip()
    if not snapshot._OBJECT_ID.fullmatch(raw):
        raise ValueError("invalid HEAD commit")
    commit = raw.decode("ascii")
    if scope != ".":
        try:
            snapshot._run(root, ["cat-file", "-e", f"{commit}:{scope}"], env, deadline)
        except ValueError as exc:
            raise ValueError("scope is absent or unavailable in HEAD") from exc
    return commit


def checkpoint(data_dir: Path, repo: Path, scope: str, model: str, budget_tokens: int,
               *, audit_id: str | None = None) -> dict:
    """Atomically replace one repository's operator state without saving source text."""
    scope = _validate(scope, model, budget_tokens, audit_id)
    location, root, env, deadline = _repository(repo)
    _check_scope(data_dir, location, root, scope)
    commit = _head(root, scope, env, deadline)
    updated_at = now()
    store = _store(data_dir)
    policy._ensure_untracked(store, policy._repository(root))
    with store.connect() as conn, store.transaction(conn):
        store._checked_version(conn)
        # Hold the writer lock while rechecking a policy that could have changed.
        _check_scope(data_dir, location, root, scope)
        conn.execute("""CREATE TABLE IF NOT EXISTS anaconda_session_state (
            repository TEXT PRIMARY KEY, commit_id TEXT NOT NULL, scope TEXT NOT NULL,
            model TEXT NOT NULL, budget_tokens INTEGER NOT NULL, audit_id TEXT,
            updated_at TEXT NOT NULL
        )""")
        conn.execute("""INSERT INTO anaconda_session_state VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(repository) DO UPDATE SET commit_id=excluded.commit_id,
                scope=excluded.scope, model=excluded.model, budget_tokens=excluded.budget_tokens,
                audit_id=excluded.audit_id, updated_at=excluded.updated_at""",
            (policy._repository(root), commit, scope, model, budget_tokens, audit_id, updated_at))
    return {"commit": commit, "scope": scope, "model": model, "budget_tokens": budget_tokens,
            "audit_id": audit_id, "updated_at": updated_at}


def _read(data_dir: Path, root: Path) -> dict:
    store = _store(data_dir)
    if store.data_dir.is_symlink() or store.path.is_symlink():
        raise LedgerError("unsafe_path", "Ledger path must not be a symlink")
    if not store.path.exists():
        raise ValueError("no session checkpoint for this repository")
    policy._ensure_untracked(store, policy._repository(root))
    if sqlite3.sqlite_version_info < MIN_SQLITE_VERSION:
        raise LedgerError("unsupported_sqlite", "SQLite 3.35 or newer is required")
    store._preflight_journal()
    try:
        with closing(sqlite3.connect(store.path.as_uri() + "?mode=ro", uri=True,
                                     timeout=store.busy_timeout_ms / 1000, isolation_level=None)) as conn:
            conn.execute("PRAGMA query_only=ON")
            store._journal_mode(conn)
            conn.execute("BEGIN")
            try:
                store._checked_version(conn)
                exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                                      "AND name='anaconda_session_state'").fetchone()
                row = conn.execute("SELECT commit_id, scope, model, budget_tokens, audit_id, updated_at "
                                   "FROM anaconda_session_state WHERE repository=?",
                                   (policy._repository(root),)).fetchone() if exists else None
            finally:
                conn.rollback()
    except sqlite3.OperationalError as exc:
        code = "storage_busy" if "locked" in str(exc) or "busy" in str(exc) else "storage_error"
        raise LedgerError(code, "SQLite operation failed") from exc
    if row is None:
        raise ValueError("no session checkpoint for this repository")
    commit, scope, model, budget_tokens, audit_id, updated_at = row
    if not isinstance(commit, str) or not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", commit):
        raise ValueError("invalid checkpoint commit")
    if _validate(scope, model, budget_tokens, audit_id) != scope:
        raise ValueError("invalid checkpoint scope")
    try:
        timestamp = datetime.fromisoformat(updated_at) if len(updated_at) <= 64 else None
        if timestamp is None or timestamp.utcoffset() != timedelta(0):
            raise ValueError
    except (TypeError, ValueError):
        raise ValueError("invalid checkpoint timestamp") from None
    return {"commit": commit, "scope": scope, "model": model, "budget_tokens": budget_tokens,
            "audit_id": audit_id, "updated_at": updated_at}


def resume(data_dir: Path, repo: Path) -> dict:
    """Restore metadata locally after rechecking the repository and current policy."""
    location, root, env, deadline = _repository(repo)
    state = _read(data_dir, root)
    _check_scope(data_dir, location, root, state["scope"])
    current = _head(root, state["scope"], env, deadline)
    return {**state, "current_commit": current, "stale": current != state["commit"]}
