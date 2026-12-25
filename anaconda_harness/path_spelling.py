"""Paths as people type them, turned into the ones that the commit has.

Windows accepts `Src\\App.py` for `src/app.py`, and macOS accepts `Src/App.py`. Git does not, so a path that the commit does
not have is compared again without the case of its letters. Two files that only differ in that keep the question unanswered.
"""
from __future__ import annotations

import re
import time
from pathlib import Path

from . import snapshot


def typed_scope(repo: Path, text: str) -> str:
    """The folder or file that a command names, from the root of the repository."""
    scope = snapshot._scope(text.replace("\\", "/"))
    try:
        root = snapshot.repository_root(repo)
        return scope if scope == "." or snapshot.head_kind(root, scope) is not None else spelled(root, scope)
    except ValueError:
        return scope  # the command itself reports what is wrong with the repository


def spelled(root: Path, path: str) -> str:
    """The path of the last commit that only differs in the case of its letters, or the same text when none or many do."""
    env, deadline = snapshot._environment(), time.monotonic() + snapshot.TIMEOUT_SECONDS
    found = []
    try:
        for part in path.split("/"):
            listing = snapshot._run(root, ["ls-tree", "-z", "--name-only", f"HEAD:{'/'.join(found)}"], env, deadline)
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
            found = {path[len(path) - len(plain):] for path in paths if ("/" + path).casefold().endswith(wanted)}
            if len(found) == 1 and len(real := found.pop()) == len(plain):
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
