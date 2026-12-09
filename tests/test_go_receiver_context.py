"""Select Go methods only when their receiver type is explicit and unambiguous."""

import pytest

from anaconda_harness import conversation
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.policy import ScopePolicy
from anaconda_harness.typescript_context import go_excerpt_variants


PATH = "src/reader.go"
SOURCE = """package sample
import "io"
type Reader struct {
    n int
}
type Other struct{}
func (r *Reader) Read(p []byte) (int, error) {
    if r.n == 0 { return 0, io.EOF }
    return r.n, nil
}
func (r Other) Read(p []byte) (int, error) {
    return 0, nil
}
func Read(p []byte) (int, error) {
    return 1, nil
}
""" + "// omitted\n" * 300


@pytest.mark.parametrize("reference", ["Reader.Read()", "método `Reader.Read`", "method `Reader.Read`"])
def test_go_question_keeps_the_explicit_receiver(reference):
    assert conversation._question_target(f"Explique {reference} em `{PATH}`.") == ((PATH,), ("Reader.Read",))


def test_go_question_uses_scoped_file_for_explicit_receiver():
    assert conversation._question_target("Explique Reader.Read().", go_scope=PATH) == ((PATH,), ("Reader.Read",))


def test_go_question_ignores_method_shaped_filename():
    path = "src/Reader.Read().go"
    assert conversation._question_target(f"Explique `{path}`.") == ((path,), ())


def test_go_question_accepts_explicit_unexported_type_label():
    assert conversation._question_target(f"Explique o método `reader.Read` em `{PATH}`.") == (
        (PATH,), ("reader.Read",),
    )


@pytest.mark.parametrize("receiver,expected", [
    ("Reader.Read", (2, 3, 4, 5, 7, 8, 9, 10)),
    ("Other.Read", (6, 11, 12, 13)),
])
def test_go_context_selects_complete_type_and_its_own_method(tmp_path, receiver, expected):
    pytest.importorskip("tree_sitter_go")
    repo = tmp_path / "repo"
    commit = fixture_repository(repo, {PATH: SOURCE}, "Go receiver")
    revision = conversation.Revision(repo, repo, commit, PATH, tmp_path / "profile", ScopePolicy())
    target = conversation._question_target(f"Explique o método `{receiver}` em `{PATH}`.")
    context = conversation._build_context(revision, 1024, target)
    assert context.lines == expected
    assert "// omitted" not in context.text
    if receiver == "Reader.Read":
        assert context.base_context.lines == expected[1:]


def test_go_method_includes_import_used_by_receiver_type(tmp_path):
    pytest.importorskip("tree_sitter_go")
    source = ('package sample\nimport "time"\ntype Reader struct { when time.Time }\n'
              'func (Reader) Read() {}\n')
    core, expanded = go_excerpt_variants(source, "Reader.Read", tmp_path)
    assert tuple(core) == (3, 4)
    assert tuple(expanded) == (2, 3, 4)


def test_go_method_accepts_generic_receiver_with_matching_local_type(tmp_path):
    pytest.importorskip("tree_sitter_go")
    source = ('package sample\ntype Reader[T any] struct { value T }\n'
              'func (r *Reader[T]) Read() T { return r.value }\n')
    core, expanded = go_excerpt_variants(source, "Reader.Read", tmp_path)
    assert tuple(core) == tuple(expanded) == (2, 3)


@pytest.mark.parametrize("declarations,requested", [
    ("type Reader struct{}\nfunc (Reader) Read() {}\n", "Unknown.Read"),
    ("type Reader struct{}\nvar writer Reader\nfunc (Reader) Read() {}\n", "writer.Read"),
    ("type Reader struct{}\ntype Outer struct{ Reader }\nfunc (Reader) Read() {}\n", "Outer.Read"),
    ("type Other struct{}\ntype Reader = Other\nfunc (Other) Read() {}\n", "Reader.Read"),
    ("type Reader interface { Read() }\n", "Reader.Read"),
    ("func (Reader) Read() {}\n", "Reader.Read"),
    ("type Reader struct{}\ntype Reader struct{}\nfunc (Reader) Read() {}\n", "Reader.Read"),
    ("type Reader struct{}\nfunc (Reader) Read() {}\nfunc (*Reader) Read() {}\n", "Reader.Read"),
    ("type Reader struct{}; type Other struct{}\nfunc (Reader) Read() {}\n", "Reader.Read"),
    ("type Reader struct{}\nfunc (Reader) Read() {}; func Other() {}\n", "Reader.Read"),
])
def test_go_method_rejects_unproven_or_ambiguous_receivers(tmp_path, declarations, requested):
    pytest.importorskip("tree_sitter_go")
    assert go_excerpt_variants("package sample\n" + declarations, requested, tmp_path) == ({}, {})


@pytest.mark.parametrize("reference", ["writer.Read()", "Reader.Read() e Other.Read()", "pkg.Reader.Read()"])
def test_go_question_does_not_reduce_ambiguous_expressions(reference):
    assert conversation._question_target(f"Explique {reference} em `{PATH}`.") == ((PATH,), ())
