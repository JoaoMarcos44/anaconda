"""`/buscar imports:` over a whole scope and without the optional grammars."""
import time

import pytest

from anaconda_harness import forensics, name_imports, retrieval, snapshot, terminal
from anaconda_harness.experiment_data import fixture_repository

FILLER = {f"a/f{n:02}.py": f"import outra{n}\n" for n in range(40)}

CASES = [
    (".js", 'const a = require("./loja")\nconst { b } = require(\'x-y\');\nimport c, { d } from "@equipe/ui"\nimport "./lado.css"\n'
            '// require("no")\nconst t = "import \'no\'"\nx.require("no")\nexport * from `./tudo`\nconst z = await import("./tarde")\nrequire(nome)\n'
            'import {\n  e,\n} from "./bloco"\nimport f from\n  "./abaixo"\nimport.meta.url\n',
     [(1, "./loja"), (2, "x-y"), (3, "@equipe/ui"), (4, "./lado.css"), (8, "./tudo"), (9, "./tarde"), (13, "./bloco"), (15, "./abaixo")]),
    (".ts", 'import type { A } from "./a";\nimport b = require("./b");\nimport c from "./c"; import d from "./d"\n', [(1, "./a"), (2, "./b"), (3, "./c"), (3, "./d")]),
    (".go", 'package a\n\nimport "fmt"\nimport (\n\t"net/http"\n\tj "encoding/json"\n\t_ "a/b" // c\n\t// "no"\n)\n\nvar s = `\nimport "no"\n`\n',
     [(3, "fmt"), (5, "net/http"), (6, "encoding/json"), (7, "a/b")]),
    (".rs", "use std::fmt;\npub(crate) use a::b as c;\nuse std::{\n    io,\n};\nextern crate serde as s;\nuse x::*;\n// use no::no;\nfn f() {\n    use dentro::T;\n}\n",
     [(1, "std::fmt"), (2, "a::b"), (3, "std"), (6, "serde"), (7, "x"), (10, "dentro::T")]),
    (".java", "\ufeffimport java.util.List;\nimport static a.b.C.d;\nimport java.io.*;\n/* import no.no; */\n", [(1, "java.util.List"), (2, "a.b.C.d"), (3, "java.io")]),
    (".kt", "import a.b.C as D\nimport a.b.*\nval s = \"import no\"\n", [(1, "a.b.C"), (2, "a.b")]),
    (".swift", "import Foundation\n@testable import App\nimport struct Foundation.Date\npublic import Nucleo\n", [(1, "Foundation"), (2, "App"), (3, "Foundation.Date"), (4, "Nucleo")]),
    (".cs", "using System;\nglobal using static System.Math;\nusing J = Newtonsoft.Json;\nclass A { void F() { using var x = G(); using (var y = G()) { } } }\n",
     [(1, "System"), (2, "System.Math"), (3, "Newtonsoft.Json")]),
    (".php", "<?php\nuse App\\Loja;\nuse App\\{A, B};\nuse function App\\soma, App\\dobra;\n$f = function () use ($x) {};\nclass C {\n    use Traco;\n}\n",
     [(2, "App\\Loja"), (3, "App"), (4, "App\\soma"), (4, "App\\dobra")]),
    (".c", '#include <stdio.h>\n#  include "loja.h"\n/*\n#include "no.h"\n*/\n// #include "no.h"\n#include MACRO\nchar *s = "#include <no.h>";\n', [(1, "stdio.h"), (2, "loja.h")]),
    (".py", "import a, b.c\nfrom .d import e\n", [(1, "a"), (1, "b.c"), (2, ".d")]),
]


@pytest.mark.parametrize("suffix, source, expected", CASES, ids=[case[0] for case in CASES])
def test_references(suffix, source, expected):
    assert name_imports.references("a" + suffix, source) == expected


def search(tmp_path, files, query):
    if not (tmp_path / "repo").exists():
        fixture_repository(tmp_path / "repo", files, "Imports")
    report = retrieval.search_index(snapshot.inventory(tmp_path / "repo", "."), query)
    return report, [(hit["path"], hit["start_line"], hit["import_modules"]) for hit in report["results"]]


@pytest.fixture
def no_grammar(monkeypatch):
    monkeypatch.setattr(forensics, "_parser_path", lambda *_: None)


@pytest.mark.parametrize("suffix, source, module, line", [
    (".c", '#include "loja.h"\n', "loja.h", 1), (".go", 'package a\n\nimport "net/http"\n', "net/http", 3), (".js", 'const a = require("express")\n', "express", 1),
    (".rs", "use std::fmt;\n", "std::fmt", 1), (".java", "import java.util.List;\n", "java.util.List", 1), (".py", "import total\n", "total", 1)])
def test_the_whole_scope_answers_without_a_grammar(tmp_path, no_grammar, suffix, source, module, line):
    report, found = search(tmp_path, {**FILLER, "z/ultimo" + suffix: source, "z/LEIA.md": f"usa {module}\n"}, f"imports:{module}")
    assert found == [("z/ultimo" + suffix, line, [module])]
    coverage = report["coverage"]
    assert coverage["unread_files"] == 0 and coverage["import_files_unavailable"] == 0 and coverage["matched_imports"] == 1


def test_a_small_scope_adds_require_to_what_the_grammar_sees(tmp_path):
    files = {"a.js": 'import x from "express"\nconst y = require("express")\n', "b.js": '// require("express")\n'}
    report, found = search(tmp_path, files, "imports:express")
    assert found == [("a.js", 1, ["express"]), ("a.js", 2, ["express"])] and report["coverage"]["matched_imports"] == 2


def test_prefix_path_and_secrets(tmp_path, no_grammar):
    files = {**FILLER, "z/a.go": 'package a\n\nimport (\n\t"net/http"\n\t"net/url"\n)\n', "z/b.go": 'package a\n\nimport "net/http"\n',
             "z/c.go": 'package a\n\nimport "net/http"\n\nvar k = "ghp_' + "a1B2" * 9 + '"\n'}
    report, found = search(tmp_path, files, "imports:net/*")
    assert [row[:2] for row in found] == [("z/a.go", 4), ("z/a.go", 5), ("z/b.go", 3)] and report["coverage"]["withheld_files"] == 1
    assert [row[:2] for row in search(tmp_path, files, "imports:net/http@z/b.go")[1]] == [("z/b.go", 3)]


def test_a_language_that_nothing_reads_keeps_the_partial_warning(tmp_path, no_grammar):
    files = {**FILLER, **{f"b/t{n:02}.scala": "import a.b\n" for n in range(40)}}
    assert search(tmp_path, files, "imports:a.b")[0]["coverage"]["unread_files"] > 0


@pytest.mark.parametrize("suffix", [".js", ".go", ".rs", ".java", ".swift", ".cs", ".php", ".c", ".kt"])
@pytest.mark.parametrize("piece", ["import ", "import (", "from ", "require(", "use a, ", "use a::", "using a.", "@a(", "#include <", "import a.", "\"", "use \\"])
def test_hostile_sources_stay_fast(suffix, piece):
    source = ((piece * 2_000)[:1_990] + "\n") * 100
    started = time.monotonic()
    name_imports.references("a" + suffix, source)
    assert time.monotonic() - started < 3


@pytest.mark.parametrize("rich", [False, True])
def test_the_screen_says_when_results_are_cut(tmp_path, capsys, request, rich):
    if rich:
        request.getfixturevalue("rich_tty")
    fixture_repository(tmp_path / "repo", {f"m{n:02}.go": 'package a\n\nimport (\n\t"net/http"\n)\n' for n in range(25)}, "Muitos")
    terminal.Session(repo=tmp_path / "repo", data_dir=tmp_path / "p").execute("/buscar imports:net/http")
    out = capsys.readouterr().out
    assert "Showing 1 to 20 of 25 results" in out and "u0009" not in out
