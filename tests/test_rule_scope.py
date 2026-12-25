"""The rules reach the Python files that a saved analysis leaves out, and the screen says what was checked."""
import json

import pytest

from anaconda_harness import repository_actions, rule_scope, snapshot, terminal
from anaconda_harness.experiment_data import fixture_repository

SWALLOWED = "def f():\n    try:\n        g()\n    except:\n        pass\n"
CLEAN = "def soma(a, b):\n    return a + b\n"


def rules(tmp_path, files=None, **values):
    if files is not None:
        fixture_repository(tmp_path / "repo", files, "Regras")
    return repository_actions.run(repository_actions.RepositoryRequest(
        action="rules", repo=tmp_path / "repo", profile=tmp_path / "p", scope=".", authorized=True, **values))


def console(tmp_path, capsys, monkeypatch, *commands, language="en"):
    monkeypatch.setenv("ANACONDA_LANG", language)
    session = terminal.Session(repo=tmp_path / "repo", scope=".", data_dir=tmp_path / "p")
    for command in commands:
        session.execute(command)
    return session, capsys.readouterr().out


def large(count=60):
    return {f"src/f{n:02}.py": CLEAN for n in range(count)} | {"z/ultimo.py": SWALLOWED + "# nota\n" * 900, "tests/test_z.py": SWALLOWED * 3}


def test_every_python_file_is_checked_and_code_comes_first(tmp_path):
    found = rules(tmp_path, large() | {"a.go": "package a\n", "quebrado.py": "def (:\n"})
    assert found["files"] == {"total": 63, "read": 63, "unparsed": 1} and found["complete"]
    assert found["total"] == 4 and found["files_with_findings"] == 2
    assert [(item["path"], item["line"]) for item in found["findings"]] == [
        ("z/ultimo.py", 4), ("tests/test_z.py", 4), ("tests/test_z.py", 9), ("tests/test_z.py", 14)]


def test_no_source_text_is_kept(tmp_path):
    secret = "ghp_" + "a1B2" * 9
    found = rules(tmp_path, {"a.py": SWALLOWED.replace("        pass", f"        pass  # {secret}")})
    assert found["total"] == 1 and secret not in json.dumps(found)
    assert set(found["findings"][0]) == {"rule_id", "severity", "path", "line", "observation"}


def test_the_batch_and_the_other_rules_stay_out(tmp_path):
    files = {"a.py": SWALLOWED, "b.py": SWALLOWED + "\n\ndef g(x):\n    assert x\n"}
    assert rules(tmp_path, files, targets=("a.py",))["total"] == 2
    assert [item["rule_id"] for item in rules(tmp_path, rules=("ANA104",))["findings"]] == ["ANA104"]


def test_a_limit_is_said(tmp_path, monkeypatch):
    fixture_repository(tmp_path / "repo", large(), "Regras")
    original = snapshot.scan

    def slow(*args):
        for number, item in enumerate(original(*args)):
            if number == 10:
                raise ValueError("Git operation timed out")
            yield item

    monkeypatch.setattr(snapshot, "scan", slow)
    found = rules(tmp_path)
    assert found["files"]["read"] == 10 and found["files"]["total"] == 62 and not found["complete"]
    text = "\n".join(str(getattr(block, "text", "")) for block in rule_scope.blocks(found))
    assert "Time limit reached: 10 of 62 Python files checked. Use /analyze PATH" in text and "0 findings in 10 Python files" in text


def test_the_console_lists_the_other_findings_after_the_saved_analysis(tmp_path, capsys, monkeypatch):
    fixture_repository(tmp_path / "repo", large(), "Regras")
    session, out = console(tmp_path, capsys, monkeypatch, "/analisar")
    assert "Rules in the other files" in out and "z/ultimo.py:4" in out and "tests/test_z.py:4, 9, 14" in out
    assert out.index("Analysis ID") < out.index("Rules in the other files") and "Use /analyze PATH to record" in out
    report = repository_actions.load(tmp_path / "p", session.audit_id)
    assert not report["findings"] and "z/ultimo.py" not in report["coverage"]["scanned"]
    _, out = console(tmp_path, capsys, monkeypatch, "/analisar", language="pt")
    assert "4 achados em 2 arquivos." in out and "Regras nos outros arquivos" in out


@pytest.mark.parametrize("command", ["/analisar", "/analisar --lote=1"])
def test_a_complete_analysis_and_a_chosen_batch_add_nothing(tmp_path, capsys, monkeypatch, command):
    fixture_repository(tmp_path / "repo", {"a.py": SWALLOWED, "b.py": CLEAN} if command == "/analisar" else large(), "Regras")
    _, out = console(tmp_path, capsys, monkeypatch, command)
    assert "Analysis ID" in out and "Rules in the other files" not in out


def test_a_project_without_python_adds_nothing(tmp_path, capsys, monkeypatch):
    fixture_repository(tmp_path / "repo", {f"f{n:02}.go": f"package a\n\nfunc F{n}() int {{ return {n} }}\n" for n in range(50)}, "Regras")
    _, out = console(tmp_path, capsys, monkeypatch, "/analisar")
    assert "Analysis ID" in out and "Rules in the other files" not in out


def test_cancelling_the_extra_check_keeps_the_analysis(tmp_path, capsys, monkeypatch):
    fixture_repository(tmp_path / "repo", large(), "Regras")

    def cancelled(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(rule_scope, "scan", cancelled)
    monkeypatch.setenv("ANACONDA_LANG", "en")
    session = terminal.Session(repo=tmp_path / "repo", scope=".", data_dir=tmp_path / "p")
    session.execute("/analisar")
    out = capsys.readouterr().out
    assert "Analysis ID" in out and session.audit_id and "The analysis above is saved." in out and "cancelled" not in out
