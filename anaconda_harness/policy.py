"""Persist repository scope policies in the local, profile-scoped ledger."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import ntpath
import os
from pathlib import Path
import subprocess
from threading import Event, Thread
import time
import unicodedata

from review_ledger.models import LedgerError

from . import encrypted_fields, git_cache, ledger_schema, snapshot
from .integrity import digest, unique_object
from .ledger import _store
from .snapshot import MAX_TREE_BYTES, MAX_TREE_ENTRIES, _MAX_PATH_BYTES, _environment, _git_executable, _scope


def _private(value: str) -> bool:
    from .prompt_privacy import sensitive
    return value != "." and sensitive(value)


def _fingerprint(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class _PrivateRule:
    """Compare whole Git path components without retaining a sensitive rule in the profile."""

    depth: int
    sha256: str

    def __post_init__(self):
        if (type(self.depth) is not int or not 1 <= self.depth <= (_MAX_PATH_BYTES + 1) // 2
                or not isinstance(self.sha256, str) or len(self.sha256) != 64
                or not all(c in "0123456789abcdef" for c in self.sha256)):
            raise ValueError("invalid stored private path rule")

    def covers(self, path: str) -> bool:
        parts = path.split("/", self.depth)
        return len(parts) >= self.depth and _fingerprint("/".join(parts[:self.depth])) == self.sha256

    def stored(self) -> dict:
        return {"components": self.depth, "sha256": self.sha256}


def _load_rules(raw: str):
    rules = json.loads(raw, object_pairs_hook=unique_object)
    if not isinstance(rules, list):
        raise ValueError("invalid stored scope policy")
    for i, rule in enumerate(rules):
        if not isinstance(rule, dict):
            continue  # Plain paths, including older records, still go through _scope.
        if set(rule) != {"components", "sha256"}:
            raise ValueError("invalid stored private path rule")
        rules[i] = _PrivateRule(rule["components"], rule["sha256"])
    return rules


def _rules(value, *, deny: bool = False) -> tuple[str | _PrivateRule, ...]:
    if not isinstance(value, (list, tuple)):
        raise ValueError("scope rules must be a list of relative paths")
    rules = []
    for item in value:
        if isinstance(item, _PrivateRule):
            rules.append(item)
            continue
        path = _scope(item)
        if _private(path):
            rules.append(_PrivateRule(path.count("/") + 1, _fingerprint(_comparable(path) if deny else path)))
        else:
            rules.append(path)
    return tuple(rules)


def _comparable(path: str) -> str:
    """One spelling for names that look alike: macOS may commit a decomposed accent, and Windows ignores case."""
    return path if path.isascii() and path.islower() else unicodedata.normalize(
        "NFC", unicodedata.normalize("NFC", path).casefold())


def _covers(rule: str | _PrivateRule, path: str) -> bool:
    if isinstance(rule, _PrivateRule):
        return rule.covers(path)
    return rule == "." or path == rule or path.startswith(rule + "/")


@dataclass(frozen=True)
class ScopePolicy:
    """Literal path selection; a policy alone does not authorize an audit."""

    allow: tuple[str | _PrivateRule, ...] = (".",)
    deny: tuple[str | _PrivateRule, ...] = ()
    allow_send: bool = True
    configured: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "allow", _rules(self.allow))
        object.__setattr__(self, "deny", _rules(self.deny, deny=True))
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
        return not any(_covers(_comparable(rule) if isinstance(rule, str) else rule, path) for rule in self.deny)

    def as_dict(self) -> dict:
        def shown(paths):
            return [path if isinstance(path, str) else "[caminho oculto]" for path in paths]

        return {"allow": shown(self.allow), "deny": shown(self.deny),
                "allow_send": self.allow_send, "configured": self.configured}

    def evidence(self) -> dict:
        """Record changes to hidden rules in audits and investigation baselines."""
        preview = self.as_dict()
        binding = self.binding()
        if preview != binding:
            preview["path_binding_sha256"] = digest(binding)
        return preview

    def binding(self) -> dict:
        """Different hidden paths still require different confirmations."""
        def stored(paths):
            return [path if isinstance(path, str) else path.stored() for path in paths]

        return {"allow": stored(self.allow), "deny": stored(self.deny),
                "allow_send": self.allow_send, "configured": self.configured}


def _resolved_repository(repository: Path) -> str:
    try:
        return str(Path(repository).resolve())
    except (OSError, TypeError, ValueError, RuntimeError):
        raise ValueError("invalid repository path") from None


def _repository(repository: Path) -> str:
    return os.path.normcase(_resolved_repository(repository))


def _hidden_root(root: str) -> str:
    return "sha256:" + _fingerprint(root)


def repository_keys(resolved: str) -> tuple[str, str]:
    """Check both recorded forms even when Windows case normalization obscures a sensitive name."""
    # A sealed report can still name its original Windows folder on a Linux machine, or vice versa.
    root = ntpath.normcase(resolved) if ntpath.splitdrive(resolved)[0] else resolved
    return root, _hidden_root(root)


def repository_key(resolved: str) -> str:
    """The on-disk identity of a resolved folder, including after a profile move."""
    root, hidden = repository_keys(resolved)
    if _private(resolved) or resolved != root and _private(root):
        return hidden
    return root


def require_current_project(conn, resolved: str) -> None:
    """An adopted history still references its former name in sealed reports."""
    from .moved_profile import moves
    names = repository_keys(resolved)
    aliases = moves(conn)
    if any(aliases.get(name, name) not in names for name in names):
        raise ValueError("This repository differs from the project adopted in this profile. "
                         "Open the moved folder or use a separate profile.")


def _record(conn, root: str):
    # Canonical paths are absolute, so the private key cannot collide with a literal one.
    key = _hidden_root(root)
    rows = conn.execute(
        "SELECT repository, allow_json, deny_json, allow_send FROM anaconda_scope_policy WHERE repository IN (?, ?)",
        (root, key),
    ).fetchall()
    if len(rows) > 1:
        raise ValueError("ambiguous stored scope policy")
    return key, rows[0] if rows else None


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
    with store.read_only() as conn:
        conn.execute("BEGIN")
        try:
            store._checked_version(conn)
            require_current_project(conn, root)
            table = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'anaconda_scope_policy'"
            ).fetchone()
            row = _record(conn, root)[1] if table else None
            if row is None:
                return ScopePolicy()
            _, allow, deny, send = row
            if type(send) is not int or send not in (0, 1):
                raise ValueError("invalid stored policy flag")
            # The repository key changes when an operator adopts a moved project.
            allow = encrypted_fields.unseal(conn, "anaconda_scope_policy.allow_json", (), allow)
            deny = encrypted_fields.unseal(conn, "anaconda_scope_policy.deny_json", (), deny)
            try:
                return ScopePolicy(_load_rules(allow), _load_rules(deny), bool(send), True)
            except (TypeError, ValueError, RecursionError):
                # A JSON exception can retain the entire document or a duplicate sensitive key.
                pass
            raise ValueError("invalid stored scope policy")
        finally:
            conn.rollback()


def permitted_inventory(data_dir: Path, location: Path, scope: str, *, include_config: bool = False) -> snapshot.Inventory:
    """Use the root's policy while keeping the selected directory as the inventory boundary."""
    root = snapshot.repository_root(location)
    policy = policy_for(data_dir, root)
    index = snapshot.inventory(location, scope, permits=policy.includes, include_config=include_config)
    if index.repo != root:
        raise ValueError("A raiz Git mudou durante a seleção. Repita a operação.")
    return index


def set_policy(
    data_dir: Path, repository: Path, allowed: list[str], denied: list[str], allow_send: bool,
) -> ScopePolicy:
    """Atomically replace the trusted policy for a canonical repository path."""
    policy = ScopePolicy(allowed, denied, allow_send, True)
    resolved = _resolved_repository(repository)
    root = os.path.normcase(resolved)
    key = repository_key(resolved)
    binding = policy.binding()
    store = _store(data_dir)
    _ensure_untracked(store, root)
    with store.connect() as conn, store.transaction(conn):
        store._checked_version(conn)
        require_current_project(conn, resolved)
        ledger_schema.migrate(conn, "policy")
        hidden, existing = _record(conn, root)
        # An older profile can still use the original absolute path. Migrate on write only.
        if existing and existing[0] == hidden:
            key = hidden
        elif existing and key == hidden:
            conn.execute("UPDATE anaconda_scope_policy SET repository = ? WHERE repository = ?", (hidden, root))
        store.remember_private_project(conn, resolved, key)
        allow = json.dumps(binding["allow"], ensure_ascii=False)
        deny = json.dumps(binding["deny"], ensure_ascii=False)
        conn.execute("""INSERT INTO anaconda_scope_policy VALUES (?, ?, ?, ?)
            ON CONFLICT(repository) DO UPDATE SET allow_json = excluded.allow_json,
                deny_json = excluded.deny_json, allow_send = excluded.allow_send""",
            (key, encrypted_fields.seal(conn, "anaconda_scope_policy.allow_json", (), allow),
             encrypted_fields.seal(conn, "anaconda_scope_policy.deny_json", (), deny), int(policy.allow_send)))
    return policy
