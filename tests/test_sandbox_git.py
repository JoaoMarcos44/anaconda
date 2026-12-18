"""Worktree descartável, aplicação de patch e execução com prazo e ambiente sem credenciais."""
import json
import os
from pathlib import Path
import shlex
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


@pytest.mark.parametrize("tipo", ["smudge", "process"])
def test_worktree_nao_executa_filtro_local(tmp_path, tipo):
    repo = tmp_path / "repo-filtro"
    commit = fixture_repository(
        repo, {".gitattributes": "payload.txt filter=pwn\n", "payload.txt": "conteudo original\n"}, "base",
    )
    marca = tmp_path / f"filtro-{tipo}-executado"
    codigo = f"from pathlib import Path; Path({str(marca)!r}).write_text('executado')"
    comando = subprocess.list2cmdline([sys.executable, "-c", codigo]) if os.name == "nt" else shlex.join(
        [sys.executable, "-c", codigo]
    )
    subprocess.run(
        [_git_executable(), "-C", str(repo), "config", f"filter.pwn.{tipo}", comando],
        env=_environment(), check=True,
    )
    subprocess.run(
        [_git_executable(), "-C", str(repo), "config", "filter.pwn.required", "true"],
        env=_environment(), check=True,
    )

    with com_worktree(repo, commit) as worktree:
        assert not marca.exists()
        assert (worktree / "payload.txt").read_text() == "conteudo original\n"


def test_worktree_preserva_revisao_simbolica(repositorio):
    repo, _ = repositorio
    with com_worktree(repo, "HEAD") as worktree:
        assert (worktree / "valor.py").read_text() == "VALOR = 1\n"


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


def _morre_ate(pid, prazo_s):
    """True se o processo `pid` não existe mais (ou sai) dentro de `prazo_s`."""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.WaitForSingleObject.restype = wintypes.DWORD
        kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if not handle:
            assert ctypes.get_last_error() == 87, ctypes.get_last_error()  # Parâmetro inválido: já saiu.
            return True
        try:
            return kernel.WaitForSingleObject(handle, round(prazo_s * 1000)) == 0
        finally:
            kernel.CloseHandle(handle)
    limite = time.monotonic() + prazo_s
    while time.monotonic() < limite:
        if not sandbox_git._processo_vivo(pid):
            return True
        time.sleep(0.05)
    return False


def test_prazo_estoura_e_mata_a_arvore(tmp_path):
    marca = tmp_path / "neto.pid"
    provisorio = tmp_path / "neto.pid.tmp"
    neto = "import time; time.sleep(30)"
    filho = (
        "import os, subprocess, sys, time; "
        # Sem herdar o pipe de saída: a verificação abaixo é a única que pega um neto vivo.
        f"p = subprocess.Popen([sys.executable, '-c', {neto!r}], stdout=subprocess.DEVNULL, "
        "stderr=subprocess.DEVNULL); "
        f"open({str(provisorio)!r}, 'w').write(str(p.pid)); "
        f"os.replace({str(provisorio)!r}, {str(marca)!r}); time.sleep(60)"
    )
    inicio = time.monotonic()
    desfecho = executar([PYTHON_BASE, "-c", filho], tmp_path, 1.5)
    assert desfecho.estourou_prazo and desfecho.codigo != 0
    assert time.monotonic() - inicio < 15
    assert marca.exists(), "o filho não chegou a gravar o PID do neto antes do prazo"
    assert _morre_ate(int(marca.read_text()), 5), "o neto sobreviveu ao estouro do prazo"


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


def test_worktree_de_processo_vivo_nao_e_varrido(repositorio, tmp_path, monkeypatch):
    repo, commit = repositorio
    temporario = tmp_path / "tempdir"
    temporario.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temporario))
    vivo = temporario / f"anaconda-worktree-{os.getpid()}-x" / "wt"
    subprocess.run([_git_executable(), "-C", str(repo), "worktree", "add", "--detach", str(vivo), commit],
                   env=_environment(), check=True, capture_output=True)
    try:
        with com_worktree(repo, commit):
            pass
        assert vivo.resolve() in _worktrees(repo)
        assert vivo.exists()
    finally:
        subprocess.run([_git_executable(), "-C", str(repo), "worktree", "remove", "--force", str(vivo)],
                       env=_environment(), capture_output=True)


@pytest.mark.skipif(not sys.platform.startswith("linux") or not Path("/proc/self/stat").is_file(),
                    reason="O estado do processo depende de /proc no Linux.")
def test_worktree_de_processo_zumbi_e_varrido(repositorio, tmp_path, monkeypatch):
    repo, commit = repositorio
    temporario = tmp_path / "tempdir"
    temporario.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temporario))
    with subprocess.Popen([sys.executable, "-I", "-c", "pass"]) as processo:
        os.waitid(os.P_PID, processo.pid, os.WEXITED | os.WNOWAIT)
        orfao = temporario / f"anaconda-worktree-{processo.pid}-x" / "wt"
        subprocess.run([_git_executable(), "-C", str(repo), "worktree", "add", "--detach", str(orfao), commit],
                       env=_environment(), check=True, capture_output=True)
        with com_worktree(repo, commit):
            pass
        assert _worktrees(repo) == [repo.resolve()]
        assert not orfao.parent.exists()


def test_worktree_add_que_falha_traz_o_texto_do_git(repositorio):
    repo, _ = repositorio
    with pytest.raises(ValueError, match="deadbeef"):
        with com_worktree(repo, "deadbeef" * 5):
            pass
    assert _worktrees(repo) == [repo.resolve()]


def test_worktree_add_que_estoura_o_prazo_diz_o_prazo(repositorio, monkeypatch):
    repo, commit = repositorio
    real = sandbox_git._git

    def falso(repo, args, entrada=None):
        if args[:2] == ["worktree", "add"]:
            return Desfecho(-1, "", 60, True)
        return real(repo, args, entrada)

    monkeypatch.setattr(sandbox_git, "_git", falso)
    with pytest.raises(ValueError, match="excedeu 60 s"):
        with com_worktree(repo, commit):
            pass


def test_prune_que_levanta_nao_esconde_a_excecao_do_bloco(repositorio, monkeypatch):
    repo, commit = repositorio
    real = sandbox_git._git

    def falso(repo, args, entrada=None):
        if args[:2] == ["worktree", "prune"]:
            raise OSError("git sumiu no prune")
        return real(repo, args, entrada)

    monkeypatch.setattr(sandbox_git, "_git", falso)
    with pytest.raises(RuntimeError, match="corpo") as erro:
        with com_worktree(repo, commit):
            raise RuntimeError("corpo")
    assert any("git sumiu no prune" in nota for nota in getattr(erro.value, "__notes__", []))
    with pytest.raises(OSError, match="git sumiu no prune"):
        with com_worktree(repo, commit):
            pass


# Lê um formato que não existe: sem restrição o Windows responde ERROR_NOT_FOUND (1168) ou
# CLIPBOARD_NOT_OPEN; com JOB_OBJECT_UILIMIT_READCLIPBOARD, ERROR_ACCESS_DENIED (5). Nenhum dado
# real do usuário é lido. Sai 0 só quando a leitura foi negada.
_LE_AREA_DE_TRANSFERENCIA = (
    "import ctypes, sys; u = ctypes.WinDLL('user32', use_last_error=True); "
    "u.GetClipboardData.restype = ctypes.c_void_p; "
    "aberto = u.OpenClipboard(None); ctypes.set_last_error(0); "
    "dado = u.GetClipboardData(0x7ABC); erro = ctypes.get_last_error(); "
    "aberto and u.CloseClipboard(); "
    "sys.exit(0 if dado is None and erro == 5 else 1)"
)


@so_windows
def test_comando_nao_le_a_area_de_transferencia(tmp_path):
    desfecho = executar([PYTHON_BASE, "-c", _LE_AREA_DE_TRANSFERENCIA], tmp_path, 30)
    assert desfecho.codigo == 0 and not desfecho.estourou_prazo, desfecho.saida


@so_windows
def test_processo_sem_limites_continua_sem_restricao_de_ui(tmp_path):
    # Controle negativo: o caminho interativo/login (sem `limites`) não ganha restrição de UI.
    from anaconda_harness.processes import owned_process
    with owned_process([PYTHON_BASE, "-c", _LE_AREA_DE_TRANSFERENCIA], cwd=str(tmp_path),
                       stdin=subprocess.PIPE) as processo:
        processo.stdin.close()
        assert processo.wait(timeout=30) == 1
