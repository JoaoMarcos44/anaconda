"""Exercise the optional Linux runner in private processes, without invoking a nested test suite."""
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
