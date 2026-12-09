"""Exercise Go context selection without a provider."""

import pytest

from anaconda_harness import conversation
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.policy import ScopePolicy


@pytest.mark.parametrize("reference", [
    "obj.grupos()", "obj . grupos()", "método `grupos`", "grupos() e obj.outro()", "grupos() e método `Outro`",
])
def test_explicit_go_file_does_not_infer_a_function_from_a_method(reference):
    assert conversation._question_target(f"Explique {reference} em `src/grupos.go`.") == (
        ("src/grupos.go",), (),
    )


def test_go_recovers_only_a_complete_function_from_one_explicit_file(tmp_path):
    pytest.importorskip("tree_sitter_go")
    repo, path = tmp_path / "repo", "src/grupos.go"
    declaration = "func grupos(n uint64) uint64 {\n    return n / 8\n}\n"
    source = "package contas\n" + declaration + "// omitido\n" * 200
    commit = fixture_repository(repo, {path: source}, "Go context")
    revision = conversation.Revision(repo, repo, commit, path, tmp_path / "profile", ScopePolicy())
    explicit = conversation._question_target(f"Explique grupos() em `{path}`.")
    full = conversation._build_context(revision, 16_000, explicit)
    assert full.paths == (path,) and not full.lines and "omitido" in full.text

    excerpt = conversation._build_context(revision, 1024, explicit)
    assert excerpt.paths == (path,) and excerpt.lines == (2, 3, 4)
    assert "return n / 8" in excerpt.text and "omitido" not in excerpt.text
    with pytest.raises(ValueError, match="excede o orçamento"):
        conversation._build_context(revision, 1024, conversation._question_target("Explique grupos()."))
