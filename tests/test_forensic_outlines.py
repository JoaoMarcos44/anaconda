"""Boundary between committed text and the isolated syntax process."""
import io
import json
import shutil

import pytest

from anaconda_harness import forensics
from anaconda_harness.conversation import GitScope
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.slicing import committed_slice


def test_python_outlines_without_precomputed_tree_respect_method_ownership_and_parse_errors(monkeypatch, tmp_path):
    monkeypatch.setattr(forensics, "_parser_path", lambda *_: pytest.fail("native parser"))
    files = {"src/app.py": "class Account:\n    def total(self): return 1\n", "src/broken.py": "def invalid(\n"}
    output = forensics.outlines(files, tmp_path)
    assert output["src/app.py"]["mode"] == "python_ast"
    assert output["src/app.py"]["spans"][1]["owner"] == "Account"
    assert output["src/broken.py"] == {"mode": "text", "reason": "parse_error", "spans": []}


def test_no_parser_no_execution_and_honest_mode(monkeypatch, tmp_path):
    monkeypatch.setattr(forensics, "_parser_path", lambda *_: None)
    monkeypatch.setattr(forensics, "capture", lambda *a, **kw: pytest.fail("unavailable parser was started"))
    source = "fn valor() { }\n"
    result = forensics.outlines({"a.rs": source, "b.vbs": source}, tmp_path)
    assert result["a.rs"] == {"mode": "text", "reason": "parser_unavailable", "spans": []}
    assert result["b.vbs"] == {"mode": "text", "reason": "text_only", "spans": []}


@pytest.mark.parametrize("bad", [[], [None], [[["function", "x", True, 1]]], [[["function", "x", 1, 5]]],
                                 [[["bogus", "x", 1, 1]]], [[["method", "bad\nname", 1, 1]]]])
def test_parser_errors_cannot_publish_unverified_ranges(monkeypatch, tmp_path, bad):
    monkeypatch.setattr(forensics, "_parser_path", lambda *_: str(tmp_path))
    monkeypatch.setattr(forensics, "capture", lambda argv, cwd, data, read, *a, **kw: read(io.BytesIO(json.dumps(bad).encode())))
    info = forensics.outlines({"a.rs": "fn x() {}\n"}, tmp_path)["a.rs"]
    assert info["mode"] == "text" and not info["spans"] and info["reason"] == "parse_error"


@pytest.mark.skipif(not shutil.which("java"), reason="JDK required")
def test_java_methods_located_without_compiling_the_project(tmp_path, monkeypatch):
    monkeypatch.setattr(forensics, "_parser_path", lambda *_: None)
    source = "class Conta {\n  int valor() {\n    return 7;\n  }\n}\n"
    info = forensics.outlines({"Conta.java": source}, tmp_path)["Conta.java"]
    assert info["mode"] == "java_methods"
    assert info["spans"] == [{"kind": "method", "line": 2, "end_line": 4}]


def test_native_batch_isolated_and_inner_rust_function_selected(tmp_path):
    pytest.importorskip("tree_sitter_rust")
    path = "src/item.rs"
    source = "\ufeffpub fn fora() {\r\n    fn dobro(n: u8) -> u8 {\r\n        n * 2\r\n    }\r\n}\r\n"
    repo = tmp_path / "repo"
    fixture_repository(repo, {path: source, "tree_sitter.py": "raise AssertionError('workspace import')\n"}, "Outline")
    info = forensics.outlines({path: source, "other.rs": "fn invalid( {"}, repo)
    assert info[path]["mode"] == "tree_sitter"
    assert info[path]["spans"][1] == {"kind": "function", "name": "dobro", "line": 2, "end_line": 4}
    assert info["other.rs"]["reason"] == "parse_error"
    revision = GitScope(repo, path, tmp_path / "profile").revision()
    sliced = committed_slice(revision, 3)
    assert [row["line"] for row in sliced["lines"]] == [2, 3, 4]
    assert sliced["mode"] == "tree_sitter"
    assert "function_without_dependency_analysis" in sliced["graph"]["approximations"]
