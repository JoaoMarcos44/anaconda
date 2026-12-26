"""A comparison, a patch request or a search about functions that are ordinary words finds them."""
import time

import pytest

from anaconda_harness import implementation, plain_names, retrieval, snapshot, terminal_reports
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.question_mentions import named_words
from anaconda_harness.question_usage import asks_comparison

FILLER = "// filler\n" * 900
FILES = {
    "caixa.go": "package a\n\nfunc Abrir(n int) int {\n\treturn n + 11\n}\n" + FILLER, "outro.go": "package a\n\nfunc fechar(n int) int {\n\treturn n + 77\n}\n" + FILLER,
    "tipo.go": "package a\n\ntype Conta struct {\n\tn int\n}\n" + FILLER,
} | {f"a{n:02}.go": f"package a\n\nfunc F{n}() int {{\n\treturn {n}\n}}\n" + FILLER for n in range(40)}


@pytest.fixture(scope="module")
def project(tmp_path_factory):
    root = tmp_path_factory.mktemp("nomes")
    fixture_repository(root / "repo", FILES, "Nomes comuns")
    return root


def sources(project, question):
    return Conversation()._prepare(question, ChatSettings(), GitScope(project / "repo", ".", project / "p"))[2].sources


PAIRS = ["compare {} e {}", "qual a diferença entre {} e {}?", "{} ou {}: qual usar?", "what's the difference between {} and {}?", "compare {} with {}", "{} e {} fazem a mesma coisa?", "explique {} e {}",
         "o que fazem {} e {}?", "{} vs {}", "quando usar {} em vez de {}?", "{} chama {}?", "{} é igual a {}?", "is {} faster than {}?", "qual a relação entre {} e {}?"]


@pytest.mark.parametrize("question", PAIRS)
def test_both_functions_of_a_comparison_go(project, question):
    found = sources(project, question.format("Abrir", "fechar")).text
    assert "n + 11" in found and "n + 77" in found


@pytest.mark.parametrize("question, marked", [
    ("compare Abrir e fechar", "compare `Abrir` e `fechar`"), ("compare Abrir e Nada", "compare Abrir e Nada"), ("compare a função Abrir com `fechar`", "compare a função `Abrir` com `fechar`"),
    ("compare `Abrir` e `fechar`", "compare `Abrir` e `fechar`"), ("compare os dois", "compare os dois"), ("compare isso com aquilo", "compare isso com aquilo"), ("explique Abrir e Conta", "explique `Abrir` e `Conta`"),
    ("explique Abrir e mostre um exemplo", "explique Abrir e mostre um exemplo"), ("compare total() e Abrir", "compare total() e `Abrir`"), ("", ""),
])
def test_only_declared_words_are_marked(project, question, marked):
    assert plain_names.quoted(question, lambda: snapshot.inventory(project / "repo", ".")) == marked


def test_the_index_is_read_only_for_a_comparison():
    for question in ("o que faz Abrir?", "oi, tudo bem?", "compare isso com aquilo", "explique `a_b` e `c_d`", "x" * 5_000):
        assert plain_names.quoted(question, lambda: pytest.fail("no name to look for")) == question


@pytest.mark.parametrize("request_text, marked", [
    ("refatore Abrir", "refatore `Abrir`"), ("adicione cache em Abrir", "adicione cache em `Abrir`"), ("renomeie fechar para encerrar", "renomeie `fechar` para encerrar"), ("corrija o bug em fechar, por favor", "corrija o bug em `fechar`, por favor"),
    ("adicione um campo na Conta", "adicione um campo na `Conta`"), ("melhore a mensagem", "melhore a mensagem"), ("refatore `Abrir`", "refatore `Abrir`"),
])
def test_a_patch_request_marks_what_it_changes(project, request_text, marked):
    assert plain_names.quoted_request(request_text, snapshot.inventory(project / "repo", ".")) == marked


def test_a_patch_request_sends_only_the_files_that_it_is_about(project):
    prepared = implementation.prepare(project / "repo", ".", project / "p", "refatore fechar", preview=True)
    assert prepared.targets == ("outro.go",) and prepared.withheld == () and "n + 11" not in prepared.prompt


def test_a_name_that_only_differs_in_case_is_no_target(tmp_path):
    files = {"a.go": "package a\n\nfunc Abrir(n int) int {\n\treturn 1\n}\n" + FILLER, "b.go": "package a\n\nfunc abrir(n int) int {\n\treturn 2\n}\n" + FILLER} | {f"a{n:02}.go": f"package a\n\nfunc F{n}() int {{\n\treturn {n}\n}}\n" + FILLER for n in range(40)}
    fixture_repository(tmp_path / "repo", files, "Pedido")
    for request, target in (("refatore Abrir", "a.go"), ("refatore abrir()", "b.go")):
        assert implementation.prepare(tmp_path / "repo", ".", tmp_path / "p", request, preview=True).targets == (target,)


def test_a_colon_after_a_name_ends_the_phrase():
    assert named_words("total_geral ou soma_geral: qual usar?") == ("total_geral", "soma_geral")
    assert named_words("total_geral:12 e a_b::c_d") == ("a_b.c_d",)
    for question in ("A ou B: qual usar?", "use A em vez de B", "which one should I use?", "fazem a mesma coisa?"):
        assert asks_comparison(question), question
    assert not asks_comparison("qual a complexidade?")


def test_many_definitions_of_each_name_leave_none_out(tmp_path):
    files = {f"m{n}.py": f"class M{n}:\n    def ler(self):\n        return {n}\n\n    def gravar(self):\n        return -{n}\n" + "# filler\n" * 900 for n in range(1, 13)} | {f"x{n}.py": "x = 1\n" + "# filler\n" * 900 for n in range(20)}
    fixture_repository(tmp_path / "repo", files, "Muitos")
    found = Conversation()._prepare("compare `ler` e `gravar`", ChatSettings(), GitScope(tmp_path / "repo", ".", tmp_path / "p"))[2].sources
    assert "def ler" in found.text and "def gravar" in found.text and any("12 definições" in note and "gravar" in note for note in found.notes)


def test_long_text_stays_fast():
    started = time.monotonic()
    for text in ("compare a e " * 9_000, "a ou " * 20_000, "$" * 100_000, "x." * 50_000, " " * 100_000, "em a " * 20_000):
        plain_names.quoted(text, lambda: pytest.fail("too long"))
        plain_names.quoted_request(text[:3_000], type("Index", (), {"repo": "r", "commit": "c", "scope": ".", "entries": {}, "oversized": {}, "size_limits": {}})())
    assert time.monotonic() - started < 5


# --------------------------------------------------------------------------------------------------------------- a patch request

def patch_error(tmp_path, files, request_text, **options):
    fixture_repository(tmp_path / "repo", files, "Pedido")
    with pytest.raises(ValueError) as error:
        implementation.prepare(tmp_path / "repo", ".", tmp_path / "p", request_text, preview=True, **options)
    return str(error.value)


SECRET = "PASSWORD = 'hunter2hunter2-xyz'\n"


def test_a_file_with_a_possible_secret_stays_out_of_a_patch_request(tmp_path):
    fixture_repository(tmp_path / "repo", {"a.py": "def total():\n    return 1\n", "tests/chave.py": SECRET}, "Pedido")
    prepared = implementation.prepare(tmp_path / "repo", ".", tmp_path / "p", "mude total()", preview=True)
    assert prepared.targets == ("a.py",) and prepared.withheld == ("tests/chave.py",) and "hunter2" not in prepared.prompt


@pytest.mark.parametrize("request_text, options, message", [
    ("mude o texto", {"target_paths": ("chave.py",)}, "possível segredo em chave.py:3"), ("mude abrir_cofre()", {}, "possível segredo em chave.py:3"),
])
def test_the_file_that_blocks_a_patch_is_named(tmp_path, request_text, options, message):
    files = {"chave.py": f"def abrir_cofre():\n    return 1\n{SECRET}"} | {f"m{n}.py": f"def f{n}():\n    return {n}\n" + "# filler\n" * 900 for n in range(40)}
    found = patch_error(tmp_path, files, request_text, **options)
    assert message in found and "hunter2" not in found


@pytest.mark.parametrize("request_text", ["mude somar_tudo()", "corrija grande.py", "refatore somar_tudo"])
def test_a_large_file_goes_in_part_instead_of_others(tmp_path, request_text):
    files = {"src/grande.py": "def somar_tudo():\n    return 1\n" + "# filler\n" * 9_000} | {f"m{n}.py": f"def f{n}():\n    return {n}\n" + "# filler\n" * 900 for n in range(40)}
    fixture_repository(tmp_path / "repo", files, "Pedido")
    prepared = implementation.prepare(tmp_path / "repo", ".", tmp_path / "p", request_text, preview=True)
    assert prepared.targets == ("src/grande.py",) and "def somar_tudo():" in prepared.prompt and prepared.bytes < 40_000


# ------------------------------------------------------------------------------------------------------------------ a text search

@pytest.mark.parametrize("line, name", [("func New(opts ...Option) *Engine {", "New"), ("func (e *Engine) With(o O) {", "With"), ("def total(self):", "total"), ("    async def total(", "total"), ("export default function total(x) {", "total"),
                                        ("pub(crate) fn total<T>(x: T) -> u8 {", "total"), ("  public static <T> List<T> total(int x) {", "total"), ("int total(int a, int b)", "total"), ("static void *total(", "total"), ("type Total struct {", "Total")])
def test_a_line_that_declares(line, name):
    assert retrieval._declares(line, name) and not retrieval._declares(line, "outro")


@pytest.mark.parametrize("line", ["x = New(a)", "return New(x)", "errors.New(\"a\")", "// New returns", "New(x);", "int y = New(x);", "if New(x) {", "def outro(New):", "await New(", "else if New(x) {", "", "New" * 2_000])
def test_a_line_that_only_uses(line):
    assert not retrieval._declares(line, "New")


@pytest.mark.parametrize("line, shown", [(r"\u0009\u0009x\u0009= 1", "        x    = 1"), (r'//\u0009c.Error("\u0009")', r'//    c.Error("\u0009")'), (r'"\u0009"', r'"\u0009"'), ("", "")])
def test_a_tab_is_a_blank_in_the_excerpt(line, shown):
    assert terminal_reports._snippet({"snippet": line}) == shown


def test_the_declaration_comes_first(tmp_path):
    fixture_repository(tmp_path / "repo", {"a.py": "x = total(1)\ny = total(2)\n", "z/z.py": "# total\n\n\ndef total(n):\n    return n\n"}, "Busca")
    found = retrieval.search_index(snapshot.inventory(tmp_path / "repo", "."), "total")["results"]
    assert (found[0]["path"], found[0]["start_line"], found[0]["declares"]) == ("z/z.py", 4, True) and not any("declares" in hit for hit in found[1:])
