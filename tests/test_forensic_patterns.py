"""Patterns from application code, build scripts, headers and language suffix variants."""
import pytest

from anaconda_harness import forensics, retrieval, snapshot
from anaconda_harness._syntax.outline import supports_definitions
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.languages import language_for


EXAMPLES = [
    ("Task.zsh", "soma() {\n echo ok\n}\n",
     "function", "soma", 1, 3),
    ("tools.cmd", "@echo off\ncall :soma\nexit /b\n:soma\necho 42\nexit /b\n",
     "label", "soma", 4, 4),
    ("Conta.vb", "Module Totais\n    Public Function Soma(ByVal n As Integer) As Integer\n        Return n + n\n    End Function\nEnd Module\n",
     "method", "Soma", 2, 4),
    ("Conta.groovy", "class Conta {\n  int soma(int n) { return n + n; }\n}\n",
     "method", "soma", 2, 2),
    ("Conta.fsi", "module Conta\nval soma : int -> int -> int\n",
     "function", "soma", 2, 2),
    ("src/Calc.hx", "class Conta {\n  public static function soma(n:Int):Int {\n    return n;\n  }\n}\n",
     "method", "soma", 2, 4),
    ("src/items.hrl", "-define(PI, 3.14).\n-record(item, {name, value}).\n",
     "record", "item", 2, 2),
    ("src/ops.s", ".section .text\n.globl soma\nsoma:\n  ret\n",
     "label", "soma", 3, 3),
    ("example.cob", "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. HELLO.\n       PROCEDURE DIVISION.\n       MAIN-PARA.\n           DISPLAY \"HELLO\".\n           STOP RUN.\n",
     "module", "HELLO", 1, 6),
    ("script.pyw", "def soma(x):\n    return x+x\n",
     "function", "soma", 1, 2),
    ("lib.pyi", "def soma(x: int) -> int: ...\n",
     "function", "soma", 1, 1),
    ("lib.lua", "function M.soma(a, b)\n  return a+b\nend\n",
     "function", "soma", 1, 3),
    ("screen.ts", "class Calc {\n  private readonly soma = (x:number) => x+1;\n}\nexport default function total() {return 1;}\n",
     "method", "soma", 2, 2),
    ("web.cjs", "const tools = { soma(a,b) {return a+b;}, dobro: () => 2 };\nmodule.exports.total = function() { return 1; };\nexports.sum = (x) => x;\n",
     "function", "total", 2, 2),
    ("web.js", "const tools = { soma(a,b) {return a+b;}, dobro: () => 2 };\nmodule.exports.total = function() { return 1; };\nexports.sum = (x) => x;\n",
     "function", "sum", 3, 3),
    ("view.phtml", "<h1>Example</h1>\n<?php function soma($x){ return $x; } ?>",
     "function", "soma", 2, 2),
    ("Portal.tsx", "export const Contador: React.FC = () => (<div />);\nfunction Page() {return <>{1}</>;}",
     "function", "Contador", 1, 1),
]


@pytest.fixture(scope="module")
def parsed(tmp_path_factory):
    for module in ("language_pack.bindings.asm", "zsh", "batch", "vb_dotnet", "groovy", "fsharp", "lua",
                   "php", "typescript", "javascript"):
        pytest.importorskip("tree_sitter_" + module)
    return forensics.outlines({path: text for path, text, *_ in EXAMPLES}, tmp_path_factory.mktemp("patterns"))


@pytest.mark.parametrize(("path", "text", "kind", "name", "first", "last"), EXAMPLES,
                         ids=[file for file, *_ in EXAMPLES])
def test_script_and_application_syntax(parsed, path, text, kind, name, first, last):
    assert language_for(path) and supports_definitions(path)
    item = parsed[path]
    assert item["mode"] in {"tree_sitter", "python_ast"}
    assert (kind, name, first, last) in [
        (s["kind"], s["name"], s["line"], s["end_line"]) for s in item["spans"]]


def test_python_stub_and_windowed_sources_do_not_need_grammars(tmp_path, monkeypatch):
    files = {f"src/test.{ext}": "def soma(x: int) -> int: ...\n" for ext in ("pyw", "pyi")}
    repo = tmp_path / "repo"
    fixture_repository(repo, files, "Python aliases")
    monkeypatch.setattr(forensics, "_parser_path", lambda *_: pytest.fail("native parser"))
    index = snapshot.inventory(repo, "src")
    result = retrieval.search_index(index, "defs:soma")
    assert {item["path"] for item in result["results"]} == set(files)
    assert not result["coverage"]["definition_files_unavailable"]
    with pytest.raises(ValueError):
        retrieval.search_index(index, "calls:soma@src/test.pyi")


def test_web_callbacks_are_named_by_syntax_and_not_by_text(tmp_path):
    pytest.importorskip("tree_sitter_javascript")
    source = ('const tokens = "function fake() {}";\n'
              'const bag = { action: () => 1, nested: function () { return 2; } };\n'
              'module.exports.total = () => 3;\n'
              'exports.print = console.log;\n')
    parsed = forensics.outlines({"file.js": source}, tmp_path)["file.js"]
    assert [(s["kind"], s["name"], s["line"]) for s in parsed["spans"]] == [
        ("method", "action", 2), ("method", "nested", 2), ("function", "total", 3)]
