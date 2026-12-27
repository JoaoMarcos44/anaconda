"""A whole-file proof may recover a closed Git pipe within its original budget, never malformed data."""
import json
import subprocess
import time
from types import SimpleNamespace

import pytest

from anaconda_harness import git_batch, processes, snapshot
from anaconda_harness.chat_context import ChatSettings, GitScope
from anaconda_harness.conversation import Conversation
from anaconda_harness.experiment_data import fixture_repository

TARGET = "src/order.ts"
SIBLING = "src/amount.ts"
FILES = {
    TARGET: 'import { amount } from "./amount";\nexport function total() {\n  return amount() + 1;\n}\n',
    SIBLING: "export function amount() {\n  return 42;\n}\n",
}
PROVEN = ((TARGET, (2, 3)), (SIBLING, (1, 2)))
ALONE = ((TARGET, None),)  # All of the short file, verified against the complete JSON below.


@pytest.fixture
def proof(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    fixture_repository(repo, FILES, "checked dependency")
    oid = snapshot.inventory(repo, ".").entries[SIBLING].oid.encode("ascii")
    reads, parses = [], []
    run, capture = snapshot._run, processes.capture

    def observe(repo, args, env, deadline, data=None):
        if args == ["cat-file", "--batch"] and oid in data.splitlines():
            assert data == oid + b"\n"
            reads.append((deadline, git_batch._current()))
        return run(repo, args, env, deadline, data)

    def parser(argv, work, payload, read, deadline, **options):
        if "--deps-batch" in argv:
            parses.append(deadline)
        return capture(argv, work, payload, read, deadline, **options)

    def preview():
        outgoing = []
        result = Conversation().preview(f"Explain `{TARGET}`", ChatSettings(budget=200_000),
                                        GitScope(repo, ".", tmp_path / "profile"),
                                        count_tokens=lambda prompt: outgoing.append(prompt) or 1)
        wire, = outgoing
        assert result.prompt_bytes == len(wire.encode("utf-8"))
        if result.lines_by_path == ALONE:
            assert json.loads(wire.splitlines()[-2]) == {TARGET: FILES[TARGET]}
            assert SIBLING not in wire and "return 42" not in wire
        else:
            assert wire.splitlines()[-7:-1] == [
                "@@ src/order.ts (arquivo)", "2|export function total() {", "3|  return amount() + 1;",
                "@@ src/amount.ts (dependência)", "1|export function amount() {", "2|  return 42;",
            ]
        return result.lines_by_path

    monkeypatch.setattr(snapshot, "_run", observe)
    monkeypatch.setattr(processes, "capture", parser)
    return oid, reads, parses, preview


def test_read_and_parse_use_the_same_remaining_budget(proof):
    _, reads, parses, preview = proof
    start = time.monotonic()
    assert preview() == PROVEN
    (deadline, _), = reads
    assert parses == [deadline]
    assert start <= deadline - 4 <= time.monotonic()


@pytest.mark.parametrize("failure", [BrokenPipeError, EOFError, OSError])
def test_interrupted_git_pipe_is_closed_before_one_normal_lookup(proof, monkeypatch, failure):
    oid, reads, parses, preview = proof
    request, children = git_batch._request, []

    def interrupt(process, ids, sizes):
        if sizes is not None and oid in ids:
            children.append(process)
            raise failure("synthetic interrupted transfer")
        return request(process, ids, sizes)

    monkeypatch.setattr(git_batch, "_request", interrupt)
    assert preview() == PROVEN
    child, = children
    assert child.poll() is not None and child.stdin.closed and child.stdout.closed
    (first, reader), (last, ordinary) = reads
    assert reader is not None and reader.process is reader.worker is reader.owner is None
    assert ordinary is None and parses == [first, last] and first == last


@pytest.mark.parametrize("persistent", [False, True])
def test_single_use_git_read_without_a_batch_reader_is_also_bounded(proof, monkeypatch, persistent):
    oid, reads, parses, preview = proof
    run, calls = subprocess.run, []

    def interrupt(args, **kwargs):
        if list(args[-2:]) == ["cat-file", "--batch"] and kwargs["input"] == oid + b"\n":
            calls.append(kwargs["timeout"])
            if len(calls) == 1 or persistent:
                raise OSError("synthetic interrupted transfer")
        return run(args, **kwargs)

    monkeypatch.setattr(git_batch, "read", lambda *args: None)
    monkeypatch.setattr(subprocess, "run", interrupt)
    assert preview() == (ALONE if persistent else PROVEN)
    first, last = calls
    assert 0 < last < first <= 4
    assert len(reads) == 2 and reads[0][0] == reads[1][0]
    assert parses == [reads[0][0]] * (1 if persistent else 2)


def test_corrupt_dependency_bytes_never_authorize_a_retry_or_any_parser_answer(proof, monkeypatch):
    oid, reads, parses, preview = proof
    request, corruptions = git_batch._request, []

    def corrupt(process, ids, sizes):
        raw = request(process, ids, sizes)
        if sizes is not None and oid in ids:
            corruptions.append(oid)
            return raw[:-1]
        return raw

    monkeypatch.setattr(git_batch, "_request", corrupt)
    assert preview() == ALONE
    assert corruptions == [oid] and len(reads) == 1 and parses == []


@pytest.mark.parametrize("budget, expected", [(None, 30.0), (0.5, 0.5), (45.0, 30.0), (float("inf"), 30.0),
                                                (0.0, None), (-1.0, None)])
def test_inventory_reads_obey_the_earlier_of_the_two_deadlines(tmp_path, monkeypatch, budget, expected):
    repo = tmp_path / "repo"
    fixture_repository(repo, FILES, "absolute deadline")
    index = snapshot.inventory(repo, ".")
    start = time.monotonic()
    calls, read = [], snapshot._read_blobs

    def observe(repo, rows, env, deadline):
        calls.append(deadline)
        return read(repo, rows, env, deadline)

    monkeypatch.setattr(snapshot, "_read_blobs", observe)
    monkeypatch.setattr(snapshot, "time", SimpleNamespace(monotonic=lambda: start))
    limit = None if budget is None else start + budget
    if expected is None:
        with pytest.raises(ValueError, match="^Git operation timed out$"):
            snapshot.read_inventory(index, [SIBLING], deadline=limit)
        assert calls == []
    else:
        assert snapshot.read_inventory(index, [SIBLING], deadline=limit).files == {SIBLING: FILES[SIBLING]}
        assert calls == [start + expected]
