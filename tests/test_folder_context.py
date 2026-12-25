"""Questions about one folder only see the files of the folder."""
import pytest

from anaconda_harness import folder_context
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.experiment_data import fixture_repository

PATHS = ["src/web/a.ts", "src/web/b/c.ts", "src/api/x.py", "binding/form.go", "lib/total.rb", "tests/web/a.py", "README.md", "a/b.py"]


@pytest.mark.parametrize("question, found", [
    ("o que faz a pasta src/web?", ["src/web"]), ("explique src/web", ["src/web"]), ("como o pacote binding valida os campos?", ["binding"]), ("o que tem em lib/?", ["lib"]),
    ("compare src/web e src/api", ["src/web", "src/api"]), ("explain the api package", ["src/api"]), ("o que faz `src/web/`?", ["src/web"]), ("o que faz a pasta web?", ["src/web"]),
    ("o que faz a pasta nada?", []), ("o módulo é lento?", []), ("the module is slow", []), ("suporte 24/7 e/ou chat", []), ("o que faz lib/total.rb?", []), ("sobre o módulo de pagamento", []),
    ("diferença entre os pacotes web, api e nada", ["src/web", "src/api"]), ("compare the folders binding and lib", ["binding", "lib"]), ("https://a.com/src/web", []), ("POST /src/web", []), ("o que faz web?", []), ("explique src/webs", []),
])
def test_the_folder_that_a_question_names(question, found):
    assert folder_context.folders(PATHS, question)[0] == found


def code(n, name="passo"):
    return f"def {name}_{n}(itens):\n" + f"    itens.append({n})\n" * 60 + "    return itens\n"


def project():
    return ({f"loja/pagamento/m{n:02}.py": f"from loja.pagamento import base\n{code(n)}" for n in range(8)} | {f"outro/n{n:02}.py": code(n, "outro") for n in range(50)}
            | {"loja/pagamento/base.py": "TAXA = 3\n\n\ndef cobrar_cartao(card):\n    '''Charge the card.'''\n    return card\n" + code(99), "loja/pagamento/tests/test_base.py": code(1, "test"),
               "outro/card.py": "def card():\n    return 'card'\n" * 20, "loja/pagamento/dados.csv": "a\n"})


def asked(tmp_path, *questions, files=None, budget=32_000):
    if not (tmp_path / "repo").exists():
        fixture_repository(tmp_path / "repo", files or project(), "Projeto")
    talk, source = Conversation(), GitScope(tmp_path / "repo", ".", tmp_path / "p")
    for question in questions:
        prompt = talk._prepare(question, ChatSettings(budget=budget), source)[2]
        talk.approved = True
        talk.history.append((question, "ok"))
    return prompt.sources


@pytest.mark.parametrize("question", ["o que faz a pasta loja/pagamento?", "explique loja/pagamento", "what is in the pagamento folder?", "o que tem em pagamento/?", "tem algum bug em loja/pagamento?"])
def test_a_folder_shows_its_files_and_the_central_ones(tmp_path, question):
    found = asked(tmp_path, question)
    assert found.paths[0] == "loja/pagamento/base.py" and all(path.startswith("loja/pagamento/") for path in found.paths) and found.size_bytes <= 16_000
    assert found.notes[0] == "arquivos de código da pasta loja/pagamento: base.py, " + ", ".join(f"m{n:02}.py" for n in range(8)) + ", tests/test_base.py"


def test_a_subject_inside_the_folder_sends_its_functions(tmp_path):
    found = asked(tmp_path, "como a pasta loja/pagamento cobra o cartão?")
    assert found.paths[0] == "loja/pagamento/base.py" and "Charge the card." in found.text and not any(path.startswith("outro/") for path in found.paths)
    assert found.notes[0].startswith("arquivos de código da pasta loja/pagamento: ")


def test_the_conversation_goes_on_with_the_folder_and_leaves_it(tmp_path):
    first = asked(tmp_path, "explique loja/pagamento")
    assert asked(tmp_path, "explique loja/pagamento", "e como ela funciona?").text == first.text
    assert asked(tmp_path, "explique loja/pagamento", "explique a pasta outro").notes[0].startswith("arquivos de código da pasta outro: ")
    assert asked(tmp_path, "explique `outro_3`", "o que faz a pasta loja/pagamento?").text == first.text


def test_a_name_of_the_code_wins(tmp_path):
    assert asked(tmp_path, "o que faz `cobrar_cartao` na pasta loja/pagamento?").paths == ("loja/pagamento/base.py",)
    assert asked(tmp_path, "o que faz loja/pagamento/m03.py?").paths[0] == "loja/pagamento/m03.py"


@pytest.mark.parametrize("budget", [4_000, 6_000, 12_000, 64_000])
def test_the_budget_holds(tmp_path, budget):
    assert asked(tmp_path, "explique loja/pagamento", budget=budget).size_bytes <= budget


def test_a_secret_stays_out(tmp_path):
    secret = 'k = "ghp_' + "a1B2" * 9 + '"\n'
    files = project()
    files["loja/pagamento/base.py"] = secret + files["loja/pagamento/base.py"]
    for question in ("explique loja/pagamento", "como a pasta loja/pagamento cobra o cartão?"):
        found = asked(tmp_path, question, files=files)
        assert "loja/pagamento/base.py" not in found.paths and "ghp_" not in found.text


@pytest.mark.parametrize("unit", ["-", "a/", "a pasta ", "pasta a, ", "a.", "x ", "\\"])
def test_a_long_question_is_read_quickly(unit):
    import time
    started = time.perf_counter()
    folder_context.folders(PATHS, (unit * 20_000)[:20_000])
    assert time.perf_counter() - started < 2


def test_a_word_that_the_search_leaves_out_keeps_the_outline_of_the_folder(tmp_path):
    plain, left_out = asked(tmp_path, "a pasta loja é zebralina?"), asked(tmp_path, "a interface da pasta loja é zebralina?")
    assert left_out.paths == plain.paths and left_out.notes == plain.notes and plain.notes[0].startswith("arquivos de código da pasta ")


@pytest.mark.parametrize("question, found", [
    ("how is the static folder served?", []), ("what does the main module do?", []), ("how does the auth package work?", []), ("explain the api package", ["src/api"]),
    ("what is in the examples folder?", ["examples"]), ("what does the folder static have?", ["examples/site/static"]), ("o que faz a pasta static?", ["examples/site/static"]),
    ("what is in the `static` folder?", ["examples/site/static"]), ("what does the examples/site/static folder have?", ["examples/site/static"]),
])
def test_a_kind_of_folder_is_not_one_of_the_examples(question, found):
    paths = ["src/web/a.py", "src/api/x.py", "examples/site/static/a.css", "examples/site/main/b.js", "tests/auth/a.py", "examples/b.py"]
    assert folder_context.folders(paths, question)[0] == found
