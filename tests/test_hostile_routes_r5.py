"""Hostile repository text must not stall question routing: each route stays under a wall-clock limit.

Each (language, shape) runs in a child process so a regression times out instead of hanging the suite.
Shapes are about 46 KB: keyword + spaces, keyword + newlines, 2000 bare imports, unclosed braces/strings and
one long line. Routes: whole cited file, trace frame, cited function and a function named without a file.
"""
import json
import subprocess
import sys

from pathlib import Path

import pytest

import anaconda_harness
from anaconda_harness.experiment_data import fixture_repository


# The CI tests live in the checkout, but the package under test is the installed
# wheel. Its verified Java parser must also be available to the isolated child.
ROOT = Path(anaconda_harness.__file__).resolve().parents[1]
LIMIT_SECONDS = 3.0
SIZE = 46 * 1024
# Each header imports and calls the sibling file, so dependency analysis runs on the hostile text too.
HEADERS = {
    ".ts": ("import", 'import { g } from "./y";\nexport function soma_total(): number {\n  const a = g();\n  return a;\n}\n'),
    ".rs": ("use", "use crate::y::g;\npub fn soma_total() -> u32 {\n    let a = g();\n    a\n}\n"),
    ".go": ("func (", "package x\n\nfunc soma_total() int {\n\ta := g()\n\treturn a\n}\n"),
    ".java": ("import", "class X {\n  int soma_total() {\n    return new Y().g();\n  }\n"),
    ".py": ("import", "from .y import g\n\n\ndef soma_total():\n    a = g()\n    return a\n\n"),
}
OPENERS = {".ts": "class A {\n", ".rs": "impl A {\n", ".go": "func (a A) g() {\n", ".java": "class A {\n",
           ".py": "def g(:\n"}
SIBLING = {".ts": "export function g(): number {\n  return 1;\n}\n", ".rs": "pub fn g() -> u32 {\n    1\n}\n",
           ".go": "package x\n\nfunc g() int {\n\treturn 1\n}\n", ".java": "class Y {\n  int g() {\n    return 1;\n  }\n}\n",
           ".py": "def g():\n    return 1\n"}


def _payload(suffix, shape):
    keyword, header = HEADERS[suffix]
    room = SIZE - len(header) - 8
    if shape == "spaces":
        body = keyword + " " * room + "x\n"
    elif shape == "newlines":
        body = keyword + "\n" * min(room, 11_000) + "x\n"
    elif shape == "imports":
        body = ("use a\n" if suffix == ".rs" else "import a\n") * 2000
    elif shape == "unclosed":
        opener = OPENERS[suffix]
        body = opener * (room // len(opener) - 1) + '"'
    else:
        body = "f(" + "a, " * (room // 3 - 1) + "\n"
    return header + body[:room]


def _paths(suffix):
    return ("src/X.java", "src/Y.java") if suffix == ".java" else (f"src/x{suffix}", f"src/y{suffix}")


_CHILD = r"""
import json, sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[4])
from anaconda_harness import conversation
from anaconda_harness.conversation import Revision
from anaconda_harness.policy import ScopePolicy
assert Path(conversation.__file__).resolve().parents[1] == Path(sys.argv[4]), conversation.__file__
repo, commit, path = sys.argv[1], sys.argv[2], sys.argv[3]
revision = Revision(Path(repo), Path(repo), commit, ".", Path(repo).parent / "profile", ScopePolicy())
questions = {
    "whole": f"Explique `{path}`",
    "frame": f"Error at soma_total ({path}:3:10)",
    "cited": f"Explique `soma_total` em `{path}`",
    "named": "por que `soma_total` falha",
}
for route, question in questions.items():
    start = time.perf_counter()
    try:
        conversation._build_context(revision, 200_000, conversation._question_target(question), question=question)
    except ValueError:
        pass
    print(json.dumps([route, time.perf_counter() - start]), flush=True)
"""


@pytest.mark.parametrize("shape", ["spaces", "newlines", "imports", "unclosed", "longline"])
@pytest.mark.parametrize("suffix", [".ts", ".rs", ".go", ".java", ".py"])
def test_hostile_file_routes_stay_fast(tmp_path, suffix, shape):
    path, sibling = _paths(suffix)
    repo = tmp_path / "repo"
    files = {path: _payload(suffix, shape), sibling: SIBLING[suffix]}
    if suffix == ".py":
        files["src/__init__.py"] = ""
    commit = fixture_repository(repo, files, "hostil")
    timings = {}
    try:
        done = subprocess.run([sys.executable, "-I", "-c", _CHILD, str(repo), commit, path, str(ROOT)],
                              capture_output=True, text=True, timeout=4 * LIMIT_SECONDS + 15, cwd=str(tmp_path))
        assert done.returncode == 0, done.stderr
        output = done.stdout
    except subprocess.TimeoutExpired as expired:
        output = expired.stdout.decode() if isinstance(expired.stdout, bytes) else (expired.stdout or "")
        timings["timeout"] = float("inf")
    for line in output.splitlines():
        route, seconds = json.loads(line)
        timings[route] = seconds
    slow = {route: round(seconds, 2) for route, seconds in timings.items() if seconds > LIMIT_SECONDS}
    assert len(timings) >= 4 and not slow, timings
