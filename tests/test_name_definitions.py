"""`/buscar defs:` over a whole scope and without the optional grammars."""
import time

import pytest

from anaconda_harness import forensics, name_definitions, retrieval, snapshot, terminal
from anaconda_harness.commands import search_selector
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.terminal_reports import _search_function_hint, _search_scope_hint

SECRET = "ghp_" + "a1B2" * 9
FILLER = {f"a/f{n:02}.py": f"def outra{n}():\n    return total  # filler\n" for n in range(40)}


@pytest.fixture
def no_grammar(monkeypatch):
    monkeypatch.setattr(forensics, "_parser_path", lambda *_: None)


def search(tmp_path, files, query, scope="."):
    if not (tmp_path / "repo").exists():
        fixture_repository(tmp_path / "repo", files, "Busca")
    report = retrieval.search_index(snapshot.inventory(tmp_path / "repo", scope), query)
    return report, [(hit["path"], hit["start_line"], *hit["declaration_kinds"]) for hit in report["results"]]


@pytest.mark.parametrize("path, source, query, expected", [
    ("z/a.go", "package a\n\nfunc (c *Caixa) Total() int {\n\treturn 1\n}\n", "Caixa.Total", (3, "method")),
    ("z/a.rs", "impl Caixa {\n    fn total(&self) {}\n}\n", "Caixa::total", (2, "method")),
    ("z/A.java", "class Caixa {\n  int total() { return 1; }\n}\n", "Caixa", (1, "class")),
    ("z/a.ts", "export const total = (a: number) => a\n", "total", (1, "function")),
    ("z/a.cs", "record Ponto(int X);\n", "Ponto", (1, "record")),
    ("z/a.php", "<?php\nclass Caixa {\n  function total() {}\n}\n", "Caixa::total", (3, "method")),
    ("z/a.kt", "object Caixa {\n  fun total() = 1\n}\n", "Caixa", (1, "class")),
    ("z/a.swift", "public final class Caixa: Base {\n}\n", "Caixa", (1, "class")),
    ("z/a.rb", "module Loja\n  class Caixa\n    def total?\n    end\n  end\nend\n", "Loja::Caixa.total?", (3, "method")),
    ("z/a.cc", "int loja::Caixa::Total(int a) {\n  return a;\n}\n", "loja::Caixa::Total", (1, "method")),
    ("z/a.h", "class API Caixa {\n};\nclass Caixa;\n", "Caixa", (1, "class")),
    ("z/a.c", "static int\ntotal(int a)\n{\n    return a;\n}\n", "total", (2, "function")),
    ("z/a.h", "typedef struct {\n    int a;\n} caixa;\n", "caixa", (3, "type")),
    ("z/a.h", "struct caixa;\ntypedef struct caixa_real caixa;\n", "caixa", (2, "type")),
    ("z/a.h", "typedef int (*soma)(int a);\n", "soma", (1, "type")),
    ("z/a.h", "/* TAXA */\n#define TAXA 2\n", "TAXA", (2, "macro")),
])
def test_every_language_without_a_grammar(tmp_path, no_grammar, path, source, query, expected):
    """The file is the last of a scope that no single capture can hold."""
    report, found = search(tmp_path, {**FILLER, path: source}, f"defs:{query}")
    assert found == [(path, *expected)]
    coverage = report["coverage"]
    assert coverage["unread_files"] == 0 and coverage["searchable_files"] == coverage["eligible_files"] == 41
    assert _search_scope_hint(coverage, False) is None


@pytest.mark.parametrize("source", ["class Caixa;\n", "struct Caixa *abrir(void);\n", "// class Caixa {\n", "char *s = \"class Caixa {\";\n",
                                    "int f(struct Caixa *c);\n", "enum Caixas { A };\n"])
def test_a_mention_is_not_a_declaration(tmp_path, no_grammar, source):
    assert not search(tmp_path, {**FILLER, "z/a.h": source}, "defs:Caixa")[1]


def test_a_small_scope_without_grammars_also_answers(tmp_path, no_grammar):
    files = {"a.go": "package a\n\nfunc Total() int { return 1 }\n", "b.lua": "function Total() end\n"}
    report, found = search(tmp_path, files, "defs:Total")
    assert found == [("a.go", 3, "function")]
    assert report["coverage"]["definition_files_unavailable"] == 1  # nothing here reads Lua, and that shows


def test_prefix_path_and_type_members(tmp_path, no_grammar):
    files = {**FILLER, "z/a.go": "package a\n\ntype Caixa struct {\n}\n\nfunc (c Caixa) Abrir() {}\n\nfunc (c Caixa) Fechar() {}\n\nfunc Abrigo() {}\n",
             "z/b.go": "package a\n\nfunc Abrigo() {}\n"}
    assert [row[1] for row in search(tmp_path, files, "defs:Caixa::*")[1]] == [6, 8]
    assert [row[:2] for row in search(tmp_path, files, "defs:Abri*")[1]] == [("z/a.go", 6), ("z/a.go", 10), ("z/b.go", 3)]
    assert [row[:2] for row in search(tmp_path, files, "defs:Abrigo@z/b.go")[1]] == [("z/b.go", 3)]


def test_a_large_file_answers_and_a_secret_does_not(tmp_path, no_grammar):
    files = {"grande.h": "/* filler */\n" * 30_000 + "struct caixa {\n    int a;\n};\n",
             "z.go": f"package a\n\n// {SECRET}\nfunc caixa() {{}}\n"}
    report, found = search(tmp_path, files, "defs:caixa")
    assert found == [("grande.h", 30_001, "struct")]
    assert report["coverage"]["withheld_files"] == 1 and SECRET not in str(report)


def test_python_methods_outside_the_capture_are_suggested(tmp_path):
    files = {**FILLER, "z/m.py": "class Caixa:\n    def fechar(self):\n        return 1\n"}
    report, found = search(tmp_path, files, "defs:fechar")
    assert not found and "Caixa::fechar" in _search_function_hint(report, "defs:fechar", False).text
    assert search(tmp_path, files, "defs:Caixa.fechar")[1] == [("z/m.py", 2, "method")]


def test_a_file_that_nothing_read_keeps_the_partial_warning(tmp_path):
    files = {**FILLER, **{f"b/t{n:02}.lua": "Caixa = Caixa\n" for n in range(40)}}
    report, found = search(tmp_path, files, "defs:Caixa")
    assert not found and report["coverage"]["unread_files"] > 0 and "read limit reached" in _search_scope_hint(report["coverage"], False).text


def test_out_of_time_is_partial(tmp_path, monkeypatch):
    monkeypatch.setattr(name_definitions, "_SECONDS", -1.0)
    report, found = search(tmp_path, {**FILLER, "z/a.go": "package a\n\nfunc total() {}\n"}, "defs:total")
    assert report["coverage"]["unread_files"] > 0


@pytest.mark.parametrize("written, name", [
    ("Caixa.total", "Caixa::total"), ("Caixa::total", "Caixa::total"), ("loja::Caixa::total", "Caixa::total"), ("Loja::Caixa.total?", "Caixa::total?"),
    ("a.b.Caixa.total()", "Caixa::total"), ("Caixa.*", "Caixa::"), ("Caixa.to*", "Caixa::to")])
def test_ways_to_write_a_method(written, name):
    assert search_selector("defs:" + written)[1] == name


@pytest.mark.parametrize("written", ["preco.py", "app.js", ".total", "Caixa.", "Caixa..total", "a b.c", "1a.b"])
def test_what_is_not_a_method_is_refused(written):
    with pytest.raises(ValueError):
        search_selector("defs:" + written)


@pytest.mark.parametrize("piece", ["typedef ", "struct a ", "class ", "}", "} a", "typedef(*", "#define ", "a::", "struct A_B "])
def test_hostile_lines_stay_fast(piece):
    rows = [(piece * 2_000)[:1_990]] * 200
    started = time.monotonic()
    name_definitions._types(rows, "a", True)
    name_definitions._c_names(rows, rows, "a", True)
    assert time.monotonic() - started < 3


def test_the_hint_of_calls_in_other_languages(tmp_path, capsys):
    fixture_repository(tmp_path / "repo", {"a.go": "package a\n\nfunc total() {}\n"}, "Go")
    terminal.Session(repo=tmp_path / "repo", data_dir=tmp_path / "p").execute("/buscar calls:total")
    assert "callers:NAME" in capsys.readouterr().out


def test_the_grammar_of_c_points_to_the_line_of_the_name(tmp_path):
    pytest.importorskip("tree_sitter_c")
    report, found = search(tmp_path, {"a.c": "static void\ntotal(int a)\n{\n}\n"}, "defs:total")
    assert found == [("a.c", 2, "function")] and report["results"][0]["snippet"] == "total(int a)"
