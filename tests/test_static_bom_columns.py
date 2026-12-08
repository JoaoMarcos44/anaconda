"""AST and SARIF locations agree on decoded columns without changing source quotes."""
from hashlib import sha1
import json

import pytest

from anaconda_harness import cli
from anaconda_harness.experiment_data import fixture_repository


LONG = "total=2;" + " " * 520 + "assert total > 0"


def boundary_line(length, bom):
    prefix = ("\ufeff" if bom else "") + "total=2;"
    suffix = "assert total > 0"
    return prefix + " " * (length - len(prefix) - len(suffix)) + suffix + "\n"


CASES = {
    "ascii": ("valor=2; assert valor > 0\n", "ANA104", "assert "),
    "bom_curto": ("\ufeff0;assert 1 > 0\n", "ANA104", "assert "),
    "bom_ascii": ("\ufefftotal=2; assert total > 0\n", "ANA104", "assert "),
    "acentos": ("ação=2; assert ação > 0\n", "ANA104", "assert "),
    "bom_acentos": ("\ufeffação=2; assert ação > 0\n", "ANA104", "assert "),
    "suplementar": ("texto='🌱'; assert 2 > 0\n", "ANA104", "assert "),
    "bom_suplementar": ("\ufefftexto='🌱'; assert 2 > 0\n", "ANA104", "assert "),
    "bom_combinado": ("\ufeffcafe\u0301=2; assert cafe\u0301 > 0\n", "ANA104", "assert "),
    "bom_depois": ("\ufeff# calendário\nvalor = 4\nassert valor > 0\n", "ANA104", "assert "),
    "longo": (LONG + "\n", "ANA104", "assert "),
    "bom_longo": ("\ufeff" + LONG + "\n", "ANA104", "assert "),
    "bom_multi": ("\ufeffresultado=8; assert resultado > 0\nassert resultado < 10\n", "ANA104", "assert "),
    "bom_inicio": ("\ufeffassert 2 > 0\n", "ANA104", "assert "),
    "mutavel": ("\ufeffdef calcular(valores=[]): return valores\n", "ANA101", "[]"),
    "identidade": ("\ufeffresultado = 3 is 3\n", "ANA103", "3 is 3"),
    "limite_480": (boundary_line(480, False), "ANA104", "assert "),
    "limite_481": (boundary_line(481, False), "ANA104", "assert "),
    "bom_limite_480": (boundary_line(480, True), "ANA104", "assert "),
    "bom_limite_481": (boundary_line(481, True), "ANA104", "assert "),
}


@pytest.fixture(scope="module")
def project(tmp_path_factory):
    repo = tmp_path_factory.mktemp("bom-columns") / "repo"
    files = {f"src/{name}.py": source for name, (source, _, _) in CASES.items()}
    return repo, files, fixture_repository(repo, files, "Cálculos sintéticos")


@pytest.mark.parametrize("name", CASES)
def test_local_ast_and_sarif_use_logical_columns_and_literal_quotes(project, tmp_path, capsys, name):
    repo, files, commit = project
    source, rule, needle = CASES[name]
    path = f"src/{name}.py"
    profile = tmp_path / "perfil"
    result = []
    args = ["--repo", str(repo), "--scope", path, "--authorized", "--analyze", "--rule", rule,
            "--ledger-dir", str(profile)]
    status = cli.main(args, on_json=result.append)
    assert status == 0, capsys.readouterr().err
    report, = result
    assert report["commit"] == commit and report["coverage"]["scanned"] == [path]
    assert report["resource_usage"]["provider_calls"] == 0
    data = files[path].encode("utf-8")
    git_blob = sha1(b"blob " + str(len(data)).encode("ascii") + b"\0" + data).hexdigest()
    assert report["coverage"]["scanned_git_blobs"][path] == git_blob

    rows = source.split("\n")
    expected = []
    for index, raw in enumerate(rows):
        logical = raw.removeprefix("\ufeff") if index == 0 else raw
        if needle in logical:
            expected.append((index + 1, logical.index(needle) + 1))
    assert [(item["line"], item["column"]) for item in report["findings"]] == expected
    for item in report["findings"]:
        raw = rows[item["line"] - 1]
        raw_position = raw.index(needle)
        start = max(0, raw_position - 80) if len(raw) > 480 else 0
        assert item["quote_start_column"] == start + 1
        assert item["quote"] == raw[start:start + 480]
        assert raw_position < start + len(item["quote"])
        if item["line"] == 1 and raw.startswith("\ufeff") and start == 0:
            assert item["quote"].startswith("\ufeff")

    assert cli.main(["--report", report["audit_id"], "--format", "sarif", "--ledger-dir", str(profile)]) == 0
    sarif = json.loads(capsys.readouterr().out)["runs"][0]
    assert sarif["columnKind"] == "unicodeCodePoints"
    regions = [item["locations"][0]["physicalLocation"]["region"] for item in sarif["results"]]
    assert [(region["startLine"], region["startColumn"]) for region in regions] == expected
