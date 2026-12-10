"""Trace frames (`path:line`) name a scoped file or are ignored; plain citations keep their strict errors."""
import pytest

from anaconda_harness import conversation
from anaconda_harness.conversation import Revision
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.policy import ScopePolicy


def _revision(tmp_path, files):
    repo = tmp_path / "repo"
    commit = fixture_repository(repo, files, "Robustez da pergunta")
    return Revision(repo, repo, commit, ".", tmp_path / "profile", ScopePolicy())


def _context(revision, question, budget=16_000):
    return conversation._build_context(revision, budget, conversation._question_target(question))


def _sent_paths(context):
    return {path for path, _ in context.lines_by_path}


@pytest.mark.parametrize(("cited", "available", "expected"), [
    ("srv/build/fila/fila.go", {"fila/fila.go", "fila/outra.go"}, "fila/fila.go"),
    ("fila/fila.go", {"app/fila/fila.go"}, "app/fila/fila.go"),
    ("fila.go", {"a/fila.go", "b/fila.go"}, None),
    ("../fila/fila.go", {"fila/fila.go"}, None),
    ("C:/obra/fila/fila.go", {"fila/fila.go"}, None),
    ("//servidor/fila/fila.go", {"fila/fila.go"}, None),
    ("jdk/java/util/Lista.java", {"fila/fila.go"}, None),
])
def test_frame_names_one_scoped_file_by_component_suffix(cited, available, expected):
    assert conversation._frame_file(cited, available) == expected


@pytest.mark.parametrize("question", [
    "Erro em ../estoque/deposito.go:5",
    "Erro em C:/obra/estoque/deposito.go:5:2",
])
def test_frames_that_escape_or_carry_a_drive_are_ignored_not_resolved(tmp_path, question):
    revision = _revision(tmp_path, GO_FILES)
    target = conversation._question_target(question)
    assert conversation._without_frames(target, {"estoque/deposito.go": None}) == ((), ())
    assert _sent_paths(_context(revision, question)) == set(GO_FILES)


GO_FILES = {
    "estoque/deposito.go": "package estoque\n\ntype Deposito struct{ itens map[string]int }\n\n"
                           "func (d *Deposito) Guardar(nome string) { d.itens[nome]++ }\n",
    "estoque/cmd.go": "package estoque\n\nfunc Rodar() { var d Deposito; d.Guardar(\"x\") }\n",
}


def test_go_trace_with_absolute_paths_and_line_numbers_still_builds(tmp_path):
    revision = _revision(tmp_path, GO_FILES)
    question = ("panic: escrita em mapa nulo\n\ngoroutine 7 [running]:\nestoque.(*Deposito).Guardar(...)\n"
                "\t/home/ci/estoque/deposito.go:5\nestoque.Rodar()\n\t/home/ci/estoque/cmd.go:3 +0x1d")
    context = _context(revision, question)
    assert "estoque/deposito.go" in _sent_paths(context)


def test_backquoted_path_with_line_number_resolves_the_file(tmp_path):
    revision = _revision(tmp_path, GO_FILES)
    context = _context(revision, "O que quebra em `estoque/deposito.go:5`?")
    assert _sent_paths(context) == {"estoque/deposito.go"}


JAVA_FILES = {
    "loja/Caixa.java": "package loja;\n\npublic class Caixa {\n    int total;\n"
                       "    void fechar() { total = total / 0; }\n}\n",
    "loja/Inicio.java": "package loja;\n\npublic class Inicio {\n"
                        "    public static void main(String[] a) { new Caixa().fechar(); }\n}\n",
}


def test_java_trace_ignores_runtime_frames_outside_the_scope(tmp_path):
    revision = _revision(tmp_path, JAVA_FILES)
    question = ("Exception in thread \"main\" java.lang.ArithmeticException: / by zero\n"
                "\tat java.base/java.math.Divisor.dividir(Divisor.java:88)\n"
                "\tat loja.Caixa.fechar(Caixa.java:5)\n\tat loja.Inicio.main(Inicio.java:4)")
    context = _context(revision, question)
    assert "loja/Caixa.java" in _sent_paths(context)


def test_ambiguous_base_name_falls_back_to_the_untargeted_context(tmp_path):
    files = {"a/util.py": "def dobro(x):\n    return 2 * x\n", "b/util.py": "def metade(x):\n    return x / 2\n"}
    revision = _revision(tmp_path, files)
    context = _context(revision, "Traceback:\n  util.py:2 quebra com None")
    assert _sent_paths(context) == set(files)


def test_relative_cited_file_absent_keeps_the_console_error(tmp_path):
    revision = _revision(tmp_path, GO_FILES)
    with pytest.raises(ValueError, match="Arquivo citado ausente ou ambíguo"):
        _context(revision, "Explique Guardar() em estoque/outro.go.")


def test_absolute_posix_frame_resolves_by_base_name(tmp_path):
    revision = _revision(tmp_path, GO_FILES)
    context = _context(revision, "Por que quebra em /app/build/deposito.go:5?")
    assert _sent_paths(context) == {"estoque/deposito.go"}


def test_runtime_frame_outside_the_scope_is_ignored_without_error(tmp_path):
    revision = _revision(tmp_path, JAVA_FILES)
    context = _context(revision, "O que significa o frame em Divisor.java:1013?")
    assert _sent_paths(context) == set(JAVA_FILES)


def test_python_traceback_frames_resolve_the_scoped_file(tmp_path):
    files = {"svc/pagamento.py": "def pagar(valor):\n    return 100 / valor\n",
             "svc/caixa.py": "from .pagamento import pagar\n"}
    revision = _revision(tmp_path, files)
    question = ("Traceback (most recent call last):\n"
                '  File "/usr/lib/python3.12/runpy.py", line 198, in _run_module_as_main\n'
                '  File "/home/ci/svc/pagamento.py", line 2, in pagar\n'
                "ZeroDivisionError: division by zero")
    context = _context(revision, question)
    assert "svc/pagamento.py" in _sent_paths(context)
