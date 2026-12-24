"""Locations of named types and shared lines in the authorized source."""
import pytest

from anaconda_harness import forensics, retrieval, snapshot
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.slicing import _source_slice


def test_type_and_method_declarations_can_be_searched_separately(tmp_path):
    for grammar in ("java", "rust", "typescript", "go", "c_sharp", "cpp"):
        pytest.importorskip("tree_sitter_" + grammar)
    files = {
        "src/Conta.java": "class Conta {\n  int soma() { return 1; }\n}\n",
        "src/struct.rs": "pub struct Conta { pub n: i32 }\nimpl Conta {\n  fn soma(&self) -> i32 { self.n }\n}\n",
        "src/lib.ts": "export interface Conta { n: number; }\nexport function soma() {return 1;}\n",
        "src/item.go": "package item\ntype Conta struct { n int }\nfunc soma() int {return 1}\n",
        "src/Card.cs": "class Conta {\n  public int soma() { return 1; }\n}\n",
        "src/item.hpp": "struct Conta {\n  int soma();\n};\n",
    }
    repo = tmp_path / "repo"
    fixture_repository(repo, files, "Data types")
    index = snapshot.inventory(repo, "src")
    report = retrieval.search_index(index, "defs:Conta")
    assert [row["path"] for row in report["results"]] == sorted(files)
    assert report["coverage"]["matched_functions"] == 0
    assert report["coverage"]["matched_declarations"] == len(files)
    assert retrieval.search_index(index, "defs:soma")["coverage"]["matched_functions"] == len(files)


def test_shared_code_can_be_located_but_never_sliced_as_one_function(tmp_path):
    pytest.importorskip("tree_sitter_javascript")
    source = "function one() {} function two() {}\n"
    info = forensics.outlines({"src/a.js": source}, tmp_path)["src/a.js"]
    assert [x["name"] for x in info["spans"]] == ["one", "two"]
    assert all(not x["isolated"] for x in info["spans"])
    assert _source_slice(source, 1, "src/a.js", tmp_path)["mode"] == "text"
    repo = tmp_path / "repo"
    fixture_repository(repo, {"src/a.js": source}, "Shared line")
    found = retrieval.search_index(snapshot.inventory(repo, "src"), "defs:two")
    assert found["results"][0]["start_line"] == 1


def test_untrusted_worker_cannot_attach_unrelated_name_to_a_range():
    content = "fn first() {}\nfn other() {}\n"
    assert not forensics._decoded_spans([["function", "other", 1, 1]], content)["spans"]


def test_long_name_is_truncated_only_when_storing_manifest(tmp_path):
    pytest.importorskip("tree_sitter_rust")
    name = "example" * 30
    repo = tmp_path / "repo"
    sources = {"src/lib.rs": "pub fn " + name + "() {}\n"}
    fixture_repository(repo, sources, "Exact name")
    index = snapshot.inventory(repo, "src")
    assert retrieval.search_index(index, "defs:" + name)["results"]
    assert not retrieval.search_index(index, "defs:" + name[:160])["results"]
    evidence = forensics.manifest(sources, sources, {}, repo)
    assert len(evidence["files"][0]["spans"][0]["name"]) <= 160
