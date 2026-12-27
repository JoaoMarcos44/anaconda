"""Continue with the local history after the project folder was moved, renamed or copied.

The ledger belongs to one folder, and a database that came inside somebody else's project must not decide anything here.
So nothing is adopted alone: the person sees where the history came from and says yes. Saved reports are sealed and keep
the old path, and ``current`` tells the comparisons which folder it is now.
"""
from __future__ import annotations

from contextlib import suppress
import json
import ntpath
import os
from pathlib import Path
import posixpath
import sqlite3
from typing import NamedTuple

from review_ledger.models import LedgerError
from review_ledger.storage import Store

from . import encrypted_fields, ledger_schema, policy
from .integrity import unique_object
from .ledger_store import (
    WINDOWS_FOLDER, _has_table, _missing, _store, profile_key, storage_failure, valid_profile_key, windows_folder_key,
)
from .privacy import display_path
from .snapshot import repository_root

_MOVES = "anaconda_moved_from"
_BY_FOLDER = ("anaconda_scope_policy", "anaconda_session_state", "anaconda_coverage", "anaconda_git_blobs")


class Origin(NamedTuple):
    base: str  # the folder that held the history, or "" when nothing in it tells
    repositories: tuple[str, ...]


class _DamagedHistory(ValueError):
    """An incomplete map cannot establish which project a record belongs to."""


def _valid_folder(path) -> bool:
    if not isinstance(path, str) or "\x00" in path:
        return False
    if path.startswith("sha256:"):
        return valid_profile_key(path[7:])
    try:
        path.encode("utf-8")
    except UnicodeError:
        return False
    return _flavor(path).isabs(path)


def _repositories(conn) -> tuple[str, ...]:
    """The project folders in the history, the ones with their own spelling first."""
    found: dict[str, str] = {}
    current = moves(conn)

    def keep(path):
        if not _valid_folder(path):
            raise _DamagedHistory
        # Prefer the actual spelling in a report over a lowercase Windows policy key.
        found.setdefault(_flavor(path).normcase(path), path)

    def original(path):
        # Reports and cases keep the original name even when the next move starts at a hidden root.
        if isinstance(path, str):
            keep(current.get(_flavor(path).normcase(path), path))

    if _has_table(conn, "anaconda_audits"):
        # A project might have only an older sealed report, without policy, checkpoint or coverage.
        rows = conn.execute("SELECT audit_id, report_json FROM anaconda_audits ORDER BY rowid DESC")
        for audit_id, raw in rows:
            raw = encrypted_fields.unseal(conn, "anaconda_audits.report_json", (audit_id,), raw)
            try:
                path = json.loads(raw)["repository"]
            except (ValueError, TypeError, KeyError, RecursionError):
                continue
            original(path)
    if _has_table(conn, "anaconda_investigations"):
        for (path,) in conn.execute("SELECT DISTINCT repository FROM anaconda_investigations"):
            original(path)
    for table in _BY_FOLDER:
        if _has_table(conn, table):
            for (path,) in conn.execute(f"SELECT DISTINCT repository FROM {table}"):
                keep(path)
    return tuple(found.values())


def _flavor(path: str):
    return ntpath if ntpath.splitdrive(path)[0] else posixpath


def origin(data_dir: Path) -> Origin | None:
    """Where this history was created, when it was in another folder. ``None`` when it belongs here or cannot be read."""
    store = _store(data_dir)
    if _missing(store) or store.path.is_symlink() or store.data_dir.is_symlink():
        return None
    try:
        store._preflight_journal()
        with store.open_existing("ro", 1) as conn:
            store._journal_mode(conn)
            conn.execute("BEGIN")
            return _origin(conn, store)
    except (sqlite3.Error, LedgerError, OSError, _DamagedHistory):
        return None


def _origin(conn, store) -> Origin | None:
    row = conn.execute("SELECT value FROM ledger_meta WHERE key='profile_key'").fetchone()
    if row is None or row[0] == store.profile_key or not valid_profile_key(row[0]):
        return None
    repositories = _repositories(conn)
    saved = conn.execute("SELECT value FROM ledger_meta WHERE key=?", (WINDOWS_FOLDER,)).fetchone()
    normalized = ""
    here = store.data_dir.resolve()
    inside = [here.parent.name, posixpath.join(here.parent.parent.name, here.parent.name)]
    for path in repositories:
        if path.startswith("sha256:"):
            continue
        flavor = _flavor(path)
        above = [path]
        while len(above) < 6 and flavor.dirname(above[-1]) != above[-1]:
            above.append(flavor.dirname(above[-1]))
        for base in (*above, *(flavor.join(path, *part.split("/")) for part in inside)):
            folder = flavor.join(base, here.name)
            if profile_key(folder) == row[0]:
                return Origin(base, repositories)
            if flavor is ntpath:
                # Older records may only have the lowercased policy path. Windows resolves the drive
                # with an uppercase letter. Keep the original ledger identity check in either case.
                drive, tail = ntpath.splitdrive(base)
                if len(drive) == 2 and drive.endswith(":") and drive[0].islower():
                    canonical = drive.upper() + tail
                    if profile_key(ntpath.join(canonical, here.name)) == row[0]:
                        return Origin(canonical, repositories)
                if saved and saved[0] == windows_folder_key(row[0], folder):
                    normalized = base
    return Origin(normalized, repositories)


def _destination(path: str, base: str, here: str) -> str:
    """The folder where the project is now. The history and the project keep their relative position."""
    flavor = _flavor(path)
    if flavor is not _flavor(base):
        return ""
    if path == base or flavor.normcase(path) == flavor.normcase(base):
        return here
    try:
        parts = flavor.relpath(path, base).split(flavor.sep)
    except ValueError:  # another drive of Windows
        return ""
    if ".." not in parts:  # a project inside the folder of the history
        return os.path.join(here, *parts)
    return os.path.normpath(os.path.join(here, *parts)) if set(parts) == {".."} else ""


class _PolicyConflict(ValueError):
    """We cannot assign exactly one established policy to the destination."""


class _ProjectConflict(ValueError):
    """A different project already has records under the requested destination."""


def _windows_children(here: str, destinations: dict[str, str]) -> None:
    """Recover the spelling of Windows child folders on a case-sensitive filesystem."""
    directories = {}
    for old, new in destinations.items():
        if _flavor(old) is not ntpath or not Path(new).is_relative_to(here):
            continue
        parent = Path(here)
        for part in Path(new).relative_to(here).parts:
            if parent not in directories:
                names = {}
                with os.scandir(parent) as children:
                    for child in children:
                        key = ntpath.normcase(child.name)
                        names[key] = child.name if key not in names and child.is_dir(follow_symlinks=False) else None
                directories[parent] = names
            name = directories[parent].get(ntpath.normcase(part))
            if name is None:
                raise _ProjectConflict
            parent /= name
        destinations[old] = str(parent)


def _move_policy(conn, old: str, destination: str, key: str) -> None:
    if not conn.execute("SELECT 1 FROM anaconda_scope_policy WHERE repository=?", (old,)).fetchone():
        return
    try:
        _, existing = policy._record(conn, os.path.normcase(destination))
    except ValueError:
        raise _PolicyConflict from None
    if existing and existing[0] != old:
        raise _PolicyConflict
    conn.execute("UPDATE anaconda_scope_policy SET repository=? WHERE repository=?", (key, old))


def _stored(path: str) -> str:
    return path if path.startswith("sha256:") else policy.repository_key(path)


def adopt(data_dir: Path, came: Origin) -> dict[str, str]:
    """Make the history belong to this folder, with the policy and the session. Return each old project folder and its place now."""
    store = _store(data_dir)
    here, base = str(store.data_dir.resolve().parent), came.base
    if not base and len(came.repositories) == 1:
        base = came.repositories[0]
        with suppress(ValueError):
            here = str(repository_root(Path(here)))
        # Renaming a profile in place does not move its project. An unrelated profile cannot
        # transfer a public project's policy solely because it happens to name just one project.
        if not base.startswith("sha256:") and _stored(base) != _stored(here):
            raise _ProjectConflict
    if any(path.startswith("sha256:") and path != base for path in came.repositories):
        # A public sibling can identify the common parent, but not a hidden project's relative path.
        raise _PolicyConflict
    if not base and came.repositories:
        # No common origin was established. Never rebind the profile and leave its projects behind.
        raise _ProjectConflict
    destinations = {_flavor(path).normcase(path): new for path in came.repositories
                    if base and (new := _destination(path, base, here))}
    if os.name != "nt":
        _windows_children(here, destinations)
    moves = {old: policy.repository_key(new) for old, new in destinations.items()}
    existing = {_stored(path) for path in came.repositories}
    if len(set(moves.values())) != len(moves) or any(new != _stored(old) and new in existing for old, new in moves.items()):
        raise _ProjectConflict
    if store.path.is_symlink() or store.data_dir.is_symlink():
        raise LedgerError("unsafe_path", "Ledger path must not be a symlink")
    store._preflight_journal()
    with store.open_existing("rw", 2) as conn:
        store._journal_mode(conn)
        conn.execute("BEGIN IMMEDIATE")
        try:
            # The profile may have changed while the console was waiting for consent.
            if _origin(conn, store) != came:
                raise LedgerError("profile_changed", "O perfil mudou durante a confirmação. Abra o console de novo.")
            previous = conn.execute("SELECT value FROM ledger_meta WHERE key='profile_key'").fetchone()[0]
            Store(store.data_dir, previous)._checked_version(conn)
            if (base.startswith("sha256:") and base != _stored(here)
                    and not store.matches_private_project(conn, previous, here, base)):
                raise _ProjectConflict
            if _has_table(conn, "anaconda_schema_versions"):
                for group in ("audits", "session", "policy", "investigations"):
                    ledger_schema.writable_version(conn, group)
            earlier = _read_moves(conn)
            # A project can return to its own former name, but not to an alias of another project.
            for old, destination in destinations.items():
                if any(name in earlier and earlier[name] != _stored(old) for name in policy.repository_keys(destination)):
                    raise _ProjectConflict
            known = {old: moves.get(new, new) for old, new in earlier.items()} | moves
            known = {_stored(old): _stored(new) for old, new in known.items()}
            conn.execute("UPDATE ledger_meta SET value=? WHERE key='profile_key'", (store.profile_key,))
            store.record_windows_folder(conn)
            for old, new in moves.items():
                store.remember_private_project(conn, destinations[old], new)
            history = encrypted_fields.seal(conn, "ledger_meta.value", (_MOVES,), json.dumps(known, ensure_ascii=False))
            conn.execute("INSERT INTO ledger_meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                         (_MOVES, history))
            for table in _BY_FOLDER:
                if _has_table(conn, table):
                    for old, new in moves.items():
                        if table == "anaconda_scope_policy":
                            _move_policy(conn, old, destinations[old], new)
                        else:
                            conn.execute(f"UPDATE {table} SET repository=? WHERE repository=?", (new, old))
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    return {_stored(old): new for old, new in moves.items()}


def _read_moves(conn) -> dict[str, str]:
    row = conn.execute("SELECT value FROM ledger_meta WHERE key=?", (_MOVES,)).fetchone()
    if row is None:
        return {}
    raw = encrypted_fields.unseal(conn, "ledger_meta.value", (_MOVES,), row[0])
    try:
        value = json.loads(raw, object_pairs_hook=unique_object)
    except (ValueError, TypeError, RecursionError):
        raise _DamagedHistory from None
    if not isinstance(value, dict) or not all(_valid_folder(old) and _valid_folder(new) for old, new in value.items()):
        raise _DamagedHistory
    return value


def moves(conn) -> dict[str, str]:
    """An unreadable move map cannot authorize an alias, and adoption never replaces it."""
    try:
        return _read_moves(conn)
    except _DamagedHistory:
        return {}


def moves_of(data_dir: Path) -> dict[str, str]:
    store = _store(data_dir)
    if _missing(store):
        return {}
    with store.read_only() as conn:
        conn.execute("BEGIN")
        store._checked_version(conn)
        return moves(conn)


def offer(data_dir: Path) -> bool:
    """Ask before adopting a moved history. Skip its preferences if adoption did not succeed."""
    from . import console_ui
    from .display import safe_text
    from .theme import Field, Line, Note, emit
    if (came := origin(data_dir)) is None:
        return True
    emit(Note("O histórico local desta pasta foi criado em outra: o projeto foi movido, renomeado ou copiado.", "warn"),
         *([Field("Pasta anterior", safe_text(display_path(came.base)))] if came.base else []),
         Line("Aceite só se foi você que mudou o projeto de lugar. Um histórico que veio pronto com o código de outra pessoa não é confiável.", "muted"))
    if not console_ui.agreed("Continuar com o histórico, a política e os patches nesta pasta? Digite sim para continuar (Enter deixa como está): "):
        emit(Line("Nada mudou. Para começar um histórico novo, mova a pasta .anaconda para outro lugar.", "muted"))
        return False
    try:
        moved = adopt(data_dir, came)
    except _PolicyConflict:
        emit(Note("Há mais de uma política possível para esta pasta. Nada mudou. Confira as regras no perfil original.", "error"))
        return False
    except _ProjectConflict:
        message = ("Já há registros de outro projeto no destino. Nada mudou. Confira os projetos no perfil original."
                   if came.base else "Não foi possível vincular os projetos ao destino. Nada mudou. Confira a pasta de origem.")
        emit(Note(message, "error"))
        return False
    except (sqlite3.Error, OSError, LedgerError, _DamagedHistory) as exc:
        if isinstance(exc, sqlite3.OperationalError):
            exc = storage_failure(exc, _store(data_dir).path)
        if isinstance(exc, LedgerError) and exc.code in {"schema_too_new", "newer_schema"}:
            reason = "Uma versão mais nova gravou este histórico. Atualize o ANACONDA antes de tentar de novo."
        elif isinstance(exc, LedgerError) and exc.code in {"storage_busy", "storage_error", "profile_changed"}:
            reason = safe_text(exc)
        elif isinstance(exc, OSError):
            reason = "Confira as permissões da pasta do histórico."
        else:
            reason = "O histórico está danificado. Restaure uma cópia do perfil."
        emit(Note("Não foi possível trazer o histórico. Nada mudou.", "error"), Line(reason, "muted"))
        return False
    emit(Note("O histórico agora é desta pasta.", "ok"))
    if not moved:
        emit(Line("Não deu para saber qual era o projeto. Confira em /politica se as regras de envio estão como você quer.", "muted"))
    return True
