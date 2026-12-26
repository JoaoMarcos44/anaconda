"""Run a trusted checkout's tests in small sequential batches under a Linux child subreaper.

The checkout lock coordinates copies of this script. Test output and progress go
to stderr. Redirect stdout to save a JSON report, including any adopted children.
"""
from __future__ import annotations

import argparse
from collections import Counter
import ctypes
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import sysconfig
from tempfile import TemporaryDirectory
import time


def enable_collection():
    """Scope child adoption to this runner. Never alter container init."""
    if not sys.platform.startswith("linux"):
        raise RuntimeError("This optional runner needs Linux with /proc.")
    prctl = ctypes.CDLL(None, use_errno=True).prctl
    set_subreaper, get_subreaper = 36, 37
    active = ctypes.c_int()
    if (prctl(set_subreaper, 1, 0, 0, 0) or prctl(get_subreaper, ctypes.byref(active), 0, 0, 0)
            or active.value != 1):
        raise RuntimeError("Cannot verify child collection. No tests were started.")
    if not Path("/proc/self/stat").is_file():
        raise RuntimeError("Cannot observe child processes without /proc.")


def _processes():
    # Some Linux environments expose stat but omit /proc/.../task/.../children.
    for name in os.listdir("/proc"):
        if not name.isdecimal():
            continue
        try:
            with open(f"/proc/{name}/stat", "rb", buffering=0) as stream:
                fields = stream.read().rsplit(b")", 1)[1].split()
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue
        yield int(name), int(fields[1]), fields[0], fields[19]


def _init_zombies():
    return {(pid, start) for pid, parent, state, start in _processes() if parent == 1 and state == b"Z"}


def _stop_children(deadlines):
    """Give each direct child its own grace period, even if it was adopted during shutdown."""
    for pid, parent, state, start in _processes():
        if parent != os.getpid() or state == b"Z":
            continue
        key = pid, start
        sig = signal.SIGTERM
        if key in deadlines:
            if deadlines[key] is None or time.monotonic() < deadlines[key]:
                continue
            sig = signal.SIGKILL
        try:
            # The runner is single-threaded. A live child PID cannot be reused before we reap it.
            if os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is None:
                os.kill(pid, sig)
                deadlines[key] = time.monotonic() + 1 if sig == signal.SIGTERM else None
        except (ChildProcessError, ProcessLookupError):
            continue


def _sample(peak):
    for key in ("pids", "memory"):
        try:
            value = int(Path(f"/sys/fs/cgroup/{key}.current").read_text())
        except (OSError, ValueError):
            continue
        peak[key] = max(peak.get(key, 0), value)


def _collect_adoption(info, adopted, examples):
    """Record process identity while the exit status is still available, without command arguments."""
    pid = info.si_pid
    try:
        record, suffix = Path(f"/proc/{pid}/stat").read_bytes().rsplit(b")", 1)
        name = record.partition(b"(")[2].decode(errors="replace")
        fields = suffix.split()
        identity = {"group": int(fields[2]), "session": int(fields[3]), "start_ticks": int(fields[19])}
    except (OSError, ValueError, IndexError):
        name, identity = "unknown", {}
    os.waitpid(pid, 0)
    adopted[name] += 1
    if len(examples) < 16:
        outcome = "exit_code" if info.si_code == os.CLD_EXITED else "signal"
        examples.append({"pid": pid, "name": name, outcome: info.si_status, **identity})


def _drain(child, adopted, examples):
    """Reap exited descendants while the test worker is still active."""
    while True:
        try:
            info = os.waitid(os.P_ALL, 0, os.WEXITED | os.WNOHANG | os.WNOWAIT)
        except ChildProcessError:
            return False
        if info is None:
            return True
        pid = info.si_pid
        if pid == child.pid and child.returncode is None:
            child.wait()
        else:
            _collect_adoption(info, adopted, examples)


def monitored_batch(command, env, work, timeout):
    """Include any surviving descendants in the wall time, deadline and exit decision."""
    import resource

    peak, adopted, examples = {}, Counter(), []
    deadlines = {}
    interrupted = None

    def cancel(signum, frame):
        nonlocal interrupted
        interrupted = signum

    handlers = {s: signal.signal(s, cancel) for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    started = time.monotonic()
    timed_out = False
    try:
        with subprocess.Popen(command, env=env, cwd=work, start_new_session=True, stdout=sys.stderr) as child:
            while _drain(child, adopted, examples):
                _sample(peak)
                if not interrupted and time.monotonic() - started >= timeout:
                    timed_out = True
                if interrupted or timed_out:
                    _stop_children(deadlines)
                time.sleep(0.05)
    finally:
        for signum, handler in handlers.items():
            signal.signal(signum, handler)
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    return {
        "seconds": round(time.monotonic() - started, 2),
        "child_cpu_seconds": round(after.ru_utime + after.ru_stime - before.ru_utime - before.ru_stime, 2),
        "cgroup_peak_tasks": peak.get("pids"), "cgroup_peak_bytes": peak.get("memory"),
        "worker_pid": child.pid, "exit_code": child.returncode, "timed_out": timed_out, "interrupted": interrupted,
        "adopted": dict(adopted), "adoption_examples": examples,
    }


def _execution(root, installed, work):
    env = dict(os.environ, OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1", PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
               PIP_NO_INDEX="1", PIP_DISABLE_PIP_VERSION_CHECK="1", PYTHONDONTWRITEBYTECODE="1")
    for key in ("PYTHONPATH", "PYTEST_ADDOPTS", "PYTEST_PLUGINS"):
        env.pop(key, None)
    env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env.get("PATH", os.defpath)
    command = [sys.executable, "-B"]
    if installed:
        command.append("-I")
    check = "from importlib.util import find_spec; print(find_spec('anaconda_harness').origin)"
    result = subprocess.check_output([*command, "-c", check], cwd=work, env=env, text=True, timeout=10)
    package = Path(result.strip()).resolve(strict=True)
    if installed:
        expected = {Path(sysconfig.get_path(k)).resolve() for k in ("purelib", "platlib")}
        if package.parent.parent not in expected or package.is_relative_to(root / "anaconda_harness"):
            raise ValueError("Expected a wheel installed in this interpreter.")
    elif package != (root / "anaconda_harness" / "__init__.py").resolve():
        raise ValueError("Expected to import Anaconda from this checkout.")
    command += ["-m", "pytest", "-q", "-rs", "--tb=short", "-p", "no:cacheprovider"]
    if installed:
        command.append("--import-mode=importlib")
    return command, env


def run(root, modules, args):
    import fcntl

    with (root / "pyproject.toml").open("rb") as lock, TemporaryDirectory() as scratch:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("Another copy of this runner owns the checkout.") from None
        work = Path(scratch) if args.installed else root
        command, env = _execution(root, args.installed, work)
        baseline = _init_zombies()
        batches = []
        for i in range(0, len(modules), args.batch_size):
            names = modules[i:i + args.batch_size]
            print("Testing", *names, file=sys.stderr, flush=True)
            batch = monitored_batch([*command, *(root / "tests" / n for n in names)], env, work, args.timeout)
            batch.update(modules=names, new_orphaned_zombies=len(_init_zombies() - baseline))
            batches.append(batch)
            print(json.dumps(batch), file=sys.stderr, flush=True)
            if any(batch[k] for k in ("exit_code", "adopted", "new_orphaned_zombies", "timed_out", "interrupted")):
                break
        else:
            return {"complete": True, "baseline_zombies": len(baseline), "batches": batches}
        return {"complete": False, "baseline_zombies": len(baseline), "batches": batches}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--installed", action="store_true", help="test an installed wheel outside the checkout")
    parser.add_argument("--batch-size", type=int, choices=(1, 2, 3, 4), default=4)
    parser.add_argument("--timeout", type=int, default=900, help="seconds per batch, including descendants")
    parser.add_argument("modules", nargs="*", help="test module basenames, by default every test_*.py")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    available = sorted(path.name for path in (root / "tests").glob("test_*.py") if path.is_file())
    modules = args.modules or available
    if not modules or len(modules) != len(set(modules)) or set(modules) - set(available):
        parser.error("Select distinct module basenames from tests/test_*.py.")
    if args.timeout <= 0:
        parser.error("--timeout must be positive.")
    try:
        enable_collection()
        result = run(root, modules, args)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        parser.error(str(exc))
    result.update(python=sys.version.split()[0], installed=args.installed)
    print(json.dumps(result, indent=2))
    return 0 if result["complete"] else 1


if __name__ == "__main__":
    sys.exit(main())
