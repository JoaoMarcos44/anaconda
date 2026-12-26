"""Select Go methods only when their receiver type is explicit and unambiguous."""

from hashlib import sha256
import json
from unittest.mock import Mock

import pytest

from anaconda_harness import providers
from anaconda_harness import conversation
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.ledger import recent_attempts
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
    ("Reader.Read", (2, 3, 4, 7, 8, 9)),  # C4 omits standalone closing braces.
    ("Other.Read", (6, 11, 12)),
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
    assert context.base_context is None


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


def test_go_method_rejects_receiver_type_parameter_shadowing_its_name(tmp_path):
    pytest.importorskip("tree_sitter_go")
    source = ("package sample\ntype Reader[T interface{ Read() }] struct{}\n"
              "func (r Reader[T]) Read() {}\nfunc (r Reader[Reader]) Other() {}\n")
    assert go_excerpt_variants(source, "Reader.Read", tmp_path) == ({}, {})


def test_go_large_budget_confirms_and_sends_only_the_proven_method(tmp_path, monkeypatch):
    pytest.importorskip("tree_sitter_go")
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    commit = fixture_repository(repo, {PATH: SOURCE}, "Go large budget")
    preview, sent = [], []
    monkeypatch.setattr(providers.codex, "complete",
                        lambda prompt, *_args, **_kwargs: (sent.append(prompt) or "Simulado.", None))
    confirm = lambda context: preview.append(context) or True
    result = conversation.Conversation().ask(f"Explique Reader.Read() em `{PATH}`.",
        conversation.ChatSettings(budget=16_000), conversation.GitScope(repo, "src", profile), confirm=confirm)
    context, = preview
    prompt, = sent
    assert result["commit"] == commit and result["selected"] == [PATH]
    assert context.lines == (2, 3, 4, 7, 8, 9)  # C4 omits standalone closing braces.
    assert context.text in prompt and "// omitted" not in prompt and "func (r Other)" not in prompt
    assert result["prompt_bytes"] == len(prompt.encode("utf-8")) <= 16_000
    receipt, = recent_attempts(profile, result["attempt_id"])
    assert receipt["selection_id"] == sha256(context.text.encode("utf-8")).hexdigest()


@pytest.mark.parametrize("reference", ["Unknown.Read()", "Reader.Unknown()"])
def test_go_large_budget_blocks_unknown_method_before_consent_or_send(tmp_path, monkeypatch, reference):
    pytest.importorskip("tree_sitter_go")
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    fixture_repository(repo, {PATH: SOURCE}, "Go unknown receiver")
    confirm, send = Mock(return_value=True), Mock(return_value=("Simulado.", None))
    monkeypatch.setattr(providers.codex, "complete", send)
    with pytest.raises(ValueError, match="Método Go qualificado não pôde ser comprovado"):
        conversation.Conversation().ask(f"Explique {reference} em `{PATH}`.",
            conversation.ChatSettings(budget=16_000), conversation.GitScope(repo, "src", profile), confirm=confirm)
    confirm.assert_not_called()
    send.assert_not_called()
    assert not recent_attempts(profile)


def test_go_missing_parser_is_reported_before_confirmation(tmp_path, monkeypatch):
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    fixture_repository(repo, {PATH: SOURCE}, "Go missing parser")
    confirm, send = Mock(return_value=True), Mock(return_value=("Simulado.", None))
    monkeypatch.setattr("anaconda_harness.target_context.go_excerpt_variants", lambda *_args: ({}, {}))
    monkeypatch.setattr(providers.codex, "complete", send)
    with pytest.raises(ValueError, match="Método Go qualificado não pôde ser comprovado"):
        conversation.Conversation().ask(f"Explique Reader.Read() em `{PATH}`.",
            conversation.ChatSettings(budget=16_000), conversation.GitScope(repo, "src", profile), confirm=confirm)
    confirm.assert_not_called()
    send.assert_not_called()


def test_go_proven_method_reports_budget_when_it_does_not_fit(tmp_path):
    pytest.importorskip("tree_sitter_go")
    repo = tmp_path / "repo"
    commit = fixture_repository(repo, {PATH: SOURCE}, "Go small budget")
    revision = conversation.Revision(repo, repo, commit, PATH, tmp_path / "profile", ScopePolicy())
    target = conversation._question_target(f"Explique Reader.Read() em `{PATH}`.")
    with pytest.raises(ValueError, match="excede o orçamento"):
        conversation._build_context(revision, 50, target)


@pytest.mark.parametrize("use", [
    "func example() int { Reader := Other{}; return Reader.Read() }",
    "func example(Reader Other) int { return Reader.Read() }",
    "func example() int { var Reader Other; return Reader.Read() }",
])
def test_go_call_with_shadowed_type_name_does_not_select_a_method(tmp_path, monkeypatch, use):
    pytest.importorskip("tree_sitter_go")
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    source = ("package sample\ntype Reader struct{}\ntype Other struct{}\n"
              "func (Reader) Read() int { return 1 }\nfunc (Other) Read() int { return 2 }\n" + use + "\n")
    fixture_repository(repo, {PATH: source}, "Go shadowed receiver")
    confirm, send = Mock(return_value=True), Mock(return_value=("Simulado.", None))
    monkeypatch.setattr(providers.codex, "complete", send)
    with pytest.raises(ValueError):
        conversation.Conversation().ask(f"Explique Reader.Read() em `{PATH}`.",
            conversation.ChatSettings(budget=16_000), conversation.GitScope(repo, "src", profile), confirm=confirm)
    confirm.assert_not_called()
    send.assert_not_called()
    assert not recent_attempts(profile)


@pytest.mark.parametrize("declarations,requested", [
    ("type Reader struct{}\nfunc (Reader) Read() {}\n", "Unknown.Read"),
    ("type Reader struct{}\nvar writer Reader\nfunc (Reader) Read() {}\n", "writer.Read"),
    ("type Reader struct{}\ntype Outer struct{ Reader }\nfunc (Reader) Read() {}\n", "Outer.Read"),
    ("type Other struct{}\ntype Reader = Other\nfunc (Other) Read() {}\n", "Reader.Read"),
    ("type Reader interface { Read() }\n", "Reader.Read"),
    # A receiver whose type lives in another file of the package is proven: see test_cross_file_r5.
    ("import Reader \"io\"\nfunc (Reader) Read() {}\n", "Reader.Read"),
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


def test_go_existing_method_without_isolated_closure_falls_back_to_the_whole_file(tmp_path):
    pytest.importorskip("tree_sitter_go")
    repo = tmp_path / "repo"
    source = ("package sample\ntype Reader struct{ n int }\n"
              "func (r Reader) Read() int { return helper(r.n) }\n"
              "func helper(n int) int { return n }; func outro() {}\n" + "// omitted\n" * 20)
    commit = fixture_repository(repo, {PATH: source}, "Go unisolated closure")
    revision = conversation.Revision(repo, repo, commit, PATH, tmp_path / "profile", ScopePolicy())
    context = conversation._build_context(revision, 16_000, conversation._question_target(
        f"Explique Reader.Read() em `{PATH}`."))
    # Full-file fallback retains comments when no lines can be removed.
    assert context.lines == () and json.loads(context.text.splitlines()[-1]) == {PATH: source}
    # Below the size of the file, the method goes alone, and its label says that the dependencies were not proven.
    alone = conversation._build_context(revision, 300, conversation._question_target(f"Explique Reader.Read() em `{PATH}`."))
    assert alone.size_bytes <= 300 and "func (r Reader) Read() int" in alone.text and "sem análise de dependências" in alone.text and "omitted" not in alone.text


@pytest.mark.parametrize("signature,expected", [
    ("func Pick[K comparable](a, b K) K {", (3, 4, 5)),
    ("func Pick(a, b K) K {", (2, 3, 4, 5)),
])
def test_go_type_parameter_does_not_bring_a_homonymous_local_type(tmp_path, signature, expected):
    pytest.importorskip("tree_sitter_go")
    source = f"package sample\ntype K int\n{signature}\n    return a\n}}\n"
    _, expanded = go_excerpt_variants(source, "Pick", tmp_path)
    assert tuple(expanded) == expected
