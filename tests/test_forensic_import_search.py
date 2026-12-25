"""Local import search uses only literal references from authorized source."""
import json

import pytest

from anaconda_harness import forensics, retrieval, snapshot
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.reader import LookupCache


@pytest.fixture
def project(tmp_path, monkeypatch):
    def make(files):
        entries = {path: snapshot.Entry(f"{number:040x}", len(text.encode("utf-8")))
                   for number, (path, text) in enumerate(files.items(), 1)}
        index = snapshot.Inventory(tmp_path, "a" * 40, "src", entries, {})
        reads = []

        def read(current, paths, **_kwargs):
            reads.append(list(paths))
            return snapshot.Snapshot(current.repo, current.commit, current.scope,
                                     {path: files[path] for path in paths}, {})

        monkeypatch.setattr(snapshot, "read_inventory", read)
        return index, reads

    return make


def rows(report):
    return [(row["path"], row["start_line"], row["import_modules"]) for row in report["results"]]


def assert_import_report(report, expected, count, *, exact):
    assert report["direction"] == "imports"
    assert rows(report) == expected
    assert report["coverage"]["matched_imports"] == count
    assert report["coverage"]["relations"] == 0
    assert report["coverage"]["examined_calls"] == 0
    assert all(row["relations"] == [] and row["exact_match"] is exact
               and row["end_line"] == row["start_line"] for row in report["results"])


def test_python_exact_and_prefix_count_references_not_result_lines(project):
    source = (
        "# import alpha.comment\r\n"
        "import alpha.helper as helper, alpha.base, alpha.base\r\n"
        "from alpha.base import item\r\n"
        "from .local import item\r\n"
        'text = "import alpha.hidden"\r\n'
    )
    index, _ = project({"src/main.py": source})

    exact = retrieval.search_index(index, "imports:alpha.base")
    assert_import_report(exact, [("src/main.py", 2, ["alpha.base"]),
                                 ("src/main.py", 3, ["alpha.base"])], 3, exact=True)
    prefix = retrieval.search_index(index, "imports:alpha.*")
    assert_import_report(prefix, [("src/main.py", 2, ["alpha.base", "alpha.helper"]),
                                  ("src/main.py", 3, ["alpha.base"])], 4, exact=False)
    assert not retrieval.search_index(index, "imports:alpha.comment")["results"]
    assert not retrieval.search_index(index, "imports:alpha.hidden")["results"]
    assert_import_report(retrieval.search_index(index, "imports:.local"),
                         [("src/main.py", 4, [".local"])], 1, exact=True)


@pytest.mark.parametrize(
    ("grammar", "path", "source", "exact_name", "exact_line", "prefix", "expected"),
    [
        ("tree_sitter_java", "src/Sample.java",
         "package demo;\nimport java.util.List;\nimport java.util.Map;\n"
         "import static java.util.Collections.emptyList;\n// import java.util.Set;\nclass Sample {}\n",
         "java.util.List", 2, "java.util.*",
         [(2, "java.util.List"), (3, "java.util.Map"), (4, "java.util.Collections.emptyList")]),
        ("tree_sitter_rust", "src/sample.rs",
         "use std::fmt;\nuse std::io::{self, Write};\nuse crate::sample::Thing;\n"
         "// use std::comment;\nfn main() {}\n",
         "std::fmt", 1, "std::*", [(1, "std::fmt"), (2, "std::io")]),
        ("tree_sitter_typescript", "src/sample.ts",
         'import "./lib";\nimport "./lib/tools";\nexport { x } from "./library";\n'
         '// import "./lib/comment";\nconst lazy = import("./lib/dynamic");\n',
         "./lib", 1, "./lib*", [(1, "./lib"), (2, "./lib/tools"), (3, "./library"), (5, "./lib/dynamic")]),
    ],
)
def test_native_languages_use_syntax_and_preserve_physical_lines(
        project, grammar, path, source, exact_name, exact_line, prefix, expected):
    pytest.importorskip("tree_sitter")
    pytest.importorskip(grammar)
    index, _ = project({path: source.replace("\n", "\r\n")})
    assert_import_report(retrieval.search_index(index, f"imports:{exact_name}"),
                         [(path, exact_line, [exact_name])], 1, exact=True)
    report = retrieval.search_index(index, f"imports:{prefix}")
    assert_import_report(report, [(path, line, [name]) for line, name in expected], len(expected), exact=False)
    assert report["coverage"]["import_files_unavailable"] == 0


def test_scoped_package_prefix_and_path_filter_do_not_confuse_at_signs(project):
    pytest.importorskip("tree_sitter")
    pytest.importorskip("tree_sitter_typescript")
    index, _ = project({
        "src/app.ts": 'import "@scope/pkg";\nimport "@scope/pkg/sub";\nimport "../parent";\n',
        "src/other.ts": 'import "@scope/pkg";\nimport "@scope/other";\n',
    })
    exact = retrieval.search_index(index, "imports:@scope/pkg")
    assert_import_report(exact, [("src/app.ts", 1, ["@scope/pkg"]),
                                 ("src/other.ts", 1, ["@scope/pkg"])], 2, exact=True)
    prefix = retrieval.search_index(index, "imports:@scope/pkg*")
    assert_import_report(prefix, [("src/app.ts", 1, ["@scope/pkg"]),
                                  ("src/app.ts", 2, ["@scope/pkg/sub"]),
                                  ("src/other.ts", 1, ["@scope/pkg"])], 3, exact=False)
    assert_import_report(retrieval.search_index(index, "imports:@scope/pkg@src/app.ts"),
                         [("src/app.ts", 1, ["@scope/pkg"])], 1, exact=True)
    scoped = retrieval.search_index(index, "imports:@scope/pkg*@src/app.ts")
    assert_import_report(scoped, [("src/app.ts", 1, ["@scope/pkg"]),
                                  ("src/app.ts", 2, ["@scope/pkg/sub"])], 2, exact=False)
    assert_import_report(retrieval.search_index(index, "imports:../parent@src/app.ts"),
                         [("src/app.ts", 3, ["../parent"])], 1, exact=True)


def test_search_respects_inventory_and_withholds_private_source(project):
    index, reads = project({
        "src/allowed.py": "import library\n",
        "src/private.py": "import library\npassword = 'synthetic-sensitive-value'\n",
    })
    report = retrieval.search_index(index, "imports:library")
    assert_import_report(report, [("src/allowed.py", 1, ["library"])], 1, exact=True)
    assert report["coverage"]["withheld_files"] == 1
    assert "src/private.py" not in str(report)
    assert "synthetic-sensitive-value" not in str(report)
    for path in ("src/private.py", "src/denied.py", "src/missing.py"):
        scoped = retrieval.search_index(index, f"imports:library@{path}")
        assert not scoped["results"] and scoped["coverage"]["matched_imports"] == 0
        assert path not in str(scoped)
    assert all("src/denied.py" not in paths and "src/missing.py" not in paths for paths in reads)


def test_language_filter_narrows_inventory_before_capture(project):
    index, reads = project({
        "src/main.py": "import shared\n",
        "src/main.rs": "use shared;\n",
        "src/main.ts": 'import "shared";\n',
    })
    report = retrieval.search_index(index.for_languages(["Python"]), "imports:shared")
    assert_import_report(report, [("src/main.py", 1, ["shared"])], 1, exact=True)
    assert report["coverage"]["language_filter"] == ["Python"]
    assert report["coverage"]["read_files"] == 1
    assert reads == [["src/main.py"]]


def test_unsupported_languages_and_missing_parsers_are_counted(project, monkeypatch):
    index, _ = project({
        "src/main.py": "import alpha\n",
        "src/missing.scala": "import alpha.beta\n",
        "src/legacy.rb": "require 'alpha'\n",
    })

    def outlines(files, _repo):
        return {path: ({"mode": "tree_sitter", "spans": [], "imports": []}
                       if path.endswith(".rb") else
                       {"mode": "text", "reason": "parser_unavailable", "spans": []})
                for path in files}

    monkeypatch.setattr(forensics, "outlines", outlines)
    report = retrieval.search_index(index, "imports:alpha")
    assert_import_report(report, [("src/main.py", 1, ["alpha"])], 1, exact=True)
    assert report["coverage"]["import_files_unavailable"] == 2


def test_parser_failure_is_visible_and_never_falls_back_to_text(project, monkeypatch):
    index, _ = project({
        "src/broken.py": "import alpha\nif:\n",
        "src/broken.scala": "import alpha.beta\n",
    })
    monkeypatch.setattr(forensics, "outlines", lambda files, _repo: {
        path: {"mode": "text", "reason": "parse_error", "spans": []} for path in files
    })
    report = retrieval.search_index(index, "imports:alpha*")
    assert report["direction"] == "imports" and not report["results"]
    assert report["coverage"]["matched_imports"] == 0
    assert report["coverage"]["import_files_unavailable"] == 2
    assert report["coverage"]["python_syntax_errors"] == 1


def test_import_search_neither_resolves_bindings_nor_executes_source(project, monkeypatch):
    index, _ = project({
        "src/main.py": "import missing_dependency\nraise AssertionError('source executed')\n",
    })
    monkeypatch.setattr(retrieval._ImportIndex, "bindings",
                        lambda *_args, **_kwargs: pytest.fail("resolved import bindings"))
    monkeypatch.setattr(retrieval, "_function_calls",
                        lambda *_args, **_kwargs: pytest.fail("traversed calls"))
    report = retrieval.search_index(index, "imports:missing_dependency")
    assert_import_report(report, [("src/main.py", 1, ["missing_dependency"])], 1, exact=True)


@pytest.mark.parametrize("expression", [
    "", "*", "@", "@../x.rs", "alpha**", "alpha*beta",
    "https://example.invalid/x", "file:///tmp/source", "//example.invalid/x",
    "/absolute/source", "C:/absolute/source", "alpha@../x.rs", "alpha@/src/main.py",
    "alpha@C:/src/main.py", "alpha@src/../main.py", "@scope/pkg@../x.rs", "a" * 161,
])
def test_invalid_selectors_fail_before_reading_any_blob(project, expression):
    index, reads = project({"src/main.py": "import alpha\n"})
    with pytest.raises(ValueError):
        retrieval.search_index(index, f"imports:{expression}")
    assert not reads


def test_cached_search_reads_each_blob_once(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    fixture_repository(repo, {"src/main.py": "import alpha\nimport beta\n"}, "Import cache")
    index = snapshot.inventory(repo, "src")
    cache = LookupCache()
    original = snapshot._run
    batch_reads = []

    def tracked(root, args, *positional, **kwargs):
        if args[:2] == ["cat-file", "--batch"]:
            batch_reads.append(tuple(args))
        return original(root, args, *positional, **kwargs)

    monkeypatch.setattr(snapshot, "_run", tracked)
    first = retrieval.search_index(index, "imports:alpha", cache=cache)
    second = retrieval.search_index(index, "imports:beta", cache=cache)
    assert_import_report(first, [("src/main.py", 1, ["alpha"])], 1, exact=True)
    assert_import_report(second, [("src/main.py", 2, ["beta"])], 1, exact=True)
    assert len(batch_reads) == 1
    assert cache.blobs.hits >= 1


def test_compact_view_keeps_locations_without_source(project):
    index, _ = project({"src/main.py": "from alpha.base import named_item  # SOURCE_MARKER\n"})
    full = retrieval.search_index(index, "imports:alpha.base")
    compact = retrieval.search_locations(full)
    assert compact["direction"] == "imports"
    assert compact["coverage"] == full["coverage"]
    assert compact["paths"] == ["src/main.py"]
    assert compact["results"] == [{"at": [0, 1], "exact_match": True}]
    assert "SOURCE_MARKER" not in json.dumps(compact)
    assert "named_item" not in json.dumps(compact)
    assert full["results"][0]["snippet"] not in json.dumps(compact)
