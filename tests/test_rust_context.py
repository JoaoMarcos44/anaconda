"""Exercise Rust excerpt selection on Git blobs without running the target."""

import pytest

from anaconda_harness import conversation, typescript_context
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.policy import ScopePolicy


@pytest.mark.parametrize("reference", [
    "writer.copy()", "writer . copy()", "private::copy()", "private :: r#copy()",
    "copy() e writer.copy()", "método `copy`", "writer.`copy()`", "private::`copy()`",
])
def test_rust_reference_does_not_select_a_free_function_for_qualified_calls(reference):
    assert conversation._question_target(f"Confira {reference} em `src/copy.rs`.") == (("src/copy.rs",), ())


@pytest.mark.parametrize("reference", [
    "writer./* receiver */copy()",
    "private:: /* outer /* nested */ tail */copy()",
    "writer./* outer /* nested */* tail */copy()",
    "private:: /* first */ `/* second */r#copy()`",
])
def test_rust_block_comments_do_not_hide_a_qualifier(reference):
    assert conversation._question_target(f"Confira {reference} em `src/copy.rs`.") == (("src/copy.rs",), ())


@pytest.mark.parametrize("question", [
    "Arquivo src/copy.rs. /* note */ copy() retorna um inteiro?",
    "Confira /* outer /* nested */ tail */ copy() em `src/copy.rs`.",
])
def test_rust_block_comments_preserve_free_function_references(question):
    assert conversation._question_target(question) == (("src/copy.rs",), ("copy",))


@pytest.mark.parametrize("reference", [
    "writer. // receiver\ncopy()",
    "private:: // module\r\ncopy()",
    "writer.\f// receiver\ncopy()",
    "private::\f// module\r\ncopy()",
    "writer./* first */ // second\n// third\ncopy()",
    "private:: // module\n/* before name */r#copy()",
])
def test_rust_line_comments_do_not_hide_a_qualifier(reference):
    assert conversation._question_target(f"Confira {reference} em `src/copy.rs`.") == (("src/copy.rs",), ())


def test_rust_line_break_after_a_cited_path_preserves_a_free_call():
    question = "Arquivo src/copy.rs.\ncopy() retorna um inteiro?"
    assert conversation._question_target(question) == (("src/copy.rs",), ("copy",))


def test_rust_excerpt_preserves_attributes_and_requires_explicit_file(tmp_path):
    pytest.importorskip("tree_sitter_rust")
    repo, path = tmp_path / "repo", "src/copy.rs"
    source = (
        "// Documentation outside the excerpt.\n"
        "#[inline]\n"
        "// Intervening comment.\n"
        "#[allow(dead_code)] pub fn copy<T>(value: T) -> T {\n"
        "    value\n"
        "}\n"
        + "// omitted\n" * 300
    )
    commit = fixture_repository(repo, {path: source}, "Rust excerpt")
    revision = conversation.Revision(repo, repo, commit, path, tmp_path / "profile", ScopePolicy())
    explicit = conversation._question_target(f"Confira {path}. copy() preserva o valor?")
    context = conversation._build_context(revision, 1024, explicit)
    # C4 omits the target's standalone closing brace on line 6.
    assert context.lines == (2, 3, 4, 5)
    assert f"@@ {path} (alvo)" in context.text and "#[inline]" in context.text and "// omitted" not in context.text
    with pytest.raises(ValueError, match="excede o orçamento"):
        conversation._build_context(revision, 1024, conversation._question_target("Confira copy()."))


@pytest.mark.parametrize("source", [
    "fn copy() {}\nfn copy() {}\n",
    "impl Writer { fn copy(&self) {} }\n",
    "mod private { fn copy() {} }\n",
    "macro_rules! item { () => { fn copy() {} }; }\nitem!();\n",
    "fn copy(self: Box<Self>) {}\n",
    "fn copy() {} fn next() {}\n",
    "const VALUE: usize = 0; #[inline]\nfn copy() {}\n",
])
def test_rust_parser_rejects_non_free_functions_and_shared_declaration_lines(tmp_path, source):
    pytest.importorskip("tree_sitter_rust")
    assert typescript_context.rust_excerpt(source, "copy", tmp_path) == {}
