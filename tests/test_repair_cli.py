"""Repair requests refuse unsuitable patches without contacting a provider."""
import hashlib
import socket
import sys
from unittest.mock import Mock

import pytest

from anaconda_harness import cli, codex, ledger, policy
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.sandbox_git import _git


DIFF = (
    "diff --git a/src/calc.py b/src/calc.py\n"
    "--- a/src/calc.py\n+++ b/src/calc.py\n"
    "@@ -1,2 +1,2 @@\n def soma(a, b):\n-    return a - b\n+    return a * b\n"
    "diff --git a/src/tests/test_soma.py b/src/tests/test_soma.py\n"
    "new file mode 100644\n--- /dev/null\n+++ b/src/tests/test_soma.py\n"
    "@@ -0,0 +1,4 @@\n+from src.calc import soma\n+\n+def test_soma():\n+    assert soma(2, 3) == 5\n"
)


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    repo, profile = tmp_path / "repo", tmp_path / "profile"
    commit = fixture_repository(repo, {
        "src/calc.py": "def soma(a, b):\n    return a - b\n",
        "src/tests/test_existente.py": "def test_existente():\n    assert True\n",
    }, "base")
    client = Mock(side_effect=AssertionError("envio não esperado"))
    monkeypatch.setattr(codex, "complete", client)
    monkeypatch.setattr(socket, "socket", Mock(side_effect=AssertionError("rede não esperada")))
    yield repo, profile, commit
    client.assert_not_called()


def _record(project, state="REJEITADO", green_code=1):
    _, profile, commit = project
    pid = ledger.record_patch(profile, commit_base=commit, request_sha256=hashlib.sha256(b"pedido").hexdigest())
    if state == "PROPOSTO":
        return pid
    outcomes = {
        "diff": DIFF,
        "motivos": [],
        "uso": {},
        "testes_solicitados": [],
        "arquivos_novos": ["src/tests/test_soma.py"],
        "resposta": {"justificativa": "Soma", "testes_novos": ["src/tests/test_soma.py"], "riscos": []},
    }
    ledger.transition_patch(profile, pid, "VALIDADO", diff_sha256=hashlib.sha256(DIFF.encode()).hexdigest(),
                            files=["src/calc.py", "src/tests/test_soma.py"], outcomes=outcomes)
    if state == "REJEITADO":
        command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "src/tests/test_soma.py"]
        base = {"comando": command, "codigo": 1, "saida": "FAILED test_soma", "tempo": 0.1,
                "estourou_prazo": False}
        outcomes = {**outcomes, "motivos": ["testes reprovados"], "testes_base": base}
        if green_code is not None:
            outcomes["testes"] = {**base, "codigo": green_code}
        ledger.transition_patch(profile, pid, "REJEITADO", outcomes=outcomes, reason="testes reprovados")
    return pid


def _options(project, scope="src"):
    repo, profile, _ = project
    return ["--repo", str(repo), "--ledger-dir", str(profile), "--scope", scope]


def _refused(project, capsys, args):
    repo, profile, _ = project
    before = ledger.patches(profile)
    assert cli.main(args) != 0
    captured = capsys.readouterr()
    assert ledger.patches(profile) == before
    assert (repo / "src/calc.py").read_text("utf-8") == "def soma(a, b):\n    return a - b\n"
    assert not (repo / "src/tests/test_soma.py").exists()
    return (captured.out + captured.err).casefold()


@pytest.mark.parametrize("case", ["sem_pedido", "outro_comando", "sem_autorizacao"])
def test_repair_requires_implementation_request_and_authorization(project, capsys, case):
    pid = _record(project)
    if case == "sem_pedido":
        args = [*_options(project), "--authorized", "implementar", "--corrigir", pid]
    elif case == "outro_comando":
        repo, profile, _ = project
        args = ["--repo", str(repo), "--ledger-dir", str(profile), "--authorized",
                "criar", "--corrigir", pid, "novo", "Criar programa"]
    else:
        args = [*_options(project), "implementar", "--corrigir", pid, "Corrigir a soma"]
    output = _refused(project, capsys, args)
    if case == "sem_autorizacao":
        assert "--authorized" in output
    else:
        assert "implement" in output or "pedido" in output


@pytest.mark.parametrize("flag,value", [
    ("--alvo", "src/calc.py"), ("--novo", "src/novo.py"), ("--testes", "src/tests/test_existente.py"),
])
def test_repair_rejects_incompatible_options(project, capsys, flag, value):
    pid = _record(project)
    output = _refused(project, capsys, [*_options(project), "implementar", "--previa", "--repair", pid,
                                        flag, value, "Corrigir a soma"])
    assert any(word in output for word in ("incompat", "combin", "junto", "não pode", "exclusiv"))


@pytest.mark.parametrize("flag", ["--corrigir", "--repair"])
def test_repair_rejects_unknown_id(project, capsys, flag):
    pid = "patch_" + "0" * 32
    output = _refused(project, capsys, [*_options(project), "implementar", "--previa", flag, pid, "Corrigir"])
    assert any(word in output for word in ("desconhecid", "inexistente", "não encontr"))


@pytest.mark.parametrize("state,green_code", [
    ("PROPOSTO", None), ("VALIDADO", None), ("REJEITADO", None), ("REJEITADO", 0),
])
def test_repair_rejects_states_without_failed_candidate_tests(project, capsys, state, green_code):
    pid = _record(project, state, green_code)
    output = _refused(project, capsys, [*_options(project), "--authorized", "implementar",
                                        "--corrigir", pid, "Corrigir"])
    assert any(word in output for word in ("rejeitad", "estado", "teste", "green"))


def test_repair_rejects_changed_base(project, capsys):
    repo, _, _ = project
    pid = _record(project)
    result = _git(repo, ["-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                         "-c", "commit.gpgsign=false", "commit", "--allow-empty", "-qm", "nova base"])
    assert result.code == 0, result.output
    output = _refused(project, capsys, [*_options(project), "--authorized", "implementar",
                                        "--corrigir", pid, "Corrigir"])
    assert any(word in output for word in ("base", "head", "commit"))


@pytest.mark.parametrize("restriction", ["escopo", "politica"])
def test_repair_rejects_files_excluded_by_current_scope(project, capsys, restriction):
    repo, profile, _ = project
    pid = _record(project)
    if restriction == "politica":
        policy.set_policy(profile, repo, ["."], ["src/calc.py"], True)
    scope = "src/tests" if restriction == "escopo" else "src"
    output = _refused(project, capsys, [*_options(project, scope), "--authorized", "implementar",
                                        "--corrigir", pid, "Corrigir"])
    assert any(word in output for word in ("escopo", "política", "autoriz", "permitid"))


def test_repair_respects_send_policy_even_for_a_previously_reviewed_diff(project, capsys):
    repo, profile, _ = project
    pid = _record(project)
    policy.set_policy(profile, repo, ["."], [], False)
    cmd = [*_options(project), "implementar", "--corrigir", pid, "Somar corretamente."]
    assert cli.main([*cmd, "--previa"]) == 0
    preview = capsys.readouterr().out
    assert pid in preview and "blocks sending" in preview and "return a * b" not in preview
    output = _refused(project, capsys, [*cmd, "--authorized"])
    assert "política" in output


def test_repair_rechecks_old_diff_for_privacy_before_sending(project, capsys, monkeypatch):
    from anaconda_harness import patch_prompt

    pid = _record(project)
    check = patch_prompt.privacy_flags

    def local_check(files):
        if any("    return a * b" in text.splitlines() for text in files.values()):
            return [{"rule": "synthetic_fixture"}]
        return check(files)

    monkeypatch.setattr(patch_prompt, "privacy_flags", local_check)
    output = _refused(project, capsys, [*_options(project), "implementar", "--authorized",
                                        "--corrigir", pid, "Ajuste a soma."])
    assert "privacidade" in output and "return a * b" not in output
