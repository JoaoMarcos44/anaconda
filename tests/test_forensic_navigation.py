"""Language navigation must only inspect documents authorized for the current commit."""
import pytest

from anaconda_harness import forensics, retrieval, snapshot
from anaconda_harness._syntax.outline import outline
from anaconda_harness.experiment_data import fixture_repository


EXAMPLES = [
    (".java", "tree_sitter_java",
     "class Total {\n  public int soma(int n) { return n; }\n}\n",
     ("method", "soma", 2, 2)),
    (".php", "tree_sitter_php",
     "<?php\nfunction soma($n) { return $n; }\nclass Total {\n  public function dobro($n) { return $n + $n; }\n}\n",
     ("function", "soma", 2, 2)),
    (".rb", "tree_sitter_ruby",
     "def soma(n)\n  n\nend\nclass Total\n  def self.dobro(n)\n    n+n\n  end\nend\n",
     ("method", "soma", 1, 3)),
    (".kt", "tree_sitter_kotlin",
     "fun soma(n: Int): Int = n\nclass Total {\n  fun dobro(n: Int): Int { return n + n }\n}\n",
     ("function", "soma", 1, 1)),
    (".swift", "tree_sitter_swift",
     "func soma(_ n: Int) -> Int { return n }\nstruct Total {\n  func dobro(_ n: Int) -> Int { return n + n }\n}\n",
     ("function", "soma", 1, 1)),
    (".scala", "tree_sitter_scala",
     "object Total {\n  def soma(n: Int): Int = n\n}\n",
     ("method", "soma", 2, 2)),
    (".bash", "tree_sitter_bash",
     "soma() {\n  printf 'valor'\n}\n",
     ("function", "soma", 1, 3)),
    (".lua", "tree_sitter_lua",
     "local function soma(n)\n  return n\nend\nfunction Total:dobro(n)\n  return n+n\nend\n",
     ("function", "soma", 1, 3)),
    (".ps1", "tree_sitter_powershell",
     "function Soma-Valor {\n    return 1\n}\n",
     ("function", "Soma-Valor", 1, 3)),
    (".zig", "tree_sitter_zig",
     "pub fn soma(n: i32) i32 {\n    return n;\n}\n",
     ("function", "soma", 1, 3)),
]


@pytest.mark.parametrize(("suffix", "module", "code", "expected"), EXAMPLES)
def test_more_languages_use_complete_native_ranges(suffix, module, code, expected):
    pytest.importorskip("tree_sitter")
    pytest.importorskip(module)
    assert expected in outline(suffix, code.encode())


def test_isolated_manifest_can_read_ten_languages_in_one_request(tmp_path):
    for _, module, _, _ in EXAMPLES:
        pytest.importorskip(module)
    files = {"src/sample" + suffix: code for suffix, _, code, _ in EXAMPLES}
    details = forensics.outlines(files, tmp_path)
    for suffix, _, _, (kind, name, first, last) in EXAMPLES:
        item = details["src/sample" + suffix]
        assert item["mode"] == "tree_sitter", suffix
        expected = {"kind": kind, "name": name, "line": first, "end_line": last}
        if suffix in {".java", ".scala"}:
            expected.update(owner="Total", owner_line=1)
        assert expected in item["spans"]


def test_named_definitions_on_mixed_commit_are_not_call_relationships(tmp_path):
    pytest.importorskip("tree_sitter_rust")
    pytest.importorskip("tree_sitter_java")
    repo = tmp_path / "repo"
    fixture_repository(repo, {
        "src/Conta.java": "class Conta {\n    int valor() { return 1; }\n}\n",
        "src/a.rs": "pub fn valor() -> u8 {\n    2\n}\nfn variacao() -> u8 { 3 }\n",
        "src/other.rs": "// fn valor() {}\n",
        "src/mod.py": "def valor():\n    return 3\n",
        "src/outside.rs": "fn valor() {}\n",
        "src/hidden.rs": "fn valor() {}\npassword = 'synthetic-value-012345'\n",
    }, "Local definitions")
    index = snapshot.inventory(repo, "src", permits=lambda path: "outside" not in path)
    report = retrieval.search_index(index, "defs:valor")
    assert [(row["path"], row["start_line"]) for row in report["results"]] == [
        ("src/Conta.java", 2), ("src/a.rs", 1), ("src/mod.py", 1)]
    assert report["coverage"]["matched_functions"] == 3
    assert report["coverage"]["examined_calls"] == 0
    assert not any(row["relations"] for row in report["results"])
    scoped = retrieval.search_index(index, "defs:va*@src/a.rs")
    assert [row["start_line"] for row in scoped["results"]] == [1, 4]
    assert not retrieval.search_index(index, "defs:valor@src/outside.rs")["results"]
    with pytest.raises(ValueError):
        retrieval.search_index(index, "calls:valor@src/a.rs")


def test_definition_search_does_not_guess_when_a_grammar_is_missing(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    fixture_repository(repo, {"src/a.lua": "function soma() end\n"}, "No grammar")
    index = snapshot.inventory(repo, "src")
    monkeypatch.setattr(forensics, "_parser_path", lambda *_: None)
    result = retrieval.search_index(index, "defs:soma@src/a.lua")
    assert not result["results"] and result["coverage"]["definition_files_unavailable"] == 1
    assert retrieval.search_index(index, "soma")["results"][0]["path"] == "src/a.lua"


def test_overloads_aliases_and_script_names(tmp_path):
    for module in ("tree_sitter_java", "tree_sitter_powershell", "tree_sitter_kotlin", "tree_sitter_bash"):
        pytest.importorskip(module)
    repo = tmp_path / "repo"
    fixture_repository(repo, {
        "src/A.java": "class A {\n  int soma() { return 0; }\n  int soma(int n) { return n; }\n}\n",
        "src/build.kts": "fun soma(): Int = 10\n",
        "src/steps.sh": "soma() { printf 'ok'; }\n",
        "src/test.PSM1": "function Soma-Valor {\n  return 42\n}\n",
        "src/broken.sh": "soma() {\n",
    }, "Homonyms")
    index = snapshot.inventory(repo, "src")
    result = retrieval.search_index(index, "defs:soma")
    assert [(r["path"], r["start_line"]) for r in result["results"]] == [
        ("src/A.java", 2), ("src/A.java", 3), ("src/build.kts", 1), ("src/steps.sh", 1)]
    assert result["coverage"]["matched_functions"] == 4
    assert result["coverage"]["definition_files_unavailable"] == 1
    script = retrieval.search_index(index, "defs:Soma-Valor@src/test.PSM1")
    assert script["results"][0]["path"] == "src/test.PSM1"
    assert script["coverage"]["definition_files_unavailable"] == 0


def test_absent_structural_support_is_visible_without_an_invented_hit(tmp_path, monkeypatch, capsys):
    from anaconda_harness import cli

    repo = tmp_path / "repo"
    fixture_repository(repo, {"src/example.lua": "function soma() end\n"}, "No parser")
    monkeypatch.setattr(forensics, "_parser_path", lambda *_: None)
    assert cli.main(["buscar", "defs:soma@src/example.lua", "--repo", str(repo),
                     "--scope", "src", "--ledger-dir", str(tmp_path / "profile")]) == 0
    out = " ".join(capsys.readouterr().out.split())
    assert "Partial search" in out and "structure" in out and "example.lua" not in out
