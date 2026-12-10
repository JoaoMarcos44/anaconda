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
CODIGO = frozenset(LINGUAGENS.values())
CONFIG = "config"
SUFIXOS_CONFIG = frozenset((".env", ".properties", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf"))
ESCOPOS = ("funcao", "arquivo", "linha", "vizinhanca")
VIZINHANCA = 3
MAX_NEUTRALIZAR = 64
VINCULOS = ("todos", "nenhum")
_ATRIBUICAO = re.compile(
    r"^\s*(?:(?:try|for|using)\s*\(\s*|(?:if|while)\s+let\s+)?(?:(?:let|const|var|final|val|auto)\s+)?(?:mut\s+)?(?:[A-Za-z_][\w.]{0,60}(?:<[^<>=\n]{0,60}>)?(?:\[\])*\s+)?"
    r"(?P<t>[a-z_]\w*)\s*(?:,\s*\w+\s*)?(?::\s*[^=\n]{1,60}?)?(?::=|=)(?![=>])")
_TEXTOS = re.compile(
    r"(?P<f>\b[fF][rRbB]?(?P<q>[\"'])(?P<fc>(?:(?!(?P=q))[^\\\n]|\\.){0,4000})(?P=q))"
    r"|\x60(?P<tc>[^\x60]{0,4000})\x60|\"(?:[^\"\\\n]|\\.){0,4000}\"|'(?:[^'\\\n]|\\.){0,4000}'")
_SHELL_DINAMICO = re.compile(
    r"[\"'](?:/(?:usr/)?bin/)?(?:sh|bash|zsh|dash|ksh|cmd|cmd\.exe|powershell|powershell\.exe|pwsh)[\"']"
    r"[^\n]{0,200}?[\"'](?:-c|/c|/C|-Command|-command)[\"']\s*\)?\s*(?:,|\.args?\(\s*(?:&?\[|vec!\[)?)\s*"
    r"(?![\"'][^\"'\\\n]{0,400}[\"']\s*[,)\]}])")
_INTERPOLACAO = re.compile(r"\$?\{([^{}]{0,200})\}")
_SEM_VALOR = re.compile(
    r"\bas\s+\w+|\.(?:toString|String|as_str|as_path|as_ref|to_string|to_str|to_owned|clone|unwrap|href|display)"
    r"(?:\(\s*\))?|\?")
_BASE_JUNCAO = re.compile(r"(\b(?:join|Join|resolve|Paths\.get|Path\.of)|\bnew\s+File)\(\s*[A-Za-z_][\w.]*\s*,")
_OPCOES = re.compile(r"\{[^{}\n]{0,300}\}|\b[a-z_]\w*\s*=(?!=)\s*[\w.]+")
_RECEPTOR = re.compile(r"(?<![\w.$])(?<!::)([a-z_][A-Za-z0-9_]*)\s*\.\s*[A-Za-z_]")
_MODULOS = frozenset(
    "os path fs fsp shlex pipes subprocess cp child_process requests httpx http https url urllib json re sys io std "
    "strings fmt exec filepath pathlib shutil tarfile zipfile logger logging log console "
    "db conn cur cursor files paths shell_escape shellescape process string".split())
_IDENT = re.compile(r"(?<![\w.$])(?<!::)([a-z_][A-Za-z0-9_]*)\b(?!\s*(?:\(|\.|::|!|=(?!=)|:(?!:)))")
_PALAVRAS = frozenset(
    "return await new with as if else elif not and or in is true false none null nil self this let mut const var "
    "fn func def async yield try catch throw throws raise for while of typeof instanceof void del pass lambda "
    "go defer move ref match where unsafe static final public private protected err ok".split())
MARCA_VARIAVEL = "@v@"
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
    CONFIG: (),
}
_RESERVADAS = {"if", "for", "while", "switch", "catch", "return", "function", "new", "else", "main", "init",
               "__init__", "do", "try", "with", "match", "loop", "fn", "func", "def", "class", "struct", "impl"}


@dataclass(frozen=True)
class Item:
    papel: str
    texto: str


@dataclass(frozen=True)
class Neutralizador:
    """A sink hit matching `sink` is neutralized when every `controles` template matches in `escopo`,
    `veta` does not, and (with `apaga`) no sink pattern survives once the controlled text is removed.

    With `vincular`, `@v@` is bound to the sink's data: the assigned variable of the sink line, or every
    identifier argument left after `limpa` must pass ("todos"; one level of aliasing inside the function is
    followed), or no identifier may remain in the sink's first argument once `limpa` is removed ("nenhum").
    """
    sink: re.Pattern
    controles: tuple[str, ...] = ()
    veta: str | None = None
    escopo: str = "funcao"
    apaga: re.Pattern | None = None
    vincular: str | None = None
    limpa: re.Pattern | None = None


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
    neutralizadores: tuple[tuple[str, tuple[Neutralizador, ...]], ...] = ()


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


def _modelo(texto, campo: str, variavel: bool) -> str:
    _exigir(isinstance(texto, str) and texto, f"{campo} deve ser regex")
    _exigir(variavel or MARCA_VARIAVEL not in texto, f"{campo}: {MARCA_VARIAVEL} exige grupo (?P<v>...) no sink")
    _padroes([texto.replace(MARCA_VARIAVEL, "x")], campo, False)
    return texto


def _neutralizadores(valor, campo: str) -> tuple[Neutralizador, ...]:
    _exigir(isinstance(valor, list) and all(
        isinstance(n, dict) and "sink" in n
        and set(n) <= {"sink", "controle", "veta", "escopo", "apaga", "vincular", "limpa"}
        for n in valor), f"{campo} deve ser lista de {{sink, controle?, veta?, escopo?, apaga?, vincular?, limpa?}}")
    saida = []
    for n in valor:
        sink = _padroes([n["sink"]], campo, False)[0]
        vincular = n.get("vincular")
        _exigir(vincular is None or vincular in VINCULOS, f"{campo}.vincular deve ser um de {VINCULOS}")
        _exigir(not (vincular and "v" in sink.groupindex), f"{campo}: vincular e (?P<v>...) são exclusivos")
        variavel = "v" in sink.groupindex or vincular == "todos"
        controles = n.get("controle", [])
        _exigir(isinstance(controles, list), f"{campo}.controle deve ser lista")
        _exigir(n.get("escopo", "funcao") in ESCOPOS, f"{campo}.escopo deve ser um de {ESCOPOS}")
        saida.append(Neutralizador(
            sink, tuple(_modelo(c, campo, variavel) for c in controles),
            _modelo(n["veta"], campo, variavel) if "veta" in n else None, n.get("escopo", "funcao"),
            _padroes([n["apaga"]], campo, False)[0] if "apaga" in n else None, vincular,
            _padroes([n["limpa"]], campo, False)[0] if "limpa" in n else None))
    return tuple(saida)


def _sinais(valor, ident: str) -> tuple[tuple, tuple, tuple, tuple]:
    _exigir(isinstance(valor, dict) and CODIGO <= set(valor) <= CODIGO | {CONFIG}, f"{ident}: sinais por linguagem")
    fontes, sinks, compostos, neutros = {}, {}, {}, {}
    for linguagem, grupo in sorted(valor.items()):
        if linguagem == CONFIG:
            _exigir(isinstance(grupo, dict) and set(grupo) == {"sinks"}, f"{ident}.{linguagem}: só sinks")
            sinks[linguagem] = _padroes(grupo["sinks"], f"{ident}.{linguagem}.sinks", False)
            continue
        _exigir(isinstance(grupo, dict) and {"fontes", "sinks"} <= set(grupo)
                <= {"fontes", "sinks", "compostos", "neutralizadores"}, f"{ident}.{linguagem}: chaves")
        fontes[linguagem] = _padroes(grupo["fontes"], f"{ident}.{linguagem}.fontes", True)
        sinks[linguagem] = _padroes(grupo["sinks"], f"{ident}.{linguagem}.sinks", False)
        compostos[linguagem] = _compostos(grupo.get("compostos", []), f"{ident}.{linguagem}.compostos")
        neutros[linguagem] = _neutralizadores(grupo.get("neutralizadores", []),
                                              f"{ident}.{linguagem}.neutralizadores")
    return tuple(fontes.items()), tuple(sinks.items()), tuple(compostos.items()), tuple(neutros.items())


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
    fontes, sinks, compostos, neutros = _sinais(dados["sinais"], ident)
    resumo = _textos([dados["resumo"]], f"{ident}.resumo")[0]
    _exigir(len(resumo) <= MAX_RESUMO, f"{ident}: resumo longo")
    return Lente(ident, _textos([dados["titulo"]], f"{ident}.titulo")[0], resumo, dados["prioridade"], tuple(cwes),
                 _checklist(dados["checklist"], ident), _textos(dados["controles"], f"{ident}.controles"),
                 _textos(dados["hipoteses_humanas"], f"{ident}.hipoteses_humanas"), fontes, sinks, compostos,
                 neutros)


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
    arquivo = PurePosixPath(caminho.replace("\\", "/"))
    if arquivo.suffix.lower() in SUFIXOS_CONFIG or arquivo.name.lower().startswith(".env"):
        return CONFIG
    return LINGUAGENS.get(arquivo.suffix.lower())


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


def _padroes_sink(lente_: Lente, linguagem: str, texto: str) -> tuple[re.Pattern, ...]:
    """Sink patterns of a language; a composite sink counts only when its 'exige' occurs in the same file."""
    contextuais = tuple(sink for sink, exige in dict(lente_.compostos).get(linguagem, ()) if exige.search(texto))
    return dict(lente_.sinks).get(linguagem, ()) + contextuais


def _achados(lente_: Lente, linguagem: str, caminho: str, linhas: list[str], logicas) -> list[Sinal]:
    """Line signals; a sink neutralized by a recognized control is reported as 'guard'."""
    texto = "\n".join(linhas)
    sinks = _padroes_sink(lente_, linguagem, texto)
    grupos = (("sink", sinks), ("source", dict(lente_.fontes).get(linguagem, ())))
    achados = [Sinal(caminho, i + 1, papel)
               for i in range(len(linhas))
               for papel, padroes in grupos
               if _casa(padroes, linhas, i, logicas[i])]
    neutros = dict(lente_.neutralizadores).get(linguagem, ())
    if not neutros or not any(s.papel == "sink" for s in achados):
        return achados
    contexto, saida, tentativas, aberto = _Contexto(linguagem, linhas, logicas, texto), [], 0, False
    for s in achados:
        # Once a sink stays open (or the attempt budget runs out) the lens is selected anyway: stop checking.
        if s.papel == "sink" and not aberto and tentativas < MAX_NEUTRALIZAR:
            tentativas += 1
            if _neutralizado(neutros, sinks, contexto, s.linha - 1):
                s = Sinal(s.caminho, s.linha, "guard")
            else:
                aberto = True
        saida.append(s)
    return saida


class _Contexto:
    """Lazy per-file view used to look for controls in the sink's line, function or file (memoized)."""

    def __init__(self, linguagem: str, linhas: list[str], logicas, texto: str):
        self.linguagem, self.linhas, self.logicas, self.texto = linguagem, linhas, logicas, texto
        self._funcoes = None
        self._textos: dict[tuple, str] = {}
        self._buscas: dict[tuple, bool] = {}

    def _chave(self, nome: str, i: int) -> tuple:
        if nome in ("linha", "vizinhanca"):
            return (nome, i)
        if nome == "funcao":
            if self._funcoes is None:
                self._funcoes = _funcoes(self.linguagem, self.linhas)
            dentro = [(fim - ini, ini, fim) for _, ini, fim in self._funcoes if ini <= i <= fim]
            if dentro:
                return ("funcao",) + min(dentro)[1:]
        return ("arquivo",)

    def _texto(self, chave: tuple) -> str:
        if chave not in self._textos:
            if chave[0] == "linha":
                texto = self.logicas[chave[1]][0]
            elif chave[0] == "vizinhanca":
                i = chave[1]
                texto = "\n".join(self.linhas[max(0, i - VIZINHANCA):i] + [self.logicas[i][0]])
            elif chave[0] == "funcao":
                texto = "\n".join(self.linhas[chave[1]:chave[2] + 1])
            else:
                texto = self.texto
            self._textos[chave] = texto
        return self._textos[chave]

    def apelidos(self, valor: str, i: int) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """One level of aliasing inside the sink's function: names assigned from `valor`, and the names
        `valor` was last assigned from before line `i`."""
        chave = self._chave("funcao", i)
        memo = ("apelidos", valor, chave, i)
        if memo not in self._buscas:
            inicio = chave[1] if chave[0] == "funcao" else 0
            fim = chave[2] if chave[0] == "funcao" else len(self.linhas) - 1
            uso = re.compile(r"(?<![\w.$])" + re.escape(valor) + r"\b")
            derivados, origens = [], ()
            for k in range(inicio, fim + 1):
                m = _ATRIBUICAO.match(self.linhas[k])
                if not m:
                    continue
                resto = self.linhas[k][m.end():]
                if m.group("t") != valor and uso.search(resto):
                    derivados.append(m.group("t"))
                elif m.group("t") == valor and k < i:
                    origens = tuple(x for x in (_identificadores(resto, None) or _identificadores(resto, None, True))
                                    if x != valor)
            self._buscas[memo] = (tuple(dict.fromkeys(derivados)), origens)
        return self._buscas[memo]

    def busca(self, modelo: str, valor: str, nome: str, i: int) -> bool:
        chave = self._chave(nome, i)
        memo = (modelo, valor, chave)
        if memo not in self._buscas:
            self._buscas[memo] = _compilar(modelo, valor).search(self._texto(chave)) is not None
        return self._buscas[memo]


@lru_cache(maxsize=4096)
def _compilar(modelo: str, valor: str) -> re.Pattern:
    return re.compile(modelo.replace(MARCA_VARIAVEL, re.escape(valor)))


def _primeiro_argumento(texto: str) -> str:
    """Text of the first argument of the first call in `texto` (up to a top-level comma or the closing paren)."""
    inicio = texto.find("(")
    if inicio < 0:
        return ""
    nivel = 0
    for k in range(inicio + 1, len(texto)):
        c = texto[k]
        if c in "([{":
            nivel += 1
        elif c in ")]}":
            if nivel == 0:
                return texto[inicio + 1:k]
            nivel -= 1
        elif c == "," and nivel == 0:
            return texto[inicio + 1:k]
    return texto[inicio + 1:]


def _identificadores(resto: str, limpa: re.Pattern | None, receptores: bool = False) -> list[str]:
    if limpa is not None:
        resto = limpa.sub(" ", resto)
    resto = _TEXTOS.sub(lambda m: " " + " ".join(_INTERPOLACAO.findall(m.group("fc") or m.group("tc") or "")) + " ",
                        resto)
    resto = _BASE_JUNCAO.sub(r"\1(", _SEM_VALOR.sub("", resto))
    resto = _OPCOES.sub(" ", resto)
    achados = _IDENT.findall(resto) + ([r for r in _RECEPTOR.findall(resto) if r not in _MODULOS] if receptores else [])
    return list(dict.fromkeys(x for x in achados if x not in _PALAVRAS))


def _candidatos(logica: str, limpa: re.Pattern | None) -> tuple[str | None, list[str]]:
    """Variables carrying the sink's data: the assigned name (if any) and the identifier arguments."""
    atribuicao = _ATRIBUICAO.match(logica)
    resto = logica[atribuicao.end():] if atribuicao else logica
    return (atribuicao.group("t") if atribuicao else None), (
        _identificadores(resto, limpa) or _identificadores(resto, limpa, True))


def _declaracao(contexto: _Contexto, i: int) -> str:
    """The sink's logical line, prefixed by a declaration left open on the previous line (`T x =` / `x :=`)."""
    logica = contexto.logicas[i][0]
    anterior = contexto.linhas[i - 1].rstrip() if i > 0 else ""
    if anterior.endswith("=") and not anterior.endswith(("==", "!=", "<=", ">=")) and _ATRIBUICAO.match(anterior):
        return anterior + " " + logica.lstrip()
    return logica


def _vinculado(n: Neutralizador, contexto: _Contexto, i: int, inicio: int) -> bool:
    logica = contexto.logicas[i][0]
    if n.vincular == "nenhum":
        argumento = _primeiro_argumento(logica[inicio:])
        return (n.limpa is not None and n.limpa.search(argumento) is not None and argumento.strip() != ""
                and not _identificadores(argumento, n.limpa, True))
    alvo, args = _candidatos(_declaracao(contexto, i), n.limpa)

    def direto(valor: str) -> bool:
        return (all(contexto.busca(c, valor, n.escopo, i) for c in n.controles)
                and not (n.veta is not None and contexto.busca(n.veta, valor, n.escopo, i)))

    def passa(valor: str) -> bool:
        if direto(valor):
            return True
        derivados, origens = contexto.apelidos(valor, i)
        return any(direto(y) for y in derivados) or bool(origens and all(direto(o) for o in origens))

    return bool(alvo and passa(alvo)) or bool(args and all(passa(v) for v in args))


def _neutralizado(neutros, sinks, contexto: _Contexto, i: int) -> bool:
    linha, logica = contexto.linhas[i], contexto.logicas[i][0]
    if _SHELL_DINAMICO.search(logica):
        return False
    for n in neutros:
        m = n.sink.search(linha) or n.sink.search(logica)
        if not m:
            continue
        if n.vincular is not None:
            inicio = m.start() if m.string is logica else max(0, logica.find(m.group(0)))
            if _vinculado(n, contexto, i, inicio):
                return True
            continue
        valor = (m.groupdict().get("v") or "") if "v" in n.sink.groupindex else ""
        if "v" in n.sink.groupindex and not valor:
            continue
        if not all(contexto.busca(c, valor, n.escopo, i) for c in n.controles):
            continue
        if n.veta is not None and contexto.busca(n.veta, valor, n.escopo, i):
            continue
        if n.apaga is not None and any(p.search(n.apaga.sub(" ", logica)) for p in sinks):
            continue
        return True
    return False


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
