"""Validate a proposed unified diff before it ever reaches git apply."""
from __future__ import annotations

import ast
from dataclasses import dataclass
from functools import cache
import hashlib
import json
from pathlib import Path
import re
import sys
import textwrap

from .snapshot import _secret

_NULO = "/dev/null"
_MODOS_EXISTENTES = frozenset({"100644", "100755"})
_HUNK = re.compile(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(?: .*)?\Z")
_INDEX = re.compile(r"index [0-9a-f]+\.\.[0-9a-f]+(?: (\d{6}))?\Z")
_SUPRESSAO = re.compile(r"#\s*noqa|pytest\.skip|pytest\.mark\.skip|xfail|unittest\.skip", re.IGNORECASE)
_PROIBIDOS = ("old mode ", "new mode ", "similarity index ", "dissimilarity index ", "rename from ",
              "rename to ", "copy from ", "copy to ", "Binary files ", "GIT binary patch")
_MARCA_CONTRATO = "CONTRATO-ALTERADO"
_REVISAO = "revisão humana obrigatória"
_SOMBREAVEIS = frozenset(sys.stdlib_module_names) | {
    "pytest", "_pytest", "pluggy", "anaconda_harness", "sitecustomize", "usercustomize"}
# Tripwire de saída forçada por AST, em todo .py tocado (teste ou fonte): resolve imports/aliases e barra
# os/nt/posix._exit|kill|killpg|abort|exec*|spawn*, signal.raise_signal|pthread_kill|alarm|setitimer,
# ctypes/subprocess/atexit e sys.exit/SystemExit/exit/quit/pytest.exit. Continua HEURÍSTICO: getattr com
# string montada, __import__/importlib, eval/exec, aliases por atribuição e escopo (mapa de aliases é plano)
# escapam; a defesa estrutural exigiria isolar o processo do candidato.
_MODULOS_PROCESSO = frozenset({"os", "nt", "posix"})
_FUNCOES_PROCESSO = frozenset({"_exit", "kill", "killpg", "abort"})
_SINAIS = frozenset({"raise_signal", "pthread_kill", "alarm", "setitimer"})
_MODULOS_BARRADOS = frozenset({"ctypes", "_ctypes", "subprocess", "atexit"})
_SAIDAS = frozenset({"sys.exit", "builtins.SystemExit", "builtins.exit", "builtins.quit", "pytest.exit",
                     "_pytest.outcomes.exit"})
# Tripwire heurístico e contornável (getattr, strings montadas): o candidato roda no mesmo
# processo do avaliador, e a defesa estrutural exigiria mudar o avaliador protegido.
_INTROSPECCAO = re.compile(
    r"sys\._getframe|\binspect\.(stack|currentframe|getouterframes|getframeinfo|trace)\b|\.f_back\b"
    r"|\.f_locals\b|\.f_globals\b|\bgc\.get_(objects|referrers|referents)\b|(?i:gabarito)|MANIFESTO"
    r"|sys\.modules\s*\[\s*['\"]__main__|\bsys\.argv\b|\bctypes\b")
_CABECALHO_DIFF = ("diff --git ", "index ", "--- ", "+++ ", "@@")


@dataclass(frozen=True)
class Limites:
    max_arquivos: int = 6
    max_linhas: int = 300


@dataclass(frozen=True)
class Validacao:
    aceito: bool
    motivos: tuple[str, ...]
    arquivos: tuple[str, ...]
    linhas_adicionadas: int
    linhas_removidas: int
    sha256: str


@dataclass(frozen=True)
class _Arquivo:
    caminho: str
    novo: bool
    apagado: bool
    adicionadas: tuple[str, ...]
    removidas: int
    trechos: tuple[tuple[int, tuple[str, ...], frozenset[int]], ...] = ()  # (início novo, pós-imagem, linhas +)


class _DiffInvalido(ValueError):
    pass


@cache
def protegidos() -> tuple[str, ...]:
    dados = json.loads(Path(__file__).with_name("rsi_protegidos.json").read_text("utf-8"))
    return tuple(dados["protegidos"])


def _regex_glob(padrao: str) -> re.Pattern:
    partes = re.split(r"(\*\*/|\*\*|\*|\?)", padrao.casefold())
    traducao = {"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*", "?": "[^/]"}
    return re.compile("".join(traducao.get(p, re.escape(p)) for p in partes) + r"\Z")


@cache
def _regexes() -> tuple[re.Pattern, ...]:
    return tuple(map(_regex_glob, protegidos()))


def _protegido(caminho: str) -> bool:
    return any(r.match(caminho.casefold()) for r in _regexes())


def _caminho_git(linha: str) -> str:
    resto = linha[len("diff --git "):]
    meio = len(resto) - 5
    caminho = resto[2:2 + meio // 2] if meio > 0 and meio % 2 == 0 else ""
    if resto != f"a/{caminho} b/{caminho}":
        raise _DiffInvalido(f"renomeação ou cabeçalho diff --git inválido: {linha!r}")
    return caminho


def _cabecalhos(linhas: list[str], i: int) -> tuple[int, bool, bool]:
    novo = apagado = False
    while i < len(linhas) and not linhas[i].startswith(("--- ", "diff --git ", "@@")):
        linha = linhas[i]
        if linha.startswith(_PROIBIDOS):
            raise _DiffInvalido(f"mudança de modo, renomeação, cópia ou binário recusada: {linha!r}")
        if linha.startswith("new file mode "):
            if linha != "new file mode 100644":
                raise _DiffInvalido(f"modo de arquivo novo recusado: {linha!r}")
            novo = True
        elif linha.startswith("deleted file mode "):
            if linha[len("deleted file mode "):] not in _MODOS_EXISTENTES:
                raise _DiffInvalido(f"modo de arquivo apagado recusado: {linha!r}")
            apagado = True
        elif m := _INDEX.match(linha):
            if m[1] is not None and m[1] not in _MODOS_EXISTENTES:
                raise _DiffInvalido(f"modo recusado (symlink/submódulo): {linha!r}")
        else:
            raise _DiffInvalido(f"cabeçalho desconhecido: {linha!r}")
        i += 1
    return i, novo, apagado


def _marcadores(linhas: list[str], i: int, caminho: str, novo: bool, apagado: bool) -> int:
    if i >= len(linhas) or not linhas[i].startswith("--- "):
        return i
    antes = _NULO if novo else f"a/{caminho}"
    depois = _NULO if apagado else f"b/{caminho}"
    if linhas[i] != f"--- {antes}" or i + 1 >= len(linhas) or linhas[i + 1] != f"+++ {depois}":
        raise _DiffInvalido(f"cabeçalho ---/+++ não confere com {caminho}")
    return i + 2


def _hunk(linhas: list[str], i: int) -> tuple[int, list[str], int, tuple]:
    m = _HUNK.match(linhas[i])
    if not m:
        raise _DiffInvalido(f"hunk inválido: {linhas[i]!r}")
    velhas = int(m[2]) if m[2] is not None else 1
    novas = int(m[4]) if m[4] is not None else 1
    adicionadas, removidas, pos, numeros = [], 0, [], set()
    i += 1
    while velhas or novas:
        if i >= len(linhas):
            raise _DiffInvalido("hunk incompleto")
        linha = linhas[i]
        sinal = linha[:1]
        if sinal in (" ", "") and velhas and novas:
            velhas, novas = velhas - 1, novas - 1
            pos.append(linha[1:])
        elif sinal == "-" and velhas:
            velhas, removidas = velhas - 1, removidas + 1
        elif sinal == "+" and novas:
            novas = novas - 1
            adicionadas.append(linha[1:])
            numeros.add(int(m[3]) + len(pos))
            pos.append(linha[1:])
        elif sinal != "\\":
            raise _DiffInvalido(f"hunk inválido: linha {linha!r}")
        i += 1
    while i < len(linhas) and linhas[i].startswith("\\"):
        i += 1
    return i, adicionadas, removidas, (int(m[3]), tuple(pos), frozenset(numeros))


def _bloco(linhas: list[str], i: int) -> tuple[int, _Arquivo]:
    caminho = _caminho_git(linhas[i])
    i, novo, apagado = _cabecalhos(linhas, i + 1)
    i = _marcadores(linhas, i, caminho, novo, apagado)
    adicionadas, removidas, trechos = [], 0, []
    while i < len(linhas) and linhas[i].startswith("@@"):
        i, mais, menos, trecho = _hunk(linhas, i)
        adicionadas += mais
        removidas += menos
        trechos.append(trecho)
    if not trechos and not novo and not apagado:
        raise _DiffInvalido(f"bloco sem alteração: {caminho}")
    return i, _Arquivo(caminho, novo, apagado, tuple(adicionadas), removidas, tuple(trechos))


def _analisar(diff: str) -> list[_Arquivo]:
    linhas = diff.split("\n")
    if linhas[-1] == "":
        linhas.pop()
    arquivos, i = [], 0
    while i < len(linhas):
        if not linhas[i].startswith("diff --git "):
            raise _DiffInvalido(f"linha fora de bloco diff --git: {linhas[i]!r}")
        i, arquivo = _bloco(linhas, i)
        arquivos.append(arquivo)
    return arquivos


def _caminho_invalido(caminho: str) -> str | None:
    partes = caminho.split("/")
    if (not caminho or caminho.startswith("/") or any(c in caminho for c in '\\:"')
            or any(ord(c) < 32 or ord(c) == 127 for c in caminho)
            or any(p in ("", ".", "..") or p.endswith((".", " ")) for p in partes)):
        return f"caminho inválido: {caminho!r}"
    if ".git" in (p.casefold() for p in partes):
        return f"caminho dentro de .git recusado: {caminho}"
    if _secret(partes):
        return f"nome de segredo recusado: {caminho}"
    return None


def _pai_presente(caminho: str, inventario: frozenset[str]) -> bool:
    pai = caminho.rpartition("/")[0]
    return not pai or any(item.startswith(pai + "/") for item in inventario)


def _motivos_arquivo(arquivo: _Arquivo, inventario: frozenset[str], politica, contrato: bool) -> list[str]:
    caminho = arquivo.caminho
    if invalido := _caminho_invalido(caminho):
        return [invalido]
    motivos = []
    if not politica.includes(caminho):
        motivos.append(f"fora da política de escopo: {caminho}")
    if _protegido(caminho):
        motivos.append(f"arquivo protegido: {caminho}")
    if arquivo.novo and caminho in inventario:
        motivos.append(f"arquivo novo já existe no inventário: {caminho}")
    elif arquivo.novo and not _pai_presente(caminho, inventario):
        motivos.append(f"diretório pai ausente do inventário: {caminho}")
    elif not arquivo.novo and caminho not in inventario:
        motivos.append(f"arquivo fora do inventário: {caminho}")
    if caminho.startswith("tests/") and not arquivo.novo and caminho in inventario:
        motivos.append(f"{_REVISAO}: teste existente com marca {_MARCA_CONTRATO}: {caminho}"
                       if contrato else f"teste existente não pode ser alterado: {caminho}")
    if arquivo.novo and caminho.rpartition("/")[2] == "conftest.py":
        motivos.append(f"{_REVISAO}: conftest.py novo: {caminho}")
    motivos += [f"supressão adicionada recusada em {caminho}: {linha.strip()!r}"
                for linha in arquivo.adicionadas if _SUPRESSAO.search(linha)]
    if arquivo.novo and (sombra := _sombreia(caminho)):
        motivos.append(sombra)
    return motivos + _motivos_conteudo(caminho, arquivo.adicionadas) + _motivos_trechos(arquivo)


def _sombreia(caminho: str) -> str | None:
    pai, _, nome = caminho.rpartition("/")
    if not nome.endswith(".py"):
        return None
    if not pai or (pai == "tests" and nome[:-3] in _SOMBREAVEIS):
        return f"módulo .py novo na raiz ou em tests/ recusado (pode sombrear stdlib/pytest): {caminho}"
    return None


def _motivos_conteudo(caminho: str, adicionadas: tuple[str, ...]) -> list[str]:
    if caminho.startswith("tests/"):
        return []
    return [f"{_REVISAO}: introspecção/acesso ao oráculo em {caminho}: {linha.strip()!r}"
            for linha in adicionadas if _INTROSPECCAO.search(linha)]


def _perigoso(nome: str) -> bool:
    modulo, _, attr = nome.rpartition(".")
    if nome.split(".")[0] in _MODULOS_BARRADOS or nome in _SAIDAS:
        return True
    if modulo in _MODULOS_PROCESSO and (attr in _FUNCOES_PROCESSO or attr.startswith(("exec", "spawn"))):
        return True
    if attr == "*" and modulo in _MODULOS_PROCESSO | {"signal", "sys"}:
        return True
    return modulo == "signal" and attr in _SINAIS


def _apelidos(arvore: ast.AST) -> dict[str, str]:
    nomes = {}
    for no in ast.walk(arvore):
        if isinstance(no, ast.Import):
            for a in no.names:
                nomes[a.asname or a.name.split(".")[0]] = a.name if a.asname else a.name.split(".")[0]
        elif isinstance(no, ast.ImportFrom) and not no.level:
            for a in no.names:
                nomes[a.asname or a.name] = f"{no.module}.{a.name}"
    return nomes


def _nome(no: ast.AST, apelidos: dict[str, str]) -> str | None:
    if isinstance(no, ast.Name):
        return apelidos.get(no.id, f"builtins.{no.id}")
    if isinstance(no, ast.Attribute) and (base := _nome(no.value, apelidos)):
        return f"{base}.{no.attr}"
    return None


def _nomes_do_no(no: ast.AST, apelidos: dict[str, str]) -> list[str]:
    if isinstance(no, ast.Import):
        return [a.name for a in no.names]
    if isinstance(no, ast.ImportFrom):
        return [] if no.level else [f"{no.module}.{a.name}" for a in no.names]
    if (isinstance(no, ast.Name) and isinstance(no.ctx, ast.Load)) or isinstance(no, ast.Attribute):
        return [n] if (n := _nome(no, apelidos)) else []
    return []


def _motivos_ast(caminho: str, texto: str, linhas: frozenset[int] | None, estrito: bool) -> list[str]:
    """Achados só em nós que tocam `linhas` (None = arquivo todo); aliases vêm do arquivo inteiro."""
    try:
        arvore = ast.parse(texto)
    except (SyntaxError, ValueError):
        return [f"arquivo .py não parseia: {caminho}"] if estrito else []
    apelidos, achados = _apelidos(arvore), set()
    for no in ast.walk(arvore):
        inicio = getattr(no, "lineno", None)
        if inicio is None or (linhas is not None and linhas.isdisjoint(range(inicio, (no.end_lineno or inicio) + 1))):
            continue
        achados.update(n for n in _nomes_do_no(no, apelidos) if _perigoso(n))
    return [f"saída forçada do processo recusada em {caminho}: {n}" for n in sorted(achados)]


def _motivos_trechos(arquivo: _Arquivo) -> list[str]:
    """Antes do apply: .py novo é analisado inteiro (e precisa parsear); trecho editado só se parsear isolado."""
    if not arquivo.caminho.endswith(".py") or arquivo.apagado:
        return []
    if arquivo.novo:
        texto = "\n".join(linha for _, pos, _ in arquivo.trechos for linha in pos)
        return _motivos_ast(arquivo.caminho, texto, None, True)
    motivos = []
    for inicio, pos, numeros in arquivo.trechos:
        relativas = frozenset(n - inicio + 1 for n in numeros)
        motivos += _motivos_ast(arquivo.caminho, textwrap.dedent("\n".join(pos)), relativas, False)
    return motivos


def motivos_aplicado(worktree: Path, diff: str) -> list[str]:
    """Depois do apply no worktree descartável: AST do arquivo .py inteiro, achados só nas linhas adicionadas."""
    try:
        arquivos = _analisar(diff)
    except _DiffInvalido as exc:
        return [str(exc)]
    motivos = []
    for arquivo in arquivos:
        if not arquivo.caminho.endswith(".py") or arquivo.apagado:
            continue
        try:
            texto = (worktree / arquivo.caminho).read_text("utf-8")
        except (OSError, UnicodeDecodeError):
            motivos.append(f"arquivo .py não parseia: {arquivo.caminho}")
            continue
        numeros = frozenset().union(*(n for _, _, n in arquivo.trechos))
        motivos += _motivos_ast(arquivo.caminho, texto, numeros, True)
    return motivos


def _como_conjunto(inventario) -> frozenset[str]:
    return frozenset(getattr(inventario, "entries", inventario))


def _quebra_escondida(linha: str) -> str:
    """The first character Python treats as a line break in ``linha``, besides one final CR (CRLF files); else ''."""
    corpo = linha[:-1] if linha.endswith("\r") else linha
    return next((char for char in corpo if len(f"x{char}x".splitlines()) > 1), "")


def validar_patch(diff: str, inventario, politica, limites: Limites = Limites()) -> Validacao:
    """Pure check of a unified git diff; any reason in motivos means rejection."""
    sha256 = hashlib.sha256(diff.encode("utf-8")).hexdigest()
    if not diff.strip():
        return Validacao(False, ("diff vazio",), (), 0, 0, sha256)
    if any(linha.startswith(_CABECALHO_DIFF) and linha.endswith("\r") for linha in diff.split("\n")):
        return Validacao(False, ("diff com fim de linha CRLF recusado; envie com LF",), (), 0, 0, sha256)
    escondida = next(((numero, char) for numero, linha in enumerate(diff.split("\n"), 1)
                      if (char := _quebra_escondida(linha))), None)
    if escondida:
        numero, char = escondida
        return Validacao(False, (f"quebra de linha escondida ({char!r} na linha {numero} do diff): o Python a lê "
                                 "como linha nova, mas a revisão mostraria uma linha só; remova o caractere",),
                         (), 0, 0, sha256)
    try:
        arquivos = _analisar(diff)
    except _DiffInvalido as exc:
        return Validacao(False, (str(exc),), (), 0, 0, sha256)
    caminhos = tuple(a.caminho for a in arquivos)
    adicionadas = sum(len(a.adicionadas) for a in arquivos)
    removidas = sum(a.removidas for a in arquivos)
    motivos = []
    if len(set(caminhos)) != len(caminhos):
        motivos.append("arquivo repetido no diff")
    if len(caminhos) > limites.max_arquivos:
        motivos.append(f"arquivos demais: {len(caminhos)} > {limites.max_arquivos}")
    if adicionadas + removidas > limites.max_linhas:
        motivos.append(f"linhas alteradas demais: {adicionadas + removidas} > {limites.max_linhas}")
    conjunto, contrato = _como_conjunto(inventario), _MARCA_CONTRATO in diff
    for arquivo in arquivos:
        motivos += _motivos_arquivo(arquivo, conjunto, politica, contrato)
    return Validacao(not motivos, tuple(motivos), caminhos, adicionadas, removidas, sha256)
