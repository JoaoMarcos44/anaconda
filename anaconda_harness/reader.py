"""Read a bounded page of authorized, committed source without executing it."""
from __future__ import annotations

from pathlib import Path
import time
import unicodedata

from . import snapshot
from .policy import policy_for
from .privacy import display_path, privacy_flags
from .slicing import physical_lines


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


def _literal_blob(repo: Path, path: str) -> tuple[str, str]:
    """Check the exact tree entry without enumerating a requested directory."""
    env = snapshot._environment()
    deadline = time.monotonic() + snapshot.TIMEOUT_SECONDS
    commit = snapshot._run(repo, ["rev-parse", "--verify", "HEAD^{commit}"], env, deadline).strip()
    if not snapshot._OBJECT_ID.fullmatch(commit):
        raise ValueError("HEAD inválido.")
    result = snapshot._run(repo, ["--literal-pathspecs", "ls-tree", "-z", "--full-tree",
                                  commit.decode("ascii"), "--", path], env, deadline)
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
    return commit.decode("ascii"), oid.decode("ascii")


def _safe_line(line: str) -> str:
    def safe(char: str) -> str:
        if unicodedata.category(char) not in {"Cc", "Cf"}:
            return char
        code = ord(char)
        return f"\\u{code:04x}" if code <= 0xffff else f"\\U{code:08x}"

    return "".join(map(safe, line))


def read_source(repo: Path, scope: str, path: str, data_dir: Path, *,
                start: int = 1, limit: int = 60, include_config: bool = False, tabs: int | None = None) -> dict:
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
    if not (root / normalized_scope).is_relative_to(location):
        raise _unavailable()
    policy = policy_for(data_dir, root)
    if not policy.includes(normalized_scope) or not policy.includes(normalized_path):
        raise _unavailable()

    commit, oid = _literal_blob(root, normalized_path)
    index = snapshot.inventory(repo, normalized_path, include_config=include_config,
                               permits=lambda candidate: candidate == normalized_path and policy.includes(candidate))
    if index.repo != root or index.commit != commit:
        raise ValueError("HEAD mudou; tente novamente.")
    entry = index.entries.get(normalized_path)
    if entry is None or entry.oid != oid:
        raise _refused(index.skipped)
    captured = snapshot.read_inventory(index, [normalized_path])
    if normalized_path not in captured.files:
        raise _refused(captured.skipped)

    source = captured.files[normalized_path]
    lines = physical_lines(source)
    flags = privacy_flags({normalized_path: source})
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
