"""Paginate source metadata without reading or reauthorizing blobs."""

from pathlib import Path

import pytest

from anaconda_harness import snapshot


def make_inventory(sizes, *, skipped=None, size_limits=None):
    entries = {path: snapshot.Entry("a" * 40, size) for path, size in sizes.items()}
    return snapshot.Inventory(Path("synthetic"), "b" * 40, ".", entries,
                              skipped or {}, size_limits or {})


def test_batches_cover_sources_once_in_language_round_order(monkeypatch):
    monkeypatch.setattr(snapshot, "MAX_FILES", 2)
    sizes = {
        "zeta.rs": 5,
        "beta.py": 4,
        "settings.json": 50,
        "delta.go": 3,
        "eta.rs": 2,
        "alpha.py": 1,
        "notes.txt": 99,
    }
    index = make_inventory(sizes)
    reversed_index = make_inventory(dict(reversed(list(sizes.items()))))
    expected = [["alpha.py", "delta.go"], ["eta.rs", "beta.py"], ["zeta.rs"]]

    batches = [index.for_batch(number) for number in range(1, 4)]
    assert [list(batch.entries) for batch in batches] == expected
    assert [list(reversed_index.for_batch(number).entries) for number in range(1, 4)] == expected
    assert [batch.source_batch for batch in batches] == [
        {"number": 1, "count": 3, "eligible_files": 5, "files": 2, "bytes": 4},
        {"number": 2, "count": 3, "eligible_files": 5, "files": 2, "bytes": 6},
        {"number": 3, "count": 3, "eligible_files": 5, "files": 1, "bytes": 5},
    ]
    assert list(index.entries) == list(sizes)
    assert index.source_batch is None


def test_default_review_budget_counts_empty_files_and_isolates_large_source():
    assert snapshot.DEFAULT_REVIEW_BYTES == 32_000
    index = make_inventory({
        "a.py": 15_999, "b.py": 16_000, "c.py": 1,
        "d.py": 0, "e.py": 0, "f.py": 32_001, "g.py": 1,
    })

    batches = [index.for_batch(number) for number in range(1, 5)]
    assert [list(batch.entries) for batch in batches] == [
        ["a.py", "b.py", "c.py"], ["d.py", "e.py"], ["f.py"], ["g.py"],
    ]
    assert [batch.source_batch["bytes"] for batch in batches] == [32_000, 0, 32_001, 1]
    assert all(batch.source_batch["count"] == 4 for batch in batches)


def test_lower_capture_budget_limits_each_batch(monkeypatch):
    monkeypatch.setattr(snapshot, "MAX_TOTAL_BYTES", 6)
    index = make_inventory({"a.py": 4, "b.py": 2, "c.py": 1, "d.py": 0})

    first, second = index.for_batch(1), index.for_batch(2)
    assert list(first.entries) == ["a.py", "b.py"]
    assert list(second.entries) == ["c.py", "d.py"]
    assert first.source_batch["bytes"] == 6
    assert second.source_batch["bytes"] == 1


def test_batch_preserves_policy_language_and_size_omissions_without_reading_blobs(monkeypatch):
    objects = {
        "src/allowed.py": ("a" * 40, 10),
        "src/blocked.py": ("b" * 40, 10),
        "src/huge.py": ("c" * 40, snapshot.MAX_FILE_BYTES + 1),
        "src/allowed.rs": ("d" * 40, 5),
    }

    def tree_records(*_args):
        for path, (oid, _) in objects.items():
            yield f"100644 blob {oid}\t{path}".encode("ascii")

    def metadata(_repo, args, _env, _deadline, data=None):
        assert args == ["cat-file", "--batch-check=%(objectname) %(objecttype) %(objectsize)"]
        sizes = {oid: size for oid, size in objects.values()}
        return b"".join(oid + b" blob " + str(sizes[oid.decode()]).encode() + b"\n"
                        for oid in data.splitlines())

    monkeypatch.setattr(snapshot, "_tree_records", tree_records)
    monkeypatch.setattr(snapshot, "_run", metadata)
    root = Path("synthetic")
    candidates, skipped = snapshot._candidates(root, "e" * 40, ".", {}, 0, False,
                                               lambda path: path != "src/blocked.py", False)
    entries, size_limits, oversized = snapshot._metadata(root, candidates, skipped, {}, 0)
    index = snapshot.Inventory(root, "e" * 40, ".", entries, dict(skipped), size_limits, oversized)
    assert list(index.oversized) == ["src/huge.py"] and not index.for_languages(("Rust",)).oversized
    filtered = index.for_languages(("Python",))
    monkeypatch.setattr(snapshot, "_run", lambda *_args, **_kwargs: pytest.fail("blob access"))

    batch = filtered.for_batch(1)
    assert list(batch.entries) == ["src/allowed.py"]
    assert batch.source_batch == {"number": 1, "count": 1, "eligible_files": 1, "files": 1, "bytes": 10}
    assert batch.skipped == filtered.skipped == {"policy": 1, "file_size": 1}
    assert batch.size_limits == filtered.size_limits == {"src/huge.py": snapshot.MAX_FILE_BYTES}
    assert batch.language_filter == filtered.language_filter == ("Python",)
    assert set(index.entries) == {"src/allowed.py", "src/allowed.rs"}


@pytest.mark.parametrize("sizes", [{}, {"settings.json": 4, "notes.txt": 2}])
def test_no_eligible_sources_produces_one_empty_batch(sizes):
    index = make_inventory(sizes, skipped={"policy": 2}, size_limits={"large.py": 100})

    batch = index.for_batch(1)
    assert batch.entries == {}
    assert batch.source_batch == {"number": 1, "count": 1, "eligible_files": 0, "files": 0, "bytes": 0}
    assert batch.skipped == {"policy": 2}
    assert batch.size_limits == {"large.py": 100}
    with pytest.raises(ValueError, match="(?i)batch"):
        index.for_batch(2)


@pytest.mark.parametrize("number", [0, -1, True, False, 1.0, "1", "src/privado.py", None, 2])
def test_invalid_batch_number_is_a_path_free_english_error(number):
    index = make_inventory({"src/privado.py": 1})

    with pytest.raises(ValueError, match="(?i)batch") as error:
        index.for_batch(number)
    assert "src/privado.py" not in str(error.value)
