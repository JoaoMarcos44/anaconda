"""Trace frames (`path:line`) name a scoped file or are ignored; plain citations keep their strict errors."""
import pytest

from anaconda_harness import conversation, question_focus
from anaconda_harness.conversation import Revision
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.policy import ScopePolicy
from tests.session_support import _session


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
    r"Erro em C:\obra\estoque\deposito.go:5:2",
    r"Erro em ..\estoque\deposito.go:5:2",
    r"Erro em \\servidor\estoque\deposito.go:5:2",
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


def test_windows_trace_ignores_library_and_preserves_source_line_order(tmp_path):
    files = {
        "src/loja total/conta.py": "def total(itens):\n    return sum(itens)\n" + "# fora\n" * 90,
        "src/venda.py": "def pedido(itens):\n    return total(itens)\n",
        "src/extra.py": "def ausente(): return 27\n",
    }
    question = ('Traceback (most recent call last):\n'
                '  File "src\\venda.py", line 2, in pedido\n    return total(itens)\n'
                '  File "src\\loja total\\conta.py", line 2, in total\n    x.strip()\n'
                '  File "C:\\Python\\Lib\\site-packages\\src\\extra.py", line 1\n')
    revision = _revision(tmp_path, files)
    assert not conversation._question_target(question)[1]
    context = conversation._build_context(revision, 2000, conversation._question_target(question), question=question)
    assert context.paths == ("src/loja total/conta.py", "src/venda.py")
    assert "return sum(itens)" in context.text and "return total(itens)" in context.text
    assert "fora" not in context.text


def test_mutual_recursion_targets_the_innermost_python_frame(tmp_path):
    files = {
        "src/a.py": "def desconto(x):\n    passo = 0.5\n    return preco(x - passo)\n" + "# fora\n" * 100,
        "src/b.py": "def preco(x):\n    return desconto(x + 1)\n" + "# fora\n" * 100,
    }
    question = ('File "src/a.py", line 3, in desconto\n'
                'File "src/b.py", line 2, in preco\n'
                'File "src/a.py", line 2, in desconto')
    context = conversation._build_context(_revision(tmp_path, files), 2000,
                                          conversation._question_target(question), question=question)
    assert context.paths == ("src/a.py", "src/b.py")
    assert "passo = 0.5" in context.text and "return desconto(x + 1)" in context.text


def test_repeated_outer_frame_sends_the_call_closest_to_the_failure(tmp_path):
    source = ("def executar(x):\n    if x:\n        return executar(x - 1)\n"
              + "    x += 1\n" * 10 + "    return finalizar(x)\n")
    files = {"src/a.py": source, "src/b.py": "def finalizar(x):\n    return 1 / x\n"}
    question = ('File "src/a.py", line 3, in executar\n'
                'File "src/a.py", line 14, in executar\n'
                'File "src/b.py", line 2, in finalizar')
    context = conversation._build_context(_revision(tmp_path, files), 2000,
                                          conversation._question_target(question), question=question)
    assert dict(context.lines_by_path)["src/a.py"] == (1, 14)
    assert "return finalizar(x)" in context.text and "return executar(x - 1)" not in context.text


@pytest.mark.parametrize(("paths", "expected"), [
    (["pkg/data.py", "alt/data.py", "src/pkg/data.py"], (None, 0)),
    (["alt/data.py", "aux/data.py", "src/pkg/data.py"], ("src/pkg/data.py", 2)),
    (["src/pkg/oldata.py", "pkg/metadata.py"], (None, 0)),
])
def test_longest_suffix_wins_even_after_shorter_ties(paths, expected):
    frame = "/build/./lib/pkg/data.py"
    assert conversation._frame_match(frame, paths) == expected
    assert conversation._frame_match(frame, list(reversed(paths))) == expected


def test_long_python_trace_keeps_two_nearest_callers(tmp_path):
    files = {f"src/step{i}.py": f"def step{i}(value):\n    return value + {i}\n" for i in range(10)}
    question = "\n".join(f'File "{name}", line 2' for name in files)
    context = conversation._build_context(_revision(tmp_path, files), 2000,
                                          conversation._question_target(question), question=question)
    assert context.paths == ("src/step9.py", "src/step8.py", "src/step7.py")


@pytest.mark.parametrize("suffix", [
    "Use apenas o trecho enviado. Responda em JSON.",
    "Use only the source provided. Give a number.",
    "Use only this source.\nCite the lines.",
    "Read the amount.\tprint the result.",
    "Confira o total.   Mostre o resultado.",
    "Veja os dados.\u00a0Inclua as linhas.",
    "Use the committed source. Return the value. Show the lines.",
])
@pytest.mark.parametrize("body, expected", [
    ("amounts = [16]\namounts.append(39)\n", "return sum(amounts)"),
    ("amounts = [16]\namounts.append(39)\nsaved = sum(amounts)\n", "return saved"),
    ("amounts = [16]\namounts.append(39)\ndef price(): return sum(amounts)\ndef total(): return price()\n",
     "return total()"),
])
def test_prose_after_a_period_keeps_the_same_first_question_evidence(tmp_path, body, expected, suffix):
    path = "src/fees.py"
    source = body + "# " + "Monthly account. " * 300 + "\ndef charge(): " + expected + "\n"
    revision = _revision(tmp_path, {path: source})
    question = "Quanto charge() devolve em src/fees.py? "
    settings = conversation.ChatSettings(budget=3200)
    scope = conversation.GitScope(revision.root, ".", revision.profile)
    required = tuple(range(1, len(body.splitlines()) + 1)) + (len(source.splitlines()),)
    for text in (question, question + suffix):
        preview = conversation.Conversation().preview(text, settings, scope)
        assert preview.lines_by_path == ((path, required),)
        assert preview.prompt_bytes <= settings.budget


@pytest.mark.parametrize("phrase", [
    "Check the value. Return the result.",
    "Veja o trecho enviado. Responda em português.",
    "A file. Another sentence. End.",
    "Uma frase.\nOutra frase.",
    "Use the source.\tGive the result.",
    "Do not assume. explain it.",
    "Read invoice.py. Return the total.",
])
def test_prose_does_not_request_a_caller(phrase):
    assert not question_focus.mentions_code(phrase, {".py"})
    assert not question_focus.changed_mentions(phrase, "Show the result", {".py"})


@pytest.mark.parametrize("name", [
    "Receipt.print", "Receipt::print", "Receipt . print", "Receipt .print", "Receipt :: print",
    "`Receipt.print`", "`Receipt. print`", "`Receipt. print()`",
    "send_bill", "sendBill", "`price`",
])
@pytest.mark.parametrize("ending", [". Show its caller.", ".\nShow its caller.", " now. Give the value."])
def test_a_real_name_before_another_sentence_is_still_resolved(name, ending):
    definitions = question_focus.definitions("src/calc.py", (
        "class Receipt:\n    def print(self): return 21\n"
        "def send_bill(): return 7\ndef sendBill(): return 8\ndef price(): return 9\n"))
    target = "Receipt.print" if "Receipt" in name else name.strip("`")
    question = "Read " + name + ending
    assert question_focus.mentions_code(question)
    assert question_focus.changed_mentions(question, "Show the result", {".py"})
    assert [item.name for item in question_focus.named_definitions(question, definitions)] == [target]


@pytest.mark.parametrize("text", [
    "src/Receipt.print", "src\\Receipt.print", "src.Receipt.print", "Receipt.print.amount", "Receipt::print::amount",
])
def test_a_sentence_end_does_not_make_a_path_or_longer_chain_a_method(text):
    found = question_focus.definitions("receipt.py", "class Receipt:\n    def print(self): return 21\n")
    assert not question_focus.named_definitions("Check " + text + ". Next item.", found)


def test_mention_between_sentences_is_the_only_reason_to_load_another_file(tmp_path, monkeypatch):
    files = {
        "src/calc.py": "def charge(): return 19\n",
        "src/print.py": "from .calc import charge\nclass Receipt:\n    def print(self): return charge() + 7\n",
    }
    chat, ask, confirm, sent = _session(tmp_path, monkeypatch, files)
    bare = "Explain charge() in src/calc.py. "
    first = ask(bare + "Look at the receipt. Print the result.")
    assert first["selected"] == ["src/calc.py"]
    assert "return charge() + 7" not in sent[-1]
    second = ask(bare + "Check Receipt.print. Include the lines.")
    assert second["selected"] == ["src/calc.py", "src/print.py"]
    assert "return charge() + 7" in sent[-1]
    assert confirm.call_count == chat.builds == 2
    assert chat.last_history_window == (0, 0)
