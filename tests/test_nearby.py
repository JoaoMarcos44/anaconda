"""A file name without its folder, a typo or a function name leads to the file, or to a message that names it."""
import pytest

from anaconda_harness import display, nearby, path_completion, terminal
from anaconda_harness.experiment_data import fixture_repository

FILES = {
    "src/loja/pedido.py": "class Pedido:\n    def total(self):\n        return 1\n\n    def salvar(self):\n        return 2\n\n\ndef novo():\n    return Pedido()\n",
    "src/loja/cliente.py": "class Cliente:\n    def salvar(self):\n        return 3\n",
    "web/form.js": "export function enviar(x) {\n  return x + 1;\n}\n\nexport function limpar() {\n  return 0;\n}\n",
    "web/tela.js": "export function limpar() {\n  return 1;\n}\n", "api/tela.js": "export const a = 1;\n",
    "src/enorme.js": "// linha\n" * 9000 + "export function longe() {\n  return 7;\n}\n",
    "segredo/chave.py": "def oculta():\n    return 1\n",
}
PATHS = tuple(FILES)


@pytest.fixture
def session(tmp_path, monkeypatch):
    monkeypatch.setenv("ANACONDA_LANG", "source")
    repo = tmp_path / "repo"
    fixture_repository(repo, FILES, "nomes")
    return terminal.Session(repo=repo, data_dir=tmp_path / "perfil")


@pytest.mark.parametrize("typed, expected", [
    ("form.js", ["web/form.js"]), ("FORM.JS", ["web/form.js"]), ("web\\form.js", []), ("fom.js", ["web/form.js"]), ("form.ts", ["web/form.js"]), ("form", ["web/form.js"]),
    ("tela.js", ["api/tela.js", "web/tela.js"]), ("telas.js", ["api/tela.js", "web/tela.js"]), ("loja/pedido.py", ["src/loja/pedido.py"]), ("pedidos.py", ["src/loja/pedido.py"]),
    ("clinte.py", ["src/loja/cliente.py"]), ("abc.js", []), ("a", []), ("", []), ("/", []), ("\0", []),
])
def test_only_a_close_name_is_suggested(typed, expected):
    assert [path for path in nearby._similar(PATHS, typed) if path != typed.replace("\\", "/")] == expected


@pytest.mark.parametrize("typed, title, first", [
    ("form.js", "web/form.js", "export function enviar"), ("loja/pedido.py", "src/loja/pedido.py", "class Pedido"), ("loja\\pedido.py:5", "src/loja/pedido.py", "def salvar"),
    ("form.js:5-7", "web/form.js", "export function limpar"), ("enviar", "web/form.js", "export function enviar"), ("web/tela.js:limpar", "web/tela.js", "export function limpar"),
    ("Pedido", "src/loja/pedido.py", "class Pedido"), ("Pedido.salvar", "src/loja/pedido.py", "def salvar"), ("Cliente::salvar", "src/loja/cliente.py", "def salvar"),
    ("src/loja/pedido.py:salvar", "src/loja/pedido.py", "def salvar"), ("total", "src/loja/pedido.py", "def total"), ("longe", "src/enorme.js", "export function longe"),
])
def test_read_opens_the_file_that_the_name_leads_to(session, capsys, typed, title, first):
    session.execute(f"/ler {typed}")
    out = capsys.readouterr().out
    assert title in out.split("\n")[1] and first in out.split("\n")[2], out


@pytest.mark.parametrize("command, message", [
    ("/ler fom.js", "Arquivo indisponível no escopo permitido. Você quis dizer web/form.js?"), ("/ler outra/form.js", "Arquivo indisponível no escopo permitido. Você quis dizer web/form.js?"),
    ("/ler tela.js", "Arquivo indisponível no escopo permitido. Você quis dizer api/tela.js, web/tela.js?"), ("/ler form", "Arquivo indisponível no escopo permitido. Você quis dizer web/form.js?"),
    ("/ler limpar", "“limpar” tem 2 definições: web/form.js:5, web/tela.js:1. Escolha uma com CAMINHO:LINHA."), ("/ler salvar", "“salvar” tem 2 definições: src/loja/cliente.py:2, src/loja/pedido.py:5. Escolha uma com CAMINHO:LINHA."),
    ("/ler nadinha", "Nenhum arquivo permitido e nenhuma função com o nome “nadinha” no escopo. Procure com /buscar nadinha."), ("/ler nada/x.js", "Arquivo indisponível no escopo permitido."),
    ("/ler fom.js:enviar", "Path fom.js was not found in the latest commit. Did you mean web/form.js?"), ("/ler web/form.js:nada", "Nenhuma função com o nome “nada” em web/form.js. Procure com /buscar nada."),
    ("/escopo form.js", "Path form.js was not found in the latest commit. Did you mean web/form.js?"), ("/escopo zzzz", "Path zzzz was not found in the latest commit. Use /index to list files."),
    ("/analisar pedidos.py", "Path pedidos.py was not found in the latest commit. Did you mean src/loja/pedido.py?"), ("/fatiar fom.js:2", "Path fom.js was not found in the latest commit. Did you mean web/form.js?"),
    ("/fatiar limpar", "“limpar” tem 2 definições: web/form.js:5, web/tela.js:1. Escolha uma com CAMINHO:LINHA."), ("/fatiar web/form.js:nada", "Nenhuma função com o nome “nada” em web/form.js. Procure com /buscar nada."), ("/fatiar nada", "Use /fatiar LINHA, /fatiar CAMINHO:LINHA ou /fatiar off em um arquivo de código-fonte."),
    ("/fatiar src/loja/pedido.py:novo", "Em Python, /fatiar parte de uma linha de dentro da função, que começa em src/loja/pedido.py:9. Para ver a função inteira, use /ler src/loja/pedido.py:9."),
])
def test_a_wrong_name_gets_a_message_that_helps(session, command, message):
    with pytest.raises(ValueError) as error:
        session.execute(command)
    assert str(error.value) == message and session.scope == "."


def test_slice_accepts_the_name_of_a_function(session, capsys):
    session.execute("/fatiar web/form.js:limpar")
    assert (session.scope, session.slice_line) == ("web/form.js", 5) and "export function limpar" in capsys.readouterr().out
    session.execute("/fatiar enviar")
    assert (session.scope, session.slice_line) == ("web/form.js", 1)


def test_what_the_policy_leaves_out_is_never_named(session, monkeypatch):
    from types import SimpleNamespace
    allowed = SimpleNamespace(includes=lambda path: not path.startswith("segredo"))
    monkeypatch.setattr(nearby, "policy_for", lambda *_: allowed)
    monkeypatch.setattr("anaconda_harness.policy.policy_for", lambda *_: allowed)
    assert not any("segredo" in path for path in path_completion.load(session))
    for command in ("/ler chave.py", "/ler oculta", "/ler chavee.py", "/escopo chave.py", "/fatiar oculta"):
        with pytest.raises(ValueError) as error:
            session.execute(command)
        assert "segredo" not in str(error.value)


def test_a_refused_file_keeps_its_own_reason():
    error = ValueError("Arquivo indisponível no escopo permitido.")
    assert nearby.absent(error)
    error.read_refusal = "size"
    assert not nearby.absent(error) and not nearby.absent(ValueError("Git command timed out"))


def test_tab_offers_the_large_files_too(session):
    assert "src/enorme.js" in path_completion.load(session)
    session.execute("/indexar")
    assert "src/enorme.js" not in session.paths and "src/enorme.js" in path_completion.load(session)  # the index is what a review reads


def test_a_filter_of_the_index_limits_tab(session, capsys):
    whole = path_completion.load(session)
    session.execute("/indexar --linguagem=Python")
    assert set(path_completion.kept(session)) == {"src/loja/pedido.py", "src/loja/cliente.py"} and session.indexed_directory == "."
    capsys.readouterr()
    session.execute("/ler form.js")  # the filter is only for Tab
    assert "web/form.js" in capsys.readouterr().out and len(path_completion.kept(session)) == 2
    session.execute("/indexar --linguagem=JavaScript --lote=1")
    assert set(path_completion.kept(session)) == {"web/form.js", "web/tela.js", "api/tela.js"}
    for command in ("/indexar --linguagem=Rust", "/indexar"):  # nothing to offer or no filter: the whole list
        session.execute(command)
        assert (path_completion.kept(session) or path_completion.load(session)) == whole
    session.execute("/indexar --linguagem=Python")
    session.execute("/escopo web")
    assert not path_completion.kept(session) and set(path_completion.load(session)) == {"web/form.js", "web/tela.js"}


def test_a_filter_of_the_index_ends_with_a_new_commit(session, monkeypatch):
    import subprocess

    from anaconda_harness import git_cache
    monkeypatch.setattr(git_cache, "_SETTLED_NS", 0)
    session.execute("/indexar --linguagem=Python")
    assert len(path_completion.kept(session)) == 2 and len(path_completion.load(session)) > 2 and len(path_completion.kept(session)) == 2
    subprocess.run(["git", "-C", str(session.repo), "-c", "user.name=a", "-c", "user.email=a@example.com", "commit", "-qm", "novo", "--allow-empty"], check=True)
    assert path_completion.kept(session) == () and "web/form.js" in path_completion.load(session)


def test_the_map_of_a_smaller_scope_says_so(session, capsys):
    warning = "O mapa cobre só o escopo web. As ligações com o resto do projeto não aparecem. Use /escopo . para incluí-las."
    session.execute("/arquitetura web/form.js")
    assert warning not in capsys.readouterr().out
    session.execute("/escopo web")
    capsys.readouterr()
    for command in ("/arquitetura", "/arquitetura web/form.js", "/arquitetura web"):
        session.execute(command)
        assert warning in capsys.readouterr().out, command


def test_a_patch_target_says_what_is_wrong(session):
    for target, message in (("src/enorme.js", "src/enorme.js passa de 48 KiB, o limite de um arquivo no patch."), ("web/fom.js", "Você quis dizer web/form.js?"), ("nada/x.js", "fora do escopo autorizado.")):
        with pytest.raises(ValueError) as error:
            session.execute(f"/implementar --previa --alvo={target} mude o retorno")
        assert message in str(error.value)


def test_the_messages_exist_in_both_languages(session, monkeypatch):
    from anaconda_harness.i18n import tr
    for command, portuguese, english in (("/ler fom.js", "Você quis dizer web/form.js?", "Did you mean web/form.js?"), ("/escopo form.js", "O caminho form.js não existe", "Path form.js was not found"), ("/ler limpar", "tem 2 definições", "has 2 definitions")):
        with pytest.raises(ValueError) as error:
            session.execute(command)
        for language, expected in (("pt", portuguese), ("en", english)):
            monkeypatch.setenv("ANACONDA_LANG", language)
            assert expected in tr(display.public_error(error.value, console=True) if hasattr(display, "public_error") else str(error.value))
        monkeypatch.setenv("ANACONDA_LANG", "source")


def test_tab_sees_the_files_of_a_new_commit(session, monkeypatch):
    import subprocess

    from anaconda_harness import git_cache
    monkeypatch.setattr(git_cache, "_SETTLED_NS", 0)
    assert path_completion.kept(session) == () and "web/novo.js" not in path_completion.load(session)
    assert path_completion.kept(session) == path_completion.load(session)
    (session.repo / "web/novo.js").write_text("export const n = 1;\n")
    for command in (["add", "."], ["-c", "user.name=a", "-c", "user.email=a@example.com", "commit", "-qm", "novo"]):
        subprocess.run(["git", "-C", str(session.repo), *command], check=True)
    assert path_completion.kept(session) == () and "web/novo.js" in path_completion.load(session)
    monkeypatch.setattr(git_cache, "head_state", lambda *_, **__: None)  # dates that prove nothing change nothing
    assert "web/novo.js" in path_completion.kept(session)


@pytest.mark.parametrize("answers, sent, prompts", [(["sim"], True, 1), (["yes"], True, 1), (["enviar"], True, 1), (["s", "sim"], True, 2), (["Y ", "yes"], True, 2), (["s", ""], False, 2), (["s", "s"], False, 2),
                                                    ([""], False, 1), (["não"], False, 1), (["n"], False, 1), (["simm"], False, 1)])
def test_a_letter_asks_for_the_whole_word_once(monkeypatch, answers, sent, prompts):
    from types import SimpleNamespace

    from anaconda_harness import console_ui
    asked = []
    console = SimpleNamespace(confirm=lambda prompt: asked.append(prompt) or answers[len(asked) - 1])
    with console_ui.active(console):
        assert terminal._confirm_send() == sent and len(asked) == prompts
    monkeypatch.setattr("builtins.input", lambda prompt: asked.append(prompt) or "s")
    asked.clear()
    assert not terminal._confirm_send() and len(asked) == 1  # a script answers once


def test_the_map_is_in_the_language_of_the_person(session, monkeypatch, capsys):
    monkeypatch.setenv("ANACONDA_LANG", "en")
    session.execute("/architecture web/form.js")
    out = capsys.readouterr().out
    assert "none" in out and "nenhum" not in out


@pytest.mark.parametrize("typed, expected", [
    ("/ler web/form.js:", ["enviar", "limpar"]), ("/ler web/form.js:li", ["limpar"]), ("/ler web\\form.js:EN", ["enviar"]), ("/ler src/loja/pedido.py:", ["Pedido", "Pedido.total", "Pedido.salvar", "novo"]),
    ("/ler src/loja/pedido.py:sal", ["Pedido.salvar"]), ("/ler src/loja/pedido.py:Pedido.", ["Pedido.total", "Pedido.salvar"]), ('/ler "src/loja/pedido.py":no', ["novo"]), ("/fatiar web/form.js:li", ["limpar"]),
    ("/fatiar src/loja/pedido.py:no", []), ("/ler web/nada.js:", []), ("/ler web/form.js:3", []), ("/ler src/enorme.js:", ["longe"]), ("/escopo web/form.js:", []),
])
def test_tab_completes_the_functions_of_a_file(session, typed, expected):
    from functools import partial

    from prompt_toolkit.completion import CompleteEvent
    from prompt_toolkit.document import Document

    from anaconda_harness import console_ui
    completer = console_ui._ConsoleCompleter(terminal.completion_commands())
    completer.load_paths, completer.load_names = lambda: path_completion.load(session), partial(path_completion.function_names, session)
    found = [(item.text, item.start_position) for item in completer.get_completions(Document(typed), CompleteEvent(completion_requested=True))]
    assert [text for text, _ in found if ":" not in text] == expected
    for text, start in found:
        if expected and ":" not in text:
            assert (typed[:len(typed) + start] + text).endswith(f":{text}")


def test_a_quoted_path_takes_a_function(session, capsys):
    session.execute('/ler "src/loja/pedido.py":novo')
    assert "def novo" in capsys.readouterr().out


def test_slice_says_how_to_use_a_range(session):
    with pytest.raises(ValueError, match=r"/ler web/form.js:2-6\. Para perguntar sobre ele, escreva: explique web/form.js:2-6"):
        session.execute("/fatiar web/form.js:2-6")


@pytest.mark.parametrize("path, source", [("Loja.java", "class Loja {\n    Loja(int x) { }\n    Loja() { }\n}\n"), ("loja.cpp", "class Loja {\npublic:\n    Loja() { x = 1; }\n    int x;\n};\n"), ("loja.dart", "mixin Loja {}\n")])
def test_the_name_of_a_class_opens_the_class_and_not_its_constructors(tmp_path, monkeypatch, capsys, path, source):
    from anaconda_harness import terminal
    fixture_repository(tmp_path / "repo", {path: source}, "Base")
    terminal.Session(repo=tmp_path / "repo", data_dir=tmp_path / "p").execute("/ler Loja")
    assert source.split("\n")[0] in capsys.readouterr().out
