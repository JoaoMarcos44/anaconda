"""Distinguish member declarations in a shared file without inferring runtime dispatch."""
import pytest

from anaconda_harness import forensics, retrieval, snapshot, terminal_reports
from anaconda_harness.commands import search_selector
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.reader import LookupCache
from anaconda_harness.reporting import _source_inventory


SAMPLES = [
    ("py", None, "class Conta:\n    def valor(self): return 0\n    async def variar(self): pass\n"
                 "class Outra:\n    def valor(self): return 1\n", [2, 3], 5),
    ("java", "java", "class Conta {\n    int valor() {return 0;}\n    int variar() {return 1;}\n}\n"
                     "class Outra {\n    int valor() {return 2;}\n}\n", [2, 3], 6),
    ("rs", "rust", "struct Conta<T>(T);\nimpl<T> Conta<T> {\n    fn valor(&self) {}\n    fn variar() {}\n}\n"
                   "trait Outra {\n    fn valor(&self);\n}\n", [3, 4], 7),
    ("ts", "typescript", "class Conta {\n    valor() {return 1;}\n    variar = () => 2;\n}\n"
                         "interface Outra {\n    valor(): number;\n}\n", [2, 3], 6),
    ("go", "go", "package main\ntype Conta[T any] struct { n T }\nfunc (c *Conta[T]) valor() T { return c.n }\n"
                 "func (c Conta[T]) variar() {}\ntype Outra interface {\n    valor() int\n}\n", [3, 4], 6),
    ("php", "php", "<?php\nclass Conta {\n    function valor() { return 1; }\n    function variar() {}\n}\n"
                   "class Outra {\n    function valor() { return 2; }\n}\n", [3, 4], 7),
    ("cs", "c_sharp", "class Conta {\n    public int valor() => 0;\n    public int variar() => 1;\n}\n"
                       "class Outra {\n    public int valor() => 2;\n}\n", [2, 3], 6),
    ("kt", "kotlin", "class Conta {\n    fun valor() = 0\n    fun variar() = 1\n}\n"
                     "object Outra {\n    fun valor() = 2\n}\n", [2, 3], 6),
    ("swift", "swift", "struct Conta {\n    func valor() {}\n    func variar() {}\n}\n"
                       "class Outra {\n    func valor() {}\n}\n", [2, 3], 6),
    ("rb", "ruby", "class Conta\n  def valor = 0\n  def self.variar = 1\nend\n"
                   "module Outra\n  def valor = 2\nend\n", [2, 3], 6),
    ("scala", "scala", "class Conta {\n  def valor(): Int = 0\n  def variar(): Int = 1\n}\n"
                       "object Outra {\n  def valor(): Int = 2\n}\n", [2, 3], 6),
    ("cpp", "cpp", "class Conta {\n  int valor() const { return 0; }\n  template<typename T> T variar() { return T(); }\n};\n"
                   "struct Outra {\n  int valor();\n};\n", [2, 3], 6),
    ("m", "language_pack.bindings.objc", "@implementation Conta\n- (int)valor {return 0;}\n- (void)variar {}\n@end\n"
                                        "@interface Outra : NSObject\n- (int)valor;\n@end\n", [2, 3], 6),
    ("dart", "language_pack.bindings.dart", "class Conta {\n  int valor() => 0;\n  static void variar() {}\n}\n"
                                           "class Outra {\n  int valor() => 1;\n}\n", [2, 3], 6),
]


@pytest.mark.parametrize("ext,grammar,source,expected,other", SAMPLES)
def test_member_name_uses_declaring_type_and_keeps_overloads(tmp_path, ext, grammar, source, expected, other):
    if grammar:
        pytest.importorskip("tree_sitter_" + grammar)
    repo, path = tmp_path / "repo", f"src/demo.{ext}"
    fixture_repository(repo, {path: source}, "Members")
    index, cache = snapshot.inventory(repo, "src"), LookupCache()

    def lines(selector):
        report = retrieval.search_index(index, "defs:" + selector, cache=cache)
        assert not report["coverage"]["examined_calls"] and not report["coverage"]["relations"]
        assert all(row["declaration_kinds"] == ["method"] for row in report["results"])
        return [row["start_line"] for row in report["results"]]

    assert lines("Conta::valor") == [expected[0]]
    assert lines("Outra::valor()") == [other]
    assert lines("Conta::va*@" + path) == expected
    assert lines("Conta::*") == expected
    assert lines("Desconhecida::valor") == []
    assert lines("Conta::valor@src/missing." + ext) == []
    if ext == "py":
        classes = retrieval.search_index(index, "defs:Conta", cache=cache)
        assert classes["results"][0]["declaration_kinds"] == ["class"]
        assert not retrieval.search_index(index, "defs:valor", cache=cache)["results"]


def test_same_line_owners_remain_separate_and_visible_in_markdown(tmp_path):
    pytest.importorskip("tree_sitter_java")
    source = "class A { int n() { return 1; } } class B { int n() { return 2; } }\n"
    repo, files = tmp_path / "repo", {"src/Duo.java": source}
    fixture_repository(repo, files, "One line")
    index = snapshot.inventory(repo, "src")
    report = forensics.manifest(files, files, {}, repo)
    text = "\n".join(_source_inventory(report["files"]))
    assert r"A\:\:n" in text and r"B\:\:n" in text
    for query, count in [("A::n", 1), ("B::n", 1), ("n", 2), ("C::n", 0)]:
        assert retrieval.search_index(index, "defs:" + query)["coverage"]["matched_declarations"] == count


@pytest.mark.parametrize("bad", ["::valor", "Conta::", "A::B::x", "A.B::x", "A*::x", "A::x*y", "A::**"])
def test_member_syntax_does_not_change_invalid_selectors(bad):
    with pytest.raises(ValueError):
        search_selector("defs:" + bad)
    with pytest.raises(ValueError):
        search_selector("calls:" + bad)


@pytest.mark.parametrize("meta", [
    {"owner": "Other", "owner_line": 1}, {"owner": "Conta", "owner_line": 2}, {"owner": "Conta"},
    {"owner": "Conta", "owner_line": True}, {"owner": "Conta", "owner_line": 1, "unknown": "text"},
])
def test_owner_from_native_process_requires_a_visible_identifier(meta):
    result = forensics._decoded_spans([["method", "valor", 2, 2, meta]], "class Conta {\n    int valor() { return 1; }\n}\n")
    assert result["mode"] == "text" and not result["spans"]


def test_qualified_search_reports_matching_methods_without_a_named_owner(tmp_path):
    pytest.importorskip("tree_sitter_javascript")
    repo = tmp_path / "repo"
    fixture_repository(repo, {"src/demo.js": "class Conta { valor() {} }\nconst obj = { valor() {}, outro() {} };\n",
                              "src/other.js": "const obj = { valor() {} };\n"}, "Anonymous members")
    index, cache = snapshot.inventory(repo, "src"), LookupCache()
    for query, count in (("Conta::valor", 2), ("Conta::va*@src/demo.js", 1), ("Conta::*", 3),
                         ("Conta::ausente", 0)):
        report = retrieval.search_index(index, "defs:" + query, cache=cache)
        coverage = report["coverage"]
        assert coverage["methods_without_owner"] == count
        assert coverage["matched_declarations"] == int(count > 0)
        assert coverage["definition_files_unavailable"] == 0
        hint = terminal_reports._search_scope_hint(coverage, False)
        if count:
            assert f"unknown owner for {count} matching method" in hint.text
        else:
            assert hint is None
    plain = retrieval.search_index(index, "defs:valor", cache=cache)
    assert plain["coverage"]["matched_declarations"] == 3
    assert "methods_without_owner" not in plain["coverage"]
