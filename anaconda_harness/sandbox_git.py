"""Validate a patch in a disposable Git worktree with a bounded, credential-free command."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import ctypes
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from threading import Thread
import time
from typing import Iterator, Mapping
import warnings

from .processes import ProcessLimits, owned_process, temporary_workdir
from .snapshot import _environment, _git_executable


OUTPUT_LIMIT = 64_000
GIT_TIMEOUT_S = 60.0
# Default Windows Job Object limits can be overridden in execute().
# On Windows with Python 3.14 on 2026-12-09, running tests/test_sandbox_git.py through
# execute() with python -m pytest -q -p no:cacheprovider passed at 128 MiB and failed
# at 96 MiB. It passed with 7 processes and failed with 6. The defaults allow about
# 16 times the memory and 4 times the processes. Larger suites may need other limits.
# The memory limit covers committed memory across all processes in the job.
SANDBOX_RAM_LIMIT = 2 * 2**30
# Reserve one slot for python -I -S windows_job.py and two per virtual environment
# interpreter on Windows because its redirector starts the base interpreter.
SLOTS_PER_VENV_PYTHON = 2
CONCURRENT_PYTHONS = 15
MAX_SANDBOX_PROCESSES = 1 + SLOTS_PER_VENV_PYTHON * CONCURRENT_PYTHONS
_WORKTREE_PREFIX = "anaconda-worktree-"
_ORPHAN = re.compile(r"anaconda-worktree-(\d+)-")
_TRUNCATION_MARKER = "\n[saída truncada]\n"
_ALLOWED_NAMES = frozenset({"PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "LANG", "LC_ALL", "TZ"})
_FORBIDDEN_FRAGMENTS = ("TOKEN", "KEY", "SECRET", "PASSWORD")
_FORBIDDEN_PREFIXES = ("GH_", "GITHUB_", "OPENAI_", "ANTHROPIC_")
_PINNED_GIT: ContextVar[str | None] = ContextVar("sandbox_git_executable", default=None)


@dataclass(frozen=True)
class Outcome:
    code: int
    output: str
    elapsed: float
    timed_out: bool


def _forbidden(name: str) -> bool:
    uppercase = name.upper()
    return any(t in uppercase for t in _FORBIDDEN_FRAGMENTS) or uppercase.startswith(_FORBIDDEN_PREFIXES)


def minimal_environment(origin: Mapping[str, str], temporary: str) -> dict[str, str]:
    environment = {
        name: value for name, value in origin.items()
        if name.upper() in _ALLOWED_NAMES and not _forbidden(name)
    }
    environment.update(TEMP=temporary, TMP=temporary, TMPDIR=temporary)
    # Exclude the user profile and fix hash order so iteration noise cannot count as improvement.
    environment.update(
        HOME=temporary, USERPROFILE=temporary, PYTHONNOUSERSITE="1", PYTHONHASHSEED="0",
        GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0",
    )
    return environment


def _git(repo: Path, args: list[str], stdin: bytes | None = None) -> Outcome:
    start = time.monotonic()
    executable = _PINNED_GIT.get() or _git_executable(repo)
    try:
        result = subprocess.run(
            [executable, "-c", "core.hooksPath=", "-C", str(repo), *args],
            input=stdin, env=_environment(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            timeout=GIT_TIMEOUT_S,
        )
    except subprocess.TimeoutExpired:
        return Outcome(-1, "", time.monotonic() - start, True)
    output = result.stdout.decode("utf-8", errors="replace")[:OUTPUT_LIMIT]
    return Outcome(result.returncode, output, time.monotonic() - start, False)


def _process_alive(pid: int) -> bool:
    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        if sys.platform.startswith("linux"):
            try:
                # A zombie still responds to kill(pid, 0) even though it has released the worktree.
                state = Path(f"/proc/{pid}/stat").read_bytes().rpartition(b") ")[2]
                return not state.startswith((b"Z ", b"X "))
            except OSError:
                pass  # The host may not expose /proc.
        return True
    # Avoid os.kill(pid, 0) on Windows because it terminates the process.
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ctypes.get_last_error() != 87  # An invalid parameter means the process exited. Access denied implies it is alive.
    try:
        code = wintypes.DWORD()
        if not kernel.GetExitCodeProcess(handle, ctypes.byref(code)):
            return True
        return code.value == 259  # STILL_ACTIVE
    finally:
        kernel.CloseHandle(handle)


def _scan_orphans(repo: Path) -> None:
    """Remove disposable worktrees left by processes that exited before cleanup."""
    listing = _git(repo, ["worktree", "list", "--porcelain"])
    if listing.code != 0 or listing.timed_out:
        warnings.warn("Não foi possível listar worktrees para varrer órfãos.", RuntimeWarning, stacklevel=3)
        return
    root_temp = Path(tempfile.gettempdir()).resolve()
    scanned = False
    for line in listing.output.splitlines():
        if not line.startswith("worktree "):
            continue
        path = Path(line[len("worktree "):]).resolve()
        parent = path.parent
        matched = _ORPHAN.match(parent.name)
        if parent.parent != root_temp or not matched:
            continue
        pid = int(matched.group(1))
        if pid == os.getpid() or _process_alive(pid):
            continue
        scanned = True
        if path.exists():
            removed = _git(repo, ["worktree", "remove", "--force", str(path)])
            if removed.code != 0 or removed.timed_out:
                warnings.warn(f"Worktree órfão não foi removido: {path}", RuntimeWarning, stacklevel=3)
        try:
            shutil.rmtree(parent)
        except FileNotFoundError:
            pass
        except OSError as exc:
            warnings.warn(f"Pasta de worktree órfão não foi apagada: {parent} ({exc})", RuntimeWarning, stacklevel=3)
    if scanned:
        _git(repo, ["worktree", "prune"])


def _remove_worktree(repo: Path, destination: Path) -> None:
    in_course = sys.exc_info()[1]
    try:
        removed = _git(repo, ["worktree", "remove", "--force", str(destination)])
    except OSError as exc:
        if in_course is None:
            raise
        in_course.add_note(f"Worktree descartável não foi removido: {exc}")
        return
    if removed.code != 0 or removed.timed_out:
        message = f"Worktree descartável não foi removido: {removed.output.strip()[:500]}"
        if in_course is None:
            raise RuntimeError(message)
        in_course.add_note(message)


def _materialize_commit(repo: Path, destination: Path, commit: str, base: Path) -> None:
    """Check out using clean metadata and share only the repository objects."""
    resolved = _git(destination, ["rev-parse", "--verify", "HEAD^{commit}"])
    object_format = _git(repo, ["rev-parse", "--show-object-format"])
    common = _git(repo, ["rev-parse", "--git-common-dir"])
    if any(r.code != 0 or r.timed_out for r in (resolved, object_format, common)):
        raise ValueError("O Git não localizou os objetos do commit descartável.")
    oid = resolved.output.strip()
    common_dir = Path(common.output.strip())
    if not common_dir.is_absolute():
        common_dir = repo / common_dir

    isolated = base / "materializador"
    started = _git(base, [
        "init", "--quiet", "--template=", f"--object-format={object_format.output.strip()}", str(isolated),
    ])
    if started.code != 0 or started.timed_out:
        raise ValueError("O Git não criou os metadados isolados do worktree descartável.")
    alternatives = isolated / ".git" / "objects" / "info" / "alternates"
    # Git accepts C-quoted paths. JSON uses the same representation for these characters.
    objects_path = str((common_dir / "objects").resolve())
    alternatives.write_text(json.dumps(objects_path, ensure_ascii=False) + "\n", encoding="utf-8")

    extracted = _git(isolated, ["--work-tree", str(destination), "checkout", "--detach", "--force", oid])
    if extracted.code != 0 or extracted.timed_out:
        raise ValueError("O Git não materializou o commit no worktree descartável.")
    # git apply reads the linked index. read-tree loads it without checking out blobs or running filters.
    indexed = _git(destination, ["read-tree", "--reset", oid])
    if indexed.code != 0 or indexed.timed_out:
        raise ValueError("O Git não preparou o índice do worktree descartável.")


@contextmanager
def with_worktree(repo: Path, commit: str) -> Iterator[Path]:
    if not commit or commit.startswith("-"):
        raise ValueError("Commit inválido para o worktree descartável.")
    token = _PINNED_GIT.set(_git_executable(repo))
    try:
        _scan_orphans(repo)
        try:
            with temporary_workdir(prefix=f"{_WORKTREE_PREFIX}{os.getpid()}-") as base:
                destination = Path(base) / "wt"
                try:
                    created = _git(repo, ["worktree", "add", "--no-checkout", "--detach", str(destination), commit])
                    if created.code != 0:
                        reason = f"excedeu {GIT_TIMEOUT_S:g} s" if created.timed_out else created.output.strip()[-300:]
                        raise ValueError(f"O Git não criou o worktree descartável: {reason}")
                    _materialize_commit(repo, destination, commit, Path(base))
                    yield destination
                finally:
                    _remove_worktree(repo, destination)
        finally:
            # After directory removal, prune also cleans up .git/worktrees if removal failed.
            in_course = sys.exc_info()[1]
            try:
                _git(repo, ["worktree", "prune"])
            except OSError as exc:
                if in_course is None:
                    raise
                in_course.add_note(f"git worktree prune falhou: {exc}")
    finally:
        _PINNED_GIT.reset(token)


def apply_patch(worktree: Path, diff: str) -> Outcome:
    data = diff.encode("utf-8")
    verified = _git(worktree, ["apply", "--check", "-"], data)
    if verified.code != 0 or verified.timed_out:
        return verified
    return _git(worktree, ["apply", "-"], data)


def _read_bounded(stream, parts: list[bytes]) -> None:
    bytes_read = 0
    while block := stream.read(65536):
        if bytes_read < OUTPUT_LIMIT:
            parts.append(block[:OUTPUT_LIMIT - bytes_read])
        bytes_read += len(block)
    if bytes_read > OUTPUT_LIMIT:
        parts.append(_TRUNCATION_MARKER.encode())


def execute(cmd: list[str], cwd: Path, timeout_s: float, *, cap_ram: int = SANDBOX_RAM_LIMIT,
             max_processes: int = MAX_SANDBOX_PROCESSES) -> Outcome:
    start = time.monotonic()
    parts: list[bytes] = []
    with temporary_workdir(prefix="anaconda-sandbox-tmp-") as temporary:
        environment = minimal_environment(os.environ, temporary)
        resource_limits = ProcessLimits(cap_ram, max_processes)
        with owned_process(list(cmd), cwd=str(cwd), env=environment, stdin=subprocess.PIPE,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, resource_limits=resource_limits) as process:
            process.stdin.close()
            reader = Thread(target=_read_bounded, args=(process.stdout, parts), daemon=True)
            reader.start()
            try:
                code, exceeded = process.wait(timeout=timeout_s), False
            except subprocess.TimeoutExpired:
                code, exceeded = -1, True
        reader.join(timeout=5)
    output = b"".join(parts).decode("utf-8", errors="replace")
    return Outcome(code, output, time.monotonic() - start, exceeded)
