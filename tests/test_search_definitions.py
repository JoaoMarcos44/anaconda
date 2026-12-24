"""Offline definition selectors over a synthetic, already-authorized inventory."""
from pathlib import Path

import pytest

from anaconda_harness import retrieval, snapshot
from anaconda_harness.reader import LookupCache


@pytest.fixture
def project(monkeypatch):
    files = {
        "src/alpha.py": (
            "from .shared import total as compute\n"
            "def checkout(): return compute()\n"
            "async def reconcile(): return compute()\n"
            "def amount_a(): return compute()\n"
        ),
        "src/beta.py": (
            "from .other import total as compute\n"
            "def checkout(): return compute()\n"
            "def amount_b(): return compute()\n"
        ),
        "src/shared.py": "def total(): return 1\ndef K(): return 3\n",
        "src/other.PY": "async def total(): return 2\n",
        "src/rebound.py": "def checkout(): return 1\ncheckout = None\n",
        "src/duplicate.py": "def checkout(): return 1\ndef checkout(): return 2\n",
        "src/nested.py": "class Box:\n    def checkout(self): return 1\n",
        "src/broken.py": "def checkout(): return 1\nif:\n",
        "src/private.py": "def checkout(): return 1\nprivate_token = 'synthetic-sensitive-value'\n",
    }
    entries = {path: snapshot.Entry(f"{number:040x}", len(text.encode()))
               for number, (path, text) in enumerate(files.items(), 1)}
    index = snapshot.Inventory(Path("synthetic"), "a" * 40, "src", entries, {})
    reads = []

    def read(index, paths, **kwargs):
        reads.append(list(paths))
        return snapshot.Snapshot(index.repo, index.commit, index.scope,
                                 {path: files[path] for path in paths}, {})

    monkeypatch.setattr(snapshot, "read_inventory", read)
    return index, reads


def locations(report):
    return [(row["path"], row["start_line"]) for row in report["results"]]


@pytest.mark.parametrize("query", ["defs:checkout", "defs:checkout()", " DEFS: checkout "])
def test_exact_definitions_are_stable_and_never_traverse_calls(project, monkeypatch, query):
    index, _ = project
    monkeypatch.setattr(retrieval, "_function_calls", lambda *args: pytest.fail("traversed calls"))
    report = retrieval.search_index(index, query)
    assert report["direction"] == "defs"
    assert locations(report) == [("src/alpha.py", 2), ("src/beta.py", 2)]
    assert report["coverage"]["matched_functions"] == 2
    assert report["coverage"]["seeded_functions"] == 0
    assert report["coverage"]["examined_calls"] == report["coverage"]["relations"] == 0
    assert all(row["exact_match"] and row["relations"] == [] for row in report["results"])


def test_prefix_async_and_normalized_python_names(project):
    index, _ = project
    prefix = retrieval.search_index(index, "defs:amount_*")
    assert locations(prefix) == [("src/alpha.py", 4), ("src/beta.py", 3)]
    assert prefix["coverage"]["matched_functions"] == 2
    assert all(not row["exact_match"] for row in prefix["results"])
    assert locations(retrieval.search_index(index, "defs:reconcile")) == [("src/alpha.py", 3)]
    assert retrieval.search_index(index, "defs:K") == retrieval.search_index(index, "defs:K()")


@pytest.mark.parametrize("direction", ["defs", "calls", "callers"])
def test_missing_and_inaccessible_file_never_fall_back_or_reveal_it(project, direction):
    index, reads = project
    for path in ("src/missing.py", "src/denied.py", "src/private.py"):
        report = retrieval.search_index(index, f"{direction}:checkout@{path}")
        assert report["direction"] == direction
        assert not report["results"] and report["coverage"]["matched_functions"] == 0
        assert path not in str(report)
    assert all("src/denied.py" not in read and "src/missing.py" not in read for read in reads)


def test_file_filter_disambiguates_only_the_named_side(project):
    index, _ = project
    definition = retrieval.search_index(index, "defs:checkout@src/alpha.py")
    assert locations(definition) == [("src/alpha.py", 2)]
    assert definition["coverage"]["matched_functions"] == 1
    outgoing = retrieval.search_index(index, "calls:checkout@src/alpha.py")
    assert locations(outgoing) == [("src/shared.py", 1)]
    assert outgoing["coverage"]["matched_functions"] == 1
    assert outgoing["results"][0]["signals"]["lexical"] == 0
    incoming = retrieval.search_index(index, "callers:total@src/shared.py")
    assert locations(incoming) == [("src/alpha.py", 2), ("src/alpha.py", 3), ("src/alpha.py", 4)]
    assert incoming["coverage"]["matched_functions"] == 1
    assert all(row["signals"]["lexical"] == 0 for row in incoming["results"])


def test_prefix_and_case_insensitive_extension_use_exact_git_path(project):
    index, _ = project
    report = retrieval.search_index(index, "defs:to*@src/other.PY")
    assert locations(report) == [("src/other.PY", 1)]
    assert not report["results"][0]["exact_match"]
    assert not retrieval.search_index(index, "defs:total@src/other.py")["results"]


@pytest.mark.parametrize("direction", ["defs", "calls", "callers"])
@pytest.mark.parametrize("expression", ["", "*", "if", "name**", "name(1)", "name@", "name@../x.py",
                                        "name@/src/x.py", "name@C:/x.py", "name@src\\x.py",
                                        "name@src/./x.py", "name@src//x.py", "name@src/x.txt"])
def test_invalid_selectors_fail_before_read_and_do_not_disclose_paths(project, direction, expression):
    index, reads = project
    with pytest.raises(ValueError) as error:
        retrieval.search_index(index, f"{direction}:{expression}")
    assert not reads
    if "@" in expression:
        assert expression.partition("@")[2] not in str(error.value) or not expression.partition("@")[2]


def test_compact_definitions_preserve_locations_and_omit_relations_and_source(project):
    index, _ = project
    full = retrieval.search_index(index, "defs:checkout")
    compact = retrieval.search_locations(full)
    assert compact["direction"] == "defs"
    assert compact["coverage"] == full["coverage"]
    assert compact["paths"] == ["src/alpha.py", "src/beta.py"]
    assert compact["results"] == [{"at": [0, 2], "exact_match": True},
                                  {"at": [1, 2], "exact_match": True}]
    assert all(row["snippet"] not in str(compact) for row in full["results"])


def test_definitions_are_bounded_and_cache_compatible(project, monkeypatch):
    index, _ = project
    monkeypatch.setattr(retrieval, "MAX_RESULTS", 1)
    cache = LookupCache()
    first = retrieval.search_index(index, "defs:checkout", cache=cache)
    second = retrieval.search_index(index, "defs:checkout", cache=cache)
    assert first == second and cache.search_hits == 1
    assert first["coverage"]["matched_functions"] == 2
    assert first["coverage"]["returned_results"] == first["coverage"]["omitted_results"] == 1


def test_explicit_target_is_prioritized_for_capture_and_parsing(project, monkeypatch):
    index, reads = project
    monkeypatch.setattr(retrieval, "MAX_AST_NODES", 12)
    cache = LookupCache()
    target = retrieval.search_index(index, "defs:total@src/shared.py", cache=cache)
    assert reads[-1][0] == "src/shared.py"
    assert locations(target) == [("src/shared.py", 1)]
    ordinary = retrieval.search_index(index, "defs:total", cache=cache)
    assert reads[-1] == sorted(reads[-1])
    assert cache.search_hits == 0
    assert not ordinary["results"]
    assert ordinary["coverage"]["python_ast_limit"] > 0
