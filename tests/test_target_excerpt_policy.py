"""Exercise the economy policy: one proven symbol sends its excerpt even when the whole file fits."""
import importlib.util
import json
from pathlib import Path
import shutil

import pytest

from anaconda_harness import conversation, cross_file, envelope, typescript_context
from anaconda_harness.slicing import physical_lines
from anaconda_harness.conversation import Revision, SourceContext
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.policy import ScopePolicy


FILLER = "".join(f"// linha alheia {i} FORA_DO_RECORTE\n" for i in range(40))
PY_FILLER = FILLER.replace("//", "#")

_SCRIPT = Path(__file__).resolve().parents[1] / "benchmarks" / "ab_contexto.py"
_SPEC = importlib.util.spec_from_file_location("ab_contexto_politica", _SCRIPT)
ab = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(ab)


def _revision(tmp_path, files):
    repo = tmp_path / "repo"
    commit = fixture_repository(repo, files, "Política de recorte")
    return Revision(repo, repo, commit, ".", tmp_path / "profile", ScopePolicy())


def _excerpt(revision, path, question, budget=16_000):
    return conversation._build_context(revision, budget, conversation._question_target(question))


def _full(context, path, source):
    assert context.lines == () and context.lines_by_path == ((path, None),)
    assert json.loads(context.text.splitlines()[-1]) == {path: source}


def _lean_full(context, path, source):
    """Recuo integral enxuto (C4): o arquivo inteiro, numerado, sem linhas só de estrutura e imports sem uso;
    se nada sai, o JSON integral (mais barato) continua."""
    lines = physical_lines(source)
    # C4: recuo integral mantém comentários
    rows = cross_file.lean_rows(path, source, dict(enumerate(lines, 1)), keep_comments=True)
    if len(rows) == len(lines):
        _full(context, path, source)
        return
    assert context.lines == tuple(rows) and context.lines_by_path == ((path, tuple(rows)),)
    assert "(arquivo citado sem linhas vazias" in context.text


def _rows(context):
    return envelope.blocks(context.text, context.paths)[context.paths[0]].rows


def _has_parser(revision, grammar=None):
    return bool(typescript_context._parser_path(revision.root, grammar) if grammar
                else typescript_context._parser_path(revision.root))


PYTHON = ("from decimal import Decimal\nTAXA = 10\n" + PY_FILLER
          + "def calcular(valor):\n    return Decimal(valor) * TAXA\n")


def test_python_symbol_sends_excerpt_with_module_dependencies_under_a_loose_budget(tmp_path):
    path = "src/calculo.py"
    revision = _revision(tmp_path, {path: PYTHON})
    context = _excerpt(revision, path, f"Explique calcular() em `{path}`.")
    rows = _rows(context)
    assert "FORA_DO_RECORTE" not in context.text
    assert rows[1] == "from decimal import Decimal" and rows[2] == "TAXA = 10"
    assert "    return Decimal(valor) * TAXA" in rows.values()
    assert context.lines_by_path == ((path, context.lines),) and context.lines


def test_python_general_question_keeps_the_whole_file(tmp_path):
    path = "src/calculo.py"
    revision = _revision(tmp_path, {path: PYTHON})
    _full(_excerpt(revision, path, f"Explique `{path}`."), path, PYTHON)


def test_python_excerpt_larger_than_the_file_sends_the_file(tmp_path):
    path = "src/curto.py"
    source = "def calcular():\n    return 1\n"
    revision = _revision(tmp_path, {path: source})
    _lean_full(_excerpt(revision, path, f"Explique calcular() em `{path}`."), path, source)


def test_python_unprovable_target_falls_back_to_the_whole_file(tmp_path):
    path = "src/duplo.py"
    source = "def calcular():\n    return 1\n" + PY_FILLER + "def calcular():\n    return 2\n"
    revision = _revision(tmp_path, {path: source})
    _lean_full(_excerpt(revision, path, f"Explique calcular() em `{path}`."), path, source)


def test_python_multiple_targets_keep_the_whole_file(tmp_path):
    path = "src/calculo.py"
    source = PYTHON + "def revisar():\n    return 2\n"
    revision = _revision(tmp_path, {path: source})
    _full(_excerpt(revision, path, f"Explique calcular() e revisar() em `{path}`."), path, source)


JAVA = """package demo;
import java.math.BigDecimal;
class Conta {
    static BigDecimal saldo() { return BigDecimal.valueOf(auxiliar()); }
    private static int auxiliar() { return 42; }
    int alheio() { return 7; }
""" + FILLER + "}\n"


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
def test_java_method_sends_excerpt_with_same_file_helper_under_a_loose_budget(tmp_path):
    path = "src/Conta.java"
    revision = _revision(tmp_path, {path: JAVA})
    context = _excerpt(revision, path, f"Explique saldo() em `{path}`.")
    rows = _rows(context)
    assert "FORA_DO_RECORTE" not in context.text and "alheio" not in context.text
    assert rows[1] == "package demo;" and rows[2] == "import java.math.BigDecimal;"
    assert "auxiliar() { return 42; }" in context.text
    assert context.lines_by_path == ((path, context.lines),)


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
def test_java_general_question_keeps_the_whole_file(tmp_path):
    path = "src/Conta.java"
    revision = _revision(tmp_path, {path: JAVA})
    _full(_excerpt(revision, path, f"Explique `{path}`."), path, JAVA)


def test_java_without_jdk_keeps_the_whole_file(tmp_path, monkeypatch):
    path = "src/Conta.java"
    revision = _revision(tmp_path, {path: JAVA})
    monkeypatch.setattr(conversation, "find_methods", lambda *_: None)
    _lean_full(_excerpt(revision, path, f"Explique saldo() em `{path}`."), path, JAVA)


TYPESCRIPT = ('import { formatar } from "./formato";\nimport { outro } from "./outro";\n'
              "export function render(valor: number) { return formatar(valor); }\n"
              "export function vizinha() { return outro(); }\n" + FILLER)


def test_typescript_symbol_sends_excerpt_with_used_imports_under_a_loose_budget(tmp_path):
    path = "src/render.ts"
    revision = _revision(tmp_path, {path: TYPESCRIPT})
    if not _has_parser(revision):
        pytest.skip("Extra typescript indisponível")
    context = _excerpt(revision, path, f"Explique render() em `{path}`.")
    # C4: `outro` não aparece nas linhas enviadas, então seu import não vai.
    assert context.lines == (1, 3) and context.lines_by_path == ((path, (1, 3)),)
    assert "formatar" in context.text and "FORA_DO_RECORTE" not in context.text and "vizinha" not in context.text


def test_typescript_without_parser_keeps_the_whole_file(tmp_path, monkeypatch):
    path = "src/render.ts"
    revision = _revision(tmp_path, {path: TYPESCRIPT})
    monkeypatch.setattr(typescript_context, "_parser_path", lambda *_: None)
    _lean_full(_excerpt(revision, path, f"Explique render() em `{path}`."), path, TYPESCRIPT)


def test_typescript_general_question_keeps_the_whole_file(tmp_path):
    path = "src/render.ts"
    revision = _revision(tmp_path, {path: TYPESCRIPT})
    _full(_excerpt(revision, path, f"Explique `{path}`."), path, TYPESCRIPT)


GO = ('package contas\nimport "strings"\n'
      "func alvo(s string) string { return strings.TrimSpace(s) }\n"
      "func vizinha() int { return 7 }\n" + FILLER)


def test_go_function_sends_excerpt_with_used_import_under_a_loose_budget(tmp_path):
    path = "src/alvo.go"
    revision = _revision(tmp_path, {path: GO})
    if not _has_parser(revision, "tree_sitter_go"):
        pytest.skip("Parser Go indisponível")
    context = _excerpt(revision, path, f"Explique alvo() em `{path}`.")
    assert context.lines == (2, 3) and context.lines_by_path == ((path, (2, 3)),)
    assert "strings.TrimSpace" in context.text and "vizinha" not in context.text


def test_go_general_question_keeps_the_whole_file(tmp_path):
    path = "src/alvo.go"
    revision = _revision(tmp_path, {path: GO})
    _full(_excerpt(revision, path, f"Explique `{path}`."), path, GO)


RUST = "#[inline]\nfn alvo(x: u32) -> u32 { x + 1 }\nfn vizinha() -> u32 { 7 }\n" + FILLER


def test_rust_function_sends_excerpt_with_attributes_under_a_loose_budget(tmp_path):
    path = "src/alvo.rs"
    revision = _revision(tmp_path, {path: RUST})
    if not _has_parser(revision, "tree_sitter_rust"):
        pytest.skip("Parser Rust indisponível")
    context = _excerpt(revision, path, f"Explique alvo() em `{path}`.")
    assert context.lines == (1, 2) and context.lines_by_path == ((path, (1, 2)),)
    assert "#[inline]" in context.text and "vizinha" not in context.text


def test_rust_general_question_keeps_the_whole_file(tmp_path):
    path = "src/alvo.rs"
    revision = _revision(tmp_path, {path: RUST})
    _full(_excerpt(revision, path, f"Explique `{path}`."), path, RUST)


def test_lines_by_path_adapts_legacy_fields(tmp_path):
    revision = Revision(tmp_path, tmp_path, "0" * 40, ".", tmp_path, ScopePolicy())
    assert SourceContext(revision, ("a.py",), "x").lines_by_path == (("a.py", None),)
    assert SourceContext(revision, ("a.py",), "x", (2, 3)).lines_by_path == (("a.py", (2, 3)),)
    mixed = SourceContext(revision, ("A.java", "b.py"), "x", (4,), reference_paths=("b.py",))
    assert mixed.lines_by_path == (("A.java", (4,)), ("b.py", None))
    explicit = SourceContext(revision, ("a.py", "b.py"), "x", lines_by_path=(("a.py", (1,)), ("b.py", None)))
    assert explicit.lines_by_path == (("a.py", (1,)), ("b.py", None))
    with pytest.raises(ValueError):
        SourceContext(revision, ("a.py",), "x", lines_by_path=(("b.py", None),))


def test_benchmark_prefers_lines_by_path(tmp_path):
    revision = Revision(tmp_path, tmp_path, "0" * 40, ".", tmp_path, ScopePolicy())
    files = {"a.py": "um\ndois\ntrês\n", "b.py": "x\ny\n"}
    context = SourceContext(revision, ("a.py", "b.py"), "x", lines_by_path=(("a.py", (2,)), ("b.py", None)))
    assert ab.linhas_do_contexto(context, files) == {("a.py", 2), ("b.py", 1), ("b.py", 2)}
