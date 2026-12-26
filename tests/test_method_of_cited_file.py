"""A question about a method of a cited Python file that is larger than the budget."""
import pytest

from anaconda_harness import conversation
from anaconda_harness.chat_context import Revision
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.policy import ScopePolicy

FILLER = "".join(f"def outra_{number}(valor):\n    # preenchimento do arquivo com texto comum\n    return valor + {number}\n\n\n" for number in range(400))
SOURCE = ("TAXA = 3\n\n\n" + FILLER + "class Loja:\n    def __init__(self):\n        self.itens = []\n\n    def vender(self, item):\n        self.itens.append(item)\n        return self.total()\n\n"
          "    def total(self):\n        return sum(self.itens) * TAXA\n\n\nclass Caixa:\n    def fechar(self):\n        return 0\n\n    def total(self):\n        return 1\n")


@pytest.fixture(scope="module")
def revision(tmp_path_factory):
    folder = tmp_path_factory.mktemp("projeto")
    repo = folder / "repo"
    commit = fixture_repository(repo, {"src/loja.py": SOURCE, "src/uso.py": "from .loja import Loja\n\n\ndef abrir():\n    return Loja().vender(1)\n"}, "base")
    assert len(SOURCE) > 32_000
    return Revision(repo, repo, commit, ".", folder / "perfil", ScopePolicy())


def ask(revision, question, budget=32_000):
    return conversation._build_context(revision, budget, conversation._question_target(question), question=question)


@pytest.mark.parametrize("question", ["o que faz vender() em loja.py?", "o que faz vender() em src/loja.py?", "what does vender() in loja.py do?", "corrija vender() em loja.py", "explique `vender()` do arquivo src/loja.py"])
def test_the_method_answers(revision, question):
    context = ask(revision, question)
    assert "def vender(self, item):" in context.text and "def total(self):" in context.text and "def outra_7" not in context.text
    assert context.paths[0] == "src/loja.py" and context.size_bytes < 4_000


def test_a_name_of_two_classes_shows_both(revision):
    context = ask(revision, "o que faz total() em loja.py?")
    assert "sum(self.itens) * TAXA" in context.text and "return 1" in context.text and "def outra_7" not in context.text


def test_two_methods_of_the_file(revision):
    context = ask(revision, "compare vender() e fechar() em loja.py")
    assert "def vender(self, item):" in context.text and "def fechar(self):" in context.text and "ausente" not in context.text


def test_a_name_that_the_file_does_not_have(revision):
    context = ask(revision, "compare vender() e comprar() em loja.py")
    assert "def vender(self, item):" in context.text and "nome ausente do arquivo citado: comprar" in context.notes
    with pytest.raises(ValueError, match="ausente nos arquivos citados"):
        ask(revision, "o que faz comprar() em loja.py?")


def test_the_budget_still_holds(revision):
    for budget in range(150, 1_500, 50):
        try:
            assert ask(revision, "o que faz vender() em loja.py?", budget).size_bytes <= budget
        except ValueError as error:
            assert "orçamento" in str(error)


def test_a_helper_of_the_tests_is_not_the_first_answer(tmp_path):
    repo = tmp_path / "repo"
    helper = "from src.loja import Loja\n\n\ndef pagar(valor):\n    return Loja().pagar(valor)\n"
    filler = {f"src/modulo_{number}.py": FILLER.replace("outra_", f"m{number}_") for number in range(12)}
    commit = fixture_repository(repo, {"a_tests/tests/test_loja.py": helper, "src/loja.py": "class Loja:\n    def pagar(self, valor):\n        return valor * 2\n", **filler}, "base")
    revision = Revision(repo, repo, commit, ".", tmp_path / "perfil", ScopePolicy())
    for question in ("como funciona o método pagar?", "o que faz pagar()?"):
        context = ask(revision, question)
        assert context.paths[0] == "src/loja.py" and "return valor * 2" in context.text and "a_tests/tests/test_loja.py" in context.paths, question
