"""A path selected for local reading must identify the same authorized Git blob in both interfaces."""
from pathlib import PureWindowsPath
from unicodedata import normalize

import pytest
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document

from anaconda_harness import cli, console_ui, path_completion, path_spelling, snapshot, terminal
from anaconda_harness.policy import set_policy
from .git_tree_support import fixture_with_git_path


@pytest.fixture(scope="module")
def shop(tmp_path_factory):
    repo = tmp_path_factory.mktemp("path-identity") / "Loja d'água"
    files = {
        " caixa.py": "def total():\n    return 721\n",
        "caixa.py": "def total():\n    return 920\n",
        "'abril.py": "def desconto():\n    return 430\n",
        "abril.py": "def imposto():\n    return 330\n",
        "src/Preço d'água.py": "def total():\n    return 802\n",
        "src2/remessa.py": "def baixar():\n    return 805\n",
        "src2/venda.py": "def total():\n    return 804\n",
        "src/src2/venda.py": "def total():\n    return 806\n",
        "src/senhas.py": "def total():\n    return 808\n",
        "src/isolado.py": "def total():\n    return 810\n",
        "src/meses.py": "def total():\n    return 812\n",
    }
    fixture_with_git_path(repo, files, "Loja", "SRC/meses.py", "def total():\n    return 814\n")
    return repo


@pytest.fixture
def session(shop, tmp_path):
    return terminal.Session(repo=shop, data_dir=tmp_path / "profile")


@pytest.fixture
def reads(monkeypatch):
    paths = []
    original = snapshot._read_blobs

    def record(repo, rows, env, deadline):
        paths.extend(path for path, _, _ in rows)
        yield from original(repo, rows, env, deadline)

    monkeypatch.setattr(snapshot, "_read_blobs", record)
    return paths


def shell(session, verb, reference):
    return cli.main([verb, reference, "--repo", str(session.repo), "--scope", session.scope,
                     "--ledger-dir", str(session.data_dir)])


@pytest.mark.parametrize("verb", ["ler", "read"])
@pytest.mark.parametrize("form", ["relative", "absolute", "windows"])
def test_significant_leading_space_survives_function_and_line_references(session, reads, capsys, verb, form, monkeypatch):
    written = " caixa.py"
    if form == "absolute":
        written = str(session.repo / written)
    elif form == "windows":
        root = PureWindowsPath(r"C:\Equipe\Loja d'água")
        monkeypatch.setattr(path_spelling, "_top", lambda _: root)
        written = str(root / written)
    session.execute(f'/{verb} "{written}":total')
    assert "return 721" in capsys.readouterr().out
    assert shell(session, verb, written + ":2") == 0
    assert "return 721" in capsys.readouterr().out
    assert shell(session, verb, written + ":total") == 0
    assert "return 721" in capsys.readouterr().out
    assert set(reads) == {" caixa.py"}


@pytest.mark.parametrize("verb", ["ler", "read"])
def test_literal_apostrophe_at_the_start_of_a_shell_word(session, reads, capsys, verb):
    for path in ("'abril.py", str(session.repo / "'abril.py")):
        assert shell(session, verb, path + ":2") == 0
        assert "return 430" in capsys.readouterr().out
    session.execute(f'/{verb} "\'abril.py":desconto')
    assert "return 430" in capsys.readouterr().out
    assert set(reads) == {"'abril.py"}


def test_tab_resolves_only_the_exact_or_unambiguous_file(session, reads):
    complete = console_ui._ConsoleCompleter(terminal.completion_commands())
    complete.paths = path_completion.load(session)
    complete.load_names = lambda path: path_completion.function_names(session, path)

    def names(text):
        return [c.text for c in complete.get_completions(Document(text), CompleteEvent(completion_requested=True))]

    assert names('/read "\'abril.py":d') == ["desconto"]
    assert names("/ler src/meses.py:t") == ["total"]
    assert names("/read SrC/meses.py:t") == []
    assert set(reads) == {"'abril.py", "src/meses.py"}


@pytest.mark.parametrize("reference", [
    "src2/venda.py:total", "src2/venda.py:2", r"SRC2\VENDA.PY:2", r"SRC\meses.py:total", r"SrC\meses.py:total",
    "src/senhas.py:total", "src/isolado.py:total", r"D:\Equipe\Loja d'água\src\meses.py:2",
])
def test_a_rejected_read_never_fetches_another_blob(session, reads, capsys, reference):
    session.execute("/scope src")
    set_policy(session.data_dir, session.repo, ["."], ["src/isolado.py"], False)
    capsys.readouterr()
    with pytest.raises(ValueError):
        session.execute(f'/read "{reference}"')
    assert shell(session, "ler", reference) == 1
    output = capsys.readouterr()
    assert not output.out and output.err and session.scope == "src"
    assert reads == []


@pytest.mark.parametrize("form", ["NFC", "NFD"])
def test_decomposed_names_remain_literal_and_denials_cover_both_forms(tmp_path, capsys, reads, form):
    repo = tmp_path / "shop"
    plain, decomposed = "ação/mês.py", normalize("NFD", "ação/mês.py")
    fixture_with_git_path(repo, {plain: "amount = 121\n"}, "Forms", decomposed, "amount = 122\n")
    session = terminal.Session(repo=repo, data_dir=tmp_path / "profile")
    path = normalize(form, plain)
    session.execute(f'/ler "{path}":1')
    assert ("amount = 121" if form == "NFC" else "amount = 122") in capsys.readouterr().out
    assert reads == [path]
    reads.clear()
    set_policy(session.data_dir, repo, ["."], [path], False)
    for spelling in (plain, decomposed):
        assert shell(session, "read", spelling + ":1") == 1
    assert not capsys.readouterr().out and reads == []


def test_windows_separator_and_quoted_apostrophe_with_an_exact_allowed_scope(session, capsys, reads):
    session.execute("/escopo src")
    set_policy(session.data_dir, session.repo, ["src"], [], False)
    session.execute(r'''/ler "src\Preço d'água.py":2''')
    assert "return 802" in capsys.readouterr().out
    assert shell(session, "read", r"src\Preço d'água.py:total") == 0
    assert "return 802" in capsys.readouterr().out
    assert set(reads) == {"src/Preço d'água.py"}


def test_tab_cannot_treat_an_excluded_sibling_as_an_alias(session, reads):
    session.execute("/scope src")
    complete = console_ui._ConsoleCompleter(terminal.completion_commands())
    complete.paths = path_completion.load(session)
    complete.load_names = lambda path: path_completion.function_names(session, path)
    event = CompleteEvent(completion_requested=True)
    for text in ("/ler SRC/meses.py:t", "/read SrC/meses.py:t"):
        assert list(complete.get_completions(Document(text), event)) == []
    assert reads == []


def test_an_unambiguous_windows_spelling_still_works_within_a_selected_directory(session, capsys, reads):
    session.execute("/scope src2")
    set_policy(session.data_dir, session.repo, ["src2"], [], False)
    session.execute(r"/ler SRC2\VENDA.PY:2")
    assert "return 804" in capsys.readouterr().out
    assert shell(session, "read", r"SRC2\VENDA.PY:total") == 0
    assert "return 804" in capsys.readouterr().out
    assert set(reads) == {"src2/venda.py"}


@pytest.mark.parametrize("verb, flag", [("analisar", "--linguagem=Python"), ("analyze", "--language=Python")])
def test_analysis_filter_does_not_change_a_quoted_path(session, reads, capsys, verb, flag):
    session.execute(f'/{verb} {flag} " caixa.py"')
    assert " caixa.py:1" in capsys.readouterr().out
    assert set(reads) == {" caixa.py"}
    reads.clear()
    assert cli.main([verb, " caixa.py", flag, "--repo", str(session.repo), "--ledger-dir", str(session.data_dir)]) == 0
    assert " caixa.py:1" in capsys.readouterr().out
    assert set(reads) == {" caixa.py"}


@pytest.mark.parametrize("verb", ["fatiar", "slice"])
def test_absolute_slice_updates_only_the_selected_file(session, reads, capsys, verb):
    session.execute(f'/{verb} "{session.repo / " caixa.py"}":2')
    assert (session.scope, session.slice_line) == (" caixa.py", 2)
    assert "return 721" in capsys.readouterr().out
    assert set(reads) == {" caixa.py"}


def test_wrong_function_reference_suggests_only_files_from_the_current_scope(session, reads):
    session.execute("/scope src")
    with pytest.raises(ValueError) as error:
        session.execute("/read src/remessa.py:baixar")
    assert "src2/remessa.py" not in str(error.value) and reads == []


@pytest.mark.parametrize("typed", [
    r"D:\Equipe\Loja d'água\caixa.py", r"C:\Equipe\Loja d'água2\caixa.py",
    "/mnt/c/Equipe/Loja d'água2/caixa.py", "file:///C:/Equipe/Loja d'água2/caixa.py",
])
def test_a_different_drive_or_folder_stays_outside_the_project(session, reads, monkeypatch, typed):
    root = PureWindowsPath(r"C:\Equipe\Loja d'água")
    monkeypatch.setattr(path_spelling, "_top", lambda _: root)
    with pytest.raises(ValueError):
        session.execute(f'/read "{typed}":2')
    assert reads == []


def test_empty_path_after_language_filter_does_not_expand_to_the_entire_scope(session, reads):
    with pytest.raises(ValueError):
        session.execute('/analyze --language=Python ""')
    assert reads == [] and session.audit_id is None
