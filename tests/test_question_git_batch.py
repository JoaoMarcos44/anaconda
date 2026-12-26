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


@pytest.mark.parametrize("question", ["Explique total.py", "Explain total.py"])
def test_a_scoped_preview_rejects_a_wrong_body_with_the_right_size(tmp_path, monkeypatch, capsys, question):
    repo = tmp_path / "Revisão local"
    path, outside = "vendas/total.py", "vendas2/taxa.py"
    files = {path: "def total():\n    return 123\n", outside: "def total():\n    return 789\n"}
    fixture_repository(repo, files, "Two equal-size objects")
    oid = snapshot.inventory(repo, "vendas").entries[path].oid.encode()
    children = observe(monkeypatch)
    requests, outgoing, run = [], [], snapshot._run

    def damaged(root, args, env, deadline, data=None):
        raw = run(root, args, env, deadline, data)
        if args == ["cat-file", "--batch"]:
            requests.extend(data.splitlines())
            assert raw.endswith(files[path].encode() + b"\n")
            return raw.replace(files[path].encode(), files[outside].encode())
        return raw

    monkeypatch.setattr(snapshot, "_run", damaged)
    source = GitScope(repo / "vendas", "vendas", tmp_path / "profile")
    with git_cache.during(git_cache.GitCache()) as cache:
        with pytest.raises(ValueError, match="^invalid Git blob response$"):
            Conversation().preview(question, ChatSettings(), source, count_tokens=outgoing.append)
        assert not cache.texts and cache.text_bytes == 0
    assert requests == [oid] and not outgoing
    assert capsys.readouterr() == ("", "")
    closed(children)


@pytest.mark.parametrize("damage", ["truncated", "trailing", "wrong_body"])
@pytest.mark.parametrize("cached", [False, True])
def test_an_invalid_batch_cannot_release_even_the_first_blob(repo, monkeypatch, damage, cached):
    from contextlib import nullcontext

    index = snapshot.inventory(repo, ".")
    run, cache = snapshot._run, git_cache.GitCache()

    def damaged(root, args, env, deadline, data=None):
        raw = run(root, args, env, deadline, data)
        if args != ["cat-file", "--batch"]:
            return raw
        assert raw.endswith(b"return 123\n\n")
        if damage == "truncated":
            return raw[:-2]
        if damage == "trailing":
            return raw + b"extra"
        return raw.replace(b"return 123", b"return 456")

    monkeypatch.setattr(snapshot, "_run", damaged)
    with git_cache.during(cache) if cached else nullcontext():
        with pytest.raises(ValueError, match="^invalid Git blob response$"):
            next(snapshot.scan(index, index.entries, time.monotonic() + 30))
        assert not cache.texts and cache.text_bytes == 0


def test_truncated_metadata_never_enters_a_warm_inventory(repo, monkeypatch):
    run = snapshot._run

    def truncated(root, args, env, deadline, data=None):
        raw = run(root, args, env, deadline, data)
        return raw[:-1] if args == ["cat-file", git_batch.CHECK] else raw

    monkeypatch.setattr(snapshot, "_run", truncated)
    with git_cache.during(git_cache.GitCache()) as cache:
        with pytest.raises(ValueError, match="Git"):
            snapshot.inventory(repo, ".")
        assert not cache.sizes


@pytest.mark.parametrize("ending", ["sys.exit(1)", "out.write(b'extra')"])
def test_failed_shutdown_discards_the_selection_before_the_next_question(repo, monkeypatch, tmp_path, capsys, ending):
    index = snapshot.inventory(repo, ".")
    bodies = {index.entries[path].oid.encode(): body
              for path, body in snapshot.scan(index, index.entries, time.monotonic() + 30)}
    script = f"""
import sys
bodies = {bodies!r}
out = sys.stdout.buffer
for request in sys.stdin.buffer:
    if request == b'flush\\n':
        out.flush()
        continue
    operation, oid = request.split()
    body = bodies[oid]
    out.write(oid + b' blob %d\\n' % len(body))
    if operation == b'contents':
        out.write(body + b'\\n')
sys.stderr.write('synthetic diagnostic')
{ending}
"""
    chat, confirmed = Conversation(), []
    source = GitScope(repo, ".", tmp_path / "profile")

    def ask():
        chat.ask("Explain shop.py", ChatSettings(), source, confirm=lambda context: confirmed.append(context.paths))

    with git_cache.during(git_cache.GitCache()) as cache:
        with monkeypatch.context() as patch:
            children = observe(patch, script)
            with pytest.raises(ValueError, match="^Git command failed$"):
                ask()
        closed(children)
        assert capsys.readouterr() == ("", "")
        assert not confirmed and chat.context is None and not chat.approved
        assert not cache.texts and cache.text_bytes == 0
        with pytest.raises(ValueError, match="Cancelado"):
            ask()
        assert confirmed == [("shop.py",)] and chat.hits == 0


def test_interrupt_while_waiting_for_git_reaps_the_child_and_worker(tmp_path, monkeypatch):
    from concurrent.futures import Future
    from threading import Event, current_thread

    started, workers = Event(), []
    request = git_batch._request
    children = observe(monkeypatch, _PRELUDE + "time.sleep(30)")

    def waiting(*args):
        workers.append(current_thread())
        started.set()
        return request(*args)

    def interrupt(*args, **kwargs):
        assert started.wait(5)
        raise KeyboardInterrupt

    monkeypatch.setattr(git_batch, "_request", waiting)
    monkeypatch.setattr(Future, "result", interrupt)
    began = time.monotonic()
    with pytest.raises(KeyboardInterrupt), git_batch.for_question():
        snapshot._sizes(tmp_path, [_OID], snapshot._environment(), began + 30)
    closed(children)
    assert len(workers) == 1 and not workers[0].is_alive()
    assert git_batch._current() is None and git_cache.current() is None
    assert time.monotonic() - began < 10


@pytest.mark.parametrize("ending", ["nonzero", "cancel", "broken"])
def test_metadata_from_a_failed_reader_cannot_hide_files_on_retry(repo, monkeypatch, ending):
    expected = snapshot.capture(repo, "shop.py")
    reported = 2 if ending == "broken" else snapshot.MAX_FILE_BYTES + 1
    script = f"""
import sys
out = sys.stdout.buffer
for request in sys.stdin.buffer:
    if request == b'flush\\n':
        out.flush()
        if {ending == "broken"}:
            sys.exit(1)
    else:
        verb, oid = request.split()
        assert verb == b'info'
        out.write(oid + b' blob {reported}\\n')
sys.exit(1)
"""
    with git_cache.during(git_cache.GitCache()) as cache:
        snapshot.inventory(repo, "other.py")
        warm = cache.sizes.copy()
        assert warm
        with monkeypatch.context() as patch:
            children = observe(patch, script)
            failure = pytest.raises(KeyboardInterrupt) if ending == "cancel" else pytest.raises(ValueError, match="^Git command failed$")
            with failure, git_batch.for_question():
                snapshot.capture(repo, "shop.py")
                if ending == "cancel":
                    raise KeyboardInterrupt
        closed(children)
        assert cache.sizes == warm
        with git_batch.for_question():
            assert snapshot.capture(repo, "shop.py") == expected
