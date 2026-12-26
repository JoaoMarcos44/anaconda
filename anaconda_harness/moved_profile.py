"""Continue with the local history after the project folder was moved, renamed or copied.

The ledger belongs to one folder, and a database that came inside somebody else's project must not decide anything here.
So nothing is adopted alone: the person sees where the history came from and says yes. Saved reports are sealed and keep
the old path, and ``current`` tells the comparisons which folder it is now.
"""
from __future__ import annotations

from contextlib import closing, suppress
import json
import ntpath
import os
from pathlib import Path
import posixpath
import sqlite3
from typing import NamedTuple

from review_ledger.models import LedgerError

from . import policy
from .ledger_store import _has_table, _missing, _store, profile_key
from .privacy import display_path
from .snapshot import repository_root

_MOVES = "anaconda_moved_from"
_BY_FOLDER = ("anaconda_scope_policy", "anaconda_session_state", "anaconda_coverage", "anaconda_git_blobs")
_READ = 200  # saved reports that can name the old folder


class Origin(NamedTuple):
    base: str  # the folder that held the history, or "" when nothing in it tells
    repositories: tuple[str, ...]


def _repositories(conn) -> tuple[str, ...]:
    """The project folders in the history, the ones with their own spelling first."""
    found: dict[str, None] = {}
    current = moves(conn)

    def original(path):
        # Reports and cases keep the original name even when the next move starts at a hidden root.
        if isinstance(path, str):
            found[current.get(os.path.normcase(path), path)] = None

    if _has_table(conn, "anaconda_audits"):
        for (raw,) in conn.execute("SELECT report_json FROM anaconda_audits ORDER BY rowid DESC LIMIT ?", (_READ,)):
            try:
                original(json.loads(raw)["repository"])
            except (ValueError, TypeError, KeyError, RecursionError):
                continue
    if _has_table(conn, "anaconda_investigations"):
        for (path,) in conn.execute("SELECT DISTINCT repository FROM anaconda_investigations LIMIT ?", (_READ,)):
            original(path)
    for table in _BY_FOLDER:
        if _has_table(conn, table):
            found.update(dict.fromkeys(row[0] for row in conn.execute(f"SELECT DISTINCT repository FROM {table} LIMIT ?", (_READ,))))
    return tuple(path for path in found if isinstance(path, str) and path.strip())


def _flavor(path: str):
    return ntpath if ntpath.splitdrive(path)[0] else posixpath


def origin(data_dir: Path) -> Origin | None:
    """Where this history was created, when it was in another folder. ``None`` when it belongs here or cannot be read."""
    store = _store(data_dir)
    if _missing(store) or store.path.is_symlink() or store.data_dir.is_symlink():
        return None
    try:
        with closing(sqlite3.connect(store.path.as_uri() + "?mode=ro", uri=True, timeout=1, isolation_level=None)) as conn:
            row = conn.execute("SELECT value FROM ledger_meta WHERE key='profile_key'").fetchone()
            if row is None or row[0] == store.profile_key:
                return None
            repositories = _repositories(conn)
    except sqlite3.Error:
        return None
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
            if profile_key(flavor.join(base, here.name)) == row[0]:
                return Origin(base, repositories)
    return Origin("", repositories)


def _destination(path: str, base: str, here: str) -> str:
    """The folder where the project is now. The history and the project keep their relative position."""
    flavor = _flavor(path)
    if path == base or flavor.normcase(path) == flavor.normcase(base):
        return here
    inside = flavor.normcase(path).removeprefix(flavor.normcase(base).rstrip("\\/") + flavor.sep)
    if inside != flavor.normcase(path):  # a project inside the folder of the history
        return os.path.join(here, *path[len(path) - len(inside):].split(flavor.sep))
    try:
        above = flavor.relpath(path, base).split(flavor.sep)  # the history inside a folder of the project
    except ValueError:  # another drive of Windows
        return ""
    return os.path.normpath(os.path.join(here, *above)) if set(above) == {".."} else ""


class _PolicyConflict(ValueError):
    """We cannot assign exactly one established policy to the destination."""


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
    if not base and len({os.path.normcase(path) for path in came.repositories}) == 1:
        base = came.repositories[0]
        with suppress(ValueError):
            here = str(repository_root(Path(here)))
    if any(path.startswith("sha256:") and path != base for path in came.repositories):
        # A public sibling can identify the common parent, but not a hidden project's relative path.
        raise _PolicyConflict
    destinations = {os.path.normcase(path): new for path in came.repositories
                    if base and (new := _destination(path, base, here))}
    moves = {old: policy.repository_key(new) for old, new in destinations.items()}
    with closing(sqlite3.connect(store.path, timeout=2, isolation_level=None)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = conn.execute("SELECT value FROM ledger_meta WHERE key=?", (_MOVES,)).fetchone()
            earlier = json.loads(row[0]) if row else {}
            known = {old: moves.get(new, new) for old, new in earlier.items()} | moves
            known = {_stored(old): _stored(new) for old, new in known.items()}
            conn.execute("UPDATE ledger_meta SET value=? WHERE key='profile_key'", (store.profile_key,))
            conn.execute("INSERT INTO ledger_meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                         (_MOVES, json.dumps(known, ensure_ascii=False)))
            for table in _BY_FOLDER:
                if _has_table(conn, table):
                    for old, new in moves.items():
                        if table == "anaconda_scope_policy":
                            _move_policy(conn, old, destinations[old], new)
                        else:
                            conn.execute(f"UPDATE OR REPLACE {table} SET repository=? WHERE repository=?", (new, old))
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    return {_stored(old): new for old, new in moves.items()}


def moves(conn) -> dict[str, str]:
    """The old project folders of this history and where each one is now."""
    row = conn.execute("SELECT value FROM ledger_meta WHERE key=?", (_MOVES,)).fetchone()
    try:
        value = json.loads(row[0]) if row else {}
    except (ValueError, TypeError, RecursionError):
        return {}
    return value if isinstance(value, dict) else {}


def moves_of(data_dir: Path) -> dict[str, str]:
    store = _store(data_dir)
    if _missing(store):
        return {}
    with store.connect() as conn:
        return moves(conn)


def offer(data_dir: Path) -> None:
    """In the console, ask once at the start whether the history of the old folder continues here."""
    from . import console_ui
    from .display import safe_text
    from .theme import Field, Line, Note, emit
    if (came := origin(data_dir)) is None:
        return
    emit(Note("O histórico local desta pasta foi criado em outra: o projeto foi movido, renomeado ou copiado.", "warn"),
         *([Field("Pasta anterior", safe_text(display_path(came.base)))] if came.base else []),
         Line("Aceite só se foi você que mudou o projeto de lugar. Um histórico que veio pronto com o código de outra pessoa não é confiável.", "muted"))
    if not console_ui.agreed("Continuar com o histórico, a política e os patches nesta pasta? Digite sim para continuar (Enter deixa como está): "):
        emit(Line("Nada mudou. Para começar um histórico novo, mova a pasta .anaconda para outro lugar.", "muted"))
        return
    try:
        moved = adopt(data_dir, came)
    except _PolicyConflict:
        emit(Note("Há mais de uma política possível para esta pasta. Nada mudou. Confira as regras no perfil original.", "error"))
        return
    except (sqlite3.Error, OSError, LedgerError):
        emit(Note("Não foi possível trazer o histórico. Nada mudou. Feche as outras janelas do ANACONDA e abra de novo.", "error"))
        return
    emit(Note("O histórico agora é desta pasta.", "ok"))
    if not moved:
        emit(Line("Não deu para saber qual era o projeto. Confira em /politica se as regras de envio estão como você quer.", "muted"))
