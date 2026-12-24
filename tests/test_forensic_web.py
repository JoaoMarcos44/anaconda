"""Named source declarations in Web components, schemas and compiled/interpreted languages."""
import pytest

from anaconda_harness import forensics, retrieval, snapshot
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.languages import language_for


SOURCES = [
    ("style.css", ".item {\n color: red;\n}\n#total { display: flex; }\narticle { margin: 0; }\n@media screen {\n .row > span { background: white; }\n}",
     "selector", "item", 1, 3),
    ("style.scss", "@mixin centered {\n margin: auto;\n}\n@function dobro($n) { @return $n*2; }\n.item { @include centered; }",
     "mixin", "centered", 1, 3),
    ("schema.sql", "CREATE TABLE catalog.items (\n id int,\n nome varchar(50)\n);\nCREATE VIEW totals AS SELECT count(*) FROM catalog.items;\nCREATE FUNCTION soma(a int, b int) RETURNS int AS $$ SELECT a+b; $$ LANGUAGE SQL;\nCREATE INDEX item_idx ON items (nome);",
     "table", "items", 1, 4),
    ("query.graphql", "type Livro {\n  nome: String!\n}\nquery Catalogo { livros { nome } }\n",
     "type", "Livro", 1, 3),
    ("page.astro", "---\nfunction soma(x: number) { return x; }\n---\n<main>{soma(2)}</main>\n<script>\nfunction dobro() {return 1;}\n</script>",
     "function", "soma", 2, 2),
    ("src/Count.m", "@implementation Total\n- (int)soma:(int)n { return n; }\n@end\nint dobro(int n) {return n;}\n",
     "method", "soma", 2, 2),
    ("src/sample.m", "function x = soma(a, b)\nx = a + b;\nend\n",
     "function", "soma", 1, 3),
    ("src/util.luau", "local function soma(a: number, b: number): number\n    return a+b\nend\n",
     "function", "soma", 1, 3),
    ("Dockerfile", "FROM alpine AS dependencies\nWORKDIR /app\nCOPY . /app\n",
     "stage", "dependencies", 1, 1),
    ("Makefile", "build:\n\tprintf 'build'\n\ntest:\n\tprintf 'ok'\n",
     "target", "build", 1, 2),
    ("CMakeLists.txt", "function(soma ARG)\n  message(\"hello\")\nendfunction()\n",
     "function", "soma", 1, 3),
    ("src/a.f90", "function soma(n)\n   integer :: n, soma\n   soma = n + n\nend function soma\n",
     "function", "soma", 1, 4),
    ("src/total.pas", "program Total;\nfunction Soma(n: integer): integer;\nbegin\n  Soma := n+n;\nend;\nbegin\nend.\n",
     "function", "Soma", 2, 5),
    ("src/a.d", "int soma(int n) { return n+n; }",
     "function", "soma", 1, 1),
    ("src/a.adb", "function Soma (N : Integer) return Integer is\nbegin\n return N + N;\nend Soma;\n",
     "function", "Soma", 1, 4),
    ("src/a.elm", "module Total exposing (soma)\n\nsoma n =\n    n + n\n",
     "function", "soma", 3, 4),
    ("src/logic.sv", "module soma(output logic out);\n  assign out = 0;\nendmodule\n",
     "module", "soma", 1, 3),
    ("src/mod.vhdl", "entity soma is\nend soma;\n",
     "module", "soma", 1, 2),
    ("api.proto", "syntax = \"proto3\";\nmessage Soma {\n string n = 1;\n}\n",
     "type", "Soma", 2, 4),
    ("src/gpu.cu", "__global__ void soma(int x) {\n  int n = x;\n}\n",
     "function", "soma", 1, 3),
    ("data.prisma", "model Item {\n id Int @id\n}\n",
     "type", "Item", 1, 3),
    ("src/test.lisp", "(defun soma (n) (+ n n))\n",
     "function", "soma", 1, 1),
    ("src/lib.mli", "val soma : int -> int -> int\n",
     "function", "soma", 1, 1),
]


@pytest.fixture(scope="module")
def parsed(tmp_path_factory):
    pytest.importorskip("tree_sitter_language_pack.bindings.html")
    files = {path: text for path, text, *_ in SOURCES}
    return forensics.outlines(files, tmp_path_factory.mktemp("sources"))


@pytest.mark.parametrize(("path", "source", "kind", "name", "first", "last"), SOURCES,
                         ids=[case[0] for case in SOURCES])
def test_named_declarations_are_grounded_in_global_line_numbers(parsed, path, source, kind, name, first, last):
    assert language_for(path)
    assert parsed[path]["mode"] == "tree_sitter"
    expected = {"kind": kind, "name": name, "line": first, "end_line": last}
    if path == "src/Count.m":
        expected.update(owner="Total", owner_line=1)
    assert expected in parsed[path]["spans"]
    assert name in "".join(source.splitlines(keepends=True)[first - 1:last])


def test_sql_objects_and_web_declarations_in_commit(tmp_path):
    pytest.importorskip("tree_sitter_language_pack.bindings.sql")
    repo = tmp_path / "repo"
    fixture_repository(repo, {
        "app/schema.sql": SOURCES[2][1],
        "app/search.gql": SOURCES[3][1],
        "app/styles.css": SOURCES[0][1],
        "app/section.html": '<section id="items">\n  <h2>Items</h2>\n</section>\n',
        "app/list.vue": '<script setup lang="ts">\nfunction items(n:number) { return n }\n</script>\n',
    }, "Sources")
    index = snapshot.inventory(repo, "app")
    for name, paths in (("items", ["app/list.vue", "app/schema.sql", "app/section.html"]),
                        ("Catalogo", ["app/search.gql"]), ("totals", ["app/schema.sql"]),
                        ("soma", ["app/schema.sql"]), ("item_idx", ["app/schema.sql"]),
                        ("item", ["app/styles.css"])):
        report = retrieval.search_index(index, "defs:" + name)
        assert [item["path"] for item in report["results"]] == paths
        assert not report["coverage"]["examined_calls"]
        assert not report["coverage"]["definition_files_unavailable"]
