"""The links between files in the languages other than Python."""
import json
import time

import pytest

from anaconda_harness import import_links, project_graph
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.policy import set_policy


def links(files, *, others=(), manifests=None):
    return import_links.link(files, import_links.module_names(manifests or {}), frozenset(others))


def pairs(files, **options):
    return {pair for pair in links(files, **options).edges}


def test_scripts_resolve_extensions_folders_aliases_and_packages():
    files = {
        "src/a.ts": 'import { b } from "./b.js";\nimport c from "./c";\nimport "./d/index";\nimport e from "@/lib/e";\nimport f from "@loja/util/f";\n'
                    'import React from "react";\nimport "./x.css";\nimport json from "./dados.json";\n// import z from "./z";\nconst t = "import q from \'./q\'";\n',
        "src/b.ts": "", "src/b.js": "", "src/c/index.tsx": "", "src/d/index.jsx": "", "src/lib/e.ts": "", "packages/util/src/f.ts": "", "src/z.ts": "", "src/q.ts": "",
        "old/a.js": 'const b = require("./b");\nmodule.exports = { ...require("../src/b.js") };\n', "old/b.js": "", "old/b.d.ts": "",
    }
    found = links(files, manifests={"packages/util/package.json": '{"name": "@loja/util", "main": "dist/f.js"}'})
    assert set(found.edges) == {("src/a.ts", name) for name in ("src/b.ts", "src/c/index.tsx", "src/d/index.jsx", "src/lib/e.ts", "packages/util/src/f.ts")} | {
        ("old/a.js", "old/b.js"), ("old/a.js", "src/b.js")}
    assert not found.missing


@pytest.mark.parametrize("operand", ["..", "../", "../index", "../index.js", "./.."])
def test_the_root_of_the_project_is_a_folder_too(operand):
    found = import_links.link({"index.js": "", "test/app.js": f"var express = require('{operand}')\n", "test/other.ts": f"import express from '{operand}';\n"})
    assert set(found.edges) == {("test/app.js", "index.js"), ("test/other.ts", "index.js")} and not found.missing


def test_type_imports_and_import_calls_do_not_run_while_loading():
    files = {"a.ts": 'import type { B } from "./b";\nimport type {\n  C,\n} from "./c";\nimport { d } from "./d";\nexport type { E } from "./e";\n'
                     'const f = () => import("./f");\nimport type G from "./g";\nimport { g } from "./g";\n',
             **{f"{name}.ts": "" for name in "bcdefg"}}
    assert {target: deferred for (_, target), deferred in links(files).edges.items()} == {
        "b.ts": True, "c.ts": True, "d.ts": False, "e.ts": True, "f.ts": True, "g.ts": False}


def test_a_missing_file_is_told_from_one_that_was_not_read():
    files = {"src/a.js": 'import "./gone";\nimport "./huge";\nimport "../other/b";\nimport "./folder";\n',
             "lib/a.rb": 'require_relative "gone"\nrequire_relative "huge"\nrequire "json"\n',
             "go/a.go": 'package a\nimport (\n  "loja.example/api/gone"\n  "loja.example/api/huge"\n  "fmt"\n)\n'}
    found = links(files, others=["src/huge.js", "other/b.js", "src/folder/package.json", "lib/huge.rb", "go/huge/a.go"],
                  manifests={"go/go.mod": "// loja\nmodule loja.example/api // v1\n\ngo 1.22\n"})
    assert sorted(found.missing) == [("go/a.go", "loja.example/api/gone"), ("lib/a.rb", "gone"), ("src/a.js", "./gone")] and not found.edges


def test_includes_look_beside_the_file_then_for_the_nearest_ending():
    files = {"src/a.c": '#include "a.h"\n#include <string.h>\n#include "lib/util.h"\n#  include <proj/api.h>\n/* #include "no.h" */\n#include "two.h"\n',
             "src/a.h": '#pragma once\n#include "b.h"\n', "src/b.h": '#include "a.h"\n', "lib/util.h": "", "include/proj/api.h": "", "no.h": "", "string.h": "",
             "x/two.h": "", "y/two.h": "", "include/a.h": ""}
    assert pairs(files) == {("src/a.c", "src/a.h"), ("src/a.c", "lib/util.h"), ("src/a.c", "include/proj/api.h"), ("src/a.h", "src/b.h"), ("src/b.h", "src/a.h")}


def test_ruby_reads_requires_autoloads_and_constants():
    files = {"lib/loja.rb": 'require "json"\nrequire_relative "loja/base"\nmodule Loja\n  autoload :Site, "loja/site"\nend\n',
             "lib/loja/base.rb": 'module Loja\n  class Base\n    def x = Site.new("Pedido")\n  end\nend\n',
             "lib/loja/site.rb": "module Loja\n  class Site < Base\n    LIMITE = 3\n    # Pedido\n  end\nend\n",
             "lib/loja/pedido.rb": "class Loja::Pedido\n  def f = File.read('x')\n  def g = Admin::Site\nend\n",
             "lib/loja/file.rb": "class File\nend\n", "app/admin/site.rb": "module Admin\n  class Site\n  end\nend\n",
             "test/test_helper.rb": "", "test/a_test.rb": 'require "test_helper"\nrequire "loja"\nLoja::Site\n', "other/test_helper.rb": ""}
    found = links(files).edges
    assert found == {("lib/loja.rb", "lib/loja/base.rb"): False, ("lib/loja.rb", "lib/loja/site.rb"): True, ("lib/loja/base.rb", "lib/loja/site.rb"): True,
                     ("lib/loja/site.rb", "lib/loja/base.rb"): True, ("lib/loja/pedido.rb", "app/admin/site.rb"): True,
                     ("test/a_test.rb", "test/test_helper.rb"): False, ("test/a_test.rb", "lib/loja.rb"): False, ("test/a_test.rb", "lib/loja/site.rb"): True}


def test_go_links_folders_by_the_module_and_the_files_of_a_package():
    files = {"api/main.go": 'package main\n\nimport (\n\tv2 "loja.example/api/pedido"\n\t"loja.example/api"\n\t"github.com/x/pedido"\n)\n\nfunc main() { v2.Novo(Total()) }\n',
             "api/total.go": "package main\n\nfunc Total() int { return 1 }\n\ntype (\n\tItem struct {\n\t\tNovo string\n\t}\n)\n",
             "api/pedido/a.go": "package pedido\n\ntype Pedido struct {\n\tItem int\n}\n\nfunc Novo(p ...Pedido) *Linha { return &Linha{Novo: 1} }\n",
             "api/pedido/b.go": "package pedido\n\ntype Linha struct {\n\tNovo int\n\tPai  *Pedido\n}\n\nfunc (l Linha) Pedidos() {}\n",
             "api/pedido/b_test.go": "package pedido_test\n\nfunc Linha() {}\n"}
    assert pairs(files, manifests={"api/go.mod": 'module "loja.example/api"\n'}) == {
        ("api/main.go", "api/pedido/"), ("api/main.go", "api/total.go"), ("api/pedido/a.go", "api/pedido/b.go"), ("api/pedido/b.go", "api/pedido/a.go")}
    assert ("api/main.go", "api/pedido/") not in pairs(files)  # with no go.mod, the path of the module is unknown


def test_rust_follows_modules_and_the_crates_of_the_project():
    files = {"core/src/lib.rs": "pub mod rota;\nmod util;\npub use rota::Rota;\n",
             "core/src/rota/mod.rs": "mod no;\nuse super::util::{soma, nome as n};\nuse self::no::No;\npub struct Rota;\n#[cfg(test)]\nmod tests {\n    use super::*;\n    use crate::util;\n}\n",
             "core/src/rota/no.rs": "use super::Rota;\npub struct No;\n", "core/src/util.rs": "use std::collections::HashMap;\n",
             "loja-web/src/main.rs": "use core::{\n    rota::{self, Rota},\n    util,\n};\nuse serde::Serialize;\n// use core::rota::no;\n"}
    assert pairs(files) == {
        ("core/src/lib.rs", "core/src/rota/mod.rs"), ("core/src/lib.rs", "core/src/util.rs"), ("core/src/rota/mod.rs", "core/src/rota/no.rs"),
        ("core/src/rota/mod.rs", "core/src/util.rs"), ("core/src/rota/no.rs", "core/src/rota/mod.rs"),
        ("loja-web/src/main.rs", "core/src/rota/mod.rs"), ("loja-web/src/main.rs", "core/src/util.rs")}


def test_java_and_kotlin_types_need_the_package_or_an_import():
    files = {"src/a/Loja.java": "package a;\nimport b.Pedido;\nimport static b.Contas.total;\nclass Loja { Caixa c; Pedido p; Outro o; int x = total(); /* Perto */ }\n",
             "src/a/Caixa.java": "package a;\nclass Caixa { static class Outro {} String s = \"Loja\"; }\n",
             "src/b/Pedido.java": "package b;\npublic class Pedido {}\n", "src/b/Contas.java": "package b;\npublic class Contas {}\n",
             "src/b/Outro.java": "package b;\npublic class Outro {}\n", "src/b/Perto.java": "package b;\nclass Perto {}\n",
             "src/k/Tela.kt": "package k\nimport b.Pedido as P\nimport a.*\nimport b.somar\nfun tela(p: P, c: Caixa) = somar(1)\n",
             "src/b/Soma.kt": "package b\nfun somar(x: Int) = x\n"}
    assert pairs(files) == {("src/a/Loja.java", "src/a/Caixa.java"), ("src/a/Loja.java", "src/b/Pedido.java"), ("src/a/Loja.java", "src/b/Contas.java"),
                            ("src/k/Tela.kt", "src/b/Pedido.java"), ("src/k/Tela.kt", "src/a/Caixa.java"), ("src/k/Tela.kt", "src/b/Soma.kt")}


def test_what_is_private_in_a_file_of_kotlin_or_swift_links_no_other():
    files = {"src/a/Medida.kt": "package a\nprivate val tamanho = 1\nprivate class Regra\nprivate fun soma() = tamanho\nclass Medida { private class Dentro }\n",
             "src/a/Tela.kt": "package a\nfun tela(tamanho: Int): Int { val r = Regra(); return tamanho + soma() }\n", "src/a/Uso.kt": "package a\nfun uso(m: Medida) = m\n",
             "src/b/Sistema.kt": "package b\nimport c.fd_read\nimport c.errno\nfun ler(): errno = fd_read()\n",
             "src/b/Regra.kt": "package b\nimport c.*\nprivate class Regra\nfun regra() = Regra()\n", "src/c/Regra.kt": "package c\nclass Regra\n",
             "src/c/Nativo.kt": "package c\n@WasmImport(\"wasi\", \"fd_read\")\ninternal external fun fd_read(): Int\ninternal typealias errno = Short\n"}
    assert pairs(files) == {("src/a/Uso.kt", "src/a/Medida.kt"), ("src/b/Sistema.kt", "src/c/Nativo.kt")}
    files = {"Sources/Loja/A.swift": "private struct Regra {}\nfileprivate class Conta {}\npublic private(set) var x = 1\nstruct Livre {}\n", "Sources/Loja/B.swift": "let r = Regra()\nlet c = Conta()\n",
             "Sources/Loja/C.swift": "let l = Livre()\n"}
    assert pairs(files) == {("Sources/Loja/C.swift", "Sources/Loja/A.swift")}


def test_csharp_php_and_swift_follow_their_own_visibility():
    files = {"Loja.cs": "using Contas;\nnamespace Loja.Web\n{\n    public partial class Tela : Base { Conta c; Interno i; Longe l; }\n}\n",
             "Tela.Interno.cs": "namespace Loja.Web\n{\n    public partial class Tela\n    {\n        class Interno { }\n    }\n}\n",
             "Base.cs": "namespace Loja;\npublic class Base { }\n", "Conta.cs": "namespace Contas { public class Conta { } }\n", "Longe.cs": "namespace Longe { class Longe { } }\n"}
    assert pairs(files) == {("Loja.cs", "Base.cs"), ("Loja.cs", "Conta.cs"), ("Loja.cs", "Tela.Interno.cs")}
    files = {"src/A.php": "<?php\nnamespace App;\nuse Lib\\B as Bê;\nuse Lib\\C;\nclass A extends C {\n    use Traço;\n    function f($Zero) { return new Sub\\D(\\Lib\\E::F, $this->Zero); }\n}\n",
             "src/B.php": "<?php\nnamespace Lib;\nclass B {}\n", "src/C.php": "<?php\nnamespace Lib;\nclass C {}\n", "src/Traço.php": "<?php\nnamespace App;\ntrait Traço {}\n",
             "src/D.php": "<?php\nnamespace App\\Sub;\nclass D {}\n", "src/E.php": "<?php\nnamespace Lib;\nclass E {}\n", "src/Zero.php": "<?php\nnamespace App;\nclass Zero {}\n"}
    assert pairs(files) == {("src/A.php", f"src/{name}.php") for name in ("B", "C", "Traço", "D", "E")}
    files = {"Sources/Loja/Tela.swift": "import Contas\nstruct Tela { let c: Conta; let e: Escondida }\n", "Sources/Contas/Conta.swift": "public struct Conta { enum Element {} }\n",
             "Sources/Outra/Escondida.swift": "struct Escondida {}\n", "Sources/Loja/Lista.swift": "extension Array where Element == Tela {}\n"}
    assert pairs(files) == {("Sources/Loja/Tela.swift", "Sources/Contas/Conta.swift"), ("Sources/Loja/Lista.swift", "Sources/Loja/Tela.swift")}


@pytest.mark.parametrize("suffix", sorted(import_links.SUFFIXES))
@pytest.mark.parametrize("text", ["", "\n", "{", "}" * 50, "use {{{{", "import ", "\ufeffimport x", "class", "\x0bclass A\x0c", "'", '"' * 3, "#include \"", "/*", "mod a {", "é" * 9])
def test_broken_files_make_no_error(suffix, text):
    import_links.link({f"a{suffix}": text, f"b/c{suffix}": text + "\nclass Aa {\n"})


@pytest.mark.parametrize("suffix", sorted(import_links.SUFFIXES))
@pytest.mark.parametrize("piece", ["{", "a.", "use a::{", "import type ", "Aa::", "A\\", " ", "\n", "import a.b.", "class A ", "func (", "\t", "public static ", "mod t {\nuse super::a;\n",
                                   "class A {\n", "namespace A {\n", "use a::b;\n", "package a\n", "type (\n", "require 'a/b'\n", "import './a';\n", "#include \"a.h\"\n"])
def test_long_files_are_read_fast(suffix, piece):
    started = time.monotonic()
    import_links.link({f"a{suffix}": piece * (200_000 // len(piece)), f"b{suffix}": "class A {}\n"})
    assert time.monotonic() - started < 6


@pytest.mark.parametrize("text", ["", "{", "[]", '{"name": 3}', '{"name": ""}', "null", "[" * 100_000])
def test_a_broken_manifest_names_nothing(text):
    assert import_links.module_names({"a/package.json": text, "a/go.mod": text}) == {name: {} for name in import_links.MANIFESTS}


def graph(tmp_path, files, scope=".", **options):
    fixture_repository(tmp_path / "repo", files, "Projeto")
    return project_graph.module_graph(tmp_path / "repo", scope, tmp_path / "p")


def text_of(result, **options):
    from anaconda_harness import architecture_view, theme
    return theme.render_text(architecture_view.blocks(result, **options), theme.Mode(rich=False, width=200))


MIXED = {"web/a.ts": 'import { b } from "./b";\nimport "./gerado";\n', "web/b.ts": 'import "./a";\n', "web/c.ts": 'import type { a } from "./d";\n', "web/d.ts": 'import "./c";\n',
         "j/A.java": "package j;\nclass A { B b; }\n", "j/B.java": "package j;\nclass B { A a; }\n", "p/a.py": "import p.b\n", "p/b.py": "", "g/go.mod": "module loja.example/g\n",
         "g/main.go": 'package main\nimport "loja.example/g/sub"\n', "g/sub/s.go": "package sub\n", "a.sql": "select 1;\n"}


def test_the_screen_joins_the_languages(tmp_path, monkeypatch):
    monkeypatch.setenv("ANACONDA_LANG", "pt")
    result = graph(tmp_path, MIXED)
    text = text_of(result)
    assert "Arquivos lidos: TypeScript 4, Go 2, Java 2, Python 2." in text and "g/main.go → g/sub/" in text.replace("->", "→") and "p/a.py" in text
    cycles = text.split("Dependências circulares")[1]
    assert cycles.count("web/a.ts") >= 2 and "1 ciclo só existe por causa de imports dentro de funções ou só de tipos" in cycles
    assert "2 arquivos em 1 grupo se referem uns aos outros" in cycles and "Imports sem arquivo" in cycles and "./gerado" in cycles
    monkeypatch.setenv("ANACONDA_LANG", "en")
    assert "2 files in 1 group refer to each other" in text_of(result) and "Imports with no file" in text_of(result)
    json.dumps(result)


def test_a_scope_or_a_policy_hides_files_without_calling_them_missing(tmp_path):
    files = {"web/a.ts": 'import "../outra/b";\nimport "./c";\n', "web/c.ts": "", "outra/b.ts": ""}
    result = graph(tmp_path, files, "web")
    assert [(edge["source"], edge["target"]) for edge in result["other_languages"]["edges"]] == [("web/a.ts", "web/c.ts")] and not result["other_languages"]["missing"]
    set_policy(tmp_path / "p", tmp_path / "repo", ["."], ["outra"], True)
    result = project_graph.module_graph(tmp_path / "repo", ".", tmp_path / "p")
    assert not result["other_languages"]["missing"] and "outra/" not in json.dumps(result)


def test_a_manifest_outside_the_policy_is_not_read(tmp_path):
    files = {"api/go.mod": "module loja.example/g\n", "api/main.go": 'package main\nimport "loja.example/g/sub"\n', "api/sub/s.go": "package sub\n"}
    assert graph(tmp_path, files)["other_languages"]["edges"]
    set_policy(tmp_path / "p", tmp_path / "repo", ["."], ["api/go.mod"], True)
    assert not project_graph.module_graph(tmp_path / "repo", ".", tmp_path / "p")["other_languages"]["edges"]


def test_the_size_limit_leaves_the_rest_as_not_read(tmp_path, monkeypatch):
    monkeypatch.setattr(project_graph, "_MOST_OTHER_BYTES", 10)
    result = graph(tmp_path, {f"{name}.js": "// 123456\n" for name in "abcd"})
    assert result["other_languages"]["files"] == {"JavaScript": 2} and result["other_languages"]["not_read"] == 2
    assert result["coverage"]["skipped"] == {"total_size": 2}


def test_dart_names_a_file_or_a_file_of_a_package():
    files = {"lib/loja.dart": "import 'dart:async';\nimport 'package:http/http.dart' as http;\nexport 'src/a.dart' show B;\npart 'loja.g.dart';\nfinal texto = \'\'\'\nimport 'src/b.dart';\n\'\'\';\n// import 'src/b.dart';\n",
             "lib/src/a.dart": "part of '../loja.dart';\n", "lib/src/b.dart": "import \"../nada.dart\";\nimport 'package:outra/x.dart'\n    deferred as x;\n", "lib/http.dart": "", "pacotes/outra/lib/x.dart": "",
             "test/loja_test.dart": "import 'package:loja/loja.dart';\nimport 'package:loja/some.dart';\n"}
    found = links(files, manifests={"pubspec.yaml": "# a loja\nname: loja\nversion: 1.0.0\n", "pacotes/outra/pubspec.yaml": "name: 'outra'\n"})
    assert set(found.edges) == {("lib/loja.dart", "lib/src/a.dart"), ("lib/src/a.dart", "lib/loja.dart"), ("lib/src/b.dart", "pacotes/outra/lib/x.dart"), ("test/loja_test.dart", "lib/loja.dart")}
    assert found.missing == [("lib/src/b.dart", "../nada.dart"), ("test/loja_test.dart", "package:loja/some.dart")]
