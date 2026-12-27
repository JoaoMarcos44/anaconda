"""Questions about running, testing, configuring and installing the project, and about a document that they name."""
import re

import pytest

from anaconda_harness import document_context, howto_context
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.source_offer import about_the_code


@pytest.mark.parametrize("question, topics", [
    ("como eu rodo os testes?", ("test",)), ("how do I run the tests?", ("test",)), ("como compilar o projeto?", ("build",)), ("how to install it?", ("install",)), ("como instalar e rodar?", ("install", "run")),
    ("quais variáveis de ambiente existem?", ("env",)), ("which environment variables does it read?", ("env",)), ("quais são as dependências do projeto?", ("deps",)), ("what third-party libraries does it use?", ("deps",)),
    ("como eu uso a biblioteca?", ("run",)), ("em qual porta o servidor roda?", ("config",)), ("where is it configured?", ("config",)), ("como fazer o deploy?", ("deploy",)), ("¿cómo ejecuto las pruebas?", ("test",)),
    ("e como eu testo?", ("test",)), ("o que preciso instalar antes?", ("install",)), ("qual comando roda os testes de integração?", ("test",)),
    # Another subject, a problem or a request is no question about using the project.
    ("como eu testo o carrinho?", None), ("how does Docker work?", None), ("por que os testes falham?", None), ("rode os testes", None), ("como o cache funciona?", None), ("como funciona o login?", None), ("explique o projeto", None),
    ("adicione um teste", None), ("o build está lento", None), ("como configurar o banco de dados?", None), ("como instalar o docker?", None), ("como o parser usa o buffer?", None), ("o que faz total()?", None), ("como converter um inteiro?", None),
])
def test_the_subjects_of_a_question(question, topics):
    assert howto_context.asked(question) == topics


def test_a_question_inside_the_conversation_needs_to_name_the_project():
    for question in ("como eu rodo os testes?", "quais variáveis de ambiente existem?", "how do I run the tests?", "como eu rodo o projeto?", "quais são as dependências?"):
        assert howto_context.asked_firmly(question)
    for question in ("e como eu testo?", "como eu uso?", "how do I run it?", "como eu configuro?"):
        assert howto_context.asked(question) and howto_context.asked_firmly(question) is None


README = """# Loja

Uma loja de exemplo.

## Installation

Run `pip install loja`.

```sh
# não é um título
pip install loja
```

## Testing

Use `make test`. As partes lentes ficam fora.

## Database configuration

O banco usa sqlite por padrão.

## History

""" + "Texto sobre outra coisa.\n\n" * 900 + "## License\n\nMIT\n"
FILES = {
    "README.md": README, "docs/uso.md": "# Uso\n\n" + "linha comum\n" * 40 + "\n## Cache\n\nO cache guarda 10 itens.\n", "CHANGELOG.md": "# Mudanças\n",
    "Makefile": "test:\n\tpytest\n\nbuild:\n\tpython -m build\n", "pyproject.toml": "[project]\nname = 'loja'\n", "requirements.txt": "requests\n", "config/app.yaml": "porta: 80\n", "Dockerfile": "FROM python\nENV MODO=producao\n",
    "loja/main.py": "import os\nimport requests\nfrom loja.banco import abrir\n\n\ndef main():\n    # os.environ['COMENTARIO']\n    print('os.environ[\"TEXTO\"]')\n    return os.environ.get('LOJA_PORTA', '80'), os.environ[NOME]\n\n\nif __name__ == '__main__':\n    main()\n",
    "loja/banco.py": "import sqlite3\nimport os\nimport requests\n\n\ndef abrir():\n    return sqlite3.connect(os.getenv('LOJA_BANCO'))\n", "tests/test_main.py": "import os\nimport pytest\n\n\ndef test_a():\n    assert os.environ['SO_NO_TESTE']\n",
    "web/a.ts": "import React from 'react';\nimport { b } from './b';\nimport fs from 'node:fs';\nexport const url = process.env.API_URL ?? import.meta.env.VITE_URL;\n", "web/b.ts": "export const b = 1;\n",
    "vendor/x/run_tests.sh": "echo x\n", "vendor/x/env.py": "import os\nA = os.environ['DO_VENDOR']\n",
    **{f"loja/m{n:02}.py": f"def passo_{n}(itens):\n" + f"    itens.append({n})\n" * 80 + "    return itens\n" for n in range(40)},
}


@pytest.fixture(scope="module")
def project(tmp_path_factory):
    folder = tmp_path_factory.mktemp("howto")
    fixture_repository(folder / "repo", FILES, "Projeto")
    return GitScope(folder / "repo", ".", folder / "p")


def asked(source, *questions, budget=32_000):
    talk = Conversation()
    for question in questions:
        prompt = talk._prepare(question, ChatSettings(budget=budget), source)[2]
        talk.approved = True
        talk.history.append((question, "ok"))
    return prompt.sources


def test_running_the_tests(project):
    found = asked(project, "como eu rodo os testes?")
    assert set(found.paths) == {"README.md", "Makefile"} and "Use `make test`" in found.text and "MIT" not in found.text and "Texto sobre outra coisa" not in found.text
    assert found.notes[:3] == ("pastas com testes: tests (1)", "arquivos de dados sobre isso, que só vão quando a pergunta cita o nome: pyproject.toml", "arquivos sobre isso que não entram nas fontes: requirements.txt")


def test_installing_skips_the_headings_inside_code(project):
    found = asked(project, "how to install it?")
    assert "pip install loja" in found.text and "## Testing" not in found.text


def test_the_environment_variables_with_the_lines_that_read_them(project):
    found = asked(project, "quais variáveis de ambiente existem?")
    assert found.notes[0] == "variáveis de ambiente lidas no código (5): API_URL, LOJA_BANCO, LOJA_PORTA, MODO, VITE_URL"
    assert {"loja/main.py", "loja/banco.py", "web/a.ts", "Dockerfile"} <= set(found.paths) and dict(found.lines_by_path)["loja/main.py"] == (9,)
    for absent in ("COMENTARIO", "TEXTO", "SO_NO_TESTE", "DO_VENDOR"):
        assert absent not in found.text


def test_the_dependencies_are_the_packages_that_the_code_imports(project):
    found = asked(project, "quais são as dependências do projeto?")
    assert found.notes[:2] == ("pacotes de fora do projeto importados pelo código, com o número de arquivos: requests (2), react (1)", "só pelos testes: pytest (1)")
    assert dict(found.lines_by_path)["loja/banco.py"] == (3,) and dict(found.lines_by_path)["web/a.ts"] == (1,)


def test_running_the_project_finds_where_it_starts(project):
    found = asked(project, "como eu rodo o projeto?")
    assert "arquivos que iniciam o programa: loja/main.py" in found.notes and "loja/main.py" in found.paths


def test_a_subject_takes_its_part_of_the_readme(project):
    found = asked(project, "como configurar o banco de dados?")
    assert "O banco usa sqlite" in found.text and "loja/banco.py" in found.paths and found.notes[0].endswith("config/app.yaml")


def test_the_conversation_only_changes_when_the_question_names_the_project(project):
    first = asked(project, "explique `passo_3`")
    assert asked(project, "explique `passo_3`", "e como eu testo?").text == first.text
    assert "Makefile" in asked(project, "explique `passo_3`", "como eu rodo os testes?").paths


@pytest.mark.parametrize("question", ["como eu rodo os testes?", "quais variáveis de ambiente existem?", "quais são as dependências?", "como eu rodo o projeto?", "resuma o README", "o que docs/uso.md diz sobre cache?"])
@pytest.mark.parametrize("budget", [6_000, 9_000, 32_000, 64_000])
def test_the_budget_holds(project, question, budget):
    found = asked(project, question, budget=budget)
    assert found.paths and found.size_bytes <= budget // 2 and about_the_code(project, question)


def test_a_document_that_the_question_names(project):
    whole = asked(project, "resuma docs/uso.md")
    assert whole.paths == ("docs/uso.md",) and not whole.notes and "## Cache" in whole.text
    assert asked(project, r"resuma Docs\USO.md").text == whole.text
    part = asked(project, "o que o README fala sobre o banco de dados?")
    assert part.paths == ("README.md",) and "O banco usa sqlite" in part.text and part.notes[0].startswith("arquivo maior que o orçamento, ")
    assert asked(project, "resuma docs/uso.md", "e o README?").paths == ("README.md",)
    with pytest.raises(ValueError, match="CHANGELOG.md não entra nas fontes"):
        asked(project, "resuma CHANGELOG.md")


@pytest.mark.parametrize("question, names", [("resuma o README", ("README.md",)), ("compare README.md e docs/a/b.md", ("README.md", "docs/a/b.md")), ("o readme.txt", None), ("a função readme()", None), ("como escrever um bom README?", None), ("how do I write a README?", None), ("resuma a README", ("README.md",)),
                                             ("my-readme", None), ("src/README", None), ("a.mdx", None), ("https://x.com/README.md", None), (r"docs\a.md", ("docs/a.md",))])
def test_the_names_of_documents(question, names):
    assert document_context.asked(question) == names


def test_a_secret_stays_out(tmp_path):
    secret = 'CHAVE = "ghp_' + "a1B2" * 9 + '"\n'
    fixture_repository(tmp_path / "repo", FILES | {"loja/banco.py": FILES["loja/banco.py"] + secret, "docs/uso.md": secret}, "Projeto")
    source = GitScope(tmp_path / "repo", ".", tmp_path / "p")
    for question in ("quais variáveis de ambiente existem?", "quais são as dependências?", "como eu rodo o projeto?"):
        found = asked(source, question)
        assert "loja/banco.py" not in found.paths and "ghp_" not in found.text
    assert any(re.search(r"possível segredo.*loja/banco\.py:7", note) for note in asked(source, "quais variáveis de ambiente existem?").notes)
    with pytest.raises(ValueError, match="segredo"):
        asked(source, "resuma docs/uso.md")


def test_a_small_project_goes_whole_with_the_readme(tmp_path):
    files = {name: FILES[name] for name in ("Makefile", "loja/main.py", "loja/banco.py")} | {"README.md": "# Loja\n\n## Testing\n\nUse `make test`.\n"}
    fixture_repository(tmp_path / "repo", files, "Projeto")
    found = asked(GitScope(tmp_path / "repo", ".", tmp_path / "p"), "como eu rodo os testes?")
    assert set(found.paths) == set(files) and "return sqlite3.connect" in found.text


def test_a_project_without_any_help_shows_what_it_is(tmp_path):
    fixture_repository(tmp_path / "repo", {f"loja/m{n:02}.py": FILES[f"loja/m{n:02}.py"] for n in range(40)}, "Projeto")
    source = GitScope(tmp_path / "repo", ".", tmp_path / "p")
    assert asked(source, "how to install it?").notes[0].startswith("pastas do escopo")
    assert asked(source, "quais são as dependências?").notes[0] == "nenhum pacote de fora do projeto importado nos 40 arquivos lidos"


@pytest.mark.parametrize("question, topics", [
    ("como o servidor inicia?", None), ("how does the server start?", None), ("como o módulo principal inicia?", None), ("how is the worker launched?", None),
    ("tem erro na configuração?", None), ("there are problems in the setup?", None), ("a instalação tem algum risco?", None), ("quais os bugs do build?", None),
    ("como eu inicio o servidor?", ("run",)), ("como iniciar o servidor?", ("run",)), ("how do I start the server?", ("run",)), ("como o projeto roda?", ("run",)), ("how does the app start?", ("run",)),
    ("em qual porta o servidor roda?", ("config",)), ("where is it configured?", ("config",)),
])
def test_what_the_code_does_by_itself_is_not_how_to_use_it(question, topics):
    assert howto_context.asked(question) == topics


def test_how_the_server_starts_sends_its_code(project, tmp_path):
    files = FILES | {"loja/servidor.py": "class Servidor:\n    def iniciar(self, porta):\n        self.socket = abrir(porta)\n        return self\n" + "# x\n" * 900}
    fixture_repository(tmp_path / "repo", files, "Projeto")
    found = asked(GitScope(tmp_path / "repo", ".", tmp_path / "p"), "como o servidor inicia?")
    assert found.paths[0] == "loja/servidor.py" and "abrir(porta)" in found.text


@pytest.mark.parametrize("question", ["qual a versão mínima do python?", "which python version do I need?", "qual versão do node é suportada?", "what is the minimum java version?"])
def test_the_version_of_the_language_is_a_question_about_the_installation(question):
    assert howto_context.asked(question) == ("install",)


@pytest.mark.parametrize("question, expected", [
    ("How do I run the tests?", ["Test folders: tests (1).",
                                "Mention these data files by name to include them: pyproject.toml.",
                                "Related files excluded from sources: requirements.txt."]),
    ("Which environment variables does it read?", [
        "Environment variables read by the code (5): API_URL, LOJA_BANCO, LOJA_PORTA, MODO, VITE_URL."]),
    ("What third-party libraries does it use?", [
        "Third-party packages by file count: requests (2), react (1).", "Imported only by tests: pytest (1)."]),
    ("How do I run the project?", ["Program entry points: loja/main.py."]),
])
@pytest.mark.parametrize("rich", [False, True])
def test_project_source_notes_read_in_english_without_changing_the_prompt(project, question, expected, rich):
    from anaconda_harness import i18n, terminal_chat, theme

    source = asked(project, question)
    raw = source.notes, source.text
    with i18n.using("en"):
        notes = terminal_chat._source_notes(source.notes, whole=not rich)
        mode = theme.Mode(rich=rich, color=False, unicode=True, width=65)
        rendered = "".join(text for _, text in theme.render(notes, mode))
        for message in expected:
            assert message in " ".join(rendered.split()), rendered
    assert (source.notes, source.text) == raw
    assert all(note in source.text for note in source.notes)


@pytest.mark.parametrize("original, expected", [
    ("arquivos que iniciam o programa: Arquivo", "Program entry points: Arquivo."),
    ("só pelos testes: pytest (4) e mais 8", "Imported only by tests: pytest (4) and 8 more."),
    ("imports lidos em 1 de 20 arquivos", "Imports checked in 1 of 20 files."),
    ("nenhum pacote de fora do projeto importado nos 1 arquivos lidos", "No third-party imports in the file checked."),
    ("nenhum pacote de fora do projeto importado nos 40 arquivos lidos", "No third-party imports in the 40 files checked."),
    ("leituras do ambiente em arquivos com possível segredo, fora das fontes: src/main.py:7",
     "Environment reads excluded due to possible sensitive data: src/main.py:7."),
])
def test_source_notes_translate_the_explanation_and_keep_the_literal_names(original, expected):
    from anaconda_harness import i18n, terminal_chat, theme

    for lang, message in (("en", expected), ("pt", original[0].upper() + original[1:] + ".")):
        with i18n.using(lang):
            mode = theme.Mode(rich=False)
            notes = terminal_chat._source_notes([original])
            assert "".join(t for _, t in theme.render(notes, mode)).strip() == message


@pytest.mark.parametrize("lang, title, extra", [
    ("en", "Test folders", " and 16 more"), ("pt", "Pastas com testes", " e mais 16"),
])
def test_short_source_notes_count_names_already_omitted_by_the_source(lang, title, extra):
    from anaconda_harness import i18n, terminal_chat

    folders = [f"tests/{i} (1)" for i in range(10)]
    note = "pastas com testes: " + ", ".join(folders) + " e mais 12"
    with i18n.using(lang):
        [shown] = terminal_chat._source_notes([note], whole=False)
        assert shown.text == f"{title}: {', '.join(folders[:6])}{extra}."
        [full] = terminal_chat._source_notes([note])
        assert full.text == f"{title}: {', '.join(folders)}{extra.replace('16', '12')}."
