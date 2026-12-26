"""The isolated Windows parser launcher must gate imports, leave stdin intact and stay lightweight."""
from pathlib import Path
import json
import os
import shutil
import subprocess
import sys

import pytest

from anaconda_harness import windows_job


_WORKER = """
import os
import sys

with open(os.path.join(os.path.dirname(__file__), 'started'), 'xb') as stream:
    stream.write(b'loaded')


def main():
    import json
    print(json.dumps({
        'args': sys.argv[1:],
        'sent': sys.stdin.buffer.read().hex(),
        'isolated': sys.flags.isolated,
        'no_site': sys.flags.no_site,
        'bytecode': not sys.dont_write_bytecode,
        'path': sys.path,
        'controller': [name for name in ('ctypes', 'subprocess') if name in sys.modules],
    }))
"""


@pytest.fixture
def launch(tmp_path):
    source = Path(windows_job.__file__).resolve().parent
    install = tmp_path / "local tools" / "anaconda_harness"
    worker = install / "_syntax"
    worker.mkdir(parents=True)
    for name in ("windows_job.py", "typescript_context.py"):
        shutil.copyfile(source / name, install / name)
    (worker / "__init__.py").touch()
    (worker / "worker.py").write_text(_WORKER, encoding="utf-8")
    external = tmp_path / "checkout"
    (external / "_syntax").mkdir(parents=True)
    (external / "_syntax" / "__init__.py").write_text("raise RuntimeError('checkout imported')", encoding="utf-8")
    env = dict(os.environ, PYTHONPATH=str(external))
    command = [sys.executable, "-I", "-S", str(install / "windows_job.py"), "--own-worker"]

    def run(data, args):
        result = subprocess.run([*command, *args], input=data, capture_output=True, cwd=external, env=env, timeout=30)
        assert not list(install.rglob("*.pyc"))
        return result, worker / "started"

    return run


@pytest.mark.parametrize("data", [b"", b"\n", b"\x01\x00", b" \x00", b"\xff", b"{}"])
def test_parent_must_release_the_worker_before_its_first_import(launch, data):
    result, marker = launch(data, ["--outline"])
    assert not marker.exists()
    assert (result.returncode, result.stdout, result.stderr) == (1, b"", b"")


@pytest.mark.parametrize("args", [
    ["--deps-batch", "grammars"], ["--outline", "parser path"], ["--check-insertions", "grammar"],
    [".rs", "lookup", "grammar", "--with-deps"], [".ts", "item", "types", "--deps"],
])
def test_parser_starts_without_controller_imports_and_reads_the_entire_request(launch, args, tmp_path):
    data = b"\x00\xff\r\n" + "função".encode("utf-8") + b"\x00" + b"x" * 65536
    result, marker = launch(b"\x00" + data, args)
    assert (result.returncode, result.stderr) == (0, b"")
    assert marker.read_bytes() == b"loaded"
    info = json.loads(result.stdout)
    for directory in info.pop("path"):
        assert not Path(directory).resolve().is_relative_to(tmp_path)
    assert info.pop("sent") == data.hex()
    assert info == {"args": args, "isolated": 1, "no_site": 1, "bytecode": False, "controller": []}
