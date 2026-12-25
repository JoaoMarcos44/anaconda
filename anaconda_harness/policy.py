"""Persist repository scope policies in the local, profile-scoped ledger."""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
import json
import os
from pathlib import Path
import sqlite3
import subprocess
from threading import Event, Thread
import time
import unicodedata

from review_ledger.models import LedgerError
from review_ledger.storage import MIN_SQLITE_VERSION

from . import git_cache, ledger_schema
from .ledger import _store
from .ledger_store import damaged_database
from .snapshot import MAX_TREE_BYTES, MAX_TREE_ENTRIES, _environment, _git_executable, _scope


def _rules(value) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)):
        raise ValueError("scope rules must be a list of relative paths")
    return tuple(_scope(path) for path in value)


def _comparable(path: str) -> str:
    """One spelling for names that look alike: macOS may commit a decomposed accent, and Windows ignores case."""
    return path if path.isascii() and path.islower() else unicodedata.normalize(
        "NFC", unicodedata.normalize("NFC", path).casefold())


def _covers(rule: str, path: str) -> bool:
    return rule == "." or path == rule or path.startswith(rule + "/")


@dataclass(frozen=True)
class ScopePolicy:
    """Literal path selection; a policy alone does not authorize an audit."""

    allow: tuple[str, ...] = (".",)
    deny: tuple[str, ...] = ()
    allow_send: bool = True
    configured: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "allow", _rules(self.allow))
        object.__setattr__(self, "deny", _rules(self.deny))
        if type(self.allow_send) is not bool or type(self.configured) is not bool:
            raise ValueError("policy flags must be booleans")

    def includes(self, path: str) -> bool:
        """Match complete path components. An allowed path is exact; a denied one also covers its other spellings."""
        path = _scope(path)
        if not any(_covers(rule, path) for rule in self.allow):
            return False
        if not self.deny:
            return True
        path = _comparable(path)
        return not any(_covers(_comparable(rule), path) for rule in self.deny)

    def as_dict(self) -> dict:
        return {"allow": list(self.allow), "deny": list(self.deny),
                "allow_send": self.allow_send, "configured": self.configured}


def _repository(repository: Path) -> str:
    try:
        return os.path.normcase(str(Path(repository).resolve()))
    except (OSError, TypeError, ValueError, RuntimeError):
        raise ValueError("invalid repository path") from None


def _windows_tracked(repository: str, args: list[str], path: str, env: dict[str, str]) -> bool:
    """Bound a Git inventory and compare Unicode names using Windows case rules."""
    try:
        process = subprocess.Popen(
            [_git_executable(repository), "--no-pager", "-C", repository, *args], stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env,
        )
    except OSError:
        raise ValueError("could not verify whether the ledger is tracked") from None

    done = Event()
    found = False
    invalid = False
    folded_path = path.casefold()
    upper_path = path.upper()

    def read_output() -> None:
        nonlocal found, invalid
        pending = b""
        total = 0
        entries = 0
        try:
            while chunk := os.read(process.stdout.fileno(), 64 * 1024):
                total += len(chunk)
                if total > MAX_TREE_BYTES:
                    invalid = True
                    return
                records = (pending + chunk).split(b"\x00")
                pending = records.pop()
                for record in records:
                    entries += 1
                    if entries > MAX_TREE_ENTRIES:
                        invalid = True
                        return
                    name = record.decode("utf-8")
                    if name.casefold() == folded_path or name.upper() == upper_path:
                        found = True
                        return
            invalid = bool(pending)
        except (OSError, UnicodeError):
            invalid = True
        finally:
            done.set()

    reader = Thread(target=read_output, daemon=True)
    deadline = time.monotonic() + 10
    reader.start()
    try:
        if not done.wait(max(0, deadline - time.monotonic())) or invalid:
            raise ValueError("could not verify whether the ledger is tracked")
        if found:
            return True
        try:
            if process.wait(timeout=max(0, deadline - time.monotonic())):
                raise ValueError("could not verify whether the ledger is tracked")
        except subprocess.TimeoutExpired:
            raise ValueError("could not verify whether the ledger is tracked") from None
        return False
    finally:
        if process.poll() is None:
            process.kill()
        process.wait()
        reader.join()
        process.stdout.close()


def _ensure_untracked(store, repository: str) -> None:
    """Do not trust a ledger database supplied as part of a Git tree."""
    try:
        if store.path.stat().st_nlink > 1:
            raise ValueError("hard-linked ledger cannot contain a trusted policy")
    except FileNotFoundError:
        pass
    try:
        path = store.path.resolve().relative_to(Path(repository)).as_posix()
    except ValueError:
        return

    cache = git_cache.current()
    if cache is not None and cache.is_untracked(repository, path):
        return
    state = git_cache.head_state(Path(repository), index=True) if cache is not None else None
    _check_untracked(repository, path)
    if cache is not None:
        cache.keep_untracked(repository, path, state)


def _check_untracked(repository: str, path: str) -> None:
    env = _environment()

    def git(*args: str) -> subprocess.CompletedProcess:
        try:
            return subprocess.run(
                [_git_executable(repository), "--no-pager", "-C", repository, *args],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                env=env, timeout=10, check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise ValueError("could not verify whether the ledger is tracked") from None

    head = git("rev-parse", "--verify", "--quiet", "HEAD^{tree}")
    if head.returncode not in (0, 1):
        raise ValueError("could not verify whether the ledger is tracked")
    if os.name == "nt":
        if _windows_tracked(repository, ["ls-files", "--cached", "-z"], path, env):
            raise ValueError("tracked ledger cannot contain a trusted policy")
        if head.returncode == 0 and _windows_tracked(
            repository, ["ls-tree", "-r", "-z", "--name-only", "HEAD"], path, env,
        ):
            raise ValueError("tracked ledger cannot contain a trusted policy")
        return
    pathspec = ":(literal)" + path
    args = ["ls-files", "--cached", "--error-unmatch", "-z"]
    if head.returncode == 0:
        args.append("--with-tree=HEAD")
    indexed = git(*args, "--", pathspec)
    if indexed.returncode not in (0, 1):
        raise ValueError("could not verify whether the ledger is tracked")
    if indexed.stdout:
        raise ValueError("tracked ledger cannot contain a trusted policy")


def policy_for(data_dir: Path, repository: Path) -> ScopePolicy:
    """Read a policy without creating or initializing a missing ledger."""
    root = _repository(repository)
    store = _store(data_dir)
    if store.data_dir.is_symlink():
        raise LedgerError("unsafe_path", "Ledger data directory must not be a symlink")
    if store.path.is_symlink():
        raise LedgerError("unsafe_path", "Ledger database must not be a symlink")
    if not store.path.exists():
        return ScopePolicy()
    _ensure_untracked(store, root)
    if sqlite3.sqlite_version_info < MIN_SQLITE_VERSION:
        raise LedgerError("unsupported_sqlite", "SQLite 3.35 or newer is required")
    store._preflight_journal()
    try:
        with damaged_database(store.path), closing(sqlite3.connect(
            store.path.as_uri() + "?mode=ro", uri=True,
            timeout=store.busy_timeout_ms / 1000, isolation_level=None,
        )) as conn:
            conn.execute("PRAGMA query_only=ON")
            store._journal_mode(conn)
            conn.execute("BEGIN")
            try:
                store._checked_version(conn)
                table = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'anaconda_scope_policy'"
                ).fetchone()
                row = conn.execute(
                    "SELECT allow_json, deny_json, allow_send FROM anaconda_scope_policy WHERE repository = ?",
                    (root,),
                ).fetchone() if table else None
                if row is None:
                    return ScopePolicy()
                if type(row[2]) is not int or row[2] not in (0, 1):
                    raise ValueError("invalid stored policy flag")
                try:
                    return ScopePolicy(json.loads(row[0]), json.loads(row[1]), bool(row[2]), True)
                except (TypeError, json.JSONDecodeError, RecursionError) as exc:
                    raise ValueError("invalid stored scope policy") from exc
            finally:
                conn.rollback()
    except sqlite3.OperationalError as exc:
        code = "storage_busy" if "locked" in str(exc) or "busy" in str(exc) else "storage_error"
        raise LedgerError(code, "SQLite operation failed; retry a busy operation with the same request key") from exc


def set_policy(
    data_dir: Path, repository: Path, allowed: list[str], denied: list[str], allow_send: bool,
) -> ScopePolicy:
    """Atomically replace the trusted policy for a canonical repository path."""
    policy = ScopePolicy(allowed, denied, allow_send, True)
    root = _repository(repository)
    store = _store(data_dir)
    _ensure_untracked(store, root)
    with store.connect() as conn, store.transaction(conn):
        store._checked_version(conn)
        ledger_schema.migrate(conn, "policy")
        conn.execute("""INSERT INTO anaconda_scope_policy VALUES (?, ?, ?, ?)
            ON CONFLICT(repository) DO UPDATE SET allow_json = excluded.allow_json,
                deny_json = excluded.deny_json, allow_send = excluded.allow_send""",
            (root, json.dumps(policy.allow, ensure_ascii=False),
             json.dumps(policy.deny, ensure_ascii=False), int(policy.allow_send)))
    return policy
