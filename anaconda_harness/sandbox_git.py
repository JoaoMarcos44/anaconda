"""Validate a patch in a disposable Git worktree with a bounded, credential-free command."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import os
from pathlib import Path
import subprocess
from threading import Thread
import time
from typing import Iterator, Mapping

from .processes import owned_process, temporary_workdir
from .snapshot import _environment, _git_executable


TETO_SAIDA = 64_000
PRAZO_GIT_S = 60.0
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


@contextmanager
def com_worktree(repo: Path, commit: str) -> Iterator[Path]:
    if not commit or commit.startswith("-"):
        raise ValueError("Commit inválido para o worktree descartável.")
    with temporary_workdir(prefix="anaconda-worktree-") as base:
        destino = Path(base) / "wt"
        try:
            criado = _git(repo, ["worktree", "add", "--detach", str(destino), commit])
            if criado.codigo != 0:
                raise ValueError("O Git não criou o worktree descartável.")
            yield destino
        finally:
            _git(repo, ["worktree", "remove", "--force", str(destino)])
            _git(repo, ["worktree", "prune"])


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


def executar(cmd: list[str], cwd: Path, prazo_s: float) -> Desfecho:
    inicio = time.monotonic()
    partes: list[bytes] = []
    with temporary_workdir(prefix="anaconda-sandbox-tmp-") as temporario:
        ambiente = ambiente_minimo(os.environ, temporario)
        with owned_process(list(cmd), cwd=str(cwd), env=ambiente, stdin=subprocess.PIPE,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as processo:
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
