"""Non-trivial constructs used by Java, Rust and web projects."""
import pytest

from anaconda_harness import forensics, retrieval, snapshot
from anaconda_harness._syntax.outline import outline
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.slicing import _source_slice


def test_java_compact_constructor_and_annotated_method(tmp_path):
    pytest.importorskip("tree_sitter_java")
    path = "src/Catalog.java"
    source = ("package demo;\nimport java.util.List;\npublic record Catalog<T>(List<T> items) {\n"
              "    public Catalog {\n        items = List.copyOf(items);\n    }\n"
              "    @Deprecated\n    public T first() { return items.get(0); }\n}\n")
    repo = tmp_path / "repo"
    fixture_repository(repo, {path: source}, "Record")
    index = snapshot.inventory(repo, "src")
    hits = retrieval.search_index(index, "defs:Catalog")["results"]
    assert [(r["declaration_kinds"], r["start_line"]) for r in hits] == [(["record"], 3), (["method"], 4)]
    first, = retrieval.search_index(index, "defs:first")["results"]
    assert first["start_line"] == 8 and "first()" in first["snippet"]
    info = forensics.outlines({path: source}, repo)[path]
    assert info["spans"][-1] == {"kind": "method", "name": "first", "line": 7, "name_line": 8, "end_line": 8,
                                 "owner": "Catalog", "owner_line": 3}


def test_rust_attributes_belong_to_slice_and_lookup_points_to_identifier(tmp_path):
    pytest.importorskip("tree_sitter_rust")
    source = ("\ufeff#[derive(Clone)]\r\npub struct Catalog<T>(Vec<T>);\r\nimpl<T> Catalog<T> {\r\n"
              "    #[inline]\r\n    #[must_use]\r\n    pub fn first(&self) -> Option<&T> {\r\n"
              "        self.0.first()\r\n    }\r\n}\r\n")
    path, repo = "src/lib.rs", tmp_path / "repo"
    fixture_repository(repo, {path: source}, "Attributes")
    result = _source_slice(source, 7, path, repo)
    assert [r["line"] for r in result["lines"]] == [4, 5, 6, 7, 8]
    index = snapshot.inventory(repo, "src")
    for name, line in (("Catalog", 2), ("first", 6)):
        hit, = retrieval.search_index(index, "defs:" + name)["results"]
        assert hit["start_line"] == line and name in hit["snippet"]


@pytest.mark.parametrize("suffix,grammar", [("js", "javascript"), ("tsx", "typescript")])
def test_concurrent_bindings_are_locatable_without_claiming_an_isolated_body(tmp_path, suffix, grammar):
    pytest.importorskip("tree_sitter_" + grammar)
    path = "src/app." + suffix
    source = ("export const one = () => 1, two = () => 2;\n"
              "let value = 3, three = function() { return value; };\n"
              "const /* note */ only = () => 4;\n")
    info = forensics.outlines({path: source}, tmp_path)[path]
    assert [(r["name"], r["line"], r.get("isolated", True)) for r in info["spans"]] == [
        ("one", 1, False), ("two", 1, False), ("three", 2, False), ("only", 3, True)]
    assert _source_slice(source, 1, path, tmp_path)["mode"] == "text"
    assert outline("." + suffix, source.encode()) == [("function", "only", 3, 3)]


def test_private_typescript_method_is_distinct_from_public_name(tmp_path):
    pytest.importorskip("tree_sitter_typescript")
    source = ("export class Store {\n    #refresh() { return 1; }\n    refresh() { return this.#refresh(); }\n"
              "    #load = () => 1;\n}\n")
    repo = tmp_path / "repo"
    fixture_repository(repo, {"src/store.ts": source}, "Private methods")
    index = snapshot.inventory(repo, "src")
    for name, line in (("#refresh", 2), ("refresh", 3), ("#load", 4)):
        hit, = retrieval.search_index(index, "defs:" + name)["results"]
        assert hit["start_line"] == line and hit["declaration_kinds"] == ["method"]


def test_php_group_imports_record_literal_common_namespace_without_bare_leaf_names(tmp_path):
    pytest.importorskip("tree_sitter_php")
    source = ("<?php\nnamespace Demo;\nuse App\\Core\\Item;\n"
              "use App\\Store\\{Client, Repository as Repo};\nuse function App\\Helpers\\{one, two};\n")
    info = forensics.outlines({"src/page.php": source}, tmp_path)["src/page.php"]
    assert info["imports"] == [{"line": 3, "module": "App\\Core\\Item"},
                               {"line": 4, "module": "App\\Store"},
                               {"line": 5, "module": "App\\Helpers"}]


def test_objective_c_headers_keep_ambiguous_labels_and_match_implementation(tmp_path):
    pytest.importorskip("tree_sitter_language_pack.bindings.objc")
    pytest.importorskip("tree_sitter_cpp")
    pytest.importorskip("tree_sitter_language_pack.bindings.matlab")
    repo = tmp_path / "repo"
    files = {
        "src/Store.h": '#import "Item.h"\n@protocol Listing\n- (void)load;\n@end\n'
                       '@interface Store : NSObject\n- (void)load;\n@end\n',
        "src/Store.m": '#import "Store.h"\n@implementation Store\n- (void)load {}\n@end\n',
        "src/count.m": 'function x = count(n)\nx = n;\nend\n',
        "src/Counter.h": "struct Counter { int total(); };\n",
    }
    fixture_repository(repo, files, "Mixed headers")
    entries = {item["path"]: item for item in forensics.manifest(files, files, {}, repo)["files"]}
    header = entries["src/Store.h"]
    assert header["language"] == "C / C++ / Objective-C header"
    assert [(r["kind"], r["name"]) for r in header["spans"]] == [
        ("interface", "Listing"), ("method", "load"), ("interface", "Store"), ("method", "load")]
    assert header["imports"] == [{"line": 1, "module": "Item.h"}]
    assert entries["src/Store.m"]["spans"][0]["name"] == "Store"
    assert entries["src/count.m"]["spans"][0]["name"] == "count"
    assert entries["src/Counter.h"]["spans"][0]["name"] == "Counter"
    index = snapshot.inventory(repo, "src")
    result = retrieval.search_index(index, "imports:Store.h@src/Store.m")
    assert [hit["start_line"] for hit in result["results"]] == [1]
    result = retrieval.search_index(index, "imports:Store.h")
    assert result["coverage"]["import_files_unavailable"] == 1  # MATLAB


def test_kotlin_short_body_keeps_the_unmodified_line_map_and_refuses_broken_sources(tmp_path):
    pytest.importorskip("tree_sitter_kotlin")
    source = ("package demo\nimport kotlin.collections.List\n"
              "data class Catalog<out T>(val items: List<T>) {\n    fun first(): T? = items.firstOrNull()\n}\n"
              "fun <T> List<T>.head(): T? = firstOrNull()\nobject Versions { fun current(): String = \"1\" }\n"
              "class Stats { fun count() = 0}\n")
    files = {"src/Main.kt": source, "src/Broken.kt": "class X { fun broken( { }\n"}
    info = forensics.outlines(files, tmp_path)
    assert info["src/Broken.kt"]["reason"] == "parse_error"
    assert [(r["name"], r["line"]) for r in info["src/Main.kt"]["spans"]] == [
        ("Catalog", 3), ("first", 4), ("head", 6), ("Versions", 7), ("current", 7), ("Stats", 8), ("count", 8)]


def test_kotlin_nested_class_keeps_existing_terminators_and_original_bytes(tmp_path):
    from hashlib import sha256

    pytest.importorskip("tree_sitter_kotlin")
    source = ("class Screen {\r\n    fun render() {}\r\n    fun outer() { fun local() {} }\r\n"
              "    class Inner { fun nested() {} }\r\n}\r\n"
              "object Registry { fun label() = \"}\"; /* ok */ }\r\n"
              "class Empty {}\r\nclass Count { fun value() = 42 }\r\n")
    files = {"src/Screen.kt": source}
    entry, = forensics.manifest(files, files, {}, tmp_path)["files"]
    assert entry["sha256"] == sha256(source.encode()).hexdigest()
    assert [(s["name"], s["line"]) for s in entry["spans"]] == [
        ("Screen", 1), ("render", 2), ("outer", 3), ("local", 3), ("Inner", 4), ("nested", 4),
        ("Registry", 6), ("label", 6), ("Empty", 7), ("Count", 8), ("value", 8)]


@pytest.mark.parametrize("row", [
    ["method", "read", 1, 2, {"name_line": True}],
    ["method", "read", 1, 2, {"name_line": 3}],
    ["method", "read", 1, 2, {"name_line": 1}],
    ["method", "read", 1, 2, {"name_line": 2, "isolated": 0}],
])
def test_worker_cannot_assign_an_unverified_identifier_line(row):
    assert forensics._decoded_spans([row], "@Mark\nvoid read() {}\n")["mode"] == "text"


def test_cr_only_header_uses_objective_c_after_leading_comments(tmp_path):
    pytest.importorskip("tree_sitter_language_pack.bindings.objc")
    source = "\ufeff// Header\r@interface Library : NSObject\r- (int)count;\r@end\r"
    info = forensics.outlines({"src/Library.h": source}, tmp_path)["src/Library.h"]
    assert [(s["kind"], s["name"], s["line"]) for s in info["spans"]] == [
        ("interface", "Library", 2), ("method", "count", 3)]


def test_static_import_aliases_are_separate_from_runtime_calls(tmp_path):
    pytest.importorskip("tree_sitter_typescript")
    pytest.importorskip("tree_sitter_rust")
    files = {"app.ts": "import Ui = require('widgets');\nconst value = require('other');\n",
             "lib.rs": "extern crate serde as data;\n// extern crate example;\nuse data::Item;\n"}
    info = forensics.outlines(files, tmp_path)
    assert info["app.ts"]["imports"] == [{"line": 1, "module": "widgets"}]
    assert info["lib.rs"]["imports"] == [{"line": 1, "module": "serde"}, {"line": 3, "module": "data::Item"}]


@pytest.mark.parametrize("suffix,grammar", [("js", "javascript"), ("tsx", "typescript")])
def test_function_values_inside_transparent_expressions(tmp_path, suffix, grammar):
    pytest.importorskip("tree_sitter_" + grammar)
    source = ("export const one = (/* local */ () => 1);\n"
              "class Store { two = (function () { return 2; }); }\n"
              "exports.three = (() => 3);\n"
              "const wrapped = factory(() => 4);\nconst invoked = (() => 5)();\n"
              "const multiple = (1, () => 6);\n")
    expected = [("one", 1), ("two", 2), ("three", 3)]
    if suffix == "tsx":
        source += ("export const measure = ((x: number) => x + 1) satisfies Calc;\n"
                   "const draw = (() => <i />) as Component;\nconst value = other as Calc;\n")
        expected += [("measure", 7), ("draw", 8)]
    path = "app." + suffix
    info = forensics.outlines({path: source}, tmp_path)[path]
    assert [(s["name"], s["line"]) for s in info["spans"] if s["kind"] != "class"] == expected
    assert next(s for s in info["spans"] if s["name"] == "two")["owner"] == "Store"


def test_commonjs_named_defaults_and_named_class_expressions(tmp_path):
    pytest.importorskip("tree_sitter_javascript")
    files = {"src/api.cjs": ("module.exports =\n  function getPrice(item) { return item.price; };\n"
                             "module.exports.Store = class Store {\n  total() { return 5; }\n};\n"
                             "exports.filter = (items) => items.filter(Boolean);\n"),
             "src/list.js": "module.exports = (function* list() { yield 1; });\n",
             "src/ignore.js": ("other.exports = function unrelated() {};\n"
                               "module.exports = function() {};\nmodule.exports = make(() => 1);\n")}
    repo = tmp_path / "repo"
    fixture_repository(repo, files, "Static CommonJS")
    result = forensics.outlines(files, repo)
    assert [(s["kind"], s["name"]) for s in result["src/api.cjs"]["spans"]] == [
        ("function", "getPrice"), ("class", "Store"), ("method", "total"), ("function", "filter")]
    assert result["src/list.js"]["spans"][0]["name"] == "list"
    assert result["src/ignore.js"]["spans"] == []
    report = retrieval.search_index(snapshot.inventory(repo, "src"), "defs:getPrice")
    hit, = report["results"]
    assert hit["path"] == "src/api.cjs" and hit["start_line"] == 2


@pytest.mark.parametrize("path,grammar,source,expected", [
    ("Info.java", "java", "public @interface Info {\n  String value();\n  boolean required() default false;\n}\n",
     [("interface", "Info", None), ("method", "value", "Info"), ("method", "required", "Info")]),
    ("Item.groovy", "groovy", "class Item {\n  int total(int n) { return n + 1; }\n}\n",
     [("class", "Item", None), ("method", "total", "Item")]),
    ("Item.hx", "language_pack.bindings.haxe", "class Item {\n  public function total(n:Int):Int { return n; }\n}\n",
     [("class", "Item", None), ("method", "total", "Item")]),
    ("Item.vb", "vb_dotnet", "Module Helpers\n    Public Function Total() As Integer\n        Return 1\n"
                             "    End Function\nEnd Module\nPublic Class Item\n    Public Sub Print()\n"
                             "        Console.WriteLine(0)\n    End Sub\nEnd Class\n",
     [("module", "Helpers", None), ("method", "Total", "Helpers"),
      ("class", "Item", None), ("method", "Print", "Item")]),
    ("Item.cu", "language_pack.bindings.cuda", "struct Item { int total() { return 1; } };\n__global__ void process() {}\n",
     [("struct", "Item", None), ("method", "total", "Item"), ("function", "process", None)]),
    ("Props.dart", "language_pack.bindings.dart", "abstract class Item {\n  String get value;\n  set value(String v);\n}\n",
     [("class", "Item", None), ("method", "value", "Item"), ("method", "value", "Item")]),
    ("Items.scala", "scala", "trait Reader {\n  def count: Int\n}\nclass Store extends Reader {\n"
                              "  override def count: Int = 1\n}\n",
     [("trait", "Reader", None), ("method", "count", "Reader"),
      ("class", "Store", None), ("method", "count", "Store")]),
    ("Items.kt", "kotlin", "fun interface Reader { fun count(): Int }\n"
                           "enum class Status { READY, WAIT; fun label() = 1; }\n"
                           "class Store { companion object Named { fun empty() = 1 } }\n",
     [("interface", "Reader", None), ("method", "count", "Reader"), ("enum", "Status", None),
      ("method", "label", "Status"), ("class", "Store", None), ("type", "Named", None),
      ("method", "empty", "Named")]),
    ("Items.swift", "swift", "protocol Reader {\n    func count() -> Int\n}\n"
                             "struct Store: Reader {\n    func count() -> Int { return 1 }\n}\n"
                             "enum Status { case ready\n    func label() -> String { return \"ready\" }\n}\n"
                             "extension Store {\n    func empty() -> Bool { return false }\n}\n",
     [("interface", "Reader", None), ("method", "count", "Reader"), ("struct", "Store", None),
      ("method", "count", "Store"), ("enum", "Status", None), ("method", "label", "Status"),
      ("method", "empty", "Store")]),
    ("Items.dart", "language_pack.bindings.dart", "abstract class Reader {\n  int count();\n}\n"
                                                 "class Store extends Reader {\n  int count() => 1;\n"
                                                 "  String get title => 'Store';\n}\n",
     [("class", "Reader", None), ("method", "count", "Reader"), ("class", "Store", None),
      ("method", "count", "Store"), ("method", "title", "Store")]),
])
def test_contracts_and_implementations_keep_distinct_owners(tmp_path, path, grammar, source, expected):
    pytest.importorskip("tree_sitter_" + grammar)
    info = forensics.outlines({path: source}, tmp_path)[path]
    assert [(s["kind"], s["name"], s.get("owner")) for s in info["spans"]] == expected
    assert all(s["owner"] in source.splitlines()[s["owner_line"] - 1] for s in info["spans"] if s.get("owner"))
