"""`/buscar calls:NOME` follows the calls of a function to modules anywhere in the scope."""
import pytest

from anaconda_harness import retrieval, snapshot
from anaconda_harness.experiment_data import fixture_repository

FILLER = {f"a/m{n:03}.py": f"def f{n}():\n    return {n}\n" for n in range(90)}
PROJECT = FILLER | {
    "z/pedido.py": "from z import frete\nfrom z.taxas import iss as imposto\nfrom z.pacote import peso\nimport z.log\n\n\n"
                   "def fechar(itens):\n    z.log.grava(1)\n    return frete.cotar(itens) + imposto(2) + peso(3) + interno() + desconhecido()\n\n\ndef interno():\n    return 1\n",
    "z/__init__.py": "", "z/frete.py": "def cotar(itens):\n    return 1\n", "z/taxas.py": "def iss(v):\n    return v\n", "z/log.py": "def grava(x):\n    pass\n",
    "z/pacote/__init__.py": "from .medidas import peso\n", "z/pacote/medidas.py": "def peso(v):\n    return v\n",
    "y/outro.py": "from z.pedido import fechar\n\n\ndef usa():\n    return fechar([])\n",
}


def searched(tmp_path, files, query):
    if files is not None:
        fixture_repository(tmp_path / "repo", files, "Chamadas")
    return retrieval.search_index(snapshot.inventory(tmp_path / "repo", "."), query)


def edges(report):
    return {(edge["source_path"], edge["source_line"], edge["target_path"], edge["target_line"]) for hit in report["results"] for edge in hit["relations"]}


def test_calls_reach_the_imported_modules_of_a_large_scope(tmp_path):
    report = searched(tmp_path, PROJECT, "calls:fechar")
    assert edges(report) == {("z/pedido.py", 8, "z/log.py", 1), ("z/pedido.py", 9, "z/frete.py", 1), ("z/pedido.py", 9, "z/taxas.py", 1),
                             ("z/pedido.py", 9, "z/pacote/medidas.py", 1), ("z/pedido.py", 9, "z/pedido.py", 12)}
    coverage = report["coverage"]
    assert coverage["matched_functions"] == 1 and coverage["unresolved_calls"] == 1 and coverage["unread_files"] == 0
    assert coverage["eligible_files"] == coverage["read_files"] == len(PROJECT)


def test_a_large_scope_answers_like_a_small_one(tmp_path):
    (tmp_path / "b").mkdir()
    small = {path: source for path, source in PROJECT.items() if not path.startswith("a/")}
    for query in ("calls:fechar", "calls:fechar@z/pedido.py", "calls:f*", "calls:usa", "calls:nada"):
        first = searched(tmp_path, None if (tmp_path / "repo").exists() else PROJECT, query)
        second = searched(tmp_path / "b", None if (tmp_path / "b" / "repo").exists() else small, query)
        assert edges(first) == edges(second), query


def test_a_secret_module_stays_out(tmp_path):
    secret = 'k = "ghp_' + "a1B2" * 9 + '"\n'
    report = searched(tmp_path, PROJECT | {"z/taxas.py": secret + "def iss(v):\n    return v\n"}, "calls:fechar")
    assert not any(edge[2] == "z/taxas.py" for edge in edges(report)) and "ghp_" not in str(report)
    assert report["coverage"]["withheld_files"] == 1 and report["coverage"]["unresolved_calls"] == 2


def test_a_module_above_the_capture_limit_is_followed(tmp_path):
    report = searched(tmp_path, PROJECT | {"z/frete.py": "def cotar(itens):\n    return 1\n" + "# nota\n" * 9_000}, "calls:fechar")
    assert ("z/pedido.py", 9, "z/frete.py", 1) in edges(report)


def test_out_of_time_uses_one_capture(tmp_path, monkeypatch):
    original = snapshot.scan

    def broken(index, entries, deadline):
        if len(entries) == 1:
            raise ValueError("Git operation timed out")
        yield from original(index, entries, deadline)

    fixture_repository(tmp_path / "repo", PROJECT, "Chamadas")
    monkeypatch.setattr(snapshot, "scan", broken)
    report = searched(tmp_path, None, "calls:fechar")
    assert report["coverage"]["matched_functions"] == 1 and report["coverage"]["unread_files"] > 0


@pytest.mark.parametrize("cycle", ["from z.b import g\n\n\ndef f():\n    return g()\n"])
def test_import_cycles_end(tmp_path, cycle):
    files = FILLER | {"z/__init__.py": "from z.a import f\n", "z/a.py": cycle, "z/b.py": "from z import f\n\n\ndef g():\n    return f()\n"}
    assert ("z/a.py", 5, "z/b.py", 4) in edges(searched(tmp_path, files, "calls:f"))
