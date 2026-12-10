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
import logging
import posixpath
import re
import time
from bisect import bisect_left, bisect_right
from typing import Iterable, NamedTuple

try:  # literal prefilter for sink scans (optional: without it every line is searched)
    import re._parser as _sre
except ImportError:  # pragma: no cover
    _sre = None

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
_SHELL_TEXTO = {
    "python": re.compile(r"\b(?:subprocess\.)?(?:run|call|check_call|check_output|Popen)\((?=[^\n]{0,2000}\bshell\s*=\s*True)"
                         r"|\bos\.(?:system|popen)\(|\b(?:subprocess|commands)\.(?:getoutput|getstatusoutput)\("),
    "typescript": re.compile(r"(?<![\w.$])(?:exec|execSync)\(|\b(?:child_process|cp|childProcess)\.(?:exec|execSync)\("),
    "java": re.compile(r"\.exec\(\s*(?!new\s+String\s*\[)"),
}
# Aliases of command-execution functions (`const run = promisify(exec)`, `f = partial(subprocess.run, shell=True)`,
# `Runtime.getRuntime()::exec`, `run := exec.Command`, `let f = Command::new;`): their calls are the same sink.
_APELIDOS = {
    "typescript": re.compile(
        r"^\s*(?:export\s+)?(?:const|let|var)\s+(?P<a>[\w$]+)\s*(?::[^=\n]{1,80})?=\s*(?:(?:util\.)?promisify\(\s*)?"
        r"(?:[\w$]+\.)?(?:exec|execSync|spawn|spawnSync|execFile|execFileSync)\b\s*(?:\.bind\([^()\n]{0,80}\))?\s*\)?\s*;?\s*$"),
    "python": re.compile(
        r"^\s*(?P<a>\w+)\s*=\s*(?:functools\.)?(?:partial\(\s*)?(?:subprocess\.(?:run|call|check_call|check_output|Popen|"
        r"getoutput|getstatusoutput)|os\.(?:system|popen))\b(?!\s*\()"),
    "java": re.compile(r"\b(?P<a>\w+)\s*=\s*(?:Runtime\.getRuntime\(\)|\w+)::exec\b"),
    "go": re.compile(r"^\s*(?:var\s+)?(?P<a>\w+)\s*:?=\s*exec\.Command(?:Context)?\s*$"),
    "rust": re.compile(r"\blet\s+(?P<a>\w+)\s*=\s*(?:std::process::)?Command::new\s*;"),
}
_ESCAPES = re.compile(r"\b(?:shlex\.quote|pipes\.quote|shellescape\.Quote|shell_escape::escape|quote)\(\s*\[?[^()\n]{0,200}\]?\s*\)")
_LITERAL_PURO = re.compile(r"^\s*(?:\"(?:[^\"\\\n]|\\.)*\"|'(?:[^'\\\n]|\\.)*'|\x60[^\x60$]*\x60)\s*$")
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
    "db conn cur cursor files paths shell_escape shellescape process string bytes bufio base64 hex ioutil gzip zlib "
    "codecs".split())
_CAMINHO = re.compile(r"(?<![\w.$])(?<!::)([a-z_][A-Za-z0-9_]*(?:\s*\.\s*[A-Za-z_]\w*)*)\b")
_ABRE = re.compile(r"\s*\(")
_NAO_DADO = re.compile(r"\s*(?:::|!(?!=)|=(?!=)|:(?!:))")
_IDENT = re.compile(r"(?<![\w.$])(?<!::)([a-z_][A-Za-z0-9_]*)\b(?!\s*(?:\(|\.|::|!|=(?!=)|:(?!:)))")
_PALAVRAS = frozenset(
    "return await new with as if else elif not and or is true false none null nil self this let mut const var "
    "fn func def async yield try catch throw throws raise for while typeof instanceof void del pass lambda "
    "go defer match unsafe static final public private protected err ok".split())
MARCA_VARIAVEL = "@v@"
# Cycle 3: one-level interprocedural guards, import lines, composed SQL.
_LISTA = "@L@"  # replaced by the literal constant collections defined in the analysed files (see _Indice.listas)
_NOME_LISTA = re.compile(r"[A-Z_][A-Z0-9_]*|\w*(?i:allow|permit|valid|known|safe|whitelist|suport|aceit)\w*")
_DEFINICAO_LISTA = re.compile(
    r"^\s*(?:(?:export|const|let|var|static|final|private|public|protected|readonly|pub(?:\([^)\n]*\))?)\s+)*"
    r"(?:[A-Za-z_][\w<>\[\],.?&' ]{0,80}\s+)?(?P<n>[A-Za-z_]\w*)\s*(?::\s*[^=\n]{1,80})?\s*:?=\s*(?P<r>.*)$")
_EMBRULHO_LISTA = re.compile(
    r"^\s*(?:new\s+\w+(?:<[^>\n]{0,80}>)?\s*\(|(?:frozenset|set|tuple|dict|Set\.of|List\.of|Map\.of|Arrays\.asList|"
    r"\w+::from|vec!|phf_set!|phf_map!)\s*[\(\[{]|map\[[^\]\n]{0,60}\][\w.*\[\]]{0,60}\s*\{|\[\][\w.*]{1,60}\s*\{|&?[\[{(])")
_LITERAL_INICIAL = re.compile(r"^\s*(?:[\"'\x60\d-]|true\b|false\b|b[\"'])")
_LITERAIS = r"(?:[\"'][^\"'\n]{0,80}[\"']\s*,?\s*){1,30}"
_PERTENCE = (
    r"(?<![\w.$])@v@\s+(?:not\s+)?in\s+(?<![\w.$])" + _LISTA + r"\b",
    r"(?<![\w.$])@v@\s+(?:not\s+)?in\s*[\[{(]\s*" + _LITERAIS + r"[\]})]",
    r"(?<![\w.$])" + _LISTA + r"\.(?:contains|contains_key|containsKey|has|includes)\(\s*&?\*?@v@"
    r"(?:\.as_(?:str|ref|slice)\(\))?\s*\)",  # K17: borrow/view adapters still check v itself
    r"\[\s*" + _LITERAIS + r"\]\s*\.includes\(\s*@v@\s*\)",
    r"\bslices\.Contains\(\s*" + _LISTA + r"\s*,\s*@v@\s*\)",
    r"(?<![\w.$])" + _LISTA + r"\[\s*@v@\s*\]",
    r"\bmatches!\(\s*@v@(?:\.as_str\(\))?\s*,\s*\"[^\"\n]{0,80}\"(?:\s*\|\s*\"[^\"\n]{0,80}\"){0,30}\s*\)",
)
# Cycle 3d: a format check counts only when its pattern is a literal that is anchored (or used with a full-match
# API), has no alternation, no wildcard and only alphanumeric/underscore/dash characters (never `.`, `/`, `\`).
_RA, _RC = "@RA@", "@RC@"  # compiled regex names: anchored literal / literal for full-match APIs (see _Indice.regexes)
# Escapes as written in source: raw literals (Python r"", Go ``, JS /re/) carry one backslash per regex escape,
# ordinary string literals (Java, Go "", Rust "", RegExp("")) two; Python non-raw strings accept both.
_E1, _E2, _E12 = r"\\", r"\\\\", r"\\{1,2}"


def _seguro(e: str, separadores: bool = True, dois_pontos: bool = False) -> str:
    classe = r"\[-?(?:[a-z]-[a-z]|[A-Z]-[A-Z]|[0-9]-[0-9]|[A-Za-z0-9_]|" + e + r"[wd]){1,30}-?\]"
    simples = r"(?:(?:" + classe + r"|[A-Za-z0-9_]|" + e + r"[wd])(?:[+*?]|\{\d{1,3}(?:,\d{0,3})?\})?){1,40}"
    if not separadores:
        return simples
    # M10b-4: never-empty atoms joined by single literal separators (`-`, `\.`, and `:` for injection): no two
    # separators touch and the value never starts with one
    atomo = r"(?:(?:" + classe + r"|[A-Za-z0-9_]|" + e + r"[wd])(?:\+|\{[1-9]\d{0,2}(?:,\d{0,3})?\})?)"
    sep = r"(?:-|" + e + r"\." + (r"|:" if dois_pontos else "") + r")"
    return r"(?:" + simples + r"|" + atomo + r"{1,20}(?:" + sep + atomo + r"{1,20}){1,10})"


def _ancorado(e: str) -> str:
    return r"(?:\^|" + e + r"A)" + _seguro(e) + r"(?:\$|" + e + r"[zZ])"


_SEGURO = _seguro(_E1)


def _formatos(dp: bool) -> tuple[str, ...]:
    return (
        r"\bre\.fullmatch\(\s*r([\"'])\^?" + _seguro(_E1, True, dp) + r"(?:\$|\\Z)?\1\s*,\s*@v@\s*[,)]",
        r"\bre\.fullmatch\(\s*([\"'])\^?" + _seguro(_E12, True, dp) + r"(?:\$|\\{1,2}Z)?\1\s*,\s*@v@\s*[,)]",
        r"\bre\.match\(\s*r([\"'])\^?" + _seguro(_E1, True, dp) + r"\\Z\1\s*,\s*@v@\s*[,)]",
        r"\bre\.match\(\s*([\"'])\^?" + _seguro(_E12, True, dp) + r"\\{1,2}Z\1\s*,\s*@v@\s*[,)]",
        r"\b" + _RC + r"\.fullmatch\(\s*@v@\s*\)",
        r"\b@v@\.matches\(\s*\"\^?" + _seguro(_E2, True, dp) + r"\$?\"\s*\)",
        r"\b" + _RC + r"\.matcher\(\s*@v@\s*\)\.matches\(\)",
        r"/\^" + _seguro(_E1, True, dp) + r"\$/i?\.test\(\s*@v@\s*\)",
        r"\b" + _RA + r"\.(?:test|is_match|MatchString)\(\s*&?@v@\s*\)",
        r"\bregexp\.MatchString\(\s*\"\^" + _seguro(_E2, True, dp) + r"\$\"\s*,\s*@v@\s*\)",
        r"\bregexp\.MatchString\(\s*\x60\^" + _seguro(_E1, True, dp) + r"\$\x60\s*,\s*@v@\s*\)",
        r"\b@v@\.(?:chars|bytes)\(\)\.all\((?:(?:char|u8)::is_(?:ascii_)?(?:alphanumeric|digit)|\|(?P<c>\w)\|\s*"
        r"(?:(?P=c)\.is_(?:ascii_)?(?:alphanumeric|digit)\(\)|\*?(?P=c)\s*==\s*b?'[_-]')(?:\s*\|\|\s*(?:(?P=c)\.is_(?:ascii_)?"
        r"(?:alphanumeric|digit)\(\)|\*?(?P=c)\s*==\s*b?'[_-]')){0,4})\s*\)",
        r"\b@v@\.(?:isalnum|isdigit|isidentifier|isdecimal)\(\)",
    )


_FORMATO = _formatos(False)
_FORMATO_INJ = _formatos(True)  # M10b-4: `:` separates only for injection
_FORMATO_LENTES = frozenset(("caminho", "injecao"))


def _formatos_da(lente_id: str) -> tuple[str, ...]:
    return _FORMATO_INJ if lente_id == "injecao" else _FORMATO if lente_id in _FORMATO_LENTES else ()
_SAIDA = re.compile(r"\b(?:return|raise|throw|continue|break)\b|panic!|bail!|unreachable!|\babort\(|os\.Exit\(|"
                    r"log\.Fatal|sys\.exit\(")
_LANCA = re.compile(r"\braise\b|\bthrow\b|\bErr\(|errors\.New\(|fmt\.Errorf\(|bail!|panic!|\babort\(")
_SE = re.compile(r"^\s*(?:\}\s*)?(?:if|elif|else\s+if|unless|guard)\b")
_NEGACAO = re.compile(r"\bnot\b|!(?!=)")
_SE_NEGADO = re.compile(r"^\s*if\s*\(?\s*(?:not\s+|!\s*)"
                        r"(?P<q>(?:self|this)\.|\w+::|\w+\.)?(?P<f>[A-Za-z_]\w*)\s*\(")
_SE_ERRO = re.compile(r"^\s*if\s+(?P<e>\w+)\s*:?=\s*(?P<q>\w+\.)?(?P<f>[A-Za-z_]\w*)\s*\([^\n]*;\s*(?P=e)\s*!=\s*nil")
_ENSURE = re.compile(r"^\s*ensure!\(\s*(?P<q>\w+::)?(?P<f>[A-Za-z_]\w*)\s*\(")
_CHAMADA_SOLTA = re.compile(r"^\s*(?:try\s+|await\s+)?(?P<q>(?:self|this)\.|\w+::)?(?P<f>[a-z_]\w*)\s*\(")
_CHAMADA_RHS = re.compile(r"^\s*(?:await\s+|try\s+)?(?P<q>(?:(?:self|this)\.|[A-Za-z_]\w*(?:\.|::))*)(?P<f>[a-z_]\w*)\s*\(")
_RESTO_CHAMADA = re.compile(r"^\s*(?:[?!]|\.unwrap\(\)|\.expect\([^()\n]{0,200}\))*\s*;?\s*(?:#.*|//.*)?$")
_RETORNO = re.compile(r"^\s*return\b(?P<e>[^\n;]*)")
_CHAMADA_SQL = re.compile(
    r"(?:\.(?:execute|executemany|executescript|executeQuery|executeUpdate|query|query_row|query_map|raw|prepare|"
    r"prepareStatement|createQuery|createNativeQuery|Query|QueryRow|QueryContext|QueryRowContext|Exec|ExecContext|"
    r"Prepare|PrepareContext|exec|Raw|Where|Order)|\bsqlx::query(?:_as|_scalar)?(?:::<[^>\n]{0,80}>)?)\(")
_JUNCAO_SQL = re.compile(
    r"[\"'][^\"'\n]{0,20}[\"']\.join\(\s*(?P<a>\w+)\s*\)|\b(?P<b>\w+)\.join\(\s*[\"'][^\"'\n]{0,20}[\"']\s*\)"
    r"|\bstrings\.Join\(\s*(?P<c>\w+)\s*,\s*\"[^\"\n]{0,20}\"\s*\)|\bString\.join\(\s*\"[^\"\n]{0,20}\"\s*,\s*(?P<d>\w+)\s*\)")
_IMPORTS = {
    "python": re.compile(r"^\s*(?:import\s+(?P<m>[\w.]+)(?:\s+as\s+(?P<a>\w+))?\s*$|from\s+[\w.]+\s+import\s+(?P<n>[^#\n]+))"),
    "typescript": re.compile(r"^\s*(?:import\s+(?:type\s+)?(?P<n>[^;\n]*?)\s*from\s*[\"'][^\"'\n]+[\"']|import\s*[\"'][^\"'\n]+[\"']"
                             r"|(?:const|let|var)\s+(?P<r>\{[^}\n]*\}|\w+)\s*=\s*require\(\s*[\"'][^\"'\n]+[\"']\s*\))\s*;?\s*$"),
    "go": re.compile(r"^\s*(?:import\s+)?(?:(?P<a>[\w.]+)\s+)?\"(?P<m>[\w./-]+)\"\s*$"),
    "rust": re.compile(r"^\s*(?:pub\s+)?use\s+(?P<m>[\w:]+?)(?:::\{(?P<n>[^}\n]*)\})?\s*;\s*$"),
    "java": re.compile(r"^\s*import\s+(?:static\s+)?(?P<m>[\w.]+)\s*;\s*$"),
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
    esgotado: bool = False  # the scan budget ran out: every lens was selected (fail open), not a real selection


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


@lru_cache(maxsize=1024)
def _uniao(padroes: tuple) -> tuple[re.Pattern, ...]:
    """The patterns joined in one alternation (group names made unique, global flags scoped); patterns with
    numbered backreferences stay separate. Searching the union is equivalent to searching each pattern."""
    juntos, separados = [], []
    for k, p in enumerate(padroes):
        fonte = p.pattern
        if re.search(r"\\[1-9]", fonte):
            separados.append(p)
            continue
        m = re.match(r"\(\?([aiLmsux]+)\)", fonte)
        if m:
            fonte = f"(?{m.group(1)}:{fonte[m.end():]})"
        fonte = re.sub(r"\(\?P<(\w+)>", lambda g: f"(?P<{g.group(1)}_{k}>", fonte)
        fonte = re.sub(r"\(\?P=(\w+)\)", lambda g: f"(?P={g.group(1)}_{k})", fonte)
        juntos.append(f"(?:{fonte})")
    return ((re.compile("|".join(juntos)),) if juntos else ()) + tuple(separados)


def _literal_obrigatorio(padrao: re.Pattern) -> tuple[str, bool] | None:
    """Longest literal run (>= 3 chars) that every match of the pattern contains, and whether it is
    case-insensitive; None when there is none (then the pattern cannot be prefiltered)."""
    if _sre is None:
        return None
    try:
        arvore = _sre.parse(padrao.pattern, padrao.flags)
    except Exception:  # noqa: BLE001 - any parser change disables the prefilter
        return None
    global_ci = bool(arvore.state.flags & re.IGNORECASE)

    def melhor(itens, ci):
        achado, corrida = ("", ci), ""
        for op, av in itens:
            if op is _sre.LITERAL and not chr(av).isspace():
                corrida += chr(av)
                continue
            if len(corrida) > len(achado[0]):
                achado = (corrida, ci)
            corrida = ""
            dentro = None
            if op is _sre.SUBPATTERN:
                dentro = melhor(av[3], (ci or bool(av[1] & re.IGNORECASE)) and not av[2] & re.IGNORECASE)
            elif op in (_sre.MAX_REPEAT, _sre.MIN_REPEAT) and av[0] >= 1:
                dentro = melhor(av[2], ci)
            if dentro is not None and len(dentro[0]) > len(achado[0]):
                achado = dentro
        return (corrida, ci) if len(corrida) > len(achado[0]) else achado

    literal, ci = melhor(arvore, global_ci)
    return (literal, ci) if len(literal) >= 3 else None


@lru_cache(maxsize=1024)
def _filtro(padroes: tuple) -> re.Pattern | None:
    """Regex of required literals: a line can match one of the patterns only if it contains one of them."""
    sensiveis, insensiveis = set(), set()
    for p in padroes:
        achado = _literal_obrigatorio(p)
        if achado is None:
            return None
        (insensiveis if achado[1] else sensiveis).add(achado[0])
    partes = ["|".join(map(re.escape, sorted(sensiveis)))] if sensiveis else []
    if insensiveis:
        partes.append("(?i:" + "|".join(map(re.escape, sorted(insensiveis))) + ")")
    return re.compile("|".join(partes)) if partes else None


def _candidatas(padroes, texto: str, inicios: list[int], logicas) -> set[int] | None:
    """Lines that may match (literal prefilter over the whole file), or None when it cannot be prefiltered."""
    filtro = _filtro(tuple(padroes)) if padroes else None
    if filtro is None:
        return None if padroes else set()
    com = {bisect_right(inicios, m.start()) - 1 for m in filtro.finditer(texto)}
    extras = {i for i, (_, fim) in enumerate(logicas) if fim > i and any(k in com for k in range(i, fim + 1))}
    return com | extras


def _casa(padroes, linhas: list[str], i: int, logica: tuple[str, int]) -> bool:
    uniao = _uniao(tuple(padroes))
    linha = linhas[i].lstrip()  # leading indentation never decides a match; scanning it is quadratic
    if any(p.search(linha) for p in uniao):
        return True
    texto, fim = logica
    texto = texto.lstrip()
    if fim <= i or not any(p.search(texto) for p in uniao):
        return False
    return any(p.search(texto) and not any(p.search(linhas[k]) for k in range(i + 1, fim + 1))
               for p in padroes)


def _padroes_sink(lente_: Lente, linguagem: str, texto: str) -> tuple[re.Pattern, ...]:
    """Sink patterns of a language; a composite sink counts only when its 'exige' occurs in the same file."""
    compostos = dict(lente_.compostos).get(linguagem, ())
    if compostos:  # runs of indentation collapsed: scanning deep indentation with `\s*`-led patterns is quadratic
        texto = _BRANCOS.sub(" ", texto)
    contextuais = tuple(sink for sink, exige in compostos if exige.search(texto))
    if lente_.id == "ssrf_xxe_redirect" and linguagem == "python":
        contextuais += _clientes_http(texto)
    return dict(lente_.sinks).get(linguagem, ()) + contextuais


_REQUEST_POR_NOME = re.compile(r"(?<![\w$])(?:[\w$]+\.)*\w*(?i:client|session|http|pool)\w*\.request\(")


def _clientes_http(texto: str) -> tuple[re.Pattern, ...]:
    """Python `.request(` on an HTTP client: a receiver whose name contains client/session/http/pool, or a name the
    file binds to a client constructor (`s = requests.Session()`, `with httpx.Client() as c`)."""
    nomes = set()
    for linha in texto.splitlines():
        if not re.search(r"Session\(|Client\(|PoolManager\(|ConnectionPool\(", linha):
            continue
        a = re.match(r"\s*(?:self\.)?(?P<a>[A-Za-z_]\w*)\s*=\s*(?:await\s+)?(?:requests\.Session|httpx\.(?:Async)?Client|urllib3\."
                     r"(?:PoolManager|HTTPS?ConnectionPool)|aiohttp\.ClientSession)\(", linha)
        if a:
            nomes.add(a.group("a"))
        nomes.update(re.findall(r"(?:requests\.Session|httpx\.(?:Async)?Client|urllib3\.(?:PoolManager|HTTPS?ConnectionPool)|"
                                r"aiohttp\.ClientSession)\([^()\n]{0,200}\)\s+as\s+([A-Za-z_]\w*)", linha))
    padroes = [_REQUEST_POR_NOME]
    if nomes:
        padroes.append(re.compile(r"(?<![\w$.])(?:self\.)?(?:" + "|".join(map(re.escape, sorted(nomes))) + r")\.request\("))
    return tuple(padroes)


_BRANCOS = re.compile(r"[ \t]{2,}")
_TEM_ESPACO = re.compile(r"\s[.()]|[.(]\s|\b(?:java|javax|jakarta)\.[a-z]")
_ESPACO_PONTUACAO = re.compile(r"\s*([.()])\s*")
_QUALIFICADO_JAVA = re.compile(r"\b(?:java|javax|jakarta)\.(?:[a-z]\w*\.)+(?=[A-Z])")


def _normais(logicas) -> dict[int, str]:
    """Statement starts whose text changes once whitespace around `.`/`(`/`)` and Java package qualifiers are
    removed (`Runtime . getRuntime ( )`, chains split over lines, `new java.io.File(`): the sink scan also reads
    that form."""
    saida = {}
    for i, (texto, _) in enumerate(logicas):
        if (i == 0 or logicas[i - 1][1] < i) and _TEM_ESPACO.search(texto) \
                and not re.match(r"\s*(?:import|use|from|package|mod)\b", texto):
            normal = _ESPACO_PONTUACAO.sub(r"\1", _QUALIFICADO_JAVA.sub("", texto))
            if normal != texto:
                saida[i] = normal
    return saida


class _Esgotado(Exception):
    """The global scan budget ran out in the middle of a file: the selection fails open."""


def _achados(lente_: Lente, linguagem: str, caminho: str, linhas: list[str], logicas, indice=None) -> list[Sinal]:
    """Line signals; a sink neutralized by a recognized control is reported as 'guard'."""
    texto = "\n".join(linhas)
    sinks = _padroes_sink(lente_, linguagem, texto)
    grupos = (("sink", sinks), ("source", dict(lente_.fontes).get(linguagem, ())))
    inicios, total = [], 0
    for linha in linhas:
        inicios.append(total)
        total += len(linha) + 1
    candidatas = [_candidatas(padroes, texto, inicios, logicas) for _, padroes in grupos]
    normais = indice.normais(caminho, logicas) if indice is not None else _normais(logicas)
    if indice is not None:  # regex calls actually made: prefilter bytes, then per candidate line and pattern
        indice.gastar(len(linhas) + len(texto) // 64 + sum(
            (len(linhas) if cand is None else len(cand) + len(normais)) * len(_uniao(tuple(padroes)))
            for (_, padroes), cand in zip(grupos, candidatas)))
    for (_, padroes), cand in zip(grupos, candidatas):
        if cand is not None:
            cand.update(i for i, n in normais.items() if any(p.search(n) for p in _uniao(tuple(padroes))))
    achados = []
    for i in range(len(linhas)):
        if i % 64 == 0 and indice is not None and indice.esgotado():
            raise _Esgotado
        achados += [Sinal(caminho, i + 1, "guard" if papel == "sink" and _import_sem_uso(linguagem, linhas, i, texto)
                          else papel)
                    for (papel, padroes), cand in zip(grupos, candidatas)
                    if (cand is None or i in cand) and (_casa(padroes, linhas, i, logicas[i]) or (
                        i in normais and any(p.search(normais[i]) for p in _uniao(tuple(padroes)))))]
    # K8: an import line is never a sink by itself when every use of what it imports is a sink line of its own
    linhas_sink = {s.linha - 1 for s in achados if s.papel == "sink"}
    achados = [Sinal(s.caminho, s.linha, "guard") if s.papel == "sink" and _import_coberto(
        linguagem, linhas, s.linha - 1, linhas_sink) else s for s in achados]
    duros: set[int] = set()
    if lente_.id == "injecao" and linguagem in _APELIDOS:
        achados, duros = _chamadas_de_apelidos(linguagem, caminho, linhas, logicas, achados, indice)
    if lente_.id == "injecao" and linguagem == "python":
        extras = _stdin_de_interpretador(linhas)
        duros = duros | extras
        ja = {s.linha for s in achados if s.papel == "sink"}
        achados = _ordenados(achados + [Sinal(caminho, n, "sink") for n in sorted(extras - ja)])
    neutros = dict(lente_.neutralizadores).get(linguagem, ())
    if not any(s.papel == "sink" for s in achados):
        return achados
    codigo = indice.codigo(caminho) if indice is not None else None
    contexto, saida, tentativas, aberto = _Contexto(linguagem, linhas, logicas, texto, lente_, indice, codigo,
                                                            caminho), [], 0, False
    for s in achados:
        # Once a sink stays open (or the attempt budget runs out) the lens is selected anyway: stop checking.
        if s.papel == "sink" and s.linha in duros:
            aberto = True
        elif s.papel == "sink" and not aberto and tentativas < MAX_NEUTRALIZAR:
            tentativas += 1
            if indice is not None:
                indice.gastar(CUSTO_NEUTRALIZAR * (1 + len(neutros)))
            if _neutralizado(neutros, sinks, contexto, s.linha - 1):
                s = Sinal(s.caminho, s.linha, "guard")
            else:
                aberto = True
        saida.append(s)
    return saida


def _chamadas_de_apelidos(linguagem: str, caminho: str, linhas: list[str], logicas, achados, indice):
    """Calls through an alias of a command-execution function: a sink that no control clears unless every value
    passed is a literal or escaped (then 'guard'). The alias definition line itself is only a reference."""
    definicao = _APELIDOS[linguagem]
    nomes = indice.apelidos(linguagem) if indice is not None else frozenset(
        m.group("a") for m in map(definicao.search, linhas) if m)
    achados = [Sinal(s.caminho, s.linha, "guard") if s.papel == "sink" and definicao.search(linhas[s.linha - 1])
               else s for s in achados]
    sinks = {s.linha for s in achados if s.papel == "sink"}
    novos, duros = [], set()
    codigo = indice.codigo(caminho) if indice is not None else _sem_blocos(linguagem, linhas)
    for i, linha in enumerate(codigo):
        # Dynamic lookup of an exec function (`getattr(subprocess, "run")`, `cp["exec"]`): always an open sink.
        if _EXEC_DINAMICO.search(linha):
            duros.add(i + 1)
            if i + 1 not in sinks:
                novos.append(Sinal(caminho, i + 1, "sink"))
    if not nomes:
        return _ordenados(achados + novos), duros
    # K10: an alias of a non-shell API defined in this file keeps direct-call semantics (argv checked like a call)
    nao_shell = {n for n in nomes if linguagem == "typescript" and _apelido_nao_shell(codigo, n)}
    alternativa = "|".join(map(re.escape, sorted(nomes)))
    chamada = re.compile(r"(?<![\w.$])(?:" + alternativa + r")(?:\s*\(|\.(?:apply|accept|call|run|get|exec)\()")
    uso = re.compile(r"(?<![\w.$])(?:" + alternativa + r")\b")
    for i, linha in enumerate(codigo):
        if definicao.search(linha):
            continue
        sem = _sem_textos(linha)
        # Any use of the alias that is not a direct call (passed on, reassigned, returned): the sink stays open.
        if any(not chamada.match(sem, u.start()) for u in uso.finditer(sem)):
            duros.add(i + 1)
            if i + 1 not in sinks:
                novos.append(Sinal(caminho, i + 1, "sink"))
                sinks.add(i + 1)
            continue
        m = chamada.search(sem)
        if not m:
            continue
        logica = logicas[i][0]
        inicio = logica.find(m.group(0))
        dados = _identificadores(_ESCAPES.sub(" ", logica[max(0, inicio) + len(m.group(0)) - 1:]), None, True)
        if dados and not (nao_shell and re.match(r"(?:" + "|".join(map(re.escape, nao_shell)) + r")\b", m.group(0))):
            duros.add(i + 1)
        if i + 1 not in sinks:
            novos.append(Sinal(caminho, i + 1, "sink" if dados else "guard"))
    return _ordenados(achados + novos), duros


_INTERPRETADOR = r"[\"'](?:/(?:usr/)?bin/)?(?:sh|bash|zsh|dash|python3?|node|ruby|perl)[\"']\s*(?:,\s*[\"']-s?[\"']\s*)?\]"
_POPEN_INTERPRETADOR = re.compile(r"^(?P<r>\s*)(?P<v>[A-Za-z_]\w*)\s*=\s*(?:subprocess\.)?Popen\(\s*\[\s*" + _INTERPRETADOR)
_NAO_LITERAL = r"(?![rbuRBU]{0,2}[\"'][^\"'\n]{0,400}[\"']\s*[,)]|\)|None\b)"


def _stdin_de_interpretador(linhas: list[str]) -> set[int]:
    """L1: `p = Popen(["bash"], stdin=PIPE)` (a literal shell/interpreter reading its program from stdin) and later,
    in the same function, `p.communicate(<non-literal>)` or `p.stdin.write(<non-literal>)`: 1-based sink lines."""
    sinks = set()
    for i, linha in enumerate(linhas):
        m = _POPEN_INTERPRETADOR.match(linha)
        if not m:
            continue
        recuo = len(m.group("r").expandtabs())
        definicao = next((len(re.match(r"\s*", linhas[k]).group(0).expandtabs()) for k in range(i - 1, -1, -1)
                          if re.match(r"\s*(?:async\s+)?def\b", linhas[k])
                          and len(re.match(r"\s*", linhas[k]).group(0).expandtabs()) < recuo), -1)
        v = re.escape(m.group("v"))
        uso = re.compile(r"(?<![\w.])" + v + r"\s*\.\s*(?:communicate\(\s*(?:input\s*=\s*)?|stdin\s*\.\s*write\(\s*)"
                         + _NAO_LITERAL)
        for k in range(i + 1, len(linhas)):
            atual = linhas[k]
            if atual.strip() and not atual.lstrip().startswith("#") and len(atual) - len(atual.lstrip()) <= definicao \
                    and definicao >= 0:
                break
            if re.match(r"\s*" + v + r"\s*=(?!=)", atual):
                break
            if uso.search(atual):
                sinks.add(k + 1)
    return sinks


_EXEC_DINAMICO = re.compile(r"\bgetattr\(\s*(?:subprocess|os|commands|pty)\s*,|\b(?:child_process|childProcess|cp)\s*\[|"
                            r"\brequire\(\s*[\"'](?:node:)?child_process[\"']\s*\)\s*\[")


def _ordenados(achados: list[Sinal]) -> list[Sinal]:
    ordem = {"sink": 0, "guard": 0, "source": 1}
    return sorted(achados, key=lambda s: (s.linha, ordem.get(s.papel, 2)))


class _Contexto:
    """Lazy per-file view used to look for controls in the sink's line, function or file (memoized)."""

    def __init__(self, linguagem: str, linhas: list[str], logicas, texto: str, lente_=None, indice=None,
                 codigo=None, caminho: str = ""):
        self.linguagem, self.linhas, self.logicas, self.texto = linguagem, linhas, logicas, texto
        self.lente, self.indice, self._codigo, self.caminho = lente_, indice, codigo, caminho
        self._funcoes = None
        self._textos: dict[tuple, str] = {}
        self._buscas: dict[tuple, bool] = {}

    @property
    def codigo(self) -> list[str]:
        """Lines with comments and multi-line string/comment bodies blanked (for guard and control scans)."""
        if self._codigo is None:
            self._codigo = _sem_blocos(self.linguagem, self.linhas)
        return self._codigo

    def _chave(self, nome: str, i: int) -> tuple:
        if nome in ("linha", "vizinhanca"):
            return (nome, i)
        if nome == "funcao":
            if self._funcoes is None:
                self._funcoes = (self.indice.escopos(self.caminho) if self.indice is not None
                                 and self.caminho in self.indice.arquivos and self.indice.codigo(self.caminho) is self.codigo
                                 else _escopos(self.linguagem, self.codigo))
            dentro = [(fim - ini, ini, fim) for ini, fim in self._funcoes if ini <= i <= fim]
            if dentro:
                return ("funcao",) + min(dentro)[1:]
        return ("arquivo",)

    def _texto(self, chave: tuple) -> str:
        if chave not in self._textos:
            if chave[0] == "linha":
                texto = self.logicas[chave[1]][0]
            elif chave[0] == "vizinhanca":
                i = chave[1]
                texto = "\n".join(self.codigo[max(0, i - VIZINHANCA):i] + [self.logicas[i][0]])
            elif chave[0] == "funcao":
                texto = "\n".join(self.codigo[chave[1]:chave[2] + 1])
            else:
                texto = "\n".join(self.codigo)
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
            modelo = _preencher(modelo, self.indice, self.caminho)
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
    dados, receptores_ = _caminhos(resto)
    achados = dados + (receptores_ if receptores else [])
    return list(dict.fromkeys(achados))


def _caminhos(texto: str) -> tuple[list[str], list[str]]:
    """Full access paths (`opts.repo`, `job.source`) used as data, and receivers of method calls (`cliente`)."""
    dados, receptores = [], []
    for m in _CAMINHO.finditer(texto):
        if _NAO_DADO.match(texto, m.end()):
            continue
        partes = re.sub(r"\s+", "", m.group(1)).split(".")
        if _ABRE.match(texto, m.end()):
            partes = partes[:-1]
            if not partes:
                continue
            destino = receptores
        else:
            destino = dados
        if partes[0] in ("self", "this") and len(partes) == 1:
            continue
        if partes[0] in _PALAVRAS and partes[0] not in ("self", "this"):
            continue
        if partes[0] in _MODULOS and destino is receptores:
            continue
        if partes[0] in _MODULOS and len(partes) > 1:
            continue
        destino.append(".".join(partes))
    return dados, receptores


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


def _campo_mutavel(contexto: _Contexto, valor: str) -> bool:
    """`this.x`/`self.x`: a field not declared `final` in the file (any call may rebind it)."""
    m = re.fullmatch(r"(?:this|self)\.(?P<n>\w+)", valor)
    if not m:
        return False
    return not any(re.search(r"\bfinal\b[^=;(\n]*\b" + re.escape(m.group("n")) + r"\s*[;=]", l) for l in contexto.codigo)


def _chama_metodo(linha: str) -> bool:
    """The line calls something other than an exception constructor or a control keyword."""
    sem = re.sub(r"\bnew\s+[\w.]+\s*\(|\b(?:if|for|while|switch|catch|return|throw|synchronized)\s*\(", " ", _sem_textos(linha))
    return re.search(r"[\w$]\s*\(", sem) is not None


def _url_mutada(contexto: _Contexto, nome: str, i: int) -> bool:
    """A URL object's host/origin parts are written (`u.host = ..`, `Object.assign(u, ..)`) in the function before
    line i: a host check made on it no longer holds."""
    ini, _, _ = _escopo(contexto, i)
    n = re.escape(nome)
    mutacao = re.compile(r"(?<![\w$.])" + n + r"\.(?:host|hostname|href|port|protocol|origin|username|password|pathname)\s*"
                         r"(?:\+)?=(?!=)|\bObject\.assign\(\s*" + n + r"\b")
    return any(mutacao.search(_sem_textos(contexto.codigo[j])) for j in range(ini, i))


def _derivado_estavel(contexto: _Contexto, derivado: str, valor: str, i: int) -> bool:
    """`derivado` was last assigned from `valor` before line i, and neither name is rebound from there to the sink
    (a check on `u = new URL(base)` says nothing about `base` once `base = base + path`)."""
    uso = re.compile(r"(?<![\w.$])" + re.escape(valor) + r"\b")
    linhas = contexto.linhas
    for d in range(i - 1, -1, -1):
        m = _ATRIBUICAO.match(linhas[d])
        if m and m.group("t") == derivado:
            if not uso.search(linhas[d][m.end():]):
                return False
            if any(_reatribui(linhas[k], valor) or _reatribui(linhas[k], derivado) for k in range(d + 1, i)):
                return False
            return not _campo_mutavel(contexto, valor) or not any(
                _chama_metodo(linhas[k]) for k in range(d + 1, i) if not re.search(r"(?<![\w$.])" + re.escape(derivado)
                                                                                      + r"\b", linhas[k]))
    return False


def _vinculado(n: Neutralizador, contexto: _Contexto, i: int, inicio: int) -> bool:
    logica = contexto.logicas[i][0]
    if n.vincular == "nenhum":
        argumento = _primeiro_argumento(logica[inicio:])
        return (n.limpa is not None and n.limpa.search(argumento) is not None and argumento.strip() != ""
                and not _identificadores(argumento, n.limpa, True))
    alvo, args = _candidatos(_reduzir_papeis(contexto, _declaracao(contexto, i)), n.limpa)

    def direto(valor: str) -> bool:
        return (all(_controle_ok(contexto, c, valor, n.escopo, i) for c in n.controles)
                and not (n.veta is not None and contexto.busca(n.veta, valor, n.escopo, i)))

    def passa(valor: str) -> bool:
        if direto(valor) and not _url_mutada(contexto, valor, i):
            return True
        derivados, origens = contexto.apelidos(valor, i)
        if any(direto(y) for y in derivados if _derivado_estavel(contexto, y, valor, i)) \
                or bool(origens and all(direto(o) for o in origens)):
            return True
        # each argument may carry its own proof: a JSON control above, or a code-level guard/allowlist of its own
        return n.vincular == "todos" and contexto.lente is not None and contexto.indice is not None \
            and _protegido(contexto, valor, i)

    return bool(alvo and passa(alvo)) or bool(args and all(passa(v) for v in args))


def _neutralizado(neutros, sinks, contexto: _Contexto, i: int) -> bool:
    linha, logica = contexto.linhas[i], contexto.logicas[i][0]
    if _SHELL_DINAMICO.search(logica):
        return False
    shell = contexto.lente is not None and contexto.lente.id == "injecao" and _shell_texto(contexto.linguagem, logica)
    for n in neutros:
        if shell and n.vincular != "nenhum":
            continue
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
        if not all(_controle_ok(contexto, c, valor, n.escopo, i) for c in n.controles):
            continue
        if n.veta is not None and contexto.busca(n.veta, valor, n.escopo, i):
            continue
        if n.apaga is not None and any(p.search(n.apaga.sub(" ", logica)) for p in sinks):
            continue
        return True
    return not shell and _por_ajudante(sinks, contexto, i)


@lru_cache(maxsize=1024)
def _alternativas(modelo: str) -> tuple[str, ...]:
    """Top-level `|` alternatives of a control template."""
    partes, nivel, classe, k, inicio = [], 0, False, 0, 0
    while k < len(modelo):
        c = modelo[k]
        if c == "\\":
            k += 2
            continue
        if classe:
            classe = c != "]"
        elif c == "[":
            classe = True
        elif c == "(":
            nivel += 1
        elif c == ")":
            nivel -= 1
        elif c == "|" and nivel == 0:
            partes.append(modelo[inicio:k])
            inicio = k + 1
        k += 1
    return tuple(partes + [modelo[inicio:]])


# A control alternative that checks the value (membership, comparison, prefix, host, ok-flag) is a GUARD: it only
# counts as the condition of a top-level `if` of the sink's function that negates it and always exits. Anything
# else that names the value is a TRANSFORM/binding: the nearest matching statement must be a top-level statement
# before the sink with no later rebinding of the value. `assert` checks never count.
_PALAVRAS_GUARDA = ("contains", "includes", "==", "!=", "startsWith", "starts_with", "startswith", "HasPrefix",
                    "IsLocal", "IsAbs", "isAbsolute", "is_safe_url", "url_has_allowed", "matches!", "!ok", "Contains",
                    "is_relative_to", "in\\b", "in\\s", "\\[\\s*@v@", "if\\s", "if\\b")


def _es_guarda(modelo: str) -> bool:
    return any(w in modelo for w in _PALAVRAS_GUARDA)


_RECEPTOR_LISTA = re.compile(r"(?P<r>[\w$.]+?)\s*(?:\.\s*(?:includes|has|contains|containsKey|Contains)\(|\[)"
                             r"|slices\.Contains\(\s*(?P<s>[\w.]+)|\bin\s+(?P<p>[\w.]+)")


def _controle_ok(contexto: _Contexto, modelo: str, valor: str, escopo: str, i: int) -> bool:
    # segredos controls describe the secret's name (read from env / secret store), not a data-flow check
    if MARCA_VARIAVEL not in modelo or (contexto.lente is not None and contexto.lente.id == "segredos"):
        return contexto.busca(modelo, valor, escopo, i)
    return any(_alternativa_ok(contexto, a, valor, escopo, i) for a in _alternativas(modelo))


def _alternativa_ok(contexto: _Contexto, modelo: str, valor: str, escopo: str, i: int) -> bool:
    if MARCA_VARIAVEL not in modelo:
        return contexto.busca(modelo, valor, escopo, i)
    if "assert" in modelo:
        return False
    padrao = _compilar(_preencher(modelo, contexto.indice, contexto.caminho), valor)
    if _es_guarda(modelo):
        return _guarda_json(contexto, padrao, valor, i)
    if escopo == "linha":
        return padrao.search(contexto.logicas[i][0]) is not None
    return _ligado(contexto, padrao, valor, escopo, i)


def _guarda_json(contexto: _Contexto, padrao: re.Pattern, valor: str, i: int) -> bool:
    ini, _, proprio = _escopo(contexto, i)
    if not proprio:
        return False
    codigo = contexto.codigo
    if _reatribui(codigo[i], valor):  # the sink statement creates the value: the very next statement guards it
        j = next((x for x in range(contexto.logicas[i][1] + 1, len(codigo)) if codigo[x].strip()), None)
        return j is not None and _recuo(codigo[j]) == _recuo(codigo[i]) and _no_topo(contexto, i, j) \
            and _escopo(contexto, j)[:2] == _escopo(contexto, i)[:2] and _linha_guarda(contexto, padrao, valor, j)
    ultima = _ultima_atribuicao(contexto, valor, ini, i)
    for k in range(i - 1, ini, -1):
        if ultima is not None and k <= ultima:
            return False
        if _IF_SIMPLES.match(codigo[k]) and (_no_topo(contexto, k, i) or _no_topo_laco(contexto, k, i)) \
                and _linha_guarda(contexto, padrao, valor, k):
            return True
    return False


def _linha_guarda(contexto: _Contexto, padrao: re.Pattern, valor: str, k: int) -> bool:
    """Line k is `if <negated check matching padrao>` (no conjunction) whose block always exits, and every
    collection it looks values up in is an immutable literal allowlist."""
    linha = contexto.codigo[k]
    if not _IF_SIMPLES.match(linha):
        return False
    sem = _sem_textos(linha)
    corpo = _corpo_na_linha(sem, contexto.linguagem == "python")
    if corpo is None:
        return False
    condicao, condicao_sem = contexto.linhas[k][:len(sem) - len(corpo)], sem[:len(sem) - len(corpo)]
    if not _saida(contexto, k):
        return False
    if not _CONJUNCAO.search(condicao_sem) and re.search(r"\bnot\b|!", condicao_sem):
        return bool(padrao.search(condicao)) and _receptores_constantes(contexto, condicao, valor)
    # M1d: extra top-level disjuncts never weaken an exit guard (none of them may assign anything)
    partes = _partes_disjuntas(contexto, k)
    return any(not _CONJUNCAO.search(_sem_textos(x)) and re.search(r"\bnot\b|!", _sem_textos(x))
               and padrao.search(x) and _receptores_constantes(contexto, x, valor) for x in partes)


def _partes_disjuntas(contexto: _Contexto, k: int) -> list[str]:
    """Top-level disjuncts of the condition of the `if` at line k when there are at least two and none assigns
    anything; else []."""
    inteira = _condicao(contexto, k)
    if inteira is None:
        return []
    inteira = inteira.strip()
    if inteira.startswith("(") and inteira.endswith(")") and len(_disjuntos(inteira, contexto.linguagem)) == 1:
        inteira = inteira[1:-1].strip()
    partes = _disjuntos(inteira, contexto.linguagem)
    if len(partes) < 2 or any(_ATRIBUI_EM.search(_sem_textos(x)) for x in partes):
        return []
    return partes


def _receptores_constantes(contexto: _Contexto, texto: str, valor: str) -> bool:
    """Every collection the check looks the value up in is an immutable literal allowlist of the file."""
    listas = re.compile(_preencher(_LISTA, contexto.indice, contexto.caminho))
    for m in _RECEPTOR_LISTA.finditer(texto):
        nome = m.group("r") or m.group("s") or m.group("p")
        if nome and not nome.startswith(valor) and not listas.fullmatch(nome):
            return False
    return True


def _ligado(contexto: _Contexto, padrao: re.Pattern, valor: str, escopo: str, i: int) -> bool:
    ini, fim, proprio = _escopo(contexto, i)
    codigo = contexto.codigo
    if proprio and _reatribui(codigo[i], valor):
        # the sink statement creates the value (e.g. a parser factory): its configuration must follow at once, at the
        # same level, before any other use of the value
        uso = re.compile(r"(?<![\w$.])" + re.escape(valor) + r"\b")
        for k in range(contexto.logicas[i][1] + 1, fim + 1):
            if not uso.search(codigo[k]):
                continue
            if not re.match(r"\s*" + re.escape(valor) + r"\s*\.\s*set\w*\(", codigo[k]) \
                    or _recuo(codigo[k]) != _recuo(codigo[i]) or not _no_topo(contexto, i, k):
                return False
            if padrao.search(contexto.logicas[k][0]):
                return True
        return False
    if proprio:
        for k in range(i - 1, ini - 1, -1):
            if padrao.search(contexto.logicas[k][0]) and _sem_comentarios_ok(codigo, k):
                return (k == ini or _no_topo(contexto, k, i)) and not any(
                    _reatribui(codigo[j], valor) for j in range(k + 1, i))
        # a name derived after the sink (not used by the sink itself): its only binding in the function must match
        uso = re.compile(r"(?<![\w$.])" + re.escape(valor) + r"\b")
        ligacoes = [k for k in range(ini, fim + 1) if _reatribui(codigo[k], valor)]
        if not uso.search(contexto.logicas[i][0]) and len(ligacoes) == 1 and ligacoes[0] > i \
                and padrao.search(contexto.logicas[ligacoes[0]][0]):
            return True
    if escopo != "arquivo":
        return False
    fora = [k for k in range(len(codigo)) if contexto._chave("funcao", k)[0] != "funcao"
            and padrao.search(contexto.logicas[k][0]) and _sem_comentarios_ok(codigo, k)]
    return len(fora) == 1 and not any(_reatribui(codigo[j], valor) for j in range(len(codigo)) if j != fora[0])


def _sem_comentarios_ok(codigo: list[str], k: int) -> bool:
    """The statement is code (not blanked away as comment or multi-line literal)."""
    return bool(codigo[k].strip())


def _shell_texto(linguagem: str, logica: str) -> bool:
    """Shell execution whose command string is not a plain literal: only a recognized escape of every value
    (a `nenhum` neutralizer) can clear it."""
    padrao = _SHELL_TEXTO.get(linguagem)
    if padrao is None:
        return False
    for m in padrao.finditer(logica):
        if not _LITERAL_PURO.match(_primeiro_argumento(logica[m.start():])):
            return True
    return False


def _recuo(linha: str) -> int:
    return len(linha) - len(linha.lstrip())


def _argumentos(texto: str) -> list[str]:
    """Top-level arguments of the call whose '(' is the first one in `texto`."""
    inicio = texto.find("(")
    if inicio < 0:
        return []
    args, nivel, marca = [], 0, inicio + 1
    for k in range(inicio + 1, len(texto)):
        c = texto[k]
        if c in "([{":
            nivel += 1
        elif c in ")]}":
            if nivel == 0:
                return args + [texto[marca:k]]
            nivel -= 1
        elif c == "," and nivel == 0:
            args.append(texto[marca:k])
            marca = k + 1
    return args + [texto[marca:]]


def _fim_chamada(texto: str) -> int:
    """Index just after the call whose '(' is the first one in `texto` (len(texto) if unbalanced)."""
    nivel = 0
    for k in range(texto.find("("), len(texto)):
        if texto[k] == "(":
            nivel += 1
        elif texto[k] == ")":
            nivel -= 1
            if nivel == 0:
                return k + 1
    return len(texto)


def _nomes_importados(linguagem: str, m: re.Match) -> list[str]:
    grupos = m.groupdict()
    if linguagem in ("go", "java") or (linguagem == "python" and grupos.get("m")):
        nome = grupos.get("a") or (grupos.get("m") or "").replace("/", ".").split(".")[-1]
        if linguagem == "go" and re.fullmatch(r"v\d+", nome or ""):
            nome = (grupos.get("m") or "").split("/")[-2]
        return [nome] if nome else []
    if linguagem == "rust":
        return re.findall(r"\w+", grupos.get("n") or "") if grupos.get("n") else [(grupos.get("m") or "").split("::")[-1]]
    texto = grupos.get("n") or grupos.get("r") or ""
    return [x for x in re.findall(r"(?:\bas\s+)?(\w+)", re.sub(r"\b\w+\s+as\s+", "", texto)) if x not in ("type", "as")]


def _import_sem_uso(linguagem: str, linhas: list[str], i: int, texto: str) -> bool:
    """An import line is not a sink by itself: only when none of the imported names is used in the file."""
    padrao = _IMPORTS.get(linguagem)
    m = padrao.match(linhas[i]) if padrao else None
    if not m:
        return False
    nomes = [n for n in _nomes_importados(linguagem, m) if n and n != "_"]
    apelido = _APELIDOS.get(linguagem)
    resto = "\n".join(l for k, l in enumerate(linhas)
                      if k != i and not (apelido and apelido.search(l)) and not (padrao.match(l)))
    return not any(re.search(r"(?<![\w$.])" + re.escape(n) + r"\b", resto) for n in nomes)


def _import_coberto(linguagem: str, linhas: list[str], i: int, linhas_sink: set[int]) -> bool:
    """The import at line i is used, and only on lines that are sinks themselves (the call sites decide)."""
    padrao = _IMPORTS.get(linguagem)
    m = padrao.match(linhas[i]) if padrao else None
    if not m:
        return False
    nomes = [n for n in _nomes_importados(linguagem, m) if n and n != "_"]
    uso = re.compile(r"(?<![\w$.])(?:" + "|".join(map(re.escape, nomes)) + r")\b") if nomes else None
    usos = [k for k, l in enumerate(linhas) if k != i and uso is not None and not padrao.match(l) and uso.search(l)]
    if linguagem == "go":  # M7c: calls of encode-only members are not decoder uses
        return bool(usos) and all(k in linhas_sink or all(
            re.match(r"\s*\.\s*(?:NewEncoder|Marshal|MarshalIndent)\(", linhas[k][u.end():]) for u in uso.finditer(linhas[k]))
            for k in usos)
    return bool(usos) and all(k in linhas_sink for k in usos)


def _parametros(linguagem: str, linhas: list[str], ini: int, nome: str) -> list[str]:
    cabeca = " ".join(linhas[ini:ini + 6])
    pos = re.search(r"\b" + re.escape(nome) + r"\s*(?:<[^()\n]{0,80}>)?\s*\(", cabeca)
    if not pos:
        return []
    saida = []
    for arg in _argumentos(cabeca[pos.end() - 1:]):
        arg = re.sub(r"@\w+(?:\([^()]*\))?|\bmut\b|\bfinal\b|&", " ", arg.split("=")[0]).strip()
        palavras = re.findall(r"[A-Za-z_]\w*", arg.split(":")[0] if ":" in arg else arg)
        if not palavras:
            continue
        saida.append(palavras[-1] if linguagem == "java" else palavras[0])
    if saida and saida[0] in ("self", "cls"):
        saida = saida[1:]
    return saida


class _Resumo(NamedTuple):
    """Helper summary: parameter positions checked by a guard that raises/panics (`exc`), that makes the helper
    return an error (`err`), positions for which every return is the positive check (`pred`), and whether every
    returned value is a literal or a checked value (`retorna`)."""
    exc: frozenset
    err: frozenset
    pred: frozenset
    retorna: bool
    sentinela: bool = False  # some return is only a null/false sentinel: callers must exclude it before the sink
    primeiro: bool = False  # M4a: every return is a same-length tuple whose first element is checked (no sentinel)


_RESUMO_VAZIO = _Resumo(frozenset(), frozenset(), frozenset(), False)
_ATRIBUICAO_NOME = re.compile(
    r"(?<![\w$.])(?:(?:self|this|cls)\.)?(?P<n>[A-Za-z_]\w*)\s*(?::\s*[\w\[\]<>&;., ]{1,60})?\s*(?::=|(?<![=!<>])=)(?![=>])")
_MUTACAO = re.compile(
    r"(?<![\w$])(?:(?:self|this|cls)\.)?(?P<n>[A-Za-z_]\w*)\s*(?:\.\s*(?:add|append|push|update|extend|insert|set|put|"
    r"setdefault|splice|unshift|putAll|addAll|putIfAbsent|merge|compute|computeIfAbsent|entry|insert_str|push_back|"
    r"push_front|appendleft|__setitem__|__ior__)\s*\(|\[[^\]\n]{0,200}\]\s*(?:<<|>>|[-+*/%|&^])?=(?![=>])"
    r"|(?:<<|>>|[-+*/%|&^])=(?![=>]))|\bglobal\s+(?P<g>\w+(?:\s*,\s*\w+){0,20})")
_CAST_OU_ATRIBUTO = re.compile(  # `NAME as T` casts, and `module.NAME = ...` rebinds from any file
    r"(?<![\w$.])(?P<n>[A-Za-z_]\w*)\s+as\b(?!\s+const\b)|(?<=[\w$\])])(?<!self)(?<!this)(?<!cls)\.\s*(?P<n2>[A-Za-z_]\w*)\s*"
    r"(?:(?:<<|>>|\*\*|//|[-+*/%&|^:])?=)(?![=>])")
_USO_SOLTO = re.compile(
    r"(?:(?P<f>\b(?:sorted|join|Join|len|list|tuple|frozenset|set|iter|enumerate|Contains|repr|str|keys|values|freeze|"
    r"unmodifiable\w*)\s*)?\(|[,=]|\breturn)\s*(?:(?:self|this|cls)\.)?(?P<n>[A-Za-z_]\w*)\s*(?=[,);\]}]|$)")
_EMBRULHOS = re.compile(
    r"\bnew\s+\w+(?:<[^>\n]{0,80}>)?|\b(?:frozenset|set|tuple|dict|Set\.of|List\.of|Map\.of|Map\.entry|Arrays\.asList|"
    r"\w+::from|vec!|phf_set!|phf_map!)|map\[[^\]\n]{0,60}\][\w.*\[\]]{0,60}|\[\][\w.*]{1,60}|<[\w\s,<>?]{1,80}>"
    r"|\bas\s+const\b|\b(?:true|false|True|False|None|null|nil)\b|-?\b\d[\w.]*")
_DEF_REGEX = re.compile(
    r"^\s*(?:(?:pub(?:\([^)\n]*\))?|static|const|let|var|final|private|public|protected|readonly|export)\s+)*"
    r"(?:[\w<>\[\]]+\s+)?(?P<n>[A-Za-z_]\w*)\s*(?::\s*[^=\n]{1,80}?)?\s*:?=\s*(?:Lazy::new\(\s*(?:move\s*)?\|\|\s*)?"
    r"(?:(?:re\.compile|regexp\.MustCompile|regexp\.Compile|Regex::new|Pattern\.compile|new\s+RegExp)\(\s*(?P<raw>r?)"
    r"(?P<h>#{0,3})(?P<q>[\"'\x60])(?P<p>[^\"'\x60\n]{1,300})(?P=q)(?P=h)\s*\)|/(?P<l>[^/\n]{1,300})/(?P<fl>[a-z]{0,4})\s*;?\s*$)")


def _saldo_chaves(texto: str) -> int:
    sem = _TEXTOS.sub(" ", texto)
    return sum(sem.count(c) for c in "([{") - sum(sem.count(c) for c in ")]}")


def _texto_declaracao(linhas: list[str], k: int, inicio: int) -> str | None:
    texto, j = linhas[k][inicio:], k
    while _saldo_chaves(texto) > 0 and j + 1 < len(linhas) and j - k < 200:
        j += 1
        texto += "\n" + linhas[j]
    return None if _saldo_chaves(texto) > 0 else texto


def _so_literais(linhas: list[str], k: int, inicio: int) -> bool:
    """The collection whose value starts at column `inicio` of line k is built only from literals."""
    texto = _texto_declaracao(linhas, k, inicio)
    if texto is None:
        return False
    texto = re.sub(r"^\s*Object\.freeze\s*\(", "", texto)
    if not _EMBRULHO_LISTA.match(texto):
        return False
    for m in _TEXTOS.finditer(texto):
        if (m.group("f") and "{" in (m.group("fc") or "")) or "${" in (m.group("tc") or ""):
            return False
    resto = _EMBRULHOS.sub(" ", _TEXTOS.sub(" ", texto))
    return re.fullmatch(r"[\s\[\](){},:;&]*", resto) is not None


class _Indice:
    """Function summaries over every analyzed file (lazy): which parameters a function checks for a lens, whether
    every value it returns is checked; constant literal allowlists and safe compiled regexes."""

    def __init__(self, arquivos, limite: float = float("inf"), trabalho: float = float("inf")):
        self.arquivos, self.limite, self.trabalho, self.gasto, self.por_tempo = arquivos, limite, trabalho, 0, False
        self._codigo = {}
        self._defs, self._resumos, self._listas, self._apelidos = None, {}, None, None
        self._regexes, self._contagem, self._funcoes, self._escopos = None, None, {}, {}

    def esgotado(self) -> bool:
        """Budget exhausted: deterministic work units first; the wall-clock cap is only a safety net (its trigger
        is logged as non-reproducible). Whole-project facts are then reported as unknown (no suppression)."""
        if self.gasto > self.trabalho:
            return True
        if time.monotonic() > self.limite:
            if not self.por_tempo:
                _LOG_LENTES.warning("lens selection hit the %.0f s wall-clock cap: result is not reproducible",
                                    ORCAMENTO_SEGUNDOS)
            self.por_tempo = True
            return True
        return False

    def gastar(self, unidades: int) -> None:
        self.gasto += unidades
        if self.esgotado():
            raise _Esgotado

    def funcoes(self, caminho: str) -> list[tuple[str, int, int]]:
        if caminho not in self._funcoes:
            self._funcoes[caminho] = _funcoes(self.arquivos[caminho][0], self.codigo(caminho), minimo=1)
        return self._funcoes[caminho]

    def escopos(self, caminho: str) -> list[tuple[int, int]]:
        if caminho not in self._escopos:
            self._escopos[caminho] = _escopos(self.arquivos[caminho][0], self.codigo(caminho), self.funcoes(caminho))
        return self._escopos[caminho]

    def normais(self, caminho: str, logicas) -> dict[int, str]:
        chave = ("normais", caminho)
        if chave not in self._resumos:
            self._resumos[chave] = _normais(logicas)
        return self._resumos[chave]

    def codigo(self, caminho: str) -> list[str]:
        """Blanked code of the file, computed on first use; past the budget a new file is never prepared."""
        if caminho not in self._codigo:
            if self.esgotado():
                raise _Esgotado
            self.gastar(len(self.arquivos[caminho][1]))
            self._codigo[caminho] = _sem_blocos(*self.arquivos[caminho])
        return self._codigo[caminho]

    def apelidos(self, linguagem: str) -> frozenset:
        if self._apelidos is None:
            self._apelidos = {}
            for c, (ling, _) in self.arquivos.items():
                padrao = _APELIDOS.get(ling)
                if padrao:
                    self._apelidos.setdefault(ling, set()).update(
                        m.group("a") for m in map(padrao.search, self.codigo(c)) if m)
        return frozenset(self._apelidos.get(linguagem, ()))

    def _constantes(self) -> set[str]:
        """Names bound exactly once in all files, never mutated, never passed or aliased as a bare value."""
        if self._contagem is None:
            # Only names that could be an allowlist or a regex constant are ever queried: scan just the lines that
            # mention one of them (same per-line matches, so the result for those names is unchanged).
            candidatos = set()
            self.gasto += sum(len(linhas) for _, linhas in self.arquivos.values())
            for c, (_, linhas) in self.arquivos.items():
                candidatos.update(m.group("n") for m in map(_DEFINICAO_LISTA.match, self.codigo(c))
                                  if m and _NOME_LISTA.fullmatch(m.group("n")))
                candidatos.update(m.group("n") for m in map(_DEF_REGEX.match, self.codigo(c)) if m)
            contagem, excluidos = {}, set()
            mencao = (re.compile(r"(?<![\w$])(?:" + "|".join(map(re.escape, sorted(candidatos))) + r")(?![\w$])")
                      if candidatos else None)
            for codigo in map(self.codigo, self.arquivos):
                if mencao is None:
                    break
                if self.esgotado():
                    contagem, excluidos = {}, set()
                    break
                inicios, total = [], 0
                for linha in codigo:
                    inicios.append(total)
                    total += len(linha) + 1
                for k in sorted({bisect_right(inicios, m.start()) - 1 for m in mencao.finditer("\n".join(codigo))}):
                    linha = codigo[k]
                    sem = _TEXTOS.sub('""', linha)
                    for m in _ATRIBUICAO_NOME.finditer(sem):
                        contagem[m.group("n")] = contagem.get(m.group("n"), 0) + 1
                    for m in _MUTACAO.finditer(sem):
                        excluidos.update([m.group("n")] if m.group("n") else re.findall(r"\w+", m.group("g")))
                    excluidos.update(m.group("n") for m in _USO_SOLTO.finditer(sem) if not m.group("f"))
                    excluidos.update(m.group("n") or m.group("n2") for m in _CAST_OU_ATRIBUTO.finditer(sem))
            self._contagem = {n for n, q in contagem.items() if q == 1 and n not in excluidos}
        return self._contagem

    def listas(self, caminho: str | None = None) -> str:
        """Regex of the constant collections of file `caminho` that are immutable, built only from literals, bound
        once and never mutated or passed on (keyed by file: a name in another file or language never counts)."""
        if self._listas is None:
            self._listas = {}
        if caminho not in self._listas:
            nomes, constantes = set(), self._constantes()
            if caminho in self.arquivos:
                ling, linhas = self.arquivos[caminho]
                for k, linha in enumerate(self.codigo(caminho)):
                    m = _DEFINICAO_LISTA.match(linha)
                    if not m or m.group("n") not in constantes or m.group("n") in _PALAVRAS:
                        continue
                    if (_NOME_LISTA.fullmatch(m.group("n")) and _imutavel(ling, linhas, k, m.start("r"))
                            and _so_literais(linhas, k, m.start("r"))):
                        nomes.add(m.group("n"))
            nomes = sorted(nomes)[:500]
            self._listas[caminho] = (r"(?:(?:self|this|cls)\.)?(?:" + "|".join(map(re.escape, nomes)) + ")"
                                     if nomes else "(?!)")
        return self._listas[caminho]

    def regexes(self, caminho: str | None = None) -> tuple[str, str]:
        """(anchored, full-match) alternations of the names of file `caminho` bound once to a safe pattern literal."""
        if self._regexes is None:
            self._regexes = {}
        if caminho not in self._regexes:
            constantes, ancoradas, corpos = self._constantes(), set(), set()
            for linha in (self.codigo(caminho) if caminho in self.arquivos else ()):
                m = _DEF_REGEX.match(linha)
                if not m or m.group("n") not in constantes or (
                        self.arquivos[caminho][0] == "typescript" and re.match(r"\s*(?:export\s+)?(?:let|var)\b", linha)):
                    continue  # M10b-4: a rebindable `let`/`var` binding is never a constant pattern
                if m.group("l") is not None and m.group("fl") not in ("", "i"):
                    continue
                padrao = m.group("p") if m.group("p") is not None else m.group("l")
                cru = m.group("l") is not None or m.group("raw") or m.group("q") == "\x60"
                e = _E1 if cru else _E12 if self.arquivos[caminho][0] == "python" else _E2
                if re.fullmatch(_ancorado(e), padrao):
                    ancoradas.add(m.group("n"))
                    corpos.add(m.group("n"))
                elif re.fullmatch(r"\^?" + _seguro(e) + r"\$?", padrao):
                    corpos.add(m.group("n"))

            def alternativa(nomes):
                nomes = sorted(nomes)[:500]
                return "(?:" + "|".join(map(re.escape, nomes)) + ")" if nomes else "(?!)"
            self._regexes[caminho] = (alternativa(ancoradas), alternativa(corpos))
        return self._regexes[caminho]

    def defs(self, linguagem: str, nome: str) -> list[tuple[str, int, list[str], list[str]]]:
        """(file, first line, parameters, blanked body) of each definition (test files included: `resumo` keeps
        them for same-file calls only)."""
        if self._defs is None:
            self._defs, self._defs_prontas = {}, {}
            self.gasto += sum(len(linhas) for _, linhas in self.arquivos.values())
            for c, (ling, _) in self.arquivos.items():
                if ling == CONFIG:  # test files are indexed for same-file calls only (see resumo)
                    continue
                if self.esgotado():  # an incomplete index could hide a second candidate: report none at all
                    self._defs = {}
                    break
                codigo = self.codigo(c)
                testes = [(j, _fim_chaves(codigo, j)) for j in range(len(codigo) - 1)
                          if re.search(r"#\[cfg\(test\)\]", self.arquivos[c][1][j])] if ling == "rust" else []
                for nome_, ini, fim in (f for f in self.funcoes(c) if len(f[0]) >= 3):
                    if any(a <= ini <= b for a, b in testes):
                        continue
                    self._defs.setdefault((ling, nome_), []).append((c, ini, fim))
        chave = (linguagem, nome)
        if chave not in self._defs_prontas:
            self._defs_prontas[chave] = [(c, ini, _parametros(linguagem, self.codigo(c), ini, nome),
                                          self.codigo(c)[ini:fim + 1]) for c, ini, fim in self._defs.get(chave, [])]
        return self._defs_prontas[chave]

    def citado_fora(self, nome: str, caminho: str) -> bool:
        """`nome` occurs (as a whole word) in some analysed file other than `caminho`."""
        chave = ("citado", nome)
        if chave not in self._resumos:
            ref = re.compile(r"(?<![\w$])" + re.escape(nome) + r"(?![\w$])")
            self.gastar(sum(len(linhas) for _, linhas in self.arquivos.values()) // 8)
            self._resumos[chave] = frozenset(c for c in self.arquivos if ref.search("\n".join(self.codigo(c))))
        return bool(self._resumos[chave] - {caminho})

    def atributo_religado(self, nome: str) -> bool:
        """Some analysed file rebinds `x.nome = ...`."""
        chave = ("religado", nome)
        if chave not in self._resumos:
            rebind = re.compile(r"\.\s*" + re.escape(nome) + r"\s*=(?!=)")
            self.gastar(sum(len(linhas) for _, linhas in self.arquivos.values()) // 8)
            self._resumos[chave] = any(rebind.search("\n".join(self.codigo(c))) for c in self.arquivos)
        return self._resumos[chave]

    def classes(self, caminho: str, linha: int) -> tuple[str, ...]:
        """Names of the classes/impl blocks enclosing `linha`, innermost first."""
        chave = ("classes", caminho, linha)
        if chave not in self._resumos:
            self._resumos[chave] = _classes(self.arquivos[caminho][0], self.codigo(caminho), linha)
        return self._resumos[chave]

    def resumo(self, lente_: Lente, linguagem: str, nome: str, caminho: str = "", qualificador: str | None = "",
               linha: int | None = None, aguarda: bool = False) -> _Resumo:
        """Summary of the single definition the call at `linha` of `caminho` resolves to:
        - unqualified: a function of the same file (module level or a method of an enclosing class), else the one
          named by an explicit import of an analysed file/module;
        - self/this: a method of the caller's own innermost class/impl;
        - a qualifier: case-sensitive class/impl name of the definition's own innermost class (Java: also the file
          name, and no import binding the name to another package), or a module imported under that name.
        Anything else, an async helper called without await, or uncertain lexing in the helper → empty summary."""
        if linha is None or caminho not in self.arquivos:
            return _RESUMO_VAZIO
        # K16: a helper in a test-named file resolves only for calls from that same file (test doubles never
        # resolve across files)
        candidatos = [d for d in self.defs(linguagem, nome) if d[0] == caminho or not _TESTE.search(d[0])]
        q = (qualificador or "").strip()
        q = q[:-2] if q.endswith("::") else q[:-1] if q.endswith(".") else q
        meu = self.classes(caminho, linha)
        codigo = self.codigo(caminho)
        if q in ("self", "this"):
            escolhidos = [d for d in candidatos if d[0] == caminho and meu and self.classes(d[0], d[1])[:1] == meu[:1]]
        elif not q:
            escolhidos = [d for d in candidatos if d[0] == caminho and
                          (not self.classes(d[0], d[1]) or self.classes(d[0], d[1])[0] in meu)]
            if not escolhidos and not any(d[0] == caminho for d in candidatos):
                modulo = _modulo_importado(linguagem, codigo, nome, False)
                escolhidos = [d for d in candidatos if modulo and _do_modulo(caminho, d[0], modulo, linguagem)
                              and not self.classes(d[0], d[1])]
        elif re.fullmatch(r"[A-Za-z_]\w*", q):
            modulo = _modulo_importado(linguagem, codigo, q, True)
            escolhidos = []
            for d in candidatos:
                deles = self.classes(d[0], d[1])
                if deles and deles[0] == q and (linguagem != "java" or (
                        len(deles) == 1 and PurePosixPath(d[0]).stem == q
                        and _pacote_ok(codigo, q, self.codigo(d[0])))):
                    if linguagem != "rust" or d[0] == caminho:
                        escolhidos.append(d)
                elif not deles and linguagem != "java" and modulo and _do_modulo(caminho, d[0], modulo, linguagem):
                    escolhidos.append(d)
        else:
            escolhidos = []
        if len(escolhidos) != 1:
            return _RESUMO_VAZIO
        c, ini, params, corpo = escolhidos[0]
        if _ASSINCRONA.search(self.codigo(c)[ini]) and not aguarda:
            return _RESUMO_VAZIO
        if any(ini <= k <= ini + len(corpo) for k in self.codigo(c).incertas):
            return _RESUMO_VAZIO
        chave = (lente_.id, c, ini)
        if chave not in self._resumos:
            self._resumos[chave] = _RESUMO_VAZIO
            self._resumos[chave] = _resumir(lente_, linguagem, params, corpo, self, c)
        return self._resumos[chave]


_ASSINCRONA = re.compile(r"\basync\b")
_CLASSE = re.compile(r"^\s*(?:(?:pub(?:\([^)\n]*\))?|public|private|protected|static|final|abstract|export|default|"
                     r"sealed|unsafe)\s+)*(?:class|interface|enum|record|struct|trait|object|impl(?:<[^>\n]*>)?)\s+"
                     r"(?:[\w:<>, ]+?\s+for\s+)?(?:\w+::)*(?P<n>[A-Za-z_]\w*)")


def _classes(linguagem: str, codigo: list[str], linha: int) -> tuple[str, ...]:
    nomes, alvo = [], linha
    for h in range(linha, -1, -1):
        m = _CLASSE.match(codigo[h])
        if not m or (h == linha and linha != alvo):
            continue
        if linguagem == "python":
            recuo = _recuo(codigo[h])
            contem = all(not codigo[j].strip() or _recuo(codigo[j]) > recuo for j in range(h + 1, alvo + 1)) and h < alvo
        else:
            contem = h <= alvo <= _fim_chaves(codigo, h) and (h < alvo or "{" in codigo[h])
        if contem:
            nomes.append(m.group("n"))
            alvo = h
    return tuple(nomes)


def _modulo_importado(linguagem: str, codigo: list[str], nome: str, como_modulo: bool) -> str | None:
    """Module path an import of the caller's file binds `nome` to (only analysable, local forms), or None."""
    n = re.escape(nome)
    for linha in codigo:
        if linguagem == "python":
            m = re.match(r"\s*from\s+(?P<m>\.*[\w.]*)\s+import\s+(?P<n>[^#\n]+)", linha)
            if m and not como_modulo and re.search(r"(?<![\w.])" + n + r"\s*(?:,|\)|$)", m.group("n")):
                return m.group("m")
            if m and como_modulo and re.search(r"(?<![\w.])" + n + r"\s*(?:,|\)|$)", m.group("n")):
                return m.group("m") + ("" if m.group("m").endswith(".") else ".") + nome
            m = re.match(r"\s*import\s+(?P<m>[\w.]+)(?:\s+as\s+(?P<a>\w+))?\s*$", linha)
            if m and como_modulo and (m.group("a") or m.group("m").split(".")[-1]) == nome:
                return m.group("m")
        elif linguagem == "typescript":
            m = re.match(r"\s*import\s+(?P<n>[^;\n]+?)\s+from\s+[\"'](?P<m>\.{1,2}/[^\"'\n]+)[\"']", linha)
            if m and (re.search(r"\*\s*as\s+" + n + r"\b", m.group("n")) if como_modulo
                      else re.search(r"\{[^}]*(?<![\w$])" + n + r"(?![\w$])(?!\s+as\b)[^}]*\}", m.group("n"))):
                return m.group("m")
        elif linguagem == "rust":
            m = re.match(r"\s*use\s+(?P<m>(?:crate|self|super)(?:::\w+)*)::(?P<n>\w+)\s*;", linha)
            if m and m.group("n") == nome:
                return m.group("m") + ("::" + nome if como_modulo else "")
            m = re.match(r"\s*(?:pub\s+)?mod\s+(?P<n>\w+)\s*;", linha)
            if m and como_modulo and m.group("n") == nome:
                return nome
    return None


_EXTENSOES_TS = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")


def _termina_em(caminho: str, sufixo: str) -> bool:
    return caminho == sufixo or caminho.endswith("/" + sufixo)


def _do_modulo(importador: str, caminho: str, modulo: str, linguagem: str) -> bool:
    """The file is the module an import of `importador` names, resolved against the importer's own path: Python
    relative dots from the importer's package or a dotted path the file path ends with; a TS relative specifier
    from the importer's directory (extensions, index files); Rust `crate::`/`mod` paths the file path ends with.
    Anything else → False (no credit)."""
    pasta = posixpath.dirname(importador)
    if linguagem == "python":
        pontos = len(modulo) - len(modulo.lstrip("."))
        resto = modulo[pontos:].replace(".", "/")
        if pontos:
            base = pasta
            for _ in range(pontos - 1):
                base = posixpath.dirname(base)
            alvo = posixpath.normpath(posixpath.join(base, resto)) if resto else base
            return bool(alvo) and not alvo.startswith("..") and caminho in (alvo + ".py", alvo + "/__init__.py")
        return bool(resto) and (_termina_em(caminho, resto + ".py") or _termina_em(caminho, resto + "/__init__.py"))
    if linguagem == "typescript":
        if not modulo.startswith(("./", "../")):
            return False
        alvo = posixpath.normpath(posixpath.join(pasta, modulo))
        if alvo.startswith(".."):
            return False
        return caminho == alvo or any(caminho in (alvo + e, alvo + "/index" + e) for e in _EXTENSOES_TS)
    if linguagem == "rust":
        partes = modulo.split("::")
        if partes[0] in ("self", "super"):
            return False
        partes = [x for x in partes if x != "crate"]
        if len(partes) == 1 and not modulo.startswith("crate"):  # `mod x;` beside the importer
            return caminho in (posixpath.join(pasta, partes[0] + ".rs"), posixpath.join(pasta, partes[0], "mod.rs"))
        resto = "/".join(partes)
        return bool(resto) and (_termina_em(caminho, resto + ".rs") or _termina_em(caminho, resto + "/mod.rs"))
    return False


def _pacote(codigo: list[str]) -> str:
    return next((m.group(1) for m in (re.match(r"\s*package\s+([\w.]+)\s*;", l) for l in codigo) if m), "")


def _pacote_ok(chamador: list[str], classe: str, definidor: list[str]) -> bool:
    """Java: the caller sees the defining file's class — same `package`, or a single-type import `<pkg>.Classe` —
    and no import binds `classe` to another package. Wildcard imports or no import → False."""
    pacote, importa = _pacote(definidor), False
    for linha in chamador:
        m = re.match(r"\s*import\s+(?:static\s+)?([\w.]+)\.(\w+)\s*;", linha)
        if m and m.group(2) == classe:
            if m.group(1) != pacote or linha.lstrip().startswith("import static"):
                return False
            importa = True
    return importa or _pacote(chamador) == pacote


_TESTE = re.compile(r"(?:^|/)(?:tests?|src/test|src/it|src/testFixtures|__tests__|examples|benches)/|_test\.(?:go|py)$|(?:^|/)test_[^/]*\.py$|"
                    r"\.(?:spec|test)\.[jt]sx?$|Tests?\.java$")
_IMUTAVEIS = {
    "python": re.compile(r"^\s*(?:frozenset\s*\(|\()"),
    "java": re.compile(r"^\s*(?:(?:Set|List|Map)\.(?:of|copyOf|ofEntries)\s*\(|Collections\.unmodifiable\w*\(|"
                       r"Immutable\w+\.of\s*\()"),
    "typescript": re.compile(r"^\s*Object\.freeze\s*\(|\bas\s+const\b"),
}


def _imutavel(linguagem: str, linhas: list[str], k: int, inicio: int) -> bool:
    """The collection is immutable by construction (frozenset/tuple, Set.of/List.of/Map.of, `as const`/freeze,
    Rust const/static). Go has no immutable collection."""
    if linguagem == "rust":
        return re.match(r"^\s*(?:pub(?:\([^)\n]*\))?\s+)?(?:const|static)\s+(?!mut\b)", linhas[k]) is not None
    padrao = _IMUTAVEIS.get(linguagem)
    if padrao is None:
        return False
    texto = _texto_declaracao(linhas, k, inicio)
    if texto is None:
        return False
    if linguagem == "typescript" and re.search(r":\s*(?:Readonly\w*<|readonly\b)", linhas[k][:inicio]):
        return True
    if linguagem == "typescript" and _ts_privada_lida(linhas, k, inicio):
        return True
    if linguagem == "python" and texto.lstrip().startswith("("):
        args = _argumentos(_sem_textos(texto))  # a parenthesized str is not a tuple: needs a top-level comma
        return len(args) >= 2
    return padrao.search(texto) is not None


def _ts_privada_lida(linhas: list[str], k: int, inicio: int) -> bool:
    """K5: a module-level non-exported `const X = new Set([..])` / `new Map([..])` / array literal of a TS/JS ES
    module whose every other occurrence in the file is a read-only lookup (`X.has(`, `X.includes(`, `X.get(`). Not
    exported, so no unanalysed file can mutate it; a classic script (no import/export) shares globals: no credit."""
    m = re.match(r"const\s+(?P<n>[A-Za-z_$][\w$]*)\s*(?::\s*[^=\n]{1,80})?=\s*(?:new\s+(?:Set|Map)\s*(?:<[^>\n]{0,80}>)?"
                 r"\s*\(\s*\[|\[)", linhas[k])
    if not m or m.end() > inicio + 20 or not any(re.match(r"(?:import|export)\b", linha) for linha in linhas):
        return False
    ref = re.compile(r"(?<![\w$.])" + re.escape(m.group("n")) + r"(?![\w$])")
    for j, linha in enumerate(linhas):
        for r in ref.finditer(_sem_textos(linha)):
            if j == k and r.start() == m.start("n"):
                continue
            if not re.match(r"\s*\.\s*(?:has|includes|get)\(", linha[r.end():]):
                return False
    return True


def _preencher(modelo: str, indice, caminho: str | None = None) -> str:
    if _LISTA not in modelo and _RA not in modelo and _RC not in modelo:
        return modelo
    if indice is None:
        listas, ra, rc = "(?!)", "(?!)", "(?!)"
    else:
        listas, (ra, rc) = indice.listas(caminho), indice.regexes(caminho)
    return modelo.replace(_LISTA, listas).replace(_RA, ra).replace(_RC, rc)


def _controlado(modelos, texto: str, valor: str, indice=None, caminho: str | None = None) -> bool:
    return any(all(_compilar(_preencher(c, indice, caminho), valor).search(texto) for c in controles)
               and not (veta and _compilar(veta, valor).search(texto)) for controles, veta in modelos)


# --- Cycle 3d: fail-closed guards (positive proof only: own scope, dominance, no reassignment, real exit) ---

_SAIDA_INICIO = re.compile(
    r"(?P<x>raise|throw)\b|(?P<b>bail!)|(?P<p>panic!|unreachable!|abort\(|os\.Exit\(|log\.Fatal|sys\.exit\(|"
    r"process\.exit\()|(?P<r>return)\b(?P<e>[^;\n]{0,300})")
_LOG = re.compile(r"^\s*(?:[\w$]+\s*(?:\.|::)\s*){0,4}\w*(?:log|Log|LOG|warn|Warn|info|Info|debug|Debug|error|Error|"
                  r"print|Print|trace|Trace)\w*\s*!?\s*\(|^\s*(?:res|resp|response|reply|w|ctx|c)\s*\.\s*(?:status|"
                  r"sendStatus|send|json|end|code|WriteHeader|Write|JSON|String|AbortWithStatus\w*)\s*\(")
_ERRO_RETORNADO = re.compile(r"^\s*(?:[\w.]+\s*,\s*){0,3}(?:Err\(|errors\.New\(|fmt\.Errorf\()")
_IF_SIMPLES = re.compile(r"^\s*if\b")
_CONJUNCAO = re.compile(r"\band\b|&&")
_IRMAO_PY = re.compile(r"^\s*(?:else|elif|except|finally|case)\b")
_IRMAO_C = re.compile(r"^\s*(?:\}\s*)?(?:else\b|catch\b|finally\b|case\b|default\s*:|except\b)")
_ATRIBUICAO_OP = re.compile(r"(?:<<|>>|\*\*|//|\?\?|\|\||&&|[-+*/%&|^:])=(?![=>])|(?<![=!<>])=(?![=>~])")
_NEGA_OU = re.compile(r"\bnot\b|!(?!=)|\bor\b|\|\||\bif\b|\?(?![.?])")
_NAO_VAZIO = re.compile(r"!\s*[\w.]+\.is_empty\(\)\s*&&")
_RETORNO_EM = re.compile(r"(?:^|[;{:)]|\belse)[ \t]*return\b(?P<e>[^;\n}]*)", re.M)
_SIMPLES = re.compile(r"\s*(?:\"[^\"\n]*\"|'[^'\n]*'|-?\d+(?:\.\d+)?|(?P<i>[A-Za-z_]\w*))\s*")
_CARACTER_RUST = re.compile(r"'(?:\\.|[^\\'\n])'")


class _Codigo(list):
    """Blanked lines plus the indices of lines whose lexing is uncertain (no guard credit in their function)."""
    incertas: frozenset = frozenset()


_LEXICO = {
    "python": re.compile(r"#|(?<![\w])(?P<pre>[rRbBuUfF]{1,2})?(?P<q>\"\"\"|'''|\"|')"),
    "java": re.compile(r"//|/\*|(?P<q>\"\"\"|\"|')"),
    "typescript": re.compile(r"//|/\*|(?P<q>[\x60\"'])|/"),
    "go": re.compile(r"//|/\*|(?P<q>[\x60\"'])"),
    "rust": re.compile(r"//|/\*|(?<![\w])(?P<raw>[bc]?r(?P<h>#{0,8})\")|(?<![\w])(?P<q>[bc]?\")|'"),
}
_FIM_ASPA_LINHA = {'"': re.compile(r'(?:[^"\\\n]|\\.)*"', re.S), "'": re.compile(r"(?:[^'\\\n]|\\.)*'", re.S)}
_FIM_PY = {q: re.compile(r"(?:[^\\" + q[0] + r"\n]|\\.|" + q[0] + r"(?!" + q[0] + r"{2}))*?" + q, re.S)
           if len(q) == 3 else re.compile(r"(?:[^\\" + q + r"\n]|\\.)*" + q, re.S) for q in ('"""', "'''", '"', "'")}
_FIM_TEXT_BLOCK = re.compile(r'(?:[^\\"]|\\.|"(?!""))*"""', re.S)
_FIM_RUST = re.compile(r'(?:[^"\\]|\\.)*"', re.S)
_CHAR_JAVA = re.compile(r"'(?:[^'\\\n]|\\.){1,8}'")
_CHAR_GO = re.compile(r"'(?:[^'\\\n]|\\.){1,10}'")
_ANTES_DE_REGEX = re.compile(r"(?:^|[(,=:\[!&|?{};+\-*%<>~^]|\b(?:return|typeof|case|do|else|in|of|new|delete|void|throw|"
                             r"yield|await))\s*$")
_REGEX_TS = re.compile(r"/(?![*/])(?:[^\\/\[\n]|\\.|\[(?:[^\]\\\n]|\\.)*\])+/[a-z]*")


def _fim_template(texto: str, p: int) -> tuple[int, bool] | None:
    """End (after the closing backtick) of the template literal starting at p, and whether it has `${`."""
    k, n, expr = p + 1, len(texto), False
    while k < n:
        c = texto[k]
        if c == "\\":
            k += 2
        elif c == "\x60":
            return k + 1, expr
        elif texto.startswith("${", k):
            expr, k, nivel = True, k + 2, 0
            while k < n:
                c = texto[k]
                if c in "\"'":
                    m = _FIM_ASPA_LINHA[c].match(texto, k + 1)
                    if m is None:
                        return None
                    k = m.end()
                    continue
                if c == "\x60":
                    fim = _fim_template(texto, k)
                    if fim is None:
                        return None
                    k = fim[0]
                    continue
                if c == "{":
                    nivel += 1
                elif c == "}":
                    if nivel == 0:
                        break
                    nivel -= 1
                k += 1
            k += 1
        else:
            k += 1
    return None


def _sem_blocos(linguagem: str, linhas: list[str]) -> _Codigo:
    """Blank comments and the bodies of literals that span lines (docstrings, template literals, raw strings, text
    blocks) so guard scans never read text that is not code; single-line literals stay as they are (columns kept).
    Lines whose lexing is uncertain (unterminated or ambiguous literals, Java unicode escapes, nested f-string
    quotes, multi-line templates with `${`) are recorded in `incertas`."""
    padrao = _LEXICO.get(linguagem)
    texto = "\n".join(linhas)
    if padrao is None:
        return _Codigo(linhas)
    inicios, total = [], 0
    for linha in linhas:
        inicios.append(total)
        total += len(linha) + 1
    chars, incertas, n, pos = None, set(), len(texto), 0

    def linha_de(p: int) -> int:
        return bisect_right(inicios, p) - 1

    def apagar(a: int, b: int) -> None:
        nonlocal chars
        if b <= a:
            return
        if chars is None:
            chars = list(texto)
        chars[a:b] = ["\n" if c == "\n" else " " for c in texto[a:b]]

    def fim_de_linha(p: int) -> int:
        f = texto.find("\n", p)
        return n if f < 0 else f

    def incerto(a: int, b: int) -> None:
        incertas.update(range(linha_de(a), linha_de(max(a, b - 1)) + 1))

    def literal(a: int, abre: int, fecha: int, fim: int) -> None:
        """Literal [a, fim) whose content is [abre, fecha): blanked only when it spans lines."""
        if "\n" in texto[a:fim]:
            apagar(abre, fecha)

    if linguagem == "java":
        incertas.update(k for k, linha in enumerate(linhas) if re.search(r"\\+u", linha))
    incertas.update(k for k, linha in enumerate(linhas) if len(linha) - len(linha.lstrip()) >= MAX_RECUO)
    while pos < n:
        m = padrao.search(texto, pos)
        if m is None:
            break
        a, tok = m.start(), m.group(0)
        if tok in ("//", "#"):
            fim = fim_de_linha(a)
            apagar(a, fim)
            pos = fim
            continue
        if tok == "/*":
            fim = texto.find("*/", a + 2)
            if fim < 0:
                apagar(a, n)
                incerto(a, n)
                break
            apagar(a, fim + 2)
            pos = fim + 2
            continue
        if linguagem == "typescript" and tok == "/":
            inicio_linha = inicios[linha_de(a)]
            r = _REGEX_TS.match(texto, a) if _ANTES_DE_REGEX.search(texto, inicio_linha, a) else None
            pos = r.end() if r else a + 1
            continue
        if linguagem == "rust" and m.group("raw"):
            fecha = '"' + m.group("h")
            fim = texto.find(fecha, m.end())
            if fim < 0:
                apagar(m.end(), n)
                incerto(a, n)
                break
            literal(a, m.end(), fim, fim + len(fecha))
            pos = fim + len(fecha)
            continue
        if tok == "'" and linguagem in ("rust", "java", "go"):
            c = (_CARACTER_RUST if linguagem == "rust" else _CHAR_JAVA if linguagem == "java" else _CHAR_GO).match(texto, a)
            pos = c.end() if c else a + 1
            continue
        q = m.group("q")
        corpo = m.end()
        if linguagem == "python":
            f = _FIM_PY[q].match(texto, corpo)
            if f is None:
                fim = n if len(q) == 3 else fim_de_linha(a)
                apagar(corpo, fim)
                incerto(a, fim)
                if len(q) == 3:
                    break
                pos = fim
                continue
            fim = f.end()
            if "f" in (m.group("pre") or "").lower():
                miolo = re.sub(r"\{\{|\}\}", "", texto[corpo:fim - len(q)])
                if miolo.count("{") != miolo.count("}"):
                    fim = fim_de_linha(a) if len(q) == 1 else fim
                    incerto(a, fim)
                    apagar(corpo, fim)
                    pos = fim
                    continue
            literal(a, corpo, fim - len(q), fim)
            pos = fim
            continue
        if q == '"""':
            f = _FIM_TEXT_BLOCK.match(texto, corpo)
            if f is None:
                apagar(corpo, n)
                incerto(a, n)
                break
            literal(a, corpo, f.end() - 3, f.end())
            pos = f.end()
            continue
        if q == "\x60" and linguagem == "typescript":
            f = _fim_template(texto, a)
            if f is None:
                apagar(corpo, n)
                incerto(a, n)
                break
            fim, expr = f
            if "\n" in texto[a:fim]:
                apagar(corpo, fim - 1)
                if expr:
                    incerto(a, fim)
            pos = fim
            continue
        if q == "\x60":
            fim = texto.find("\x60", corpo)
            if fim < 0:
                apagar(corpo, n)
                incerto(a, n)
                break
            literal(a, corpo, fim, fim + 1)
            pos = fim + 1
            continue
        if linguagem == "rust":
            f = _FIM_RUST.match(texto, corpo)
            if f is None:
                apagar(corpo, n)
                incerto(a, n)
                break
            literal(a, corpo, f.end() - 1, f.end())
            pos = f.end()
            continue
        f = _FIM_ASPA_LINHA[q[-1]].match(texto, corpo)
        if f is None or "\n" in texto[a:f.end()]:
            fim = fim_de_linha(a)
            incerto(a, fim)
            pos = fim
            continue
        pos = f.end()
    saida = _Codigo(("".join(chars).split("\n")) if chars is not None else list(linhas))
    saida.incertas = frozenset(incertas)
    return saida


def _sem_textos(linha: str) -> str:
    """Blank string literal contents (delimiters and length kept)."""
    return _TEXTOS.sub(lambda m: m.group(0)[0] + " " * (len(m.group(0)) - 2) + m.group(0)[-1], linha)


_ANONIMAS = {
    "typescript": re.compile(r"=>|\bfunction\s*\*?\s*\("),
    "java": re.compile(r"->"),
    "go": re.compile(r"\bfunc\s*\("),
    "rust": re.compile(r"\|[^|\n]{0,200}\|\s*(?:->\s*[^{\n]{1,80})?\{|\bmove\s*\|"),
    "python": re.compile(r"\blambda\b"),
}


def _escopos(linguagem: str, codigo: list[str], funcoes=None) -> list[tuple[int, int]]:
    """Named functions of any name length plus anonymous functions/closures/arrow callbacks."""
    funcoes = _funcoes(linguagem, codigo, minimo=1) if funcoes is None else funcoes
    achadas = [(ini, fim) for _, ini, fim in funcoes]
    anonima = _ANONIMAS.get(linguagem)
    if anonima is not None:
        for i, linha in enumerate(codigo):
            m = anonima.search(linha)
            if not m:
                continue
            if linguagem != "python" and "{" in linha[m.start():]:
                achadas.append((i, _fim_chaves(codigo, i)))
            else:
                achadas.append((i, i))
    return achadas


def _escopo(contexto: _Contexto, i: int) -> tuple[int, int, bool]:
    """Enclosing function of line i; the third item is False when none is recognized (whole-file fallback)."""
    chave = contexto._chave("funcao", i)
    incertas = getattr(contexto.codigo, "incertas", frozenset())
    if chave[0] == "funcao" and not any(chave[1] <= k <= chave[2] for k in incertas):
        return chave[1], chave[2], True
    return 0, len(contexto.linhas) - 1, False


def _domina(contexto: _Contexto, k: int, i: int) -> bool:
    """Line k is on every path to line i: nothing between them leaves k's block or opens a sibling branch."""
    codigo, python = contexto.codigo, contexto.linguagem == "python"
    recuo, irmao = _recuo(codigo[k]), (_IRMAO_PY if python else _IRMAO_C)
    if _recuo(codigo[i]) < recuo:
        return False
    for j in range(k + 1, i + 1):
        linha = codigo[j]
        if not linha.strip():
            continue
        if _recuo(linha) < recuo or (_recuo(linha) == recuo and irmao.match(linha)):
            return False
    return True


def _reatribui(linha: str, valor: str) -> bool:
    texto = _sem_textos(linha)
    nome = r"(?<![\w.$])" + re.escape(valor) + r"\b"
    if not re.search(nome, texto):
        return False
    if re.match(r"^\s*(?:for|foreach)\b", texto) or re.search(r"\bas\s+" + re.escape(valor) + r"\b", texto):
        return True
    # every assignment on the line (any operator, after `;`/`,`, nested in parentheses, chained, declarations)
    if re.search(nome + r"\s*(?::\s*[^=;,()\n]{1,60})?\s*(?:<<|>>|\*\*|//|\?\?|\|\||&&|[-+*/%&|^:])?=(?![=>~])", texto):
        return True
    if re.search(nome + _MUTA, texto):  # in-place mutation of the value
        return True
    # tuple / destructuring targets: `v, err := f()`, `a, v = g()`, `let (v, n) = h()`, `const [v] = xs`
    v = re.escape(valor)
    alvo = r"(?:mut\s+)?[\w.$*&]{1,80}\s*(?::\s*\w{1,40}\s*)?"
    if re.search(r"(?:^|[;{]|\b(?:let|const|var|val)\b)\s*[\[({]?\s*(?:" + alvo + r",\s*){0,20}(?:mut\s+)?(?<![\w.$])" + v
                 + r"\s*(?::\s*\w{1,40}\s*)?(?:,\s*" + alvo + r"){0,20}[\])}]?\s*:?=(?![=>])", texto):
        return True
    return _parametro_closure(texto, valor)


_MUTA = (r"\s*\.\s*(?:push_str|push|insert_str|insert|extend|append|add|put|concat|replace_range|truncate)"
         r"\s*\(")


def _parametro_closure(texto: str, valor: str) -> bool:
    """A closure/lambda parameter list on the line binds the name (Rust `|a, v|`, Java/TS `v ->`/`(v) =>`)."""
    v = re.escape(valor)
    return bool(re.search(r"(?<!\|)\|(?!\|)[^|\n]{0,200}(?<![\w$])" + v + r"\b[^|\n]{0,200}\|(?!\|)", texto)
                or re.search(r"(?<![\w$.])" + v + r"\s*(?:->|=>)|\([^()\n]{0,200}(?<![\w$.])" + v
                             + r"\b[^()\n]{0,200}\)\s*(?:->|=>)", texto))


def _ultima_atribuicao(contexto: _Contexto, valor: str, ini: int, i: int) -> int | None:
    """Last line before i that (re)binds `valor` in the function. Any binding inside a closure/nested function of
    the same function, or a closure parameter on the sink line, counts as a rebinding right before the sink."""
    if _parametro_closure(_sem_textos(contexto.codigo[i]), valor):
        return max(ini, i - 1)
    chave = contexto._chave("funcao", i)
    fim = chave[2] if chave[0] == "funcao" else len(contexto.codigo) - 1
    for a, b in contexto._funcoes or ():
        if ini < a <= b <= fim and (a, b) != (ini, fim) and any(
                _reatribui(contexto.codigo[k], valor) for k in range(a, b + 1)):
            return max(ini, i - 1)
    laco = _laco_reatribui(contexto, valor, ini, i)
    for k in range(i - 1, max(ini, laco or ini) - 1, -1):
        if _reatribui(contexto.codigo[k], valor):
            return k
    return laco


_LACO = re.compile(r"^\s*(?:'?\w+\s*:\s*)?(?:for|foreach|while|loop|do)\b")


def _fim_dos_lacos(contexto: _Contexto, ini: int, i: int) -> int:
    """Last line of the outermost loop (within the function) enclosing line i, or i when no loop encloses it."""
    fim = i
    for h, f in _lacos(contexto, ini, i):
        fim = max(fim, f)
    return fim


def _lacos(contexto: _Contexto, ini: int, i: int) -> list[tuple[int, int]]:
    """(header, last line) of every loop enclosing line i with its header at or after ini, innermost first."""
    return [(h, fim) for h, fim in reversed(_todos_os_lacos(contexto)) if ini <= h < i and fim >= i]


def _todos_os_lacos(contexto: _Contexto) -> list[tuple[int, int]]:
    """(header, last line) of every loop of the file, by header line; computed once per file and charged to the
    work budget like the other whole-file single-regex scans (1/8 unit per line)."""
    chave = ("todos_os_lacos",)
    if chave not in contexto._buscas:
        codigo, lacos = contexto.codigo, []
        if contexto.indice is not None:  # one regex per line, then one bounded walk per loop (charged below)
            contexto.indice.gastar(len(codigo) // 8 + 1)
        for h, linha in enumerate(codigo):
            if not _LACO.match(linha):
                continue
            if contexto.linguagem == "python":
                recuo, fim = _recuo(linha), h
                for k in range(h + 1, len(codigo)):
                    if codigo[k].strip():
                        if _recuo(codigo[k]) <= recuo:
                            break
                        fim = k
            else:
                fim = _fim_chaves(codigo, h)
            if contexto.indice is not None:
                contexto.indice.gastar((fim - h) // 8 + 1)
            lacos.append((h, fim))
        contexto._buscas[chave] = lacos
    return contexto._buscas[chave]


def _laco_reatribui(contexto: _Contexto, valor: str, ini: int, i: int) -> int | None:
    """Header of the innermost loop enclosing the sink whose body (re)binds `valor` anywhere, also after the sink:
    the next iteration reaches the sink with that value, so only a guard inside that loop counts."""
    for h, fim in _lacos(contexto, ini, i):
        if any(_reatribui(contexto.codigo[k], valor) for k in range(i + 1, fim + 1)):
            return h
    return None


def _topo(texto: str) -> list[str]:
    partes, nivel, inicio = [], 0, 0
    for k, c in enumerate(texto):
        if c in "([{":
            nivel += 1
        elif c in ")]}":
            nivel -= 1
        elif c == ";" and nivel == 0:
            partes.append(texto[inicio:k])
            inicio = k + 1
    partes.append(texto[inicio:])
    return partes


def _tipo_saida(instrucao: str) -> str:
    m = _SAIDA_INICIO.match(instrucao.strip())
    if not m:
        return ""
    if m.group("x") or m.group("p"):
        return "excecao"
    if m.group("b") or (m.group("r") == "return" and _ERRO_RETORNADO.match(m.group("e") or "")):
        return "erro"
    return "retorno"


def _sai_em(texto: str) -> str:
    """Exit kind of a guard body made only of straight-line call statements (log, response writes, any call that
    assigns nothing, K15) followed by one exit statement, else ''."""
    partes = [parte for parte in _topo(texto) if parte.strip()]
    if not partes or not all(_LOG.match(parte) or _chamada_benigna(parte) for parte in partes[:-1]):
        return ""
    return _tipo_saida(partes[-1])


_CHAMADA_INICIO = re.compile(r"^\s*(?:await\s+)?[A-Za-z_$][\w$]*(?:\s*(?:\.|::)\s*[A-Za-z_$][\w$]*){0,6}\s*!?\s*\(")
_CONTROLE_EM = re.compile(r"\b(?:if|else|for|while|switch|match|loop|break|continue|goto|return|throw|raise|yield|"
                          r"function|func|lambda|def|fn)\b|=>|[{}]")


def _chamada_benigna(parte: str) -> bool:
    """A call statement (possibly chained) that assigns nothing and holds no control flow or closure."""
    sem = _sem_literais_de_objeto(_sem_textos(parte))
    if sem is None or not _CHAMADA_INICIO.match(sem) or _ATRIBUI_EM.search(sem) or _CONTROLE_EM.search(sem):
        return False
    if _SAIDA.search(sem):
        return False
    return sem.rstrip().endswith(")")


def _sem_literais_de_objeto(sem: str) -> str | None:
    """M10b-5a: object literals nested in call arguments (`end(JSON.stringify({ error: "x" }))`) become `0` when
    they hold no control flow, closure or assignment (None when one does or the braces do not balance)."""
    saida, parenteses, k = [], 0, 0
    while k < len(sem):
        c = sem[k]
        if c == "{" and parenteses > 0:
            fim = _fim_agrupamento(sem[k:])
            if fim > len(sem) - k:
                return None
            interno = sem[k + 1:k + fim - 1]
            if _CONTROLE_EM.sub("", interno.replace("{", " ").replace("}", " ")) != interno.replace("{", " ").replace("}", " ") \
                    or _ATRIBUI_EM.search(interno):
                return None
            saida.append("0")
            k += fim
            continue
        parenteses += c == "("
        parenteses -= c == ")" and parenteses > 0
        saida.append(c)
        k += 1
    return "".join(saida)


def _corpo_na_linha(sem: str, python: bool) -> str | None:
    """Text after the condition of the `if` on this (string-blanked) line, or None."""
    m = _IF_SIMPLES.match(sem)
    if not m:
        return None
    k, nivel = m.end(), 0
    if not python:
        while k < len(sem) and sem[k] == " ":
            k += 1
        if k < len(sem) and sem[k] == "(":
            for j in range(k, len(sem)):
                nivel += sem[j] in "([{"
                nivel -= sem[j] in ")]}"
                if nivel == 0:
                    return sem[j + 1:]
            return None
    for j in range(k, len(sem)):
        c = sem[j]
        if c in "([" or (c == "{" and (python or nivel > 0)):
            nivel += 1
        elif c in ")]}" and nivel > 0:
            nivel -= 1
        elif nivel == 0 and python and c == ":" and not sem.startswith(":=", j):
            return sem[j + 1:]
        elif nivel == 0 and not python and c == "{":
            return sem[j:]
    return None


def _saida(contexto: _Contexto, k: int) -> str:
    """Kind of exit ('excecao', 'erro', 'retorno') that the block of the `if` at line k always takes, or ''."""
    codigo, python = contexto.codigo, contexto.linguagem == "python"
    corpo = _corpo_na_linha(_sem_textos(codigo[k]), python)
    if corpo is None:
        return ""
    if _sink_no_ramo(contexto, k, len(codigo[k]) - len(corpo)):
        return ""  # K15/L1: a guard whose failure branch itself reaches a sink earns no credit
    texto = corpo.strip()
    if texto.startswith("{"):
        texto = texto[1:]
        fecha = texto.rfind("}")
        texto = texto[:fecha] if fecha >= 0 else texto
    if texto.strip():
        return _sai_em(texto)
    recuo, corpo_linhas = _recuo(codigo[k]), []
    for j in range(k + 1, min(k + 40, len(codigo))):
        linha = codigo[j]
        if not linha.strip():
            continue
        if _recuo(linha) <= recuo:
            break
        corpo_linhas.append(_sem_textos(linha).strip())
    return _sai_em(";".join(corpo_linhas))


def _sink_no_ramo(contexto: _Contexto, k: int, inicio: int) -> bool:
    """Some lens sink pattern matches the body of the `if` at line k (its text from column `inicio`)."""
    if contexto.lente is None:
        return False
    sinks = dict(contexto.lente.sinks).get(contexto.linguagem, ())
    fim = _fim_do_if(contexto, k)
    trechos = [contexto.codigo[k][inicio:]] + contexto.codigo[k + 1:fim + 1]
    return any(p.search(t) for t in trechos for p in sinks)


def _guarda_em_linha(contexto: _Contexto, valor: str, k: int) -> str:
    """`if <negated check of valor>` (no conjunction) whose block always exits: the kind of exit, or ''."""
    linha = contexto.codigo[k]
    if not (_IF_SIMPLES.match(linha) and _NEGACAO.search(linha)):
        return ""
    sem = _sem_textos(linha)
    corpo = _corpo_na_linha(sem, contexto.linguagem == "python")
    if corpo is None:
        return ""
    fim = len(sem) - len(corpo)
    if _CONJUNCAO.search(sem[:fim]):
        return ""
    negados = [r"(?<![\w.$])@v@\s+not\s+in\s+(?<![\w.$])" + _LISTA + r"\b",
               r"(?<![\w.$])@v@\s+not\s+in\s*[\[{(]\s*" + _LITERAIS + r"[\]})]"] + [
        r"(?:\bnot\s+|!\s*)(?:" + g + ")"
        for g in _PERTENCE[2:] + (_formatos_da(contexto.lente.id))]
    if not _controlado([((g,), None) for g in negados], linha[:fim], valor, contexto.indice, contexto.caminho):
        return ""
    return _saida(contexto, k)


def _argumento_e(argumento: str, valor: str) -> bool:
    return re.fullmatch(r"\s*&?\*?" + re.escape(valor) + r"(?:\.as_str\(\))?\s*", argumento) is not None


def _guarda_ajudante(contexto: _Contexto, valor: str, k: int) -> str:
    """Line k calls a local helper that checks `valor` itself and stops the caller on failure: kind of exit or ''."""
    linha, ling = contexto.codigo[k], contexto.linguagem
    if contexto.indice is None:
        return ""
    for padrao in (_SE_NEGADO, _SE_ERRO, _ENSURE, _CHAMADA_SOLTA):
        m = padrao.match(linha)
        if not m:
            continue
        chamada = linha[m.start("f"):]
        fim = _fim_chamada(chamada)
        resumo = contexto.indice.resumo(contexto.lente, ling, m.group("f"), contexto.caminho, m.group("q"), k,
                                        _aguardada(linha, m.start("q") if m.group("q") else m.start("f"),
                                                   m.start("f") + fim))
        if padrao is _CHAMADA_SOLTA:
            resto = chamada[fim:]
            if not _RESTO_CHAMADA.match(resto):
                return ""
            erro = ling == "rust" and resto.lstrip().startswith("?")
            posicoes, tipo = resumo.exc | (resumo.err if erro else frozenset()), "excecao"
        elif padrao is _ENSURE:
            posicoes, tipo = resumo.pred, "erro"
        else:
            sem = _sem_textos(linha)
            corpo = _corpo_na_linha(sem, ling == "python")
            if corpo is None or _CONJUNCAO.search(sem[:len(sem) - len(corpo)]):
                return ""
            posicoes = resumo.pred if padrao is _SE_NEGADO else resumo.err | resumo.exc
            tipo = _saida(contexto, k)
        argumentos = _argumentos(chamada[:fim])
        if tipo and any(p < len(argumentos) and _argumento_e(argumentos[p], valor) for p in posicoes):
            return tipo
        return ""
    return ""


def _base(contexto: _Contexto, ini: int, fim: int) -> int | None:
    """Indentation of the top-level statements of the function body that starts at line ini."""
    for j in range(ini + 1, min(fim, len(contexto.codigo) - 1) + 1):
        texto = contexto.codigo[j].strip()
        if texto and texto not in ("{", "}"):
            return _recuo(contexto.codigo[j])
    return None


def _fim_do_if(contexto: _Contexto, k: int) -> int:
    """Last line of the body of the `if` at line k (k itself for a one-line body)."""
    codigo, python = contexto.codigo, contexto.linguagem == "python"
    corpo = _corpo_na_linha(_sem_textos(codigo[k]), python)
    if corpo is None:
        return k
    texto = corpo.strip()
    if python:
        if texto:
            return k
        fim = k
        for j in range(k + 1, len(codigo)):
            if not codigo[j].strip():
                continue
            if _recuo(codigo[j]) <= _recuo(codigo[k]):
                break
            fim = j
        return fim
    if texto.startswith("{"):
        return k if texto.count("{") <= texto.count("}") else _fim_chaves(codigo, k)
    if texto:
        return k
    # brace-less body on the next statement
    return next((j for j in range(k + 1, len(codigo)) if codigo[j].strip()), k)


def _depois_do_if(contexto: _Contexto, k: int, i: int) -> bool:
    """When line k is an `if`, line i lies after the end of its body (a sink inside the guard's own failure
    branch is not guarded by it)."""
    return not _IF_SIMPLES.match(contexto.codigo[k]) or i > _fim_do_if(contexto, k)


def _no_topo(contexto: _Contexto, k: int, i: int) -> bool:
    """Line k is a top-level statement of the function enclosing line i (not inside if/try/loop/switch/closure)."""
    ini, fim, proprio = _escopo(contexto, i)
    if not (proprio and ini < k < i) or not _depois_do_if(contexto, k, i):
        return False
    if contexto.linguagem == "python":
        return _recuo(contexto.codigo[k]) == _base(contexto, ini, fim) and _domina(contexto, k, i)
    niveis, base = _niveis(contexto, ini, fim)
    if base is None or niveis.get(k) != base or contexto.codigo[k].lstrip().startswith("}"):
        return False
    anterior = next((_sem_textos(contexto.codigo[j]).strip() for j in range(k - 1, ini - 1, -1)
                     if contexto.codigo[j].strip()), "")
    if _CABECA_SEM_CHAVES.match(anterior) and not anterior.endswith(("{", ";", "}")):
        return False
    return all(niveis[j][0] >= base[0] for j in range(k + 1, i + 1))


def _no_topo_laco(contexto: _Contexto, k: int, i: int) -> bool:
    """Line k is a top-level statement of the body of the innermost loop enclosing line i and dominates i within
    that body (callers separately require that nothing writes the value between k and i)."""
    ini, fim, proprio = _escopo(contexto, i)
    lacos = _lacos(contexto, ini, i) if proprio else []
    if not lacos:
        return False
    h, _ = lacos[0]
    if not h < k < i or not _depois_do_if(contexto, k, i):
        return False
    codigo = contexto.codigo
    if contexto.linguagem == "python":
        base = next((_recuo(codigo[j]) for j in range(h + 1, i + 1) if codigo[j].strip()), None)
        return base is not None and base > _recuo(codigo[h]) and _recuo(codigo[k]) == base and _domina(contexto, k, i)
    if "{" not in _sem_textos(codigo[h]) or codigo[k].lstrip().startswith("}"):
        return False
    niveis, _ = _niveis(contexto, ini, fim)
    base = niveis.get(h + 1)
    if base is None or base[0] <= niveis[h][0] or niveis.get(k) != base:
        return False
    anterior = next((_sem_textos(codigo[j]).strip() for j in range(k - 1, h - 1, -1) if codigo[j].strip()), "")
    if _CABECA_SEM_CHAVES.match(anterior) and not anterior.endswith(("{", ";", "}")):
        return False
    return all(niveis[j][0] >= base[0] for j in range(k + 1, i + 1))


_CABECA_SEM_CHAVES = re.compile(r"^(?:\}\s*)?(?:if|for|while|else|do|foreach)\b")


def _niveis(contexto: _Contexto, ini: int, fim: int) -> tuple[dict, tuple[int, int] | None]:
    """(brace depth, paren depth) at the start of each line of the function, on blanked code, and the depths just
    inside the function's own opening brace (None when it has none)."""
    memo = ("niveis", ini, fim)
    if memo not in contexto._buscas:
        chaves = parens = 0
        base, niveis = None, {}
        for j in range(ini, fim + 1):
            niveis[j] = (chaves, parens)
            for c in _sem_textos(contexto.codigo[j]):
                if c == "{":
                    chaves += 1
                    if base is None:
                        base = (chaves, parens)
                elif c == "}":
                    chaves -= 1
                elif c == "(":
                    parens += 1
                elif c == ")":
                    parens -= 1
        contexto._buscas[memo] = (niveis, base)
    return contexto._buscas[memo]


def _guardado(contexto: _Contexto, valor: str, i: int) -> bool:
    """A top-level guard of `valor` in the sink's own function, after its last assignment, before line i."""
    ini, _, proprio = _escopo(contexto, i)
    if not proprio:
        return False
    ultima = _ultima_atribuicao(contexto, valor, ini, i)
    for k in range(i - 1, ini, -1):
        if ultima is not None and k <= ultima:
            return False
        if not contexto.codigo[k].strip():
            continue
        if (_no_topo(contexto, k, i) or _no_topo_laco(contexto, k, i)) and (
                _guarda_em_linha(contexto, valor, k) or _guarda_ajudante(contexto, valor, k)
                or _guarda_da_lente(contexto, valor, k, ultima)):
            return True
    return False


_NORMALIZA = {
    "java": re.compile(r"\.normalize\(\)|\.toRealPath\(|\.getCanonical(?:Path|File)\(\)"),
    "typescript": re.compile(r"=\s*(?:await\s+)?(?:path\.(?:resolve|normalize)|(?:fs\.|fsp\.)?(?:promises\.)?realpath(?:Sync)?)\("),
    "python": re.compile(r"=\s*(?:os\.path\.)?(?:realpath|abspath|normpath)\(|=.*\.resolve\(\s*(?:strict\s*=\s*\w+\s*)?\)\s*$"),
    "go": re.compile(r":?=\s*.*filepath\.(?:Clean|Abs|EvalSymlinks|Join)\("),
    "rust": re.compile(r"=.*(?:\.canonicalize\(\)|\bfs::canonicalize\(.*\))\s*(?:\.ok\(\)|\.map_err\(.*\))?\s*\?\s*;?\s*$"),
}
# Path containment checks: (negated condition, whether the check compares strings, so the prefix must end with a
# separator: "/srv/data" would let "/srv/data-evil/x" through).
_CONTIDO = {
    "java": (r"!\s*@v@(?P<c>\.(?:getCanonicalPath|getCanonicalFile|toRealPath)\(\))?\.startsWith\((?P<a>.*)\)", None),
    "typescript": (r"!\s*@v@\.startsWith\((?P<a>.*)\)", True),
    "python": (r"not\s+@v@\.(?P<m>startswith|is_relative_to)\((?P<a>.*)\)", None),
    "go": (r"!\s*strings\.HasPrefix\(\s*@v@\s*,(?P<a>.*)\)", True),
    "rust": (r"!\s*@v@\.starts_with\((?P<a>.*)\)", False),
}
_SEPARADOR = re.compile(r"(?:File\.separator|path\.sep|os\.sep|PathSeparator\)?|[\"']/[\"']|/[\"'])\s*\)?\s*$")
_REJEITA = {
    "java": r"@v@\.(?:contains|indexOf)\(\s*\"(?P<x>\.\.|/|\\\\)\"\s*\)(?:\s*(?:>=\s*0|!=\s*-1))?",
    "typescript": r"@v@\.(?:includes|indexOf)\(\s*[\"'](?P<x>\.\.|/|\\\\)[\"']\s*\)(?:\s*(?:>=\s*0|!==?\s*-1))?"
                  r"|path\.isAbsolute\(\s*@v@\s*\)",
    "python": r"[\"'](?P<x>\.\.|/|\\\\)[\"']\s+in\s+@v@|os\.path\.isabs\(\s*@v@\s*\)",
    "go": r"strings\.Contains(?:Any|Rune)?\(\s*@v@\s*,\s*(?:\"(?P<x>\.\.|/|/\\\\|\\\\/|\\\\)\"|'(?P<y>/)')\s*\)",
    "rust": r"@v@\.contains\(\s*(?:\"(?P<x>\.\.|/|\\\\)\"|'(?P<y>/|\\\\)')\s*\)",
}
_OU = {"python": r"\s+or\s+"}
_FILTRO_OIS = re.compile(r"^\s*(?P<v>\w+)\.setObjectInputFilter\(\s*ObjectInputFilter\.Config\.createFilter\(\s*"
                         r"\"(?P<f>[^\"\n]{1,400})\"\s*\)\s*\)\s*;\s*$")


_COMPARA_MAC = re.compile(r"(?:\bhmac\.(?:Equal|compare_digest)|\bMessageDigest\.isEqual|(?<![\w$.])(?:crypto\.)?"
                          r"timingSafeEqual)\(")
_SEM_LITERAL = r"[^,()\"'\x60\n]{1,80}?"
_MAC_EM_LINHA = (
    r"hmac\.new\(\s*(?P<k>" + _SEM_LITERAL + r")\s*,\s*(?:msg\s*=\s*)?@v@\s*,\s*[\w.=\s]{1,80}\)\.(?:hex)?digest\(\)",
    r"hmac\.digest\(\s*(?P<k>" + _SEM_LITERAL + r")\s*,\s*@v@\s*,\s*[^()\n]{1,80}\)",
    r"(?:crypto\.)?createHmac\(\s*[^,()\n]{1,80},\s*(?P<k>" + _SEM_LITERAL + r")\s*\)\.update\(\s*@v@\s*\)\.digest\([^()\n]{0,20}\)",
)
# Helper bodies computing a keyed MAC of a parameter (@k@ key, @m@ message), per language.
_MAC_AJUDANTE = {
    "go": (r"\bhmac\.New\(\s*[\w.]+\s*,\s*@k@\s*\)", r"\.Write\(\s*@m@\s*\)", r"\.Sum\("),
    "python": (r"\bhmac\.new\(\s*@k@\s*,\s*(?:msg\s*=\s*)?@m@\s*[,)]",),
    "typescript": (r"\bcreateHmac\([^,()\n]{1,80},\s*@k@\s*\)\.update\(\s*@m@\s*\)",),
    "java": (r"\bnew\s+SecretKeySpec\(\s*@k@\b", r"\.doFinal\(\s*@m@\s*\)"),
    "rust": (r"\bnew_from_slice\(\s*&?@k@\b", r"\.update\(\s*&?@m@\s*\)", r"\.(?:finalize|verify_slice)\("),
}


def _mac_verificado(contexto: _Contexto, valor: str, k: int) -> bool:
    """K8: line k is `if !<constant-time compare>(a, b) <exit>` where a or b is a keyed MAC of `valor` (inline, or
    through a strictly resolved same-file helper), the key is not a literal, and the other operand is not itself a
    MAC. Known limit (skeptic L1, adversarial only): a key that is a function parameter is accepted, since verifier
    helpers legitimately take their key as an argument."""
    condicao = _condicao(contexto, k)
    if condicao is None or not _saida(contexto, k):
        return False
    partes = _partes_disjuntas(contexto, k) or [condicao]  # M1d/M7a: extra disjuncts only exit more often
    for parte in partes:
        negada = re.fullmatch(r"\s*(?:!\s*|not\s+)(?P<x>.*?)\s*", parte, re.S)
        m = _COMPARA_MAC.match(negada.group("x")) if negada else None
        if not m:
            continue
        x = negada.group("x")
        fim = m.end() - 1 + _fim_chamada(x[m.end() - 1:])
        if x[fim:].strip():
            continue
        args = [a.strip() for a in _argumentos(x[m.end() - 1:fim])]
        # the expected tag must come from outside: a MAC compared with another MAC of the data is always equal
        if len(args) == 2 and any(_mac_de(contexto, a, valor, k) and not _parece_mac(contexto, b, k)
                                  for a, b in (args, args[::-1])):
            return True
    return False


def _parece_mac(contexto: _Contexto, expressao: str, k: int) -> bool:
    """`expressao` is a MAC computation (inline or a same-file MAC helper over any argument), or a name bound to one
    in the function before line k."""
    nomes = re.findall(r"(?<![\w$.])[A-Za-z_]\w*", expressao)
    if any(_mac_de(contexto, expressao, n, k) for n in nomes) or re.search(r"\b(?:hmac\.(?:new|digest|New)|createHmac|"
                                                                        r"doFinal|new_from_slice)\b", expressao):
        return True
    if re.fullmatch(r"[A-Za-z_]\w*", expressao):
        ini, _, _ = _escopo(contexto, k)
        for j in range(ini, k):
            m = _ATRIBUICAO.match(contexto.codigo[j])
            if m and m.group("t") == expressao and _parece_mac(contexto, contexto.codigo[j][m.end():].strip().rstrip(";"), j):
                return True
    return False


def _mac_de(contexto: _Contexto, expressao: str, valor: str, k: int | None = None) -> bool:
    v = re.escape(valor)
    if any(re.fullmatch(f.replace("@v@", v), expressao) for f in _MAC_EM_LINHA):
        return True
    chamada = re.fullmatch(r"(?:(?P<q>[a-z_]\w*)\.)?(?P<f>[A-Za-z_]\w*)(?P<a>\(.*\))", expressao)
    modelos = _MAC_AJUDANTE.get(contexto.linguagem)
    if not chamada or not modelos or contexto.indice is None or contexto.caminho not in contexto.indice.arquivos:
        return False
    codigo = contexto.codigo
    definicoes = [(a, b) for n, a, b in contexto.indice.funcoes(contexto.caminho) if n == chamada.group("f")]
    chaves_extra = []
    if chamada.group("q"):
        # M7b: a Go method on the caller's own receiver (same name and type); its key may be a receiver field
        receptor = _receptor_go(contexto, k) if contexto.linguagem == "go" and k is not None else None
        if receptor is None or receptor[0] != chamada.group("q"):
            return False
        definicoes = [(a, b) for a, b in definicoes if (_receptor_da_linha(codigo[a]) or ("", ""))[1] == receptor[1]]
        if len(definicoes) == 1:
            chaves_extra = [re.escape(_receptor_da_linha(codigo[definicoes[0][0]])[0]) + r"\s*\.\s*[A-Za-z_]\w*"]
    elif contexto.linguagem == "go":
        definicoes = [(a, b) for a, b in definicoes if _receptor_da_linha(codigo[a]) is None]
    if len(definicoes) != 1:
        return False
    ini, fim = definicoes[0]
    params = _parametros(contexto.linguagem, codigo, ini, chamada.group("f"))
    args = [a.strip() for a in _argumentos(chamada.group("a"))]
    if len(args) != len(params) or valor not in args:
        return False
    m = params[args.index(valor)]
    corpo = "\n".join(_sem_textos(l) for l in codigo[ini + 1:fim + 1])
    if any(_reatribui(l, p) for l in codigo[ini + 1:fim + 1] for p in params):
        return False
    for chave, arg in [(re.escape(c), a) for c, a in zip(params, args)] + [(c, "") for c in chaves_extra]:
        if chave == re.escape(m) or re.search(r"[\"'\x60]", arg):
            continue
        if all(re.search(f.replace("@k@", chave).replace("@m@", re.escape(m)), corpo) for f in modelos):
            return True
    return False


def _receptor_da_linha(linha: str) -> tuple[str, str] | None:
    """Go method header `func (r *T) name(`: (receiver name, type)."""
    m = re.match(r"\s*func\s*\(\s*(?P<r>\w+)\s+\*?(?P<t>\w+)\s*\)", linha)
    return (m.group("r"), m.group("t")) if m else None


def _receptor_go(contexto: _Contexto, k: int) -> tuple[str, str] | None:
    ini, _, proprio = _escopo(contexto, k)
    return _receptor_da_linha(contexto.codigo[ini]) if proprio else None


_GADGETS = ("org.apache.commons.collections", "org.apache.commons.beanutils", "com.sun.", "sun.",
             "org.springframework.", "org.codehaus.groovy.", "com.mchange.", "org.hibernate.", "net.sf.json",
             "com.alibaba.fastjson", "org.apache.xalan", "javax.management.", "java.rmi.", "org.python.", "bsh.",
             "clojure.", "org.apache.commons.fileupload.", "org.jboss.", "org.mozilla.javascript.",
             "org.apache.myfaces.", "com.sun.syndication.", "com.rometools.", "com.vaadin.", "org.apache.wicket.",
             "org.apache.click.", "org.aspectj.", "com.fasterxml.jackson.databind.")
# A gadget deny-list is inherently incomplete: an explicitly allowed exotic gadget class stays an accepted residual risk.
_GADGETS_EXATOS = frozenset(("java.net.URL",))  # URLDNS


def _regra_estreita(regra: str) -> bool:
    """One clause of an ObjectInputFilter before the final `!*`: a limit (`maxdepth=..`), a rejection (`!..`), a
    class name, a package pattern with at least 3 segments before the wildcard, or a basic java.lang/util/time/math
    package or class; never a known gadget prefix."""
    if not regra or regra.startswith("!") or re.fullmatch(r"max\w+=\d+", regra):
        return True
    if regra.startswith(_GADGETS) or regra in _GADGETS_EXATOS or "/" in regra:
        return False
    basicos = r"java\.(?:lang|util|time|math)"
    if re.fullmatch(basicos + r"\.\*|" + basicos + r"\.[A-Z][\w$]*", regra):
        return True
    pacote = re.fullmatch(r"(?P<p>[a-z_]\w*(?:\.[a-z_]\w*)*)\.\*\*?", regra)
    if pacote:
        return pacote.group("p").count(".") >= 2
    return re.fullmatch(r"[a-z_]\w*(?:\.[a-z_]\w*)+\.[A-Z][\w$]*", regra) is not None


def _sombreado(contexto: _Contexto, nome: str, k: int) -> bool:
    """`nome` is declared as a local or a parameter of the function enclosing line k (it shadows the field)."""
    ini, _, proprio = _escopo(contexto, k)
    if not proprio:
        return True
    declaracao = re.compile(r"(?<![\w.$])[A-Za-z_][\w.]*(?:<[^<>\n]{0,80}>)?(?:\[\])?\s+" + re.escape(nome) + r"\s*[,);=:]")
    return any(declaracao.search(_sem_textos(l)) for l in contexto.codigo[ini:k + 1])


def _filtro_constante(codigo: list[str], nome: str) -> str | None:
    """K7: the folded pattern of `static final .. NOME = ObjectInputFilter.Config.createFilter("a" + "b" ..);`, a
    field bound once whose initializer concatenates only string literals."""
    n = re.escape(nome)
    definicoes = [k for k, linha in enumerate(codigo) if re.search(r"(?<![\w.$])" + n + r"\s*=(?!=)", _sem_textos(linha))]
    if len(definicoes) != 1:
        return None
    k = definicoes[0]
    texto = " ".join(linha.strip() for linha in codigo[k:k + 6])
    m = re.match(r"(?:(?:private|public|protected|static|final)\s+){2,4}(?:ObjectInputFilter|var)\s+" + n
                 + r"\s*=\s*ObjectInputFilter\.Config\.createFilter\(\s*(?P<l>\"[^\"\n]{0,400}\"(?:\s*\+\s*\"[^\"\n]{0,400}\"){0,20})"
                 r"\s*\)\s*;", texto)
    if not m or not re.search(r"\bstatic\b", texto[:m.start("l")]) or not re.search(r"\bfinal\b", texto[:m.start("l")]):
        return None
    return "".join(re.findall(r"\"([^\"\n]*)\"", m.group("l")))


def _condicao(contexto: _Contexto, k: int) -> str | None:
    """Text of the condition of the `if` at line k (comments blanked, strings kept), or None."""
    linha, sem = contexto.codigo[k], _sem_textos(contexto.codigo[k])
    if not _IF_SIMPLES.match(linha):
        return None
    corpo = _corpo_na_linha(sem, contexto.linguagem == "python")
    if corpo is None:
        return None
    cabeca = linha[:len(sem) - len(corpo)].rstrip()
    m = re.match(r"\s*if\s*\((?P<c>.*)\)\s*\{?$", cabeca) or re.match(r"\s*if\s+(?P<c>.*?)\s*[:{]?$", cabeca)
    return m.group("c") if m else None


def _guarda_da_lente(contexto: _Contexto, valor: str, k: int, ultima: int | None) -> bool:
    """Lens-specific top-level guards whose meaning is fixed: path containment after normalization, a rejection
    list of traversal characters, and a deny-by-default ObjectInputStream filter set before reading."""
    ling, lente_id, v = contexto.linguagem, contexto.lente.id, re.escape(valor)
    if lente_id == "desserializacao" and _mac_verificado(contexto, valor, k):
        return True
    if lente_id == "desserializacao" and ling == "java":
        m = _FILTRO_OIS.match(contexto.codigo[k])
        filtro = m.group("f") if m and m.group("v") == valor else None
        if filtro is None:
            c = re.match(r"\s*(?P<v>\w+)\.setObjectInputFilter\(\s*(?P<n>[A-Z_][A-Z0-9_]*)\s*\)\s*;\s*$", contexto.codigo[k])
            filtro = _filtro_constante(contexto.codigo, c.group("n")) if c and c.group("v") == valor \
                and not _sombreado(contexto, c.group("n"), k) else None
        regras = [r.strip() for r in filtro.split(";")] if filtro else []
        return bool(regras) and regras[-1] == "!*" and "*" not in regras and all(map(_regra_estreita, regras[:-1]))
    if lente_id != "caminho" or ling not in _NORMALIZA:
        return False
    condicao = _condicao(contexto, k)
    if condicao is None or not _saida(contexto, k):
        return False
    condicao = condicao.strip()
    if condicao.startswith("(") and condicao.endswith(")") and ling not in ("java", "typescript"):
        condicao = condicao[1:-1].strip()
    if _CONJUNCAO.search(_sem_textos(condicao)):
        return _raiz_ou_contido(contexto, valor, condicao, ultima)
    if _contido(contexto, valor, condicao, ultima):
        return True
    partes = _disjuntos(condicao, ling)
    if all(not _ATRIBUI_EM.search(_sem_textos(parte)) for parte in partes):
        # extra disjuncts never weaken an exit guard (none of them assigns anything)
        if any(_contido(contexto, valor, parte, ultima) for parte in partes) \
                or _relativo(contexto, valor, partes, k, ultima):
            return True
    if len(partes) < 2:
        return False
    padrao, vistos = re.compile(_REJEITA[ling].replace("@v@", v)), set()
    for parte in partes:
        m = padrao.fullmatch(parte)
        if not m:
            return False
        x = m.groupdict().get("x") or m.groupdict().get("y")
        vistos.update(("/" if "/" in x else x,) if x else ("abs",))
    return ".." in vistos and bool(vistos & {"/", "abs"})


_ATRIBUI_EM = re.compile(r"(?<![=!<>])=(?![=>])|:=|\+\+|--|\+=|-=")


def _disjuntos(condicao: str, ling: str) -> list[str]:
    """Top-level `||` / `or` operands of a condition (parentheses and string literals respected)."""
    sem, partes, nivel, inicio, k = _sem_textos(condicao), [], 0, 0, 0
    while k < len(sem):
        c = sem[k]
        if c in "([{":
            nivel += 1
        elif c in ")]}":
            nivel -= 1
        elif nivel == 0 and sem.startswith("||", k):
            partes.append(condicao[inicio:k])
            inicio = k = k + 2
            continue
        elif nivel == 0 and ling == "python" and re.match(r"\sor\s", sem[k:k + 4]):
            partes.append(condicao[inicio:k])
            inicio = k = k + 4
            continue
        k += 1
    return [x.strip() for x in partes + [condicao[inicio:]] if x.strip()]


def _normalizado(contexto: _Contexto, ultima: int | None) -> bool:
    if ultima is None:
        return False
    logica = contexto.logicas[ultima][0]
    if _NORMALIZA[contexto.linguagem].search(logica):
        return True
    m = re.search(r"=\s*(?:await\s+)?(?P<f>resolve|normalize)\(", logica) if contexto.linguagem == "typescript" else None
    return bool(m) and _importado_de_path(contexto, m.group("f"))


def _contido(contexto: _Contexto, valor: str, condicao: str, ultima: int | None) -> bool:
    """One negated containment check of the normalized value (string prefixes must end with a separator), or the
    Python `os.path.commonpath([v, B]) != B` component-wise form against a constant base."""
    ling, v = contexto.linguagem, re.escape(valor)
    if ling == "python":
        m = re.fullmatch(r"os\.path\.commonpath\(\s*[\[(]\s*(?:" + v + r"\s*,\s*(?P<a>[\w.]+)|(?P<b>[\w.]+)\s*,\s*" + v
                         + r")\s*[\])]\s*\)\s*!=\s*(?P<c>[\w.]+)", condicao)
        if m:
            base = m.group("a") or m.group("b")
            return base == m.group("c") and _base_constante(contexto, base) and _normalizado(contexto, ultima)
    forma, textual = _CONTIDO[ling]
    contido = re.fullmatch(forma.replace("@v@", v), condicao)
    if not (contido and _argumentos("(" + contido.group("a") + ")")[0] == contido.group("a")):
        return False
    canonico = "c" in contido.groupdict() and bool(contido.group("c"))
    normalizado = canonico or _normalizado(contexto, ultima)
    if textual is None:  # java: String unless the value is a Path; python: str.startswith vs Path
        textual = canonico or (ling == "java" and ultima is not None
                               and ".getCanonicalPath()" in contexto.logicas[ultima][0]) \
            or (ling == "python" and contido.group("m") == "startswith")
    return normalizado and (not textual or bool(_SEPARADOR.search(contido.group("a"))))


_DIFERENTE = {
    "java": r"!\s*@v@\.equals\(\s*(?P<b>[\w.]+)\s*\)|!\s*(?P<b2>[\w.]+)\.equals\(\s*@v@\s*\)",
    "typescript": r"@v@\s*!==?\s*(?P<b>[\w.$]+)|(?P<b2>[\w.$]+)\s*!==?\s*@v@",
    "python": r"@v@\s*!=\s*(?P<b>[\w.]+)|(?P<b2>[\w.]+)\s*!=\s*@v@",
    "go": r"@v@\s*!=\s*(?P<b>[\w.]+)|(?P<b2>[\w.]+)\s*!=\s*@v@",
    "rust": r"@v@\s*!=\s*(?P<b>[\w.&]+)|(?P<b2>[\w.&]+)\s*!=\s*@v@",
}


def _raiz_ou_contido(contexto: _Contexto, valor: str, condicao: str, ultima: int | None) -> bool:
    """`v != B && <negated containment of v in B>`: the only extra value admitted is the root itself."""
    ling = contexto.linguagem
    sem = _sem_textos(condicao)
    partes = [condicao[m.start():m.end()] for m in re.finditer(r"[^&]+(?:&(?!&)[^&]*)*", sem.replace(" and ", " && "))]
    partes = [x.strip() for x in re.split(r"&&|\sand\s", condicao)]
    if len(partes) != 2 or any(_ATRIBUI_EM.search(_sem_textos(x).replace("!==", "").replace("!=", "")) for x in partes):
        return False
    diferente = re.compile(_DIFERENTE[ling].replace("@v@", re.escape(valor)))
    for igual, contencao in (partes, partes[::-1]):
        m = diferente.fullmatch(igual)
        if not m or not _contido(contexto, valor, contencao, ultima):
            continue
        base = m.group("b") or m.group("b2")
        argumento = re.search(r"\((?P<a>.*)\)\s*$", contencao)
        if base and argumento and _base_constante(contexto, base.lstrip("&")) and re.match(
                re.escape(base) + r"(?![\w$.])", argumento.group("a").strip().lstrip("&")):
            return True
    return False


def _base_constante(contexto: _Contexto, nome: str) -> bool:
    """A string literal, or a name bound exactly once in the file, outside any function, and never rebound as an
    attribute anywhere."""
    if re.fullmatch(r"\"[^\"\n]*\"|'[^'\n]*'", nome):
        return True
    if not re.fullmatch(r"[A-Za-z_][\w]*", nome):
        return False
    contexto = _do_arquivo(contexto)  # M1a: a helper summary sees the whole file for this fact
    codigo = contexto.codigo
    ligacoes = [j for j in range(len(codigo)) if _reatribui(codigo[j], nome)]
    if len(ligacoes) != 1 or contexto._chave("funcao", ligacoes[0])[0] == "funcao":
        return False
    if re.search(r"\bmut\b|\bvar\b|\blet\b", _sem_textos(codigo[ligacoes[0]])) and contexto.linguagem in ("rust", "typescript"):
        return False  # M1c: keywords read with string literals blanked ("/var/data" is not `var`)
    if contexto.linguagem == "java" and not re.search(r"\bfinal\b", codigo[ligacoes[0]]):
        return False
    return contexto.indice is None or not contexto.indice.atributo_religado(nome)


_RELATIVO = {
    "python": (r"(?P<r>\w+)\.startswith\(\s*[\"']\.\.[\"']\s*\)",
               r"^\s*@r@\s*=\s*os\.path\.relpath\(\s*@v@\s*,\s*(?P<b>[\w.]+)\s*\)\s*$"),
    "typescript": (r"(?P<r>[\w$]+)\.startsWith\(\s*[\"']\.\.[\"']\s*\)",
                   r"^\s*(?:const|let|var)?\s*@r@\s*=\s*(?P<q>path\.)?relative\(\s*(?P<b>[\w.$]+)\s*,\s*@v@\s*\)\s*;?\s*$"),
    "go": (r"strings\.HasPrefix\(\s*(?P<r>\w+)\s*,\s*\"\.\.\"\s*\)",
           r"^\s*@r@\s*,\s*(?P<e>\w+)\s*:?=\s*filepath\.Rel\(\s*(?P<b>[\w.]+)\s*,\s*@v@\s*\)\s*$"),
}


def _relativo(contexto: _Contexto, valor: str, partes: list[str], k: int, ultima: int | None) -> bool:
    """`r = relative(B, v)` bound once after v's last (normalizing) assignment, and a guard exiting when r starts
    with ".." (TS: also when r is absolute; Go: also when Rel failed). Credit goes to v."""
    ling = contexto.linguagem
    if ling not in _RELATIVO or not _normalizado(contexto, ultima):
        return False
    prefixo, ligacao = _RELATIVO[ling]
    ini, _, proprio = _escopo(contexto, k)
    if not proprio:
        return False
    for parte in partes:
        m = re.fullmatch(prefixo, parte)
        if not m:
            continue
        r = m.group("r")
        ligacoes = [j for j in range(ini, k) if _reatribui(contexto.codigo[j], r)]
        if len(ligacoes) != 1 or ligacoes[0] <= ultima or not _no_topo(contexto, ligacoes[0], k):
            continue
        b = re.match(ligacao.replace("@r@", re.escape(r)).replace("@v@", re.escape(valor)),
                     contexto.logicas[ligacoes[0]][0])
        if not b or not _base_constante(contexto, b.group("b")):
            continue
        outras = [x for x in partes if x is not parte]
        if ling == "typescript":
            if not b.group("q") and not _importado_de_path(contexto, "relative"):
                continue
            absoluto = re.compile(r"(?P<q>path\.)?isAbsolute\(\s*" + re.escape(r) + r"\s*\)")
            if not any((a := absoluto.fullmatch(x)) and (a.group("q") or _importado_de_path(contexto, "isAbsolute"))
                       for x in outras):
                continue
        if ling == "go" and not any(re.fullmatch(re.escape(b.group("e")) + r"\s*!=\s*nil", x) for x in outras):
            continue
        return True
    return False


def _do_arquivo(contexto: _Contexto) -> _Contexto:
    """M1a: the whole-file view of a helper-body context (summaries see only the body), for file-level facts."""
    ind, c = contexto.indice, contexto.caminho
    if ind is None or c not in ind.arquivos or ind.codigo(c) is contexto.codigo:
        return contexto
    chave = ("arquivo_ctx", c, contexto.lente.id if contexto.lente is not None else None)
    if chave not in ind._resumos:
        linhas = ind.arquivos[c][1]
        ind._resumos[chave] = _Contexto(contexto.linguagem, linhas, [_logica(linhas, i) for i in range(len(linhas))],
                                        "\n".join(linhas), contexto.lente, ind, ind.codigo(c), c)
    return ind._resumos[chave]


def _importado_de_path(contexto: _Contexto, nome: str) -> bool:
    """TS: `nome` is a named import from "path"/"node:path" and no local definition shadows it."""
    contexto = _do_arquivo(contexto)
    n = re.escape(nome)
    importado = any(re.match(r"\s*import\s*\{[^}]*(?<![\w$])" + n + r"(?![\w$])(?!\s+as\b)[^}]*\}\s*from\s*[\"'](?:node:)?path[\"']",
                             linha) for linha in contexto.linhas)
    sombra = any(re.search(r"\b(?:function|const|let|var|class)\s+" + n + r"\b", linha) for linha in contexto.codigo)
    return importado and not sombra


def _fixo(contexto: _Contexto, valor: str, i: int) -> bool:
    """The last assignment of `valor` (dominating line i) takes it only from a literal constant collection."""
    ini, _, proprio = _escopo(contexto, i)
    if not proprio:
        return False
    k = _ultima_atribuicao(contexto, valor, ini, i)
    if k is None or not _no_topo(contexto, k, i):
        return False
    listas = _listas_visiveis(contexto, i)
    v, linha = re.escape(valor), contexto.codigo[k]
    na_linha = (
        r"(?<![\w.$])" + v + r"\s*(?::\s*[^=\n]{1,40})?:?=\s*" + _LISTA
        + r"(?:\[[^\]\n]{1,80}\]|\.get\(\s*(?:[^,()\n]|\([^()\n]{0,80}\)){1,120}\)"
          r"|\.getOrDefault\(\s*(?:[^,()\n]|\([^()\n]{0,80}\)){1,120},\s*\"[^\"\n]{0,80}\"\s*\))"
          r"\s*;?\s*$",
        r"^\s*for\s+(?:\w+\s*,\s*)?" + v + r"(?:\s*,\s*\w+)?\s+in\s+(?:sorted\(\s*)?" + _LISTA + r"\s*\)?\s*:",
        r"^\s*for\s*\(\s*(?:const|let|var)\s+" + v + r"\s+of\s+" + _LISTA + r"\s*\)",
        r"^\s*for\s+(?:_|\w+)\s*,\s*" + v + r"\s*:=\s*range\s+" + _LISTA + r"\s*\{",
        r"^\s*for\s+" + v + r"\s*(?:,\s*\w+)?\s*:=\s*range\s+" + _LISTA + r"\s*\{",
        r"^\s*for\s+&?" + v + r"\s+in\s+&?" + _LISTA + r"(?:\.iter\(\))?\s*\{",
        r"^\s*for\s*\(\s*(?:final\s+)?\w+\s+" + v + r"\s*:\s*" + _LISTA + r"\s*\)",
    )
    # K11: an inline literal collection iterated in place is an allowlist too
    em_linha = (r"(?:" + listas + r"|\[\]string\s*\{\s*" + _LITERAIS + r"\}|&?\[\s*" + _LITERAIS + r"\]|\(\s*" + _LITERAIS
                + r"\)|\{\s*" + _LITERAIS + r"\})")
    if any(re.search(f.replace(_LISTA, em_linha), linha) for f in na_linha):
        return True
    texto = "\n".join(contexto.codigo[k:i])
    em_bloco = (
        r"(?<![\w.$])" + v + r"\s*,\s*(?P<ok>\w+)\s*:?=\s*" + _LISTA + r"\[[^\]\n]{1,80}\]\s*\n\s*if\s+!\s*(?P=ok)\s*\{"
        r"\s*\n?\s*(?:return\b|panic\()",
        r"(?<![\w.$])" + v + r"\s*=\s*switch\s*\([^)\n]{1,80}\)\s*\{\s*(?:case\s+[^\n;]{1,80}->\s*\"[^\"\n]{0,80}\"\s*;\s*)"
        r"{1,50}default\s*->\s*throw\b",
        r"\blet\s+" + v + r"\s*=\s*match\s+[^{\n]{1,80}\{\s*(?:[^\n]{1,80}=>\s*\"[^\"\n]{0,80}\"\s*,\s*){1,50}"
        r"_\s*=>\s*(?:return\b|bail!|panic!|Err\(|unreachable!)",
    )
    for f in em_bloco:
        m = re.search(f.replace(_LISTA, listas), texto)
        if m and m.start() < len(linha):
            return True
    return False


def _lista_permitida(contexto: _Contexto, valor: str, i: int) -> bool:
    return _guardado(contexto, valor, i) or _fixo(contexto, valor, i)


def _de_ajudante(contexto: _Contexto, valor: str, i: int) -> bool:
    """`valor` was last assigned (dominating line i) from a local helper whose every returned value is checked."""
    ini, _, proprio = _escopo(contexto, i)
    if not proprio or contexto.indice is None:
        return False
    k = _ultima_atribuicao(contexto, valor, ini, i)
    if k is None or not _no_topo(contexto, k, i):
        return False
    m = _ATRIBUICAO.match(contexto.codigo[k])
    if not m or m.group("t") != valor:
        return False
    resto = contexto.codigo[k][m.end():]
    # `x = c ? h(a) : null` / `x = h(a) if c else None`: an assignment from h(a) once the sentinel is excluded
    ternario = (re.match(r"\s*[^?:\n]{1,200}\?\s*(?P<f>[^?:\n]+?)\s*:\s*(?:null|undefined|nil)\s*;?\s*$", resto)
                or re.match(r"\s*(?P<f>[^\n]+?)\s+if\s+[^\n]{1,200}?\s+else\s+None\s*$", resto))
    if ternario:
        if not _sentinela_excluida(contexto, valor, k, i):
            return False
        resto = " " * ternario.start("f") + ternario.group("f")
    chamada = _CHAMADA_RHS.match(resto)
    if not chamada:
        return False
    texto = resto[chamada.start("f"):]
    fim = _fim_chamada(texto)
    if not _RESTO_CHAMADA.match(texto[fim:]):
        return False
    resumo = contexto.indice.resumo(contexto.lente, contexto.linguagem, chamada.group("f"), contexto.caminho,
                                    chamada.group("q"), k, _aguardada(resto, chamada.start("q"), chamada.start("f") + fim))
    if not resumo.retorna:
        # M4a: `a, b = h(..)` where every return of h is a tuple whose first element is checked: credit `a` only
        tupla = re.match(r"\s*(?:(?:let|const|var)\s+)?[\(\[]?\s*" + re.escape(valor) + r"\s*,", contexto.codigo[k])
        return bool(resumo.primeiro and tupla and not ternario)
    if resumo.sentinela and not ternario:
        ok = re.match(r"\s*(?:(?:let|const|var)\s+)?\(?\s*" + re.escape(valor) + r"\s*,\s*(?P<ok>\w+)", contexto.codigo[k])
        if ok and ok.group("ok") != "_":
            return _sentinela_excluida(contexto, ok.group("ok"), k, i)
        return not ok and _sentinela_excluida(contexto, valor, k, i)
    return True


_CAMPO_SECRETO = re.compile(r"(?i)\bself\.\w*(?:pass(?:wd|word)?|senha|secret|segredo|key|token|credential|cred|private|auth)\w*\b")


def _debug_redigido(contexto: _Contexto, i: int) -> bool:
    """K13: line i only `{:?}`-formats one value whose type T is known (`let x = T::new/T::from_*(..)` / `T {..}`)
    and T has exactly one hand-written `impl Debug for T` in the analysed files that never reads a secret-named
    field (a literal stands in for it), with no `derive(.. Debug ..)` on T."""
    linha = contexto.codigo[i]
    m = re.search(r"!\(\s*\"[^\"\n]{0,200}\"\s*,\s*&?(?P<x>[a-z_]\w*)\s*\)\s*;?\s*$", linha)
    if not m or contexto.indice is None or len(re.findall(r"\{[^{}\n]{0,20}\}", linha)) != 1:
        return False
    ini, _, proprio = _escopo(contexto, i)
    k = _ultima_atribuicao(contexto, m.group("x"), ini, i) if proprio else None
    tipo = re.match(r"\s*let\s+(?:mut\s+)?" + re.escape(m.group("x")) + r"\s*(?::\s*(?P<a>[A-Z]\w*)\s*)?=\s*(?P<t>[A-Z]\w*)"
                    r"(?:::(?:new|from_\w+|default|load\w*)\(|\s*\{)", contexto.codigo[k]) if k is not None else None
    if not tipo or (tipo.group("a") and tipo.group("a") != tipo.group("t")) or not _no_topo(contexto, k, i):
        return False
    t = re.escape(tipo.group("t"))
    impls, derivado = [], False
    for c in contexto.indice.arquivos:
        if contexto.indice.arquivos[c][0] != "rust":
            continue
        codigo = contexto.indice.codigo(c)
        for j, l in enumerate(codigo):
            if re.match(r"\s*impl(?:<[^>\n]{0,80}>)?\s+(?:(?:std::)?fmt::)?Debug\s+for\s+" + t + r"\b", l):
                impls.append((codigo, j))
            if re.match(r"\s*(?:pub(?:\([^)\n]{0,40}\))?\s+)?(?:struct|enum)\s+" + t + r"\b", l):
                atributos = []
                for a in range(j - 1, max(-1, j - 12), -1):
                    if not codigo[a].strip().startswith("#["):
                        break
                    atributos.append(codigo[a])
                derivado = derivado or any(re.search(r"\bderive\([^)]*\bDebug\b", a) for a in atributos)
    if derivado or len(impls) != 1:
        return False
    codigo, j = impls[0]
    nivel, fim = 0, None
    for f in range(j, min(len(codigo), j + 200)):
        sem = _sem_textos(codigo[f])
        nivel += sem.count("{") - sem.count("}")
        if f > j and nivel <= 0 or (f == j and "{" in sem and nivel == 0):
            fim = f
            break
    if fim is None:
        return False
    return not any(_CAMPO_SECRETO.search(_sem_textos(l)) for l in codigo[j:fim + 1])


_NAO_SHELL = frozenset(("execFile", "execFileSync", "spawn", "spawnSync"))
_SHELL_TS = frozenset(("exec", "execSync"))
_PROGRAMA_SHELL = re.compile(r"(?:/bin/)?(?:sh|bash|zsh|dash|ksh|fish|cmd|cmd\.exe|powershell|pwsh)")


def _argv_validado(contexto: _Contexto, i: int) -> bool:
    """K10: line i imports child_process non-shell APIs (`execFile`/`spawn`, also through `promisify(..)` aliases) and
    every call of them in the file runs a literal non-shell program with an argv literal whose dynamic elements are
    checked, behind a literal prefix that does not start with `-`, or numeric. Shell APIs used at all: no credit."""
    codigo = contexto.codigo
    m = (re.match(r"\s*import\s*\{(?P<n>[^}\n]*)\}\s*from\s*[\"'](?:node:)?child_process[\"']\s*;?\s*$", codigo[i])
         or re.match(r"\s*(?:const|let|var)\s*\{(?P<n>[^}\n]*)\}\s*=\s*require\(\s*[\"'](?:node:)?child_process[\"']\s*\)"
                     r"\s*;?\s*$", codigo[i]))
    if not m:
        return False
    nomes = {}
    for parte in m.group("n").split(","):
        p = re.fullmatch(r"\s*(?P<o>\w+)(?:\s*(?:as|:)\s*(?P<a>\w+))?\s*", parte)
        if not p:
            if parte.strip():
                return False
            continue
        if p.group("o") not in _NAO_SHELL | _SHELL_TS:
            return False
        nomes[p.group("a") or p.group("o")] = p.group("o") in _NAO_SHELL
    chamaveis, apelidos = {n for n, seguro in nomes.items() if seguro}, {}
    for k, linha in enumerate(codigo):
        a = re.match(r"\s*(?:const|let|var)\s+(?P<a>\w+)\s*=\s*(?:util\.)?promisify\(\s*(?P<f>\w+)\s*\)\s*;?\s*$", linha)
        if a and a.group("f") in nomes:
            if not nomes[a.group("f")]:
                return False  # an alias of a shell API stays a hard sink
            apelidos[a.group("a")] = k
    chamaveis |= set(apelidos)
    shell = [n for n, seguro in nomes.items() if not seguro]
    ref = re.compile(r"(?<![\w$.])(" + "|".join(map(re.escape, sorted(chamaveis | set(shell)))) + r")(?![\w$])") \
        if chamaveis or shell else None
    chamadas = 0
    for j, linha in enumerate(codigo):
        if j == i or ref is None:
            continue
        cega = _cego(linha)
        for r in ref.finditer(cega):
            if apelidos.get(r.group(1)) == j and re.match(r"\s*(?:const|let|var)\s+" + r.group(1) + r"\b", linha):
                continue
            if r.group(1) not in chamaveis:
                if re.search(r"\(\s*" + r.group(1) + r"\s*\)", cega[:r.end() + 2]) and apelidos:
                    continue  # `promisify(exec)` was rejected above; `promisify(execFile)` is the alias itself
                return False
            if re.search(r"promisify\(\s*$", cega[:r.start()]):
                continue
            if not cega[r.end():].lstrip().startswith("(") or not _argv_ok(contexto, linha, r.end(), j):
                return False
            chamadas += 1
    return chamadas > 0


def _apelido_nao_shell(codigo: list[str], nome: str) -> bool:
    """Every definition of alias `nome` in this file binds a non-shell child_process API."""
    definicoes = [re.match(r"\s*(?:export\s+)?(?:const|let|var)\s+" + re.escape(nome) + r"\s*(?::[^=\n]{1,80})?=\s*(?:(?:util\.)?"
                           r"promisify\(\s*)?(?:[\w$]+\.)?(?P<f>\w+)", l) for l in codigo]
    definicoes = [d for d in definicoes if d]
    return bool(definicoes) and all(d.group("f") in _NAO_SHELL for d in definicoes)


_CHAMADA_EXEC = re.compile(
    r"\s*(?:(?:const|let|var)\s+(?:[\w$]+|\{[\w$\s,:]{1,200}\}|\[[\w$\s,]{1,200}\])\s*(?::[^=\n]{1,60})?=\s*"
    r"|return\s+)?(?:await\s+)?(?P<f>[A-Za-z_$][\w$]*)\s*\(")


def _chamada_argv_ok(contexto: _Contexto, i: int) -> bool:
    """K10: line i is one call statement of a non-shell alias or imported non-shell API with a validated argv."""
    linha = contexto.codigo[i]
    # M10b-5b: the left side (a name or a `{..}` / `[..]` destructuring pattern) has no bearing on argv safety
    m = _CHAMADA_EXEC.match(linha)
    if not m:
        return False
    f = m.group("f")
    importado = any(re.match(r"\s*import\s*\{[^}\n]*\b" + re.escape(f) + r"\b[^}\n]*\}\s*from\s*[\"'](?:node:)?child_process[\"']", l)
                    for l in contexto.codigo) and f in _NAO_SHELL
    if not (importado or _apelido_nao_shell(contexto.codigo, f)):
        return False
    cega = _cego(linha)
    abre = m.end() - 1
    if not re.fullmatch(r"\s*;?\s*", cega[abre + _fim_chamada(cega[abre:]):]):
        return False
    return _argv_ok(contexto, linha, m.start("f") + len(f), i)


def _argv_ok(contexto: _Contexto, linha: str, inicio: int, j: int) -> bool:
    cega = _cego(linha)
    abre = inicio + cega[inicio:].find("(")
    fim = abre + _fim_chamada(cega[abre:])
    posicoes, k = [], abre + 1
    for parte in _argumentos(cega[abre:fim]):
        posicoes.append((k, k + len(parte)))
        k += len(parte) + 1
    args = [linha[a:b].strip() for a, b in posicoes]
    programa = re.fullmatch(r"[\"'](?P<p>[\w./-]{1,80})[\"']", args[0]) if args else None
    if not programa or _PROGRAMA_SHELL.fullmatch(programa.group("p").rsplit("/", 1)[-1]):
        return False
    if len(args) == 1:
        return True
    argv = args[1]
    if re.fullmatch(r"[A-Za-z_$][\w$]*", argv):
        argv = _argv_constante(contexto, argv, j) or ""  # M10: a const array bound once, used only here
    lista = re.fullmatch(r"\[(?P<x>.*)\]", argv, re.S)
    if not lista or (len(args) > 2 and re.search(r"\bshell\b", args[2])):
        return False
    elementos = [e.strip() for e in _argumentos("(" + lista.group("x") + ")") if e.strip()]
    return all(_elemento_argv(contexto, e, j, elementos[k - 1] if k else "") for k, e in enumerate(elementos))


def _argv_constante(contexto: _Contexto, nome: str, j: int) -> str | None:
    """M10: the array literal of `const nome = [..]`, bound once in the function of line j before it, when every
    other occurrence of `nome` is the argv argument at line j (never mutated, aliased or passed elsewhere)."""
    ini, fim, proprio = _escopo(contexto, j)
    if not proprio:
        return None
    ref = re.compile(r"(?<![\w$.])" + re.escape(nome) + r"(?![\w$])")
    usos = [k for k in range(ini, fim + 1) if ref.search(_sem_textos(contexto.codigo[k]))]
    definicao = [k for k in usos if re.match(r"\s*const\s+" + re.escape(nome) + r"\s*(?::[^=\n]{1,40})?=\s*\[", contexto.codigo[k])]
    if len(definicao) != 1 or sorted(usos) != sorted(definicao + [j]) or definicao[0] >= j:
        return None
    if len(ref.findall(_sem_textos(contexto.codigo[j]))) != 1 or not _no_topo(contexto, definicao[0], j):
        return None
    texto = _instrucao(contexto.linhas, definicao[0])
    m = re.match(r"\s*const\s+" + re.escape(nome) + r"\s*(?::[^=\n]{1,40})?=\s*", texto)
    resto = texto[m.end():].rstrip().rstrip(";").rstrip()
    if not resto.startswith("[") or _fim_agrupamento(_cego(resto)) != len(resto):
        return None
    return resto


def _fim_agrupamento(texto: str) -> int:
    """Index just after the bracket group that opens at texto[0] (`[`, `{` or `(`), counting all three kinds."""
    nivel = 0
    for k, c in enumerate(texto):
        if c in "([{":
            nivel += 1
        elif c in ")]}":
            nivel -= 1
            if nivel == 0:
                return k + 1
    return len(texto) + 1


def _numerico_ts(contexto: _Contexto, e: str, j: int, nivel: int = 0) -> bool:
    """M10b-2: an expression that always yields a number whatever its arguments: a numeric literal, `Number(..)`,
    `parseInt(..)`, `parseFloat(..)`, `X || n` / `X ?? n` of such forms, `Math.min/max/abs(..)` of such forms, a
    module const bound to a numeric literal, or a const / options field (M10b-1) resolved to such a form."""
    e = _sem_parenteses(e)
    if nivel > 6 or not e:
        return False
    if re.fullmatch(r"\d{1,15}(?:\.\d{1,15})?", e):
        return True
    partes = _disjuntos_ts(e)
    if len(partes) > 1:
        return all(_numerico_ts(contexto, x, j, nivel + 1) for x in partes)
    cego = _cego(e)
    if re.match(r"(?:Number|parseInt|parseFloat)\s*\(", e) and _fim_chamada(cego) == len(e):
        return True
    m = re.match(r"Math\.(?:min|max|abs)\s*\(", e)
    if m and _fim_chamada(cego) == len(e):
        args = _argumentos(e[m.end() - 1:])
        return bool(args) and all(_numerico_ts(contexto, x, j, nivel + 1) for x in args)
    return any(_numerico_ts(contexto, x, k, nivel + 1) for x, k in _resolvido(contexto, e, j)) and all(
        _numerico_ts(contexto, x, k, nivel + 1) for x, k in _resolvido(contexto, e, j))


def _nao_negativo(contexto: _Contexto, e: str, j: int, nivel: int = 0) -> bool:
    """A numeric form proven never negative: a non-negative literal, `Math.abs(..)`, `Math.max(K, ..)` with K a
    non-negative literal or module const, or a name guarded by an exiting `x < 0` / `x <= 0` / `x < 1` /
    `!(x >= 0)` check (NaN and Infinity print without a leading `-`)."""
    e = _sem_parenteses(e)
    if nivel > 6 or not e:
        return False
    if re.fullmatch(r"\d{1,15}(?:\.\d{1,15})?", e):
        return True
    cego = _cego(e)
    if re.match(r"Math\.abs\s*\(", e) and _fim_chamada(cego) == len(e):
        return True
    m = re.match(r"Math\.max\s*\(", e)
    if m and _fim_chamada(cego) == len(e):
        return any(_nao_negativo(contexto, x, j, nivel + 1) and not re.search(r"[(|?]", x)
                   for x in _argumentos(e[m.end() - 1:]))
    if re.fullmatch(r"[A-Za-z_$][\w$]*", e) and _guarda_nao_negativo(contexto, e, j):
        return True
    resolvidos = _resolvido(contexto, e, j)
    return bool(resolvidos) and all(_nao_negativo(contexto, x, k, nivel + 1) for x, k in resolvidos)


def _sem_parenteses(e: str) -> str:
    e = e.strip()
    while e.startswith("(") and _fim_agrupamento(_cego(e)) == len(e):
        e = e[1:-1].strip()
    return e


def _disjuntos_ts(e: str) -> list[str]:
    """Top-level `||` / `??` operands of a TS expression."""
    cego, partes, nivel, ini, k = _cego(e), [], 0, 0, 0
    while k < len(cego):
        c = cego[k]
        if c in "([{":
            nivel += 1
        elif c in ")]}":
            nivel -= 1
        elif nivel == 0 and cego.startswith(("||", "??"), k):
            partes.append(e[ini:k])
            ini, k = k + 2, k + 2
            continue
        k += 1
    return partes + [e[ini:]]


def _resolvido(contexto: _Contexto, e: str, j: int) -> list[tuple[str, int]]:
    """The expressions `e` stands for, each with the line whose scope resolves its own names: a module const bound
    once to a numeric literal (not shadowed), a function const bound once before j, or a field of an options
    object (M10b-1); [] when it cannot be resolved."""
    if re.fullmatch(r"[A-Za-z_$][\w$]*", e):
        if _constante_literal(contexto, e) and not _sombreado_ate(contexto, e, j):
            linha = next((x for x in _do_arquivo(contexto).linhas if re.match(r"\s*(?:export\s+)?const\s+" + re.escape(e) + r"\b", x)), "")
            valor = re.search(r"=\s*(?P<v>-?\d{1,15}(?:\.\d{1,15})?)\s*;?\s*$", linha)
            return [(valor.group("v"), j)] if valor else []
        definicao = _const_local(contexto, e, j)
        return [(definicao[0], definicao[1])] if definicao else []
    campo = re.fullmatch(r"(?P<o>[A-Za-z_$][\w$]*)\.(?P<f>[A-Za-z_$][\w$]*)", e)
    if not campo:
        return []
    campos = _objeto_constante(contexto, campo.group("o"), j)
    if not campos:
        return []
    valores = [c.get(campo.group("f")) for c in campos]
    return [v for v in valores if v is not None] if all(v is not None for v in valores) else []


def _const_local(contexto: _Contexto, nome: str, j: int) -> tuple[str, int] | None:
    """(initializer, line) of `const nome = ..;` bound once in j's function before j."""
    ini, fim, proprio = _escopo(contexto, j)
    if not proprio:
        return None
    ligacoes = [k for k in range(ini, fim + 1) if _reatribui(contexto.codigo[k], nome)]
    if len(ligacoes) != 1 or ligacoes[0] > j:
        return None
    k = ligacoes[0]
    texto = _instrucao(contexto.linhas, k)
    m = re.match(r"\s*const\s+" + re.escape(nome) + r"\s*(?::[^=\n]{1,40})?=\s*(?P<v>[^;]*?)\s*;?\s*$", texto)
    if not m:
        m = re.search(r"(?:^|[;{]\s*)const\s+" + re.escape(nome) + r"\s*(?::[^=\n]{1,40})?=\s*(?P<v>[^;]{1,400});", texto)
    return (m.group("v"), k) if m else None


def _guarda_nao_negativo(contexto: _Contexto, nome: str, j: int) -> bool:
    """A dominating exiting guard on a const `nome` whose condition (or one disjunct, no assignment) is `nome < 0`,
    `nome <= 0`, `nome < 1` or `!(nome >= 0)`."""
    if _const_local(contexto, nome, j) is None:
        return False
    n = re.escape(nome)
    teste = re.compile(r"\s*(?:" + n + r"\s*(?:<\s*0|<=\s*0|<\s*1)|!\s*\(\s*" + n + r"\s*>=\s*0\s*\))\s*")
    ini, _, _ = _escopo(contexto, j)
    for k in range(j - 1, ini, -1):
        if not re.match(r"\s*if\b", contexto.codigo[k]) or not _no_topo(contexto, k, j) or not _saida(contexto, k):
            continue
        partes = _partes_disjuntas(contexto, k)
        condicao = _condicao(contexto, k)
        if any(teste.fullmatch(x) for x in partes or [_sem_parenteses(condicao or "")]):
            return True
    return False


def _objeto_constante(contexto: _Contexto, nome: str, j: int) -> list[dict[str, tuple[str, int]]] | None:
    """Fields of options object `nome` (one dict per possible object): `const nome = {..}` or, M10b-1,
    `const nome = [await] h(..)` with h a same-file non-exported ES-module function whose every return is an
    object literal without spread. `nome` is bound once in j's function before j, no field is ever written and
    every other use reads a field (never passed on or spread)."""
    ini, fim, proprio = _escopo(contexto, j)
    if not proprio:
        return None
    n = re.escape(nome)
    ligacoes = [k for k in range(ini, fim + 1) if _reatribui(contexto.codigo[k], nome)]
    if len(ligacoes) != 1 or ligacoes[0] >= j:
        return None
    k = ligacoes[0]
    escrita = re.compile(r"(?<![\w$.])" + n + r"\s*(?:\.\s*[\w$]+|\[[^\]\n]*\])\s*(?:[-+*/%|&^]|\?\?|\|\||&&)?=(?![=>])|"
                         r"\bObject\.assign\(\s*" + n + r"\b")
    uso = re.compile(r"(?<![\w$.])" + n + r"(?![\w$])")
    for x in range(ini, fim + 1):
        texto = _sem_textos(contexto.codigo[x])
        if escrita.search(texto):
            return None
        if x != k and any(not re.match(r"\s*\.\s*[\w$]+(?!\s*\()", texto[u.end():]) for u in uso.finditer(texto)):
            return None
    instrucao = _instrucao(contexto.linhas, k)
    literal = re.match(r"\s*const\s+" + n + r"\s*(?::[^=\n]{1,60})?=\s*(?=\{)", instrucao)
    if literal:
        campos = _campos_objeto(instrucao[literal.end():])
        return [{c: (v, k) for c, v in campos.items()}] if campos is not None else None
    chamada = re.match(r"\s*const\s+" + n + r"\s*(?::[^=\n]{1,60})?=\s*(?:await\s+)?(?P<f>[A-Za-z_$][\w$]*)\s*\(", instrucao)
    if not chamada or contexto.linguagem != "typescript" or contexto.indice is None:
        return None
    defs = [(a, b) for f, a, b in contexto.indice.funcoes(contexto.caminho) if f == chamada.group("f")]
    if len(defs) != 1 or not _privada(contexto, chamada.group("f"), defs[0][0]):
        return None
    a, b = defs[0]
    objetos = []
    for x in range(a, b + 1):
        for r in re.finditer(r"\breturn\b", _cego(contexto.linhas[x])):
            resto = contexto.linhas[x][r.end():].lstrip()
            campos = _campos_objeto(resto) if resto.startswith("{") else None
            if campos is None:
                return None
            # shorthand `{ f }`: h's own const f; anything else stays the expression itself
            objetos.append({c: (_const_local(contexto, v, x) or (v, x)) if v == c else (v, x) for c, v in campos.items()})
    return objetos or None


def _campos_objeto(texto: str) -> dict[str, str] | None:
    """`{ a, b: e }` at the start of texto -> {"a": "a", "b": "e"}; None with a spread, computed key or method."""
    fim = _fim_agrupamento(_cego(texto))
    if fim > len(texto):
        return None
    corpo, campos = texto[1:fim - 1], {}
    for parte in _argumentos("(" + corpo + ")"):
        parte = parte.strip()
        if not parte:
            continue
        m = re.fullmatch(r"(?P<k>[A-Za-z_$][\w$]*)\s*(?::\s*(?P<v>.+))?", parte, re.S)
        if not m or "..." in parte:
            return None
        campos[m.group("k")] = (m.group("v") or m.group("k")).strip()
    return campos


def _campo_protegido(contexto: _Contexto, e: str, j: int) -> bool:
    """`obj.f` of an options object (literal or private helper) never written nor passed, checked exactly as
    `obj.f` by a dominating guard (resolution alone gives no credit)."""
    campo = re.fullmatch(r"(?P<o>[A-Za-z_$][\w$]*)\.[A-Za-z_$][\w$]*", e)
    return bool(campo) and _objeto_constante(contexto, campo.group("o"), j) is not None and _guardado(contexto, e, j)


def _elemento_argv(contexto: _Contexto, e: str, j: int, anterior: str = "") -> bool:
    if re.fullmatch(r"\"[^\"\n]*\"|'[^'\n]*'|\x60[^\x60$\n]*\x60|\d+", e):
        return True
    numero = re.fullmatch(r"String\((?P<e>.*)\)", e, re.S)
    if numero and _fim_chamada(_cego(e)) == len(e) and _numerico_ts(contexto, numero.group("e"), j):
        # a number may print as `-7` / `-Infinity`: credited only when proven non-negative or when it is the value
        # of the preceding literal option (ADVERSARIAL-ONLY residue: that option may really be a flag)
        return _nao_negativo(contexto, numero.group("e"), j) or re.fullmatch(r"[\"']-[^\"'\n]*[\"']", anterior) is not None
    soma = re.fullmatch(r"[\"'](?P<l>[^\"'\n]+)[\"']\s*\+\s*(?P<x>[A-Za-z_$][\w$]*)", e)
    if soma:
        return _prefixo_fixo(soma.group("l")) and (
            _constante_ts(contexto, soma.group("x")) or _protegido(contexto, soma.group("x"), j))
    nome_ts = r"[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)?"
    modelo = re.fullmatch(r"\x60(?P<t>(?:[^\x60$\n]|\$\{[^{}\x60\n]{1,200}\}){1,300})\x60", e)
    if modelo:
        # the text before the first dynamic value (literals and constants) must exist and not start with `-`
        inicio, dinamico = "", False
        for parte in re.split(r"(\$\{[^{}\x60\n]{1,200}\})", modelo.group("t")):
            interno = re.fullmatch(r"\$\{(.*)\}", parte, re.S)
            x = interno.group(1).strip() if interno else None
            if x is not None and re.fullmatch(nome_ts, x) and _constante_ts(contexto, x) and not dinamico:
                inicio += _valor_constante_ts(contexto, x)
            elif x is not None:
                if re.fullmatch(nome_ts, x) and (_campo_protegido(contexto, x, j) if "." in x else _protegido(contexto, x, j)):
                    dinamico = True
                elif _numerico_ts(contexto, x, j):  # M10b-2: a number after a fixed prefix never starts the element
                    dinamico = True
                else:
                    return False
            elif not dinamico:
                inicio += parte
        return not dinamico or _prefixo_fixo(inicio)
    if re.fullmatch(r"[A-Za-z_$][\w$]*", e):
        return _protegido(contexto, e, j) and _sem_traco_inicial(contexto, e, j)
    return False


def _constante_ts(contexto: _Contexto, nome: str) -> bool:
    """A module-level `const NAME = "literal"` bound once."""
    n = re.escape(nome)
    definicoes = [l for l in contexto.codigo if re.search(r"(?<![\w$.])" + n + r"\s*=(?!=)", _sem_textos(l))]
    return len(definicoes) == 1 and re.match(r"const\s+" + n + r"\s*(?::\s*string\s*)?=\s*[\"'\x60][^\"'\x60$\n]*[\"'\x60]\s*;?\s*$",
                                             definicoes[0]) is not None


def _prefixo_fixo(prefixo: str) -> bool:
    """A literal argv prefix that pins the element: not an option, or a whole `--opt=` whose value follows."""
    return prefixo != "" and (not prefixo.startswith("-") or re.fullmatch(r"-{1,2}[A-Za-z0-9][\w-]{0,40}=", prefixo) is not None)


def _valor_constante_ts(contexto: _Contexto, nome: str) -> str:
    for l in contexto.codigo:
        m = re.match(r"const\s+" + re.escape(nome) + r"\s*(?::\s*string\s*)?=\s*[\"'\x60](?P<v>[^\"'\x60$\n]*)[\"'\x60]", l)
        if m:
            return m.group("v")
    return ""


def _sem_traco_inicial(contexto: _Contexto, valor: str, j: int) -> bool:
    """Every check of `valor` before line j in its function is a literal anchored regex whose first atom cannot match
    `-` (so the checked value is never read as an option); membership checks (no regex) are fine."""
    ini, _, _ = _escopo(contexto, j)
    v = re.escape(valor)
    for linha in contexto.codigo[ini:j]:
        if not re.search(r"\.(?:test|match|exec)\(\s*" + v + r"\s*\)|\b" + v + r"\.match\(", linha):
            continue
        inicio = r"\^(?P<a>\[(?P<c>[^\]\n]{1,80})\]|\\[wd]|[A-Za-z0-9_])"
        rx = re.search(r"/" + inicio + r"[^/\n]*/[gimsuy]*\.test\(\s*" + v + r"\s*\)", linha)
        nomeada = re.search(r"(?<![\w.$])(?P<n>[A-Za-z_$][\w$]*)\.test\(\s*" + v + r"\s*\)", linha) if not rx else None
        if nomeada and contexto.indice is not None and re.fullmatch(contexto.indice.regexes(contexto.caminho)[0],
                                                                    nomeada.group("n")):
            # M10b-4: a named anchored regex bound once: its own first atom decides
            definicao = next((m for m in map(_DEF_REGEX.match, _do_arquivo(contexto).codigo)
                              if m and m.group("n") == nomeada.group("n")), None)
            padrao = (definicao.group("l") or definicao.group("p") or "") if definicao else ""
            rx = re.match(inicio, padrao)
        if not rx:
            return False
        classe = rx.group("c")
        if classe is not None and (classe.startswith(("-", "^")) or classe.endswith("-") or "\\-" in classe):
            return False
    return True


_FATIA_CURTA = (  # a prefix/suffix of at most 4 characters of the parameter @p@
    r"@p@\[\s*(?:0\s*)?:\s*[1-4]\s*\]|@p@\[\s*-[1-4]\s*:\s*\]",
    r"@p@\.(?:slice|substring|substr)\(\s*0\s*,\s*[1-4]\s*\)|@p@\.slice\(\s*-[1-4]\s*\)",
    r"&?@p@\[\s*(?:0\s*)?\.\.\s*[1-4]\s*\]",
)


def _mascara(contexto: _Contexto, nome: str) -> bool:
    """K12: a same-file helper whose every return is a literal, a <=4-character slice of its first parameter joined
    with literals, or a conditional of those: its result never carries the secret."""
    if contexto.indice is None or contexto.caminho not in contexto.indice.arquivos:
        return False
    definicoes = [(a, b) for n, a, b in contexto.indice.funcoes(contexto.caminho) if n == nome]
    if len(definicoes) != 1:
        return False
    ini, fim = definicoes[0]
    codigo = contexto.codigo
    params = _parametros(contexto.linguagem, codigo, ini, nome)
    retornos = _retornos(contexto.linguagem, codigo[ini:fim + 1])
    if not params or not retornos or any(_reatribui(l, params[0]) for l in codigo[ini + 1:fim + 1]):
        return False
    fatia = re.compile("|".join(f.replace("@p@", re.escape(params[0])) for f in _FATIA_CURTA))

    def termo(t: str) -> bool:
        t = t.strip()
        return bool(re.fullmatch(r"\"[^\"\n]*\"|'[^'\n]*'|\x60[^\x60$\n]*\x60", t) or fatia.fullmatch(t))

    def valor(e: str) -> bool:
        e = e.strip().rstrip(";").strip()
        cond = (re.fullmatch(r"(?P<a>.+?)\s+if\s+[^\n]+?\s+else\s+(?P<b>.+)", e)
                or re.fullmatch(r"[^?\n]+\?(?P<a>[^:\n]+):(?P<b>.+)", e))
        if cond:
            return valor(cond.group("a")) and valor(cond.group("b"))
        return all(termo(t) for t in e.split("+"))
    return all(valor(e) for _, e, _ in retornos)


def _sem_mascaras(contexto: _Contexto, logica: str) -> str | None:
    """The line with every call `h(x)` to a body-proved masking helper blanked, or None if there is none."""
    trocou, saida = False, logica
    for m in reversed(list(re.finditer(r"(?<![\w$.])(?P<f>[A-Za-z_]\w*)\(\s*&?[\w.]{1,80}\s*\)", logica))):
        if _mascara(contexto, m.group("f")):
            saida, trocou = saida[:m.start()] + " " * (m.end() - m.start()) + saida[m.end():], True
    return saida if trocou else None


def _sentinela_excluida(contexto: _Contexto, valor: str, k: int, i: int) -> bool:
    """A top-level guard between lines k and i exits when `valor` is the null sentinel."""
    v = re.escape(valor)
    nulo = re.compile(r"^\s*if\s*\(?\s*(?:!\s*" + v + r"|" + v + r"\s*===?\s*(?:null|undefined|nil)|not\s+" + v
                      + r"|" + v + r"\s+is\s+None)\s*\)?\s*(?:[:{]|return\b|throw\b|$)")
    return any(nulo.match(contexto.codigo[j]) and _no_topo(contexto, j, i) and _saida(contexto, j)
               for j in range(k + 1, i))


def _retornos(linguagem: str, corpo: list[str]) -> list[tuple[int, str, str]] | None:
    """(line, expression, blanked expression) of every return of a helper body; None if one cannot be parsed."""
    retornos, total = [], 0
    for j, linha in enumerate(corpo):
        sem = _sem_textos(linha)
        total += len(re.findall(r"\breturn\b", sem))
        retornos += [(j, linha[m.start("e"):m.end("e")], sem[m.start("e"):m.end("e")])
                     for m in _RETORNO_EM.finditer(sem)]
    if len(retornos) != total:
        return None
    if linguagem == "rust":
        cauda = [(j, l) for j, l in enumerate(corpo) if l.strip() and l.strip() not in ("}", "{")][1:]
        if cauda and not cauda[-1][1].rstrip().endswith((";", "{", "}")) and "return" not in cauda[-1][1]:
            retornos.append((cauda[-1][0], cauda[-1][1], _sem_textos(cauda[-1][1])))
    return retornos


def _resumir(lente_: Lente, linguagem: str, params: list[str], corpo: list[str], indice, caminho: str = "") \
        -> _Resumo:
    """Summary of one helper body (already blanked). Fail closed: any unparsed `return` clears pred/retorna."""
    contexto = _Contexto(linguagem, corpo, [(l, j) for j, l in enumerate(corpo)], "\n".join(corpo), lente_, indice,
                         codigo=corpo, caminho=caminho)
    exc, err = set(), set()
    base = next((_recuo(l) for l in corpo[1:] if l.strip() and l.strip() not in ("{", "}")), None)
    for k in range(1, len(corpo)):
        if re.search(r"\b(?:return|yield)\b", _sem_textos(corpo[k])):
            break
        if base is None or _recuo(corpo[k]) != base:
            continue
        for posicao, nome in enumerate(params):
            if any(_reatribui(corpo[j], nome) for j in range(1, k)):
                continue
            tipo = _guarda_em_linha(contexto, nome, k) or _guarda_ajudante(contexto, nome, k)
            if tipo == "excecao":
                exc.add(posicao)
            if tipo in ("excecao", "erro"):
                err.add(posicao)
    retornos = _retornos(linguagem, corpo)
    if not retornos:
        return _Resumo(frozenset(exc), frozenset(err), frozenset(), False)
    positivos = [((g.replace(r"\s+(?:not\s+)?in", r"\s+in"),), None)
                 for g in _PERTENCE + (_formatos_da(lente_.id))]
    falsos = [r for r in retornos if r[1].strip().rstrip(";").strip() in ("False", "false")]
    def positivo(expressao: str, nome: str, j: int) -> bool:
        """The expression is the positive check itself, or a conjunction with it as one conjunct (K3): no
        negation/disjunction outside the recognized check. Lens GUARD alternatives count on the name or on a value
        derived from it by a single parse (K2), with constant receivers."""
        resto, achou = _NAO_VAZIO.sub(" ", expressao), False
        for (g,), _ in positivos:
            padrao = _compilar(_preencher(g, indice, caminho), nome)
            if padrao.search(resto):
                resto, achou = padrao.sub(" ", resto), True
        for x in [nome] + _derivados(contexto, nome, j):
            for padrao in _guardas_json(contexto, x):
                if padrao.search(resto) and _receptores_constantes(contexto, resto, x):
                    resto, achou = padrao.sub(" ", resto), True
        return achou and not _NEGA_OU.search(_sem_textos(resto))
    pred = frozenset(
        posicao for posicao, nome in enumerate(params)
        if len(falsos) < len(retornos) and all(r in falsos or positivo(r[1], nome, r[0]) for r in retornos))

    def simples(j: int, expressao: str) -> bool:
        for parte in _topo(expressao.strip().rstrip(";").replace(",", ";")):
            if not _parte_retornada_ok(contexto, j, parte, positivos):
                return False
        return True
    retorna = all(simples(j, expressao) for j, expressao, _ in retornos)
    sentinela = any(all(_SENTINELA.fullmatch(parte.strip()) for parte in _topo(e.strip().rstrip(";").replace(",", ";")))
                    or re.search(r"(?::\s*(?:null|undefined|nil)|\belse\s+None)\s*;?\s*$", e)
                    for _, e, _ in retornos)
    tuplas = [(j, _topo(e.strip().rstrip(";").replace(",", ";"))) for j, e, _ in retornos]
    primeiro = (not retorna and all(len(x) >= 2 and len(x) == len(tuplas[0][1]) for _, x in tuplas)
                and all(not _SENTINELA.fullmatch(x[0].strip()) and _parte_retornada_ok(contexto, j, x[0], positivos)
                        for j, x in tuplas))
    return _Resumo(frozenset(exc), frozenset(err), pred, retorna, retorna and sentinela, primeiro)


_SENTINELA = re.compile(r"None|null|nil|undefined|false|False|Optional\.empty\(\)|\(\s*\)")
_EMBRULHO = re.compile(r"(?:Ok|Some|Optional\.of|Optional\.ofNullable)\(\s*(?P<x>[^()]*)\)")


def _parte_retornada_ok(contexto: _Contexto, j: int, parte: str, positivos) -> bool:
    """One returned value: a literal/sentinel, an error (`Err(..)`), or a checked value (possibly wrapped in
    Ok/Some/Optional.of), or `cond ? v : null` / `v if cond else None` where cond is an accepted check of v."""
    parte = parte.strip()
    embrulho = _EMBRULHO.fullmatch(parte)
    if embrulho:
        parte = embrulho.group("x").strip()
    if _SENTINELA.fullmatch(parte) or re.fullmatch(r"Err\(.*\)", parte):
        return True
    m = _SIMPLES.fullmatch(parte)
    if m:
        nome = m.group("i")
        return not nome or nome in ("true", "True") or _lista_permitida(contexto, nome, j) \
            or _toda_definicao_verificada(contexto, nome, j) \
            or any(_guarda_json_da_lente(contexto, x, j) for x in [nome] + _derivados(contexto, nome, j)) \
            or (contexto.lente.id == "injecao" and _sql_composta(contexto, nome, j))
    # K11: a SQL fragment the helper composes from literals, placeholders and allowlisted names
    juncao = (re.fullmatch(r"[rRuU]?(?P<q>[\"'])[^\"'\n]{0,80}(?P=q)\.join\(\s*(?P<n>[A-Za-z_]\w*)\s*\)", parte)
              or re.fullmatch(r"strings\.Join\(\s*(?P<n>[A-Za-z_]\w*)\s*,\s*\"[^\"\n]{0,80}\"\s*\)", parte))
    if juncao and contexto.lente.id == "injecao":
        return _sql_composta(contexto, juncao.group("n"), j)
    t = (re.fullmatch(r"(?P<c>[^?:\n]+?)\?\s*(?P<a>[A-Za-z_]\w*)\s*:\s*(?:null|undefined|nil)", parte)
         or re.fullmatch(r"(?P<a>[A-Za-z_]\w*)\s+if\s+(?P<c>.+?)\s+else\s+None", parte))
    if not t:
        return False
    condicao, nome = t.group("c").strip(), t.group("a")
    if _NEGA_OU.search(_sem_textos(condicao)) or _ATRIBUI_EM.search(_sem_textos(condicao)):
        return False
    if not _receptores_constantes(contexto, condicao, nome):
        return False
    for x in [nome] + _derivados(contexto, nome, j):
        for (g,), _ in positivos:
            if _compilar(_preencher(g, contexto.indice, contexto.caminho), x).search(condicao):
                return True
        if any(p.search(condicao) for p in _guardas_json(contexto, x)):
            return True
    return False


_PARSE = r"(?:(?:urllib\.parse\.)?url(?:parse|split)|new\s+URL|url\.Parse|Url::parse|URI\.create|new\s+URI)"


def _derivados(contexto: _Contexto, nome: str, j: int) -> list[str]:
    """Names bound exactly once before line j to a single parse of `nome`, with `nome` itself never rebound."""
    codigo = contexto.codigo
    if any(_reatribui(codigo[k], nome) for k in range(1, j)):
        return []
    achados = []
    for k in range(1, j):
        m = re.match(r"\s*(?:(?:let|const|var|final)\s+)?(?:[A-Z]\w*\s+)?(?P<d>[a-z_]\w*)\s*(?:,\s*\w+\s*)?:?=\s*"
                     + _PARSE + r"\(\s*" + re.escape(nome) + r"\s*\)\s*(?:\?|\.unwrap\(\))?\s*;?\s*$", codigo[k])
        if m and sum(1 for x in range(len(codigo)) if _reatribui(codigo[x], m.group("d"))) == 1:
            achados.append(m.group("d"))
    return achados


def _guardas_json(contexto: _Contexto, valor: str) -> list[re.Pattern]:
    """The lens's own JSON GUARD alternatives for this language, bound to `valor`."""
    if contexto.lente is None:
        return []
    padroes = []
    for n in dict(contexto.lente.neutralizadores).get(contexto.linguagem, ()):
        for c in n.controles:
            if MARCA_VARIAVEL not in c or contexto.lente.id == "segredos":
                continue
            padroes += [_compilar(_preencher(a, contexto.indice, contexto.caminho), valor)
                        for a in _alternativas(c) if MARCA_VARIAVEL in a and "assert" not in a and _es_guarda(a)]
    return padroes


def _guarda_json_da_lente(contexto: _Contexto, valor: str, j: int) -> bool:
    """`valor` is guarded before line j by a top-level `if` built from one of the lens's JSON GUARD alternatives."""
    return any(_guarda_json(contexto, p, valor, j) for p in _guardas_json(contexto, valor))


_CHAMADA_DESCONHECIDA = re.compile(
    r"(?<![\w$.])(?:[a-z_][\w.]*\.)?(?!(?:format|str|int|len|sprintf|Sprintf|concat|join|Join|append|push|"
    r"push_str|WriteString|add|extend|list|tuple|set|sorted)\b)[a-z_]\w*\s*\(")


def _instrucao(linhas: list[str], k: int) -> str:
    """Line k plus its continuation lines (open parentheses, trailing/leading operators, adjacent literals)."""
    texto, j = linhas[k], k
    while j + 1 < len(linhas) and j - k < 10:
        atual, proxima = texto.rstrip(), linhas[j + 1].strip()
        continua = (_saldo(texto) > 0 or atual.endswith(("+", "(", ",", "\\", "||", "&&", ":=", "=", "%"))
                    or proxima.startswith(("+", ".", "||", "%", '"', "'", "`", 'f"', "f'")))
        if not continua or not proxima:
            break
        texto, j = texto + " " + proxima, j + 1
    return texto


def _com_interpolacoes(texto: str) -> str:
    return _TEXTOS.sub(lambda m: " " + " ".join(_INTERPOLACAO.findall(m.group("fc") or m.group("tc") or "")) + " ",
                       texto)


def _sql_composta(contexto: _Contexto, valor: str, i: int, profundidade: int = 1, sink: int | None = None) -> bool:
    """A query string built only from literals, placeholders and allowlisted identifiers. Fail closed: every
    occurrence of the builder before the sink must be a recognized assignment/write or a join/len read, and no
    loop enclosing the sink may write the builder anywhere in its body (the next iteration reaches the sink)."""
    ini, _, proprio = _escopo(contexto, i)
    if not proprio:
        return False
    sink = i if sink is None else sink
    v = re.escape(valor)
    uso = re.compile(r"(?<![\w.$])" + v + r"\b")
    escrita = re.compile(
        r"^\s*" + v + r"\s*(?:\+=(?P<r>.*)|\[[^\]\n]{0,80}\]\s*=(?![=>])(?P<x>.*)|\.(?:append|push|push_str|add|extend|"
        r"concat|write|WriteString|insert|update|setdefault|splice|unshift|set|put|insert_str|push_back|push_front|"
        r"appendleft)\((?P<a>.*))|^\s*" + v + r"\s*=\s*append\(\s*" + v + r"\s*,(?P<g>.*)")
    leitura = re.compile(_JUNCAO_SQL.pattern + r"|\blen\(\s*" + v + r"\s*\)|\bif\s+(?:not\s+)?" + v + r"\s*:")
    for k in range(sink + 1, _fim_dos_lacos(contexto, ini, sink) + 1):
        if _reatribui(contexto.codigo[k], valor) or escrita.search(_instrucao(contexto.linhas, k)):
            return False
    escritas = []
    for k in range(ini, i):
        codigo = _com_interpolacoes(contexto.codigo[k])
        if not uso.search(codigo):
            continue
        linha = _instrucao(contexto.linhas, k)
        m = _ATRIBUICAO.match(linha)
        if m and m.group("t") == valor:
            escritas.append((k, linha[m.end():]))
            continue
        e = escrita.search(linha)
        if e:
            escritas.append((k, e.group("r") or e.group("x") or e.group("a") or e.group("g") or ""))
            continue
        if uso.search(leitura.sub(" ", codigo)):
            return False
    if not escritas:
        return False
    for k, rhs in escritas:
        listas = [x for m in _JUNCAO_SQL.finditer(rhs) for x in m.groups() if x]
        for x in listas:
            if x != valor and not (profundidade and _sql_composta(contexto, x, k, profundidade - 1, sink)):
                return False
        nomes = _nomes_de_dados(_sem_escolhas_literais(_sem_numericos(contexto, _JUNCAO_SQL.sub(" ", rhs))))
        if nomes is None:
            return False
        for x in nomes:
            if x == valor:
                continue
            if not (_lista_permitida(contexto, x, k)
                    or (profundidade and _sql_composta(contexto, x, k, profundidade - 1, sink))):
                return False
    return True


_CONSTRUTORES = frozenset(
    "format join Join Sprintf sprintf concat push_str append WriteString to_string toString str new String "
    "StringBuilder StringBuffer StringJoiner Builder strings fmt vec Vec with_capacity ArrayList LinkedList List "
    "Arrays asList of".split())
_NEUTRAS = frozenset("new mut let const var final true false True False None null nil if else".split())  # M4b
_LIT_TEXTO = r"(?:\"[^\"\n]{0,200}\"|'[^'\n]{0,200}')"
_ESCOLHA_LITERAL = re.compile(
    r"\(?\s*(?<![\w.$])[A-Za-z_]\w*\s*\?\s*" + _LIT_TEXTO + r"\s*:\s*" + _LIT_TEXTO + r"\s*\)?"
    r"|" + _LIT_TEXTO + r"\s+if\s+(?:not\s+)?[A-Za-z_]\w*\s+else\s+" + _LIT_TEXTO)


def _sem_escolhas_literais(texto: str) -> str:
    """M4b: a bare name only selecting between two string literals (`c ? " DESC" : " ASC"`) carries no data."""
    return _ESCOLHA_LITERAL.sub(' "" ', texto)
_NOME_OU_CHAMADA = re.compile(
    r"(?<![\w$])(?P<p>[A-Za-z_$][\w$]*(?:\s*(?:\.|::)\s*[A-Za-z_$][\w$]*){0,10})"
    r"(?P<c>\s*(?:<[^<>()\n]{0,60}>)?\s*!?\s*[(\[])?")


_ARGS = r"\((?:[^()\n]|\((?:[^()\n]|\([^()\n]*\))*\))*\)"
_NUMERICO = re.compile(
    r"\bstrconv\.(?:Itoa|FormatInt|FormatUint)" + _ARGS + r"|\bstr\(\s*(?:int|len)" + _ARGS + r"\s*\)"
    r"|(?<![\w.$])len" + _ARGS + r"|\b(?:Integer|Long)\.toString" + _ARGS + r"|\bString\(\s*(?:Number|parseInt)" + _ARGS
    + r"\s*\)|\bString\.valueOf\(\s*(?:Integer\.parseInt|Long\.parseLong)" + _ARGS + r"\s*\)")


def _sem_numericos(contexto: _Contexto, texto: str) -> str:
    """K11: integer-to-string conversions (and same-file helpers whose every return is one) blanked: never SQL text.
    M9a: calls nested inside other calls are scanned too."""
    for m in reversed(list(re.finditer(r"(?<![\w$.])(?P<f>[A-Za-z_]\w*)(?=" + _ARGS + r")", texto))):
        tipo = _ajudante_numerico(contexto, m.group("f"))
        if not tipo:
            continue
        fim = m.end() + _fim_chamada(texto[m.end():])
        args = _argumentos(texto[m.end():fim])
        # M9b: a rune helper is numeric only when its argument is `len(..)` (an arbitrary int may be a quote)
        if tipo == "len" and not (len(args) == 1 and re.fullmatch(r"\s*len" + _ARGS + r"\s*", args[0])):
            continue
        texto = texto[:m.start()] + " 0 " + texto[fim:]
    return _NUMERICO.sub(" 0 ", texto)


def _ajudante_numerico(contexto: _Contexto, nome: str) -> str:
    """'sempre' for a same-file helper whose every return converts an int to its decimal text; 'len' for a Go
    `func h(n int) string { return string(rune('0' + n)) }` (one digit only for small non-negative n); else ''."""
    if contexto.indice is None or contexto.caminho not in contexto.indice.arquivos or nome in _CONSTRUTORES:
        return ""
    definicoes = [(a, b) for n, a, b in contexto.indice.funcoes(contexto.caminho) if n == nome]
    if len(definicoes) != 1:
        return ""
    ini, fim = definicoes[0]
    retornos = _retornos(contexto.linguagem, contexto.codigo[ini:fim + 1])
    if not retornos:
        return ""
    expressoes = [e.strip().rstrip(";").strip() for _, e, _ in retornos]
    if all(_NUMERICO.fullmatch(e) for e in expressoes):
        return "sempre"
    inteiro = re.match(r"\s*func\s+" + re.escape(nome) + r"\(\s*(?P<p>\w+)\s+u?int\d*\s*\)\s*string\b",
                       contexto.linhas[ini]) if contexto.linguagem == "go" else None
    if inteiro and any(_reatribui(l, inteiro.group("p")) for l in contexto.codigo[ini + 1:fim + 1]):
        return ""
    runa = re.compile(r"string\(\s*rune\(\s*'\d'\s*\+\s*" + re.escape(inteiro.group("p")) + r"\s*\)\s*\)") if inteiro else None
    if runa is not None and all(runa.fullmatch(_retorno_original(contexto, ini, j, e)) for (j, _, _), e in zip(retornos, expressoes)):
        return "len"
    return ""


def _retorno_original(contexto: _Contexto, ini: int, j: int, cego: str) -> str:
    """The returned expression at body line j with its literals restored (`codigo` blanks rune literals)."""
    m = re.search(r"\breturn\b(?P<e>[^;\n}]*)", contexto.linhas[ini + j])
    return m.group("e").strip().rstrip(";").strip() if m else cego


def _nomes_de_dados(texto: str) -> list[str] | None:
    """Data names of an expression (uppercase included), or None when it calls anything but a string builder."""
    nomes = []
    texto = re.sub(r"\[\]\s*(?:string|int|int64|any)\s*(?=\{)", " ", texto)  # Go slice literal type
    for m in _NOME_OU_CHAMADA.finditer(_com_interpolacoes(texto)):
        partes = re.split(r"\s*(?:\.|::)\s*", m.group("p"))
        chamada = m.group("c") and "[" not in m.group("c").replace("![", "(")
        if chamada:
            if partes[-1] not in _CONSTRUTORES or not all(x in _CONSTRUTORES for x in partes[:-1]):
                return None
            continue
        if partes[0] in _NEUTRAS and len(partes) == 1:
            continue
        nomes.append(".".join(partes))
    return nomes


def _protegido(contexto: _Contexto, valor: str, i: int) -> bool:
    memo = ("protegido", valor, i)
    if memo not in contexto._buscas:
        contexto._buscas[memo] = False

        def proprio(x: str, j: int) -> bool:
            if contexto.lente.id == "caminho" and contexto.linguagem == "go" and _de_enraizada(contexto, x, j):
                return True
            # an immutable literal-only collection of the file is itself constant data
            if re.fullmatch(_listas_visiveis(contexto, j), x):
                return True
            if contexto.lente.id != "segredos" and _constante_literal(contexto, x) \
                    and not _sombreado_ate(contexto, x, j):
                return True  # M2a (for the secrets lens a literal constant is the finding itself)
            return (_lista_permitida(contexto, x, j) or _de_ajudante(contexto, x, j)
                    or (contexto.lente.id == "injecao" and _sql_composta(contexto, x, j))
                    or _toda_definicao_verificada(contexto, x, j))

        resultado = proprio(valor, i)
        if not resultado:
            ini, _, escopo_proprio = _escopo(contexto, i)
            k = _ultima_atribuicao(contexto, valor, ini, i) if escopo_proprio else None
            m = _ATRIBUICAO.match(contexto.codigo[k]) if k is not None else None
            if m and m.group("t") == valor and _no_topo(contexto, k, i):
                # M5: the whole logical statement (continuation lines included); a name only selecting between two
                # literals carries no data; an origin may also be reverse-credited (K9)
                direita = _sem_escolhas_literais(_instrucao(contexto.linhas, k)[m.end():])
                origens = _nomes_de_dados(direita)
                origens = [x for x in origens or () if x != valor]
                resultado = bool(origens) and all(proprio(o, k) or _reverso(contexto, o, k) for o in origens)
        if not resultado:
            resultado = _reverso(contexto, valor, i)
        contexto._buscas[memo] = resultado
    return contexto._buscas[memo]


_CONST_LITERAL = {
    "rust": r"^\s*(?:pub(?:\([^)\n]*\))?\s+)?(?:const|static)\s+(?!mut\b)@n@\s*:\s*[&'\w\s]{1,30}=\s*@lit@\s*;\s*$",
    "go": r"^\s*(?:const\s+)?@n@(?:\s+\w+)?\s*=\s*@lit@\s*$",
    "java": r"^\s*(?:(?:private|public|protected|static|final)\s+){2,4}(?:String|int|long)\s+@n@\s*=\s*@lit@\s*;\s*$",
    "typescript": r"^\s*(?:export\s+)?const\s+@n@\s*(?::\s*\w+\s*)?=\s*@lit@\s*;?\s*$",
}
_LIT = r"(?:\"[^\"\\\n]*\"|'[^'\\\n]*'|\x60[^\x60$\\\n]*\x60|-?\d+)"


def _constante_literal(contexto: _Contexto, nome: str) -> bool:
    """M2a: a name bound exactly once in its file, at top level, to one string/number literal, by a binding the
    language makes immutable (Rust const / static without mut, Go const, Java static final String/int/long, TS
    const). Python has no such binding."""
    forma = _CONST_LITERAL.get(contexto.linguagem)
    if forma is None or not re.fullmatch(r"[A-Za-z_]\w*", nome):
        return False
    arquivo = _do_arquivo(contexto)
    chave = ("constante_literal", nome)
    if chave not in arquivo._buscas:
        arquivo._buscas[chave] = _constante_literal_em(arquivo, nome, forma)
    return arquivo._buscas[chave]


def _constante_literal_em(arquivo: _Contexto, nome: str, forma: str) -> bool:
    if arquivo.indice is not None:  # one prefiltered regex per line: 1/8 unit per line, like the other whole-file scans
        arquivo.indice.gastar(len(arquivo.codigo) // 8 + 1)
    contexto, codigo = arquivo, arquivo.codigo
    palavra = re.compile(r"(?<![\w$.])" + re.escape(nome) + r"(?![\w$])")
    ligacoes = [j for j in range(len(codigo)) if palavra.search(codigo[j]) and _reatribui(codigo[j], nome)]
    if len(ligacoes) != 1 or arquivo._chave("funcao", ligacoes[0])[0] == "funcao":
        return False
    j = ligacoes[0]
    if contexto.linguagem == "java" and not (re.search(r"\bstatic\b", codigo[j]) and re.search(r"\bfinal\b", codigo[j])):
        return False
    if contexto.linguagem == "go" and not (re.match(r"\s*const\b", codigo[j]) or _em_bloco_const(codigo, j)):
        return False
    return bool(re.match(forma.replace("@n@", re.escape(nome)).replace("@lit@", _LIT), arquivo.linhas[j]))


def _sombreado_ate(contexto: _Contexto, nome: str, j: int) -> bool:
    """M2a/M5 (L1, L2): `nome` occurs in a binding position anywhere in its file other than its own single
    top-level definition (conservative whole-file scan; `j` is unused): in any parameter list (types, defaults,
    destructuring and rest included), or as a local, loop target, catch / pattern binding, lambda or closure
    parameter, Go `var (` member or result, or a second declaration. A precise scope would keep leaking."""
    arquivo = _do_arquivo(contexto)
    chave = ("sombreado_arquivo", nome)
    if chave not in arquivo._buscas:
        if nome in _identificadores_de_parametros(arquivo):
            arquivo._buscas[chave] = True
        else:
            if arquivo.indice is not None:  # prefiltered by one word regex per line: 1/8 unit per line
                arquivo.indice.gastar(len(arquivo.codigo) // 8 + 1)
            palavra = re.compile(r"(?<![\w$.])" + re.escape(nome) + r"(?![\w$])")
            ligacoes = [k for k, linha in enumerate(arquivo.codigo)
                        if palavra.search(_sem_textos(linha)) and _linha_liga(arquivo, linha, nome, palavra)]
            arquivo._buscas[chave] = len(ligacoes) > 1
    return arquivo._buscas[chave]


_TIPOS_GO = r"(?:\[(?:[^\[\]\n]|\[[^\[\]\n]*\]){0,300}\])?"  # optional type-parameter list (generics)
_CABECALHO_GO = re.compile(r"\bfunc\s*$|\bfunc\s+\w+\s*" + _TIPOS_GO + r"\s*$|\bfunc\s*\([^()\n]*\)\s*\w+\s*"
                           + _TIPOS_GO + r"\s*$")
_NAO_CABECALHO = frozenset("if while for switch return elif and or not in with sizeof typeof await yield else case "
                           "assert print throw new do match when catch synchronized".split())


def _identificadores_de_parametros(arquivo: _Contexto) -> frozenset[str]:
    """Every identifier inside any parameter list of the file (headers joined until their parentheses balance;
    a list still open after 80 lines contributes everything it spans)."""
    chave = ("identificadores_de_parametros",)
    if chave in arquivo._buscas:
        return arquivo._buscas[chave]
    ling = arquivo.linguagem
    texto = "\n".join(_sem_textos(l) for l in arquivo.codigo)
    nomes, fechamentos_func = set(), set()
    if arquivo.indice is not None:  # deterministic budget: the scans below are linear in the file
        arquivo.indice.gastar(len(arquivo.codigo) // 8 + len(texto) // 64 + 1)
    fechamento, pilha = {}, []
    for k, ch in enumerate(texto):
        if ch == "(":
            pilha.append(k)
        elif ch == ")" and pilha:
            fechamento[pilha.pop()] = k
    fim_linha = [m.start() for m in re.finditer("\n", texto)] + [len(texto)]
    abertas = []  # merged spans of lists still open after 80 lines
    seguinte = re.compile(r"\s*(?:->\s*[^{\n]{1,150}?)?(?::\s*[^{;=\n]{0,200}?)?(?:\bthrows\b[^{;\n]{1,200}?)?"
                          r"\s*(?:\{|=>|->)")
    for m in re.finditer(r"\(", texto):
        p = m.start()
        antes = texto[max(0, p - 120):p]
        palavra = re.search(r"([A-Za-z_$][\w$]*)\s*$", antes)
        if ling == "python":
            cabecalho = re.search(r"\b(?:def|class)\s+\w+\s*$|\blambda\s*$", antes) is not None
        elif ling == "go":
            cabecalho = _CABECALHO_GO.search(antes) is not None \
                or (re.search(r"\)\s*$", antes) is not None and (p - len(antes) + re.search(r"\)\s*$", antes).start()) in fechamentos_func)
        elif ling == "rust":
            cabecalho = re.search(r"\bfn\s+\w+\s*(?:<[^<>\n]{0,200}>)?\s*$", antes) is not None
        else:
            cabecalho = None
        k = fechamento.get(p)
        linha_p = bisect_left(fim_linha, p)
        if k is not None and bisect_left(fim_linha, k) - linha_p >= 80:
            k = None
        if k is None:  # still open after 80 lines (or never closed): the span up to there counts whole
            k = fim_linha[min(linha_p + 80, len(fim_linha) - 1)]
            nivel = 1
        else:
            nivel = 0
        aberta = nivel != 0
        if cabecalho is None:  # TS / Java: a list followed by a body, an arrow or a return/throws clause
            cabecalho = (palavra is None or palavra.group(1) not in _NAO_CABECALHO) and (
                aberta or seguinte.match(texto, k + 1) is not None)
        if aberta:
            if abertas and p <= abertas[-1][1]:
                abertas[-1] = (abertas[-1][0], max(abertas[-1][1], k))
            else:
                abertas.append((p + 1, k))
        elif cabecalho:
            nomes.update(re.findall(r"[A-Za-z_$][\w$]*", texto[p + 1:k]))
            if ling == "go" and not aberta:
                fechamentos_func.add(k)
    for ini, fim in abertas:
        nomes.update(re.findall(r"[A-Za-z_$][\w$]*", texto[ini:fim]))
    arquivo._buscas[chave] = frozenset(nomes)
    return arquivo._buscas[chave]


def _linha_liga(arquivo: _Contexto, linha: str, nome: str, palavra: re.Pattern) -> bool:
    """Line binds `nome` (any form but parameter lists, which `_identificadores_de_parametros` covers)."""
    texto, n, ling = _sem_textos(linha), re.escape(nome), arquivo.linguagem
    laco = re.match(r"\s*(?:\}\s*)?(?:for|foreach)\b\s*\(?(?P<t>.*?)(?:\s(?:in|of)\s|:=|(?<![:<>=!]):(?!:)|$)", texto)
    if laco:
        if palavra.search(laco.group("t")):
            return True
    elif _reatribui(linha, nome):
        return True
    declaracao = (r"(?<![\w.$])(?!(?:in|of|is|not|and|or|return|else|case|yield|await|new|throw|typeof|instanceof|"
                  r"import|from|as|if|while|elif|assert|del|print|go|defer|chan)\s)[A-Za-z_][\w.]*"
                  r"(?:<[^<>\n]{0,80}>)?(?:\[\])*\s+" + n + r"\s*[,);=:]|\b(?:var|let|const|val)\s+(?:mut\s+)?" + n + r"\b")
    formas = [declaracao,
              r"\bcatch\s*\([^()\n]{0,200}?(?<![\w$.])" + n + r"(?![\w$])",
              r"\binstanceof\s+[\w.<>\[\]]+\s+" + n + r"\b",
              r"\bcase\s+[\w.<>\[\]]+\s+" + n + r"\b",
              r"(?<![\w$.])" + n + r"\s*(?:=>|->)",
              r"\([^()\n]{0,200}\)\s*(?::[^=;{\n]{0,60})?(?:=>|->)"]
    if ling == "rust":
        formas.append(r"\|[^|\n]{0,200}\|")
    if ling == "python":
        formas += [r"\blambda\b[^:\n]{0,200}?(?<![\w.])" + n + r"\b", r"\bfor\s+(?:(?!\bin\b)[^\n]){0,80}?(?<![\w.])" + n + r"\b"]
    if ling == "go":
        formas.append(r"^\s*" + n + r"(?:\s*,\s*\w+)*\s+[\w.*\[\]]+\s*$")
    for forma in formas:
        for m in re.finditer(forma, texto):
            if palavra.search(m.group(0)) or forma is declaracao:
                return True
    return False


def _listas_visiveis(contexto: _Contexto, i: int) -> str:
    """`indice.listas` without the collections whose name is rebound between the top level and line i (L2)."""
    listas = contexto.indice.listas(contexto.caminho) if contexto.indice is not None else "(?!)"
    prefixo = r"(?:(?:self|this|cls)\.)?(?:"
    if listas == "(?!)" or not listas.startswith(prefixo):
        return listas
    nomes = [n for n in listas[len(prefixo):-1].split("|") if not _sombreado_ate(contexto, n, i)]
    return prefixo + "|".join(nomes) + ")" if nomes else "(?!)"


def _em_bloco_const(codigo: list[str], j: int) -> bool:
    """Go: line j sits inside a `const ( … )` block."""
    for x in range(j - 1, -1, -1):
        linha = codigo[x].strip()
        if re.fullmatch(r"const\s*\(", linha):
            return True
        if linha == ")" or re.match(r"(?:var|func|type|import)\b", linha):
            return False
    return False


_SERIALIZA_TS = re.compile(r"(?:JSON\.stringify|\bres\.(?:status\(\s*\d+\s*\)\.)?(?:json|send))\(\s*")
_CHAVE_SECRETA = re.compile(r"(?i)pass(?:wd|word)?|pwd|senha|secret|segredo|api_?key|apikey|credential|credencial|token|"
                            r"private_?key|hash|salt|cvv|cvc|ssn|cpf|card_?number|cartao")


def _so_projecoes(contexto: _Contexto, i: int) -> bool:
    """M8a (K14b): line i is a secret-named field of a TS interface/type (the compound sink), and every whole-value
    serialization in the file (`JSON.stringify(x)`, `res.json(x)`, `res.send(x)`, `{...x}` inside them) serializes
    a name bound once in its function from a projection helper. Inline literals without spread are left to the
    ordinary sinks."""
    if not re.match(r"\s*(?:readonly\s+)?[\w$]+\??\s*:", contexto.codigo[i]) or not _em_tipo_ts(contexto.codigo, i):
        return False
    achou = False
    for j, linha in enumerate(contexto.codigo):
        for m in _SERIALIZA_TS.finditer(linha):
            achou = True
            resto = linha[m.end():]
            if resto.startswith("{"):
                corpo = resto[:_fim_agrupamento(_cego(resto))]
                nomes = re.findall(r"\.\.\.\s*([A-Za-z_$][\w$]*)", corpo)
                if "..." in corpo and len(nomes) != corpo.count("..."):
                    return False
            else:
                n = re.match(r"([A-Za-z_$][\w$]*)\s*[),]", resto)
                if not n:
                    return False
                nomes = [n.group(1)]
            if not all(_de_projecao(contexto, nome, j) for nome in nomes):
                return False
    return achou


def _em_tipo_ts(codigo: list[str], i: int) -> bool:
    """Line i is a member of a TS `interface X {` / `type X = {` declaration."""
    nivel = 0
    for k in range(i - 1, max(-1, i - 200), -1):
        sem = _sem_textos(codigo[k])
        nivel += sem.count("}") - sem.count("{")
        if nivel < 0:
            return re.match(r"\s*(?:export\s+)?(?:declare\s+)?(?:interface\s+[\w$]+[^{]*|type\s+[\w$]+\s*(?:<[^>]*>)?\s*=\s*)\{",
                            codigo[k]) is not None
    return False


def _de_projecao(contexto: _Contexto, nome: str, j: int) -> bool:
    """`nome` is bound exactly once in its function, before line j, by `const nome = [await] f(..)` where f is a
    same-file non-exported function of an ES module whose every return is an object literal with no spread and no
    secret-named key or value."""
    ini, fim, proprio = _escopo(contexto, j)
    if not proprio or contexto.indice is None:
        return False
    codigo = contexto.codigo
    ligacoes = [k for k in range(ini, fim + 1) if _reatribui(codigo[k], nome)]
    if len(ligacoes) != 1 or ligacoes[0] >= j:
        return False
    m = re.match(r"\s*const\s+" + re.escape(nome) + r"\s*(?::[^=\n]{1,60})?=\s*(?:await\s+)?(?P<f>[A-Za-z_$][\w$]*)\(",
                 codigo[ligacoes[0]])
    if not m:
        return False
    f = m.group("f")
    defs = [(a, b) for n, a, b in contexto.indice.funcoes(contexto.caminho) if n == f]
    if len(defs) != 1 or not _privada(contexto, f, defs[0][0]):
        return False
    a, b = defs[0]
    texto = "\n".join(contexto.linhas[a:b + 1])
    cego = _cego(texto)
    abre = cego.find("(", cego.find(f))
    if abre < 0:
        return False
    corpo = texto[abre + _fim_chamada(cego[abre:]):]
    retornos = list(re.finditer(r"\breturn\b", _cego(corpo)))
    objetos = list(re.finditer(r"\breturn\s*\{(?P<o>[^{}]*)\}\s*;?", corpo))
    if not retornos or len(objetos) != len(retornos):
        return False
    for o in objetos:
        conteudo = o.group("o")
        if "..." in conteudo or _CHAVE_SECRETA.search(conteudo):
            return False
        chaves = [x.split(":")[0].strip() for x in conteudo.split(",") if x.strip()]
        if any(not re.fullmatch(r"[\w$]+", c) for c in chaves):
            return False
    return True


def _consulta_constante(contexto: _Contexto, expressao: str, j: int) -> bool:
    """M5: `M.get(k)` / `M.getOrDefault(k, "lit")` / `M[k]` on an immutable literal map is constant data whatever k
    is (a nested call included)."""
    if contexto.indice is None:
        return False
    listas = _listas_visiveis(contexto, j)
    m = re.fullmatch(r"(?P<m>" + listas + r")\s*(?:\.(?P<f>get|getOrDefault)\(|\[)", expressao[:expressao.find("(") + 1]
                     if "(" in expressao else "") if listas != "(?!)" else None
    if not m:
        return False
    abre = m.end() - 1
    fim = abre + _fim_chamada(_cego(expressao)[abre:])
    if expressao[fim:].strip():
        return False
    args = _argumentos(_cego(expressao)[abre:fim])
    if m.group("f") == "get":
        return len(args) == 1
    if len(args) != 2:
        return False
    padrao = expressao[abre + 1 + len(args[0]) + 1:fim - 1].strip()
    return re.fullmatch(r"\"[^\"\n]*\"|'[^'\n]*'|\d+", padrao) is not None


def _privada(contexto: _Contexto, nome: str, ini: int) -> bool:
    """The function defined at line ini can only be reached through direct calls in its own file: a Java `private`
    method in a file without reflection, or a non-exported top-level function of a TS/JS ES module without
    CommonJS exports or eval. Never decorated/annotated. Go (package-visible), Python (`_name` is a convention,
    importable and reachable by dynamic dispatch) and Rust (child modules, `include!`, `#[path]`, macros) get no
    credit: unanalysed files may call them (no closed world)."""
    ling, codigo = contexto.linguagem, contexto.codigo
    cabeca = _sem_textos(codigo[ini])
    anterior = next((codigo[j].strip() for j in range(ini - 1, -1, -1) if codigo[j].strip()), "")
    if anterior.startswith(("@", "#[")) and not anterior.startswith("#[inline"):
        return False
    texto = "\n".join(codigo)
    if ling == "java":
        reflexao = re.compile(r"\b(?:getDeclaredMethods?|setAccessible|invoke|getMethods?|MethodHandles)\b")
        indice = contexto.indice
        if not re.search(r"\bprivate\b", cabeca) or reflexao.search(texto):
            return False
        if indice is None:
            return True
        if ("reflexao_java",) not in indice._resumos:  # reflection anywhere in the analysed Java files
            indice.gastar(sum(len(linhas) for l, linhas in indice.arquivos.values() if l == "java") // 8)
            indice._resumos[("reflexao_java",)] = any(
                reflexao.search("\n".join(indice.codigo(c))) for c, (l, _) in indice.arquivos.items() if l == "java")
        return not indice._resumos[("reflexao_java",)]
    if ling == "typescript":
        n = re.escape(nome)
        return (bool(re.match(r"(?:async\s+)?function\s*\*?\s*" + n + r"\b", codigo[ini]))
                and any(re.match(r"(?:import|export)\b", linha) for linha in codigo)
                and not re.search(r"\bmodule\.exports\b|(?<![\w$.])exports\s*(?:\.|\[)|\beval\s*\(|\bnew\s+Function\b"
                                  r"|\bFunction\s*\(", texto)
                and not re.search(r"\bexport\s*(?:default\s+" + n + r"\b|\{[^}]*\b" + n + r"\b)", texto))
    return False


def _reverso(contexto: _Contexto, valor: str, i: int) -> bool:
    """`valor` is a never-reassigned parameter of a private function referenced only by direct calls in its own
    file, and every call site passes a literal or a value protected at that call site."""
    ini, fim, proprio = _escopo(contexto, i)
    if not proprio or contexto.indice is None or contexto.caminho not in contexto.indice.arquivos:
        return False
    if _ultima_atribuicao(contexto, valor, ini, i) is not None:
        return False
    nomes = [n for n, a, _ in contexto.indice.funcoes(contexto.caminho) if a == ini]
    if len(nomes) != 1:
        return False
    nome = nomes[0]
    if sum(1 for n, _, _ in contexto.indice.funcoes(contexto.caminho) if n == nome) != 1:
        return False
    params = _parametros(contexto.linguagem, contexto.codigo, ini, nome)
    if valor not in params or not _privada(contexto, nome, ini):
        return False
    posicao = params.index(valor)
    ref = re.compile(r"(?<![\w$])" + re.escape(nome) + r"(?![\w$])")
    if contexto.indice.citado_fora(nome, contexto.caminho):
        return False
    chamadas = []
    for j, linha in enumerate(contexto.codigo):
        cega = _cego(linha)
        for m in ref.finditer(cega):
            if j == ini:
                continue
            antes = cega[:m.start()]
            if not cega[m.end():].lstrip().startswith("(") or re.search(r"(?:::|\bfunction|\bdef|\bfn|\bfunc)\s*$", antes):
                return False
            if antes.rstrip().endswith(".") and not re.search(r"\b(?:this|self)\s*\.\s*$", antes):
                return False
            if ini <= j <= fim:
                return False  # recursion
            chamadas.append((j, m.start()))
    if not chamadas:
        return False
    for j, inicio in chamadas:
        cega = _cego(contexto.codigo[j])[inicio:]
        abre = cega.find("(")
        posicoes, k = [], abre + 1
        for parte in _argumentos(cega[abre:abre + _fim_chamada(cega[abre:])]):
            posicoes.append((k, k + len(parte)))
            k += len(parte) + 1
        if posicao >= len(posicoes):
            return False
        a, b = posicoes[posicao]
        argumento = contexto.codigo[j][inicio + a:inicio + b].strip()
        if re.fullmatch(r"\"[^\"\n]*\"|'[^'\n]*'|\d+", argumento):
            continue
        if _consulta_constante(contexto, argumento, j):
            continue
        if not re.fullmatch(r"[A-Za-z_]\w*", argumento) or not _protegido(contexto, argumento, j):
            return False
    return True


_CHAMADA_LOCAL = re.compile(r"(?<![\w$.])((?:self|this)\.)?([a-z_]\w*)\s*\(")


def _aguardada(texto: str, inicio: int, fim: int) -> bool:
    return bool(re.search(r"\bawait\s*$", texto[:inicio]) or re.match(r"\s*\.await\b", texto[fim:]))


def _sem_ajudantes(contexto: _Contexto, texto: str, linha: int) -> tuple[str, bool]:
    """Remove calls to local helpers whose every returned value is checked for the lens."""
    removeu, k = False, 0
    while k < len(texto):
        m = _CHAMADA_LOCAL.search(texto, k)
        if not m:
            break
        if contexto.indice.resumo(contexto.lente, contexto.linguagem, m.group(2), contexto.caminho,
                                  m.group(1), linha,
                                  _aguardada(texto, m.start(), m.start() + _fim_chamada(texto[m.start():]))).retorna:
            fim = m.start() + _fim_chamada(texto[m.start():])
            texto, removeu = texto[:m.start()] + " " + texto[fim:], True
            k = m.start() + 1
        else:
            k = m.end()
    return texto, removeu


# Bounded nesting of parentheses (4 levels) without `;`: alternatives are disjoint, so no catastrophic backtracking.
_ANINHADO = r"[^;()]*"
for _ in range(3):
    _ANINHADO = r"(?:[^;()]|\(" + _ANINHADO + r"\))*"
_CONSTRUCAO = {
    ("caminho", "java"): re.compile(r"(?:new\s+File\(|Paths\.get\(|Path\.of\(|[\w.]+\.resolve\()[^;()]*\)"
                                    r"(?:\.toAbsolutePath\(\))?(?:\.normalize\(\))?\s*;\s*"),
    ("caminho", "typescript"): re.compile(r"(?:await\s+)?path\.(?:resolve|join|normalize)\([^;()]*\)\s*;?\s*"),
    ("desserializacao", "java"): re.compile(r"new\s+ObjectInputStream\(" + _ANINHADO + r"\)\s*;\s*"),
    ("caminho", "python"): re.compile(r"(?:(?:os\.path\.)?(?:realpath|abspath|normpath)\((?:[^()]|\((?:[^()]|\([^()]*\))*\))*\)"
                                      r"|\((?:[^()]|\([^()]*\))*\)\.resolve\(\))\s*"),
    ("caminho", "go"): re.compile(r"filepath\.(?:Join|Clean|Abs)\((?:[^()]|\((?:[^()]|\([^()]*\))*\))*\)\s*"),
    ("caminho", "rust"): re.compile(
        r"(?:(?:[\w.&]+|(?:Path|PathBuf)::(?:new|from)\(\s*&?[\w.]+\s*\))\.join\([^()]*\)\.canonicalize\(\)"
        r"|fs::canonicalize\(\s*(?:[\w.&]+|(?:Path|PathBuf)::(?:new|from)\(\s*&?[\w.]+\s*\))\.join\([^()]*\)\s*\))"
        r"\s*(?:\.ok\(\)|\.map_err\([^;]*\))?\s*\?\s*;\s*"),
}


def _verificado_em_seguida(contexto: _Contexto, i: int) -> bool:
    """`T = <pure construction>` whose very next statement is the lens guard on T: T is checked before any use, so
    the construction itself is not reachable with unchecked data."""
    if _CONSTRUCAO.get((contexto.lente.id, contexto.linguagem)) is None:
        return False
    codigo = contexto.codigo
    for _ in range(20):  # the sink may sit on a continuation line of the declaration
        if i == 0 or (contexto.logicas[i - 1][1] < i and not codigo[i - 1].rstrip().endswith("=")):
            break
        i -= 1
    return _construcao_verificada(contexto, i) is not None


_ANINHADA_OIS = re.compile(r"\bnew\s+ObjectInputStream\(")
_TRY_RECURSO = re.compile(r"\s*try\s*\(\s*(?:final\s+)?[\w.<>\[\]]{1,80}\s+(?P<t>\w+)\s*=\s*")


def _construcao_verificada(contexto: _Contexto, i: int) -> str | None:
    """K6: line i starts `T = <pure construction>` (or a single-resource try-with-resources header) and the very
    next statement, in the same block at any depth (the first body statement for `try (..) {`), is the lens guard on
    T. Returns T."""
    construcao = _CONSTRUCAO.get((contexto.lente.id, contexto.linguagem))
    codigo = contexto.codigo
    if construcao is None:
        return None
    declaracao = "\n".join(contexto.linhas[i:min(len(codigo), max(contexto.logicas[i][1], i + 5)) + 1])
    declaracao = declaracao[:declaracao.find(";") if ";" in declaracao else len(declaracao)]
    if contexto.lente.id == "desserializacao" and (len(_ANINHADA_OIS.findall(declaracao)) > 1 or re.search(
            r"\.(?:readObject|readUnshared)\(", declaracao)):
        return None  # an unfiltered deserialization nested in the constructor argument
    recurso = _TRY_RECURSO.match(codigo[i])
    if recurso:
        fim = next((x for x in range(i, min(i + 6, len(codigo))) if _sem_textos(codigo[x]).rstrip().endswith("{")), None)
        if fim is None:
            return None
        texto = _sem_comentario_final("\n".join(codigo[i:fim + 1]))[recurso.end():].rstrip()
        if not texto.endswith("{") or not construcao.fullmatch(re.sub(r"\)\s*\{$", "", texto).strip() + ";"):
            return None
        t = recurso.group("t")
        j = next((x for x in range(fim + 1, min(fim + 40, len(codigo))) if codigo[x].strip()), None)
        if j is None or _recuo(codigo[j]) <= _recuo(codigo[i]) or not _guarda_da_lente(contexto, t, j, i):
            return None
        return t
    m = _ATRIBUICAO.match(codigo[i])
    if not m or re.match(r"\s*(?:try|for|using|if|while)\b", codigo[i]):
        return None
    fim = contexto.logicas[i][1]
    for _ in range(20):  # a declaration left open (`T x =`) continues on the next logical line
        if fim + 1 >= len(codigo) or not codigo[fim].rstrip().endswith("=") or codigo[fim].rstrip().endswith(
                ("==", "!=", "<=", ">=")):
            break
        fim = contexto.logicas[fim + 1][1]
    texto = "\n".join(contexto.linhas[i:fim + 1])
    if not construcao.fullmatch(_sem_comentario_final(texto[m.end():]).strip()):
        return None
    t = m.group("t")
    for _ in range(2):  # the guard, or `r = relative(B, t)` and then the guard on r
        j = next((x for x in range(fim + 1, min(fim + 40, len(codigo))) if codigo[x].strip()), None)
        if j is None or _recuo(codigo[j]) != _recuo(codigo[i]) or codigo[j].lstrip().startswith("}"):
            return None
        # consecutive statements at the same indentation of the same function: the same block, at any depth
        if _escopo(contexto, j)[:2] != _escopo(contexto, i)[:2]:
            return None
        if _guarda_da_lente(contexto, t, j, i):
            return t
        ligacao = _RELATIVO.get(contexto.linguagem, (None, None))[1]
        if ligacao is None or not re.match(ligacao.replace("@r@", r"[\w$]+").replace("@v@", re.escape(t)),
                                           contexto.logicas[j][0]):
            return None
        fim = contexto.logicas[j][1]
    return None


def _toda_definicao_verificada(contexto: _Contexto, valor: str, i: int) -> bool:
    """K6: every write of `valor` in its function is a construction immediately followed by the lens guard, and
    `valor` is not used (nor a parameter) before its first definition: every value it can hold was checked."""
    if _CONSTRUCAO.get((contexto.lente.id, contexto.linguagem)) is None:
        return False
    ini, fim, proprio = _escopo(contexto, i)
    if not proprio:
        return False
    codigo = contexto.codigo
    definicoes = [k for k in range(ini + 1, fim + 1) if _reatribui(codigo[k], valor)]
    if not definicoes or min(definicoes) >= i:
        return False
    ref = re.compile(r"(?<![\w.$])" + re.escape(valor) + r"(?![\w$])")
    if any(ref.search(_sem_textos(codigo[k])) for k in range(ini, min(definicoes))):
        return False
    return all(_construcao_verificada(contexto, k) == valor for k in definicoes)


def _sem_comentario_final(texto: str) -> str:
    return re.sub(r"\s*//[^\n]*$", "", texto)


def _por_ajudante(sinks, contexto: _Contexto, i: int) -> bool:
    """Sink data checked through a local helper, a dominating early-exit guard, an allowlist or composed SQL."""
    if contexto.indice is None or contexto.lente is None:
        return False
    if _verificado_em_seguida(contexto, i):
        return True
    if contexto.lente.id == "injecao" and contexto.linguagem == "typescript":
        if _argv_validado(contexto, i):
            return True
        apelido = _CHAMADA_EXEC.match(contexto.codigo[i])
        if apelido and _apelido_nao_shell(contexto.codigo, apelido.group("f")):
            return _chamada_argv_ok(contexto, i)  # an exec alias call: only a validated argv clears it
    if contexto.lente.id == "segredos" and contexto.linguagem == "rust" and _debug_redigido(contexto, i):
        return True
    if contexto.lente.id == "segredos" and contexto.linguagem == "typescript" and _so_projecoes(contexto, i):
        return True
    if contexto.lente.id == "segredos":
        sem_mascaras = _sem_mascaras(contexto, contexto.logicas[i][0])
        if sem_mascaras is not None and not any(p.search(sem_mascaras) for p in sinks):
            return True
    logica = _reduzir_papeis(contexto, _declaracao(contexto, i))
    numerico = contexto.lente.id == "injecao" and _sem_numericos(contexto, logica) != logica
    if numerico:
        logica = _sem_numericos(contexto, logica)
    if contexto.lente.id == "caminho" and contexto.linguagem == "go":
        enraizada = _enraizadas(contexto, logica)
        destino = _ATRIBUICAO.match(enraizada)
        if enraizada != logica and not _identificadores(enraizada[destino.end():] if destino else enraizada, None):
            return True
    texto, removeu = _sem_ajudantes(contexto, logica, i)
    alvo, args = _candidatos(texto, None)
    if removeu and not args:
        return True
    conjuntos = [args]
    if contexto.lente.id in ("injecao", "desserializacao"):
        chamada = _CHAMADA_SQL.search(texto) if contexto.lente.id == "injecao" else None
        if chamada is None:
            achados = [m for m in (p.search(texto) for p in sinks) if m]
            chamada = min(achados, key=lambda m: m.start()) if achados else None
        if chamada is not None:
            primeiro = _primeiro_argumento(texto[chamada.start():])
            if contexto.lente.id == "injecao" and _juncao_constante(contexto, _argumento_inteiro(texto[chamada.start():]), i):
                return True
            dados = _identificadores(primeiro, None, True)
            if numerico and not dados and contexto.lente.id == "injecao" and primeiro.strip():
                return True  # the query text is literals and integer conversions only
            conjuntos.append(dados)
    for conjunto in conjuntos:
        if conjunto and all(_protegido(contexto, v, i) for v in conjunto):
            return True
    return bool(alvo and _protegido(contexto, alvo, i))


_LITERAL_SIMPLES = re.compile(r'"(?:[^"\\\n]|\\.)*"|\'(?:[^\'\\\n]|\\.)*\'')


def _argumento_inteiro(texto: str) -> str:
    """First argument of the first call, with separators inside string literals ignored."""
    cego = _LITERAL_SIMPLES.sub(lambda m: m.group(0)[0] + "x" * (len(m.group(0)) - 2) + m.group(0)[0], texto)
    inicio = cego.find("(") + 1
    return texto[inicio:inicio + len(_primeiro_argumento(cego))] if inicio else ""


_ENRAIZADA = re.compile(
    r"\bfilepath\.Join\(\s*(?P<b>[A-Za-z_]\w*)\s*,\s*(?:filepath|path)\.Clean\(\s*(?:\"/\"|string\(\s*(?:filepath\.Separator|"
    r"os\.PathSeparator)\s*\))\s*\+\s*[A-Za-z_][\w.]*\s*\)\s*\)")


def _enraizadas(contexto: _Contexto, texto: str) -> str:
    """Go: `filepath.Join(B, filepath.Clean("/" + x))` with a constant base B cannot leave B: replaced by a literal."""
    return _ENRAIZADA.sub(lambda m: '"/"' if _base_constante(contexto, m.group("b")) else m.group(0), texto)


def _de_enraizada(contexto: _Contexto, valor: str, i: int) -> bool:
    """`valor` was last assigned (dominating line i) exactly a rooted clean join of a constant base."""
    ini, _, proprio = _escopo(contexto, i)
    k = _ultima_atribuicao(contexto, valor, ini, i) if proprio else None
    if k is None or not _no_topo(contexto, k, i):
        return False
    logica = contexto.logicas[k][0]
    m = _ATRIBUICAO.match(logica)
    return bool(m) and m.group("t") == valor and re.fullmatch(r"\s*" + _ENRAIZADA.pattern + r"\s*;?\s*",
                                                                logica[m.end():]) is not None \
        and _enraizadas(contexto, logica[m.end():]).strip() == '"/"'


# Argument roles of well-known APIs: only these positions carry the sink's data (path, URL, query text); bodies,
# bind parameters and options do not. Any other call keeps every argument (fail closed).
_PAPEIS = {
    "java": ((r"\bFiles\.copy\(", "copia"),
             (r"\bFiles\.(?:write|writeString|newOutputStream|newInputStream|newBufferedReader|newBufferedWriter|"
              r"readAllBytes|readAllLines|readString|lines|delete|deleteIfExists|createFile|createDirectories|"
              r"createDirectory)\(", (0,))),
    "go": ((r"\b(?:http|\w*(?i:client))\.(?:Get|Head|Post|PostForm)\(", (0,)),
           (r"\.(?:Query|QueryRow|Exec|Prepare)\(", (0,)),
           (r"\.(?:Query|QueryRow|Exec|Prepare)Context\(", "contexto")),
    "python": ((r"\b[\w.]+\.request\(", "url1"),
               (r"\brequests\.(?:get|post|put|patch|delete|head|options)\(", "url"),
               (r"\.(?:execute|executemany)\(", (0,))),
    "typescript": ((r"(?<![\w$.])fetch\(", (0,)),
                   (r"\bfs\.(?:promises\.)?(?:writeFile|writeFileSync|appendFile|appendFileSync|createWriteStream)\(", (0,)),
                   (r"\.(?:query|execute)\(", (0,))),
    "rust": ((r"\.(?:execute|query|query_row|query_map)\(", (0,)),
             (r"\bfs::(?:write|File::create)\(", (0,))),
}
_SEM_DADO = re.compile(r"\s*\.\s*(?:map_err|unwrap_or_else|or_else|catch|pipe)\(")
# M2b: process-builder I/O redirections carry handles, never command text (injection lens only)
_SEM_DADO_INJ = re.compile(r"\s*\.\s*(?:map_err|unwrap_or_else|or_else|catch|pipe|stdout|stderr|stdin)\(")


def _cego(texto: str) -> str:
    return _LITERAL_SIMPLES.sub(lambda m: m.group(0)[0] + "x" * (len(m.group(0)) - 2) + m.group(0)[0], texto)


def _reduzir_papeis(contexto: _Contexto, texto: str) -> str:
    """Keep only the dangerous-role arguments of the first well-known API call, and drop error-mapper closures and
    calls chained on a result (`.map_err(|e| ..)`, `.catch(e => ..)`, `.pipe(res)`)."""
    cego = _cego(texto)
    sem_dado = _SEM_DADO_INJ if contexto.lente is not None and contexto.lente.id == "injecao" else _SEM_DADO
    for m in reversed(list(sem_dado.finditer(cego))):
        fim = m.end() - 1 + _fim_chamada(cego[m.end() - 1:])
        texto, cego = texto[:m.start()] + texto[fim:], cego[:m.start()] + cego[fim:]
    for padrao, papel in _PAPEIS.get(contexto.linguagem, ()):
        m = re.search(padrao, cego)
        if not m:
            continue
        abre = m.end() - 1
        fim = abre + _fim_chamada(cego[abre:])
        posicoes, k = [], abre + 1
        for parte in _argumentos(cego[abre:fim]):
            posicoes.append((k, k + len(parte)))
            k += len(parte) + 1
        args = [texto[a:b] for a, b in posicoes]
        if papel == "copia":
            primeiro = args[0].strip() if args else ""
            conteudo = re.fullmatch(r"[A-Za-z_]\w*", primeiro) and any(
                re.search(r"\b(?:\w*InputStream|byte\s*\[\s*\]|\w*Reader)\s+" + re.escape(primeiro) + r"\b", linha)
                for linha in contexto.codigo)
            manter = (1,) if conteudo else (0, 1)
        elif papel == "contexto":
            ctx = args[0].strip() if args else ""
            manter = (1,) if re.fullmatch(r"ctx|\w+\.Context\(\)|context\.\w+\(\)", ctx) else (0, 1)
        elif papel == "url1":
            nomeados = [j for j, a in enumerate(args) if re.match(r"\s*url\s*=", a)]
            posicional = len(args) > 1 and not re.match(r"\s*\w+\s*=(?!=)", _cego(args[1]))
            manter = tuple(nomeados) or ((1,) if posicional else ())
        elif papel == "url":
            manter = tuple(j for j, a in enumerate(args) if (j == 0 and "=" not in _cego(a).split("(")[0])
                           or re.match(r"\s*url\s*=", a))
        else:
            manter = papel
        if not args or not manter or max(manter) >= len(args) or any(
                a.lstrip().startswith("*") or a.rstrip().endswith("...") for j, a in enumerate(args) if j in manter):
            return texto
        return texto[:abre + 1] + ", ".join(args[j] for j in manter) + texto[fim - 1:]
    return texto


def _juncao_constante(contexto: _Contexto, argumento: str, i: int) -> bool:
    """The query text is only literals joined with `.join(X)` where X is an immutable literal-only collection of
    the file or a composed list proven at the sink (literals/allowlisted parts only)."""
    listas = _listas_visiveis(contexto, i)
    juncoes = list(_JUNCAO_SQL.finditer(argumento))
    if not juncoes or not all(re.fullmatch(listas, x) or _protegido(contexto, x, i)
                              for x in (next(g for g in m.groups() if g) for m in juncoes)):
        return False
    resto = _JUNCAO_SQL.sub(" ", argumento)
    return _nomes_de_dados(resto) == [] and not re.search(r"[\w$]\s*[(\[]", _sem_textos(resto))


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


def _funcoes(linguagem: str, linhas: list[str], minimo: int = 3) -> list[tuple[str, int, int]]:
    """Return (name, first index, last index) for local function definitions."""
    achadas = []
    for i, linha in enumerate(linhas):
        for padrao in _DEFINICOES[linguagem]:
            m = padrao.match(linha)
            if m and m.group(2) not in _RESERVADAS and len(m.group(2)) >= minimo:
                fim = (_fim_python(linhas, i, len(m.group(1))) if linguagem == "python"
                       else _fim_chaves(linhas, i))
                achadas.append((m.group(2), i, fim))
                break
    return achadas


def _wrappers(arquivos, sinais: dict[str, list[Sinal]], indice=None) -> None:
    """Record calls to local functions that contain a sink (depth 1-2), per language, as 'wrapper'."""
    funcoes = {}
    for c, (l, linhas) in arquivos.items():
        funcoes[c] = _funcoes(l, linhas)
        if indice is not None:  # definition scan plus the brace walk of every definition
            indice.gastar(len(linhas) + sum(fim - ini + 1 for _, ini, fim in funcoes[c]) // 32)
    for ident, lista in sinais.items():
        marcadas = {(s.caminho, s.linha) for s in lista if s.papel == "sink"}
        vistos: set[str] = set()
        for _ in range(PROFUNDIDADE_WRAPPER):
            linhas_marcadas = {c: sorted(n for c2, n in marcadas if c2 == c) for c in funcoes}
            nomes = {(arquivos[c][0], nome) for c, defs in funcoes.items() for nome, ini, fim in defs
                     if nome not in vistos and _alguma_entre(linhas_marcadas[c], ini + 1, fim + 1)}
            if not nomes:
                break
            vistos |= {nome for _, nome in nomes}
            novos = _chamadas(arquivos, funcoes, nomes)
            lista.extend(s for s in novos if s not in lista)
            marcadas = {(s.caminho, s.linha) for s in novos}


def _alguma_entre(ordenadas: list[int], a: int, b: int) -> bool:
    k = bisect_left(ordenadas, a)
    return k < len(ordenadas) and ordenadas[k] <= b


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


# Global scan budget. The deterministic one counts work units (lines scanned per lens, lines blanked/indexed, a fixed
# cost per neutralization attempt) and is sized so ~200 files x 2000 lines complete normally; the wall-clock cap is
# a high safety net only. When either runs out, selection FAILS OPEN (all lenses selected, `Selecao.esgotado`).
MAX_RECUO = 1024


def _cortar(linha: str) -> str:
    """Bound a line; deep indentation is capped (not the code after it) so a sink is never cut away. Lines with a
    capped indentation get no guard credit (see _sem_blocos)."""
    recuo = len(linha) - len(linha.lstrip())
    if recuo > MAX_RECUO:
        linha = linha[:MAX_RECUO] + linha[recuo:]
    return linha[:MAX_LINHA]


ORCAMENTO_TRABALHO = 1_000_000
CUSTO_NEUTRALIZAR = 20
ORCAMENTO_SEGUNDOS = 120.0
_LOG_LENTES = logging.getLogger(__name__)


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
        arquivos[caminho] = (linguagem, [_cortar(linha) for linha in textos_por_caminho[caminho].splitlines()])
    esgotado = False
    indice = _Indice(arquivos, time.monotonic() + ORCAMENTO_SEGUNDOS, ORCAMENTO_TRABALHO)
    for caminho, (linguagem, linhas) in arquivos.items():
        logicas = [_logica(linhas, i) for i in range(len(linhas))]
        for item in todas:
            try:
                indice.gastar(0)
                sinais.setdefault(item.id, []).extend(_achados(item, linguagem, caminho, linhas, logicas, indice))
            except _Esgotado:
                esgotado = True
                break
        if esgotado:
            break
    try:
        if esgotado or indice.esgotado():
            raise _Esgotado
        _wrappers(arquivos, sinais, indice)
    except _Esgotado:
        esgotado = True
    escolhidas = tuple(l for l in todas
                       if (esgotado and arquivos) or any(s.papel == "sink" for s in sinais.get(l.id, ())))
    return Selecao(escolhidas, {l.id: tuple(sinais.get(l.id, ())) for l in escolhidas}, tuple(omitidas),
                   indice=bool(arquivos) and not escolhidas, esgotado=esgotado and bool(arquivos))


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
