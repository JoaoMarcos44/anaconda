"""`anaconda ... | head` ends without an error when the reader closes the pipe."""
import os
import subprocess
import sys

import pytest

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Windows reports a closed pipe as another error")
_RUN = [sys.executable, "-c", "import sys; from anaconda_harness.launcher import main; sys.exit(main())"]


def run(tmp_path, *args):
    """The command with a standard output that nobody reads."""
    reader, writer = os.pipe()
    os.close(reader)
    env = {**os.environ, "ANACONDA_HOME": str(tmp_path / "perfil"), "ANACONDA_LANG": "source"}
    try:
        return subprocess.run([*_RUN, *args], stdout=writer, stderr=subprocess.PIPE, text=True, cwd=tmp_path, env=env, timeout=60)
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
    env = {**os.environ, "ANACONDA_HOME": str(tmp_path / "perfil"), "ANACONDA_LANG": "source", "PYTHONUNBUFFERED": unbuffered}
    with open("/dev/full", "w") as full:
        done = subprocess.run([*_RUN, argument], stdout=full, stderr=subprocess.PIPE, text=True, cwd=tmp_path, env=env, timeout=60)
    assert (done.returncode, done.stderr.strip()) == (1, "ANACONDA: The disk is full.")
