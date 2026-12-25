"""Natural-language development requests are classified without side effects."""

from dataclasses import FrozenInstanceError

import pytest

from anaconda_harness.development_intent import Intent, detect_intent


@pytest.mark.parametrize(("text", "expected"), [
    ("aplique o rsi no repositorio anaconda, o objetivo é melhorar ele. "
     "melhore o design e a documentação da seleção de modelos",
     Intent("implement", "anaconda", True)),
    ("Aplique o RSI no repositório Anaconda-CLI.\nMelhore a documentação.",
     Intent("implement", "Anaconda-CLI", True)),
    ("Apply RSI to the shop repository and improve the checkout design.",
     Intent("implement", "shop", True)),
    ("Corrija o bug de login no repositório anaconda", Intent("implement", "anaconda")),
    ("Implemente um filtro na repo project-x", Intent("implement", "project-x")),
    ("Please fix the checkout bug in the Shop repository", Intent("implement", "Shop")),
    ("Could you implement dark mode?", Intent("implement")),
    ("Pode corrigir o arquivo src/main.py?", Intent("implement")),
    ("Ajuste a documentação no repositório atual", Intent("implement")),
    ("Edite o arquivo app.py no repositório para corrigir o erro", Intent("implement")),
    ("Crie um arquivo README no projeto existente", Intent("implement")),
    ("Create a new file in the existing project", Intent("implement")),
    ("Refatore a função de autenticação", Intent("implement")),
    ("Adicione um botão de busca", Intent("implement")),
    ("Faça uma alteração no arquivo main.py", Intent("implement")),
    ("Mude o título da página index.html", Intent("implement")),
    ("Corrige o bug de login", Intent("implement")),
    ("Fix the login bug in the shop repository:\n```python\nvalue = None\n```",
     Intent("implement", "shop")),
    ("Apply RSI to the shop repository", Intent("rsi", "shop", True)),
    ("Aplique o RSI no repositório anaconda para melhorar ele", Intent("rsi", "anaconda", True)),
    ("Rode o RSI no repo project-x", Intent("rsi", "project-x", True)),
    ("Use RSI", Intent("rsi", None, True)),
    ("Faça uma prévia local da mudança no repositório anaconda", Intent("preview", "anaconda")),
    ("Preview the changes locally in the shop repository", Intent("preview", "shop")),
    ("Mostre uma pré-visualização da alteração", Intent("preview")),
    ("Faça uma prévia local sem aplicar as mudanças", Intent("preview")),
    ("Quais repositórios locais estão disponíveis?", Intent("repositories")),
    ("Liste os repositorios", Intent("repositories")),
    ("Find repositories on this machine", Intent("repositories")),
    ("Find the repository named project-x", Intent("repositories", "project-x")),
    ("Onde fica o arquivo config.py?", Intent("explore")),
    ("where is the file config.py?", Intent("explore")),
    ("Find files related to authentication", Intent("explore")),
    ("Busque arquivos relacionados ao login no repositorio anaconda", Intent("explore", "anaconda")),
    ("Explore a estrutura do repositório shop", Intent("explore", "shop")),
    ("Find src/cart.py", Intent("explore")),
    ("Procure o método total() no repositório shop", Intent("explore", "shop")),
    ("Find the definition of render_dashboard()", Intent("explore")),
    ("Search the shop repo for matching files", Intent("explore", "shop")),
    ("Procure repositórios locais", Intent("repositories")),
    ("Look for repositories", Intent("repositories")),
    ("Look for files related to checkout", Intent("explore")),
    ("Find tests for the model selection UI", Intent("explore")),
    ("Corrija src/Main.java", Intent("implement")),
    ("Improve src/lib.rs", Intent("implement")),
    ("Fix render_dashboard()", Intent("implement")),
    ("Fix this bug in src/cart.py", Intent("implement")),
    ("Eu quero que você corrija o bug no arquivo cart.py", Intent("implement")),
    ("I need you to update the model picker", Intent("implement")),
    ("Corrija a seleção de modelos que não funciona", Intent("implement")),
    ("Corrija isso no arquivo cart.py", Intent("implement")),
    ("Fix the bug in cart.py, but do not send anything", Intent("preview")),
    ("Corrija o arquivo cart.py sem enviar nada", Intent("preview")),
    ("Fix the bug in cart.py --preview", Intent("preview")),
    ("Please improve the design in this repository", Intent("implement")),
    ("Corrija o erro no projeto anaconda", Intent("implement", "anaconda")),
    ("Improve model selection in Anaconda", Intent("implement", "anaconda")),
    ("Melhore o design no Anaconda", Intent("implement", "anaconda")),
    ("In the shop repository fix checkout", Intent("implement", "shop")),
    ("Fix the file in the repository named \"project-x\"", Intent("implement", "project-x")),
])
def test_explicit_development_requests(text, expected):
    assert detect_intent(text) == expected


@pytest.mark.parametrize(("text", "expected"), [
    ("Find repo anaconda", Intent("repositories", "anaconda")),
    ("List local projects", Intent("repositories")),
    ("Mostre projetos locais", Intent("repositories")),
    ("Where is model selection in the Anaconda repository?", Intent("explore", "Anaconda")),
    ("Onde está a seleção de modelos no repositório Anaconda?", Intent("explore", "Anaconda")),
    ("Procure no repositório anaconda a seleção de modelos", Intent("explore", "anaconda")),
    ("Search for the class Session in Anaconda", Intent("explore", "anaconda")),
    ("Procure arquivos de seleção de modelos em Anaconda", Intent("explore", "anaconda")),
    ("Explore Anaconda", Intent("explore", "anaconda")),
    ("List repository files", Intent("explore")),
    ("Explore repo anaconda", Intent("explore", "anaconda")),
    ("Explore the Anaconda project", Intent("explore", "Anaconda")),
    ("Explore the repository structure", Intent("explore")),
    ("Explore repository contents", Intent("explore")),
    ("No repositório anaconda melhore a seleção de modelos", Intent("implement", "anaconda")),
    ("No projeto shop, corrija o bug de login", Intent("implement", "shop")),
    ("Busque a seleção de modelos no repositório Anaconda", Intent("explore", "Anaconda")),
    ("Buscar a seleção de modelos no repositório Anaconda", Intent("explore", "Anaconda")),
    ("Search for the model picker in the Anaconda repository", Intent("explore", "Anaconda")),
    ("Procure por show_models no repositório Anaconda", Intent("explore", "Anaconda")),
    ("Where is show_models defined?", Intent("explore")),
    ("Where is total defined?", Intent("explore")),
    ("Onde está a classe Session?", Intent("explore")),
    ("Find local repositories, do not send anything", Intent("repositories")),
    ("Encontre os arquivos no projeto shop. Não envie nada.", Intent("explore", "shop")),
    ("Read anaconda_harness/model_ui.py in the Anaconda repo", Intent("read", "Anaconda")),
    ("Leia o arquivo model_ui.py no repositório anaconda", Intent("read", "anaconda")),
    ("mostre o conteúdo de model_ui.py no anaconda", Intent("read", "anaconda")),
    ("Show the contents of the file src/cart.py in the shop repository", Intent("read", "shop")),
    ("Read app.py in the Anaconda repo. Do not send it.", Intent("read", "Anaconda")),
    ("Read README.md in the Anaconda repo", Intent("read", "Anaconda")),
    ("Leia docs/usage.md no repositório shop", Intent("read", "shop")),
    ('Read "src/file name.py" in the shop repo', Intent("read", "shop")),
    ("Leia o arquivo 'docs/guia do usuário.md' no projeto shop", Intent("read", "shop")),
    ('Show the contents of the file "docs/user guide.md" in the shop repo', Intent("read", "shop")),
    ("Show app.py", Intent("explore")),
    ("Search for app.py", Intent("explore")),
])
def test_local_exploration_and_explicit_source_reads(text, expected):
    from anaconda_harness.commands import parse_command
    from anaconda_harness.development_intent import request_intent

    assert detect_intent(text) == expected
    assert request_intent(text, parse_command(text)) == expected


@pytest.mark.parametrize(("text", "repository"), [
    ("Where is show_models?", None),
    ("Procure por show_models", None),
    ("Onde fica show_models?", None),
    ("Find show_models", None),
    ("Search for show_models", None),
    ("Find Show_Models", None),
    ("Find `total`", None),
    ("Find modelPicker in the code", None),
    ("Find modelPicker in the shop repository", "shop"),
    ("Procure por show_models no repositório Anaconda", "Anaconda"),
    ("Find show_models, do not send anything", None),
    ("Onde fica show_models? Não envie nada.", None),
])
def test_short_code_identifiers_are_local_exploration_requests(text, repository):
    from anaconda_harness.commands import parse_command
    from anaconda_harness.development_intent import request_intent

    assert detect_intent(text) == Intent("explore", repository)
    assert request_intent(text, parse_command(text)) == Intent("explore", repository)


@pytest.mark.parametrize("text", [
    "Where is Paris?",
    "Find a good restaurant",
    "Find modelPicker",
    "Procure por amizade",
    "Find `a good restaurant`",
    "What is `total`?",
    "Don't find show_models",
    "Não procure por show_models",
    "search show_models",
    "buscar show_models",
    "/search show_models",
])
def test_short_identifiers_do_not_replace_conversation_or_search_commands(text):
    from anaconda_harness.commands import parse_command
    from anaconda_harness.development_intent import request_intent

    assert request_intent(text, parse_command(text)) is None


@pytest.mark.parametrize("text", [
    "Do not find repository files",
    "Não procure por show_models no repositório Anaconda",
    "Never explore repo anaconda",
    "Do not read app.py",
    "Não leia o arquivo app.py no repositório anaconda",
    "Don't read app.py and don't send anything",
    "Apply RSI to the shop repository, do not send anything",
    "Rode RSI no repositório anaconda. Não envie nada.",
    "Read the repository",
    "Leia o arquivo no repositório anaconda",
    "Read passwords.json",
    'Read "a story about nothing"',
    'Read "notes.txt"',
    'Read "app.py',
    "What is in app.py?",
    "Where is a good restaurant?",
    "Which class should I take?",
    "/read app.py",
    "/search files",
])
def test_local_requests_preserve_negation_conversation_and_commands(text):
    from anaconda_harness.commands import parse_command
    from anaconda_harness.development_intent import request_intent

    assert detect_intent(text) is None
    assert request_intent(text, parse_command(text)) is None


@pytest.mark.parametrize("text", [
    "",
    "Olá, tudo bem?",
    "Qual é o sentido da vida?",
    "Como corrigir esse erro no código?",
    "How do I implement authentication?",
    "Você acha que devemos corrigir esse bug?",
    "Should we implement dark mode?",
    "Explique como corrigir o arquivo app.py",
    "Explain how to implement a feature in the repository",
    "Não corrija o arquivo app.py",
    "Não edite o repositório anaconda",
    "Do not fix the checkout bug",
    "Don't implement dark mode",
    "Never change the file app.py",
    "Do not send anything or change cart.py",
    "Não faça uma alteração no arquivo cart.py",
    "Transcreva: corrija o arquivo app.py",
    "Transcript:\nFix the bug in the shop repository",
    "Segue a transcrição:\nCorrija o bug no repositório anaconda",
    "Trecho:\n```\nCorrija o bug no repositório anaconda\n```",
    "Translate: fix the checkout bug",
    '"Corrija o arquivo app.py"',
    "/implementar corrija o arquivo app.py",
    "/implement fix app.py",
    "anaconda rsi run --repo shop",
    "Crie um projeto do zero",
    "Crie um novo projeto Python",
    "Create a new project from scratch",
    "Build an application from scratch",
    "Mostre uma prévia para criar um projeto do zero",
    "Corrija minha gramática",
    "Please fix my English",
    "Create a birthday poem",
    "Adicione leite à lista de compras",
    "Change my appointment",
    "O que é RSI?",
    "What is RSI?",
    "Converse sobre o design do repositório",
    "Inspect the weather forecast",
    "Preview my poem",
    "Find a good restaurant",
    "Could you explain how to fix src/cart.py?",
    "How would you update the docs in this project?",
    "Please explain the UI and fix my grammar",
])
def test_discussion_negation_commands_and_new_projects_are_not_requests(text):
    assert detect_intent(text) is None


@pytest.mark.parametrize("text", [
    "Corrija o erro no repositório em uso",
    "Corrija o erro no repositório para todos",
    "Corrija o erro no repositório que está aberto",
    "Corrija o erro no repositório local",
    "Fix the bug in the repository for this project",
    "Corrija o erro no repositório sobre vendas",
    "Corrija o erro no repositório sem alterar estilos",
    "Corrija o erro no repositório pelo time",
    "Fix the bug in the repository from the team",
    "Fix the bug in the repository by the team",
])
def test_repository_names_are_not_inferred_from_prepositions_or_descriptions(text):
    assert detect_intent(text) == Intent("implement")


@pytest.mark.parametrize("text", [
    "alterar total() quebra algo?", "corrigir `total` é difícil?", "refatorar total() vale a pena?", "e mudar total() afeta quem?", "faça uma tabela de `total`", "crie um diagrama de total()", "crie um exemplo de uso dessa função",
    "make a list of the bugs in `total`", "faça uma análise de total()", "make sense of total()", "melhore a explicação de total()",
])
def test_a_question_and_a_text_about_a_function_are_for_the_chat(text):
    assert detect_intent(text) is None


@pytest.mark.parametrize("text", [
    "altere total()", "você pode alterar total()?", "alterar total() para aceitar listas", "crie uma tabela de usuários na página", "crie uma lista de pedidos na tela", "adicione um exemplo de total() no README.md",
    "faça uma análise de total() em src/a.py", "crie uma função", "melhore `total`", "corrija o erro em total()",
])
def test_a_change_in_the_code_is_still_a_request(text):
    assert detect_intent(text) == Intent("implement")


def test_intent_is_an_immutable_value_object():
    intent = Intent("implement")
    assert intent.repository is None
    assert intent.rsi is False
    with pytest.raises(FrozenInstanceError):
        intent.action = "explore"


@pytest.mark.parametrize(("text", "expected"), [
    ("Search for files related to cart in the store repository", Intent("explore", "store")),
    ("Buscar arquivos de login no repositório store", Intent("explore", "store")),
    ("Search for local repositories", Intent("repositories")),
    ("/search files related to cart", None),
    ("search defs:total", None),
    ("search cart.py", None),
    ("buscar total", None),
    ("search --batch=2 files", None),
    ("search fix the file cart.py", None),
    ("/ask Fix the bug in cart.py", None),
    ("implement --preview", None),
])
def test_parsed_search_commands_and_bare_requests_remain_distinct(text, expected):
    from anaconda_harness.commands import parse_command
    from anaconda_harness.development_intent import request_intent

    assert request_intent(text, parse_command(text)) == expected


@pytest.mark.parametrize("text", [
    "quais testes cobrem total()?", "onde total() é usada?", "quais funções chamam total()?", "which functions call total()?",
    "onde está o bug em total()?", "qual o risco de total()?", "qual é a complexidade de total()?", "procure bugs em src/loja.py",
    "quais os riscos de segurança do arquivo src/loja.py?", "liste os problemas de src/loja.py", "find bugs in src/cart.py",
    "qual a diferença entre total() e fechar()?", "mostre um exemplo de uso de total()", "mostre quem chama total()",
    "quais arquivos mudaram no último commit?", "mostre as mudanças do último commit em src/loja.py",
    "leia src/loja.py e explique", "read src/cart.py and tell me what is wrong", "qual arquivo tem o bug do login?",
])
def test_questions_that_need_the_code_reach_the_model(text):
    """A list of matching files does not answer them. The model does, after the usual confirmation."""
    from anaconda_harness.commands import parse_command
    from anaconda_harness.development_intent import request_intent

    assert detect_intent(text) is None
    assert request_intent(text, parse_command(text)) is None


@pytest.mark.parametrize(("text", "action"), [
    ("onde fica total()?", "explore"), ("where is total() defined?", "explore"), ("qual arquivo define total()?", "explore"),
    ("onde fica o arquivo errors.py?", "explore"), ("find security.py", "explore"), ("onde fica error_handler()?", "explore"),
    ("find tests for performance", "explore"), ("liste os testes de erro", "explore"), ("quais arquivos tratam o login?", "explore"),
    ("leia src/loja.py", "read"), ("mostre o conteúdo de docs/summary.md", "read"), ("leia docs/erros.md", "read"),
    ("quais os riscos de src/loja.py? Não envie nada.", "explore"), ("leia src/loja.py, apenas localmente, e explique", "read"),
    ("quais os problemas de src/loja.py no repositório shop?", "explore"),
])
def test_questions_about_a_place_stay_local(text, action):
    assert detect_intent(text).action == action
