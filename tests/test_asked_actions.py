"""What people ask the console to do and the model cannot: the answer is the next step, and nothing is sent."""
import time

import pytest

from anaconda_harness import asked_actions, cli, i18n, implementation, patch_ui
from anaconda_harness.experiment_data import fixture_repository
from tests.test_patch_follow_up import Console, FILES

ACTIONS = {
    "tests": ["rode os testes", "roda os testes pra mim", "pode rodar os testes?", "run the tests", "execute a suíte de testes", "can you run all the tests please?"],
    "run": ["rode o projeto", "execute o programa", "start the app", "inicie o servidor"],
    "commit": ["commit", "faça um commit", "faz o commit das mudanças", "commita tudo", "commit the changes", "please commit this"],
    "push": ["dê push", "faça push das mudanças", "push"], "branch": ["crie uma branch nova", "create a branch called preco"], "switch": ["mude para a branch main", "switch to branch main"],
    "pr": ["abra um pull request", "open a PR"], "folder": ["crie uma pasta docs", "create a folder named src/novo"], "move": ["renomeie loja/caixa.py para loja/venda.py", "move a.py to b/a.py"],
    "delete": ["apague o arquivo loja/caixa.py", "delete loja/caixa.py", "remova o arquivo \"a b.py\""], "undo": ["desfaça", "undo", "volte atrás", "desfaça a última mudança", "reverta o último patch"],
    "uncommit": ["desfaça o último commit", "revert the last commit"], "install": ["instale o pytest", "instale as dependências", "install react"], "screen": ["cls", "limpe a tela", "clear the screen"],
    "stop": ["pare", "cancele", "stop"], "help": ["o que você faz?", "o que você consegue fazer?", "quais comandos existem?", "what can you do?", "como eu uso isso?"], "leave": ["tchau", "bye", "até logo", "exit()", ":q"],
    "model": ["troque o modelo", "use outro modelo", "change the model"], "claude": ["use o claude", "mude para o claude code"], "codex": ["use o codex"], "language": ["mude o idioma para inglês", "set the language to Portuguese"],
    "history": ["mostre o histórico", "show the history"], "copy": ["copie a resposta", "copy the last answer"], "copy_code": ["copie o código"], "save": ["salve a conversa", "export the chat", "salve isso"],
    "usage": ["quantos tokens usei?", "quanto gastei?", "how many tokens did I use?"], "update": ["atualize o anaconda"], "version": ["qual versão você está usando?", "what version is this?"], "page": ["próxima página"],
    "list": ["quais arquivos existem?", "what files are there?"], "read": ["cat loja/preco.py", "type loja\\preco.py", "mostre o arquivo loja/preco.py"], "search": ["grep total", "procure por desconto", "search for \"taxa fixa\""], "cd": ["cd loja"],
    "patch": ["aplique o patch", "teste o patch", "descarte o último patch", "mostre o diff", "show the patch", "show me the diff"], "findings": ["mostre os achados"], "report": ["abra o relatório", "show the report"], "scope": ["mude o escopo para loja", "use a pasta loja", "trabalhe só na pasta loja"],
    "project": ["mude de projeto", "abra o projeto ../outro", "troque de repositório"], "sources_on": ["ligue o contexto"], "sources_off": ["desligue as fontes", "turn off the sources"], "clear": ["limpe a conversa", "nova conversa", "new chat", "start a new chat"],
    "again": ["comece de novo", "recomeçar", "start over"], "logout": ["logout", "sair da conta", "trocar de conta"], "login": ["fazer login", "log in"], "budget": ["aumente o orçamento"], "repeat": ["repita a resposta", "repete", "mostre a resposta de novo"],
    "who": ["qual modelo você usa?", "que modelo é esse?", "what model is this?"], "broken": ["deu erro", "não funcionou", "it doesn't work"], "lost": ["me ajuda", "socorro", "help me"], "theme": ["tema escuro", "mude o tema", "aumente a fonte"],
    "where_history": ["onde fica o histórico?"], "drop_history": ["apague o histórico", "limpe o histórico"], "settings": ["configurações", "settings"], "project_new": ["crie um projeto", "novo projeto", "crie um projeto chamado agenda"],
    "shell": ["git status", "git push origin main", "git commit -m \"arruma o total\"", "npm test", "rode npm test", "npm install react", "pytest -q tests/a.py", "rode python main.py", "rm -rf build", "$ git log --oneline", "PS C:\\loja> git status",
              "make test", "go test ./...", "docker compose up -d", "winget install Git.Git"],
}
OTHERS = [
    "git push falhou", "git rebase tutorial", "pytest fixtures", "move total to utils", "copy the function to utils.py", "go get it", "npm install quebrou", "git merge ou rebase", "python é lento", "make it faster", "touch the button",
    "docker compose up não funciona", "make the tests pass", "run the function total", "node é bom?", "rm é perigoso", "npm test falha no windows", "remova o parâmetro x de total.py", "mostre os erros de loja/a.py", "apague a função total de loja/a.py",
    "mude o modelo de dados", "pare de usar listas", "execute os testes e explique", "como rodo os testes?", "por que os testes falham?", "escreva uma mensagem de commit", "o que faz o git push?", "renomeie total para soma", "mova total para utils.py",
    "instale um handler de erro", "cancele o pedido quando fechar", "atualize o readme", "copie a lista antes de mudar", "qual versão do python?", "use o modelo Pedido", "quanto custou o pedido 3?", "procure por bugs", "o que faz?", "o que você faz com total()?",
    "volte atrás na decisão", "undo stack", "clear the list", "stop the server when idle", "push the item to the list", "run the server on port 80", "mostre loja.total", "apague?", "commit?", "", "/ler a.py", "crie um arquivo a.py", "explique o commit",
    "aplique o patch de segurança em loja/a.py", "abra o relatório de vendas", "mostre os achados do cliente", "crie um projeto de agenda em python", "limpe a conversa do banco", "mude as cores do botão", "reset the chat history table", "ative as fontes do css",
    "qual modelo de dados usar?", "que modelo é esse em loja/a.py?", "repita o teste 3 vezes", "diminua o limite de tokens do usuário", "deu erro no login", "não funcionou o desconto", "me ajuda com total()", "configurações do banco", "troque a fonte do título em app.css",
    "teste o patch com valores negativos", "abra o projeto e explique", "sair do laço", "q é o quê?", "não entendi", "quem é você?", "comece de novo do passo 2", "onde fica o histórico de pedidos?",
    "sim", "oi", "continue", "linha um\nrode os testes", "rode os testes " * 40,
]


@pytest.mark.parametrize("name, line", [(name, line) for name, lines in ACTIONS.items() for line in lines])
def test_the_line_is_recognized(name, line):
    assert (asked_actions.find(line) or ("",))[0] == name


@pytest.mark.parametrize("line", OTHERS)
def test_a_question_or_a_request_about_the_code_is_not(line):
    assert asked_actions.find(line) is None


def test_the_names_are_kept_as_they_were_written():
    assert asked_actions.find("renomeie Loja/Preço.py para \"loja/novo preço.py\"")[1] == ("Loja/Preço.py", "loja/novo preço.py")
    assert asked_actions.find("git commit -m \"Arruma o Total\"")[1] == ("git commit -m \"Arruma o Total\"",) and asked_actions.find("PS C:\\Loja> git status")[1] == ("git status",)


@pytest.mark.parametrize("piece", ["rode ", "o ", "please ", "git ", "a.", "/", "\"", "'", "`", "-x ", "remova ", "crie uma pasta ", "ab ", "mude ", " ", "git push ", "pra mim ", ".", "\\"])
def test_long_lines_stay_fast(piece):
    started = time.perf_counter()
    for lead in ("", "rode ", "git push ", "remova o arquivo ", "crie um arquivo ", "procure por ", "pytest ", "PS "):
        asked_actions.find((lead + piece * 200)[:200])
        asked_actions.new_file(lead + piece * 20_000)
        asked_actions.nameless_file(lead + piece * 20_000)
    assert time.perf_counter() - started < 2


@pytest.fixture
def console(tmp_path, monkeypatch):
    return Console(tmp_path, monkeypatch, FILES, ["Resposta."] * 5)


@pytest.mark.parametrize("line, shown", [
    ("rode os testes", "Rode python -m pytest em outro terminal"), ("rode o projeto", "Pergunte “como eu rodo o projeto?”"), ("commit", "git add -A"), ("apague o arquivo loja/caixa.py", "Rode git rm loja/caixa.py em outro terminal"),
    ("renomeie loja/caixa.py para loja/venda.py", "Rode git mv loja/caixa.py loja/venda.py"), ("crie uma branch preco", "git switch -c preco"), ("desfaça", "não há o que desfazer"), ("cd loja", "/escopo loja"), ("use o claude", "/provedor claude-code"),
    ("mude o idioma para inglês", "/idioma en"), ("npm test", "Rode npm test em outro terminal"), ("limpe a tela", "Ctrl+L"),
])
def test_the_next_step_comes_at_once(console, capsys, line, shown):
    console.session.execute(line)
    out = " ".join(capsys.readouterr().out.split())
    assert shown in out and "Nada foi enviado. Para perguntar mesmo assim, use /perguntar TEXTO." in out and not console.sent


def test_what_the_console_has_is_done(console, capsys):
    session = console.session
    session.execute("cat loja/preco.py")
    assert "def total(itens):" in capsys.readouterr().out
    session.execute("grep desconto")
    assert "loja/preco.py:5" in capsys.readouterr().out
    session.execute("quais arquivos existem?")
    assert "loja/" in capsys.readouterr().out
    session.execute("o que você faz?")
    assert "/implementar" in capsys.readouterr().out.replace("/implement", "/implementar") and not console.sent
    assert session.execute("tchau") is False


def test_a_name_that_is_no_file_goes_on(console):
    console.session.execute("remova loja.total")
    console.session.execute("/perguntar rode os testes")
    assert len(console.sent) == 2


def test_session_commands_in_plain_words(console, capsys):
    session = console.session
    session.execute("use a pasta loja")
    assert session.scope == "loja"
    session.execute("mude o escopo para .")
    assert session.scope == "."
    session.execute("use a pasta loja")
    session.execute("mude o escopo para a raiz")
    assert session.scope == "."
    session.execute("desligue as fontes")
    assert not session.use_sources
    for line, shown in (("mostre o patch", "No patches in local history"), ("aplique o patch", "Nenhum patch validado"), ("qual modelo você usa?", session.model), ("onde fica o histórico?", str(session.data_dir)), ("limpar tela", "Ctrl+L"), ("sair da conta", "codex logout"),
                        ("deu erro", "Cole aqui a mensagem de erro inteira"), ("me ajuda", "Comandos da sessão"), ("hisotrico", "/histor")):
        session.execute(line)
        assert shown in " ".join(capsys.readouterr().out.split()), line
    assert not console.sent and session.execute(":q") is False


def test_the_answer_is_shown_again_without_a_new_request(console, capsys):
    console.session.execute("o que faz desconto()?")
    capsys.readouterr()
    console.session.execute("repita a resposta")
    assert "Resposta." in capsys.readouterr().out and len(console.sent) == 1
    console.session.execute("deu erro")  # after an answer, the model knows what this is about
    assert len(console.sent) == 2
    console.session.execute("nova conversa")
    console.session.execute("repita a resposta")
    assert len(console.sent) == 3


def test_a_patch_in_plain_words_is_the_newest_one(console, monkeypatch):
    calls, record = [], {"id": "patch_" + "b" * 32, "estado": "VALIDADO", "arquivos": []}
    monkeypatch.setattr("anaconda_harness.ledger_patches.patches", lambda *_: [record])
    monkeypatch.setattr(console.session, "execute_command", lambda command, value, **_: calls.append((command, value)))
    for line in ("aplique o patch", "teste o patch", "descarte o patch", "mostre o diff"):
        console.session.execute(line)
    assert calls == [(command, implementation.short_id(record["id"])) for command in ("/aplicar", "/testar", "/descartar", "/patches")]


@pytest.mark.parametrize("word, near", [("hisotrico", "histor"), ("analizar", "anal"), ("implementr", "implement"), ("compra", ""), ("compras", ""), ("pergunta", ""), ("historia", ""), ("total", ""), ("desconto", ""), ("loja", ""), ("caixas", ""), ("arquitetura2", "")])
def test_a_lone_word_that_almost_spells_a_command(word, near):
    from anaconda_harness.stray_input import _mistyped
    assert (near in (_mistyped(word) or "")) if near else _mistyped(word) is None


def test_undo_names_the_files_of_the_last_patch(console, capsys, monkeypatch):
    record = {"id": "patch_" + "a" * 32, "estado": "APLICADO", "arquivos": ["loja/preco.py", "tests/test_novo.py"]}
    monkeypatch.setattr("anaconda_harness.ledger_patches.patches", lambda *_: [record])
    console.session.execute("desfaça a última mudança")
    out = capsys.readouterr().out
    assert implementation.short_id(record["id"]) in out and "git --literal-pathspecs restore -- loja/preco.py" in out and "tests/test_novo.py" in out and not console.sent
    monkeypatch.setattr("anaconda_harness.ledger_patches.patches", lambda *_: [{**record, "estado": "VALIDADO"}])
    console.session.execute("rode os testes")
    assert f"/testar {implementation.short_id(record['id'])}" in capsys.readouterr().out


def test_undo_after_an_answer_and_without_a_patch_is_about_the_answer(console):
    console.session.execute("o que faz desconto()?")
    console.session.execute("desfaça")
    assert len(console.sent) == 2


@pytest.mark.parametrize("names, command", [((), ""), (("package.json",), "npm test"), (("go.mod",), "go test ./..."), (("requirements.txt", "package.json"), "python -m pytest / npm test"), (("Loja.csproj",), "dotnet test")])
def test_the_command_that_tests_the_project(tmp_path, names, command):
    for name in names:
        (tmp_path / name).write_text("", encoding="utf-8")
    assert asked_actions._test_command(tmp_path) == command


@pytest.mark.parametrize("text, path", [("crie um arquivo utils.ts", "utils.ts"), ("crie o arquivo web\\util.ts com a função fechar", "web/util.ts"), ("create a file called notes.txt", "notes.txt"), ("crie um arquivo ./loja/datas.py com hoje()", "loja/datas.py"),
                                        ("crie um arquivo \"a b.py\"", "a b.py"), ("crie um arquivo para as datas", ""), ("crie uma função em loja/a.py", ""), ("adicione um arquivo de log em loja/a.py", "")])
def test_the_path_of_a_new_file(text, path):
    assert asked_actions.new_file(text) == path


def test_a_new_python_file_is_a_patch_and_any_other_an_answer(console, monkeypatch, capsys):
    prepared = []
    monkeypatch.chdir(console.session.repo)
    monkeypatch.setattr(patch_ui, "offer_patch", lambda session, preparation, **_: prepared.append(preparation))
    console.session.execute("crie um arquivo loja/datas.py com uma função hoje")
    assert prepared[0].new_files == ("loja/datas.py",) and prepared[0].targets == () and "loja/datas.py" in capsys.readouterr().out
    console.session.execute("crie o arquivo web/util.ts com a função fechar")
    assert len(prepared) == 1 and [patch for _, patch in console.sent] == [False] and "/copy 1 web/util.ts" in capsys.readouterr().out
    (console.session.repo.parent / "outra").mkdir()
    monkeypatch.chdir(console.session.repo.parent / "outra")  # `/copiar` writes where the terminal is, and not in the project of /repo
    console.session.execute("crie o arquivo \"web/o util.ts\" com a função fechar")
    assert f'/copy 1 "{console.session.repo / "web/o util.ts"}"' in " ".join(capsys.readouterr().out.split())
    for text in ("crie um arquivo para as datas", "crie um arquivo nada/datas.py com hoje()"):
        with pytest.raises(ValueError, match="Say where the new file goes|Use uma pasta que já tem arquivos"):
            console.session.execute(text)
    with pytest.raises(ValueError, match="limpa a tela"):
        console.session.execute("/limpar tela")


@pytest.mark.parametrize("words, shown", [(["rode", "os", "testes"], "Rode python -m pytest"), (["git", "status"], "Rode git status em outro terminal"), (["cat", "src/a.py"], "x = 1"), (["quais arquivos existem?"], "src/")])
def test_the_shell_gets_the_same_answer_without_authorization(tmp_path, monkeypatch, capsys, words, shown):
    fixture_repository(tmp_path / "repo", {"src/a.py": "x = 1\n", "tests/test_a.py": "def test_a():\n    pass\n"}, "Base")
    monkeypatch.chdir(tmp_path / "repo")
    monkeypatch.setenv(i18n.ENVIRONMENT, "pt")
    assert cli.main(words) == 0 and shown in capsys.readouterr().out
