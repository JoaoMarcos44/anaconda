"""Worktree descartável, aplicação de patch e execução com prazo e ambiente sem credenciais."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

import pytest

from anaconda_harness import sandbox_git
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.sandbox_git import (
    TETO_SAIDA, Desfecho, ambiente_minimo, aplicar_patch, com_worktree, executar,
)
from anaconda_harness.snapshot import _environment, _git_executable


PATCH_VALIDO = (
    "diff --git a/valor.py b/valor.py\n"
    "--- a/valor.py\n"
    "+++ b/valor.py\n"
    "@@ -1 +1 @@\n"
    "-VALOR = 1\n"
    "+VALOR = 2\n"
)
PATCH_INVALIDO = PATCH_VALIDO.replace("-VALOR = 1", "-VALOR = 99")


@pytest.fixture
def repositorio(tmp_path):
    repo = tmp_path / "repo"
    commit = fixture_repository(repo, {"valor.py": "VALOR = 1\n"}, "base")
    return repo, commit


def _worktrees(repo):
    saida = subprocess.check_output(
        [_git_executable(), "-C", str(repo), "worktree", "list", "--porcelain"], env=_environment(), text=True
    )
    return [Path(linha[len("worktree "):]).resolve() for linha in saida.splitlines() if linha.startswith("worktree ")]


def test_patch_valido_aplica_e_comando_roda_no_worktree(repositorio):
    repo, commit = repositorio
    with com_worktree(repo, commit) as worktree:
        assert not worktree.resolve().is_relative_to(repo.resolve())
        aplicado = aplicar_patch(worktree, PATCH_VALIDO)
        rodado = executar([sys.executable, "-c", "import valor; print(valor.VALOR)"], worktree, 60)
    assert isinstance(aplicado, Desfecho) and aplicado.codigo == 0
    assert rodado.codigo == 0 and rodado.saida.strip() == "2" and not rodado.estourou_prazo
    assert (repo / "valor.py").read_text() == "VALOR = 1\n"


def test_patch_invalido_falha_no_check_sem_alterar(repositorio):
    repo, commit = repositorio
    with com_worktree(repo, commit) as worktree:
        desfecho = aplicar_patch(worktree, PATCH_INVALIDO)
        conteudo = (worktree / "valor.py").read_text()
    assert desfecho.codigo != 0 and not desfecho.estourou_prazo
    assert conteudo == "VALOR = 1\n"


def test_worktree_removido_mesmo_com_excecao(repositorio):
    repo, commit = repositorio
    with pytest.raises(RuntimeError):
        with com_worktree(repo, commit) as worktree:
            criado = worktree
            assert worktree.resolve() in _worktrees(repo)
            raise RuntimeError("falha no meio")
    assert not criado.exists()
    assert _worktrees(repo) == [repo.resolve()]


def test_commit_com_cara_de_opcao_e_recusado(repositorio):
    repo, _ = repositorio
    with pytest.raises(ValueError):
        with com_worktree(repo, "--orphan"):
            pass
    assert _worktrees(repo) == [repo.resolve()]


def test_prazo_estoura_e_mata_a_arvore(tmp_path):
    marca = tmp_path / "neto.txt"
    neto = f"import time, pathlib; time.sleep(3); pathlib.Path({str(marca)!r}).write_text('vivo')"
    filho = f"import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', {neto!r}]); time.sleep(60)"
    inicio = time.monotonic()
    desfecho = executar([sys.executable, "-c", filho], tmp_path, 1)
    assert desfecho.estourou_prazo and desfecho.codigo != 0
    assert time.monotonic() - inicio < 15
    time.sleep(4)
    assert not marca.exists()


def test_saida_truncada_no_teto(tmp_path):
    desfecho = executar([sys.executable, "-c", f"print('x' * {TETO_SAIDA * 3})"], tmp_path, 60)
    assert desfecho.codigo == 0
    assert TETO_SAIDA <= len(desfecho.saida) <= TETO_SAIDA + 200


def test_ambiente_do_comando_sem_credenciais(tmp_path, monkeypatch):
    for nome in ("GITHUB_TOKEN", "GH_HOST", "OPENAI_ORG", "ANTHROPIC_MODEL", "MEU_SECRET", "DB_PASSWORD",
                 "API_KEY_X", "QUALQUER_COISA"):
        monkeypatch.setenv(nome, "sentinela")
    script = "import json, os; print(json.dumps(dict(os.environ)))"
    desfecho = executar([sys.executable, "-c", script], tmp_path, 60)
    ambiente = {nome.upper(): valor for nome, valor in json.loads(desfecho.saida).items()}
    assert "sentinela" not in ambiente.values()
    assert "PATH" in ambiente
    if os.name == "nt":
        assert "SYSTEMROOT" in ambiente
    assert ambiente["TEMP"] == ambiente["TMP"]
    assert Path(ambiente["TEMP"]).resolve() != Path(os.environ.get("TEMP", "/")).resolve()
    assert not Path(ambiente["TEMP"]).exists()


def test_ambiente_minimo_filtra_por_nome_mesmo_na_lista():
    origem = {"PATH": "p", "SystemRoot": "r", "GITHUB_TOKEN": "t", "HOME": "h"}
    ambiente = ambiente_minimo(origem, "C:/tmp/x")
    assert ambiente["PATH"] == "p" and ambiente["SystemRoot"] == "r"
    assert ambiente["TEMP"] == ambiente["TMP"] == ambiente["TMPDIR"] == "C:/tmp/x"
    assert "GITHUB_TOKEN" not in ambiente and ambiente["HOME"] == "C:/tmp/x"


so_windows = pytest.mark.skipif(os.name != "nt", reason="Teto de recursos via Job Object do Windows.")


# O python do .venv no Windows é um redirecionador (2 processos); o base é 1 processo só.
PYTHON_BASE = getattr(sys, "_base_executable", None) or sys.executable


@so_windows
def test_teto_de_memoria_encerra_o_comando(tmp_path):
    teto = 128 * 2**20
    abaixo = executar([PYTHON_BASE, "-c", "b = bytearray(16 * 2**20)"], tmp_path, 30, teto_ram=teto)
    assert abaixo.codigo == 0 and not abaixo.estourou_prazo, abaixo.saida
    acima = executar([PYTHON_BASE, "-c", "b = bytearray(512 * 2**20)"], tmp_path, 30, teto_ram=teto)
    assert acima.codigo != 0 and not acima.estourou_prazo


@so_windows
def test_teto_de_processos_recusa_neto(tmp_path):
    # Vagas: launcher + comando = 2; o neto seria a 3ª.
    sem_neto = executar([PYTHON_BASE, "-c", "pass"], tmp_path, 30, max_processos=2)
    assert sem_neto.codigo == 0 and not sem_neto.estourou_prazo, sem_neto.saida
    filho = "import subprocess, sys; subprocess.run([sys.executable, '-c', 'pass'], check=True)"
    com_neto = executar([PYTHON_BASE, "-c", filho], tmp_path, 30, max_processos=2)
    assert com_neto.codigo != 0 and not com_neto.estourou_prazo
    folga = executar([PYTHON_BASE, "-c", filho], tmp_path, 30, max_processos=3)
    assert folga.codigo == 0, folga.saida


def test_teto_de_processos_padrao_reserva_vagas_de_redirecionador():
    assert sandbox_git.VAGAS_POR_PYTHON_VENV == 2
    assert sandbox_git.MAX_PROCESSOS_SANDBOX == 1 + 2 * sandbox_git.PYTHONS_SIMULTANEOS


def test_ambiente_minimo_deterministico_e_sem_home_do_usuario():
    origem = {"HOME": "C:/x", "USERPROFILE": "C:/x", "PYTHONHASHSEED": "random", "PATH": "p"}
    ambiente = ambiente_minimo(origem, "T")
    assert ambiente["HOME"] == ambiente["USERPROFILE"] == "T"
    assert ambiente["PYTHONHASHSEED"] == "0" and ambiente["PYTHONNOUSERSITE"] == "1"
    assert ambiente["GIT_CONFIG_NOSYSTEM"] == "1" and ambiente["GIT_TERMINAL_PROMPT"] == "0"
    assert "GIT_ALLOW_PROTOCOL" not in ambiente and "GIT_DIR" not in ambiente


def test_comando_roda_sem_aleatoriedade_de_hash(tmp_path):
    desfecho = executar([sys.executable, "-c", "import sys; print(sys.flags.hash_randomization)"], tmp_path, 20)
    assert desfecho.codigo == 0 and desfecho.saida.strip() == "0"


def _git_com_remove(monkeypatch, chamadas, remove):
    real = sandbox_git._git

    def falso(repo, args, entrada=None):
        chamadas.append(list(args))
        if args[:2] == ["worktree", "remove"]:
            return remove()
        return real(repo, args, entrada)

    monkeypatch.setattr(sandbox_git, "_git", falso)


def test_prune_roda_mesmo_se_remove_levanta(repositorio, monkeypatch):
    repo, commit = repositorio
    chamadas = []

    def levanta():
        raise OSError("git sumiu")

    _git_com_remove(monkeypatch, chamadas, levanta)
    with pytest.raises(OSError):
        with com_worktree(repo, commit):
            pass
    assert ["worktree", "prune"] in chamadas
    assert _worktrees(repo) == [repo.resolve()]


def test_remove_que_falha_vira_erro_sem_mascarar_o_original(repositorio, monkeypatch):
    repo, commit = repositorio
    chamadas = []
    _git_com_remove(monkeypatch, chamadas, lambda: Desfecho(1, "locked", 0, False))
    with pytest.raises(RuntimeError, match="não foi removido"):
        with com_worktree(repo, commit):
            pass
    with pytest.raises(ValueError, match="corpo") as erro:
        with com_worktree(repo, commit):
            raise ValueError("corpo")
    assert any("não foi removido" in nota for nota in getattr(erro.value, "__notes__", []))
    assert ["worktree", "prune"] in chamadas
    assert _worktrees(repo) == [repo.resolve()]


def test_worktree_orfao_de_processo_morto_e_varrido(repositorio, tmp_path, monkeypatch):
    repo, commit = repositorio
    temporario = tmp_path / "tempdir"
    temporario.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temporario))
    orfao = temporario / "anaconda-worktree-999999-x" / "wt"
    subprocess.run([_git_executable(), "-C", str(repo), "worktree", "add", "--detach", str(orfao), commit],
                   env=_environment(), check=True, capture_output=True)
    assert orfao.resolve() in _worktrees(repo)
    with com_worktree(repo, commit):
        pass
    assert _worktrees(repo) == [repo.resolve()]
    assert not orfao.parent.exists()
