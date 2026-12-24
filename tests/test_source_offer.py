"""The console offers the code when a question is about it, and only sends it after the confirmation."""
import pytest

from anaconda_harness import codex, console_ui, source_offer, terminal
from anaconda_harness.display import Cancelled
from anaconda_harness.policy import set_policy
from tests.test_recent_changes import Repo

SHOP = {"src/loja.py": "def fechar(itens):\n    return total(itens)\n\n\ndef total(itens):\n    return sum(itens)\n",
        "src/frete.py": "def frete(cep):\n    return 10\n"}
ABOUT_THE_CODE = ["explica total()", "erkläre total()", "que fait total() ?", "total() を説明して", "总结 total()", "revisa el último commit",
                  "explique total()", "o que faz `frete`?", "quem chama total?", "revise src/loja.py", "revise o último commit",
                  "explique este projeto", "review my code", "tem erro em loja.py?", "quais testes cobrem fechar()?"]
OTHER = ["oi, tudo bem?", "o que é um monad?", "explique print()", "o que faz `json.loads`?", "compare REST e gRPC",
         "revise nada.py", "como faço um commit?", "qual a capital da França?"]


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
