"""Public data and diagnostics through a redirected Windows or POSIX command."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

import anaconda_harness


ROOT = Path(anaconda_harness.__file__).resolve().parents[1]
_WINDOWS_FULL = """
import sys
from anaconda_harness.launcher import main

class FullDisk:
    def __getattr__(self, name):
        return getattr(sys.__stdout__, name)

    def write(self, text):
        raise OSError("[WinError 112] Espaço insuficiente no disco")

sys.stdout = FullDisk()
raise SystemExit(main())
"""


def _run(tmp_path, language, encoding, *args):
    env = {**os.environ, "PYTHONPATH": str(ROOT), "ANACONDA_HOME": str(tmp_path / "profile"),
           "ANACONDA_LANG": language, "PYTHONIOENCODING": encoding, "MSYSTEM": "MINGW64"}
    return subprocess.run([sys.executable, "-B", *args], cwd=tmp_path, env=env, stdin=subprocess.DEVNULL,
                          capture_output=True, timeout=60)


@pytest.mark.parametrize("language,encoding,message", [
    ("pt", "cp850", "ANACONDA: O disco está cheio."),
    ("en", "ascii", "ANACONDA: The disk is full."),
])
def test_version_with_other_flags_propagates_a_windows_write_failure(tmp_path, language, encoding, message):
    done = _run(tmp_path, language, encoding, "-u", "-c", _WINDOWS_FULL, "--skills", "--version")
    assert (done.returncode, done.stdout, done.stderr.decode(encoding).splitlines()) == (1, b"", [message])


@pytest.mark.parametrize("language,encoding", [("pt", "cp850"), ("en", "cp1252"), ("pt", "ascii"), ("en", "utf-8")])
def test_redirected_json_round_trips_public_labels(tmp_path, language, encoding):
    label = r"ação · café 日本語 🚂 \u1234 /help /ajuda"
    payload = {"failure_id": label, "conditions": [label], "observations": [
        {"conditions": [label], "outcome": "fail", "failure_id": label},
        {"conditions": [], "outcome": "pass"},
    ]}
    source = tmp_path / "case.json"
    source.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    done = _run(tmp_path, language, encoding, "-u", "-m", "anaconda_harness", "--minimize", source.name)
    assert done.returncode == 0 and done.stderr == b""
    result = json.loads(done.stdout.decode(encoding))
    assert (result["failure_id"], result["original"], result["reduced"]) == (label, [label], [label])
    assert result["one_minimal"] is True
