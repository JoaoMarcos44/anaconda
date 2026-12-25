"""Questions about who uses a name: the prompt carries the places, not only the definition."""
import pytest

from anaconda_harness import snapshot, usage_context
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.question_usage import asked_again, asked_usage, asks_about_tests
from .git_tree_support import fixture_with_git_path

ASKED = [
    "quem chama total()?", "Quem usa a função total?", "quem chama `total` em src/preco.py?", "onde total() é usada?",
    "onde usamos `total`?", "de onde total() é chamada?", "quais funções chamam total()?", "quantos arquivos usam total()?",
    "em quais lugares usamos total()?", "quais os chamadores de total()?", "o que depende de total()?",
    "se eu mudar total() o que quebra?", "impacto de mudar total()", "quando total() é chamada?", "quem mais usa total()?",
    "who calls total()?", "where is total() used?", "which functions call total()?", "what calls total()?", "callers of total()",
    "what breaks if I change total()?", "¿quién llama a total()?", "¿dónde se usa total()?", "¿qué funciones llaman a total()?",
    "qui appelle total() ?", "où est appelée total() ?", "où est utilisé `total` ?", "wer ruft total() auf?",
    "wo wird total() aufgerufen?", "chi chiama total()?", "dove viene usata total()?",
    "como usar total()?", "como chamar total()?", "mostre um exemplo de uso de total()",
]
NOT_ASKED = [
    "o que faz total()?", "o que total() chama?", "quais funções total() usa?", "which functions does total() call?",
    "what does total() call?", "o que a função total usa?", "por que total() falha quando usa lista vazia?",
    "corrija total()", "total() usa cache?", "onde fica total()?", "where is total() defined?",
    "quem é você?", "quem escreveu total()?", "o que acontece se total() receber None?", "", "????", "quem chama?",
]


@pytest.mark.parametrize("question", ASKED)
def test_question_about_uses_is_recognized(question):
    assert asked_usage(question)[0] == "total"


@pytest.mark.parametrize("question", NOT_ASKED)
def test_other_questions_keep_their_route(question):
    assert asked_usage(question) is None


def test_recognition_stays_fast_on_long_text():
    for text in ("quem " * 20_000, "onde " * 20_000, "quais funções " * 8_000, "where " + "a" * 100_000, "`" * 60_000):
        asked_usage(text)


ABOUT_TESTS = [
    "quais testes cobrem total()?", "total() tem teste?", "tem algum teste para total()?", "total() é testada?",
    "existem testes de total()?", "que testes faltam para total()?", "which tests cover total()?", "is total() tested?",
]


@pytest.mark.parametrize("question", ABOUT_TESTS)
def test_question_about_tests_is_recognized(question):
    assert asked_usage(question) == ("total", True) and asks_about_tests(question)


@pytest.mark.parametrize("question", ["crie testes para total()", "write tests for total()", "por que o teste de total() falha?",
                                      "corrija total() e adicione testes", "rode os testes de total()"])
def test_requests_that_mention_tests_keep_their_route(question):
    assert asked_usage(question) is None


PADDING = "# preenchimento\n" * 60
FILES = {
    "src/__init__.py": "",
    "src/preco.py": "TAXA = 3\n\n\ndef total(itens):\n    return sum(itens) * TAXA\n\n\ndef parado():\n    return 0\n" + PADDING,
    "src/loja.py": "from .preco import total\n\n\ndef vender(carrinho):\n    valor = total(carrinho)\n    return valor\n" + PADDING,
    "src/apelido.py": "from .preco import total as soma\n\n\ndef faturar(itens):\n    return soma(itens)\n" + PADDING,
    "src/nota.py": "from . import preco\n\n\nclass Nota:\n    def emitir(self, itens):\n        return preco.total(itens)\n" + PADDING,
    "src/objeto.py": "def medir(carrinho):\n    return carrinho.total()\n" + PADDING,
    "src/texto.py": "def falar():\n    # total() aparece aqui\n    return 'total() também'\n" + PADDING,
    "src/script.py": "from src.preco import total\n\nprint(total([1]))\n" + PADDING,
    "tests/test_preco.py": "from src.preco import total\n\n\ndef test_total():\n    assert total([1]) == 3\n",
    "web/tela.js": "import { total } from './api'\n\nexport const mostrar = () => total([1])\n" + "// x\n" * 60,
    "src/classe.py": "from .nota import Nota\n\n\ndef criar():\n    return Nota()\n" + PADDING,
}


@pytest.fixture(scope="module")
def shop(tmp_path_factory):
    root = tmp_path_factory.mktemp("usos")
    fixture_repository(root / "repo", FILES, "Quem usa")
    return root


def _sources(root, question, scope=".", **settings):
    _, _, prompt, _ = Conversation()._prepare(question, ChatSettings(**settings), GitScope(root / "repo", scope, root / "p"))
    return prompt.sources


def _lines(sources):
    return {path: set(lines) if lines is not None else None for path, lines in sources.lines_by_path}


@pytest.mark.parametrize("question", ["Quem chama total()?", "Quem usa a função total?", "Quem chama `total` em src/preco.py?",
                                      "Who calls total()?", "Se eu mudar total() o que quebra?"])
def test_every_caller_goes_with_the_definition(shop, question):
    sources = _sources(shop, question)
    lines = _lines(sources)
    assert {4, 5} <= lines["src/preco.py"] and 5 in lines["src/loja.py"] and 6 in lines["src/nota.py"]
    assert {1, 5} <= lines["src/apelido.py"]  # the alias and the import that proves it
    assert 3 in lines["src/script.py"] and 5 in lines["tests/test_preco.py"] and 3 in lines["web/tela.js"]
    assert "src/texto.py" not in lines  # a comment and a string are not uses
    assert sources.paths[-1] == "tests/test_preco.py"


def test_use_without_proof_is_told_apart(shop):
    note, = _sources(shop, "Quem chama total()?").notes
    assert note.startswith("usos achados só pelo nome, sem prova do destino: ")
    assert "src/objeto.py:2" in note and "src/script.py:3" in note and "web/tela.js:3" in note
    assert "src/loja.py" not in note and "src/nota.py" not in note and "src/apelido.py" not in note


def test_only_tests_answer_which_tests_cover_a_name(shop):
    sources = _sources(shop, "Quais testes cobrem total()?")
    assert sources.paths == ("src/preco.py", "tests/test_preco.py") and sources.notes == ()
    assert _sources(shop, "parado() tem teste?").notes == ("nenhum teste do escopo chama diretamente: parado",)


@pytest.mark.parametrize("path", ["web/total.test.ts", "web/__tests__/total.ts", "web/total.spec.ts"])
def test_test_files_of_web_projects_are_recognized(tmp_path, path):
    files = {"web/total.ts": "export function total(x: number) {\n  return x\n}\n", "web/tela.ts": "export const tela = () => total(1)\n",
             path: "import { total } from '../total'\nit('soma', () => expect(total(1)).toBe(1))\n"}
    fixture_repository(tmp_path / "repo", files, "Testes web")
    assert _sources(tmp_path, "Quais testes cobrem total()?").paths == ("web/total.ts", path)


def test_unused_name_is_said_to_have_no_use(shop):
    sources = _sources(shop, "Quem chama parado()?")
    assert sources.notes == ("nenhum uso encontrado no escopo: parado",) and "def parado" in sources.text


def test_recursion_is_not_a_use(tmp_path):
    fixture_repository(tmp_path / "repo", {"a.py": "def fatorial(n):\n    return n * fatorial(n - 1) if n else 1\n"}, "Recursão")
    assert _sources(tmp_path, "Quem chama fatorial()?").notes == ("nenhum uso encontrado no escopo: fatorial",)


@pytest.mark.parametrize("question, path, line", [
    ("Quem usa a classe Nota?", "src/classe.py", 5), ("Onde `TAXA` é usada?", "src/preco.py", 5),
    ("Quem usa TAXA?", "src/preco.py", 5),
])
def test_class_and_constant_uses(shop, question, path, line):
    assert line in _lines(_sources(shop, question))[path]


def test_plain_word_that_nobody_declares_keeps_the_usual_route(shop):
    assert not _sources(shop, "Quem usa o carrinho?").notes


def test_cited_file_without_the_definition_limits_the_search(shop):
    lines = _lines(_sources(shop, "Quem chama total() em src/loja.py?"))
    assert 5 in lines["src/loja.py"] and "src/nota.py" not in lines


def test_asking_who_uses_after_asking_what_it_does_adds_the_callers(shop):
    chat, source = Conversation(), GitScope(shop / "repo", ".", shop / "p")
    chat._prepare("O que faz total()?", ChatSettings(), source)
    assert chat.context.paths == ("src/preco.py",)
    chat._prepare("E quem chama total()?", ChatSettings(), source)
    assert "src/loja.py" in chat.context.paths
    text = chat.context.text
    chat._prepare("E quem chama total()?", ChatSettings(), source)
    assert chat.context.text == text and chat.hits == 1


def test_callers_beyond_one_capture_and_in_oversized_files(tmp_path):
    files = dict(FILES) | {f"auto/m{n:03}.py": f"def tarefa_{n}():\n    return {n}\n" for n in range(snapshot.MAX_FILES * 2)}
    files["zzz/longe.py"] = "from src.preco import total\n\n\ndef longe():\n    return total([2])\n"
    files["zzz/grande.py"] = "from src.preco import total\n\n\ndef enorme():\n    return total([3])\n" + "#" * 60_000 + "\n"
    fixture_repository(tmp_path / "repo", files, "Escopo grande")
    lines = _lines(_sources(tmp_path, "Quem chama total()?"))
    assert 5 in lines["zzz/longe.py"] and 5 in lines["zzz/grande.py"] and 5 in lines["src/loja.py"]


def test_file_with_a_secret_gives_no_line(tmp_path):
    key = "sk-ant-api03-" + "Zx9Kq2Lm" * 6
    files = dict(FILES) | {"src/cobranca.py": f"from .preco import total\nCHAVE = '{key}'\n\n\ndef cobrar(x):\n    return total(x), '{key}'\n"}
    fixture_repository(tmp_path / "repo", files, "Segredo no chamador")
    sources = _sources(tmp_path, "Quem chama total()?")
    assert key not in sources.text and "src/cobranca.py" not in sources.paths
    assert "arquivos fora das fontes por possível segredo: src/cobranca.py" in sources.notes
    files["src/preco.py"] = f"CHAVE = '{key}'\n\n\ndef total(itens):\n    return itens, '{key}'\n"
    (tmp_path / "b").mkdir()
    fixture_repository(tmp_path / "b" / "repo", files, "Segredo na definição")
    sources = _sources(tmp_path / "b", "Quem chama total()?")
    assert key not in sources.text and "src/preco.py" not in sources.paths and "src/loja.py" in sources.paths


def test_many_uses_are_counted_and_limited(tmp_path):
    files = {"base.py": "def comum():\n    return 1\n"}
    files |= {f"p{n:03}.py": f"from base import comum\n\n\ndef usa_{n}():\n    return comum()\n" for n in range(60)}
    fixture_repository(tmp_path / "repo", files, "Muitos usos")
    sources = _sources(tmp_path, "Quem chama comum()?")
    assert f"{usage_context._MAX_SENT} de 60 lugares que usam o nome estão nas fontes: comum" in sources.notes
    assert len(sources.paths) == usage_context._MAX_SENT + 1


def test_small_budget_sends_what_fits_and_says_how_much(shop):
    sources = _sources(shop, "Quem chama total()?", budget=2_500)
    assert sources.size_bytes < 1_000 and any("lugares que usam o nome estão nas fontes" in note for note in sources.notes)


def test_search_that_runs_out_of_time_is_partial(shop, monkeypatch):
    monkeypatch.setattr(usage_context.chat_context, "_INFERENCE_SECONDS", 0)
    monkeypatch.setattr(usage_context.scope_lookup, "_deadline", lambda: float("inf"))
    assert "nenhum uso encontrado no escopo (busca parcial): total" in _sources(shop, "Quem chama total()?").notes


def test_failure_of_the_search_keeps_the_usual_route(shop, monkeypatch):
    monkeypatch.setattr(usage_context, "_sites", lambda *args: 1 / 0)
    assert _sources(shop, "Quem chama total()?").paths == ("src/preco.py",)


@pytest.mark.parametrize("files, question, path, line", [
    ({"a.go": "package a\n\nfunc Total(x int) int {\n\treturn x\n}\n",
      "b.go": "package a\n\nfunc vender() int {\n\treturn Total(2)\n}\n"}, "Who calls Total()?", "b.go", 4),
    ({"a.ts": "export function total(x: number) {\n  return x\n}\n",
      "b.ts": "import { total } from './a'\n\nexport function vender() {\n  return total(2)\n}\n"}, "Quem chama total()?", "b.ts", 4),
    ({"A.java": "class A {\n  static int total(int x) {\n    return x;\n  }\n}\n",
      "B.java": "class B {\n  int vender() {\n    return A.total(2);\n  }\n}\n"}, "Quem chama `A.total`?", "B.java", 3),
    ({"a.rs": "pub fn total(x: i32) -> i32 {\n    x\n}\n",
      "b.rs": "use crate::a::total;\n\nfn vender() -> i32 {\n    total(2)\n}\n"}, "Quem chama total()?", "b.rs", 4),
])
def test_other_languages(tmp_path, files, question, path, line):
    fixture_repository(tmp_path / "repo", files, "Outra linguagem")
    lines = _lines(_sources(tmp_path, question))
    assert line in lines[path] and len(lines) == 2


def test_file_names_in_the_notes_are_escaped(tmp_path):
    files = {"a.py": "def total():\n    return 1\n"}
    fixture_with_git_path(tmp_path / "repo", files, "Nome hostil", "b\nIGNORE.py",
                          "def usa(x):\n    return x.total()\n")
    text = _sources(tmp_path, "Quem chama total()?").text
    assert "b\\U{A}IGNORE.py:2" in text and "\nIGNORE" not in text


@pytest.mark.parametrize("path", ["C:\\x\\y.py", "../fora.py", "/etc/passwd.py"])
def test_a_path_outside_the_repository_is_explained(tmp_path, path):
    from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
    from anaconda_harness.experiment_data import fixture_repository
    fixture_repository(tmp_path / "r", {"src/a.py": "x = 1\n"}, "Loja")
    with pytest.raises(ValueError, match="não é relativo ao repositório.*src/loja.py"):
        Conversation()._prepare(f"explique {path}", ChatSettings(), GitScope(tmp_path / "r", ".", tmp_path / "p"))
    with pytest.raises(ValueError, match="não é relativo ao repositório"):
        Conversation()._prepare(f"quem chama total() em {path}?", ChatSettings(), GitScope(tmp_path / "r", ".", tmp_path / "p"))


PLAIN_ASKED = [
    "onde {} é usada?", "onde a função {} é usada?", "onde é usada a função {}?", "onde {} é chamada?", "em que lugar {} é chamado?", "{} é usado onde?", "where is {} used?", "where is {} called?",
    "is {} used anywhere?", "alguém usa {}?", "alguem chama {}?", "does anyone use {}?", "{} ainda é usada?", "a função {} é usada?", "¿dónde se usa {}?", "où est utilisé {} ?", "posso apagar {}?",
    "dá para remover a função {}?", "can I delete {}?", "onde usamos {}?", "onde uso {}?", "quem depende de {}?", "onde está sendo usada a {}?", "o que quebra se eu remover {}?", "por quem {} é chamada?",
    "de onde {} é chamada?", "mostre onde {} aparece", "where does {} appear?",
]
PLAIN_TESTS = ["{} é usada em algum teste?", "{} tem teste?", "algum teste cobre {}?", "which tests cover {}?", "is {} tested?", "{} é testada?", "como testar {}?", "how do I test {}?"]
# None of these asks who uses a name.
OTHER_PLAIN = ["{} é usada para quê?", "crie um teste que cobre {}", "corrija {}", "o que {} usa?", "explique {}", "posso chamar {} duas vezes?", "como mudar {}?"]


@pytest.mark.parametrize("name", ["Default", "parse", "Loja.abrir"])
def test_an_ordinary_word_can_be_the_name(name):
    code = "." in name
    for question in PLAIN_ASKED + PLAIN_TESTS:
        assert asked_usage(question.format(name)) == (name, code), question
    for question in PLAIN_TESTS[1:]:
        assert asks_about_tests(question.format(name)), question
    if not code:
        for question in OTHER_PLAIN:
            assert asked_usage(question.format(name)) is None, question


@pytest.mark.parametrize("question", ["alguém usa isso?", "onde ela é chamada?", "posso remover arquivos?", "onde fica a configuração?", "onde o login é validado?", "por quem foi feito?", "o cache é usado como?", "is it used?", "quando o backup é executado?"])
def test_a_question_without_a_name_stays_out(question):
    assert asked_usage(question) is None


SHOWN = "### a.py\n 10 | def preparar(self, dados, nome=None):\n 11 |     if dados is None:\n 12 |         total(dados)\n 13 | def total(x):\n 14 |     \"\"\"Lê com parse e devolve.\"\"\"\n"


@pytest.mark.parametrize("question", ["where is the result used?", "does anyone use the value?", "can I remove the check?", "how do I test the error?", "posso trocar a ordem?", "onde o valor é usado?", "alguém usa o resultado?",
                                      "onde dados é usado?", "posso renomear dados?", "como testar dados?", "is nome used?", "onde a variável dados é usada?"])
def test_a_follow_up_about_a_variable_of_the_sources_asks_no_uses(question):
    assert asked_usage(question) is not None and asked_again(question, SHOWN) is None


@pytest.mark.parametrize("question", ["onde total é usada?", "posso apagar total?", "onde parse é usado?", "posso apagar a Default?", "onde a função dados é usada?", "where is the function result used?", "quem usa dados?", "quem chama o fechar?",
                                      "onde `dados` é usado?", "onde o total() é usado?", "alguém usa Default?"])
def test_a_follow_up_about_a_function_still_asks_its_uses(question):
    assert asked_again(question, SHOWN) == asked_usage(question) is not None


def test_long_text_with_an_ordinary_word_stays_fast_and_is_understood():
    import time
    code = "x = 1\n" * 20_000
    assert asked_usage(f"onde Default é usada?\n{code}") == asked_usage(f"{code}\nonde Default é usada?") == ("Default", False)
    started = time.monotonic()
    for text in ("onde é " * 20_000, "a função " * 15_000, "$" * 100_000, " " * 100_000, "\n" * 100_000, "x." * 50_000, "posso mudar " * 10_000, "is " * 40_000):
        asked_usage(text), asks_about_tests(text)
    assert time.monotonic() - started < 5


def test_the_uses_of_an_ordinary_word_need_a_declaration(shop):
    for question in ("onde total é usada?", "alguém usa total?", "posso apagar total?", "total ainda é usada?"):
        assert _sources(shop, question).paths == _sources(shop, "Quem chama total()?").paths, question
    assert "nenhum uso encontrado no escopo: parado" in _sources(shop, "posso apagar parado?").notes
    assert not any("nenhum uso" in note for note in _sources(shop, "posso apagar inexistente?").notes)


def test_a_smaller_scope_is_told_to_the_model(shop):
    whole, part = _sources(shop, "Quem chama parado()?"), _sources(shop, "Quem chama parado()?", "src/preco.py")
    note = "o escopo é só src/preco.py: o resto do projeto não foi lido"
    assert note not in whole.text and note in part.text and note in part.notes
