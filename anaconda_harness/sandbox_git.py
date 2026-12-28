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
    from pathlib import Path
    import re
    import secrets
    import shutil
    import tempfile
    from threading import Thread
    from typing import Callable, Iterator
    import warnings

    from .processes import ProcessLimits, owned_process, process_alive, temporary_pid, temporary_workdir
    from .sandbox_io import OUTPUT_LIMIT, _output_text, _read_bounded, _read_tail, minimal_environment
    from .snapshot import _RAW_PATHS, _environment, _git_executable
    from .worktree_lock import worktree_lock
    from .rsi_pytest import PYTEST_RUNNER as _PYTEST, UNPROVEN_CODE
    from .rsi_suite_evidence import MAX_CASE_FILES, SuiteEvidence, read_cases, read_suite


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
_ORPHAN = re.compile(r"anaconda-worktree-p?(\d{1,10})-[a-zA-Z0-9_]{1,20}")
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


class GitWrite(list[str]):
    """Arguments for one write. Only a failure before calling the launcher rules out a partial write."""
    preparation_failed = False


def _git(repo: Path, args: list[str], stdin: bytes | None = None) -> Outcome:
    try:
        start = time.monotonic()
        executable = _PINNED_GIT.get() or _git_executable(repo)
        # The copy adds about 80 characters to each path, and Windows stops at 260 without this.
        long_paths = ["-c", "core.longpaths=true"] if os.name == "nt" else []
        literal = _RAW_PATHS if args and args[0] == "--literal-pathspecs" else ()
        command = [executable, "-c", "core.hooksPath=", *long_paths, *literal, "-C", str(repo), *args]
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


def _scan_orphans(repo: Path) -> Path:
    """Return the shared registry after checking for interrupted sessions."""
    common = _common_directory(repo)
    with worktree_lock(common, timeout=GIT_TIMEOUT_S, remaining=_GIT_REMAINING.get()):
        _remove_orphans(repo)
    return common


def _orphan_checkout(record: str, root: Path) -> Path | None:
    entry, *fields = record.split("\0")
    if not entry.startswith("worktree ") or "detached" not in fields or any(k.startswith("locked") for k in fields):
        return None
    path = Path(entry[len("worktree "):])
    parent = path.parent
    if not path.is_absolute() or path.name != "wt" or not (matched := _ORPHAN.fullmatch(parent.name)):
        return None
    pid = temporary_pid(matched[1])
    if pid is None or pid == os.getpid():
        return None
    try:
        if parent.parent.resolve() != root or path.resolve() != root / parent.name / "wt" or process_alive(pid):
            return None
        if parent.is_dir() and any(p.name not in {"wt", "materializador"} for p in parent.iterdir()):
            return None
    except (OSError, RuntimeError):
        return None
    return path


def _remove_orphans(repo: Path) -> None:
    """Remove disposable worktrees left by processes that exited before cleanup."""
    listing = _git(repo, ["worktree", "list", "--porcelain", "-z"])
    if listing.code != 0 or listing.timed_out:
        warnings.warn("Não foi possível listar worktrees para varrer órfãos.", RuntimeWarning, stacklevel=3)
        return
    root_temp = Path(tempfile.gettempdir()).resolve()
    scanned = False
    # _git bounds its output. A truncated record may be missing a lock flag.
    for record in listing.output.split("\0\0")[:-1]:
        path = _orphan_checkout(record, root_temp)
        if path is None:
            continue
        try:
            path.lstat()
        except FileNotFoundError:
            pass
        except OSError:
            continue
        else:
            removed = _git(repo, ["worktree", "remove", "--force", str(path)])
            if removed.code != 0 or removed.timed_out:
                warnings.warn(f"Worktree órfão não foi removido: {path}", RuntimeWarning, stacklevel=3)
                continue
        scanned = True
        try:
            isolated = path.parent / "materializador"
            if isolated.is_dir():
                shutil.rmtree(isolated)
            path.parent.rmdir()
        except FileNotFoundError:
            pass
        except OSError as exc:
            warnings.warn(f"Pasta de worktree órfão não foi apagada: {path.parent} ({exc})", RuntimeWarning, stacklevel=3)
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


def _common_directory(repo: Path) -> Path:
    common = _git(repo, ["rev-parse", "--git-common-dir"])
    if common.code != 0 or common.timed_out:
        raise ValueError("O Git não localizou os objetos do commit descartável.")
    return (repo / common.output.rstrip("\r\n")).resolve(strict=True)


def _materialize_commit(repo: Path, destination: Path, common_dir: Path, base: Path) -> None:
    """Check out using clean metadata and share only the repository objects."""
    resolved = _git(destination, ["rev-parse", "--verify", "HEAD^{commit}"])
    object_format = _git(repo, ["rev-parse", "--show-object-format"])
    if any(r.code != 0 or r.timed_out for r in (resolved, object_format)):
        raise ValueError("O Git não localizou os objetos do commit descartável.")
    oid = resolved.output.strip()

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


def _register_worktree(repo: Path, destination: Path, commit: str) -> Outcome:
    """A sibling's commondir may briefly be missing or empty during Git registration."""
    args = ["worktree", "add", "--no-checkout", "--detach", str(destination), commit]
    for delay in (0.01, 0.03, 0.09):
        result = _git(repo, args)
        if (result.code != 128 or result.timed_out
                or not re.search(r"[/\\]worktrees[/\\][^/\\\r\n]+[/\\]commondir:", result.output)):
            return result
        # Replay only a registration which left our private destination absent.
        try:
            destination.lstat()
        except FileNotFoundError:
            remaining = _GIT_REMAINING.get()
            time.sleep(min(delay, remaining()) if remaining is not None else delay)
        except OSError:
            return result
        else:
            return result
    return _git(repo, args)


def _cleanup_worktree(repo: Path, common: Path, destination: Path | None = None) -> None:
    in_course = sys.exc_info()[1]
    action = "remove" if destination is not None else "prune"
    try:
        with git_time_budget(None), worktree_lock(common, timeout=GIT_TIMEOUT_S):
            if destination is not None:
                _remove_worktree(repo, destination)
            else:
                _git(repo, ["worktree", "prune"])
    except OSError as exc:
        if in_course is None:
            raise
        in_course.add_note(f"git worktree {action} falhou: {exc}")


@contextmanager
def with_worktree(repo: Path, commit: str) -> Iterator[Path]:
    if not commit or commit.startswith("-"):
        raise ValueError("Commit inválido para o worktree descartável.")
    token = _PINNED_GIT.set(_git_executable(repo))
    try:
        common = _scan_orphans(repo)
        started = False
        try:
            with temporary_workdir(prefix=_WORKTREE_PREFIX) as base:
                destination = Path(base) / "wt"
                try:
                    # Pruning or removing a sibling during add can destroy a partial registration.
                    with worktree_lock(common, timeout=GIT_TIMEOUT_S, remaining=_GIT_REMAINING.get()):
                        started = True
                        created = _register_worktree(repo, destination, commit)
                        if created.code != 0:
                            reason = f"excedeu {GIT_TIMEOUT_S:g} s" if created.timed_out else created.output.strip()[-300:]
                            raise ValueError(f"O Git não criou o worktree descartável: {reason}")
                    _materialize_commit(repo, destination, common, Path(base))
                    yield destination
                finally:
                    if started:
                        _cleanup_worktree(repo, common, destination)
        finally:
            # Prune after temporary directory cleanup, even if Git could not remove the checkout.
            if started:
                _cleanup_worktree(repo, common)
    finally:
        _PINNED_GIT.reset(token)


def apply_patch(worktree: Path, diff: str) -> Outcome:
    data = diff.encode("utf-8")
    verified = _git(worktree, ["apply", "--check", "-"], data)
    if verified.code != 0 or verified.timed_out:
        return verified
    return _git(worktree, ["apply", "-"], data)


def execute(cmd: list[str], cwd: Path, timeout_s: float, *, cap_ram: int = SANDBOX_RAM_LIMIT,
             max_processes: int = MAX_SANDBOX_PROCESSES, tail: bool = False, merge_stderr: bool = True) -> Outcome:
    start = time.monotonic()
    captured: list[bytes] = []

    def drain(stream):
        parts: list[bytes] = []
        try:
            with stream:
                reader = _read_tail if tail else _read_bounded
                reader(stream, parts)
        except (OSError, ValueError):
            return  # The caller must not accept an incomplete result.
        captured.append(b"".join(parts))

    with temporary_workdir(prefix="anaconda-sandbox-tmp-") as temporary:
        environment = minimal_environment(os.environ, temporary)
        resource_limits = ProcessLimits(cap_ram, max_processes)
        errors = subprocess.STDOUT if merge_stderr else subprocess.DEVNULL
        with owned_process(list(cmd), cwd=str(cwd), env=environment, stdin=subprocess.PIPE,
                           stdout=subprocess.PIPE, stderr=errors, resource_limits=resource_limits) as process:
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


def _linux_command(cmd: list[str], cwd: Path, evaluation: tuple[Path, Path, Path] | None,
                   pytest_files: tuple[Path, Path] | None = None) -> list[str]:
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
    if pytest_files is not None:
        driver, arguments = pytest_files
        args.extend(("--ro-bind", str(driver), "/pytest-runner.py",
                     "--ro-bind", str(arguments), "/pytest-args.json"))
        cmd = [*cmd, "/pytest-runner.py", "/pytest-args.json"]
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
_PYTEST_OFFSETS = range(200, 250)


@contextmanager
def _pytest_files(cmd: list[str], options: list) -> Iterator[tuple[Path, Path]]:
    """Keep both the runner and selectors outside the checkout and OS argument limits."""
    args = [json.dumps(options), *cmd[3:]]
    with temporary_workdir(prefix="anaconda-pytest-") as directory:
        driver = Path(directory) / "run.py"
        arguments = Path(directory) / "args.json"
        arguments.write_text(json.dumps(["-c", *args]), encoding="ascii")
        driver.write_text(
            "import json, sys\n"
            "with open(sys.argv[1], encoding='ascii') as arguments:\n"
            "    sys.argv[:2] = json.load(arguments)\n" + _PYTEST, encoding="utf-8")
        yield driver, arguments


def execute_reviewed(cmd: list[str], cwd: Path, timeout_s: float, *,
                     evaluation: tuple[Path, Path, Path] | None = None,
                     must_pass: tuple[str, ...] = (), case_files: tuple[str, ...] = (),
                     require_red: bool = False, require_each_red: bool = False,
                     require_complete: bool = False, collect_suite: bool = False,
                     added_tests: tuple[str, ...] = (), discover_files: tuple[str, ...] = ()) -> Outcome:
    """Require complete pytest results for each named file, directory or node selector.

    The child writes one binary digest per case file to a private, already open file in the
    disposable checkout, independent of stdout. Strict RED compares whole files only. It
    requires a failed test call, no collection errors and comparable case identities.
    require_each_red requires at least one such failure in every required file.
    Full-suite mode checks every collected test and requires at least one actual pass.
    collect_suite inventories cases without executing them. With discover_files it
    returns a digest per module, or None for a module with no collected tests.
    A generic pytest run needs one fully completed passing test when it reports success.
    """
    if type(require_red) is not bool:
        raise ValueError("require_red must be a boolean.")
    if type(require_each_red) is not bool or require_each_red and not require_red:
        raise ValueError("require_each_red must be a boolean and requires require_red.")
    if type(require_complete) is not bool:
        raise ValueError("require_complete must be a boolean.")
    if type(collect_suite) is not bool or collect_suite and not require_complete:
        raise ValueError("collect_suite must be a boolean and requires require_complete.")
    if type(discover_files) is not tuple or discover_files and (
            not collect_suite or added_tests or len(discover_files) > MAX_CASE_FILES
            or any(type(path) is not str or not path or "::" in path for path in discover_files)
            or len(set(discover_files)) != len(discover_files)):
        raise ValueError("discover_files requires a bounded collection of distinct files on the patched checkout.")
    if added_tests and (not collect_suite or len(added_tests) > MAX_CASE_FILES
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
    files = discover_files or case_files
    if len(files) > MAX_CASE_FILES or not set(case_files) <= set(must_pass):
        raise ValueError("case_files must be a bounded subset of must_pass.")
    offset = secrets.choice(_PYTEST_OFFSETS)
    receipt = (tempfile.NamedTemporaryFile(dir=cwd, prefix=".anaconda-cases-", delete_on_close=False)
               if files or require_complete else nullcontext())
    with receipt as stream:
        name = Path(stream.name).name if stream else None
        options = [offset, must_pass, files, name, require_red, require_each_red,
                   require_complete, collect_suite, added_tests]
        with _pytest_files(cmd, options) as runner:
            # As with -c, import pytest before adding the checkout to the search path.
            result = _execute_isolated([cmd[0], "-P"], cwd, timeout_s, evaluation, True, runner)
        if result.timed_out:
            return result
        code = result.code - offset
        if not 0 <= code <= UNPROVEN_CODE:
            note = f"\n[o processo terminou com código {result.code} antes de o pytest concluir]"
            return replace(result, code=UNFINISHED_CODE, output=result.output + note)
        if require_complete and not discover_files:
            if code:
                return replace(result, code=code)
            suite = read_suite(stream)
            if suite is None or not collect_suite and suite.collected == suite.skipped:
                return replace(result, code=UNPROVEN_CODE)
            return replace(result, code=0, suite=suite)
        if stream and code in (0, 1, 2):
            cases = read_cases(stream, len(files))
            if cases is None or discover_files and b"" in cases:
                return replace(result, code=UNPROVEN_CODE)
            if require_red and any(not case for case in cases):
                return replace(result, code=UNPROVEN_CODE)
            if code == 0 and None in cases and not discover_files:
                return replace(result, code=UNPROVEN_CODE)
            return replace(result, code=code, cases=cases)
        return replace(result, code=code)


def _execute_isolated(cmd: list[str], cwd: Path, timeout_s: float,
                      evaluation: tuple[Path, Path, Path] | None, tail: bool = False,
                      pytest_files: tuple[Path, Path] | None = None) -> Outcome:
    """Never retry a failed sandbox on the host."""
    output = {"tail": tail}
    if evaluation is not None:
        # Only stdout carries evaluator observations. Its private diagnostics
        # must neither corrupt the record nor substitute for a missing one.
        output["merge_stderr"] = False
    if sys.platform != "linux":
        command = [*cmd, *map(str, pytest_files or ()), *map(str, evaluation or ())]
        return execute(command, cwd, timeout_s, **output)
    with temporary_workdir(prefix="anaconda-control-") as control:
        # Only the supervisor can write this status. Neither stdout nor the launcher exit
        # code can prove a pytest failure on the baseline (RED).
        command = [sys.executable, "-I", "-S", str(Path(__file__).resolve()), str(timeout_s),
                   *_linux_command(cmd, cwd, evaluation, pytest_files)]
        result = execute(command, Path(control), timeout_s + 3, **output)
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
