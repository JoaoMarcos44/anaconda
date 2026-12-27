"""Questions about a commit, the last ones, the branch or edits without a commit."""
import os
import re
import subprocess

import pytest

from anaconda_harness import providers
from anaconda_harness import changes_context, envelope, snapshot
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.policy import set_policy
from anaconda_harness.question_changes import Changes, asked_changes

SECRET = 'AWS_KEY = "AKIA' + 'Z7Q4M2X9K1B6C3D8"'
PRECO = "def total(itens):\n    return sum(i.valor for i in itens)\n\n\ndef desconto(v, p):\n    return v - v * p\n"


def git(repo, *args, check=True, **options):
    env = {**snapshot._environment(), "GIT_AUTHOR_NAME": "F", "GIT_AUTHOR_EMAIL": "f@example.invalid",
           "GIT_COMMITTER_NAME": "F", "GIT_COMMITTER_EMAIL": "f@example.invalid", "GIT_ALLOW_PROTOCOL": "file"}
    return subprocess.run([snapshot._git_executable(), "-C", str(repo), *args], env=env, check=check, capture_output=True,
                          timeout=60, **options).stdout.decode("utf-8", "replace").strip()


class Repo:
    def __init__(self, path, *init):
        self.path, self.profile = path, path.parent / "perfil"
        path.mkdir()
        git(path, "init", "-q", "-b", "main", *init)
        git(path, "config", "core.autocrlf", "false")

    def write(self, files):
        for name, text in files.items():
            place = self.path / name
            place.parent.mkdir(parents=True, exist_ok=True)
            place.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))

    def commit(self, files=None, message="Mudança", remove=()):
        self.write(files or {})
        for name in remove:
            (self.path / name).unlink()
        git(self.path, "add", "-A")
        git(self.path, "commit", "-q", "--allow-empty", "-m", message)
        return git(self.path, "rev-parse", "HEAD")

    def prompt(self, question, scope=".", **settings):
        return Conversation()._prepare(question, ChatSettings(**settings), GitScope(self.path, scope, self.profile))[2]

    def sources(self, question, scope=".", **settings):
        return self.prompt(question, scope, **settings).sources


@pytest.fixture
def repo(tmp_path):
    made = Repo(tmp_path / "repo")
    made.commit({"src/preco.py": PRECO, "src/loja.py": "from .preco import total\n\n\ndef fechar(itens):\n    return total(itens)\n",
                 "tests/test_preco.py": "from src.preco import total\n\n\ndef test_total():\n    assert total([]) == 0\n"},
                "Primeira versão")
    made.commit({"src/preco.py": PRECO.replace("v * p", "v * p / 100"), "src/frete.py": "def frete(cep):\n    return 10\n"},
                "Desconto em porcentagem")
    return made


ASKED = [
    ("revise o último commit", ("last", "1")), ("o que mudou no último commit?", ("last", "1")),
    ("tem algum bug nas mudanças do último commit?", ("last", "1")), ("review the last commit", ("last", "1")),
    ("what changed in the latest commit?", ("last", "1")), ("revisa el último commit", ("last", "1")),
    ("explique le dernier commit", ("last", "1")), ("erkläre den letzten Commit", ("last", "1")),
    ("revise este commit", ("last", "1")), ("como o último commit afeta o frete?", ("last", "1")),
    ("último commit", ("last", "1")), ("revise as últimas alterações", ("last", "1")),
    ("revise os últimos 3 commits", ("last", "3")), ("review the last three commits", ("last", "3")),
    ("revise o commit HEAD~1", ("commit", "HEAD~1")), ("explique o commit 1b228dcf", ("commit", "1b228dcf")),
    ("revise minha branch", ("since", "")), ("review my pull request", ("since", "")),
    ("o que mudou em relação à main?", ("since", "main")), ("compare com a main", ("since", "main")),
    ("o que mudou desde v1.2?", ("since", "v1.2")), ("what changed since HEAD~3?", ("since", "HEAD~3")),
    ("o que mudou hoje?", ("days", "0")), ("what changed since yesterday?", ("days", "1")), ("o que mudou nesta semana?", ("days", "week")),
    ("revise as mudanças da semana passada", ("days", "7")), ("quais arquivos mudaram nos últimos três dias?", ("days", "3")),
    ("revise minhas mudanças", ("pending", "")), ("o que eu mudei?", ("pending", "")),
    ("por que minhas mudanças quebram o teste?", ("pending", "")), ("git diff", ("pending", "")),
    ("review my uncommitted changes", ("pending", "explicit")), ("revise as alterações sem commit", ("pending", "explicit")),
]
NOT_ASKED = [
    "onde o último commit é lido?", "como o último commit é obtido em ledger.py?", "qual função lê o último commit?",
    "o que faz a função que lê o último commit?", "explique total()", "o que faz commit()?", "como faço um commit?",
    "where is the last commit read?", "o que é um commit atômico?", "revise a função merge_branch", "o que faz main()?",
    "revise contra SQL injection", "o que acontece com mudanças não salvas?", "revise src/loja.py", "quem chama commit?",
    "o que devo fazer hoje?", "hoje está frio", "por que o commit falha em ledger.py?", "por que aparece o erro 'uncommitted changes'?", "how do we detect uncommitted changes?",
    "explique o módulo de branch",
]


@pytest.mark.parametrize("question, expected", ASKED, ids=[q for q, _ in ASKED])
def test_a_question_about_changes_is_recognized(question, expected):
    assert asked_changes(question) == Changes(*expected)


@pytest.mark.parametrize("question", NOT_ASKED)
def test_a_question_about_code_that_handles_commits_is_not(question):
    assert asked_changes(question) is None


def test_the_last_commit_sends_only_what_changed_with_the_removed_lines(repo):
    sources = repo.sources("revise o último commit")
    assert sources.paths == ("src/frete.py", "src/preco.py")
    assert "-|    return v - v * p\n+6|    return v - v * p / 100" in sources.text
    assert "+1|def frete(cep):" in sources.text and "fechar" not in sources.text and "sum(" not in sources.text
    assert dict(sources.lines_by_path) == {"src/frete.py": (1, 2), "src/preco.py": (3, 4, 5, 6)}
    assert sources.notes[0].startswith("só as mudanças do commit ") and sources.notes[1] == "mensagem do commit: Desconto em porcentagem"


def test_the_first_commit_shows_every_file_as_new(repo):
    sources = repo.sources("revise o commit HEAD~1")
    assert len(sources.paths) == 3 and "\n-|" not in sources.text
    assert any("primeiro commit" in note for note in sources.notes) and any("não é o atual" in note for note in sources.notes)


def test_several_commits_are_one_difference(repo):
    repo.commit({"src/preco.py": PRECO.replace("v * p", "v * p / 100.0")}, "Divisão real")
    sources = repo.sources("revise os últimos 2 commits")
    assert "-|    return v - v * p\n+6|    return v - v * p / 100.0" in sources.text and "p / 100\n" not in sources.text
    assert "mensagens dos commits: Divisão real; Desconto em porcentagem" in sources.notes
    assert len(repo.sources("revise os últimos 50 commits").paths) == 4  # More than there are: the whole history.


def test_a_branch_is_compared_with_where_it_left_main(repo):
    git(repo.path, "checkout", "-q", "-b", "frete-novo")
    repo.commit({"src/frete.py": "def frete(cep):\n    return 12\n"}, "Frete 12")
    git(repo.path, "checkout", "-q", "main")
    repo.commit({"src/loja.py": "def fechar(itens):\n    return 0\n"}, "Só na main")
    git(repo.path, "checkout", "-q", "frete-novo")
    for question in ("revise minha branch", "o que mudou em relação à main?", "revise minhas mudanças"):
        sources = repo.sources(question)
        assert sources.paths == ("src/frete.py",) and "-|    return 10\n+2|    return 12" in sources.text, question
        assert "desde main" in sources.notes[0]


def test_on_the_main_branch_itself_the_answer_says_what_to_ask(repo):
    with pytest.raises(ValueError, match="não tem nada além de `main`.*revise o último commit"):
        repo.sources("revise minha branch")


def test_a_merge_is_compared_with_its_first_parent(repo):
    git(repo.path, "checkout", "-q", "-b", "outra")
    repo.commit({"src/frete.py": "def frete(cep):\n    return 12\n"}, "Frete 12")
    git(repo.path, "checkout", "-q", "main")
    repo.commit({"src/loja.py": "def fechar(itens):\n    return 0\n"}, "Loja")
    git(repo.path, "merge", "-q", "--no-ff", "-m", "Mescla outra", "outra")
    sources = repo.sources("revise o último commit")
    assert sources.paths == ("src/frete.py",) and any("mesclagem" in note for note in sources.notes)


def test_edits_without_a_commit_are_refused_with_the_next_step(repo):
    repo.write({"src/loja.py": "def fechar(itens):\n    return 'NAO_ENVIAR'\n"})
    for question in ("revise minhas mudanças", "revise as alterações sem commit"):
        with pytest.raises(ValueError, match="não são enviadas: src/loja.py.*Faça o commit e pergunte: revise o último commit"):
            repo.sources(question)
    assert "NAO_ENVIAR" not in repo.prompt("revise minhas mudanças em src/loja.py").text


def test_without_pending_edits_my_changes_are_the_last_commit(repo):
    assert repo.sources("revise minhas mudanças").paths == ("src/frete.py", "src/preco.py")
    with pytest.raises(ValueError, match="Nenhum arquivo do escopo tem alterações sem commit"):
        repo.sources("revise as alterações sem commit")


def test_a_cited_file_or_name_narrows_the_changes(repo):
    assert repo.sources("o que mudou em src/frete.py no último commit?").paths == ("src/frete.py",)
    assert repo.sources("o que mudou em desconto() no último commit?").paths == ("src/preco.py",)
    with pytest.raises(ValueError, match="não mudou. Mudaram: src/frete.py, src/preco.py"):
        repo.sources("o que mudou em src/loja.py no último commit?")
    sources = repo.sources("o que mudou em `fechar` no último commit?")
    assert len(sources.paths) == 2 and "nenhuma linha mudada usa o nome: fechar" in sources.notes


def test_the_scope_limits_the_changes(repo):
    repo.commit({"src/preco.py": PRECO, "tests/test_preco.py": "def test_total():\n    assert True\n"}, "Volta")
    assert repo.sources("revise o último commit", "tests").paths == ("tests/test_preco.py",)
    assert repo.sources("revise o último commit", "src/preco.py").paths == ("src/preco.py",)
    with pytest.raises(ValueError, match="Nada mudou no escopo"):
        repo.sources("revise o último commit", "src/loja.py")


@pytest.mark.parametrize("before, after", [(SECRET, "CHAVE = ler()"), ("CHAVE = ler()", SECRET)], ids=["removed", "added"])
def test_a_possible_secret_in_either_version_keeps_the_file_out(repo, before, after):
    repo.commit({"src/chave.py": before + "\nPUBLICO = 1\n"})
    repo.commit({"src/chave.py": after + "\nPUBLICO = 1\n", "src/frete.py": "def frete(cep):\n    return 11\n"})
    sources = repo.sources("revise o último commit")
    assert sources.paths == ("src/frete.py",) and "AKIA" not in sources.text and "PUBLICO" not in sources.text
    assert "arquivos fora das fontes por possível segredo: src/chave.py" in sources.notes
    with pytest.raises(ValueError, match="bloqueado pela verificação de privacidade: src/chave.py"):
        repo.sources("o que mudou em src/chave.py no último commit?")


def test_a_secret_in_the_commit_message_is_not_sent(repo):
    repo.commit({"src/frete.py": "def frete(cep):\n    return 11\n"}, "Troca " + SECRET)
    sources = repo.sources("revise o último commit")
    assert "AKIA" not in sources.text and not any(note.startswith("mensagem") for note in sources.notes)


def test_a_secret_cut_by_the_message_limit_is_not_sent(repo):
    repo.commit({"src/frete.py": "def frete(cep):\n    return 11\n"}, "a" * 140 + " " + SECRET)
    assert "AKIA" not in repo.sources("revise o último commit").text


def test_the_policy_covers_changed_deleted_and_moved_files(repo):
    repo.commit({"interno/regra.py": "REGRA_INTERNA = 1\n" * 9, "interno/velho.py": "VELHO_INTERNO = 1\n"})
    (repo.path / "interno/regra.py").rename(repo.path / "src/regra.py")
    repo.commit({"interno/outro.py": "OUTRO_INTERNO = 1\n", "src/regra.py": "REGRA_INTERNA = 1\n" * 8 + "ABERTA = 2\n"},
                remove=["interno/velho.py"])
    set_policy(repo.profile, repo.path, ["."], ["interno"], True)
    sources = repo.sources("revise o último commit")
    assert sources.paths == ("src/regra.py",) and "\n-|" not in sources.text and "+9|ABERTA = 2" in sources.text
    assert "interno/" not in sources.text and "VELHO" not in sources.text and "OUTRO" not in sources.text
    assert not any("fora da análise" in note for note in sources.notes)
    repo.commit({"interno/outro.py": "OUTRO_INTERNO = 2\n"})
    with pytest.raises(ValueError, match="Nada mudou no escopo"):
        repo.sources("revise o último commit")
    repo.commit({"interno/outro.py": "OUTRO_INTERNO = 3\n", "LEIAME.md": "x", "docs/x.md": "y"})
    for question, count in (("revise o último commit", "2 de 2"), ("o que mudou em LEIAME.md no último commit?", "")):
        with pytest.raises(ValueError, match=f"{count} arquivos|não mudou|fora da análise"):
            repo.sources(question)


def test_a_blocked_policy_sends_nothing(repo):
    set_policy(repo.profile, repo.path, ["."], [], False)
    with pytest.raises(ValueError, match="política"):
        repo.sources("revise o último commit")


def test_deleted_moved_and_ineligible_files_are_only_named(repo):
    (repo.path / "src/loja.py").rename(repo.path / "src/caixa.py")
    repo.commit({"LEIAME.md": "# Texto fora\n", ".oculto.py": "OCULTO = 1\n", "src/token.py": "T = 1\n",
                 "src/dados.py": b"x = '\0'\n", "src/__init__.py": ""}, remove=["src/frete.py"])
    sources = repo.sources("revise o último commit")
    notes = "\n".join(sources.notes)
    assert sources.paths == () and "return 10" not in sources.text and "Texto fora" not in sources.text
    assert "arquivos removidos, só o nome: src/frete.py" in notes
    assert "arquivos movidos sem mudança: src/loja.py -> src/caixa.py" in notes
    assert "arquivos que ficaram vazios, só o nome: src/__init__.py" in notes
    assert "sem texto, só o nome: src/dados.py" in notes and "fora da análise: 3 (LEIAME.md)" in notes
    assert "token" not in notes and "oculto" not in notes


def test_a_moved_and_edited_file_shows_only_the_edit(repo):
    (repo.path / "src/preco.py").rename(repo.path / "src/valores.py")
    repo.commit({"src/valores.py": PRECO.replace("v * p", "v * p / 1000")})
    sources = repo.sources("revise o último commit")
    assert sources.paths == ("src/valores.py",)
    assert "-|    return v - v * p / 100\n+6|    return v - v * p / 1000" in sources.text and "+1|" not in sources.text


def test_only_ineligible_changes_answer_locally(repo):
    repo.commit({"LEIAME.md": "# Oi\n"})
    with pytest.raises(ValueError, match=r"1 de 1 arquivos estão fora da análise \(LEIAME.md\)"):
        repo.sources("revise o último commit")
    repo.commit({"docs/guia.md": "# Oi\n", "src/frete.py": "def frete(cep):\n    return 11\n"})
    with pytest.raises(ValueError, match=r"1 de 1 arquivos estão fora da análise \(docs/guia.md\)"):
        repo.sources("o que mudou em docs/guia.md no último commit?")
    repo.commit()
    with pytest.raises(ValueError, match="Nada mudou no escopo"):
        repo.sources("revise o último commit")


def test_line_endings_and_the_last_line_break(repo):
    repo.commit({"src/a.py": "a = 1\r\nb = 2\r\n", "src/b.py": "a = 1\nb = 2"})
    repo.commit({"src/a.py": "a = 1\nb = 2\n", "src/b.py": "a = 1\nb = 3\n"})
    sources = repo.sources("revise o último commit")
    assert sources.paths == ("src/b.py",) and "1|a = 1\n-|b = 2\n+2|b = 3" in sources.text
    assert "mudança só no fim de linha, sem o conteúdo: src/a.py" in sources.notes


def test_a_large_change_shares_the_budget_and_says_what_is_missing(repo):
    big = "".join(f"def grande_{n}():\n    return {n}\n\n\n" for n in range(1500))
    repo.commit({"src/grande.py": big, "src/pequeno.py": "def pequeno():\n    return 1\n"})
    prompt = repo.prompt("revise o último commit")
    sources = prompt.sources
    assert prompt.size() <= 32_000 and set(sources.paths) == {"src/grande.py", "src/pequeno.py"}
    assert "def grande_0()" in sources.text and "def grande_1499()" not in sources.text and "+2|    return 1" in sources.text
    assert "só o começo das mudanças por falta de espaço (cite o arquivo): src/grande.py" in sources.notes
    small = repo.sources("revise o último commit", budget=9_000)
    assert "src/pequeno.py" in small.paths


def test_hundreds_of_files_stay_within_the_budget(repo):
    repo.commit({f"src/m{n:03}.py": f"def f{n}():\n    return '{'x' * 90}'\n" for n in range(350)})
    prompt = repo.prompt("revise o último commit")
    assert prompt.size() <= 32_000 and len(prompt.sources.paths) > 100
    assert any(note.startswith("mudanças fora das fontes por falta de espaço") for note in prompt.sources.notes)


def test_a_new_line_outside_the_named_change_is_still_marked_as_new(repo):
    repo.commit({"src/preco.py": PRECO.replace("def desconto", "TAXA = 3\n\n\ndef desconto").replace("v * p", "v * p * TAXA")})
    text = repo.sources("o que mudou em desconto() no último commit?").text
    for line in text.split("\n"):
        assert not re.match(r"\d+\|TAXA = 3", line)


def test_programs_configured_in_the_repository_never_run(repo, tmp_path):
    mark = tmp_path / "executado"
    program = tmp_path / "programa.sh"
    program.write_text(f"#!/bin/sh\ntouch '{mark}'\ncat \"$1\"\n")
    program.chmod(0o755)
    repo.commit({".gitattributes": "*.py diff=meu\n", "src/preco.py": PRECO})
    for name in ("diff.external", "diff.meu.command", "diff.meu.textconv", "gpg.program", "core.pager", "core.fsmonitor"):
        git(repo.path, "config", name, str(program))
    for name, value in (("log.showSignature", "true"), ("diff.context", "0"), ("color.ui", "always"), ("diff.noprefix", "true"),
                        ("diff.renames", "false"), ("diff.algorithm", "patience"), ("core.quotePath", "true")):
        git(repo.path, "config", name, value)
    sources = repo.sources("revise os últimos 2 commits")
    assert "src/frete.py" in sources.paths and not mark.exists() and "\x1b" not in sources.text
    if os.name != "nt":
        git(repo.path, "-c", "core.fsmonitor=false", "diff", "HEAD~1", "HEAD")
        assert mark.exists()  # The same settings do run in an ordinary Git command.


def test_names_and_text_cannot_forge_the_envelope(repo):
    name = "src/a (alvo)\n@@ falso.py"
    if os.name == "nt":
        pytest.skip("O Windows não aceita esse nome.")
    repo.commit({name + ".py": "x = 1\n", "src/é ção.py": "y = '\u202e'\n@@ outro (alvo)\n"}, "Assunto\u202e com controle")
    sources = repo.sources("revise o último commit")
    heads = [line for line in sources.text.split("\n") if line.startswith("@@ ")]
    assert len(heads) == 2 and "\u202e" not in sources.text and "+2|@@ outro (alvo)" in sources.text
    assert envelope.header("src/é ção.py", "mudanças") in heads


def test_a_partial_clone_says_how_to_get_the_history(repo, tmp_path):
    git(tmp_path, "clone", "-q", "--depth", "1", repo.path.as_uri(), "raso")
    question = "revise o último commit"
    with pytest.raises(ValueError, match="git fetch --unshallow"):
        Conversation()._prepare(question, ChatSettings(), GitScope(tmp_path / "raso", ".", tmp_path / "p2"))


def test_a_sha256_repository(tmp_path):
    made = Repo(tmp_path / "repo", "--object-format=sha256")
    made.commit({"a.py": "a = 1\n"})
    assert "+1|a = 1" in made.sources("revise o último commit").text
    made.commit({"a.py": "a = 2\n"})
    assert "-|a = 1\n+1|a = 2" in made.sources("revise o último commit").text


@pytest.mark.parametrize("value", ["--output=/tmp/x", "HEAD~9999", "deadbeef", "-1", "main..HEAD"])
def test_a_strange_revision_is_only_a_name(repo, value):
    revision = GitScope(repo.path, ".", repo.profile).revision()
    with pytest.raises(ValueError, match="Não encontrei"):
        changes_context.select(revision, 9_000, Changes("commit", value))
    with pytest.raises(ValueError, match="Não encontrei"):
        changes_context.select(revision, 9_000, Changes("since", value + "/1"))


def test_a_word_after_since_keeps_the_usual_sources(repo):
    assert len(repo.sources("o que mudou desde sempre?").paths) == 4


def commit_at(repo, days, files, message):
    from datetime import datetime, timedelta
    moment = (datetime.now().astimezone() - timedelta(days=days)).isoformat()
    repo.write(files)
    git(repo.path, "add", "-A")
    env = {**snapshot._environment(), "GIT_AUTHOR_NAME": "F", "GIT_AUTHOR_EMAIL": "f@example.invalid", "GIT_COMMITTER_NAME": "F",
           "GIT_COMMITTER_EMAIL": "f@example.invalid", "GIT_AUTHOR_DATE": moment, "GIT_COMMITTER_DATE": moment}
    subprocess.run([snapshot._git_executable(), "-C", str(repo.path), "commit", "-q", "-m", message], env=env, check=True, timeout=60)


def test_the_changes_of_a_day_or_a_week(tmp_path):
    made = Repo(tmp_path / "repo")
    for days, name in ((40, "a"), (5, "b"), (1, "c"), (0, "d")):
        commit_at(made, days, {f"{name}.py": f"{name} = 1\n"}, f"Arquivo {name}")
    for question, paths in (("o que mudou hoje?", ("d.py",)), ("o que mudou desde ontem?", ("c.py", "d.py")),
                            ("o que mudou nos últimos 10 dias?", ("b.py", "c.py", "d.py")),
                            ("o que mudou nos últimos 90 dias?", ("a.py", "b.py", "c.py", "d.py"))):
        sources = made.sources(question)
        assert sources.paths == paths and "só as mudanças desde 20" in sources.notes[0], question
    old = Repo(tmp_path / "velho")
    commit_at(old, 40, {"a.py": "a = 1\n"}, "Antigo")
    with pytest.raises(ValueError, match="Nenhum commit desde 20.*revise o último commit"):
        old.sources("o que mudou nesta semana?")


def test_a_new_file_without_a_commit_is_named_but_ignored_ones_are_not(repo):
    repo.commit({".gitignore": "build/\n"})
    repo.write({"build/gerado.py": "x = 1\n", "src/token.py": "T = 1\n", "notas.md": "x\n"})
    assert repo.sources("revise o commit HEAD~1").paths
    with pytest.raises(ValueError, match="Nenhum arquivo do escopo tem alterações sem commit"):
        repo.sources("revise as alterações sem commit")
    repo.write({"src/novo.py": "NAO_ENVIAR = 1\n"})
    for question in ("revise minhas mudanças", "revise as alterações sem commit"):
        with pytest.raises(ValueError, match="não são enviadas: src/novo.py[.]"):
            repo.sources(question)


SHOP = {"src/preco.py": "def total(itens):\n    return sum(itens)\n\n\ndef antigo(x):\n    return x\n\n\ndef isolado():\n    return 1\n",
        "src/loja.py": "from .preco import antigo, total\n\n\ndef fechar(itens):\n    return total(itens)\n\n\ndef abrir():\n    return antigo(1)\n",
        "src/outro.py": "def total(x):\n    return 0\n\n\ndef usa():\n    return total(3)\n",
        "tests/test_p.py": "from src.preco import total\n\n\ndef test_total():\n    assert total([]) == 0\n"}
CHANGED = "def total(itens, imposto):\n    return sum(itens) + imposto\n\n\ndef isolado():\n    return 2\n\n\ndef nova():\n    return 3\n"


@pytest.fixture
def shop(tmp_path):
    made = Repo(tmp_path / "loja")
    made.commit(SHOP)
    made.commit({"src/preco.py": CHANGED}, "Imposto obrigatório")
    return made


def test_a_question_about_breakage_adds_who_uses_what_changed(shop):
    sources = shop.sources("o último commit quebra algo?")
    assert sources.paths == ("src/preco.py", "src/loja.py", "tests/test_p.py")
    assert "5|    return total(itens)" in sources.text and "9|    return antigo(1)" in sources.text
    assert "return total(3)" not in sources.text  # another function with the same name
    notes = "\n".join(sources.notes)
    assert "nomes removidos e ainda usados fora dos arquivos mudados, lugares nas fontes: antigo 1/1" in notes
    assert "lugares nas fontes que usam o que mudou, fora dos arquivos mudados: total 2/2" in notes
    assert "nenhum uso encontrado fora dos arquivos mudados: isolado" in notes and "nova" not in notes
    assert shop.sources("revise o último commit").paths == ("src/preco.py",)


def test_the_uses_respect_the_policy_the_secrets_and_the_budget(shop):
    shop.commit({"src/chave.py": f"from .preco import total\n{SECRET}\n\n\ndef cobra():\n    return total([])\n",
                 "interno/x.py": "from src.preco import total\n\n\ndef oculto():\n    return total([])\n"})
    shop.commit({"src/preco.py": CHANGED.replace("+ imposto", "* imposto")})
    set_policy(shop.profile, shop.path, ["."], ["interno"], True)
    prompt = shop.prompt("o último commit afeta alguém?")
    assert "AKIA" not in prompt.text and "cobra" not in prompt.text and "oculto" not in prompt.text
    assert "arquivos fora das fontes por possível segredo: src/chave.py" in prompt.sources.notes
    for budget in (3_000, 4_000, 6_000):
        assert shop.prompt("o último commit afeta alguém?", budget=budget).size() <= budget


def test_the_conversation_moves_between_the_changes_and_the_code(repo, monkeypatch):
    sent, asked = [], []
    monkeypatch.setattr(providers.codex, "complete", lambda prompt, *a, **k: (sent.append(prompt) or "Certo.", None))
    chat, scope = Conversation(), GitScope(repo.path, ".", repo.profile)

    def ask(question):
        return chat.ask(question, ChatSettings(), scope, confirm=lambda context: asked.append(context.paths) or True)

    ask("explique total()")
    result = ask("revise o último commit")
    assert "-|    return v - v * p" in sent[-1] and result["selected"] == ["src/frete.py", "src/preco.py"]
    ask("isso quebra alguém?")
    assert "-|    return v - v * p" in sent[-1] and len(asked) == 2  # The same sources, already approved.
    ask("explique fechar()")
    assert "-|" not in sent[-1] and "def fechar(itens)" in sent[-1] and len(asked) == 3


def test_every_real_change_can_be_rebuilt_from_what_is_sent(repo):
    import random
    rng = random.Random(7)
    lines = [f"linha_{n} = {n}" for n in range(120)]
    for step in range(25):
        old = list(lines)
        for _ in range(rng.randrange(1, 9)):
            at = rng.randrange(len(lines))
            lines[at:at + rng.randrange(3)] = [f"nova_{step}_{rng.randrange(99)} = 1"] * rng.randrange(4)
        repo.commit({"src/x.py": "\n".join(old) + "\n"})
        repo.commit({"src/x.py": "\n".join(lines) + "\n"})
        if old == lines:
            continue
        block = repo.sources("revise o último commit").text.partition("@@ src/x.py (mudanças)\n")[2].split("\n")
        added, removed, held, last = set(), {}, [], 0
        for row in block:
            if row.startswith("-|"):
                held.append(row[2:])
            elif match := re.match(r"(\+?)(\d+)\|(.*)", row):
                last = int(match[2])
                assert lines[last - 1] == match[3]
                removed[last], held = held, []
                added |= {last} if match[1] else set()
            elif held:
                removed[last + 1], held = held, []
        removed[last + 1] = [*removed.get(last + 1, []), *held]
        rebuilt = [text for n in range(1, len(lines) + 2)
                   for text in (*removed.get(n, ()), *([lines[n - 1]] if n <= len(lines) and n not in added else ()))]
        assert rebuilt == old


def test_every_note_and_error_has_an_english_version(repo, monkeypatch):
    from anaconda_harness.i18n import tr
    big = "".join(f"def grande_{n}():\n    return {n}\n\n\n" for n in range(1500))
    repo.commit({"a.py": "a = 1\r\n", "b.py": "b = 1\n" * 9, "c.py": "c = 1\n", "chave.py": SECRET + "\n"})
    (repo.path / "b.py").rename(repo.path / "d.py")
    repo.commit({"a.py": "a = 1\n", "LEIAME.md": "x", "src/z.py": b"\0", "src/grande.py": big, "chave.py": "x = 1\n",
                 **{f"src/m{n:03}.py": f"def f{n}():\n    return '{'x' * 90}'\n" for n in range(290)}}, remove=["c.py"])
    questions = ("revise o último commit", "revise os últimos 2 commits", "revise os últimos 90 commits", "revise o commit HEAD~2",
                 "o que mudou desde HEAD~1?", "o que mudou em `grande_7` no último commit?", "o que mudou em `nada_x` no último commit?")
    notes = {note for question in questions for note in repo.sources(question).notes}
    git(repo.path, "checkout", "-q", "-b", "x", "HEAD~1")
    repo.commit({"c.py": "c = 3\n"})
    git(repo.path, "merge", "-q", "-s", "ours", "-m", "Mescla", "main")
    notes |= set(repo.sources("revise minha branch").notes)
    assert len(notes) > 16
    monkeypatch.setenv("ANACONDA_LANG", "en")
    assert not [note for note in notes if tr(note) == note]


def test_the_console_shows_the_lines_beside_each_file_and_names_commands_in_portuguese(repo, monkeypatch, capsys):
    from anaconda_harness import console_ui, terminal, theme
    from anaconda_harness.display import Cancelled
    from anaconda_harness.i18n import tr
    monkeypatch.setenv("ANACONDA_LANG", "pt")
    monkeypatch.setattr(theme, "mode", lambda stream=None: theme.Mode(rich=True, color=False, unicode=True, width=90))
    monkeypatch.setattr(terminal, "client_present", lambda provider: True)
    monkeypatch.setattr(console_ui, "ask", lambda prompt="": "não")
    session = terminal.Session(repo=repo.path, data_dir=repo.profile, use_sources=True)
    with pytest.raises(Cancelled):
        session.execute("revise o último commit")
    shown = capsys.readouterr().out
    assert "src/frete.py (linhas 1–2)" in shown and "src/preco.py (linhas 3–6)" in shown
    assert "Mensagem do commit: Desconto em porcentagem." in shown
    for command, expected in (("/auditar o último commit", "peça “revise o último commit”"),
                              ("/sair agora", "/sair não recebe argumentos. Veja /ajuda sair.")):
        with pytest.raises(ValueError) as refused:
            session.execute(command)
        assert expected in tr(refused.value)


@pytest.mark.parametrize("old_eol,new_eol", [("\r\n", "\n"), ("\n", "\r\n"), ("\r", "\r"), ("\r", "\n"), ("\n", "\r")])
def test_revision_keeps_only_real_edits_at_the_report_line_numbers(repo, old_eol, new_eol):
    path = "src/índice.py"
    old = ["\ufeff# notas\u2028anuais", "cidade = 'Évora'", "unidades = 3", "preço = 7", "total = unidades * preço"]
    new = [old[0], "cidade = 'Évora 🌐'", old[2], "preço = 9", old[4]]
    repo.commit({path: old_eol.join(old) + old_eol})
    head = repo.commit({path: new_eol.join(new) + new_eol})
    result = repo.sources("review the last commit")
    assert result.paths == (path,)
    assert dict(result.lines_by_path) == {path: (1, 2, 3, 4, 5)}
    assert result.text.split(envelope.header(path, "mudanças") + "\n")[1].splitlines() == [
        r"1|\U{FEFF}# notas\U{2028}anuais", "-|cidade = 'Évora'", "+2|cidade = 'Évora 🌐'",
        "3|unidades = 3", "-|preço = 7", "+4|preço = 9", "5|total = unidades * preço"]
    scope = GitScope(repo.path, ".", repo.profile)
    assert changes_context.changed_lines(scope, Changes("last", "1")) == (head[:12], {path: (2, 4)})


def test_line_endings_cannot_hide_the_only_edit_in_a_limited_review(repo):
    path = "src/indices.py"
    before = [f"indice_{n} = {n}" for n in range(700)]
    after = [*before[:-2], "indice_698 = 1000", before[-1]]
    repo.commit({path: "\r\n".join(before) + "\r\n"})
    repo.commit({path: "\n".join(after)})
    prompt = repo.prompt("revise o último commit", budget=4000)
    assert prompt.size() <= 4000
    assert "-|indice_698 = 698\n+699|indice_698 = 1000\n700|indice_699 = 699" in prompt.sources.text
    assert prompt.sources.text.count("\n-|") == prompt.sources.text.count("\n+") == 1
    assert not any("falta de espaço" in note for note in prompt.sources.notes)


def test_revision_reports_only_endings_and_unreadable_files_without_content(repo):
    repo.commit({"a.py": "soma = 3\rtotal = soma\r", "b.py": "b = 1\n", "c.py": b"# caf\xe9\n", "d.py": "# texto\n"})
    repo.commit({"a.py": "soma = 3\r\ntotal = soma", "b.py": "b = 1", "c.py": "# café\n", "d.py": "# texto".encode("utf-16")})
    result = repo.sources("revise o último commit")
    assert result.paths == () and result.lines_by_path == ()
    assert "mudança só no fim de linha, sem o conteúdo: a.py, b.py" in result.notes
    assert "arquivos mudados grandes demais ou sem texto, só o nome: c.py, d.py" in result.notes
    assert not any(word in result.text for word in ("soma", "café", "texto\n", "b = 1", "�"))


def test_mixed_newlines_keep_unchanged_rows_between_an_insertion_and_an_edit(repo):
    path = "src/cesta.py"
    repo.commit({path: "# cesta\rleite = 3\r\novos = 4\ntotal = 7\r"})
    repo.commit({path: "# cesta\r\npão = 2\nleite = 3\rovos = 4\ntotal = 9\n"})
    result = repo.sources("revise o último commit")
    assert result.text.endswith("\n1|# cesta\n+2|pão = 2\n3|leite = 3\n4|ovos = 4\n-|total = 7\n+5|total = 9")
    assert result.lines_by_path == ((path, (1, 2, 3, 4, 5)),)


@pytest.mark.parametrize("before,after", [("'água\u2029doce'", "'água'"), ("'água'", "'água\u2029doce'")])
def test_escaped_characters_on_either_side_of_the_revision_have_a_legend(repo, before, after):
    repo.commit({"src/nome.py": f"tipo = {before}\n"})
    repo.commit({"src/nome.py": f"tipo = {after}\n"})
    result = repo.sources("revise o último commit")
    assert result.text.endswith(f"\n-|tipo = {envelope.escape(before)}\n+1|tipo = {envelope.escape(after)}")
    assert "U+hex" in result.text.split("\n", 1)[0]
