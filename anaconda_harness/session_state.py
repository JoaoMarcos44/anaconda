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
from .languages import language_for
from .ledger import _store
from .ledger_store import damaged_database
from .privacy import privacy_flags
from .reader import _safe_path
from .review import validate_settings


def _validate(scope: str, budget_tokens: int, audit_id: str | None, slice_line: int | None) -> str:
    scope = snapshot._scope(scope)
    if slice_line is not None and (type(slice_line) is not int or not 1 <= slice_line < 2**63
                                   or not language_for(scope)):
        raise ValueError("invalid checkpoint slice")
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
            raise ValueError("A pasta ou arquivo do escopo não existe ou está indisponível no último commit (HEAD).") from exc
    return commit


def _investigation(data_dir: Path, repo: Path, scope: str, investigation_id: str):
    from .investigations import resume as resume_investigation

    case = resume_investigation(data_dir, repo, investigation_id)
    if case["scope"] != scope:
        raise ValueError("investigation scope differs from checkpoint scope")
    return case


def _valid_page(data_dir: Path, location: Path, root: Path, scope: str, page, commit: str) -> dict | None:
    if not isinstance(page, dict) or page.get("commit") != commit:
        return None
    path, line = page.get("path"), page.get("next_line")
    if not isinstance(path, str) or type(line) is not int or not 1 <= line < 2**63:
        return None
    try:
        if path == "[caminho oculto]" or _safe_path(path) != path or path == ".":
            return None
        if scope != "." and path != scope and not path.startswith(scope + "/"):
            return None
        if not (root / path).is_relative_to(location) or not policy.policy_for(data_dir, root).includes(path):
            return None
    except ValueError:
        return None
    return {"path": path, "next_line": line, "commit": commit}


def _valid_objective(text: object) -> bool:
    return (isinstance(text, str) and 0 < len(text) <= 240 and text == text.strip()
            and text.isprintable() and not privacy_flags({"objective": text}))


def checkpoint(data_dir: Path, repo: Path, scope: str, model: str, budget_tokens: int,
               *, audit_id: str | None = None, blue: bool = False, provider: str = "codex",
               skill: str | None = None, slice_line: int | None = None, use_sources: bool = True,
               include_config: bool = False, investigation_id: str | None = None,
               page: dict | None = None, objective: str | None = None) -> dict:
    """Save local state and an optional operator objective. An empty objective clears it."""
    if objective not in (None, "") and not _valid_objective(objective):
        raise ValueError("Use um objetivo local de até 240 caracteres em uma linha, sem dados sensíveis.")
    scope = _validate(scope, budget_tokens, audit_id, slice_line)
    validate_settings(provider, model, blue, skill)
    if type(include_config) is not bool:
        raise ValueError("include_config must be a boolean")
    if type(use_sources) is not bool:
        raise ValueError("use_sources must be a boolean")
    location, root, env, deadline = _repository(repo)
    _check_scope(data_dir, location, root, scope)
    commit = _head(root, scope, env, deadline)
    if investigation_id is not None:
        _investigation(data_dir, location, scope, investigation_id)
    updated_at = now()
    store = _store(data_dir)
    policy._ensure_untracked(store, policy._repository(root))
    with store.connect() as conn, store.transaction(conn):
        store._checked_version(conn)
        # Hold the writer lock while rechecking a policy that could have changed.
        _check_scope(data_dir, location, root, scope)
        if investigation_id is not None:
            from .investigations import _access, _row

            case = _row(conn, investigation_id)
            _access(case, location, root)
            if case["scope"] != scope:
                raise ValueError("investigation scope differs from checkpoint scope")
        page = _valid_page(data_dir, location, root, scope, page, commit)
        conn.execute("""CREATE TABLE IF NOT EXISTS anaconda_session_state (
            repository TEXT PRIMARY KEY, commit_id TEXT NOT NULL, scope TEXT NOT NULL,
            model TEXT NOT NULL, budget_tokens INTEGER NOT NULL, audit_id TEXT,
            updated_at TEXT NOT NULL, blue INTEGER NOT NULL DEFAULT 0,
            provider TEXT NOT NULL DEFAULT 'codex', skill TEXT, slice_line INTEGER,
            use_sources INTEGER NOT NULL DEFAULT 1, include_config INTEGER NOT NULL DEFAULT 0,
            investigation_id TEXT, read_path TEXT, read_next_line INTEGER, objective TEXT
        )""")
        columns = {row[1] for row in conn.execute("PRAGMA table_info(anaconda_session_state)")}
        if "blue" not in columns:
            conn.execute("ALTER TABLE anaconda_session_state ADD COLUMN blue INTEGER NOT NULL DEFAULT 0")
        if "provider" not in columns:
            conn.execute("ALTER TABLE anaconda_session_state ADD COLUMN provider TEXT NOT NULL DEFAULT 'codex'")
        if "skill" not in columns:
            conn.execute("ALTER TABLE anaconda_session_state ADD COLUMN skill TEXT")
        if "slice_line" not in columns:
            conn.execute("ALTER TABLE anaconda_session_state ADD COLUMN slice_line INTEGER")
        if "include_config" not in columns:
            conn.execute("ALTER TABLE anaconda_session_state ADD COLUMN include_config INTEGER NOT NULL DEFAULT 0")
        if "use_sources" not in columns:
            conn.execute("ALTER TABLE anaconda_session_state ADD COLUMN use_sources INTEGER NOT NULL DEFAULT 1")
        if "investigation_id" not in columns:
            conn.execute("ALTER TABLE anaconda_session_state ADD COLUMN investigation_id TEXT")
        if "read_path" not in columns:
            conn.execute("ALTER TABLE anaconda_session_state ADD COLUMN read_path TEXT")
        if "read_next_line" not in columns:
            conn.execute("ALTER TABLE anaconda_session_state ADD COLUMN read_next_line INTEGER")
        if "objective" not in columns:
            conn.execute("ALTER TABLE anaconda_session_state ADD COLUMN objective TEXT")
        conn.execute("""INSERT INTO anaconda_session_state
            (repository, commit_id, scope, model, budget_tokens, audit_id, updated_at,
             blue, provider, skill, slice_line, use_sources, include_config, investigation_id, read_path, read_next_line,
             objective)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(repository) DO UPDATE SET commit_id=excluded.commit_id,
                scope=excluded.scope, model=excluded.model, budget_tokens=excluded.budget_tokens,
                audit_id=excluded.audit_id, updated_at=excluded.updated_at, blue=excluded.blue,
                provider=excluded.provider, skill=excluded.skill, slice_line=excluded.slice_line,
                use_sources=excluded.use_sources, include_config=excluded.include_config,
                investigation_id=excluded.investigation_id, read_path=excluded.read_path,
                read_next_line=excluded.read_next_line,
                objective=CASE WHEN ? AND commit_id=excluded.commit_id AND scope=excluded.scope
                                    AND investigation_id IS excluded.investigation_id
                               THEN objective ELSE excluded.objective END""",
            (policy._repository(root), commit, scope, model, budget_tokens, audit_id, updated_at,
             int(blue), provider, skill, slice_line, int(use_sources), int(include_config), investigation_id,
             page["path"] if page else None, page["next_line"] if page else None,
             objective or None, objective is None))
    return {"commit": commit, "scope": scope, "model": model, "budget_tokens": budget_tokens,
            "audit_id": audit_id, "updated_at": updated_at, "blue": blue, "provider": provider, "skill": skill,
            **({"include_config": True} if include_config else {}), "use_sources": use_sources,
            **({"slice_line": slice_line} if slice_line is not None else {}),
            **({"investigation_id": investigation_id} if investigation_id is not None else {})}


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
        with damaged_database(store.path), closing(sqlite3.connect(
                store.path.as_uri() + "?mode=ro", uri=True, timeout=store.busy_timeout_ms / 1000,
                isolation_level=None)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only=ON")
            store._journal_mode(conn)
            conn.execute("BEGIN")
            try:
                store._checked_version(conn)
                exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                                      "AND name='anaconda_session_state'").fetchone()
                row = conn.execute("SELECT * FROM anaconda_session_state WHERE repository=?",
                                   (policy._repository(root),)).fetchone() if exists else None
            finally:
                conn.rollback()
    except sqlite3.OperationalError as exc:
        code = "storage_busy" if "locked" in str(exc) or "busy" in str(exc) else "storage_error"
        raise LedgerError(code, "SQLite operation failed") from exc
    if row is None:
        raise ValueError("no session checkpoint for this repository")
    if not {"commit_id", "scope", "model", "budget_tokens", "audit_id", "updated_at"}.issubset(row.keys()):
        raise ValueError("invalid checkpoint columns")
    commit, scope, model = row["commit_id"], row["scope"], row["model"]
    budget_tokens, audit_id, updated_at = row["budget_tokens"], row["audit_id"], row["updated_at"]
    blue = row["blue"] if "blue" in row.keys() else 0
    provider = row["provider"] if "provider" in row.keys() else "codex"
    skill = row["skill"] if "skill" in row.keys() else None
    slice_line = row["slice_line"] if "slice_line" in row.keys() else None
    investigation_id = row["investigation_id"] if "investigation_id" in row.keys() else None
    if investigation_id is not None:
        from .investigations import _id

        _id(investigation_id, "investigation ID")
    include_config = row["include_config"] if "include_config" in row.keys() else 0
    if type(include_config) is not int or include_config not in (0, 1):
        raise ValueError("invalid checkpoint include_config flag")
    use_sources = row["use_sources"] if "use_sources" in row.keys() else 1
    if type(use_sources) is not int or use_sources not in (0, 1):
        raise ValueError("invalid checkpoint use_sources flag")
    if not isinstance(commit, str) or not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", commit):
        raise ValueError("invalid checkpoint commit")
    if _validate(scope, budget_tokens, audit_id, slice_line) != scope:
        raise ValueError("invalid checkpoint scope")
    try:
        timestamp = datetime.fromisoformat(updated_at) if len(updated_at) <= 64 else None
        if timestamp is None or timestamp.utcoffset() != timedelta(0):
            raise ValueError
    except (TypeError, ValueError):
        raise ValueError("invalid checkpoint timestamp") from None
    if type(blue) is not int or blue not in (0, 1):
        raise ValueError("invalid checkpoint blue flag")
    if provider == "claude":
        # Preserve the stored destination for inspection without re-routing an old approval.
        if blue:
            raise ValueError("invalid checkpoint blue flag")
        validate_settings("codex", model, False, skill)
    else:
        validate_settings(provider, model, bool(blue), skill)
    return {"commit": commit, "scope": scope, "model": model, "budget_tokens": budget_tokens,
            "audit_id": audit_id, "updated_at": updated_at, "blue": bool(blue), "provider": provider, "skill": skill,
            **({"include_config": True} if include_config else {}), "use_sources": bool(use_sources),
            **({"slice_line": slice_line} if slice_line is not None else {}),
            **({"investigation_id": investigation_id} if investigation_id is not None else {}),
            **({"_objective": row["objective"]} if "objective" in row.keys() else {}),
            **({"_page": {"path": row["read_path"], "next_line": row["read_next_line"], "commit": commit}}
               if "read_path" in row.keys() and "read_next_line" in row.keys() else {})}


def resume(data_dir: Path, repo: Path) -> dict:
    """Restore metadata locally after rechecking the repository and current policy."""
    location, root, env, deadline = _repository(repo)
    state = _read(data_dir, root)
    _check_scope(data_dir, location, root, state["scope"])
    current = _head(root, state["scope"], env, deadline)
    page = state.pop("_page", None)
    objective = state.pop("_objective", None)
    result = {**state, "current_commit": current, "stale": current != state["commit"]}
    if location != root and result["audit_id"] is not None:
        from .inspection import OutsideAuthorizedDirectory, repository_report

        try:
            repository_report(data_dir, root, result["audit_id"], directory=location)
        except OutsideAuthorizedDirectory:
            result["audit_id"] = None
    if not result["stale"]:
        page = _valid_page(data_dir, location, root, state["scope"], page, current)
        if page:
            result["page"] = page
    if investigation_id := state.get("investigation_id"):
        case = _investigation(data_dir, location, state["scope"], investigation_id)
        result.update(investigation_status=case["status"], investigation_stale=case["stale"],
                      investigation_stale_reasons=case["stale_reasons"])
        if not case["stale"]:
            if case["status"] == "completed":
                result["investigation_completion_reason"] = case.get("completion_reason", "")
            elif case["status"] in {"active", "paused"}:
                result.update(investigation_hypothesis=case.get("hypothesis", ""),
                              investigation_next_action=case.get("next_action", ""))
    if not result["stale"] and not result.get("investigation_stale") and _valid_objective(objective):
        result["objective"] = objective
    return result
