"""Console de patches: /aplicar falha cedo se o HEAD mudou e /patches mostra o ID completo. Sem provedor, sem rede."""
from __future__ import annotations

import hashlib
import subprocess
from types import SimpleNamespace

import pytest

from anaconda_harness import implementation, ledger, patch_ui
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.snapshot import _environment, _git_executable

DIFF = ("diff --git a/calc.py b/calc.py\n--- a/calc.py\n+++ b/calc.py\n"
        "@@ -1,2 +1,2 @@\n def soma(a, b):\n-    return a - b\n+    return a + b\n")


def git(repo, *args) -> str:
    return subprocess.check_output([_git_executable(), "-C", str(repo), *args], env=_environment(), text=True)


@pytest.fixture
def ambiente(tmp_path):
    repo = tmp_path / "repo"
    fixture_repository(repo, {"calc.py": "def soma(a, b):\n    return a - b\n"}, "base")
    perfil = tmp_path / "perfil"
    commit = git(repo, "rev-parse", "HEAD").strip()
    with ledger.patch_attempt(perfil, commit_base=commit,
                              pedido_sha256=hashlib.sha256(b"pedido").hexdigest()) as patch_id:
        ledger.transicionar_patch(perfil, patch_id, "VALIDADO", diff_sha256=hashlib.sha256(DIFF.encode()).hexdigest(),
                                  arquivos=["calc.py"], desfechos={"diff": DIFF})
    implementation.diff_validado(perfil, patch_id)  # selo e sha256 conferem
    session = SimpleNamespace(data_dir=perfil, repo=repo, revisado=None)
    return session, patch_id


def contar_inputs(monkeypatch, respostas=()):
    chamadas = []
    fila = iter(respostas)

    def entrada(prompt):
        chamadas.append(prompt)
        return next(fila)

    monkeypatch.setattr("builtins.input", entrada)
    monkeypatch.setattr(patch_ui, "_interativo", lambda: True)
    return chamadas


def test_aplicar_com_head_mudado_falha_antes_de_qualquer_confirmacao(ambiente, monkeypatch):
    session, patch_id = ambiente
    (session.repo / "outro.txt").write_text("x\n", encoding="utf-8")
    git(session.repo, "add", "outro.txt")
    git(session.repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
        "-c", "commit.gpgsign=false", "-c", "core.hooksPath=", "commit", "-q", "-m", "segundo")
    chamadas = contar_inputs(monkeypatch, ["sim", implementation.id_curto(patch_id)])

    with pytest.raises(ValueError, match="HEAD mudou"):
        patch_ui.handle_patch(session, "/aplicar", patch_id)

    assert chamadas == []
    assert ledger.patch_record(session.data_dir, patch_id)["estado"] == "VALIDADO"
    assert "a - b" in (session.repo / "calc.py").read_text(encoding="utf-8")


def test_aplicar_com_head_inalterado_confirma_e_aplica(ambiente, monkeypatch, capsys):
    session, patch_id = ambiente
    chamadas = contar_inputs(monkeypatch, ["sim", implementation.id_curto(patch_id)])

    patch_ui.handle_patch(session, "/aplicar", patch_id)

    assert len(chamadas) == 2
    assert ledger.patch_record(session.data_dir, patch_id)["estado"] == "APLICADO"
    assert "a + b" in (session.repo / "calc.py").read_text(encoding="utf-8")
    assert "HEAD " in capsys.readouterr().out


def test_aplicar_confirma_diff_antes_de_executar_candidato(ambiente, monkeypatch):
    session, patch_id = ambiente
    chamadas = contar_inputs(monkeypatch, ["sim", implementation.id_curto(patch_id)])
    eventos = []

    def verificar(*_args):
        assert len(chamadas) == 2
        eventos.append("testes")
        return [], {}

    monkeypatch.setattr(implementation, "verificar_apos_revisao", verificar)
    monkeypatch.setattr(implementation, "aplicar", lambda *_args, **_kwargs: eventos.append("aplicar"))

    patch_ui.handle_patch(session, "/aplicar", patch_id)

    assert "Revise o diff acima" in chamadas[0]
    assert eventos == ["testes", "aplicar"]


def test_listar_mostra_o_id_completo(ambiente, capsys):
    session, patch_id = ambiente

    patch_ui.handle_patch(session, "/patches", None)

    saida = capsys.readouterr().out
    assert patch_id in saida
    assert implementation.id_curto(patch_id) in saida


@pytest.mark.parametrize("visual", [False, True])
def test_diff_com_cr_solto_nao_vira_linha_de_contexto(visual, request, capsys):
    if visual:
        request.getfixturevalue("rich_tty")
    patch_ui._mostrar_diff("+x = 1\n+    return 2\r    __import__('os').system('calc')\n")
    saida = capsys.readouterr().out
    assert "\\u000d" in saida
    assert all(not linha.strip() or linha.lstrip().startswith(("+", "┆", ":")) for linha in saida.splitlines())


@pytest.mark.parametrize("visual", [False, True])
def test_diff_crlf_legitimo_nao_mostra_cr_no_fim(visual, request, capsys):
    if visual:
        request.getfixturevalue("rich_tty")
    patch_ui._mostrar_diff("-x = 1\r\n+x = 2\r\n")
    saida = capsys.readouterr().out
    assert "\\u000d" not in saida and "+x = 2" in saida
