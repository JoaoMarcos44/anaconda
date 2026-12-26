"""Tell which committed files have changes that a question does not carry.

Every source comes from the commit. Someone who edits a file and asks about it before committing would get an answer
about the old code. Git itself is not asked for a status: comparing the working tree can run a filter configured in
the repository. The bytes are read and hashed here, and nothing but the paths is kept.
"""
from __future__ import annotations

import hashlib
import time
from pathlib import Path

from . import git_cache, snapshot
from .bounded_io import read_limited

_MAX_BYTES = 2 * 1024 * 1024
_SECONDS = 2.0


def _blob_id(data: bytes, committed: str) -> str:
    digest = hashlib.sha256 if len(committed) == 64 else hashlib.sha1
    return digest(b"blob %d\0" % len(data) + data).hexdigest()


def _committed(root: Path, commit: str, paths, deadline: float) -> dict[str, str]:
    cache = git_cache.current()
    known = cache.tree((str(root), commit, ".", False)) if cache is not None else None  # the question has just listed this commit
    listing = known if known is not None else snapshot._run(
        root, ["--literal-pathspecs", "ls-tree", "-r", "-z", "--full-tree", commit, "--", *paths], snapshot._environment(), deadline).split(b"\0")
    wanted, found = {path.encode("utf-8", "surrogateescape") for path in paths}, {}
    for record in listing:
        header, _, path = record.partition(b"\t")
        if known is not None and path not in wanted:
            continue
        fields = header.split(b" ")
        if len(fields) == 3 and fields[0] in (b"100644", b"100755") and fields[1] == b"blob":
            found[path.decode("utf-8", "surrogateescape")] = fields[2].decode("ascii")
    return found


def uncommitted(root: Path, commit: str, paths) -> list[str]:
    """The paths whose file differs from the commit or is gone, in order. Empty when that cannot be told."""
    deadline = time.monotonic() + _SECONDS
    try:
        committed = _committed(root, commit, paths, deadline) if paths else {}
    except (OSError, ValueError):
        return []
    changed = []
    for path in dict.fromkeys(paths):
        if path not in committed or time.monotonic() > deadline:
            continue
        place = root.joinpath(*path.split("/"))
        inside = [parent for parent in (place, *place.parents) if parent != root and parent.is_relative_to(root)]
        try:
            if any(parent.is_symlink() for parent in inside):
                continue
            data = read_limited(place, _MAX_BYTES, follow_symlinks=False)
        except FileNotFoundError:
            changed.append(path)
            continue
        except (OSError, ValueError):
            continue
        # A checkout can store CRLF for the same committed text.
        same = {_blob_id(data, committed[path]), _blob_id(data.replace(b"\r\n", b"\n"), committed[path])}
        if committed[path] not in same:
            changed.append(path)
    return changed
