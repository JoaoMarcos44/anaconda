"""Paths as people type them, turned into the ones that the commit has.

Windows accepts `Src\\App.py` for `src/app.py`, and macOS accepts `Src/App.py`. Git does not, so a path that the commit does
not have is compared again without the case of its letters. Two files that only differ in that keep the question unanswered.
"""
from __future__ import annotations

import os
import re
import sys
import time
from functools import lru_cache
from pathlib import Path, PurePath, PureWindowsPath
from unicodedata import normalize

from . import snapshot


@lru_cache(maxsize=16)
def _written_root(root: PurePath, ignore_case: bool, path_only: bool = False):
    """The ways to write a folder in front of a path: `C:\\Users\\ana\\loja\\`, `C:/Users/…`, `/c/Users/…` of Git Bash, `/mnt/c/…` of WSL and `file:`."""
    drive, folders = root.drive, [part for part in root.parts if part.strip("\\/") and part != root.anchor]
    if not folders:
        return None  # a repository in `/` or `C:\\` would match any path
    if re.fullmatch("[A-Za-z]:", drive):
        start = rf"(?:\\\\\?\\)?(?:{drive}[\\/]+|/(?:mnt/)?{drive[0]}/+)"
    else:
        start = "".join(re.escape(part) + r"[\\/]+" for part in re.split(r"[\\/]+", drive.strip("\\/")) if part) if drive else ""
        start = (r"[\\/]{2}" if drive else "/+") + start
    path = start + r"[\\/]+".join(map(re.escape, folders))
    before = "^" if path_only else r"(?<![\w.:/\\-])"
    after = r"(?:[\\/]+(?=[^\\/])|(?=[\\/]*$))" if path_only else r"(?:[\\/]+(?=[^\s\\/])|(?=[\\/]*(?:[\"'`]|$)))"
    return re.compile(rf"{before}(?:file:/{{0,2}}(?=/)|file:/{{2,3}}(?=[A-Za-z]:))?{path}{after}",
                      re.IGNORECASE if ignore_case else 0)


def from_root(text: str, location: Path, *, question: bool = False, path_only: bool = False) -> str:
    """The text with the absolute paths of this repository written from its root.

    A file dragged to the terminal, or copied in an editor, comes as `C:\\Users\\ana\\loja\\src\\a.py`. The commit knows it as
    `src/a.py`, and the name of the person's folder has no use for a model.
    """
    if not re.search(r"[A-Za-z]:[\\/]|(?<![\w.])[\\/]{1,2}\w|file:", text):
        return text
    folders = dict.fromkeys(top for start in (location.absolute(), location.resolve()) if (top := _top(start)) is not None)
    ignore_case = os.name == "nt" or sys.platform == "darwin"
    for folder in folders:
        if pattern := _written_root(folder, ignore_case or isinstance(folder, PureWindowsPath), path_only):
            # In a question, the folder of the project alone is only a way to name it.
            text = pattern.sub(lambda match: "" if match[0][-1] in "\\/" else match[0] if question else ".", text)
    return text


def _top(folder: Path) -> Path | None:
    """The folder of the repository, without starting Git."""
    return next((parent for parent in (folder, *folder.parents) if os.path.lexists(parent / ".git")), None)


def directory_scope(root: Path, location: Path) -> str:
    """Spell a resolved local directory as it is stored on disk, before comparing literal Git paths."""
    relative = location.relative_to(root)
    if sys.platform == "win32" and relative.parts:
        # Path.resolve() can preserve the case supplied to --repo even after resolving links.
        import ctypes
        from ctypes import wintypes
        long_path = ctypes.WinDLL("kernel32", use_last_error=True).GetLongPathNameW
        long_path.argtypes = (wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD)
        long_path.restype = wintypes.DWORD
        buffer = ctypes.create_unicode_buffer(32768)
        length = long_path(str(location), buffer, len(buffer))
        if 0 < length < len(buffer) and buffer.value != str(location):
            stored = Path(buffer.value)
            if stored == location and stored.samefile(location):
                relative = stored.relative_to(root)
    if sys.platform == "darwin" and relative.parts:
        return _mac_directory(root, relative)
    return relative.as_posix()


def _mac_directory(root: Path, relative: Path) -> str:
    """Match the on-disk directory, then its literal Git spelling on decomposing volumes."""
    parent, found = root, []
    for part in relative.parts:
        child, stored = parent / part, part
        try:
            with os.scandir(parent) as entries:
                for entry in entries:
                    if entry.name == part:
                        break
                    if (normalize("NFC", entry.name).casefold() == normalize("NFC", part).casefold()
                            and entry.is_dir(follow_symlinks=False) and child.samefile(entry.path)):
                        stored = entry.name
                        break
        except PermissionError:
            pass  # A known directory can be searchable without allowing a listing.
        parent = parent / stored
        composed = normalize("NFC", stored)
        if composed != stored:
            # Never substitute a different tree if both spellings exist.
            try:
                if (parent.with_name(composed).samefile(parent)
                        and snapshot.head_kind(root, "/".join([*found, stored])) is None
                        and snapshot.head_kind(root, "/".join([*found, composed])) == "tree"):
                    stored = composed
            except (FileNotFoundError, PermissionError, snapshot.NoCommits):
                pass
        found.append(stored)
    return "/".join(found)


def within_directory(path: str, directory: str) -> bool:
    """Compare canonical Git paths literally even when the host treats case variants as one directory."""
    return directory == "." or path == directory or path.startswith(directory + "/")


def literal_scope(repo: Path, text: str) -> str:
    """Accept an absolute path or Windows separators, keeping the spelling the operator chose."""
    return snapshot._scope(from_root(text, repo, path_only=True).replace("\\", "/"))


def typed_scope(repo: Path, text: str) -> str:
    """The folder or file that a command names, from the root of the repository.

    In a folder of the project, `.` is this folder, and a name that the root does not have is looked for here, as the shell does.
    """
    scope = literal_scope(repo, text)
    try:
        root = snapshot.repository_root(repo)
        inside = directory_scope(root, Path(repo).resolve())
        if scope == ".":
            return inside
        if snapshot.head_kind(root, scope) is not None:
            return scope
        here = scope if inside == "." else f"{inside}/{scope}"
        if here != scope and snapshot.head_kind(root, here) is not None:
            return here
        if (found := spelled(root, scope)) != scope or here == scope:
            return found
        return found if (found := spelled(root, here)) != here else scope
    except ValueError:
        return scope  # the command itself reports what is wrong with the repository


def spelled(root: Path, path: str) -> str:
    """The path of the last commit that only differs in the case of its letters, or the same text when none or many do."""
    env, deadline = snapshot._environment(), time.monotonic() + snapshot.TIMEOUT_SECONDS
    found = []
    try:
        for part in path.split("/"):
            listing = snapshot._run(root, ["--literal-pathspecs", "ls-tree", "-z", "--name-only", f"HEAD:{'/'.join(found)}"], env, deadline)
            names = [name.decode("utf-8", "surrogateescape") for name in listing.split(b"\0") if name]
            same = [part] if part in names else [name for name in names if name.casefold() == part.casefold()]
            if len(same) != 1:
                return path
            found.append(same[0])
        "/".join(found).encode("utf-8")
    except (ValueError, UnicodeError):
        return path
    return "/".join(found)


def as_committed(paths, names, question):
    """(the cited files, the question), with the letters that the scope has. A name that is right, absent or ambiguous stays."""
    changed = []
    for name in names:
        plain = name.replace("\\", "/").removeprefix("./")
        if type(name) is str and not any(path == plain or path.endswith("/" + plain) for path in paths):
            wanted = "/" + plain.casefold()
            # Case folding can change a name's length (ß → ss). Recover whole Git components.
            depth = plain.count("/") + 1
            found = {"/".join(path.split("/")[-depth:]) for path in paths if ("/" + path).casefold().endswith(wanted)}
            if len(found) == 1:
                real = found.pop()
                question = re.sub(rf"(?<![\w/]){re.escape(plain)}", lambda _, real=real: real, question)
                name = real
        changed.append(name)
    return tuple(changed), question


def in_scope(revision, name: str) -> bool:
    """Whether the scope has a file with this name, or a folder when it ends with `/`.

    Only asked about a name that mixes scripts, has odd characters or is written as in Windows.
    """
    if revision is None:
        return False
    try:
        paths = snapshot.inventory(revision.location, revision.scope, permits=revision.policy.includes).resolution_paths
    except Exception:  # noqa: BLE001 - building the context reports the same failure with its next step
        return False
    name = name.replace("\\", "/")
    if name.endswith("/"):
        return any(f"/{name}".casefold() in f"/{path}".casefold() for path in paths)
    return any(path == name or path.endswith("/" + name) for path in paths)
