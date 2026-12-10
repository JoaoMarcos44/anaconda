"""Exercise Go context selection without a provider."""

import pytest

from anaconda_harness import conversation, typescript_context
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.policy import ScopePolicy
from anaconda_harness.typescript_context import go_excerpt, go_excerpt_variants


@pytest.mark.parametrize("reference", [
    "obj.grupos()", "obj . grupos()", "método `grupos`", "grupos() e obj.outro()", "grupos() e método `Outro`",
])
def test_explicit_go_file_does_not_infer_a_function_from_a_method(reference):
    assert conversation._question_target(f"Explique {reference} em `src/grupos.go`.") == (
        ("src/grupos.go",), (),
    )


@pytest.mark.parametrize("path_reference", ["src/grupos.go", "`src/grupos.go`"])
def test_explicit_go_file_allows_a_sentence_boundary_before_the_function(path_reference):
    assert conversation._question_target(f"Arquivo {path_reference}. grupos() usa lotes de 8?") == (
        ("src/grupos.go",), ("grupos",),
    )


@pytest.mark.parametrize("trailing", ["", " // grupos", ";", " /* grupos */; // quantidade"])
def test_go_recovers_only_a_complete_function_from_one_explicit_file(tmp_path, monkeypatch, trailing):
    pytest.importorskip("tree_sitter_go")
    repo, path = tmp_path / "repo", "src/grupos.go"
    declaration = "func grupos(n uint64) uint64 {\n    return n / 8\n}" + trailing + "\n"
    source = "package contas\n" + declaration + "// omitido\n" * 200
    commit = fixture_repository(repo, {path: source}, "Go context")
    revision = conversation.Revision(repo, repo, commit, path, tmp_path / "profile", ScopePolicy())
    explicit = conversation._question_target(f"Explique grupos() em `{path}`.")
    # C4: fechamento só com `}`/`};` não é enviado; com comentário na linha, é mantido.
    closing = (4,) if "/" in trailing else ()
    for budget in (16_000, 1024):
        excerpt = conversation._build_context(revision, budget, explicit)
        assert excerpt.paths == (path,) and excerpt.lines == (2, 3, *closing)
        assert "return n / 8" in excerpt.text and "omitido" not in excerpt.text
        rows = [line.split("|", 1)[1] for line in excerpt.text.splitlines() if line[:1].isdigit()]
        assert ("}" + trailing in rows) == bool(closing)

    with monkeypatch.context() as patched:
        patched.setattr(typescript_context, "_parser_path", lambda *_: None)
        full = conversation._build_context(revision, 16_000, explicit)
    # C4: o recuo integral omite só brancos e `}`/`};` soltos; comentários soltos continuam (item 6).
    assert full.paths == (path,) and "return n / 8" in full.text and "omitido" in full.text
    if closing:
        assert full.lines == ()  # nada a enxugar: segue o JSON integral, mais barato
    else:
        assert full.lines == (1, 2, 3, *range(5, 205)) and "(arquivo citado sem linhas vazias" in full.text
    with pytest.raises(ValueError, match="excede o orçamento"):
        conversation._build_context(revision, 1024, conversation._question_target("Explique grupos()."))


@pytest.mark.parametrize("declarations", [
    "func grupos() {}; func vizinha() {}\n",
    "func grupos() {} /* comentário\ncontinua */\n",
    "type caixa struct{}\nfunc (caixa) grupos() {}\n",
])
def test_go_rejects_unsafe_excerpt_boundaries_or_receiver(tmp_path, declarations):
    pytest.importorskip("tree_sitter_go")
    assert go_excerpt("package contas\n" + declarations, "grupos", tmp_path) == {}


def test_go_only_attaches_imports_proven_in_the_target(tmp_path):
    pytest.importorskip("tree_sitter_go")
    repo, path = tmp_path / "repo", "src/context.go"
    source = """package samples
import (
    "net/http"
    ext "example.com/dependency/client"
    "example.com/unproven"
    local "bytes"
    _ "embed"
    unused "strings"; other "strconv"
)

type Local struct{}
func (Local) Open() {}
var unproven Local

func Target(local Local, req *http.Request) {
    local.Open()
    unproven.Open()
    ext.Open(req)
    _ = unused.TrimSpace(" x ")
}
""" + "// omitted\n" * 500
    commit = fixture_repository(repo, {path: source}, "Go import evidence")
    revision = conversation.Revision(repo, repo, commit, path, tmp_path / "profile", ScopePolicy())
    target = conversation._question_target(f"Explique Target() em `{path}`.")
    context = conversation._build_context(revision, 1500, target)
    core = tuple(range(15, 21))
    # C4: a linha `}` (20) do alvo não é enviada.
    assert context.lines == (3, 4, 11, 12, 13, *core[:-1])
    assert context.base_context is None
    with pytest.raises(ValueError, match="excede o orçamento"):
        conversation._build_context(revision, 400, target)


def test_go_does_not_treat_locally_bound_selectors_as_import_use(tmp_path):
    pytest.importorskip("tree_sitter_go")
    repo, path = tmp_path / "repo", "src/shadow.go"
    source = """package examples
import (
    a "bytes"
    b "strings"
    c "strconv"
    d "fmt"
)

func Target() {
    for a := range records { a.Read() }
    switch b := value.(type) { case record: b.Read() }
    select { case c := <-records: c.Read() }
    func(d record) { d.Read() }(entry)
}
""" + "// omitted\n" * 500
    commit = fixture_repository(repo, {path: source}, "Go import shadowing")
    revision = conversation.Revision(repo, repo, commit, path, tmp_path / "profile", ScopePolicy())
    target = conversation._question_target(f"Explique Target() em `{path}`.")
    context = conversation._build_context(revision, 1500, target)
    # C4: a linha `}` (14) do alvo não é enviada.
    assert context.lines == tuple(range(9, 14))
    assert context.base_context is None


@pytest.mark.parametrize(("body", "uses_import"), [
    ('for fmt := fmt.Sprint(1); false; fmt = "" { _ = fmt }', True),
    ('switch { case true: fmt := local{}; fmt.Sprint(); default: _ = fmt.Sprint(1) }', True),
    ('fmt := local{}; func() { fmt.Sprint() }()', False),
    ('func() (fmt local) { fmt.Sprint(); return }()', False),
    ('var fmt local; func() { fmt.Sprint() }()', False),
])
def test_go_excerpt_keeps_imports_only_when_the_reference_is_outside_shadow(tmp_path, body, uses_import):
    pytest.importorskip("tree_sitter_go")
    source = ('package samples\nimport "fmt"\n'
              'type local struct{}\nfunc (local) Sprint() {}\n'
              f'func Target() {{ {body} }}\n')
    core, expanded = go_excerpt_variants(source, "Target", tmp_path)
    assert tuple(core) == (5,)
    expected = {5} | ({2} if uses_import else set()) | ({3} if "local" in body else set())
    assert tuple(expanded) == tuple(sorted(expected))


@pytest.mark.parametrize(("body", "uses_helper"), [
    ("return helper(n) + helper(n)", True),
    ("helper := helper(n); return helper", True),
    ("{ helper := func(int) int { return 0 }; _ = helper(n) }; return helper(n)", True),
    ("return func() int { return helper(n) }()", True),
    ("helper := func(int) int { return 0 }; return helper(n)", False),
])
def test_go_excerpt_recovers_one_direct_helper_with_lexical_evidence(tmp_path, body, uses_helper):
    pytest.importorskip("tree_sitter_go")
    source = (
        "package sample\n"
        f"func Target(n int) int {{ {body} }}\n"
        "func helper(n int) int { return leaf(n) + 1 }\n"
        "func leaf(n int) int { return n * 2 }\n"
    )
    core, expanded = go_excerpt_variants(source, "Target", tmp_path)
    assert tuple(core) == (2,)
    assert tuple(expanded) == ((2, 3) if uses_helper else (2,))
