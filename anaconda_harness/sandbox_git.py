"""Validate a patch in a disposable Git worktree with a bounded, credential-free command."""
from __future__ import annotations

import ctypes
import json
import math
import os
import subprocess
import sys
import time

if __name__ != "__main__":  # Keep the supervisor independent of the checkout and site-packages.
    from contextlib import contextmanager, nullcontext
    from contextvars import ContextVar
    from dataclasses import dataclass, field, replace
    import locale
    from pathlib import Path
    import re
    import secrets
    import shutil
    import tempfile
    from threading import Thread
    from typing import Callable, Iterator, Mapping
    import warnings

    from .processes import ProcessLimits, owned_process, process_alive, temporary_workdir
    from .snapshot import _environment, _git_executable
    from .rsi_suite_evidence import MAX_SUITE_CASES, SuiteEvidence, read_suite


SANDBOX_RAM_LIMIT = 2 * 2**30
SANDBOX_FILE_LIMIT = 4 * 2**30  # Per file. A runaway write in the checkout uses the disk of the host.
SANDBOX_EXTRA_TASKS = 512  # Processes and threads that a reviewed run may add on Linux.


def _wait(process, timeout_s: float) -> int:
    """Avoid two layers of sleep-based polling in the Linux supervisor and its parent."""
    if sys.platform != "linux" or not hasattr(os, "pidfd_open"):
        return process.wait(timeout=timeout_s)

    from select import POLLIN, poll

    try:
        fd = os.pidfd_open(process.pid)
    except OSError:  # Older kernels and some containers do not support process descriptors.
        return process.wait(timeout=timeout_s)
    try:
        watcher = poll()
        watcher.register(fd, POLLIN)
        if not watcher.poll(max(0, math.ceil(timeout_s * 1000))):
            raise subprocess.TimeoutExpired(process.args, timeout_s)
        return process.wait(timeout=0)
    finally:
        os.close(fd)


def _user_tasks() -> int:
    """Count this user's processes and threads. Older kernels charge RLIMIT_NPROC for all of them."""
    total, uid = 0, str(os.getuid())
    for entry in os.scandir("/proc"):
        if entry.name.isdigit():
            try:
                with open(f"/proc/{entry.name}/status", encoding="utf-8", errors="replace") as status:
                    fields = dict(line.split(":", 1) for line in status if line.startswith(("Uid:", "Threads:")))
                if fields["Uid"].split()[0] == uid:
                    total += int(fields["Threads"])
            except (OSError, KeyError, ValueError, IndexError):
                continue  # The process exited during the scan.
    return total


def _limit_tasks_and_files() -> None:
    """Stop a fork loop or an endless write before it reaches the host. The kernel exempts root from the task limit."""
    import resource
    for kind, value in ((resource.RLIMIT_NPROC, _user_tasks() + SANDBOX_EXTRA_TASKS),
                        (resource.RLIMIT_FSIZE, SANDBOX_FILE_LIMIT)):
        cap = min(n for n in (value, *resource.getrlimit(kind)) if n != resource.RLIM_INFINITY)
        resource.setrlimit(kind, (cap, cap))


def _limit_guest(process, info, deadline: float) -> None:
    """Lower the limit inside the new user namespace, before Bubblewrap starts the workload."""
    import resource
    from select import POLLIN, poll

    ready = poll()
    ready.register(info, POLLIN)
    data = bytearray()
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not ready.poll(math.ceil(remaining * 1000)):
            raise subprocess.TimeoutExpired(process.args, 0)
        block = info.read(4096)
        if not block:
            break
        data.extend(block)
        if len(data) > 8192:
            raise ValueError("invalid Bubblewrap setup status")
        if data.rstrip().endswith(b"}"):
            break
    pid = json.loads(data)["child-pid"]
    if type(pid) is not int or pid <= 1:
        raise ValueError("invalid Bubblewrap child")
    with open(f"/proc/{pid}/status", encoding="utf-8", errors="replace") as details:
        parent = next((row.split()[1] for row in details if row.startswith("PPid:")), None)
    if parent != str(process.pid):
        raise ValueError("unconfirmed Bubblewrap child")
    # PID 1 reaps children. Its own slot does not belong to the reviewed command.
    limits = resource.prlimit(pid, resource.RLIMIT_NPROC)
    cap = min(n for n in (*limits, SANDBOX_EXTRA_TASKS + 1) if n != resource.RLIM_INFINITY)
    resource.prlimit(pid, resource.RLIMIT_NPROC, (cap, cap))


def _run_bubblewrap(timeout_s: float, argv: list[str]) -> int:
    from contextlib import ExitStack, suppress
    import signal

    def pipe(stack):
        read, write = os.pipe()
        return (stack.enter_context(os.fdopen(read, "rb", buffering=0)),
                stack.enter_context(os.fdopen(write, "wb", buffering=0)))

    with open("status.jsonl", "xb") as status, ExitStack() as stack:
        info, report = pipe(stack)
        gate, release = pipe(stack)
        keep = status.fileno(), report.fileno(), gate.fileno()
        command = [argv[0], "--json-status-fd", str(keep[0]), "--info-fd", str(keep[1]),
                   "--block-fd", str(keep[2]), *argv[1:]]
        with subprocess.Popen(command, pass_fds=keep, process_group=0) as process:
            deadline = time.monotonic() + timeout_s
            try:
                report.close()
                gate.close()
                _limit_guest(process, info, deadline)
                if time.monotonic() >= deadline:
                    return 124
                if release.write(b"1") != 1:
                    return 1
                _wait(process, max(0, deadline - time.monotonic()))
                return 0
            except subprocess.TimeoutExpired:
                return 124
            except (OSError, ValueError, TypeError, KeyError, OverflowError):
                return 1
            finally:
                # EOF also opens --block-fd. Stop the entire group while the gate is
                # still held. The namespace child may not have set --die-with-parent yet.
                if process.returncode is None:
                    with suppress(ProcessLookupError):
                        os.killpg(process.pid, signal.SIGKILL)


def _supervise_linux(timeout_s: float, argv: list[str]) -> int:
    """Run in a dedicated interpreter. Resource limits and child adoption must stay local."""
    import resource

    if ctypes.CDLL(None).prctl(36, 1, 0, 0, 0):  # PR_SET_CHILD_SUBREAPER
        return 1
    limits = (SANDBOX_RAM_LIMIT, *resource.getrlimit(resource.RLIMIT_AS))
    cap = min(n for n in limits if n != resource.RLIM_INFINITY)
    resource.setrlimit(resource.RLIMIT_AS, (cap, cap))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    _limit_tasks_and_files()
    result = _run_bubblewrap(timeout_s, argv)
    # Bubblewrap may leave its namespace reaper to us after the payload exits.
    while True:
        try:
            os.waitpid(-1, 0)
        except ChildProcessError:
            return result


if __name__ == "__main__":
    raise SystemExit(_supervise_linux(float(sys.argv[1]), sys.argv[2:]))


OUTPUT_LIMIT = 64_000
GIT_TIMEOUT_S = 60.0
# Default Windows Job Object limits can be overridden in execute().
# On Windows with Python 3.14 on 2026-12-09, running tests/test_sandbox_git.py through
# execute() with python -m pytest -q -p no:cacheprovider passed at 128 MiB and failed
# at 96 MiB. It passed with 7 processes and failed with 6. The defaults allow about
# 16 times the memory and 4 times the processes. Larger suites may need other limits.
# The memory limit covers committed memory across all processes in the job.
# Reserve one slot for python -I -S windows_job.py and two per virtual environment
# interpreter on Windows because its redirector starts the base interpreter.
SLOTS_PER_VENV_PYTHON = 2
CONCURRENT_PYTHONS = 15
MAX_SANDBOX_PROCESSES = 1 + SLOTS_PER_VENV_PYTHON * CONCURRENT_PYTHONS
_BWRAP = "/usr/bin/bwrap"
_WORKTREE_PREFIX = "anaconda-worktree-"
_ORPHAN = re.compile(r"anaconda-worktree-p?(\d+)-")
_TRUNCATION_MARKER = "\n[saída truncada]\n"
_ALLOWED_NAMES = frozenset({"PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "LANG", "LC_ALL", "TZ"})
_FORBIDDEN_FRAGMENTS = ("TOKEN", "KEY", "SECRET", "PASSWORD")
_FORBIDDEN_PREFIXES = ("GH_", "GITHUB_", "OPENAI_", "ANTHROPIC_")
_PINNED_GIT: ContextVar[str | None] = ContextVar("sandbox_git_executable", default=None)
_GIT_REMAINING: ContextVar[Callable[[], float] | None] = ContextVar("sandbox_git_remaining", default=None)
_INDEX_COPY: ContextVar[str | None] = ContextVar("sandbox_git_index_copy", default=None)


class DeadlineReached(Exception):
    """The caller's shared deadline expired before the individual command timeout."""


@contextmanager
def git_time_budget(remaining: Callable[[], float] | None):
    """Share the caller's clock across Git steps, without limiting mandatory cleanup."""
    token = _GIT_REMAINING.set(remaining)
    try:
        yield
    finally:
        _GIT_REMAINING.reset(token)


@dataclass(frozen=True)
class Outcome:
    code: int
    output: str
    elapsed: float
    timed_out: bool
    cases: tuple[bytes | None, ...] = field(default=(), repr=False)
    suite: SuiteEvidence | None = field(default=None, repr=False)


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
        GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0", PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
        COLUMNS="76",  # the console shows this output with a margin inside 80 columns
    )
    return environment


class GitWrite(list[str]):
    """Arguments for one write. Only a failure before calling the launcher rules out a partial write."""
    preparation_failed = False


def _git(repo: Path, args: list[str], stdin: bytes | None = None) -> Outcome:
    try:
        start = time.monotonic()
        executable = _PINNED_GIT.get() or _git_executable(repo)
        # The copy adds about 80 characters to each path, and Windows stops at 260 without this.
        long_paths = ["-c", "core.longpaths=true"] if os.name == "nt" else []
        command = [executable, "-c", "core.hooksPath=", *long_paths, "-C", str(repo), *args]
        environment = _environment()
        if index := _INDEX_COPY.get():
            environment["GIT_INDEX_FILE"] = index
        remaining = _GIT_REMAINING.get()
        timeout = min(GIT_TIMEOUT_S, remaining()) if remaining is not None else GIT_TIMEOUT_S
    except BaseException:
        if isinstance(args, GitWrite):
            args.preparation_failed = True
        raise
    try:
        result = subprocess.run(
            command, input=stdin, env=environment, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        if timeout < GIT_TIMEOUT_S:
            raise DeadlineReached from None
        if remaining is not None:
            remaining()
        return Outcome(-1, "", time.monotonic() - start, True)
    if remaining is not None:
        remaining()
    output = result.stdout.decode("utf-8", errors="replace")[:OUTPUT_LIMIT]
    return Outcome(result.returncode, output, time.monotonic() - start, False)


@contextmanager
def index_copy(repo: Path) -> Iterator[None]:
    """Give Git a copy of the index to refresh. The index of the project keeps its bytes."""
    located = _git(repo, ["rev-parse", "--git-path", "index"])
    if located.code != 0 or located.timed_out:
        raise OSError("git rev-parse did not locate the index")
    with temporary_workdir(prefix="anaconda-index-") as folder:
        # Keep the timestamp. Git compares the contents of the files that changed at that moment or later.
        copy = shutil.copy2(repo / located.output.rstrip("\r\n"), Path(folder) / "index")
        token = _INDEX_COPY.set(str(copy))
        try:
            yield
        finally:
            _INDEX_COPY.reset(token)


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
        if pid == os.getpid() or process_alive(pid):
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
            with temporary_workdir(prefix=_WORKTREE_PREFIX) as base:
                destination = Path(base) / "wt"
                try:
                    created = _git(repo, ["worktree", "add", "--no-checkout", "--detach", str(destination), commit])
                    if created.code != 0:
                        reason = f"excedeu {GIT_TIMEOUT_S:g} s" if created.timed_out else created.output.strip()[-300:]
                        raise ValueError(f"O Git não criou o worktree descartável: {reason}")
                    _materialize_commit(repo, destination, commit, Path(base))
                    yield destination
                finally:
                    with git_time_budget(None):
                        _remove_worktree(repo, destination)
        finally:
            # After directory removal, prune also cleans up .git/worktrees if removal failed.
            in_course = sys.exc_info()[1]
            try:
                with git_time_budget(None):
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


def _output_text(raw: bytes, *, windows: bool) -> str:
    """The output of the tests. On Windows a program writes accents to a pipe in the code page of the system, unless it chose UTF-8."""
    if not windows:
        return raw.decode("utf-8", errors="replace")
    lines = []
    for line in raw.split(b"\n"):
        try:
            lines.append(line.decode("utf-8"))
        except UnicodeDecodeError:
            lines.append(line.decode(locale.getencoding(), errors="replace"))
    return "\n".join(lines)


def execute(cmd: list[str], cwd: Path, timeout_s: float, *, cap_ram: int = SANDBOX_RAM_LIMIT,
             max_processes: int = MAX_SANDBOX_PROCESSES) -> Outcome:
    start = time.monotonic()
    captured: list[bytes] = []

    def drain(stream):
        parts: list[bytes] = []
        try:
            with stream:
                _read_bounded(stream, parts)
        except (OSError, ValueError):
            return  # The caller must not accept an incomplete result.
        captured.append(b"".join(parts))

    with temporary_workdir(prefix="anaconda-sandbox-tmp-") as temporary:
        environment = minimal_environment(os.environ, temporary)
        resource_limits = ProcessLimits(cap_ram, max_processes)
        with owned_process(list(cmd), cwd=str(cwd), env=environment, stdin=subprocess.PIPE,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, resource_limits=resource_limits) as process:
            process.stdin.close()
            # Popen closes its stdout on context exit. The reader may still need the final bytes.
            stream = os.fdopen(os.dup(process.stdout.fileno()), "rb")
            reader = Thread(target=drain, args=(stream,), daemon=True)
            reader.start()
            try:
                code, exceeded = _wait(process, timeout_s), False
            except subprocess.TimeoutExpired:
                code, exceeded = -1, True
        reader.join(timeout=5)
    if not captured:
        raise SandboxError("Não foi possível concluir a leitura da saída do processo.")
    return Outcome(code, _output_text(captured[0], windows=os.name == "nt"), time.monotonic() - start, exceeded)


class SandboxError(ValueError):
    """The runner could not confirm execution or collect the result."""


def _linux_command(cmd: list[str], cwd: Path, evaluation: tuple[Path, Path, Path] | None) -> list[str]:
    """Build a new root from the runtime, a disposable checkout and explicit evaluation files."""
    args = [_BWRAP, "--unshare-all", "--unshare-user", "--new-session", "--die-with-parent",
            "--cap-drop", "ALL", "--clearenv", "--proc", "/proc", "--dev", "/dev",
            "--size", str(512 * 2**20), "--tmpfs", "/dev/shm",
            "--size", str(512 * 2**20), "--tmpfs", "/tmp", "--dir", "/tmp/home"]
    path = os.pathsep.join((str(Path(sys.executable).parent), "/usr/bin", "/bin"))
    for key, value in minimal_environment({"PATH": path, "LANG": "C.UTF-8"}, "/tmp/home").items():
        args.extend(("--setenv", key, value))
    # A virtual environment may be inside the operator's checkout. Never bind its parent.
    runtime = {"/bin", "/lib", "/lib64", "/usr/bin", "/usr/lib", "/usr/lib64", "/usr/share",
               "/etc/ld.so.cache", "/etc/localtime"}
    for prefix in (sys.base_prefix, sys.prefix):
        runtime.update(str(Path(prefix) / name) for name in ("bin", "lib", "lib64", "pyvenv.cfg"))
    for source in sorted(runtime):
        if Path(source).exists():
            args.extend(("--ro-bind", source, source))
    # Some virtual environments point through an alias of the base installation (e.g. uv's minor version).
    # Recreate only that link inside the new root. Its parent and other installations stay outside.
    alias = Path(getattr(sys, "_base_executable", None) or sys.executable).parent.parent
    base = Path(sys.base_prefix)
    if alias.is_absolute() and alias != base and alias.is_symlink() and alias.resolve() == base:
        args.extend(("--symlink", sys.base_prefix, str(alias)))
    args.extend(("--bind", str(cwd.resolve(strict=True)), "/work", "--chdir", "/work"))
    if evaluation is not None:
        evaluator, dataset, output = evaluation
        args.extend(("--ro-bind", str(evaluator), "/evaluator.py", "--ro-bind", str(dataset), "/dataset",
                     "--bind", str(output.parent), "/result"))
        cmd = [*cmd, "/evaluator.py", "/dataset", f"/result/{output.name}"]
    return [*args, "--remount-ro", "/", "--", *cmd]


# An offset drawn for each run separates a finished pytest session from a process
# that the reviewed code ended early, such as os._exit(0) in a module under test. The sandbox and signals
# (128 to 192) stay outside this range. Candidate code shares the process, so this complements patch review.
UNFINISHED_CODE = -2
UNPROVEN_CODE = 6  # A required selection lacks evidence for the reported outcome.
_PYTEST_OFFSETS = range(200, 250)
_CASE_BYTES = 32
_CASE_LIMIT = 1024  # 32 new test files, above the normal patch limit.
_NO_COLLECTION = bytes([1]) * _CASE_BYTES
_UNKNOWN_INPUT = bytes([2]) * _CASE_BYTES
_PYTEST = """
import sys
if sys.path[:1] == [""]:
    del sys.path[0]
import dataclasses, enum, hashlib, inspect, json, os, pathlib, pytest, struct, types
sys.path.insert(0, os.getcwd())
(offset, required, case_files, receipt, require_red, require_each_red,
 require_complete, collect_suite, added_tests) = json.loads(sys.argv.pop(1))
if not required and not require_complete:
    raise SystemExit(offset + int(pytest.main(sys.argv[1:])))

def active_skips(item):
    for marker in item.iter_markers("skipif"):
        reason = marker.kwargs.get("reason")
        if (type(reason) is str and reason.strip()
                and any(value is True for value in marker.args or (marker.kwargs.get("condition"),))):
            yield reason

def canonical(path):
    return os.path.normcase(os.path.realpath(path))

required = [(canonical(path), name) for path, _, name in (spec.partition("::") for spec in required)]
case_files = list(map(canonical, case_files))
added_tests = {canonical(path) for path in added_tests if not os.path.lexists(path)}
checkout = pathlib.Path.cwd()
if receipt:
    receipt = os.path.abspath(receipt)

def covers(path, target):
    return path == target or path.startswith(target + os.sep)

def matches(node, selector):
    name = node.partition("::")[2]
    return not selector or name == selector or ("[" not in selector and name.startswith((selector + "::", selector + "[")))

def parameter_digest(params):
    # Only encode bounded data with a known representation. No user formatters or lookups.
    remaining = 65536
    references = {}

    def track(value, digest):
        # For mutable inputs, observing the same object twice differs from two equal
        # copies. Keep the object alive and compare positions, never process-local IDs.
        key = id(value)
        if key not in references:
            references[key] = (len(references), value)
            return digest
        return hashlib.sha256(b"shared" + references[key][0].to_bytes(4, "big") + digest).digest()

    def encode(value, depth=0):
        nonlocal remaining
        remaining -= 8
        if depth > 16 or remaining < 0:
            raise ValueError
        kind = type(value)
        if value is None or kind is bool:
            data = bytes([value is True])
        elif kind is int and value.bit_length() <= remaining * 8:
            data = value.to_bytes((value.bit_length() + 8) // 8, "big", signed=True)
        elif kind is float:
            data = struct.pack("!d", value)
        elif kind is complex:
            data = struct.pack("!dd", value.real, value.imag)
        elif kind is str and len(value) <= remaining:
            data = value.encode("utf8", "surrogatepass")
        elif kind is bytes:
            data = value
        elif kind is dict:
            # Unlike sets, a dict exposes insertion order to the test.
            pairs = [encode(k, depth + 1) + encode(v, depth + 1) for k, v in value.items()]
            return track(value, hashlib.sha256(b"dict" + b"".join(pairs)).digest())
        elif kind is tuple or kind is list or kind is set or kind is frozenset:
            children = [encode(v, depth + 1) for v in value]
            if kind is set or kind is frozenset:
                children.sort()
            digest = hashlib.sha256(kind.__name__.encode() + b"".join(children)).digest()
            return track(value, digest) if kind is list or kind is set else digest
        elif kind is range:
            return hashlib.sha256(b"range" + encode((value.start, value.stop, value.step), depth + 1)).digest()
        elif any(kind is cls for cls in (pathlib.PosixPath, pathlib.WindowsPath, pathlib.PurePosixPath, pathlib.PureWindowsPath)):
            # Worktrees have different temporary names on Windows and macOS.
            if (kind is type(checkout) and value.parts[:len(checkout.parts)] == checkout.parts
                    and ".." not in value.parts):
                local = value.parts[len(checkout.parts):]
                return hashlib.sha256(b"checkout-path" + encode(local, depth + 1)).digest()
            return hashlib.sha256(kind.__name__.encode() + encode(value.parts, depth + 1)).digest()
        elif type(kind) is enum.EnumType:
            descriptor = inspect.getattr_static(value, "__dict__", None)
            if type(descriptor) is not types.GetSetDescriptorType:
                raise ValueError
            attrs = descriptor.__get__(value, kind)
            if (type(attrs) is not dict or len(attrs) > 4
                    or any(type(k) is not str or k not in ("_value_", "_name_", "__objclass__", "_sort_order_") for k in attrs)
                    or any(type(attr) is types.MemberDescriptorType for base in kind.__mro__ for attr in vars(base).values())):
                raise ValueError
            member = (kind.__module__, kind.__qualname__, inspect.getattr_static(value, "_name_"),
                      inspect.getattr_static(value, "_value_"))
            return hashlib.sha256(b"enum" + encode(member, depth + 1)).digest()
        elif type(kind) is type:
            fields = inspect.getattr_static(kind, "__dataclass_fields__", None)
            if (type(fields) is not dict or len(fields) > remaining // 16
                    or inspect.getattr_static(kind, "__getattribute__") is not object.__getattribute__
                    or inspect.getattr_static(kind, "__getattr__", None) is not None):
                raise ValueError
            state = {}
            for name, field in fields.items():
                if type(name) is not str or type(field) is not dataclasses.Field:
                    raise ValueError
                raw = inspect.getattr_static(value, name)
                state[name] = raw.__get__(value, kind) if type(raw) is types.MemberDescriptorType else raw
            # Dataclasses can carry extra state outside the declared fields. Do not
            # claim equivalence if any such attribute could affect the result.
            descriptor = inspect.getattr_static(value, "__dict__", None)
            if descriptor is not None:
                if type(descriptor) is not types.GetSetDescriptorType:
                    raise ValueError
                attributes = descriptor.__get__(value, kind)
                if (type(attributes) is not dict or len(attributes) > len(fields)
                        or any(type(name) is not str or name not in fields for name in attributes)):
                    raise ValueError
            for base in kind.__mro__:
                if any(type(attr) is types.MemberDescriptorType and name not in fields
                       for name, attr in vars(base).items()):
                    raise ValueError
            record = (kind.__module__, kind.__qualname__, state)
            return track(value, hashlib.sha256(b"record" + encode(record, depth + 1)).digest())
        else:
            raise ValueError
        remaining -= len(data)
        if remaining < 0:
            raise ValueError
        return hashlib.sha256(kind.__name__.encode() + b":" + data).digest()

    try:
        return encode(params)
    except (AttributeError, TypeError, ValueError, OverflowError):
        return None


class Results:
    def __init__(self):
        self.files, self.parameters = {}, {}
        self.subtests, self.subreports = {}, {}
        self.selected = None
        self.started = False
        self.errors, self.skips = set(), set()
        self.conditional_skips = set()
        self.invalid, self.failed, self.subfailures = set(), set(), set()
        self.phases = {when: set() for when in ("setup", "call", "teardown")}
        self.calls = {}
        self.interrupted = False
        self.finished = None

    def pytest_configure(self, config):
        # A project's tryfirst wrapper can run outside our own wrappers. Observe the whole chain.
        undo = config.pluginmanager.add_hookcall_monitoring(self.before, self.after)
        config.add_cleanup(undo)

    @pytest.hookimpl(tryfirst=True)
    def pytest_collection(self, session):
        # Only drop explicit selectors for files proven new by the patch. Preserve
        # option values, config.args and missing selectors for existing files.
        if added_tests:
            args = session.config.args
            targets = [arg for arg in args if canonical(arg.partition("::")[0]) not in added_tests]
            if len(targets) != len(args):
                session.perform_collect(targets)
                return True

    @pytest.hookimpl(tryfirst=True)
    def pytest_runtestloop(self, session):
        # --collect-only changes which parameters some projects generate.
        if collect_suite:
            return True

    def before(self, name, methods, args):
        if name == "pytest_runtest_protocol":
            self.started = True
        elif name == "pytest_runtest_makereport":
            item, call = args["item"], args["call"]
            self.calls[item.nodeid, call.when] = call.excinfo is not None

    def after(self, outcome, name, methods, args):
        if outcome.exception is not None:
            return
        if name == "pytest_collection":
            # After filters, before fixtures or tests can mutate the parameter values.
            self.selected = set()
            for item in args["session"].items:
                node = item.nodeid
                if node in self.selected:
                    self.invalid.add(node)
                self.selected.add(node)
                if collect_suite and any(active_skips(item)):
                    self.conditional_skips.add(node)
                if (require_complete or self.files.get(node) in case_files) and isinstance(item, pytest.Function):
                    callspec = getattr(item, "callspec", None)
                    if callspec is not None:
                        self.parameters[node] = parameter_digest(callspec.params)
                        if require_complete and self.parameters[node] is None:
                            self.invalid.add(node)
        elif name == "pytest_sessionfinish":
            self.finished = args["exitstatus"]
        elif name == "pytest_runtest_makereport":
            self.check_report(args["item"], args["call"], outcome.get_result())
        elif name == "pytest_runtest_logreport":
            self.record(args["report"])

    @pytest.hookimpl(wrapper=True)
    def pytest_make_collect_report(self, collector):
        report = yield
        if report.skipped:
            self.skips.add(canonical(collector.path))
        if (require_red or require_complete) and report.failed:
            self.errors.add(canonical(collector.path))
        return report

    def pytest_exception_interact(self, node, call):
        # During collection even pytest.exit can become a failed report instead of an interrupt.
        if isinstance(call.excinfo.value, (KeyboardInterrupt, SystemExit, pytest.exit.Exception, pytest.xfail.Exception)):
            self.interrupted = True
        elif call.when == "collect":
            self.errors.add(canonical(node.path))

    def pytest_keyboard_interrupt(self, excinfo):
        # pytest also uses Interrupted when collection fails before the first test.
        if not (self.errors and self.selected is not None and not self.started
                and isinstance(excinfo.value, pytest.Session.Interrupted)):
            self.interrupted = True

    def pytest_itemcollected(self, item):
        if item.nodeid in self.files:
            self.invalid.add(item.nodeid)
        self.files[item.nodeid] = canonical(item.path)

    def pytest_deselected(self, items):
        self.invalid.update(item.nodeid for item in items)

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_call(self, item):
        if self.files.get(item.nodeid) not in case_files:
            return (yield)
        import unittest
        from contextlib import contextmanager

        # Capture typed arguments before pytest turns them into display strings.
        # Two inputs can have the same (possibly truncated) representation.
        def capture(label, params):
            identity = parameter_digest((label, params))
            self.subtests.setdefault(item.nodeid, []).append(identity)

        @contextmanager
        def measured(instance, msg=None, **kwargs):
            with native_test(instance, msg, **kwargs) as value:
                capture(msg, kwargs)
                yield value

        # On pytest 8 the item itself is unittest's result. Without addSubTest, unittest
        # omits the parameters and stops at the first failure instead of running every row.
        previous = getattr(item, "addSubTest", None)
        failures = []

        def add_subtest(test, subtest, error):
            message = subtest._message
            label = () if message is unittest.case._subtest_msg_sentinel else (message,)
            capture(label, dict(subtest.params))
            if previous is not None:
                return previous(test, subtest, error)
            if error is not None:
                exc = error[1]
                if isinstance(exc, (SystemExit, KeyboardInterrupt, pytest.exit.Exception,
                                    pytest.skip.Exception, pytest.xfail.Exception)):
                    self.invalid.add(item.nodeid)
                failures.append(exc)

        with pytest.MonkeyPatch.context() as patch:
            if isinstance(getattr(item, "instance", None), unittest.TestCase):
                patch.setattr(item, "addSubTest", add_subtest, raising=False)
                if not hasattr(item, "failfast"):
                    patch.setattr(item, "failfast", False, raising=False)
            if hasattr(pytest, "Subtests"):
                native_test = pytest.Subtests.test
                patch.setattr(pytest.Subtests, "test", measured)
            result = yield
        if failures:
            # pytest 8 consumes one unittest exception per phase. Keep every failure in the call.
            raise BaseExceptionGroup("unittest subtests failed", failures)
        return result

    def check_report(self, item, call, report):
        key = item.nodeid, call.when
        # Only the full suite may omit a test with an active, declared skipif at setup.
        if (require_complete and call.when == "setup" and report.skipped and call.excinfo is not None
                and call.excinfo.errisinstance(pytest.skip.Exception)
                and call.excinfo.value.msg in active_skips(item)):
            self.conditional_skips.add(item.nodeid)
            return
        if not self.calls[key] and call.excinfo is not None:
            # The unittest adapter attaches exceptions here, including unexpected successes.
            self.calls[key] = True
            subjects = (getattr(item, "obj", None), getattr(item, "cls", None))
            if any(getattr(obj, "__unittest_expecting_failure__", False) for obj in subjects):
                self.invalid.add(item.nodeid)
        # A hook can hide an exception. Conversely a strict XPASS reports failure without one.
        if report.failed != self.calls[key] or hasattr(report, "wasxfail"):
            self.invalid.add(item.nodeid)

    def record(self, report):
        node = report.nodeid
        subtest = isinstance(report, getattr(pytest, "SubtestReport", ()))
        if not subtest:
            self.phases[report.when].add(node)
        elif self.files.get(node) in case_files:
            self.subreports[node] = self.subreports.get(node, 0) + 1
        raised = self.calls.pop((node, report.when), None)
        if hasattr(report, "wasxfail"):
            self.invalid.add(node)
        elif report.when == "setup" and node in self.conditional_skips and report.skipped and raised:
            return
        elif report.failed and report.when == "call":
            # pytest 9 can mark a passing parent as failed when it reports a failed subtest.
            if raised:
                self.failed.add(node)
                if subtest:
                    self.subfailures.add(node)
            elif raised is None or subtest or node not in self.subfailures:
                self.invalid.add(node)
        elif not report.passed or raised is not False:
            self.invalid.add(node)

    def proven(self, code):
        if require_red and (code != 1 or self.errors):
            return False
        if self.interrupted or self.finished != code or self.selected is None or (code == 2 and not self.errors):
            return False
        self.invalid.update(node for node, phase in self.calls)
        if require_complete:
            if (self.invalid or self.errors or self.skips or self.failed or self.selected != self.files.keys()
                    or len(self.selected) > %d):
                return False
            if collect_suite:
                return code == (0 if self.selected else 5) and not self.started and not any(self.phases.values())
            ran = self.selected - self.conditional_skips
            return (code == 0 and bool(ran)
                    and self.phases["setup"] == self.phases["teardown"] == self.selected
                    and self.phases["call"] == ran)
        completed = set.intersection(*self.phases.values())
        red = False
        for target, selector in required:
            nodes = {node for node, path in self.files.items() if covers(path, target) and matches(node, selector)}
            error = any(covers(path, target) for path in self.errors)
            if (not nodes and not error) or nodes & self.invalid or any(covers(path, target) for path in self.skips):
                return False
            if not nodes <= self.selected or code != 2 and not nodes <= completed:
                return False
            if require_each_red and not nodes & self.failed:
                return False
            if error or nodes & self.failed:
                red = True
        return red == (code != 0)

    def signature(self, path):
        # A new module may not yet exist on the base. Only that file can lack a case list.
        nodes = [node for node, file in self.files.items() if file == path]
        if not nodes and (require_red or path in self.errors):
            return %r
        digest = hashlib.sha256()
        for node in sorted(nodes):
            params = self.parameters.get(node, bytes(32))
            subtests = self.subtests.get(node, ())
            # A missing or unobserved row makes the comparison inconclusive.
            missing = hasattr(pytest, "SubtestReport") and self.subreports.get(node, 0) != len(subtests)
            if missing or params is None or None in subtests:
                return %r
            if subtests:
                # Sort fixed-size digests to ignore order while retaining every occurrence.
                params = hashlib.sha256(b"subtests" + params + b"".join(sorted(subtests))).digest()
            digest.update(hashlib.sha256(node.partition("::")[2].encode("utf8", "surrogatepass")).digest())
            digest.update(params)
        return digest.digest()

results = Results()
code = int(pytest.main(sys.argv[1:], plugins=[results]))
if code in (0, 1, 2) or (collect_suite and code == 5):
    if not results.proven(code):
        code = %d
    elif receipt:
        with open(receipt, "r+b") as stream:
            if require_complete:
                stream.write(len(results.selected).to_bytes(4, "big"))
                for node in results.selected:
                    params = results.parameters.get(node, bytes(32))
                    digest = hashlib.sha256(node.encode("utf8", "surrogatepass") + params).digest()
                    stream.write(bytes([node in results.conditional_skips]) + digest)
                code = 0
            for path in case_files:
                stream.write(results.signature(path))
raise SystemExit(offset + code)
""" % (MAX_SUITE_CASES, _NO_COLLECTION, _UNKNOWN_INPUT, UNPROVEN_CODE)


def execute_reviewed(cmd: list[str], cwd: Path, timeout_s: float, *,
                     evaluation: tuple[Path, Path, Path] | None = None,
                     must_pass: tuple[str, ...] = (), case_files: tuple[str, ...] = (),
                     require_red: bool = False, require_each_red: bool = False,
                     require_complete: bool = False, collect_suite: bool = False,
                     added_tests: tuple[str, ...] = ()) -> Outcome:
    """Require complete pytest results for each named file, directory or node selector.

    The child writes one binary digest per case file to a private, already open file in the
    disposable checkout, independent of stdout. Strict RED compares whole files only. It
    requires a failed test call, no collection errors and comparable case identities.
    require_each_red requires at least one such failure in every required file.
    Full-suite mode checks every collected test and requires at least one actual pass.
    collect_suite only inventories the baseline's cases and active conditional skips.
    """
    if type(require_red) is not bool:
        raise ValueError("require_red must be a boolean.")
    if type(require_each_red) is not bool or require_each_red and not require_red:
        raise ValueError("require_each_red must be a boolean and requires require_red.")
    if type(require_complete) is not bool:
        raise ValueError("require_complete must be a boolean.")
    if type(collect_suite) is not bool or collect_suite and not require_complete:
        raise ValueError("collect_suite must be a boolean and requires require_complete.")
    if added_tests and (not collect_suite or len(added_tests) * _CASE_BYTES > _CASE_LIMIT
                        or any(not path or "::" in path for path in added_tests)):
        raise ValueError("added_tests requires a bounded list of new test files for baseline collection.")
    if require_complete and (cmd[1:3] != ["-m", "pytest"] or must_pass or case_files or require_red):
        raise ValueError("require_complete requires a pytest suite without a separate targeted proof.")
    if require_red and (cmd[1:3] != ["-m", "pytest"] or not case_files
                        or set(must_pass) != set(case_files) or any("::" in path for path in case_files)):
        raise ValueError("require_red requires pytest and the same nonempty files in must_pass and case_files.")
    if cmd[1:3] != ["-m", "pytest"]:
        if must_pass or case_files:
            raise ValueError("must_pass requires a python -m pytest command.")
        return _execute_isolated(cmd, cwd, timeout_s, evaluation)
    size = _CASE_BYTES * len(case_files)
    if size > _CASE_LIMIT or not set(case_files) <= set(must_pass):
        raise ValueError("case_files must be a bounded subset of must_pass.")
    offset = secrets.choice(_PYTEST_OFFSETS)
    receipt = (tempfile.NamedTemporaryFile(dir=cwd, prefix=".anaconda-cases-", delete_on_close=False)
               if size or require_complete else nullcontext())
    with receipt as stream:
        name = Path(stream.name).name if stream else None
        options = [offset, must_pass, case_files, name, require_red, require_each_red,
                   require_complete, collect_suite, added_tests]
        runner = [cmd[0], "-c", _PYTEST, json.dumps(options)]
        result = _execute_isolated([*runner, *cmd[3:]], cwd, timeout_s, evaluation)
        if result.timed_out:
            return result
        code = result.code - offset
        if not 0 <= code <= UNPROVEN_CODE:
            note = f"\n[o processo terminou com código {result.code} antes de o pytest concluir]"
            return replace(result, code=UNFINISHED_CODE, output=result.output + note)
        if require_complete:
            if code:
                return replace(result, code=code)
            suite = read_suite(stream)
            if suite is None or not collect_suite and suite.collected == suite.skipped:
                return replace(result, code=UNPROVEN_CODE)
            return replace(result, code=0, suite=suite)
        if stream and code in (0, 1, 2):
            data = stream.read(size + 1)
            if len(data) != size:
                return replace(result, code=UNPROVEN_CODE)
            chunks = [data[i:i + _CASE_BYTES] for i in range(0, size, _CASE_BYTES)]
            if bytes(_CASE_BYTES) in chunks:
                return replace(result, code=UNPROVEN_CODE)
            # None means collection failed. An empty digest means comparison is unavailable.
            cases = tuple(None if digest == _NO_COLLECTION else b"" if digest == _UNKNOWN_INPUT else digest
                          for digest in chunks)
            if require_red and any(not case for case in cases):
                return replace(result, code=UNPROVEN_CODE)
            if code == 0 and None in cases:
                return replace(result, code=UNPROVEN_CODE)
            return replace(result, code=code, cases=cases)
        return replace(result, code=code)


def _execute_isolated(cmd: list[str], cwd: Path, timeout_s: float,
                      evaluation: tuple[Path, Path, Path] | None) -> Outcome:
    """Never retry a failed sandbox on the host."""
    if sys.platform != "linux":
        return execute([*cmd, *map(str, evaluation or ())], cwd, timeout_s)
    with temporary_workdir(prefix="anaconda-control-") as control:
        # Only the supervisor can write this status. Neither stdout nor the launcher exit
        # code can prove a pytest failure on the baseline (RED).
        command = [sys.executable, "-I", "-S", str(Path(__file__).resolve()), str(timeout_s),
                   *_linux_command(cmd, cwd, evaluation)]
        result = execute(command, Path(control), timeout_s + 3)
        if result.timed_out or result.code == 124:
            return Outcome(-1, result.output, result.elapsed, True)
        if result.code == 0:
            try:
                with (Path(control) / "status.jsonl").open("rb") as stream:
                    for line in stream:
                        report = json.loads(line)
                        if isinstance(report, dict) and type(report.get("exit-code")) is int:
                            return Outcome(report["exit-code"], result.output, result.elapsed, False)
            except (OSError, ValueError):
                pass
    raise SandboxError("Não foi possível confirmar a execução isolada no Linux. Confira o comando, "
                               "o Bubblewrap em /usr/bin/bwrap e a permissão para criar namespaces.")
