"""Outlines of synthetic declarations from the optional language pack."""
from __future__ import annotations

import pytest

from anaconda_harness._syntax import additional, outline as outline_module


def outline(suffix, source):
    pytest.importorskip("tree_sitter")
    pytest.importorskip("tree_sitter_language_pack")
    return outline_module.outline(suffix, source.encode("utf-8"))


@pytest.mark.parametrize(
    ("suffix", "source", "expected"),
    [
        (
            ".dart",
            "int twice(int x) {\n"
            "  return x * 2;\n"
            "}\n"
            "class Box {\n"
            "  int value() {\n"
            "    return 1;\n"
            "  }\n"
            "}\n",
            [("function", "twice", 1, 3), ("method", "value", 5, 7)],
        ),
        (
            ".r",
            "add <- function(x) {\n"
            "  x + 1\n"
            "}\n"
            "square = function(x) x * x\n"
            "value <- 1\n",
            [("function", "add", 1, 3), ("function", "square", 4, 4)],
        ),
        (
            ".pl",
            "sub greet {\n"
            "    return 1;\n"
            "}\n"
            "my $value = 2;\n",
            [("function", "greet", 1, 3)],
        ),
        (
            ".hs",
            "double x =\n"
            "  x + x\n"
            "value = 1\n",
            [("function", "double", 1, 2)],
        ),
        (
            ".ex",
            "defmodule Example do\n"
            "  def add(x, y) do\n"
            "    x + y\n"
            "  end\n"
            "  defp zero, do: 0\n"
            "end\n",
            [("function", "add", 2, 4), ("function", "zero", 5, 5)],
        ),
        (
            ".erl",
            "-module(example).\n"
            "double(0) -> 0;\n"
            "double(X) ->\n"
            "    X * 2.\n",
            [("function", "double", 2, 4)],
        ),
        (
            ".sol",
            "contract Box {\n"
            "    function value() public pure returns (uint) {\n"
            "        return 1;\n"
            "    }\n"
            "}\n",
            [("function", "value", 2, 4)],
        ),
        (
            ".jl",
            "function add(x)\n"
            "    x + 1\n"
            "end\n"
            "square(x) = x * x\n"
            "value = 1\n",
            [("function", "add", 1, 3), ("function", "square", 4, 4)],
        ),
        (
            ".nim",
            "proc add(x: int): int =\n"
            "  x + 1\n"
            "let value = 1\n",
            [("function", "add", 1, 2)],
        ),
        (
            ".ml",
            "let add x =\n"
            "  x + 1\n"
            "let square = fun x ->\n"
            "  x * x\n"
            "let value = 1\n",
            [("function", "add", 1, 2), ("function", "square", 3, 4)],
        ),
        (
            ".clj",
            "(defn double [x]\n"
            "  (+ x x))\n"
            "(defn- zero [] 0)\n"
            "(def value 1)\n",
            [("function", "double", 1, 2), ("function", "zero", 3, 3)],
        ),
        (
            ".fsx",
            "let add x =\n"
            "    x + 1\n"
            "let value = 1\n",
            [("function", "add", 1, 2)],
        ),
        (
            ".gd",
            "func greet(name):\n"
            "    return name\n"
            "var value = 1\n",
            [("function", "greet", 1, 2)],
        ),
        (
            ".fish",
            "function greet\n"
            "    echo hello\n"
            "end\n"
            "set value 1\n",
            [("function", "greet", 1, 3)],
        ),
        (
            ".tcl",
            "proc greet {name} {\n"
            "    return $name\n"
            "}\n"
            "set value 1\n",
            [("function", "greet", 1, 3)],
        ),
        (
            ".gleam",
            "pub fn double(x: Int) -> Int {\n"
            "  x * 2\n"
            "}\n"
            "const value = 1\n",
            [("function", "double", 1, 3)],
        ),
    ],
)
def test_named_function_declarations(suffix, source, expected):
    assert outline(suffix, source) == expected


def test_dart_abstract_methods_ignore_fields_and_keep_complete_boundaries():
    source = (
        "abstract class Contract {\n"
        "  int field = 0;\n"
        "  int compute(int value);\n"
        "  String describe(\n"
        "    String prefix,\n"
        "  );\n"
        "  int Function(int) callback = (x) => x;\n"
        "}\n"
        "int outside() => 1;\n"
    )
    assert outline(".dart", source) == [
        ("method", "compute", 3, 3),
        ("method", "describe", 4, 6),
        ("function", "outside", 9, 9),
    ]


def test_dart_abstract_method_candidate_starts_at_declaration():
    pytest.importorskip("tree_sitter")
    pytest.importorskip("tree_sitter_language_pack")
    source = b"abstract class Contract {\n  int compute(int n);\n}\n"
    root, _ = outline_module._parse(".dart", source)
    body = root.named_children[0].child_by_field_name("body")
    declaration = next(node for node in body.named_children if node.type == "declaration")
    result = additional.candidate(declaration, ".dart")
    assert result == ("method", "compute", declaration, declaration.next_sibling)
    assert result[-1].type == ";"


def test_dart_getters_and_setters_are_methods_without_duplicate_signatures():
    source = (
        "class Box {\n"
        "  int _value = 0;\n"
        "  int get value {\n"
        "    return _value;\n"
        "  }\n"
        "  set value(int next) {\n"
        "    _value = next;\n"
        "  }\n"
        "  int get doubled => _value * 2;\n"
        "  void reset() {}\n"
        "}\n"
        "int outside() => 1;\n"
    )
    assert outline(".dart", source) == [
        ("method", "value", 3, 5),
        ("method", "value", 6, 8),
        ("method", "doubled", 9, 9),
        ("method", "reset", 10, 10),
        ("function", "outside", 12, 12),
    ]


def test_dart_abstract_methods_on_shared_lines_are_not_exposed():
    source = (
        "abstract class Contract {\n"
        "  int hidden(); int field = 0;\n"
        "  int visible();\n"
        "}\n"
    )
    assert outline(".dart", source) == [("method", "visible", 3, 3)]


def test_r_requires_an_identifier_assigned_a_function():
    source = (
        "value <- 1\n"
        "object$field <- function(x) x\n"
        "function(x) x -> reversed\n"
        "valid <- function(x) x\n"
    )
    assert outline(".r", source) == [("function", "valid", 4, 4)]


def test_clojure_quoted_definitions_are_not_declarations():
    source = (
        "'\n"
        "(defn quoted [] 1)\n"
        "(quote\n"
        "  (defn also-quoted [] 2))\n"
        "(defn visible [] 3)\n"
    )
    assert outline(".clj", source) == [("function", "visible", 5, 5)]


def test_julia_assignment_needs_a_call_on_the_left():
    source = "value = 1\nadd(x) = x + 1\n"
    assert outline(".jl", source) == [("function", "add", 2, 2)]


def test_ocaml_values_are_not_function_declarations():
    source = "let value = 1\nlet add x = x + 1\n"
    assert outline(".ml", source) == [("function", "add", 2, 2)]


def test_function_on_a_shared_line_is_not_exposed():
    source = "value <- 1; hidden <- function(x) x\nvisible <- function(x) x\n"
    assert outline(".r", source) == [("function", "visible", 2, 2)]


def test_multibyte_name_is_decoded_from_the_identifier():
    source = "café <- function(x) x\n"
    assert outline(".r", source) == [("function", "café", 1, 1)]
