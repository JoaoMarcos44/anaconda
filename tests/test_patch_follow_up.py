"""`corrija isso` after a question about a function prepares a patch for that function."""
import json
import time

import pytest

from anaconda_harness import codex, development_flow, ledger, patch_follow_up, patch_ui, terminal
from anaconda_harness.display import Cancelled
from anaconda_harness.experiment_data import fixture_repository

ORDERS = ["corrija isso", "corrija", "corrija o bug", "corrija esse bug", "refatore ela", "adicione testes para ela", "adicione testes", "melhore isso", "aplique isso", "pode aplicar", "faça isso", "pode corrigir?", "corrija os problemas",
          "implemente a sugestão", "sim, corrija", "documente ela", "otimize ela", "fix it", "fix this bug", "add tests for it", "apply it", "renomeie ela para abrir", "simplifique essa função", "adicione docstrings nela",
          "faça a mudança que você sugeriu", "corrija os dois problemas", "corrija o bug sem mudar a assinatura", "adicione um parâmetro timeout nela", "coloque cache nessa função", "crie testes unitários",
          "refatore essa função para usar um dicionário", "ok, pode corrigir", "corrija tudo isso", "aplique as mudanças", "corrija o primeiro problema", "can you fix it?", "please refactor this function",
          "escreva um teste para essa função", "melhore esse código", "resolva isso por favor", "corrija todos os erros", "adicione tratamento de erro", "agora corrija", "faz isso pra mim"]
OTHERS = ["o que faz ela?", "corrija o login", "corrija total()", "refatore New", "refatore src/a.py", "melhore a mensagem", "mude para async", "adicione um botão de login", "crie um projeto novo", "explique isso", "como corrijo isso?",
          "por que isso falha?", "me explique de novo", "isso está errado", "corrija o erro de login", "adicione cache na busca", "quem chama ela?", "não corrija isso", "traduza isso", "resuma isso", "compare com New", "obrigado",
          "faça um resumo", "crie um teste para New", "melhore o desempenho da busca", "faça uma tabela", "liste os problemas", "mostre o código", "do you know it?", "faça uma lista disso", "crie uma documentação",
          "escreva um email sobre isso", "escreva um email para ela", "corrija meu português", "adicione um exemplo", "make a list", "make sense?", "edite o texto acima", "faça um diagrama dela", "", "/implementar isso", "corrija isso " * 40]


# Each one asks something, or says how the answer has to be.
QUESTIONS = ["corrigir isso é difícil?", "corrigir isso é difícil", "mudar isso quebra algo?", "remover isso quebra algo", "refatorar ela vale a pena?", "remover ela é seguro?", "faz isso sentido?", "trocar isso por um set ajuda?",
             "fix it or leave it?", "do these functions share state?", "melhore o nome dela?", "resolve isso pra mim: por que ela é lenta?", "aplicar isso em produção é seguro?"]
ANSWERS = ["faça isso em português", "escreva isso em inglês", "melhore isso com um exemplo", "make this simpler to understand", "do that again but shorter", "faça isso de novo", "simplifique isso para um leigo", "documente isso em um parágrafo",
           "document it in one paragraph", "comente isso", "comente essa função", "comment on this", "aplica isso ao meu caso", "apply this to my case: we use queues", "reescreva isso em go", "escreva isso em Rust", "resolva isso passo a passo",
           "write it as a poem", "faça isso para n=5", "escreva isso de forma mais simples"]
MORE_ORDERS = ["corrija isso e adicione testes", "poderia refatorar essa função?", "could you add error handling?", "corrija isso de novo", "fix it again", "quero que você corrija isso?", "remova o código duplicado dela", "mude o retorno dela para None",
               "comente o código dela", "aplique isso no código", "refatore isso sem mudar o comportamento"]


@pytest.mark.parametrize("text", QUESTIONS + ANSWERS)
def test_a_question_and_the_form_of_the_answer_stay_in_the_chat(text):
    assert not patch_follow_up.asks(text)


@pytest.mark.parametrize("text", MORE_ORDERS)
def test_an_order_with_more_words(text):
    assert patch_follow_up.asks(text)


@pytest.mark.parametrize("text", ORDERS)
def test_an_order_about_the_subject(text):
    assert patch_follow_up.asks(text)


@pytest.mark.parametrize("text", OTHERS)
def test_a_text_with_its_own_subject_or_no_work_on_the_code(text):
    assert not patch_follow_up.asks(text)


def test_long_text_stays_fast():
    started = time.monotonic()
    for word in ("corrija ", "sim ", "corrija o ", "adicione um ", "isso ", "a ", ",", "o a ", "corrija testes ", "e ", "pode "):
        patch_follow_up.asks((word * 300)[:300])
        patch_follow_up.asks(("corrija " + word * 300)[:300])
    assert time.monotonic() - started < 2


FILES = {"loja/__init__.py": "", "loja/preco.py": "def total(itens):\n    return sum(itens)\n\n\ndef desconto(v, p):\n    return v - v * p / 100\n", "loja/caixa.py": "from loja.preco import desconto\n\n\ndef vender(v):\n    return desconto(v, 10)\n",
         "tests/__init__.py": "", "tests/test_total.py": "from loja.preco import total\n\n\ndef test_total():\n    assert total([1]) == 1\n", "README.md": "# Loja\n"}
BUG = "Sim. `desconto` (loja/preco.py:6) aceita uma porcentagem acima de 100."


class Console:
    """A session whose provider answers `answers` in order, and whose person types `typed` in the confirmations."""

    def __init__(self, tmp_path, monkeypatch, files, answers, typed="sim"):
        fixture_repository(tmp_path / "repo", files, "Base")
        self.sent, self.typed, queue = [], [], iter(answers)

        def complete(prompt, model, blue=False, **options):
            self.sent.append((prompt, options.get("schema") is not None))
            if (execution := options.get("execution")) is not None:
                execution.update(requested_model=model, observed_models=[], identity_status="not_reported", provider_calls=1)
            return next(queue), {"input_tokens": 1, "output_tokens": 1}

        def ask(question, *_args, **_kwargs):
            self.typed.append(question)
            return typed
        monkeypatch.setattr(codex, "complete", complete)
        monkeypatch.setattr(terminal, "client_present", lambda _provider: True)
        monkeypatch.setattr(patch_ui.console_ui, "ask", ask)
        monkeypatch.setattr(terminal, "_confirm_send", lambda: True)
        self.session = terminal.Session(repo=tmp_path / "repo", data_dir=tmp_path / "p")
        self.session.use_sources = True


def proposal(files=("loja/preco.py",)):
    return json.dumps({"justificativa": "Ok", "arquivos_tocados": list(files), "testes_novos": [], "riscos": [], "patch": ""})


def test_the_function_of_the_conversation_is_the_target(tmp_path, monkeypatch, capsys):
    console = Console(tmp_path, monkeypatch, FILES, [BUG, proposal()])
    console.session.execute("tem algum bug em desconto()?")
    capsys.readouterr()
    console.session.execute("corrija isso")
    out, (prompt, patch) = capsys.readouterr().out, console.sent[1]
    assert patch and "TARGET: loja/preco.py" in prompt and "TARGET: loja/caixa.py" not in prompt and "Operator request:\ncorrija isso\n" in prompt
    assert "The request is about desconto (loja/preco.py)" in prompt and "Last question: tem algum bug em desconto()?" in prompt and BUG in prompt and "(RED)" in prompt
    assert "desconto (loja/preco.py)" in out and f"{len(BUG.encode())} bytes" in out and len(ledger.patches(tmp_path / "p")) == 1


def test_tests_and_refactorings_say_what_the_tests_prove(tmp_path, monkeypatch, capsys):
    console = Console(tmp_path, monkeypatch, FILES, [BUG, proposal(), proposal()])
    console.session.execute("o que faz desconto()?")
    console.session.execute("adicione testes para ela")
    assert "new tests, which must pass on the current code" in capsys.readouterr().out and "The request asks only for tests" in console.sent[1][0]
    console.session.execute("refatore ela")
    assert "which must pass before and after the patch" in capsys.readouterr().out and "The request keeps the current behavior" in console.sent[2][0]


def test_a_question_about_the_subject_is_answered_and_goes_as_it_was_typed(tmp_path, monkeypatch):
    questions = ["remover isso quebra algo?", "faça isso em português", "remover desconto quebra algo?", "faça uma tabela de desconto"]
    console = Console(tmp_path, monkeypatch, FILES, [BUG, *["Certo."] * len(questions)])
    console.session.execute("o que faz desconto()?")
    for question in questions:
        console.session.execute(question)
        prompt, patch = console.sent[-1]
        assert not patch and json.loads(prompt.splitlines()[-1])["content"] == question
    assert len(console.sent) == 1 + len(questions) and not ledger.patches(tmp_path / "p")


def test_enter_sends_nothing(tmp_path, monkeypatch):
    console = Console(tmp_path, monkeypatch, FILES, [BUG], typed="")
    console.session.execute("tem algum bug em desconto()?")
    with pytest.raises(Cancelled):
        console.session.execute("corrija isso")
    assert len(console.sent) == 1 and not ledger.patches(tmp_path / "p")


def test_without_a_subject_the_files_of_the_answer_are_the_targets(tmp_path, monkeypatch):
    console = Console(tmp_path, monkeypatch, FILES, ["Há dois: loja/preco.py:6 e `caixa.py`. Veja tests/test_total.py e nada.py.", proposal()])
    console.session.execute("tem algum bug no projeto?")
    console.session.execute("corrija os dois problemas")
    prompt = console.sent[1][0]
    assert "TARGET: loja/preco.py" in prompt and "TARGET: loja/caixa.py" in prompt and "TARGET: tests/test_total.py" not in prompt


@pytest.mark.parametrize("question, answer", [("tem algum bug no projeto?", "Nenhum."), ("oi", "Olá!")])
def test_without_a_target_the_chat_answers(tmp_path, monkeypatch, question, answer):
    console = Console(tmp_path, monkeypatch, FILES, [answer, "Certo."])
    console.session.execute(question)
    console.session.execute("corrija isso")
    assert [patch for _, patch in console.sent] == [False, False]


def test_without_sources_the_chat_answers(tmp_path, monkeypatch):
    console = Console(tmp_path, monkeypatch, FILES, ["Olá!", "Certo."])
    console.session.use_sources = False
    console.session.execute("oi")
    console.session.execute("melhore isso")
    assert [patch for _, patch in console.sent] == [False, False] and not ledger.patches(tmp_path / "p")


def test_a_possible_secret_in_the_conversation_stays_out(tmp_path, monkeypatch):
    console = Console(tmp_path, monkeypatch, FILES, ["ok", proposal()])
    console.session.execute("o que faz desconto()?")
    console.session.chat.history[-1] = ("o que faz desconto()?", "Use password = 'hunter2hunter2-xyz'")
    console.session.execute("corrija isso")
    assert "hunter2" not in console.sent[1][0] and "Last answer" not in console.sent[1][0] and "TARGET: loja/preco.py" in console.sent[1][0]


def test_a_long_answer_is_cut(tmp_path, monkeypatch):
    console = Console(tmp_path, monkeypatch, FILES, ["linha comum\n" * 3_000, proposal()])
    console.session.execute("o que faz desconto()?")
    console.session.execute("corrija isso")
    assert console.sent[1][0].count("linha comum") < 700


def test_a_project_without_python_gets_the_code_in_the_chat(tmp_path, monkeypatch, capsys):
    files = {"a.go": "package a\n\nfunc Abrir(n int) int {\n\treturn n + 11\n}\n"}
    console = Console(tmp_path, monkeypatch, files, ["Sim.", "Troque.", "Troque.", "x"])
    console.session.execute("tem bug em Abrir?")
    console.session.execute("corrija isso")
    capsys.readouterr()
    console.session.execute("corrija o erro em a.go")
    assert "this project has no Python files. The request goes as a question" in capsys.readouterr().out
    assert [patch for _, patch in console.sent] == [False, False, False] and "n + 11" in console.sent[2][0]
    with pytest.raises(ValueError, match="no Python files. Write the request without /implement"):
        console.session.execute("/implementar refatore Abrir")
    console.session.execute("/implementar --previa refatore Abrir")
    assert "Write the request without /implement" in capsys.readouterr().out and len(console.sent) == 3 and not ledger.patches(tmp_path / "p")


def test_an_ordinary_word_that_the_project_declares_is_a_name(tmp_path, monkeypatch):
    console = Console(tmp_path, monkeypatch, FILES, [proposal(), "Certo."])
    console.session.execute("refatore desconto")
    assert console.sent[0][1] and "TARGET: loja/preco.py" in console.sent[0][0]
    console.session.execute("refatore mensagem")
    assert not console.sent[1][1]


def test_a_document_goes_without_a_test(tmp_path, monkeypatch, capsys):
    diff = "diff --git a/README.md b/README.md\n--- a/README.md\n+++ b/README.md\n@@ -1 +1,3 @@\n # Loja\n+\n+Uso.\n"
    answer = json.dumps({"justificativa": "Ok", "arquivos_tocados": ["README.md"], "testes_novos": [], "riscos": [], "patch": diff})
    console = Console(tmp_path, monkeypatch, FILES, [answer])
    console.session.execute("atualize o README.md com um exemplo de uso")
    out = capsys.readouterr().out
    patch_id = ledger.patches(tmp_path / "p")[0]["id"]
    assert "none, because only documents change" in out and "Next: /apply" in out and "/test " not in out
    with pytest.raises(ValueError, match="there is no test to run"):
        console.session.execute(f"/testar {patch_id}")


def test_the_name_with_many_definitions_asks_which(tmp_path, monkeypatch, capsys):
    files = {f"m{n}.py": f"def abrir(x):\n    return x + {n}\n" for n in range(3)}
    console = Console(tmp_path, monkeypatch, files, [], typed="2")
    chat = console.session.chat
    chat._prepare("quem chama abrir()?", console.session.chat_settings(), console.session.chat_source())
    chat.subject = chat.subject._replace(path="outro.py")
    index = development_flow.snapshot.inventory(tmp_path / "repo", ".")
    assert patch_follow_up.continued(console.session, index, "corrija isso").choices == ("m0.py", "m1.py", "m2.py")
