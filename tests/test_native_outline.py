"""Structural outlines over synthetic source; no source is ever executed."""
from __future__ import annotations

import builtins
import importlib

import pytest

from anaconda_harness._syntax import outline as outline_module


GRAMMARS = {
    ".rs": "tree_sitter_rust",
    ".go": "tree_sitter_go",
    ".ts": "tree_sitter_typescript",
    ".tsx": "tree_sitter_typescript",
    ".js": "tree_sitter_javascript",
    ".c": "tree_sitter_c",
    ".cpp": "tree_sitter_cpp",
    ".cs": "tree_sitter_c_sharp",
}


def outline(suffix, source):
    pytest.importorskip("tree_sitter")
    pytest.importorskip(GRAMMARS[suffix])
    return outline_module.outline(suffix, source.encode("utf-8"))


def test_import_is_lazy_and_unsupported_suffix_needs_no_parser(monkeypatch):
    real_import = builtins.__import__
    real_import_module = importlib.import_module

    def guarded_import(name, *args, **kwargs):
        if name.startswith("tree_sitter"):
            pytest.fail("a parser was imported while loading the outline module")
        return real_import(name, *args, **kwargs)

    def guarded_import_module(name, *args, **kwargs):
        if name.startswith("tree_sitter"):
            pytest.fail("a parser was imported while loading the outline module")
        return real_import_module(name, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(builtins, "__import__", guarded_import)
        patch.setattr(importlib, "import_module", guarded_import_module)
        importlib.reload(outline_module)
        assert outline_module.outline(".txt", b"some text") is None


def test_missing_parser_and_invalid_utf8_fail_closed(monkeypatch):
    real_import = importlib.import_module

    def unavailable(name, *args, **kwargs):
        if name == "tree_sitter_go":
            raise ModuleNotFoundError(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(importlib, "import_module", unavailable)
    assert outline_module.outline(".go", b"package p\n") is None
    assert outline_module.outline(".go", b"\xff") is None


def test_rust_functions_methods_declarations_and_nesting():
    source = (
        "pub fn first() {\n"
        "    fn inner() {}\n"
        "}\n"
        "impl Sample {\n"
        "    pub fn work(&self) {\n"
        "        fn nested() {}\n"
        "    }\n"
        "    fn create() -> Self { Self }\n"
        "}\n"
        "trait Action {\n"
        "    fn required(&self);\n"
        "}\n"
    )
    assert outline(".rs", source) == [
        ("function", "first", 1, 3),
        ("function", "inner", 2, 2),
        ("method", "work", 5, 7),
        ("function", "nested", 6, 6),
        ("method", "create", 8, 8),
        ("method", "required", 11, 11),
    ]


def test_go_functions_receivers_and_interface_declarations():
    source = (
        "package p\n"
        "func free() {\n"
        "}\n"
        "type Thing struct{}\n"
        "func (t Thing) Run() {\n"
        "}\n"
        "type Runner interface {\n"
        "    Run()\n"
        "}\n"
    )
    assert outline(".go", source) == [
        ("function", "free", 2, 3),
        ("method", "Run", 5, 6),
        ("method", "Run", 8, 8),
    ]


def test_typescript_declarations_methods_exports_and_arrow_functions():
    source = (
        "export function outer(): void {\n"
        "    function inside() {}\n"
        "}\n"
        "interface Contract {\n"
        "    run(): void;\n"
        "}\n"
        "class Box {\n"
        "    run() {\n"
        "    }\n"
        "}\n"
        "export const build = (x: number) => {\n"
        "    return x;\n"
        "};\n"
    )
    assert outline(".ts", source) == [
        ("function", "outer", 1, 3),
        ("function", "inside", 2, 2),
        ("method", "run", 5, 5),
        ("method", "run", 8, 9),
        ("function", "build", 11, 13),
    ]


def test_tsx_uses_its_own_grammar():
    assert outline(".tsx", "export function Badge() {\n  return <span>ok</span>;\n}\n") == [
        ("function", "Badge", 1, 3),
    ]


def test_javascript_named_function_generator_method_and_assignment():
    source = (
        "function outer() {\n"
        "    function* values() { yield 1; }\n"
        "}\n"
        "class Box {\n"
        "    get() { return 1; }\n"
        "}\n"
        "const make = function () {\n"
        "    return 1;\n"
        "};\n"
    )
    assert outline(".js", source) == [
        ("function", "outer", 1, 3),
        ("function", "values", 2, 2),
        ("method", "get", 5, 5),
        ("function", "make", 7, 9),
    ]


def test_c_prototypes_definitions_and_function_pointer_are_distinct():
    source = (
        "int helper(int);\n"
        "int (*callback)(int);\n"
        "int helper(int x) {\n"
        "    return x;\n"
        "}\n"
    )
    assert outline(".c", source) == [
        ("function", "helper", 1, 1),
        ("function", "helper", 3, 5),
    ]


def test_cpp_member_declarations_and_definitions():
    source = (
        "class Box {\n"
        "public:\n"
        "    int declared() const;\n"
        "    int value() { return 1; }\n"
        "};\n"
        "int free_fn() {\n"
        "    return 3;\n"
        "}\n"
    )
    assert outline(".cpp", source) == [
        ("method", "declared", 3, 3),
        ("method", "value", 4, 4),
        ("function", "free_fn", 6, 8),
    ]


def test_cpp_qualified_definitions_use_the_final_identifier():
    source = (
        "int area::compute() {\n"
        "    return 1;\n"
        "}\n"
        "int Box::value() {\n"
        "    return 2;\n"
        "}\n"
    )
    assert outline(".cpp", source) == [
        ("function", "compute", 1, 3),
        ("function", "value", 4, 6),
    ]


def test_c_sharp_members_declarations_and_local_functions():
    source = (
        "interface Action {\n"
        "    void Invoke();\n"
        "}\n"
        "class Sample {\n"
        "    public Sample() {}\n"
        "    public void Run() {\n"
        "        void Local() {\n"
        "        }\n"
        "    }\n"
        "}\n"
    )
    assert outline(".cs", source) == [
        ("method", "Invoke", 2, 2),
        ("method", "Sample", 5, 5),
        ("method", "Run", 6, 9),
        ("function", "Local", 7, 8),
    ]


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"])
def test_physical_lines_are_preserved_across_newline_styles(newline):
    source = newline.join(["function one() {", "  return 1;", "}", "function two() {}", ""])
    assert outline(".js", source) == [("function", "one", 1, 3), ("function", "two", 4, 4)]


def test_siblings_on_boundary_lines_are_not_included():
    source = (
        "const x = 1; function hidden() {}\n"
        "function also_hidden() {} const y = 2;\n"
        "function a() {} function b() {}\n"
        "function parent() { function child() {}\n"
        "  function visible() {}\n"
        "}\n"
        "function end_sibling() {\n"
        "} const z = 3;\n"
        "function safe() {}\n"
    )
    assert outline(".js", source) == [
        ("function", "parent", 4, 6),
        ("function", "visible", 5, 5),
        ("function", "safe", 9, 9),
    ]


def test_multi_declarator_does_not_attribute_other_code_to_function():
    assert outline(".js", "const one = () => 1, two = () => 2;\n") == []
    assert outline(".c", "int one(void), two(void);\n") == []


def test_typescript_signature_terminators_do_not_hide_siblings():
    source = "interface I {\n  a(): void; b(): void;\n  c(): void;\n}\n"
    assert outline(".ts", source) == [("method", "c", 3, 3)]


@pytest.mark.parametrize(
    ("suffix", "empty", "broken"),
    [
        (".rs", "struct Box;\n", "fn broken( {\n"),
        (".go", "package p\ntype Box struct{}\n", "package p\nfunc broken( {\n"),
        (".ts", "type Box = number;\n", "function broken( {\n"),
        (".tsx", "const x = <span />;\n", "function broken( {\n"),
        (".js", "const x = 'function fake() {}';\n", "function broken( {\n"),
        (".c", "struct Box { int x; };\n", "int broken( {\n"),
        (".cpp", "class Box {};\n", "int broken( {\n"),
        (".cs", "class Box {}\n", "class Box { void broken( {\n"),
    ],
)
def test_empty_and_invalid_trees_fail_closed(suffix, empty, broken):
    assert outline(suffix, empty) == []
    assert outline(suffix, broken) is None
