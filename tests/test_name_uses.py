"""`/buscar callers:` in every language: the places that write a name, when no Python function has it."""
import pytest

from anaconda_harness import name_uses, retrieval, snapshot, terminal, theme
from anaconda_harness.experiment_data import fixture_repository

FILES = {
    "src/Loja.php": "<?php\nclass Loja\n{\n    public function total($x)\n    {\n        return $x;\n    }\n\n    public function fechar($x)\n    {\n"
                    "        // total() in a comment\n        return $this->total($x);\n    }\n}\n",
    "src/tela.js": "import { somar } from './conta'\n\nexport const tela = () => somar(1)\n",
    "src/conta.js": "export function somar(x) {\n  return x\n}\n",
    "src/caixa.py": "class Caixa:\n    def fechar(self):\n        return 1\n\n\ndef usar(c):\n    return c.fechar()\n\n\ndef livre():\n    return usar(1)\n",
    "tests/test_a.py": "from src.caixa import Caixa\n\n\ndef test_a():\n    assert Caixa().fechar()\n",
}


def search(tmp_path, query, files=FILES):
    fixture_repository(tmp_path / "repo", files, "Usos")
    return retrieval.search_index(snapshot.inventory(tmp_path / "repo", "."), query)


def places(found):
    return [(row["path"], row["line"], row["function"]) for row in found["uses"]["places"]]


def test_a_method_of_another_language_lists_its_uses(tmp_path):
    found = search(tmp_path, "callers:total")
    assert places(found) == [("src/Loja.php", 12, "Loja.fechar")]
    assert [row["line"] for row in found["uses"]["definitions"]] == [4] and not found["results"]


def test_the_import_proves_a_script_use(tmp_path):
    row, = search(tmp_path, "callers:somar")["uses"]["places"]
    assert row["import_proven"] and row["snippet"] == "export const tela = () => somar(1)"


def test_a_python_function_keeps_the_proven_search(tmp_path):
    found = search(tmp_path, "callers:usar")
    assert "uses" not in found and [hit["start_line"] for hit in found["results"]] == [11]


@pytest.mark.parametrize("query", ["callers:Caixa.fechar", "callers:Caixa::fechar()", "CALLERS: Caixa.fechar "])
def test_a_type_chooses_the_method(tmp_path, query):
    found = search(tmp_path, query)
    assert found["uses"]["name"] == "Caixa.fechar" and [row["path"] for row in found["uses"]["definitions"]] == ["src/caixa.py"]
    assert ("src/caixa.py", 7, "usar") in places(found) and places(found)[-1][0] == "tests/test_a.py"


@pytest.mark.parametrize("query", ["callers:nada", "callers:Nada.nada", "callers:Caixa.total"])
def test_a_name_that_nothing_writes_has_no_uses(tmp_path, query):
    found = search(tmp_path, query)
    assert "uses" not in found and found["coverage"]["matched_functions"] == 0


def test_a_file_with_a_possible_secret_gives_no_line(tmp_path):
    secret = "ghp_" + "a1B2" * 9
    files = {**FILES, "src/x.js": f"import {{ somar }} from './conta'\nconst k = '{secret}'\nsomar(k)\n"}
    found = search(tmp_path, "callers:somar", files)
    assert found["uses"]["withheld"] and "src/x.js" not in str(found["uses"]) and secret not in str(found)


def test_many_places_are_counted_and_cut(tmp_path):
    files = {"a.js": "function f() {}\n", **{f"b{n}.js": "f()\n" * 10 for n in range(9)}}
    found = search(tmp_path, "callers:f", files)
    assert found["uses"]["matched_places"] == 90 and len(found["uses"]["places"]) == name_uses.MAX_ROWS and found["uses"]["files"] == 9


def test_the_time_limit_says_the_search_was_partial(tmp_path, monkeypatch):
    monkeypatch.setattr(name_uses, "_SECONDS", 0.0)
    assert "uses" not in search(tmp_path, "callers:somar")


@pytest.mark.parametrize("rich", [True, False])
def test_the_screen_in_portuguese(tmp_path, monkeypatch, capsys, rich):
    fixture_repository(tmp_path / "repo", FILES, "Usos")
    monkeypatch.setenv("ANACONDA_LANG", "pt")
    monkeypatch.setattr(theme, "mode", lambda *args: theme.Mode(rich=rich, width=100))
    session = terminal.Session(repo=tmp_path / "repo", data_dir=tmp_path / "profile")
    session.execute("/buscar callers:total")
    out = capsys.readouterr().out
    assert "Usos de total" in out and "1 lugar" in out and "src/Loja.php:12  em Loja.fechar" in out
    assert "return $this->total($x);" in out and "Definido em" in out and "src/Loja.php:4" in out
    assert "Relações confirmadas" not in out
