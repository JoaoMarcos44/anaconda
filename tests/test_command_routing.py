"""Exercise both public command syntaxes and their local-only boundaries."""
import io
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from anaconda_harness import cli, codex
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.locking import audit_lock


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / "repo"
    fixture_repository(path, {"src/um arquivo.py": "saldo = 17\n", "fora.py": "externo = True\n"}, "fixture")
    return path


def test_local_commands_share_routing_and_never_submit(monkeypatch, capsys):
    monkeypatch.setattr(codex, "complete", lambda *a, **kw: pytest.fail("local command sent to model"))
    for args in (["/daybreak", "status"], ["daybreak status"], ["daybreak", "status"]):
        assert cli.main(args) == 0
        assert capsys.readouterr().out.strip() == "Programa solicitado: padrão"
    assert cli.main(["help", "ler"]) == 0
    assert "/ler CAMINHO" in capsys.readouterr().out
    for args in (["/ajuad"], ["/ler"], ["codex", "login", "--", "anything"], ["/ajuda", "--format=json"]):
        assert cli.main(args) != 0
        out = capsys.readouterr()
        assert out.err and not out.out
    with pytest.raises(SystemExit) as invalid:
        cli.main(["--auth", "/ajuda"])
    assert invalid.value.code == 2


def test_explicit_questions_and_multiword_prose_reach_only_chat(monkeypatch, capsys):
    texts = []
    def answer(self, question, settings, *args, **kw):
        texts.append(question)
        return {"answer": "Recebido"}
    monkeypatch.setattr(cli.Conversation, "ask", answer)
    for args in (["--prompt", "/ajuda"], ["Como", "funciona", "o", "cache?"], ["/perguntar", "/sair"]):
        assert cli.main(args) == 0
        assert "Recebido" in capsys.readouterr().out
    assert texts == ["/ajuda", "Como funciona o cache?", "/sair"]


def test_nested_repo_limits_command_reads_and_paths_with_spaces(repo, tmp_path, capsys):
    options = ["--repo", str(repo / "src"), "--ledger-dir", str(tmp_path / "profile")]
    assert cli.main(["/ler", "src/um arquivo.py", *options]) == 0
    assert "saldo = 17" in capsys.readouterr().out
    for args in (["/ler", "fora.py"], ["/indexar", "--scope", "."]):
        assert cli.main([*options, *args]) != 0
        captured = capsys.readouterr()
        assert captured.err and "externo = True" not in captured.out + captured.err


def test_console_stays_open_after_initial_command_and_restores_sources_off(repo, tmp_path, monkeypatch, capsys):
    options = ["--console", "--repo", str(repo), "--ledger-dir", str(tmp_path / "profile")]
    monkeypatch.setattr(sys, "stdin", io.StringIO("/checkpoint\n/sair\n"))
    assert cli.main([*options, "/contexto", "off"]) == 0
    capsys.readouterr()
    monkeypatch.setattr(sys, "stdin", io.StringIO("/contexto\n/sair\n"))
    assert cli.main([*options, "/retomar"]) == 0
    assert "Fontes Git na conversa: desativadas." in capsys.readouterr().out


def test_report_stays_in_selected_repository(repo, tmp_path, capsys):
    profile = ["--ledger-dir", str(tmp_path / "profile")]
    assert cli.main(["--repo", str(repo), "--scope", "src", "--authorized", "--analyze", *profile]) == 0
    audit_id = json.loads(capsys.readouterr().out)["audit_id"]
    other = tmp_path / "outro"
    fixture_repository(other, {"b.py": "b = 2\n"}, "outro")
    assert cli.main(["/relatorio", audit_id, "--repo", str(other), *profile]) != 0
    denied = capsys.readouterr()
    assert not denied.out and "não corresponde" in denied.err
    assert cli.main(["/relatorio", audit_id, "--repo", str(repo), *profile]) == 0
    assert audit_id in capsys.readouterr().out


@pytest.mark.parametrize("link_appeared_during_creation", [False, True])
def test_symbolic_lock_cannot_create_a_file_outside_the_profile(tmp_path, monkeypatch, link_appeared_during_creation):
    profile = tmp_path / "perfil"
    profile.mkdir()
    absent = tmp_path / "ausente"
    try:
        lock = profile / ".anaconda.lock"
        lock.symlink_to(absent)
    except OSError:
        pytest.skip("symlinks unavailable")
    if link_appeared_during_creation:
        lstat = Path.lstat
        def first_lookup_missing(path):
            if path == lock:
                monkeypatch.setattr(Path, "lstat", lstat)
                raise FileNotFoundError(path)
            return lstat(path)
        monkeypatch.setattr(Path, "lstat", first_lookup_missing)
    with pytest.raises(ValueError), audit_lock(profile):
        pytest.fail("unexpected lock")
    assert not absent.exists()
    assert list(profile.iterdir()) == [lock]


def test_poc_runs_against_installed_entry_points():
    demo = Path(__file__).resolve().parents[1] / "examples" / "poc_console.py"
    result = subprocess.run([sys.executable, str(demo)], capture_output=True, encoding="utf-8",
                            env={**os.environ, "PYTHONUTF8": "1"}, timeout=30)
    assert result.returncode == 0, result.stderr
    assert "Chamadas aos provedores: 0" in result.stdout
