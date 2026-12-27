"""`anaconda ... | head` ends without an error when the reader closes the pipe."""
import os
from pathlib import Path
import subprocess
import sys

import pytest

import anaconda_harness

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Windows reports a closed pipe as another error")
_RUN = [sys.executable, "-c", "import sys; from anaconda_harness.launcher import main; sys.exit(main())"]


def _environment(tmp_path, unbuffered):
    # Subprocesses run outside the project. Use the same checkout or wheel as pytest.
    root = Path(anaconda_harness.__file__).resolve().parents[1]
    return {**os.environ, "PYTHONPATH": str(root), "ANACONDA_HOME": str(tmp_path / "perfil"),
            "ANACONDA_LANG": "source", "PYTHONUNBUFFERED": unbuffered}


def run(tmp_path, *args, program=_RUN, unbuffered="0"):
    """The command with a standard output that nobody reads."""
    reader, writer = os.pipe()
    os.close(reader)
    env = _environment(tmp_path, unbuffered)
    try:
        return subprocess.run([*program, *args], stdout=writer, stderr=subprocess.PIPE, text=True, cwd=tmp_path, env=env, timeout=60)
    finally:
        os.close(writer)


@pytest.mark.parametrize("args", [["--version"], ["--help"], ["--rules"], ["investigar", "CWE-208"], ["lentes"], ["--skills"]])
def test_a_closed_pipe_is_quiet(tmp_path, args):
    done = run(tmp_path, *args)
    assert (done.returncode, done.stderr) == (141, "")


def test_another_error_still_shows(tmp_path):
    done = run(tmp_path, "--report", "nada")
    assert done.returncode == 1 and "nada" in done.stderr


@pytest.mark.skipif(not os.path.exists("/dev/full"), reason="only Linux has a device that is always full")
@pytest.mark.parametrize("argument", ["--rules", "--help", "--version"])
@pytest.mark.parametrize("unbuffered", ["0", "1"])
def test_a_full_disk_is_not_a_closed_pipe(tmp_path, argument, unbuffered):
    env = _environment(tmp_path, unbuffered)
    with open("/dev/full", "w") as full:
        done = subprocess.run([*_RUN, argument], stdout=full, stderr=subprocess.PIPE, text=True, cwd=tmp_path, env=env, timeout=60)
    assert (done.returncode, done.stderr.strip()) == (1, "ANACONDA: The disk is full.")


_EXPERIMENT = [sys.executable, "-m", "anaconda_harness.experiment"]


@pytest.mark.parametrize("program, args", [
    (_RUN, ["rsi", "--help"]),
    (_RUN, ["rsi", "cycle", "--help"]),
    (_RUN, ["rsi", "status", "--format", "json"]),
    (_EXPERIMENT, ["--help"]),
    (_EXPERIMENT, ["context-check", "--list-pairs"]),
    (_EXPERIMENT, ["purple-team", "--suite", "all", "--list", "--format", "text"]),
])
@pytest.mark.parametrize("unbuffered", ["0", "1"])
def test_subcommands_report_failed_output_before_python_shutdown(tmp_path, program, args, unbuffered):
    done = run(tmp_path, *args, program=program, unbuffered=unbuffered)
    assert (done.returncode, done.stderr) == (141, "")
    if os.path.exists("/dev/full"):
        env = _environment(tmp_path, unbuffered)
        with open("/dev/full", "w") as full:
            done = subprocess.run([*program, *args], stdout=full, stderr=subprocess.PIPE, text=True,
                                  cwd=tmp_path, env=env, timeout=60)
        assert (done.returncode, done.stderr.strip()) == (1, "ANACONDA: The disk is full.")


_SCRIPT = [sys.executable, str(Path(__file__).resolve().parents[1] / "harness.py")]


@pytest.mark.parametrize("program,args", [
    (_RUN, ["--version", "--help"]),
    (_SCRIPT, ["--version"]),
    (_SCRIPT, ["--help"]),
])
@pytest.mark.parametrize("unbuffered", ["0", "1"])
def test_script_and_combined_options_report_a_closed_pipe(tmp_path, program, args, unbuffered):
    done = run(tmp_path, *args, program=program, unbuffered=unbuffered)
    assert (done.returncode, done.stderr) == (141, "")


def test_a_partial_write_does_not_turn_truncated_help_into_success(tmp_path):
    program = "import resource; resource.setrlimit(resource.RLIMIT_FSIZE, (768, 768)); " + _RUN[-1]
    output = tmp_path / "help.txt"
    with output.open("wb") as stream:
        done = subprocess.run([sys.executable, "-u", "-B", "-c", program, "--help"], cwd=tmp_path,
                              env=_environment(tmp_path, "1"), stdout=stream, stderr=subprocess.PIPE, timeout=60)
    assert output.stat().st_size == 768
    assert done.returncode == 1 and done.stderr.startswith(b"ANACONDA: ") and b"Traceback" not in done.stderr


def test_a_full_nonblocking_pipe_is_not_a_closed_pipe_or_success(tmp_path):
    reader, writer = os.pipe()
    try:
        os.set_blocking(writer, False)
        with pytest.raises(BlockingIOError):
            while True:
                os.write(writer, b"x" * 4096)
        done = subprocess.run([sys.executable, "-u", "-B", "-m", "anaconda_harness", "--version"],
                              cwd=tmp_path, env=_environment(tmp_path, "1"), stdout=writer, stderr=subprocess.PIPE, timeout=60)
    finally:
        os.close(reader)
        os.close(writer)
    assert done.returncode == 1 and done.stderr.startswith(b"ANACONDA: ") and b"Traceback" not in done.stderr


# What poll() of macOS answers for the writing end of a pipe: nothing if no event is asked for, and POLLHUP instead of POLLERR.
_MACOS = """
import select
class Poll:
    def register(self, fd, events=0):
        self.real, self.events = Real(), events
        self.real.register(fd, select.POLLOUT)
    def poll(self, timeout=None):
        found = self.real.poll(timeout) if self.events & select.POLLOUT else []
        return [(fd, select.POLLHUP if event & select.POLLERR else event) for fd, event in found]
Real, select.poll = select.poll, Poll
"""


@pytest.mark.parametrize("args", [["--help"], ["--version"], ["--rules"], ["rsi", "--help"]])
@pytest.mark.parametrize("unbuffered", ["0", "1"])
def test_a_closed_pipe_is_recognized_as_macos_reports_it(tmp_path, args, unbuffered):
    done = run(tmp_path, *args, program=[*_RUN[:-1], _MACOS + _RUN[-1]], unbuffered=unbuffered)
    assert (done.returncode, done.stderr) == (141, "")


def test_a_broken_pipe_of_another_program_is_not_a_closed_output(tmp_path):
    program = _MACOS + "import sys; from anaconda_harness import launcher; print('kept', launcher.reader_left()); sys.stdout.flush()"
    done = subprocess.run([sys.executable, "-B", "-c", program], cwd=tmp_path, env=_environment(tmp_path, "1"), capture_output=True, text=True, timeout=60)
    assert (done.returncode, done.stdout.strip(), done.stderr) == (0, "kept False", "")
