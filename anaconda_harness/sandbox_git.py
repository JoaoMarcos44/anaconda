"""Validate a patch in a disposable Git worktree with a bounded, credential-free command."""
from __future__ import annotations

from contextlib import contextmanager
import ctypes
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from threading import Thread
import time
from typing import Iterator, Mapping
import warnings

from .processes import LimitesProcesso, owned_process, temporary_workdir
from .snapshot import _environment, _git_executable


TETO_SAIDA = 64_000
PRAZO_GIT_S = 60.0
# Tetos padrão do Job Object (Windows); `executar` aceita outros por parâmetro.
# Medido (Windows, Python 3.14, 2026-12-09) com `python -m pytest -q -p no:cacheprovider
# tests/test_sandbox_git.py` via `executar`: passa com 128 MiB e falha com 96 MiB; passa com
# 7 processos e falha com 6. Os padrões abaixo dão folga de ~16x (RAM) e ~4x (processos)
# para suítes maiores; a suíte inteira não foi medida, por isso os tetos são parâmetros.
# RAM: soma da memória comprometida de todos os processos do job.
TETO_RAM_SANDBOX = 2 * 2**30
# Processos: 1 vaga para o launcher `python -I -S windows_job.py`; cada python do .venv no
# Windows é um redirecionador que abre o interpretador base, então ocupa 2 vagas.
VAGAS_POR_PYTHON_VENV = 2
PYTHONS_SIMULTANEOS = 15
MAX_PROCESSOS_SANDBOX = 1 + VAGAS_POR_PYTHON_VENV * PYTHONS_SIMULTANEOS
_PREFIXO_WORKTREE = "anaconda-worktree-"
_ORFAO = re.compile(r"anaconda-worktree-(\d+)-")
_MARCA_TRUNCADA = "\n[saída truncada]\n"
_NOMES_PERMITIDOS = frozenset({"PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "LANG", "LC_ALL", "TZ"})
_TRECHOS_PROIBIDOS = ("TOKEN", "KEY", "SECRET", "PASSWORD")
_PREFIXOS_PROIBIDOS = ("GH_", "GITHUB_", "OPENAI_", "ANTHROPIC_")


@dataclass(frozen=True)
class Desfecho:
    codigo: int
    saida: str
    tempo: float
    estourou_prazo: bool


def _proibido(nome: str) -> bool:
    maiusculo = nome.upper()
    return any(t in maiusculo for t in _TRECHOS_PROIBIDOS) or maiusculo.startswith(_PREFIXOS_PROIBIDOS)


def ambiente_minimo(origem: Mapping[str, str], temporario: str) -> dict[str, str]:
    ambiente = {
        nome: valor for nome, valor in origem.items()
        if nome.upper() in _NOMES_PERMITIDOS and not _proibido(nome)
    }
    ambiente.update(TEMP=temporario, TMP=temporario, TMPDIR=temporario)
    # Sem perfil do usuário e com hash fixo: ruído de ordem de set/dict não vira "melhora".
    ambiente.update(
        HOME=temporario, USERPROFILE=temporario, PYTHONNOUSERSITE="1", PYTHONHASHSEED="0",
        GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0",
    )
    return ambiente


def _git(repo: Path, args: list[str], entrada: bytes | None = None) -> Desfecho:
    inicio = time.monotonic()
    try:
        resultado = subprocess.run(
            [_git_executable(), "-c", "core.hooksPath=", "-C", str(repo), *args],
            input=entrada, env=_environment(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            timeout=PRAZO_GIT_S,
        )
    except subprocess.TimeoutExpired:
        return Desfecho(-1, "", time.monotonic() - inicio, True)
    saida = resultado.stdout.decode("utf-8", errors="replace")[:TETO_SAIDA]
    return Desfecho(resultado.returncode, saida, time.monotonic() - inicio, False)


def _processo_vivo(pid: int) -> bool:
    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        if sys.platform.startswith("linux"):
            try:
                # Um zumbi ainda responde a kill(pid, 0), mas não usa mais o worktree.
                estado = Path(f"/proc/{pid}/stat").read_bytes().rpartition(b") ")[2]
                return not estado.startswith((b"Z ", b"X "))
            except OSError:
                pass  # /proc pode não estar montado ou acessível.
        return True
    # Nunca os.kill(pid, 0) no Windows: lá ele termina o processo.
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ctypes.get_last_error() != 87  # Parâmetro inválido: morto; acesso negado: vivo.
    try:
        codigo = wintypes.DWORD()
        if not kernel.GetExitCodeProcess(handle, ctypes.byref(codigo)):
            return True
        return codigo.value == 259  # STILL_ACTIVE
    finally:
        kernel.CloseHandle(handle)


def _varrer_orfaos(repo: Path) -> None:
    """Remove worktrees descartáveis deixados por um processo que morreu sem limpar."""
    listagem = _git(repo, ["worktree", "list", "--porcelain"])
    if listagem.codigo != 0 or listagem.estourou_prazo:
        warnings.warn("Não foi possível listar worktrees para varrer órfãos.", RuntimeWarning, stacklevel=3)
        return
    raiz_temp = Path(tempfile.gettempdir()).resolve()
    varreu = False
    for linha in listagem.saida.splitlines():
        if not linha.startswith("worktree "):
            continue
        caminho = Path(linha[len("worktree "):]).resolve()
        pai = caminho.parent
        casado = _ORFAO.match(pai.name)
        if pai.parent != raiz_temp or not casado:
            continue
        pid = int(casado.group(1))
        if pid == os.getpid() or _processo_vivo(pid):
            continue
        varreu = True
        if caminho.exists():
            removido = _git(repo, ["worktree", "remove", "--force", str(caminho)])
            if removido.codigo != 0 or removido.estourou_prazo:
                warnings.warn(f"Worktree órfão não foi removido: {caminho}", RuntimeWarning, stacklevel=3)
        try:
            shutil.rmtree(pai)
        except FileNotFoundError:
            pass
        except OSError as exc:
            warnings.warn(f"Pasta de worktree órfão não foi apagada: {pai} ({exc})", RuntimeWarning, stacklevel=3)
    if varreu:
        _git(repo, ["worktree", "prune"])


def _remover_worktree(repo: Path, destino: Path) -> None:
    em_curso = sys.exc_info()[1]
    try:
        removido = _git(repo, ["worktree", "remove", "--force", str(destino)])
    except OSError as exc:
        if em_curso is None:
            raise
        em_curso.add_note(f"Worktree descartável não foi removido: {exc}")
        return
    if removido.codigo != 0 or removido.estourou_prazo:
        mensagem = f"Worktree descartável não foi removido: {removido.saida.strip()[:500]}"
        if em_curso is None:
            raise RuntimeError(mensagem)
        em_curso.add_note(mensagem)


def _materializar_commit(repo: Path, destino: Path, commit: str, base: Path) -> None:
    """Checkout via metadados limpos, compartilhando somente os objetos do repositório."""
    resolvido = _git(destino, ["rev-parse", "--verify", "HEAD^{commit}"])
    formato = _git(repo, ["rev-parse", "--show-object-format"])
    comum = _git(repo, ["rev-parse", "--git-common-dir"])
    if any(r.codigo != 0 or r.estourou_prazo for r in (resolvido, formato, comum)):
        raise ValueError("O Git não localizou os objetos do commit descartável.")
    oid = resolvido.saida.strip()
    diretorio_comum = Path(comum.saida.strip())
    if not diretorio_comum.is_absolute():
        diretorio_comum = repo / diretorio_comum

    isolado = base / "materializador"
    iniciado = _git(base, [
        "init", "--quiet", "--template=", f"--object-format={formato.saida.strip()}", str(isolado),
    ])
    if iniciado.codigo != 0 or iniciado.estourou_prazo:
        raise ValueError("O Git não criou os metadados isolados do worktree descartável.")
    alternativas = isolado / ".git" / "objects" / "info" / "alternates"
    # O formato aceita caminhos C-quoted; JSON produz a mesma representação para estes caracteres.
    caminho_objetos = str((diretorio_comum / "objects").resolve())
    alternativas.write_text(json.dumps(caminho_objetos, ensure_ascii=False) + "\n", encoding="utf-8")

    extraido = _git(isolado, ["--work-tree", str(destino), "checkout", "--detach", "--force", oid])
    if extraido.codigo != 0 or extraido.estourou_prazo:
        raise ValueError("O Git não materializou o commit no worktree descartável.")
    # `git apply` usa o índice do worktree vinculado; read-tree não extrai blobs nem executa filtros.
    indexado = _git(destino, ["read-tree", "--reset", oid])
    if indexado.codigo != 0 or indexado.estourou_prazo:
        raise ValueError("O Git não preparou o índice do worktree descartável.")


@contextmanager
def com_worktree(repo: Path, commit: str) -> Iterator[Path]:
    if not commit or commit.startswith("-"):
        raise ValueError("Commit inválido para o worktree descartável.")
    _varrer_orfaos(repo)
    try:
        with temporary_workdir(prefix=f"{_PREFIXO_WORKTREE}{os.getpid()}-") as base:
            destino = Path(base) / "wt"
            try:
                criado = _git(repo, ["worktree", "add", "--no-checkout", "--detach", str(destino), commit])
                if criado.codigo != 0:
                    motivo = f"excedeu {PRAZO_GIT_S:g} s" if criado.estourou_prazo else criado.saida.strip()[-300:]
                    raise ValueError(f"O Git não criou o worktree descartável: {motivo}")
                _materializar_commit(repo, destino, commit, Path(base))
                yield destino
            finally:
                _remover_worktree(repo, destino)
    finally:
        # Depois de apagar a pasta, o prune também limpa .git/worktrees de uma remoção que falhou.
        em_curso = sys.exc_info()[1]
        try:
            _git(repo, ["worktree", "prune"])
        except OSError as exc:
            if em_curso is None:
                raise
            em_curso.add_note(f"git worktree prune falhou: {exc}")


def aplicar_patch(worktree: Path, diff: str) -> Desfecho:
    dados = diff.encode("utf-8")
    verificado = _git(worktree, ["apply", "--check", "-"], dados)
    if verificado.codigo != 0 or verificado.estourou_prazo:
        return verificado
    return _git(worktree, ["apply", "-"], dados)


def _ler_limitado(fluxo, partes: list[bytes]) -> None:
    lidos = 0
    while bloco := fluxo.read(65536):
        if lidos < TETO_SAIDA:
            partes.append(bloco[:TETO_SAIDA - lidos])
        lidos += len(bloco)
    if lidos > TETO_SAIDA:
        partes.append(_MARCA_TRUNCADA.encode())


def executar(cmd: list[str], cwd: Path, prazo_s: float, *, teto_ram: int = TETO_RAM_SANDBOX,
             max_processos: int = MAX_PROCESSOS_SANDBOX) -> Desfecho:
    inicio = time.monotonic()
    partes: list[bytes] = []
    with temporary_workdir(prefix="anaconda-sandbox-tmp-") as temporario:
        ambiente = ambiente_minimo(os.environ, temporario)
        limites = LimitesProcesso(teto_ram, max_processos)
        with owned_process(list(cmd), cwd=str(cwd), env=ambiente, stdin=subprocess.PIPE,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, limites=limites) as processo:
            processo.stdin.close()
            leitor = Thread(target=_ler_limitado, args=(processo.stdout, partes), daemon=True)
            leitor.start()
            try:
                codigo, estourou = processo.wait(timeout=prazo_s), False
            except subprocess.TimeoutExpired:
                codigo, estourou = -1, True
        leitor.join(timeout=5)
    saida = b"".join(partes).decode("utf-8", errors="replace")
    return Desfecho(codigo, saida, time.monotonic() - inicio, estourou)
