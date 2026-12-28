"""Run a trusted checkout's tests in small sequential batches under a Linux child subreaper.

The checkout lock coordinates copies of this script. Test output and progress go
to stderr. Redirect stdout to save a JSON report, including adopted children
and separate counts for passed, failed, skipped and expected outcomes.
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
    # An inherited SIG_IGN discards worker and adopted child statuses before waitid can see them.
    signal.signal(signal.SIGCHLD, signal.SIG_DFL)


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
            while True:
                active = _drain(child, adopted, examples)
                if not interrupted and time.monotonic() - started >= timeout:
                    timed_out = True
                if not active:
                    break
                _sample(peak)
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


def _pytest_worker():
    """Run pytest in the worker. Persist only aggregate counts after pytest itself returns."""
    # Restore the checkout path used by python -m pytest. An isolated wheel worker has no empty path.
    if sys.path[:1] == [""]:
        sys.path[0] = os.getcwd()
    import pytest
    import warnings
    from unittest import SkipTest

    receipt = Path(sys.argv.pop(1))
    requested = {Path(name) for name in sys.argv[1:]}
    subtest = getattr(pytest, "SubtestReport", ())  # pytest 9 adds subtests
    outcomes = ("passed", "skipped", "failed", "xfailed", "xpassed")

    class Results:
        def __init__(self):
            self.discovered, self.selected = Counter(), Counter()
            self.modules, self.skipped_modules = set(), set()
            self.collection_errors = self.collection_warnings = self.internal_errors = 0
            self.reports, self.subtests = {}, Counter()
            self.calls = {}
            self.finished = None
            self.interrupted = self.invalid = False

        def pytest_itemcollected(self, item):
            self.discovered[item.nodeid] += 1

        def pytest_collection_finish(self, session):
            self.selected.update(item.nodeid for item in session.items)
            self.modules.update(item.path for item in session.items)

        @pytest.hookimpl(wrapper=True)
        def pytest_collection(self):
            # pytest has installed its filters by now. Narrow each ignore rule only
            # for collection warnings, keeping earlier rules (especially -W error).
            with warnings.catch_warnings():
                # Python 3.14 can store the active filters in a context variable.
                filters = warnings._get_filters() if hasattr(warnings, "_get_filters") else warnings.filters
                for index in reversed(range(len(filters))):
                    action, message, category, module, line = filters[index]
                    if action == "ignore" and issubclass(pytest.PytestCollectionWarning, category):
                        filters.insert(index, ("always", message, pytest.PytestCollectionWarning, module, line))
                return (yield)

        def pytest_warning_recorded(self, warning_message, when):
            if when == "collect" and issubclass(warning_message.category, pytest.PytestCollectionWarning):
                self.collection_warnings += 1

        @pytest.hookimpl(wrapper=True)
        def pytest_make_collect_report(self, collector):
            report = yield
            # pytest retains the original call until the collection hooks return. A wrapper
            # can change the outcome of a failed class beneath an otherwise passing module.
            call = getattr(report, "call", None)
            error = call.excinfo.value if call is not None and call.excinfo is not None else None
            if report.failed or (error is not None and not isinstance(error, (pytest.skip.Exception, SkipTest))):
                self.collection_errors += 1
            elif report.skipped or error is not None:
                self.skipped_modules.add(collector.path)
            return report

        def pytest_keyboard_interrupt(self, excinfo):
            if not (self.collection_errors and isinstance(excinfo.value, pytest.Session.Interrupted)):
                self.interrupted = True

        def pytest_internalerror(self):
            self.internal_errors += 1

        def pytest_configure(self, config):
            # Some pytest versions parse -o in project addopts after building the ini values.
            # Restore the last override before pytest applies its own -W and per-test filters.
            for option in reversed(config.getoption("override_ini") or ()):
                key, _, value = option.partition("=")
                if key == "filterwarnings":
                    config.getini(key)[:] = [line.strip() for line in value.splitlines() if line.strip()]
                    break

            # A conftest wrapper can run outside even a tryfirst wrapper. Observe the whole
            # hook chain, including an exit after the last test and before session shutdown.
            undo = config.pluginmanager.add_hookcall_monitoring(self.before, self.after)
            config.add_cleanup(undo)

        def before(self, name, implementations, arguments):
            if name == "pytest_runtest_makereport":
                self.capture(arguments["item"], arguments["call"])

        def capture(self, item, call):
            key = item.nodeid, call.when
            if key in self.calls and self.calls[key][0]:
                return
            exception = call.excinfo.value if call.excinfo is not None else None
            skip = isinstance(exception, (pytest.skip.Exception, SkipTest))
            xfail = isinstance(exception, pytest.xfail.Exception) or item.get_closest_marker("xfail") is not None
            self.calls[key] = exception is not None, skip, xfail

        def after(self, result, name, implementations, arguments):
            if name == "pytest_sessionfinish":
                if result.exception is not None:
                    self.interrupted = True
                else:
                    self.finished = arguments["exitstatus"]
                    if arguments["session"].testsfailed:
                        self.invalid = True
            elif name == "pytest_runtest_makereport" and arguments["call"].excinfo is not None:
                # unittest attaches its exception during this hook rather than before it.
                self.capture(arguments["item"], arguments["call"])
            elif name == "pytest_runtest_logreport" and result.exception is None:
                self.record(arguments["report"])

        def record(self, report):
            outcome = report.outcome
            if hasattr(report, "wasxfail") and not report.failed:
                outcome = "xfailed" if report.skipped else "xpassed"
            facts = self.calls.pop((report.nodeid, report.when), None)
            if facts is None:
                self.invalid = True
                return
            # An exception rewritten as a pass or unrelated skip still fails. Strict
            # XPASS, by contrast, is a failed call report without an underlying exception.
            raised, skip, xfail = facts
            if raised and not (report.failed or skip and report.skipped or xfail and outcome == "xfailed"):
                outcome = "failed"
            elif not raised and report.failed and xfail:
                outcome = "xpassed"
            if isinstance(report, subtest):
                self.subtests[outcome if outcome in outcomes else "unfinished"] += 1
                return
            phases = self.reports.setdefault(report.nodeid, {})
            if report.when in phases:
                self.invalid = True
            phases[report.when] = outcome

        def outcome(self, node):
            phases = self.reports.get(node, {})
            if "failed" in (phases.get("setup"), phases.get("teardown")):
                return "errors"
            if "setup" not in phases or "teardown" not in phases:
                return "unfinished"
            for result in ("failed", "xpassed", "xfailed", "skipped"):
                if result in phases.values():
                    return result
            if all(phases.get(stage) == "passed" for stage in ("setup", "call", "teardown")):
                return "passed"
            return "unfinished"

        def summary(self, status):
            counts = Counter(self.outcome(node) for node in self.selected)
            complete = (
                self.finished == status == 0 and not self.interrupted and not self.invalid and not self.calls
                and not self.collection_errors and not self.internal_errors
                and self.discovered == self.selected and all(n == 1 for n in self.selected.values())
                and bool(self.selected) and set(self.selected) == set(self.reports)
                and requested == self.modules | self.skipped_modules
                and not any(counts[k] for k in ("failed", "xpassed", "errors", "unfinished"))
                and not any(self.subtests[k] for k in ("failed", "xpassed", "unfinished"))
            )
            return {
                "complete": complete, "selected": self.selected.total(),
                "deselected": (self.discovered - self.selected).total(),
                "skipped_modules": len(self.skipped_modules), "collection_errors": self.collection_errors,
                "collection_warnings": self.collection_warnings,
                "internal_errors": self.internal_errors, "interrupted": self.interrupted,
                **{k: counts[k] for k in (*outcomes, "errors", "unfinished")},
                "subtests": {k: self.subtests[k] for k in (*outcomes, "unfinished")},
            }

    results = Results()
    options = ["-q", "-rs", "--tb=short", "-p", "no:cacheprovider", "--strict-config", "--strict-markers"]
    # A project can turn the built-in warning recorder off in addopts.
    options.extend(["-p", "warnings"])
    if sys.flags.isolated:
        options.append("--import-mode=importlib")
    status = pytest.main([*options, *sys.argv[1:]], plugins=[results])
    receipt.write_text(json.dumps(results.summary(status)), encoding="ascii")
    return int(status)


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
    launch = "import runpy, sys; sys.exit(runpy.run_path(sys.argv.pop(1))['_pytest_worker']())"
    command += ["-c", launch, str(Path(__file__).resolve())]
    return command, env


def _accepted(batch, require_all_passed):
    if batch["exit_code"] != 0 or any(batch[k] for k in ("adopted", "new_orphaned_zombies", "timed_out", "interrupted")):
        return False
    counts = batch["pytest"]
    if not counts or not counts["complete"]:
        return False
    if not require_all_passed:
        return True
    return (0 < counts["selected"] == counts["passed"] and not counts["skipped_modules"]
            and not counts["collection_warnings"]
            and all(n == 0 for outcome, n in counts["subtests"].items() if outcome != "passed"))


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
            receipt = Path(scratch) / f"pytest-{i}.json"
            batch = monitored_batch([*command, receipt, *(root / "tests" / n for n in names)], env, work, args.timeout)
            try:
                batch["pytest"] = json.loads(receipt.read_text(encoding="ascii"))
            except (FileNotFoundError, ValueError):
                # os._exit(0) can otherwise look identical to a successful suite.
                batch["pytest"] = None
            batch.update(modules=names, new_orphaned_zombies=len(_init_zombies() - baseline))
            batch["accepted"] = _accepted(batch, getattr(args, "require_all_passed", False))
            batches.append(batch)
            print(json.dumps(batch), file=sys.stderr, flush=True)
            if not batch["accepted"]:
                break
        else:
            return {"complete": bool(batches), "baseline_zombies": len(baseline), "batches": batches}
        return {"complete": False, "baseline_zombies": len(baseline), "batches": batches}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--installed", action="store_true", help="test an installed wheel outside the checkout")
    parser.add_argument("--require-all-passed", action="store_true",
                        help="reject collection warnings, skipped modules, skips and expected failures, "
                             "including in subtests")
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
    result.update(python=sys.version.split()[0], installed=args.installed, require_all_passed=args.require_all_passed)
    print(json.dumps(result, indent=2))
    return 0 if result["complete"] else 1


if __name__ == "__main__":
    sys.exit(main())
