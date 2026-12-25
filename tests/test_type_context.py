"""Questions about a class or another type send its declaration, not the files that write its name."""
import time

import pytest

from anaconda_harness import type_context
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.experiment_data import fixture_repository

CASES = [
    (".py", "import abc\n\n@marca\nclass Caixa(abc.ABC):\n    \"\"\"Guarda o dia.\"\"\"\n    taxa = 1\n\n    def fechar(self):\n        return 1\n\nx = 1\n", (3, 9)),
    (".java", "/** Guarda o dia. */\n@Final\npublic final class Caixa<T extends A>\n    extends Base {\n  int taxa;\n}\nclass Outra {}\n", (3, 6)),
    (".ts", "export interface Caixa extends Base {\n  taxa: number\n}\ntype Outra = 1\n", (1, 3)),
    (".ts", "export type Caixa =\n  | { taxa: 1 }\n  | { taxa: 2 };\ntype Outra = 1;\n", (1, 3)),
    (".go", "package a\n\ntype Caixa struct {\n\tTaxa int\n}\n\ntype Outra int\n", (3, 5)),
    (".go", "package a\n\ntype Caixa = map[string]int\n\ntype Outra int\n", (3, 3)),
    (".rs", "#[derive(Debug)]\npub struct Caixa(u8, u8);\nenum Outra { A }\n", (2, 2)),
    (".rs", "pub trait Caixa: Base\nwhere\n    Self: Sized,\n{\n    fn taxa(&self);\n}\n", (1, 6)),
    (".c", "typedef struct {\n    int taxa;\n} Caixa;\nstruct outra { int a; };\n", (1, 3)),
    (".c", "struct Caixa;\nstruct Caixa\n{\n    int taxa;\n};\nstruct Caixa *abrir(void);\n", (2, 5)),
    (".cc", "class API Caixa final : public Base {\n public:\n  int taxa;\n};\nclass Caixa;\n", (1, 4)),
    (".cs", "public sealed record Caixa(int Taxa);\npublic class Outra { }\n", (1, 1)),
    (".php", "<?php\nfinal class Caixa extends Base\n{\n    public $taxa;\n}\nclass Outra {}\n", (2, 5)),
    (".kt", "data class Caixa(\n  val taxa: Int,\n)\n\nclass Outra\n", (1, 3)),
    (".swift", "public struct Caixa: Codable {\n    let taxa: Int\n}\nenum Outra { case a }\n", (1, 3)),
    (".rb", "module Loja\n  class Caixa < Base\n    def taxa\n    end\n  end\n  class Outra; end\nend\n", (2, 5)),
]


def filler(suffix, lines=900):
    return ("# filler\n" if suffix in {".py", ".rb"} else "// filler\n") * lines


def asked(tmp_path, files, question, budget=32_000):
    if not (tmp_path / "repo").exists():
        fixture_repository(tmp_path / "repo", files, "Tipos")
    _, _, prompt, _ = Conversation()._prepare(question, ChatSettings(budget=budget), GitScope(tmp_path / "repo", ".", tmp_path / "p"))
    return prompt.sources


@pytest.mark.parametrize("suffix, source, lines", CASES)
def test_where_a_type_starts_and_ends(suffix, source, lines):
    assert [(item.first, item.last) for item in type_context.types("a" + suffix, source, "Caixa")] == [lines]


@pytest.mark.parametrize("suffix, source, lines", CASES)
@pytest.mark.parametrize("others", [3, 60])
def test_a_question_sends_the_type(tmp_path, suffix, source, lines, others):
    files = {f"z/caixa{suffix}": source + filler(suffix)}
    files |= {f"a/f{n:02}.py": f"def f{n}():\n    return Caixa  # usa\n" + filler(".py") for n in range(others)}
    found = asked(tmp_path, files, "o que é a classe Caixa?")
    assert found.paths == (f"z/caixa{suffix}",) and set(range(lines[0], lines[1] + 1)) - set(found.lines) <= {
        n for n, text in enumerate(source.split("\n"), 1) if not text.strip()}
    assert "filler" not in found.text and "Outra" not in found.text and found.size_bytes < 600


@pytest.mark.parametrize("question", ["o que é a classe Caixa?", "explique `Caixa`", "para que serve Caixa?", "how does the Caixa struct work?", "What is Caixa?",
                                      "¿qué es la clase Caixa?", "explique loja::Caixa", "o tipo `Caixa` guarda o quê?", "o que é a struct Caixa em z/caixa.go?"])
def test_ways_to_ask(tmp_path, question):
    files = {"z/caixa.go": "package a\n\n// Caixa guarda o dia.\ntype Caixa struct {\n\tTaxa int\n}\n" + filler(".go"), "b.go": "package a\n\nvar c Caixa\n" + filler(".go")}
    found = asked(tmp_path, files, question)
    assert found.paths == ("z/caixa.go",) and "guarda o dia" in found.text and "Taxa int" in found.text and found.size_bytes < 400


def test_the_methods_of_go_and_rust_come_with_the_type(tmp_path):
    go = "package a\n\ntype Caixa struct {\n\ttaxa int\n}\n\nfunc (c *Caixa) Fechar() int {\n\treturn c.taxa\n}\n\nfunc solta() int {\n\treturn 9\n}\n"
    found = asked(tmp_path, {"a.go": go + filler(".go")}, "explique `Caixa`")
    assert "return c.taxa" in found.text and "return 9" not in found.text


def test_a_long_type_keeps_fields_and_signatures(tmp_path):
    methods = "".join(f"  int m{n}(int a) {{\n" + f"    a += {n}; // corpo {n}\n" * 40 + "    return a;\n  }\n" for n in range(30))
    source = "/**\n * Resumo do tipo.\n" + " * detalhe\n" * 60 + " */\n@Marca\nclass Caixa {\n  int taxa;\n" + methods + "  int curta() {\n    return 7;\n  }\n}\n"
    found = asked(tmp_path, {"Caixa.java": source, "b.go": filler(".go")}, "o que é a classe Caixa?")
    assert "Resumo do tipo." in found.text and "@Marca" in found.text and "int taxa;" in found.text and found.text.count("detalhe") < 15
    assert all(f"int m{n}(int a) {{" in found.text for n in range(30)) and "return 7;" in found.text and "corpo 29" not in found.text
    assert found.size_bytes < 9_000 and found.notes == ("tipo longo, métodos fora das fontes ou só pela assinatura: Caixa",)


def test_homonyms_and_crowds(tmp_path):
    files = {f"p{n:02}/a.kt": f"class Caixa {{\n  val taxa = {n}00\n}}\n" + filler(".kt", 900) for n in range(9)}
    few = asked(tmp_path, dict(list(files.items())[:3]), "o que é a classe Caixa?")
    assert len(few.paths) == 3 and few.notes == ("3 definições com o mesmo nome (cite o arquivo para escolher uma): Caixa",)
    (tmp_path / "b").mkdir()
    many = asked(tmp_path / "b", files, "o que é a classe Caixa?")
    assert len(many.paths) == 6 and many.notes[0].startswith("nome com 9 definições")


def test_an_extension_comes_after_the_declaration(tmp_path):
    files = {"a.swift": "extension Caixa {\n    func total() -> Int { 2 }\n}\n" + filler(".swift"), "z/b.swift": "struct Caixa {\n    let taxa = 1\n}\n" + filler(".swift")}
    found = asked(tmp_path, files, "o que é a struct Caixa?")
    assert found.paths == ("z/b.swift", "a.swift") and "filler" not in found.text


def test_a_type_and_a_function_of_the_question(tmp_path):
    files = {"a.cs": "class Caixa {\n  int taxa;\n}\n" + filler(".cs"), "b.cs": "class Loja {\n  int somar_tudo() {\n    return 5;\n  }\n}\n" + filler(".cs")}
    found = asked(tmp_path, files, "como `Caixa` se liga a `somar_tudo`?")
    assert "int taxa;" in found.text and "return 5;" in found.text and "filler" not in found.text


def test_a_function_first_keeps_its_own_route(tmp_path):
    files = {"a.py": "class Caixa:\n    taxa = 1\n\n\ndef somar_tudo(itens):\n    return sum(itens)\n" + filler(".py")}
    found = asked(tmp_path, files, "`somar_tudo` usa `Caixa`?")
    assert "return sum(itens)" in found.text


@pytest.mark.parametrize("question", ["o que faz fechar?", "explique fechar", "what does fechar do?", "como funciona o fechar?"])
@pytest.mark.parametrize("others", [3, 60])
def test_a_function_without_parentheses(tmp_path, question, others):
    files = {f"a/f{n:02}.go": f"package a\n\nfunc F{n}() int {{\n\treturn {n}\n}}\n" + filler(".go") for n in range(others)}
    files["z.go"] = "package a\n\nfunc fechar() int {\n\treturn 77\n}\n" + filler(".go")
    found = asked(tmp_path, files, question)
    assert found.paths == ("z.go",) and "return 77" in found.text and "filler" not in found.text


@pytest.mark.parametrize("question", ["explique o projeto", "o que é isso?", "O Python é usado aqui?", "Conte sobre o ANACONDA."])
def test_ordinary_words_name_nothing(tmp_path, question):
    files = {f"f{n}.go": f"package a\n\nfunc F{n}() int {{\n\treturn {n}\n}}\n" + filler(".go", 400) for n in range(3)}
    found = asked(tmp_path, files, question)
    assert len(found.paths) == 3 and not found.notes


def test_a_secret_blocks_the_type(tmp_path):
    files = {"a.go": "package a\n\ntype Caixa struct {\n\tk string\n}\n// ghp_" + "a1B2" * 9 + "\n" + filler(".go"), "b.go": filler(".go")}
    with pytest.raises(ValueError, match="segredo"):
        asked(tmp_path, files, "o que é a struct Caixa?")


def test_the_budget_holds(tmp_path):
    source = "struct Caixa {\n" + "".join(f"    int campo_{n:03};\n" for n in range(400)) + "};\n"
    found = asked(tmp_path, {"a.h": source, "b.c": filler(".c")}, "o que é a struct Caixa?", budget=2_600)
    assert found.size_bytes <= 2_600 and "campo_000" in found.text


@pytest.mark.parametrize("suffix", [".go", ".rs", ".java", ".ts", ".c", ".rb", ".kt", ".swift"])
@pytest.mark.parametrize("piece", ["class a ", "type a =\n", "struct a\n", "struct a {\n", "} a;\n", "class a(\n", "type a = {", "module a\n", "extension a ", "class a:\n"])
def test_hostile_sources_stay_fast(suffix, piece):
    source = piece * (120_000 // len(piece))
    started = time.monotonic()
    type_context.types("x" + suffix, source, "a")
    assert time.monotonic() - started < 5


@pytest.mark.parametrize("piece", ["classe ", "o que é a ", "A ", "`A` ", "tipo A::", "explique a ", "what is "])
def test_hostile_questions_stay_fast(piece):
    started = time.monotonic()
    type_context.asked(piece * 20_000)
    assert time.monotonic() - started < 3


def test_the_attributes_of_a_long_type_stay(tmp_path):
    body = "        a += 1; // corpo\n" * 60
    methods = "".join(f"    [Authorize(Roles = \"r{n}\")]\n    public int M{n}(int a) {{\n{body}        return a;\n    }}\n" for n in range(12))
    source = "[Route(\"caixa\")]\npublic class Caixa {\n    // nota\n    int taxa;\n" + methods + "}\n"
    found = asked(tmp_path, {"Caixa.cs": source, "b.go": filler(".go")}, "o que é a classe Caixa?")
    assert "[Route(" in found.text and found.text.count("[Authorize(") == 12 and "// nota" not in found.text and found.size_bytes < 9_000
    rust = "pub struct Conta(u8);\n\nimpl Conta {\n    #[must_use]\n    pub fn abrir(&self) -> u8 {\n        self.0\n    }\n}\n"
    (tmp_path / "r").mkdir()
    assert "#[must_use]" in asked(tmp_path / "r", {"a.rs": rust + filler(".rs")}, "explique `Conta`").text


@pytest.mark.parametrize("question", ["How does the session expire?", "how does a session expire?", "explain the session expiration",
                                      "como funciona a session do login?", "¿qué hace la session cuando expira?"])
def test_an_ordinary_word_after_an_article_is_not_a_function(tmp_path, question):
    files = {"tests/client.py": "class Client:\n    def session(self):\n        return 77\n" + filler(".py"),
             "app/session.py": "def expire(login):\n    return login + 88\n" + filler(".py", 300)}
    found = asked(tmp_path, files, question)
    assert "app/session.py" in found.paths and "return login + 88" in found.text


@pytest.mark.parametrize("question", ["what does session return?", "how does session handle the login?", "o que faz session quando expira?", "como funciona o session?"])
def test_a_bare_name_inside_a_longer_question(tmp_path, question):
    files = {"z.go": "package a\n\nfunc session() int {\n\treturn 77\n}\n" + filler(".go")}
    files |= {f"a/f{n}.go": f"package a\n\nfunc F{n}() int {{\n\treturn {n}\n}}\n" + filler(".go") for n in range(3)}
    found = asked(tmp_path, files, question)
    assert found.paths == ("z.go",) and "return 77" in found.text and "filler" not in found.text


@pytest.mark.parametrize("where, wanted", [("tests/conftest.py", "app/cliente.py"), ("app/fabrica.py", "app/fabrica.py")])
def test_a_word_after_an_article_that_only_the_tests_declare(tmp_path, where, wanted):
    files = {where: "def client():\n    return 77\n" + filler(".py"),
             "app/cliente.py": "class Cliente:\n    def abrir(self, client):\n        return client + 88\n" + filler(".py", 300)}
    found = asked(tmp_path, files, "como funciona o client?")
    assert (wanted in found.paths) and (found.paths == (wanted,)) == (where == wanted)
    bare = asked(tmp_path, files, "o que faz client?")
    assert bare.paths == (where,) and "return 77" in bare.text


def test_a_word_after_an_article_with_many_functions_is_an_ordinary_one(tmp_path):
    files = {f"app/m{n}.py": f"class M{n}:\n    def path(self):\n        return {n}\n" + filler(".py", 300) for n in range(9)}
    files["app/path.py"] = "# o path de cada pedido\ndef montar(path):\n    return path + 88\n" + filler(".py", 300)
    ordinary = asked(tmp_path, files, "como funciona o path?", budget=200_000)
    assert "return path + 88" in ordinary.text and not ordinary.notes and len(ordinary.paths) == 10
    assert asked(tmp_path, files, "o que faz path?").notes[0].startswith("nome com 9 definições")


def test_only_a_file_that_declares_the_class_is_parsed(monkeypatch):
    parsed = []
    original = type_context.parse_source
    monkeypatch.setattr(type_context, "parse_source", lambda source: parsed.append(source) or original(source))
    for source in ("def abrir(caixa):\n    return caixa.classe\n", "class Outra:\n    caixa = 1\n", "class caixaforte: pass\n", "subclass caixa\n"):
        assert type_context.types("a.py", source, "caixa") == []
    assert not parsed
    for source in ("class caixa: pass\n", "class\tcaixa(A): pass\n", "class \\\n  caixa: pass\n", "if 1:\n    class  caixa[T]: pass\n"):
        assert [item.name for item in type_context.types("a.py", source, "caixa")] == ["caixa"]
    assert len(parsed) == 4


@pytest.mark.parametrize("question", ["How does error handling work?", "Explain error validation", "What is error management?", "what does error parsing do?",
                                      "how does error storage work?", "Explique error handling", "O que é error matching?", "explique error do login"])
def test_the_first_word_of_a_longer_noun_is_not_a_function(question):
    assert type_context.implied(question) == ()


@pytest.mark.parametrize("question", ["what does error return?", "how does error handle a login?", "how does error actually work?", "what does error implement?",
                                      "explain error and login", "what is error used for?", "explique error por favor", "o que faz error com um login?",
                                      "o que faz a função error?", "what does the error function do?"])
def test_a_name_with_more_of_the_question_after_it(question):
    assert type_context.implied(question)[0] == "error"


def test_a_question_about_a_longer_noun_keeps_the_files_about_it(tmp_path):
    files = {"tests/client.py": "def error():\n    return 77\n" + filler(".py"),
             "app/handling.py": "def handling_of_error(login):\n    return login + 88\n" + filler(".py", 300)}
    found = asked(tmp_path, files, "How does error handling work?")
    assert "app/handling.py" in found.paths and "return login + 88" in found.text


def talk(tmp_path, files, *questions):
    fixture_repository(tmp_path / "repo", files, "Conversa")
    conversation = Conversation()
    for question in questions:
        prompt = conversation._prepare(question, ChatSettings(budget=32_000), GitScope(tmp_path / "repo", ".", tmp_path / "p"))[2]
        conversation.approved = True
        conversation.history.append((question, "ok"))
    return prompt.sources, len(conversation.history)


@pytest.mark.parametrize("question", ["o que é a classe Caixa?", "e o que é a struct Caixa?", "what is the Caixa struct?" , "explique `Caixa`"])
def test_a_follow_up_about_another_type(tmp_path, question):
    files = {"a.go": "package a\n\nfunc abrir() int {\n\treturn 77\n}\n" + filler(".go"), "z/caixa.go": "package a\n\ntype Caixa struct {\n\tTaxa int\n}\n" + filler(".go")}
    found, turns = talk(tmp_path, files, "explique `abrir`", question)
    assert found.paths == ("z/caixa.go",) and "Taxa int" in found.text and turns == 1  # other sources start another conversation


def test_a_follow_up_about_nothing_new_keeps_the_sources(tmp_path):
    files = {"a.go": "package a\n\nfunc abrir() int {\n\treturn 77\n}\n" + filler(".go"), "z/caixa.go": "package a\n\ntype Caixa struct {\n\tTaxa int\n}\n" + filler(".go")}
    for number, question in enumerate(("que tipo de erro ela dá?", "tem algum módulo grande?", "e a classe Inexistente?", "e `inexistente`?")):
        (tmp_path / str(number)).mkdir()
        found, turns = talk(tmp_path / str(number), files, "explique `abrir`", question)
        assert found.paths == ("a.go",) and "return 77" in found.text and turns == 2


@pytest.mark.parametrize("first", ["o que este projeto faz?", "explique `abrir`"])
def test_a_follow_up_about_a_function_of_a_large_file(tmp_path, first):
    large = "def fechar_o_dia(caixa):\n    return caixa + 88\n" + "# filler\n" * 14_000
    files = {"a.py": "def abrir():\n    return 77\n" + filler(".py"), "z.py": large} | {f"m{n}.py": f"def m{n}():\n    return {n}\n" for n in range(9)}
    found, _ = talk(tmp_path, files, first, "e `fechar_o_dia`?")
    assert found.paths == ("z.py",) and "return caixa + 88" in found.text and "filler" not in found.text


BARE = [
    "qual a complexidade de {}?", "tem bug em {}?", "quais parâmetros {} recebe?", "o que {} retorna?", "{} pode falhar?", "{} trata erros?", "{} está correta?", "{} é thread-safe?", "is {} safe?",
    "por que {} é lenta?", "o que acontece quando {} falha?", "onde fica {}?", "onde está definida {}?", "onde {} está definida?", "where is {} defined?", "simplifique {}", "revise {}", "documente {}",
    "que fait {} ?", "was macht {}?", "a função {} retorna o quê?",
]


@pytest.mark.parametrize("name", ["Fechar", "fechar"])
def test_an_ordinary_word_in_the_place_of_a_name(tmp_path, name):
    source = f"package a\n\nfunc {name}(n int) int {{\n\treturn n + 77\n}}\n" + filler(".go")
    files = {"z/caixa.go": source} | {f"a/f{n:02}.go": f"package a\n\nfunc F{n}() int {{\n\treturn {n}\n}}\n// complexidade parâmetros recebe falha\n" + filler(".go") for n in range(40)}
    for question in BARE:
        found = asked(tmp_path, files, question.format(name))
        assert found.paths == ("z/caixa.go",) and "return n + 77" in found.text, question


SUBJECTS = {  # what else has the name of the function `sessao`
    "a file": {"a/caixa.py": "class Caixa:\n    def sessao(self):\n        return 77\n", "b/_sessao.py": "def abrir_sessao():\n    return 5  # sessao falha\n"},
    "a type": {"a/caixa.py": "def sessao():\n    return 77\n", "b/tipos.py": "class Sessao:\n    def abrir(self):\n        return 5  # sessao falha\n"},
    "a property": {"a/caixa.py": "class Caixa:\n    @property\n    def sessao(self):\n        return 77\n\n    @sessao.setter\n    def sessao(self, valor):\n        self.valor = valor\n", "b/abrir.py": "def abrir(sessao):\n    return 5  # sessao falha, sessao\n"},
    "an example": {"examples/caixa.py": "def sessao():\n    return 77\n", "b/abrir.py": "def abrir(sessao):\n    return 5  # sessao falha, sessao\n"},
    "a file with a secret": {"a/caixa.py": "def sessao():\n    return 77\n\napi_key = 'fixture-sensitive-1234'\n", "b/abrir.py": "def abrir(sessao):\n    return 5  # sessao falha, sessao\n"},
}


@pytest.mark.parametrize("other", SUBJECTS)
@pytest.mark.parametrize("question", ["por que sessao falha?", "sessao pode falhar?", "is sessao safe?", "onde fica sessao?", "tem bug em sessao?"])
def test_a_word_that_is_also_a_subject_keeps_the_files_about_it(tmp_path, other, question):
    files = {path: source + filler(".py") for path, source in SUBJECTS[other].items()} | {f"z/f{n:02}.py": "x = 1\n" + filler(".py") for n in range(40)}
    assert "return 5" in asked(tmp_path, files, question).text


def test_the_function_of_the_file_with_its_name_is_still_the_answer(tmp_path):
    files = {"a/sessao.py": "def sessao():\n    return 77\n" + filler(".py"), "b/caixa.py": "class Caixa:\n    def sessao(self):\n        return 78\n" + filler(".py")} | {
        f"z/f{n:02}.py": "x = 1  # sessao falha\n" + filler(".py") for n in range(40)}
    found = asked(tmp_path, files, "por que sessao falha?")
    assert found.paths == ("a/sessao.py", "b/caixa.py") and "return 77" in found.text


@pytest.mark.parametrize("question", ["isso pode falhar?", "ela está correta?", "onde fica isso?", "por que isso é lento?", "is it safe?", "tudo está certo?", "revise tudo", "código é bom?", "e agora?", "what about this?"])
def test_a_pronoun_is_no_name(question):
    assert type_context.bare_names(question) == ()


def test_a_word_that_no_function_has_keeps_the_route(tmp_path):
    files = {"a/rede.py": "def abrir(rede):\n    return rede + 5  # falha\n" + filler(".py")} | {f"b/f{n:02}.py": "x = 1\n" + filler(".py") for n in range(40)}
    assert "return rede + 5" in asked(tmp_path, files, "por que rede falha?").text


@pytest.mark.parametrize("text, held", [("3|func Abrir(n int) {", True), ("3|\tx := Abrir(n)", False), ("3|\tif Abrir != nil {", True), ("func Abrir(n int) {", False), ("3|\tx.Abrir = 1", False), ("3|class Abrir:", True), ("", False), ("3|" + "Abrir" * 900, False)])
def test_what_the_sources_already_have(text, held):
    assert type_context._in_the_sources("Abrir", text) == held


GO = {"caixa.go": "package a\n\nfunc Abrir(n int) int {\n\terro := n\n\tFechar(n)\n\treturn erro + 11\n}\n" + filler(".go"), "outro.go": "package a\n\nfunc Fechar(n int) int {\n\treturn n + 77\n}\n" + filler(".go"),
      "mais.go": "package a\n\nfunc somar(n int) int {\n\treturn n + 88\n}\n\nfunc erro() int {\n\treturn 99\n}\n" + filler(".go")} | {f"f{n:02}.go": "package a\n" + filler(".go") for n in range(40)}


@pytest.mark.parametrize("question, value", [("e o que faz Fechar?", 77), ("e Fechar?", 77), ("what about Fechar?", 77), ("explique Fechar", 77), ("agora explique somar", 88), ("qual a complexidade de somar?", 88), ("onde está definida somar?", 88),
                                             ("mas Fechar retorna o quê?", 77), ("Fechar pode falhar?", 77)])
def test_a_follow_up_moves_to_the_function_that_it_names(tmp_path, question, value):
    sources, turns = talk(tmp_path, GO, "o que faz Abrir?", question)
    assert f"+ {value}" in sources.text and turns == 1


@pytest.mark.parametrize("question", ["onde o erro é usado?", "where is the erro used?", "posso remover o erro?", "onde erro é usado?", "como testar o erro?"])
def test_a_follow_up_about_the_uses_of_a_variable_keeps_the_sources(tmp_path, question):
    sources, turns = talk(tmp_path, GO, "o que faz Abrir?", question)
    assert "erro + 11" in sources.text and "return 99" not in sources.text and turns == 2


def test_a_follow_up_about_the_uses_of_a_function_moves_to_them(tmp_path):
    sources, turns = talk(tmp_path, GO, "o que faz Abrir?", "onde Fechar é usada?")
    assert "+ 77" in sources.text and "Fechar(n)" in sources.text and turns == 1


@pytest.mark.parametrize("question", ["explique erro", "por que erro é nil?", "e o somar?", "somar pode falhar?", "e se n for zero?", "explique melhor", "explique o retorno", "o que retorna?", "e agora?", "Abrir pode falhar?", "explique config", "o que faz Abrir mesmo?"])
def test_any_other_follow_up_keeps_the_sources(tmp_path, question):
    sources, turns = talk(tmp_path, GO, "o que faz Abrir?", question)
    assert "erro + 11" in sources.text and turns == 2
