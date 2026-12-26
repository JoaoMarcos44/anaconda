"""Several places declare the asked name: each one goes, or the sources say which one stayed out."""
import pytest

from anaconda_harness import conversation
from anaconda_harness.chat_context import Revision
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.policy import ScopePolicy

LONG = "def montar(pedido):\n" + "".join(f"    pedido = pedido + {n}  # passo {n} da montagem\n" for n in range(60)) + "    return pedido\n"
HELPERS = "".join(f"def ajuda_{n}(valor):\n    texto = 'linha {n} comum da ajuda'\n    return valor, texto\n\n\n" for n in range(60))
FIRST = "from a.ajudas import " + ", ".join(f"ajuda_{n}" for n in range(60)) + "\n\n\ndef montar(dados):\n    return [" + ", ".join(f"ajuda_{n}(dados)" for n in range(60)) + "]\n"
PARAMETERS = "def cobrar(\n" + "".join(f"    parametro_numero_{n}=None,\n" for n in range(90)) + "):\n    return parametro_numero_1\n"
FILES = {"d/cobranca.py": "def cobrar(valor):\n    return valor * 2\n", "e/cobranca.py": PARAMETERS, "a/__init__.py": "", "a/ajudas.py": HELPERS, "a/montador.py": FIRST, "b/__init__.py": "", "b/montador.py": LONG,
         **{f"c/modulo_{n}.py": "".join(f"def f{n}_{k}(x):\n    return x + {k}  # texto que enche o projeto\n\n\n" for k in range(400)) for n in range(14)}}


@pytest.fixture(scope="module")
def revision(tmp_path_factory):
    folder = tmp_path_factory.mktemp("nomes")
    commit = fixture_repository(folder / "repo", FILES, "base")
    return Revision(folder / "repo", folder / "repo", commit, ".", folder / "perfil", ScopePolicy())


def ask(revision, question, budget):
    return conversation._build_context(revision, budget, conversation._question_target(question), question=question)


@pytest.mark.parametrize("question", ["o que faz montar()?", "explique a função montar"])
def test_the_second_definition_is_worth_more_than_what_the_first_one_uses(revision, question):
    large, small = (ask(revision, question, budget) for budget in (32_000, 7_000))
    for context in (large, small):
        assert {"a/montador.py", "b/montador.py"} <= set(context.paths) and "passo 59 da montagem" in context.text
        assert context.notes == ("2 definições com o mesmo nome (cite o arquivo para escolher uma): montar",)
    assert "a/ajudas.py" in large.paths and "a/ajudas.py" not in small.paths and small.size_bytes <= 7_000


def test_a_long_definition_goes_with_its_signature(revision):
    context = ask(revision, "o que faz montar()?", 3_500)
    assert "def montar(pedido):" in context.text and "passo 59" not in context.text and context.size_bytes <= 3_500


def test_a_definition_that_does_not_fit_is_told(revision):
    whole, small = (ask(revision, "o que faz cobrar()?", budget) for budget in (32_000, 2_000))
    assert "parametro_numero_89" in whole.text and whole.notes == ("2 definições com o mesmo nome (cite o arquivo para escolher uma): cobrar",)
    assert "return valor * 2" in small.text and small.notes == ("outra definição fora das fontes, acima do orçamento: cobrar em e/cobranca.py",) and small.size_bytes <= 2_000
