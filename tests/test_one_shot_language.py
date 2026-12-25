"""A command typed in the shell answers in one language, also where the message quotes a command or a state."""
import json
import re

import pytest

from anaconda_harness import cli, i18n
from anaconda_harness.experiment_data import fixture_repository


@pytest.fixture
def project(tmp_path, monkeypatch, capsys):
    """A repository with one analysis that left files out and one case without a next step."""
    files = {f"src/part{n}.py": f"VALUE = {n}\n" + "# text\n" * 900 for n in range(9)}
    fixture_repository(tmp_path / "repo", files, "parts")
    common = ["--repo", str(tmp_path / "repo"), "--ledger-dir", str(tmp_path / "profile")]
    case = tmp_path / "case.json"
    case.write_text(json.dumps({"hypothesis": "h", "contract": "c"}), encoding="utf-8")
    monkeypatch.setattr("builtins.input", lambda *_: "sim")
    assert cli.main(["caso-criar", str(case), "--scope", "src", *common]) == 0

    def run(language, *command):
        monkeypatch.setenv(i18n.ENVIRONMENT, language)
        capsys.readouterr()
        assert cli.main([*command, *common]) == 0
        return capsys.readouterr().out

    run("pt", "analisar", "src")
    return run


@pytest.mark.parametrize("language,shown", [("pt", "seleção: parcial"), ("en", "selection: partial")])
def test_the_history_shows_the_state_of_the_selection(project, language, shown):
    assert shown in project(language, "historico")


def test_the_analysis_explains_the_omissions_in_portuguese(project):
    out = project("pt", "analisar", "src")
    assert re.search(r"\d+ arquivos fora da análise: limite de tamanho \(use anaconda analisar BYTES para aumentar\)", out), out
    assert "As 4 regras locais procuram" in out and "anaconda lentes auto" in out
    assert "local rules" not in out and "size limit" not in out


def test_the_analysis_explains_the_omissions_in_english(project):
    out = project("en", "analyze", "src")
    assert "the size limit (use anaconda analyze BYTES to raise it)" in out and "anaconda lenses auto" in out


@pytest.mark.parametrize("command,shown", [
    ("casos", "Next action: not recorded"), ("cobertura", "Same content: 0"), ("cobertura", "No recorded request: 9"),
])
def test_english_has_no_portuguese_states(project, command, shown):
    out = project("en", command)
    assert shown in out
    assert not re.search(r"não registrada|Elegíveis|Sem envio", out)
