"""Exercise the optional Linux runner and synthetic checkouts in private processes."""
import json
from pathlib import Path
import runpy
import subprocess
import sys

import pytest

RUNNER = Path(__file__).resolve().parents[1] / "tools" / "run_local_tests.py"
pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux") or not Path("/proc/self/stat").is_file(),
                                reason="Linux child subreaper with /proc")


def test_checkout_lock_rejects_overlap_before_starting_tests(tmp_path):
    import fcntl

    run = runpy.run_path(str(RUNNER))["run"]
    with (tmp_path / "pyproject.toml").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(RuntimeError, match="Another copy"):
            run(tmp_path, ["test_local_test_runner.py"], None)


def test_runner_refuses_duplicate_or_outside_modules():
    for names in (["test_purple_team.py"] * 2, ["../test_purple_team.py"]):
        result = subprocess.run([sys.executable, "-I", str(RUNNER), *names], capture_output=True, text=True, timeout=10)
        assert result.returncode == 2 and not result.stdout and "distinct module basenames" in result.stderr


_DRIVER = """
import json, os, runpy, sys
from pathlib import Path
runner = runpy.run_path(sys.argv[1])
runner["enable_collection"]()
command = [sys.executable, "-I", "-c", sys.argv[2], str(os.getpid())]
print(json.dumps(runner["monitored_batch"](command, dict(os.environ), Path.cwd(), timeout=2)))
"""


def _run(tmp_path, program):
    completed = subprocess.run([sys.executable, "-I", "-c", _DRIVER, str(RUNNER), program],
                               cwd=tmp_path, check=True, text=True, capture_output=True, timeout=12)
    return json.loads(completed.stdout)


def test_deadline_includes_surviving_child_and_records_its_session(tmp_path):
    result = _run(tmp_path, """
import subprocess, sys
from pathlib import Path
child = subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(6)", "unreported-argument"])
Path("child").write_text(str(child.pid))
""")
    pid = int((tmp_path / "child").read_text())
    assert result["exit_code"] == 0 and result["timed_out"]
    assert sum(result["adopted"].values()) == 1
    event, = result["adoption_examples"]
    assert event["pid"] == pid and event["session"] == result["worker_pid"]
    assert "signal" in event and "unreported-argument" not in json.dumps(result)
    assert not Path(f"/proc/{pid}").exists()


def test_worker_can_observe_its_orphaned_descendant_being_reaped(tmp_path):
    result = _run(tmp_path, """
import os, time
from pathlib import Path
pid = os.fork()
if pid == 0:
    descendant = os.fork()
    if descendant:
        Path("descendant").write_text(str(descendant))
    os._exit(0)
os.waitpid(pid, 0)
target = Path("/proc") / Path("descendant").read_text()
while target.exists():
    time.sleep(0.02)
""")
    assert result["exit_code"] == 0 and not result["timed_out"]
    event, = result["adoption_examples"]
    assert event["exit_code"] == 0 and event["pid"] == int((tmp_path / "descendant").read_text())


def test_hangup_stops_worker_and_reaps_its_descendant(tmp_path):
    import signal

    result = _run(tmp_path, """
import os, signal, subprocess, sys, time
from pathlib import Path
child = subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(3)"])
Path("child").write_text(str(child.pid))
os.kill(int(sys.argv[1]), signal.SIGHUP)
time.sleep(3)
""")
    assert result["interrupted"] == signal.SIGHUP and not result["timed_out"]
    assert result["exit_code"] == -signal.SIGTERM
    event, = result["adoption_examples"]
    assert event["pid"] == int((tmp_path / "child").read_text())
    assert event["signal"] == signal.SIGTERM


@pytest.mark.parametrize("ignore", [False, True])
def test_a_late_adoption_gets_its_own_chance_to_exit(tmp_path, ignore):
    import signal

    result = _run(tmp_path, f"""
import os, signal, subprocess, sys, time
from pathlib import Path
if {ignore}:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
child = subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(9)"])
Path("child").write_text(str(child.pid))
signal.signal(signal.SIGTERM, signal.SIG_IGN)
os.kill(int(sys.argv[1]), signal.SIGHUP)
time.sleep(9)
""")
    assert result["interrupted"] == signal.SIGHUP and not result["timed_out"]
    assert result["exit_code"] == -signal.SIGKILL
    event, = result["adoption_examples"]
    assert event["pid"] == int((tmp_path / "child").read_text())
    assert event["signal"] == (signal.SIGKILL if ignore else signal.SIGTERM)
    assert not Path(f"/proc/{event['pid']}").exists()


@pytest.mark.parametrize("cleanup, worker_status, adoptions", [
    ("pass", 0, 0),
    ("import os, atexit\natexit.register(os._exit, 42)", 42, 0),
    ("import os\nif os.fork() == 0: os._exit(0)", 0, 1),
])
def test_inherited_ignored_sigchld_preserves_exit_status_and_adoptions(tmp_path, cleanup, worker_status, adoptions):
    script = tmp_path / "tools" / RUNNER.name
    script.parent.mkdir()
    script.write_bytes(RUNNER.read_bytes())
    (tmp_path / "pyproject.toml").touch()
    (tmp_path / "anaconda_harness").mkdir()
    (tmp_path / "anaconda_harness/__init__.py").touch()
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_first.py").write_text(cleanup + "\ndef test_ok(): pass\n", encoding="utf-8")
    (tests / "test_next.py").write_text("def test_next(): pass\n", encoding="utf-8")
    launcher = """import os, signal, sys
signal.signal(signal.SIGCHLD, signal.SIG_IGN)
os.execv(sys.executable, [sys.executable, "-B", *sys.argv[1:]])
"""
    result = subprocess.run([sys.executable, "-I", "-c", launcher, str(script), "--require-all-passed",
                             "--batch-size", "1", "test_first.py", "test_next.py"],
                            cwd=tmp_path, capture_output=True, text=True, timeout=40)
    report = json.loads(result.stdout)
    first = report["batches"][0]
    accepted = not worker_status and not adoptions
    assert first["pytest"]["passed"] == first["pytest"]["selected"] == 1
    assert first["exit_code"] == worker_status
    assert sum(first["adopted"].values()) == adoptions
    assert first["accepted"] is report["complete"] is accepted
    assert len(report["batches"]) == (2 if accepted else 1)
    assert result.returncode == (0 if accepted else 1)
