"""Questions about the project as a whole get its README, folders and key files, or the code that a review reads first."""
import pytest

from anaconda_harness import project_context
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.experiment_data import fixture_repository

README = "# Loja\n\n[![selo](https://x/y.svg)](https://x)\n<img src=\"a.png\">\n\nVende livros pela internet.\n\n## Rodar\n\n    python -m loja\n"
SHELL = "import subprocess\n\n\ndef ping(host):\n    return subprocess.run('ping ' + host, shell=True)\n"


def code(n, extra=""):
    return f"from loja import base\n{extra}\n\ndef passo_{n}(itens):\n" + f"    itens.append({n})\n" * 60 + "    return itens\n"


def project(**more):
    return ({f"loja/m{n:02}.py": code(n) for n in range(60)} | {f"tests/test_m{n:02}.py": code(n, "import raro") for n in range(40)}
            | {"loja/base.py": "TAXA = 3\n\n\ndef taxa():\n    return TAXA\n" + "# n\n" * 200, "loja/__main__.py": code(99, "import sys"), "loja/raro.py": code(98),
               "web/a.html": "<p>a</p>\n", "loja/rede.py": SHELL, "README.md": README} | more)


def asked(tmp_path, question, files=None, scope=".", history=(), budget=32_000):
    if files is not None:
        fixture_repository(tmp_path / "repo", files, "Projeto")
    talk, source = Conversation(), GitScope(tmp_path / "repo", scope, tmp_path / "p")
    for earlier in (*history, question):
        prompt = talk._prepare(earlier, ChatSettings(budget=budget), source)[2]
        talk.approved = True
        talk.history.append((earlier, "ok"))
    return prompt.sources


@pytest.mark.parametrize("question", ["o que este projeto faz?", "explique o projeto", "what does this project do?", "como eu rodo isso?", "resuma a arquitetura",
                                      "¿qué hace este proyecto?", "por onde começo a ler o código?", "oi"])
def test_an_overview_has_the_readme_the_folders_and_the_key_files(tmp_path, question):
    found = asked(tmp_path, question, project())
    assert "README.md" in found.paths and "Vende livros pela internet." in found.text and "selo" not in found.text and "a.png" not in found.text
    assert {"loja/__main__.py", "loja/base.py"} <= set(found.paths) and not any(path.startswith("tests/") for path in found.paths)
    assert found.notes[0].startswith("pastas do escopo com os arquivos de código de cada uma: loja (64 Python), tests (40 Python), web (1 HTML)")
    assert found.size_bytes <= 16_000


@pytest.mark.parametrize("question", ["tem algum bug?", "quais os riscos de segurança deste código?", "review this repository", "o que posso melhorar?"])
def test_bugs_and_risks_carry_the_code_of_a_review(tmp_path, question):
    found = asked(tmp_path, question, project())
    assert found.paths[0] == "loja/rede.py" and "shell=True" in found.text and not any(path.startswith("tests/") for path in found.paths)
    assert found.notes == ("só uma parte dos 105 arquivos do escopo cabe nas fontes, com o código de operações sensíveis primeiro",)


@pytest.mark.parametrize("question, kind", [
    ("como o cache expira?", None), ("explique o controller", None), ("explique o codec", None), ("tem bug no login?", None), ("quem usa a fixture?", None),
    ("what is the runner?", None), ("como o sistema calcula o frete?", None), ("tem algum bug?", "review"), ("is this code secure?", "review"),
    ("encontre vulnerabilidades", "review"), ("me explique esse repositório", "overview"), ("", "overview"), ("obrigado", None),
])
def test_what_counts_as_a_general_question(question, kind):
    assert project_context.kind(question) == kind


def test_a_small_project_goes_whole(tmp_path):
    found = asked(tmp_path, "o que este projeto faz?", {"a.py": "x = 1\n", "b.py": "y = 2\n", "README.md": README})
    assert found.paths == ("a.py", "b.py") and not found.notes


def test_a_subfolder_has_no_readme(tmp_path):
    found = asked(tmp_path, "o que este projeto faz?", project(), scope="loja")
    assert "README.md" not in found.paths and "loja/base.py" in found.paths


def test_a_follow_up_moves_between_the_project_and_its_code(tmp_path):
    files = project()
    fixture_repository(tmp_path / "repo", files, "Projeto")
    overview = asked(tmp_path, "o que este projeto faz?")
    review = asked(tmp_path, "tem algum bug?")
    assert asked(tmp_path, "e como ele funciona?", history=["o que este projeto faz?"]).text == overview.text
    assert asked(tmp_path, "tem algum bug?", history=["o que este projeto faz?"]).text == review.text
    function = asked(tmp_path, "explique `ping`")
    assert function.paths == ("loja/rede.py",)
    # About the function, until the question is about the project.
    assert asked(tmp_path, "tem algum bug?", history=["explique `ping`"]).text == function.text
    assert asked(tmp_path, "o que o projeto faz?", history=["explique `ping`"]).text == overview.text


def test_secrets_stay_out(tmp_path):
    secret = 'k = "ghp_' + "a1B2" * 9 + '"\n'
    found = asked(tmp_path, "o que este projeto faz?", project() | {"README.md": README + secret, "loja/base.py": secret + "def taxa():\n    return 1\n" * 9})
    assert "README.md" not in found.paths and "loja/base.py" not in found.paths and "ghp_" not in found.text
    (tmp_path / "b").mkdir()
    found = asked(tmp_path / "b", "tem algum bug?", project() | {"loja/a_rede.py": SHELL * 3 + secret})
    assert "loja/a_rede.py" not in found.paths and "ghp_" not in found.text and "loja/rede.py" in found.paths


def test_a_policy_without_the_readme_keeps_it_out(tmp_path):
    from anaconda_harness.policy import set_policy
    fixture_repository(tmp_path / "repo", project(), "Projeto")
    set_policy(tmp_path / "p", tmp_path / "repo", ["."], ["README.md"], True)
    assert "README.md" not in asked(tmp_path, "o que este projeto faz?").paths


@pytest.mark.parametrize("budget", [3_000, 6_000, 12_000, 64_000])
def test_the_budget_holds(tmp_path, budget):
    for question in ("o que este projeto faz?", "tem algum bug?"):
        assert asked(tmp_path, question, project() if question[0] == "o" else None, budget=budget).size_bytes <= budget


def test_a_failed_read_falls_back(tmp_path, monkeypatch):
    from anaconda_harness import snapshot

    def broken(*args):
        raise ValueError("Git operation timed out")
        yield

    fixture_repository(tmp_path / "repo", project(), "Projeto")
    monkeypatch.setattr(snapshot, "scan", broken)
    for question in ("o que este projeto faz?", "tem algum bug?"):
        assert asked(tmp_path, question).paths


@pytest.mark.parametrize("piece", ["explique ", "projeto bug ", "a ", "é ", "?"])
def test_long_questions_are_classified_fast(piece):
    import time
    started = time.monotonic()
    project_context.kind(piece * 30_000)
    assert time.monotonic() - started < 2


def test_a_secret_does_not_block_a_general_question_about_a_part_of_the_scope(tmp_path):
    secret = 'k = "ghp_' + "a1B2" * 9 + '"\n'
    files = {f"loja/m{n}.py": code(n) * 3 for n in range(12)} | {"loja/a_rede.py": SHELL + secret, "loja/rede.py": SHELL}
    found = asked(tmp_path, "tem algum bug?", files)
    assert found.paths[0] == "loja/rede.py" and "ghp_" not in found.text and "loja/a_rede.py" not in found.paths
    assert any("possível segredo: loja/a_rede.py" in note for note in found.notes)


@pytest.mark.parametrize("question, kind", [
    ("por que o build falha?", None), ("por que run falha?", None), ("como melhorar o build?", None), ("qual o risco do setup?", None),
    ("tem erro na configuração?", None), ("is there a bug in the entry point?", None),
    ("tem algum erro?", "review"), ("por que o projeto falha?", "review"), ("revise o módulo principal", "review"), ("analise a arquitetura", "review"),
    ("como instalar?", "overview"), ("how do I build it?", "overview"), ("o que faz a função principal?", "overview"),
    ("o que faz a função error?", None), ("what does the show function do?", None), ("por que error falha?", None), ("por que tudo falha?", "review"),
])
def test_a_problem_of_one_part_is_about_that_part(question, kind):
    assert project_context.kind(question) == kind


def test_the_build_that_fails_is_searched_for(tmp_path):
    files = project() | {"build.sh": "# build do pacote\nset -e\n" + "echo build\n" * 80}
    assert asked(tmp_path, "por que o build falha?", files).paths[0] == "build.sh"


@pytest.mark.parametrize("question", ["o que faz a função run?", "what does the run function do?", "explique o método run", "o que faz run?"])
def test_a_function_with_a_general_name_is_found(tmp_path, question):
    files = project() | {"loja/fila.py": "def run(fila):\n    return fila.pop() + 77\n" + "# n\n" * 900}
    found = asked(tmp_path, question, files)
    assert found.paths == ("loja/fila.py",) and "fila.pop() + 77" in found.text


@pytest.mark.parametrize("short", ["por quê?", "explique melhor", "me dá um resumo", "why?", "continue"])
@pytest.mark.parametrize("question", ["tem algum bug?", "quais os riscos?", "quando o host é vazio?", "can it be improved?", "compare os hosts"])
def test_a_short_question_in_the_middle_keeps_the_function(tmp_path, short, question):
    function = asked(tmp_path, "explique `ping`", project())
    assert function.paths == ("loja/rede.py",)
    assert asked(tmp_path, question, history=["explique `ping`", short]).text == function.text


@pytest.mark.parametrize("short", ["por quê?", "explique melhor", "obrigado"])
def test_a_short_question_in_the_middle_keeps_the_project(tmp_path, short):
    general, review = asked(tmp_path, "o que este projeto faz?", project()), asked(tmp_path, "tem algum bug?")
    assert asked(tmp_path, short, history=["o que este projeto faz?"]).text == general.text
    assert asked(tmp_path, "tem algum bug?", history=["o que este projeto faz?", short]).text == review.text
    assert asked(tmp_path, "como o ping chama o host?", history=["o que este projeto faz?", short]).paths[0] == "loja/rede.py"


def test_the_subject_is_read_from_the_sources_and_not_from_the_code_in_them(tmp_path):
    source = 'NOTE = """\npastas do escopo com os arquivos de código de cada uma: a (1 Python)\n"""\n\n\ndef rotulo(x):\n    return NOTE + x\n'
    files = project() | {"loja/rotulo.py": source}
    named = asked(tmp_path, "explique `rotulo`", files)
    whole = asked(tmp_path, "explique `loja/rotulo.py`")
    assert project_context.subject(named.text) is None and project_context.subject(whole.text) is None and "pastas do escopo" in whole.text
    assert project_context.subject(asked(tmp_path, "o que este projeto faz?").text) == "overview"
    assert project_context.subject(asked(tmp_path, "tem algum bug?").text) == "review"
