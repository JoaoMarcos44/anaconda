"""Literal module references are evidence at a physical line, never a resolved dependency graph."""
import ast
import json

import pytest

from anaconda_harness import forensics
from anaconda_harness.reporting import _source_inventory


FIXTURES = {
    "app/javademo.java": ("package demo;\nimport java.util.List;\nimport static java.lang.Math.max;\nimport java.io.*;\nclass Demo {}\n",
                        [["java.util.List",2],["java.lang.Math.max",3],["java.io",4]]),
    "app/rsdemo.rs": ("use std::fmt;\nuse std::io::{self, Write};\nuse crate::types::Total as Conta;\nmod inventory;\nfn calcular() {}\n",
                        [["std::fmt",1],["std::io",2],["crate::types::Total",3]]),
    "app/godemo.go": ("package demo\nimport (\n \"fmt\"\n local \"demo/sample\"\n)\nfunc show() {}\n",
                        [["fmt",3],["demo/sample",4]]),
    "app/tsdemo.ts": ("import type { Item } from \"./types\";\nimport * as tool from \"tool\";\nexport { check } from \"./util\";\nconst value = import(\"./lazy\")\n",
                        [["./types",1],["tool",2],["./util",3]]),
    "app/jsdemo.js": ("import { v } from \"mod\";\nimport \"./lib.js\";\nexport * from \"./local.js\";\nconst theme = require(\"./style.css\")\n",
                        [["mod",1],["./lib.js",2],["./local.js",3]]),
    "app/cdemo.c": ("#include <stdio.h>\n#include \"defs.h\"\n#define TITLE \"example\"\nint main() {return 1;}\n",
                        [["stdio.h",1],["defs.h",2]]),
    "app/cppdemo.cpp": ("#include <vector>\n#include \"unit.hpp\"\nusing namespace std;\n",
                        [["vector",1],["unit.hpp",2]]),
    "app/csdemo.cs": ("using System;\nusing L = System.Collections.Generic;\nnamespace Example { class A {} }\n",
                        [["System",1],["System.Collections.Generic",2]]),
    "app/ktdemo.kt": ("package calc\nimport com.example.Example as Foo\nimport kotlin.math.*\nfun soma() = 1\n",
                        [["com.example.Example",2],["kotlin.math",3]]),
    "app/swiftdemo.swift": ("import Foundation\nimport struct CoreGraphics.CGRect\nfunc soma() {}\n",
                        [["Foundation",1],["CoreGraphics.CGRect",2]]),
    "app/phpdemo.php": ("<?php\nuse App\\Core\\Util;\nuse Vendor\\Sub\\Fn as F;\nfunction value() {return 1;}\n",
                        [["App\\Core\\Util",2],["Vendor\\Sub\\Fn",3]]),
    "app/dartdemo.dart": ("import 'package:demo/cards.dart';\nimport 'dart:io';\nimport './src/demo.dart' as util;\n",
                        [["package:demo/cards.dart",1],["dart:io",2],["./src/demo.dart",3]]),
    "app/scalademo.scala": ("import scala.io.Source\nimport local.example._\nobject Demo {}\n",
                        [["scala.io.Source",1],["local.example",2]]),
    "app/pydemo.py": ("import os, typing as t\nfrom . import lib\nfrom .helper import something\n",
                        [["os",1],["typing",1],[".helper",3]]),
    "app/vuedemo.vue": ("<script setup lang=\"ts\">\nimport { ref } from \"vue\";\nconst items = ref([]);\n</script>\n<style scoped>\n.box {color:red;}\n</style>\n",
                        [["vue",2]]),
}


def test_local_references_from_syntax_preserve_original_lines(tmp_path):
    for grammar in ("tree_sitter_language_pack.bindings.dart", "tree_sitter_rust", "tree_sitter_c",
                    "tree_sitter_go", "tree_sitter_java", "tree_sitter_c_sharp", "tree_sitter_javascript",
                    "tree_sitter_css", "tree_sitter_cpp", "tree_sitter_kotlin", "tree_sitter_typescript",
                    "tree_sitter_php", "tree_sitter_scala", "tree_sitter_swift"):
        pytest.importorskip(grammar)
    files = {p: text.replace("\n", "\r\n") for p, (text, _) in FIXTURES.items()}
    trees = {p: ast.parse(text) for p, text in files.items() if p.endswith(".py")}
    report = forensics.manifest(files, files, trees, tmp_path)
    assert report["structure"]["parsed_files"] == len(files)
    assert report["structure"]["text_files"] == 0
    for item in report["files"]:
        path = item["path"]
        references = [[r["module"], r["line"]] for r in item["imports"]]
        assert references == FIXTURES[path][1], path
        assert all(value in files[path].splitlines()[line - 1] for value, line in references)
        assert all(span["kind"] != "import" for span in item["spans"])
    markdown = "\n".join(_source_inventory(report["files"]))
    assert "Importações" in markdown and "std" in markdown


def test_module_names_are_bounded_and_no_remote_identifiers_are_copied(tmp_path):
    pytest.importorskip("tree_sitter_javascript")
    src = ('import "https://example.invalid/assets.js";\nimport "file:///private/ignored";\n'
           '// import "./commented";\nconst text = "not an import";\n'
           'const dynamic = import("./computed");\n'
           + "".join(f'import "./dep{i}";\n' for i in range(70)))
    files = {"src/web.js": src}
    item = forensics.manifest(files, files, {}, tmp_path)["files"][0]
    assert len(item["imports"]) == 64 and item["omitted_imports"] == 6
    assert item["imports"][0] == {"line": 6, "module": "./dep0"}
    assert not any(x in json.dumps(item) for x in ("commented", "example.invalid", "private", "computed"))


def test_python_inventory_marks_method_class_and_text_fallback(tmp_path):
    source = "class Conta:\n    def calcular(self):\n        return 1\n"
    files = {"a.py": source, "b.vbs": "Dim n\n"}
    output = forensics.manifest(files, files, {"a.py": ast.parse(source)}, tmp_path)
    assert [(s["kind"], s["name"]) for s in output["files"][0]["spans"]] == [
        ("class", "Conta"), ("method", "calcular")]
    assert output["structure"]["text_files"] == output["structure"]["parsed_files"] == 1
    assert output["files"][1]["imports"] == []


@pytest.mark.parametrize("module", ["//example.test/item", "https://host.invalid", "/absolute", "D:/absolute",
                                     "name?token=example", "a b", "bad\u202ename", "x" * 161])
def test_untrusted_paths_are_not_persisted_as_modules(module):
    result = forensics._decoded_spans([["import", module, 1, 1]], "import " + module)
    assert not result.get("imports")
