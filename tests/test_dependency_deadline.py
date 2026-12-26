"""Stop dependency proof work when the caller's cooperative deadline expires."""
from types import SimpleNamespace

import pytest

from anaconda_harness import cross_file
from anaconda_harness.cross_file import Unresolved


def test_python_batch_stops_between_names_after_deadline(monkeypatch):
    clock = [0.0]
    calls = []
    monkeypatch.setattr(cross_file.time, "monotonic", lambda: clock[0])

    def prove(source, name, members=None):
        calls.append(name)
        clock[0] += 1
        return {1: name}

    monkeypatch.setattr(cross_file, "_python_rows", prove)
    items = [("dep.py", "source", f"V{n}") for n in range(100)]
    with pytest.raises(ValueError, match="excedeu o tempo"):
        cross_file.dependency_batch(items, ".", deadline=2.0)
    assert calls == ["V0", "V1"]


def test_python_batch_does_not_retry_after_expensive_unproven_group(monkeypatch):
    clock = [0.0]
    calls = []
    monkeypatch.setattr(cross_file.time, "monotonic", lambda: clock[0])

    def prove(source, name, members=None):
        calls.append((name, members))
        clock[0] = 5.0
        return {}

    monkeypatch.setattr(cross_file, "_python_rows", prove)
    with pytest.raises(ValueError, match="excedeu o tempo"):
        cross_file.dependency_batch([("dep.py", "source", "Type.member")], ".", deadline=4.0)
    assert calls == [("Type", frozenset({"member"}))]


def test_expired_batch_never_starts_another_language(monkeypatch):
    monkeypatch.setattr(cross_file.time, "monotonic", lambda: 4.0)

    def forbidden(*args, **kwargs):
        pytest.fail("an expired batch must not start a parser")

    monkeypatch.setattr(cross_file, "_script_batch", forbidden)
    with pytest.raises(ValueError, match="excedeu o tempo"):
        cross_file.dependency_batch([("dep.ts", "source", "value")], ".", deadline=4.0)


def test_collect_propagates_deadline_to_the_actual_python_proofs(monkeypatch):
    source = "from dep import V0, V1, V2\ndef target():\n    return V0 + V1 + V2\n"
    dependency = "V0 = 0\nV1 = 1\nV2 = 2\n"
    index = SimpleNamespace(entries={"target.py", "dep.py"}, scope=".")

    def read(selected, paths, *, deadline):
        assert selected is index and paths == ["dep.py"] and deadline == 1.0
        return SimpleNamespace(files={"dep.py": dependency})

    monkeypatch.setattr(cross_file, "read_inventory", read)
    clock = [0.0]
    calls = []
    monkeypatch.setattr(cross_file.time, "monotonic", lambda: clock[0])

    def prove(source, name, members=None):
        calls.append(name)
        clock[0] += 1
        return {1: name}

    monkeypatch.setattr(cross_file, "_python_rows", prove)
    unresolved = [Unresolved(f"V{n}", "constante", "dep") for n in range(3)]
    with pytest.raises(ValueError, match="excedeu o tempo"):
        cross_file.collect(index, "target.py", source, unresolved, ".", deadline=1.0)
    assert calls == ["V0"]


def test_python_batch_with_remaining_time_preserves_real_rows():
    source = "A = 3\nB = 7\n"
    result = cross_file.dependency_batch([("dep.py", source, "A"), ("dep.py", source, "B")],
                                       ".", deadline=float("inf"))
    assert result == [{1: "A = 3"}, {2: "B = 7"}]
