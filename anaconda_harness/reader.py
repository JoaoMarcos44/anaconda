"""Read a bounded page of authorized, committed source without executing it."""
from __future__ import annotations

from pathlib import Path
import time
import unicodedata

from . import snapshot
from .path_spelling import directory_scope, spelled, within_directory
from .policy import policy_for
from .privacy import display_path, privacy_flags
from .slicing import physical_lines


class LookupCache:
    """An interactive reader and search share one authorized revision in memory."""

    def __init__(self):
        self.clear()

    def clear(self):
        self.partition = None
        self.blobs = snapshot.BlobCache()
        self.analysis = None
        self.declarations = {}
        self.search_paths = frozenset()
        self.search_hits = 0

    def bind(self, index, location, scope, profile, policy, include_config):
        partition = (index.repo, index.commit, location.resolve(), scope, profile.resolve(), policy, include_config)
        if partition != self.partition:
            self.clear()
            self.partition = partition

    def keep(self, index, path, text):
        self.blobs.keep(index, path, text)
        if text is None:
            self.declarations.pop((index.repo, index.commit, path, index.entries[path]), None)
        if text is None and path in self.search_paths:
            self.analysis = None
            self.search_paths = frozenset()


# Pages stay on this machine, so a file above the capture limit can still be read.
MAX_READ_BYTES = 1024 * 1024


def _unavailable() -> ValueError:
    return ValueError("Arquivo indisponível no escopo permitido.")


# Why the one requested file was left out, for display only (the error text stays the same).
_REFUSALS = {"binary": "control", "encoding": "encoding", "extension": "type", "file_size": "size"}


def _refused(skipped) -> ValueError:
    error = _unavailable()
    error.read_refusal = next((reason for key, reason in _REFUSALS.items() if skipped.get(key)), None)
    return error


def _safe_path(value: str) -> str:
    if not isinstance(value, str) or any(unicodedata.category(char) in {"Cc", "Cf"} for char in value):
        raise _unavailable()
    try:
        return snapshot._scope(value.replace("\\", "/"))
    except ValueError:
        raise _unavailable() from None


class RevisionChanged(ValueError):
    """A page would read a different commit from the one the reader selected."""


def _literal_blob(repo: Path, path: str, expected_commit: str | None) -> tuple[str, str]:
    """Check the exact tree entry without enumerating a requested directory."""
    env = snapshot._environment()
    deadline = time.monotonic() + snapshot.TIMEOUT_SECONDS
    commit = snapshot._head(repo, env, deadline)
    if expected_commit is not None and commit != expected_commit:
        # Check before ls-tree: the new revision may have removed the file.
        raise RevisionChanged("HEAD mudou. Tente novamente.")
    result = snapshot._run(repo, ["--literal-pathspecs", "ls-tree", "-z", "--full-tree",
                                  commit, "--", path], env, deadline)
    records = result.split(b"\x00")
    if len(records) != 2 or records[-1] != b"":
        raise _unavailable()
    try:
        header, raw_path = records[0].split(b"\t", 1)
        mode, kind, oid = header.split(b" ")
    except ValueError:
        raise _unavailable() from None
    if (raw_path != path.encode("utf-8") or mode not in (b"100644", b"100755")
            or kind != b"blob" or not snapshot._OBJECT_ID.fullmatch(oid)):
        raise _unavailable()
    return commit, oid.decode("ascii")


def _safe_line(line: str) -> str:
    def safe(char: str) -> str:
        if unicodedata.category(char) not in {"Cc", "Cf"}:
            return char
        code = ord(char)
        return f"\\u{code:04x}" if code <= 0xffff else f"\\U{code:08x}"

    return "".join(map(safe, line))


def read_source(repo: Path, scope: str, path: str, data_dir: Path, *,
                start: int = 1, limit: int = 60, include_config: bool = False, tabs: int | None = None,
                cache: LookupCache | None = None, expected_commit: str | None = None) -> dict:
    """Return one safe page of an eligible HEAD file, or withhold it entirely.

    ``tabs``: the console expands tabs to that width before escaping (people read spaces, not ``\\u0009``).
    """
    if type(start) is not int or start < 1 or type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("Paginação inválida.")
    normalized_scope = _safe_path(scope)
    normalized_path = _safe_path(path)
    if (normalized_path == "." or
            (normalized_scope != "." and normalized_path != normalized_scope
             and not normalized_path.startswith(normalized_scope + "/"))):
        raise _unavailable()

    root = snapshot.repository_root(repo)
    location = Path(repo).resolve(strict=True)
    if not within_directory(normalized_scope, directory_scope(root, location)):
        raise _unavailable()
    policy = policy_for(data_dir, root)
    if not policy.includes(normalized_scope) or not policy.includes(normalized_path):
        if cache is not None:
            cache.clear()
        raise _unavailable()

    try:
        commit, oid = _literal_blob(root, normalized_path, expected_commit)
    except RevisionChanged:
        raise
    except ValueError:
        if (real := spelled(root, normalized_path)) == normalized_path:
            raise
        return read_source(repo, scope, real, data_dir, start=start, limit=limit, include_config=include_config, tabs=tabs, cache=cache,
                           expected_commit=expected_commit)
    if snapshot.is_document_path(normalized_path):
        index = snapshot.inventory_document(repo, normalized_path, permits=policy.includes)
    else:
        index = snapshot.inventory(repo, normalized_path, include_config=include_config,
                                   permits=lambda candidate: candidate == normalized_path and policy.includes(candidate))
    if index.repo != root or index.commit != commit:
        raise RevisionChanged("HEAD mudou. Tente novamente.")
    large = normalized_path in index.oversized
    entry = index.oversized[normalized_path] if large else index.entries.get(normalized_path)
    if entry is None or entry.oid != oid:
        raise _refused(index.skipped)
    if cache is not None:
        cache.bind(index, location, normalized_scope, data_dir, policy, include_config)
    if large:
        source, reason = snapshot.oversized_text(index, normalized_path, MAX_READ_BYTES)
        if source is None:
            raise _refused({reason: 1})
    else:
        captured = snapshot.read_inventory(index, [normalized_path], cache=cache.blobs if cache is not None else None)
        if normalized_path not in captured.files:
            raise _refused(captured.skipped)
        source = captured.files[normalized_path]
    lines = physical_lines(source)
    flags = privacy_flags({normalized_path: source})
    if cache is not None and not large:
        cache.keep(index, normalized_path, None if flags else source)
    result = {"path": display_path(normalized_path), "commit": commit, "start": start,
              "total_lines": len(lines), "lines": [], "next_line": None, "withheld": bool(flags)}
    if flags:
        result["flags"] = [{"line": flag["line"], "rule": flag["rule"]} for flag in flags]
        return result
    page = lines[start - 1:start - 1 + limit]
    result["lines"] = [_safe_line(line if tabs is None else line.expandtabs(tabs)) for line in page]
    if start - 1 + len(page) < len(lines):
        result["next_line"] = start + len(page)
    return result
