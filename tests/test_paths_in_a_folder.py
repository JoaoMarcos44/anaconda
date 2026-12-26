"""A command typed inside a folder of the project understands the paths as the shell does."""
import pytest

from anaconda_harness import cli, path_spelling
from anaconda_harness.experiment_data import fixture_repository

FILES = {"a.py": "def raiz():\n    return 1\n", "src/a.py": "def a():\n    return 1\n", "src/Loja/venda.py": "def venda():\n    return 2\n", "src/src/c.py": "c = 1\n", "docs/b.py": "b = 1\n"}


@pytest.fixture
def repo(tmp_path):
    folder = tmp_path / "loja da ana"
    fixture_repository(folder, FILES, "base")
    return folder


@pytest.mark.parametrize("folder, typed, expected", [
    (".", ".", "."), ("src", ".", "src"), ("src", "./", "src"), ("src/Loja", ".", "src/Loja"), ("src", "Loja", "src/Loja"), ("src", "Loja/venda.py", "src/Loja/venda.py"),
    ("src", ".\\Loja\\venda.py", "src/Loja/venda.py"), ("src", "loja/VENDA.py", "src/Loja/venda.py"), ("src", "src/a.py", "src/a.py"), ("src", "docs", "docs"),
    ("src", "a.py", "a.py"),  # the root also has this name, and it wins, as in the paths that the console shows
    ("src", "nada.py", "nada.py"), (".", "nada.py", "nada.py"), (".", "SRC/a.py", "src/a.py")])
def test_a_name_is_looked_for_in_the_root_and_then_here(repo, folder, typed, expected):
    assert path_spelling.typed_scope(repo / folder, typed) == expected


def test_analyze_inside_a_folder(repo, tmp_path, monkeypatch, capsys):
    profile = ["--ledger-dir", str(tmp_path / "perfil")]
    monkeypatch.chdir(repo / "src" / "Loja")
    for path in (".", "venda.py", "./venda.py", "src/Loja/venda.py"):
        assert cli.main(["analisar", path, *profile]) == 0, path
        assert "src/Loja/venda.py:1" in capsys.readouterr().out
    assert cli.main(["analisar", "vendas.py", *profile]) == 1
    assert "src/Loja/venda.py" in capsys.readouterr().err  # the closest name, and not a complaint about the scope
    assert cli.main(["analisar", "docs", *profile]) == 1 and "fora do escopo" in capsys.readouterr().err
