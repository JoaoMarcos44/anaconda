"""Read metadata and approved bytes from one short-lived Git process per question."""
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
import subprocess
import sys
import time

import pytest

from anaconda_harness import git_batch, git_cache, snapshot
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.experiment_data import fixture_repository


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "project"
    fixture_repository(root, {"shop.py": "def total():\n    return 123\n", "other.py": "x = 1\n"}, "two files")
    return root


def observe(monkeypatch, replacement=None):
    """Keep the real pipes, even when simulating an older Git or a broken pipe."""
    processes, original = [], subprocess.Popen.__init__

    def record(self, command, *args, **kwargs):
        if "--batch-command" in command:
            processes.append(self)
            if replacement:
                command = [sys.executable, "-I", "-S", "-B", "-c", replacement]
        original(self, command, *args, **kwargs)

    monkeypatch.setattr(subprocess.Popen, "__init__", record)
    return processes


def closed(processes):
    assert processes
    for process in processes:
        assert process.poll() is not None
        assert process.stdin.closed and process.stdout.closed


def test_reader_leaves_before_prompt_confirmation_or_token_count(repo, tmp_path, monkeypatch):
    processes = observe(monkeypatch)
    source = GitScope(repo, ".", tmp_path / "profile")
    seen = []

    def count(text):
        closed(processes)
        assert "return 123" in text
        seen.append("preview")
        return 42

    def decline(context):
        closed(processes)
        assert "shop.py" in context.paths
        seen.append("confirm")
        return False

    chat = Conversation()
    chat.preview("Explain shop.py", ChatSettings(), source, count_tokens=count)
    with pytest.raises(ValueError, match="Cancelado"):
        chat.ask("Explain shop.py", ChatSettings(), source, confirm=decline)
    assert seen == ["preview", "confirm"]
    assert len(processes) == 2


@pytest.mark.parametrize("fmt", ["sha1", "sha256"])
def test_multiple_batches_match_raw_git_and_never_request_denied_or_oversized_contents(tmp_path, monkeypatch, fmt):
    repo = tmp_path / "pasta com espaço"
    repo.mkdir()
    executable = snapshot._git_executable(tmp_path)

    def git(*args, data=None):
        return subprocess.run([executable, "-C", str(repo), *args], env=snapshot._environment(), input=data,
                              capture_output=True, check=True, timeout=30).stdout.strip()

    git("init", "-q", "--template=", "--object-format=" + fmt)
    expected = {f"f{x}.py": f"n = {x}\n".encode() for x in range(290)}
    expected.update({"binary.py": bytes(range(256)), "empty.py": b"", "extra.py": b"a" * snapshot.MAX_FILE_BYTES})
    denied = {"token.py": b"omit", "denied.py": b"policy", "ignored.jpg": b"image"}
    for path, data in {**expected, **denied, "large.py": b"z" * (snapshot.MAX_FILE_BYTES + 1)}.items():
        (repo / path).write_bytes(data)
    git("-c", "core.autocrlf=false", "add", "--", ".")
    git("-c", "user.name=A", "-c", "user.email=a@a", "commit", "-qm", "batch")
    forbidden = {git("hash-object", "--stdin", data=data) for data in denied.values()}
    processes = observe(monkeypatch)
    requests, original = [], snapshot._run

    def record(root, args, env, deadline, data=None):
        if args[0] == "cat-file":
            requests.append((args[1] == "--batch", set(data.splitlines())))
        return original(root, args, env, deadline, data)

    monkeypatch.setattr(snapshot, "_run", record)
    with git_batch.for_question():
        index = snapshot.inventory(repo, ".", permits=lambda path: path != "denied.py")
        assert dict(snapshot.scan(index, index.entries, time.monotonic() + 30)) == expected
        assert index.size_limits == {"large.py": snapshot.MAX_FILE_BYTES}
    closed(processes)
    assert len(processes) == 1
    assert not any(ids & forbidden for _, ids in requests)
    assert set().union(*(ids for read, ids in requests if read)) == {e.oid.encode() for e in index.entries.values()}


def test_separate_roots_environments_threads_and_copied_contexts(repo, tmp_path, monkeypatch):
    other = tmp_path / "other"
    fixture_repository(other, {"shop.py": "return_value = 42\n"}, "other")
    processes = observe(monkeypatch)
    with pytest.raises(KeyboardInterrupt), git_batch.for_question():
        index = snapshot.inventory(repo, ".")
        saved = copy_context()
        assert dict(snapshot.capture(other, ".").files) == {"shop.py": "return_value = 42\n"}
        env = {**snapshot._environment(), "TZ": "other"}
        oid = index.entries["shop.py"].oid.encode()
        assert b"return 123" in snapshot._run(repo, ["cat-file", "--batch"], env, time.monotonic() + 20, oid + b"\n")
        with ThreadPoolExecutor(max_workers=1) as pool:
            assert pool.submit(saved.run, git_batch._current).result() is None
        raise KeyboardInterrupt
    assert saved.run(git_batch._current) is saved.run(git_cache.current) is None
    closed(processes)
    assert len(processes) == 1


def test_older_git_uses_regular_batches(repo, monkeypatch):
    expected = snapshot.capture(repo, ".")
    processes = observe(monkeypatch, "import sys; sys.exit(129)")
    with git_batch.for_question():
        assert snapshot.capture(repo, ".") == expected
    closed(processes)
    assert len(processes) == 1


_OID = b"2" * 40
_PRELUDE = """
import sys, time
source, out = sys.stdin.buffer, sys.stdout.buffer
request = source.readline()
assert source.readline() == b'flush\\n'
oid = request.split()[1]
"""
_INFO = """
out.write(oid + b' blob 3\\n')
out.flush()
"""
_NEXT = """
assert source.readline() == b'contents ' + oid + b'\\n'
assert source.readline() == b'flush\\n'
"""


@pytest.mark.parametrize("behavior", [
    "sys.exit(1)", "out.write(b'short')", "out.write(oid + b' missing\\n')",
    "out.write(oid + b' tree 3\\n')", "out.write(b'a' * 200 + b'\\n')",
    _INFO + "sys.exit(2)", _INFO + "sys.exit(129)", _INFO + "out.write(b'extra')",
    _INFO + _NEXT + "out.write(oid + b' blob 3000000000\\n')",
    _INFO + _NEXT + _INFO + "out.write(b'ab')",
    _INFO + _NEXT + _INFO + "out.write(b'abc?')",
])
def test_incomplete_invalid_or_extra_replies_fail_closed(tmp_path, monkeypatch, behavior):
    processes = observe(monkeypatch, _PRELUDE + behavior)
    deadline, env = time.monotonic() + 30, snapshot._environment()
    with pytest.raises(ValueError, match="Git"), git_batch.for_question():
        assert snapshot._sizes(tmp_path, [_OID], env, deadline) == [3]
        if _NEXT in behavior:
            list(snapshot._read_blobs(tmp_path, [("f.py", _OID, 3)], env, deadline))
    closed(processes)


def test_deadline_reaps_a_stalled_reader(tmp_path, monkeypatch):
    processes = observe(monkeypatch, _PRELUDE + "time.sleep(30)")
    began = time.monotonic()
    with pytest.raises(ValueError, match="timed out"), git_batch.for_question():
        snapshot._sizes(tmp_path, [_OID], snapshot._environment(), began + 0.5)
    closed(processes)
    assert time.monotonic() - began < 10
