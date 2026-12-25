"""`quem chama?`, `quando ela mudou?` and `tem testes?` are about the function of the question before."""
import time

import pytest

from anaconda_harness import follow_up, question_usage
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.experiment_data import fixture_repository

NEW, FILE = follow_up.Subject("New", "gin.go"), follow_up.Subject("", "gin.go")


def meant(question, about=NEW):
    return follow_up.completed(question, about, lambda name: name in {"New", "Default"})


@pytest.mark.parametrize("question, whole", [
    ("quem chama?", "quem chama `New`?"), ("e quem usa?", "e quem usa `New`?"), ("quem a chama?", "quem chama `New`?"), ("quem chama ela?", "quem chama `New`?"), ("quem usa essa função?", "quem usa `New`?"),
    ("onde é usada?", "onde é usada `New`?"), ("onde ela é usada?", "onde `New` é usada?"), ("quais funções usam isso?", "quais funções usam `New`?"), ("alguém usa isso?", "alguém usa `New`?"), ("quando ela é chamada?", "quando `New` é chamada?"),
    ("se eu mudar isso, o que quebra?", "se eu mudar `New`, o que quebra?"), ("se eu mudar, o que quebra?", "se eu mudar `New`, o que quebra?"), ("o que quebra se eu mudar?", "o que quebra se eu mudar `New`?"), ("posso apagar?", "posso apagar `New`?"),
    ("tem testes?", "quais testes cobrem `New`?"), ("e os testes?", "quais testes cobrem `New`?"), ("é testada?", "quais testes cobrem `New`?"), ("is it tested?", "quais testes cobrem `New`?"), ("are there any tests?", "quais testes cobrem `New`?"),
    ("quem mudou?", "quem mudou `New`?"), ("quando ela mudou?", "quando `New` mudou?"), ("quando foi alterada pela última vez?", "quando foi alterada pela última vez `New`?"), ("qual o histórico?", "histórico de `New`"), ("qual o histórico dela?", "qual o histórico de `New`?"),
    ("e o histórico?", "histórico de `New`"), ("quem mudou esse arquivo?", "quem mudou gin.go?"), ("who calls it?", "who calls `New`?"), ("who changed it?", "who changed `New`?"), ("where is it used?", "where is `New` used?"), ("¿quién la usa?", "¿quién usa `New`?"),
    ("compare com Default", "compare `New` com `Default`"), ("e a diferença para o Default?", "compare `New` com `Default`"), ("what's the difference from Default?", "compare `New` com `Default`"), ("mostre um exemplo de uso", "mostre um exemplo de uso `New`"), ("como eu uso?", "como eu uso `New`?"),
])
def test_a_short_question_takes_the_last_subject(question, whole):
    assert meant(question) == whole


@pytest.mark.parametrize("question", ["explique melhor", "por que?", "como assim?", "e onde?", "quando?", "quem valida o token?", "onde o token é usado?", "quem chama Default?", "tem algum bug?", "o que isso faz?", "isso é seguro?", "compare com versao",
                                      "compare com o que outros projetos usam", "crie testes", "quem é o dono?", "obrigado", "", "   ", "quem " * 100, "qual a complexidade?", "o que mais?", "quando isso muda?", "ela chama algo que pode falhar?", "como isso funciona?"])
def test_a_question_with_its_own_subject_stays(question):
    assert meant(question) == question


def test_a_file_as_the_subject():
    assert meant("quem importa?", FILE) == "quem importa gin.go?" and meant("quem mudou esse arquivo?", FILE) == "quem mudou gin.go?" and meant("e o histórico?", FILE) == "histórico de gin.go"
    for question in ("quem usa essa função?", "tem testes?", "compare com Default"):
        assert meant(question, FILE) == question
    assert meant("quem chama?", None) == "quem chama?"


def test_the_file_that_the_person_cited_stays_in_the_search():
    cited = NEW._replace(cited=True)
    assert meant("onde ela é usada?", cited) == "onde `New` é usada em gin.go?" and meant("tem testes?", cited) == "quais testes cobrem `New` em gin.go?" and meant("e o histórico?", cited) == "histórico de `New` em gin.go"


def test_uses_and_tests_need_different_sources():
    key = question_usage.usage_key
    assert key("quem chama New?") == key("onde New é usada?") != key("quais testes cobrem New?") and key("o que faz New?") is None


@pytest.mark.parametrize("question, name", [("mostre um exemplo de uso de total()", "total"), ("como usar New?", "New"), ("como eu uso New?", "New"), ("how do I use New?", "New"), ("how to use `parse`?", "parse"), ("exemplo de como usar Caixa", "Caixa"), ("usage examples of New", "New")])
def test_how_to_use_asks_for_the_calls(question, name):
    assert question_usage.asked_usage(question)[0] == name


@pytest.mark.parametrize("question", ["como usar o logger?", "como uso este projeto?", "como usar middleware?", "how to use the api?", "crie um exemplo", "como funciona New?"])
def test_a_subject_is_not_a_name(question):
    assert question_usage.asked_usage(question) is None


FILLER = "# filler\n" * 900


@pytest.fixture(scope="module")
def project(tmp_path_factory):
    root = tmp_path_factory.mktemp("sequencia")
    files = {"loja/caixa.py": "def abrir(n):\n    return n + 11\n" + FILLER, "loja/uso.py": "from loja.caixa import abrir\n\n\ndef vender(n):\n    return abrir(n) * 77\n" + FILLER, "loja/outro.py": "def fechar(n):\n    return n + 55\n" + FILLER,
             "tests/test_caixa.py": "from loja.caixa import abrir\n\n\ndef test_abrir():\n    assert abrir(1) == 12\n" + FILLER} | {f"m{n}.py": f"def f{n}():\n    return {n}\n" + FILLER for n in range(30)}
    fixture_repository(root / "repo", files, "Sequencia")
    return root


class Talk:
    def __init__(self, project):
        self.conversation, self.scope = Conversation(), GitScope(project / "repo", ".", project / "p")

    def ask(self, question):
        prompt = self.conversation._prepare(question, ChatSettings(), self.scope)[2]
        self.conversation.approved = True
        self.conversation.history.append((question, "ok"))
        assert prompt.messages[-1]["content"] == question  # the model reads what the person typed
        return prompt.sources


def test_a_conversation_about_one_function(project):
    talk = Talk(project)
    first = talk.ask("o que faz abrir()?")
    assert "n + 11" in first.text and "* 77" not in first.text
    assert talk.ask("explique melhor").text == first.text
    used = talk.ask("quem chama?")
    assert "* 77" in used.text and used.notes[0] == "a pergunta continua o assunto anterior: abrir" and used.notes[0] in used.text
    assert talk.ask("e onde ela é usada?").text == used.text  # the same evidence needs no new confirmation
    tested = talk.ask("tem testes?")
    assert "abrir(1) == 12" in tested.text and "* 77" not in tested.text
    assert "commits que mudaram abrir (loja/caixa.py)" in talk.ask("quando mudou?").text
    both = talk.ask("compare com fechar")
    assert "n + 11" in both.text and "n + 55" in both.text


def test_the_history_goes_when_only_the_sources_of_the_subject_change(project):
    talk = Talk(project)
    talk.ask("o que faz abrir()?")
    prompt = talk.conversation._prepare("quem chama?", ChatSettings(), talk.scope)[2]
    assert [message["content"] for message in prompt.messages] == ["o que faz abrir()?", "ok", "quem chama?"]
    assert not talk.conversation.approved  # the new sources still need a yes
    other = talk.conversation._prepare("o que faz fechar()?", ChatSettings(), talk.scope)[2]
    assert [message["content"] for message in other.messages] == ["o que faz fechar()?"]


def test_other_settings_start_another_conversation(project):
    talk = Talk(project)
    talk.ask("o que faz abrir()?")
    prompt = talk.conversation._prepare("quem chama?", ChatSettings(budget=20_000), talk.scope)[2]
    assert len(prompt.messages) == 1 and "assunto anterior" not in prompt.sources.text


def test_the_same_lines_keep_the_turns_and_the_confirmation(project):
    talk = Talk(project)
    used = talk.ask("onde vender() é usada?")
    for number, question in enumerate(("posso apagar?", "quem chama ela?", "e se eu mudar isso, o que quebra?", "explique melhor"), 2):
        assert talk.ask(question).text == used.text and len(talk.conversation.history) == number and talk.conversation.approved, question
    assert talk.conversation.subject.name == "vender"


def test_the_same_lines_with_something_new_to_tell_are_new_sources(project):
    talk = Talk(project)
    talk.ask("onde vender() é usada?")
    tested = talk.ask("tem testes?")
    assert "nenhum teste do escopo chama diretamente: vender" in tested.notes and tested.text != talk.ask("onde vender() é usada?").text


def test_an_ordinary_word_counts_when_the_project_declares_it(project):
    talk = Talk(project)
    talk.ask("o que faz fechar?")
    assert talk.conversation.subject.name == "fechar"
    talk.ask("explique melhor")
    assert talk.conversation.subject.name == "fechar"


def test_two_names_are_no_subject(project):
    talk = Talk(project)
    before = talk.ask("compare abrir e fechar").text
    assert talk.conversation.subject is None and talk.ask("quem chama?").text == before


def test_clear_forgets_the_subject(project):
    talk = Talk(project)
    talk.ask("o que faz abrir()?")
    talk.conversation.clear()
    assert talk.conversation.subject is None and "assunto anterior" not in talk.ask("quem chama?").text


def test_a_preview_does_not_change_the_subject(project):
    talk = Talk(project)
    talk.ask("o que faz abrir()?")
    preview = talk.conversation.preview("quem chama?", ChatSettings(), talk.scope)
    assert "a pergunta continua o assunto anterior: abrir" in preview.notes and talk.conversation.subject.name == "abrir"
    talk.conversation.preview("o que faz fechar()?", ChatSettings(), talk.scope)
    assert talk.conversation.subject.name == "abrir"


def test_a_file_then_its_links(project):
    talk = Talk(project)
    talk.ask("explique loja/caixa.py")
    linked = talk.ask("quem importa?")
    assert "a pergunta continua o assunto anterior: loja/caixa.py" in linked.notes and "loja/uso.py" in linked.text


def test_long_text_stays_fast():
    started = time.monotonic()
    for text in ("quem chama " * 14, "a " * 80, "ela " * 40, "compare com " * 13, "se eu mudar " * 13, "$" * 160, "." * 160, "qual " * 32, "como eu uso " * 13):
        for _ in range(20):
            meant(text)
    assert time.monotonic() - started < 5
