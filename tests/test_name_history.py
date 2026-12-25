"""When a function or a file last changed, from the commits of the project."""
import subprocess

import pytest

from anaconda_harness import name_history, source_offer
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from tests.test_recent_changes import Repo

ASKED = ["quando New mudou?", "quando New foi alterada?", "quando foi alterada a função New?", "quando New foi alterada pela última vez?", "quem mudou New?", "quem alterou a função New?", "quem escreveu New?",
         "o que mudou em New?", "histórico de New", "history of New", "when did New change?", "when was New last changed?", "when was New created?", "who changed New?", "who last modified New?", "who wrote `New`?",
         "what changed in New?", "mudanças em New", "commits que mudaram New", "desde quando New mudou?", "por quem New foi escrita?", "quando foi criada New?", "quem mexeu em New?", "¿quién modificó New?", "¿cuándo cambió New?",
         "changes to New", "quando a New foi criada?"]
NOT_ASKED = ["quando o cache é atualizado?", "quando a senha muda?", "quem chama New?", "quem usa New?", "quando New é chamada?", "when is New called?", "o que New muda?", "o que mudou?", "o que mudou no último commit?",
             "como New altera o estado?", "quem é o dono?", "quando devo usar New?", "histórico", "o que New faz?", "quem valida o login?", "when does the token expire?", "changes", "como o histórico é salvo?", "", "?" * 500]


@pytest.mark.parametrize("question", ASKED)
def test_a_question_about_the_past_of_a_name(question):
    found = name_history.asked(question)
    assert found.name == "New" and found.who == any(word in question.casefold() for word in ("quem", "who", "quién"))


@pytest.mark.parametrize("question", NOT_ASKED)
def test_a_question_about_what_the_code_does(question):
    assert name_history.asked(question) is None


@pytest.fixture(scope="module")
def project(tmp_path_factory):
    repo = Repo(tmp_path_factory.mktemp("historico") / "repo")
    first = "def calcular(x):\n    return x\n\n\ndef outra():\n    return 5\n\n\nclass Caixa:\n    taxa = 1\n\n    def fechar(self):\n        return 2\n"
    repo.commit({"src/a.py": first, "src/b.py": "x = 1\n"}, "Cria o cálculo")
    repo.commit({"src/a.py": first.replace("return x", "return x + 1")}, "Soma um ao cálculo")
    repo.commit({"src/b.py": "x = 2\n"}, "Muda b")
    repo.commit({"src/a.py": first.replace("return x", "return x + 1").replace("return 2", "return 3")}, "senha = 'hunter2hunter2-abc'")
    return repo


def sources(project, question):
    return Conversation()._prepare(question, ChatSettings(), GitScope(project.path, ".", project.profile))[2].sources


def test_the_commits_and_the_last_change_go(project):
    found = sources(project, "quando calcular mudou?")
    note = found.notes[0]
    assert note.startswith("commits que mudaram calcular (src/a.py), do mais novo ao mais antigo: ") and note.index("Soma um ao cálculo") < note.index("Cria o cálculo") and "Muda b" not in note
    assert "return x + 1" in found.text and "-|" in found.text and found.paths == ("src/a.py",)
    assert found.text.count("Soma um ao cálculo") == 1  # the message is in the note


def test_the_author_goes_only_when_the_question_asks_who(project):
    author = subprocess.run(["git", "-C", str(project.path), "log", "-1", "--format=%an"], capture_output=True, text=True, encoding="utf-8").stdout.strip()
    assert f" ({author}): " in sources(project, "quem mudou calcular?").notes[0] and f"({author})" not in sources(project, "histórico de calcular").notes[0]
    assert f" ({author}); " in sources(project, "quem mudou Caixa?").notes[0]  # its message has a possible secret, and the author does not


def test_a_function_that_never_changed_shows_the_code_as_it_is(project):
    found = sources(project, "quando `outra` foi criada?")
    assert "Cria o cálculo" in found.notes[0] and "return 5" in found.text and "(código atual)" in found.text


def test_a_type_and_a_file_have_a_history_too(project):
    assert sources(project, "quando Caixa mudou?").notes[0].startswith("commits que mudaram Caixa (src/a.py)")
    found = sources(project, "quem alterou src/b.py?")
    assert found.notes[0].startswith("commits que mudaram src/b.py, ") and "Muda b" in found.notes[0] and "x = 2" in found.text


def test_a_message_with_a_possible_secret_stays_out(project):
    found = sources(project, "quando Caixa mudou?")
    assert "hunter2" not in found.text


def test_a_name_that_the_project_does_not_have_keeps_the_route(project):
    assert not any("commits que mudaram" in note for note in sources(project, "quando inexistente mudou?").notes)


def test_a_slow_or_broken_history_keeps_the_route(project, monkeypatch):
    def failed(*_):
        raise ValueError("Git operation timed out")
    monkeypatch.setattr(name_history, "_commits", failed)
    assert "def calcular" in sources(project, "quando calcular mudou?").text


def test_the_sources_are_offered(project):
    scope = GitScope(project.path, ".", project.profile)
    assert source_offer.about_the_code(scope, "quando calcular mudou?") and not source_offer.about_the_code(scope, "quando o Brasil mudou de capital?")


def test_a_follow_up_brings_the_history(project):
    conversation, scope = Conversation(), GitScope(project.path, ".", project.profile)
    conversation._prepare("o que faz calcular?", ChatSettings(), scope)
    conversation.approved = True
    conversation.history.append(("o que faz calcular?", "ok"))
    found = conversation._prepare("quando calcular mudou?", ChatSettings(), scope)[2].sources
    assert found.notes[0].startswith("commits que mudaram calcular")
