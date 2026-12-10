"""Lentes por família de falha: seleção local por sinais e foco limitado para o prompt.

A seleção é pura: recebe textos já filtrados por policy.includes/read_inventory e
não lê disco nem rede. As lentes orientam a revisão estática; o que só se confirma
em execução vira hipótese em texto para um humano, nunca comando.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import json
from pathlib import Path, PurePosixPath
import re
from typing import Iterable

ARQUIVO = Path(__file__).with_name("lenses.json").resolve()
ORCAMENTO_PADRAO_BYTES = 8192
ORCAMENTO_INDICE_BYTES = 1200
MAX_LINHA = 4096
MAX_JUNTAR = 12
MAX_RESUMO = 160
PROFUNDIDADE_WRAPPER = 2
LINGUAGENS = {
    ".py": "python", ".pyi": "python", ".java": "java", ".rs": "rust", ".go": "go",
    **dict.fromkeys((".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs"), "typescript"),
}
PAPEIS = ("source", "sink", "guard", "impact", "preconditions")
_CHAVES = {"id", "titulo", "resumo", "prioridade", "cwes", "checklist", "controles", "hipoteses_humanas", "sinais"}
_PROIBIDO = re.compile(
    r"https?://|\b(?:curl|wget|powershell|bash|subprocess|execute|executar|execute-o|rode|rodar|run|"
    r"envie|enviar|dispare|disparar|conecte|payload|exploit)\b", re.IGNORECASE)
_ID = re.compile(r"[a-z][a-z_]{1,39}")
_CWE = re.compile(r"(?:CWE-)?([1-9][0-9]{0,4})", re.IGNORECASE)
_CABECALHO = ("Lentes de classe de falha (somente leitura estática do texto fornecido; "
              "cite cada etapa ou registre a lacuna):")
_CABECALHO_INDICE = ("Índice de lentes (nenhum sinal específico encontrado; consulte só se o texto "
                     "sugerir a família):")
_DEFINICOES = {
    "python": (re.compile(r"^(\s*)(?:async\s+)?def\s+(\w+)\s*\("),),
    "go": (re.compile(r"^()\s*func\s+(?:\([^)]*\)\s*)?(\w+)\s*[\[(]"),),
    "rust": (re.compile(r"^()\s*(?:pub(?:\([^)]*\))?\s+)?(?:const\s+)?(?:async\s+)?(?:unsafe\s+)?fn\s+(\w+)"),),
    "typescript": (
        re.compile(r"^()\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s*\*?\s*(\w+)\s*[<(]"),
        re.compile(r"^()\s*(?:export\s+)?(?:const|let|var)\s+(\w+)\s*(?::[^=]+)?=\s*(?:async\s+)?"
                   r"(?:function\b|\([^)]*\)\s*(?::[^=]+)?=>|\w+\s*=>)"),
        re.compile(r"^()\s*(?:(?:public|private|protected|static|async|readonly)\s+)*(\w+)\s*\([^)]*\)\s*"
                   r"(?::\s*[^{=]+)?\{\s*$"),
    ),
    "java": (re.compile(r"^()\s*(?:[\w<>\[\],.?@]+\s+)+(\w+)\s*\([^;{]*\)?\s*(?:throws\s+[\w.,\s]+)?(?:\{.*\}|\{)?\s*$"),),
}
_RESERVADAS = {"if", "for", "while", "switch", "catch", "return", "function", "new", "else", "main", "init",
               "__init__", "do", "try", "with", "match", "loop", "fn", "func", "def", "class", "struct", "impl"}


@dataclass(frozen=True)
class Item:
    papel: str
    texto: str


@dataclass(frozen=True)
class Lente:
    id: str
    titulo: str
    resumo: str
    prioridade: int
    cwes: tuple[int, ...]
    checklist: tuple[Item, ...]
    controles: tuple[str, ...]
    hipoteses_humanas: tuple[str, ...]
    fontes: tuple[tuple[str, tuple[re.Pattern, ...]], ...]
    sinks: tuple[tuple[str, tuple[re.Pattern, ...]], ...]
    compostos: tuple[tuple[str, tuple[tuple[re.Pattern, re.Pattern], ...]], ...] = ()


@dataclass(frozen=True)
class Sinal:
    caminho: str
    linha: int
    papel: str


@dataclass(frozen=True)
class Selecao:
    lentes: tuple[Lente, ...]
    sinais_por_lente: dict[str, tuple[Sinal, ...]]
    omitidas: tuple[str, ...]
    indice: bool = False


def _exigir(condicao: bool, mensagem: str) -> None:
    if not condicao:
        raise ValueError("lenses.json inválido: " + mensagem)


def _textos(valor, campo: str) -> tuple[str, ...]:
    _exigir(isinstance(valor, list) and valor and all(isinstance(t, str) and t.strip() for t in valor),
            f"{campo} deve ser lista não vazia de textos")
    for texto in valor:
        _exigir(not _PROIBIDO.search(texto), f"{campo} contém instrução de execução ou rede")
    return tuple(valor)


def _padroes(valor, campo: str, vazio_ok: bool) -> tuple[re.Pattern, ...]:
    _exigir(isinstance(valor, list) and (vazio_ok or valor) and all(isinstance(p, str) and p for p in valor),
            f"{campo} deve ser lista de regex")
    try:
        return tuple(re.compile(p) for p in valor)
    except re.error:
        raise ValueError(f"lenses.json inválido: regex inválida em {campo}") from None


def _compostos(valor, campo: str) -> tuple[tuple[re.Pattern, re.Pattern], ...]:
    _exigir(isinstance(valor, list) and all(isinstance(c, dict) and set(c) == {"sink", "exige"} for c in valor),
            f"{campo} deve ser lista de {{sink, exige}}")
    return tuple((_padroes([c["sink"]], campo, False)[0], _padroes([c["exige"]], campo, False)[0]) for c in valor)


def _sinais(valor, ident: str) -> tuple[tuple, tuple, tuple]:
    _exigir(isinstance(valor, dict) and set(valor) == set(LINGUAGENS.values()), f"{ident}: sinais por linguagem")
    fontes, sinks, compostos = {}, {}, {}
    for linguagem, grupo in sorted(valor.items()):
        _exigir(isinstance(grupo, dict) and {"fontes", "sinks"} <= set(grupo) <= {"fontes", "sinks", "compostos"},
                f"{ident}.{linguagem}: chaves")
        fontes[linguagem] = _padroes(grupo["fontes"], f"{ident}.{linguagem}.fontes", True)
        sinks[linguagem] = _padroes(grupo["sinks"], f"{ident}.{linguagem}.sinks", False)
        compostos[linguagem] = _compostos(grupo.get("compostos", []), f"{ident}.{linguagem}.compostos")
    return tuple(fontes.items()), tuple(sinks.items()), tuple(compostos.items())


def _checklist(valor, ident: str) -> tuple[Item, ...]:
    _exigir(isinstance(valor, list) and all(isinstance(i, dict) and set(i) == {"papel", "texto"} for i in valor),
            f"{ident}: checklist")
    _exigir([i["papel"] for i in valor] == list(PAPEIS), f"{ident}: checklist deve seguir {PAPEIS}")
    textos = _textos([i["texto"] for i in valor], f"{ident}.checklist")
    return tuple(Item(i["papel"], t) for i, t in zip(valor, textos))


def _lente(dados) -> Lente:
    _exigir(isinstance(dados, dict) and set(dados) == _CHAVES, "chaves da lente")
    ident = dados["id"]
    _exigir(isinstance(ident, str) and _ID.fullmatch(ident) is not None, "id")
    _exigir(type(dados["prioridade"]) is int and dados["prioridade"] > 0, f"{ident}: prioridade")
    cwes = dados["cwes"]
    _exigir(isinstance(cwes, list) and cwes and all(type(c) is int and c > 0 for c in cwes)
            and len(set(cwes)) == len(cwes), f"{ident}: cwes")
    fontes, sinks, compostos = _sinais(dados["sinais"], ident)
    resumo = _textos([dados["resumo"]], f"{ident}.resumo")[0]
    _exigir(len(resumo) <= MAX_RESUMO, f"{ident}: resumo longo")
    return Lente(ident, _textos([dados["titulo"]], f"{ident}.titulo")[0], resumo, dados["prioridade"], tuple(cwes),
                 _checklist(dados["checklist"], ident), _textos(dados["controles"], f"{ident}.controles"),
                 _textos(dados["hipoteses_humanas"], f"{ident}.hipoteses_humanas"), fontes, sinks, compostos)


def validar(dados) -> tuple[Lente, ...]:
    """Validate the strict internal schema and return lenses ordered by priority."""
    _exigir(isinstance(dados, dict) and set(dados) == {"versao", "lentes"} and dados["versao"] == 1, "raiz")
    _exigir(isinstance(dados["lentes"], list) and dados["lentes"], "lentes")
    todas = tuple(_lente(item) for item in dados["lentes"])
    for campo in ("id", "prioridade"):
        valores = [getattr(l, campo) for l in todas]
        _exigir(len(set(valores)) == len(valores), f"{campo} repetido")
    cwes = [c for l in todas for c in l.cwes]
    _exigir(len(set(cwes)) == len(cwes), "CWE em mais de uma lente")
    return tuple(sorted(todas, key=lambda l: (l.prioridade, l.id)))


@lru_cache(maxsize=1)
def carregar() -> tuple[Lente, ...]:
    return validar(json.loads(ARQUIVO.read_text(encoding="utf-8")))


def lente(id_ou_cwe: str | int) -> Lente:
    """Find a lens by its id or by a covered CWE ("CWE-89", "89" or 89)."""
    todas = carregar()
    if isinstance(id_ou_cwe, str):
        for item in todas:
            if item.id == id_ou_cwe:
                return item
        numero = _CWE.fullmatch(id_ou_cwe.strip())
        id_ou_cwe = int(numero.group(1)) if numero else None
    if type(id_ou_cwe) is int:
        for item in todas:
            if id_ou_cwe in item.cwes:
                return item
    raise KeyError(f"Lente desconhecida: {id_ou_cwe!r}")


def _linguagem(caminho: str) -> str | None:
    return LINGUAGENS.get(PurePosixPath(caminho.replace("\\", "/")).suffix.lower())


def _saldo(texto: str) -> int:
    return texto.count("(") - texto.count(")")


def _logica(linhas: list[str], i: int) -> tuple[str, int]:
    """Join a call broken over lines (open parenthesis or leading method chain) up to a ceiling."""
    texto, saldo, j = linhas[i], _saldo(linhas[i]), i
    while j + 1 < len(linhas) and j - i < MAX_JUNTAR and len(texto) < MAX_LINHA:
        proxima = linhas[j + 1].strip()
        if saldo <= 0 and not proxima.startswith("."):
            break
        texto, saldo, j = f"{texto} {proxima}", saldo + _saldo(proxima), j + 1
    if saldo > 0:
        return linhas[i], i
    return texto, j


def _casa(padroes, linhas: list[str], i: int, logica: tuple[str, int]) -> bool:
    if any(p.search(linhas[i]) for p in padroes):
        return True
    texto, fim = logica
    return fim > i and any(p.search(texto) and not any(p.search(linhas[k]) for k in range(i + 1, fim + 1))
                           for p in padroes)


def _achados(lente_: Lente, linguagem: str, caminho: str, linhas: list[str], logicas) -> list[Sinal]:
    """Line signals; a composite sink counts only when its 'exige' pattern occurs in the same file."""
    texto = "\n".join(linhas)
    contextuais = tuple(sink for sink, exige in dict(lente_.compostos).get(linguagem, ()) if exige.search(texto))
    grupos = (("sink", dict(lente_.sinks)[linguagem] + contextuais), ("source", dict(lente_.fontes)[linguagem]))
    return [Sinal(caminho, i + 1, papel)
            for i in range(len(linhas))
            for papel, padroes in grupos
            if _casa(padroes, linhas, i, logicas[i])]


def _fim_python(linhas: list[str], inicio: int, recuo: int) -> int:
    for k in range(inicio + 1, len(linhas)):
        linha = linhas[k]
        if linha.strip() and len(linha) - len(linha.lstrip()) <= recuo:
            return k - 1
    return len(linhas) - 1


def _fim_chaves(linhas: list[str], inicio: int) -> int:
    profundidade, abriu = 0, False
    for k in range(inicio, min(len(linhas), inicio + 2000)):
        profundidade += linhas[k].count("{") - linhas[k].count("}")
        abriu = abriu or "{" in linhas[k]
        if abriu and profundidade <= 0:
            return k
        if not abriu and k - inicio >= 2:
            return inicio
    return inicio if not abriu else len(linhas) - 1


def _funcoes(linguagem: str, linhas: list[str]) -> list[tuple[str, int, int]]:
    """Return (name, first index, last index) for local function definitions."""
    achadas = []
    for i, linha in enumerate(linhas):
        for padrao in _DEFINICOES[linguagem]:
            m = padrao.match(linha)
            if m and m.group(2) not in _RESERVADAS and len(m.group(2)) >= 3:
                fim = (_fim_python(linhas, i, len(m.group(1))) if linguagem == "python"
                       else _fim_chaves(linhas, i))
                achadas.append((m.group(2), i, fim))
                break
    return achadas


def _wrappers(arquivos, sinais: dict[str, list[Sinal]]) -> None:
    """Record calls to local functions that contain a sink (depth 1-2), per language, as 'wrapper'."""
    funcoes = {c: _funcoes(l, linhas) for c, (l, linhas) in arquivos.items()}
    for ident, lista in sinais.items():
        marcadas = {(s.caminho, s.linha) for s in lista if s.papel == "sink"}
        vistos: set[str] = set()
        for _ in range(PROFUNDIDADE_WRAPPER):
            nomes = {(arquivos[c][0], nome) for c, defs in funcoes.items() for nome, ini, fim in defs
                     if nome not in vistos and any((c, n) in marcadas for n in range(ini + 1, fim + 2))}
            if not nomes:
                break
            vistos |= {nome for _, nome in nomes}
            novos = _chamadas(arquivos, funcoes, nomes)
            lista.extend(s for s in novos if s not in lista)
            marcadas = {(s.caminho, s.linha) for s in novos}


def _chamadas(arquivos, funcoes, nomes: set[tuple[str, str]]) -> list[Sinal]:
    achadas = []
    for caminho, (linguagem, linhas) in arquivos.items():
        alvos = [n for l, n in nomes if l == linguagem]
        if not alvos:
            continue
        chamada = re.compile(r"(?<![\w$])(" + "|".join(map(re.escape, alvos)) + r")\s*\(")
        definicoes = {ini: nome for nome, ini, _ in funcoes[caminho]}
        achadas += [Sinal(caminho, i + 1, "wrapper") for i, linha in enumerate(linhas)
                    if any(m.group(1) != definicoes.get(i) for m in chamada.finditer(linha))]
    return achadas


def selecionar(textos_por_caminho: dict[str, str]) -> Selecao:
    """Select lenses whose sink signals occur in already-authorized, in-memory source text."""
    if not isinstance(textos_por_caminho, dict) or not all(
            isinstance(c, str) and isinstance(t, str) for c, t in textos_por_caminho.items()):
        raise ValueError("Informe um dicionário caminho → texto já lido do inventário autorizado.")
    todas, sinais, omitidas, arquivos = carregar(), {}, [], {}
    for caminho in sorted(textos_por_caminho):
        linguagem = _linguagem(caminho)
        if linguagem is None:
            omitidas.append(caminho)
            continue
        linhas = [linha[:MAX_LINHA] for linha in textos_por_caminho[caminho].splitlines()]
        arquivos[caminho] = (linguagem, linhas)
        logicas = [_logica(linhas, i) for i in range(len(linhas))]
        for item in todas:
            sinais.setdefault(item.id, []).extend(_achados(item, linguagem, caminho, linhas, logicas))
    _wrappers(arquivos, sinais)
    escolhidas = tuple(l for l in todas if any(s.papel == "sink" for s in sinais.get(l.id, ())))
    return Selecao(escolhidas, {l.id: tuple(sinais[l.id]) for l in escolhidas}, tuple(omitidas),
                   indice=bool(arquivos) and not escolhidas)


def _bloco(item: Lente) -> str:
    cwes = ", ".join(f"CWE-{c}" for c in item.cwes)
    linhas = [f"[{item.id}] {item.titulo} ({cwes})"]
    linhas += [f"- {i.papel}: {i.texto}" for i in item.checklist]
    linhas.append("- Controles esperados: " + "; ".join(item.controles) + ".")
    linhas += [f"- Hipótese para verificação humana: {h}" for h in item.hipoteses_humanas]
    return "\n".join(linhas)


def texto_indice() -> str:
    """Compact index of every lens (title plus one-line checklist) for selections without signals."""
    linhas = [_CABECALHO_INDICE] + [f"[{l.id}] {l.titulo}: {l.resumo}" for l in carregar()]
    texto = "\n".join(linhas)
    _exigir(len(texto.encode("utf-8")) <= ORCAMENTO_INDICE_BYTES, "índice acima do orçamento")
    return texto


def foco(lentes: Iterable[Lente], *, orcamento_bytes: int = ORCAMENTO_PADRAO_BYTES, indice: bool = False) -> str:
    """Render lens guidance for case_focus, cutting lower-priority lenses to fit the byte budget.

    With no lens and indice=True (Selecao.indice), return the compact index instead of "".
    """
    ordenadas = sorted(dict.fromkeys(lentes), key=lambda l: (l.prioridade, l.id))
    if not ordenadas:
        return texto_indice() if indice else ""
    blocos = [_bloco(item) for item in ordenadas]
    for quantidade in range(len(blocos), -1, -1):
        partes = [_CABECALHO, *blocos[:quantidade]]
        if quantidade < len(blocos):
            partes.append("Lentes omitidas pelo orçamento: " + ", ".join(l.id for l in ordenadas[quantidade:]) + ".")
        texto = "\n".join(partes)
        if len(texto.encode("utf-8")) <= orcamento_bytes:
            return texto
    raise ValueError("Orçamento de bytes insuficiente para o foco das lentes.")
