"""The console offers the code when a question is about it, and only sends it after the confirmation."""
import pytest

from anaconda_harness import codex, console_ui, source_offer, terminal
from anaconda_harness.display import Cancelled
from anaconda_harness.policy import set_policy
from tests.test_recent_changes import Repo
from .discovery_support import discovery_root as discovery_root

SHOP = {"src/loja.py": "def fechar(itens):\n    return total(itens)\n\n\ndef total(itens):\n    return sum(itens)\n",
        "src/frete.py": "def frete(cep):\n    return 10\n"}
ABOUT_THE_CODE = ["explica total()", "erkläre total()", "que fait total() ?", "total() を説明して", "总结 total()", "revisa el último commit",
                  "explique total()", "o que faz `frete`?", "quem chama total?", "revise src/loja.py", "revise o último commit",
                  "explique este projeto", "review my code", "tem erro em loja.py?", "quais testes cobrem fechar()?",
                  "como o frete é calculado?", "onde fica a loja?", "how is the frete computed?", "o que o projeto faz?", "tem algum bug?", "quais os riscos?",
                  "where is the entry point?", "resuma a arquitetura", "por que a soma dos itens falha?",
                  # A word that the project declares as a function.
                  "explique frete", "o que faz frete?", "frete pode falhar?", "posso apagar fechar?", "qual a complexidade de total?", "was macht frete?"]
OTHER = ["oi, tudo bem?", "o que é um monad?", "explique print()", "o que faz `json.loads`?", "compare REST e gRPC",
         "revise nada.py", "como faço um commit?", "qual a capital da França?", "como calcular o frete?", "how do I compute a total in Python?", "o que é um frete?",
         "what is a loja?", "me conte uma piada sobre frete", "por que usar uma loja?", "você calcula frete?", "o que é um bug?", "como o zebralino funciona?",
         "quais as boas práticas de segurança?", "escreva um texto sobre a loja", "compare o frete e a loja"]


@pytest.fixture
def shop(tmp_path):
    repo = Repo(tmp_path / "repo")
    repo.commit(SHOP, "Loja")
    return repo


@pytest.fixture
def console(shop, monkeypatch):
    """A session at an interactive terminal: (session, prompts sent, answers to give)."""
    sent, answers = [], []

    def complete(prompt, model, *args, execution=None, **kwargs):
        sent.append(prompt)
        if execution is not None:
            execution.update(requested_model=model, observed_models=[], identity_status="not_reported", provider_calls=1)
        return "resposta", {"input_tokens": 1, "output_tokens": 1}

    monkeypatch.setattr(codex, "complete", complete)
    monkeypatch.setattr(terminal, "client_present", lambda provider: True)
    monkeypatch.setattr(console_ui, "interactive_terminal", lambda: True)
    monkeypatch.setattr(console_ui, "ask", lambda prompt="": answers.pop(0))
    return terminal.Session(repo=shop.path, data_dir=shop.profile), sent, answers


@pytest.mark.parametrize("question", ABOUT_THE_CODE)
def test_a_question_about_the_code_offers_it(console, question):
    session, sent, answers = console
    answers.append("sim")
    session.ask(question)
    assert session.use_sources and session.chat.context.paths and "def " in sent[0]
    session.ask("e agora?")  # approved: no other confirmation
    assert "def " in sent[1] and not answers


@pytest.mark.parametrize("question", OTHER)
def test_any_other_question_goes_alone(console, question):
    session, sent, _ = console
    session.ask(question)
    assert len(sent) == 1 and "def " not in sent[0] and not session.use_sources


@pytest.mark.parametrize("question, note", [("quem importa src/frete.py?", "nenhum arquivo do escopo importa src/frete.py"), ("existe dependência circular?", "ciclos de imports nos 2 arquivos")])
def test_the_links_between_the_files_are_offered_too(console, question, note):
    session, sent, answers = console
    answers.append("sim")
    session.ask(question)
    assert session.use_sources and note in sent[0]


def test_a_large_scope_is_not_read_for_each_message(shop, monkeypatch):
    source = source_offer.GitScope(shop.path, ".", shop.profile)
    assert source_offer.about_the_code(source, "como o frete é calculado?")
    monkeypatch.setattr(source_offer, "_MOST_BYTES", 10)
    monkeypatch.setattr(source_offer.word_ranking, "ranked", lambda *args: pytest.fail("read beyond the limit"))
    assert not source_offer.about_the_code(source, "como o frete é calculado?")


def test_a_refusal_sends_nothing_and_is_remembered(console, capsys):
    session, sent, answers = console
    session.ask("oi, tudo bem?")
    answers.append("")
    with pytest.raises(Cancelled, match="without the code"):
        session.ask("explique total()")
    assert len(sent) == 1 and not session.use_sources and len(session.chat.history) == 1  # the earlier chat is intact
    session.ask("explique total()")
    assert "def " not in sent[1] and "oi, tudo bem?" in sent[1]
    session.execute("/limpar")
    answers.append("sim")
    session.ask("explique total()")
    assert "def total" in sent[2]


def test_context_off_is_respected(console):
    session, sent, _ = console
    session.execute("/contexto on")
    session.execute("/contexto off")
    session.ask("explique total()")
    assert "def " not in sent[0]


def test_earlier_messages_do_not_go_with_the_code(console):
    session, sent, answers = console
    session.ask("guarde a palavra jabuticaba")
    answers.append("sim")
    session.ask("explique total()")
    assert "jabuticaba" not in sent[1] and "def total" in sent[1]


@pytest.mark.parametrize("change", ["one shot", "no terminal", "policy", "no repository"])
def test_no_offer_where_it_does_not_apply(console, shop, tmp_path, monkeypatch, change):
    session, sent, _ = console
    if change == "one shot":
        session.one_shot = True
    elif change == "no terminal":
        monkeypatch.setattr(console_ui, "interactive_terminal", lambda: False)
    elif change == "policy":
        set_policy(shop.profile, shop.path, ["."], [], False)
    else:
        (tmp_path / "vazio").mkdir()
        session.repo = tmp_path / "vazio"
    session.ask("explique total()")
    assert "def " not in sent[0]


def test_pending_edits_are_refused_without_turning_the_sources_on(console, shop):
    session, sent, _ = console
    shop.write({"src/loja.py": "def fechar():\n    return 1\n"})
    with pytest.raises(ValueError, match="não são enviadas: src/loja.py"):
        session.ask("revise minhas mudanças")
    assert not sent and not session.use_sources


def test_a_file_with_a_possible_secret_is_never_offered(console, shop):
    session, sent, answers = console
    shop.commit({"src/chave.py": "def abrir():\n    return 'sk-ant-api03-" + "Zx9Kq2Lm" * 6 + "'\n"})
    with pytest.raises(ValueError, match="possível segredo|conter um segredo"):
        session.ask("o que faz abrir()?")
    assert not sent


def test_the_offer_only_reads_the_names_when_the_question_writes_one(shop, monkeypatch):
    def reject(*args, **kwargs):
        pytest.fail("Uma pergunta comum não deve ler o repositório")

    monkeypatch.setattr(source_offer.snapshot, "inventory", reject)
    source = source_offer.GitScope(shop.path, ".", shop.profile)
    assert not source_offer.about_the_code(source, "o que é um monad?")
    assert source_offer.about_the_code(source, "revise o último commit")


def test_a_patch_request_about_the_last_commit_targets_what_changed(console, shop, capsys):
    session, sent, answers = console
    shop.commit({"src/frete.py": "def frete(cep):\n    return 12\n", "tests/test_frete.py": "def test_f():\n    assert True\n"})
    answers.append("não")
    with pytest.raises(Cancelled):
        session.execute("corrija o bug introduzido no último commit")
    shown = capsys.readouterr().out
    assert "src/frete.py" in shown and "src/loja.py" not in shown and not sent
    answers.append("sim")
    session.execute("corrija o bug introduzido no último commit")
    assert "src/frete.py: 2" in sent[0] and "return 12" in sent[0] and "def total" not in sent[0]


@pytest.mark.parametrize("request_text", ["explique total() e não envie nada", "explique src/loja.py sem enviar o código",
                                          "explain total(), do not send anything", "revise src/loja.py apenas localmente",
                                          "explica total() y no envíes nada", "explique total() sans rien envoyer",
                                          "Erkläre total(), sende nichts", "spiega total(), non inviare nulla",
                                          "解释 total()，不要发送", "total() を説明して、送信しないで", "total() 설명해 줘, 보내지 마"])
def test_a_question_that_says_to_send_nothing_is_not_sent(console, request_text):
    session, sent, answers = console
    session.use_sources = True
    answers.append("sim")
    session.execute("explique total()")
    with pytest.raises(ValueError, match="You asked to send nothing"):
        session.execute(request_text)
    assert len(sent) == 1
    answers.append("sim")  # another file needs another confirmation
    session.execute(f"/perguntar {request_text}")
    assert len(sent) == 2


@pytest.mark.parametrize("question", ["por que não envia e-mail em total()?", "o que falta para o modo offline?", "como não enviar duas vezes?"])
def test_ordinary_words_about_sending_are_a_question(console, question):
    session, sent, answers = console
    answers.append("sim")
    session.execute(question)
    assert len(sent) == 1


def test_a_question_outside_the_console_says_that_the_code_did_not_go(console, shop, monkeypatch, capsys):
    from anaconda_harness import cli
    session, sent, _ = console
    monkeypatch.chdir(shop.path)
    monkeypatch.setenv("ANACONDA_LANG", "pt")
    options = ["--ledger-dir", str(shop.profile)]
    assert cli.main(["--prompt", "explique total()", *options]) == 0
    out, err = capsys.readouterr()
    assert "--repo . --scope . --authorized" in err and "--repo" not in out and "def " not in sent[0]
    assert cli.main(["--prompt", "o que é um monad?", *options]) == 0
    assert "--repo" not in capsys.readouterr().err
    assert cli.main(["--prompt", "explique total()", "--repo", ".", "--scope", ".", "--authorized", *options]) == 0
    assert "acrescente" not in capsys.readouterr().err and "def total" in sent[2]


def test_a_checkout_found_by_a_local_search_is_the_one_offered(console, shop, tmp_path, capsys):
    session, sent, answers = console
    (tmp_path / "vazio").mkdir()
    session.repo, session.local_checkout = tmp_path / "vazio", shop.path
    answers.append("")
    with pytest.raises(Cancelled):
        session.ask("explique total()")
    assert str(shop.path) in capsys.readouterr().out and session.repo == tmp_path / "vazio" and not sent
    session.sources_declined = False
    answers.append("sim")
    session.ask("explique total()")
    assert session.repo == shop.path and session.local_checkout is None and "def total" in sent[0]
    session.ask("e agora?")
    assert "def total" in sent[1]


@pytest.fixture
def neighbour(discovery_root, shop):
    projects = discovery_root / "Projects"
    projects.mkdir()
    repo = Repo(projects / "estoque")
    repo.commit({"src/estoque.py": "def total(itens):\n    return len(itens)\n"}, "Estoque")
    assert source_offer.repository_discovery.discover_repositories(shop.path, "estoque") == (repo.path,)
    return repo.path


@pytest.mark.parametrize("question", ["explique total() no repositório estoque", "explain total() in the estoque repository",
                                      "revise o último commit do repo estoque", "explique total() no projeto Estoque"])
def test_the_repository_that_the_question_names_is_the_one_offered(console, neighbour, capsys, question):
    session, sent, answers = console
    answers.append("sim")
    session.execute(question)
    assert "return len(itens)" in sent[0] and "return sum(itens)" not in sent[0]
    assert session.repo == neighbour and session.use_sources
    out = capsys.readouterr().out
    assert "the code in the repository estoque" in out and str(neighbour) in out


def test_with_sources_on_another_repository_is_not_answered_with_this_code(console, neighbour):
    session, sent, answers = console
    answers.append("sim")
    session.execute("explique total()")
    with pytest.raises(ValueError, match="names another repository.*estoque.*Use /repo PATH"):
        session.execute("explique total() no repositório estoque")
    assert len(sent) == 1 and not answers
    session.execute("/perguntar explique total() no repositório estoque")
    session.execute("explique total() no repositório repo")
    session.execute("explique total() no projeto que mantenho")
    assert len(sent) == 4


def test_two_copies_with_the_same_name_ask_for_the_path(console, neighbour, monkeypatch):
    session, sent, _ = console
    monkeypatch.setattr(source_offer.repository_discovery, "discover_repositories", lambda start, name: (neighbour, neighbour / "outro"))
    with pytest.raises(ValueError, match="names another repository"):
        session.execute("explique total() no repositório estoque")
    session.execute("/perguntar explique total() no repositório estoque")
    assert len(sent) == 1 and "def " not in sent[0]


def test_an_unknown_repository_name_does_not_change_the_question(console):
    session, sent, answers = console
    answers.append("sim")
    session.execute("explique total() no repositório inexistente")
    assert "return sum(itens)" in sent[0]


def test_a_request_for_another_repository_names_its_path(console, neighbour):
    session, sent, answers = console
    answers.append("sim")
    session.execute("explique total()")
    with pytest.raises(ValueError, match="names a different repository. Use /repo .*estoque to switch"):
        session.execute("abra src/estoque.py no repositório estoque")
    assert len(sent) == 1


@pytest.mark.parametrize("request_text", ["abra src/loja.py", "abre o arquivo loja.py", "open the file loja.py, please",
                                          "quero ver src/loja.py", "pode abrir loja.py?", "abra src/loja.py na linha 5"])
def test_opening_a_file_reads_it_here(console, capsys, request_text):
    session, sent, _ = console
    session.execute(request_text)
    out = capsys.readouterr().out
    assert not sent and "return sum(itens)" in out and "Nothing was sent." in out


@pytest.mark.parametrize("question", ["veja src/loja.py e explique total()", "abra loja.py: o que faz total()?", "veja o bug em loja.py"])
def test_opening_a_file_with_a_question_still_asks_the_model(console, question):
    session, sent, answers = console
    answers.append("sim")
    session.execute(question)
    assert len(sent) == 1
