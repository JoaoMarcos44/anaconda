"""Lentes por família de falha: seleção local por sinais e foco limitado para o prompt.

A seleção é pura: recebe textos já filtrados por policy.includes/read_inventory e
não lê disco nem rede. As lentes orientam a revisão estática; o que só se confirma
em execução vira hipótese em texto para um humano, nunca comando.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from functools import lru_cache
import itertools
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
_CAMINHO = re.compile(  # C7-2: an ALL-UPPERCASE name is data too (credited only when proven a literal constant)
    r"(?<![\w.$])(?<!::)((?:[a-z_][A-Za-z0-9_]*|[A-Z][A-Z0-9_]*(?![a-z]))(?:\s*\.\s*[A-Za-z_]\w*)*)\b")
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


_MAX_LINGUAGEM = 64


def _conjuncoes(padrao: re.Pattern) -> tuple[frozenset[tuple[str, bool]], ...] | None:
    """C7-1: requirements of a pattern in conjunctive form: every match contains, for each returned set, at least
    one of its literals (non-space strings with their case-insensitivity). Runs of literals, small character
    classes and finite alternations are expanded into literal sets; alternations of open branches give one set
    made of each branch's best set. None when the pattern cannot be parsed; () when nothing is required."""
    if _sre is None:
        return None
    try:
        arvore = _sre.parse(padrao.pattern, padrao.flags)
    except Exception:  # noqa: BLE001 - any parser change disables the prefilter
        return None

    def produto(a, b):
        if a is None or b is None or len(a) * len(b) > _MAX_LINGUAGEM:
            return None
        return {x + y for x in a for y in b}

    def finita(itens):
        conjunto = {""}
        for op, av in itens:
            conjunto = produto(conjunto, elemento(op, av))
            if conjunto is None:
                return None
        return conjunto

    def elemento(op, av):
        if op is _sre.LITERAL:
            return None if chr(av).isspace() else {chr(av)}
        if op is _sre.IN:
            chars = set()
            for o, v in av:
                if o is _sre.LITERAL:
                    chars.add(chr(v))
                elif o is _sre.RANGE and v[1] - v[0] < 4:
                    chars.update(chr(c) for c in range(v[0], v[1] + 1))
                else:
                    return None
            return None if not chars or len(chars) > 4 or any(c.isspace() for c in chars) else chars
        if op is _sre.SUBPATTERN:  # a scoped flag change is handled by `conj` (it knows the case-insensitivity)
            return None if (av[1] | av[2]) & re.IGNORECASE else finita(av[3])
        if op in (_sre.MAX_REPEAT, _sre.MIN_REPEAT) and av[1] <= 2:  # `x?`, `x{1,2}`: finite too
            base, uniao, atual = finita(av[2]), set(), {""}
            if base is None:
                return None
            for k in range(av[1] + 1):
                if k >= av[0]:
                    uniao |= atual
                atual = produto(atual, base)
                if atual is None or len(uniao) > _MAX_LINGUAGEM:
                    return None
            return uniao
        if op is _sre.BRANCH:
            uniao = set()
            for ramo in av[1]:
                f = finita(ramo)
                if f is None or len(uniao | f) > _MAX_LINGUAGEM:
                    return None
                uniao |= f
            return uniao
        return None

    def qualidade(conjunto):
        return (min(len(x) for x, _ in conjunto), -len(conjunto))

    def melhor(conjs):
        return max(conjs, key=qualidade) if conjs else None

    def conj(itens, ci):
        saida, corrida, corrida_ci = [], {""}, ci

        def fecha():
            if corrida and all(corrida):
                saida.append(frozenset((x, corrida_ci) for x in corrida))
        for op, av in itens:
            local_ci = ci
            if op is _sre.SUBPATTERN:
                local_ci = (ci or bool(av[1] & re.IGNORECASE)) and not av[2] & re.IGNORECASE
            f = produto(corrida, elemento(op, av))
            if f is not None:
                corrida, corrida_ci = f, corrida_ci or local_ci
                continue
            fecha()
            corrida, corrida_ci = {""}, ci
            if op is _sre.SUBPATTERN:
                saida += conj(av[3], local_ci)
            elif op in (_sre.MAX_REPEAT, _sre.MIN_REPEAT) and av[0] >= 1:
                saida += conj(av[2], ci)
            elif op is _sre.ASSERT and av[0] == 1:  # a positive lookahead matches inside the same text
                saida += conj(av[1], ci)
            elif op is _sre.BRANCH:
                ramos = [melhor(conj(ramo, ci)) for ramo in av[1]]
                if all(r is not None for r in ramos):
                    saida.append(frozenset().union(*ramos))
        fecha()
        return saida

    return tuple(conj(arvore, bool(arvore.state.flags & re.IGNORECASE)))


def _trie(palavras) -> str:
    """B-1: a presence-only regex for a literal set factored by common prefixes (a literal that is a prefix of
    another already suffices). A flat alternation tries every literal at every position: on identifier-heavy text
    it cost up to ~26 ms per 76 KB search; the factored form tries one branch per character."""
    raiz: dict = {}
    for p in palavras:
        no = raiz
        for c in p:
            no = no.setdefault(c, {})
        no[""] = {}

    def emitir(no: dict) -> str:
        if "" in no:
            return ""
        ramos = [re.escape(c) + emitir(filho) for c, filho in sorted(no.items())]
        return ramos[0] if len(ramos) == 1 else "(?:" + "|".join(ramos) + ")"
    return emitir(raiz)


class _Requisito:
    """A requirement set compiled for a fast presence test: case-sensitive literals searched in the text, case-
    insensitive ASCII literals searched lowercased in the lowercased text when the text is ASCII (exactly what
    IGNORECASE matches there), otherwise one IGNORECASE alternation."""

    def __init__(self, conjunto):
        sensiveis = sorted(x for x, ci in conjunto if not ci)
        insensiveis = sorted(x for x, ci in conjunto if ci)
        self.sensivel = re.compile(_trie(sensiveis)) if sensiveis else None
        self.ascii = all(x.isascii() for x in insensiveis)
        self.baixo = re.compile(_trie({x.lower() for x in insensiveis})) if insensiveis else None
        self.insensivel = re.compile("(?i:" + "|".join(map(re.escape, insensiveis)) + ")") if insensiveis else None

    def presente(self, texto: str, baixo: str | None) -> bool:
        if self.sensivel is not None and self.sensivel.search(texto):
            return True
        if self.insensivel is None:
            return False
        if baixo is not None and self.ascii:
            return self.baixo.search(baixo) is not None
        return self.insensivel.search(texto) is not None


@lru_cache(maxsize=4096)
def _requisito(conjunto: frozenset) -> _Requisito:
    return _Requisito(conjunto)


@lru_cache(maxsize=1024)
def _prefiltro(padroes: tuple) -> tuple[_Requisito, tuple[tuple[_Requisito, ...], ...]] | None:
    """C7-1: (every pattern's most selective requirement set joined, each pattern's requirement sets most
    selective first); None when some pattern has no requirement at all."""
    melhores, por_padrao = set(), []
    for p in padroes:
        conjs = _conjuncoes(p)
        if not conjs:
            return None
        ordenados = sorted(conjs, key=lambda c: (min(len(x) for x, _ in c), -len(c)), reverse=True)
        melhores |= ordenados[0]
        por_padrao.append(tuple(_requisito(c) for c in ordenados))
    return _requisito(frozenset(melhores)), tuple(por_padrao)


def _vivos(padroes: tuple, texto: str, indice=None) -> list[tuple[_Requisito, ...]] | None:
    """C7-1: requirement sets of the patterns whose every requirement occurs in `texto` (only those can match
    there); None when some pattern has no requirement (anything may match)."""
    filtro = _prefiltro(padroes) if padroes else None
    if filtro is None:
        return None if padroes else []
    baixo = texto.lower() if texto.isascii() else None
    rapido, por_padrao = filtro
    if not rapido.presente(texto, baixo):
        return []
    vistos: dict[int, bool] = {}  # one search per distinct requirement set

    def presente(r):
        if id(r) not in vistos:
            vistos[id(r)] = r.presente(texto, baixo)
        return vistos[id(r)]
    vivos = [conjuncoes for conjuncoes in por_padrao if all(presente(r) for r in conjuncoes)]
    return vivos


def _pode_casar(padroes: tuple, texto: str, indice=None) -> bool:
    """C7-1: False only when no pattern can match anywhere in `texto` (strict over-approximation)."""
    vivos = _vivos(padroes, texto, indice)
    return vivos is None or bool(vivos)


def _pode_casar_em_alvos(padroes: tuple, texto: str, alvos, indice=None) -> bool:
    """C7-1: like `_pode_casar` over `texto`, then (when every live pattern needs two or more literals) all of one
    pattern's requirements must occur in a single target string (a line, a joined statement or a normal form):
    the per-line scan only ever searches such targets, and `texto` contains them all."""
    if not _pode_casar(padroes, texto, indice):
        return False
    vivos = _vivos(padroes, texto)
    if vivos is None or any(len(c) < 2 for c in vivos):
        return True
    for n, alvo in enumerate(alvos):
        if indice is not None and n % 64 == 0:  # B-1: the per-target search is charged for its real work
            indice.gastar(64 * len(vivos))  # one unit per conjunction searched, like one unit per scanned line
        baixo = alvo.lower() if alvo.isascii() else None
        if any(all(r.presente(alvo, baixo) for r in c) for c in vivos):
            return True
    return False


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
    texto, fim = logica
    texto = texto.lstrip()
    if any(p.search(linha) for p in uniao):
        # P1b: a call left open at the line end is judged on its whole statement (`prepareStatement(` then the
        # literal on the next line): the joined text starts with the line, so only end-of-line effects differ
        return fim <= i or any(p.search(texto) for p in uniao)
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


def _sem_sinal_possivel(lente_: Lente, linguagem: str, linhas: list[str], logicas, normais: dict[int, str], grupos,
                        indice) -> bool:
    """C7-1: no line of the file can yield any signal of this lens: no required literal of any sink or source
    pattern occurs in the file text nor in its normalized statements, and (injection) no exec alias of the project,
    dynamic exec lookup or interpreter Popen can occur either. Strict over-approximation of the per-line scan."""
    padroes, texto = tuple(p for _, ps in grupos for p in ps), "\n".join(linhas)
    alvos = itertools.chain((l.lstrip() for l in linhas), (t for i, (t, fim) in enumerate(logicas) if fim > i),
                            normais.values())
    if _pode_casar_em_alvos(padroes, texto + "\n" + "\n".join(normais.values()), alvos, indice):
        return False
    if any(gatilho.search(texto) for gatilho, _ in _R7B_CLASSES.get((lente_.id, linguagem), ())):
        return False  # cycle 7b code-defined sinks: the same whole-file triggers `_recall_7b_sinks` runs them on
    if lente_.id != "injecao":
        return True
    extras = (_EXEC_DINAMICO,) + ((_POPEN_INTERPRETADOR, _POPEN_COM) if linguagem == "python" else ())
    if _pode_casar(extras, texto):
        return False
    if linguagem in _APELIDOS:
        nomes = indice.apelidos(linguagem) if indice is not None else frozenset(
            m.group("a") for m in map(_APELIDOS[linguagem].search, texto.splitlines()) if m)
        if any(nome in texto for nome in nomes):
            return False
    return True


def _achados(lente_: Lente, linguagem: str, caminho: str, linhas: list[str], logicas, indice=None) -> list[Sinal]:
    """Line signals; a sink neutralized by a recognized control is reported as 'guard'."""
    texto = "\n".join(linhas)
    sinks = _padroes_sink(lente_, linguagem, texto)
    grupos = (("sink", sinks), ("source", dict(lente_.fontes).get(linguagem, ())))
    inicios, total = [], 0
    for linha in linhas:
        inicios.append(total)
        total += len(linha) + 1
    normais = indice.normais(caminho, logicas) if indice is not None else _normais(logicas)
    if _sem_sinal_possivel(lente_, linguagem, linhas, logicas, normais, grupos, indice):
        if indice is not None:  # C7-1: literal searches over the file, charged like a whole-file scan
            indice.gastar(len(linhas) // 8 + 1)
        return _seg_sinais(lente_, linguagem, caminho, linhas, indice)  # C8: segredos structural sinks
    candidatas = [_candidatas(padroes, texto, inicios, logicas) for _, padroes in grupos]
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
    if lente_.id == "segredos":  # C8: structural sinks (S1, S2, S4 inbound, S5) are hard
        achados, duros = _seg_mesclar(achados, duros, _seg_sinais(lente_, linguagem, caminho, linhas, indice))
    if lente_.id in _R7B_LENTES and indice is not None:  # cycle 7b recall sinks defined in code (see that block)
        achados, duros = _com_recall_7b(lente_, linguagem, caminho, linhas, logicas, achados, duros, indice)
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
            if _neutralizado_instrucao(neutros, sinks, contexto, s.linha - 1) or _alvo_de_localizacao(contexto, s.linha - 1):
                s = Sinal(s.caminho, s.linha, "guard")
            else:
                aberto = True
        saida.append(s)
    return saida


def _fim_da_instrucao(linhas: list[str], k: int) -> int:
    """Last line of the statement starting at line k (same joining rules as `_instrucao`)."""
    texto, j = linhas[k], k
    while j + 1 < len(linhas) and j - k < 10:
        atual, proxima = texto.rstrip(), linhas[j + 1].strip()
        continua = (_saldo(texto) > 0 or atual.endswith(("+", "(", ",", "\\", "||", "&&", ":=", "=", "%"))
                    or proxima.startswith(("+", ".", "||", "%", '"', "'", "`", 'f"', "f'")))
        if not continua or not proxima:
            break
        texto, j = texto + " " + proxima, j + 1
    return j


_RELIGA_COMPUTADO = re.compile(r"\bsetattr\(\s*[\w.]+\s*,\s*(?![\"'])|\bglobals\(\)\s*(?:\[|\.\s*update\b)"
                               r"|\bvars\([\w.]*\)\s*\.\s*update\b|__dict__\s*\.\s*update\b|__dict__\s*\[")


def _religacao_computada(arquivo: _Contexto) -> bool:
    """B-2: a module's names may be rebound by computed name (`setattr(mod, k, v)`, `globals()[k] = v`,
    `globals()/vars(mod)/mod.__dict__ .update(..)`) in the defining module itself or in any analysed Python file
    that mentions the module (its file stem as a word). One cached, charged scan of all Python files."""
    ind = arquivo.indice
    if ind is None:
        return True
    if ("religa_computado",) not in ind._resumos:
        python = [c for c, (l, _) in sorted(ind.arquivos.items()) if l == "python"]
        ind.gastar(sum(len(ind.arquivos[c][1]) for c in python) // 8 + 1)
        ind._resumos[("religa_computado",)] = tuple(c for c in python if any(map(_RELIGA_COMPUTADO.search, ind.codigo(c))))
    suspeitos = ind._resumos[("religa_computado",)]
    if not suspeitos:
        return False
    tronco = posixpath.splitext(posixpath.basename(arquivo.caminho))[0]
    if tronco == "__init__":
        tronco = posixpath.basename(posixpath.dirname(arquivo.caminho)) or tronco
    citam = ind.com_palavra(tronco)
    return any(c == arquivo.caminho or c in citam for c in suspeitos)


@lru_cache(maxsize=1)
def _expr_local() -> str:  # FA1: a value built only from the source file's location, literals, path helpers, env
    return (r"(?:(?:[(),/+\[\]]|\d|\"[^\"\\\n]*\"|'[^'\\\n]*'|__file__\b|__dirname\b|import\.meta\.url\b"
    r"|(?:os\.path\.(?:dirname|abspath|join|realpath|normpath)|path\.(?:join|resolve|dirname|normalize)"
    r"|(?:pathlib\.)?Path|fileURLToPath|str)\("
    r"|\.(?:resolve|absolute)\(\)|\.parents?\b|(?:\.\.\.)|[A-Z][A-Z0-9_]{0,60}\b|" + _LEITURA_CONFIG.pattern
    + r")[ \t]{0,4}){1,80}")  # (whitespace only after a token: no overlap with the form's `\s*`)


def _constante_de_local(contexto: _Contexto, nome: str, profundidade: int = 0) -> bool:
    """Shared 'trusted base' predicate (location constants); keep name and signature stable.
    FA1: `nome` is a module constant (Python: never rebound in the analysed set, as `_CONST_LITERAL`) bound to
    an expression of `__file__`/`__dirname`/`import.meta.url`, path helpers, literals, env/config reads and other
    such constants (up to 3 levels)."""
    if nome in ("__dirname", "__file__"):
        return True
    if profundidade > 3 or not re.fullmatch(r"[A-Za-z_]\w*", nome):
        return False
    definicao = _definicao_literal(contexto, nome, _expr_local())
    if definicao is None:
        return False
    arquivo, proprio = definicao
    palavra = re.compile(r"(?<![\w$.])" + re.escape(proprio) + r"(?![\w$])")
    linha = next((_literal_multilinha(arquivo, j) for j, l in enumerate(arquivo.codigo)
                  if palavra.search(l) and _reatribui(l, proprio)), "")
    rhs = _TEXTOS.sub('""', linha[linha.find("=") + 1:])
    outros = [n for n in re.findall(r"(?<![\w.])[A-Z][A-Z0-9_]{0,60}\b", rhs) if n != proprio]
    return all(_constante_de_local(arquivo, n, profundidade + 1) or _constante_literal(arquivo, n) for n in outros)


_BASE_DE_JUNCAO = re.compile(r"(?:\bjoin|\bJoin|\bresolve|Paths\.get|Path\.of|new\s+File)\(\s*([A-Za-z_][\w.]*)\s*,")


def _fa1_chamada_local(contexto: _Contexto, texto: str, ini: int, nome: str) -> bool:
    """Integration round 5 (skeptic Fix 2): a bare call in FA1's joined tail that is still location/config data:
    Path/fileURLToPath/str, a whole env/config read (`_LEITURA_CONFIG`), a call `_expr_local()` accepts, or a
    bare `getenv(..)` imported `from os` (read as `os.getenv(..)`)."""
    if nome in ("Path", "fileURLToPath", "str"):
        return True
    fim = ini + _fim_chamada(texto[ini:])
    chamada = texto[ini:fim]
    if _LEITURA_CONFIG.fullmatch(chamada) or re.fullmatch(_expr_local(), chamada):
        return True
    if nome == "getenv" and re.search(r"(?m)^\s*from\s+os\s+import\s+[^\n]*\bgetenv\b", "\n".join(contexto.codigo)):
        return _LEITURA_CONFIG.fullmatch("os." + chamada) is not None
    return False


def _alvo_de_localizacao(contexto: _Contexto, i: int) -> bool:
    """FA1 (caminho): every name the sink statement can read is a location-derived (or literal / env-config)
    module constant: the join bases and the remaining data names and call receivers. A data name in the joined
    tail, or any unresolved call, keeps the sink."""
    if contexto.lente is None or contexto.lente.id != "caminho":
        return False
    texto = contexto.logicas[i][0]
    if _instrucao_truncada(contexto.linhas, i):
        return False
    bases = _BASE_DE_JUNCAO.findall(texto)
    juncao = _BASE_DE_JUNCAO.search(texto)
    if juncao and any(not _fa1_chamada_local(contexto, texto, juncao.end() + m.start(), m.group(1))
                      for m in re.finditer(r"(?<![\w.$])([A-Za-z_]\w*)\s*\(", texto[juncao.end():])):
        return False  # integration (main T-py-ajudante-aninhado-dado): an unresolved bare call in the joined tail
    nomes = set(_identificadores(texto, None, True)) | set(bases)
    nomes -= {"Path", "fileURLToPath", "str", "f"} if contexto.linguagem == "python" and re.search(r"\bas\s+f\b", texto) \
        else {"Path", "fileURLToPath", "str"}
    if not bases or not nomes:
        return False
    return all(_constante_de_local(contexto, x) and not _sombreado_ate(contexto, x, i) for x in nomes)


def _atributo_de_classe_literal(contexto: _Contexto, x: str) -> bool:
    """FA2 (Python): `self.NAME`/`cls.NAME` where NAME is bound in a class body to one str/int literal, no class
    of the analysed set binds it to anything else, and no analysed Python file assigns `<obj>.NAME` or calls
    `setattr(` / rebinds by computed name."""
    m = re.fullmatch(r"(?:self|cls)\.([A-Za-z_]\w*)", x)
    if m is None or contexto.linguagem != "python" or contexto.indice is None:
        return False
    nome, ind = m.group(1), contexto.indice
    chave = ("atributo_classe", nome)
    if chave not in ind._resumos:
        corpo = re.compile(r"^(\s+)" + re.escape(nome) + r"\s*(?::[^=\n]{1,40})?=(?!=)(.*)$")
        literal = re.compile(r"\s*(?:[rbuRBU]{0,2}\"[^\"\\\n]*\"|[rbuRBU]{0,2}'[^'\\\n]*'|-?\d+)\s*(?:#.*)?$")
        externo = re.compile(r"\." + re.escape(nome) + r"\s*(?:[-+*/%&|^]|//|\*\*|<<|>>)?=(?!=)|\bsetattr\s*\(")
        ok, visto = True, False
        python = [c for c, (l, _) in sorted(ind.arquivos.items()) if l == "python"]
        for c in sorted(ind.com_palavra(nome)):
            if ind.arquivos[c][0] != "python":
                continue
            codigo = ind.codigo(c)
            ind.gastar(len(codigo) // 8 + 1)
            for k, l in enumerate(codigo):
                b = corpo.match(l)
                if b:
                    classe = next((codigo[h] for h in range(k - 1, -1, -1) if codigo[h].strip()
                                   and len(codigo[h]) - len(codigo[h].lstrip()) < len(b.group(1))), "")
                    if not re.match(r"\s*class\b", classe):
                        continue  # a local/function binding: not a class attribute (shadowing is judged elsewhere)
                    if literal.fullmatch(b.group(2)):
                        visto = True
                    else:
                        ok = False
                elif externo.search(l):
                    ok = False
        ind._resumos[chave] = ok and visto and not any(
            any(map(_RELIGA_COMPUTADO.search, ind.codigo(c))) for c in python)
    return ind._resumos[chave]


def _atributo_de_instancia_literal(contexto: _Contexto, x: str) -> bool:
    """L1 (extends FA2, Python): `self.NAME` where every `.NAME` assignment in the analysed Python files is
    `self.NAME = <str/int literal>` directly in a `def __init__`, with no class-body binding, no `setattr(` and no
    computed rebinding anywhere."""
    m = re.fullmatch(r"self\.([A-Za-z_]\w*)", x)
    if m is None or contexto.linguagem != "python" or contexto.indice is None:
        return False
    nome, ind = m.group(1), contexto.indice
    chave = ("atributo_instancia", nome)
    if chave not in ind._resumos:
        n = re.escape(nome)
        atrib = re.compile(r"\." + n + r"\s*(?::[^=\n]{1,40})?(?:[-+*/%&|^]|//|\*\*|<<|>>)?=(?!=)")
        proprio = re.compile(r"^(\s+)self\." + n + r"\s*(?::[^=\n]{1,40})?=(?!=)\s*(?:[rbuRBU]{0,2}\"[^\"\\\n]*\""
                             r"|[rbuRBU]{0,2}'[^'\\\n]*'|-?\d+)\s*(?:#.*)?$")
        corpo = re.compile(r"^\s+" + n + r"\s*(?::[^=\n]{1,40})?=(?!=)")
        ok, visto = True, False
        python = [c for c, (l, _) in sorted(ind.arquivos.items()) if l == "python"]
        for c in sorted(ind.com_palavra(nome)):
            if ind.arquivos[c][0] != "python":
                continue
            codigo = ind.codigo(c)
            ind.gastar(len(codigo) // 8 + 1)
            for k, l in enumerate(codigo):
                if corpo.match(l):
                    classe = next((codigo[h] for h in range(k - 1, -1, -1) if codigo[h].strip()
                                   and _recuo(codigo[h]) < _recuo(l)), "")
                    if re.match(r"\s*class\b", classe):
                        ok = False  # a class attribute too: FA2 judges that form
                if not atrib.search(l):
                    continue
                b = proprio.match(l)
                funcao = next((codigo[h] for h in range(k - 1, -1, -1) if codigo[h].strip()
                               and _recuo(codigo[h]) < _recuo(l)), "") if b else ""
                if b and re.match(r"\s*(?:async\s+)?def\s+__init__\s*\(", funcao):
                    visto = True
                else:
                    ok = False
        ind._resumos[chave] = ok and visto and not any(
            re.search(r"\bsetattr\s*\(", l) or _RELIGA_COMPUTADO.search(l) for c in python for l in ind.codigo(c))
    return ind._resumos[chave]


_LIT_STR = r"(?:\"[^\"\\\n]{0,200}\"|'[^'\\\n]{0,200}')"
_LIT_FAIXA = r"(?:[rbuf]?" + _LIT_STR + r"|-?\d{1,15})"


def _faixa_literal(contexto: _Contexto, x: str, j: int) -> bool:
    """C1: the last binding of `x` before line j (top level of its function) yields one of finitely many literals:
    a two-literal choice (`c ? "A" : "B"`, `"A" if c else "B"`, Rust `if c { "A" } else { "B" }`), a call of a
    literal-only function, or a lookup in a never-mutated literal-only map (Python/Java `.get` with no default or a
    literal default: a miss is None/null; Python `M[k]` raises; TS needs `Object.hasOwn`/`.has` with the null
    result excluded, since prototype keys reach non-literal values)."""
    if not re.fullmatch(r"[A-Za-z_$][\w$]*", x):
        return False
    ini, _, proprio = _escopo(contexto, j)
    if not proprio:
        return False
    k = _ultima_atribuicao(contexto, x, ini, j)
    if k is None or not _no_topo(contexto, k, j):
        return False
    linha = _instrucao(contexto.codigo, k)
    m = re.match(r"\s*(?:(?:let|const|var|final|String|string|auto)\s+)?(?:mut\s+)?" + re.escape(x)
                 + r"(?:\s*,\s*(?P<ok>\w+))?\s*(?::\s*[\w&'<>\[\] ]{1,40})?\s*:?=(?!=)\s*(?P<r>.*?)\s*;?\s*$", linha)
    if not m:
        return False
    rhs, L = m.group("r"), _LIT_FAIXA
    if m.group("ok"):  # Go `v, ok := M[k]` then `if !ok { exit }`
        g = re.fullmatch(r"(?P<m>[A-Za-z_]\w*)\[[^\]\n]{1,80}\]", rhs)
        return bool(g and contexto.linguagem == "go" and m.group("ok") != "_"
                    and _mapa_literal(contexto, g.group("m")) and _sentinela_excluida(contexto, m.group("ok"), k, j))
    if (re.fullmatch(r"[^?:\n]{1,200}\?\s*" + L + r"\s*:\s*" + L, rhs)
            or re.fullmatch(L + r"\s+if\s+[^\n]{1,200}?\s+else\s+" + L, rhs)
            or re.fullmatch(r"if\s+[^{}\n]{1,200}\{\s*" + L + r"\s*\}\s*else\s*\{\s*" + L + r"\s*\}", rhs)):
        return True
    if _sem_funcoes_literais(contexto, rhs).strip() in ('""', ""):
        return bool(rhs.strip())
    g = (re.fullmatch(r"(?P<m>[A-Za-z_]\w*)\.get\(\s*[^,()\n]{1,80}?\s*(?:,\s*(?P<d>" + L + r"))?\s*\)", rhs)
         or re.fullmatch(r"(?P<m>[A-Za-z_]\w*)\.getOrDefault\(\s*[^,()\n]{1,80}?\s*,\s*(?P<d>" + L + r")\s*\)", rhs))
    if g and contexto.linguagem in ("python", "java") and _mapa_literal(contexto, g.group("m")):
        return True  # L1: a miss yields None/null, itself a fixed token (no prototype keys in dict/Map)
    g = re.fullmatch(r"(?P<m>[A-Za-z_]\w*)\[[^\]\n]{1,80}\]", rhs)
    if g and contexto.linguagem == "python" and _mapa_literal(contexto, g.group("m")):
        return True  # a miss raises KeyError
    g = re.fullmatch(r"(?:Object\.hasOwn\(\s*(?P<m>[A-Za-z_$][\w$]*)\s*,[^()\n]{1,80}\)\s*\?\s*(?P=m)\[[^\]\n]{1,120}\]"
                     r"|(?P<n>[A-Za-z_$][\w$]*)\.has\([^()\n]{1,80}\)\s*\?\s*(?P=n)\.get\([^()\n]{1,80}\))"
                     r"\s*:\s*(?:null|undefined)", rhs)
    if g and contexto.linguagem == "typescript" and _mapa_literal(contexto, g.group("m") or g.group("n")):
        return _sentinela_excluida(contexto, x, k, j)
    return False


_FALHA_RETORNO = re.compile(r"\s*(?:\"\"\s*,\s*(?:false|err\w*|errors\.New\([^()\n]*\)|fmt\.Errorf\([^\n]*\))|None|null|undefined"
                            r"|nil|Err\([^\n]*\))\s*;?\s*")
_NOMES_DE_COMPOSICAO = frozenset("fmt Sprintf true false nil format String str f".split())


def _ajudante_validado(contexto: _Contexto, x: str, j: int) -> bool:
    """C4/C5 (injection): `x` is bound, at the top level before line j, from a call of the single analysed helper
    `h(..)` (Go `x, ok := h(..)` with `!ok` excluded; Python/TS `x = h(..)` with the None/null result excluded;
    Rust `let x = h(..)?`), where h, before any success return, rejects each parameter it returns unless that
    parameter passes a recognized anchored format / character-set check (exit with the failure value), and every
    success return is composed only of checked parameters, parameters passed a literal at this call, and literals."""
    if contexto.indice is None or not re.fullmatch(r"[A-Za-z_$][\w$]*", x):
        return False
    ini, _, proprio = _escopo(contexto, j)
    k = _ultima_atribuicao(contexto, x, ini, j) if proprio else None
    if k is None or not _no_topo(contexto, k, j):
        return False
    m = re.match(r"\s*(?:(?:let|const|var)\s+)?" + re.escape(x) + r"(?:\s*,\s*(?P<ok>\w+))?\s*(?::\s*[\w<>&' ]{1,40})?\s*:?=\s*"
                 r"(?P<f>[a-z_]\w*)\((?P<a>.*)\)\s*(?P<q>\?)?\s*;?\s*$", contexto.codigo[k])
    if not m:
        return False
    if m.group("ok"):
        if m.group("ok") == "_" or not _sentinela_excluida(contexto, m.group("ok"), k, j):
            return False
    elif not (m.group("q") and contexto.linguagem == "rust") and not _sentinela_excluida(contexto, x, k, j):
        return False
    defs = [d for d in contexto.indice.defs(contexto.linguagem, m.group("f"))]
    if len(defs) != 1:
        return False
    c, _dini, params, corpo = defs[0]
    if c != contexto.caminho and contexto.linguagem != "go" and not re.search(
            r"^\s*(?:from|import|use)\b[^\n]*\b" + re.escape(m.group("f")) + r"\b", "\n".join(_do_arquivo(contexto).codigo), re.M):
        return False
    if c != contexto.caminho and contexto.linguagem == "go" and posixpath.dirname(c) != posixpath.dirname(contexto.caminho):
        return False
    args = _argumentos("(" + m.group("a") + ")")
    if len(args) != len(params):
        return False
    literais = {p for p, a in zip(params, args) if re.fullmatch(r"\s*" + _LIT_FAIXA + r"\s*", a)}
    ajudante = _Contexto(contexto.linguagem, corpo, [(l, q) for q, l in enumerate(corpo)], "\n".join(corpo), contexto.lente,
                         contexto.indice, codigo=corpo, caminho=c)
    retornos = _retornos(contexto.linguagem, corpo)
    if not retornos:
        return False
    primeiro_retorno = min(r for r, _, _ in retornos)
    validados = set()
    for q in range(1, len(corpo)):
        if any(_reatribui(corpo[t], p) for p in params for t in range(1, q)):
            break
        for p in params:
            if _guarda_em_linha(ajudante, p, q):
                validados.add(p)
    if not validados:
        return False
    for p in validados:
        if any(_reatribui(corpo[t], p) for t in range(1, len(corpo))):
            return False
    sucesso = 0
    for r, e, _ in retornos:
        expr = re.sub(r"^\s*return\b", "", e).strip()
        if _FALHA_RETORNO.fullmatch(expr):
            continue
        if r < primeiro_retorno or not any(_guarda_em_linha(ajudante, p, q) for p in validados for q in range(1, r)):
            return False
        expr = re.sub(r",\s*(?:true|nil|Ok\(\s*\))\s*$", "", expr)
        nomes = re.findall(r"(?<![\w$.])[A-Za-z_$][\w$]*", _com_interpolacoes(expr))
        if any(n not in validados and n not in literais and n not in _NOMES_DE_COMPOSICAO for n in nomes):
            return False
        sucesso += 1
    return sucesso > 0


_PERFIL_SHELL = frozenset("_./:@+=,-")
_PERFIL_SQL = frozenset("_.")


def _conjunto_permitido(contexto: _Contexto, expr: str, p: str) -> frozenset | None:
    """C5: the non-alphanumeric characters a charset predicate over `p` allows (alphanumerics always pass), or
    None when `expr` is not such a predicate. Denylists (`contains`, `any`) are never predicates."""
    v = re.escape(p)
    m = re.fullmatch(r"\s*&?" + v + r"\s*\.\s*(?:chars|bytes)\(\)\s*\.\s*all\(\s*\|(?P<c>\w+)\|\s*(?P<d>.+)\)\s*", expr) or \
        re.fullmatch(r"\s*" + v + r"\.chars\(\)\.allMatch\(\s*(?P<c>\w+)\s*->\s*(?P<d>.+)\)\s*", expr)
    if m:
        extras = set()
        for parte in re.split(r"\|\|", m.group("d")):
            parte, c = parte.strip(), re.escape(m.group("c"))
            if re.fullmatch(r"(?:" + c + r"\.is_(?:ascii_)?(?:alphanumeric|digit|alphabetic|lowercase|uppercase)\(\)"
                            r"|Character\.is(?:LetterOrDigit|Letter|Digit)\(\s*" + c + r"\s*\))", parte):
                continue
            q = re.fullmatch(r"\*?" + c + r"\s*==\s*b?'(?P<x>[^'\\]|\\'|\\\\)'", parte)
            if not q:
                return None
            extras.add(q.group("x")[-1])
        return frozenset(extras)
    m = re.fullmatch(r"\s*all\(\s*(?P<c>\w+)\s+in\s+(?P<a>" + _LIT_STR + r"|[A-Z_][A-Z0-9_]*)\s+for\s+(?P=c)\s+in\s+" + v
                     + r"\s*\)\s*", expr) or re.fullmatch(r"\s*strings\.Trim\(\s*" + v + r"\s*,\s*(?P<a>\"[^\"\\\n]*\")\s*\)\s*==\s*\"\"\s*", expr)
    if m:
        a = m.group("a")
        texto = a[1:-1] if a[:1] in "\"'" else _valor_literal(contexto, a)
        if texto is None:
            return None
        return frozenset(ch for ch in texto if not ch.isalnum())
    if re.fullmatch(r"\s*(?:" + v + r"\.isascii\(\)\s+and\s+)?" + v + r"\.isalnum\(\)\s*", expr):
        return frozenset()
    return None


def _guarda_de_caracteres(contexto: _Contexto, x: str, j: int) -> bool:
    """C5: a top-level `if !pred(x) { exit }` before line j (after x's last binding), where pred is an
    allowed-character predicate inline or the single analysed helper whose body is a conjunction (no top-level
    `||`/`or`) including one over the parameter passed `x`; the allowed punctuation must fit how x is spliced
    at line j: inside '...' of the literal text (no `'`, backslash or newline) or bare (shell/SQL alphabet)."""
    ini, _, proprio = _escopo(contexto, j)
    if not proprio or not re.fullmatch(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*){0,3}", x):
        return False
    base = x.split(".")[0]
    ultima = _ultima_atribuicao(contexto, base, ini, j)
    for q in range(j - 1, ini, -1):
        if ultima is not None and q <= ultima:
            return False
        g = re.match(r"\s*if\s*(?P<a>\(?)\s*(?:!\s*|not\s+)(?P<g>[^\n]+?)\s*(?:\{|:)\s*$", contexto.codigo[q])
        if not g or not _no_topo(contexto, q, j) or not _saida(contexto, q):
            continue
        cond = _parenteses_equilibrados(g.group("g"))
        if cond is None:
            continue
        extras = _conjunto_permitido(contexto, cond, x)
        if extras is None:
            h = re.fullmatch(r"\s*(?P<f>[a-z_]\w*)\((?P<a>[^()\n]*)\)\s*", g.group("g"))
            extras = _predicado_ajudante(contexto, h.group("f"), h.group("a"), x) if h else None
        if extras is not None and _cabe_no_perfil(contexto, x, j, extras):
            return True
    return False


def _parenteses_equilibrados(texto: str) -> str | None:
    """C5: the negated condition with unmatched closing parens (of `if (!..)`) dropped and one wrapping pair
    removed; None when parens stay unbalanced."""
    texto = texto.strip()
    while texto.endswith(")") and texto.count(")") > texto.count("("):
        texto = texto[:-1].rstrip()
    if texto.count(")") != texto.count("("):
        return None
    if texto.startswith("(") and texto.endswith(")") and _par_externo(texto):
        texto = texto[1:-1].strip()
    return texto


def _par_externo(texto: str) -> bool:
    """The first `(` closes at the last character (`(a)` yes, `(a) && (b)` no)."""
    nivel = 0
    for k, ch in enumerate(texto):
        nivel += (ch == "(") - (ch == ")")
        if nivel == 0:
            return k == len(texto) - 1
    return False


def _predicado_ajudante(contexto: _Contexto, f: str, argumentos: str, x: str) -> frozenset | None:
    if contexto.indice is None:
        return None
    defs = contexto.indice.defs(contexto.linguagem, f)
    if len(defs) != 1 or defs[0][0] != contexto.caminho:
        return None
    _c, _ini, params, corpo = defs[0]
    args = [re.sub(r"^\s*&|\.as_str\(\)\s*$", "", a).strip() for a in _argumentos("(" + argumentos + ")")]
    if len(args) != len(params) or x not in args:
        return None
    p = params[args.index(x)]
    if any(_reatribui(l, p) for l in corpo[1:]):
        return None
    linhas = [l.strip() for l in corpo[1:] if l.strip() not in ("", "{", "}")]
    texto = " ".join(linhas)
    texto = re.sub(r"^return\s+", "", texto).rstrip(";").strip()
    if contexto.linguagem == "python" and len(linhas) != 1:
        return None
    if re.search(r"\breturn\b|\blet\b|;", texto) or _topo_tem(texto, ("||", " or ")):
        return None
    for parte in _partes_topo(texto, ("&&", " and ")):
        extras = _conjunto_permitido(contexto, parte, p)
        if extras is not None:
            return extras
    return None


def _partes_topo(texto: str, seps: tuple[str, ...]) -> list[str]:
    partes, nivel, k, ini = [], 0, 0, 0
    while k < len(texto):
        ch = texto[k]
        if ch in "([{":
            nivel += 1
        elif ch in ")]}":
            nivel -= 1
        elif ch in "\"'":
            fecha = texto.find(ch, k + 1)
            k = fecha if fecha > 0 else k
        elif nivel == 0:
            sep = next((sp for sp in seps if texto.startswith(sp, k)), None)
            if sep:
                partes.append(texto[ini:k]); k += len(sep); ini = k; continue
        k += 1
    return partes + [texto[ini:]]


def _topo_tem(texto: str, seps: tuple[str, ...]) -> bool:
    return len(_partes_topo(texto, seps)) > 1


_CARGA_SHELL = re.compile(
    r"[\"'](?:/(?:usr/)?bin/)?(?:sh|bash)[\"'][^\n]{0,200}?[\"']-c[\"']\s*\)?\s*(?:,|\.args?\(\s*)\s*(?P<p>.+)$"
    r"|\bsubprocess\.(?:run|call|check_call|check_output|Popen)\(\s*(?P<q>.+?),\s*shell\s*=\s*True\s*\)")
_INTEIRO_SEM_SINAL = r"(?:u8|u16|u32|u64|u128|usize)"


def _shell_validado(contexto: _Contexto, i: int) -> bool:
    """C4/C5 (injection, shell text): the `sh -c` payload / `shell=True` command at line i is a literal-text
    template (inline, or one top-level binding of a name before i) whose every spliced value is a literal
    constant, an unsigned integer (Rust), or checked by an anchored-format / allowed-character guard with exit
    that fits how it is spliced (quoted or bare)."""
    logica = contexto.logicas[i][0]
    m = _CARGA_SHELL.search(logica)
    if not m:
        return False
    carga = (m.group("p") or m.group("q") or "").strip()
    carga = _primeiro_argumento("(" + carga) if m.group("p") else carga
    carga = re.sub(r"^&", "", carga.strip())
    j = i
    if re.fullmatch(r"[A-Za-z_]\w*", carga):
        ini, _, proprio = _escopo(contexto, i)
        k = _ultima_atribuicao(contexto, carga, ini, i) if proprio else None
        if k is None or not _no_topo(contexto, k, i):
            return False
        atrib = re.match(r"\s*(?:let\s+|var\s+|String\s+|final\s+String\s+)?" + re.escape(carga) + r"\s*:?=\s*(?P<r>.+?)\s*;?\s*$",
                         _instrucao(contexto.linhas, k))
        if not atrib:
            return False
        carga, j = atrib.group("r"), k
    nomes = _nomes_da_carga(carga)
    if nomes is None or not nomes:
        return False
    return all(_valor_shell_ok(contexto, x, j) for x in nomes)


def _nomes_da_carga(carga: str) -> list[str] | None:
    """Values spliced into a shell text: format!/Sprintf/format positional arguments, `{name}` captures,
    f-string fields and `+` operands; None when the text is not built from literals that way."""
    carga = carga.strip()
    f = re.fullmatch(r"(?:format!|fmt\.Sprintf|String\.format)\(\s*(?P<s>\"(?:[^\"\\\n]|\\.)*\")\s*(?P<a>(?:,[^\n]*)?)\)", carga)
    if f:
        nomes = re.findall(r"\{([A-Za-z_]\w*)(?::\??)?\}", f.group("s"))
        args = _argumentos("(" + f.group("a").lstrip(",") + ")") if f.group("a").strip() else []
        return nomes + [re.sub(r"^&", "", a.strip()) for a in args]
    if re.fullmatch(r"f\"(?:[^\"\\\n]|\\.)*\"|f'(?:[^'\\\n]|\\.)*'", carga):
        return re.findall(r"\{\s*([A-Za-z_][\w.]*)\s*\}", carga) if not re.search(r"\{\s*[^}\w\s]", carga) else None
    partes = _partes_topo(carga, ("+",))
    if len(partes) > 1:
        nomes = []
        for parte in partes:
            parte = parte.strip()
            if re.fullmatch(_LIT_STR, parte):
                continue
            if not re.fullmatch(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*){0,3}", parte):
                return None
            nomes.append(parte)
        return nomes
    return None


def _valor_shell_ok(contexto: _Contexto, x: str, j: int) -> bool:
    if not re.fullmatch(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*){0,3}", x):
        return False
    if "." not in x and _constante_literal(contexto, x) and not _sombreado_ate(contexto, x, j):
        return True
    if "." not in x and _sem_sinal(contexto, x, j):
        return True
    return _guarda_de_caracteres(contexto, x, j) or ("." not in x and _ajudante_validado(contexto, x, j))


def _sem_sinal(contexto: _Contexto, x: str, j: int) -> bool:
    """P5 (Rust): `x` is an unsigned integer: a parameter `x: u64`, `let x: u64 = ..`, or `let x =
    p.into_inner()` / `let Path(x) = p` for an extractor parameter `p: web::Path<u64>` / `Path<u64>`."""
    if contexto.linguagem != "rust":
        return False
    ini, _, proprio = _escopo(contexto, j)
    if not proprio:
        return False
    cabeca = " ".join(contexto.codigo[ini:ini + 6])
    v = re.escape(x)
    k = _ultima_atribuicao(contexto, x, ini, j)
    if k is None or k <= ini:
        return re.search(r"[(,]\s*(?:mut\s+)?" + v + r"\s*:\s*" + _INTEIRO_SEM_SINAL + r"\s*[,)]", cabeca) is not None
    if not _no_topo(contexto, k, j):
        return False
    linha = contexto.codigo[k]
    if re.match(r"\s*let\s+(?:mut\s+)?" + v + r"\s*:\s*" + _INTEIRO_SEM_SINAL + r"\s*=", linha):
        return True
    m = re.match(r"\s*let\s+" + v + r"\s*=\s*([a-z_]\w*)\.into_inner\(\)\s*;", linha)
    return bool(m and re.search(r"[(,]\s*" + re.escape(m.group(1)) + r"\s*:\s*(?:web::)?(?:Path|Query)<\s*\(?\s*"
                                + _INTEIRO_SEM_SINAL + r"\s*\)?\s*>", cabeca))


_CONSULTA_POR_NOME = re.compile(
    r"(?<![\w$.])(?P<r>(?:this\.|self\.)?[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)?)\.(?:prepareStatement|prepareCall|createQuery|createNativeQuery|executeQuery|executeUpdate|execute|addBatch"
    r"|queryForList|queryForObject|queryForMap|queryForRowSet|query|update|batchUpdate"
    r"|Query|QueryRow|QueryContext|QueryRowContext|Exec|ExecContext|Prepare|PrepareContext)\(\s*(?:ctx\s*,\s*|r\.Context\(\)\s*,\s*)?"
    r"(?P<n>[A-Za-z_]\w*)\s*(?=[,)])")


def _consulta_de_constante(sinks, contexto: _Contexto, i: int) -> bool:
    """C6/X1 (injection): every query call at line i on a database handle (`_receptor_handle`) whose SQL argument
    is an unshadowed name bound to a literal-only constant (`_constante_sql`) is rewritten to a literal; credit
    when no sink pattern remains in the statement."""
    logica = contexto.logicas[i][0]

    def troca(m: re.Match) -> str:
        if _receptor_handle(contexto, m.group("r")) and _constante_sql_visivel(contexto, m.group("n"), i):
            return m.group(0)[:m.start("n") - m.start()] + '""'
        return m.group(0)
    trocado = _CONSULTA_POR_NOME.sub(troca, logica)
    if trocado == logica:
        return False
    return not any(p.search(trocado) for p in sinks)


def _constante_sql_visivel(contexto: _Contexto, nome: str, i: int) -> bool:
    """C6: the constant itself is what line i reads: one-line constants use the whole-file shadow scan; Java
    multi-line `static final` ones must not be rebound by a typed parameter/local/lambda of the enclosing method."""
    if _constante_literal(contexto, nome):
        return not _sombreado_ate(contexto, nome, i)
    if not _constante_sql(contexto, nome):
        return False
    ini, _, proprio = _escopo(contexto, i)
    if not proprio:
        return False
    v = re.escape(nome)
    return not any(re.search(r"(?<![\w.$])[A-Za-z_][\w.]*(?:<[^<>\n]{0,80}>)?(?:\[\])*\s+" + v + r"\s*(?=[,);=:])|(?<![\w.$])"
                             + v + r"\s*->", l) for l in contexto.codigo[ini:i + 1])


def _constante_sql(contexto: _Contexto, nome: str, profundidade: int = 0) -> bool:
    """C6/X1: `nome` is an immutable literal constant of its file (`_constante_literal`), or a Java/Kotlin
    `static final String` / `const val` whose initializer statement (joined across lines up to `;`) holds only
    string literals, `+` and other such constants of the same file; bound once in the file."""
    if _constante_literal(contexto, nome):
        return True
    if profundidade > 2 or contexto.linguagem != "java":
        return False
    codigo = _do_arquivo(contexto).codigo
    v = re.escape(nome)
    defs = [k for k, l in enumerate(codigo) if re.match(
        r"\s*(?:(?:private|public|protected)\s+)?(?:static\s+final|final\s+static)\s+String\s+" + v + r"\s*=", l)]
    if len(defs) != 1 or any(re.search(r"(?<![\w$.])(?:this\.)?" + v + r"\s*(?:\+|-)?=(?!=)", l)
                             for k, l in enumerate(codigo) if k != defs[0]):
        return False
    fim = next((k for k in range(defs[0], min(len(codigo), defs[0] + 40)) if ";" in codigo[k]), None)
    if fim is None:
        return False
    texto = " ".join(codigo[defs[0]:fim + 1])
    m = re.search(r"\b" + v + r"\s*=\s*(?P<r>[^;]*);", texto)
    if not m:
        return False
    for parte in _partes_topo(m.group("r"), ("+",)):
        parte = parte.strip()
        if re.fullmatch(r"\"(?:[^\"\\\n]|\\.)*\"", parte):
            continue
        if re.fullmatch(r"[A-Z_][A-Z0-9_]*", parte) and parte != nome and _constante_sql(contexto, parte, profundidade + 1):
            continue
        return False
    return True


_CRU_EM_TEMPLATE = re.compile(r"(?<![\w$])(?:Prisma\.|sql\.)?(?:raw|unsafe|join)\(")


def _interpolacao_crua(texto: str) -> bool:
    """A `${..}` of the tagged template starting `texto` calls raw()/unsafe()/join() over anything but plain
    literals (those fragments are spliced, not bound as parameters)."""
    k = texto.find("\x60")
    while k >= 0:
        k = texto.find("${", k + 1)
        if k < 0:
            return False
        nivel, fim = 0, None
        for q in range(k + 1, min(len(texto), k + 2000)):
            nivel += (texto[q] == "{") - (texto[q] == "}")
            if nivel == 0:
                fim = q
                break
        if fim is None:
            return True
        dentro = texto[k + 2:fim]
        for c in _CRU_EM_TEMPLATE.finditer(dentro):
            args = _argumentos(dentro[c.end() - 1:])
            if not args or not all(re.fullmatch(r"\s*" + _LIT_STR + r"\s*", a) for a in args):
                return True
        k = fim
    return False


def _cabe_no_perfil(contexto: _Contexto, x: str, j: int, extras: frozenset) -> bool:
    """C5: how x is spliced at line j: every literal fragment around its placeholder single-quoted (shell) allows
    all but `'`, backslash and newline; otherwise the shell (or SQL) alphabet."""
    texto = _instrucao(contexto.linhas, j)
    sql = re.search(r"(?i)\b(?:select|insert|update|delete|where|from)\b", texto) is not None
    v = re.escape(x)
    marcas = len(re.findall(r"\{(?:" + v + r")?(?::\?)?\}|%s|\+\s*" + v + r"\s*\+", texto))
    citadas = len(re.findall(r"'[^'\n]{0,200}?\{(?:" + v + r")?(?::\?)?\}[^'\n]{0,200}?'|'%s'|'\"\s*\+\s*" + v
                             + r"\s*\+\s*\"'", texto))
    if not sql and marcas and marcas == citadas:
        return not (extras & {"'", "\\", "\n"})
    if sql:
        return extras <= _PERFIL_SQL
    return extras <= _PERFIL_SHELL and ("-" not in extras or "--" in texto)


_LENTES_FAIXA = frozenset({"injecao", "caminho", "ssrf_xxe_redirect"})


def _mapa_lido(contexto: _Contexto, x: str, j: int) -> bool:
    """G-B: `x` names (unshadowed) a never-mutated literal-only map, read inline (`M[k]`, `M.get(k)`): every value
    read is one of its literals or the miss token (Python raises / None, Java null, Go zero value, Rust panic).
    TypeScript is excluded: prototype keys reach non-literal members (`_faixa_literal` needs `Object.hasOwn`)."""
    return (contexto.linguagem != "typescript" and re.fullmatch(r"[A-Za-z_]\w*", x) is not None
            and _mapa_literal(contexto, x) and not _sombreado_ate(contexto, x, j))


_LEITURA_DE_MAPA = re.compile(
    r"(?<![\w$.])(?P<m>[A-Za-z_]\w*)\s*(?:\[\s*[^\[\]\n]{1,80}?\s*\]|\.get\(\s*(?:[^(),\n]|\([^()\n]{0,80}\)){1,120}?\s*(?:,\s*"
    r"(?:[rbu]?\"[^\"\\\n]{0,200}\"|[rbu]?'[^'\\\n]{0,200}'|-?\d{1,15})\s*)?\))")


def _sem_leituras_de_mapa(contexto: _Contexto, texto: str, i: int) -> str:
    """G-B: inline reads `M[k]` / `M.get(k[, literal])` of an unshadowed never-mutated literal-only map replaced by
    `""` (TypeScript excluded, see `_mapa_lido`)."""
    if contexto.linguagem == "typescript":
        return texto
    return _LEITURA_DE_MAPA.sub(lambda m: _neutro(m) if _mapa_lido(contexto, m.group("m"), i) else m.group(0), texto)


_JUNTA_CAMINHO = re.compile(r"\b(?:os\.path\.join|posixpath\.join|path\.(?:join|resolve)|filepath\.Join|Paths\.get|Path\.of)\(")


_ENVOLTORIOS = re.compile(r"(?<![\w.$])(?:str|int|float|String|Number|Path|PurePosixPath|os\.fspath|abspath|os\.path\.abspath"
                          r"|os\.path\.normpath|path\.normalize|filepath\.Clean)\(")


_TEXTO_LITERAL = re.compile(r'"(?:[^"\\\n]|\\.){0,400}"|\'(?:[^\'\\\n]|\\.){0,400}\'|`[^`]{0,400}`')
_INTERPOLADO = re.compile(r"\{\s{0,4}([A-Za-z_]\w{0,60})")


def _argumentos_confiaveis(sinks, contexto: _Contexto, i: int) -> bool:
    """Whole-argument credit (caminho/ssrf; injection with literal/constant/finite-map parts only): every sink call
    of the statement has arguments each built only from trusted parts (`_expr_confiavel`)."""
    logica = contexto.logicas[i][0]
    achados = [m for p in sinks for m in p.finditer(logica)]
    if not achados:
        return False
    for m in achados:
        resto = logica[m.start():]
        abre = resto.find("(")
        if abre < 0 or not resto[:abre].strip() or "(" not in m.group(0) and abre > len(m.group(0)) + 2:
            return False
        texto = resto[abre:abre + _fim_chamada(resto[abre:])]
        if contexto.lente.id == "injecao":  # C7-2: the query runs on a proven handle (or a module qualifier)
            receptor = _receptor_da_chamada(logica, m.start()) if logica[m.start():m.start() + 1] == "." else ""
            if receptor and not _receptor_handle(contexto, receptor) and not _qualificador(contexto, receptor):
                return False
        args = [a for a in _argumentos(texto) if a.strip()]
        cadeia = resto[abre + len(texto):]
        while (elo := re.match(r"\s*\??\.\s*[A-Za-z_]\w*\s*(?:::<[^>]{0,60}>)?\(", cadeia)):  # builder chain: .arg(..)
            grupo = cadeia[elo.end() - 1:][:_fim_chamada(cadeia[elo.end() - 1:])]
            args += [a for a in _argumentos(grupo) if a.strip()]
            cadeia = cadeia[elo.end() - 1 + len(grupo):]
        if not args or not all(_expr_confiavel(contexto, re.sub(r"^\s*\w+\s*=(?!=)", "", a), i, 0) for a in args):
            return False
    return True


def _expr_confiavel(contexto: _Contexto, expr: str, i: int, profundidade: int) -> bool:
    """`expr` (at line i) holds no request data: after the shared trusted-value rewrite and path/text helpers,
    each remaining name is trusted (`_protegido`, or a local single top-level assignment from a trusted
    expression) and each call is a trusted helper (`_ajudante_confiavel`, one level)."""
    if profundidade > 3 or contexto.indice is None:
        return False
    ini, _, _ = _escopo(contexto, i)
    if i - ini > _LOCAL_MAX_LINHAS:  # bounded: per-name predicates scan the scope backwards (unclosed-brace files)
        return False
    contexto.indice.gastar(len(expr) // 16 + 1)
    injecao = contexto.lente.id == "injecao"
    texto = _sem_leituras_de_mapa(contexto, expr, i) if injecao else _sem_valores_confiaveis(contexto, expr, i)
    texto = _ENVOLTORIOS.sub("(", _JUNTA_CAMINHO.sub("(", texto))
    if contexto.linguagem == "python":
        texto = re.sub(r"\s/\s", " + ", texto)  # pathlib `/`
    chamada = re.fullmatch(r"\s*\(?\s*(?P<f>[A-Za-z_]\w*)\((?P<a>.*)\)\s*\)?\s*", texto)
    if chamada and chamada.group("f") not in _CONSTRUTORES and _ajudante_confiavel(
            contexto, chamada.group("f"), chamada.group("a"), i, profundidade):
        return True
    nomes = _nomes_de_dados(texto)
    if nomes is None:
        return False
    nomes = list(nomes) + [n for t in _TEXTO_LITERAL.findall(texto) for n in _INTERPOLADO.findall(t)]  # {p}, ${p}
    for x in nomes:
        if x in _NEUTRAS:
            continue
        if injecao and not (_constante_literal(contexto, x) and not _sombreado_ate(contexto, x, i)) \
                and not (_atribuido_no_escopo(contexto, x, ini, i) and _faixa_literal(contexto, x, i)):
            if not _local_confiavel(contexto, x, i, profundidade):
                return False
            continue
        if not injecao and not _protegido(contexto, x, i) and not _local_confiavel(contexto, x, i, profundidade):
            return False
    return True


_LOCAL_MAX_LINHAS = 400


def _atribuido_no_escopo(contexto: _Contexto, x: str, ini: int, i: int) -> bool:
    """Cheap pre-check: some line of [ini, i) assigns `x` (parameters never do)."""
    if not re.fullmatch(r"[A-Za-z_$][\w$]*", x):
        return False
    padrao = re.compile(r"(?<![\w$.])" + re.escape(x) + r"\s*(?::[^=\n]{1,60})?:?=(?![=>])")
    return any(padrao.search(contexto.codigo[k]) for k in range(ini, i))


def _local_confiavel(contexto: _Contexto, x: str, i: int, profundidade: int) -> bool:
    """`x` is a local bound once, at the top level of its function before line i, from a trusted expression."""
    if not re.fullmatch(r"[A-Za-z_$][\w$]*", x):
        return False
    ini, _, proprio = _escopo(contexto, i)
    if not proprio or i - ini > _LOCAL_MAX_LINHAS:  # bounded backward scan (unclosed-brace files)
        return False
    contexto.indice.gastar((i - ini) // 8 + 1)
    v = re.escape(x)
    ligacoes = [k for k in range(ini, i) if re.match(r"\s*(?:(?:const|let|var|final|auto)\s+)?(?:[\w<>\[\]]+\s+)?" + v
                                                     + r"\s*(?::[^=\n]{1,60})?:?=(?![=>])", contexto.codigo[k])]
    if len(ligacoes) != 1 or any(_reatribui(contexto.codigo[k], x) for k in range(ini, i) if k != ligacoes[0]):
        return False
    k = ligacoes[0]
    if not _no_topo(contexto, k, i) or _instrucao_truncada(contexto.linhas, k):
        return False
    m = re.match(r"\s*(?:(?:const|let|var|final|auto)\s+)?(?:[\w<>\[\]]+\s+)?" + v + r"\s*(?::[^=\n]{1,60})?:?=(?![=>])\s*(?P<r>.+?)\s*;?\s*$",
                 _instrucao(contexto.linhas, k))
    return bool(m) and _expr_confiavel(contexto, m.group("r"), k, profundidade + 1)


def _ajudante_confiavel(contexto: _Contexto, f: str, argumentos: str, i: int, profundidade: int) -> bool:
    """Trusted-helper return: the single analysed definition of `f` (same language), every argument at THIS call
    trusted, and every return expression of its body trusted with its parameters taken as trusted. Helpers called
    inside it are not followed further (one level); memoized per (lens, file, helper)."""
    if profundidade >= 3 or contexto.indice is None:  # the helper body is judged at depth 3: no nested helpers
        return False
    args = [a for a in _argumentos("(" + argumentos + ")") if a.strip()] if argumentos.strip() else []
    if not all(_expr_confiavel(contexto, a, i, profundidade + 1) for a in args):
        return False
    defs = contexto.indice.defs(contexto.linguagem, f)
    if len(defs) != 1:
        return False
    c, ini, params, corpo = defs[0]
    if len(params) != len(args):
        return False
    chave = ("ajudante_confiavel", contexto.lente.id, c, f)
    ind = contexto.indice
    if chave not in ind._resumos:
        ind._resumos[chave] = False  # recursion guard
        retornos = _retornos(contexto.linguagem, corpo)
        alvo = _ctx_arquivo(contexto, c) if c != contexto.caminho else _do_arquivo(contexto)
        ok = bool(retornos)
        for r, e, _ in retornos or ():
            expr = e
            for p in params:  # the parameters carry this call's trusted arguments
                expr = re.sub(r"(?<![\w$.])" + re.escape(p) + r"(?![\w$])", '""', expr)
            if not _expr_confiavel(alvo, expr, min(ini + r, len(alvo.codigo) - 1), 3):
                ok = False
                break
        ind._resumos[chave] = ok
    return ind._resumos[chave]


def _neutro(m: re.Match) -> str:
    """The literal standing for a trusted value: `0` inside an interpolation (`{..}` / `${..}`), else `""`."""
    antes = m.string[:m.start()].rstrip()
    return "0" if antes.endswith("{") else '""'


_ATRIBUTOS_DE_ID = r"(?:id|pk|uuid|tenant_id|tenantId|org_id|orgId|user_id|userId)"
_PRINCIPAL = {  # G-D: the session principal object of each framework, then an id-like attribute
    "python": re.compile(r"(?<![\w.])(?P<o>current_user|request\.user|g\.user)\.(?P<a>" + _ATRIBUTOS_DE_ID + r")\b(?!\s*(?:\(|=(?!=)))"),
    "typescript": re.compile(r"(?<![\w.$])(?P<o>req\.user|request\.user|ctx\.state\.user)\s*[!?]?\s*\??\.(?P<a>"
                             + _ATRIBUTOS_DE_ID + r")\b(?!\s*(?:\(|=(?!=)))"),
}
_DADO_DA_REQUISICAO = re.compile(
    r"\breq\.(?:body|query|params|headers|cookies|get\(|header\()|\brequest\.(?:args|form|json|values|get_json|headers"
    r"|cookies|GET|POST|data|query_params|body|params|META|COOKIES)\b|\bctx\.(?:request\.body|query|params)\b")
_JWT_SEM_VERIFICAR = {  # cycle 9: a token decoded without signature check is request data
    "typescript": re.compile(r"\bjwt\.decode\("),  # jsonwebtoken: decode never verifies
    "python": re.compile(r"\bjwt\.decode\([^\n]*(?:[\"']verify_signature[\"']\s*:\s*False|\bverify\s*=\s*False)"),
}
_CHAMADA_VERIFICA = re.compile(r"(?<![\w$])(?:[A-Za-z_$][\w$]*\.)*[A-Za-z_$]*[vV]erif\w*\s*\(")


def _valor_da_requisicao(arquivo: _Contexto, expr: str, k: int, prof: int = 0) -> bool:
    """Cycle 9 (G-D): `expr`, read at line k, carries request data: a request token, an unverified JWT decode, or a
    local of its function last bound before k from such an expression (followed up to 3 levels). Arguments of a
    verification call (`jwt.verify(token, key)`) are not followed."""
    if _DADO_DA_REQUISICAO.search(expr):
        return True
    sem_verificar = _JWT_SEM_VERIFICAR.get(arquivo.linguagem)
    if sem_verificar is not None and sem_verificar.search(expr):
        return True
    if prof >= 3:
        return False
    texto = _sem_textos(expr)
    for m in reversed(list(_CHAMADA_VERIFICA.finditer(texto))):
        fim = m.end() - 1 + _fim_chamada(texto[m.end() - 1:])
        texto = texto[:m.start()] + '""' + texto[fim:]
    ini, _, proprio = _escopo(arquivo, k)
    if not proprio:
        return False
    for x in dict.fromkeys(re.findall(r"(?<![\w$.])([A-Za-z_$][\w$]*)(?![\w$])(?!\s*\()", texto)):
        j = _ultima_atribuicao(arquivo, x, ini, k)
        if j is None or j == ini or j >= k:
            continue
        a = re.match(r"\s*(?:(?:const|let|var|final|auto)\s+)?(?:[\w<>\[\]]+\s+)?" + re.escape(x)
                     + r"\s*(?::[^=\n]{1,60})?:?=(?![=>])\s*(?P<r>.+?)\s*;?\s*$", _instrucao(arquivo.linhas, j))
        if a and _valor_da_requisicao(arquivo, a.group("r"), j, prof + 1):
            return True
    return False


def _principal_confiavel(contexto: _Contexto, objeto: str) -> bool:
    """G-D: the principal object is never (re)bound in the analysed files of the language from request data (a
    session/DB load like `g.user = load(session[..])` is fine); `current_user` is never rebound at all. Cycle 9:
    the binding statement is judged with a local walk (`_valor_da_requisicao`: one intermediate variable no longer
    launders a header, and an unverified `jwt.decode(..)` is request data)."""
    if contexto.indice is None:
        return False
    chave = ("principal", contexto.linguagem, objeto)
    ind = contexto.indice
    if chave not in ind._resumos:
        atrib = re.compile(r"(?<![\w.$])" + re.escape(objeto).replace("\\.", r"\s*\.\s*") + r"\s*(?::[^=\n]{1,60})?=(?![=>])(?P<r>.*)")
        ok = True
        for c in sorted(ind.com_palavra(objeto.rsplit(".", 1)[-1])):
            if ind.arquivos[c][0] != contexto.linguagem:
                continue
            codigo = ind.codigo(c)
            ind.gastar(len(codigo) // 8 + 1)
            for k, linha in enumerate(codigo):
                a = atrib.search(linha)
                if a and (objeto == "current_user" or _valor_da_requisicao(
                        _ctx_arquivo(contexto, c) if c != contexto.caminho else _do_arquivo(contexto),
                        _instrucao(ind.arquivos[c][1], k), k)):
                    ok = False
        ind._resumos[chave] = ok
    return ind._resumos[chave]


def _sem_principal(contexto: _Contexto, texto: str) -> str:
    padrao = _PRINCIPAL.get(contexto.linguagem)
    if padrao is None:
        return texto
    return padrao.sub(lambda m: _neutro(m) if _principal_confiavel(contexto, m.group("o")) else m.group(0), texto)


_CARGA_ORM = re.compile(  # a single persisted entity loaded by the ORM (its primary key is server-generated)
    r"\s*(?:[A-Z]\w*\.query(?:\.\w+\([^\n]*?\))*\.(?:first|one|one_or_none|first_or_404|get|get_or_404)\([^\n]*\)"
    r"|[A-Z]\w*\.objects(?:\.\w+\([^\n]*?\))*\.(?:get|first|last)\([^\n]*\)"
    r"|get_object_or_404\(\s*[A-Z]\w*\b[^\n]*\)|(?:db\.)?session\.get\(\s*[A-Z]\w*\s*,[^\n]*\))\s*$")


def _sem_id_de_entidade(contexto: _Contexto, texto: str, i: int) -> str:
    """G-D (sibling): `obj.id` / `obj.pk` where obj is last bound, at the top level of the function before line i,
    to one ORM-loaded entity (SQLAlchemy `Model.query...first()`, Django `Model.objects...get()`,
    `get_object_or_404(Model, ..)`, `session.get(Model, ..)`) and never rebound otherwise (Python). Cycle 9: never
    `obj.uuid` (a uuid column is often client-supplied: `Model.create(uuid=request.json[..])`)."""
    if contexto.linguagem != "python":
        return texto

    def troca(m: re.Match) -> str:
        obj = m.group("o")
        ini, _, proprio = _escopo(contexto, i)
        k = _ultima_atribuicao(contexto, obj, ini, i) if proprio else None
        if k is None or not _no_topo(contexto, k, i):
            return m.group(0)
        a = re.match(r"\s*" + re.escape(obj) + r"\s*(?::[^=\n]{1,60})?=(?!=)(?P<r>.*)$", _instrucao(contexto.codigo, k))
        return _neutro(m) if a and _CARGA_ORM.fullmatch(a.group("r")) else m.group(0)
    return re.sub(r"(?<![\w.])(?P<o>[a-z_]\w*)\.(?:id|pk)\b(?!\s*(?:\(|=(?!=)|\.))", troca, texto)


def _sem_valores_confiaveis(contexto: _Contexto, texto: str, i: int) -> str:
    """Shared trusted-value rewrite (every lens but segredos): G-B literal-map reads, G-D session-principal ids,
    and (P4 lenses only, so SQL text keeps being judged) G-E inline operator config reads, each replaced by `""`."""
    if contexto.lente is None or contexto.lente.id not in _LENTES_FAIXA:
        return texto
    texto = _sem_id_de_entidade(contexto, _sem_principal(contexto, _sem_leituras_de_mapa(contexto, texto, i)), i)
    return _sem_config(texto, contexto, i) if contexto.lente.id in _LENTES_P4 else texto


_INTEIRO_JAVA = r"(?:long|int|short|byte|Long|Integer|Short|Byte)"
_PALAVRAS_NAO_TIPO = frozenset("return case throw else new yield assert await go defer var const range in".split())
_INTEIRO_GO = r"(?:u?int(?:8|16|32|64)?|uintptr)"
_INTEIRO_RS = r"(?:[ui](?:8|16|32|64|128|size))"


def _inteiro_tipado(contexto: _Contexto, x: str, j: int) -> bool:
    """caminho/ssrf (not argv nor SQL): every declaration of `x` in its function (parameters included) has a
    static integer type (Java primitive/boxed integers, Go ints, Rust ints, `web::Path<int>` extractor); the
    compiler keeps every later assignment integer-typed."""
    if contexto.linguagem not in ("java", "go", "rust") or not re.fullmatch(r"[A-Za-z_]\w*", x):
        return False
    if contexto.linguagem == "rust" and _sem_sinal(contexto, x, j):
        return True
    ini, fim, proprio = _escopo(contexto, j)
    if not proprio:
        return False
    v = re.escape(x)
    tipo = {"java": r"(?<![\w.$])(?P<t>[A-Za-z_][\w.]*(?:<[^<>\n]{0,80}>)?(?:\[\])*)\s+" + v + r"\s*(?=[,);=:])",
            "go": r"(?<![\w.])" + v + r"\s+(?P<t>\*?[\w.\[\]]+)\s*[,)=]",
            "rust": r"(?<![\w.])(?:mut\s+)?" + v + r"\s*:\s*(?P<t>&?[\w:<>]+)"}[contexto.linguagem]
    inteiro = {"java": _INTEIRO_JAVA, "go": _INTEIRO_GO, "rust": _INTEIRO_RS}[contexto.linguagem]
    vistos = 0
    for l in contexto.codigo[ini:j + 1]:
        for m in re.finditer(tipo, l):
            if m.group("t") == "var":
                return False  # cycle 9: Java `var x = ..` / `final var x` is typed by its value, not an integer
            if m.group("t") in _PALAVRAS_NAO_TIPO:
                continue  # `return x;`, `case x:`, `throw x;`: x is used, not declared
            if not re.fullmatch(inteiro, m.group("t")):
                return False
            vistos += 1
        if contexto.linguagem == "go" and re.search(r"(?<![\w.])" + v + r"\s*(?:,\s*\w+\s*)?:=", l):
            if not re.search(r"(?<![\w.])" + v + r"\s*,\s*\w+\s*:=\s*strconv\.(?:Atoi|ParseInt|ParseUint)\(", l):
                return False  # a Go short declaration types x from its value: only the integer parsers are known
            vistos += 1
        if contexto.linguagem == "rust" and re.search(r"\blet\s+(?:mut\s+)?" + v + r"\b(?!\s*:)", l):
            return False  # an inferred Rust binding
    return vistos > 0


def _lista_de_hosts(contexto: _Contexto, lista: str) -> bool:
    """A literal collection of host strings: inline (`{"a", "b"}` / `("a",)` / `["a"]` / Go `[]string{..}`), or a
    name the index proves immutable by construction, literal-only and never passed on (`_Indice.listas`, K5: Python
    frozenset/tuple, TS non-exported read-only Set of an ES module, Java Set.of; never a Go map/slice var)."""
    lista = lista.strip()
    if re.fullmatch(r"(?:frozenset\(\s*|\[\]string\s*)?[\[({]\s*(?:" + _LIT_STR + r"\s*,?\s*){1,40}[\])}]\s*\)?", lista):
        return True
    return (contexto.indice is not None and re.fullmatch(r"[A-Za-z_$][\w$]*", lista) is not None
            and re.fullmatch(contexto.indice.listas(contexto.caminho), lista) is not None)


def _checa_host(contexto: _Contexto, texto: str, p: str, analisados: list[str], parsed: bool = False) -> bool:
    """`texto` (one top-level conjunct, unnegated) requires the host parsed from `p` to be in a literal host list:
    Python `urlparse(p).hostname in L` / `P.hostname in L` (P = urlparse(p) among `analisados` lines); TS
    `L.has(new URL(p).hostname)` / `L.includes(u.hostname)` (u = new URL(p))."""
    v = re.escape(p)
    parse = {"python": r"(?:urllib\.parse\.)?urlparse\(\s*" + v + r"\s*\)", "typescript": r"new\s+URL\(\s*" + v + r"\s*\)",
             "go": r"url\.Parse\(\s*" + v + r"\s*\)"}[contexto.linguagem]
    nomes = [m.group(1) for l in analisados for m in [re.match(r"\s*(?:const\s+|let\s+)?([A-Za-z_$][\w$]*)(?:\s*,\s*\w+)?\s*(?::[^=\n]{1,40})?:?="
                                                               r"\s*" + parse + r"\s*;?\s*$", l)] if m]
    if parsed:  # p is itself the parsed URL (`u, err := url.Parse(..)` then `u.String()`)
        nomes.append(p)
    alvo = r"(?:\(?\s*" + parse + r"\s*\)?" + ("".join(r"|" + re.escape(n) for n in nomes)) + r")\.(?:hostname|host|netloc|Hostname\(\)|Host)"
    if contexto.linguagem == "python":
        m = re.fullmatch(r"\s*\(?\s*" + alvo + r"\s+in\s+(?P<l>.+?)\s*\)?\s*", texto)
    elif contexto.linguagem == "go":
        m = re.fullmatch(r"\s*(?P<l>[A-Za-z_]\w*)\[\s*" + alvo + r"\s*\]\s*", texto) or re.fullmatch(
            r"\s*slices\.Contains\(\s*(?P<l>[A-Za-z_]\w*|\[\]string\s*\{[^{}\n]*\})\s*,\s*" + alvo + r"\s*\)\s*", texto)
    else:
        m = re.fullmatch(r"\s*(?P<l>[A-Za-z_$][\w$]*)\.(?:has|includes)\(\s*" + alvo + r"\s*\)\s*", texto)
    return bool(m and _lista_de_hosts(contexto, m.group("l")))


def _guarda_de_host(contexto: _Contexto, x: str, j: int) -> bool:
    """ssrf: a top-level `if not <host check of x>: exit` before line j (after x's last binding), inline or a call of
    the single analysed same-file helper whose returned expression is a top-level conjunction (no `or`/`||`)
    including a host check of the parameter passed x (`_checa_host`). A scheme-only check earns nothing."""
    x = re.sub(r"\.(?:String\(\)|toString\(\)|href|geturl\(\))$", "", x)  # the parsed URL rendered back to text
    if contexto.linguagem not in ("python", "typescript", "go") or not re.fullmatch(r"[A-Za-z_$][\w$]*", x):
        return False
    ini, _, proprio = _escopo(contexto, j)
    if not proprio:
        return False
    ultima = _ultima_atribuicao(contexto, x, ini, j)
    parsed = ultima is not None and re.match(r"\s*(?:const\s+|let\s+)?" + re.escape(x) + r"(?:\s*,\s*\w+)?\s*:?=\s*(?:url\.Parse|new\s+URL|"
                                             r"(?:urllib\.parse\.)?urlparse)\(", contexto.codigo[ultima]) is not None
    for q in range(j - 1, ini, -1):
        if ultima is not None and q < ultima or (ultima is not None and q == ultima and not parsed):
            return False
        cabeca = re.match(r"\s*if\s*(?P<g>[^\n]+?)\s*(?:\{|:)\s*$", contexto.codigo[q]) or re.match(
            r"\s*if\s*(?P<g>\([^\n]+\))\s*\{?\s*(?:throw|return)\b[^\n]*$", contexto.codigo[q])  # `if (..) throw ..;`
        if not cabeca or not _no_topo(contexto, q, j) or not _saida(contexto, q):
            continue
        cond = _parenteses_equilibrados(cabeca.group("g"))
        if cond is None:
            continue
        if parsed and _objeto_alterado(contexto, x, q + 1, j):
            return False  # the parsed URL checked may be rewritten before the use (`u.hostname = ..`)
        analisados = contexto.codigo[ini:q]
        for parte in _partes_topo(cond, ("||", " or ")):  # exits when any part holds: a negated host check suffices
            neg = re.fullmatch(r"\s*(?:!\s*|not\s+)(?P<c>.+?)\s*", parte)
            if neg and _checa_host(contexto, _parenteses_equilibrados(neg.group("c")) or "", x, analisados, parsed):
                return True
            fora = re.fullmatch(r"\s*(?P<a>.+?)\s+not\s+in\s+(?P<l>.+?)\s*", parte)
            if fora and _checa_host(contexto, fora.group("a") + " in " + fora.group("l"), x, analisados, parsed):
                return True
        g = re.fullmatch(r"\s*(?:!\s*|not\s+)(?P<g>.+)", cond)
        if not g:
            continue
        cond = _parenteses_equilibrados(g.group("g")) or ""
        h = re.fullmatch(r"\s*(?P<f>[A-Za-z_]\w*)\(\s*(?P<a>[^()\n]*)\)\s*", cond)
        if h and _ajudante_de_host(contexto, h.group("f"), h.group("a"), x):
            return True
    return False


def _objeto_alterado(contexto: _Contexto, x: str, de: int, ate: int) -> bool:
    """A parsed URL object `x` is written (`x.field = ..`, `Object.assign(x, ..)`) or passed to any call other
    than the sink's own reading of it, between lines `de` and `ate` (exclusive)."""
    v = re.escape(x)
    escrita = re.compile(r"(?<![\w$.])" + v + r"\s*\.\s*\w+\s*(?:[-+*/|&]|\?\?)?=(?![=>])|\bObject\.assign\(\s*" + v + r"\b"
                         r"|\w\(\s*(?:[^()\n]*,\s*)?&?" + v + r"\s*[,)]|(?<![\w$.])" + v + r"\s*=(?!=)")
    return any(escrita.search(contexto.codigo[k]) for k in range(de, ate))


def _ajudante_de_host(contexto: _Contexto, f: str, argumentos: str, x: str) -> bool:
    if contexto.indice is None:
        return False
    defs = contexto.indice.defs(contexto.linguagem, f)
    if len(defs) != 1 or defs[0][0] != contexto.caminho:
        return False
    _c, _ini, params, corpo = defs[0]
    args = [a.strip() for a in _argumentos("(" + argumentos + ")")]
    if len(args) != len(params) or x not in args:
        return False
    p = params[args.index(x)]
    if any(_reatribui(l, p) for l in corpo[1:]):
        return False
    linhas = [l for l in corpo[1:] if l.strip()]
    retorno = next((k for k, l in enumerate(linhas) if re.match(r"\s*return\b", l)), None)
    if retorno is None or any(re.search(r"\breturn\b", l) for l in linhas[retorno + 1:]):
        return False
    texto = " ".join(l.strip() for l in linhas[retorno:]).strip()
    texto = re.sub(r"^return\s+", "", texto).rstrip(";").strip().rstrip("}").strip().rstrip(";").strip()
    texto = _parenteses_equilibrados(texto) or ""
    if not texto or _topo_tem(texto, ("||", " or ")):
        return False
    return any(_checa_host(contexto, parte.strip(), p, linhas[:retorno]) for parte in _partes_topo(texto, ("&&", " and ")))


def _mapa_literal(contexto: _Contexto, nome: str) -> bool:
    """C1: `nome` is a map constant with only literal keys and values, never written in the analysed files:
    Python module-level dict literal, Java `static final Map.of/ofEntries`, TS `const` object `as const` /
    `Object.freeze` / `new Map([...])`, Go map literal (local or package)."""
    arquivo = _do_arquivo(contexto)
    chave = ("mapa_literal", nome)
    if chave in arquivo._buscas:
        return arquivo._buscas[chave]
    arquivo._buscas[chave] = False
    n, ling, codigo = re.escape(nome), contexto.linguagem, arquivo.codigo
    inicio = {
        "python": r"^" + n + r"\s*(?::[^=\n]{1,60})?=\s*(?P<a>\{)",
        "java": r"^\s*(?:(?:private|public|protected|static|final)\s+){2,4}Map\s*<[^=\n]{1,80}>\s+" + n
                + r"\s*=\s*Map\.(?:of|ofEntries)(?P<a>\()",
        "typescript": r"^\s*(?:export\s+)?const\s+" + n + r"\s*(?::[^=\n]{1,80})?=\s*(?:Object\.freeze\(\s*|new\s+Map\(\s*)?(?P<a>[{\[])",
        "go": r"^\s*(?:var\s+)?" + n + r"\s*:?=\s*map\[string\]string\s*(?P<a>\{)",
    }.get(ling)
    if inicio is None:
        return False
    defs = [(k, re.match(inicio, l)) for k, l in enumerate(codigo) if re.match(inicio, l)]
    if len(defs) != 1:
        return False
    k, m = defs[0]
    texto = "\n".join(arquivo.linhas[k:k + 200])
    pos = len(arquivo.linhas[k][:m.start("a")]) + 0
    nivel, fim, q = 0, None, pos
    while q < len(texto):
        ch = texto[q]
        if ch in "\"'`":  # skip the whole string literal (its brackets and quotes are data)
            fecha = texto.find(ch, q + 1)
            if fecha < 0:
                return False
            q = fecha + 1
            continue
        if ch in "([{":
            nivel += 1
        elif ch in ")]}":
            nivel -= 1
            if nivel == 0:
                fim = q
                break
        q += 1
    if fim is None:
        return False
    corpo = re.sub(_LIT_STR, " L ", texto[pos + 1:fim])
    resto = texto[fim + 1:].split("\n", 1)[0]
    if ling == "typescript" and not re.match(r"\s*\]?\s*\)?\s*(?:as\s+const\b|\)|\]\))", resto) and "freeze" not in arquivo.linhas[k] \
            and "new Map" not in arquivo.linhas[k]:
        return False
    corpo = re.sub(r"Map\.entry\(", "(", corpo)
    if ling == "typescript":
        corpo = re.sub(r"(?<![\w$])[A-Za-z_$][\w$]*\s*:", " L :", corpo)
    if re.sub(r"[\sL,:()\[\]\-\d.]", "", corpo):
        return False  # a non-literal key or value
    escrita = re.compile(n + r"\s*\[[^\]\n]{0,120}\]\s*(?:[-+*/|&]|\?\?)?=(?!=)|\b" + n
                         + r"\s*\.\s*(?:update|setdefault|pop|popitem|clear|put|putAll|set|delete|remove)\s*\("
                         r"|\bdel\s+" + n + r"\b|\bdelete\s*\(\s*" + n + r"\b|\b" + n + r"\s*(?:\|=|=(?!=))")
    ind = contexto.indice
    arquivos = sorted(ind.com_palavra(nome)) if ind is not None else [contexto.caminho]
    for c in arquivos:
        if ind is not None and ind.arquivos[c][0] != ling:
            continue
        linhas = ind.codigo(c) if ind is not None else codigo
        if any(escrita.search(l) for h, l in enumerate(linhas) if not (c == arquivo.caminho and h == k)):
            return False
    if ling == "python" and ind is not None and _religacao_computada(arquivo):
        return False
    arquivo._buscas[chave] = True
    return True


_PH = r"(?:\"(?:\?|%s|\$\d{1,3}|:\w{1,40}|@p\d{1,3})\"|'(?:\?|%s|\$\d{1,3}|:\w{1,40}|@p\d{1,3})')"
_EXPR_CURTA = r"(?:[^()\[\]\n,]|\((?:[^()\n]|\([^()\n]{0,80}\))*\)){1,120}"
_JUNCAO_DE_MARCADORES = re.compile(  # C3: a join over a sequence whose every element is a placeholder token
    # Python
    r"(?:[rbu]?" + _LIT_STR + r")\.join\(\s*(?:\[\s*" + _PH + r"\s*\]\s*\*\s*" + _EXPR_CURTA + r"|" + _PH
    + r"\s*\*\s*" + _EXPR_CURTA + r"|" + _PH + r"\s+for\s+\w+\s+in\s+" + _EXPR_CURTA
    + r"|f[\"']\$\{(?P<pi>\w+)\}[\"']\s+for\s+(?P=pi)\s+in\s+range\(" + _EXPR_CURTA + r"\))\s*\)"
    # Java
    r"|\bString\.join\(\s*" + _LIT_STR + r"\s*,\s*Collections\.nCopies\(\s*" + _EXPR_CURTA + r",\s*" + _PH + r"\s*\)\s*\)"
    r"|[\w.]+(?:\(\))?\.stream\(\)\.map\(\s*\w+\s*->\s*" + _PH + r"\s*\)\.collect\(\s*(?:Collectors\.)?joining\(\s*"
    + _LIT_STR + r"\s*\)\s*\)"
    # TypeScript
    r"|[\w.$]+\.map\(\s*(?:\(\s*\)|_\w*|\(\s*_\w*\s*\))\s*=>\s*" + _PH + r"\s*\)\.join\(\s*" + _LIT_STR + r"\s*\)"
    r"|[\w.$]+\.map\(\s*\(\s*_\w*\s*,\s*(?P<ti>\w+)\s*\)\s*=>\s*(?:`\$\$\{\s*(?P=ti)\s*(?:\+\s*\d{1,3}\s*)?\}`"
    r"|[\"']\$[\"']\s*\+\s*(?:(?P=ti)|\(\s*(?P=ti)\s*\+\s*\d{1,3}\s*\)))\s*\)"
    r"\.join\(\s*" + _LIT_STR + r"\s*\)"
    # Go
    r"|\bstrings\.TrimSuffix\(\s*strings\.Repeat\(\s*\"\?,\s?\"\s*,\s*" + _EXPR_CURTA + r"\)\s*,\s*\",\s?\"\s*\)"
    r"|\bstrings\.Repeat\(\s*\"\?,\s?\"\s*,\s*" + _EXPR_CURTA + r"\)"
    # Rust
    r"|\bvec!\[\s*" + _PH + r"\s*;\s*" + _EXPR_CURTA + r"\]\.join\(\s*" + _LIT_STR + r"\s*\)"
    r"|\(\s*\d\s*\.\.=?\s*" + _EXPR_CURTA + r"\)\.map\(\s*\|(?P<ri>\w+)\|\s*format!\(\s*\"\$\{(?P=ri)?\}\"\s*"
    r"(?:,\s*(?P=ri)\s*)?\)\s*\)\.collect::<Vec<_*\w*>>\(\)\.join\(\s*" + _LIT_STR + r"\s*\)")


def _sem_marcadores(contexto: _Contexto, texto: str) -> str:
    """C3: generated placeholder lists replaced by `""` (inline joins, and Go `strings.Join(s, ..)` over a slice
    whose every write in the function is a placeholder built from integers only)."""
    texto = _JUNCAO_DE_MARCADORES.sub('""', texto)
    if contexto.linguagem == "go":
        for m in reversed(list(re.finditer(r"\bstrings\.Join\(\s*(?P<s>[a-z_]\w*)\s*,\s*\"[^\"\n]{0,10}\"\s*\)", texto))):
            if _fatia_de_marcadores(contexto, m.group("s"), texto):
                texto = texto[:m.start()] + '""' + texto[m.end():]
    return texto


def _fatia_de_marcadores(contexto: _Contexto, nome: str, texto: str) -> bool:
    """C3 (Go): every occurrence of slice `nome` in its function is its declaration (`make([]string, ..)`,
    `[]string{}`), a write of `"?"` / `fmt.Sprintf("$%d", INT)` / `"$"+strconv.Itoa(INT)` with INT built from loop
    indexes, int literals and `len(..)`, a `len(nome)` or a `strings.Join(nome, "..")`."""
    usos = [k for k, l in enumerate(contexto.codigo) if re.search(r"\bstrings\.Join\(\s*" + re.escape(nome) + r"\b", l)]
    return bool(usos) and all(_fatia_de_marcadores_em(contexto, nome, k) for k in usos)


def _fatia_de_marcadores_em(contexto: _Contexto, nome: str, i: int) -> bool:
    ini, fim, proprio = _escopo(contexto, i)
    if not proprio:
        return False
    n = re.escape(nome)
    indices = set()
    for l in contexto.codigo[ini:fim + 1]:
        f = re.match(r"\s*for\s+(\w+)\s*(?:,\s*\w+\s*)?:=\s*range\b|\s*for\s+(\w+)\s*:=\s*\d+\s*;", l)
        if f:
            indices.add(f.group(1) or f.group(2))
    inteiro = r"(?:\d{1,6}|len\(\s*[\w.]+\s*\)|" + "|".join(map(re.escape, sorted(indices)) or ["(?!)"]) + r")"
    expr_int = inteiro + r"(?:\s*[-+*]\s*" + inteiro + r"){0,3}"
    valor = (r"(?:\"\?\"|fmt\.Sprintf\(\s*\"[$@:]?p?%d\"\s*,\s*" + expr_int + r"\s*\)|\"[$@]p?\"\s*\+\s*strconv\.Itoa\(\s*"
             + expr_int + r"\s*\))")
    visto = False
    for l in contexto.codigo[ini:fim + 1]:
        if not re.search(r"(?<![\w.])" + n + r"(?!\w)", l):
            continue
        sem = re.sub(r"\bstrings\.Join\(\s*" + n + r"\s*,\s*\"[^\"\n]{0,10}\"\s*\)|\blen\(\s*" + n + r"\s*\)", "", l)
        if not re.search(r"(?<![\w.])" + n + r"(?!\w)", sem):
            continue
        if re.fullmatch(r"\s*" + n + r"\s*:=\s*(?:make\(\s*\[\]string\s*,[^\n]{1,80}\)|\[\]string\{\s*\})\s*", sem) \
                or re.fullmatch(r"\s*var\s+" + n + r"\s+\[\]string\s*", sem):
            continue
        w = re.fullmatch(r"\s*(?P<l>(?:[\w.]+(?:\[[^\]\n]{1,40}\])?\s*,\s*){0,4}" + n + r"\[[^\]\n]{1,40}\]"
                         r"(?:\s*,\s*[\w.]+(?:\[[^\]\n]{1,40}\])?){0,4})\s*=\s*(?P<r>.+?)\s*", sem)
        a = re.fullmatch(r"\s*" + n + r"\s*=\s*append\(\s*" + n + r"\s*,\s*(?P<r>.+?)\s*\)\s*", sem)
        if w:
            lados = [x.strip() for x in w.group("l").split(",")]
            posicao = next(q for q, x in enumerate(lados) if re.match(n + r"\[", x))
            partes = _argumentos("(" + w.group("r") + ")") if len(lados) > 1 else [w.group("r")]
            if len(partes) != len(lados) or not re.fullmatch(valor, partes[posicao].strip()):
                return False
            visto = True
        elif a and re.fullmatch(valor, a.group("r").strip()):
            visto = True
        else:
            return False
    return visto


_ESCOLHA_INTERPOLADA = re.compile(
    r"\$\{\s*[^{}?:\n]{1,200}\?\s*" + _LIT_FAIXA + r"\s*:\s*" + _LIT_FAIXA + r"\s*\}"
    r"|(?<!\{)\{\s*" + _LIT_FAIXA + r"\s+if\s+[^{}\n]{1,200}?\s+else\s+" + _LIT_FAIXA + r"\s*\}(?!\})")
_CHAMADA_FAIXA = re.compile(r"(?<![\w$.])(?P<r>(?:[A-Za-z_$][\w$]*\s*(?:\.|::)\s*){0,6})(?P<f>[a-z_]\w*)\s*\(")


def _sem_funcoes_literais(contexto: _Contexto, texto: str) -> str:
    """C1: calls of a literal-only function replaced by `""`. A receiver/path-qualified call needs every analysed
    definition of that name to be literal-only and (Rust) typed `-> &'static str`; an unqualified one also needs
    the name defined in this file or named by one of its imports."""
    texto = _ESCOLHA_INTERPOLADA.sub("", texto)  # `${c ? "A" : "B"}` / `{"A" if c else "B"}` in a template
    texto = _sem_marcadores(contexto, texto)
    if contexto.indice is None:
        return texto
    for m in reversed(list(_CHAMADA_FAIXA.finditer(texto))):
        nome, receptor = m.group("f"), m.group("r")
        if not _funcao_literal(contexto, nome, bool(receptor)):
            continue
        if not receptor and not (any(d[0] == contexto.caminho for d in contexto.indice.defs(contexto.linguagem, nome))
                                 or re.search(r"^\s*(?:from|import|use)\b[^\n]*\b" + re.escape(nome) + r"\b",
                                              "\n".join(_do_arquivo(contexto).codigo), re.M)):
            continue
        fim = m.end() + _fim_chamada(texto[m.end():])
        texto = texto[:m.start()] + '""' + texto[fim:]
    return texto


_NOMES_COMUNS = frozenset("get set len str format join to_string clone into as_str unwrap map filter".split())


def _funcao_literal(contexto: _Contexto, nome: str, qualificada: bool) -> bool:
    """C1: every analysed definition named `nome` (at least one) returns only string literals: each `return`,
    each Rust/Java match/switch arm and the Rust tail expression. A qualified call (`p.sort.column()`) resolves by
    name only, so for it Rust definitions must also declare `-> &'static str`, and common names never qualify."""
    ind = contexto.indice
    if nome in _NOMES_COMUNS or nome in _CONSTRUTORES:
        return False
    chave = ("funcao_literal", contexto.linguagem, nome, qualificada)
    if chave not in ind._resumos:
        defs = ind.defs(contexto.linguagem, nome)
        ok = bool(defs)
        for c, ini, _params, corpo in defs:
            linhas = ind.arquivos[c][1][ini:ini + len(corpo)]
            if qualificada and contexto.linguagem == "rust" and not re.search(r"->\s*&'static\s+str\b", linhas[0]):
                ok = False
            if qualificada and contexto.linguagem != "rust":
                ok = False
            retornos = _retornos(contexto.linguagem, corpo)
            if retornos is None:
                ok = False
                break
            valores = [re.sub(r"^.*?(?:\breturn\b|=>)", "", linhas[r]).strip().rstrip(",;").strip()
                       if re.search(r"\breturn\b|=>", linhas[r]) else linhas[r].strip().rstrip(",;").strip()
                       for r, _, _ in retornos]
            bracos = [mm.group("v") for l in linhas[1:] for mm in [re.search(r"(?:=>|->)\s*(?P<v>[^,\n]*?)\s*,?\s*$", l)]
                      if mm and re.search(r"\b(?:match|switch|case)\b|=>", l + " ".join(linhas))]
            if contexto.linguagem not in ("rust", "java"):
                bracos = []
            todos = [v for v in valores + bracos if v and v not in ("{", "}")]
            if not todos or not all(re.fullmatch(_LIT_STR, v) for v in todos):
                ok = False
        ind._resumos[chave] = ok
    return ind._resumos[chave]


def _instrucao_truncada(linhas: list[str], k: int) -> bool:
    """R-a: the statement starting at line k goes on past the 10-line join cap (or past 400 lines): the joined
    text is not the whole value, so nothing judged from it may be credited."""
    fim = _fim_da_instrucao(linhas, k)
    if fim - k < 10:
        return False
    texto, j = linhas[fim], fim
    while j + 1 < len(linhas) and j - k < 400:
        atual, proxima = texto.rstrip(), linhas[j + 1].strip()
        continua = (_saldo(texto) > 0 or atual.endswith(("+", "(", ",", "\\", "||", "&&", ":=", "=", "%"))
                    or proxima.startswith(("+", ".", "||", "%", '"', "'", "`", 'f"', "f'")))
        if not continua or not proxima:
            break
        texto, j = proxima, j + 1
    return j > fim


def _neutralizado_instrucao(neutros, sinks, contexto: _Contexto, i: int) -> bool:
    """P1a: a sink matched on a continuation line (`+ "..."`, `.call(`, a literal continuing a concatenation) is
    judged as its whole logical statement, from the statement's first line."""
    linha = contexto.linhas[i].lstrip()
    if i == 0 or not linha.startswith(("+", ".", "||", "%", '"', "'", "`", 'f"', "f'")):
        return _neutralizado(neutros, sinks, contexto, i)
    inicio = next((k for k in range(max(0, i - 10), i) if _fim_da_instrucao(contexto.linhas, k) >= i
                   and not contexto.linhas[k].lstrip().startswith(("+", ".", "||", "%", '"', "'", "`", 'f"', "f'"))),
                  None)
    if inicio is None:
        return _neutralizado(neutros, sinks, contexto, i)
    if _instrucao_truncada(contexto.linhas, inicio):
        return False  # R-a
    vista = contexto.instrucoes()
    return _neutralizado(neutros, sinks, vista, inicio)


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
# C7-3: `with Popen(["bash"], ...) as p:` binds p too (the header may span lines)
_POPEN_COM = re.compile(r"^(?P<r>\s*)(?:async\s+)?with\s+(?:subprocess\.)?Popen\(\s*\[\s*" + _INTERPRETADOR)
_COMO = re.compile(r"\)\s*as\s+(?P<v>[A-Za-z_]\w*)\s*:\s*(?:#.*)?$")
_NAO_LITERAL = r"(?![rbuRBU]{0,2}[\"'][^\"'\n]{0,400}[\"']\s*[,)]|\)|None\b)"


def _stdin_de_interpretador(linhas: list[str]) -> set[int]:
    """L1: `p = Popen(["bash"], stdin=PIPE)` (a literal shell/interpreter reading its program from stdin) and later,
    in the same function, `p.communicate(<non-literal>)` or `p.stdin.write(<non-literal>)`: 1-based sink lines."""
    sinks = set()
    for i, linha in enumerate(linhas):
        if "Popen" not in linha:
            continue
        instrucao = _instrucao(linhas, i)  # C7-3: a Black-formatted call spans lines
        m = _POPEN_INTERPRETADOR.match(instrucao)
        nome = m.group("v") if m else None
        if m is None:
            m = _POPEN_COM.match(instrucao)
            como = _COMO.search(instrucao) if m else None
            if como is None:
                continue
            nome = como.group("v")
        recuo = len(m.group("r").expandtabs())
        definicao = next((len(re.match(r"\s*", linhas[k]).group(0).expandtabs()) for k in range(i - 1, -1, -1)
                          if re.match(r"\s*(?:async\s+)?def\b", linhas[k])
                          and len(re.match(r"\s*", linhas[k]).group(0).expandtabs()) < recuo), -1)
        v = re.escape(nome)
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

    def instrucoes(self) -> "_Contexto":
        """P1a: the same file seen with each line's logical text extended to its whole statement (`+`/literal
        continuations included); built once per file, only for sinks found on continuation lines."""
        if "_instrucoes" not in self.__dict__:
            logicas = list(self.logicas)
            for k in range(len(self.linhas)):
                fim = _fim_da_instrucao(self.linhas, k)
                if fim > logicas[k][1]:
                    logicas[k] = (_instrucao(self.linhas, k), fim)
            if self.indice is not None:
                self.indice.gastar(len(self.linhas) // 8 + 1)
            self._instrucoes = _Contexto(self.linguagem, self.linhas, logicas, self.texto, self.lente, self.indice,
                                         self.codigo, self.caminho)
        return self._instrucoes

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


_PALAVRAS_SQL = frozenset(
    "SELECT FROM WHERE AND OR NOT NULL IS IN LIKE ILIKE ORDER BY GROUP HAVING LIMIT OFFSET INSERT INTO VALUES UPDATE SET "
    "DELETE JOIN LEFT RIGHT INNER OUTER ON AS ASC DESC DISTINCT BETWEEN EXISTS UNION ALL CASE WHEN THEN ELSE END "
    "RETURNING TRUE FALSE COUNT".split())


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
        if len(partes) == 1 and partes[0] in _PALAVRAS_SQL:  # C7-2: SQL text of a cut string fragment, not a name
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
        # C7-2: a name left in the argument counts only when proven a literal constant (any case)
        return (n.limpa is not None and n.limpa.search(argumento) is not None and argumento.strip() != ""
                and all(contexto.lente is not None and contexto.lente.id != "segredos"
                        and (_constante_literal(contexto, x) or (contexto.lente.id in _LENTES_P4
                                                                 and _definicao_literal(contexto, x, _EXPR_CONFIG) is not None))
                        and not _sombreado_ate(contexto, x, i)  # P4: or bound only from env/config reads
                        for x in _identificadores(argumento, n.limpa, True)))
    texto = _reduzir_papeis(contexto, _declaracao(contexto, i))
    alvo, args = _candidatos(texto, n.limpa)
    args = _com_receptores(contexto, texto, n.limpa, args)

    def direto(valor: str) -> bool:
        return (all(_controle_ok(contexto, c, valor, n.escopo, i) for c in n.controles)
                and not (n.veta is not None and contexto.busca(n.veta, valor, n.escopo, i)))

    def passa(valor: str) -> bool:
        if direto(valor) and not _url_mutada(contexto, valor, i):
            return True
        derivados, origens = contexto.apelidos(valor, i)
        if any(direto(y) for y in derivados if _derivado_estavel(contexto, y, valor, i)
               and _c8_derivado_ok(contexto, n, y, i)) \
                or bool(origens and all(direto(o) for o in origens) and _c8_origens_ok(contexto, valor, i)):
            return True
        # each argument may carry its own proof: a JSON control above, or a code-level guard/allowlist of its own
        return n.vincular == "todos" and contexto.lente is not None and contexto.indice is not None \
            and _protegido(contexto, valor, i)

    return bool(alvo and passa(alvo)) or bool(args and all(passa(v) for v in args))


def _com_receptores(contexto: _Contexto, texto: str, limpa: re.Pattern | None, args: list[str]) -> list[str]:
    """C7-2 (injection): when the statement has data names, the receivers of its calls feed the sink too
    (`base + request.getParameter("id")`); only a plain identifier bound solely to a database driver/handle is
    left out (a call chain never is)."""
    if contexto.lente is None or contexto.lente.id != "injecao":
        return args
    atribuicao = _ATRIBUICAO.match(texto)
    resto = texto[atribuicao.end():] if atribuicao else texto
    if not _identificadores(resto, limpa):
        return args
    return list(dict.fromkeys(args + [r for r in _identificadores(resto, limpa, True)
                                      if r not in args and not _receptor_handle(contexto, r)
                                      and not _qualificador(contexto, r)]))


_JAVA_LANG = frozenset("String Math Integer Long Short Byte Double Float Boolean Character Arrays Objects Collections "
                       "List Map Set Optional Stream Collectors System StringBuilder".split())
_GLOBAIS_TS = frozenset("JSON Math Object Number String Array Date Promise Buffer Reflect Symbol BigInt Boolean".split())


def _qualificador(contexto: _Contexto, nome: str) -> bool:
    """Item 2: `nome` is a package/module/class qualifier, not a value: a Go import name or alias, a Python
    `import x` / `from m import x` name, a TS default / namespace / named import, a Java imported or java.lang type,
    or a TS built-in namespace object (`JSON`, `Math`, ...)."""
    if "." in nome:
        return False
    arquivo = _do_arquivo(contexto)
    chave = ("qualificadores",)
    if chave not in arquivo._textos:
        nomes: set[str] = set()
        texto = "\n".join(arquivo.linhas)
        ling = contexto.linguagem
        if ling == "go":
            for m in re.finditer(r"^\s*(?:import\s+)?(?:(?P<a>[A-Za-z_]\w*)\s+)?\"(?P<p>[\w./-]+)\"\s*$", texto, re.M):
                nomes.add(m.group("a") or m.group("p").rsplit("/", 1)[-1])
        elif ling == "python":
            for m in re.finditer(r"^\s*import\s+([\w., ]+?)(?:\s+as\s+(\w+))?\s*$", texto, re.M):
                nomes.update([m.group(2)] if m.group(2) else [x.strip().split(".")[0] for x in m.group(1).split(",")])
            for m in re.finditer(r"^\s*from\s+[\w.]+\s+import\s+\(?([\w, \n]+?)\)?\s*$", texto, re.M):
                for parte in m.group(1).split(","):
                    partes = parte.split()
                    if partes:
                        nomes.add(partes[-1])
        elif ling == "typescript":
            nomes |= _GLOBAIS_TS
            for m in re.finditer(r"\bimport\s+(?:type\s+)?([^;\n]*?)\s+from\s+[\"']", texto):
                nomes.update(re.findall(r"(?:\*\s*as\s+|\bas\s+)?([A-Za-z_$][\w$]*)", re.sub(r"\b(?:\w+\s+as)\b", " ", m.group(1))))
        elif ling == "java":
            nomes |= _JAVA_LANG
            nomes.update(re.findall(r"^\s*import\s+(?:static\s+)?[\w.]*\.([A-Z]\w*)\s*;", texto, re.M))
        arquivo._textos[chave] = " ".join(sorted(nomes))
    return nome in arquivo._textos[chave].split()


_HANDLE_JAVA = frozenset({"Statement", "Connection", "JdbcTemplate", "EntityManager", "DataSource"})
_HANDLE_TS = frozenset({"Pool", "PoolClient", "Client", "Connection", "Database", "Knex", "Sequelize", "DataSource",
                        "EntityManager"})


def _receptor_handle(contexto: _Contexto, nome: str) -> bool:
    """C7-2: `nome` (optionally `this.`/`self.`) is bound, everywhere in its file, only to a database handle:
    Java a field/param/local typed Statement/Connection/JdbcTemplate/EntityManager/DataSource or assigned from
    `.createStatement()`/`.getConnection(..)`; Python the result of `x.cursor()` or `sqlite3.connect(..)` (never a
    parameter); Go a `*sql.DB`/`*sql.Tx`/`*sql.Conn`; TypeScript (extension) a param/field annotated with a driver
    type (`pool: Pool`). Anything else (call chains included) is not a handle."""
    if contexto.linguagem == "go":
        campo = re.fullmatch(r"[A-Za-z_]\w*\.([A-Za-z_]\w*)", nome)
        if campo:  # Item 2: a struct field statically typed *sql.DB/Tx/Conn (the compiler keeps every binding so)
            tipos = {t for l in _do_arquivo(contexto).codigo
                     for t in re.findall(r"^\s*" + re.escape(campo.group(1)) + r"\s+(\*?[\w.]+)\s*(?:`[^`\n]*`)?\s*(?://.*)?$|"
                                         r"\{\s*" + re.escape(campo.group(1)) + r"\s+(\*?[\w.]+)\s*\}", l) for t in t if t}
            return bool(tipos) and tipos <= {"*sql.DB", "*sql.Tx", "*sql.Conn"}
    m = re.fullmatch(r"(?:(?:this|self)\.)?([A-Za-z_]\w*)", nome)
    if m is None or contexto.linguagem not in ("java", "python", "go", "typescript"):
        return False
    h = m.group(1)
    arquivo = _do_arquivo(contexto)
    chave = ("receptor_handle", h)
    if chave in arquivo._buscas:
        return arquivo._buscas[chave]
    if arquivo.indice is not None:
        arquivo.indice.gastar(len(arquivo.codigo) // 8 + 1)
    arquivo._buscas[chave] = _so_handle(contexto.linguagem, arquivo.codigo, h)
    return arquivo._buscas[chave]


def _so_handle(linguagem: str, codigo: list[str], h: str) -> bool:
    n = re.escape(h)
    palavra = re.compile(r"(?<![\w$])" + n + r"(?![\w$])")
    handle_java = "|".join(sorted(_HANDLE_JAVA))
    ligacoes = 0
    for linha in codigo:
        if not palavra.search(linha):
            continue
        if linguagem == "java":
            tipos = [t.rsplit(".", 1)[-1] for t in re.findall(
                r"(?<![\w.$])([A-Za-z_][\w.]*)(?:<[^<>\n]{0,80}>)?(?:\[\])*\s+" + n + r"\s*(?=[,);=:])", linha)]
            if any(t not in _HANDLE_JAVA for t in tipos):
                return False
            ligacoes += len(tipos)
            if not tipos:
                atrib = re.search(r"(?<![\w$.])(?:this\.)?" + n + r"\s*=(?!=)\s*([^;\n]*)", linha)
                if atrib:
                    if not re.match(r"[\w.]+\.(?:createStatement|getConnection)\(", atrib.group(1).strip()):
                        return False
                    ligacoes += 1
                elif _reatribui(linha, h):
                    return False
        elif linguagem == "python":
            if re.search(r"\bdef\s+\w+\s*\(|\blambda\b|\bglobal\b|\bnonlocal\b", linha):
                return False
            if re.search(r"(?:\.cursor\(\s*\)|\bsqlite3\.connect\([^()\n]{0,200}\))\s+as\s+" + n + r"\b", linha) or re.match(
                    r"\s*(?:self\.)?" + n + r"\s*=\s*(?:[\w.]+\.cursor\(\s*\)|sqlite3\.connect\([^()\n]{0,200}\))\s*$", linha):
                ligacoes += 1
            elif _reatribui(linha, h):
                return False
        elif linguagem == "typescript":  # extension: annotated like the Java typed handles, never otherwise bound
            tipos = re.findall(r"(?<![\w.$])" + n + r"\s*\??\s*:\s*([\w.]+)", linha)
            if any(t.rsplit(".", 1)[-1] not in _HANDLE_TS for t in tipos):
                return False
            novo = re.match(r"\s*(?:export\s+)?const\s+" + n + r"\s*=\s*new\s+(?:[\w$]+\.)?(\w+)\(", linha)
            if not tipos and novo and novo.group(1) in _HANDLE_TS:
                ligacoes += 1  # C3 (extension): a const bound once to `new Pool(..)` of a driver type
                continue
            if not tipos and _reatribui(linha, h):
                return False
            ligacoes += len(tipos)
        else:  # go: only typed declarations; any other binding (`:=`, `=`, tuple) is not a handle
            tipos = re.findall(r"(?<![\w.$])" + n + r"\s+(\*?[\w.\[\]]+)", linha)
            if any(t not in ("*sql.DB", "*sql.Tx", "*sql.Conn") for t in tipos):
                return False
            if not tipos and _reatribui(linha, h):
                return False
            ligacoes += len(tipos)
    return ligacoes > 0


# Cycle 9 (x2): a basename value may still be ".." (the parent directory). On a delete / write / move sink, the
# lenses.json controls crediting an unchecked basename binding (TS `path.basename`, Java `FilenameUtils.getName` /
# `getFileName().toString()`, Go `filepath.Base`) are dropped; a basename behind a ".." exclusion is still credited
# by the cycle-8 kinds (`_gb_variavel`, `_c8_nome`). Read sinks keep the old credit (kept control probes).
_SINK_DESTRUTIVO = re.compile(
    r"(?:\b(?:rmSync|rm|unlink|unlinkSync|rmdir|rmdirSync|writeFile|writeFileSync|appendFile|appendFileSync|"
    r"createWriteStream|rename|renameSync|copyFile|copyFileSync|rmtree|remove|removedirs|write_text|write_bytes|"
    r"RemoveAll|Remove|WriteFile|OpenFile|Rename|deleteRecursively|deleteIfExists|delete|forceDelete|"
    r"deleteDirectory|writeString|newOutputStream|remove_dir_all|remove_file)\s*\(|\bos\.(?:replace|Create)\s*\("
    r"|\bFiles\.(?:write|move|copy)\s*\(|\bnew\s+(?:FileOutputStream|FileWriter|PrintWriter)\s*\("
    r"|\b(?:fs::write|File::create)\s*\()")
_BASENAME_EM_CONTROLE = (
    "path\\.basename\\(|", "|(?:\\b@v@\\s*=\\s*path\\.basename\\()",
    "\\b@v@\\s*=\\s*(?:FilenameUtils\\.getName\\(|[^;\\n]{0,120}\\.getFileName\\(\\)\\.toString\\(\\))|",
    "FilenameUtils\\.getName\\(|", "|[^;\\n]{0,120}\\.getFileName\\(\\)\\.toString\\(\\)",
    "|\\b@v@\\s*:?=\\s*filepath\\.Base\\(")


@lru_cache(maxsize=256)
def _sem_basename(n: Neutralizador) -> Neutralizador:
    controles = []
    for c in n.controles:
        for trecho in _BASENAME_EM_CONTROLE:
            c = c.replace(trecho, "")
        controles.append(c)
    return n if tuple(controles) == n.controles else replace(n, controles=tuple(controles))


def _neutralizado(neutros, sinks, contexto: _Contexto, i: int) -> bool:
    linha, logica = contexto.linhas[i], contexto.logicas[i][0]
    if contexto.lente is not None and contexto.lente.id == "injecao" and _shell_validado(contexto, i):
        return True  # C4/C5: every value spliced into the shell text is constant, unsigned or format-checked
    if contexto.lente is not None and contexto.lente.id in _LENTES_FAIXA and _argumentos_confiaveis(sinks, contexto, i):
        return True  # whole-argument: every argument of every sink call is built only from trusted parts
    if contexto.lente is not None and contexto.lente.id == "injecao" and _consulta_de_constante(sinks, contexto, i):
        return True  # C6/X1: the query text is a class/module-level literal constant
    if _SHELL_DINAMICO.search(logica):
        return False
    shell = contexto.lente is not None and contexto.lente.id == "injecao" and _shell_texto(contexto.linguagem, logica)
    if contexto.lente is not None and contexto.lente.id == "caminho" and _SINK_DESTRUTIVO.search(logica):
        neutros = tuple(_sem_basename(n) for n in neutros)  # cycle 9 (x2)
    for n in neutros:
        if shell and n.vincular != "nenhum":
            continue
        m = n.sink.search(linha) or n.sink.search(logica)
        if not m:
            continue
        if m.group(0).endswith("\x60") and contexto.lente is not None and contexto.lente.id == "injecao" and \
                _interpolacao_crua(linha[m.start():]):
            continue  # Prisma line scope: a raw fragment spliced into the tagged template is not parametrized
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
        self._palavras: dict[str, frozenset[str]] | None = None

    def com_palavra(self, nome: str) -> frozenset[str]:
        """C7-1: files whose raw text contains `nome` as a whole `[\\w$]` token. Blanking only turns characters
        into spaces, so a file where `nome` is not a token cannot define, mention or rebind it. Built once."""
        if self._palavras is None:
            palavras: dict[str, set[str]] = {}
            for c, (_, linhas) in self.arquivos.items():
                self.gastar(len(linhas) // 8 + 1)
                for w in set(re.findall(r"[\w$]+", "\n".join(linhas))):
                    palavras.setdefault(w, set()).add(c)
            self._palavras = {w: frozenset(cs) for w, cs in palavras.items()}
        return self._palavras.get(nome, frozenset())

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
            for c, (ling, linhas) in self.arquivos.items():
                padrao = _APELIDOS.get(ling)
                if padrao:
                    # C7-1: a file without the definition's required literals defines no alias (blanking only
                    # turns characters into spaces), so it is not blanked for this
                    if not _pode_casar((padrao,), "\n".join(linhas)):
                        self.gastar(len(linhas) // 8 + 1)
                        continue
                    self._apelidos.setdefault(ling, set()).update(
                        m.group("a") for m in map(padrao.search, self.codigo(c)) if m)
        return frozenset(self._apelidos.get(linguagem, ()))

    def _constantes(self, caminho: str | None) -> set[str]:
        """Names defined in file `caminho` that could be an allowlist or a regex constant and are bound exactly
        once in all files, never mutated, never passed or aliased as a bare value. C7-1: per-name results are
        cached; only files whose text contains one of the names are blanked and scanned (a line can only change a
        name's count when it mentions it)."""
        if self._contagem is None:
            self._contagem, self._candidatos = {}, {}
        if caminho not in self._candidatos:
            candidatos = set()
            if caminho in self.arquivos:
                codigo = self.codigo(caminho)
                self.gastar(len(codigo))
                candidatos.update(m.group("n") for m in map(_DEFINICAO_LISTA.match, codigo)
                                  if m and _NOME_LISTA.fullmatch(m.group("n")))
                candidatos.update(m.group("n") for m in map(_DEF_REGEX.match, codigo) if m)
            self._candidatos[caminho] = frozenset(candidatos)
        candidatos = self._candidatos[caminho]
        novos = sorted(candidatos - self._contagem.keys())
        if novos:
            contagem, excluidos = {}, set()
            mencao = re.compile(r"(?<![\w$])(?:" + "|".join(map(re.escape, novos)) + r")(?![\w$])")
            arquivos = frozenset().union(*map(self.com_palavra, novos))
            for c in (c for c in self.arquivos if c in arquivos):
                if self.esgotado():
                    contagem, excluidos = {}, set()
                    break
                codigo = self.codigo(c)
                self.gastar(len(codigo))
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
            for n in novos:
                self._contagem[n] = contagem.get(n) == 1 and n not in excluidos
        return {n for n in candidatos if self._contagem[n]}

    def listas(self, caminho: str | None = None) -> str:
        """Regex of the constant collections of file `caminho` that are immutable, built only from literals, bound
        once and never mutated or passed on (keyed by file: a name in another file or language never counts)."""
        if self._listas is None:
            self._listas = {}
        if caminho not in self._listas:
            nomes, constantes = set(), self._constantes(caminho)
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
            constantes, ancoradas, corpos = self._constantes(caminho), set(), set()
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
            self._defs, self._defs_prontas, self._defs_por_arquivo = {}, {}, set()
        # C7-1: only files where `nome` is a token can define it; each file is indexed (and charged) once
        ordem = {c: k for k, c in enumerate(self.arquivos)}
        for c in sorted(self.com_palavra(nome) - self._defs_por_arquivo, key=ordem.__getitem__):
            ling, linhas = self.arquivos[c]
            self._defs_por_arquivo.add(c)
            if ling == CONFIG:  # test files are indexed for same-file calls only (see resumo)
                continue
            self.gasto += len(linhas)
            if self.esgotado():  # an incomplete index could hide a second candidate: report none at all
                self._defs, self._defs_prontas = {}, {}
                self._defs_por_arquivo = set(self.arquivos)
                break
            codigo = self.codigo(c)
            testes = [(j, _fim_chaves(codigo, j)) for j in range(len(codigo) - 1)
                      if re.search(r"#\[cfg\(test\)\]", linhas[j])] if ling == "rust" else []
            for nome_, ini, fim in (f for f in self.funcoes(c) if len(f[0]) >= 3):
                if any(a <= ini <= b for a, b in testes):
                    continue
                self._defs.setdefault((ling, nome_), []).append((c, ini, fim))
        chave = (linguagem, nome)
        if chave not in self._defs_prontas:
            self._defs_prontas[chave] = [(c, ini, _parametros(linguagem, self.codigo(c), ini, nome),
                                          self.codigo(c)[ini:fim + 1])
                                         for c, ini, fim in sorted(self._defs.get(chave, []), key=lambda d: (ordem[d[0]], d[1]))]
        return self._defs_prontas[chave]

    def citado_fora(self, nome: str, caminho: str) -> bool:
        """`nome` occurs (as a whole word) in some analysed file other than `caminho`."""
        chave = ("citado", nome)
        if chave not in self._resumos:
            ref = re.compile(r"(?<![\w$])" + re.escape(nome) + r"(?![\w$])")
            self.gastar(sum(len(linhas) for _, linhas in self.arquivos.values()) // 8)
            self._resumos[chave] = frozenset(c for c in self.arquivos if c in self.com_palavra(nome)
                                             and ref.search("\n".join(self.codigo(c))))
        return bool(self._resumos[chave] - {caminho})

    def atributo_religado(self, nome: str) -> bool:
        """Some analysed file rebinds `x.nome = ...`."""
        chave = ("religado", nome)
        if chave not in self._resumos:
            rebind = re.compile(r"\.\s*" + re.escape(nome) + r"\s*=(?!=)")
            self.gastar(sum(len(linhas) for _, linhas in self.arquivos.values()) // 8)
            self._resumos[chave] = any(rebind.search("\n".join(self.codigo(c))) for c in self.arquivos
                                       if c in self.com_palavra(nome))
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
                achadas.append((i, _c8_fim_anonima(codigo, i, m.start())))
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
    "java": (r"!\s*@v@(?P<c>\.(?:getCanonicalPath|getCanonicalFile|toRealPath)\(\))?(?P<n>\.normalize\(\))?\.startsWith\((?P<a>.*)\)", None),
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
    chaves_extra += _chaves_de_ambiente(contexto)  # P13 (cycle 8): a module key bound once from env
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
    if lente_id == "desserializacao" and _mac_antes(contexto, valor, k, ultima):  # D1a/P13 (cycle 8)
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
    normalizado = canonico or bool(contido.groupdict().get("n")) or _normalizado(contexto, ultima)
    if textual is None:  # java: String unless the value is a Path; python: str.startswith vs Path
        textual = canonico or (ling == "java" and ultima is not None and (
            ".getCanonicalPath()" in contexto.logicas[ultima][0]
            # integration (x2 java-string-startswith): a String value (`String p = ...toString()`) has a
            # character-prefix startsWith, so "/srv/files2" passes a "/srv/files" check
            or re.search(r"\bString\s+" + v + r"\s*=|\.toString\(\)\s*;?\s*$", contexto.logicas[ultima][0]))) \
            or (ling == "python" and contido.group("m") == "startswith")
    return normalizado and (not textual or bool(_SEPARADOR.search(contido.group("a")))) \
        and _contido_base_ok(contexto, contido.group("a"), ultima)


# integration round 5 (skeptic Fix 1): the prefix argument of a containment check must be a trusted base
_CONTIDO_SUFIXO = re.compile(
    r"(?:\s*\+\s*(?:File\.separator|os\.sep|path\.sep|string\(\s*(?:os|filepath)\.(?:PathSeparator|Separator)\s*\)"
    r"|\"/\"|'/'|`/`)|\s*\.\s*(?:toString|getCanonicalPath|getCanonicalFile|toRealPath|normalize|toAbsolutePath|"
    r"as_path|canonicalize|resolve|absolute)\(\s*\)(?:\?|\.unwrap\(\))?)$")
_CONTIDO_EMBRULHO = re.compile(
    r"(?:os\.path\.(?:realpath|abspath|normpath)|(?:filepath|path)\.(?:Clean|resolve|normalize)|Paths\.get|Path\.of|"
    r"(?:pathlib\.)?Path|(?:std::path::)?(?:Path::new|PathBuf::from)|(?:std::)?fs::canonicalize|fs\.realpathSync|str)"
    r"\(\s*&?(?P<b>[^(),]+?)\s*\)(?:\?|\.ok\(\)\?|\.unwrap\(\))?")
_CONTIDO_RECEPTOR = re.compile(
    r"(?:(?:Paths\.get|Path\.of|(?:std::path::)?(?:Path::new|PathBuf::from)|(?:pathlib\.)?Path)\(\s*&?(?P<w>[\w.]+)\s*\)"
    r"|(?<![\w.$:])(?P<r>[A-Za-z_][\w]*(?:\.[A-Za-z_]\w*)*))\s*\.\s*(?:join|resolve)\(")


def _contido_base_crua(a: str) -> str:
    """The base expression of a prefix argument: separators, canonicalizing suffixes and path wrappers removed."""
    b = a.strip()
    for _ in range(6):
        anterior = b
        b = _CONTIDO_SUFIXO.sub("", b.strip()).strip().lstrip("&").strip()
        m = _CONTIDO_EMBRULHO.fullmatch(b)
        if m:
            b = m.group("b").strip()
        if b == anterior:
            break
    return b


def _contido_bases_da_juncao(contexto: _Contexto, ultima: int | None) -> set:
    """Base expressions joined on the value's binding line (one hop through a plain name bound just before)."""
    if ultima is None:
        return set()
    linhas = [ultima]
    texto = contexto.logicas[ultima][0]
    rhs = texto[texto.find("=") + 1:] if "=" in texto else texto
    ini, _, proprio = _escopo(contexto, ultima)
    if proprio:
        for w in set(re.findall(r"(?<![\w.$])([a-z_]\w*)(?![\w$(])", _sem_textos(rhs))):
            k = _ultima_atribuicao(contexto, w, ini, ultima)
            if k is not None and k != ultima:
                linhas.append(k)
    bases = set()
    for k in linhas:
        t = contexto.logicas[k][0]
        bases.update(_BASE_DE_JUNCAO.findall(t))
        for m in _CONTIDO_RECEPTOR.finditer(t):
            r = m.group("w") or m.group("r")
            if r not in ("os.path", "path", "filepath", "path.posix", "std::path", "fs"):
                bases.add(r)
    return {b.lstrip("&").strip() for b in bases}


def _contido_base_ok(contexto: _Contexto, a: str, ultima: int | None, local: bool = True) -> bool:
    b = _contido_base_crua(a)
    if local and ultima is not None and re.fullmatch(r"[A-Za-z_]\w*", b):
        # a local bound once at top level before the join to a trusted base (`base = DESTINO.getCanonicalPath()`,
        # `let root = fs::canonicalize(DATA_ROOT)?`)
        ini, _, proprio = _escopo(contexto, ultima)
        k = _ultima_atribuicao(contexto, b, ini, ultima) if proprio else None
        if k is not None and k != ultima and _no_topo(contexto, k, ultima):
            m = re.match(r"\s*(?:(?:let|const|var|final|String|File|Path|auto)\s+)?(?:mut\s+)?" + re.escape(b)
                         + r"\s*(?::\s*[^=\n]{1,40}?)?\s*:?=\s*(?P<e>.+?)\s*;?\s*$", contexto.logicas[k][0])
            if m and _contido_base_ok(contexto, m.group("e"), ultima, False):
                return True
    lit = re.fullmatch(r"\"([^\"\n]*)\"|'([^'\n]*)'", b)
    if lit:
        return bool((lit.group(1) or lit.group(2) or "").strip("/\\. "))  # never the root ("/") or ""
    if not re.fullmatch(r"(?:(?:self|this)\.)?[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*", b):
        return False
    if b in _contido_bases_da_juncao(contexto, ultima):
        return True
    k = ultima if ultima is not None else 0
    return (_base_constante(contexto, b) or _base_de_config(contexto, b) or _c8_campo(contexto, b, k)
            or _constante_de_local(contexto, b))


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
    ligacoes = _c8_ligacoes(contexto, nome)  # cycle 8: memoized per file view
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
        if _mascara_cache(contexto, m.group("f")):  # cycle 7b budget: indexed, memoized K12 lookup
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
    return all(_rhs_sql_seguro(contexto, valor, k, rhs, profundidade, sink) for k, rhs in escritas)


def _rhs_sql_seguro(contexto: _Contexto, valor: str, k: int, rhs: str, profundidade: int, sink: int) -> bool:
    """One write of a query builder: only literals, placeholders, allowlisted names and composed builders."""
    if contexto.lente is not None and contexto.lente.id == "injecao":
        rhs = _sem_funcoes_literais(contexto, rhs)  # C1/C3: literal-only calls, literal choices, placeholder lists
    listas = [x for m in _JUNCAO_SQL.finditer(rhs) for x in m.groups() if x]
    for x in listas:
        if x != valor and not (profundidade and _sql_composta(contexto, x, k, profundidade - 1, sink)):
            return False
    rhs = _sem_consultas_constantes(contexto, rhs, k)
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
            if contexto.lente.id in _LENTES_P4 and not _sombreado_ate(contexto, x, j) and (
                    _definicao_literal(contexto, x, _EXPR_CONFIG) is not None or _campo_de_config(contexto, x)
                    or _campo_estrutural_de_config(contexto, x)):
                return True  # P4: a constant or field bound only from env/config reads (operator data)
            if contexto.lente.id in _LENTES_FAIXA and (_faixa_literal(contexto, x, j) or _mapa_lido(contexto, x, j)):
                return True  # C1/G-B: the value is one of a finite set of literals (every lens but segredos)
            if contexto.lente.id in _LENTES_P4 and _inteiro_tipado(contexto, x, j):
                return True  # a statically integer-typed value cannot carry path/URL text
            if contexto.lente.id == "ssrf_xxe_redirect" and _guarda_de_host(contexto, x, j):
                return True  # the URL's parsed host is checked against a literal allowlist, with exit
            if contexto.lente.id == "injecao" and _guarda_de_caracteres(contexto, x, j):
                return True  # C5: an allowed-character predicate with exit dominates the use
            if contexto.lente.id == "injecao" and _ajudante_validado(contexto, x, j):
                return True  # C4/C5: returned by a helper that format-checks its input and fails otherwise
            if contexto.lente.id != "segredos" and (_atributo_de_classe_literal(contexto, x)
                                                    or _atributo_de_instancia_literal(contexto, x)):
                return True  # FA2: a class attribute bound only to a literal, never rebound
            if contexto.lente.id == "caminho" and _constante_de_local(contexto, x) and not _sombreado_ate(contexto, x, j):
                return True  # FA1: a module constant derived only from the source file's location
            if contexto.lente.id != "segredos" and _constante_literal(contexto, x) \
                    and not _sombreado_ate(contexto, x, j):
                return True  # M2a (for the secrets lens a literal constant is the finding itself)
            if _ga_ajudante(contexto, x, j):
                return True  # G-A (ciclo 8): checked result of an analysed helper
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
                confiavel = _sem_valores_confiaveis(contexto, direita, k)
                if confiavel != direita:  # G-B/D/E: literal-map reads, principal/entity ids and config carry no data
                    direita = confiavel
                    juntos = _nomes_de_dados(_JUNTA_CAMINHO.sub("(", direita))  # a join of trusted parts is trusted
                    if juntos is not None and all(x != valor and proprio(x, k) for x in juntos):
                        resultado = True
                if contexto.lente.id in _LENTES_P4 and _LEITURA_CONFIG.search(direita):
                    # P4: env/config reads are operator data; with only those (and literals) the value is credited
                    direita = _sem_config(direita, contexto, k)
                    if _nomes_de_dados(direita) == []:
                        resultado = True
                origens = _nomes_de_dados(direita)
                origens = [x for x in origens or () if x != valor]
                resultado = resultado or (bool(origens) and all(proprio(o, k) or _reverso(contexto, o, k) for o in origens))
        if not resultado:  # cycle 8: a Java try-with-resources stream over a proven buffer
            resultado = _recurso_java(contexto, valor, i)
        if not resultado:
            resultado = _reverso(contexto, valor, i)
        contexto._buscas[memo] = resultado
    return contexto._buscas[memo]


_CONST_LITERAL = {
    "rust": r"^\s*(?:pub(?:\([^)\n]*\))?\s+)?(?:const|static)\s+(?!mut\b)@n@\s*:\s*[&'\w\s]{1,30}=\s*@lit@\s*;\s*$",
    "go": r"^\s*(?:const\s+)?@n@(?:\s+\w+)?\s*=\s*@lit@\s*$",
    "java": r"^\s*(?:(?:private|public|protected|static|final)\s+){2,4}(?:String|int|long)\s+@n@\s*=\s*@lit@\s*;\s*$",
    "typescript": r"^\s*(?:export\s+)?const\s+@n@\s*(?::\s*\w+\s*)?=\s*@lit@\s*;?\s*$",
    # C7-2: a module-level (column 0) name bound to a str/int literal; also never rebound from any analysed file
    # (`global`, `setattr`, `mod.NAME =`): the value is an immutable literal, not a mutable container
    "python": r"^@n@\s*(?::\s*(?:str|int|Final(?:\[\w+\])?)\s*)?=\s*@lit@\s*(?:#.*)?$",
}
_LIT = r"(?:\"[^\"\\\n]*\"|'[^'\\\n]*'|\x60[^\x60$\\\n]*\x60|-?\d+)"


def _constante_literal(contexto: _Contexto, nome: str) -> bool:
    """M2a: a name bound exactly once in its file, at top level, to one string/number literal, by a binding the
    language makes immutable (Rust const / static without mut, Go const, Java static final String/int/long, TS
    const). C7-2: Python module-level literal names, never rebound in any analysed file."""
    return _definicao_literal(contexto, nome) is not None


# P4 credits path/URL targets only: an env value spliced into SQL text stays judged (CETICO_3E "1-getenv")
_LENTES_P4 = frozenset({"caminho", "ssrf_xxe_redirect"})
_LIT_CFG = r"(?:\"[^\"\\\n]*\"|'[^'\\\n]*'|-?\d+)"
_LEITURA_CONFIG = re.compile(  # P4: env / framework config reads (operator data, never request data)
    r"\bprocess\.env(?:\.[A-Za-z_]\w*|\[\s*[\"'][\w.-]+[\"']\s*\])"
    r"|\bos\.environ(?:\[\s*[\"'][\w.-]+[\"']\s*\]|\.get\(\s*[\"'][\w.-]+[\"']\s*(?:,\s*" + _LIT_CFG + r"\s*)?\))"
    r"|\bos\.getenv\(\s*[\"'][\w.-]+[\"']\s*(?:,\s*" + _LIT_CFG + r"\s*)?\)"
    r"|\bSystem\.getenv\(\s*\"[\w.-]+\"\s*\)|\bos\.Getenv\(\s*\"[\w.-]+\"\s*\)"
    r"|\b(?:std::)?env::var\(\s*\"[\w.-]+\"\s*\)(?:\.unwrap(?:_or(?:_default)?\(\s*(?:" + _LIT_CFG
    + r"(?:\.to_string\(\))?|String::from\(\s*\"[^\"\n]*\"\s*\))?\s*\))?|\?|\.expect\(\s*\"[^\"\n]*\"\s*\))?"
    r"|\b(?:current_)?app\.config\[\s*[\"'][\w.-]+[\"']\s*\]|\bsettings\.[A-Z][A-Z0-9_]*\b")
_EXPR_CONFIG = (r"(?:(?:" + _LEITURA_CONFIG.pattern + r")(?:\s*(?:\?\?|\|\||\bor\b)\s*(?:" + _LIT_CFG + r"|"
                + _LEITURA_CONFIG.pattern + r")){0,3})")


def _sem_config(texto: str, contexto: _Contexto | None = None, i: int | None = None) -> str:
    """P4: env/config reads replaced by `""`. Cycle 9, with a context: not a key the analysed files of the language
    write from request data (`_chaves_escritas`), nor `settings.X` where `settings` is a parameter or local of the
    file (`_sombreado_ate`: a request-bound settings model)."""
    if contexto is None or contexto.indice is None:
        return _LEITURA_CONFIG.sub('""', texto)
    escritas = _chaves_escritas(contexto)

    def troca(m: re.Match) -> str:
        if escritas and (_chave_lida(m.group(0)) in escritas or "*" in escritas):
            return m.group(0)
        if m.group(0).startswith("settings.") and _sombreado_ate(contexto, "settings", i or 0):
            return m.group(0)
        return '""'
    return _LEITURA_CONFIG.sub(troca, texto)


def _chave_lida(leitura: str) -> str:
    m = re.search(r"[\"']([\w.-]+)[\"']", leitura) or re.search(r"\.([A-Za-z_]\w*)\s*$", leitura)
    return m.group(1) if m else ""


_ESCRITA_CONFIG = re.compile(  # cycle 9: writes of one config/env key, then the written value
    r"(?:\b(?:current_)?app\.config|\bos\.environ)\[\s*[\"'](?P<k1>[\w.-]+)[\"']\s*\]\s*=(?![=>])(?P<v1>.*)"
    r"|\bprocess\.env(?:\.(?P<k2>[A-Za-z_]\w*)|\[\s*[\"'](?P<k3>[\w.-]+)[\"']\s*\])\s*=(?![=>])(?P<v2>.*)"
    r"|(?<![\w.])settings\.(?P<k4>[A-Z][A-Z0-9_]*)\s*=(?![=>])(?P<v3>.*)"
    r"|(?:\b(?:current_)?app\.config\.setdefault|\bos\.environ\.setdefault|\bos\.putenv|\bos\.Setenv"
    r"|\b(?:std::)?env::set_var)\(\s*[\"'](?P<k5>[\w.-]+)[\"']\s*,(?P<v4>.*)")
_ATUALIZA_CONFIG = re.compile(r"(?:\b(?:current_)?app\.config|\bos\.environ)\.update\(")


def _chaves_escritas(contexto: _Contexto) -> frozenset[str]:
    """Cycle 9 (G-E): config/env keys some analysed file of the language writes with request data
    (`_valor_da_requisicao`: direct, or through a local): `app.config[K] =`, `.update(K=..)` / `.update({"K": ..})`,
    `setdefault`, `os.environ[K] =`, `os.putenv`/`os.Setenv`/`env::set_var`, `process.env.K =`, `settings.K =`.
    An `.update(..)` of an opaque mapping built from request data writes every key ("*"). Memoized per language."""
    ind = contexto.indice
    chave = ("chaves_escritas", contexto.linguagem)
    if chave not in ind._resumos:
        escritas = set()
        for c, (l, linhas) in sorted(ind.arquivos.items()):
            if l != contexto.linguagem or not re.search(r"config|environ|process\.env|settings\.|env::set_var|Setenv|putenv",
                                                       "\n".join(linhas)):
                continue
            codigo = ind.codigo(c)
            ind.gastar(len(codigo) // 8 + 1)
            arquivo = None
            for k, linha in enumerate(linhas):
                m, u = _ESCRITA_CONFIG.search(linha), _ATUALIZA_CONFIG.search(linha)
                if m is None and u is None:
                    continue
                arquivo = arquivo or (_ctx_arquivo(contexto, c) if c != contexto.caminho else _do_arquivo(contexto))
                instrucao = _instrucao(linhas, k)
                if m is not None:
                    k_ = next(g for g in (m.group("k1"), m.group("k2"), m.group("k3"), m.group("k4"), m.group("k5")) if g)
                    if _valor_da_requisicao(arquivo, instrucao, k):
                        escritas.add(k_)
                    continue
                corpo = instrucao[instrucao.find("(", _ATUALIZA_CONFIG.search(instrucao).start()):]
                corpo = corpo[:_fim_chamada(corpo)]
                for a in _argumentos(corpo):
                    par = re.match(r"\s*(?P<k>[A-Za-z_]\w*)\s*=(?!=)", a)
                    if _valor_da_requisicao(arquivo, a, k):
                        escritas.add(par.group("k") if par else "*")  # a mapping argument: any of its keys
        ind._resumos[chave] = frozenset(escritas)
    return ind._resumos[chave]


def _campo_religado_indireto(ind, linguagem: str, campo: str) -> bool:
    """Integration round 5 (skeptic Fix 3): a write the `.f =` scans miss: `setattr(.., "f", ..)`, any `__dict__`
    use, a bulk write on the instance (`setattr(self, ..)`, `Object.assign(this, ..)`, `vars(self).update`), or a
    tuple/destructuring target holding `self.f` / `this.f` (`self.f, self.n = a, b`)."""
    nome = re.escape(campo)
    alvo = r"(?:self|this)\s*\.\s*" + nome + r"(?![\w$])"
    item = r"(?:[\w.$*]+|" + alvo + r")"
    tupla = re.compile(r"^\s*[(\[]?\s*(?:" + item + r"\s*,\s*)+" + item + r"\s*,?\s*[)\]]?\s*=(?![=>])")
    setattr_ = re.compile(r"\bsetattr\s*\([^\n]*[\"']" + nome + r"[\"']"
                          r"|\bsetattr\s*\(\s*(?:self|cls|this)\b|\bObject\.assign\(\s*this\b|\bvars\s*\(\s*self\s*\)")
    for c in sorted(set(ind.com_palavra(campo)) | set(ind.com_palavra("__dict__"))):
        if ind.arquivos[c][0] != linguagem:
            continue
        for linha in ind.codigo(c):
            if "__dict__" in linha or setattr_.search(linha) or (tupla.search(linha) and re.search(alvo, linha.split("=")[0])):
                return True
    return False


def _campo_de_config(contexto: _Contexto, x: str) -> bool:
    """P4: `self.x`/`this.x` whose every assignment in the analysed files of the language is an env/config read
    (a constructor parameter default earns nothing: the field is assigned from the parameter)."""
    m = re.fullmatch(r"(?:self|this)\.([A-Za-z_]\w*)", x)
    if m is None or contexto.indice is None:
        return False
    chave = ("campo_config", contexto.linguagem, m.group(1))
    ind = contexto.indice
    if chave not in ind._resumos:
        atrib = re.compile(r"(?<![\w$])(?:self|this)\s*\.\s*" + re.escape(m.group(1)) + r"\s*(?:[-+*/%|&^]|\?\?|\|\||//)?=(?![=>])(.*)")
        outra = re.compile(r"\.\s*" + re.escape(m.group(1)) + r"\s*(?:[-+*/%|&^]|\?\?|\|\||//)?=(?![=>])")
        ok, visto = not _campo_religado_indireto(ind, contexto.linguagem, m.group(1)), False
        for c in sorted(ind.com_palavra(m.group(1))):
            if ind.arquivos[c][0] != contexto.linguagem:
                continue
            for k, linha in enumerate(ind.codigo(c)):
                a = atrib.search(linha)
                if a:
                    visto = True
                    resto = _instrucao(ind.arquivos[c][1], k)
                    resto = resto[resto.find("=", a.start()) + 1:].strip().rstrip(";")
                    if not (_LEITURA_CONFIG.search(resto) and _nomes_de_dados(_sem_config(resto)) == []):
                        ok = False
                elif outra.search(linha):
                    ok = False  # rebound through another receiver
        ind._resumos[chave] = ok and visto
    return ind._resumos[chave]


def _definicao_literal(contexto: _Contexto, nome: str, lit: str | None = None) -> tuple[_Contexto, str] | None:
    """Shared 'trusted base' predicate (literal constants); keep name and signature stable.
    (defining file view, defined name) of a proven literal constant: in the file itself (M2a), or (item 5)
    imported from an analysed file that binds it immutably to a literal (TS named import, Python `from m import`,
    Java static import, Go `pkg.Name`, Rust `use crate::m::NAME`). Never rebound: TS/Java/Go/Rust bindings are
    immutable, and the Python form checks every analysed file."""
    forma = _CONST_LITERAL.get(contexto.linguagem)
    if forma is None:
        return None
    if lit is not None:
        forma = forma.replace("@lit@", lit)
    arquivo = _do_arquivo(contexto)
    chave = ("definicao_literal", nome, lit)
    if chave not in arquivo._textos:
        achado = None
        if re.fullmatch(r"[A-Za-z_]\w*", nome) and _constante_literal_em(arquivo, nome, forma):
            achado = (arquivo, nome)
        elif arquivo.indice is not None and not _definido_no_arquivo(arquivo, nome):
            origem = _origem_importada(arquivo, nome)
            if origem is not None:
                outro = _ctx_arquivo(arquivo, origem[0])
                if _constante_literal_em(outro, origem[1], forma):
                    achado = (outro, origem[1])
        arquivo._textos[chave] = achado
    return arquivo._textos[chave]


def _ctx_arquivo(contexto: _Contexto, c: str) -> _Contexto:
    ind = contexto.indice
    chave = ("arquivo_ctx", c, contexto.lente.id if contexto.lente is not None else None)
    if chave not in ind._resumos:
        linhas = ind.arquivos[c][1]
        ind._resumos[chave] = _Contexto(ind.arquivos[c][0], linhas, [_logica(linhas, i) for i in range(len(linhas))],
                                        "\n".join(linhas), contexto.lente, ind, ind.codigo(c), c)
    return ind._resumos[chave]


def _definido_no_arquivo(arquivo: _Contexto, nome: str) -> bool:
    """`nome` (its first segment) is bound somewhere in the file other than by an import."""
    primeiro = nome.split(".")[0]
    palavra = re.compile(r"(?<![\w$.])" + re.escape(primeiro) + r"(?![\w$])")
    return any(palavra.search(l) and _reatribui(l, primeiro) and not re.match(r"\s*(?:import|from|use)\b", l)
               for l in arquivo.codigo)


def _resolver_modulo(arquivo: _Contexto, candidatos: list[str]) -> str | None:
    """The single analysed file among candidate paths (exact first, then a unique path suffix)."""
    arquivos = arquivo.indice.arquivos
    for c in candidatos:
        if c in arquivos:
            return c
    for c in candidatos:
        sufixo = "/" + c.lstrip("./")
        achados = [a for a in arquivos if a.endswith(sufixo) or a == c.lstrip("./")]
        if len(achados) == 1:
            return achados[0]
    return None


def _origem_importada(arquivo: _Contexto, nome: str) -> tuple[str, str] | None:
    """Item 5: (defining file, defined name) of an imported name, when the import resolves to one analysed file."""
    ling, texto, aqui = arquivo.linguagem, "\n".join(arquivo.codigo), posixpath.dirname(arquivo.caminho)
    if ling == "typescript" and re.fullmatch(r"[A-Za-z_$][\w$]*", nome):
        for m in re.finditer(r"\bimport\s*\{([^}]*)\}\s*from\s*[\"'](\.{1,2}/[^\"']+)[\"']", "\n".join(arquivo.linhas)):
            for item in m.group(1).split(","):
                partes = item.split()
                if partes and partes[-1] == nome and (len(partes) == 1 or (len(partes) == 3 and partes[1] == "as")):
                    base = posixpath.normpath(posixpath.join(aqui, m.group(2)))
                    c = _resolver_modulo(arquivo, [base + x for x in ("", ".ts", ".tsx", ".js", "/index.ts")])
                    return (c, partes[0]) if c else None
    elif ling == "python" and re.fullmatch(r"[A-Za-z_]\w*", nome):
        for m in re.finditer(r"^\s*from\s+(\.*)([\w.]*)\s+import\s+\(?([\w ,]+)\)?\s*$", texto, re.M):
            for item in m.group(3).split(","):
                partes = item.split()
                if partes and partes[-1] == nome and (len(partes) == 1 or (len(partes) == 3 and partes[1] == "as")):
                    modulo = m.group(2).replace(".", "/")
                    if m.group(1):
                        base = aqui
                        for _ in range(len(m.group(1)) - 1):
                            base = posixpath.dirname(base)
                        caminhos = [posixpath.join(base, modulo) + ".py", posixpath.join(base, modulo, "__init__.py")]
                    else:
                        caminhos = [modulo + ".py", modulo + "/__init__.py"]
                    c = _resolver_modulo(arquivo, caminhos)
                    return (c, partes[0]) if c else None
    elif ling == "java" and re.fullmatch(r"[A-Za-z_]\w*", nome):
        m = re.search(r"^\s*import\s+static\s+([\w.]+)\.([A-Z]\w*)\.(?:" + re.escape(nome) + r"|\*)\s*;", texto, re.M)
        if m:
            c = _resolver_modulo(arquivo, [m.group(1).replace(".", "/") + "/" + m.group(2) + ".java", m.group(2) + ".java"])
            return (c, nome) if c else None
    elif ling == "go":
        m = re.fullmatch(r"([a-z_]\w*)\.([A-Za-z_]\w*)", nome)
        if m:
            caminho = next((g.group("p") for g in re.finditer(
                r"^\s*(?:import\s+)?(?:(?P<a>[A-Za-z_]\w*)\s+)?\"(?P<p>[\w./-]+)\"\s*$", texto, re.M)
                if (g.group("a") or g.group("p").rsplit("/", 1)[-1]) == m.group(1)), None)
            if caminho is None:
                return None
            # L2: the package directory is the one whose whole path is a path suffix of the import path; several
            # such directories (or none) give no credit
            pastas = {posixpath.dirname(c) for c, (l, _) in arquivo.indice.arquivos.items() if l == "go"}
            pastas = {d for d in pastas if d and (caminho == d or caminho.endswith("/" + d))}
            if len(pastas) != 1:
                return None
            pasta = pastas.pop()
            definem = [c for c, (l, linhas) in sorted(arquivo.indice.arquivos.items()) if l == "go"
                       and posixpath.dirname(c) == pasta
                       and any(re.match(r"\s*(?:const\s+)?" + re.escape(m.group(2)) + r"\b[^=\n]*=", x) for x in linhas)]
            return (definem[0], m.group(2)) if len(definem) == 1 else None
    elif ling == "rust" and re.fullmatch(r"[A-Za-z_]\w*", nome):
        for m in re.finditer(r"^\s*(?:pub\s+)?use\s+(crate|super|self)::((?:\w+::)*)(?:\{([^}]*)\}|(\w+))(?:\s+as\s+(\w+))?\s*;", texto, re.M):
            itens = [x.strip() for x in (m.group(3) or m.group(4)).split(",")]
            alvo = next((x.split()[0] for x in itens if (x.split()[-1] if x.split() else "") == nome), None)
            if m.group(4) and m.group(5):
                alvo = m.group(4) if m.group(5) == nome else None
            if alvo is None:
                continue
            modulo = m.group(2).rstrip(":").replace("::", "/")
            if not modulo:
                return None
            base = "src/" if m.group(1) == "crate" else aqui + "/"
            c = _resolver_modulo(arquivo, [base + modulo + ".rs", base + modulo + "/mod.rs"])
            return (c, alvo) if c else None
    return None


def _literal_multilinha(arquivo: _Contexto, j: int) -> str:
    """R-b: a Go raw string / TS template with no `${` opened at the end of definition line j and closed on a later
    line, folded into one line (`= \x60...\x60`) so the single-line literal forms apply; otherwise line j itself."""
    linha = arquivo.linhas[j]
    if arquivo.linguagem not in ("go", "typescript") or not re.search(r"=\s*\x60[^\x60]*$", linha):
        return linha
    for k in range(j + 1, min(len(arquivo.linhas), j + 200)):
        fecho = arquivo.linhas[k].find("\x60")
        if fecho >= 0:
            corpo = " ".join(arquivo.linhas[j + 1:k]) + " " + arquivo.linhas[k][:fecho]
            if "${" in corpo or "\\" in corpo:
                return linha
            # (a bare `$` such as a `$1` placeholder is plain text once `${` is excluded; dropped only for the match)
            return linha.rstrip() + corpo.replace("$", "") + arquivo.linhas[k][fecho:]
    return linha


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
    if not re.match(forma.replace("@n@", re.escape(nome)).replace("@lit@", _LIT), _literal_multilinha(arquivo, j)):
        return False
    if contexto.linguagem == "python":
        if arquivo.indice is None:
            return False
        n = re.escape(nome)
        religa = re.compile(r"\bglobal\s+(?:\w+\s*,\s*){0,20}" + n + r"\b|\bsetattr\s*\(|\." + n + r"\s*(?:[-+*/%&|^]|//|\*\*|<<|>>)?=(?!=)")
        for c in sorted(arquivo.indice.com_palavra(nome)):
            if arquivo.indice.arquivos[c][0] == "python" and any(religa.search(l) for l in arquivo.indice.codigo(c)):
                return False
        if _religacao_computada(arquivo):
            return False
    return True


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


_TIPOS_GO = r"(?:\[(?:[^\[\]]|\[[^\[\]]{0,120}\]){0,300}\])?"  # optional type-parameter list (generics); C7-4:
# it may span lines (the header text searched is a 120-char window, so the scan stays bounded)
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


def _sem_consultas_constantes(contexto: _Contexto, texto: str, j: int) -> str:
    """P1a: each `M.get(k)` / `M.getOrDefault(k, "lit")` on an immutable literal map (M5) becomes a literal."""
    listas = _listas_visiveis(contexto, j) if contexto.indice is not None else "(?!)"
    if listas == "(?!)":
        return texto
    for _ in range(8):
        m = re.search(r"(?<![\w.$])(?:" + listas + r")\s*\.\s*(?:get|getOrDefault)\(", texto)
        if not m:
            break
        fim = m.start() + _fim_chamada(_cego(texto[m.start():]))
        if not _consulta_constante(contexto, texto[m.start():fim], j):
            break
        texto = texto[:m.start()] + '""' + texto[fim:]
    return texto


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
    if contexto.lente.id == "caminho" and _c8_linha(sinks, contexto, i):  # cycle 8 (caminho)
        return True
    if _ga_api_segura(contexto, sinks, i):
        return True  # G-C (ciclo 8): framework API confining the name to a trusted directory
    if _gb_credito(contexto, sinks, i):
        return True  # ciclo 8b: safe caminho idioms, joined-callback duplicates, inline helpers
    if contexto.lente.id == "injecao" and contexto.linguagem == "typescript":
        if _argv_validado(contexto, i):
            return True
        apelido = _CHAMADA_EXEC.match(contexto.codigo[i])
        if apelido and _apelido_nao_shell(contexto.codigo, apelido.group("f")):
            return _chamada_argv_ok(contexto, i)  # an exec alias call: only a validated argv clears it
    if contexto.lente.id == "ssrf_xxe_redirect" and _origem_fixa(sinks, contexto, i):
        return True
    if contexto.lente.id == "ssrf_xxe_redirect" and _redirects_validados(sinks, contexto, i):  # P9 (cycle 8)
        return True
    if contexto.lente.id == "ssrf_xxe_redirect" and _xxe_endurecido(contexto, i):  # C2/E1 (cycle 8)
        return True
    if contexto.lente.id == "ssrf_xxe_redirect" and _lxml_seguro(sinks, contexto, i):  # C3 (cycle 8)
        return True
    if contexto.lente.id == "ssrf_xxe_redirect" and _g3_credito(sinks, contexto, i):  # G3 C1/C8/C4/C5/C9/C7 (cycle 8)
        return True
    if contexto.lente.id == "desserializacao" and _ois_filtrado(contexto, i):  # D4 (cycle 8)
        return True
    if contexto.lente.id == "desserializacao" and _ptv_estreito(contexto, i):  # D5 (cycle 8)
        return True
    if contexto.lente.id == "desserializacao" and _unpickler_seguro(sinks, contexto, i):  # D2 (cycle 8)
        return True
    if contexto.lente.id == "desserializacao" and _torch_seguro(sinks, contexto, i):  # D3 (cycle 8)
        return True
    if contexto.lente.id == "desserializacao" and _yaml_schema_seguro(sinks, contexto, i):  # D9 (cycle 8)
        return True
    if contexto.lente.id == "desserializacao" and _bincode_limitado(sinks, contexto, i):  # D10 (cycle 8)
        return True
    if contexto.lente.id == "segredos" and contexto.linguagem == "rust" and _debug_redigido(contexto, i):
        return True
    if contexto.lente.id == "segredos" and contexto.linguagem == "typescript" and _so_projecoes(contexto, i):
        return True
    if contexto.lente.id == "segredos":
        sem_mascaras = _sem_mascaras(contexto, contexto.logicas[i][0])
        if sem_mascaras is not None and not any(p.search(sem_mascaras) for p in sinks):
            return True
    if contexto.lente.id == "segredos" and _seg_credito(sinks, contexto, i):  # C8: S2c, S3, S7, S8, X2
        return True
    if _credito_7b(sinks, contexto, i):  # cycle 7b recall-sink credits (see that block)
        return True
    declaracao = _declaracao(contexto, i)
    marcadores = contexto.lente.id == "injecao" and _sem_marcadores(contexto, declaracao) != declaracao
    if marcadores:  # C3: before arrow-callback parameters are blanked (`(_, i) => ..`)
        declaracao = _sem_marcadores(contexto, declaracao)
    logica = _reduzir_papeis(contexto, declaracao)
    numerico = marcadores or (contexto.lente.id == "injecao" and _sem_numericos(contexto, logica) != logica)
    if numerico:
        logica = _sem_numericos(contexto, logica)
    if contexto.lente.id == "caminho" and contexto.linguagem == "go":
        enraizada = _enraizadas(contexto, logica)
        destino = _ATRIBUICAO.match(enraizada)
        if enraizada != logica and not _identificadores(enraizada[destino.end():] if destino else enraizada, None):
            return True
    if contexto.lente.id == "injecao":
        sem_literais = _sem_funcoes_literais(contexto, logica)
        if sem_literais != logica:  # C1: calls of functions whose every result is a literal carry no data
            logica, numerico = sem_literais, True
    if contexto.lente.id in _LENTES_FAIXA:
        sem_mapas = _sem_valores_confiaveis(contexto, logica, i)
        if sem_mapas != logica:  # G-B/D/E: literal-map reads, principal ids and operator config carry no request data
            logica, numerico = sem_mapas, True
            restante = _sem_ajudantes(contexto, logica, i)[0]  # injection keeps receivers (C7-2 handle rule)
            if all(_protegido(contexto, v, i) for v in _identificadores(restante, None, contexto.lente.id == "injecao")):
                return True  # every other name of the statement is itself trusted
    texto, removeu = _sem_ajudantes(contexto, logica, i)
    alvo, args = _candidatos(texto, None)
    args = _com_receptores(contexto, texto, None, args)
    if removeu and not args:
        return True
    conjuntos = [args]
    if contexto.lente.id in ("injecao", "desserializacao"):
        chamada = _CHAMADA_SQL.search(texto) if contexto.lente.id == "injecao" else None
        if chamada is None:
            achados = [m for m in (p.search(texto) for p in sinks) if m]
            chamada = min(achados, key=lambda m: m.start()) if achados else None
        receptor = _receptor_da_chamada(texto, chamada.start()) if chamada and contexto.lente.id == "injecao" else ""
        if receptor and not _receptor_handle(contexto, receptor) and not _qualificador(contexto, receptor) and not all(
                _protegido(contexto, v, i) for v in (_identificadores(receptor, None, True) or [receptor])):
            chamada = None  # C7-2: the object the query runs on is not a proven handle: no credit from its argument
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
    if contexto.lente.id == "injecao" and alvo:
        # P1a: the sink is the builder's own assignment (judged as a whole statement): same proof as one write
        # (the whole statement: its continuation lines are part of the value, never just the matched line)
        inteira = _sem_funcoes_literais(contexto, _reduzir_papeis(contexto, _sem_marcadores(
            contexto, _instrucao(contexto.linhas, i))))
        m = _ATRIBUICAO.match(inteira)
        if m and m.group("t") == alvo and not _instrucao_truncada(contexto.linhas, i) \
                and _rhs_sql_seguro(contexto, alvo, i, inteira[m.end():], 1, i):
            return True
    return bool(alvo and _protegido(contexto, alvo, i))


_ORIGEM_LITERAL = re.compile(r"https?://[A-Za-z0-9.-]{1,253}(?::\d{1,5})?(?:/[^\s\"'?#{}\\]{0,200})?")
_BASE_E_BARRA = (  # (?P<b>BASE) immediately followed by a literal "/" (P6a)
    re.compile(r"^\s*[fF][\"'](?:\{(?P<b>[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)?)\}/)"),  # G-E: `self.base` / `cfg.base`
    re.compile(r"^\s*\x60\$\{(?P<b>[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)?)\}/"),
    re.compile(r"^\s*&?(?P<b>[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)?)\s*\+\s*[\"']/"),  # item 5: Go `pkg.Name`
    re.compile(r"^\s*&?format!\(\s*\"\{(?P<b>[A-Za-z_]\w*)\}/"),
    re.compile(r"^\s*&?format!\(\s*\"\{\}/[^\"\n]*\"\s*,\s*&?(?P<b>[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)?)\s*[,)]"),
    re.compile(r"^\s*fmt\.Sprintf\(\s*\"%s/[^\"\n]*\"\s*,\s*(?P<b>[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)?)\s*[,)]"),
)


def _valor_literal(contexto: _Contexto, nome: str) -> str | None:
    """The string literal a proven constant (M2a/C7-2) is bound to."""
    definicao = _definicao_literal(contexto, nome)
    if definicao is None:
        return None
    arquivo, nome = definicao
    palavra = re.compile(r"(?<![\w$.])" + re.escape(nome) + r"(?![\w$])")
    for j, linha in enumerate(arquivo.codigo):
        if palavra.search(linha) and _reatribui(linha, nome):
            m = re.search(r"=\s*(?:\"([^\"\\\n]*)\"|'([^'\\\n]*)'|\x60([^\x60$\\\n]*)\x60)", arquivo.linhas[j])
            return next((g for g in m.groups() if g is not None), None) if m else None
    return None


_METODOS_URI = frozenset({"path", "pathSegment", "queryParam", "queryParams", "build"})


def _uri_relativa(contexto: _Contexto, chamada: str, argumento: str) -> bool:
    """P6b: Spring `.uri(b -> b.path("/x").queryParam("k", v).build())` (only path/pathSegment/queryParam/queryParams/
    build) on a client of a file that configures `.baseUrl(..)`: the URI builder only adds a path and a query."""
    if contexto.linguagem != "java" or not re.match(r"\.\s*uri\(", chamada):
        return False
    if not any(".baseUrl(" in l for l in contexto.codigo) and not (contexto.indice is not None and any(
            contexto.indice.arquivos[c][0] == "java" and any(".baseUrl(" in l for l in contexto.indice.codigo(c))
            for c in sorted(contexto.indice.com_palavra("baseUrl")))):
        return False  # the client's base URL is configured in this file or (bean config) another analysed Java file
    m = re.fullmatch(r"\s*(\w+)\s*->\s*\1\s*((?:\.\s*\w+\s*\((?:[^()\n]|\([^()\n]*\)){0,200}\)\s*){1,20})", argumento)
    if not m:
        return False
    metodos = re.findall(r"\.\s*(\w+)\s*\(", _cego(m.group(2)))
    return bool(metodos) and metodos[-1] == "build" and all(x in _METODOS_URI for x in metodos)


def _origem_fixa(sinks, contexto: _Contexto, i: int) -> bool:
    """P6a: every sink call on the line takes as URL `BASE + "/" + ...` (f-string, template, concat, format!,
    Sprintf), where BASE is a proven literal constant `scheme://host[:port][/path]` not shadowed: the authority is
    fixed whatever data follows the "/"."""
    logica = contexto.logicas[i][0]
    achados = [m for p in sinks for m in p.finditer(logica)]
    if not achados:
        return False
    for m in achados:
        resto = logica[m.start():]
        if "(" not in resto:
            return False
        argumento = _primeiro_argumento(resto)
        if _uri_relativa(contexto, resto, argumento):
            continue
        if contexto.lente.id in _LENTES_P4:  # G-E: an inline operator-config base (`current_app.config["X"]`, `settings.X`)
            leitura = _BASE_CONFIG_INLINE.search(argumento)  # cycle 9: not a key written from request data
            if leitura and _LEITURA_CONFIG.search(_sem_config(leitura.group(0), contexto, i)) is None:
                argumento = _BASE_CONFIG_INLINE.sub(_BASE_CONFIG, argumento, count=1)
        base = next((b.group("b") for b in (f.match(argumento) for f in _BASE_E_BARRA) if b), None)
        if base == _BASE_CONFIG:
            continue
        if base is None or _sombreado_ate(contexto, base, i):
            return False
        if _base_de_config(contexto, base):
            continue
        valor = _valor_literal(contexto, base)
        if valor is None or not _ORIGEM_LITERAL.fullmatch(valor):
            return False
    return True


_BASE_CONFIG = "ANACONDA_BASE_CONFIG"
_BASE_CONFIG_INLINE = re.compile(r"(?<=^)(\s*&?)(?:" + _EXPR_CONFIG + r")|(?<=\{)\s*(?:" + _EXPR_CONFIG + r")\s*(?=\})")


def _base_de_config(contexto: _Contexto, base: str) -> bool:
    """P4 for ssrf (P6a): BASE is an immutable constant bound to an env/config read (optionally with literal or
    config fallbacks) or a `self.`/`this.` field only ever assigned from one: an operator-set origin, so data after
    the literal "/" cannot change the host."""
    if contexto.lente is None or contexto.lente.id not in _LENTES_P4:
        return False
    return (_definicao_literal(contexto, base, _EXPR_CONFIG) is not None or _campo_de_config(contexto, base)
            or _campo_estrutural_de_config(contexto, base))


_ENV_RUST = (r"(?:std::)?env::var\(\s*\"[\w.-]+\"\s*\)\s*(?:\.map_err\([^()\n]{0,200}(?:\([^()\n]{0,80}\)[^()\n]{0,80}){0,3}\)\s*)?"
             r"(?:\?|\.unwrap\(\)|\.expect\(\s*\"[^\"\n]*\"\s*\)|\.unwrap_or(?:_default\(\)|\(\s*" + _LIT_CFG
             + r"(?:\.(?:to_string|to_owned|into)\(\))?\s*\)|_else\(\s*\|_\|\s*" + _LIT_CFG
             + r"(?:\.(?:to_string|to_owned|into)\(\))?\s*\)))"
             r"(?:\.(?:to_string|to_owned|into|clone)\(\))?")
_ENV_GO = r"os\.Getenv\(\s*\"[\w.-]+\"\s*\)"


def _campo_estrutural_de_config(contexto: _Contexto, x: str) -> bool:
    """G-E (P4 lenses): `obj.field` where, in every analysed file of the language, the field is only ever given
    env values: Rust struct-literal inits `field: env::var(..)` (`?`/`expect`/`unwrap_or[_else]` a literal) and Go
    composite-literal inits / `.Field =` assignments from `os.Getenv(..)`; at least one such init, never a
    shorthand init, never any other value. Java: a field annotated `@Value(..)` and never assigned."""
    m = re.fullmatch(r"(?:[A-Za-z_]\w*\.)+([A-Za-z_]\w*)", x)
    if (m is None or contexto.indice is None or contexto.lente is None or contexto.lente.id not in _LENTES_P4
            or contexto.linguagem not in ("rust", "go", "java")):
        return False
    campo, ind = m.group(1), contexto.indice
    chave = ("campo_estrutural", contexto.linguagem, campo)
    if chave not in ind._resumos:
        ind._resumos[chave] = _so_config_no_campo(ind, contexto.linguagem, campo)
    return ind._resumos[chave]


def _so_config_no_campo(ind, ling: str, campo: str) -> bool:
    f = re.escape(campo)
    valor = _ENV_RUST if ling == "rust" else _EXPR_CONFIG if ling == "java" else _ENV_GO
    visto = False
    for c in sorted(ind.com_palavra(campo)):
        if ind.arquivos[c][0] != ling:
            continue
        codigo, linhas = ind.codigo(c), ind.arquivos[c][1]
        ind.gastar(len(codigo) // 8 + 1)
        tipo = False  # inside a `struct X {` / `type X struct {` definition: `field: Type` is a declaration
        nivel_tipo = 0
        for k, l in enumerate(codigo):
            if re.match(r"\s*(?:pub(?:\([^)\n]*\))?\s+)?struct\s+\w+[^{;\n]*\{\s*$|\s*type\s+\w+\s+struct\s*\{\s*$", l):
                tipo, nivel_tipo = True, 0
            if tipo:
                nivel_tipo += l.count("{") - l.count("}")
                if nivel_tipo <= 0 and "}" in l:
                    tipo = False
                continue
            if ling == "java":
                if re.search(r"(?<![\w$])(?:this\.)?" + f + r"\s*(?:[-+*/%|&^]|\?\?)?=(?![=>])", l) and not re.search(
                        r"\b(?:String|URI|URL|int|long)\s+" + f + r"\s*;", l):
                    return False
                if re.search(r"\b(?:String|URI|URL)\s+" + f + r"\s*;", l):
                    if not re.search(r"@Value\(\s*\"\$\{[\w.-]+(?::[^}\n]*)?\}\"\s*\)", linhas[k] + " ".join(linhas[max(0, k - 2):k])):
                        return False
                    visto = True
                continue
            instrucao = _instrucao(linhas, k)
            for a in re.finditer(r"(?<![\w$.])" + f + r"\s*:(?![:=])\s*(?P<r>[^,}\n]+(?:\([^()\n]*(?:\([^()\n]*\)[^()\n]*)*\)[^,}\n]*)*)", instrucao):
                if not re.fullmatch(r"\s*" + valor + r"\s*", a.group("r")):
                    return False
                visto = True
            if re.search(r"[{,]\s*" + f + r"\s*[,}]", l):
                return False  # shorthand init from a local of the same name
            if re.search(r"\.\s*" + f + r"\s*=(?!=)", l):
                d = re.search(r"\.\s*" + f + r"\s*=(?!=)\s*(?P<r>.+?)\s*;?\s*$", instrucao)
                if not d or not re.fullmatch(valor, d.group("r").strip()):
                    return False
                visto = True
    return visto


def _receptor_da_chamada(texto: str, inicio: int) -> str:
    """C7-2: the receiver expression right before a `.method(` match at `inicio` (a name path, possibly a call
    chain with balanced parentheses); "" when the call has no receiver."""
    k = inicio
    if k >= len(texto) or texto[k] != ".":
        return ""
    j, nivel = k - 1, 0
    while j >= 0 and k - j <= 400:
        c = texto[j]
        if c in ")]":
            nivel += 1
        elif c in "([":
            if nivel == 0:
                break
            nivel -= 1
        elif nivel == 0 and not (c.isalnum() or c in "_.$"):
            break
        j -= 1
    return texto[j + 1:k].strip()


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
             (r"\.(?:getForObject|getForEntity|postForObject|postForEntity|exchange)\(", (0,)),  # item 3
             (r"\bFiles\.(?:write|writeString|newOutputStream|newInputStream|newBufferedReader|newBufferedWriter|"
              r"readAllBytes|readAllLines|readString|lines|delete|deleteIfExists|createFile|createDirectories|"
              r"createDirectory)\(", (0,))),
    "go": ((r"\b(?:http|\w*(?i:client))\.(?:Get|Head|Post|PostForm)\(", (0,)),
           (r"\bhttp\.NewRequest\(", (1,)), (r"\bhttp\.NewRequestWithContext\(", (2,)),  # item 3: only the URL
           (r"\.(?:Query|QueryRow|Exec|Prepare)\(", (0,)),
           (r"\.(?:Query|QueryRow|Exec|Prepare)Context\(", "contexto")),
    "python": ((r"\b[\w.]+\.request\(", "url1"),
               (r"\brequests\.(?:get|post|put|patch|delete|head|options)\(", "url"),
               (r"\.(?:execute|executemany)\(", (0,))),
    "typescript": ((r"(?<![\w$.])fetch\(", (0,)),
                   (r"\bres\.(?:download|sendFile)\(", (0,)),
                   (r"\baxios\.(?:get|post|put|patch|delete|head)\(", (0,)),  # item 3: the URL; config/body are not  # P2f: only the path; name/options/callback are not
                   (r"\bfs\.(?:promises\.)?(?:writeFile|writeFileSync|appendFile|appendFileSync|createWriteStream)\(", (0,)),
                   (r"\.(?:query|execute)\(", (0,))),
    "rust": ((r"\.(?:execute|query|query_row|query_map)\(", (0,)),
             (r"\bfs::(?:write|File::create)\(", (0,))),
}
_SEM_DADO = re.compile(r"\s*\.\s*(?:map_err|unwrap_or_else|or_else|catch|pipe)\(")
# Item 3: request-builder parts that never choose the host (query string, headers, body, auth, timeout)
_SEM_DADO_SSRF = re.compile(r"\s*\.\s*(?:map_err|unwrap_or_else|or_else|catch|pipe|query|queryParam|queryParams|header|"
                            r"headers|json|body|bodyValue|form|multipart|bearer_auth|basic_auth|timeout|"
                            r"searchParams\s*\.\s*(?:set|append))\(")
_CABECALHO_SETA = re.compile(r"(?:\basync\s+)?\(\s*(?:[\w$]+\s*(?::\s*[\w$.<>\[\]| ]{1,60})?\s*,\s*){0,6}"
                             r"(?:[\w$]+\s*(?::\s*[\w$.<>\[\]| ]{1,60})?)?\s*\)\s*(?::\s*[\w$.<>\[\]| ]{1,60})?\s*=>")
# M2b: process-builder I/O redirections carry handles, never command text (injection lens only)
_SEM_DADO_INJ = re.compile(r"\s*\.\s*(?:map_err|unwrap_or_else|or_else|catch|pipe|stdout|stderr|stdin)\(")


def _cego(texto: str) -> str:
    return _LITERAL_SIMPLES.sub(lambda m: m.group(0)[0] + "x" * (len(m.group(0)) - 2) + m.group(0)[0], texto)


def _tem_sink(contexto: _Contexto, trecho: str) -> bool:
    return any(p.search(trecho) for ling, ps in contexto.lente.sinks if ling == contexto.linguagem for p in ps)


def _reduzir_papeis(contexto: _Contexto, texto: str) -> str:
    """Keep only the dangerous-role arguments of the first well-known API call, and drop error-mapper closures and
    calls chained on a result (`.map_err(|e| ..)`, `.catch(e => ..)`, `.pipe(res)`)."""
    if contexto.linguagem == "typescript":  # P2f: a callback's parameter list declares names, it passes no data
        texto = _CABECALHO_SETA.sub(" ", texto)
    cego = _cego(texto)
    lente_id = contexto.lente.id if contexto.lente is not None else None
    sem_dado = _SEM_DADO_INJ if lente_id == "injecao" else _SEM_DADO_SSRF if lente_id == "ssrf_xxe_redirect" else _SEM_DADO
    for m in reversed(list(sem_dado.finditer(cego))):
        fim = m.end() - 1 + _fim_chamada(cego[m.end() - 1:])
        if lente_id == "ssrf_xxe_redirect" and _tem_sink(contexto, texto[m.end():fim]):
            continue  # L1-3: a callback that itself requests a URL is not a builder argument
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
    """Record calls to local functions that contain a sink (depth 1-2), per language, as 'wrapper'. C7-1: the
    definitions of a file are only computed (and charged) when it holds a marked sink or a call to a wrapper name."""
    funcoes: dict[str, list] = {}

    def defs(c):
        if c not in funcoes:
            l, linhas = arquivos[c]
            funcoes[c] = _funcoes(l, linhas)
            if indice is not None:  # definition scan plus the brace walk of every definition
                indice.gastar(len(linhas) + sum(fim - ini + 1 for _, ini, fim in funcoes[c]) // 32)
        return funcoes[c]
    for ident, lista in sinais.items():
        marcadas = {(s.caminho, s.linha) for s in lista if s.papel == "sink"}
        vistos: set[str] = set()
        for _ in range(PROFUNDIDADE_WRAPPER):
            linhas_marcadas: dict[str, list[int]] = {}
            for c2, n in sorted(marcadas):
                linhas_marcadas.setdefault(c2, []).append(n)
            nomes = {(arquivos[c][0], nome) for c in arquivos if c in linhas_marcadas for nome, ini, fim in defs(c)
                     if nome not in vistos and _alguma_entre(linhas_marcadas[c], ini + 1, fim + 1)}
            if not nomes:
                break
            vistos |= {nome for _, nome in nomes}
            novos = _chamadas(arquivos, defs, nomes, indice)
            lista.extend(s for s in novos if s not in lista)
            marcadas = {(s.caminho, s.linha) for s in novos}


def _alguma_entre(ordenadas: list[int], a: int, b: int) -> bool:
    k = bisect_left(ordenadas, a)
    return k < len(ordenadas) and ordenadas[k] <= b


def _chamadas(arquivos, defs, nomes: set[tuple[str, str]], indice=None) -> list[Sinal]:
    achadas = []
    for caminho, (linguagem, linhas) in arquivos.items():
        alvos = sorted(n for l, n in nomes if l == linguagem)
        if not alvos:
            continue
        chamada = re.compile(r"(?<![\w$])(" + "|".join(map(re.escape, alvos)) + r")\s*\(")
        if indice is not None:
            indice.gastar(len(linhas) // 8 + 1)
        if not chamada.search("\n".join(linhas)):  # `\s*` may cross lines in the joined text: over-approximation
            continue
        definicoes = {ini: nome for nome, ini, _ in defs(caminho)}
        achadas += [Sinal(caminho, i + 1, "wrapper") for i, linha in enumerate(linhas)
                    if any(m.group(1) != definicoes.get(i) for m in chamada.finditer(linha))]
    return achadas


# ===================================================================================================================
# Cycle 7b recall sinks defined in code (the pattern-expressible ones, R1/R5/R6/R7 and R2a in TS/Python, live in
# lenses.json). Classes: R2 Mongo filters fed by request data (injecao), R3 whole request headers/body/cookies logged
# and R4 secret-bearing types serialized into a response (segredos), R8 unsigned client-state cookies decoded into a
# struct (desserializacao, CWE-565). Each class judges its own lines: an open line is a sink no later control clears
# (reported in `duros`); a credited one is a 'guard'. The credits reuse the existing machinery (_protegido: K8/P13 MAC
# guards, allowlists, helpers; _sem_mascaras: K12). `_R7B_CLASSES` maps (lens, language) to (trigger, class): the
# trigger is a regex over the blanked file and the literal prefilter of the class (a file it does not match is never
# analysed by that class).
# ===================================================================================================================
_R7B_LENTES = frozenset(("injecao", "segredos", "desserializacao"))
_R7B_ALVO = re.compile(r"^\s*(?:(?:let|const|var|val|auto)\s+)?(?:mut\s+)?(?P<lhs>[A-Za-z_]\w*(?:\s*,\s*(?:mut\s+)?"
                       r"[A-Za-z_]\w*)*)\s*(?::\s*[^=\n]{1,80}?)?\s*(?::=|=)(?![=>])")
_R7B_DESESTRUTURA = re.compile(r"^\s*(?:const|let|var)\s*[\[{](?P<lhs>[^\]}=\n]*)[\]}]\s*(?::[^=\n]{1,80})?=(?![=>])")


def _com_recall_7b(lente_: Lente, linguagem: str, caminho: str, linhas: list[str], logicas, achados, duros, indice):
    """Merge the code-defined recall sinks of the file into the line signals: open lines are added as sinks (and to
    `duros`, so no later control clears them); credited ones as 'guard' when the line has no signal yet."""
    marcas = _recall_7b_sinks(lente_, linguagem, caminho, linhas, indice, logicas)
    if not marcas:
        return achados, duros
    abertos = {n for n, aberto in marcas.items() if aberto}
    ja = {s.linha for s in achados if s.papel in ("sink", "guard")}
    novos = [Sinal(caminho, n, "sink" if aberto else "guard") for n, aberto in sorted(marcas.items()) if n not in ja]
    achados = [Sinal(s.caminho, s.linha, "sink") if s.papel == "guard" and s.linha in abertos else s for s in achados]
    return _ordenados(achados + novos), duros | abertos


def _recall_7b_sinks(lente_: Lente, linguagem: str, caminho: str, linhas: list[str], indice, logicas=None) -> dict:
    """{1-based line: open?} of the code-defined recall sinks of one file for one lens (cached per lens and file;
    one whole-file trigger scan charged at 1/8 unit per line)."""
    if indice is None or caminho not in indice.arquivos:
        return {}
    chave = ("recall7b", lente_.id, caminho)
    if chave in indice._resumos:
        return indice._resumos[chave]
    gatilhos = _R7B_CLASSES.get((lente_.id, linguagem), ())
    if not any(g.search("\n".join(linhas)) for g, _ in gatilhos):
        # integration: same raw-text test as the cycle-7b prefilter trigger, before paying for the blanked code
        indice.gastar(len(linhas) // 8 + 1)
        indice._resumos[chave] = {}
        return {}
    codigo = indice.codigo(caminho)
    indice.gastar(len(codigo) // 8 + 1)
    texto, saida = "\n".join(codigo), {}
    classes = [(g, f) for g, f in _R7B_CLASSES.get((lente_.id, linguagem), ()) if g.search(texto)]
    if classes:
        logicas = logicas if logicas is not None else _r7b_logicas(indice, caminho)
        contexto = _Contexto(linguagem, linhas, logicas, "\n".join(linhas), lente_, indice, codigo, caminho)
        for _, classe in classes:
            for n, aberto in classe(contexto).items():
                saida[n] = saida.get(n, False) or aberto
    indice._resumos[chave] = saida
    return saida


def _r7b_logicas(indice, caminho: str):
    chave = ("recall7b_logicas", caminho)
    if chave not in indice._resumos:
        linhas = indice.arquivos[caminho][1]
        indice.gastar(len(linhas) // 8 + 1)
        indice._resumos[chave] = [_logica(linhas, i) for i in range(len(linhas))]
    return indice._resumos[chave]


def _r7b_inicios(contexto: _Contexto):
    """Indexes of the lines to judge: every physical line (each class matches its call on the physical line and reads
    the call's logical statement from there; statements inside a callback argument are not continuation lines)."""
    return range(len(contexto.codigo))


def _r7b_alvos(linha: str) -> list[str]:
    """Names bound by an assignment or destructuring on the line."""
    m = _R7B_DESESTRUTURA.match(linha) or _R7B_ALVO.match(linha)
    if not m:
        return []
    return [n for n in re.findall(r"[A-Za-z_$][\w$]*", m.group("lhs")) if n not in _PALAVRAS]


def _r7b_typeof_guardado(contexto: _Contexto, nome: str, ini: int, i: int) -> bool:
    """A top-level `if (typeof x !== "string") <exit>` / `if not isinstance(x, str): <exit>` before line i."""
    linhas = [k for k in range(ini + 1, i) if "typeof" in contexto.codigo[k] or "isinstance" in contexto.codigo[k]]
    if not linhas:  # literal precheck: no per-name pattern is compiled for functions without such a test
        return False
    n = re.escape(nome)
    teste = re.compile(r"\btypeof\s+" + n + r"\s*!==?\s*[\"']string[\"']|\bnot\s+isinstance\(\s*" + n + r"\s*,\s*str\s*\)")
    return any(_IF_SIMPLES.match(contexto.codigo[k]) and teste.search(contexto.codigo[k]) and _saida(contexto, k)
               and _no_topo(contexto, k, i) for k in linhas)


def _r7b_escopo(contexto: _Contexto, i: int) -> tuple[int, int, bool]:
    """`_escopo` through a per-context line -> innermost scope table built once (same choice as `_chave`: the
    smallest (span, start, end) enclosing the line), so many lookups per file stay linear."""
    tabela = getattr(contexto, "_r7b_donos", None)
    if tabela is None:
        contexto._chave("funcao", 0)  # fills contexto._funcoes exactly as `_escopo` would
        escopos = contexto._funcoes or []
        tabela = [None] * len(contexto.codigo)
        if contexto.indice is not None:
            contexto.indice.gastar(len(tabela) // 8 + sum(fim - ini + 1 for ini, fim in escopos) // 32 + 1)
        for ini, fim in sorted(escopos, key=lambda e: (e[1] - e[0], e[0], e[1]), reverse=True):
            for k in range(max(ini, 0), min(fim, len(tabela) - 1) + 1):
                tabela[k] = (ini, fim)
        contexto._r7b_donos = tabela
    dono = tabela[i] if 0 <= i < len(tabela) else None
    incertas = getattr(contexto.codigo, "incertas", frozenset())
    if dono is not None and not any(dono[0] <= k <= dono[1] for k in incertas):
        return dono[0], dono[1], True
    return 0, len(contexto.linhas) - 1, False


class _IndiceDeUmaFuncao:
    """View of the index whose function list for one file is a single definition (K12 lookups by name)."""

    def __init__(self, indice, caminho: str, definicao: tuple[str, int, int]):
        self.arquivos, self._indice, self._caminho, self._definicao = indice.arquivos, indice, caminho, definicao

    def funcoes(self, caminho: str):
        return [self._definicao] if caminho == self._caminho else self._indice.funcoes(caminho)

    def __getattr__(self, nome):
        return getattr(self._indice, nome)


def _mascara_cache(contexto: _Contexto, nome: str) -> bool:
    """`_mascara` (K12) memoized per (file, helper name), with the definitions looked up in a per-file name index
    built once and charged: the shared body then sees only that helper's definition (same result, linear cost)."""
    indice = contexto.indice
    if indice is None or contexto.caminho not in indice.arquivos:
        return False
    memo = ("k12", contexto.caminho, nome)
    if memo not in indice._resumos:
        chave = ("k12_definicoes", contexto.caminho)
        if chave not in indice._resumos:
            definicoes: dict[str, list] = {}
            for d in indice.funcoes(contexto.caminho):
                definicoes.setdefault(d[0], []).append(d)
            indice.gastar(len(indice.funcoes(contexto.caminho)) // 8 + 1)
            indice._resumos[chave] = definicoes
        lista = indice._resumos[chave].get(nome, [])
        if len(lista) != 1:
            indice._resumos[memo] = False
        else:
            _, ini, fim = lista[0]
            indice.gastar((fim - ini) // 8 + 1)
            vista = _Contexto(contexto.linguagem, contexto.linhas, contexto.logicas, contexto.texto, contexto.lente,
                              _IndiceDeUmaFuncao(indice, contexto.caminho, lista[0]), contexto.codigo, contexto.caminho)
            indice._resumos[memo] = _mascara(vista, nome)
    return indice._resumos[memo]


# One candidate line judged by a code-defined 7b class: a few anchored regexes plus memoized/indexed lookups (the
# per-function and per-file walks are charged separately, by the lines they visit).
CUSTO_7B_LINHA = 5


# --- R3: whole request headers / body / cookies passed to a logger (segredos, CWE-532) ---
_R3_LOG = {
    "typescript": re.compile(r"\b(?:console|logger|log|\w*[lL]ogger|pino|winston)\.(?:log|info|warn|error|debug|trace|fatal)\("),
    "python": re.compile(r"\b(?:logging|logger|log|_log|LOG|LOGGER|\w*_logger|(?:current_)?app\.logger)\."
                         r"(?:debug|info|warning|warn|error|exception|critical|log)\("),
    "go": re.compile(r"\b(?:log|logger|slog|logrus|zap|\w*[lL]og(?:ger)?)\.\w+\("),
    "java": re.compile(r"\b(?:log|logger|LOG|LOGGER)\.(?:trace|debug|info|warn|error)\("),
}
_R3_INTEIRO = {  # the whole map/body; a single named pick (`req.headers["user-agent"]`, `.Get(..)`) is not
    "typescript": re.compile(r"(?<![\w$.])(?:req|request|ctx\.request|ctx)\.(?:headers|body|cookies)\b(?!\s*(?:\[|\.|\?\.))"),
    "python": re.compile(r"(?<![\w.])request\.(?:(?:headers|json|form|cookies)\b(?!\s*(?:\[|\.|\())"
                         r"|get_json\([^()\n]*\)(?!\s*(?:\[|\.)))"),
    "go": re.compile(r"(?<![\w.])\w+(?:\.Request)?\.Header\b(?!\s*[.\[{(])|\.Cookies\(\)"),
    "java": re.compile(r"\.getCookies\(\)|\.getParameterMap\(\)"),  # getHeaderNames() alone logs names only
}
_R3_CABECALHO_JAVA = re.compile(r"\.getHeader\(\s*[a-z]\w*\s*\)")


def _r3_log_inteiro(contexto: _Contexto) -> dict:
    ling, saida = contexto.linguagem, {}
    log, inteiro = _R3_LOG[ling], _R3_INTEIRO[ling]
    for i in _r7b_inicios(contexto):
        if not log.search(contexto.codigo[i]):
            continue
        logica = contexto.logicas[i][0]
        aberto = bool(inteiro.search(logica))
        if not aberto and ling == "java" and _R3_CABECALHO_JAVA.search(logica):
            ini, fim, _ = _r7b_escopo(contexto, i)  # a header VALUE read by a variable name inside a getHeaderNames() walk
            contexto.indice.gastar((fim - ini) // 8 + 1)
            aberto = any(".getHeaderNames()" in contexto.codigo[k] for k in range(ini, fim + 1))
        if not aberto:
            continue
        # K12 helper lookup walks the file's function list once per call
        contexto.indice.gastar(CUSTO_7B_LINHA)
        sem = _sem_mascaras(contexto, logica)  # K12: a body-proved masking helper applied first
        saida[i + 1] = not (sem is not None and not inteiro.search(sem))
    return saida


# --- R8: a cookie value (no signed/private jar) decoded into a struct (desserializacao, CWE-565) ---
_R8_FONTE = {
    "python": re.compile(r"\brequest\.(?:cookies|COOKIES)\s*(?:\.get\(|\[)"),
    "typescript": re.compile(r"(?<![\w$.])(?:req|request|ctx\.request|ctx)\.cookies\b\s*(?:\?\.|\.|\[)(?![^\n]*\bsigned\s*:\s*true)"
                             r"|\bcookies\(\)\s*\.get\(|\bcookie\.parse\(|\bdocument\.cookie\b"),
    "go": re.compile(r"\.Cookie\(\s*\"[^\"\n]*\"\s*\)"),
    "rust": re.compile(r"\.cookie\(\s*\""),  # actix HttpRequest::cookie; CookieJar receivers are added per function
}
_R8_DECODE = {
    "python": re.compile(r"\bjson\.loads\("),
    "typescript": re.compile(r"\bJSON\.parse\("),
    "go": re.compile(r"\bjson\.Unmarshal\("),
    "rust": re.compile(r"\bserde_json::from_(?:str|slice|reader|value)\("),
}
_R8_JARRO_RUST = re.compile(r"(?<![\w.])(?P<j>[a-z_]\w*)\s*:\s*&?\s*(?:mut\s+)?(?:[\w:]+::)?(?<!\w)CookieJar\b")
# JSON is data-only: a decoded cookie matters (CWE-565) when it is session-like or drives an identity/authz decision
_R8_NOME_SESSAO = re.compile(r"(?i)sess|auth|\bsid\b|_sid\b|token|ident|user|login|jwt|claim")
_R8_NOME_COOKIE = re.compile(r"(?:\.get\(|\[|\.Cookie\(|\.cookie\()\s*[\"'\x60](?P<n>[^\"'\x60\n]{1,80})[\"'\x60]"
                             r"|\bcookies\s*(?:\?\.|\.)\s*(?!get\b)(?P<p>[A-Za-z_$][\w$]*)")
_R8_CAMPO = (r"(?:(?i:is_?admin|admin|role|roles|user_?id|uid|perm\w*|scopes?|tenant\w*|account_?id|sub|claims?|"
             r"groups?|privileges?)|is_\w+|[iI]s[A-Z]\w*)")
_R8_TIPO_SESSAO = re.compile(r"(?i)session|auth|claims?|identity|principal|user")


def _r8_cabecalho(codigo: list[str], ini: int, i: int) -> str:
    """The function header (parameter list) starting at line ini, joined until its parentheses balance."""
    texto, saldo = "", 0
    for k in range(ini, min(i + 1, ini + 40)):
        texto += " " + _sem_textos(codigo[k])
        saldo = texto.count("(") - texto.count(")")
        if "(" in texto and saldo <= 0:
            break
    return texto


def _r8_relevante(contexto: _Contexto, i: int, ini: int, fim: int, fonte: re.Pattern, nomes: set[str]) -> bool:
    """The cookie decoded at line i is session-like, or a decoded field drives an identity/authz decision."""
    codigo, logica = contexto.codigo, contexto.logicas[i][0]
    for k in range(ini, i + 1):
        linha = contexto.linhas[k]
        if fonte.search(linha) or (k == i):
            for m in _R8_NOME_COOKIE.finditer(linha):
                if _R8_NOME_SESSAO.search(m.group("n") or m.group("p") or ""):
                    return True
    m = _R8_DECODE[contexto.linguagem].search(logica)
    resto = logica[m.start() + _fim_chamada(logica[m.start():]):] if m else ""
    if re.match(r"\s*(?:\?\.|\.|\[\s*[\"']|\.get\(\s*[\"'])\s*" + _R8_CAMPO + r"\b", resto):
        return True
    alvos = _r7b_alvos(codigo[i])
    if contexto.linguagem in ("go", "rust"):
        args = _argumentos(logica[m.start():]) if m else []
        alvos += re.findall(r"&\s*(?:mut\s+)?([a-z_]\w*)", args[1]) if len(args) > 1 else []
        tipo = re.search(r":\s*(?P<t>[A-Z]\w*)\s*=", codigo[i])
        if tipo and _R8_TIPO_SESSAO.search(tipo.group("t")):
            return True
        for a in alvos:
            for k in range(ini, i):
                d = re.search(r"\bvar\s+" + re.escape(a) + r"\s+\*?(?:\w+\.)?(?P<t>[A-Z]\w*)", codigo[k])
                if d and _R8_TIPO_SESSAO.search(d.group("t")):
                    return True
    for a in alvos:
        uso = re.compile(r"(?<![\w$.])" + re.escape(a) + r"\s*(?:\?\.|\.|\[\s*[\"']|\.get\(\s*[\"'])\s*" + _R8_CAMPO + r"\b")
        if any(uso.search(codigo[k]) for k in range(i, fim + 1)):
            return True
    return False


def _r8_cookie(contexto: _Contexto) -> dict:
    ling, saida, codigo = contexto.linguagem, {}, contexto.codigo
    decode, feitos = _R8_DECODE[ling], {}
    for i in _r7b_inicios(contexto):
        if not decode.search(codigo[i]):
            continue
        ini, fim, _ = _r7b_escopo(contexto, i)
        feito, nomes = feitos.get(ini, (ini, set()))
        contexto.indice.gastar(CUSTO_7B_LINHA + max(0, i - feito) // 8)
        fonte = _R8_FONTE[ling]
        if ling == "rust":  # an unsigned axum/rocket `CookieJar` parameter (Signed/PrivateCookieJar never match)
            jarros = _R8_JARRO_RUST.findall(_r8_cabecalho(codigo, ini, i))
            if jarros:
                fonte = re.compile(fonte.pattern + r"|(?<![\w.])(?:" + "|".join(map(re.escape, jarros)) + r")\.get\(\s*\"")
        for k in range(feito, i):  # cookie-derived names, extended incrementally per function
            alvos = _r7b_alvos(codigo[k])
            if not alvos:
                continue
            resto = codigo[k][codigo[k].find("=") + 1:]
            if fonte.search(resto) or (nomes and re.search(r"(?<![\w$.])(?:" + "|".join(map(re.escape, nomes)) + r")\b", resto)):
                nomes.update(alvos)
        feitos[ini] = (max(feito, i), nomes)
        logica = contexto.logicas[i][0]
        m = decode.search(logica)
        argumento = _primeiro_argumento(logica[m.start():]) if m else ""
        usados = [n for n in nomes if re.search(r"(?<![\w$.])" + re.escape(n) + r"\b", argumento)]
        if not (fonte.search(argumento) or usados):
            continue
        contexto.indice.gastar((fim - i) // 8 + 1)
        if not _r8_relevante(contexto, i, ini, fim, fonte, nomes):
            continue  # a preferences-only JSON cookie: data, not client-held state that grants anything
        if fonte.search(argumento):
            saida[i + 1] = True
        else:  # K8/P13 MAC verification (or any other existing credit) of every cookie-derived buffer
            saida[i + 1] = not all(_protegido(contexto, n, i) for n in usados)
    return saida


# --- R2: request data reaching a Mongo filter (injecao, CWE-943) ---
_R2_VERBOS = (r"find|findOne|findOneAndUpdate|findOneAndDelete|findOneAndReplace|updateOne|updateMany|deleteOne|deleteMany|"
              r"replaceOne|countDocuments|exists|find_one|find_one_and_update|find_one_and_delete|find_one_and_replace|"
              r"update_one|update_many|delete_one|delete_many|replace_one|count_documents")
_R2_CHAMADA = re.compile(r"\.(?:" + _R2_VERBOS + r")\(")
_R2_REQ = {
    "typescript": r"(?:req|request|ctx\.request)\.(?:body|query)",
    "python": r"(?:request\.(?:json|get_json\([^()\n]*\))|json\.loads\(\s*request\.(?:body|data)\s*\))",
}
_R2_REQ_INTEIRO = {  # whole request objects (keys are attacker-chosen even where values are strings)
    "typescript": _R2_REQ["typescript"],
    "python": _R2_REQ["python"] + r"|(?:dict\(\s*)?request\.(?:args|form|values)(?:\.to_dict\(\s*\))?\s*\)?",
}
# any request-derived text (a parser turns it into an object)
_R2_REQ_TEXTO = {
    "typescript": re.compile(r"^(?:req|request|ctx\.request|ctx)\.(?:body|query|params|headers|cookies)\b"),
    "python": re.compile(r"^request\.(?:json|args|form|values|data|body|get_json|get_data|cookies|headers)\b"),
}
_R2_SEL = {"typescript": r"(?:\??\.[\w$]+|\[[^\]\n]{1,80}\])", "python": r"(?:\[[^\]\n]{1,80}\]|\.get\([^()\n]{1,80}\))"}
# coercions: the result is a string/number/ObjectId, never an operator object
_R2_COERCAO = re.compile(
    r"^(?:new\s+)?(?:String|Number|parseInt|parseFloat|Boolean|BigInt|str|int|float|bool|ObjectId|"
    r"(?:mongoose\.)?Types\.ObjectId|(?:bson\.)?ObjectId|escape|escapeRegExp|sanitize)\s*\(")
_R2_COERCAO_FIM = re.compile(r"\.(?:toString|toLowerCase|toUpperCase|trim|lower|upper|strip|toFixed)\(\s*\)\s*$")
# parsers return data (objects included): they propagate, never coerce
_R2_PARSER = re.compile(r"^(?:JSON|EJSON|JSON5|qs|querystring|bson|BSON|json|ujson|orjson)\.(?:parse|loads|deserialize)\s*\(")
# merging request data into an object keeps the whole request object (R2a, one assignment hop)
_R2_MESCLA = {
    "typescript": re.compile(r"^(?:await\s+)?(?:Object\.assign\(|(?:_|lodash)\.(?:merge|assign|extend|defaults)\(|"
                             r"\{[^{}\n]{0,300}\.\.\.\s*)"),
    "python": re.compile(r"^(?:dict\(|\{[^{}\n]{0,300}\*\*\s*)"),
}


def _r2_origens(contexto: _Contexto, ini: int, i: int) -> tuple[set[str], set[str]]:
    """(values, containers) bound from the request body/query in lines [ini, i) of the function. A container is a
    whole request object (also merged into another object, or parsed from a request value)."""
    ling = contexto.linguagem
    req, sel = _R2_REQ[ling], _R2_SEL[ling]
    valores, recipientes = set(), set()
    for k in range(ini, i):
        linha = contexto.codigo[k]
        if ling == "typescript":
            d = re.match(r"^\s*(?:const|let|var)\s*\{(?P<n>[^}\n]*)\}\s*(?::[^=\n]{1,80})?=\s*(?:await\s+)?" + req
                         + r"\s*;?\s*$", linha)
            if d:
                for parte in d.group("n").split(","):
                    parte = parte.split("=")[0]
                    nome = re.findall(r"[\w$]+", parte.split(":")[-1])
                    if nome:
                        (recipientes if parte.strip().startswith("...") else valores).add(nome[0])
                continue
        m = re.match(r"^\s*(?:(?:const|let|var)\s+)?(?P<n>[A-Za-z_$][\w$]*)\s*(?::[^=\n]{1,80})?=(?![=>])\s*(?P<r>.+?)\s*;?\s*$",
                     contexto.logicas[k][0] if contexto.logicas[k][1] > k else linha)
        if not m:
            continue
        r = m.group("r")
        fontes = req + (r"|(?:" + "|".join(map(re.escape, recipientes)) + ")" if recipientes else "")
        direto = re.fullmatch(r"(?:await\s+)?(?:" + fontes + r")(?P<s>" + sel + r"*)", r)
        if not direto and re.fullmatch(r"(?:await\s+)?(?:" + _R2_REQ_INTEIRO[ling] + r")", r):
            recipientes.add(m.group("n"))
            continue
        if direto:
            (valores if direto.group("s") else recipientes).add(m.group("n"))
        elif _R2_MESCLA[ling].match(r) and re.search(
                r"(?<![\w$])(?<![\w$]\.)(?:" + _R2_REQ_INTEIRO[ling] + (r"|" + "|".join(map(re.escape, recipientes))
                                                                     if recipientes else "")
                + r")(?![\w$])(?!\s*(?:\??\.[\w$]|\[))", r):
            recipientes.add(m.group("n"))
        elif _R2_PARSER.match(r.removeprefix("await ")) and _r2_valor(contexto, r, valores, recipientes, 0):
            recipientes.add(m.group("n"))
    return valores, recipientes


def _r2_do_pedido(contexto: _Contexto, expressao: str, valores: set[str], recipientes: set[str]) -> bool:
    """The (uncoerced) expression is a request body/query value: `req.body.x`, a bound value, `container.x`."""
    ling, e = contexto.linguagem, expressao.strip()
    raizes = _R2_REQ[ling] + (r"|(?:" + "|".join(map(re.escape, recipientes)) + ")" if recipientes else "")
    return e in valores or re.fullmatch(r"(?:" + raizes + r")" + _R2_SEL[ling] + "+", e) is not None


def _r2_inteiro(contexto: _Contexto, expressao: str, recipientes: set[str]) -> bool:
    """The expression is a whole request object (`req.query`, `request.json`, a container name)."""
    ling, e = contexto.linguagem, expressao.strip()
    raizes = _R2_REQ_INTEIRO[ling] + (r"|(?:" + "|".join(map(re.escape, recipientes)) + ")" if recipientes else "")
    return re.fullmatch(r"(?:" + raizes + r")", e) is not None


def _r2_coercivo(contexto: _Contexto, nome: str) -> bool:
    """A same-file helper whose every return is a coercion (or a literal): its result is never an operator object."""
    chave = ("recall7b_coercivo", contexto.caminho, nome)
    memo = contexto.indice._resumos
    if chave not in memo:
        memo[chave] = False
        definicoes = [(a, b) for n, a, b in contexto.indice.funcoes(contexto.caminho) if n == nome]
        if len(definicoes) == 1:
            ini, fim = definicoes[0]
            contexto.indice.gastar((fim - ini) // 8 + 1)
            retornos = _retornos(contexto.linguagem, contexto.codigo[ini:fim + 1])
            memo[chave] = bool(retornos) and all(
                _R2_COERCAO.match(e.strip().rstrip(";").strip()) or _R2_COERCAO_FIM.search(e.strip().rstrip(";").strip())
                or _LITERAL_PURO.match(e.strip().rstrip(";")) or re.fullmatch(r"\s*\x60[^\x60]*\x60\s*;?\s*", e)
                for _, e, _ in retornos)
    return memo[chave]


def _r2_valor(contexto: _Contexto, expressao: str, valores: set[str], recipientes: set[str], nivel: int) -> bool:
    """The value expression carries an uncoerced request body/query value (or a whole request object)."""
    e = re.sub(r"^\s*await\s+", "", expressao.strip())
    if nivel > 4 or not e:
        return False
    if _r2_do_pedido(contexto, e, valores, recipientes) or _r2_inteiro(contexto, e, recipientes):
        return True
    if _R2_COERCAO.match(e) or _R2_COERCAO_FIM.search(e) or e[0] in "\"'\x60" or re.fullmatch(r"-?\d[\w.]*", e):
        return False
    if _R2_PARSER.match(e):
        args = _argumentos(e)
        return bool(args) and any(_R2_REQ_TEXTO[contexto.linguagem].match(t) is not None
                                  or _r2_valor(contexto, t, valores, recipientes, nivel + 1)
                                  for t in _r2_texto_de(args[0]))
    chamada = re.match(r"^(?:(?P<q>[\w$.]+)\.)?(?P<f>[A-Za-z_$][\w$]*)\s*\(", e)
    if chamada and _fim_chamada(e) == len(e):
        if not chamada.group("q") and _r2_coercivo(contexto, chamada.group("f")):
            return False
        # an unknown (or pass-through) call keeps its arguments' data
        return any(_r2_valor(contexto, a, valores, recipientes, nivel + 1) for a in _argumentos(e))
    return False


def _r2_texto_de(expressao: str) -> list[str]:
    """L1: the expressions whose text a parser argument carries: a string coercion (`String(x)`, `str(x)`,
    `x.toString()`, `"" + x`) or a template (`${x}`) only re-texts its data, and the parser rebuilds objects."""
    e = expressao.strip()
    m = re.fullmatch(r"(?:String|str)\(\s*(?P<x>.+)\s*\)", e)
    if m and _fim_chamada(e) == len(e):
        return [e] + _r2_texto_de(m.group("x"))
    m = re.fullmatch(r"(?P<x>.+?)\s*\.\s*toString\(\s*\)", e)
    if m:
        return [e] + _r2_texto_de(m.group("x"))
    if e[:1] == "\x60":
        return [e] + [x for t in re.findall(r"\$\{([^{}]*)\}", e) for x in _r2_texto_de(t)]
    partes = [p for p in re.split(r"\s\+\s", e) if p.strip()]
    if len(partes) > 1:
        return [e] + [x for p in partes for x in _r2_texto_de(p)]
    return [e]


def _r2_filtro(texto: str) -> list[str] | None:
    """Top-level value expressions of the object literal starting at texto[0] == '{' (shorthand keys included);
    nested object/array values are skipped."""
    nivel, partes, marca = 0, [], 1
    cego = _cego(texto)
    for k, c in enumerate(cego):
        if c in "([{":
            nivel += 1
        elif c in ")]}":
            nivel -= 1
            if nivel == 0:
                partes.append(texto[marca:k])
                break
        elif c == "," and nivel == 1:
            partes.append(texto[marca:k])
            marca = k + 1
    else:
        return None
    valores = []
    for parte in partes:
        p = parte.strip()
        if not p or p.startswith("..."):
            continue
        dois = _cego(p).find(":")
        valor = p[dois + 1:].strip() if dois >= 0 else p
        if not valor.startswith(("{", "[")):
            valores.append(valor)
    return valores


def _r7b_funcao(indice, caminho: str, i: int) -> tuple[str, int, int] | None:
    """Innermost named function enclosing line i (per-file line index built once, charged by the span walked)."""
    chave = ("recall7b_donos", caminho)
    if chave not in indice._resumos:
        funcoes = sorted(indice.funcoes(caminho), key=lambda f: (f[1], -f[2]))
        dono = [-1] * len(indice.codigo(caminho))
        indice.gastar(len(dono) // 8 + sum(fim - ini + 1 for _, ini, fim in funcoes) // 32 + 1)
        for n, (_, ini, fim) in enumerate(funcoes):  # later (inner) definitions overwrite outer ones
            for k in range(ini, min(fim, len(dono) - 1) + 1):
                dono[k] = n
        indice._resumos[chave] = (funcoes, dono)
    funcoes, dono = indice._resumos[chave]
    return funcoes[dono[i]] if 0 <= i < len(dono) and dono[i] >= 0 else None


def _r7b_chamadas(indice, linguagem: str) -> dict[str, list[tuple[str, int]]]:
    """Call sites `name(` of every analysed file of the language (built once; 1/8 unit per line)."""
    chave = ("recall7b_chamadas", linguagem)
    if chave not in indice._resumos:
        mapa: dict[str, list[tuple[str, int]]] = {}
        for c, (ling, _) in indice.arquivos.items():
            if ling != linguagem:
                continue
            codigo = indice.codigo(c)
            indice.gastar(len(codigo) // 8 + 1)
            for j, linha in enumerate(codigo):
                for m in re.finditer(r"(?<![\w$])([A-Za-z_$][\w$]*)\s*\(", _sem_textos(linha)):
                    lista = mapa.setdefault(m.group(1), [])
                    if not lista or lista[-1] != (c, j):
                        lista.append((c, j))
        indice._resumos[chave] = mapa
    return indice._resumos[chave]


def _r7b_contexto(indice, lente_: Lente, caminho: str) -> _Contexto:
    """One memoized per-file context for scans that judge lines of other files."""
    chave = ("recall7b_contexto", lente_.id, caminho)
    if chave not in indice._resumos:
        ling, linhas = indice.arquivos[caminho]
        indice.gastar(len(linhas) // 8 + 1)
        indice._resumos[chave] = _Contexto(ling, linhas, _r7b_logicas(indice, caminho), "\n".join(linhas), lente_,
                                           indice, indice.codigo(caminho), caminho)
    return indice._resumos[chave]


def _r2_nosql(contexto: _Contexto) -> dict:
    saida, codigo = {}, contexto.codigo
    for i in _r7b_inicios(contexto):
        if not _R2_CHAMADA.search(codigo[i]):
            continue
        logica = contexto.logicas[i][0]
        m = _R2_CHAMADA.search(logica)
        if not m:
            continue
        args = _argumentos(logica[m.end() - 1:])
        primeiro = args[0].strip() if args else ""
        if not primeiro or re.match(r"(?:async\s+)?(?:\(|function\b|[\w$]+\s*=>)", primeiro) or "=>" in primeiro:
            continue  # Array.prototype.find(callback) and friends
        ini, _, proprio = _r7b_escopo(contexto, i)
        contexto.indice.gastar(CUSTO_7B_LINHA + (i - ini) // 8)
        valores, recipientes = _r2_origens(contexto, ini, i) if proprio else (set(), set())
        if not primeiro.startswith("{"):  # R2a: the whole filter is (parsed / merged) request data
            if _r2_valor(contexto, primeiro, valores, recipientes, 0):
                saida[i + 1] = True
            continue
        valores_filtro = _r2_filtro(logica[m.end():].lstrip())
        if not valores_filtro:
            continue
        abertos = []
        for v in valores_filtro:
            if _r2_valor(contexto, v, valores, recipientes, 0):
                bare = re.fullmatch(r"[A-Za-z_$][\w$]*", v)
                abertos.append(not ((bare and (_r7b_typeof_guardado(contexto, v, ini, i) or _protegido(contexto, v, i)))
                                    or _r2_tipado_na_rota(contexto, v, ini, i)))
            elif proprio and re.fullmatch(r"[A-Za-z_$][\w$]*", v) and not _r7b_typeof_guardado(contexto, v, ini, i):
                chamadores = _r2_chamadores(contexto, v, i)  # R2b one level: a repository parameter
                if chamadores is not None:
                    abertos.append(chamadores)
        if abertos:
            saida[i + 1] = any(abertos)
    return saida


_R2_ESCALAR = re.compile(r"\btype\s*:\s*(?:[\"'](?:string|integer|number|boolean)[\"']|\[(?P<l>[^\]\n]*)\])|\benum\s*:")
_R2_PARTE_FASTIFY = {"body": r"body", "query": r"(?:querystring|query)", "params": r"params"}
_R2_EV_ESCALAR = r"\.(?:isString|isInt|isNumeric|isFloat|isBoolean|isEmail|isUUID|isMongoId|isAlphanumeric|isAlpha|isISO8601|toInt|toFloat|toBoolean)\("


def _r2_bloco(texto: str, cabeca: str) -> str | None:
    """Body of the first `cabeca {...}` object in texto (balanced braces, strings blanked), or None."""
    m = re.search(cabeca + r"\s*\{", texto)
    if not m:
        return None
    cego, nivel = _cego(texto), 0
    for k in range(m.end() - 1, len(texto)):
        if cego[k] == "{":
            nivel += 1
        elif cego[k] == "}":
            nivel -= 1
            if nivel == 0:
                return texto[m.end():k]
    return None


def _r2_campo_do_pedido(contexto: _Contexto, v: str, ini: int, i: int) -> tuple[str, str] | None:
    """(request part, field) of a TS operand `req.body.f` / `request.query.f`, or of a name destructured from one."""
    m = re.fullmatch(r"\s*(?:req|request)\.(?P<p>body|query|params)(?:\?\.|\.)(?P<f>[\w$]+)\s*", v)
    if m:
        return m.group("p"), m.group("f")
    if not re.fullmatch(r"[A-Za-z_$][\w$]*", v.strip()):
        return None
    for k in range(i - 1, ini - 1, -1):
        d = re.match(r"\s*(?:const|let|var)\s*\{(?P<n>[^}\n]*)\}\s*(?::[^=\n]{1,80})?=\s*(?:req|request)\.(?P<p>body|query|params)\b",
                     contexto.codigo[k])
        if d:
            for parte in d.group("n").split(","):
                chave, _, alias = parte.split("=")[0].partition(":")
                if (alias or chave).strip() == v.strip():
                    return d.group("p"), chave.strip()
    return None


def _r2_tipado_na_rota(contexto: _Contexto, v: str, ini: int, i: int) -> bool:
    """F-027: the same route validates the field as a scalar and rejects on failure: a Fastify route `schema`
    (`properties.f.type` string/integer/number/boolean or `enum`; a type list with 'object'/'array' does not count),
    or express-validator `body('f').isString()`-style chains with a `validationResult` abort in the handler. zod/Joi
    results and class-validator DTOs are not request roots for R2 (never tracked as request data)."""
    if contexto.linguagem != "typescript":
        return False
    campo = _r2_campo_do_pedido(contexto, v, ini, i)
    if campo is None:
        return False
    parte, f = campo
    contexto.indice.gastar(CUSTO_7B_LINHA)
    rota = _r2_rota_da_funcao(contexto, ini)
    if rota is None:
        return False
    esquema = _r2_bloco(rota, r"\bschema\s*:")
    if esquema is not None:
        secao = _r2_bloco(esquema, r"\b" + _R2_PARTE_FASTIFY[parte] + r"\s*:")
        props = _r2_bloco(secao, r"\bproperties\s*:") if secao is not None else None
        definicao = _r2_bloco(props, r"(?<![\w$])[\"']?" + re.escape(f) + r"[\"']?\s*:") if props is not None else None
        if definicao is not None and _r2_def_escalar(definicao):
            return True
    corpo = "\n".join(contexto.codigo[ini:i + 1])
    cadeia = re.search(r"(?<![\w$.])" + _R2_EV_PARTE[parte] + r"\(\s*[\"']" + re.escape(f) + r"[\"']\s*\)[^\n]*?" + _R2_EV_ESCALAR,
                       rota)
    aborta = re.search(r"\bvalidationResult\(", corpo) and re.search(
        r"if\s*\(\s*!\s*[\w$]+\.isEmpty\(\)\s*\)\s*\{?\s*(?:return|throw)\b|\.throw\(\s*\)", corpo)
    return bool(cadeia and aborta)


# express-validator location helpers: `body('f')` validates req.body.f only (`check` covers every location)
_R2_EV_PARTE = {"body": r"(?:body|check)", "query": r"(?:query|check)", "params": r"(?:param|check)"}
_R2_ROTA = re.compile(r"(?<![\w$.])(?:app|fastify|server|router|instance|api)\.(?:get|post|put|patch|delete|route|all)"
                      r"\s*(?:<[^>\n]*>)?\s*\(")


def _r2_def_escalar(definicao: str) -> bool:
    """Every `type:` in the field schema (anyOf/oneOf branches included) is scalar, or the field is an `enum`."""
    tipos = re.findall(r"\btype\s*:\s*(\[[^\]\n]*\]|[\"'][\w-]*[\"'])", definicao)
    if not tipos:
        return re.search(r"\benum\s*:", definicao) is not None and not re.search(r"\b(?:anyOf|oneOf)\s*:", definicao)
    return all(re.fullmatch(r"\[?\s*(?:[\"'](?:string|integer|number|boolean|null)[\"']\s*,?\s*)+\]?", t) for t in tipos)


def _r2_rota_da_funcao(contexto: _Contexto, ini: int) -> str | None:
    """L1: text of the route call that owns the handler starting at line ini: the call it is an inline argument of,
    or, for a named handler, its only reference in the file when that is an argument of a route call."""
    codigo = contexto.codigo
    antes = "\n".join(codigo[max(0, ini - 80):ini + 1])
    corte = max((m.end() for m in _R2_ROTA.finditer(antes)), default=None)
    if corte is not None:
        rota = antes[corte:]
        cego = _cego(rota)
        if 1 + cego.count("(") - cego.count(")") >= 1:  # the route call is still open at the handler: inline
            return rota
    funcao = _r7b_funcao(contexto.indice, contexto.caminho, ini)
    if funcao is None or funcao[1] != ini:
        return None
    nome = re.compile(r"(?<![\w$.])" + re.escape(funcao[0]) + r"(?![\w$])")
    usos = [(k, m) for k in range(len(codigo)) if not funcao[1] <= k <= funcao[2] for m in nome.finditer(codigo[k])]
    contexto.indice.gastar(len(codigo) // 8 + 1)
    if len(usos) != 1:
        return None
    k, m = usos[0]
    if not re.match(r"\s*\)", codigo[k][m.end():]):
        return None
    texto = "\n".join(codigo[max(0, k - 40):k] + [codigo[k][:m.start()]])
    corte = max((r.end() for r in _R2_ROTA.finditer(texto)), default=None)
    if corte is None:
        return None
    rota = texto[corte:]
    cego = _cego(rota)
    return rota if cego.count("(") - cego.count(")") == 0 else None


def _r2_chamadores(contexto: _Contexto, parametro: str, i: int) -> bool | None:
    """`parametro` is a parameter of the named function enclosing line i: whether some call of that function in the
    analysed files (same language) passes an uncoerced, unguarded request body/query value in that position; None
    when it is not a parameter. Memoized per (file, function, parameter)."""
    indice = contexto.indice
    funcao = _r7b_funcao(indice, contexto.caminho, i)
    if funcao is None:
        return None
    nome, ini, _ = funcao
    memo = ("recall7b_parametro", contexto.caminho, ini, parametro)
    if memo in indice._resumos:
        return indice._resumos[memo]
    indice._resumos[memo] = None
    indice.gastar((i - ini) // 8 + 1)
    params = _parametros(contexto.linguagem, contexto.codigo, ini, nome)
    if parametro not in params or any(_reatribui(contexto.codigo[k], parametro) for k in range(ini + 1, i)):
        return None
    posicao = params.index(parametro)
    chave = ("recall7b_chamadores", contexto.lente.id, contexto.linguagem, nome, posicao)
    if chave not in indice._resumos:
        indice._resumos[chave] = False
        sitios = _r7b_chamadas(indice, contexto.linguagem).get(nome, ())
        chamada = None  # compiled on the first real call site (most helpers have none)
        for c, j in sitios:
            if _r7b_funcao(indice, c, j) is not None and _r7b_funcao(indice, c, j)[1] == j \
                    and _r7b_funcao(indice, c, j)[0] == nome:
                continue  # the definition line itself
            indice.gastar(CUSTO_7B_LINHA)
            outro = _r7b_contexto(indice, contexto.lente, c)
            logica = outro.logicas[j][0]
            chamada = chamada or re.compile(r"(?<![\w$])" + re.escape(nome) + r"\s*\(")
            k = chamada.search(logica)
            args = _argumentos(logica[k.start():]) if k else []
            if len(args) <= posicao:
                continue
            a = args[posicao].strip()
            ini_c, _, proprio_c = _r7b_escopo(outro, j)
            indice.gastar((j - ini_c) // 8 + 1)
            valores, recipientes = _r2_origens(outro, ini_c, j) if proprio_c else (set(), set())
            if _r2_valor(outro, a, valores, recipientes, 0) and not (
                    re.fullmatch(r"[A-Za-z_$][\w$]*", a) and (_r7b_typeof_guardado(outro, a, ini_c, j)
                                                              or _protegido(outro, a, j))):
                indice._resumos[chave] = True
                break
    indice._resumos[memo] = indice._resumos[chave]
    return indice._resumos[memo]


_R2_GO_PEDIDO = re.compile(r"\.(?:Query|QueryMap|PostFormMap|PostForm|Param|FormValue|QueryParam|QueryParams|FormParams|"
                           r"PostFormValue|DefaultQuery|GetQuery)\(|\b\w+\.(?:Form|PostForm|URL)\b|\.Request\.(?:Form|URL)\b")


def _r2_go_mapas_decodificados(codigo: list[str], ini: int, i: int) -> set[str]:
    """Names of untyped maps (`map[string]interface{}`/`any`, `bson.M`) filled from the request body in [ini, i)."""
    declara = re.compile(r"\bvar\s+(?P<a>\w+)\s+(?:map\[string\](?:interface\{\}|any)|bson\.M)(?!\w)"
                         r"|(?<![\w.])(?P<b>\w+)\s*:=\s*(?:map\[string\](?:interface\{\}|any)|bson\.M)\{\}")
    mapas = {m.group("a") or m.group("b") for k in range(ini, i) for m in declara.finditer(codigo[k])}
    return {n for n in mapas if any(re.search(r"(?:Bind\w*|Decode|Unmarshal)\([^()\n]*&" + re.escape(n) + r"\b", codigo[k])
                                    for k in range(ini, i))}


def _r2_go_de_mapa(linha: str, valor_cru: re.Pattern | None) -> str | None:
    """`code, ok := body["code"]` / `code := body["code"]` (no type assertion to a scalar): the bound name."""
    if valor_cru is None:
        return None
    m = re.match(r"\s*(?P<n>[A-Za-z_]\w*)\s*(?:,\s*\w+\s*)?:?=\s*(?P<r>[^\n]*)$", linha)
    if not m or not valor_cru.match(m.group("r")) or re.search(r"\]\s*\.\(\s*(?:string|int\d*|float\d*|bool)\s*\)", m.group("r")):
        return None
    return m.group("n")


_R2_GO_MAPA_PEDIDO = re.compile(r"\.(?:QueryMap|PostFormMap)\(|\.(?:Request\.)?(?:Form|PostForm)\s*[,}]|\.URL\.Query\(\)\s*[,}]")


def _r2_go_literal_do_pedido(resto: str) -> bool:
    """L1: a `bson.M{..}` literal whose KEY is a request accessor read (`bson.M{c.Query("f"): v}`: the client picks
    the field or a `$` operator), or whose value is a whole request map (`c.QueryMap(..)`, `r.Form`). A scalar
    request string as a value (`bson.M{"name": c.Query("name")}`) is not an operator object: not this sink."""
    cego = _cego(resto)
    nivel, inicio = 1, 0
    for k, c in enumerate(cego):
        if c in "([{":
            nivel += 1
        elif c in ")]}":
            nivel -= 1
            if nivel == 0:
                break
        elif c == ":" and nivel == 1 and _R2_GO_PEDIDO.search(resto[inicio:k]):
            return True
        elif c == "," and nivel == 1:
            inicio = k + 1
    return _R2_GO_MAPA_PEDIDO.search(resto[:k + 1]) is not None


def _r2_go_mapa(contexto: _Contexto) -> dict:
    """R2a Go: `filter[k] = v` on a bson.M/bson.D of the function whose key comes from request data (directly, as a
    name bound from a request accessor, or as a range variable over request data bound by Bind/Decode/Query), or
    whose value is taken from an untyped map decoded from the request body (`body["user"]`, also inside `bson.M{..}`)."""
    saida, codigo = {}, contexto.codigo
    for i, linha in enumerate(codigo):
        m = re.match(r"^\s*(?P<m>[A-Za-z_]\w*)\[\s*(?P<k>[^\]\n]+?)\s*\]\s*=(?!=)\s*(?P<v>[^\n]*)", linha)
        literal = re.search(r"\bbson\.M\s*\{", linha) if not m else None
        if not m and not literal:
            continue
        ini, _, proprio = _r7b_escopo(contexto, i)
        if not proprio:
            continue
        contexto.indice.gastar(CUSTO_7B_LINHA + (i - ini) // 8)
        decodificados = _r2_go_mapas_decodificados(codigo, ini, i)
        valor_cru = re.compile(r"(?<![\w.])(?:" + "|".join(map(re.escape, decodificados)) + r")\s*\[") if decodificados else None
        if literal:
            resto = linha[literal.end():]
            derivados = {n for k in range(ini, i) for n in [_r2_go_de_mapa(codigo[k], valor_cru)] if n}
            usa = re.compile(r":\s*(?:" + "|".join(map(re.escape, derivados)) + r")\s*[,}]") if derivados else None
            if valor_cru is not None and (valor_cru.search(resto) or (usa is not None and usa.search(resto))):
                saida[i + 1] = True
            elif _r2_go_literal_do_pedido(resto):
                saida[i + 1] = True
            continue
        mapa = re.escape(m.group("m"))
        if not any(re.search(r"(?<![\w.])" + mapa + r"\s*:?=\s*(?:bson\.(?:M|D)\s*\{|make\(\s*bson\.M\b)|\bvar\s+"
                             + mapa + r"\s*=?\s*bson\.(?:M|D)\b", codigo[k]) for k in range(ini, i)):
            continue
        chave = m.group("k")
        if _R2_GO_PEDIDO.search(chave) or (valor_cru is not None and valor_cru.search(m.group("v"))):
            saida[i + 1] = True
            continue
        if not re.fullmatch(r"[a-z_]\w*", chave):
            continue
        k_ult = next((k for k in range(i - 1, ini - 1, -1) if _reatribui(codigo[k], chave)), None)
        if k_ult is not None and not re.match(r"^\s*for\b", codigo[k_ult]):
            if _R2_GO_PEDIDO.search(codigo[k_ult][codigo[k_ult].find("=") + 1:]):  # `field := c.Query("field")`
                saida[i + 1] = not _protegido(contexto, chave, i)
            continue
        for h in range(i - 1, ini - 1, -1):
            laco = re.match(r"^\s*for\s+(?P<a>\w+)\s*(?:,\s*(?P<b>\w+)\s*)?:=\s*range\s+(?P<e>[^{\n]+?)\s*\{", codigo[h])
            if not laco or chave not in (laco.group("a"), laco.group("b")) or _fim_chaves(codigo, h) < i:
                continue
            expr, raiz = laco.group("e"), re.match(r"\s*([A-Za-z_]\w*)", laco.group("e"))
            r = re.escape(raiz.group(1)) if raiz else None
            do_pedido = bool(_R2_GO_PEDIDO.search(expr)) or bool(r and any(
                re.search(r"(?:Bind\w*|Decode|Unmarshal)\([^()\n]*&" + r + r"\b|(?<![\w.])" + r + r"\s*:?=\s*[^\n]*"
                          + _R2_GO_PEDIDO.pattern, codigo[k]) for k in range(ini, h)))
            if do_pedido:
                saida[i + 1] = not _protegido(contexto, chave, i)
            break
    return saida


# --- R4: a value of a secret-bearing auto-serializable type serialized into a response (segredos) ---
_R4_SEGREDO = re.compile(r"(?i)(?:pass(?:wd|word|phrase)|senha|secret|segredo|api_?key|apikey|access_?key|private_?key|"
                         r"priv_?key|signing_?key|encryption_?key|client_?secret|credential|credencial|"
                         r"token(?!_?(?:types?|count|limit|len|ids?|expir\w*|ttl)$))")
# a secret-named field that only describes the secret (a flag, a counter, a timestamp, a policy) carries none
_R4_NOME_INERTE = re.compile(r"(?:At|Expired|Changed|Set|Required|Enabled|Count|Hint|Policy|Length|Type|Types|Expiry|"
                             r"Expires|Ttl)$|_(?:at|expired|changed|set|required|enabled|count|hint|policy|length|type|"
                             r"types|expiry|expires|ttl)$")
_R4_TIPO_INERTE = re.compile(
    r"^\s*(?:Option<|Optional<|Optional\[|\*|&)?\s*(?:bool|boolean|Boolean|int|long|short|byte|Integer|Long|Short|"
    r"Double|Float|double|float|BigDecimal|BigInteger|i8|i16|i32|i64|i128|isize|u16|u32|u64|u128|usize|f32|f64|"
    r"int\d*|uint\d*|float\d+|Instant|LocalDateTime|LocalDate|OffsetDateTime|ZonedDateTime|Date|Timestamp|Duration|"
    r"time\.Time|time\.Duration|(?:chrono::)?DateTime<[^<>]*>|NaiveDateTime|NaiveDate|datetime|date|timedelta)"
    r"\s*[>\]]?\s*$")
_R4_RESPOSTA = {
    "rust": re.compile(r"(?<![\w:])Json\(|\bserde_json::to_(?:string|string_pretty|vec|value|writer)\(|"
                       r"\bHttpResponse::\w+\(\)\s*\.json\("),
    "go": re.compile(r"\.(?:JSON|IndentedJSON|JSONP|PureJSON|SecureJSON)\(\s*[^,()\n]+,|\bjson\.NewEncoder\([^()\n]*\)\.Encode\("),
    "java": re.compile(r"\bResponseEntity\.ok\(|\bResponseEntity\.(?:status\([^()\n]*\)|created\([^()\n]*\)|accepted\(\))"
                       r"\s*\.body\("),
    "python": re.compile(r"\bjsonify\(|\bJSONResponse\("),
}
_R4_REF = re.compile(r"(?:(?P<q>[A-Za-z_][\w.]*)\.)?(?P<t>[A-Z]\w*)")


def _r4_campo_secreto(nome: str, tipo: str) -> bool:
    return bool(_R4_SEGREDO.search(nome)) and not _R4_NOME_INERTE.search(nome) and not _R4_TIPO_INERTE.match(tipo)


def _r4_pacote(indice, caminho: str) -> str:
    """Package of a file: Java `package` declaration, else its directory (Go); Python/Rust: the file itself."""
    ling = indice.arquivos[caminho][0]
    if ling == "java":
        for linha in indice.codigo(caminho)[:60]:
            p = re.match(r"\s*package\s+([\w.]+)\s*;", linha)
            if p:
                return p.group(1)
    if ling in ("java", "go"):
        return posixpath.dirname(caminho.replace("\\", "/"))
    return caminho


def _r4_importados(indice, caminho: str) -> dict[str, str]:
    """Java: simple name -> package of each single-type import of the file."""
    chave = ("recall7b_importados", caminho)
    if chave not in indice._resumos:
        saida = {}
        if indice.arquivos[caminho][0] == "java":
            for linha in indice.codigo(caminho)[:200]:
                m = re.match(r"\s*import\s+([\w.]+)\.([A-Z]\w*)\s*;", linha)
                if m:
                    saida[m.group(2)] = m.group(1)
        indice._resumos[chave] = saida
    return indice._resumos[chave]


def _r4_resolver(indice, linguagem: str, pacote: str, caminho: str, q: str | None, nome: str) -> list[tuple[str, str]]:
    """Index keys a type reference resolves to: an explicit qualifier, then a Java import, then the same package;
    a single candidate; else every candidate (ambiguous, unresolvable: fail closed)."""
    tipos = _r4_tipos(indice, linguagem)
    candidatos = tipos["por_nome"].get(nome, [])
    if not candidatos:
        return []
    if q and linguagem == "go":
        return _r4_go_qualificado(indice, caminho, q.split(".")[-1], candidatos)
    if q and linguagem == "java":
        externo = q.split(".")[-1]
        if externo[:1].isupper():  # L2: a nested type `Outer.Inner`, indexed under that dotted name
            aninhados = tipos["por_nome"].get(externo + "." + nome, [])
            importado = _r4_importados(indice, caminho).get(externo) if caminho in indice.arquivos else None
            if importado is not None:
                return [k for k in aninhados if k[0] == importado]
            return [k for k in aninhados if k[0] == pacote] or aninhados
        return [k for k in candidatos if k[0] == q]
    importado = _r4_importados(indice, caminho).get(nome) if caminho in indice.arquivos else None
    if importado is not None:  # a Java single-type import shadows same-package types
        return [k for k in candidatos if k[0] == importado]
    mesmo = [k for k in candidatos if k[0] == pacote]
    return mesmo or candidatos


def _r4_go_nome_pacote(indice, diretorio: str) -> str:
    """Go `package` clause of the analysed files in a directory (its basename when none is found)."""
    chave = ("recall7b_go_pacote", diretorio)
    if chave not in indice._resumos:
        nome = posixpath.basename(diretorio)
        for c, (ling, _) in indice.arquivos.items():
            if ling == "go" and posixpath.dirname(c.replace("\\", "/")) == diretorio:
                p = next((m.group(1) for l in indice.codigo(c)[:40] for m in [re.match(r"\s*package\s+(\w+)", l)] if m), None)
                if p:
                    nome = p
                    break
        indice._resumos[chave] = nome
    return indice._resumos[chave]


def _r4_go_importacoes(indice, caminho: str) -> list[tuple[str | None, str]]:
    """(alias or None, import path) of each import of a Go file."""
    chave = ("recall7b_go_importacoes", caminho)
    if chave not in indice._resumos:
        saida, bloco = [], False
        for linha in indice.codigo(caminho)[:200]:
            if re.match(r"\s*import\s*\(\s*$", linha):
                bloco = True
                continue
            if bloco and re.match(r"\s*\)", linha):
                bloco = False
                continue
            m = re.match(r"\s*(?:import\s+)?(?P<a>[A-Za-z_]\w*|\.)?\s*\"(?P<p>[^\"\n]+)\"", linha)
            if m and (bloco or re.match(r"\s*import\b", linha)):
                saida.append((m.group("a"), m.group("p")))
        indice._resumos[chave] = saida
    return indice._resumos[chave]


def _r4_go_qualificado(indice, caminho: str, q: str, candidatos: list) -> list:
    """L2: a Go qualifier resolved through the file's imports: an alias names its import, else the imported
    directory's `package` clause does (versioned dirs `models/v2` keep package `models`); the import path matches a
    type's directory by its trailing path segments. Without a matching import: the directory basename or package."""
    def casa(caminho_imp: str, diretorio: str) -> bool:
        return caminho_imp == diretorio or caminho_imp.endswith("/" + diretorio) or (
            posixpath.basename(caminho_imp) == posixpath.basename(diretorio) and bool(diretorio))
    importes = _r4_go_importacoes(indice, caminho) if caminho in indice.arquivos else []
    saida = []
    for apelido, caminho_imp in importes:
        for k in candidatos:
            if casa(caminho_imp, k[0]) and (apelido or _r4_go_nome_pacote(indice, k[0])) == q and k not in saida:
                saida.append(k)
    if saida or importes and any(a == q for a, _ in importes):
        return saida
    return [k for k in candidatos if posixpath.basename(k[0]) == q or _r4_go_nome_pacote(indice, k[0]) == q]


def _r4_tipos(indice, linguagem: str) -> dict:
    """Auto-serializable types of every analysed file of the language, keyed by (package, name): which carry a
    secret-named serialized field, directly or through a field of another such type (cached; 1/8 unit per line,
    one unit per type per fixpoint round)."""
    chave = ("recall7b_tipos", linguagem)
    if chave not in indice._resumos:
        tipos = {"por_nome": {}, "segredo": set()}
        indice._resumos[chave] = tipos  # set before resolution below (which reads `por_nome`)
        diretos, refs = {}, {}
        for c, (ling, _) in indice.arquivos.items():
            if ling != linguagem:
                continue
            codigo = indice.codigo(c)
            indice.gastar(len(codigo) // 8 + 1)
            pacote = _r4_pacote(indice, c)
            for nome, campos in _R4_PARSERS[linguagem](codigo):
                k = (pacote, nome)
                tipos["por_nome"].setdefault(nome, [])
                if k not in tipos["por_nome"][nome]:
                    tipos["por_nome"][nome].append(k)
                diretos[k] = diretos.get(k, False) or any(_r4_campo_secreto(f, t) for f, t in campos)
                refs.setdefault(k, []).extend((c, m.group("q"), m.group("t")) for _, t in campos
                                              for m in _R4_REF.finditer(t))
        aninhados = {k: {r for c, q, t in lista for r in _r4_resolver(indice, linguagem, k[0], c, q, t)}
                     for k, lista in refs.items()}
        segredo = {k for k, d in diretos.items() if d}
        mudou = True
        while mudou:
            indice.gastar(len(aninhados) + 1)
            novos = {k for k, ts in aninhados.items() if k not in segredo and ts & segredo}
            segredo |= novos
            mudou = bool(novos)
        tipos["segredo"] = segredo
    return indice._resumos[chave]


def _r4_rust(codigo: list[str]):
    serializavel, derivando = False, None
    for i, linha in enumerate(codigo):
        if derivando is not None or re.match(r"\s*#\[derive\(", linha):  # derive lists may span lines
            derivando = (derivando or "") + " " + linha
            if ")]" in linha:
                serializavel = serializavel or bool(re.search(r"\bSerialize\b", derivando))
                derivando = None
            continue
        if re.match(r"\s*#\[", linha) or not linha.strip():
            continue
        m = re.match(r"\s*(?:pub(?:\([^)\n]*\))?\s+)?struct\s+(?P<n>\w+)[^{;(\n]*\{\s*$", linha)
        if m and serializavel:
            campos, pular = [], False
            for linha_c in codigo[i + 1:_fim_chaves(codigo, i)]:
                if re.match(r"\s*#\[serde\([^\n]*\bskip(?:_serializing)?\b(?!_)", linha_c):
                    pular = True
                    continue
                if not re.match(r"^\s*(?:pub\S*\s+)?[a-z_]\w*\s*:", linha_c):
                    continue
                f = re.match(r"\s*(?:pub(?:\([^)\n]*\))?\s+)?(?P<f>[a-z_]\w*)\s*:\s*(?P<t>.+?),?\s*$", linha_c)
                if f and not pular:
                    campos.append((f.group("f"), f.group("t")))
                pular = False  # any field-like line consumes the attribute
            yield m.group("n"), campos
        serializavel = False


def _r4_go(codigo: list[str]):
    for i, linha in enumerate(codigo):
        m = re.match(r"\s*type\s+(?P<n>\w+)\s+struct\s*\{\s*$", linha)
        if not m:
            continue
        campos = []
        for linha_c in codigo[i + 1:_fim_chaves(codigo, i)]:
            if re.search(r"\bjson:\"-\"", linha_c):
                continue
            f = re.match(r"\s*(?P<fs>[A-Z]\w*(?:\s*,\s*[A-Z]\w*)*)\s+(?P<t>[^\x60\n]+?)\s*(?:\x60[^\x60\n]*\x60)?\s*$", linha_c)
            e = re.match(r"\s*\*?(?P<t>[A-Z][\w.]*)\s*(?:\x60[^\x60\n]*\x60)?\s*$", linha_c)
            if f:
                campos += [(n.strip(), f.group("t")) for n in f.group("fs").split(",")]
            elif e:
                campos.append(("", e.group("t")))
        yield m.group("n"), campos


_R4_JSONIGNORE = re.compile(r"@JsonIgnore\b(?!Properties)|\bWRITE_ONLY\b")


def _r4_java_anotacoes(corpo: list[str], k: int) -> str:
    """The annotation lines immediately above line k (up to the previous `;`, `{` or `}`) plus line k itself."""
    partes, j = [corpo[k]], k - 1
    while j >= 0:
        if re.match(r"\s*(?:$|//|/\*|\*)", corpo[j]):  # L2: comment and blank lines between annotation and field
            j -= 1
            continue
        if _sem_textos(corpo[j]).rstrip().endswith((";", "{", "}")):
            break
        partes.append(corpo[j])
        j -= 1
    return " ".join(reversed(partes))


def _r4_java(codigo: list[str]):
    externos: list[tuple[int, str]] = []  # (end line, dotted name) of the enclosing classes (L2: nested types)
    for nome, campos, i, fim in _r4_java_classes(codigo):
        externos = [(f, n) for f, n in externos if f >= i]
        yield nome, campos
        if externos:
            yield externos[-1][1] + "." + nome, campos
        externos.append((fim, (externos[-1][1] + "." if externos else "") + nome))


def _r4_java_classes(codigo: list[str]):
    for i, linha in enumerate(codigo):
        m = re.match(r"\s*(?:(?:public|private|protected|static|final|abstract)\s+)*(?:class|record)\s+(?P<n>\w+)"
                     r"(?:<[^>\n]*>)?\s*(?P<rc>\([^)\n]*\))?", linha)
        if not m:
            continue
        fim = _fim_chaves(codigo, i)
        corpo = codigo[i:fim + 1]
        acima_classe = []
        for j in range(i - 1, max(-1, i - 12), -1):  # class-level annotations
            if not codigo[j].strip() or _sem_textos(codigo[j]).rstrip().endswith((";", "{", "}")):
                break
            acima_classe.append(codigo[j])
        anotacoes = " ".join(acima_classe)
        lombok = re.search(r"@(?:Data|Getter|Value)\b", anotacoes) is not None
        ignorados = set()
        for a in re.finditer(r"@JsonIgnoreProperties\((?P<a>[^)]*)\)", " ".join(acima_classe + [linha])):
            if re.search(r"\ballowGetters\s*=\s*true\b", a.group("a")):
                continue  # L2: the listed fields stay serialized
            ignorados |= set(re.findall(r"\"([^\"\n]+)\"", a.group("a")))
        campos = []
        if m.group("rc"):
            for comp in _argumentos(m.group("rc")):
                c = re.match(r"\s*(?P<a>(?:@[\w.]+(?:\([^)]*\))?\s+)*)(?P<t>[\w<>\[\], .?]+?)\s+(?P<f>\w+)\s*$", comp)
                if c and not _R4_JSONIGNORE.search(c.group("a")) and c.group("f") not in ignorados:
                    campos.append((c.group("f"), c.group("t")))
        getters = {}  # property -> hidden by @JsonIgnore
        for g in re.finditer(r"(?P<a>@JsonIgnore\b(?!Properties)[^\n]*\n\s*)?public\s+[^\n(=;]{1,120}?\b(?:get|is)"
                             r"(?P<p>[A-Z]\w*)\s*\(", "\n".join(corpo)):
            getters[g.group("p")] = getters.get(g.group("p"), False) or bool(g.group("a"))
        nivel = 0
        for k, linha_c in enumerate(corpo):
            sem = _sem_textos(linha_c)
            f = re.match(r"\s*(?:@[\w.]+(?:\([^)\n]*\))?\s*)*(?P<mod>(?:(?:public|private|protected|static|final|transient|"
                         r"volatile)\s+)*)(?P<t>[A-Z][\w<>\[\],.? ]*?|(?:char|byte|int|long|short|boolean|double|float)"
                         r"(?:\s*\[\s*\])*)\s+(?P<f>[a-z]\w*)\s*(?:=[^;\n]*)?;", linha_c)
            if nivel == 1 and f and "static" not in f.group("mod") and f.group("f") not in ignorados:
                propriedade = f.group("f")[:1].upper() + f.group("f")[1:]
                visivel = "public" in f.group("mod") or lombok or getters.get(propriedade) is False
                if visivel and not _R4_JSONIGNORE.search(_r4_java_anotacoes(corpo, k)):
                    campos.append((f.group("f"), f.group("t")))
            nivel += sem.count("{") - sem.count("}")
        yield m.group("n"), campos, i, fim


def _r4_python(codigo: list[str]):
    for i, linha in enumerate(codigo):
        m = re.match(r"(?P<r>\s*)class\s+(?P<n>\w+)\s*(?:\((?P<b>[^)\n]*)\))?\s*:", linha)
        if not m:
            continue
        acima = " ".join(codigo[max(0, i - 3):i])
        if not (re.search(r"@(?:dataclasses\.)?dataclass\b", acima) or re.search(r"\b(?:BaseModel|SQLModel)\b", m.group("b") or "")):
            continue
        campos, base = [], None
        for linha_c in codigo[i + 1:_fim_python(codigo, i, len(m.group("r"))) + 1]:
            if not linha_c.strip():
                continue
            base = _recuo(linha_c) if base is None else base
            f = re.match(r"\s*(?P<f>[A-Za-z_]\w*)\s*:\s*(?P<t>[^=\n]+?)\s*(?:=\s*(?P<d>.*))?$", linha_c)
            if _recuo(linha_c) != base or not f:
                continue
            if re.search(r"\bexclude\s*=\s*True\b|\bSecret(?:Str|Bytes)\b", f.group("t") + " " + (f.group("d") or "")):
                continue
            campos.append((f.group("f"), f.group("t")))
        yield m.group("n"), campos


_R4_PARSERS = {"rust": _r4_rust, "go": _r4_go, "java": _r4_java, "python": _r4_python}
_R4_DECLARACAO = {  # @v@: the serialized name; group t: its declared type text
    "rust": (r"\blet\s+(?:mut\s+)?@v@\s*:\s*&?(?P<t>[^=;\n]+?)\s*=", r"\blet\s+(?:mut\s+)?@v@\s*=\s*&?(?P<t>[A-Z]\w*)\s*(?:\{|::|\()",
             r"(?<![\w.])@v@\s*:\s*&?(?:mut\s+)?(?P<t>[A-Za-z_][\w:<>, ]*)"),
    "go": (r"\bvar\s+@v@\s+\*?(?P<t>[\w.\[\]*]+)", r"(?<![\w.])@v@\s*:?=\s*&?(?P<t>[A-Za-z]\w*(?:\.[A-Z]\w*)?)\s*\{",
           r"(?<![\w.])@v@\s+\*?(?P<t>[A-Za-z][\w.]*)\s*[,)]"),
    "java": (r"\b(?P<t>[A-Z][\w<>, ?.]*)\s+@v@\s*[=;,)]", r"\bvar\s+@v@\s*=\s*new\s+(?P<t>[A-Z][\w.]*)"),
    "python": (r"(?<![\w.])@v@\s*(?::\s*[^=\n]+?)?\s*=\s*(?P<t>[A-Z]\w*)\(", r"(?<![\w.])@v@\s*:\s*(?P<t>[A-Z][\w\[\], .|]*)"),
}


def _r4_tipo_do_argumento(contexto: _Contexto, argumento: str, i: int) -> list[tuple[str | None, str]]:
    """(qualifier, type name) references of the serialized value: a literal/constructor, or its declared type."""
    a = re.sub(r"^\s*(?:&\s*(?:mut\s+)?|\*)", "", argumento).strip()
    a = re.sub(r"(?:\.clone\(\)|\.to_owned\(\)|\?)+$", "", a).strip()
    literal = re.match(r"(?:new\s+)?(?:(?P<q>[\w.]+)(?:\.|::))?(?P<t>[A-Z]\w*)\s*(?:\{|\(|::new\b|::from\b)", a)
    if literal:
        q = literal.group("q") if contexto.linguagem in ("go", "java") else None
        return [(q, literal.group("t"))]
    if not re.fullmatch(r"[a-z_]\w*", a):
        return []
    ini, _, _ = _r7b_escopo(contexto, i)
    for k in range(i, ini - 1, -1):
        for forma in _R4_DECLARACAO[contexto.linguagem]:
            d = re.search(forma.replace("@v@", re.escape(a)), contexto.codigo[k])
            if d:
                return [(m.group("q") if contexto.linguagem in ("go", "java") else None, m.group("t"))
                        for m in _R4_REF.finditer(d.group("t"))]
    return []


def _r4_serializado(contexto: _Contexto) -> dict:
    ling, saida, codigo = contexto.linguagem, {}, contexto.codigo
    resposta = _R4_RESPOSTA[ling]
    tipos, pacote = None, None
    for i in _r7b_inicios(contexto):
        if not resposta.search(codigo[i]) or any(p.match(codigo[i]) for p in _DEFINICOES[ling]):
            continue
        contexto.indice.gastar(CUSTO_7B_LINHA)
        logica = contexto.logicas[i][0]
        for m in resposta.finditer(logica):
            args = _argumentos(logica[m.end() - 1:]) if logica[m.end() - 1] == "(" else _argumentos(logica[m.start():])
            if ling == "go" and m.group(0).startswith("."):
                args = _argumentos(logica[m.start():])[1:2]
            if not args:
                continue
            refs = _r4_tipo_do_argumento(contexto, args[0], i)
            if not refs:
                continue
            tipos = _r4_tipos(contexto.indice, ling) if tipos is None else tipos
            pacote = _r4_pacote(contexto.indice, contexto.caminho) if pacote is None else pacote
            if any(k in tipos["segredo"] for q, t in refs
                   for k in _r4_resolver(contexto.indice, ling, pacote, contexto.caminho, q, t)):
                saida[i + 1] = True
    return saida


# --- Code-level credits for JSON-defined 7b sinks (called from _por_ajudante; each credit removes the credited
# expression from the statement and requires that no sink pattern of the lens still matches) ---
_R1_PARSE_GO = re.compile(r"\.Parse\(\s*(?:string\(\s*)?(?P<v>[A-Za-z_]\w*)\s*\)?\s*\)")
_R1_TEMPLATE_PY = re.compile(r"(?:\bTemplate|\.from_string|\brender_template_string)\(\s*(?P<a>[^,)\n][^\n]*)")
_LIT_ARQ = r"(?:[rbu]?[\"'][^\"'{}\n]*[\"']|__file__|os\.path\.dirname\(\s*__file__\s*\))"
_CAMINHO_LITERAL = (r"(?:" + _LIT_ARQ + r"|os\.path\.join\(\s*" + _LIT_ARQ + r"(?:\s*,\s*" + _LIT_ARQ + r")*\s*\))")
_R1_LEITURA_PY = re.compile(
    r"(?:open\(\s*" + _CAMINHO_LITERAL + r"(?:\s*,\s*[^()\n]{0,80})?\)\.read\(\s*\)"
    r"|(?:pathlib\.)?Path\(\s*" + _CAMINHO_LITERAL + r"\s*\)(?:\s*/\s*" + _LIT_ARQ + r")*\.read_text\([^()\n]{0,60}\)"
    r"|(?:pkgutil\.get_data|importlib\.resources\.read_text|resources\.read_text)\(\s*" + _LIT_ARQ + r"\s*,\s*"
    + _LIT_ARQ + r"\s*\)(?:\.decode\([^()\n]{0,30}\))?)")
_R6_RAIZ_CONFIG = r"(?:(?:this|self|[a-z]\w{0,20})\.)?(?:cfg|config|conf|settings|opts|options|Config|Settings)\b"
_R6_DADO_PEDIDO = re.compile(
    r"\b(?:req|request|r|c|ctx)\.(?:body|query|params|Query|Param|FormValue|URL|PostForm|Form|QueryParam|getParameter)\b"
    r"|getParameter\(|FormValue\(|QueryParam\(|@RequestParam\b|\.Query\(")
_R7_TERNARIO = r"^\s*(?P<l>@L@)\.(?:contains|includes|has|containsKey)\(\s*(?P<x>[\w$]+)\s*\)\s*\?\s*(?P=x)\s*:\s*" + _LIT + r"\s*;?\s*$"
_R7_TERNARIO_PY = r"^\s*(?P<x>\w+)\s+if\s+(?P=x)\s+in\s+(?P<l>@L@)\s+else\s+" + _LIT + r"\s*$"


def _r1_go_literal(contexto: _Contexto, nome: str) -> bool:
    """Go: a package-level `//go:embed` variable or a `const` (the template text ships with the binary)."""
    arquivo = _do_arquivo(contexto)
    chave = ("recall7b_embed", nome)
    if chave not in arquivo._buscas:
        if arquivo.indice is not None:
            arquivo.indice.gastar(len(arquivo.linhas) // 8 + 1)
        n, linhas, achado = re.escape(nome), arquivo.linhas, False
        ligacoes = [k for k, l in enumerate(arquivo.codigo) if _reatribui(l, nome) or re.match(r"\s*var\s+" + n + r"\b", l)]
        if len(ligacoes) == 1 and arquivo._chave("funcao", ligacoes[0])[0] != "funcao":
            k = ligacoes[0]
            anterior = next((linhas[j] for j in range(k - 1, -1, -1) if linhas[j].strip()), "")
            achado = bool(re.match(r"\s*var\s+" + n + r"\s+(?:string|\[\]byte)\s*$", linhas[k])
                          and re.match(r"\s*//go:embed\s", anterior)) \
                or bool(re.match(r"\s*(?:const\s+)?" + n + r"\s*(?:string\s*)?=\s*(?:\x60|\")", linhas[k])
                        and (re.match(r"\s*const\b", linhas[k]) or _em_bloco_const(arquivo.codigo, k)))
        arquivo._buscas[chave] = achado
    return arquivo._buscas[chave]


def _r1_py_leitura(contexto: _Contexto, expressao: str, i: int) -> bool:
    """Python: the template text is a literal-path file read, inline or a name bound once to one (or `f.read()` of a
    `with open(<literal>) as f`)."""
    e = expressao.strip()
    if _R1_LEITURA_PY.fullmatch(e):
        return True
    m = re.fullmatch(r"(?P<f>[A-Za-z_]\w*)\.read\(\s*\)", e)
    ini, _, _ = _r7b_escopo(contexto, i)
    if m:
        aberto = re.compile(r"\bwith\s+open\(\s*" + _CAMINHO_LITERAL + r"[^\n]*\)\s+as\s+" + re.escape(m.group("f")) + r"\s*:")
        return any(aberto.search(contexto.codigo[k]) for k in range(ini, i))
    if not re.fullmatch(r"[A-Za-z_]\w*", e):
        return False
    ligacoes = [k for k, l in enumerate(contexto.codigo) if _reatribui(l, e)]
    if len(ligacoes) != 1 or (ligacoes[0] >= i and contexto._chave("funcao", ligacoes[0])[0] == "funcao"):
        return False  # bound once: at module level, or before the use
    k = ligacoes[0]
    a = _ATRIBUICAO.match(contexto.codigo[k]) or re.match(r"\s*(?P<t>[A-Z_]\w*)\s*=(?!=)", contexto.codigo[k])
    return bool(a) and a.group("t") == e and _r1_py_leitura(contexto, contexto.logicas[k][0][a.end():].strip(), k)


def _r6_config(contexto: _Contexto, expressao: str) -> bool:
    """A dotted name rooted in a config object never assigned from request data in the file (P4: operator data)."""
    e = expressao.strip()
    m = re.fullmatch(r"(?P<r>" + _R6_RAIZ_CONFIG + r")(?:\.[A-Za-z_]\w*)+", e)
    if not m:
        return False
    raiz = re.escape(m.group("r").split(".")[-1])
    atribui = re.compile(r"(?<![\w$])" + raiz + r"(?:\.\w+)*\s*:?=(?!=)\s*(?P<r>.*)")
    arquivo = _do_arquivo(contexto)
    chave = ("recall7b_config", raiz)
    if chave not in arquivo._buscas:
        if arquivo.indice is not None:
            arquivo.indice.gastar(len(arquivo.codigo) // 8 + 1)
        alvo = re.compile(r"\b(?:Bind\w*|ShouldBind\w*|MustBind\w*|BodyParser|Decode|Unmarshal)\([^()\n]*&\s*" + raiz + r"\b")
        arquivo._buscas[chave] = not any(((a := atribui.search(l)) and _R6_DADO_PEDIDO.search(a.group("r")))
                                         or alvo.search(l) for l in arquivo.codigo)  # L1: a decode/bind target is request data
    return arquivo._buscas[chave]


def _r7_ternario(contexto: _Contexto, valor: str, i: int) -> bool:
    """K11-style: `v = ALLOWED.contains(x) ? x : "lit"` / `v = x if x in ALLOWED else "lit"` (top-level, last
    binding before line i): v is an allowlisted value or a literal."""
    ini, _, proprio = _r7b_escopo(contexto, i)
    k = _ultima_atribuicao(contexto, valor, ini, i) if proprio else None
    if k is None or not _no_topo(contexto, k, i):
        return False
    m = _ATRIBUICAO.match(contexto.codigo[k])
    if not m or m.group("t") != valor:
        return False
    listas = _listas_visiveis(contexto, k)
    direita = contexto.linhas[k][m.end():]
    return any(re.match(f.replace("@L@", listas), direita) for f in (_R7_TERNARIO, _R7_TERNARIO_PY))


# --- R9.2: the query text passed with a params tuple/array is a local whose binding or rebinding in the same
# function composes non-literal data (the params argument is then no credit). A bare helper parameter is not judged
# here: its callers build the text and are judged at the call site. ---
_R92_CHAMADA = re.compile(r"\.(?:execute|executemany|query)\(\s*(?P<v>[A-Za-z_$][\w$]*)\s*,")


def _r92_extensao(linhas: list[str], k: int) -> int:
    """Last line of the statement at k, joined past the 10-line cap (the whole value is read, never credited)."""
    j = k
    while j + 1 < len(linhas) and j - k < 400:
        atual, proxima = _sem_textos(linhas[j]).rstrip(), linhas[j + 1].strip()
        if not (atual.endswith(("+", "(", ",", "\\", "=", "%")) or proxima.startswith(("+", ".", "%"))):
            break
        j += 1
    return j


_R92_CONVERSAO = (r"(?:int|float|Number|parseInt|parseFloat|Math\.(?:floor|ceil|round|min|max|trunc)|len|range|"
                  r"str\(\s*int|str\(\s*len)")


def _r92_sem_numericos(contexto: _Contexto, texto: str) -> str:
    """R9.2: numeric expressions blanked (K11 `_sem_numericos`, plus int/float/Number/parseInt/len/range calls and
    `"?" * n`-style placeholder repeats): never SQL text."""
    texto = _sem_numericos(contexto, texto)
    conversao = re.compile(r"(?<![\w$.])(?:int|float|Number|parseInt|parseFloat|len|range|Math\.(?:floor|ceil|round|min|max|"
                           r"trunc))(?=\s*\()")
    for m in reversed(list(conversao.finditer(texto))):
        fim = m.end() + _fim_chamada(texto[m.end():])
        texto = texto[:m.start()] + " 0 " + texto[fim:]
    texto = re.sub(r"(?<![\w$.])(?:str|String)\(\s*0\s*\)", " 0 ", texto)
    return re.sub(r"(?:\[\s*)?(?:\"\"|''|``)(?:\s*\])?\s*\*\s*(?:0\b|[A-Za-z_]\w*)", " 0 ", texto)  # "?" * n, ["?"] * n


def _r92_numerico(contexto: _Contexto, nome: str, ini: int, k: int) -> bool:
    """`nome` is last bound (before line k, in the function) to a numeric conversion, a length or an index:
    `limit = int(request.args.get("l", 10))`, `const n = Number(req.query.n) || 10`, `for i in range(len(x))`."""
    n = re.escape(nome)
    for j in range(k - 1, ini - 1, -1):
        linha = contexto.codigo[j]
        laco = re.match(r"\s*for\s+(?:\(\s*(?:let|const|var)\s+)?" + n + r"\b[^\n]*?\b(?:in\s+range\(|=\s*0\s*;)", linha)
        if laco:
            return True
        m = re.match(r"\s*(?:(?:const|let|var)\s+)?" + n + r"\s*(?::[^=\n]{1,40})?=(?![=>])\s*(?P<r>.*?)\s*;?\s*$", linha)
        if not m:
            if _reatribui(linha, nome):
                return False
            continue
        r = _r92_sem_numericos(contexto, m.group("r"))
        return re.fullmatch(r"[\s0()]*(?:(?:\|\||\?\?|or)\s*-?\d+\s*)?", r) is not None
    return False


def _r92_composto(contexto: _Contexto) -> dict:
    saida, codigo = {}, contexto.codigo
    for i in _r7b_inicios(contexto):
        m = _R92_CHAMADA.search(codigo[i])
        if not m:
            continue
        v = m.group("v")
        ini, _, proprio = _r7b_escopo(contexto, i)
        if not proprio:
            continue
        contexto.indice.gastar(CUSTO_7B_LINHA + (i - ini) // 8)
        liga = re.compile(r"^\s*(?:(?:const|let|var)\s+)?" + re.escape(v) + r"\s*(?::[^=\n]{1,80})?(?P<op>\+=|=)(?![=>])\s*(?P<r>.*)$")
        compostos = []
        for k in range(ini, i):
            b = liga.match(codigo[k])
            if not b:
                continue
            fim = _r92_extensao(codigo, k)
            direita = " ".join([b.group("r")] + [codigo[j] for j in range(k + 1, fim + 1)])
            cego = re.sub(r"([\"'`])x*\1", r"\1\1", _cego(direita))  # string bodies emptied
            cego = re.sub(r"`[^`]*`", lambda t: "``" + " ".join(re.findall(r"\$\{[^{}]*\}", t.group(0))), cego)  # template text
            cego = _r92_sem_numericos(contexto, cego)
            nomes = [t.group(1) for t in re.finditer(r"(?<![\w$.])([A-Za-z_$][\w$]*)", re.sub(
                r"(?<![\w$])[fFrRbBuU]{1,2}(?=[\"'])", "", cego))]
            nomes = [n for n in nomes if not _r92_numerico(contexto, n, ini, k)]
            nomes += [n for n in re.findall(r"\{\s*([A-Za-z_]\w*)", " ".join(re.findall(r"(?<![\w$])[fF][rR]?[\"']([^\"'\n]*)", direita)))
                      if not _r92_numerico(contexto, n, ini, k)]
            nomes += [n for n in re.findall(r"\$\{\s*([A-Za-z_$][\w$]*)\s*\}", direita) if not _r92_numerico(contexto, n, ini, k)]
            nomes += re.findall(r"\$\{(?!\s*[A-Za-z_$][\w$]*\s*\})\s*([A-Za-z_$][\w$]*)", _r92_sem_numericos(contexto, direita))
            if any(n != v and n not in ("$", "await", "new", "String", "str", "None", "null", "true", "false", "True", "False")
                   and not _constante_literal(contexto, n) and not _protegido(contexto, n, k) for n in nomes):
                compostos.append(k)
        if compostos:
            saida[i + 1] = True
    return saida


def _credito_7b(sinks, contexto: _Contexto, i: int) -> bool:
    """Credits for the cycle 7b JSON sinks whose proof needs code: R1 template text shipped with the program (Go
    `//go:embed`/const, Python literal-path file reads), R6 redirect targets from config objects, and R7 format
    arguments chosen by an allowlist ternary."""
    lente, ling, logica = contexto.lente.id, contexto.linguagem, contexto.logicas[i][0]
    trocas = []
    if lente == "injecao" and ling == "go":
        trocas = [m.span("v") for m in _R1_PARSE_GO.finditer(logica) if _r1_go_literal(contexto, m.group("v"))]
    elif lente == "injecao" and ling == "python":
        for m in _R1_TEMPLATE_PY.finditer(logica):
            abre = logica.rfind("(", 0, m.start("a"))
            arg = _argumento_inteiro(logica[abre:])
            if arg.strip() and (_r1_py_leitura(contexto, arg, i) or _c2_fonte_constante(contexto, arg)):
                trocas.append((abre + 1, abre + 1 + len(arg)))
    elif lente == "ssrf_xxe_redirect" and re.search(r"\.(?:Redirect|redirect|To)\(|\bRedirectView\(", logica):
        trocas = [(m.start(), m.end()) for m in re.finditer(r"(?<![\w$.])" + _R6_RAIZ_CONFIG + r"(?:\.[A-Za-z_]\w*)+", logica)
                  if _r6_config(contexto, m.group(0))]
    if lente == "injecao" and ling in _C10_FONTE:
        trocas = trocas + _c10_trocas(contexto, logica)
    if lente == "injecao" and ling in ("typescript", "python") and re.search(r"\$?\{\s*[A-Za-z_$][\w$]*\s*\}", logica):
        ini, _, proprio = _r7b_escopo(contexto, i)
        if proprio:  # L1: interpolated names last bound to a numeric conversion (`const limit = Number(q) || 10`)
            trocas = trocas + [m.span() for m in re.finditer(r"\$?\{\s*([A-Za-z_$][\w$]*)\s*\}", logica)
                               if _r92_numerico(contexto, m.group(1), ini, i)]
    if trocas:
        limpo = logica
        for a, b in sorted(trocas, reverse=True):
            limpo = limpo[:a] + '""' + limpo[b:]
        if not any(p.search(limpo) for p in sinks):
            return True
    if lente == "injecao":
        _, args = _candidatos(_reduzir_papeis(contexto, _declaracao(contexto, i)), None)
        if args and any(_r7_ternario(contexto, v, i) for v in args) and all(
                _r7_ternario(contexto, v, i) or _protegido(contexto, v, i) for v in args):
            return True
    return False


# --- R9.3: an interpreter launched with its program on stdin, forms the L1 `_stdin_de_interpretador` does not read
# (`args=` keyword, `env` launcher, `with Popen(..) as p, ..:`, asyncio, `writelines`, `print(.., file=p.stdin)`) ---
_R9_INTERPRETE = r"[\"'](?:/(?:usr/)?bin/)?(?:sh|bash|zsh|dash|python3?|node|ruby|perl|php|pwsh|powershell)[\"']"
_R9_ENV = r"(?:[\"'](?:/(?:usr/)?bin/)?env[\"']\s*,\s*)?"
_R9_LANCA = re.compile(r"(?:\b(?:subprocess\.)?Popen\(\s*(?:args\s*=\s*)?\[\s*|\b(?:asyncio\.)?create_subprocess_exec\(\s*)"
                       + _R9_ENV + _R9_INTERPRETE)


def _r9_stdin(contexto: _Contexto) -> dict:
    saida, codigo = {}, contexto.codigo
    for i in _r7b_inicios(contexto):
        if "Popen" not in codigo[i] and "create_subprocess_exec" not in codigo[i]:
            continue
        logica = contexto.logicas[i][0]
        m = _R9_LANCA.search(logica)
        if not m:
            continue
        contexto.indice.gastar(CUSTO_7B_LINHA)
        antes = re.search(r"(?P<v>[A-Za-z_]\w*)\s*=\s*(?:await\s+)?[\w.]*$", logica[:m.start()].rstrip())
        abre = logica.find("(", m.start())
        depois = re.match(r"\s+as\s+(?P<v>[A-Za-z_]\w*)", logica[abre + _fim_chamada(logica[abre:]):]) if abre >= 0 else None
        alvo = (antes or depois).group("v") if (antes or depois) else None
        if alvo is None:
            continue
        _, fim, _ = _r7b_escopo(contexto, i)
        contexto.indice.gastar((fim - i) // 8 + 1)
        v = re.escape(alvo)
        uso = re.compile(r"(?<![\w.])" + v + r"\s*\.\s*(?:communicate\(\s*(?:input\s*=\s*)?|stdin\s*\.\s*write(?:lines)?\(\s*)"
                         + _NAO_LITERAL + r"|\bprint\((?![rbuRBU]{0,2}[\"'][^\"'\n]{0,400}[\"']\s*,\s*file\s*=)[^\n]*\bfile\s*=\s*"
                         + v + r"\.stdin\b")
        for k in range(i, fim + 1):
            if k > i and re.match(r"\s*" + v + r"\s*=(?!=)", codigo[k]):
                break
            if uso.search(codigo[k]) and not _r9_programa_constante(contexto, k):
                saida[k + 1] = True
    return saida


def _r9_programa_constante(contexto: _Contexto, k: int) -> bool:
    """L1: the program written to stdin is a proven module literal constant (`p.communicate(SCRIPT.encode())`)."""
    logica = contexto.logicas[k][0]
    m = re.search(r"(?:communicate|write(?:lines)?|print)\(", logica)
    if not m:
        return False
    arg = re.sub(r"^\s*input\s*=\s*", "", _argumento_inteiro(logica[m.end() - 1:]))
    n = re.fullmatch(r"\s*([A-Za-z_]\w*)(?:\.encode\(\s*(?:[\"'][\w-]+[\"'])?\s*\))?\s*", arg)
    return bool(n) and _definicao_literal(contexto, n.group(1), _R9_LIT_ESCAPES) is not None


# C2 template constants: _R9_LIT_ESCAPES plus Rust raw strings `r#"..."#` and implicit literal concatenation
_C2_LIT = (r"(?:(?:[bBrRuU]{0,2}(?:\"\"\"[\s\S]*?\"\"\"|'''[\s\S]*?'''|\"(?:[^\"\\\n]|\\[\s\S])*\"|'(?:[^'\\\n]|\\.)*')"
           r"|r#+\"[\s\S]*?\"#+|\x60[^\x60$\\]*\x60)(?:\s*\\?\s*[bBrRuU]{0,2}(?:\"(?:[^\"\\\n]|\\[\s\S])*\"|'(?:[^'\\\n]|\\.)*'))*)")
# a program text constant may carry escapes (`"set -e\\n..."`) and triple quotes; still one literal, never data
_R9_LIT_ESCAPES = (r"(?:[bBrRuU]{0,2}(?:\"\"\"[\s\S]*?\"\"\"|\'\'\'[\s\S]*?\'\'\'|\"(?:[^\"\\\n]|\\.)*\"|'(?:[^'\\\n]|\\.)*'))")


_R9_GO_CONSULTA = re.compile(r"\.(?:Query|QueryRow|Exec)(?:Context)?\(")


def _r9_go_pedido(contexto: _Contexto) -> dict:
    """R9 Go: the query text joins a request accessor read (`r.URL.Query().Get(..)`, `c.Query(..)`, `r.FormValue(..)`);
    the generic credit for calls with literal arguments must not clear it."""
    saida = {}
    for i in _r7b_inicios(contexto):
        if not _R9_GO_CONSULTA.search(contexto.codigo[i]):
            continue
        logica = contexto.logicas[i][0]
        m = _R9_GO_CONSULTA.search(logica)
        args = _argumentos(logica[m.end() - 1:]) if m else []
        if args and re.fullmatch(r"\s*(?:ctx|c|r\.Context\(\))\s*", args[0]) and len(args) > 1:
            args = args[1:]
        if args and "+" in _cego(args[0]) and _R2_GO_PEDIDO.search(args[0]):
            contexto.indice.gastar(CUSTO_7B_LINHA)
            saida[i + 1] = True
    return saida


# --- G1 C2: a template/query source that is a proven constant (bare name bound once, at top level, to one literal) ---
_C2_DEFINICAO = {
    "rust": r"^(?:pub(?:\([^)\n]*\))?\s+)?(?:const|static)\s+(?!mut\b)@n@\s*:\s*&\s*(?:'static\s+)?str\s*=\s*",
    "go": r"^(?:const\s+)?@n@(?:\s+string)?\s*=\s*",
    "java": r"^\s*(?:(?:private|public|protected|static|final)\s+){2,4}String\s+@n@\s*=\s*",
    "typescript": r"^(?:export\s+)?const\s+@n@\s*(?::\s*string\s*)?=\s*",
    "python": r"^@n@\s*(?::\s*(?:str|Final(?:\[str\])?)\s*)?=\s*",
}
_C2_FIM = r"\s*;?\s*(?:(?://|#)[^\n]*)?(?:\n|$)"


def _c2_constante(contexto: _Contexto, nome: str) -> bool:
    """`nome` is bound exactly once in its file, at top level (Java: `static final String`; Go: also a `const (..)`
    block line), to one string literal that may span lines (Python triple quotes, Rust `\\`-continued or raw strings,
    Go/TS backtick text without `${`), and no analysed file of the language assigns it again (`global` included)."""
    forma = _C2_DEFINICAO.get(contexto.linguagem)
    if forma is None or not re.fullmatch(r"[A-Za-z_]\w*", nome):
        return False
    indice = contexto.indice
    chave = ("c2_constante", contexto.caminho, nome)
    if indice is not None and chave in indice._resumos:
        return indice._resumos[chave]
    linhas = contexto.linhas
    definicao = re.compile(forma.replace("@n@", re.escape(nome)))
    achadas = [j for j, l in enumerate(linhas) if definicao.match(l)
               or (contexto.linguagem == "go" and _em_bloco_const(contexto.codigo, j)
                   and re.match(r"\s*" + re.escape(nome) + r"(?:\s+string)?\s*=\s*", l))]
    ok = False
    if len(achadas) == 1:
        j = achadas[0]
        resto = "\n".join(linhas[j:j + 400])
        m = definicao.match(resto) or re.match(r"\s*" + re.escape(nome) + r"(?:\s+string)?\s*=\s*", resto)
        ok = re.match(_C2_LIT + _C2_FIM, resto[m.end():]) is not None
    if ok and indice is not None:
        atribui = re.compile(r"(?<![\w$.])" + re.escape(nome) + r"\s*(?:[-+*/%|&]|\.\.)?=(?![=>])|\bglobal\s+[^\n]*\b"
                             + re.escape(nome) + r"\b")
        for c, (ling, _) in indice.arquivos.items():
            if ling != contexto.linguagem:
                continue
            codigo = indice.codigo(c)
            indice.gastar(len(codigo) // 8 + 1)
            if sum(1 for k, l in enumerate(codigo) if atribui.search(l)
                   and not (c == contexto.caminho and k == achadas[0])) > 0:
                ok = False
                break
    if indice is not None:
        indice._resumos[chave] = ok
    return ok


def _c2_fonte_constante(contexto: _Contexto, argumento: str) -> bool:
    """G1 C2: the template source argument is a literal, Rust `include_str!("..")`, or a C2 constant name; any
    composition (`+`, `%`, `.format`, f-string, `format!`, `.replace(`) is neither and stays judged."""
    a = re.sub(r"^\s*&\s*", "", argumento).strip()
    if contexto.linguagem == "rust" and re.fullmatch(r"include_str!\(\s*\"[^\"\n]*\"\s*\)", a):
        return True
    if re.fullmatch(_C2_LIT, a):
        return True
    return _c2_constante(contexto, a)


# --- G1 C10: template engines compiling a source argument (index of the source argument per call form) ---
_C10_FONTE = {
    "rust": ((re.compile(r"\bTera::one_off\(|(?:\bTera::|\.)render_str\(|\.template_from_str\(|\.render_template\("), 0),
             (re.compile(r"\.(?:add_raw_template|add_template|add_template_owned|register_template_string)\("), 1)),
    "typescript": ((re.compile(r"\b(?:ejs\.(?:render|compile)|pug\.(?:render|compile)|[Hh]andlebars\.compile|"
                               r"nunjucks\.renderString|(?:_|lodash)\.template)\("), 0),),
    "java": ((re.compile(r"\bVelocity\.evaluate\("), 3),),
}


def _c10_trocas(contexto: _Contexto, logica: str) -> list[tuple[int, int]]:
    """Spans of template-source arguments proven constant (C2) in the statement."""
    trocas = []
    for padrao, posicao in _C10_FONTE.get(contexto.linguagem, ()):
        for m in padrao.finditer(logica):
            abre = m.end() - 1
            args = _argumentos(logica[abre:])
            if len(args) <= posicao or not _c2_fonte_constante(contexto, args[posicao]):
                continue
            inicio = abre + 1 + sum(len(a) + 1 for a in args[:posicao])
            trocas.append((inicio, inicio + len(args[posicao])))
    return trocas


# --- G1 C7: a NoSQL query parsed from composed text (JSON / shell syntax) ---
_C7_CHAMADA = {
    "java": re.compile(r"\bnew\s+Basic(?:Query|Update)\(|\b(?:Document|BasicDBObject)\.parse\(|\bcom\.mongodb\.util\.JSON\.parse\("
                       r"|\.executeCommand\("),
    # Python/TS: only the parse call over composed text in place (a plain `json.loads(x)` / `JSON.parse(x)` is far
    # too common to judge through its variable, and the whole-file trigger must cover every line the class judges)
    "python": re.compile(r"(?<![\w.])(?:json|json_util|bson\.json_util)\.loads\(\s*(?:[fF][rR]?[\"']|[\"'][^\"'\n]*[\"']\s*(?:\+|%)"
                         r"|[A-Za-z_][\w.]*(?:\[[^\]\n]{0,80}\])?\s*\+)"),
    "typescript": re.compile(r"(?<![\w$.])E?JSON\.parse\(\s*(?:\x60[^\x60\n]*\$\{|[\"'][^\"'\n]*[\"']\s*\+|[A-Za-z_$][\w$.]*\s*\+)"),
    "go": re.compile(r"\bbson\.Unmarshal(?:Ext)?JSON\("),
}
_C7_COLECAO = re.compile(r"\.(?:find\w*|update_\w+|update(?:One|Many)|delete_\w+|delete(?:One|Many)|aggregate|"
                         r"count_?[dD]ocuments|replace_?[oO]ne|Find\w*|UpdateOne|UpdateMany|DeleteOne|DeleteMany|"
                         r"Aggregate|CountDocuments)\(")


def _c7_composto(contexto: _Contexto, texto: str) -> bool:
    """The expression text composes data into a string: `+`, `%`/`.format(`/f-string (Python), `String.format`/
    `.formatted(` (Java), `${..}` templates (TS), `fmt.Sprintf` (Go); literals and C2 constants are not."""
    t = texto.strip()
    cego = _cego(t)
    if re.search(r"\$\{", t) and "\x60" in t:
        return True
    if contexto.linguagem == "python" and re.match(r"[fF][rR]?[\"']", t) and "{" in t:
        return True
    return re.search(r"\+|\bString\.format\(|\.formatted\(|\bfmt\.Sprintf\(|\.format\(|[\"']\s*%\s*[\w(]", cego) is not None


def _c7_nosql_texto(contexto: _Contexto) -> dict:
    saida, codigo = {}, contexto.codigo
    chamada = _C7_CHAMADA[contexto.linguagem]
    colecao = None
    for i in _r7b_inicios(contexto):
        if not chamada.search(codigo[i]):
            continue
        if contexto.linguagem in ("python", "typescript"):  # the parsed object must be able to reach a collection call
            if colecao is None:
                contexto.indice.gastar(len(codigo) // 8 + 1)
                colecao = any(_C7_COLECAO.search(l) for l in codigo)
            if not colecao:
                continue
        contexto.indice.gastar(CUSTO_7B_LINHA)
        logica = contexto.logicas[i][0]
        for m in chamada.finditer(logica):
            args = _argumentos(logica[m.end() - 1:])
            if not args:
                continue
            a = re.sub(r"^\s*\[\]byte\(\s*(.*)\)\s*$", r"\1", args[0].strip())
            if _c2_fonte_constante(contexto, a):
                continue
            if _c7_composto(contexto, a) or (contexto.linguagem in ("java", "go") and _c7_variavel_composta(contexto, a, i)):
                saida[i + 1] = True
    return saida


def _c7_variavel_composta(contexto: _Contexto, nome: str, i: int) -> bool:
    """A bare name whose last binding before line i in the function composes data (or is appended to)."""
    if not re.fullmatch(r"[A-Za-z_$][\w$]*", nome):
        return False
    ini, _, proprio = _r7b_escopo(contexto, i)
    if not proprio:
        return False
    contexto.indice.gastar((i - ini) // 8 + 1)
    liga = re.compile(r"^\s*(?:(?:const|let|var|final|String|var\s+\w+)\s+)?(?:[\w<>\[\]]+\s+)?" + re.escape(nome)
                      + r"\s*(?::[^=\n]{1,80})?(?P<op>\+=|:?=)(?![=>])\s*(?P<r>.*)$")
    for k in range(i - 1, ini - 1, -1):
        b = liga.match(contexto.codigo[k])
        if b:
            return b.group("op") == "+=" or _c7_composto(contexto, contexto.logicas[k][0][contexto.logicas[k][0].find("=") + 1:]
                                                         if contexto.logicas[k][1] > k else b.group("r"))
    return False


# --- G1 C9: sqlx QueryBuilder / Separated receiving raw text (`push(format!(..))`, `push(&s)`) ---
_C9_PUSH = re.compile(r"\.push(?:_unseparated)?\(")


def _c9_query_builder(contexto: _Contexto) -> dict:
    saida, codigo = {}, contexto.codigo
    for i in _r7b_inicios(contexto):
        if ".push" not in codigo[i]:
            continue
        logica = contexto.logicas[i][0]
        receptor = re.match(r"\s*(?P<r>[a-z_]\w*)\s*\.\s*push(?:_unseparated|_bind)?\(", logica)
        if not receptor:
            continue
        ini, _, proprio = _r7b_escopo(contexto, i)
        contexto.indice.gastar(CUSTO_7B_LINHA + (i - ini) // 8)
        r = re.escape(receptor.group("r"))
        construtor = re.compile(r"\b" + r + r"\s*(?::\s*(?:sqlx::)?(?:QueryBuilder|Separated)\b[^=\n]*)?=\s*(?:[\w:]*QueryBuilder"
                                r"(?:::<[^>\n]*>)?::new\(|[a-z_]\w*\.separated\()|\b" + r + r"\s*:\s*(?:&\s*mut\s+)?(?:sqlx::)?"
                                r"(?:QueryBuilder|Separated)\b")
        if not any(construtor.search(contexto.codigo[k]) or construtor.search(contexto.logicas[k][0])
                   for k in range(ini if proprio else 0, i + 1)):
            continue
        for m in _C9_PUSH.finditer(logica):
            args = _argumentos(logica[m.end() - 1:])
            if args and not _c2_fonte_constante(contexto, args[0]):
                saida[i + 1] = True
                break
    return saida


_R7B_CLASSES = {
    ("injecao", "typescript"): ((_R2_CHAMADA, _r2_nosql), (_R92_CHAMADA, _r92_composto),
                               (_C7_CHAMADA["typescript"], _c7_nosql_texto)),
    ("injecao", "python"): ((_R2_CHAMADA, _r2_nosql), (re.compile(r"Popen|create_subprocess_exec"), _r9_stdin),
                           (_R92_CHAMADA, _r92_composto), (_C7_CHAMADA["python"], _c7_nosql_texto)),
    ("injecao", "go"): ((re.compile(r"\bbson\.[MD]\b"), _r2_go_mapa), (_R9_GO_CONSULTA, _r9_go_pedido),
                       (_C7_CHAMADA["go"], _c7_nosql_texto)),
    ("injecao", "java"): ((_C7_CHAMADA["java"], _c7_nosql_texto),),
    ("injecao", "rust"): ((re.compile(r"\bQueryBuilder\b|\.separated\("), _c9_query_builder),),
    ("segredos", "typescript"): ((_R3_LOG["typescript"], _r3_log_inteiro),),
    ("segredos", "python"): ((_R3_LOG["python"], _r3_log_inteiro), (_R4_RESPOSTA["python"], _r4_serializado)),
    ("segredos", "go"): ((_R3_LOG["go"], _r3_log_inteiro), (_R4_RESPOSTA["go"], _r4_serializado)),
    ("segredos", "java"): ((_R3_LOG["java"], _r3_log_inteiro), (_R4_RESPOSTA["java"], _r4_serializado)),
    ("segredos", "rust"): ((_R4_RESPOSTA["rust"], _r4_serializado),),
    ("desserializacao", "python"): ((re.compile(r"(?i)cookie"), _r8_cookie),),
    ("desserializacao", "typescript"): ((re.compile(r"(?i)cookie"), _r8_cookie),),
    ("desserializacao", "go"): ((re.compile(r"(?i)cookie"), _r8_cookie),),
    ("desserializacao", "rust"): ((re.compile(r"(?i)cookie"), _r8_cookie),),
}
# ===================================================================================================================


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


# --- Cycle 8 (ssrf_xxe_redirect / desserializacao / segredos owner). New proofs live in this block; existing functions
# only gain one-line hooks. Every whole-file scan below is charged at len(file)//8+1 and memoized per file.

def _cadeia(expr: str) -> list[tuple[str, str | None]] | None:
    """`a.b(x).c::d(y)` as [(name, args text or None)], or None when the text is not a plain call/field chain."""
    texto, k, saida = expr.strip(), 0, []
    while True:
        m = re.compile(r"\s*(?:new\s+)?([A-Za-z_$][\w$]*)\s*").match(texto, k)
        if not m:
            return None
        k = m.end()
        args = None
        if k < len(texto) and texto[k] == "(":
            fim = k + _fim_chamada(texto[k:])
            if fim > len(texto) or texto[fim - 1] != ")":
                return None
            args, k = texto[k + 1:fim - 1], fim
        saida.append((m.group(1), args))
        resto = texto[k:]
        sep = re.match(r"\s*(?:\.|::|\?\.)\s*", resto)
        if not resto.strip():
            return saida
        if not sep:
            return None
        k += sep.end()


def _raiz(expr: str) -> str | None:
    """Data root of a message/decode expression: wrappers that only re-encode the same bytes are peeled
    (`x.encode()`, `x.as_bytes()`, `Buffer.from(x, ..)`, `[]byte(x)`, base64/hex decodes, `&x`, `x.ok()?`)."""
    e = expr.strip()
    for _ in range(8):
        e = re.sub(r"^&\s*(?:mut\s+)?", "", e.strip())
        e = re.sub(r"(?:\s*\.\s*(?:ok|unwrap|as_ref|as_slice|as_str|to_vec|into_bytes|as_bytes|encode|getBytes|"
                   r"toString|bytes|to_string|clone)\(\s*[^()]*\)|\s*\?)+$", "", e)
        m = re.fullmatch(r"(?:Buffer\.from|\[\]byte|bytes|base64\.\w+|(?:B64|BASE64\w*|URL_SAFE\w*|STANDARD\w*|general_purpose::"
                         r"\w+|base64::\w+(?:::\w+)*)\.decode|Base64\.get\w*Decoder\(\)\.decode|base64\.\w+\.DecodeString|"
                         r"hex::decode|bytes\.fromhex)\(\s*(?P<x>[^,]+?)\s*(?:,[^()]*)?\)", e)
        if not m:
            break
        e = m.group("x")
    return e if re.fullmatch(r"(?:(?:self|this)\.)?[A-Za-z_$][\w$]*", e) else None


_LEITURA_AMBIENTE = re.compile(  # an env read with no default (P13; a literal default is a literal key)
    r"(?:os\.environ\[\s*[\"'][\w.-]+[\"']\s*\]|os\.environ\.get\(\s*[\"'][\w.-]+[\"']\s*\)|os\.getenv\(\s*[\"'][\w.-]+[\"']\s*\)"
    r"|process\.env\.[A-Za-z_]\w*(?!\s*(?:\?\?|\|\|))|process\.env\[\s*[\"'][\w.-]+[\"']\s*\](?!\s*(?:\?\?|\|\|))"
    r"|System\.getenv\(\s*\"[\w.-]+\"\s*\)|(?:std::)?env::var(?:_os)?\(\s*\"[\w.-]+\"\s*\)\s*(?:\.expect\([^()]*\)|\.unwrap\(\)|\?))")
_ENVOLTO_CHAVE = re.compile(r"(?:\s*\.\s*(?:encode|getBytes|as_bytes|into_bytes|to_vec|bytes)\(\s*[^()]*\))*\s*;?\s*$")


def _de_ambiente(expr: str) -> bool:
    """The whole expression is one env read without default, possibly re-encoded (`.encode()`, `Buffer.from(..)`)."""
    e = re.sub(r"^\s*(?:Buffer\.from|bytes)\(\s*(.*?)\s*(?:,\s*[\"'][\w-]+[\"']\s*)?\)\s*$", r"\1", expr.strip())
    m = _LEITURA_AMBIENTE.match(e.strip())
    return bool(m) and _ENVOLTO_CHAVE.fullmatch(e.strip()[m.end():]) is not None


def _chaves_de_ambiente(contexto: _Contexto) -> list[str]:
    """P13: names bound exactly once, at module/class level (outside any function), to an env read without default;
    never rebound in any analysed file and never shadowed. Go is excluded (os.Getenv yields "" when unset)."""
    arquivo = _do_arquivo(contexto)
    chave = ("p13_chaves",)
    if chave not in arquivo._buscas:
        nomes = []
        if contexto.linguagem in ("python", "typescript", "java", "rust") and arquivo.indice is not None:
            arquivo.indice.gastar(len(arquivo.codigo) // 8 + 1)
            for j, linha in enumerate(arquivo.codigo):
                m = re.match(r"^\s*(?:(?:pub(?:\([^)\n]*\))?|export|private|public|protected|static|final|const|"
                             r"readonly|let)\s+)*(?:[\w<>\[\]&']+\s+)?(?P<n>[A-Za-z_]\w*)\s*(?::\s*[^=\n]{1,60})?=\s*"
                             r"(?P<lz>Lazy::new\(\s*(?:move\s*)?\|\|\s*)?(?P<r>.+?)(?(lz)\))\s*;?\s*$", linha)
                if not m or arquivo._chave("funcao", j)[0] == "funcao" or not _de_ambiente(m.group("r")):
                    continue
                if contexto.linguagem == "java" and not re.search(r"\bfinal\b", linha):
                    continue
                if contexto.linguagem == "rust" and re.search(r"\bmut\b", linha):
                    continue
                nome = m.group("n")
                if _sombreado_ate(arquivo, nome, j) or _religado_fora(arquivo, nome):
                    continue
                nomes.append(re.escape(nome))
        arquivo._buscas[chave] = nomes
    return arquivo._buscas[chave]


def _religado_fora(arquivo: _Contexto, nome: str) -> bool:
    """Some analysed file rebinds `nome` (`global`, `setattr`, `mod.NAME =`, a second binding)."""
    n = re.escape(nome)
    religa = re.compile(r"\bglobal\s+(?:\w+\s*,\s*){0,20}" + n + r"\b|\bsetattr\s*\(|(?<![\w$])(?:\w+\.)?" + n
                        + r"\s*(?:[-+*/%&|^]|//|\*\*|<<|>>|\?\?|\|\||&&)?=(?![=>])")
    total = 0
    for c in sorted(arquivo.indice.com_palavra(nome)):
        codigo = arquivo.indice.codigo(c)
        total += sum(1 for l in codigo if religa.search(_sem_textos(l)))
    return total != 1


def _chave_segura(contexto: _Contexto, expr: str, k: int, nivel: int = 0) -> bool:
    """D1 rule 5 / P13: the MAC key is not a literal: a parameter, an env read, a call without literal arguments, or a
    name whose every binding in the analysed files is itself such a key (two levels)."""
    e = re.sub(r"^\s*(?:new\s+SecretKeySpec|Buffer\.from|\[\]byte|bytes)\(\s*(.*?)\s*(?:,[^()]*)?\)\s*$", r"\1", expr.strip())
    e = re.sub(r"(?:\s*\.\s*(?:encode|getBytes|as_bytes|into_bytes|to_vec|bytes|as_ref|expose_secret)\(\s*[^()]*\))+\s*$",
               "", re.sub(r"^&\s*", "", e.strip()))
    if _de_ambiente(e) or re.fullmatch(r"(?:std::)?env::var\(\s*\"[\w.-]+\"\s*\)|os\.(?:Getenv|LookupEnv)\(\s*\"[\w.-]+\"\s*\)", e):
        return True
    if re.search(r"[\"'`]", e):
        return False
    m = re.fullmatch(r"(?:(?:self|this|[a-z_]\w*)\.)?(?P<n>[A-Za-z_]\w*)", e)
    if not m:
        return re.fullmatch(r"[A-Za-z_][\w.:]*\(\s*\)", e) is not None  # a zero-argument key getter
    nome, n = m.group("n"), re.escape(m.group("n"))
    if nivel >= 2 or contexto.indice is None:
        return False
    memo = vars(contexto.indice).setdefault("_c8_chaves", {})  # per-run cache: the answer depends on (name, level)
    if (nome, nivel) in memo:
        return memo[(nome, nivel)]
    memo[(nome, nivel)] = False
    liga = re.compile(r"(?<![\w$])" + n + r"\s*(?::\s*[^=;,()\n]{1,60})?\s*:?=(?![=>])\s*(?P<r>[^;\n]+)")
    for c in sorted(contexto.indice.com_palavra(nome)):
        codigo = contexto.indice.codigo(c)
        contexto.indice.gastar(len(codigo) // 8 + 1)
        for linha in codigo:
            if nome not in linha:
                continue
            for b in liga.finditer(linha):
                if not _chave_segura(contexto, b.group("r"), k, nivel + 1):
                    return False
    memo[(nome, nivel)] = True
    return True


_CMP_CT = re.compile(r"(?:\bhmac\.(?:compare_digest|Equal)|(?<![\w$.])compare_digest|\bMessageDigest\.isEqual|"
                     r"(?<![\w$.])(?:crypto\.)?timingSafeEqual|\bsubtle\.ConstantTimeCompare)\(")


def _verificacoes_mac(contexto: _Contexto, k: int) -> list[tuple[str, str]]:
    """D1a: line k aborts unless a constant-time MAC check passes. Returns (expected, given) operand pairs, or
    ("@obj", M) for a Rust MAC object verified in place. If-form: one disjunct of an exiting `if` is the negated
    compare (other disjuncts only exit more often; none assigns). Rust: `M.verify_slice(..)` / `.verify(..)` whose
    failure propagates (`?`, `.ok()?`, `.map_err(..)?`, `.expect`, `.unwrap()`)."""
    linha = contexto.codigo[k]
    st = re.match(r"^\s*(?P<m>[a-z_]\w*)\s*\.\s*verify(?:_slice)?\(\s*[^;]*?\)\s*(?:\.ok\(\)\s*\?|\.map_err\([^;]*\)\s*\?|\?|"
                  r"\.expect\([^;]*\)|\.unwrap\(\))\s*;\s*$", linha)
    if st and contexto.linguagem == "rust":
        return [("@obj", st.group("m"))]
    condicao = _condicao(contexto, k)
    if condicao is None or not _saida(contexto, k):
        return []
    c = condicao.strip()
    while c.startswith("(") and c.endswith(")") and len(_disjuntos(c, contexto.linguagem)) == 1 \
            and _fim_agrupamento(c) == len(c):
        c = c[1:-1].strip()
    partes = _disjuntos(c, contexto.linguagem)
    if any(_ATRIBUI_EM.search(_sem_textos(p)) for p in partes):
        return []
    saida = []
    for p in partes:
        p = p.strip()
        rs = re.fullmatch(r"(?P<m>[a-z_]\w*)\s*\.\s*verify(?:_slice)?\([^;]*\)\s*\.is_err\(\)", p)
        if rs:
            saida.append(("@obj", rs.group("m")))
            continue
        neg = re.fullmatch(r"(?:!\s*|not\s+)(?P<x>.*)", p, re.S)
        x = neg.group("x").strip() if neg else None
        if x is None:
            sub = re.fullmatch(r"(?P<x>subtle\.ConstantTimeCompare\(.*\))\s*(?:!=\s*1|==\s*0)", p, re.S)
            x = sub.group("x") if sub else None
        m = _CMP_CT.match(x) if x else None
        if not m or "ConstantTimeCompare" in m.group(0) and neg:
            continue
        fim = m.end() - 1 + _fim_chamada(x[m.end() - 1:])
        if x[fim:].strip():
            continue
        args = [a.strip() for a in _argumentos(x[m.end() - 1:fim])]
        if len(args) == 2:
            saida += [(args[0], args[1]), (args[1], args[0])]
    return saida


def _ligacao_unica(contexto: _Contexto, nome: str, ini: int, k: int) -> tuple[int, str] | None:
    """(line, right-hand side) of the single binding of `nome` in lines ini..k-1 (None when 0 or several)."""
    ligacoes = [j for j in range(ini, k) if _reatribui(contexto.codigo[j], nome)]
    if len(ligacoes) != 1:
        return None
    j = ligacoes[0]
    m = re.search(r"(?<![\w$.])" + re.escape(nome) + r"\s*(?::\s*[^=;,()\n]{1,60})?\s*:?=(?![=>])\s*(?P<r>.+?)\s*;?\s*$",
                  _instrucao(contexto.codigo, j))
    return (j, m.group("r")) if m else None


def _mac_objeto(contexto: _Contexto, obj: str, ini: int, k: int) -> tuple[str, list[str], int] | None:
    """A stateful MAC object `obj` bound once in the function (Java `Mac.getInstance` + `.init(K)`, Go `hmac.New(H, K)`,
    Rust `X::new_from_slice(K)`, TS `createHmac(A, K)`): (key, messages fed through `.update`/`.Write`, line)."""
    lig = _ligacao_unica(contexto, obj, ini, k)
    if lig is None:
        return None
    j, rhs = lig
    o = re.escape(obj)
    chave = None
    m = (re.fullmatch(r"(?:hmac\.New)\(\s*[\w.]+\s*,\s*(?P<k>.+)\)", rhs)
         or re.fullmatch(r"(?:<\s*)?[\w:<>]+?\s*(?:as\s+[\w:]+\s*>)?::new_from_slice\(\s*(?P<k>.+?)\s*\)\s*(?:\.ok\(\)\s*\?|\?|"
                         r"\.expect\([^()]*\)|\.unwrap\(\)|\.map_err\(.*\)\s*\?)", rhs)
         or re.fullmatch(r"(?:crypto\.)?createHmac\(\s*[^,()]+,\s*(?P<k>.+)\)", rhs))
    if m:
        chave = m.group("k")
    elif re.fullmatch(r"Mac\.getInstance\(.*\)", rhs):
        inits = [re.match(r"^\s*" + o + r"\.init\(\s*(?P<k>[^;]+?)\s*\)\s*;", contexto.codigo[x]) for x in range(j + 1, k)]
        inits = [x for x in inits if x]
        chave = inits[0].group("k") if len(inits) == 1 else None
    if chave is None:
        return None
    msgs = [x.group("a") for x in (re.match(r"^\s*" + o + r"\s*\.\s*(?:update|Write)\(\s*(?P<a>.+?)\s*\)\s*;?\s*$",
                                            contexto.codigo[y]) for y in range(j + 1, k)) if x]
    return chave, msgs, j


def _resultado_mac(contexto: _Contexto, expr: str, ini: int, k: int, nivel: int = 0) -> tuple[str, list[str], int] | None:
    """D1 rule 2: `expr` is the direct, untruncated result of a keyed MAC (inline or through a name bound once in the
    function): (key, messages, line of the computation)."""
    e = expr.strip()
    e = re.sub(r"\.encode\(\s*(?:[\"'][\w-]+[\"'])?\s*\)$", "", e)
    if re.fullmatch(r"[A-Za-z_]\w*", e):
        lig = _ligacao_unica(contexto, e, ini, k) if nivel == 0 else None
        if lig is None:
            return None
        r = _resultado_mac(contexto, lig[1], ini, lig[0], 1)
        return (r[0], r[1], lig[0]) if r else None
    py = re.fullmatch(r"hmac\.new\((?P<a>.*)\)\s*\.\s*(?:hex)?digest\(\s*\)", e) or re.fullmatch(r"hmac\.digest\((?P<a>.*)\)", e)
    if py:
        args = [a.strip() for a in _argumentos("(" + py.group("a") + ")")]
        if len(args) == 3 and _fim_chamada("(" + py.group("a") + ")") == len(py.group("a")) + 2:
            return args[0], [re.sub(r"^msg\s*=\s*", "", args[1])], k
        return None
    cad = _cadeia(e)
    if not cad:
        return None
    nomes = [n for n, _ in cad]
    if nomes[-1] in ("doFinal", "Sum", "digest") and len(cad) >= 2:
        fim_args = cad[-1][1]
        if nomes[-1] == "Sum" and (fim_args or "").strip() not in ("nil",):
            return None
        if nomes[-1] == "digest" and cad[0][0] in ("createHmac", "crypto"):
            inicio = 1 if cad[0][0] == "crypto" else 0
            if cad[inicio][0] != "createHmac":
                return None
            a = [x.strip() for x in _argumentos("(" + (cad[inicio][1] or "") + ")")]
            ups = cad[inicio + 1:-1]
            if len(a) != 2 or not ups or any(n != "update" for n, _ in ups):
                return None
            return a[1], [x for _, x in ups], k
        if len(cad) == 2 and cad[0][1] is None:  # obj.doFinal(m) / obj.Sum(nil) / obj.digest()
            obj = _mac_objeto(contexto, cad[0][0], ini, k)
            if obj is None:
                return None
            msgs = obj[1] + ([fim_args] if nomes[-1] == "doFinal" and (fim_args or "").strip() else [])
            return obj[0], msgs, obj[2]
    return None


def _mac_antes(contexto: _Contexto, valor: str, k: int, ultima: int | None) -> bool:
    """D1a (with P13 keys): line k aborts unless a constant-time compare of the full keyed MAC over `valor` (or over
    one of several MAC parts) with an external tag passes; the key is not a literal; `valor` is not rebound between the
    MAC and the decode (`_guardado` checks the guard is after the last binding and dominates the sink)."""
    if contexto.indice is None or contexto.linguagem not in ("python", "java", "typescript", "go", "rust"):
        return False
    ini, _, proprio = _escopo(contexto, k)
    if not proprio:
        return False
    for esperado, dado in _verificacoes_mac(contexto, k):
        if esperado == "@obj":
            r = _mac_objeto(contexto, dado, ini, k)
        else:
            if _parece_mac(contexto, dado, k) or _resultado_mac(contexto, dado, ini, k) is not None:
                continue  # the tag must come from outside
            r = _resultado_mac(contexto, esperado, ini, k)
        if r is None:
            continue
        chave, msgs, linha = r
        if (ultima is not None and linha <= ultima) or not _chave_segura(contexto, chave, k):
            continue
        if any(_raiz(m) == valor for m in msgs):
            return True
    return False



def _recurso_java(contexto: _Contexto, valor: str, i: int) -> bool:
    """`valor` is the single resource of a Java `try (T valor = new XStream(new ByteArrayInputStream(x)))` header, or a
    top-level `T valor = new XStream(..)` declaration (its last binding before line i): it carries exactly the bytes of `x`, so it is protected when `x` is at that header."""
    if contexto.linguagem != "java" or contexto.indice is None:
        return False
    ini, _, proprio = _escopo(contexto, i)
    k = _ultima_atribuicao(contexto, valor, ini, i) if proprio else None
    m = re.match(r"^\s*(?P<t>try\s*\(\s*)?(?:final\s+)?[\w.<>]+\s+" + re.escape(valor) + r"\s*=\s*(?P<r>.+?)"
                 r"(?(t)\)\s*\{?|;)\s*$", contexto.codigo[k]) if k is not None else None
    if not m or (not m.group("t") and not _no_topo(contexto, k, i)):
        return False
    e = m.group("r").strip()
    for _ in range(6):
        d = re.fullmatch(r"new\s+(?:ObjectInputStream|ByteArrayInputStream|BufferedInputStream|GZIPInputStream|"
                         r"InflaterInputStream)\(\s*(?P<x>.+)\s*\)", e)
        if not d:
            break
        e = d.group("x").strip()
    return e != m.group("r").strip() and re.fullmatch(r"[A-Za-z_]\w*", e) is not None and _protegido(contexto, e, k)


# P9: redirect validators. `_redirect_validado(contexto, alvo, i)` is the public proof any redirect sink can call.

_BS = r"(?:\"\\\\\"|'\\\\')"  # a one-backslash literal: "\\" or '\\'
_P9_CHECAGENS = {  # positive predicates (after `!=`/`!==` -> `==` and a leading `!`/`not` are peeled into a flag)
    "S": (r"@v@\s*\.\s*(?:startsWith|startswith|starts_with)\(\s*(?:\"/\"|'/')\s*\)", r"strings\.HasPrefix\(\s*@v@\s*,\s*\"/\"\s*\)",
          r"@v@\.charAt\(\s*0\s*\)\s*==\s*'/'", r"@v@\[\s*0\s*\]\s*===?\s*(?:\"/\"|'/')",
          r"@v@\.chars\(\)\.next\(\)\s*==\s*Some\('/'\)"),
    "DS": (r"@v@\s*\.\s*(?:startsWith|startswith|starts_with)\(\s*(?:\"//\"|'//')\s*\)", r"strings\.HasPrefix\(\s*@v@\s*,\s*\"//\"\s*\)",
           r"@v@\.charAt\(\s*1\s*\)\s*==\s*'/'", r"@v@\[\s*1\s*\]\s*===?\s*(?:\"/\"|'/')", r"@v@\[\s*:\s*2\s*\]\s*==\s*(?:\"//\"|'//')"),
    "BS": (r"@v@\s*\.\s*(?:contains|includes)\(\s*" + _BS + r"\s*\)", r"strings\.Contains(?:Any|Rune)?\(\s*@v@\s*,\s*(?:\"[^\"\n]*\\\\[^\"\n]*\"|'\\\\')\s*\)",
           _BS + r"\s+in\s+@v@", r"@v@\.charAt\(\s*1\s*\)\s*==\s*'\\\\'", r"@v@\[\s*1\s*\]\s*===?\s*" + _BS,
           r"@v@\s*\.\s*(?:startsWith|startswith|starts_with)\(\s*(?:\"/\\\\\"|'/\\\\')\s*\)",
           r"@v@\.indexOf\(\s*" + _BS + r"\s*\)\s*(?:>=\s*0|!==?\s*-1|>\s*-1)"),
    "CC": (r"@v@\.chars\(\)\.anyMatch\(\s*(?P<c>\w+)\s*->\s*(?P=c)\s*<\s*(?:0x20|32|' ')(?:\s*\|\|\s*(?P=c)\s*==\s*(?:0x7f|127))?\s*\)",
           r"@v@\.chars\(\)\.anyMatch\(\s*Character::isISOControl\s*\)",
           r"/\[[^\]\n]*\\(?:x00|u0000)-\\(?:x1[fF]|u001[fF])[^\]\n]*\]/[a-z]*\.test\(\s*@v@\s*\)",
           r"re\.search\(\s*r?[\"']\[[^\]\n]*\\x00-\\x1[fF][^\]\n]*\][\"']\s*,\s*@v@\s*\)",
           r"any\(\s*ord\((?P<p>\w+)\)\s*<\s*(?:32|0x20)\s+for\s+(?P=p)\s+in\s+@v@\s*\)",
           r"strings\.IndexFunc\(\s*@v@\s*,\s*unicode\.IsControl\s*\)\s*(?:>=\s*0|!=\s*-1)",
           r"strings\.ContainsFunc\(\s*@v@\s*,\s*unicode\.IsControl\s*\)",
           r"@v@\.(?:chars|bytes)\(\)\.any\(\s*\|(?P<r>\w+)\|\s*(?P=r)\.is_(?:ascii_)?control\(\)\s*\)"),
}
_P9_IMPRIMIVEL = r"@v@\.isprintable\(\)"  # positive = no control character (acceptance polarity of CC)
_P9_TAMANHO = r"(?:@v@\.length\(\)|@v@\.length|len\(\s*@v@\s*\)|@v@\.len\(\))\s*(?:>\s*1|>=\s*2)"


def _sem_parenteses_externos(c: str) -> str:
    c = c.strip()
    while c.startswith("(") and c.endswith(")") and _fim_agrupamento(c) == len(c):
        c = c[1:-1].strip()
    return c


def _conjuntos(c: str, ling: str) -> list[str]:
    """Top-level `&&` / `and` operands (string literals and parentheses respected)."""
    sem, partes, nivel, inicio, k = _sem_textos(c), [], 0, 0, 0
    while k < len(sem):
        ch = sem[k]
        nivel += ch in "([{"
        nivel -= ch in ")]}"
        if nivel == 0 and sem.startswith("&&", k):
            partes.append(c[inicio:k])
            inicio = k = k + 2
            continue
        if nivel == 0 and ling == "python" and re.match(r"\sand\s", sem[k:k + 5]):
            partes.append(c[inicio:k])
            inicio = k = k + 5
            continue
        k += 1
    return [x.strip() for x in partes + [c[inicio:]] if x.strip()]


def _checagem_p9(clausula: str, valor: str) -> tuple[str, bool] | None:
    """(check, negated) of one clause about `valor`, or None."""
    c, neg = _sem_parenteses_externos(clausula), False
    while True:
        m = re.fullmatch(r"(?:!\s*|not\s+)(?P<x>.+)", c, re.S)
        if not m:
            break
        c, neg = _sem_parenteses_externos(m.group("x")), not neg
    v = re.escape(valor)
    if re.fullmatch(_P9_IMPRIMIVEL.replace("@v@", v), c):
        return "CC", not neg
    cmp = re.fullmatch(r"(?P<a>.+?)\s*(?P<o>!==?|===?)\s*(?P<b>.+)", c, re.S)
    if cmp and not cmp.group("a").rstrip().endswith(("!", "=", "<", ">")):
        c, neg = cmp.group("a") + " == " + cmp.group("b"), neg != cmp.group("o").startswith("!")
    for nome, padroes in _P9_CHECAGENS.items():
        if any(re.fullmatch(p.replace("@v@", v), c, re.S) for p in padroes):
            return nome, neg
    return None


def _cobertura(condicao: str, valor: str, ling: str, rejeicao: bool) -> set[str]:
    """Checks that a condition establishes for `valor`: an exiting condition (rejeicao) through its disjuncts, an
    accepting one through its conjuncts. A `len > 1 &&` guard only qualifies second-character checks."""
    cobre, c = set(), _sem_parenteses_externos(condicao)
    if _ATRIBUI_EM.search(_sem_textos(c).replace("==", "  ").replace("!=", "  ").replace("<=", "  ").replace(">=", "  ")):
        return cobre
    for parte in (_disjuntos(c, ling) if rejeicao else _conjuntos(c, ling)):
        x = _checagem_p9(parte, valor)
        if x and x[1] == (x[0] == "S") if rejeicao else x and x[1] != (x[0] == "S"):
            cobre.add(x[0])
            continue
        if not rejeicao:
            continue
        partes = _conjuntos(_sem_parenteses_externos(parte), ling)
        if len(partes) == 2 and re.fullmatch(_P9_TAMANHO.replace("@v@", re.escape(valor)), partes[0]):
            for d in _disjuntos(_sem_parenteses_externos(partes[1]), ling):
                y = _checagem_p9(d, valor)
                if y and y[0] in ("DS", "BS") and not y[1]:
                    cobre.add(y[0])
    return cobre


_P9_TODAS = frozenset(("S", "DS", "BS", "CC"))


def _constante_redirect(contexto: _Contexto, expr: str, bases: frozenset = frozenset()) -> bool:
    """A redirect value fixed by the code: a literal (a template interpolating only literal constants), a literal
    constant, a proven constant base, or one of these through `.to_string()`/`.into()`/`String::from`/`.href`."""
    e = expr.strip().rstrip(";").strip()
    for _ in range(3):
        e = re.sub(r"^(?:String::from|String|str)\(\s*(.*)\s*\)$|^(.*?)\s*\.\s*(?:to_string|to_owned|into|toString|String|"
                   r"as_str|clone)\(\s*\)$|^(.*?)\.href$", lambda m: next(g for g in m.groups() if g is not None), e).strip()
        e = re.sub(r"^&\s*", "", e)
    if e in bases:
        return True
    if re.fullmatch(r"\"[^\"\\\n]*\"|'[^'\\\n]*'", e):
        return True
    t = re.fullmatch(r"\x60(?P<c>[^\x60\\\n]*)\x60", e)
    if t:
        return all(_constante_literal(contexto, n) and not _sombreado_ate(contexto, n, 0)
                   for n in re.findall(r"\$\{\s*([A-Za-z_$][\w$]*)\s*\}", t.group("c"))) and \
            not re.search(r"\$\{(?!\s*[A-Za-z_$][\w$]*\s*\})", t.group("c"))
    return bool(re.fullmatch(r"[A-Za-z_]\w*", e)) and _constante_literal(contexto, e) and not _sombreado_ate(contexto, e, 0)


def _parse_constante(contexto: _Contexto, rhs: str) -> bool:
    """`Url::parse(C)..`, `new URL(C)`, `urlparse(C)`, `URI.create(C)` of a literal or a literal constant."""
    m = re.fullmatch(r"(?:Url::parse|new\s+URL|(?:urllib\.parse\.)?urlparse|URI\.create|new\s+URI)\(\s*(?P<c>[^(),]+?)\s*\)"
                     r"\s*(?:\.expect\([^()]*\)|\.unwrap\(\)|\?)?\s*;?", rhs.strip())
    return bool(m) and _constante_redirect(contexto, m.group("c"))


def _bases_constantes(contexto: _Contexto, ini: int, fim: int) -> frozenset:
    """Names bound exactly once in lines ini..fim to a parse of a constant origin."""
    nomes = set()
    for j in range(ini, fim + 1):
        m = re.match(r"^\s*(?:(?:let|const|var|final|val)\s+)?(?:[\w.<>]+\s+)?(?P<n>[a-z_]\w*)\s*(?::\s*[^=\n]{1,40})?\s*:?="
                     r"(?![=>])\s*(?P<r>.+?)\s*;?\s*$", contexto.codigo[j])
        if m and _parse_constante(contexto, m.group("r")) and \
                sum(1 for x in range(ini, fim + 1) if _reatribui(contexto.codigo[x], m.group("n"))) == 1:
            nomes.add(m.group("n"))
    return frozenset(nomes)


def _origens_constantes(contexto: _Contexto, nome: str) -> bool:
    """`nome` is a top-level constant collection (`new Set([..])`, `[..]`, `frozenset({..})`, `Set.of(..)`) of exact
    origins (`scheme://host[:port]`, literals or literal constants), bound once and never mutated in the file."""
    arquivo = _do_arquivo(contexto)
    chave = ("p9_origens", nome)
    if chave not in arquivo._buscas:
        ok, n = False, re.escape(nome)
        ligacoes = [j for j, l in enumerate(arquivo.codigo) if _reatribui(l, nome)]
        if len(ligacoes) == 1 and arquivo._chave("funcao", ligacoes[0])[0] != "funcao":
            m = re.search(n + r"\s*(?::[^=\n]{1,40})?=\s*(?:Object\.freeze\()?(?:new\s+Set\(\s*\[|\[|frozenset\(\s*[\[{(]|Set\.of\(|\{)"
                          r"(?P<e>[^\[\](){}\n]*)", arquivo.codigo[ligacoes[0]])
            itens = [x.strip() for x in m.group("e").split(",") if x.strip()] if m else []
            valores = [x[1:-1] if re.fullmatch(r"\"[^\"\n]*\"|'[^'\n]*'", x) else _valor_literal(contexto, x)
                       if re.fullmatch(r"[A-Za-z_]\w*", x) else None for x in itens]
            ok = bool(valores) and all(v is not None and re.fullmatch(r"https?://[A-Za-z0-9.-]{1,253}(?::\d{1,5})?", v)
                                       for v in valores) \
                and not any(re.search(r"(?<![\w$.])" + n + r"\s*\.\s*(?:add|push|unshift|splice|update|delete|clear)\(", l)
                            for l in arquivo.codigo)
        arquivo._buscas[chave] = ok
    return arquivo._buscas[chave]


def _origem_igual(contexto: _Contexto, clausula: str, t: str, bases: frozenset, ling: str) -> bool | None:
    """P9a: the clause compares t's origin with a constant origin exactly (True: equal-when-true; False: the clause
    is the negation, i.e. true when different); None when it is not such a comparison."""
    c, neg = _sem_parenteses_externos(clausula), False
    m = re.fullmatch(r"(?:!\s*|not\s+)(?P<x>.+)", c, re.S)
    if m:
        c, neg = _sem_parenteses_externos(m.group("x")), True
    tt = re.escape(t)
    lado = r"(?:" + tt + r"\.origin(?:\(\))?)"
    outro = r"(?:" + "|".join([re.escape(b) + r"\.origin(?:\(\))?" for b in sorted(bases)] + [r"new\s+URL\(\s*[^()]+\)\.origin",
                                                                                              r"[A-Za-z_]\w*"]) + r")"
    cmp = re.fullmatch(r"(?P<a>" + lado + r"|" + outro + r")\s*(?P<o>!==?|===?)\s*(?P<b>" + lado + r"|" + outro + r")", c)
    if cmp:
        a, b = cmp.group("a"), cmp.group("b")
        o = b if re.fullmatch(lado, a) else a if re.fullmatch(lado, b) else None
        if o is None:
            return None
        if re.fullmatch(r"[A-Za-z_]\w*", o):
            v = _valor_literal(contexto, o)
            if not (v and re.fullmatch(r"https?://[A-Za-z0-9.-]{1,253}(?::\d{1,5})?", v)):
                return None
        elif o.startswith("new"):
            if not _parse_constante(contexto, o.replace(".origin", "")):
                return None
        return neg == cmp.group("o").startswith("!")
    has = re.fullmatch(r"(?P<s>[A-Za-z_]\w*)\.(?:has|includes)\(\s*" + lado + r"\s*\)", c)
    if has and _origens_constantes(contexto, has.group("s")):
        return not neg
    return None


def _validador_redirect(contexto: _Contexto, nome: str) -> tuple[int, int | None] | None:
    """P9: the same-file helper `nome` (one definition, never rebound) returns only constants or a validated value of
    one parameter: (validated parameter position, base parameter position for P9a or None). Memoized per file."""
    arquivo = _do_arquivo(contexto)
    chave = ("p9_validador", nome)
    if chave in arquivo._buscas:
        return arquivo._buscas[chave]
    arquivo._buscas[chave] = None
    defs = [(a, b) for n, a, b in contexto.indice.funcoes(contexto.caminho) if n == nome]
    if len(defs) != 1 or any(_reatribui(l, nome) for l in arquivo.codigo):
        return None
    ini, fim = defs[0]
    params = _parametros(contexto.linguagem, arquivo.codigo, ini, nome)
    contexto.indice.gastar((fim - ini) // 8 + 1)
    for p, posicao in [(p, n) for n, p in enumerate(params)]:
        if any(_reatribui(arquivo.codigo[j], p) for j in range(ini + 1, fim + 1)):
            continue
        r = _valida_corpo(arquivo, params, posicao, ini, fim)
        if r is not None:
            arquivo._buscas[chave] = r
            return r
    return None


def _valida_corpo(arquivo: _Contexto, params: list[str], posicao: int, ini: int, fim: int) -> tuple[int, int | None] | None:
    ling, codigo, p = arquivo.linguagem, arquivo.codigo, params[posicao]
    bases_locais = _bases_constantes(arquivo, ini + 1, fim)
    if ling == "rust":
        return _valida_rust(arquivo, params, posicao, ini, fim, bases_locais)
    retornos = _retornos(ling, codigo[ini:fim + 1])
    if not retornos:
        return None
    base = next((_recuo(l) for l in codigo[ini + 1:fim + 1] if l.strip() and l.strip() not in ("{", "}")), None)
    juntados = {}  # P9a (TS): names bound only to `new URL(p, CONST)` in the helper
    for t in set(re.findall(r"(?<![\w$.])([a-z_]\w*)\s*=\s*new\s+URL\(\s*" + re.escape(p) + r"\s*,", "\n".join(codigo[ini:fim + 1]))):
        ligs = [j for j in range(ini + 1, fim + 1) if _reatribui(codigo[j], t)]
        ok = all(re.search(re.escape(t) + r"\s*=\s*new\s+URL\(\s*" + re.escape(p) + r"\s*,\s*(?P<b>[^()]+?)\s*\)\s*;?\s*$", codigo[j])
                 and _constante_redirect(arquivo, re.search(r"new\s+URL\(\s*[^,]+,\s*(?P<b>[^()]+?)\s*\)", codigo[j]).group("b"))
                 for j in ligs) and not any(re.search(r"(?<![\w$.])" + re.escape(t) + r"\.\w+\s*=(?!=)", codigo[j])
                                            for j in range(ini + 1, fim + 1))
        if ok and ligs:
            juntados[t] = True
    for j, expr, _ in retornos:
        j += ini
        e = _topo(expr.strip().rstrip(";").replace(",", ";"))[0].strip() if ling == "go" else expr.strip().rstrip(";").strip()
        if _constante_redirect(arquivo, e, bases_locais):
            continue
        cobre, alvo = set(), e
        ternario = (re.fullmatch(r"(?P<c>[^?\n]+?)\s*\?\s*(?P<a>[^:?\n]+?)\s*:\s*(?P<b>.+)", e) if ling in ("typescript", "java")
                    else re.fullmatch(r"(?P<a>\S+)\s+if\s+(?P<c>.+?)\s+else\s+(?P<b>.+)", e) if ling == "python" else None)
        if ternario:
            if not _constante_redirect(arquivo, ternario.group("b"), bases_locais):
                return None
            alvo = ternario.group("a").strip()
        raiz = re.sub(r"\.(?:href|toString\(\))$", "", alvo)
        refeito = _go_refeito(arquivo, alvo, p, ini, j) if ling == "go" else None
        if refeito is not None:  # Go: `url.URL{Path: u.Path, RawQuery: u.RawQuery}.String()` with u = url.Parse(p)
            cobre = {"CC", "BS"} if _url_parse_saida(arquivo, p, ini, j, base) else set()
            for h in _saidas_topo(arquivo, ini, j, base):
                cobre |= _cobertura(_condicao(arquivo, h), refeito, ling, True)
            if not _P9_TODAS <= cobre:
                return None
            continue
        if raiz in juntados:
            if not (ternario and _origem_igual(arquivo, ternario.group("c"), raiz, bases_locais, ling)) and not any(
                    _origem_igual(arquivo, d, raiz, bases_locais, ling) is False
                    for h in _saidas_topo(arquivo, ini, j, base) for d in _disjuntos(_condicao(arquivo, h), ling)):
                return None
            continue
        if alvo != p:
            return None
        if ternario:
            cobre |= _cobertura(ternario.group("c"), p, ling, False)
        for h in _saidas_topo(arquivo, ini, j, base):
            cobre |= _cobertura(_condicao(arquivo, h), p, ling, True)
        aceita = _if_aceitante(arquivo, ini, j, base)
        if aceita is not None:
            cobre |= _cobertura(aceita, p, ling, False)
        if ling == "go" and _url_parse_saida(arquivo, p, ini, j, base):
            cobre.add("CC")
        if not _P9_TODAS <= cobre:
            return None
    return posicao, None


def _go_refeito(arquivo: _Contexto, alvo: str, p: str, ini: int, j: int) -> str | None:
    """Go: `alvo` is `X.String()` where X is bound once to `url.URL{Path: u.Path[, RawQuery: u.RawQuery][, Fragment:
    u.Fragment]}` and u once to `url.Parse(p)`: returns "u.Path" (re-serialization escapes backslashes)."""
    m = re.fullmatch(r"(?P<x>[a-z_]\w*)\.String\(\)", alvo)
    lx = _ligacao_unica(arquivo, m.group("x"), ini, j) if m else None
    c = re.fullmatch(r"&?url\.URL\{\s*(?P<c>[^{}]*)\}", lx[1].strip()) if lx else None
    if not c:
        return None
    campos = [x.strip() for x in c.group("c").split(",") if x.strip()]
    us = {re.fullmatch(r"(?:Path|RawQuery|Fragment)\s*:\s*(?P<u>[a-z_]\w*)\.(?:Path|RawQuery|Fragment)", x) for x in campos}
    if None in us or not any(x.startswith("Path") for x in campos) or len({x.group("u") for x in us}) != 1:
        return None
    u = next(iter(us)).group("u")
    lu = [h for h in range(ini + 1, j) if re.match(r"^\s*" + re.escape(u) + r"\s*,\s*\w+\s*:?=\s*url\.(?:Parse|ParseRequestURI)\(\s*"
                                                 + re.escape(p) + r"\s*\)\s*$", arquivo.codigo[h])]
    if len(lu) != 1 or sum(1 for h in range(ini + 1, j) if _reatribui(arquivo.codigo[h], u)) != 1 \
            or any(re.search(r"(?<![\w$.])" + re.escape(u) + r"\.\w+\s*=(?!=)", arquivo.codigo[h]) for h in range(ini + 1, j)):
        return None
    return u + ".Path"


def _saidas_topo(arquivo: _Contexto, ini: int, j: int, base: int | None) -> list[int]:
    """Top-level `if` lines of the helper before line j whose block always exits."""
    return [h for h in range(ini + 1, j) if base is not None and _recuo(arquivo.codigo[h]) == base
            and _condicao(arquivo, h) is not None and _saida(arquivo, h)]


def _if_aceitante(arquivo: _Contexto, ini: int, j: int, base: int | None) -> str | None:
    """Condition of the top-level `if` whose only statement is the return at line j (same line or a one-line block)."""
    codigo = arquivo.codigo
    if base is not None and _recuo(codigo[j]) == base and _condicao(arquivo, j) is not None:
        return _condicao(arquivo, j)
    h = j - 1
    if h > ini and base is not None and _recuo(codigo[h]) == base and _condicao(arquivo, h) is not None \
            and _recuo(codigo[j]) > base and (j + 1 >= len(codigo) or _recuo(codigo[j + 1]) <= base):
        if arquivo.linguagem == "python" or (codigo[h].rstrip().endswith("{") and codigo[j + 1].strip().startswith("}")):
            return _condicao(arquivo, h)
    return None


def _url_parse_saida(arquivo: _Contexto, p: str, ini: int, j: int, base: int | None) -> bool:
    """Go: `u, err := url.Parse(p)` at top level, then an exiting `if` with an `err != nil` disjunct (url.Parse
    rejects ASCII control characters)."""
    for h in range(ini + 1, j):
        m = re.match(r"^\s*\w+\s*,\s*(?P<e>\w+)\s*:?=\s*url\.(?:Parse|ParseRequestURI)\(\s*" + re.escape(p) + r"\s*\)\s*$",
                     arquivo.codigo[h])
        if m and _recuo(arquivo.codigo[h]) == base:
            return any(re.fullmatch(re.escape(m.group("e")) + r"\s*!=\s*nil", d)
                       for k in _saidas_topo(arquivo, h, j, base) for d in _disjuntos(_condicao(arquivo, k), "go"))
    return False


def _corpo_rust(texto: str) -> str | None:
    """Tail expression of a Rust function body text (from its first `{`)."""
    a = texto.find("{")
    if a < 0:
        return None
    fim = a + _fim_agrupamento(texto[a:])
    corpo = texto[a + 1:fim - 1]
    sem, nivel, ultimo = _sem_textos(corpo), 0, -1
    for k, ch in enumerate(sem):
        nivel += ch in "([{"
        nivel -= ch in ")]}"
        if ch == ";" and nivel == 0:
            ultimo = k
    return corpo[ultimo + 1:].strip() or None


def _bracos_rust(expr: str) -> list[tuple[str, str | None, str]] | None:
    """Arms of a Rust `match X { .. }` [(pattern, guard, value)] or of `if C { A } else { B }` [("if", C, A),
    ("else", None, B)]; None when the expression is neither."""
    e = expr.strip()
    m = re.match(r"match\s+(?P<s>[^{]+?)\s*\{", e)
    if m:
        a = m.end() - 1
        if a + _fim_agrupamento(e[a:]) != len(e):
            return None
        corpo, bracos = e[a + 1:-1], []
        sem, nivel, inicio = _sem_textos(corpo), 0, 0
        pedacos = []
        for k, ch in enumerate(sem):
            nivel += ch in "([{"
            nivel -= ch in ")]}"
            if ch == "," and nivel == 0:
                pedacos.append(corpo[inicio:k])
                inicio = k + 1
        pedacos.append(corpo[inicio:])
        for b in (x.strip() for x in pedacos if x.strip()):
            q = re.fullmatch(r"(?P<p>[^=]+?)(?:\s+if\s+(?P<g>.+?))?\s*=>\s*(?P<v>.+)", b, re.S)
            if not q:
                return None
            v = q.group("v").strip()
            if v.startswith("{") and v.endswith("}"):
                v = v[1:-1].strip()
            bracos.append((q.group("p").strip(), q.group("g"), v))
        return bracos
    m = re.match(r"if\s+(?P<c>[^{]+?)\s*\{", e)
    if m:
        a = m.end() - 1
        f1 = a + _fim_agrupamento(e[a:])
        resto = re.match(r"\s*else\s*\{", e[f1:])
        if not resto:
            return None
        b = f1 + resto.end() - 1
        if b + _fim_agrupamento(e[b:]) != len(e):
            return None
        return [("if", m.group("c"), e[a + 1:f1 - 1].strip()), ("else", None, e[b + 1:-1].strip())]
    return None


def _valida_rust(arquivo: _Contexto, params: list[str], posicao: int, ini: int, fim: int, bases: frozenset):
    """Rust helper whose tail is `match B.join(p) { Ok(t) if t.origin() == B.origin() => t.., _ => CONST }` (P9a; B a
    local constant parse or a parameter checked at the call site) or `if <P9b checks of p> { p.. } else { CONST }`."""
    p, texto = params[posicao], "\n".join(arquivo.codigo[ini:fim + 1])
    if re.search(r"(?<![\w$])return\b", _sem_textos(texto)):
        return None
    cauda = _corpo_rust(texto)
    bracos = _bracos_rust(cauda) if cauda else None
    if not bracos:
        return None
    j = re.match(r"match\s+&?(?P<b>[a-z_]\w*)\.join\(\s*&?" + re.escape(p) + r"\s*\)", cauda)
    if j:
        b = j.group("b")
        base_param = params.index(b) if b in params else None
        if base_param is None and b not in bases:
            return None
        todas = bases | {b}
        for padrao, guarda, valor in bracos:
            if _constante_redirect(arquivo, valor, todas) or re.fullmatch(re.escape(b) + r"\.join\(\s*\"[^\"\n]*\"\s*\)\s*"
                                                                          r"(?:\.unwrap\(\)|\.expect\([^()]*\))\s*\.to_string\(\)", valor):
                continue
            t = re.fullmatch(r"Ok\(\s*(?P<t>[a-z_]\w*)\s*\)", padrao)
            if not (t and guarda and re.fullmatch(re.escape(t.group("t")) + r"(?:\.to_string\(\)|\.into\(\)|\.as_str\(\)\.to_owned\(\))?",
                                                  valor)):
                return None
            if not any(_origem_igual(arquivo, g, t.group("t"), frozenset({b}), "rust") for g in _conjuntos(guarda, "rust")):
                return None
        return posicao, base_param
    if bracos[0][0] == "if":
        _, cond, a = bracos[0]
        if not re.fullmatch(re.escape(p) + r"(?:\.to_string\(\)|\.into\(\)|\.to_owned\(\))?", a) or \
                not _constante_redirect(arquivo, bracos[1][2], bases):
            return None
        return (posicao, None) if _P9_TODAS <= _cobertura(cond, p, "rust", False) else None
    return None


def _chamada_redirect_ok(contexto: _Contexto, expr: str, i: int) -> bool:
    """`expr` calls a P9 validator helper; a P9a base parameter must receive a constant-origin parse."""
    e = re.sub(r"^\s*&\s*|\s*(?:\.as_str\(\)|\.to_string\(\)|\?)\s*$", "", expr.strip())
    m = re.fullmatch(r"(?:(?:this|self|Self)\s*(?:\.|::)\s*)?(?P<f>[A-Za-z_]\w*)\s*(?P<a>\(.*\))", e, re.S)
    if not m or _fim_chamada(m.group("a")) != len(m.group("a")):
        return False
    r = _validador_redirect(contexto, m.group("f"))
    if r is None:
        return False
    args = [re.sub(r"^&\s*", "", a.strip()) for a in _argumentos(m.group("a"))]
    if r[1] is None:
        return True
    ini, fim, proprio = _escopo(contexto, i)
    return proprio and len(args) > r[1] and args[r[1]] in _bases_constantes(contexto, ini, fim)


def _redirect_validado(contexto: _Contexto, alvo: str, i: int) -> bool:
    """P9 (public): the redirect target expression `alvo` at line i is proven safe: a constant, a call to a same-file
    validator helper (every return a constant or the parameter after a same-origin check against a constant base
    (P9a) or the local-path checks: starts with "/", not "//", no backslash, control characters rejected (P9b)), or a
    name whose every binding in its function is one of these (Rust `match`/`if` arms included). Callable by any
    redirect sink (framework redirect APIs, raw `Location` headers)."""
    if contexto.indice is None or contexto.caminho not in contexto.indice.arquivos:
        return False
    e = re.sub(r"^\s*&\s*|\s*(?:\.as_str\(\)|\.to_string\(\)|\.as_ref\(\))\s*$", "", alvo.strip())
    if _constante_redirect(contexto, e) or _chamada_redirect_ok(contexto, e, i):
        return True
    if not re.fullmatch(r"[a-z_]\w*", e):
        return False
    ini, fim, proprio = _escopo(contexto, i)
    if not proprio or e in _parametros(contexto.linguagem, contexto.codigo, ini, "") or \
            e in _identificadores_de_parametros(_do_arquivo(contexto)):
        return False
    ligacoes = [j for j in range(ini, fim + 1) if _reatribui(contexto.codigo[j], e)]
    if not ligacoes:
        return False
    bases = _bases_constantes(contexto, ini, fim)
    guarda = _guarda_redirect(contexto, e, i, ini, bases)
    if guarda is not None:  # a dominating check whose failure exits or resets e to a constant: later bindings only
        ligacoes = [j for j in ligacoes if j > guarda[1]]
        if not ligacoes:
            return True
    for j in ligacoes:
        texto = _instrucao(contexto.codigo, j) if contexto.linguagem != "rust" else "\n".join(contexto.codigo[j:fim + 1])
        m = re.match(r"^\s*(?:(?:let|const|var|final|val)\s+)?(?:[\w.<>]+\s+)?" + re.escape(e) + r"\s*(?P<t>,\s*\w+\s*)?"
                     r"(?::\s*[^=\n]{1,40})?\s*:?=(?![=>])\s*", texto)
        if not m:
            return False
        rhs = texto[m.end():]
        if contexto.linguagem == "rust":
            a = rhs.find("match") if rhs.startswith("match") else -1
            if a == 0:
                abre = rhs.find("{")
                rhs = rhs[:abre + _fim_agrupamento(rhs[abre:])]
            else:
                rhs = rhs.split(";")[0]
        rhs = rhs.strip().rstrip(";").strip()
        if _constante_redirect(contexto, rhs, bases) or _chamada_redirect_ok(contexto, rhs, j):
            continue
        bracos = _bracos_rust(rhs) if contexto.linguagem == "rust" else None
        if not bracos or not all(_constante_redirect(contexto, v, bases) or _chamada_redirect_ok(contexto, v, j)
                                 for _, _, v in bracos):
            return False
    return True


_P9_PREDICADOS = re.compile(r"(?:url_has_allowed_host_and_scheme|is_safe_url)\(\s*(?:url\s*=\s*)?(?P<v>[a-z_]\w*)\b")


def _guarda_redirect(contexto: _Contexto, e: str, i: int, ini: int, bases: frozenset) -> tuple[int, int] | None:
    """(header, last line) of a top-level `if` dominating line i that rejects `e` unless it is safe (a negated
    Django `url_has_allowed_host_and_scheme`/`is_safe_url` of e, or the four P9b checks as disjuncts) and whose
    block exits or only rebinds e to a constant (or a Python `settings.UPPER` value); None otherwise."""
    python = contexto.linguagem == "python"
    for h in range(i - 1, ini, -1):
        if not _IF_SIMPLES.match(contexto.codigo[h]) or not _no_topo(contexto, h, i):
            continue
        texto = _instrucao(contexto.codigo, h)
        m = re.match(r"\s*if\s*(?P<c>.*?)\s*(?::|\{)?\s*$", texto, re.S) if python else \
            re.match(r"\s*if\s*(?P<c>\(.*\))\s*\{?\s*$", texto, re.S) or re.match(r"\s*if\s+(?P<c>[^{]*?)\s*\{\s*$", texto, re.S)
        if not m:
            continue
        c = _sem_parenteses_externos(m.group("c"))
        neg = re.fullmatch(r"(?:not\s+|!\s*)(?P<x>.+)", c, re.S)
        x = _P9_PREDICADOS.match(neg.group("x").strip()) if neg and python else None
        if not ((x and x.group("v") == e and _fim_chamada(neg.group("x").strip()) == len(neg.group("x").strip()))
                or _P9_TODAS <= _cobertura(c, e, contexto.linguagem, True)):
            continue
        fim_h = _fim_da_instrucao(contexto.codigo, h)
        if fim_h == h:
            fim = _fim_do_if(contexto, h)
        elif python:
            fim = fim_h
            for j in range(fim_h + 1, len(contexto.codigo)):
                if contexto.codigo[j].strip() and _recuo(contexto.codigo[j]) <= _recuo(contexto.codigo[h]):
                    break
                fim = j
        else:
            fim = _fim_chaves(contexto.codigo, h)
        corpo = [l.strip() for l in contexto.codigo[fim_h + 1:fim + 1] if l.strip() and l.strip() not in ("{", "}")]
        if _saida(contexto, h) and fim_h == h:
            return h, fim
        r = re.fullmatch(re.escape(e) + r"\s*=\s*(?P<r>.+?)\s*;?", corpo[0]) if len(corpo) == 1 else None
        if r and (_constante_redirect(contexto, r.group("r"), bases)
                  or (python and re.fullmatch(r"(?:settings|config|conf)\.[A-Z][A-Z0-9_]*", r.group("r")))):
            return h, fim
        if corpo and _tipo_saida(corpo[-1]) and len(corpo) <= 2 and fim_h != h:
            return h, fim
        return None
    return None


_P9_SINKS = {  # S0 redirect sinks whose target argument position is known: (call regex, argument selector)
    "python": ((re.compile(r"(?<![\w.])(?:redirect|HttpResponseRedirect|HttpResponsePermanentRedirect|RedirectResponse)\("), 0),),
    "java": ((re.compile(r"\.sendRedirect\("), 0), (re.compile(r"\"redirect:\"\s*\+\s*"), "resto")),
    "typescript": ((re.compile(r"\b(?:res|ctx|reply|response)\.redirect\("), "url"),),
    "rust": ((re.compile(r"\bRedirect::(?:to|temporary|permanent|see_other)\("), 0),),
    "go": ((re.compile(r"\bhttp\.Redirect\("), 2),),
}


def _redirects_validados(sinks, contexto: _Contexto, i: int) -> bool:
    """P9 hook: every sink match on line i is a known redirect call whose target passes `_redirect_validado`."""
    formas = _P9_SINKS.get(contexto.linguagem)
    logica = contexto.logicas[i][0]
    achados = [m for p in sinks for m in p.finditer(logica)]
    if not formas or not achados:
        return False
    for m in achados:
        forma = next(((rx, sel) for rx, sel in formas if rx.match(logica, m.start())), None)
        if forma is None:
            return False
        rx, sel = forma
        r = rx.match(logica, m.start())
        if sel == "resto":
            alvo = logica[r.end():].strip().rstrip(";").strip()
            if len(_topo(alvo.replace("+", ";"))) != 1 or alvo.endswith(")") and _fim_chamada(alvo) != len(alvo):
                return False
        else:
            args = [a.strip() for a in _argumentos(logica[r.end() - 1:])]
            if sel == "url":
                args = [a for a in args if not re.fullmatch(r"\d+|(?:HttpStatus|StatusCodes|http\.Status)\.\w+", a)]
                if len(args) != 1:
                    return False
                alvo = args[0]
            else:
                if len(args) <= sel:
                    return False
                alvo = re.sub(r"^url\s*=\s*", "", args[sel])
        if not _redirect_validado(contexto, alvo, i):
            return False
    return True


def _padrao_ois(contexto: _Contexto, expr: str) -> list[str] | None:
    """D4: the `;`-split rules of `ObjectInputFilter.Config.createFilter(P)` (inline, or a static final field) with P
    built only from string literals and `+`; None when not provable."""
    e = expr.strip()
    m = re.fullmatch(r"ObjectInputFilter\.Config\.createFilter\(\s*(?P<l>\"[^\"\n]{0,400}\"(?:\s*\+\s*\"[^\"\n]{0,400}\"){0,20})\s*\)", e)
    if m:
        padrao = "".join(re.findall(r"\"([^\"\n]*)\"", m.group("l")))
    elif re.fullmatch(r"[A-Z_][A-Z0-9_]*", e) and not _sombreado_ate(contexto, e, 0):
        padrao = _filtro_constante(contexto.codigo, e)
    else:
        padrao = None
    return [r.strip() for r in padrao.split(";")] if padrao else None


def _filtro_ois_ok(regras: list[str] | None) -> bool:
    return bool(regras) and regras[-1] == "!*" and "*" not in regras and "**" not in regras \
        and all(map(_regra_estreita, regras[:-1])) \
        and not any(r.startswith(_D4_VENDORS) for r in regras[:-1] if not r.startswith("!"))


def _ois_filtrado(contexto: _Contexto, i: int) -> bool:
    """D4: every ObjectInputStream construction/read on line i is on a stream `v` whose deny-by-default literal filter
    (`v.setObjectInputFilter(F)`, F ending `!*`, narrow allow rules) is set in the same function before every read of
    `v` and dominates it; or a JVM-wide `ObjectInputFilter.Config.setSerialFilter(F)` with such F is in the files."""
    if contexto.linguagem != "java" or contexto.indice is None:
        return False
    arquivo = _do_arquivo(contexto)
    if ("d4_global",) not in arquivo._buscas:
        ok = False
        for c in sorted(contexto.indice.com_palavra("setSerialFilter")):
            if contexto.indice.arquivos[c][0] != "java":
                continue
            for l in contexto.indice.codigo(c):
                g = re.search(r"ObjectInputFilter\.Config\.setSerialFilter\(\s*(?P<f>.+?)\s*\)\s*;", l)
                if g and _filtro_ois_ok(_padrao_ois(arquivo if c == contexto.caminho else arquivo, g.group("f"))):
                    ok = True
        arquivo._buscas[("d4_global",)] = ok
    if arquivo._buscas[("d4_global",)]:
        return True
    logica, codigo = contexto.logicas[i][0], contexto.codigo
    usos = [("decl", m.group("v")) for m in re.finditer(r"\b(?P<v>[a-z_]\w*)\s*=\s*new\s+ObjectInputStream\(", logica)]
    usos += [("le", m.group("v")) for m in re.finditer(r"\b(?P<v>[a-z_]\w*)\s*\.\s*read(?:Object|Unshared)\(", logica)]
    total = len(re.findall(r"\bnew\s+ObjectInputStream\(|\.read(?:Object|Unshared)\(", logica))
    if not usos or len(usos) != total:
        return False
    ini, fim, proprio = _escopo(contexto, i)
    if not proprio:
        return False
    for tipo, v in usos:
        vv = re.escape(v)
        sets = [h for h in range(ini, fim + 1)
                if (s := re.match(r"^\s*" + vv + r"\.setObjectInputFilter\(\s*(?P<f>.+?)\s*\)\s*;\s*$", codigo[h]))
                and _filtro_ois_ok(_padrao_ois(contexto, s.group("f")))]
        ligacoes = [j for j in range(ini, fim + 1) if _reatribui(codigo[j], v)]
        if len(ligacoes) != 1 or not sets:
            return False
        h = sets[0]
        primeira = next((j for j in range(ligacoes[0] + 1, fim + 1) if codigo[j].strip()
                         and not codigo[j].strip().startswith(("//", "*", "/*"))), None)
        if h != primeira:  # the filter must be the first statement after the stream is bound (fail closed, as in S0)
            return False
        leituras = [j for j in range(ini, fim + 1) if re.search(r"\b" + vv + r"\s*\.\s*read(?:Object|Unshared|Fields)?\(", codigo[j])]
        if h < ligacoes[0] or any(j <= h or not _domina(contexto, h, j) for j in leituras):
            return False
        if tipo == "le" and not (h < i and _domina(contexto, h, i)):
            return False
    return True


_D4_VENDORS = ("org.apache.", "org.springframework.", "com.sun.", "sun.", "javax.management", "java.rmi", "org.codehaus.groovy",
               "bsh.", "com.mchange", "org.hibernate", "com.alibaba", "org.jboss", "clojure.", "org.mozilla", "com.fasterxml")
_D5_JDK = frozenset("ArrayList LinkedList HashMap LinkedHashMap TreeMap HashSet LinkedHashSet String Integer Long Short Byte "
                    "Double Float Boolean Character BigDecimal BigInteger LocalDate LocalDateTime LocalTime Instant "
                    "OffsetDateTime ZonedDateTime Duration Period".split())


def _classe_declarada(contexto: _Contexto, nome: str) -> bool:
    """A class/record/interface/enum `nome` is declared in some analysed Java file."""
    return any(contexto.indice.arquivos[c][0] == "java" and any(
        re.search(r"\b(?:class|record|interface|enum)\s+" + re.escape(nome) + r"\b", l) for l in contexto.indice.codigo(c))
        for c in sorted(contexto.indice.com_palavra(nome)))


def _ptv_estreito(contexto: _Contexto, i: int) -> bool:
    """D5: `activateDefaultTyping(ptv, ..)` / `enableDefaultTyping(ptv, ..)` whose validator is an inline
    `BasicPolymorphicTypeValidator.builder()...build()` (or a local bound once to one) where every allowIf* argument is
    narrow: a >=2-segment package prefix ending in "." (not java./javax./gadget vendors), a class declared in the
    analysed files or a concrete JDK value/collection class, or allowIfSubTypeIsArray()."""
    if contexto.linguagem != "java" or contexto.indice is None:
        return False
    logica = contexto.logicas[i][0]
    chamadas = list(re.finditer(r"\b(?:enable|activate)DefaultTyping\(", logica))
    if not chamadas or len(chamadas) != len(re.findall(r"DefaultTyping\(|LaissezFaire", logica)):
        return False
    ini, _, proprio = _escopo(contexto, i)
    for c in chamadas:
        args = [a.strip() for a in _argumentos(logica[c.end() - 1:])]
        if not args or not args[0]:
            return False
        ptv = args[0]
        if re.fullmatch(r"[a-z_]\w*", ptv):
            lig = _ligacao_unica(contexto, ptv, ini, i) if proprio else None
            if lig is None:
                return False
            ptv = _instrucao(contexto.codigo, lig[0])
            ptv = ptv[ptv.find("=") + 1:].strip().rstrip(";").strip()
        cad = _cadeia(re.sub(r"\s+", " ", ptv))
        if not cad or cad[0] != ("BasicPolymorphicTypeValidator", None) or cad[1][0] != "builder" or cad[-1][0] != "build":
            return False
        regras = cad[2:-1]
        if not regras:
            return False
        for metodo, a in regras:
            a = (a or "").strip()
            if metodo == "allowIfSubTypeIsArray" and not a:
                continue
            if metodo not in ("allowIfSubType", "allowIfBaseType"):
                return False
            s = re.fullmatch(r"\"(?P<p>[a-z_]\w*(?:\.[a-z_]\w*)+\.)\"", a)
            if s:
                if s.group("p").startswith(("java.", "javax.") + _D4_VENDORS):
                    return False
                continue
            k = re.fullmatch(r"(?:[\w.]+\.)?(?P<n>[A-Z]\w*)\.class", a)
            if not k or k.group("n") in ("Object", "Serializable", "Comparable", "Cloneable"):
                return False
            if k.group("n") not in _D5_JDK and not _classe_declarada(contexto, k.group("n")):
                return False
    return True


_D2_INERTES = frozenset(
    [("builtins", n) for n in "set frozenset list dict tuple str bytes bytearray int float complex bool slice range".split()]
    + [("datetime", n) for n in "date datetime time timedelta timezone".split()]
    + [("decimal", "Decimal"), ("fractions", "Fraction"), ("collections", "OrderedDict"), ("collections", "deque"),
       ("collections", "Counter"), ("uuid", "UUID")])


def _allowlist_pickle(contexto: _Contexto, nome: str) -> bool:
    """D2: module-level literal set/frozenset/tuple/dict of exact (module, name) pairs (or "module.name" strings),
    all inert, bound once and never mutated in any analysed file."""
    arquivo = _do_arquivo(contexto)
    chave = ("d2_lista", nome)
    if chave in arquivo._buscas:
        return arquivo._buscas[chave]
    arquivo._buscas[chave] = False
    n = re.escape(nome)
    defs = [j for j, l in enumerate(arquivo.codigo) if re.match(r"^" + n + r"\s*(?::[^=\n]{1,40})?=(?!=)", l)]
    if len(defs) != 1 or _religado_fora(arquivo, nome):
        return False
    texto = _texto_declaracao(arquivo.linhas, defs[0], arquivo.linhas[defs[0]].find("=") + 1)
    if texto is None:
        return False
    corpo = re.sub(r"^\s*(?:frozenset\(|set\(|tuple\()?", "", texto.strip())
    if not corpo or corpo[0] not in "{([":
        return False
    pares = re.findall(r"\(\s*[\"']([\w.]+)[\"']\s*,\s*[\"'](\w+)[\"']\s*\)", corpo)
    nomes = re.findall(r"(?<![(,]\s)[\"']([\w.]+)\.(\w+)[\"']", re.sub(r"\(\s*[\"'][\w.]+[\"']\s*,\s*[\"']\w+[\"']\s*\)", " ", corpo))
    resto = re.sub(r"\(\s*[\"'][\w.]+[\"']\s*,\s*[\"']\w+[\"']\s*\)\s*(?::\s*[\w.]+)?|[\"'][\w.]+[\"']\s*(?::\s*[\w.]+)?", " ", corpo)
    itens = pares + nomes
    arquivo._buscas[chave] = bool(itens) and re.fullmatch(r"[\s{}()\[\],]*\)?", resto) is not None \
        and all(x in _D2_INERTES for x in itens) \
        and not any(re.search(r"(?<![\w.])" + n + r"\s*(?:\.\s*(?:add|update|append|extend|insert|setdefault|__setitem__)\(|\[[^\]]*\]\s*=|\|=)", l)
                    for c in sorted(contexto.indice.com_palavra(nome)) for l in contexto.indice.codigo(c))
    return arquivo._buscas[chave]


def _unpickler_restrito(contexto: _Contexto, classe: str) -> bool:
    """D2: same-file `class C(pickle.Unpickler)` whose `find_class(self, m, n)` returns a global only under an exact
    `(m, n)` membership in an inert literal allowlist (positive `if` holding just the return, or a dominating
    negated test that raises), and whose last statement raises; or returns `MAP[(m, n)]` in a `try` whose `except
    KeyError` raises."""
    arquivo = _do_arquivo(contexto)
    cabecalhos = [j for j, l in enumerate(arquivo.codigo)
                  if re.match(r"^class\s+" + re.escape(classe) + r"\(\s*(?:pickle\.|_pickle\.|cPickle\.)?Unpickler\s*\)\s*:", l)]
    if len(cabecalhos) != 1:
        return False
    fim_classe = _fim_python(arquivo.codigo, cabecalhos[0], 0)
    defs = [j for j in range(cabecalhos[0] + 1, fim_classe + 1)
            if re.match(r"^\s+def\s+find_class\(\s*self\s*,\s*(?P<m>\w+)\s*,\s*(?P<n>\w+)\s*\)\s*:", arquivo.codigo[j])]
    if len(defs) != 1:
        return False
    d = re.match(r"^(\s+)def\s+find_class\(\s*self\s*,\s*(?P<m>\w+)\s*,\s*(?P<n>\w+)\s*\)\s*:", arquivo.codigo[defs[0]])
    m, n, fim = d.group("m"), d.group("n"), _fim_python(arquivo.codigo, defs[0], len(d.group(1)))
    corpo = [l for l in arquivo.codigo[defs[0] + 1:fim + 1] if l.strip()]
    if not corpo or any(_reatribui(l, m) or _reatribui(l, n) for l in corpo):
        return False
    chave = r"(?:\(\s*" + m + r"\s*,\s*" + n + r"\s*\)|f[\"']\{" + m + r"\}\.\{" + n + r"\}[\"']|" + m + r"\s*\+\s*[\"']\.[\"']\s*\+\s*" + n + r")"
    super_ = r"return\s+(?:super\(\)|super\(\s*\w+\s*,\s*self\s*\)|(?:pickle\.|_pickle\.)?Unpickler)\.find_class\(\s*(?:self\s*,\s*)?" + m + r"\s*,\s*" + n + r"\s*\)"
    base = _recuo(corpo[0])
    topo = [l.strip() for l in corpo if _recuo(l) == base]
    texto = "\n".join(l.strip() for l in corpo)
    pos = re.fullmatch(r"if\s+" + chave + r"\s+in\s+(?P<a>[A-Za-z_]\w*)\s*:\n" + super_ + r"\n(?P<r>raise\b.*)", texto)
    neg = re.fullmatch(r"if\s+" + chave + r"\s+not\s+in\s+(?P<a>[A-Za-z_]\w*)\s*:\nraise\b[^\n]*\n" + super_, texto)
    mapa = re.fullmatch(r"try\s*:\nreturn\s+(?P<a>[A-Za-z_]\w*)\[\s*" + chave + r"\s*\]\nexcept\s+KeyError(?:\s+as\s+\w+)?\s*:\nraise\b[^\n]*", texto)
    achado = pos or neg or mapa
    return bool(achado) and len(topo) >= 2 and _allowlist_pickle(contexto, achado.group("a"))


def _unpickler_seguro(sinks, contexto: _Contexto, i: int) -> bool:
    """D2 credit: every sink match on line i is an instantiation of a same-file restricted Unpickler subclass."""
    if contexto.linguagem != "python" or contexto.indice is None:
        return False
    logica = contexto.logicas[i][0]
    declaradas = set(re.findall(r"(?m)^class\s+(\w+)\(\s*(?:pickle\.|_pickle\.|cPickle\.)?Unpickler\s*\)", contexto.texto))
    instancia = re.compile(r"(?<![\w.])(?<!class )(?P<c>\w*Unpickler" + "".join("|" + re.escape(c) for c in sorted(declaradas))
                           + r")\(")
    classes = [x.group("c") for x in instancia.finditer(logica)]
    if not classes or not all(_unpickler_restrito(contexto, c) for c in classes):
        return False
    return not any(p.search(instancia.sub(" (", logica)) for p in sinks)


def _torch_seguro(sinks, contexto: _Contexto, i: int) -> bool:
    """D3: every `torch.load(` call of the statement passes the literal `weights_only=True` as a top-level argument,
    no other sink matches, and no analysed file widens the weights-only allowlist (`add_safe_globals`,
    `safe_globals(`, `weights_only_unpickler`)."""
    if contexto.linguagem != "python" or contexto.indice is None:
        return False
    if any(contexto.indice.com_palavra(w) for w in ("add_safe_globals", "safe_globals", "weights_only_unpickler")):
        return False
    logica = contexto.logicas[i][0]
    chamadas = list(re.finditer(r"\btorch\.load\(", logica))
    if not chamadas:
        return False
    for c in chamadas:
        args = [a.strip() for a in _argumentos(logica[c.end() - 1:])]
        if not any(re.fullmatch(r"weights_only\s*=\s*True", a) for a in args):
            return False
    return not any(p.search(re.sub(r"\btorch\.load\(", "torch_ok(", logica)) for p in sinks)


_D9_ESQUEMA = re.compile(r"(?:yaml|jsyaml|jsYaml|YAML)\.(?:CORE|JSON|FAILSAFE)_SCHEMA")


def _const_ts(contexto: _Contexto, nome: str, i: int) -> str | None:
    """Right-hand side of the single `const nome = ...` binding of the file (TS), never otherwise rebound."""
    ligacoes = [j for j, l in enumerate(contexto.codigo) if _reatribui(l, nome)]
    if len(ligacoes) != 1:
        return None
    m = re.match(r"^\s*(?:export\s+)?const\s+" + re.escape(nome) + r"\s*(?::[^=\n]{1,60})?=\s*(?P<r>.+?)\s*;?\s*$",
                 _instrucao(contexto.codigo, ligacoes[0]))
    return m.group("r") if m else None


def _yaml_schema_seguro(sinks, contexto: _Contexto, i: int) -> bool:
    """D9: every js-yaml `load`/`loadAll` call of the statement takes options whose `schema` resolves (inline, or
    through `const` bindings, no `.extend`) to exactly CORE_SCHEMA, JSON_SCHEMA or FAILSAFE_SCHEMA."""
    if contexto.linguagem != "typescript":
        return False
    logica = contexto.logicas[i][0]
    chamadas = list(re.finditer(r"\b(?:yaml|jsyaml|jsYaml|YAML)\.(?:load|loadAll|unsafeLoad)\(", logica))
    if not chamadas or "unsafeLoad" in logica:
        return False
    for c in chamadas:
        args = [a.strip() for a in _argumentos(logica[c.end() - 1:])]
        opcoes = [a for a in args[1:] if a.startswith("{") or re.fullmatch(r"[A-Za-z_$][\w$]*", a)]
        if not opcoes:
            return False
        o = opcoes[-1]
        if not o.startswith("{"):
            o = _const_ts(contexto, o, i) or ""
        s = re.search(r"\bschema\s*:\s*(?P<v>[\w$.]+)\s*[,}]", o)
        if not s or len(re.findall(r"\bschema\s*:", o)) != 1 or re.search(r"\.\.\.", o):
            return False
        v = s.group("v")
        for _ in range(2):
            if _D9_ESQUEMA.fullmatch(v):
                break
            v = _const_ts(contexto, v, i) or "" if re.fullmatch(r"[A-Za-z_$][\w$]*", v) else ""
        if not _D9_ESQUEMA.fullmatch(v.strip()):
            return False
    resto = re.sub(r"\b(?:yaml|jsyaml|jsYaml|YAML)\.(?:load|loadAll)\(", "yaml_ok(", logica)
    return not any(p.search(resto) for p in sinks)


def _bincode_limitado(sinks, contexto: _Contexto, i: int) -> bool:
    """D10: every bincode decode of the statement is bounded by its own options: the receiver chain (inline, or the
    single `let` binding of the receiver variable) or, in bincode 2, the config argument (inline or bound once)
    contains `.with_limit(` / `.with_limit::<N>()`. Free bincode 1 functions (`bincode::deserialize`) never are."""
    if contexto.linguagem != "rust":
        return False
    logica = contexto.logicas[i][0]
    ini, _, proprio = _escopo(contexto, i)
    limite = re.compile(r"\.with_limit(?:::<[^<>()]*>)?\(")

    def limitado(expr: str) -> bool:
        e = expr.strip().lstrip("&").strip()
        if limite.search(e) and re.search(r"\bbincode::", e):
            return True
        if re.fullmatch(r"[a-z_]\w*", e) and proprio:
            lig = _ligacao_unica(contexto, e, ini, i)
            return lig is not None and bool(limite.search(lig[1])) and "bincode::" in lig[1] and "mut" not in \
                contexto.codigo[lig[0]].split("=")[0]
        return False
    achou = False
    for m in re.finditer(r"(?P<r>(?:bincode::)?[\w:]*(?:\([^()]*\))?(?:\.\w+(?:::<[^<>]*>)?\([^()]*\))*)\s*\.\s*"
                         r"(?P<f>deserialize\w*)\s*(?:::<[^<>]*>)?\(", logica):
        achou = True
        if not limitado(m.group("r")):
            return False
    for m in re.finditer(r"\bbincode::(?:serde::)?(?P<f>decode_from_slice|decode_from_std_read|decode_from_reader|"
                         r"borrow_decode_from_slice)\(", logica):
        achou = True
        args = [a.strip() for a in _argumentos(logica[m.end() - 1:])]
        if len(args) < 2 or not limitado(args[-1]):
            return False
    if not achou:
        return False
    resto = re.sub(r"\bbincode::(?:serde::)?(?:decode_from_slice|decode_from_std_read|decode_from_reader|"
                   r"borrow_decode_from_slice)\(|\.\s*deserialize\w*\s*(?:::<[^<>]*>)?\(", "ok(", logica)
    resto = re.sub(r"\bbincode::", "bc_", resto)
    return not any(p.search(resto) for p in sinks)


_C2_FABRICA = re.compile(r"\b(?P<v>[a-z_]\w*)\s*=\s*(?P<t>DocumentBuilderFactory|SAXParserFactory|XMLInputFactory|"
                         r"TransformerFactory|SchemaFactory|XMLReaderFactory)\.(?:newInstance|newDefaultInstance|"
                         r"newFactory|createXMLReader)\(")
_C2_DOCTYPE = r"setFeature\(\s*\"http://apache\.org/xml/features/disallow-doctype-decl\"\s*,\s*true\s*\)"
_C2_ACESSO = r"set(?:Attribute|Property)\(\s*(?:XMLConstants\.|javax\.xml\.XMLConstants\.)?ACCESS_EXTERNAL_{}\s*,\s*\"\"\s*\)"
_C2_FALSO = r"setFeature\(\s*\"[^\"\n]*{}\"\s*,\s*false\s*\)"


def _endurecimento_suficiente(tipo: str, ajustes: str) -> bool:
    """C2/E2: only sufficient JAXP/StAX hardening sets count (single weak settings are not enough)."""
    def tem(p: str) -> bool:
        return re.search(p, ajustes) is not None
    dtd = tem(_C2_ACESSO.format("DTD"))
    tripla = all(tem(_C2_FALSO.format(f)) for f in ("external-general-entities", "external-parameter-entities",
                                                      "load-external-dtd"))
    if tipo in ("DocumentBuilderFactory", "SAXParserFactory", "XMLReaderFactory"):
        return tem(_C2_DOCTYPE) or tripla or (dtd and tipo != "XMLReaderFactory")
    if tipo == "XMLInputFactory":
        return tem(r"setProperty\(\s*XMLInputFactory\.(?:SUPPORT_DTD|IS_SUPPORTING_EXTERNAL_ENTITIES)\s*,\s*"
                   r"(?:false|Boolean\.FALSE)\s*\)")
    if tipo == "TransformerFactory":
        return dtd and tem(_C2_ACESSO.format("STYLESHEET"))
    return dtd and tem(_C2_ACESSO.format("SCHEMA"))  # SchemaFactory


def _xxe_endurecido(contexto: _Contexto, i: int) -> bool:
    """C2 (E1+E2): every factory created on line i (`V = <Factory>.newInstance()`, at any block depth) receives a
    sufficient hardening set in the straight-line statements that follow in the same block, before any builder/parser
    is derived from V; vetoed by a re-enabling setting or a custom resolver anywhere in the file."""
    if contexto.linguagem != "java":
        return False
    logica = contexto.logicas[i][0]
    criacoes = list(_C2_FABRICA.finditer(logica))
    if not criacoes or len(criacoes) != len(re.findall(r"Factory\.(?:newInstance|newDefaultInstance|newFactory|"
                                                       r"createXMLReader)\(|new\s+SAX(?:Builder|Reader)\(|"
                                                       r"\.createUnmarshaller\(", logica)):
        return False
    texto = "\n".join(contexto.linhas)
    if re.search(r"disallow-doctype-decl\"\s*,\s*false|SUPPORT_DTD\s*,\s*(?:true|Boolean\.TRUE)|"
                 r"set(?:EntityResolver|XMLResolver)\(", texto):
        return False
    base = _recuo(contexto.linhas[i])
    for c in criacoes:
        v, ajustes = re.escape(c.group("v")), []
        for j in range(i + 1, min(len(contexto.linhas), i + 60)):
            linha = contexto.linhas[j]
            if not linha.strip() or linha.strip().startswith("//"):
                continue
            if _recuo(linha) < base:
                break
            if _recuo(linha) > base:
                continue
            m = re.match(r"^\s*" + v + r"\s*\.\s*(?P<f>set\w+)\(", linha)
            if not m:
                break
            ajustes.append(re.sub(r"\s+", " ", _instrucao(contexto.linhas, j)))
        if not _endurecimento_suficiente(c.group("t"), "\n".join(ajustes)):
            return False
    return True


_C3_RUINS = re.compile(r"\b(?:load_dtd|dtd_validation|huge_tree_dtd)\s*=\s*True\b|\bno_network\s*=\s*False\b|\*\*|"
                       r"\bresolve_entities\s*=\s*(?!False\b)")


def _construtor_lxml_seguro(texto: str) -> bool:
    m = re.fullmatch(r"(?:lxml\.)?etree\.XMLParser\((?P<a>.*)\)", re.sub(r"\s+", " ", texto.strip()))
    return bool(m) and re.search(r"\bresolve_entities\s*=\s*False\b", m.group("a")) is not None \
        and not _C3_RUINS.search(m.group("a")) and "(" not in m.group("a").replace("etree.", "")


def _parser_lxml(contexto: _Contexto, expr: str) -> bool:
    """C3: E is a zero-argument call to a parameterless function of the analysed files whose body is a single
    `return etree.XMLParser(resolve_entities=False, ...)`, or a module-level name bound once to such a constructor."""
    e = expr.strip()
    if _construtor_lxml_seguro(e):
        return True
    chamada = re.fullmatch(r"(?P<f>[A-Za-z_]\w*)\(\s*\)", e)
    nome = chamada.group("f") if chamada else e if re.fullmatch(r"[A-Z_][A-Z0-9_]*", e) else None
    if nome is None or contexto.indice is None:
        return False
    achados = []
    for c in sorted(contexto.indice.com_palavra(nome)):
        if contexto.indice.arquivos[c][0] != "python":
            continue
        codigo = contexto.indice.codigo(c)
        contexto.indice.gastar(len(codigo) // 8 + 1)
        if any(".resolvers.add(" in l for l in codigo):
            return False
        for j, l in enumerate(codigo):
            if chamada and re.match(r"^def\s+" + re.escape(nome) + r"\(\s*\)\s*(?:->[^:]+)?:", l):
                corpo = []
                for k in range(j + 1, len(codigo)):
                    if codigo[k].strip() and _recuo(codigo[k]) == 0:
                        break
                    corpo.append(codigo[k])
                instr = [x.strip() for x in corpo if x.strip() and not x.strip().startswith("#")]
                texto = " ".join(instr)
                r = re.fullmatch(r"(?:(?:\"\"\"|''')?\s*)?return\s+(?P<c>.+)", texto)
                achados.append(bool(r) and _construtor_lxml_seguro(r.group("c")))
            elif not chamada and _reatribui(l, nome):
                r = re.match(r"^" + re.escape(nome) + r"\s*(?::[^=]+)?=\s*(?P<c>.+)$", _instrucao(codigo, j))
                achados.append(bool(r) and _recuo(l) == 0 and _construtor_lxml_seguro(r.group("c")))
    return len(achados) == 1 and achados[0]


def _lxml_seguro(sinks, contexto: _Contexto, i: int) -> bool:
    """C3: every lxml parse call of the statement passes a parser proven safe by `_parser_lxml`."""
    if contexto.linguagem != "python":
        return False
    logica = contexto.logicas[i][0]
    chamadas = list(re.finditer(r"\b(?:lxml\.)?etree\.(?:fromstring|XML|parse)\(", logica))
    if not chamadas:
        return False
    for c in chamadas:
        args = [a.strip() for a in _argumentos(logica[c.end() - 1:])]
        kw = [a.split("=", 1)[1] for a in args if re.match(r"parser\s*=", a)]
        p = kw[0] if kw else args[1] if len(args) > 1 and "=" not in args[1] else None
        if p is None or not _parser_lxml(contexto, p):
            return False
    resto = re.sub(r"\b(?:lxml\.)?etree\.(?:fromstring|XML|parse)\(", "lx_ok(", logica)
    return not any(s.search(resto) for s in sinks)


# --- C8 segredos (L1, S1, S2, S2c, S3, S4 inbound, S5, S7, S8, X2) -------------------------------------------------
# Structural sinks (`_seg_sinais`) are hard: no credit clears them. Credits (`_seg_credito`) erase only a span proven to
# be consumed or redacted (auth header, consumer API option, non-request `r`, redacted nested field, verification
# kwarg) and re-match every sink pattern of the language on what is left; X2 also reads the in-literal password
# pattern on literal contents only. Every whole-file scan is charged `len // 8 + 1`; the cross-file type index is built
# once per selection and cached on the index.

_SEG_FORTE = re.compile(
    r"[a-z]*?(?:password|passwd|passphrase|secret|segredo|credential|credencial)s?|credenciais|[a-z]*token|pwd|"
    r"senha[a-z]*|creds|(?:api|secret|private|priv|signing|hmac|jwt|pgp|gpg|webhook|encryption|master|access|client|"
    r"auth|session)keys?|chave(?:api|secreta|privada|jwt|acesso|mestra)")
_SEG_CHAVE = frozenset(("key", "keys", "chave", "chaves"))
_SEG_QUALIFICA = frozenset((
    "api", "secret", "secreta", "secreto", "private", "privada", "priv", "signing", "sign", "signature", "assinatura",
    "hmac", "jwt", "pgp", "gpg", "webhook", "encryption", "encrypt", "enc", "cripto", "criptografia", "master",
    "mestra", "access", "acesso", "client", "auth", "session", "sessao", "cookie", "ssh", "rsa", "aes"))
_SEG_EXCLUI = frozenset((
    "path", "paths", "file", "files", "filename", "dir", "url", "uri", "endpoint", "id", "ids", "name", "names",
    "prefix", "suffix", "header", "headers", "type", "types", "kind", "ttl", "expiry", "expires", "expiration", "expira",
    "lifetime", "len", "length", "size", "count", "limit", "max", "min", "public", "pub", "publica", "publico",
    "primary", "primaria", "foreign", "estrangeira", "sort", "partition", "cache", "idempotency", "page", "next",
    "continuation", "sync", "field", "policy", "hash", "hashed", "hint", "rule", "rules", "regex", "pattern", "label",
    "placeholder", "version", "algorithm", "alg", "issuer", "audience", "arn", "ref", "location", "caminho", "arquivo",
    "nome", "tamanho", "tipo", "is", "has", "should", "can", "use", "needs", "requires", "required", "valid", "invalid",
    "expired", "enabled", "missing", "timeout", "duration", "format", "encoding", "mask", "masked", "redacted",
    "strength", "expire", "minutes", "seconds", "hours", "days", "interval", "rotation", "complexity", "rounds",
    "algo"))
_SEG_PARTES = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")


@lru_cache(maxsize=8192)
def _seg_secreto(nome: str) -> bool:
    """L1: a name (identifier, field, env var or key) that denotes a secret, judged on its camelCase/snake_case words:
    a strong word (password, secret, token, senha, credential...), or key/chave with a secret qualifier (api, signing,
    hmac, jwt, pgp, webhook...), and no word that makes it metadata (path, id, name, url, ttl, public, primary...)."""
    partes = [p.lower() for p in _SEG_PARTES.findall(nome or "")]
    if not partes or any(p in _SEG_EXCLUI for p in partes):
        return False
    if any(_SEG_FORTE.fullmatch(p) for p in partes):
        return True
    return any(p in _SEG_CHAVE for p in partes) and any(p in _SEG_QUALIFICA for p in partes)


def _seg_cache(indice) -> dict:
    return indice.__dict__.setdefault("_seg8", {}) if indice is not None else {}


def _seg_codigo(indice, caminho: str, linguagem: str, linhas: list[str]) -> list[str]:
    return indice.codigo(caminho) if indice is not None else _sem_blocos(linguagem, linhas)


def _seg_chamador(texto: str, pos: int) -> str:
    """Callee text (`a.b.c` / `m!`) of the innermost call whose parenthesis encloses position `pos`."""
    nivel = 0
    for k in range(pos - 1, -1, -1):
        c = texto[k]
        if c in ")]}":
            nivel += 1
        elif c in "([{":
            if nivel == 0:
                if c != "(":
                    return ""
                m = re.search(r"([\w$.:]+!?)\s*$", texto[:k])
                return m.group(1) if m else ""
            nivel -= 1
    return ""


def _seg_span(texto: str, abre: int) -> str:
    """Text of the call/tuple whose opening parenthesis is at `abre` (to its balanced close, or the end)."""
    return texto[abre:abre + _fim_chamada(texto[abre:])]


_SEG_LITERAIS = re.compile(r"\"(?:[^\"\\\n]|\\.)*\"|'(?:[^'\\\n]|\\.)*'|\x60[^\x60]*\x60")
_SEG_PWD_LITERAL = re.compile(r"(?i)\b(?:password|pwd)\s*=\s*(?![$%{<])[^\s;\"'\x60]{3,}")


def _seg_casa(p: re.Pattern, texto: str) -> bool:
    """X2b: the in-literal password pattern is read on literal contents only (it could start at a closing quote)."""
    if p.pattern.startswith("(?i)[\\\"'\\x60][^\\\"'\\x60\\n]{0,200}\\b(?:password|pwd)"):
        return any(_SEG_PWD_LITERAL.search(m.group(0)[1:-1]) for m in _SEG_LITERAIS.finditer(texto))
    return p.search(texto) is not None


def _seg_apagar(texto: str, ini: int, fim: int) -> str:
    return texto[:ini] + " " * (fim - ini) + texto[fim:]


# S1: env/config read with a non-empty literal fallback, for a secret-named key or receiving name (P4)
_SEG_S1_GATILHO = re.compile(r"getenv|environ|Getenv|LookupEnv|getProperty|process\.env|env::var|getOrDefault")
_SEG_S1 = {
    "python": (
        re.compile(r"\b(?:os\.environ\.(?:get|setdefault)|os\.getenv|environ\.get|getenv)\(\s*[rbuRBU]?(?P<q>[\"'])"
                   r"(?P<n>[^\"'\n]{1,120})(?P=q)\s*,\s*(?:default\s*=\s*)?[rbuRBU]?(?P<q2>[\"'])(?P<lit>[^\"'\n]*)(?P=q2)"),
        re.compile(r"\b(?:os\.environ\.get|os\.getenv|environ\.get|getenv)\(\s*[rbuRBU]?(?P<q>[\"'])(?P<n>[^\"'\n]{1,120})"
                   r"(?P=q)\s*\)\s*or\s+[rbuRBU]?(?P<q2>[\"'])(?P<lit>[^\"'\n]*)(?P=q2)"),
    ),
    "java": (
        re.compile(r"\b(?:getProperty|getOrDefault)\(\s*\"(?P<n>[^\"\n]{1,120})\"\s*,\s*\"(?P<lit>[^\"\n]*)\""),
        re.compile(r"\bOptional\.ofNullable\(\s*System\.(?:getenv|getProperty)\(\s*\"(?P<n>[^\"\n]{1,120})\"\s*\)\s*\)"
                   r"\s*\.orElse\(\s*\"(?P<lit>[^\"\n]*)\""),
        re.compile(r"\brequireNonNullElse\(\s*System\.(?:getenv|getProperty)\(\s*\"(?P<n>[^\"\n]{1,120})\"\s*\)\s*,\s*"
                   r"\"(?P<lit>[^\"\n]*)\""),
    ),
    "go": (re.compile(r"\bcmp\.Or\(\s*os\.Getenv\(\s*\"(?P<n>[^\"\n]{1,120})\"\s*\)\s*,\s*\"(?P<lit>[^\"\n]*)\""),),
    "typescript": (
        re.compile(r"\bprocess\.env(?:\.(?P<n>[\w$]+)|\[\s*(?P<q>[\"'\x60])(?P<n2>[\w$]+)(?P=q)\s*\])\s*(?:\?\?|\|\|)\s*"
                   r"(?P<q2>[\"'\x60])(?P<lit>(?:(?!(?P=q2))[^\n\\])*)(?P=q2)"),
    ),
    "rust": (
        re.compile(r"\benv::var(?:_os)?\(\s*\"(?P<n>[^\"\n]{1,120})\"\s*\)(?:\s*\.\s*ok\(\))?\s*\.\s*unwrap_or(?:_else)?\("
                   r"\s*(?:\|[^|\n]{0,20}\|\s*)?(?:String::from\(\s*|format!\(\s*)?\"(?P<lit>(?:[^\"\\\n]|\\.)*)\""),
    ),
}
_SEG_GO_ENV = re.compile(r"^\s*(?P<v>\w+)\s*(?:,\s*(?P<ok>\w+)\s*)?:?=\s*os\.(?:Getenv|LookupEnv)\(\s*\"(?P<n>[^\"\n]{1,120})\"\s*\)")
_SEG_TS_ENV_OBJ = re.compile(r"\{(?P<corpo>[^{}\n]{1,400})\}\s*=\s*process\.env\b")
_SEG_ALVO = re.compile(r"(?P<a>[\w$]+)[\"'\]\s]*(?::[^=:\n]{0,60})?\s*(?::=|=|:)\s*(?:await\s+)?$")


def _seg_go_fallback(codigo: list[str], i: int, v: str, ok: str | None) -> bool:
    """Go: `v := os.Getenv(N)` then, within the next lines of the function, `if v == "" {` / `if !ok {` assigning
    `v = "<non-empty literal>"`."""
    vazio = re.compile(r"\bif\b.*(?:(?<![\w.])" + re.escape(v) + r"\s*==\s*\"\"|len\(\s*" + re.escape(v) + r"\s*\)\s*==\s*0"
                       + (r"|!\s*" + re.escape(ok) + r"\b" if ok else "") + ")")
    atribui = re.compile(r"(?<![\w.])" + re.escape(v) + r"\s*=\s*\"(?!(?i:\d+(?:\.\d+)?[smhd]?|true|false)\")[^\"\n]*[^\"\s]"
                         r"[^\"\n]*\"")
    condicao = False
    for k in range(i + 1, min(len(codigo), i + 9)):
        if re.match(r"\s*func\b", codigo[k]):
            break
        condicao = condicao or bool(vazio.search(codigo[k]))
        if condicao and atribui.search(codigo[k]):
            return True
    return False


_SEG_NAO_SEGREDO = re.compile(r"(?i)\d+(?:\.\d+)?[smhd]?|true|false|none|null|yes|no|on|off")  # F4


def _seg_s1(linguagem: str, codigo: list[str]) -> set[int]:
    saida = set()
    padroes = _SEG_S1.get(linguagem, ())
    for i, linha in enumerate(codigo):
        if not _SEG_S1_GATILHO.search(linha):
            continue
        t = _logica(codigo, i)[0]
        for p in padroes:
            for m in p.finditer(t):
                nome, lit = m.group("n") or m.groupdict().get("n2") or "", m.group("lit")
                if not lit.strip() or "${" in lit or _SEG_NAO_SEGREDO.fullmatch(lit.strip()):
                    continue
                alvo = _SEG_ALVO.search(t[:m.start()])
                if _seg_secreto(nome) or (alvo is not None and _seg_secreto(alvo.group("a"))):
                    saida.add(i)
        if linguagem == "go":
            m = _SEG_GO_ENV.match(linha)
            if m and (_seg_secreto(m.group("n")) or _seg_secreto(m.group("v"))) \
                    and _seg_go_fallback(codigo, i, m.group("v"), m.group("ok")):
                saida.add(i)
        elif linguagem == "typescript":
            m = _SEG_TS_ENV_OBJ.search(t)
            if m and any(x.group("lit").strip() and _seg_secreto(x.group("n")) for x in re.finditer(
                    r"(?P<n>[\w$]+)\s*=\s*(?P<q>[\"'\x60])(?P<lit>[^\"'\x60\n]*)(?P=q)", m.group("corpo"))):
                saida.add(i)
    return saida


# S4 (inbound part): a credential read from the URL query (CWE-598)
_SEG_QUERY_NOMES = frozenset(("access_token", "api_key", "apikey", "secret", "password", "passwd", "senha", "jwt",
                              "auth_token", "id_token", "refresh_token", "client_secret", "accesstoken", "authtoken"))
# F1: bare key/session/auth/token in a query are usually lookup keys or one-time confirmation/reset/CSRF tokens
_SEG_QUERY_FORA = frozenset(("page_token", "pagetoken", "next_token", "nexttoken", "continuation_token", "sync_token",
                             "sig", "signature", "expires", "code", "state", "key", "session", "auth", "token"))
_SEG_S4 = {
    "typescript": (re.compile(r"(?<![\w$.])(?:req|request)\.query(?:\.(?P<n>[\w$]+)|\[\s*[\"'\x60](?P<n2>[\w$]+)[\"'\x60]\s*\])"),
                   re.compile(r"@Query\(\s*[\"'](?P<n>[\w$]+)[\"']")),
    "python": (re.compile(r"(?<![\w.])request\.(?:args|GET|query_params)(?:\.get\(\s*[\"'](?P<n>\w+)[\"']|"
                          r"\[\s*[\"'](?P<n2>\w+)[\"']\s*\])"),),
    "go": (re.compile(r"\.URL\.Query\(\)\.Get\(\s*\"(?P<n>\w+)\""),
           re.compile(r"(?<![\w.])c\.(?:Query|DefaultQuery|QueryParam)\(\s*\"(?P<n>\w+)\"")),
    "java": (re.compile(r"@RequestParam\(\s*(?:(?:name|value)\s*=\s*)?\"(?P<n>\w+)\""),
             re.compile(r"@RequestParam\s+(?:final\s+)?[\w<>]+\s+(?P<n>\w+)")),
}
_SEG_TS_QUERY_OBJ = re.compile(r"\{(?P<corpo>[^{}\n]{1,300})\}\s*=\s*(?:req|request)\.query\b")


def _seg_nome_query(nome: str) -> bool:
    baixo = nome.lower()
    return baixo not in _SEG_QUERY_FORA and (baixo in _SEG_QUERY_NOMES or _seg_secreto(nome))


def _seg_java_get(codigo: list[str], i: int) -> bool:
    """The handler owning line i is mapped for GET (its nearest mapping annotation above)."""
    for k in range(i, max(-1, i - 16), -1):
        if re.search(r"@(?:Post|Put|Patch|Delete)Mapping\b", codigo[k]):
            return False
        if re.search(r"@GetMapping\b", codigo[k]):
            return True
        if re.search(r"@RequestMapping\b", codigo[k]):
            return "RequestMethod." not in codigo[k] or "RequestMethod.GET" in codigo[k]
    return False


def _seg_s4(linguagem: str, codigo: list[str], tipos) -> set[int]:
    saida = set()
    for i, linha in enumerate(codigo):
        for p in _SEG_S4.get(linguagem, ()):
            for m in p.finditer(linha):
                nome = m.group("n") or m.groupdict().get("n2") or ""
                if _seg_nome_query(nome) and (linguagem != "java" or _seg_java_get(codigo, i)):
                    saida.add(i)
        if linguagem == "typescript":
            m = _SEG_TS_QUERY_OBJ.search(linha)
            if m and any(_seg_nome_query(x) for x in re.findall(r"(?<![\w$:])([\w$]+)\s*(?=[,}=:]|$)", m.group("corpo"))):
                saida.add(i)
        elif linguagem == "rust":
            for m in re.finditer(r"\bQuery<\s*(?P<t>\w+)\s*>", linha):
                if any(_seg_nome_query(c[0]) for info in tipos.get(m.group("t"), ()) for c in info.campos):
                    saida.add(i)
    return saida


# S5: exception/error text flowing into an HTTP response body (CWE-209); logging is never a sink
_SEG_S5_RESPOSTA = {
    "java": re.compile(r"ProblemDetail\.forStatus(?:AndDetail)?\(|\.setDetail\(|(?<!System)\.setProperty\(|"
                       r"\bResponseEntity\b[^;]*?\.body\(|\.sendError\(|getWriter\(\)\s*\.\s*(?:write|print\w*|append)\("),
    "go": re.compile(r"\bhttp\.Error\(|(?<![\w.])w\.Write\(|\bfmt\.Fprint\w*\(\s*w\s*,|(?<![\w.])c\.(?:JSON|String|"
                     r"AbortWithStatusJSON|IndentedJSON|PureJSON|SecureJSON|JSONP|XML|YAML|SendString|Send)\(|"
                     r"(?<![\w.])(?:c|ctx)\.Status\([^()]*\)\.(?:JSON|SendString|Send)\(|\bjson\.NewEncoder\(\s*w\s*\)\.Encode\("),
    "typescript": re.compile(r"(?<![\w$.])(?:res|resp|response|reply|ctx|c)\s*(?:\.\s*(?:status|code)\([^()]*\)\s*)?\."
                             r"\s*(?:json|send|end|write)\(|\b(?:NextResponse|Response)\.json\(|\bnew\s+Response\(|"
                             r"(?<![\w$.])ctx\.body\s*="),
    "rust": re.compile(r"\bjson!\(|(?<![\w:])Json\(|\bHttpResponse::\w+\(\)|\bResponse::builder\(\)|\(\s*StatusCode::\w+\s*,"),
}
_SEG_S5_TEXTO = {
    "java": re.compile(r"(?<![\w.])(?P<e>\w+)\.(?:getMessage|getLocalizedMessage|toString|getCause|getStackTrace)\(\)|"
                       r"\bString\.valueOf\(\s*(?P<e2>\w+)\s*\)|\+\s*(?P<e3>\w+)\s*(?=[+),;]|$)"),
    "go": re.compile(r"(?<![\w.])(?P<e>\w+)\.Error\(\)"),
    "typescript": re.compile(r"(?<![\w$.])(?P<e>[\w$]+)\s*\??\.\s*(?:message|stack)\b|\bString\(\s*(?P<e2>[\w$]+)\s*\)|"
                             r"\$\{\s*(?P<e3>[\w$]+)\s*\}|(?<![\w$.])(?P<e4>[\w$]+)\.toString\(\)"),
    "rust": re.compile(r"\bformat!\(\s*\"[^\"\n]*\{(?P<e>\w+)(?::#?\?)?\}|\bformat!\(\s*\"[^\"\n]*\{(?::#?\?)?\}[^\"\n]*\"\s*,"
                       r"\s*&?(?P<e2>\w+)\s*\)|(?<![\w.])(?P<e3>\w+)\.to_string\(\)"),
}
_SEG_S5_VARS = {
    "java": (re.compile(r"\bcatch\s*\(\s*(?:final\s+)?[\w.|\s]+?\s+(\w+)\s*\)"),
             re.compile(r"\b[\w.]*(?:Exception|Error|Throwable)\s+(\w+)\s*[,)]")),
    "go": (re.compile(r"\b(\w+)\s+error\b"),  # a declared `error`; `x, err := call()` / `err := call()` below
           re.compile(r"(?:^|[\s;])(?:\w+\s*,\s*)*(\w+)\s*:?=\s*[\w.]+\(", re.M)),
    "typescript": (re.compile(r"\bcatch\s*\(\s*([\w$]+)"), re.compile(r"\.catch\(\s*(?:async\s*)?\(?\s*([\w$]+)"),
                   re.compile(r"setErrorHandler\(\s*(?:async\s*)?(?:function\s*)?\(\s*([\w$]+)"),
                   re.compile(r"\(\s*([\w$]+)\s*(?::\s*[\w$.]+)?\s*,\s*req\w*\s*(?::\s*[\w$.]+)?\s*,\s*res\w*\s*(?::\s*[\w$.]+)?"
                              r"\s*,\s*next\b")),
    "rust": (re.compile(r"\bErr\(\s*(\w+)\s*\)"), re.compile(r"\b(?:map_err|or_else|unwrap_or_else)\(\s*\|\s*(\w+)\s*\|"),
             re.compile(r"[(,]\s*(\w+)\s*:\s*&?(?:[\w:]+::)?\w*Error\b")),
}


def _seg_vars_erro(linguagem: str, texto: str) -> frozenset[str]:
    """F3: names BOUND to an exception/error: `catch (x)`, `.catch(x =>`, an error-handler parameter, a parameter
    typed Exception/Error, `Err(x)`, `map_err(|x|`, a match arm of an enum variant carrying an `..Error` payload,
    Go `error` results (a later target of a multi-target `:=` from a call, or an err-named single target)."""
    nomes = set()
    for p in _SEG_S5_VARS.get(linguagem, ()):
        if linguagem == "go" and p.pattern.startswith("(?:^"):
            for m in p.finditer(texto):
                alvo = m.group(0)
                if "," in alvo.split("=")[0] or re.match(r"(?i)err|erro|falha", m.group(1)):
                    nomes.add(m.group(1))
            continue
        nomes |= {m for m in p.findall(texto) if m != "_"}
    if linguagem == "rust":
        variantes = set(re.findall(r"\b([A-Z]\w*)\s*\(\s*[\w:]*(?:Error|Erro)\w*\s*\)\s*,", texto))
        for v in variantes:
            nomes |= set(re.findall(r"::" + v + r"\(\s*(\w+)\s*\)\s*=>", texto))
    if linguagem == "typescript" and re.search(r"\{[^{}\n]*\berror\b[^{}\n]*\}\s*=\s*(?:await\s+)?[\w$.]+\.(?:validate|"
                                               r"safeParse|validateAsync|safeParseAsync|parseAsync)\(", texto):
        nomes.discard("error")  # a schema-validation result, not an exception
    return frozenset(nomes)


def _seg_handler_java(codigo: list[str], i: int) -> bool:
    for k in range(i, max(-1, i - 60), -1):
        if re.match(r"\s*(?:public|protected|private)\b[^;=]*\(", codigo[k]):
            return any("@ExceptionHandler" in codigo[a] for a in range(max(0, k - 6), k))
    return False


_SEG_PILHA = {
    "java": re.compile(r"\.getStackTrace\(\)|\bExceptionUtils\.getStackTrace\("),
    "go": re.compile(r"\bdebug\.Stack\(\)|\bruntime\.Stack\("),
    "typescript": re.compile(r"(?<![\w$])[\w$]+\s*\??\.\s*stack\b"),
    "rust": re.compile(r"\bBacktrace::(?:capture|force_capture)\(|\.backtrace\(\)"),
}


def _seg_texto_erro(linguagem: str, trecho: str, erros: frozenset[str], plano: bool = False) -> bool:
    """Error text in a response: a stack trace always; otherwise the message of a bound error. Go (precision
    decision): `%+v` of a bound error (pkg/errors stack) always; a plain `err.Error()` / `%v` / `%s` only when
    `plano` (the response is a 5xx)."""
    if _SEG_PILHA[linguagem].search(trecho):
        return True
    if linguagem == "go":
        for m in re.finditer(r"\bfmt\.(?:Sprint\w*|Errorf|Fprint\w*)\(", trecho):
            args = [a.strip() for a in _argumentos(trecho[m.start():])]
            formato = next((a for a in args if a.startswith(('"', "\x60"))), "")
            if not any(a.lstrip("&") in erros for a in args):
                continue
            if "%+v" in formato or (plano and (re.search(r"%[-# 0-9.]*[vsq]", formato) or not formato)):
                return True
        return plano and any(m.group("e") in erros for m in _SEG_S5_TEXTO["go"].finditer(trecho))
    for m in _SEG_S5_TEXTO[linguagem].finditer(trecho):
        nome = next((g for g in m.groups() if g), "")
        if nome in erros:
            return True
    return False


def _seg_corpos_resposta(linguagem: str, t: str) -> list[str]:
    corpos = []
    for m in _SEG_S5_RESPOSTA[linguagem].finditer(t):
        if m.group(0).startswith("("):
            corpos.append(_seg_span(t, m.start()))
        elif m.group(0).endswith("("):
            corpos.append(_seg_span(t, m.end() - 1))
        else:
            fim = t.find(";", m.end())
            corpos.append(t[m.end():fim if fim >= 0 else len(t)])
    return corpos


_SEG_5XX = re.compile(r"\b5\d\d\b|\b(?:http|fiber)\.Status(?:InternalServerError|NotImplemented|BadGateway|"
                      r"ServiceUnavailable|GatewayTimeout|HTTPVersionNotSupported|VariantAlsoNegotiates|"
                      r"InsufficientStorage|LoopDetected|NotExtended|NetworkAuthenticationRequired)\b")
_SEG_GO_STATUS_ANTES = re.compile(r"\.WriteHeader\(\s*(?P<s>[^()\n]{1,60})\)")


def _seg_s5_go(codigo: list[str], i: int, t: str, erros: frozenset[str]) -> bool:
    """Go S5 on one statement: per response call, stack forms always; plain error text only when the same call
    carries a 5xx status (`http.Error(w, .., 500)`, `c.JSON(http.StatusInternalServerError, ..)`,
    `ctx.Status(500).SendString(..)`) or, for a raw writer, `w.WriteHeader(5xx)` is on one of the 3 lines before."""
    for m in _SEG_S5_RESPOSTA["go"].finditer(t):
        abre = m.end() - 1 if m.group(0).endswith("(") else m.start()
        corpo = _seg_span(t, abre)
        chamada = _sem_textos(t[m.start():abre] + corpo)
        cinco = _SEG_5XX.search(chamada) is not None
        if not cinco and re.match(r"(?:w\.Write|fmt\.Fprint|json\.NewEncoder)", m.group(0)):
            cinco = any(_SEG_5XX.search(x.group("s")) for k in range(max(0, i - 3), i)
                        for x in _SEG_GO_STATUS_ANTES.finditer(codigo[k]))
        if _seg_texto_erro("go", corpo, erros, cinco):
            return True
    return False


def _seg_s5(linguagem: str, codigo: list[str]) -> set[int]:
    if linguagem not in _SEG_S5_RESPOSTA:
        return set()
    erros = _seg_vars_erro(linguagem, "\n".join(codigo))
    saida = set()
    for i, linha in enumerate(codigo):
        t = _logica(codigo, i)[0]
        if linguagem == "go":
            if _SEG_S5_RESPOSTA["go"].search(t) and _seg_s5_go(codigo, i, t, erros):
                saida.add(i)
        elif _SEG_S5_RESPOSTA[linguagem].search(t):
            if any(_seg_texto_erro(linguagem, c, erros) for c in _seg_corpos_resposta(linguagem, t)):
                saida.add(i)
        if linguagem == "java" and re.match(r"\s*return\s+(?:Map\.of\(|new\s+[A-Z]\w*\()", t) \
                and _seg_texto_erro("java", t, erros) and _seg_handler_java(codigo, i):
            saida.add(i)
        if linguagem == "rust":
            m = re.match(r"\s*let\s+(?:mut\s+)?(?P<v>\w+)\s*(?::[^=\n]{1,60})?=(?!=)", t)
            if m and _seg_texto_erro("rust", t[m.end():], erros):
                uso = re.compile(r"(?<![\w.])" + re.escape(m.group("v")) + r"\b")
                for k in range(i + 1, min(len(codigo), i + 16)):
                    if re.match(r"\s*(?:pub\s+)?(?:async\s+)?fn\b", codigo[k]):
                        break
                    tk = _logica(codigo, k)[0]
                    if any(uso.search(c) for c in _seg_corpos_resposta("rust", tk)):
                        saida.add(i)
                        break
    return saida


# S2: an object of a type with a plain-text secret field rendered with the default formatting into a log/print
class _SegTipo(NamedTuple):
    nome: str
    campos: tuple  # (name, type, excluded from repr, excluded from dumps)
    render: str  # "padrao" (default rendering lists fields), "proprio" (own override), "objeto" (identity only)
    corpo: str  # override body, literals blanked
    ponteiro: bool  # Go: the String/Format override has a pointer receiver
    redige: bool  # a string/newtype whose own rendering prints only literals
    caminho: str
    ini: int  # override lines (0-based) when render == "proprio", else the type's lines
    fim: int


_SEG_TIPO_GATILHO = {
    "java": re.compile(r"\brecord\s|@Data\b|@ToString\b|@Value\b|toString"),
    "go": re.compile(r"\bstruct\b|\bfunc\b"),
    "python": re.compile(r"BaseModel|BaseSettings|dataclass|\battr|\bdef\s"),
    "rust": re.compile(r"\bDebug\b|\bstruct\b"),
}
_SEG_LEXICO_BRUTO = re.compile(r"(?i)pass|pwd|senha|secret|segredo|token|key|chave|cred")


def _seg_chaves(sem: str) -> dict[int, int]:
    """Offset of every `{` of the literal-blanked text to the offset of its matching `}` (one pass)."""
    pilha, pares = [], {}
    for k, c in enumerate(sem):
        if c == "{":
            pilha.append(k)
        elif c == "}" and pilha:
            pares[pilha.pop()] = k
    return pares


def _seg_bloco(sem: str, pares: dict[int, int], depois: int) -> tuple[int, int] | None:
    abre = sem.find("{", depois)
    return (abre, pares[abre]) if abre >= 0 and abre in pares else None


def _seg_tipos_java(caminho: str, sem: str, linha_de) -> list[_SegTipo]:
    pares, saida = _seg_chaves(sem), []

    def sobrescrita(ini: int, fim: int):
        m = re.compile(r"\bString\s+toString\s*\(\s*\)\s*\{").search(sem, ini, fim)
        if not m:
            return None
        b = _seg_bloco(sem, pares, m.end() - 1)
        return (sem[b[0]:b[1]], linha_de(m.start()), linha_de(b[1])) if b else None
    for m in re.finditer(r"\brecord\s+(?P<n>[A-Z]\w*)\s*(?:<[^>\n]*>)?\s*\((?P<c>[^()]*)\)", sem):
        campos = []
        for comp in re.split(r",(?![^<>]*>)", m.group("c")):
            comp = re.sub(r"@[\w.]+(?:\([^()]*\))?", " ", comp).split()
            if len(comp) >= 2:
                campos.append((comp[-1], " ".join(comp[:-1]), False, False))
        b = _seg_bloco(sem, pares, m.end())
        s = sobrescrita(*b) if b else None
        fim = linha_de(b[1]) if b else linha_de(m.end())
        saida.append(_SegTipo(m.group("n"), tuple(campos), "proprio" if s else "padrao", s[0] if s else "", False,
                              False, caminho, s[1] if s else linha_de(m.start()), s[2] if s else fim))
    for m in re.finditer(r"(?m)^[ \t]*(?:(?:public|private|protected|static|final|abstract)\s+)*class\s+(?P<n>[A-Z]\w*)"
                         r"[^{;\n]*\{", sem):
        b = _seg_bloco(sem, pares, m.end() - 1)
        if not b:
            continue
        antes = sem[max(0, m.start() - 400):m.start()]
        lombok = re.search(r"@(?:lombok\.)?(?:Data|ToString|Value)\b(?![.\w])", antes.split("}")[-1].split(";")[-1])
        corpo, campos, nivel, inicio, anterior = sem[b[0] + 1:b[1]], [], 0, 0, ""
        for k, c in enumerate(corpo + "\n"):
            if c == "\n":
                linha = corpo[inicio:k]
                f = re.match(r"\s*(?P<a>(?:@[\w.]+(?:\([^()\n]*\))?\s*)*)(?:(?:private|protected|public|final|transient|"
                             r"volatile)\s+)*(?P<t>[\w.]+(?:<[^;=\n]*>)?(?:\[\])*)\s+(?P<n>\w+)\s*(?:=[^;\n]*)?;", linha)
                if nivel == 0 and f and "static" not in linha and f.group("t") not in ("return", "throw", "new"):
                    fora = "ToString.Exclude" in f.group("a") or "ToString.Exclude" in anterior
                    campos.append((f.group("n"), f.group("t"), fora, fora))
                if linha.strip():
                    anterior = linha
                inicio = k + 1
            elif c == "{":
                nivel += 1
            elif c == "}":
                nivel -= 1
        s = sobrescrita(*b)
        render = "proprio" if s else ("padrao" if lombok else "objeto")
        saida.append(_SegTipo(m.group("n"), tuple(campos), render, s[0] if s else "", False, False, caminho,
                              s[1] if s else linha_de(m.start()), s[2] if s else linha_de(b[1])))
    return saida


def _seg_tipos_go(caminho: str, sem: str, linha_de) -> tuple[list[_SegTipo], dict[str, tuple[str, bool]]]:
    pares, saida, metodos = _seg_chaves(sem), [], {}
    for m in re.finditer(r"(?m)^func\s*\(\s*(?:(?P<r>\w+)\s+)?(?P<p>\*?)\s*(?P<n>\w+)\s*\)\s*(?P<f>String|GoString|Format)"
                         r"\s*\(", sem):
        b = _seg_bloco(sem, pares, m.end())
        if b:
            metodos.setdefault(m.group("n"), []).append((m.group("f"), m.group("p") == "*", sem[b[0] + 1:b[1]],
                                                         m.group("r") or "", linha_de(m.start()), linha_de(b[1])))

    def proprio(nome: str):
        ms = [x for x in metodos.get(nome, ()) if x[0] in ("String", "Format")]
        return ms[0] if ms else None
    for m in re.finditer(r"(?m)^type\s+(?P<n>\w+)\s+struct\s*\{", sem):
        b = _seg_bloco(sem, pares, m.end() - 1)
        if not b:
            continue
        campos = []
        for linha in sem[b[0] + 1:b[1]].splitlines():
            f = re.match(r"\s*(?P<ns>[A-Za-z_]\w*(?:\s*,\s*[A-Za-z_]\w*)*)\s+(?P<t>[*\[\]\w.]+)", linha)
            if f:
                campos += [(n.strip(), f.group("t"), False, False) for n in f.group("ns").split(",")]
        s = proprio(m.group("n"))
        saida.append(_SegTipo(m.group("n"), tuple(campos), "proprio" if s else "padrao", s[2] if s else "",
                              bool(s and s[1]), False, caminho, s[4] if s else linha_de(m.start()),
                              s[5] if s else linha_de(b[1])))
    for m in re.finditer(r"(?m)^type\s+(?P<n>\w+)\s+(?:string|\[\]byte)\s*$", sem):
        s = proprio(m.group("n"))
        literal = bool(s) and not s[1] and re.fullmatch(r"\s*return\s+\"\s*\"\s*", s[2]) is not None
        saida.append(_SegTipo(m.group("n"), (), "proprio" if s else "padrao", s[2] if s else "", bool(s and s[1]),
                              literal, caminho, linha_de(m.start()), linha_de(m.start())))
    funcs = {}
    for m in re.finditer(r"(?m)^func\s+(?P<f>\w+)\s*(?:\[[^\]\n]*\])?\s*\([^)]*\)\s*\(?\s*(?P<p>\*?)\s*(?:\w+\.)?"
                         r"(?P<t>[A-Z]\w*)", sem):
        funcs[m.group("f")] = (m.group("t"), m.group("p") == "*")
    return saida, funcs


def _seg_tipos_python(caminho: str, codigo: list[str]) -> tuple[list[_SegTipo], dict[str, tuple[str, bool]]]:
    saida, funcs = [], {}
    for k, linha in enumerate(codigo):
        f = re.match(r"\s*(?:async\s+)?def\s+(?P<f>\w+)\s*\(.*\)\s*->\s*(?:Optional\[)?(?P<t>[A-Z]\w*)", linha)
        if f:
            funcs[f.group("f")] = (f.group("t"), False)
        m = re.match(r"(?P<r>\s*)class\s+(?P<n>\w+)\s*(?:\((?P<b>[^)]*)\))?\s*:", linha)
        if not m:
            continue
        decoradores = []
        for a in range(k - 1, max(-1, k - 6), -1):
            if not codigo[a].strip().startswith("@"):
                break
            decoradores.append(codigo[a])
        pydantic = re.search(r"\b(?:BaseModel|BaseSettings)\b", m.group("b") or "")
        dataclass = any(re.search(r"@(?:dataclasses\.)?dataclass\b|@attr\.s\b|@attrs?\.(?:define|frozen|mutable)\b|"
                                  r"@(?:define|frozen)\b", d) for d in decoradores)
        fim = _fim_python(codigo, k, len(m.group("r")))
        corpo = [l for l in codigo[k + 1:fim + 1]]
        recuos = [len(l) - len(l.lstrip()) for l in corpo if l.strip()]
        if not recuos:
            continue
        r0, campos, sob = min(recuos), [], None
        for j, l in enumerate(corpo):
            if not l.strip() or len(l) - len(l.lstrip()) != r0:
                continue
            c = re.match(r"\s*(?P<n>[a-z_]\w*)\s*:\s*(?P<t>[^=#\n]+?)\s*(?:=\s*(?P<d>.*))?$", l)
            if c and "ClassVar" not in c.group("t"):
                d = c.group("d") or ""
                campos.append((c.group("n"), c.group("t"), bool(re.search(r"\brepr\s*=\s*False", d)),
                               bool(re.search(r"\bexclude\s*=\s*True", d))))
            if re.match(r"\s*def\s+__(?:repr|str)__\b", l):
                fim_m = _fim_python(codigo, k + 1 + j, r0)
                sob = ("\n".join(_sem_textos(x) for x in codigo[k + 1 + j:fim_m + 1]), k + 1 + j, fim_m)
        render = "proprio" if sob else ("padrao" if pydantic or dataclass else "objeto")
        saida.append(_SegTipo(m.group("n"), tuple(campos), render, sob[0] if sob else "", False, False, caminho,
                              sob[1] if sob else k, sob[2] if sob else fim))
    return saida, funcs


def _seg_tipos_rust(caminho: str, sem: str, linha_de) -> list[_SegTipo]:
    pares, saida, impls = _seg_chaves(sem), [], {}
    for m in re.finditer(r"(?m)^[ \t]*impl(?:<[^>\n]*>)?\s+(?:(?:std::)?fmt::)?Debug\s+for\s+(?P<n>\w+)", sem):
        b = _seg_bloco(sem, pares, m.end())
        if b:
            impls.setdefault(m.group("n"), []).append((sem[b[0]:b[1]], linha_de(m.start()), linha_de(b[1])))
    for m in re.finditer(r"(?m)^[ \t]*(?:pub(?:\([^)\n]*\))?\s+)?struct\s+(?P<n>\w+)\s*(?:<[^>{;\n]*>)?\s*(?P<k>[{(])", sem):
        acima = []
        for l in reversed(sem[max(0, m.start() - 800):m.start()].splitlines()[-12:]):  # m starts a line
            if l.strip() and not l.strip().startswith("#["):
                break
            acima.append(l)
        atributos = "\n".join(acima)
        derivado = re.search(r"\bderive\([^)]*\bDebug\b", atributos) is not None
        campos = []
        if m.group("k") == "{":
            b = _seg_bloco(sem, pares, m.start("k"))
            if not b:
                continue
            for linha in sem[b[0] + 1:b[1]].splitlines():
                f = re.match(r"\s*(?:pub(?:\([^)\n]*\))?\s+)?(?P<n>\w+)\s*:\s*(?P<t>[^,\n]+?)\s*,?\s*$", linha)
                if f:
                    campos.append((f.group("n"), f.group("t"), False, False))
            fim = linha_de(b[1])
        else:
            dentro = _seg_span(sem, m.start("k"))[1:-1]
            campos = [(str(j), t.strip(), False, False) for j, t in enumerate(re.split(r",(?![^<>]*>)", dentro))
                      if t.strip()]
            fim = linha_de(m.end())
        im = impls.get(m.group("n"), [])
        render = "proprio" if im and not derivado else ("padrao" if derivado else "objeto")
        corpo = im[0][0] if im else ""
        redige = render == "proprio" and re.search(r"\bself\b", corpo) is None
        saida.append(_SegTipo(m.group("n"), tuple(campos), render, corpo, False, redige, caminho,
                              im[0][1] if render == "proprio" else linha_de(m.start()),
                              im[0][2] if render == "proprio" else fim))
    return saida


def _seg_tipos_possiveis(linguagem: str, bruto: str) -> bool:
    """Budget (integration): a raw-text necessary condition for the file to yield any type or function entry.
    Blanking keeps columns and only turns characters into spaces, so every non-blank character of a match on the
    blanked code is in the raw text: Python entries need `class` or `->`; Go entries need `type` (struct and
    string types) or a capitalized return type, which is never the name right after a line-start `func`."""
    if linguagem == "python":
        return "class" in bruto or "->" in bruto
    if linguagem == "go":
        return "type" in bruto or re.search(r"[A-Z]", re.sub(r"(?m)^func[ \t]+\w+", "", bruto)) is not None
    return True


def _seg_tipos(indice, linguagem: str, caminho: str, linhas: list[str]):
    """Types (and Go/py function return types) defined in the analysed files of a language: name -> [_SegTipo]."""
    cache = _seg_cache(indice)
    chave = ("tipos", linguagem) if indice is not None else None
    if chave in cache:
        return cache[chave]
    arquivos = {c: l for c, (lg, l) in indice.arquivos.items() if lg == linguagem} if indice is not None \
        else {caminho: linhas}
    tipos, funcs = {}, {}
    gatilho = _SEG_TIPO_GATILHO.get(linguagem)
    for c, ls in arquivos.items():
        bruto = "\n".join(ls)
        if indice is not None:
            indice.gastar(len(ls) // 8 + 1)
        if gatilho is None or not gatilho.search(bruto):
            continue
        if not _seg_tipos_possiveis(linguagem, bruto):
            continue
        codigo = _seg_codigo(indice, c, linguagem, ls)
        if indice is not None:
            indice.gastar(len(codigo) // 8 + 1)
        if linguagem == "python":
            achados, fs = _seg_tipos_python(c, codigo)
            funcs.update(fs)
        else:
            sem = "\n".join(_sem_textos(l) for l in codigo)
            inicios = [0]
            for l in codigo:
                inicios.append(inicios[-1] + len(l) + 1)

            def linha_de(off: int, _i=inicios) -> int:
                return bisect_right(_i, off) - 1
            if linguagem == "java":
                achados = _seg_tipos_java(c, sem, linha_de)
            elif linguagem == "go":
                achados, fs = _seg_tipos_go(c, sem, linha_de)
                funcs.update(fs)
            elif linguagem == "rust":
                achados = _seg_tipos_rust(c, sem, linha_de)
            else:
                achados = []
        for t in achados:
            tipos.setdefault(t.nome, []).append(t)
    resultado = (tipos, funcs)
    if chave is not None:
        cache[chave] = resultado
    return resultado


_SEG_PLANO = {
    "java": re.compile(r"(?:java\.lang\.)?(?:String|CharSequence)|char\s*\[\]|byte\s*\[\]"),
    "go": re.compile(r"\*?string|\[\]byte"),
    "python": re.compile(r"str|bytes|Optional\[(?:str|bytes)\]|(?:str|bytes)\s*\|\s*None|None\s*\|\s*(?:str|bytes)"),
    "rust": re.compile(r"String|&(?:'\w+\s*)?(?:mut\s+)?str|Vec<u8>|Option<(?:String|&(?:'\w+\s*)?str)>|Box<str>|"
                       r"Cow<(?:'\w+,\s*)?str>"),
}
_SEG_EMBRULHOS = re.compile(r"^(?:&\s*(?:'\w+\s+)?(?:mut\s+)?|\*|(?:web::|axum::|extract::)?(?:Json|Form|Query|Data|Box|Arc|Rc|"
                            r"Option|Optional|Mutex|RwLock)<)")


def _seg_base(tipo: str) -> str:
    """The type name behind transparent wrappers and qualifiers (`web::Json<a::T>` -> `T`)."""
    t = tipo.strip()
    for _ in range(4):
        m = _SEG_EMBRULHOS.match(t)
        if not m:
            break
        t = t[m.end():].rstrip(">").strip() if m.group(0).endswith("<") else t[m.end():].strip()
    t = re.sub(r"<.*$", "", t)
    return re.split(r"::|\.", t)[-1].strip() if t else ""


def _seg_plano(linguagem: str, tipo: str, tipos) -> bool:
    t = tipo.strip()
    if _SEG_PLANO[linguagem].fullmatch(t):
        return True
    base = _seg_base(t)
    for info in tipos.get(base, ()):
        if linguagem == "go" and not info.campos and not info.redige:
            return True  # a named string type with no redacting String()
        if linguagem == "rust" and len(info.campos) == 1 and info.render == "padrao" \
                and _SEG_PLANO["rust"].fullmatch(info.campos[0][1].strip()):
            return True  # a derived-Debug newtype over a plain string
    return False


def _seg_referencia(linguagem: str, corpo: str, campo: str) -> bool:
    """The override body reads the field other than through a masking call."""
    corpo = re.sub(r"\b(?:mask|mascar|redact|ocult|hash|truncar|censurar|anonimiz)\w*\([^()\n]{0,120}\)", " ", corpo,
                   flags=re.I)
    if linguagem == "rust":
        return re.search(r"\bself\s*\.\s*" + re.escape(campo) + r"\b", corpo) is not None
    if linguagem == "python":
        return re.search(r"\bself\s*\.\s*" + re.escape(campo) + r"\b", corpo) is not None
    if linguagem == "go":
        return re.search(r"\.\s*" + re.escape(campo) + r"\b", corpo) is not None
    return re.search(r"(?<![\w\"])" + re.escape(campo) + r"\b(?!\s*=)", corpo) is not None


def _seg_vaza(linguagem: str, tipos, nome: str, forma: str, ponteiro: bool = False, profundidade: int = 0) -> bool:
    """The default/own rendering of type `nome` (form "repr", or Python "dump") prints a plain secret field."""
    if profundidade > 2:
        return False
    for info in tipos.get(nome, ()):
        proprio = info.render == "proprio" and not (linguagem == "python" and forma == "dump") \
            and (not info.ponteiro or ponteiro)
        if info.render == "objeto" or (info.redige and proprio):
            continue
        if proprio:
            for campo, tipo, _, _ in info.campos:
                if not _seg_referencia(linguagem, info.corpo, campo):
                    continue
                sub = _seg_base(tipo)
                if (_seg_secreto(campo) and _seg_plano(linguagem, tipo, tipos)) or (
                        sub and sub != nome and sub in tipos
                        and _seg_vaza(linguagem, tipos, sub, forma, False, profundidade + 1)):
                    return True
            continue
        for campo, tipo, fora_repr, fora_dump in info.campos:
            if (fora_dump if forma == "dump" else fora_repr):
                continue
            if _seg_secreto(campo) and _seg_plano(linguagem, tipo, tipos):
                return True
            sub = _seg_base(tipo)
            if linguagem == "go" and campo[:1].islower() and _seg_secreto(campo) and sub in tipos:
                return True  # fmt cannot call String() on an unexported field: the raw value is printed
            if sub and sub != nome and sub in tipos and _seg_vaza(linguagem, tipos, sub, forma, False, profundidade + 1):
                return True
    return False


_SEG_LOG = {
    "java": re.compile(r"\b(?:log|logger|LOG|LOGGER|\w*[Ll]ogger)\.(?:trace|debug|info|warn|error|fatal)\(|"
                       r"\bSystem\.(?:out|err)\.print\w*\("),
    "go": re.compile(r"\b(?:log|fmt|slog|logger|\w*[Ll]og)\.(?:Print\w*|Fatal\w*|Panic\w*|Sprint\w*|Errorf|Info\w*|Debug\w*|"
                     r"Warn\w*|Error\w*)\("),
    "python": re.compile(r"\b(?:logging|logger|log|_log|LOGGER|_logger)\.(?:debug|info|warning|warn|error|exception|critical|"
                         r"log)\(|(?<![\w.])print\("),
    "rust": re.compile(r"\b(?:println|print|eprintln|eprint|info|debug|warn|error|trace|panic)!\("),
}


def _seg_resolver(linguagem: str, codigo: list[str], i: int, nome: str, funcs) -> tuple[str, bool] | None:
    """Static type (and Go pointer-ness) of `nome` at line i: its closest declaration or constructor/factory binding."""
    v = re.escape(nome)
    pads = {
        "java": [r"\b(?P<t>[A-Z][\w.]*)(?:<[^<>\n]*>)?\s+" + v + r"\s*[;,)=]"],
        "go": [r"(?<![\w.])" + v + r"\s*:=\s*(?P<p>&)?(?:\w+\.)?(?P<t>[A-Z]\w*)\s*\{",
               r"(?<![\w.])" + v + r"\s*(?:,\s*\w+\s*)?:=\s*(?:\w+\.)?(?P<f>\w+)\(",
               r"\bvar\s+" + v + r"\s+(?P<p>\*)?(?:\w+\.)?(?P<t>\w+)",
               r"[(,]\s*" + v + r"\s+(?P<p>\*)?(?:\w+\.)?(?P<t>[A-Z]\w*)\b"],
        "python": [r"(?<![\w.])" + v + r"\s*(?::\s*[\w.\[\]]+\s*)?=\s*(?:\w+\.)?(?P<t>[A-Z]\w*)\(",
                   r"(?<![\w.])" + v + r"\s*=\s*(?:await\s+)?(?:\w+\.)?(?P<f>[a-z_]\w*)\(",
                   r"(?<![\w.])" + v + r"\s*:\s*(?:Optional\[)?(?P<t>[A-Z]\w*)"],
        "rust": [r"(?<![\w.])" + v + r"\s*:\s*(?P<t>[&\w:<>' ]+?)\s*[,)=;]",
                 r"\blet\s+(?:mut\s+)?" + v + r"\s*=\s*(?P<t>[A-Z]\w*)\s*(?:\{|::)"],
    }[linguagem]
    for k in range(i, max(-1, i - 400), -1):
        linha = codigo[k]
        if nome not in linha:
            continue
        for p in pads:
            m = re.search(p, linha)
            if not m:
                continue
            if linguagem in ("go", "python") and p is not pads[-1] and linha[:m.start()].rstrip().endswith(","):
                return None  # F2: `cfg, err := f()` binds err to a later result (an `error`), never to f's struct
            if m.groupdict().get("f"):
                r = funcs.get(m.group("f"))
                if r:
                    return r
                continue
            return _seg_base(m.group("t")), bool(m.groupdict().get("p"))
    if linguagem == "java":  # a field declared below the use
        for linha in codigo[i:]:
            m = re.search(pads[0], linha) if nome in linha else None
            if m:
                return _seg_base(m.group("t")), False
    return None


def _seg_argumentos_log(linguagem: str, t: str, m: re.Match) -> list[tuple[str, str]]:
    """(expression, form) of each value a log/print call renders: form "repr", or Python "dump"."""
    args = [a.strip() for a in _argumentos(t[m.end() - 1:])]
    saida = []
    if linguagem == "rust":
        corpo = ",".join(args)
        saida += [(x, "repr") for x in re.findall(r"(?:^|[,(=])\s*\?\s*&?(?:self\.)?(\w+)", corpo)]
        saida += [(x, "repr") for x in re.findall(r"\{(\w+):#?\?\}", corpo)]
        if args and re.search(r"\{:#?\?\}", args[0]):
            saida += [(re.sub(r"^&", "", a), "repr") for a in args[1:] if re.fullmatch(r"&?\w+", a)]
        return saida
    if linguagem == "go" and args and args[0].startswith('"') and "%" in args[0] \
            and not re.search(r"%[-+# 0-9.]*[vs]", args[0]):
        return []
    for a in args:
        for parte in re.split(r"\s\+\s|^\+|\+$", a) if linguagem == "java" else [a]:
            parte = parte.strip()
            x = re.fullmatch(r"&?(?:this\.|self\.)?(\w+)", parte)
            if x:
                saida.append((x.group(1), "repr"))
                continue
            if linguagem == "python":
                d = re.fullmatch(r"(?:(?:dataclasses\.)?asdict|vars)\(\s*(\w+)\s*\)|(\w+)\.(?:model_dump|dict|"
                                 r"model_dump_json|json)\(\s*\)|(\w+)\.__dict__", parte)
                if d:
                    saida.append((next(g for g in d.groups() if g), "dump"))
                    continue
                r = re.fullmatch(r"(?:repr|str)\(\s*(\w+)\s*\)", parte)
                if r:
                    saida.append((r.group(1), "repr"))
                    continue
                saida += [(y, "repr") for y in re.findall(r"\{\s*(\w+)\s*(?:![rs])?\s*\}", parte)
                          if parte[:2].lower() in ("f\"", "f'")]
    return saida


def _seg_s2(linguagem: str, codigo: list[str], tipos, funcs, indice) -> set[int]:
    if linguagem not in _SEG_LOG or not tipos:
        return set()
    saida = set()
    for i, linha in enumerate(codigo):
        if not _SEG_LOG[linguagem].search(linha):
            continue
        t = _logica(codigo, i)[0]
        for m in _SEG_LOG[linguagem].finditer(t):
            for nome, forma in _seg_argumentos_log(linguagem, t, m):
                if indice is not None:  # the backward declaration scan (at most 400 lines)
                    indice.gastar(min(i, 400) // 16 + 1)
                r = _seg_resolver(linguagem, codigo, i, nome, funcs)
                if r and r[0] in tipos and _seg_vaza(linguagem, tipos, r[0], forma, r[1]):
                    saida.add(i)
    return saida


_SEG_GATILHO = {
    "python": re.compile(r"environ|getenv|request\.(?:args|GET|query_params)|log|print"),
    "java": re.compile(r"getProperty|getOrDefault|getenv|RequestParam|getMessage|getLocalizedMessage|getStackTrace|"
                       r"toString|valueOf|catch|Exception|log|System\.|String\.format"),
    "go": re.compile(r"Getenv|LookupEnv|Query|Error\(\)|log|fmt|slog|Stack\("),
    "typescript": re.compile(r"process\.env|query|Query|message|stack|String\(|toString|\$\{"),
    "rust": re.compile(r"env::var|Query<|format!|to_string|!\("),
}


def _seg_sinais(lente_: Lente, linguagem: str, caminho: str, linhas: list[str], indice) -> list[Sinal]:
    """C8 segredos structural sinks of one file (S1, S2, S4 inbound, S5): hard sink lines."""
    if lente_.id != "segredos" or linguagem not in _SEG_GATILHO:
        return []
    if indice is not None:
        indice.gastar(len(linhas) // 8 + 1)
    if not _SEG_GATILHO[linguagem].search("\n".join(linhas)):
        return []
    codigo = _seg_codigo(indice, caminho, linguagem, linhas)
    if indice is not None:
        indice.gastar(4 * (len(codigo) // 8 + 1))  # four whole-file passes
    tipos, funcs = _seg_tipos(indice, linguagem, caminho, linhas) if linguagem in ("java", "go", "python", "rust") \
        else ({}, {})
    cache = _seg_cache(indice)
    if ("vazantes", linguagem) not in cache:  # some analysed type can print a plain secret at all
        cache[("vazantes", linguagem)] = any(_seg_vaza(linguagem, tipos, n, f, p) for n in tipos
                                             for f in ("repr", "dump") for p in (False, True))
    linhas_sink = _seg_s1(linguagem, codigo) | _seg_s4(linguagem, codigo, tipos) | _seg_s5(linguagem, codigo)
    if cache[("vazantes", linguagem)]:
        linhas_sink |= _seg_s2(linguagem, codigo, tipos, funcs, indice)
    return [Sinal(caminho, k + 1, "sink") for k in sorted(linhas_sink)]


def _seg_mesclar(achados: list[Sinal], duros: set[int], novos: list[Sinal]) -> tuple[list[Sinal], set[int]]:
    ja = {s.linha for s in achados if s.papel == "sink"}
    return _ordenados(achados + [s for s in novos if s.linha not in ja]), duros | {s.linha for s in novos}


# Credits
_SEG_AUTH = r"(?:(?:proxy-)?authorization|x-api-key|api-key|x-[\w-]{1,40}-token)"
_SEG_PY_HEADERS = re.compile(r"\bheaders\s*=\s*\{|\.headers\.update\(\s*\{|\bheaders\s*=\s*dict\(")
_SEG_PY_AUTH_ITEM = re.compile(
    r"(?i)[\"']" + _SEG_AUTH + r"[\"']\s*:\s*(?:[fF][\"'](?:bearer|basic|token)\s+\{[^{}\"'\n]{1,120}\}[\"']|"
    r"[\"'](?:bearer|basic|token) ?[\"']\s*\+\s*[\w.\[\]\"'()]{1,120}?(?=\s*[,}])|[\w.\[\]()]{1,120}?(?=\s*[,}]))")
_SEG_PY_AUTH_OUTROS = re.compile(
    r"(?i)\.headers\[\s*[\"']" + _SEG_AUTH + r"[\"']\s*\]\s*=\s*(?:[fF][\"'](?:bearer|basic|token)\s+\{[^{}\"'\n]{1,120}\}"
    r"[\"']|[\"'](?:bearer|basic|token) ?[\"']\s*\+\s*[\w.\[\]()]{1,120}|[\w.\[\]()]{1,120})|\bauth\s*=\s*\(\s*[\w.\"']+\s*,"
    r"\s*[\w.\[\]()]+\s*\)|\bHTTP(?:Basic|Digest)Auth\(\s*[\w.\"']+\s*,\s*[\w.\[\]()]+\s*\)")
_SEG_GO_AUTH = re.compile(r"(?i)\.Header\.(?:Set|Add)\(\s*\"" + _SEG_AUTH + r"\"\s*,\s*(?:\"(?:bearer|basic|token) ?\"\s*\+\s*)?"
                          r"[\w.()]{1,120}\s*\)|\.SetBasicAuth\(\s*[\w.()\"]+\s*,\s*[\w.()]+\s*\)")
_SEG_RS_AUTH = re.compile(
    r"\.bearer_auth\(\s*&?[\w.]+(?:\(\))?\s*\)|\.basic_auth\(\s*&?[\w.\"]+\s*,\s*(?:Some\(\s*&?[\w.]+(?:\(\))?\s*\)|None)\s*\)|"
    r"\.header\(\s*(?:(?:(?:reqwest::|http::)?header::)?AUTHORIZATION|\"(?i:authorization)\")\s*,\s*(?:format!\(\s*"
    r"\"(?i:bearer|basic|token) \{\w*\}\"\s*(?:,\s*&?[\w.]+(?:\(\))?\s*)?\)|&?[\w.]+(?:\(\))?)\s*\)")
_SEG_CONSUMIDORES = {
    "typescript": r"(?:(?<![\w$.])(?:session|cookieSession|cookieParser|expressjwt|expressJwt|createTransport|"
                  r"createConnection|createPool|createClient)|\bjwt\.(?:sign|verify)|\bmongoose\.connect|\bnew\s+"
                  r"(?:\w*Pool|\w*Client|Sequelize|Redis|\w*Strategy))\s*\(",
    "python": r"(?:\bcreate_engine|\bredis\.(?:Strict)?Redis|\bboto3\.(?:client|resource)|\bjwt\.(?:encode|decode)|"
              r"\bpsycopg2?\.connect|\bpymysql\.connect|\.login)\s*\(",
}
_SEG_CONSUMIDOR = {k: re.compile(v + r"\s*$") for k, v in _SEG_CONSUMIDORES.items()}
_SEG_CONSUMIDOR_EM = {k: re.compile(v) for k, v in _SEG_CONSUMIDORES.items()}
_SEG_PAR = re.compile(r"(?<![\w$.])(?P<k>[\w$]+|[\"'][\w$-]+[\"'])\s*[:=]\s*(?P<v>(?:this\.|self\.|[\w$]+\.)*[\w$]+"
                      r"(?:\(\s*\))?(?:\[[^\[\]\n]{1,60}\])?)(?=\s*(?:[,})]|$))")
_SEG_VERIFICA = re.compile(r"(?i)(?:^|\.)(?:authenticate\w*|login|log_in|sign_?in|check_password|verify_password|"
                           r"check_credentials|verify_credentials|verify)$")
_SEG_GO_REQ = re.compile(r",\s*&?(?P<r>r|req|request)(?:\.(?:Header|Form|PostForm))?\s*\)")


_SEG_OPCOES_CREDENCIAL = frozenset(("secret", "password", "pass", "passwd", "key", "privatekey", "passphrase",
                                    "clientsecret", "apikey", "awssecretaccesskey", "awssessiontoken", "senha", "segredo"))


def _seg_opcao_credencial(chave: str) -> bool:
    """R2: a known credential option of a consuming API (`secret`, `password`, `privateKey`, `apiKey`...)."""
    return re.sub(r"[_$-]", "", chave).lower() in _SEG_OPCOES_CREDENCIAL


def _seg_args_jwt(texto: str, abre: int) -> int:
    """For `jwt.sign/verify/encode/decode(`: offset where argument index 2 starts (pairs before it are the payload
    or the key itself, never credited); the call end when there is no third argument."""
    fim = abre + _fim_chamada(texto[abre:])
    nivel, virgulas = 0, 0
    for k in range(abre + 1, fim):
        c = texto[k]
        if c in "([{":
            nivel += 1
        elif c in ")]}":
            nivel -= 1
        elif c == "," and nivel == 0:
            virgulas += 1
            if virgulas == 2:
                return k + 1
    return fim


def _seg_apaga_pares(texto: str, ini: int, fim: int) -> str:
    """Erase the credential-option `key: value` pairs (non-literal value) at the top object level of texto[ini:fim]."""
    nivel, posicoes = 0, []
    for k in range(ini, fim):
        c = texto[k]
        if c in "([{":
            nivel += 1
        elif c in ")]}":
            nivel -= 1
        posicoes.append(nivel)
    for m in reversed(list(_SEG_PAR.finditer(texto, ini, fim))):
        chave = m.group("k").strip("\"'")
        if posicoes[m.start() - ini] <= 1 and _seg_opcao_credencial(chave):
            texto = _seg_apagar(texto, m.start(), m.end())
    return texto


def _seg_consumidor(contexto: _Contexto, i: int, t: str) -> str:
    """S8: an options object that is the direct argument of a secret-consuming API (session, jwt, pools, clients)."""
    padrao = _SEG_CONSUMIDOR.get(contexto.linguagem)
    if padrao is None:
        return t
    for m in list(_SEG_CONSUMIDOR_EM[contexto.linguagem].finditer(t)):
        abre = m.end() - 1
        ini = _seg_args_jwt(t, abre) if "jwt." in m.group(0) else abre + 1
        t = _seg_apaga_pares(t, ini, abre + _fim_chamada(t[abre:]))
    # the pair sits on its own line inside an object opened on an earlier line
    codigo, nivel = contexto.codigo, 0
    for k in range(i - 1, max(-1, i - 30), -1):
        sem = _sem_textos(codigo[k])
        for col in range(len(sem) - 1, -1, -1):
            if sem[col] in "}":
                nivel += 1
            elif sem[col] == "{":
                if nivel == 0:
                    antes = "\n".join(codigo[max(0, k - 1):k] + [sem[:col]]).rstrip()
                    if padrao.search(antes) and "jwt." not in padrao.search(antes).group(0) \
                            and not re.search(r"[{}]", _sem_textos(t)):
                        return _seg_apaga_pares(t, 0, len(t))
                    return t
                nivel -= 1
    return t


def _seg_tostring_redigido(contexto: _Contexto, i: int, t: str) -> str:
    """S2c: inside a type's own toString(), `+ field` where the field's declared type is an analysed type whose
    rendering never prints a plain secret."""
    if contexto.linguagem != "java" or contexto.indice is None:
        return t
    tipos, _ = _seg_tipos(contexto.indice, "java", contexto.caminho, contexto.linhas)
    for infos in tipos.values():
        for info in infos:
            if info.caminho != contexto.caminho or info.render != "proprio" or not info.ini <= i <= info.fim:
                continue
            for campo, tipo, _, _ in info.campos:
                base = _seg_base(tipo)
                if base in tipos and not _seg_vaza("java", tipos, base, "repr"):
                    for m in reversed(list(re.finditer(r"\+\s*(?:this\.)?" + re.escape(campo) + r"\b(?:\(\s*\))?", t))):
                        t = _seg_apagar(t, m.start() + 1, m.end())
    return t


_SEG_NAO_REQUISICAO = re.compile(r"\s*(?:chi\.NewRouter|chi\.NewMux|mux\.NewRouter|gin\.New|gin\.Default|http\.NewServeMux|"
                                 r"echo\.New|fiber\.New|httprouter\.New)\(")


def _seg_requisicao_go(contexto: _Contexto, i: int, t: str) -> str:
    """S7: GO sink 4 counts `r` only as a top-level argument of the log call, and not when the closest visible
    binding of the name before the line is a known non-request constructor (`r := chi.NewRouter()`) or a declared
    non-request type (`r *mux.Router`). Any other `:=` (`http.NewRequest`, `.WithContext`, unknown) or no visible
    binding: kept."""
    for m in reversed(list(_SEG_GO_REQ.finditer(t))):
        nome = re.escape(m.group("r"))
        topo = re.fullmatch(r"(?:log|fmt|logger|slog)\.\w+", _seg_chamador(t, m.start("r"))) is not None
        outro = False
        if topo:
            liga = re.compile(r"(?<![\w.])" + nome + r"\s*(?:,\s*\w+\s*)?:?=\s*(?P<rhs>[^\n]*)|\bvar\s+" + nome
                              + r"\s+(?P<tv>[*\w.\[\]]+)|[(,]\s*" + nome + r"\s+(?P<t>[*\w.\[\]]+)")
            for k in range(i - 1, max(-1, i - 300), -1):
                b = liga.search(contexto.codigo[k])
                if b:
                    tipo = b.group("t") or b.group("tv")
                    outro = (_SEG_NAO_REQUISICAO.match(b.group("rhs")) is not None) if b.group("rhs") is not None \
                        else tipo != "*http.Request"
                    break
        if not topo or outro:
            t = _seg_apagar(t, m.start("r"), m.end("r"))
    return t


def _seg_campo_redigido(contexto: _Contexto, i: int, t: str) -> str:
    """S2 credit on the Go/Rust field-declaration composites (secret-named field + `%+v` / derived Debug + `{:?}` in
    the file): the field's type redacts its own rendering (a local type whose String()/Debug prints only literals,
    exported in Go; `secrecy` types in Rust). Not when the file also serializes (JSON) or uses `%#v`."""
    tipos, _ = _seg_tipos(contexto.indice, contexto.linguagem, contexto.caminho, contexto.linhas)
    if contexto.linguagem == "go":
        m = re.match(r"\s*(?P<n>[A-Z]\w*)\s+(?P<t>\*?[\w.]+)\s*(?:\x60[^\x60]*\x60)?\s*$", t)
        if m and not re.search(r"%#v|json\.Marshal|json\.NewEncoder|\.(?:JSON|IndentedJSON)\(", contexto.texto) \
                and any(x.redige for x in tipos.get(_seg_base(m.group("t")), ())):
            return " " * len(t)
    elif contexto.linguagem == "rust":
        m = re.match(r"\s*(?:pub(?:\([^)\n]*\))?\s+)?\w+\s*:\s*(?P<t>[^,\n]+?)\s*,\s*$", t)
        serializa = re.search(r"#\[derive\([^)]*\bSerialize\b", contexto.texto) \
            and re.search(r"serde_json::to_|serde_yaml::to_|\bJson\(|json!\(", contexto.texto)
        if m and not serializa and (re.search(r"\bSecret(?:String|Box|Vec|Slice)?\b|\bsecrecy::", m.group("t"))
                                    or any(x.redige for x in tipos.get(_seg_base(m.group("t")), ()))):
            return " " * len(t)
    return t


def _seg_verificacao_py(t: str) -> str:
    """X2a: a `password=<name|attribute|call>` keyword argument of a credential-verification call is consumption, not
    storage. A quoted literal value is never credited (R1)."""
    for m in reversed(list(re.finditer(r"(?<=[(,])\s*(?P<k>password|passwd|senha|pwd)\s*=(?!=)\s*(?![rbuRBUfF]{0,2}[\"'])"
                                       r"(?=[A-Za-z_])", t, re.I))):
        if _SEG_VERIFICA.search(_seg_chamador(t, m.start("k"))):
            t = _seg_apagar(t, m.start("k"), m.end("k"))
    return t


def _seg_fecha(texto: str, abre: int) -> int:
    """Index after the bracket that closes the one at `abre` (any of `([{`; the end when unbalanced)."""
    nivel = 0
    for k in range(abre, len(texto)):
        if texto[k] in "([{":
            nivel += 1
        elif texto[k] in ")]}":
            nivel -= 1
            if nivel == 0:
                return k + 1
    return len(texto)


def _seg_auth_py(t: str) -> str:
    """S3 (python): an auth-header entry of `headers=`/`headers.update(`, `headers[...] =`, `auth=(u, X)`."""
    for m in _SEG_PY_HEADERS.finditer(t):
        abre = m.end() - 1
        fim = _seg_fecha(t, abre)
        for x in reversed(list(_SEG_PY_AUTH_ITEM.finditer(t, abre, fim))):
            t = _seg_apagar(t, x.start(), x.end())
    for x in reversed(list(_SEG_PY_AUTH_OUTROS.finditer(t))):
        t = _seg_apagar(t, x.start(), x.end())
    return t


def _seg_credito(sinks, contexto: _Contexto, i: int) -> bool:
    """C8 segredos credits: erase consumed/redacted spans of the sink statement, then no sink may match what is left."""
    t = contexto.logicas[i][0]
    if not any(p.search(t) for p in sinks):
        return False  # the line was flagged on another form of its text: not judged here
    if contexto.indice is not None:
        contexto.indice.gastar(len(sinks) // 4 + 1)
    ling = contexto.linguagem
    if ling == "python":
        t = _seg_verificacao_py(_seg_auth_py(t))
    elif ling == "go":
        t = _SEG_GO_AUTH.sub(lambda m: " " * len(m.group(0)), t)
        if _SEG_GO_REQ.search(t):
            t = _seg_requisicao_go(contexto, i, t)
    elif ling == "rust":
        t = _SEG_RS_AUTH.sub(lambda m: " " * len(m.group(0)), t)
    if ling in ("go", "rust") and "(" not in t:
        t = _seg_campo_redigido(contexto, i, t)
    if ling in _SEG_CONSUMIDOR:
        t = _seg_consumidor(contexto, i, t)
    if ling == "java" and "+" in t:
        t = _seg_tostring_redigido(contexto, i, t)
    return not any(_seg_casa(p, t) for p in sinks)


# --- Cycle 8, caminho lens: C4 (path profile), C11-C16 and the P2/P3/P8/P12 leftovers -------------------------------
# A path value at a line has a KIND, proven only from the analysed text:
#   "base"    a trusted directory: a proven literal constant (`_constante_literal`, so P4 and location constants apply
#             after the merge), a single top-level binding (`_base_constante`), a trusted struct/instance field, or a
#             top-level TS const built only from literals by path.resolve/join;
#   "caminho" a path proven inside a trusted base (containment guard with abort, or a join of a base with components);
#   "comp"    a relative name that cannot leave a directory (C14 guards, C4 path-profile regex, IsLocal, all-Normal
#             components, secure_filename, uuid, integer text, Rust `file_name()`/`enclosed_name()`);
#   "raiz"    Go `filepath.Clean("/" + x)`: only safe as a component of filepath.Join (absolute elsewhere);
#   "nome"    a basename (`os.path.basename`, `filepath.Base`, `path.basename`, `getName`): it may still be "..";
#   "param"   the helper's own raw parameter, never rebound. NOT trusted anywhere (integration: trusting it relies on
#             the callers, a closed-world credit); kept as a kind so the binding walk stops there.
# Anything else is "" and keeps the lens. Every scan is charged to the deterministic budget and memoized per file.

_C8_PROFUNDIDADE = 6
_C8_SEGURO = frozenset(("base", "caminho", "comp"))
_C8_UUID = re.compile(r"(?:uuid\.)?uuid4\(\)(?:\.hex)?|str\(\s*(?:uuid\.)?uuid4\(\)\s*\)|(?:crypto\.)?randomUUID\(\)|"
                      r"uuidv4\(\)|uuid\.New(?:String)?\(\)(?:\.String\(\))?|Uuid::new_v4\(\)(?:\.to_string\(\))?|"
                      r"UUID\.randomUUID\(\)(?:\.toString\(\))?")
_C8_TRANSPARENTE = frozenset("ok unwrap expect to_path_buf as_path clone into to_owned to_string toString as_ref display "
                             "to_str toFile unwrap_or_default as_os_str".split())
_C8_NORMALIZA = frozenset("canonicalize normalize toAbsolutePath toRealPath getCanonicalPath getCanonicalFile absolute "
                          "toPath".split())
_C8_PAI = frozenset("parent getParentFile getParent".split())
_C8_CAIXA = frozenset("lower upper toLowerCase toUpperCase to_ascii_lowercase to_lowercase to_uppercase".split())
# join-like calls: (regex on the callee, an absolute component replaces the base, Go rooted components allowed)
_C8_JUNCOES = {
    "python": ((r"os\.path\.join", True, False), (r"(?:pathlib\.)?(?:Pure|Posix)?Path", True, False)),
    "typescript": ((r"path\.(?:posix\.)?join", False, False), (r"path\.(?:posix\.)?resolve", True, False)),
    "go": ((r"filepath\.Join", False, True), (r"path\.Join", False, False)),
    "java": ((r"Paths\.get|Path\.of", False, False), (r"new\s+File", False, False)),
    "rust": (),
}
_C8_UNARIOS = {  # one-argument wrappers whose result keeps the argument's kind
    "python": r"os\.path\.(?:realpath|abspath|normpath)|(?:pathlib\.)?(?:Pure|Posix)?Path|str",
    "typescript": r"path\.(?:posix\.)?(?:resolve|normalize|join)|(?:fs\.|fsp\.)?(?:promises\.)?realpath(?:Sync)?|String",
    "go": r"filepath\.(?:Clean|Abs|EvalSymlinks|FromSlash)|path\.Clean",
    "java": r"Paths\.get|Path\.of|new\s+File|Objects\.requireNonNullElse|String\.valueOf|Files\.createDirector(?:y|ies)",
    "rust": r"(?:std::)?(?:fs::)?canonicalize|(?:std::)?(?:path::)?(?:Path::new|PathBuf::from)|(?:tokio::)?fs::canonicalize",
}
_C8_PAIS = {"python": r"os\.path\.dirname", "typescript": r"path\.dirname", "go": r"filepath\.Dir|path\.Dir",
            "java": r"$^", "rust": r"$^"}
_C8_BASENAME = {"python": r"os\.path\.basename", "typescript": r"path\.(?:posix\.)?basename", "go": r"filepath\.Base",
                "java": r"FilenameUtils\.getName", "rust": r"$^"}
_C8_SANEADOR = {"python": r"(?:werkzeug\.utils\.)?secure_filename", "typescript": r"$^", "go": r"$^", "java": r"$^",
                "rust": r"$^"}
# C13: archive readers that take a stream (never a path), and archive opens that take a path
_C8_LEITOR = re.compile(r"\btar\.NewReader\(|\bzip\.NewReader\(|\bnew\s+ZipInputStream\(|\.getNextEntry\(|\bZipEntry\b|"
                        r"\bZipArchive::new\(|\btar::Archive::new\(|\.by_index\(")
_C8_ABRE_ARQUIVO = re.compile(r"\b(?:zipfile\.ZipFile|tarfile\.open|tarfile\.TarFile|zip\.OpenReader)\(|"
                              r"\bnew\s+(?:ZipFile|JarFile)\(")
_C8_LIGACAO = re.compile(r"\bos\.(?:Symlink|Link|symlink|link)\(|\bcreateSymbolicLink\(|\bcreateLink\(|"
                         r"\b(?:unix::)?fs::(?:symlink|hard_link|soft_link)\(|\bsymlink(?:Sync)?\(|\bfs\.link(?:Sync)?\(|"
                         r"\.makelink\(|\bLinkname\b|\blinkname\b|\blink_name\(|\bgetLinkName\(")
_C8_UPLOAD_PY = re.compile(r"^\s*(?:request\.(?:FILES|files)\s*(?:\.get\(|\[)|io\.BytesIO\()")
_C8_PURO = frozenset(
    "join Join resolve normalize realpath abspath normpath canonicalize Path PurePath PosixPath get of File new from Clean "
    "Abs EvalSymlinks FromSlash toAbsolutePath toRealPath getCanonicalPath getCanonicalFile ok map_err unwrap expect "
    "to_owned to_string toString to_path_buf as_path clone getOriginalFilename getSubmittedFileName cleanPath "
    "requireNonNullElse file_name and_then to_str str String basename dirname Base Dir secure_filename getName "
    "getFileName toPath enclosed_name name unwrap_or_default into".split())
_C8_CHECAGEM = frozenset(
    "Rel relpath relative commonpath components all any matches starts_with startsWith startswith contains includes "
    "is_relative_to isAbsolute IsAbs IsLocal isabs test exec fullmatch match is_match MatchString matcher".split())


def _c8_ativo(contexto: _Contexto) -> bool:
    return contexto.lente is not None and contexto.lente.id == "caminho" and contexto.indice is not None


def _c8_memo(contexto: _Contexto, chave: tuple, calcular):
    if chave not in contexto._buscas:
        contexto._buscas[chave] = ""  # a cycle (a name defined from itself) resolves to unknown
        contexto._buscas[chave] = calcular()
    return contexto._buscas[chave]


def _c8_literal(texto: str) -> str | None:
    """Content of a plain string literal (Rust raw strings included), or None."""
    m = re.fullmatch(r"r?#?\"([^\"\\\n]*)\"#?|'([^'\\\n]*)'|\x60([^\x60$\\\n]*)\x60", texto.strip())
    return next((g for g in m.groups() if g is not None), None) if m else None


def _c8_tipo_literal(valor: str) -> str:
    """A literal as a path piece: "" when it climbs, "base" when absolute, else "comp" (a fixed relative piece)."""
    partes = re.split(r"[/\\]", valor)
    if ".." in partes:
        return ""
    return "base" if valor.startswith(("/", "\\")) or re.match(r"[A-Za-z]:", valor) else "comp"


def _c8_fecha(cego: str, abre: int) -> int:
    """Index just after the group opened at `abre` (len when unbalanced)."""
    nivel = 0
    for k in range(abre, len(cego)):
        if cego[k] in "([{":
            nivel += 1
        elif cego[k] in ")]}":
            nivel -= 1
            if nivel == 0:
                return k + 1
    return len(cego)


def _c8_args(texto: str, abre: int) -> list[str]:
    """Top-level arguments of the call whose '(' is at `abre` (string literals respected)."""
    cego = _cego(texto)
    fim = _c8_fecha(cego, abre)
    partes, k = [], abre + 1
    for parte in _argumentos(cego[abre:fim]):
        partes.append(texto[k:k + len(parte)])
        k += len(parte) + 1
    return [p for p in partes if p.strip()] if partes != [""] else []


def _c8_receptor(texto: str, ponto: int) -> int:
    """Start index of the receiver expression ending right before index `ponto` (names, `.`/`::` paths, balanced
    call or index groups, literals)."""
    cego, j = _cego(texto), ponto - 1
    while j >= 0 and cego[j] == " ":
        j -= 1
    while j >= 0:
        c = cego[j]
        if c in ")]":
            nivel = 0
            while j >= 0:
                nivel += cego[j] in ")]"
                nivel -= cego[j] in "(["
                if nivel == 0:
                    break
                j -= 1
            j -= 1
            continue
        if c.isalnum() or c in "_$.:!&":
            j -= 1
            continue
        if c in "\"'" and j > 0:
            ini = cego.rfind(c, 0, j)
            if ini < 0:
                break
            j = ini - 1
            continue
        break
    inicio = j + 1
    while inicio < ponto and cego[inicio] in "&. ":
        inicio += 1
    return inicio


_C8_MODULO = re.compile(
    r"(?:os(?:\.path)?|path(?:\.posix)?|filepath|fs(?:\.promises)?|fsp|io|strings|shutil|tarfile|zipfile|pathlib|"
    r"werkzeug(?:\.utils)?|url|urllib(?:\.parse)?|regexp|re|uuid|crypto|Paths|Path|Files|Objects|StringUtils|"
    r"FilenameUtils|String|Long|Integer|UUID|Pattern|fmt|http)")


def _c8_final(texto: str) -> tuple[str, str, list[str]] | None:
    """`texto` is (or ends with) a call: (receiver or "", callee name, arguments). A module/class qualifier is kept
    in the callee name (`os.path.join`, `Paths.get`); a value receiver is returned apart (`self.root`, `Path::new(x)`)."""
    t = texto.rstrip()
    cego = _cego(t)
    if not cego.endswith(")"):
        return None
    nivel, j = 0, len(cego) - 1
    while j >= 0:
        nivel += cego[j] == ")"
        nivel -= cego[j] == "("
        if nivel == 0:
            break
        j -= 1
    if j <= 0:
        return None
    antes = t[:j].rstrip()
    m = re.search(r"(?:\bnew\s+)?[A-Za-z_$][\w$]*(?:\s*::\s*[A-Za-z_$][\w$]*)*!?$", antes)
    if not m:
        return None
    nome, args = re.sub(r"\s+", " ", m.group(0)).rstrip("!"), _c8_args(t, j)
    prefixo = antes[:m.start()].rstrip()
    if not prefixo:
        return "", nome, args
    if not prefixo.endswith("."):
        return None
    receptor = prefixo[:-1].strip()
    if _C8_MODULO.fullmatch(receptor):
        return "", receptor + "." + nome, args
    if receptor[_c8_receptor(receptor, len(receptor)):] != receptor.lstrip("&*").strip():
        return None
    return receptor, nome, args


def _c8_expr(contexto: _Contexto, expr: str, k: int, prof: int = 0) -> str:
    """Kind of the expression `expr` read at line k (see the header of this block)."""
    if prof > _C8_PROFUNDIDADE:
        return ""
    ling = contexto.linguagem
    e = re.sub(r"^(?:\s*(?:await|try)\s+|\s*&\s*(?:mut\s+)?|\s*\*)+", "", expr).strip()
    e = re.sub(r"(?:\s*[?;])+$", "", e).strip()
    if not e:
        return ""
    if e.startswith("(") and _c8_fecha(_cego(e), 0) == len(e):
        return _c8_expr(contexto, e[1:-1], k, prof)
    valor = _c8_literal(e)
    if valor is not None:
        return _c8_tipo_literal(valor)
    if _NUMERICO.fullmatch(e) or _C8_UUID.fullmatch(e):
        return "comp"
    if re.fullmatch(r"(?:self\.|this\.)?[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*", e):
        return _c8_nome(contexto, e, k, prof + 1)
    formato = _c8_formato(contexto, e, k, prof)
    if formato is not None:
        return formato
    if ling == "python" and re.search(r"[^/]/[^/=]", _cego(e)):
        partes = _c8_partes(e, "/")
        if len(partes) > 1:
            return _c8_juntar(contexto, partes[0], partes[1:], k, prof, True, False)
    chamada = _c8_final(e)
    if chamada is None:
        return ""
    receptor, nome, args = chamada
    curto = re.split(r"\.|::", nome)[-1].strip()
    if receptor:
        if curto in _C8_TRANSPARENTE or curto in ("map_err", "unwrap_or_else") or (
                curto in ("and_then", "map") and len(args) == 1
                and re.fullmatch(r"\s*\|\s*(\w+)\s*\|\s*\1\s*\.\s*to_str\(\)\s*", args[0])):
            return _c8_expr(contexto, receptor, k, prof)
        if curto in _C8_CAIXA:
            return "comp" if _c8_expr(contexto, receptor, k, prof) == "comp" else ""
        if curto in _C8_NORMALIZA or curto in _C8_PAI or (curto == "resolve" and not args):
            tipo = _c8_expr(contexto, receptor, k, prof)
            return tipo if tipo in ("base", "caminho") else ""
        if curto in ("join", "resolve", "joinpath") and args:
            return _c8_juntar(contexto, receptor, args, k, prof, True, False)
        if ling == "rust" and curto == "enclosed_name" and not args:
            return "comp"
        if ling == "rust" and curto == "file_name" and not args and _c8_caminho_rust(contexto, receptor, k):
            return "comp"  # std::path::Path::file_name: None for "..", "/" and "."
        if ling == "java" and (curto == "getFileName" or (curto == "getName" and not args)):
            return "nome"
        return ""
    padroes = (_C8_SANEADOR[ling], _C8_BASENAME[ling], _C8_PAIS[ling], _C8_UNARIOS[ling])
    if re.fullmatch(padroes[0], nome) and len(args) == 1:
        return "comp"
    if re.fullmatch(padroes[1], nome) and len(args) == 1:
        return "nome"
    if re.fullmatch(padroes[2], nome) and len(args) == 1:
        tipo = _c8_expr(contexto, args[0], k, prof)
        return tipo if tipo in ("base", "caminho") else ""
    for padrao, sobrepoe, raiz in _C8_JUNCOES.get(ling, ()):
        if re.fullmatch(padrao, nome) and len(args) >= 2:
            return _c8_juntar(contexto, args[0], args[1:], k, prof, sobrepoe, raiz)
    if ling == "go" and re.fullmatch(r"(?:filepath|path)\.Clean", nome) and len(args) == 1:
        rooted = re.fullmatch(r"\s*(?:\"/\"|string\(\s*(?:filepath\.Separator|os\.PathSeparator)\s*\))\s*\+\s*[^+]+",
                              args[0])
        if rooted and nome.startswith("filepath"):
            return "raiz"
    if re.fullmatch(padroes[3], nome) and args:
        if ling == "java" and nome in ("Objects.requireNonNullElse", "Files.createDirectories", "Files.createDirectory"):
            return _c8_expr(contexto, args[0], k, prof)
        if len(args) == 1:
            tipo = _c8_expr(contexto, args[0], k, prof)
            return tipo if tipo in ("base", "caminho", "comp", "nome") else ""
        return ""
    if re.fullmatch(r"[a-z_]\w*", nome):
        return _c8_ajudante(contexto, nome, k, prof + 1)
    return ""


def _c8_caminho_rust(contexto: _Contexto, receptor: str, k: int) -> bool:
    """The receiver is a std::path value: `Path::new(..)`/`PathBuf::from(..)`, or a local bound to one (a request
    field's own `file_name()` is the client name, not a path component)."""
    construcao = r"\s*&?(?:std::path::)?(?:Path::new|PathBuf::from)\("
    if re.match(construcao, receptor):
        return True
    if not re.fullmatch(r"[a-z_]\w*", receptor):
        return False
    ini, _, proprio = _escopo(contexto, k)
    j = _ultima_atribuicao(contexto, receptor, ini, k) if proprio else None
    a = _ATRIBUICAO.match(contexto.logicas[j][0]) if j is not None and j != ini else None
    return bool(a and a.group("t") == receptor and re.match(construcao, contexto.logicas[j][0][a.end():]))


def _c8_partes(texto: str, separador: str) -> list[str]:
    """Top-level operands of a binary operator (literals and groups respected)."""
    cego, partes, nivel, inicio = _cego(texto), [], 0, 0
    for k, c in enumerate(cego):
        if c in "([{":
            nivel += 1
        elif c in ")]}":
            nivel -= 1
        elif c == separador and nivel == 0 and not cego.startswith(separador * 2, k) and (k == 0 or cego[k - 1] != separador):
            partes.append(texto[inicio:k])
            inicio = k + 1
    return [p.strip() for p in partes + [texto[inicio:]]]


def _c8_juntar(contexto: _Contexto, base: str, componentes: list[str], k: int, prof: int, sobrepoe: bool,
               raiz: bool) -> str:
    """A join of `base` with `componentes`: "caminho" when the base is trusted and no component can leave it."""
    tipo_base = _c8_expr(contexto, base, k, prof)
    if tipo_base not in ("base", "caminho"):  # integration: a raw parameter is no base (closed-world callers refused)
        return ""
    for c in componentes:
        valor = _c8_literal(c)
        if valor is not None:
            tipo = _c8_tipo_literal(valor)
            if tipo == "" or (tipo == "base" and sobrepoe):
                return ""
            continue
        tipo = _c8_expr(contexto, c, k, prof)
        if not (tipo == "comp" or (tipo == "raiz" and raiz)):
            return ""
    return "caminho"


def _c8_formato(contexto: _Contexto, e: str, k: int, prof: int) -> str | None:
    """C11a/C14: a string built from literals and safe pieces (f-string, template, format!, Sprintf, `+`). It is a
    single component when no literal holds a separator or "..", every piece is "comp"/"nome", and some literal
    character other than "." (or a uuid) is present, so the result is never "." or "..". None: not a format."""
    ling = contexto.linguagem
    pecas, literais = None, None
    m = re.fullmatch(r"[fF]([\"'])(.*)\1", e) if ling == "python" else None
    if m:
        literais = re.sub(r"\{[^{}]*\}", "\0", m.group(2)).split("\0")
        pecas = re.findall(r"\{([^{}!:]*)(?:![rsa])?(?::[^{}]*)?\}", m.group(2))
    m = re.fullmatch(r"\x60([^\x60]*)\x60", e) if ling == "typescript" else None
    if m:
        literais = re.sub(r"\$\{[^{}]*\}", "\0", m.group(1)).split("\0")
        pecas = re.findall(r"\$\{([^{}]*)\}", m.group(1))
    m = re.fullmatch(r"(?:format!|fmt\.Sprintf|String\.format)\(\s*\"([^\"\\]*)\"\s*,(.*)\)", e, re.S)
    if m:
        literais = re.split(r"\{\}|%s|%d|%v", m.group(1))
        pecas = [a for a in _argumentos("(" + m.group(2) + ")")]
        if len(literais) != len(pecas) + 1 or "{" in m.group(1).replace("{}", ""):
            return ""
    if pecas is None and "+" in _cego(e) and ling != "python":
        partes = _c8_partes(e, "+")
        if len(partes) < 2:
            return None
        literais, pecas = [], []
        for p in partes:
            valor = _c8_literal(p)
            (literais if valor is not None else pecas).append(valor if valor is not None else p)
    if pecas is None:
        return None
    texto_fixo = "".join(literais)
    if re.search(r"[/\\]|\.\.", texto_fixo):
        return ""
    tem_marca = bool(re.search(r"[^.]", texto_fixo))
    for p in pecas:
        if _C8_UUID.fullmatch(p.strip()):
            tem_marca = True
            continue
        tipo = _c8_expr(contexto, p, k, prof)
        if tipo not in ("comp", "nome"):
            return ""
    return "comp" if tem_marca or not pecas else ""


def _c8_base_nome(contexto: _Contexto, nome: str, k: int) -> bool:
    """A trusted directory name: a proven literal constant (P4/location constants via `_constante_literal`), a
    single top-level binding, a TS const of a literal-only path call, or a trusted field."""
    if re.fullmatch(r"[A-Za-z_]\w*", nome):
        if (_constante_literal(contexto, nome) or _base_constante(contexto, nome) or _constante_de_local(contexto, nome)
                or _base_de_config(contexto, nome)) and not _sombreado_ate(contexto, nome, k):
            return True  # integration: FA1 location constants and P4 env/config bases (`_LENTES_P4`) are bases too
        if contexto.linguagem == "typescript" and _c8_const_ts(contexto, nome):
            return True
        if contexto.linguagem == "java" and _c8_campo_java(contexto, nome):
            return True
        return False
    return _c8_campo(contexto, nome, k) or _base_de_config(contexto, nome)  # P4: a field only ever set from config


def _c8_const_ts(contexto: _Contexto, nome: str) -> bool:
    """TS: `const N = path.resolve|join(<literals / __dirname only>)` bound once at top level."""
    arquivo = _do_arquivo(contexto)
    ligacoes = [j for j, l in enumerate(arquivo.codigo) if _reatribui(l, nome)]
    if len(ligacoes) != 1 or arquivo._chave("funcao", ligacoes[0])[0] == "funcao":
        return False
    m = re.match(r"\s*(?:export\s+)?const\s+" + re.escape(nome) + r"\s*(?::\s*\w+\s*)?=\s*path\.(?:resolve|join)\((?P<a>[^()]*)\)"
                 r"\s*;?\s*$", arquivo.linhas[ligacoes[0]])
    return bool(m) and all(_c8_literal(a) is not None and _c8_tipo_literal(_c8_literal(a)) or a.strip() == "__dirname"
                           for a in _argumentos("(" + m.group("a") + ")"))


def _c8_campo_java(contexto: _Contexto, nome: str) -> bool:
    """Java: a `final` field initialized once from literals only (`Paths.get("/srv/x").toAbsolutePath().normalize()`,
    `new File("/opt/x")`)."""
    arquivo = _do_arquivo(contexto)
    ligacoes = [j for j, l in enumerate(arquivo.codigo) if _reatribui(l, nome)]
    if len(ligacoes) != 1 or arquivo._chave("funcao", ligacoes[0])[0] == "funcao":
        return False
    m = re.match(r"\s*(?:(?:private|public|protected|static|final)\s+)*final\s+(?:(?:static)\s+)?(?:Path|File|String)\s+"
                 + re.escape(nome) + r"\s*=\s*(?P<e>[^;]*);\s*$", arquivo.linhas[ligacoes[0]])
    if not m:
        return False
    e = m.group("e")
    return bool(re.fullmatch(r"(?:Paths\.get|Path\.of|new\s+File)\(\s*\"[^\"]*\"\s*\)(?:\.(?:toAbsolutePath|normalize|"
                             r"toRealPath|getCanonicalFile)\(\))*", e.strip())) and ".." not in e


def _c8_campo(contexto: _Contexto, campo: str, k: int) -> bool:
    """P2a/C12: a field of the current object used as a base (`self.root`, `this.root`, the Go method receiver's
    `s.Dir` / `h.Root`). Trusted when no analysed file writes it outside a constructor (`__init__`, `constructor`,
    `new`/`open`/`New*`; Rust/Go struct literals are definitions) and no definition reads a request source."""
    m = re.fullmatch(r"(?P<r>\w+)\.(?P<f>[A-Za-z_]\w*)", campo)
    if not m:
        return False
    if m.group("r") not in ("self", "this") and not (contexto.linguagem == "go" and m.group("r") == _c8_receptor_go(contexto, k)):
        return False
    return _c8_campo_info(contexto, m.group("f"))[0]


def _c8_receptor_go(contexto: _Contexto, k: int) -> str:
    """Name of the receiver of the Go method enclosing line k ("" when none)."""
    ini, _, proprio = _escopo(contexto, k)
    m = re.match(r"\s*func\s*\(\s*(?P<r>\w+)\s+\*?\w+", contexto.codigo[ini]) if proprio else None
    return m.group("r") if m else ""


_C8_TIPO_ANOTADO = re.compile(r"\s*(?:&|[A-Z]|(?:str|string|bool|int\w*|uint\w*|u8|u16|u32|u64|usize|i8|i16|i32|i64|"
                              r"isize|f32|f64|number|any|unknown|Option|Vec|Box|Arc|Rc|dyn|impl)\b)")


def _c8_campo_info(contexto: _Contexto, f: str) -> tuple[bool, bool]:
    """(trusted, normalized at every definition) for field `f` over the analysed files of the language.
    Integration round 3 (configuration-time base, same trust level as P4 operator config): every write is in a
    constructor (`__init__`, `constructor`, `new`/`open`/`init`/`from_*`, Go `New*`, a Java constructor; Rust/Go
    struct literals are definitions, Rust shorthand `Self { f }` included), no write reads a request source, and no
    VISIBLE construction site (constructor call, `new X(..)`, `X::new(..)`, struct literal) passes a request-derived
    value. Constructor parameters are then accepted as the origin. A field that is never written proves nothing."""
    ind, ling = contexto.indice, contexto.linguagem
    chave = ("c8_campo", contexto.lente.id, ling, f)  # integration: `fontes` depend on the lens (G-A: 3 lenses)
    if chave in ind._resumos:
        return ind._resumos[chave]
    ind._resumos[chave] = (False, False)
    fontes = dict(contexto.lente.fontes).get(ling, ())
    escrita = re.compile(r"\.\s*" + re.escape(f) + r"\s*(?:[-+*/%|&]|\?\?)?=(?![=>])")
    literal = re.compile(r"(?<![\w.$])" + re.escape(f) + r"\s*:(?!:)") if ling in ("rust", "go") else None
    curto = re.compile(r"(?:\bSelf|\b[A-Z]\w*)\s*\{(?:[^{}]*,)?\s*" + re.escape(f) + r"\s*(?=[,}])") \
        if ling == "rust" else None
    normaliza = re.compile(r"(?:canonicalize|realpath|resolve|Abs|EvalSymlinks|toRealPath|normalize|getCanonical\w+)\(")
    confiavel, normalizado, alguma, tipos = True, True, False, set()
    for c in sorted(ind.com_palavra(f)):
        if ind.arquivos[c][0] != ling:
            continue
        codigo, linhas = ind.codigo(c), ind.arquivos[c][1]
        ind.gastar(len(codigo) // 8 + 1)
        construtores = _c8_construtores(ind, c, ling)
        for j, linha in enumerate(codigo):
            sem = _sem_textos(linha)
            dono = next(((n, a) for n, a, b in construtores if a <= j <= b), None)
            definicao, w = None, escrita.search(sem)
            if w:
                definicao = _instrucao(linhas, j)[w.end():]
                if dono is None:
                    confiavel = False
            elif literal is not None and (d := literal.search(sem)) and not _C8_TIPO_ANOTADO.match(sem[d.end():]) \
                    and not re.match(r"\s*(?:pub\s+)?(?:fn|struct)\b", sem):
                definicao = linha[d.end():]
                tipo = re.search(r"([A-Z]\w*)\s*\{[^{}]*$", sem[:d.start()])
                if tipo and tipo.group(1) != "Self":
                    tipos.add(("literal", tipo.group(1)))
                if dono is None and _c8_requisicao(ind, c, j, definicao, fontes):
                    confiavel = False  # a struct literal outside a constructor is itself a construction site
            elif curto is not None and dono is not None and curto.search(sem):
                definicao = f
            if definicao is None:
                continue
            alguma = True
            if dono is not None:
                definicao = _c8_ligacao_no_construtor(codigo, linhas, definicao, dono[1], j)
                tipos.add(_c8_nome_de_construcao(ling, codigo, dono[0], dono[1]))
            if any(p.search(definicao) for p in fontes):
                confiavel = False
            if not normaliza.search(re.split(r",\s*\w+\s*:", definicao)[0]):
                normalizado = False
    if confiavel and alguma and _c8_construcao_com_requisicao(ind, ling, tipos - {None}, fontes):
        confiavel = False
    resultado = (confiavel and alguma, normalizado and alguma)
    ind._resumos[chave] = resultado
    return resultado


def _c8_classe(ling: str, codigo: list[str], a: int) -> str | None:
    """Name of the class (`class X`) or Rust `impl X` enclosing the function that starts at line a."""
    padrao = r"^\s*impl(?:<[^>]*>)?\s+(?:[\w:]+\s+for\s+)?([A-Z]\w*)" if ling == "rust" else \
        r"^\s*(?:export\s+)?(?:(?:public|private|protected|abstract|final|static|default)\s+)*class\s+([A-Za-z_]\w*)"
    for k in range(a, -1, -1):
        m = re.match(padrao, codigo[k])
        if m:
            return m.group(1)
    return None


def _c8_construtor(ling: str, codigo: list[str], n: str, a: int) -> bool:
    if n in ("__init__", "constructor", "new", "open", "init") or n.startswith("from_") or re.match(r"New[A-Z]", n):
        return True
    return ling == "java" and n == _c8_classe(ling, codigo, a)


_C8_DEF_JAVA = (re.compile(r"^(\s*)(?:(?:public|protected|private)\s+)?([A-Z]\w*)\s*\([^)\n]*\)\s*(?:throws[^{\n]*)?\{"),)


def _c8_construtores(ind, c: str, ling: str) -> list[tuple[str, int, int]]:
    """Constructors of file c, found with the definition patterns directly: `ind.funcoes` drops reserved names
    (`__init__`, `new`, `init`), so k8 never saw Python or Rust constructors (integration round 3)."""
    chave = ("c8_construtores", c)
    if chave not in ind._resumos:
        codigo, achadas = ind.codigo(c), []
        ind.gastar(len(codigo) // 8 + 1)
        for i, linha in enumerate(codigo):
            for padrao in _DEFINICOES.get(ling, _C8_DEF_JAVA if ling == "java" else ()):
                m = padrao.match(linha)
                if m and _c8_construtor(ling, codigo, m.group(2), i):
                    fim = _fim_python(codigo, i, len(m.group(1))) if ling == "python" else _fim_chaves(codigo, i)
                    achadas.append((m.group(2), i, fim))
                    break
        ind._resumos[chave] = achadas
    return ind._resumos[chave]


def _c8_nome_de_construcao(ling: str, codigo: list[str], n: str, a: int) -> tuple[str, str] | None:
    """How the constructor is called from outside: ("funcao", NewX) for Go, ("classe", X) otherwise."""
    if ling == "go":
        return ("funcao", n)
    classe = _c8_classe(ling, codigo, a)
    return ("classe", classe) if classe else None


def _c8_ligacao_no_construtor(codigo: list[str], linhas: list[str], definicao: str, a: int, j: int) -> str:
    """A written bare local (`Root: abs`, `Self { root }`) is read through its last binding in the constructor."""
    m = re.match(r"\s*([A-Za-z_]\w*)\s*(?:[,;})]|$)", definicao)
    if not m:
        return definicao
    for k in range(j - 1, a - 1, -1):
        b = re.match(r"\s*(?:let\s+(?:mut\s+)?|const\s+|var\s+)?" + re.escape(m.group(1))
                     + r"\b(?:\s*,\s*\w+)*\s*(?::\s*[^=\n]{1,60})?:?=(?!=)", codigo[k])
        if b:
            return _instrucao(linhas, k)[b.end():]
    return definicao


def _c8_requisicao(ind, c: str, j: int, texto: str, fontes) -> bool:
    """`texto` (arguments at line j of file c) reads a request source, directly or through a name bound from one in
    the enclosing function."""
    if any(p.search(texto) for p in fontes):
        return True
    ini, fim = next(((a, b) for _, a, b in ind.funcoes(c) if a <= j <= b), (0, j))
    codigo, linhas = ind.codigo(c), ind.arquivos[c][1]
    for nome in set(re.findall(r"(?<![\w.$])([a-z_]\w*)\b(?!\s*\()", _TEXTOS.sub('""', texto))):
        for k in range(ini, min(fim, j) + 1):
            if _reatribui(codigo[k], nome) and any(p.search(_instrucao(linhas, k)) for p in fontes):
                return True
    return False


def _c8_construcao_com_requisicao(ind, ling: str, tipos: set, fontes) -> bool:
    """Some visible construction site of the field's owner passes a request-derived value."""
    padroes = []
    for forma, nome in tipos:
        n = re.escape(nome)
        if forma == "funcao":
            padroes.append(r"(?<![\w.])" + n + r"\(")
        elif forma == "literal":
            padroes.append(r"(?<![\w.])" + n + r"\s*\{")
        elif ling == "python":
            padroes.append(r"(?<![\w.])" + n + r"\(")
        elif ling == "rust":
            padroes.append(r"(?<![\w.])" + n + r"::(?:new|open|init|from_\w+)\s*\(|(?<![\w.])" + n + r"\s*\{")
        else:
            padroes.append(r"\bnew\s+" + n + r"\s*\(")
    if not padroes:
        return False
    sitio = re.compile("|".join(padroes))
    for c, (l, linhas) in sorted(ind.arquivos.items()):
        if l != ling or not any(nome in "\n".join(linhas) for _, nome in tipos):
            continue
        codigo = ind.codigo(c)
        ind.gastar(len(codigo) // 8 + 1)
        for j, linha in enumerate(codigo):
            for m in sitio.finditer(_sem_textos(linha)):
                if _c8_requisicao(ind, c, j, _instrucao(linhas, j)[m.end():], fontes):
                    return True
    return False


def _c8_nome(contexto: _Contexto, nome: str, k: int, prof: int = 0) -> str:
    """Kind of the name `nome` as read at line k."""
    if prof > _C8_PROFUNDIDADE:
        return ""
    return _c8_memo(contexto, ("c8_nome", nome, k), lambda: _c8_nome_calc(contexto, nome, k, prof))


def _c8_nome_calc(contexto: _Contexto, nome: str, k: int, prof: int) -> str:
    if _c8_base_nome(contexto, nome, k):
        return "base"
    if "." in nome and not nome.startswith(("self.", "this.")):
        return ""
    ini, fim, proprio = _escopo(contexto, k)
    if not proprio:
        return ""
    contexto.indice.gastar((k - ini) // 8 + 1)
    ultima = _ultima_atribuicao(contexto, nome, ini, k)
    if ultima == ini:
        ultima = None  # the function header itself (a parameter list)
    padrao = _c8_padrao(contexto, nome, ini, k)
    if padrao is not None and (ultima is None or padrao > ultima):
        ultima = padrao
    guarda = _c8_guardas(contexto, nome, k, ultima)
    if guarda in ("caminho", "comp"):
        return guarda
    if _c8_positivo(contexto, nome, k, ultima):
        return "caminho"
    if ultima is None:
        return "param" if _c8_parametro(contexto, nome, ini, fim) else ""
    tipo = _c8_ligacao(contexto, nome, ultima, k, prof)
    if tipo == "nome" and guarda == "pontos":
        return "comp"
    return tipo if tipo != "param" else ""


def _c8_padrao(contexto: _Contexto, nome: str, ini: int, k: int) -> int | None:
    """Rust: the last line before k (in the function) that binds `nome` in an option/result pattern: `let Some(n) =
    .. else`, `if let Some(n) =`, `while let Some(n) =`, or a match arm `Some(n) =>` (P2d)."""
    if contexto.linguagem != "rust":
        return None
    n = re.escape(nome)
    padrao = re.compile(r"\b(?:let|if\s+let|while\s+let)\s+(?:Some|Ok)\(\s*(?:mut\s+)?" + n + r"\s*\)\s*=(?!=)|"
                        r"^\s*(?:Some|Ok)\(\s*(?:mut\s+)?" + n + r"\s*\)\s*=>")
    for j in range(k - 1, ini, -1):
        if padrao.search(contexto.codigo[j]):
            linha = contexto.codigo[j]
            if re.search(r"\b(?:if|while)\s+let\b", linha) and not _c8_no_ramo_verdadeiro(contexto, j, k):
                return None
            return j
    return None


def _c8_fim_anonima(codigo: list[str], i: int, inicio: int) -> int:
    """Last line of an anonymous function whose header starts at column `inicio` of line i. Braces before the
    header on that line (`}, async (req, res) => {` closing an options object) are not counted (cycle-8 fix: the
    callback used to end on its own header line)."""
    if not codigo[i][:inicio].strip().startswith("}"):
        return _fim_chaves(codigo, i)
    profundidade, abriu = 0, False
    for k in range(i, min(len(codigo), i + 2000)):
        texto = codigo[k][inicio:] if k == i else codigo[k]
        profundidade += texto.count("{") - texto.count("}")
        abriu = abriu or "{" in texto
        if abriu and profundidade <= 0:
            return k
    return len(codigo) - 1 if abriu else i


def _c8_ligacoes(contexto: _Contexto, nome: str) -> list[int]:
    """Lines of the file view that (re)bind `nome` (the `_base_constante` scan), computed once per file view and
    name: once more sinks are credited, every later sink of a large file asked for the same whole-file scan."""
    memo = contexto.__dict__.setdefault("_c8_ligacoes", {})
    if nome not in memo:
        codigo = contexto.codigo
        if contexto.indice is not None:
            contexto.indice.gastar(len(codigo) // 8 + 1)
        memo[nome] = [j for j in range(len(codigo)) if _reatribui(codigo[j], nome)]
    return memo[nome]


def _c8_parametro(contexto: _Contexto, nome: str, ini: int, fim: int) -> bool:
    """`nome` is a parameter of the function starting at ini and is never rebound in it."""
    cabeca = " ".join(contexto.codigo[ini:min(ini + 6, fim + 1)])
    cabeca = cabeca[:cabeca.find("{")] if "{" in cabeca else cabeca
    if contexto.linguagem == "python":  # integration: the header ends at `):` (the body's calls are no parameters)
        fim_cabeca = re.search(r"\)\s*(?:->[^:\n]*)?:", cabeca)
        cabeca = cabeca[:fim_cabeca.start() + 1] if fim_cabeca else cabeca
    if not re.search(r"[(,]\s*(?:mut\s+)?" + re.escape(nome) + r"\s*(?::|\s+[\w*&\[\]]|,|\))", cabeca):
        return False
    return not any(_reatribui(contexto.codigo[j], nome) for j in range(ini + 1, fim + 1))


def _c8_ligacao(contexto: _Contexto, nome: str, j: int, k: int, prof: int) -> str:
    """Kind given by the binding of `nome` at line j, valid at line k."""
    codigo = contexto.codigo
    linha = contexto.logicas[j][0]
    n = re.escape(nome)
    # Rust `let Some(n) = E else { exit }`, `if let Some(n) = E {`, `while let`, and match arms `Some(n) =>` (P2d)
    m = re.match(r"\s*(?:let|if\s+let|while\s+let)\s+(?:Some|Ok)\(\s*(?:mut\s+)?" + n + r"\s*\)\s*=\s*(?P<e>.+?)\s*(?:else\s*\{.*|\{.*)?$",
                 linha)
    if m and contexto.linguagem == "rust":
        return _c8_opcao(contexto, m.group("e"), j, prof)
    m = re.match(r"\s*(?:Some|Ok)\(\s*" + n + r"\s*\)\s*=>", linha)
    if m and contexto.linguagem == "rust":
        cabeca = next((x for x in range(j - 1, max(-1, j - 30), -1) if re.match(r"\s*match\b", codigo[x])), None)
        if cabeca is None:
            return ""
        e = re.match(r"\s*match\s+(?P<e>.+?)\s*\{\s*$", contexto.logicas[cabeca][0])
        return _c8_opcao(contexto, e.group("e"), cabeca, prof) if e else ""
    if not _c8_domina(contexto, j, k):
        return ""
    a = _ATRIBUICAO.match(linha)
    if not a or a.group("t") != nome or re.match(r"\s*(?:for|try|using|while|if)\b", linha):
        return ""
    rhs = _instrucao(contexto.linhas, j)[a.end():] if contexto.logicas[j][1] == j else linha[a.end():]
    if re.match(r"\s*[,)]", rhs):
        return ""
    if contexto.linguagem == "go" and re.match(r"\s*(?:" + n + r")\s*,\s*\w+\s*:?=", linha[len(re.match(r"\s*", linha).group(0)):]):
        pass  # `v, err := h(..)`: the value is the first result
    return _c8_expr(contexto, rhs, j, prof)


def _c8_opcao(contexto: _Contexto, e: str, j: int, prof: int) -> str:
    """The value inside `Some(..)`/`Ok(..)` of the option-returning expression `e`."""
    e = re.sub(r"\.(?:ok|cloned|as_deref)\(\)\s*$", "", e.strip())
    return _c8_expr(contexto, e, j, prof)


def _c8_domina(contexto: _Contexto, j: int, k: int) -> bool:
    """Line j (a statement or an `if` whose body ends before k) is on every path to line k in the same function:
    top level of the function or of the innermost loop, or the same block by indentation (multi-line loop headers
    included)."""
    if not _depois_do_if(contexto, j, k):
        return False
    if _no_topo(contexto, j, k) or _no_topo_laco(contexto, j, k):
        return True
    ini, _, proprio = _escopo(contexto, k)
    return proprio and ini < j < k and _domina(contexto, j, k) and _escopo(contexto, j)[:2] == _escopo(contexto, k)[:2]


def _c8_saida(contexto: _Contexto, g: int, k: int) -> bool:
    """The `if` at g always leaves: return/raise/throw..., or `continue` in the loop that encloses line k."""
    if _saida(contexto, g):
        return True
    if not _no_topo_laco(contexto, g, k):
        return False
    corpo = _corpo_na_linha(_sem_textos(contexto.codigo[g]), contexto.linguagem == "python")
    texto = (corpo or "").strip().strip("{}").strip().rstrip(";").strip()
    if not texto:
        fim = _fim_do_if(contexto, g)
        texto = " ".join(_sem_textos(contexto.codigo[x]).strip() for x in range(g + 1, fim + 1)).strip().strip("{}")
        texto = texto.strip().rstrip(";").strip()
    return texto == "continue"


def _c8_guardas(contexto: _Contexto, nome: str, k: int, ultima: int | None) -> str:
    """Strongest kind proven for `nome` at line k by a dominating `if` that always exits, after its last binding:
    "caminho" (containment), "comp" (single-component checks), "pontos" (rejects "", "." and "..") or ""."""
    ini, _, proprio = _escopo(contexto, k)
    if not proprio:
        return ""
    codigo, achado = contexto.codigo, ""
    for g in range(k - 1, (ultima if ultima is not None else ini), -1):
        if not _IF_SIMPLES.match(codigo[g]) or not _c8_domina(contexto, g, k):
            continue
        if not _c8_saida(contexto, g, k):
            continue
        if _guarda_da_lente(contexto, nome, g, ultima):
            return "caminho"
        tipo = _c8_condicao(contexto, nome, g, ultima)
        if tipo in ("caminho", "comp"):
            return tipo
        achado = achado or tipo
    return achado


def _c8_condicao(contexto: _Contexto, nome: str, g: int, ultima: int | None) -> str:
    """Kind proven for `nome` when the condition of the `if` at g is false (extra disjuncts only narrow)."""
    condicao = _condicao(contexto, g)
    if condicao is None:
        return ""
    ling = contexto.linguagem
    condicao = condicao.strip()
    while condicao.startswith("(") and _c8_fecha(_cego(condicao), 0) == len(condicao):
        condicao = condicao[1:-1].strip()
    partes = _disjuntos(condicao, ling)
    if not partes or any(_ATRIBUI_EM.search(_sem_textos(p).replace("!==", "").replace("!=", "").replace("===", "")
                                            .replace("==", "").replace(">=", "").replace("<=", "")) for p in partes):
        return ""
    if any(_CONJUNCAO.search(_sem_textos(p)) for p in partes) and len(partes) == 1:
        return ""
    if _c8_rel_go(contexto, nome, partes, g, ultima):
        return "caminho"
    if _c8_commonpath(contexto, nome, partes, ultima):
        return "caminho"
    n = re.escape(nome)
    rejeita = set()
    for p in partes:
        p = p.strip()
        if _c8_regex_guarda(contexto, nome, p):
            return "comp"
        if _c8_normal_guarda(contexto, nome, p, g, ultima):
            return "comp"
        if ling == "go" and re.fullmatch(r"!\s*filepath\.IsLocal\(\s*" + n + r"\s*\)", p):
            return "comp"
        alvo = r"(?:" + n + r")"
        texto = r"(?:\"(?P<a>[^\"\n]*)\"|'(?P<b>[^'\n]*)'|(?P<c>std::path::MAIN_SEPARATOR|File\.separator|path\.sep|os\.sep))"
        m = (re.fullmatch(alvo + r"(?:\.to_string_lossy\(\))?\.(?:contains|includes|indexOf|find)\(\s*" + texto
                          + r"\s*\)(?:\s*(?:>=\s*0|!==?\s*-1|\.is_some\(\)))?", p)
             or re.fullmatch(texto + r"\s+in\s+" + alvo, p)
             or re.fullmatch(r"strings\.Contains(?:Rune|Any)?\(\s*" + alvo + r"\s*,\s*" + texto + r"\s*\)", p))
        if m:
            x = m.group("a") if m.group("a") is not None else m.group("b") if m.group("b") is not None else "/"
            x = x.replace("\\\\", "\\")
            if ".." in x:
                rejeita.add("..")
            if "/" in x:
                rejeita.add("/")
            if "\\" in x:
                rejeita.add("\\")
            continue
        m = re.fullmatch(alvo + r"\s+in\s+[\[({](?P<l>[^\])}\n]*)[\])}]", p) if ling == "python" else None
        if m:
            itens = {_c8_literal(x.strip()) for x in m.group("l").split(",") if x.strip()}
            if {"..", "."} <= itens and "" in itens:
                rejeita.add("pontos")
            continue
        if re.fullmatch(r"(?:not\s+|!\s*)" + alvo, p):
            rejeita.add("vazio")
    if {"..", "/"} <= rejeita and ("\\" in rejeita or _c8_limpo(contexto, nome, ultima)):
        return "comp"
    return "pontos" if "pontos" in rejeita else ""


def _c8_limpo(contexto: _Contexto, nome: str, ultima: int | None) -> bool:
    """Java: the value is bound from `StringUtils.cleanPath(..)` (it turns "\\" into "/"), so rejecting "/" covers
    "\\" too."""
    return ultima is not None and contexto.linguagem == "java" and re.search(
        r"\b" + re.escape(nome) + r"\s*=\s*(?:org\.springframework\.util\.)?StringUtils\.cleanPath\(",
        contexto.logicas[ultima][0]) is not None


def _c8_rel_go(contexto: _Contexto, nome: str, partes: list[str], g: int, ultima: int | None) -> bool:
    """P2b: `rel, err := filepath.Rel(B, v)` after v's last binding (a Join/Clean), B trusted, and the exit condition
    holds `err != nil` plus `rel == ".."` with `HasPrefix(rel, ".."+sep)` (or "../"), or `HasPrefix(rel, "..")`, or
    `!filepath.IsLocal(rel)`."""
    if contexto.linguagem != "go" or ultima is None or not re.search(r"filepath\.(?:Join|Clean|Abs)\(",
                                                                      contexto.logicas[ultima][0]):
        return False
    ini, _, _ = _escopo(contexto, g)
    for j in range(g - 1, ultima, -1):
        m = re.match(r"\s*(?P<r>\w+)\s*,\s*(?P<e>\w+)\s*:?=\s*filepath\.Rel\(\s*(?P<b>[\w.]+)\s*,\s*" + re.escape(nome)
                     + r"\s*\)\s*;?\s*$", contexto.codigo[j])
        if not m:
            continue
        if not _no_topo(contexto, j, g) and not _no_topo_laco(contexto, j, g):
            return False
        r, e = re.escape(m.group("r")), re.escape(m.group("e"))
        if any(_reatribui(contexto.codigo[x], m.group("r")) or _reatribui(contexto.codigo[x], nome)
               for x in range(j + 1, g)):
            return False
        if _c8_nome(contexto, m.group("b"), j) not in ("base", "caminho"):
            return False
        txt = [re.sub(r"\s+", "", p) for p in partes]
        erro = any(re.fullmatch(e + r"!=nil", p) for p in txt)
        igual = any(re.fullmatch(r + r'==\"\.\."|\"\.\."==' + r, p) for p in txt)
        sep = any(re.fullmatch(r"strings\.HasPrefix\(" + r + r',\"\.\."\+string\((?:filepath\.Separator|os\.PathSeparator)\)\)', p)
                  or re.fullmatch(r"strings\.HasPrefix\(" + r + r',\"\.\./\"\)', p) for p in txt)
        pontos = any(re.fullmatch(r"strings\.HasPrefix\(" + r + r',\"\.\."\)', p) for p in txt)
        local = any(re.fullmatch(r"!filepath\.IsLocal\(" + r + r"\)", p) for p in txt)
        return (erro and ((igual and sep) or pontos)) or local
    return False


def _c8_commonpath(contexto: _Contexto, nome: str, partes: list[str], ultima: int | None) -> bool:
    """Python `os.path.commonpath([B, v]) != B` with v normalized and B a trusted, normalized base (a local too)."""
    if contexto.linguagem != "python" or ultima is None or not _normalizado(contexto, ultima):
        return False
    v = re.escape(nome)
    for p in partes:
        m = re.fullmatch(r"os\.path\.commonpath\(\s*[\[(]\s*(?:" + v + r"\s*,\s*(?P<a>[\w.]+)|(?P<b>[\w.]+)\s*,\s*" + v
                         + r")\s*[\])]\s*\)\s*!=\s*(?P<c>[\w.]+)", p.strip())
        if not m:
            continue
        base = m.group("a") or m.group("b")
        if base != m.group("c"):
            continue
        if _c8_nome(contexto, base, ultima) in ("base", "caminho") and _c8_base_normalizada(contexto, base, ultima):
            return True
    return False


def _c8_base_normalizada(contexto: _Contexto, base: str, k: int) -> bool:
    """The base is normalized where it is defined: a local bound from a normalization call, a field normalized at
    every definition, or a literal constant without "." / ".." segments."""
    if re.fullmatch(r"(?:self|this|\w+)\.\w+", base):
        return _c8_campo(contexto, base, k) and _c8_campo_info(contexto, base.split(".")[-1])[1]
    if _constante_literal(contexto, base):
        valor = _valor_literal(contexto, base)
        return valor is not None and not re.search(r"(?:^|[/\\])\.\.?(?:[/\\]|$)", valor)
    ini, _, proprio = _escopo(contexto, k)
    j = _ultima_atribuicao(contexto, base, ini, k + 1) if proprio else None
    if j is None:
        arquivo = _do_arquivo(contexto)
        ligacoes = [x for x, l in enumerate(arquivo.codigo) if _reatribui(l, base)]
        return len(ligacoes) == 1 and bool(_NORMALIZA[contexto.linguagem].search(arquivo.logicas[ligacoes[0]][0])) \
            if contexto.linguagem in _NORMALIZA else False
    return bool(_NORMALIZA.get(contexto.linguagem) and _NORMALIZA[contexto.linguagem].search(contexto.logicas[j][0]))


def _c8_regex_guarda(contexto: _Contexto, nome: str, p: str) -> bool:
    """C4 (path profile): a negated full match of `nome` against a literal or constant regex whose language is a
    subset of [A-Za-z0-9_.-] and rejects "", "." and ".."."""
    n, ling = re.escape(nome), contexto.linguagem
    formas = {
        "typescript": (r"!\s*(?P<r>[A-Za-z_$][\w$]*|/[^\n]+/[a-z]*)\.test\(\s*" + n + r"\s*\)",
                       r"(?P<r>[A-Za-z_$][\w$]*|/[^\n]+/[a-z]*)\.exec\(\s*" + n + r"\s*\)\s*===?\s*null",
                       r"!\s*(?P<r>[A-Za-z_$][\w$]*|/[^\n]+/[a-z]*)\.exec\(\s*" + n + r"\s*\)",
                       r"!\s*" + n + r"\.match\(\s*(?P<r>[A-Za-z_$][\w$]*|/[^\n]+/[a-z]*)\s*\)"),
        "go": (r"!\s*(?P<r>[A-Za-z_]\w*)\.MatchString\(\s*" + n + r"\s*\)",),
        "rust": (r"!\s*(?P<r>[A-Za-z_]\w*)\.is_match\(\s*&?" + n + r"(?:\.as_str\(\))?\s*\)",),
        "java": (r"!\s*" + n + r"\.matches\(\s*(?P<r>\"(?:[^\"\\]|\\.)*\"|[A-Z_][A-Z0-9_]*)\s*\)",
                 r"!\s*(?P<r>[A-Z_][A-Z0-9_]*)\.matcher\(\s*" + n + r"\s*\)\.matches\(\)"),
        "python": (r"not\s+re\.(?P<f>fullmatch|match)\(\s*(?P<r>[rR]?\"[^\"\n]*\"|[rR]?'[^'\n]*'|[A-Z_][A-Z0-9_]*)\s*,\s*"
                   + n + r"\s*\)",
                   r"not\s+(?P<r>[A-Z_][A-Z0-9_]*)\.(?P<f>fullmatch|match)\(\s*" + n + r"\s*\)",
                   r"re\.(?P<f>fullmatch|match)\(\s*(?P<r>[rR]?\"[^\"\n]*\"|[rR]?'[^'\n]*'|[A-Z_][A-Z0-9_]*)\s*,\s*" + n
                   + r"\s*\)\s+is\s+None",
                   r"(?P<r>[A-Z_][A-Z0-9_]*)\.(?P<f>fullmatch|match)\(\s*" + n + r"\s*\)\s+is\s+None"),
    }
    for forma in formas.get(ling, ()):
        m = re.fullmatch(forma, p.strip())
        if not m:
            continue
        cheio = ling == "java" or m.groupdict().get("f") == "fullmatch"
        fonte = _c8_regex_fonte(contexto, m.group("r"))
        if fonte is not None and _c8_perfil_caminho(fonte[0], fonte[1], cheio):
            return True
    return False


def _c8_regex_fonte(contexto: _Contexto, r: str) -> tuple[str, str] | None:
    """(pattern text, flags) of an inline regex literal or of a constant bound once at top level to one."""
    ling = contexto.linguagem
    m = re.fullmatch(r"/(?P<p>(?:[^/\\\n]|\\.)+)/(?P<f>[a-z]*)", r)
    if m:
        return m.group("p"), m.group("f")
    valor = _c8_literal(r[1:] if r[:1] in "rR" and ling == "python" else r)
    if valor is not None:
        return (valor.replace("\\\\", "\\") if ling == "java" else valor), ""
    if not re.fullmatch(r"[A-Za-z_$][\w$]*", r):
        return None
    arquivo = _do_arquivo(contexto)
    ligacoes = [j for j, l in enumerate(arquivo.codigo) if _reatribui(l, r)]
    if len(ligacoes) != 1 or arquivo._chave("funcao", ligacoes[0])[0] == "funcao":
        return None
    texto = _instrucao(arquivo.linhas, ligacoes[0])
    m = re.search(r"=\s*/(?P<p>(?:[^/\\\n]|\\.)+)/(?P<f>[a-z]*)\s*;?\s*$", texto) if ling == "typescript" else None
    if m:
        return m.group("p"), m.group("f")
    m = re.search(r"(?:re\.compile|regexp\.MustCompile|Regex::new|Pattern\.compile)\(\s*(?P<q>[rR]?\"(?:[^\"\\\n]|\\.)*\"|"
                  r"[rR]?'(?:[^'\\\n]|\\.)*'|r#?\"[^\"\n]*\"#?|\x60[^\x60\n]*\x60)\s*(?P<resto>[,)])", texto)
    if not m or (m.group("resto") == "," and ling in ("python", "java")):
        return None  # flags (re.M, Pattern.MULTILINE, ...) are not read: fail open
    q = m.group("q")
    if ling == "java":
        return q[1:-1].replace("\\\\", "\\"), ""
    if ling == "go" and q.startswith('"'):
        return q[1:-1].replace("\\\\", "\\"), ""
    return re.sub(r"^[rR]?#?[\"'\x60]|[\"'\x60]#?$", "", q), ""


def _c8_perfil_caminho(padrao: str, flags: str, cheio: bool) -> bool:
    """C4 path profile: anchored at both ends (no multiline flag), no top-level `|`, no wildcard / negated class /
    broad escape, alphabet within [A-Za-z0-9_.-], and "", "." and ".." all rejected."""
    if "m" in flags or "(?m" in padrao or "(?s" in padrao:
        return False
    corpo = padrao
    if not cheio:
        if not (corpo.startswith(("^", "\\A")) and re.search(r"(?<!\\)(?:\$|\\z|\\Z)$", corpo)):
            return False
    corpo = re.sub(r"^(?:\^|\\A)", "", corpo)
    corpo = re.sub(r"(?<!\\)(?:\$|\\z|\\Z)$", "", corpo)
    nivel, k, classe = 0, 0, False
    while k < len(corpo):
        c = corpo[k]
        if c == "\\":
            esc = corpo[k + 1:k + 2]
            if esc not in ("d", "w", ".", "-", "_") and not esc.isalnum() or esc in ("s", "S", "W", "D", "p", "P", "b",
                                                                                    "B", "n", "r", "t", "x", "u"):
                if esc not in ("d", "w"):
                    return False
            k += 2
            continue
        if classe:
            if c == "]":
                classe = False
            elif c == "^" and corpo[k - 1] == "[":
                return False
            elif not (c.isascii() and (c.isalnum() or c in "_.-")):
                return False
        elif c == "[":
            classe = True
        elif c == "(":
            nivel += 1
            if corpo[k + 1:k + 3] == "?:":
                k += 3
                continue
            if corpo[k + 1:k + 2] == "?":
                return False
        elif c == ")":
            nivel -= 1
        elif c == "|" and nivel == 0:
            return False
        elif c == ".":
            return False
        elif c in "*+?{},":
            pass
        elif not (c.isascii() and (c.isalnum() or c in "_-")):
            return False
        k += 1
    try:
        compilado = re.compile(corpo)
    except (re.error, OverflowError, RecursionError):
        return False
    return not any(compilado.fullmatch(x) for x in ("", ".", ".."))


def _c8_normal_guarda(contexto: _Contexto, nome: str, p: str, g: int, ultima: int | None) -> bool:
    """Rust: `!v.components().all(|c| matches!(c, Component::Normal(_)))`, or a flag bound once (after v's last
    binding) to that check and negated here; also `v.components().any(|c| matches!(c, ParentDir | RootDir |
    Prefix(_)))` (or its flag) used positively."""
    if contexto.linguagem != "rust":
        return False
    n = re.escape(nome)
    todos = (r"(?:std::path::)?Component::Normal\(\s*_\s*\)")
    forma_all = n + r"\s*\.\s*components\(\)\s*\.\s*all\(\s*\|\s*(?P<c>\w+)\s*\|\s*matches!\(\s*(?P=c)\s*,\s*" + todos + r"\s*\)\s*\)"
    forma_any = (n + r"\s*\.\s*components\(\)\s*\.\s*any\(\s*\|\s*(?P<c>\w+)\s*\|\s*matches!\(\s*(?P=c)\s*,\s*(?P<l>[^()]*(?:\([^()]*\)[^()]*)*)\)\s*\)")

    def any_ok(m) -> bool:
        itens = {re.sub(r"\s+|std::path::|Component::|\(\s*_\s*\)", "", x) for x in m.group("l").split("|")}
        return {"ParentDir", "RootDir", "Prefix"} <= itens

    p = p.strip()
    if re.fullmatch(r"!\s*" + forma_all, p):
        return True
    m = re.fullmatch(forma_any, p)
    if m and any_ok(m):
        return True
    flag = re.fullmatch(r"(?P<neg>!\s*)?(?P<f>[a-z_]\w*)", p)
    if not flag:
        return False
    ini, _, _ = _escopo(contexto, g)
    for j in range(g - 1, (ultima if ultima is not None else ini), -1):
        if not _reatribui(contexto.codigo[j], flag.group("f")):
            continue
        if not (_no_topo(contexto, j, g) or _no_topo_laco(contexto, j, g)):
            return False
        texto = re.sub(r"\s+", " ", contexto.logicas[j][0])
        a = re.fullmatch(r"\s*let\s+" + re.escape(flag.group("f")) + r"\s*(?::\s*bool\s*)?=\s*(?P<e>.+?)\s*;\s*", texto)
        if not a:
            return False
        e = a.group("e")
        if flag.group("neg") and re.fullmatch(forma_all, e):
            return True
        m = re.fullmatch(forma_any, e)
        return bool(not flag.group("neg") and m and any_ok(m))
    return False


def _c8_positivo(contexto: _Contexto, nome: str, k: int, ultima: int | None) -> bool:
    """P2c: line k lies in the true branch of `if <containment of nome> && X` (no top-level disjunction), after
    nome's last binding, with nome normalized there and a trusted, normalized base."""
    if ultima is None or not _normalizado(contexto, ultima):
        return False
    codigo, ling = contexto.codigo, contexto.linguagem
    for g in range(k - 1, ultima, -1):
        if not _IF_SIMPLES.match(codigo[g]) or _recuo(codigo[g]) >= _recuo(codigo[k]):
            continue
        if not _c8_no_ramo_verdadeiro(contexto, g, k):
            return False
        condicao = _condicao(contexto, g)
        if condicao is None:
            return False
        cond = condicao.strip()
        if len(_disjuntos(cond, ling)) != 1:
            return False
        for parte in re.split(r"&&|\band\b", cond):
            parte = parte.strip()
            m = re.fullmatch(re.escape(nome) + r"\.(?:starts_with|startsWith|startswith|is_relative_to)\(\s*&?(?P<b>[\w.]+)"
                             r"(?P<s>\s*\+\s*(?:path\.sep|os\.sep|File\.separator|[\"']/[\"']))?\s*\)", parte)
            if not m:
                continue
            textual = ling in ("typescript", "go") or (ling == "python" and "startswith" in parte) or (
                ling == "java" and ".getCanonicalPath()" in contexto.logicas[ultima][0])
            if textual and not m.group("s"):
                continue
            base = m.group("b")
            if _c8_nome(contexto, base, g) in ("base", "caminho") and _c8_base_normalizada(contexto, base, g):
                return True
        return False
    return False


def _c8_no_ramo_verdadeiro(contexto: _Contexto, g: int, k: int) -> bool:
    """Line k (k > g) is inside the true branch of the `if` at line g."""
    codigo = contexto.codigo
    if contexto.linguagem == "python":
        for x in range(g + 1, k + 1):
            if codigo[x].strip() and _recuo(codigo[x]) <= _recuo(codigo[g]):
                return False
        return True
    nivel, abriu = 0, False
    for x in range(g, k):
        for c in _sem_textos(codigo[x]):
            if c == "{":
                nivel += 1
                abriu = True
            elif c == "}":
                nivel -= 1
                if abriu and nivel == 0:
                    return False
    return abriu and nivel > 0


def _c8_ajudante(contexto: _Contexto, nome: str, k: int, prof: int) -> str:
    """C16: a call to a helper defined once in the analysed files of the language: "caminho" when every return of
    its body is a failure (None/null/nil/Err/empty with an error) or a value whose kind there is base/caminho/comp."""
    ind, ling = contexto.indice, contexto.linguagem
    chave = ("c8_ajudante", ling, nome)
    if chave in ind._resumos:
        return ind._resumos[chave]
    ind._resumos[chave] = ""
    definicoes = []
    for c in sorted(ind.com_palavra(nome)):
        if ind.arquivos[c][0] == ling:
            definicoes += [(c, a, b) for n, a, b in ind.funcoes(c) if n == nome]
    if len(definicoes) != 1:
        return ""
    c, ini, fim = definicoes[0]
    alvo = _c8_contexto_de(contexto, c)
    retornos = _retornos(ling, alvo.codigo[ini:fim + 1])
    if not retornos:
        return ""
    tipos = []
    for j, _, cego in retornos:
        e = _c8_retorno(alvo, ini + j, cego)
        if e is None:
            return ""  # integration: a failure return must be excluded at the call site; G-A (`_ga_ajudante`) judges that
        tipos.append(_c8_expr(alvo, e, ini + j, prof))
    resultado = "caminho" if tipos and all(t in _C8_SEGURO for t in tipos) else ""
    ind._resumos[chave] = resultado
    return resultado


def _c8_retorno(contexto: _Contexto, j: int, cego: str) -> str | None:
    """The returned value at line j, or None for a failure return."""
    m = re.search(r"\breturn\b(?P<e>[^;\n}]*)", contexto.linhas[j])
    e = (m.group("e") if m else contexto.linhas[j]).strip().rstrip(";").strip()
    partes = _argumentos("(" + e + ")") if "," in _cego(e) else [e]
    if len(partes) > 1:  # Go (value, err): a failure unless the error is nil
        if partes[-1].strip() != "nil":
            return None
        e = partes[0].strip()
    if re.fullmatch(r"None|null|nil|undefined|false|False|\"\"|Err\(.*\)|Optional\.empty\(\)|", e):
        return None
    m = re.fullmatch(r"(?:Some|Ok|Optional\.of)\((?P<v>.*)\)", e)
    return m.group("v") if m else e


def _c8_contexto_de(contexto: _Contexto, caminho: str) -> _Contexto:
    """Whole-file context of another analysed file (cached in the index)."""
    if caminho == contexto.caminho:
        return _do_arquivo(contexto)
    ind = contexto.indice
    chave = ("arquivo_ctx", caminho, contexto.lente.id)
    if chave not in ind._resumos:
        linhas = ind.arquivos[caminho][1]
        ind.gastar(len(linhas) // 8 + 1)
        ind._resumos[chave] = _Contexto(ind.arquivos[caminho][0], linhas, [_logica(linhas, i) for i in range(len(linhas))],
                                        "\n".join(linhas), contexto.lente, ind, ind.codigo(caminho), caminho)
    return ind._resumos[chave]


def _c8_construcao_guardada(contexto: _Contexto, i: int) -> bool:
    """C12/C14/C15: line i binds T to a pure construction (joins, normalization, name reads; no effect) and, before
    any other use of T, a later statement of the same block proves T: an exit guard, a positive containment branch
    (P2c), or `rel := Rel(B, T)` / a check flag followed by such a guard. The construction line is then credited;
    every effect on T is still judged on its own line."""
    codigo = contexto.codigo
    a = _ATRIBUICAO.match(codigo[i])
    if not a or re.match(r"\s*(?:for|try|using|while|if)\b", codigo[i]):
        return False
    t = a.group("t")
    fim = contexto.logicas[i][1]
    rhs = _instrucao(contexto.linhas, i)[a.end():]
    chamadas = re.findall(r"(?<![\w$])([A-Za-z_]\w*)\s*(?:<[^<>()\n]*>)?\s*!?\s*\(", _cego(rhs))
    if any(c not in _C8_PURO for c in chamadas):
        return False
    ini, _, proprio = _escopo(contexto, i)
    if not proprio:
        return False
    uso = re.compile(r"(?<![\w$.])" + re.escape(t) + r"(?![\w$])")
    g = fim
    while g + 1 < min(len(codigo), fim + 60):
        g += 1
        linha = codigo[g]
        if not linha.strip():
            continue
        if _escopo(contexto, g)[:2] != _escopo(contexto, i)[:2] or _recuo(linha) < _recuo(codigo[i]):
            return False
        if _IF_SIMPLES.match(linha) and _recuo(linha) == _recuo(codigo[i]):
            if _c8_saida(contexto, g, g + 1) and (_guarda_da_lente(contexto, t, g, i) or _c8_condicao(
                    contexto, t, g, i) in ("caminho", "comp") or (_c8_condicao(contexto, t, g, i) == "pontos"
                                                                    and _c8_expr(contexto, rhs, i) == "nome")):
                return True
            corpo = next((x for x in range(g + 1, min(len(codigo), g + 40)) if codigo[x].strip()), None)
            return corpo is not None and uso.search(_sem_textos(codigo[corpo])) is not None \
                and _c8_positivo(contexto, t, corpo, i)
        if not uso.search(_sem_textos(linha)):
            continue
        if _reatribui(linha, t):
            return False
        # a check binding: T appears only as a receiver or as an argument of a check call
        b = _ATRIBUICAO.match(linha)
        sem = _cego(contexto.logicas[g][0])
        if not b or any(p.search(contexto.logicas[g][0]) for p in dict(contexto.lente.sinks).get(contexto.linguagem, ())):
            return False
        nomes = re.findall(r"(?<![\w$])(?<!::)([a-z_]\w*|[A-Z]\w*(?=\s*\())\s*!?\s*\(", sem[b.end():])
        if any(x not in _C8_CHECAGEM and x not in ("matches", "string") and not (
                x[0].isupper() and contexto.linguagem != "go") for x in nomes):
            return False
        g = contexto.logicas[g][1]
    return False


def _c8_arquivo(contexto: _Contexto, texto: str, m: re.Match, i: int) -> bool:
    """C13: an archive reader over a stream is not a path operation when no analysed file of the language
    materializes link entries; an archive opened by path needs a safe path. Per-entry writes and bulk extraction
    calls stay sinks of their own lines."""
    ind, ling = contexto.indice, contexto.linguagem
    chave = ("c8_ligacoes", ling)
    if chave not in ind._resumos:
        ligacao = False
        for c, (l, linhas) in ind.arquivos.items():
            if l != ling:
                continue
            ind.gastar(len(linhas) // 8 + 1)
            ligacao = ligacao or any(_C8_LIGACAO.search(x) for x in ind.codigo(c))
        ind._resumos[chave] = ligacao
    if ind._resumos[chave]:
        return False
    if _C8_LEITOR.match(texto, m.start()) or _C8_LEITOR.search(texto[m.start():m.end() + 1]):
        return True
    abre = texto.find("(", m.start())
    args = _c8_args(texto, abre) if abre >= 0 else []
    if not args:
        return False
    primeiro = args[0].strip()
    if ling == "python" and re.match(r"fileobj\s*=", primeiro):
        return True
    if ling == "python" and re.fullmatch(r"[a-z_]\w*", primeiro):
        ini, _, proprio = _escopo(contexto, i)
        j = _ultima_atribuicao(contexto, primeiro, ini, i) if proprio else None
        if j is not None and _no_topo(contexto, j, i):
            b = _ATRIBUICAO.match(contexto.logicas[j][0])
            if b and b.group("t") == primeiro and _C8_UPLOAD_PY.match(contexto.logicas[j][0][b.end():]):
                return True
    return _c8_expr(contexto, primeiro, i) in ("base", "caminho")


def _c8_upload(contexto: _Contexto, i: int) -> bool:
    """P12/C15 (Go): `fh, err := c.FormFile(..)` (or `f, fh, err := r.FormFile(..)`) where the header is only
    opened or sized in its function: the client file name is never read and the upload is never saved by name."""
    linha = contexto.logicas[i][0]
    m = re.match(r"\s*(?P<a>\w+)\s*,\s*(?P<b>\w+)(?:\s*,\s*(?P<c>\w+))?\s*:?=\s*(?:\w+\.)+FormFile\(\s*\"[^\"]*\"\s*\)\s*;?\s*$",
                 linha)
    if not m:
        return False
    cabecalho = m.group("b") if m.group("c") else m.group("a")
    if cabecalho == "_":
        return True
    ini, fim, proprio = _escopo(contexto, i)
    if not proprio:
        return False
    uso = re.compile(r"(?<![\w$.])" + re.escape(cabecalho) + r"(?![\w$])")
    permitido = re.compile(r"(?<![\w$.])" + re.escape(cabecalho) + r"\s*\.\s*(?:Open\(\)|Size\b|Header\b)")
    for j in range(i + 1, fim + 1):
        sem = _sem_textos(contexto.codigo[j])
        if len(uso.findall(sem)) != len(permitido.findall(sem)):
            return False
    return True


_C8_SO_NOME = re.compile(r"(?:Path::new|PathBuf::from)\(\s*&?[\w.]+\s*\)\s*\.\s*(?:file_name|extension|file_stem)\(\)")


def _c8_casamento(contexto: _Contexto, texto: str, m: re.Match, i: int) -> bool:
    """One sink match on the statement is accounted for by a cycle-8 rule."""
    ling = contexto.linguagem
    trecho = texto[m.start():]
    janela = texto[m.start():m.end() + 1]
    if _C8_LEITOR.search(janela) or _C8_ABRE_ARQUIVO.search(janela):
        return _c8_arquivo(contexto, texto, m, i)
    if ling == "go" and re.match(r"\.FormFile\(", trecho):
        return _c8_upload(contexto, i)
    if ling == "rust" and _C8_SO_NOME.match(texto, m.start()):
        return True  # C15: the path is only read for its last component, never opened
    if ling == "typescript" and re.match(r"res\.(?:sendFile|download)\(", trecho):
        return _c8_enviar_ts(contexto, texto, m.start(), i)
    cego = _cego(texto)
    if re.match(r"\.\s*(?:join|resolve)\(", trecho):
        inicio = _c8_receptor(texto, m.start())
        receptor = texto[inicio:m.start()].strip()
        if _c8_url(contexto, receptor, i):
            return True  # P8: URL resolution, judged by the ssrf lens
        fim = _c8_fecha(cego, m.start() + trecho.find("("))
        return _c8_expr(contexto, texto[inicio:fim], i) in _C8_SEGURO
    if trecho.startswith("."):
        return False  # any other method sink (extractall, unpack, save with the client name, ...) stays
    if ling == "python" and re.search(r"\s/\s|\)\s*/", janela):
        return _c8_pathlib(contexto, texto, m, i)
    abre = texto.find("(", m.start())
    if abre < 0 or not re.fullmatch(r"(?:new\s+)?[\w.:$]+\s*", texto[m.start():abre]):
        return False
    nome = re.sub(r"\s+", " ", texto[m.start():abre].strip())
    fim = _c8_fecha(cego, abre)
    if _c8_expr(contexto, texto[m.start():fim], i) in _C8_SEGURO:
        return True
    args = _c8_args(texto, abre)
    papeis = _c8_papeis(contexto, nome, args)
    return papeis is not None and all(_c8_expr(contexto, args[p], i) in _C8_SEGURO for p in papeis)


def _c8_papeis(contexto: _Contexto, nome: str, args: list[str]) -> tuple[int, ...] | None:
    """Positions of the path arguments of an effect call (None: not a known effect call)."""
    if not args:
        return None
    curto = re.split(r"\.|::", nome)[-1]
    if re.fullmatch(r"(?:shutil\.(?:copy\w*|move)|os\.(?:rename|replace|symlink|link|Rename|Symlink|Link)|"
                    r"(?:std::)?(?:tokio::)?(?:os::unix::)?fs::(?:copy|rename|hard_link|symlink)|fs\.(?:promises\.)?(?:copyFile|rename|symlink|link)"
                    r"(?:Sync)?|Files\.move)", nome) or nome in ("copyFile", "rename", "copyFileSync", "renameSync"):
        return (0, 1) if len(args) >= 2 else None
    if nome == "Files.copy":
        if len(args) >= 2 and contexto.linguagem == "java" and re.fullmatch(
                r"\s*[a-z_]\w*(?:\.[a-z_]\w*)*\.(?:getInputStream|openStream)\(\s*\)\s*", args[0]):
            return (1,)  # Files.copy(InputStream, Path): only the target is a path
        return (1,) if len(args) >= 2 and re.fullmatch(r"\s*[a-z_]\w*\s*", args[0]) and contexto.linguagem == "java" \
            and _c8_fluxo_java(contexto, args[0].strip()) else (0, 1) if len(args) >= 2 else None
    if nome == "http.ServeFile":
        return (2,) if len(args) == 3 else None
    if curto in ("join", "Join", "resolve", "get", "of", "File", "Path", "new", "from"):
        return None
    return (0,)


def _c8_fluxo_java(contexto: _Contexto, nome: str) -> bool:
    return any(re.search(r"\b\w*(?:InputStream|Reader)\s+" + re.escape(nome) + r"\b", l) for l in contexto.codigo)


def _c8_pathlib(contexto: _Contexto, texto: str, m: re.Match, i: int) -> bool:
    """Python pathlib `A / b` sink match: the division expression around the match."""
    if contexto.linguagem != "python":
        return False
    cego = _cego(texto)
    fim = m.end()
    while fim < len(cego) and (cego[fim].isalnum() or cego[fim] in "_."):
        fim += 1
    inicio = m.start()
    while inicio > 0 and (cego[inicio - 1].isalnum() or cego[inicio - 1] in "_."):
        inicio -= 1
    return _c8_expr(contexto, texto[inicio:fim], i) in _C8_SEGURO


def _c8_url(contexto: _Contexto, receptor: str, i: int) -> bool:
    """P8: the receiver is a URL value (bound from Url::parse/Url::join/url.Parse/new URL/URI.create)."""
    url = r"(?:Url::parse|Url::join|url::Url::parse|reqwest::Url::parse|url\.Parse|new\s+URL|URI\.create|new\s+URI)\("
    if re.match(r"\s*" + url, receptor):
        return True
    if not re.fullmatch(r"[a-z_]\w*", receptor):
        return False
    ini, _, proprio = _escopo(contexto, i)
    j = _ultima_atribuicao(contexto, receptor, ini, i) if proprio else None
    if j is None or not (_no_topo(contexto, j, i) or _no_topo_laco(contexto, j, i)):
        return False
    a = _ATRIBUICAO.match(contexto.logicas[j][0])
    if not a or a.group("t") != receptor:
        return False
    rhs = contexto.logicas[j][0][a.end():]
    return re.match(r"\s*(?:" + url + r"|[a-z_]\w*\.join\()", rhs) is not None and (
        re.match(r"\s*" + url, rhs) is not None or _c8_url(contexto, re.match(r"\s*([a-z_]\w*)", rhs).group(1), j))


def _c8_enviar_ts(contexto: _Contexto, texto: str, inicio: int, i: int) -> bool:
    """P3/weak-credit fix: `res.sendFile(p, { root: R, .. })` (or download with options.root) is safe whatever p is
    when R is a trusted base other than "/"; otherwise the path argument itself must be safe."""
    abre = texto.find("(", inicio)
    args = _c8_args(texto, abre)
    if not args:
        return False
    for a in args[1:]:
        r = re.search(r"(?:^|[{,])\s*root\s*:\s*(?P<r>[^,{}]+?)\s*(?:,|\})", a)
        if r:
            raiz = r.group("r").strip()
            valor = _c8_literal(raiz)
            if valor is None and re.fullmatch(r"[A-Za-z_$][\w$]*", raiz) and _c8_base_nome(contexto, raiz, i):
                valor = _valor_literal(contexto, raiz) or ("x" if _c8_const_ts(contexto, raiz) else None)
            return valor is not None and valor.strip() not in ("", "/", "\\") and not re.fullmatch(r"[A-Za-z]:[/\\]?", valor)
    return _c8_expr(contexto, args[0], i) in _C8_SEGURO


def _c8_linha(sinks, contexto: _Contexto, i: int) -> bool:
    """Cycle-8 statement credit for the caminho lens: every sink match on the statement is accounted for."""
    if not _c8_ativo(contexto):
        return False

    def calcular() -> bool:
        contexto.indice.gastar(CUSTO_NEUTRALIZAR)
        if _c8_construcao_guardada(contexto, i):
            return True
        texto = contexto.logicas[i][0]
        if contexto.linguagem == "typescript":
            texto = _CABECALHO_SETA.sub(lambda m: " " * len(m.group(0)), texto)
        cego = _cego(texto)
        achados = [m for p in sinks for m in p.finditer(cego)]
        return bool(achados) and all(_c8_casamento(contexto, texto, m, i) for m in achados)
    return bool(_c8_memo(contexto, ("c8_linha", i), calcular))


def _c8_derivado_ok(contexto: _Contexto, n: Neutralizador, derivado: str, i: int) -> bool:
    """C11a: in the caminho lens a name DERIVED from the sink's value credits it only through a guard on that name
    (a containment check of `t = realpath(join(B, v))` speaks for v); a sanitizer binding (`f = secure_filename(v)`)
    credits only its result, never its argument."""
    if contexto.lente is None or contexto.lente.id != "caminho":
        return True
    return any(_es_guarda(a) and _alternativa_ok(contexto, a, derivado, n.escopo, i)
               for c in n.controles for a in _alternativas(c) if MARCA_VARIAVEL in a)


_C8_PRESERVA = frozenset("lower upper toLowerCase toUpperCase to_ascii_lowercase to_lowercase ToLower Clean uuid4 hex "
                         "NewString New new_v4 randomUUID str String format Sprintf to_string toString to_owned clone "
                         "Base basename secure_filename join Join resolve normalize realpath abspath normpath canonicalize "
                         "Abs EvalSymlinks dirname Dir parent toPath Path PathBuf from new get of File ok unwrap expect "
                         "as_path to_path_buf".split())


def _c8_origens_ok(contexto: _Contexto, valor: str, i: int) -> bool:
    """C11b: in the caminho lens the value's last binding passes the checked origin through containment-preserving
    operations only: a decoder or any other call between the guard and the sink breaks the credit."""
    if contexto.lente is None or contexto.lente.id != "caminho":
        return True
    ini, _, proprio = _escopo(contexto, i)
    k = _ultima_atribuicao(contexto, valor, ini, i) if proprio else None
    if k is None:
        return True
    a = _ATRIBUICAO.match(contexto.logicas[k][0])
    if not a or a.group("t") != valor:
        return False
    chamadas = re.findall(r"(?<![\w$])([A-Za-z_]\w*)\s*!?\s*\(", _cego(contexto.logicas[k][0][a.end():]))
    return all(c in _C8_PRESERVA for c in chamadas)


# ----------------------------------------------------------------------------------------------------------------
# Ciclo 8 G-A / G-C (all names `_ga_`). G-A: a sink argument bound from a call of a helper defined in the analysed
# files is credited when every value the helper hands back is either null-like (excluded at the call site: guard
# with exit, Rust `?` / `Some(p) =>` arm / `if let`, Java `orElseThrow`) or a value the lens's own inline guards
# credit when that return is judged as a synthetic sink of the lens in the helper's file. G-C: framework file APIs
# that confine a name to a directory (werkzeug/Django safe_join, Go os.OpenInRoot / http.Dir) with a trusted root.
# Hooks (outside this block): `_protegido.proprio` (G-A) and `_por_ajudante` (G-C).

_GA_LENTES = frozenset(("caminho", "ssrf_xxe_redirect", "injecao"))
_GA_SINK = {  # the synthetic sink a returned value is judged as (the lens's own guards decide)
    "caminho": {"python": "open(@)", "typescript": "fs.readFileSync(@);", "go": "os.Open(@)",
                "rust": "std::fs::read(@);", "java": "Files.readAllBytes(@);"},
    "ssrf_xxe_redirect": {"python": "requests.get(@)", "typescript": "fetch(@);", "go": "http.Get(@)",
                          "rust": "reqwest::get(@);", "java": "new URL(@).openStream();"},
}
_GA_NULO = re.compile(r"\s*(?:None|null|undefined|nil|Option::None|\"\"|''|Optional\.empty\(\)|Err\(.*\))\s*;?\s*")
_GA_EMBRULHO = re.compile(r"\s*(?P<w>Some|Ok|Optional\.of|Optional\.ofNullable)\(\s*(?P<v>.*?)\s*\)\s*;?\s*")
_GA_ERRO_GO = re.compile(r"\s*(?:errors\.New\(.*\)|fmt\.Errorf\(.*\)|Err[A-Z]\w*|&?[A-Z]\w*Error\{.*\})\s*")
_GA_CHAMADA = (r"(?P<aw>await\s+|try\s+)?(?P<q>(?:(?:self|this)\.|[A-Za-z_]\w*(?:\.|::))?)(?P<f>[A-Za-z_]\w*)\s*\(")
_GA_ATRIB = re.compile(r"^\s*(?:(?:let|const|var|final|val)\s+)?(?:mut\s+)?(?:[A-Z][\w.]*(?:<[\w<>, ?.]*>)?(?:\[\])?\s+)?"
                       r"(?P<x>[A-Za-z_$][\w$]*)(?:\s*,\s*(?P<e>[A-Za-z_]\w*))?\s*(?::\s*[^=\n]{1,80}?)?\s*:?=\s*"
                       + _GA_CHAMADA)
_GA_RESTO = {  # what may follow the helper call in the binding statement, and the exclusion it gives
    "propagado": re.compile(r"\s*(?:\.ok_or(?:_else)?\([^\n]*\)\s*)?\?\s*;\s*$|\s*\.orElseThrow\([^\n]*\)\s*;\s*$"),
    "simples": re.compile(r"\s*;?\s*$"),
}
_GA_RAIZ_API = {  # G-C: framework calls confining their name argument to their (first) directory argument
    "go": re.compile(r"(?<![\w.])(?:os\.OpenInRoot|http\.Dir)\("),
}


def _ga_memo(indice) -> dict:
    return vars(indice).setdefault("_ga_memo", {})


def _ga_definicao(contexto: _Contexto, nome: str, q: str, k: int):
    """(file, first line, last line) of the single analysed definition the call at line k resolves to (the same
    resolution as `_Indice.resumo`; Go: also a plain function of the same package directory), else None."""
    ind, linguagem, caminho = contexto.indice, contexto.linguagem, contexto.caminho
    candidatos = [d for d in ind.defs(linguagem, nome) if d[0] == caminho or not _TESTE.search(d[0])]
    q = q.strip()
    q = q[:-2] if q.endswith("::") else q[:-1] if q.endswith(".") else q
    meu, codigo = ind.classes(caminho, k), ind.codigo(caminho)
    if q in ("self", "this"):
        escolhidos = [d for d in candidatos if d[0] == caminho and meu and ind.classes(d[0], d[1])[:1] == meu[:1]]
    elif not q:
        escolhidos = [d for d in candidatos if d[0] == caminho and
                      (not ind.classes(d[0], d[1]) or ind.classes(d[0], d[1])[0] in meu)]
        if not escolhidos and not any(d[0] == caminho for d in candidatos):
            if linguagem == "go":
                escolhidos = [d for d in candidatos if posixpath.dirname(d[0]) == posixpath.dirname(caminho)
                              and not re.match(r"\s*func\s*\(", ind.codigo(d[0])[d[1]])]
            else:
                modulo = _modulo_importado(linguagem, codigo, nome, False)
                escolhidos = [d for d in candidatos if modulo and _do_modulo(caminho, d[0], modulo, linguagem)
                              and not ind.classes(d[0], d[1])]
    elif re.fullmatch(r"[A-Za-z_]\w*", q) and linguagem in ("python", "typescript", "rust"):
        modulo = _modulo_importado(linguagem, codigo, q, True)
        escolhidos = [d for d in candidatos if not ind.classes(d[0], d[1]) and modulo
                      and _do_modulo(caminho, d[0], modulo, linguagem)]
    else:
        escolhidos = []
    if len(escolhidos) != 1:
        return None
    c, ini, _, corpo = escolhidos[0]
    if any(ini <= x <= ini + len(corpo) for x in getattr(ind.codigo(c), "incertas", ())):
        return None
    return c, ini, ini + len(corpo) - 1


def _ga_sombreado(contexto: _Contexto, nome: str, c: str, ini: int) -> bool:
    """The helper name is rebound in the caller's file or the helper's file (any binding but its definition)."""
    ind = contexto.indice
    memo, chave = _ga_memo(ind), ("sombreado", contexto.lente.id, contexto.caminho, nome, c, ini)
    if chave not in memo:
        memo[chave] = _ga_sombreado_em(contexto, nome, c, ini)
    return memo[chave]


def _ga_sombreado_em(contexto: _Contexto, nome: str, c: str, ini: int) -> bool:
    ind = contexto.indice
    for arq in dict.fromkeys((contexto.caminho, c)):
        codigo = ind.codigo(arq)
        ind.gastar(len(codigo) // 8 + 1)
        if nome in _identificadores_de_parametros(_ga_arquivo(contexto, arq)):
            return True
        if any(_reatribui(linha, nome) for j, linha in enumerate(codigo) if not (arq == c and j == ini)):
            return True
    return False


def _ga_saidas(linguagem: str, codigo: list[str], ini: int, fim: int):
    """[(line, kind, start, end, value)] of every way the helper body hands a value back: kind 'nulo' (null-like),
    'erro' (a Go error result), 'valor' (`value` at columns start..end of the line, to be judged). Python/TS falling
    off the end is a 'nulo'. None when some exit cannot be parsed (fail closed)."""
    saidas = []
    for j in range(ini + 1, fim + 1):
        sem = _sem_textos(codigo[j])
        if re.search(r"\byield\b", sem) or (linguagem == "python" and re.match(r"\s*(?:async\s+)?def\s", sem)):
            return None
        achados = list(_RETORNO_EM.finditer(sem))
        if len(achados) != len(re.findall(r"\breturn\b", sem)):
            return None
        for m in achados:
            expr = m.group("e").strip()
            fim_e = m.end("e")
            if linguagem != "python" and sem[fim_e:fim_e + 1] == ";":
                fim_e += 1
            if _saldo(expr) != 0 or (linguagem != "python" and sem[m.end("e"):m.end("e") + 1] not in (";", "}", "")):
                return None
            saidas.append(_ga_classifica(linguagem, codigo, j, sem.index("return", m.start()), fim_e, expr))
        if linguagem == "rust":
            texto = sem.strip()
            if re.search(r"\bbreak\s+[^\s;']", texto):
                return None
            if "=>" in texto:
                braco = texto.split("=>", 1)[1].strip().rstrip(",").strip()
                if not (braco.endswith("{") or braco.startswith("return") or _GA_NULO.fullmatch(braco)
                        or braco.endswith(";")):
                    return None
                continue
            if (not texto or j == ini or texto.endswith((";", "{", ",", "(", "[", "&&", "||", "+", "=", "-", "*", "|"))
                    or texto == "}" or texto.startswith("return")):
                continue
            if texto.endswith(("}", ")", "]")) and re.fullmatch(r"[)\]}]+", texto):
                return None
            if texto.endswith("}"):
                return None
            inicio = len(sem) - len(sem.lstrip())
            saidas.append(_ga_classifica(linguagem, codigo, j, inicio, inicio + len(texto), texto))
    if any(s is None for s in saidas):
        return None
    if linguagem in ("python", "typescript"):
        base = next((_recuo(l) for l in codigo[ini + 1:fim + 1] if l.strip() and l.strip() not in ("{", "}")), None)
        ultima = next((l for l in reversed(codigo[ini + 1:fim + 1]) if l.strip() and l.strip() not in ("}", "};")), "")
        if base is None or _recuo(ultima) != base or not re.match(r"\s*(?:return\b|raise\b|throw\b)", ultima):
            saidas.append((fim, "nulo", 0, 0, ""))
    return saidas


def _ga_classifica(linguagem: str, codigo: list[str], j: int, a: int, b: int, expr: str):
    expr = expr.strip().rstrip(";").strip()
    if expr.startswith("return"):
        expr = expr[len("return"):].strip()
    if linguagem == "go":
        partes = [x.strip() for x in _argumentos("(" + expr + ")")] if expr else []
        if len(partes) == 2:
            if partes[1] == "nil":
                expr = partes[0]
            elif _GA_ERRO_GO.fullmatch(partes[1]) or (partes[1] == "err" and re.search(
                    r"\bif\b[^{\n]*\berr\s*!=\s*nil\s*\{\s*$", next((_sem_textos(codigo[t]) for t in range(j - 1, -1, -1)
                                                                    if codigo[t].strip()), ""))):
                return (j, "erro", a, b, "")
            else:
                return None
        elif len(partes) != 1:
            return None
    if not expr or _GA_NULO.fullmatch(expr):
        return (j, "nulo", a, b, "")
    embrulho = _GA_EMBRULHO.fullmatch(expr)
    if embrulho:
        expr = embrulho.group("v")
        if not expr or _GA_NULO.fullmatch(expr) or _GA_EMBRULHO.fullmatch(expr):
            return None
    return (j, "valor", a, b, expr)


def _ga_veredito(contexto: _Contexto, c: str, ini: int, fim: int):
    """(credited, may hand back a null, may hand back a Go error) for the helper at c[ini..fim]; memoized per
    selection (recursive calls of a helper under evaluation get no credit)."""
    ind, lente_ = contexto.indice, contexto.lente
    memo, chave = _ga_memo(ind), ("veredito", lente_.id, c, ini)
    if chave in memo:
        return memo[chave]
    memo[chave] = (False, True, True)
    linguagem, linhas = ind.arquivos[c]
    codigo = ind.codigo(c)
    saidas = _ga_saidas(linguagem, codigo, ini, fim)
    valores = [s for s in saidas or () if s[1] == "valor"]
    ok = bool(valores) and all(_ga_retorno_ok(contexto, c, j, a, b, v) for j, _, a, b, v in valores)
    if ok and lente_.id == "caminho":
        ok = _ga_bases_ok(contexto, c, ini, fim)
    resultado = (ok, any(s[1] == "nulo" for s in saidas or ()), any(s[1] == "erro" for s in saidas or ()))
    memo[chave] = resultado
    return resultado


class _GaContexto(_Contexto):
    """Synthetic helper view: a check on a value derived from the returned one never credits the returned value."""

    def apelidos(self, valor: str, i: int) -> tuple[tuple[str, ...], tuple[str, ...]]:
        return (), super().apelidos(valor, i)[1]


def _ga_retorno_ok(contexto: _Contexto, c: str, j: int, a: int, b: int, valor: str) -> bool:
    """The helper's file with this return replaced by the lens's synthetic sink of `valor`: the lens's own inline
    guards (dominating checks with exit, containment, allowlists) credit that sink."""
    ind, lente_ = contexto.indice, contexto.lente
    linguagem, linhas = ind.arquivos[c]
    modelo = _GA_SINK.get(lente_.id, {}).get(linguagem)
    if modelo is None:
        return False
    invertido = _ga_invertido(linguagem, linhas, ind.codigo(c), j, a, b, modelo.replace("@", valor))
    if invertido is not None:
        novas, j = invertido
    else:
        novas = list(linhas)
        novas[j] = linhas[j][:a] + modelo.replace("@", valor) + linhas[j][b:]
    texto = "\n".join(novas)
    ind.gastar(len(texto) // 8 + 1 + len(novas))
    logicas = [_logica(novas, k) for k in range(len(novas))]
    sinks = _padroes_sink(lente_, linguagem, texto)
    if not any(p.search(novas[j]) or p.search(logicas[j][0]) for p in sinks):
        return False
    sintetico = _GaContexto(linguagem, novas, logicas, texto, lente_, ind, _sem_blocos(linguagem, novas), c)
    neutros = dict(lente_.neutralizadores).get(linguagem, ())
    return _neutralizado_instrucao(neutros, sinks, sintetico, j) or _alvo_de_localizacao(sintetico, j)


def _ga_ligacao(contexto: _Contexto, x: str, j: int):
    """How `x` (used at line j) is bound from a helper call: (line, qualifier, name, await, exclusion kind, error
    name) with kind 'propagado' (Rust `?`, `.ok_or(..)?`, Java `.orElseThrow(..)`), 'braco' (`Some(x) =>` arm or
    `if let Some(x) =` block) or 'simples' (a top-level assignment dominating j); None otherwise."""
    codigo = contexto.codigo
    ini, _, proprio = _escopo(contexto, j)
    if not proprio:
        return None
    if contexto.linguagem == "rust":
        braco = _ga_braco(contexto, x, ini, j)
        if braco is not None:
            return braco
    k = _ultima_atribuicao(contexto, x, ini, j)
    if k is None or not _no_topo(contexto, k, j):
        return None
    texto = codigo[k]
    m = _GA_ATRIB.match(texto)
    if not m or m.group("x") != x:
        return None
    fim = m.start("f") + _fim_chamada(texto[m.start("f"):])
    if fim > len(texto) or texto[fim - 1:fim] != ")":
        return None
    for tipo, resto in _GA_RESTO.items():
        if resto.match(texto[fim:]):
            return k, m.group("q"), m.group("f"), bool(m.group("aw")), tipo, m.group("e")
    return None


def _ga_braco(contexto: _Contexto, x: str, ini: int, j: int):
    """Rust: line j lies in the `Some(x) =>`/`Ok(x) =>` arm of `match h(..) {` or the block of `if let Some(x) =
    h(..) {`, with `x` not rebound in between."""
    codigo, v = contexto.codigo, re.escape(x)
    recuo_j = _recuo(codigo[j])
    for a in range(j, ini, -1):
        linha = codigo[a]
        if not linha.strip():
            continue
        if a < j and _recuo(linha) >= recuo_j:
            continue
        arm = re.match(r"\s*(?:Some|Ok)\(\s*" + v + r"\s*\)\s*=>", linha)
        cabeca = re.match(r"\s*(?:\}\s*else\s+)?if\s+let\s+(?:Some|Ok)\(\s*" + v + r"\s*\)\s*=\s*" + _GA_CHAMADA, linha)
        if cabeca and a < j:
            fim = cabeca.start("f") + _fim_chamada(linha[cabeca.start("f"):])
            if not re.match(r"\s*\{\s*$", linha[fim:]) or any(_reatribui(codigo[t], x) for t in range(a + 1, j)):
                return None
            return a, cabeca.group("q"), cabeca.group("f"), bool(cabeca.group("aw")), "braco", None
        if arm:
            if any(_reatribui(codigo[t], x) for t in range(a + 1, j)) or (a < j and not arm.group(0).rstrip().endswith(
                    "=>")):
                return None
            for h in range(a - 1, ini, -1):
                if not codigo[h].strip():
                    continue
                if _recuo(codigo[h]) >= _recuo(linha):
                    continue
                cab = re.match(r"\s*(?:let\s+[A-Za-z_]\w*\s*=\s*)?(?:return\s+)?match\s+" + _GA_CHAMADA, codigo[h])
                if not cab:
                    return None
                fim = cab.start("f") + _fim_chamada(codigo[h][cab.start("f"):])
                if not re.match(r"\s*\{\s*$", codigo[h][fim:]):
                    return None
                return h, cab.group("q"), cab.group("f"), bool(cab.group("aw")), "braco", None
            return None
        if a < j:
            return None
    return None


def _ga_excluido(contexto: _Contexto, x: str, erro: str | None, k: int, j: int, nulo: bool, falha_go: bool) -> bool:
    """The call site leaves the helper's null / Go error results out before line j."""
    if falha_go:
        if not erro or erro == "_":
            return False
        e = re.escape(erro)
        checa = re.compile(r"^\s*if\s+" + e + r"\s*!=\s*nil\s*\{")
        if not any(checa.match(contexto.codigo[t]) and _no_topo(contexto, t, j) and _saida(contexto, t)
                   and not any(_reatribui(contexto.codigo[u], erro) for u in range(k + 1, t)) for t in range(k + 1, j)):
            return False
    if nulo:
        v = re.escape(x)
        vazio = re.compile(r"^\s*if\s+\(?\s*" + v + r"\s*===?\s*\"\"\s*\)?\s*\{")
        return _sentinela_excluida(contexto, x, k, j) or any(
            vazio.match(contexto.codigo[t]) and _no_topo(contexto, t, j) and _saida(contexto, t) for t in range(k + 1, j))
    return True


def _ga_ajudante(contexto: _Contexto, x: str, j: int) -> bool:
    """G-A: `x` at line j is the checked result of an analysed helper (see the block comment)."""
    if contexto.indice is None or contexto.lente is None or contexto.lente.id not in _GA_SINK \
            or not re.fullmatch(r"[A-Za-z_$][\w$]*", x):
        return False
    memo = ("ga_ajudante", x, j)
    if memo in contexto._buscas:
        return contexto._buscas[memo]
    contexto._buscas[memo] = False
    if _escopo(contexto, j)[0] == j:  # the sink line opens a callback: judge the call in the enclosing function
        aberto = _ga_sem_fecho(contexto, j)
        contexto._buscas[memo] = aberto is not None and _ga_ajudante(aberto, x, j)
        return contexto._buscas[memo]
    if _gb_valor(contexto, x, j):
        contexto._buscas[memo] = True
        return True
    ligacao = _ga_ligacao(contexto, x, j)
    resultado = False
    if ligacao is not None:
        k, q, nome, aguarda, tipo, erro = ligacao
        definicao = _ga_definicao(contexto, nome, q, k)
        if definicao is None and nome == "safe_join" and contexto.lente.id == "caminho":
            resultado = _ga_safe_join(contexto, x, ligacao, j)
        elif definicao is not None and not _ga_sombreado(contexto, nome, definicao[0], definicao[1]):
            c, ini, fim = definicao
            assincrona = _ASSINCRONA.search(contexto.indice.codigo(c)[ini])
            ok, nulo, falha_go = _ga_veredito(contexto, c, ini, fim)
            resultado = ok and (aguarda or not assincrona) and (
                tipo in ("propagado", "braco") or _ga_excluido(contexto, x, erro, k, j, nulo, falha_go))
    contexto._buscas[memo] = resultado
    return resultado


_GA_FECHO = re.compile(r"(?:,\s*)?(?:async\s+)?(?:\([^()\n]*\)|[A-Za-z_$][\w$]*)\s*(?::\s*[\w<>\[\]|]+\s*)?=>\s*\{\s*$"
                       r"|(?:,\s*)?(?:function\s*\w*|func)\s*\([^()\n]*\)[^{\n]*\{\s*$|(?:,\s*)?(?:move\s+)?\|[^|\n]*\|\s*\{\s*$"
                       r"|(?:,\s*)?\(?[\w, ]*\)?\s*->\s*\{\s*$")


def _ga_sem_fecho(contexto: _Contexto, j: int):
    """The file seen with the callback opened at the end of line j cut away (its body blanked, the call closed),
    so the call's other arguments are judged in the enclosing function. None when the line has another shape."""
    ini, fim, proprio = _escopo(contexto, j)
    linha = contexto.codigo[j]
    m = _GA_FECHO.search(linha)
    if not proprio or m is None or contexto.linguagem == "python" or fim <= j:
        return None
    memo = _ga_memo(contexto.indice)
    chave = ("sem_fecho", contexto.lente.id, contexto.caminho, j)
    if chave not in memo:
        contexto.indice.gastar(len(contexto.codigo) // 8 + 1)
        fecho = re.sub(r"\S", " ", linha[m.start():])
        codigo = _Codigo(contexto.codigo[:j] + [linha[:m.start()] + ");" + fecho[2:]]
                         + [" " * len(l) for l in contexto.codigo[j + 1:fim + 1]] + contexto.codigo[fim + 1:])
        codigo.incertas = getattr(contexto.codigo, "incertas", frozenset())
        memo[chave] = _Contexto(contexto.linguagem, codigo, [(l, k) for k, l in enumerate(codigo)], "\n".join(codigo),
                                contexto.lente, contexto.indice, codigo, contexto.caminho)
    return memo[chave]


_GA_SAIDA_NULA = {"python": "return None", "typescript": "return null;", "java": "return null;", "rust": "return None;"}


def _ga_negar(condicao: str, python: bool) -> str | None:
    """De Morgan negation of a conjunction of simple checks (None when a part has a top-level disjunction)."""
    sem = _sem_textos(condicao)
    if re.search(r"\|\||\bor\b", sem) or _saldo(condicao) != 0:
        return None
    partes, marca, nivel = [], 0, 0
    separador = re.compile(r"\s+and\s+" if python else r"\s*&&\s*")
    for m in separador.finditer(sem):
        antes = sem[:m.start()]
        if antes.count("(") - antes.count(")") == 0 and antes.count("[") - antes.count("]") == 0:
            partes.append(condicao[marca:m.start()].strip())
            marca = m.end()
    partes.append(condicao[marca:].strip())
    negadas = []
    for parte in partes:
        if re.search(r"(?<![=!<>])==(?!=)", _sem_textos(parte)) and parte.count("==") == 1 and "!=" not in parte:
            negadas.append(parte.replace("==", "!=", 1))
        elif python:
            negadas.append(parte[4:] if parte.startswith("not ") else "not " + parte)
        else:
            negadas.append(parte[1:] if parte.startswith("!") and not parte.startswith("!=") else "!" + parte)
    return (" or " if python else " || ").join(negadas)


def _ga_invertido(linguagem: str, linhas: list[str], codigo: list[str], r: int, a: int, b: int, sink: str):
    """The positive form `if C { return v } else { return null }` (or `if C: return v` then a null exit) rewritten
    as the equivalent early exit `if not C { return null }` followed by the sink of v; None for any other shape."""
    if linguagem not in _GA_SAIDA_NULA or r < 1 or codigo[r][:a].strip() not in ("",) or codigo[r][b:].strip():
        return None
    python = linguagem == "python"
    h = r - 1
    cab = re.match(r"(?P<i>\s*)if\s*(?:\((?P<c>.*)\)|(?P<d>[^{:]*?))\s*(?P<f>\{|:)\s*$", codigo[h])
    if not cab or _recuo(codigo[h]) >= _recuo(codigo[r]) or (cab.group("f") == ":") != python:
        return None
    condicao = _ga_negar((cab.group("c") or cab.group("d") or "").strip(), python)
    if not condicao:
        return None
    recuo, novas = cab.group("i"), list(linhas)

    def nulo(k: int) -> bool:
        texto = _sem_textos(codigo[k]).strip().rstrip(";").strip()
        texto = texto[len("return"):].strip() if texto.startswith("return") else texto
        return bool(re.match(r"(?:raise|throw)\b", texto)) or bool(_GA_NULO.fullmatch(texto))
    resto = [k for k in range(r + 1, min(len(codigo), r + 5)) if codigo[k].strip()]
    if python:
        if not resto or _recuo(codigo[resto[0]]) != len(recuo) or not nulo(resto[0]):
            return None
        novas[h] = recuo + "if " + condicao + ":"
        novas[r] = linhas[r][:a] + _GA_SAIDA_NULA[linguagem]
        novas[resto[0]] = recuo + sink
        return novas, resto[0]
    if len(resto) >= 3 and re.fullmatch(r"\s*\}\s*else\s*\{\s*", codigo[resto[0]]) and nulo(resto[1]) \
            and re.fullmatch(r"\s*\}\s*", codigo[resto[2]]):
        fim, sink_em = resto[2], resto[1]
    elif len(resto) >= 2 and re.fullmatch(r"\s*\}\s*", codigo[resto[0]]) and nulo(resto[1]) \
            and _recuo(codigo[resto[1]]) == len(recuo):
        fim, sink_em = None, resto[1]
    else:
        return None
    novas[h] = recuo + "if " + ("(" + condicao + ")" if linguagem in ("java", "typescript") else condicao) + " {"
    novas[r] = linhas[r][:a] + _GA_SAIDA_NULA[linguagem]
    novas[resto[0]] = recuo + "}"
    novas[sink_em] = recuo + sink
    if fim is not None:
        novas[fim] = ""
    return novas, sink_em


def _ga_arquivo(contexto: _Contexto, c: str) -> _Contexto:
    """Whole-file view of analysed file c (the same cached view `_do_arquivo` builds)."""
    ind = contexto.indice
    chave = ("arquivo_ctx", c, contexto.lente.id if contexto.lente is not None else None)
    if chave not in ind._resumos:
        linhas = ind.arquivos[c][1]
        ind.gastar(len(linhas) // 8 + 1)
        ind._resumos[chave] = _Contexto(ind.arquivos[c][0], linhas, [_logica(linhas, i) for i in range(len(linhas))],
                                        "\n".join(linhas), contexto.lente, ind, ind.codigo(c), c)
    return ind._resumos[chave]


def _ga_raiz(contexto: _Contexto, expr: str, i: int, profundidade: int = 0) -> bool:
    """G-C: a directory expression that carries no request data: literals, path joins of names the engine already
    proves constant/config (`_protegido`), or a call of an argument-less analysed helper every return of which is
    such an expression."""
    expr = expr.strip()
    if not expr:
        return False
    chamada = re.fullmatch(r"(?P<q>(?:(?:self|this)\.)?)(?P<f>[A-Za-z_]\w*)\(\s*\)", expr)
    if chamada:
        if profundidade >= 2:
            return False
        definicao = _ga_definicao(contexto, chamada.group("f"), chamada.group("q"), i)
        if definicao is None or _ga_sombreado(contexto, chamada.group("f"), definicao[0], definicao[1]):
            return False
        c, ini, fim = definicao
        saidas = _ga_saidas(contexto.indice.arquivos[c][0], contexto.indice.codigo(c), ini, fim)
        arquivo = _ga_arquivo(contexto, c)
        return bool(saidas) and all(s[1] == "valor" and _ga_raiz(arquivo, s[4], s[0], profundidade + 1)
                                    for s in saidas)
    texto = re.sub(r"(?<![\w.])(?:os\.path\.join|filepath\.Join|path\.join|path\.resolve|str|Path)\(", "(", expr)
    if contexto.lente.id in _LENTES_P4:
        texto = _sem_config(texto, contexto, i)
    nomes = _nomes_de_dados(texto)
    return nomes is not None and all(_protegido(contexto, n, i) for n in nomes)


def _ga_api_segura(contexto: _Contexto, sinks, i: int) -> bool:
    """G-C: the sink statement is a Go call that confines its name argument to its directory argument
    (`os.OpenInRoot`, `http.Dir(root)`), the directory carries no request data and nothing else in the statement is
    a sink. (Flask `send_from_directory` already has a line-scope neutralizer in lenses.json.)"""
    padrao = _GA_RAIZ_API.get(contexto.linguagem)
    if padrao is None or contexto.lente is None or contexto.lente.id != "caminho" or contexto.indice is None:
        return False
    texto = contexto.logicas[i][0]
    m = padrao.search(texto)
    if m is None or _instrucao_truncada(contexto.linhas, i):
        return False
    fim = m.start() + _fim_chamada(texto[m.start():])
    args = _argumentos(texto[m.start():fim])
    resto = texto[:m.start()] + " x " + texto[fim:]
    if not args or any(p.search(resto) for p in sinks):
        return False
    return _ga_raiz(contexto, args[0], i)


def _ga_safe_join(contexto: _Contexto, x: str, ligacao, j: int) -> bool:
    """G-C: `x = safe_join(base, ..)` imported from werkzeug/flask (None on escape: the None must be excluded) or
    from Django's `django.utils._os` (raises), with a base that carries no request data."""
    k, q, nome, _, tipo, _ = ligacao
    modulo = _modulo_importado("python", contexto.codigo, "safe_join", False) if not q else None
    if contexto.linguagem != "python" or q or tipo != "simples" or modulo is None:
        return False
    if contexto.indice.defs("python", "safe_join") or _ga_sombreado(contexto, "safe_join", contexto.caminho, -1):
        return False
    linha = contexto.codigo[k]
    inicio = re.search(r"(?<![\w.])safe_join\(", linha).start()
    args = _argumentos(linha[inicio:])
    if len(args) < 2 or not _ga_raiz(contexto, args[0], k):
        return False
    if modulo == "django.utils._os":
        return True
    return modulo in ("werkzeug.security", "werkzeug.utils", "flask") and _ga_excluido(contexto, x, None, k, j, True,
                                                                                        False)


# Containment checks of a helper: (call, index of the base argument). The base of every such check must be
# trusted: a literal / constant / P4 config, a configuration-time field, or a local itself proven contained in a
# trusted base. A per-call parameter is never a trusted base (no closed-world caller reasoning).
_GA_CONTENCAO = (
    (re.compile(r"\.(?:startsWith|starts_with|startswith|is_relative_to|relative_to)\("), 0),
    (re.compile(r"(?<![\w.])strings\.HasPrefix\("), 1),
    (re.compile(r"(?<![\w.])filepath\.Rel\("), 0),
    (re.compile(r"(?<![\w.])(?:path\.)?relative\("), 0),
    (re.compile(r"(?<![\w.])os\.path\.relpath\("), 1),
)
_GA_SEPARADOR = re.compile(r"\s*\+\s*(?:path\.sep|os\.sep|File\.separator|[\"'][/\\]{1,2}[\"']|string\(\s*filepath\.Separator\s*\)"
                           r"|string\(\s*os\.PathSeparator\s*\))\s*$")


def _ga_bases_ok(contexto: _Contexto, c: str, ini: int, fim: int) -> bool:
    """Every containment check in the helper body compares against a trusted base."""
    arquivo = _ga_arquivo(contexto, c)
    codigo = arquivo.codigo
    for t in range(ini + 1, fim + 1):
        linha = codigo[t]
        for padrao, posicao in _GA_CONTENCAO:
            for m in padrao.finditer(linha):
                args = _argumentos(linha[m.end() - 1:])
                if len(args) <= posicao or not _ga_base(arquivo, args[posicao], t, ini, fim, 0):
                    return False
        comum = re.search(r"commonpath\([^\n]*\)\s*[!=]=\s*(?P<b>[\w.]+)", linha)
        if comum and not _ga_base(arquivo, comum.group("b"), t, ini, fim, 0):
            return False
    return True


def _ga_base(arquivo: _Contexto, expr: str, t: int, ini: int, fim: int, profundidade: int) -> bool:
    expr = _GA_SEPARADOR.sub("", expr.strip()).strip().lstrip("&").strip()
    expr = re.sub(r"\.(?:toString|as_path|to_path_buf|clone)\(\)$", "", expr)
    if re.fullmatch(r"[rbuRBU]?(?:\"[^\"\n]*\"|'[^'\n]*'|\x60[^\x60$\n]*\x60)", expr):
        return True
    campo = re.fullmatch(r"(?:self|this|[a-z]\w{0,3})\.(?P<f>[A-Za-z_]\w*)", expr)
    if campo:
        return _ga_campo_confiavel(arquivo, campo.group("f"))
    if not re.fullmatch(r"[A-Za-z_$][\w$]*", expr) or profundidade > 2:
        return False
    cabeca = _gb_cabecalho(arquivo, ini)  # ciclo 8b fix: Python header ends at its colon
    if re.search(r"(?<![\w$.])" + re.escape(expr) + r"(?![\w$])", cabeca):
        return False  # a per-call parameter is never a trusted base
    ligacoes = [k for k in range(ini + 1, fim + 1) if _reatribui(arquivo.codigo[k], expr)]
    if not ligacoes:  # module level: literal constant, location constant or operator config only
        return not _sombreado_ate(arquivo, expr, t) and (
            _base_constante(arquivo, expr) or _constante_literal(arquivo, expr) or _constante_de_local(arquivo, expr)
            or _definicao_literal(arquivo, expr, _EXPR_CONFIG) is not None or _campo_de_config(arquivo, expr))
    if len(ligacoes) != 1 or ligacoes[0] >= t:
        return False
    # a local base: itself the checked value of a containment check against a trusted base
    v = re.escape(expr)
    for k in range(ligacoes[0] + 1, t):
        linha = arquivo.codigo[k]
        for padrao, posicao in _GA_CONTENCAO:
            for m in padrao.finditer(linha):
                antes = linha[:m.start()]
                args = _argumentos(linha[m.end() - 1:])
                alvo = re.search(r"(?<![\w.$])" + v + r"\s*$", antes) if posicao == 0 and m.group(0).startswith(".") \
                    else None
                if alvo and args and _ga_base(arquivo, args[0], k, ini, fim, profundidade + 1):
                    return True
    return False


def _ga_campo_confiavel(arquivo: _Contexto, campo: str) -> bool:
    """A configuration-time field. Integration round 4: ONE field-trust rule for caminho/G-A, `_c8_campo_info`
    (writes only in constructors, no request source in any write, no visible construction site passing request
    data, at least one write)."""
    if arquivo.indice is None or arquivo.lente is None:
        return False
    return _c8_campo_info(arquivo, campo)[0]


# ----------------------------------------------------------------------------------------------------------------
# Ciclo 8b (all names `_gb_`): safe caminho idioms. Hook: one line in `_por_ajudante` (`_gb_credito`), plus the
# value form reached through the existing G-A hook (`_ga_ajudante` calls `_gb_valor`).
# - duplicate joined line: a callback header (line ending in `=> {` / `function (..) {`) whose joined statement only repeats sinks that later lines of the
#   callback report (and judge) on their own (any lens);
# - confined join: a path join whose base is trusted (`_ga_base`) and whose other parts are confined components:
#   clean-to-root (Go `Clean("/"+x)`, TS `path.posix.normalize("/"+x)` / `normalize(x).replace(/^(\.\.(\/|\\|$))+/,
#   "")`, Python `normpath("/"+x).lstrip("/")`), basename family with a fixed suffix or an exiting `..` check,
#   Rust `file_name()`, Rocket `<p..>` PathBuf segments; a trusted `os.DirFS(root)`;
# - D-044: `v := Join(B, ..)` checked right after by `filepath.Rel(B, v)` with a `..` exit;
# - D-057: an inline call of an analysed helper (G-A verdict, no null/error result) as the sink argument.

_GB_SEP_LIT = r"(?:[\"']/[\"']|os\.sep)"
_GB_LIMPA = {  # clean-to-root component forms, per language: (regex, kind)
    "go": ((re.compile(r"(?:filepath|path)\.Clean\(\s*\"/\"\s*\+\s*(?P<v>.+)\)"), "limpa"),),
    "typescript": ((re.compile(r"path\.posix\.normalize\(\s*[\"'`]/[\"'`]\s*\+\s*(?P<v>.+)\)"), "limpa"),
                   (re.compile(r"path(?:\.posix)?\.normalize\((?P<v>.+)\)\.replace\(\s*/\^\(\\\.\\\.\(\\/\|\\\\\|\$\)\)\+/"
                               r"\s*,\s*(?:\"\"|''|``)\s*\)"), "limpa")),
    "python": ((re.compile(r"os\.path\.normpath\(\s*" + _GB_SEP_LIT + r"\s*\+\s*(?P<v>.+)\)\.lstrip\(\s*" + _GB_SEP_LIT
                           + r"\s*\)"), "limpa_raiz"),),
}
_GB_BASE_NOME = {  # basename-family forms
    "go": re.compile(r"(?:filepath|path)\.Base\((?P<v>.+)\)"),
    "typescript": re.compile(r"path(?:\.posix)?\.basename\((?P<v>.+)\)"),
    "python": re.compile(r"os\.path\.basename\((?P<v>.+)\)|(?:pathlib\.)?(?:Pure)?Path\((?P<w>.+)\)\.name"),
    "java": re.compile(r"FilenameUtils\.getName\((?P<v>.+)\)|(?:Paths\.get|Path\.of)\((?P<w>.+)\)\.getFileName\(\)"
                       r"(?:\.toString\(\))?"),
}
_GB_RUST_NOME = re.compile(r"(?:std::path::)?Path::new\((?P<v>.+)\)\.file_name\(\)\s*\?")
_GB_SUFIXO = re.compile(r"(?P<e>.+?)\s*\+\s*(?:\"[^\"/\\\n]+\"|'[^'/\\\n]+')")
_GB_JUNCAO = {  # join calls: (regex, how the base is found, component kinds accepted)
    "go": ((re.compile(r"(?<![\w.])(?:filepath|path)\.Join\("), "arg", {"limpa", "nome", "nome_sufixo", "local"}),),
    "typescript": ((re.compile(r"(?<![\w.$])path(?:\.posix)?\.join\("), "arg", {"limpa", "nome", "nome_sufixo"}),
                   (re.compile(r"(?<![\w.$])path(?:\.posix)?\.resolve\("), "arg", {"nome", "nome_sufixo"})),
    "python": ((re.compile(r"(?<![\w.])os\.path\.join\("), "arg", {"limpa_raiz", "nome", "nome_sufixo"}),),
    "java": ((re.compile(r"\.resolve\("), "receptor", {"nome", "nome_sufixo"}),),
    "rust": ((re.compile(r"\.join\("), "receptor", {"nome", "nome_sufixo", "segmentos"}),),
}
_GB_EMBRULHO_BASE = re.compile(r"^(?:(?:std::path::)?(?:PathBuf::from|Path::new)|Paths\.get|Path\.of|path\.resolve|"
                               r"filepath\.Clean)\(\s*(?P<b>[^(),]+?)\s*\)$")


def _gb_credito(contexto: _Contexto, sinks, i: int) -> bool:
    if contexto.lente is None or contexto.indice is None:
        return False
    if _gb_duplicada(contexto, sinks, i):
        return True
    texto = contexto.logicas[i][0]
    if _instrucao_truncada(contexto.linhas, i):
        return False
    novo = _gb_sem_inline(contexto, texto, i)
    if contexto.lente.id == "caminho" and _gb_so_componente(contexto, i):
        return True
    if contexto.lente.id == "caminho":
        novo = _gb_sem_juncoes(contexto, novo, i)
        if _gb_rel_em_seguida(contexto, i) is not None:
            return True
    if novo == texto:
        return False
    if not any(p.search(novo) for p in sinks):
        return True
    _, args = _candidatos(novo, None)
    return not args and not _identificadores(novo, None, True)


def _gb_duplicada(contexto: _Contexto, sinks, i: int) -> bool:
    """Line i matches no sink itself; its joined statement does only through later lines that match on their own
    (each a signal judged by itself). With those lines blanked, neither the joined text nor its normalized form
    matches any sink."""
    linhas = contexto.linhas
    logica, fim = contexto.logicas[i]
    if fim <= i or any(p.search(linhas[i]) for p in sinks) or not _GA_FECHO.search(contexto.codigo[i]):
        return False  # only a line that opens a callback body: the later lines are whole statements of their own
    partes = [linhas[i]]
    for k in range(i + 1, fim + 1):
        partes.append(" " * len(linhas[k].strip()) if any(p.search(linhas[k]) for p in sinks) else linhas[k].strip())
    reduzido = " ".join(partes)
    normal = _ESPACO_PONTUACAO.sub(r"\1", _QUALIFICADO_JAVA.sub("", reduzido))
    return not any(p.search(reduzido) or p.search(normal) for p in sinks)


def _gb_sem_inline(contexto: _Contexto, texto: str, i: int) -> str:
    """D-057: an inline call `h(..)` of an analysed helper whose every result is credited (G-A verdict) and never
    null/error is replaced by a literal."""
    if contexto.lente.id not in _GA_SINK:
        return texto
    for m in reversed(list(re.finditer(r"(?<![\w$.])(?P<q>(?:(?:self|this)\.)?)(?P<f>[a-z_]\w*)\(", texto))):
        if m.group("f") in _RESERVADAS or m.start() == 0 and contexto.linguagem != "go":
            continue
        definicao = _ga_definicao(contexto, m.group("f"), m.group("q"), i)
        if definicao is None or _ga_sombreado(contexto, m.group("f"), definicao[0], definicao[1]):
            continue
        if _ASSINCRONA.search(contexto.indice.codigo(definicao[0])[definicao[1]]):
            continue
        ok, nulo, falha = _ga_veredito(contexto, *definicao)
        if ok and not nulo and not falha:
            fim = m.start() + _fim_chamada(texto[m.start():])
            texto = texto[:m.start()] + '"x"' + texto[fim:]
    return texto


def _gb_sem_juncoes(contexto: _Contexto, texto: str, i: int) -> str:
    """Replace every confined join (trusted base, confined components) and trusted `os.DirFS(root)` by a literal."""
    ling = contexto.linguagem
    if ling == "go":
        for m in reversed(list(re.finditer(r"(?<![\w.])os\.DirFS\(", texto))):
            fim = m.start() + _fim_chamada(texto[m.start():])
            args = _argumentos(texto[m.start():fim])
            if len(args) == 1 and _gb_base_ok(contexto, args[0], i):
                texto = texto[:m.start()] + '"x"' + texto[fim:]
    for padrao, forma, tipos in _GB_JUNCAO.get(ling, ()):
        for m in reversed(list(padrao.finditer(texto))):
            fim = m.end() - 1 + _fim_chamada(texto[m.end() - 1:])
            if fim > len(texto) or texto[fim - 1:fim] != ")":
                continue
            args = [a.strip() for a in _argumentos(texto[m.end() - 1:fim])]
            if forma == "arg":
                inicio, base, partes = m.start(), args[0] if args else "", args[1:]
            else:
                inicio = _gb_inicio_receptor(texto, m.start())
                base, partes = texto[inicio:m.start()], args
            if inicio is None or not partes or not _gb_base_ok(contexto, base, i):
                continue
            if all(_gb_componente(contexto, p, i, tipos) for p in partes):
                texto = texto[:inicio] + '"x"' + texto[fim:]
    return texto


def _gb_inicio_receptor(texto: str, fim: int) -> int | None:
    """Start of the receiver expression ending at `fim` (a dotted name or one wrapped call like `Path::new("x")`)."""
    m = re.search(r"(?:(?:std::path::)?(?:PathBuf::from|Path::new)|Paths\.get|Path\.of)\([^()]*\)$|"
                  r"(?<![\w$.:])[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*$", texto[:fim])
    return m.start() if m else None


def _gb_base_ok(contexto: _Contexto, base: str, i: int) -> bool:
    base = base.strip().lstrip("&").strip()
    m = _GB_EMBRULHO_BASE.match(base)
    if m:
        base = m.group("b").strip().lstrip("&")
    ini, fim, proprio = _escopo(contexto, i)
    if not proprio:
        return False
    return _ga_base(contexto, base, i, ini, fim, 0)


def _gb_componente(contexto: _Contexto, parte: str, i: int, tipos: set) -> bool:
    parte = parte.strip().lstrip("&").strip()
    if re.fullmatch(r"\"[^\"\n]*\"|'[^'\n]*'", parte):
        return ".." not in parte
    tipo = _gb_tipo(contexto, parte)
    if tipo in tipos and tipo != "nome":
        return True
    sufixo = _GB_SUFIXO.fullmatch(parte)
    if sufixo and "nome_sufixo" in tipos:
        e = sufixo.group("e").strip()
        if _gb_tipo(contexto, e) == "nome" or (re.fullmatch(r"[A-Za-z_]\w*", e)
                                               and _gb_variavel(contexto, e, i, False) == "nome"):
            return True
    if re.fullmatch(r"[A-Za-z_]\w*", parte):
        if "segmentos" in tipos and _gb_segmentos(contexto, parte, i):
            return True
        tipo = _gb_variavel(contexto, parte, i, True)
        return tipo is not None and tipo in tipos
    return False


def _gb_tipo(contexto: _Contexto, e: str) -> str | None:
    """Kind of a confined component expression written inline (balanced, whole expression), or None."""
    e = e.strip()
    if _saldo(e) != 0:
        return None
    for padrao, tipo in _GB_LIMPA.get(contexto.linguagem, ()):
        if padrao.fullmatch(e):
            return tipo
    nome = _GB_BASE_NOME.get(contexto.linguagem)
    if nome is not None and nome.fullmatch(e):
        return "nome"
    if contexto.linguagem == "rust" and _GB_RUST_NOME.fullmatch(e):
        return "nome_rust"
    return None


def _gb_variavel(contexto: _Contexto, x: str, i: int, exige_guarda: bool) -> str | None:
    """Kind of the value of `x` at line i: bound once at top level (dominating, never rebound) to a confined form.
    A basename value counts as confined only behind an exiting check that excludes "..": kind 'nome' then;
    without exige_guarda, a basename value is returned as 'nome' (a literal suffix follows)."""
    ini, _, proprio = _escopo(contexto, i)
    if not proprio:
        return None
    k = _ultima_atribuicao(contexto, x, ini, i)
    if k is None or not _no_topo(contexto, k, i) or k == i:
        return None
    m = re.match(r"\s*(?:(?:let|const|var|final|String|Path)\s+)?(?:mut\s+)?" + re.escape(x)
                 + r"\s*(?::\s*[^=\n]{1,40}?)?\s*:?=\s*(?P<e>.+?)\s*;?\s*$", contexto.codigo[k])
    if not m:
        return None
    tipo = _gb_tipo(contexto, m.group("e"))
    if tipo == "nome_rust":
        return "nome"
    if tipo != "nome":
        return tipo
    if not exige_guarda:
        return "nome"
    v = re.escape(x)
    exclui = re.compile(r"(?<![\w.$])" + v + r"\s*===?\s*[\"']\.\.[\"']|[\"']\.\.[\"']\s*===?\s*" + v + r"(?![\w$])"
                        r"|(?<![\w.$])" + v + r"\s+in\s+[\(\[\{][^\n]*[\"']\.\.[\"']|(?<![\w.$])" + v
                        + r"\.equals\(\s*\"\.\.\"\s*\)|\"\.\.\"\.equals\(\s*" + v + r"\s*\)")
    for t in range(k + 1, i):
        condicao = _condicao(contexto, t)
        if condicao is None or not _no_topo(contexto, t, i) or not _saida(contexto, t):
            continue
        if _CONJUNCAO.search(_sem_textos(condicao)) or _ATRIBUI_EM.search(re.sub(r"[!=<>]==?", " ", _sem_textos(condicao))):
            continue
        if any(exclui.search(p) for p in _disjuntos(condicao.strip().strip("()"), contexto.linguagem)):
            return "nome"
    return None


def _gb_segmentos(contexto: _Contexto, x: str, i: int) -> bool:
    """Rust/Rocket: `x: PathBuf` is a parameter of the enclosing fn and the route attribute binds `<x..>`
    (FromSegments rejects `..`), with x never rebound in the function."""
    ini, _, proprio = _escopo(contexto, i)
    if not proprio or not re.search(r"\b" + re.escape(x) + r"\s*:\s*PathBuf\b", contexto.codigo[ini]):
        return False
    if any(_reatribui(contexto.codigo[t], x) for t in range(ini + 1, i + 1)):
        return False
    for t in range(ini - 1, max(-1, ini - 4), -1):
        linha = contexto.linhas[t].strip()
        if not linha.startswith("#["):
            break
        if re.match(r"#\[(?:get|post|put|delete|patch|head|route)\b", linha) and "<" + x + "..>" in linha:
            return True
    return False


def _gb_rel_em_seguida(contexto: _Contexto, i: int) -> int | None:
    """D-044 (Go): line i is `v := filepath.Join(B, ..)`; before any other use of v, `r, e := filepath.Rel(B2, v)`
    and a top-level exiting guard `e != nil || r == ".." || strings.HasPrefix(r, ".."+sep)` (or a plain ".." prefix)
    follow, B2 trusted. Every later use of v sits behind that guard. Returns the first line after the guard."""
    if contexto.linguagem != "go":
        return None
    m = re.match(r"\s*(?P<v>[a-z_]\w*)\s*:?=\s*filepath\.Join\(", contexto.codigo[i])
    if not m:
        return None
    v = m.group("v")
    uso = re.compile(r"(?<![\w.])" + re.escape(v) + r"\b")
    ini, fim, proprio = _escopo(contexto, i)
    if not proprio:
        return None
    rel = None
    for t in range(i + 1, min(fim, i + 12)):
        linha = contexto.codigo[t]
        if not linha.strip():
            continue
        if rel is None:
            r = re.match(r"\s*(?P<r>\w+)\s*,\s*(?P<e>\w+)\s*:?=\s*filepath\.Rel\(\s*(?P<b>[\w.]+)\s*,\s*" + re.escape(v)
                         + r"\s*\)\s*$", linha)
            if not r or not _no_topo(contexto, t, t + 1) or not _gb_base_ok(contexto, r.group("b"), t):
                return None
            rel = r
            continue
        if uso.search(linha):
            return None
        condicao = _condicao(contexto, t)
        depois = next((u for u in range(t + 1, fim + 1) if contexto.codigo[u].strip()
                       and _recuo(contexto.codigo[u]) <= _recuo(linha) and not contexto.codigo[u].lstrip().startswith("}")),
                      None)
        if condicao is None or depois is None or not _no_topo(contexto, t, depois) or not _saida(contexto, t):
            return None
        partes = {re.sub(r"\s+", "", p) for p in _disjuntos(condicao.strip(), "go")}
        r_, e_ = rel.group("r"), rel.group("e")
        erro = e_ + "!=nil" in partes
        prefixo = ("strings.HasPrefix(" + r_ + ',"..")') in partes or (
            r_ + '==".."' in partes and any(p in partes for p in (
                "strings.HasPrefix(" + r_ + ',".."+string(filepath.Separator))',
                "strings.HasPrefix(" + r_ + ',"../")', "strings.HasPrefix(" + r_ + ',".."+"/")')))
        ok = erro and prefixo and not any(_reatribui(contexto.codigo[u], v) for u in range(t + 1, fim + 1))
        return depois if ok else None
    return None


def _gb_valor(contexto: _Contexto, x: str, j: int) -> bool:
    """`x` is bound once at top level (dominating j) to a confined join (caminho)."""
    if contexto.lente.id != "caminho":
        return False
    ini, _, proprio = _escopo(contexto, j)
    if not proprio:
        return False
    k = _ultima_atribuicao(contexto, x, ini, j)
    if k is None or not _no_topo(contexto, k, j):
        return False
    depois = _gb_rel_em_seguida(contexto, k)
    if depois is not None and j >= depois:
        return True  # D-044: checked by filepath.Rel right after its join
    m = re.match(r"\s*(?:(?:let|const|var|final)\s+)?(?:[A-Z]\w*\s+)?(?:mut\s+)?" + re.escape(x)
                 + r"\s*(?::\s*[^=\n]{1,40}?)?\s*:?=\s*(?P<e>.+?)\s*;?\s*$", contexto.logicas[k][0])
    if not m or _instrucao_truncada(contexto.linhas, k):
        return False
    return _gb_sem_juncoes(contexto, m.group("e"), k).strip() == '"x"'


def _gb_cabecalho(arquivo: _Contexto, ini: int) -> str:
    """Text of the function header starting at line ini (its parameter list), without the body."""
    if arquivo.linguagem == "python":
        partes = []
        for k in range(ini, min(len(arquivo.codigo), ini + 8)):
            partes.append(arquivo.codigo[k])
            if _saldo(" ".join(partes)) <= 0 and _sem_textos(arquivo.codigo[k]).rstrip().endswith(":"):
                break
        return " ".join(partes)
    return " ".join(arquivo.codigo[ini:ini + 4]).split("{")[0]


def _gb_so_componente(contexto: _Contexto, i: int) -> bool:
    """The statement only binds a name to a confined component form (clean-to-root / basename family): no I/O
    happens here, and every later use of the name is a signal judged on its own."""
    m = re.match(r"\s*(?:(?:let|const|var|final|String|Path)\s+)?(?:mut\s+)?[A-Za-z_]\w*\s*(?::\s*[^=\n]{1,40}?)?\s*:?=\s*"
                 r"(?P<e>.+?)\s*;?\s*$", contexto.logicas[i][0])
    return bool(m) and _gb_tipo(contexto, m.group("e")) in ("limpa", "limpa_raiz")



# ---------------------------------------------------------------- G3 (cycle 8): ssrf_xxe_redirect classes
# C1 exact-host allowlist, C8 join onto a trusted base + origin equality, C4 resolve/check-all/pin, C5 connect-time
# IP hook, C9 custom XML entity resolver without I/O, C7 option-object merge order. Every credit is reached only from
# the one `_g3_credito` hook in `_por_ajudante` (ssrf_xxe_redirect only); results are memoized per file view of one
# selection and every whole-file scan is charged to the work budget.

def _g3_gastar(contexto: _Contexto, texto) -> None:
    """Charge one whole-file scan: 1/8 unit per character, plus one (bounds real work on very long lines too)."""
    if contexto.indice is not None:
        n = len(texto) if isinstance(texto, str) else sum(len(l) + 1 for l in texto)
        contexto.indice.gastar(n // 8 + 1)


def _g3_memo(contexto: _Contexto, chave: tuple, calculo):
    """Per-file, per-selection memo (a key in progress reads as 'not credited': recursion fails closed)."""
    chave = ("g3",) + chave
    if chave not in contexto._buscas:
        contexto._buscas[chave] = False
        contexto._buscas[chave] = calculo()
    return contexto._buscas[chave]


def _g3_inteiro(contexto: _Contexto) -> bool:
    """The context is a whole analysed file (not a helper-body summary view)."""
    ind = contexto.indice
    return ind is not None and contexto.caminho in ind.arquivos and ind.codigo(contexto.caminho) is contexto.codigo


def _g3_instrucao(codigo: list[str], j: int, limite: int = 40) -> tuple[str, int]:
    """Statement starting at line j joined until (), [] and {} balance and no trailing operator continues it."""
    texto, nivel, k = "", 0, j
    while k < len(codigo) and k - j < limite:
        sem = _sem_textos(codigo[k])
        texto = (texto + " " + codigo[k].strip()) if texto else codigo[k]
        nivel += sum(sem.count(c) for c in "([{") - sum(sem.count(c) for c in ")]}")
        proxima = codigo[k + 1].strip() if k + 1 < len(codigo) else ""
        if nivel <= 0 and not sem.rstrip().endswith(("||", "&&", "+", ",", "\\", "=", ".")) \
                and not proxima.startswith((".", "||", "&&", "+", "?", ":")):
            return texto, k
        k += 1
    return texto, k


_G3_LIGA = (r"^\s*(?:(?:let|const|var|final|val|mut|static|pub|private|public|protected|readonly|export)\s+)*"
            r"(?:[\w.<>\[\]?]+(?:<[^=\n]{{0,80}}>)?\s+)?(?:\*\s*)?{n}(?:\s*,\s*\w+)?(?:\s*:\s*[^=\n]{{1,80}})?\s*:?="
            r"(?![=>])\s*(?P<r>.+?)\s*;?\s*$")


def _g3_rhs(contexto: _Contexto, nome: str, j: int) -> str | None:
    """Right-hand side of the (single) binding of `nome` at line j (whole statement), or None."""
    texto, _ = _g3_instrucao(contexto.codigo, j)
    m = re.match(_G3_LIGA.format(n=re.escape(nome)), texto, re.S)
    return m.group("r").strip() if m else None


def _g3_ligacoes(contexto: _Contexto, nome: str, ini: int, fim: int) -> list[int]:
    """Lines of the function that (re)bind or mutate `nome` (assignments, `x.f = ..`, `x[k] = ..`, setters, push)."""
    n = re.escape(nome)
    muta = re.compile(r"(?<![\w$.])" + n + r"\s*(?:\.\s*\w+\s*|\[[^\]\n]*\]\s*)(?:[-+*/|&]|<<|>>)?=(?![=>])|"
                      r"(?<![\w$.])" + n + r"\s*\.\s*(?:set_\w+|set[A-Z]\w*|clear|remove|discard|pop|delete|"
                      r"splice|unshift)\s*\(|\bdelete\(\s*" + n + r"\s*,")
    continua = _g3_continuacoes(contexto)
    morsa = re.compile(r"(?<![\w$.])" + n + r"\s*:=")
    return [j for j in range(ini, fim + 1)
            if (_reatribui(contexto.codigo[j], nome) if j not in continua else morsa.search(_sem_textos(contexto.codigo[j])))
            or muta.search(_sem_textos(contexto.codigo[j]))]


def _g3_continuacoes(contexto: _Contexto) -> frozenset:
    """Lines that continue a statement opened on an earlier line (inside `(`/`[` or after a trailing operator): their
    `name, value,` argument lists are not destructuring bindings."""
    def calcular():
        codigo, saida, nivel = contexto.codigo, set(), 0
        _g3_gastar(contexto, codigo)
        for k, linha in enumerate(codigo):
            if nivel > 0:
                saida.add(k)
            sem = _sem_textos(linha)
            nivel = max(0, nivel + sem.count("(") + sem.count("[") - sem.count(")") - sem.count("]"))
            if nivel == 0 and sem.rstrip().endswith(("||", "&&", "+", "\\")) and k + 1 < len(codigo):
                saida.add(k + 1)
        return frozenset(saida)
    return _g3_memo(contexto, ("continuacoes",), calcular)


def _g3_escopo(contexto: _Contexto, i: int) -> tuple[int, int, bool]:
    """`_escopo` of line i, skipping a one-line callback opened on line i itself (the call's arguments live outside)."""
    ini, fim, proprio = _escopo(contexto, i)
    if proprio and ini == fim == i and i > 0:
        fora = _escopo(contexto, i - 1)
        if fora[2] and fora[0] < i <= fora[1]:
            return fora
    if (not proprio or ini == fim) and contexto.linguagem == "rust":
        return _g3_memo(contexto, ("escopo_rs", i), lambda: _g3_fn_rust(contexto, i) or (ini, fim, proprio))
    return ini, fim, proprio


_G3_FN_RS = re.compile(r"\s*(?:pub(?:\([^()]*\))?\s+)?(?:const\s+)?(?:async\s+)?(?:unsafe\s+)?fn\s+[a-z_]\w*")


def _g3_fn_rust(contexto: _Contexto, i: int) -> tuple[int, int, bool] | None:
    """Rust fn whose signature spans several lines (the engine's fn index sees only its first line): nearest
    `fn` header above line i whose body (opened by the first `) [-> T] {` line) contains line i."""
    codigo = contexto.codigo
    for j in range(i, -1, -1):
        if not _G3_FN_RS.match(codigo[j]):
            continue
        k = next((k for k in range(j, min(i, j + 40) + 1) if re.search(r"\)\s*(?:->\s*[^{};]+)?\{\s*$", codigo[k])), None)
        if k is None or any("{" in codigo[x] or ";" in codigo[x] for x in range(j, k)):
            return None
        fim = _fim_chaves(codigo, k)
        return (j, fim, True) if k < i <= fim else None
    return None


def _g3_unica(contexto: _Contexto, nome: str, i: int) -> tuple[int, str] | None:
    """(line, rhs) of the only binding of local `nome` in the function of line i, placed before i, never mutated."""
    ini, fim, proprio = _g3_escopo(contexto, i)
    if not proprio or not re.fullmatch(r"[A-Za-z_]\w*", nome or ""):
        return None
    ligs = _g3_ligacoes(contexto, nome, ini, fim)
    if len(ligs) != 1 or not ini < ligs[0] < i:
        return None
    rhs = _g3_rhs(contexto, nome, ligs[0])
    return (ligs[0], rhs) if rhs is not None else None


def _g3_if_que_sai(contexto: _Contexto, h: int, sinks=()) -> tuple[str, int] | None:
    """(condition, last body line) of the `if` at line h whose body always exits (header on one or more lines)."""
    codigo, python = contexto.codigo, contexto.linguagem == "python"
    if not _IF_SIMPLES.match(codigo[h]):
        return None
    fim_h = _fim_da_instrucao(codigo, h)
    if fim_h == h:
        c = _condicao(contexto, h)
        return (c, _fim_do_if(contexto, h)) if c is not None and _saida(contexto, h) else None
    texto = " ".join(l.strip() for l in codigo[h:fim_h + 1])
    m = re.match(r"\s*if\s*(?P<c>.*?)\s*:\s*$", texto, re.S) if python else (
        re.match(r"\s*if\s*(?P<c>\(.*\))\s*\{\s*$", texto, re.S) or re.match(r"\s*if\s+(?P<c>[^{]*?)\s*\{\s*$", texto, re.S))
    if not m:
        return None
    if python:
        fim = fim_h
        for j in range(fim_h + 1, len(codigo)):
            if codigo[j].strip() and _recuo(codigo[j]) <= _recuo(codigo[h]):
                break
            fim = j
        corpo = codigo[fim_h + 1:fim + 1]
    else:
        fim = _fim_chaves(codigo, h)
        corpo = codigo[fim_h + 1:fim]
    corpo = [_sem_textos(l).strip() for l in corpo if l.strip()]
    if not corpo or not _sai_em(";".join(corpo)) or any(p.search(l) for l in corpo for p in sinks):
        return None
    c = m.group("c")
    return (c[1:-1] if not python and c.startswith("(") and _fim_agrupamento(c) == len(c) else c), fim


def _g3_domina(contexto: _Contexto, h: int, i: int) -> bool:
    """Line h is on every path to line i inside their function: same or enclosing block, no sibling branch opened
    between them (else/catch/case/except), no brace-less header right before h."""
    ini, fim, proprio = _g3_escopo(contexto, i)
    if not (proprio and ini < h < i):
        return False
    if contexto.linguagem == "python":
        return _domina(contexto, h, i)
    codigo = contexto.codigo
    niveis, base = _niveis(contexto, ini, fim)
    if base is None or niveis[h][0] < base[0] or codigo[h].lstrip().startswith("}"):
        return False
    anterior = next((_sem_textos(codigo[j]).strip() for j in range(h - 1, ini - 1, -1) if codigo[j].strip()), "")
    if _CABECA_SEM_CHAVES.match(anterior) and not anterior.endswith(("{", ";", "}")):
        return False
    d = niveis[h][0]
    return all(niveis[j][0] > d or (niveis[j][0] == d and not _IRMAO_C.match(codigo[j])) for j in range(h + 1, i + 1))


def _g3_guardas(contexto: _Contexto, de: int, i: int) -> list[tuple[int, str]]:
    """(line, condition) of every exiting `if` after line `de` that dominates line i and ends before it."""
    def calcular():
        sinks = dict(contexto.lente.sinks).get(contexto.linguagem, ()) if contexto.lente is not None else ()
        saida = []
        for h in range(de + 1, i):
            if not _IF_SIMPLES.match(contexto.codigo[h]):
                continue
            r = _g3_if_que_sai(contexto, h, sinks)
            if r and r[1] < i and _g3_domina(contexto, h, i):
                saida.append((h, r[0]))
        return saida
    return _g3_memo(contexto, ("guardas", de, i), calcular)


def _g3_negacao(clausula: str) -> tuple[str, bool]:
    """Clause without outer parentheses and leading `!`/`not` (second item: an odd number of negations)."""
    c, neg = _sem_parenteses_externos(clausula), False
    while True:
        m = re.fullmatch(r"(?:!\s*|not\s+)(?P<x>.+)", c, re.S)
        if not m or (m.group(0).startswith("!") and m.group("x").startswith("=")):
            return c, neg
        c, neg = _sem_parenteses_externos(m.group("x")), not neg


_G3_SEGUE = re.compile(r"follow_redirects\s*=\s*True|allow_redirects\s*=\s*True|Redirect\.(?:ALWAYS|NORMAL)\b|"
                       r"CheckRedirect\s*:\s*func\s*\([^)]*\)\s*error\s*\{\s*return\s+nil\b|redirect\s*:\s*[\"']follow[\"']|"
                       r"followRedirects?\s*:\s*true|maxRedirects\s*:\s*[1-9]|redirect::Policy::(?:limited|custom)|"
                       r"\.redirect\(\s*(?:reqwest::)?(?:redirect::)?Policy::(?:limited|custom)")


def _g3_segue_redirects(contexto: _Contexto) -> bool:
    """The file visibly configures some client to follow redirects (defaults are neither credited nor penalized)."""
    def calcular():
        _g3_gastar(contexto, contexto.texto)
        return any(_G3_SEGUE.search(l) for l in contexto.codigo)
    return _g3_memo(contexto, ("segue",), calcular)


def _g3_base_confiavel(contexto: _Contexto, expr: str, i: int) -> bool:
    """C8 base B. P4 GLUE POINT: operator config/env bases (P4) are accepted here once the P4 line is merged; for now
    only a literal absolute URL constant (P6): a literal `scheme://host[:port][/path]`, a proven literal constant
    bound to one, or a name bound once in the function to a parse of one (`Url::parse(C)`, `new URL(C)`,
    `URI.create(C)`, `urlparse(C)`)."""
    e = re.sub(r"^\s*&\s*", "", expr.strip())
    lit = re.fullmatch(r"\"([^\"\\\n]*)\"|'([^'\\\n]*)'", e)
    if lit:
        return _ORIGEM_LITERAL.fullmatch(next(g for g in lit.groups() if g is not None)) is not None
    if re.fullmatch(r"(?:self|this)\.[A-Za-z_]\w*", e) and _base_de_config(contexto, e):
        return True  # integration P4 glue: a field only ever assigned from env/config (F-155 DI/config base)
    if not re.fullmatch(r"[A-Za-z_]\w*", e):
        return False
    if _base_de_config(contexto, e) and not _sombreado_ate(contexto, e, i):
        return True  # integration P4 glue: an immutable constant bound to env/config reads (`_LENTES_P4` scope)
    if _constante_literal(contexto, e) and not _sombreado_ate(contexto, e, 0):
        valor = _valor_literal(contexto, e)
        return valor is not None and _ORIGEM_LITERAL.fullmatch(valor) is not None
    ini, fim, proprio = _g3_escopo(contexto, i)
    return proprio and e in _bases_constantes(contexto, ini, fim)


# ---------------------------------------------------------------- C1: exact-host allowlist on the parsed URL

_G3_PARSE = {
    "python": (r"(?:urllib\.parse\.|parse\.)?(?:urlsplit|urlparse)\(", r""),
    "java": (r"(?:new\s+URI|URI\.create|new\s+URL)\(", r"(?:\.\s*normalize\(\s*\))?"),
    "go": (r"url\.(?:Parse|ParseRequestURI)\(", r""),
    "typescript": (r"new\s+URL\(", r""),
    "rust": (r"(?:url::)?Url::parse\(", r"(?:\?|\.unwrap\(\)|\.expect\([^()]*\)|\.ok\(\)\?|\.map_err\(.*\)\s*\?)"),
}
_G3_HOST = {"python": r"\.hostname", "java": r"\.getHost\(\)", "go": r"\.Hostname\(\)", "typescript": r"\.(?:hostname|host)",
            "rust": r"\.host_str\(\)"}
_G3_SERIAL = {"python": r"(?:\.geturl\(\))?", "java": r"(?:\.toString\(\)|\.toURL\(\))?", "go": r"\.String\(\)",
              "typescript": r"(?:\.href|\.toString\(\))?", "rust": r"(?:\.as_str\(\)|\.to_string\(\)|\.clone\(\))?"}


def _g3_parse(ling: str, rhs: str) -> list[str] | None:
    """Arguments of `rhs` when it is exactly a URL parse call (plus an allowed error-propagation suffix)."""
    if ling not in _G3_PARSE or rhs is None:
        return None
    inicio, sufixo = _G3_PARSE[ling]
    r = rhs.strip()
    if not re.match(inicio, r):
        return None
    fim = _fim_chamada(r)
    if fim >= len(r) and not r.endswith(")"):
        return None
    if not re.fullmatch(sufixo, r[fim:].strip().rstrip(";").strip(), re.S):
        return None
    return [a.strip() for a in _argumentos(r[:fim])]


def _g3_parseado(contexto: _Contexto, nome: str, i: int) -> int | None:
    """Line of the only binding of `nome` (function of line i, before i, never mutated) to a URL parse."""
    u = _g3_unica(contexto, nome, i)
    return u[0] if u and _g3_parse(contexto.linguagem, u[1]) is not None else None


def _g3_expr_host(ling: str, e: str, p: str) -> bool:
    """`e` is the host of parsed URL `p`, optionally lowercased once and/or with a null default."""
    e = e.strip()
    for _ in range(4):
        anterior = e
        e = _sem_parenteses_externos(re.sub(r"^&\s*", "", e))
        if ling == "python":
            e = re.sub(r"^(.*?)\.lower\(\)$|^(.*?)\s+or\s+(?:\"\"|'')$", lambda m: m.group(1) or m.group(2), e, flags=re.S)
        elif ling == "java":
            t = re.fullmatch(r"(?P<a>.+?)\s*==\s*null\s*\?\s*\"\"\s*:\s*(?P<b>.+)", e, re.S)
            if t and re.fullmatch(re.escape(p) + _G3_HOST[ling], t.group("a").strip()):
                e = t.group("b")
            e = re.sub(r"^(.*?)\.toLowerCase\(\s*(?:Locale\.\w+)?\s*\)$", r"\1", e, flags=re.S)
        elif ling == "go":
            e = re.sub(r"^strings\.ToLower\((.*)\)$", r"\1", e, flags=re.S)
        elif ling == "typescript":
            e = re.sub(r"^(.*?)\.toLowerCase\(\)$|^(.*?)\s*\?\?\s*(?:\"\"|'')$", lambda m: m.group(1) or m.group(2), e,
                       flags=re.S)
        elif ling == "rust":
            e = re.sub(r"^(.*?)\.(?:unwrap_or\(\s*\"\"\s*\)|unwrap_or_default\(\)|to_ascii_lowercase\(\)|to_lowercase\(\))$",
                       r"\1", e, flags=re.S)
        if e == anterior:
            break
    return re.fullmatch(re.escape(p) + _G3_HOST.get(ling, r"(?!)"), e.strip()) is not None


def _g3_e_host(contexto: _Contexto, e: str, p: str, h: int) -> bool:
    """`e` is p's host expression, or a local alias bound once (before line h) to one."""
    if _g3_expr_host(contexto.linguagem, e, p):
        return True
    nome = re.sub(r"^&\s*", "", e.strip())
    u = _g3_unica(contexto, nome, h) if re.fullmatch(r"[A-Za-z_]\w*", nome) else None
    return bool(u) and _g3_expr_host(contexto.linguagem, u[1], p)


_G3_ITENS = r"\s*(?:(?:\"[^\"\\\n]+\"|'[^'\\\n]+')\s*,\s*)*(?:\"[^\"\\\n]+\"|'[^'\\\n]+')\s*,?\s*"


def _g3_colecao(contexto: _Contexto, nome: str) -> bool:
    """C1 rule 3: `nome` is a file-level constant collection of string literals (set/frozenset/tuple/list, Set.of,
    new Set([..]), array literal, map[string]bool{..: true}, Rust array/HashSet::from), bound once in the analysed
    files, never mutated. A Python str (substring `in`) is not a collection."""
    def calcular():
        if contexto.indice is None or not re.fullmatch(r"[A-Za-z_]\w*", nome):
            return False
        codigo, ling = contexto.codigo, contexto.linguagem
        _g3_gastar(contexto, codigo)
        ligs = _g3_ligacoes(contexto, nome, 0, len(codigo) - 1)
        if len(ligs) != 1 or contexto._chave("funcao", ligs[0])[0] == "funcao":
            return False
        texto, _ = _g3_instrucao(codigo, ligs[0])
        cabeca = texto.split("=", 1)[0]
        r = _g3_rhs(contexto, nome, ligs[0])
        if r is None:
            return False
        r = re.sub(r"\s*as\s+const\s*$", "", r.strip())
        itens = _G3_ITENS
        formas = {
            "python": r"(?:frozenset|set|tuple)\(\s*[\[{(]" + itens + r"[\]})]\s*\)|\{" + itens + r"\}|\[" + itens + r"\]|"
                      r"\(\s*(?:(?:\"[^\"\\\n]+\"|'[^'\\\n]+')\s*,\s*)+(?:(?:\"[^\"\\\n]+\"|'[^'\\\n]+')\s*)?\)",
            "java": r"(?:Set|List)\.of\(" + itens + r"\)",
            "typescript": r"(?:Object\.freeze\()?(?:new\s+Set\(\s*\[" + itens + r"\]\s*\)|\[" + itens + r"\])\)?",
            "go": r"map\[string\]bool\s*\{\s*(?:\"[^\"\\\n]+\"\s*:\s*true\s*,\s*)*\"[^\"\\\n]+\"\s*:\s*true\s*,?\s*\}",
            "rust": r"&?\[" + itens + r"\]|(?:std::collections::)?HashSet::from\(\s*\[" + itens + r"\]\s*\)",
        }
        if not re.fullmatch(formas.get(ling, r"(?!)"), r, re.S):
            return False
        if ling == "typescript" and not re.search(r"\bconst\b", cabeca):
            return False
        if ling == "rust" and (not re.search(r"\b(?:const|static)\b", cabeca) or re.search(r"\bmut\b", cabeca)):
            return False
        mutam, go_soltos = _g3_mutadores(contexto, nome)
        return not mutam and not (go_soltos - {contexto.caminho})
    return _g3_memo(contexto, ("colecao", nome), calcular)


def _g3_memo_selecao(contexto: _Contexto, chave: tuple, calculo):
    """Per-selection memo shared by every file (cross-file facts are computed once, not once per file)."""
    memo = vars(contexto.indice).setdefault("_g3_memo", {})
    if chave not in memo:
        memo[chave] = False
        memo[chave] = calculo()
    return memo[chave]


def _g3_mutadores(contexto: _Contexto, nome: str) -> tuple[frozenset, frozenset]:
    """Analysed files that may mutate or rebind module constant `nome`: a mutating method call, an item write, or a
    qualified rebinding (`mod.NAME = ..`); second item: Go files with an unqualified write (package scope is shared)."""
    def calcular():
        n = re.escape(nome)
        muta = re.compile(r"(?<![\w$])(?:\w+\.)?" + n + r"\s*(?:\.\s*(?:add|update|append|extend|insert|push|put|set|clear|"
                          r"remove|discard|pop|delete|splice|unshift|difference_update|intersection_update)\s*\(|"
                          r"\[[^\]\n]*\]\s*=(?!=))|\bdelete\(\s*" + n + r"\s*,|\bglobal\s+(?:\w+\s*,\s*)*" + n + r"\b|"
                          r"(?<![\w$])\w+\." + n + r"\s*(?:[-+|&]|\|\|)?=(?![=>])")
        solto = re.compile(r"(?<![\w$.])" + n + r"\s*(?:[-+|&]|\|\|)?=(?![=>])")
        saida, soltos = set(), set()
        for c in sorted(contexto.indice.com_palavra(nome)):
            ling, outro = contexto.indice.arquivos[c][0], contexto.indice.codigo(c)
            _g3_gastar(contexto, outro)
            if any(muta.search(_sem_textos(l)) for l in outro):
                saida.add(c)
            if ling == "go" and any(solto.search(_sem_textos(l)) for l in outro):
                soltos.add(c)
        return frozenset(saida), frozenset(soltos)
    return _g3_memo_selecao(contexto, ("mutadores", nome), calcular)


def _g3_fora_da_lista(contexto: _Contexto, clausula: str, p: str, h: int) -> bool:
    """C1 rule 3: the clause holds exactly when p's host is NOT in a proven constant collection (or differs from a
    literal host)."""
    c, neg = _g3_negacao(clausula)
    ling = contexto.linguagem
    m = None
    if ling == "python":
        m = re.fullmatch(r"(?P<h>.+?)\s+(?P<n>not\s+)?in\s+(?P<c>[A-Za-z_]\w*)", c, re.S)
        if m:
            neg = neg != bool(m.group("n"))
    elif ling == "go":
        m = re.fullmatch(r"(?P<c>[A-Za-z_]\w*)\[(?P<h>.+)\]", c, re.S)
    else:
        m = re.fullmatch(r"(?P<c>[A-Za-z_]\w*)\s*\.\s*(?:contains|has|includes)\((?P<h>.+)\)", c, re.S)
        if m and _fim_chamada(c[m.start("c"):]) != len(c) - m.start("c"):
            m = None
    if m:
        return neg and _g3_e_host(contexto, m.group("h"), p, h) and _g3_colecao(contexto, m.group("c"))
    lit = r"(?:\"[A-Za-z0-9.-]+\"|'[A-Za-z0-9.-]+')"
    eq = re.fullmatch(r"(?P<a>.+?)\s*(?P<o>!==?|===?)\s*(?P<b>.+)", c, re.S)
    if eq:
        a, b = eq.group("a").strip(), eq.group("b").strip()
        h_e = a if re.fullmatch(lit, b) else b if re.fullmatch(lit, a) else None
        return h_e is not None and (neg != eq.group("o").startswith("!")) and _g3_e_host(contexto, h_e, p, h)
    if ling == "java":
        q = re.fullmatch(r"(?P<l>" + lit + r")\.equals(?:IgnoreCase)?\((?P<h>.+)\)|(?P<h2>.+)\.equals(?:IgnoreCase)?\((?P<l2>"
                         + lit + r")\)", c, re.S)
        if q:
            return neg and _g3_e_host(contexto, q.group("h") or q.group("h2"), p, h)
    return False


def _g3_esquema_fora(contexto: _Contexto, clausula: str, p: str) -> bool:
    """C1 rule 5: the clause holds when p's scheme is not http(s) (`!=`, `not in (..)`, `!"https".equals(..)`, or a
    conjunction of such inequalities)."""
    partes = _conjuntos(_sem_parenteses_externos(clausula), contexto.linguagem)
    if len(partes) > 1:
        return all(_g3_esquema_fora(contexto, x, p) for x in partes)
    c, neg = _g3_negacao(clausula)
    v, ling = re.escape(p), contexto.linguagem
    esq = {"python": v + r"\.scheme", "java": v + r"\.getScheme\(\)", "go": v + r"\.Scheme", "typescript": v + r"\.protocol",
           "rust": v + r"\.scheme\(\)"}.get(ling)
    if esq is None:
        return False
    lit = r"[\"']https?:?[\"']"
    m = re.fullmatch(r"(?:" + esq + r"\s*(?P<o>!==?|===?)\s*" + lit + r"|" + lit + r"\s*(?P<o2>!==?|===?)\s*" + esq + r")", c)
    if m and ling != "java":
        return neg != (m.group("o") or m.group("o2")).startswith("!")
    if ling == "python":
        t = re.fullmatch(esq + r"\s+(?P<n>not\s+)?in\s+[(\[{]\s*" + lit + r"\s*(?:,\s*" + lit + r"\s*)*,?\s*[)\]}]", c)
        return bool(t) and neg != bool(t.group("n"))
    if ling == "java":
        t = re.fullmatch(lit + r"\.equals(?:IgnoreCase)?\(\s*" + esq + r"\s*\)|" + esq + r"\.equals(?:IgnoreCase)?\(\s*"
                         + lit + r"\s*\)", c)
        return bool(t) and neg
    return False


def _g3_c1_guardado(contexto: _Contexto, p: str, j: int, i: int) -> bool:
    """C1 rules 3-5: exiting `if`s after p's parse (line j) dominating line i reject a host outside a constant
    collection and a scheme other than http(s)."""
    def calcular():
        host = esquema = False
        for h, cond in _g3_guardas(contexto, j, i):
            for d in _disjuntos(cond, contexto.linguagem):
                host = host or _g3_fora_da_lista(contexto, d, p, h)
                esquema = esquema or _g3_esquema_fora(contexto, d, p)
        return host and esquema
    return _g3_memo(contexto, ("c1_guarda", p, j, i), calcular)


_G3_CAMPOS = {"python": r"\.(?:path|query|fragment|params)", "java": r"\.(?:getRawPath|getRawQuery|getPath|getQuery)\(\)",
              "go": r"\.(?:Path|RawQuery|EscapedPath\(\)|RequestURI\(\)|Fragment)", "typescript": r"\.(?:pathname|search|hash)",
              "rust": r"\.(?:path\(\)|query\(\)\.unwrap_or\(\s*\"\"\s*\))"}


def _g3_campo(contexto: _Contexto, e: str, p: str) -> bool:
    """A path/query part of p, optionally with a literal default (`or "/"`, `|| "/"`), or a literal."""
    e = _sem_parenteses_externos(e.strip())
    if re.fullmatch(r"\"[^\"\\\n{}$]*\"|'[^'\\\n{}]*'", e):
        return True
    e = re.sub(r"\s*(?:\bor\b|\|\||\?\?)\s*(?:\"[^\"\n]*\"|'[^'\n]*')$", "", e)
    return re.fullmatch(re.escape(p) + _G3_CAMPOS.get(contexto.linguagem, r"(?!)"), e.strip()) is not None


def _g3_partes(contexto: _Contexto, rhs: str) -> list[tuple[str, str]] | None:
    """(kind, text) pieces of a string built by f-string/template/`+`/format!: ('lit', s) or ('expr', e)."""
    r, ling = rhs.strip(), contexto.linguagem
    f = re.fullmatch(r"[fF]\"([^\"\\\n]*)\"|[fF]'([^'\\\n]*)'", r) if ling == "python" else \
        re.fullmatch(r"\x60([^\x60\\\n]*)\x60", r) if ling == "typescript" else None
    if f:
        corpo, partes = next(g for g in f.groups() if g is not None), []
        abre = r"\{" if ling == "python" else r"\$\{"
        for k, pedaco in enumerate(re.split(abre + r"([^{}]*)\}", corpo)):
            if k % 2:
                partes.append(("expr", pedaco))
            elif pedaco:
                if "{" in pedaco or "}" in pedaco:
                    return None
                partes.append(("lit", pedaco))
        return partes
    if ling == "rust":
        m = re.fullmatch(r"format!\(\s*\"(?P<f>[^\"\\\n]*)\"\s*,(?P<a>.*)\)", r, re.S)
        if not m:
            return None
        args = [a.strip() for a in _argumentos("(" + m.group("a") + ")") if a.strip()]
        pedacos = re.split(r"\{\}", m.group("f"))
        if len(pedacos) != len(args) + 1 or re.search(r"[{}]", "".join(pedacos)):
            return None
        partes = []
        for k, pedaco in enumerate(pedacos):
            if pedaco:
                partes.append(("lit", pedaco))
            if k < len(args):
                partes.append(("expr", args[k]))
        return partes
    termos = _topo(_sem_textos(r).replace("+", ";")) if "+" in r else None
    if not termos or len(termos) < 2:
        return None
    partes, k = [], 0
    for t in termos:
        bruto = r[k:k + len(t)]
        k += len(t) + 1
        lit = re.fullmatch(r"\s*(?:\"([^\"\\\n]*)\"|'([^'\\\n]*)')\s*", bruto)
        partes.append(("lit", next(g for g in lit.groups() if g is not None)) if lit else ("expr", bruto.strip()))
    return partes


def _g3_reconstrucao(contexto: _Contexto, rhs: str, i: int) -> str | None:
    """C1 rule 6: `rhs` rebuilds a URL as "<literal scheme>://" + H + <path/query parts of P>, H being P's checked
    host: returns P."""
    partes = _g3_partes(contexto, rhs)
    if not partes or len(partes) < 2 or partes[0][0] != "lit" or not re.fullmatch(r"https?://", partes[0][1]) \
            or partes[1][0] != "expr":
        return None
    host = partes[1][1]
    ini, _, proprio = _g3_escopo(contexto, i)
    if not proprio:
        return None
    for p in sorted(set(re.findall(r"(?<![\w$.])([A-Za-z_]\w*)\s*\.", rhs + " " + host))):
        if _g3_parseado(contexto, p, i) is None or not _g3_e_host(contexto, host, p, i):
            continue
        resto = partes[2:]
        if resto and resto[0][0] == "lit" and not resto[0][1].startswith(("/", "?", "#")):
            continue
        if all(t == "lit" and not re.search(r"[@\\]", x) or t == "expr" and _g3_campo(contexto, x, p) for t, x in resto):
            return p
    return None


def _g3_t_reconstruido(contexto: _Contexto, nome: str, i: int) -> str | None:
    """`nome` is first bound to a rebuild (rule 6) and then only extended with `+=` of P's parts: returns P."""
    ini, fim, proprio = _g3_escopo(contexto, i)
    if not proprio or not re.fullmatch(r"[A-Za-z_]\w*", nome):
        return None
    ligs = [j for j in _g3_ligacoes(contexto, nome, ini, fim) if j < i or j == i]
    depois = [j for j in _g3_ligacoes(contexto, nome, ini, fim) if j > i]
    if not ligs or depois and _lacos(contexto, ini, i):
        return None
    rhs = _g3_rhs(contexto, nome, ligs[0])
    p = _g3_reconstrucao(contexto, rhs, ligs[0]) if rhs else None
    if p is None:
        return None
    for j in ligs[1:]:
        m = re.match(r"^\s*" + re.escape(nome) + r"\s*\+=\s*(?P<r>.+?)\s*;?\s*$", contexto.codigo[j])
        partes = _g3_partes(contexto, m.group("r")) if m else None
        if partes is None and m and _g3_campo(contexto, m.group("r"), p):
            continue
        if not partes or not all(t == "lit" and not re.search(r"[@\\]", x) or t == "expr" and _g3_campo(contexto, x, p)
                                 for t, x in partes):
            return None
    return p


def _g3_c1_url(contexto: _Contexto, arg: str, i: int) -> str | None:
    """Rule 6: the sink URL argument is P, P's serialization, or a name holding a rebuild from P: returns P."""
    a = re.sub(r"^\s*&\s*|^\s*(?:String|str)\((.*)\)\s*$", r"\1", arg.strip()).strip()
    m = re.fullmatch(r"(?P<p>[A-Za-z_]\w*)" + _G3_SERIAL.get(contexto.linguagem, ""), a)
    if m and _g3_parseado(contexto, m.group("p"), i) is not None:
        return m.group("p")
    return _g3_t_reconstruido(contexto, a, i) if re.fullmatch(r"[A-Za-z_]\w*", a) else None


def _g3_c1_linha(sinks, contexto: _Contexto, i: int) -> bool:
    """C1 at sink line i: every sink match is either a request taking a guarded P (or its rebuild), the rebuild
    binding itself, or the parse site of a P whose every consuming request sink is credited (rule 8)."""
    def calcular():
        if _g3_segue_redirects(contexto):
            return False
        logica = contexto.logicas[i][0]
        achados = [m for p in sinks for m in p.finditer(logica)]
        if not achados:
            return False
        ini, fim, proprio = _g3_escopo(contexto, i)
        if not proprio:
            return False
        alvo = re.match(r"^\s*(?:(?:let|const|var|final|val|mut)\s+)*(?:[\w.<>\[\]?]+\s+)?(?P<t>[A-Za-z_]\w*)"
                        r"(?:\s*:\s*[^=\n]{1,60})?\s*\+?:?=(?![=>])", contexto.codigo[i])
        t = alvo.group("t") if alvo else None
        if t is not None:
            p = _g3_t_reconstruido(contexto, t, i)
            if p is not None:
                j = _g3_parseado(contexto, p, i)
                return j is not None and _g3_c1_guardado(contexto, p, j, i)
            if _g3_parseado(contexto, t, i + 1) == i:  # rule 8: the parse site of P
                return _g3_c1_consumidores(sinks, contexto, t, i, fim)
        for m in achados:
            resto = logica[m.start():]
            if "(" not in resto:
                return False
            p = _g3_c1_url(contexto, _primeiro_argumento(resto), i)
            j = _g3_parseado(contexto, p, i) if p else None
            if j is None or not _g3_c1_guardado(contexto, p, j, i):
                return False
        return True
    return _g3_memo(contexto, ("c1", i), calcular)


def _g3_c1_consumidores(sinks, contexto: _Contexto, p: str, i: int, fim: int) -> bool:
    uso = re.compile(r"(?<![\w$.])" + re.escape(p) + r"\b")
    usos = [k for k in range(i + 1, fim + 1) if uso.search(_sem_textos(contexto.codigo[k]))
            and any(s.search(contexto.logicas[k][0]) for s in sinks)]
    return bool(usos) and all(_g3_c1_linha(sinks, contexto, k) for k in usos)


# ---------------------------------------------------------------- C8: join onto a trusted base + origin equality

def _g3_juncao(contexto: _Contexto, rhs: str) -> str | None:
    """Base expression B of a join `B.join(x)` (Rust Url), `new URL(x, B)`, `urljoin(B, x)`, `B.resolve(x)`
    (java.net.URI), with an error-propagation suffix for Rust; None when rhs is not a join."""
    r, ling = rhs.strip(), contexto.linguagem
    if ling == "rust":
        m = re.fullmatch(r"&?(?P<b>[A-Za-z_]\w*)\.join\((?P<a>.*)\)\s*(?:\?|\.unwrap\(\)|\.expect\([^()]*\)|"
                         r"\.map_err\(.*\)\s*\?)", r, re.S)
    elif ling == "typescript":
        m = re.fullmatch(r"new\s+URL\((?P<a>.*)\)", r, re.S)
        if m:
            args = _argumentos(r[r.find("("):])
            return args[1].strip() if len(args) == 2 and _fim_chamada(r) == len(r) else None
    elif ling == "python":
        m = re.fullmatch(r"(?:urllib\.parse\.|parse\.)?urljoin\((?P<a>.*)\)", r, re.S)
        if m:
            args = _argumentos(r[r.find("("):])
            return args[0].strip() if len(args) == 2 and _fim_chamada(r) == len(r) else None
    elif ling == "java":
        m = re.fullmatch(r"(?P<b>[A-Za-z_]\w*)\.resolve\((?P<a>.*)\)(?:\.normalize\(\))?", r, re.S)
    else:
        return None
    return m.group("b") if m else None


def _g3_mesma_origem(contexto: _Contexto, clausula: str, t: str, b: str) -> bool | None:
    """True: the clause holds when t's origin equals base b's; False: when it differs; None: other clause."""
    ling, c = contexto.linguagem, None
    c, neg = _g3_negacao(clausula)
    tt, bb = re.escape(t), re.escape(b)
    if ling in ("rust", "typescript"):
        lado_t = tt + r"\.origin(?:\(\))?"
        lado_b = r"(?:" + bb + r"\.origin(?:\(\))?|new\s+URL\(\s*" + bb + r"\s*\)\.origin)"
        m = re.fullmatch(r"(?:" + lado_t + r"\s*(?P<o>!==?|===?)\s*" + lado_b + r"|" + lado_b + r"\s*(?P<o2>!==?|===?)\s*"
                         + lado_t + r")", c)
        return None if not m else neg == (m.group("o") or m.group("o2")).startswith("!")
    if ling == "python":
        lado_t = r"(?:urllib\.parse\.)?url(?:split|parse)\(\s*" + tt + r"\s*\)\[\s*:\s*2\s*\]"
        lado_b = r"(?:urllib\.parse\.)?url(?:split|parse)\(\s*" + bb + r"\s*\)\[\s*:\s*2\s*\]"
        m = re.fullmatch(r"(?:" + lado_t + r"\s*(?P<o>[!=]=)\s*" + lado_b + r"|" + lado_b + r"\s*(?P<o2>[!=]=)\s*" + lado_t + r")", c)
        return None if not m else neg == (m.group("o") or m.group("o2")).startswith("!")
    return None


def _g3_java_origem(contexto: _Contexto, disjuntos: list[str], t: str, b: str) -> bool:
    """Java: the rejecting disjuncts cover scheme, host and port inequality between t and base b."""
    tt, bb, cobre = re.escape(t), re.escape(b), set()
    for d in disjuntos:
        c, neg = _g3_negacao(d)
        for nome, get in (("s", "getScheme"), ("h", "getHost")):
            if neg and re.fullmatch(r"(?:" + tt + r"\." + get + r"\(\)\.equals(?:IgnoreCase)?\(\s*" + bb + r"\." + get + r"\(\)\s*\)|"
                                    + bb + r"\." + get + r"\(\)\.equals(?:IgnoreCase)?\(\s*" + tt + r"\." + get + r"\(\)\s*\)|"
                                    r"Objects\.equals\(\s*(?:" + tt + "|" + bb + r")\." + get + r"\(\)\s*,\s*(?:" + tt + "|" + bb
                                    + r")\." + get + r"\(\)\s*\))", c):
                cobre.add(nome)
        if not neg and re.fullmatch(r"(?:" + tt + "|" + bb + r")\.getPort\(\)\s*!=\s*(?:" + tt + "|" + bb + r")\.getPort\(\)", c) \
                and c.count(t + ".getPort") == 1:
            cobre.add("p")
    return cobre == {"s", "h", "p"}


def _g3_c8_alvo(contexto: _Contexto, t: str, i: int) -> bool:
    """C8: t is bound once to a join onto a trusted base, and its use at line i is guarded by origin equality with
    that base (exiting `if`, or a Rust `match` guard whose other arms abort or yield a constant)."""
    def calcular():
        ini, fim, proprio = _g3_escopo(contexto, i)
        if not proprio:
            return False
        ligs = _g3_ligacoes(contexto, t, ini, fim)
        if len(ligs) != 1 or not ligs[0] < i:
            return False
        j, ling = ligs[0], contexto.linguagem
        if ling == "rust":
            texto = "\n".join(contexto.codigo[j:fim + 1])
            m = re.match(r"^\s*let\s+(?:mut\s+)?" + re.escape(t) + r"(?:\s*:\s*[^=\n]{1,60})?\s*=\s*", texto)
            rhs = texto[m.end():] if m else ""
            if rhs.startswith("match"):
                abre = rhs.find("{")
                rhs = rhs[:abre + _fim_agrupamento(rhs[abre:])]
                return _g3_c8_match(contexto, rhs, i)
            rhs = rhs.split(";")[0]
            if _g3_c8_ajudante(contexto, rhs):
                return True
        else:
            rhs = _g3_rhs(contexto, t, j)
        b = _g3_juncao(contexto, rhs or "")
        if b is None or not _g3_base_confiavel(contexto, b, i):
            return False
        guardas = _g3_guardas(contexto, j, i)
        if ling == "java":
            return any(_g3_java_origem(contexto, _disjuntos(c, ling), t, b) for _, c in guardas)
        return any(_g3_mesma_origem(contexto, d, t, b) is False for _, c in guardas for d in _disjuntos(c, ling))
    return _g3_memo(contexto, ("c8", t, i), calcular)


def _g3_c8_match(contexto: _Contexto, rhs: str, i: int) -> bool:
    """Rust `match B.join(x) { Ok(t) if t.origin() == B.origin() [&& ..] => t, _ => <exit or constant> }`, or
    `match x.and_then(|n| B.join(n).ok()) { Some(t) if <same guard> => t.., _ => .. }`; B a trusted base. A fallback
    arm may also be `B.join("literal")` (a fixed path on the trusted origin)."""
    m = re.match(r"match\s+&?(?P<b>[A-Za-z_]\w*)\.join\(", rhs)
    some = None if m else re.match(r"match\s+[^{]+?\.and_then\(\s*\|\s*(?P<n>[a-z_]\w*)\s*\|\s*"
                                   r"(?P<b>[A-Za-z_]\w*)\.join\(\s*&?(?P=n)\s*\)\.ok\(\)\s*\)\s*\{", rhs)
    m = m or some
    bracos = _bracos_rust(rhs) if m else None
    if not bracos or not _g3_base_confiavel(contexto, m.group("b"), i):
        return False
    b, ok = m.group("b"), False
    fixo = re.escape(b) + r"\.join\(\s*\"[^\"\n]*\"\s*\)\s*(?:\.unwrap\(\)|\.expect\([^()]*\))\s*(?:\.to_string\(\)|\.into\(\))?"
    for padrao, guarda, valor in bracos:
        q = re.fullmatch(r"(?:Some|Ok)\(\s*(?P<t>[a-z_]\w*)\s*\)", padrao)
        if q and q.group(0).startswith("Some") != bool(some):
            return False
        if q and guarda and re.fullmatch(re.escape(q.group("t")) + r"(?:\.clone\(\)|\.to_string\(\)|\.into\(\)|"
                                         r"\.as_str\(\)\.to_owned\(\))?", valor):
            if not any(_g3_mesma_origem(contexto, g, q.group("t"), b) for g in _conjuntos(guarda, "rust")):
                return False
            ok = True
        elif not (_tipo_saida(valor) or _constante_redirect(contexto, valor) or re.fullmatch(fixo, valor)):
            return False
    return ok


def _g3_c8_ajudante(contexto: _Contexto, expr: str) -> bool:
    """Rust: `expr` calls a same-file fn (one definition, never rebound, no `return`) whose tail expression is a C8
    match (`_g3_c8_match`) on a base bound inside the helper: the helper proves the property on every path."""
    e = re.sub(r"^\s*&\s*|\s*(?:\.as_str\(\)|\.to_string\(\)|\?)\s*$", "", expr.strip())
    m = re.fullmatch(r"(?P<f>[a-z_]\w*)\s*(?P<a>\(.*\))", e, re.S)
    if contexto.linguagem != "rust" or not m or _fim_chamada(m.group("a")) != len(m.group("a")):
        return False

    def calcular():
        defs = [(a, b) for n, a, b in contexto.indice.funcoes(contexto.caminho) if n == m.group("f")]
        if len(defs) != 1:
            return False
        a, b = defs[0]
        texto = "\n".join(contexto.codigo[a:b + 1])
        if re.search(r"(?<![\w$])return\b", _sem_textos(texto)):
            return False
        cauda = _corpo_rust(texto)
        return bool(cauda) and cauda.startswith("match") and _g3_c8_match(contexto, cauda, b)
    return _g3_memo(contexto, ("c8_aj", m.group("f")), calcular)


def _g3_c8_linha(sinks, contexto: _Contexto, i: int) -> bool:
    """C8 at line i: every request sink takes T (or its serialization) proven by `_g3_c8_alvo`."""
    if _g3_segue_redirects(contexto):
        return False
    logica = contexto.logicas[i][0]
    achados = [m for p in sinks for m in p.finditer(logica)]
    if not achados:
        return False
    for m in achados:
        resto = logica[m.start():]
        if "(" not in resto:
            return False
        a = re.sub(r"^\s*&\s*", "", _primeiro_argumento(resto).strip())
        t = re.fullmatch(r"(?P<t>[A-Za-z_]\w*)(?:\.href|\.toString\(\)|\.as_str\(\)|\.to_string\(\)|\.clone\(\)|\.toURL\(\))?", a)
        if _g3_c8_ajudante(contexto, a):
            continue
        if not t or not _g3_c8_alvo(contexto, t.group("t"), i):
            return False
    return True


# ---------------------------------------------------------------- C4: resolve, check all addresses, pin

_G3_RESOLVE = {
    "python": re.compile(r"\bsocket\.getaddrinfo\(|\bgetaddrinfo\("),
    "rust": re.compile(r"\.to_socket_addrs\(\)|\blookup_host\("),
    "go": re.compile(r"\bnet\.(?:LookupIP|LookupNetIP|LookupHost)\(|\.Lookup(?:IP|NetIP|IPAddr|Host)\("),
}


def _g3_predicado_py(contexto: _Contexto, expr: str, var: str) -> bool:
    """Python predicate over loop variable `var`: `<..var..>.is_global`, or a same-file function returning it."""
    e = expr.strip()
    if re.fullmatch(r"(?:ipaddress\.ip_address\(\s*)?" + re.escape(var) + r"(?:\[[^\]\n]*\])*\s*\)?\.is_global", e):
        return True
    m = re.fullmatch(r"(?P<f>[A-Za-z_]\w*)\(\s*" + re.escape(var) + r"\s*\)", e)
    if not m or contexto.indice is None:
        return False
    defs = [(a, b) for n, a, b in contexto.indice.funcoes(contexto.caminho) if n == m.group("f")]
    if len(defs) != 1:
        return False
    corpo = [l.strip() for l in contexto.codigo[defs[0][0] + 1:defs[0][1] + 1] if l.strip() and not l.strip().startswith("#")]
    return len(corpo) == 1 and re.fullmatch(r"return\s+(?:ipaddress\.ip_address\(\s*\w+\s*\)|\w+)\.is_global", corpo[0]) is not None


def _g3_predicado_rust(contexto: _Contexto, corpo: str) -> bool:
    """Rust predicate: a closure body calling a same-file fn (or inline) covering private, loopback, link-local and
    unspecified, plus IPv6 handling."""
    texto = corpo
    f = re.search(r"(?<![\w.:])(?P<f>[a-z_]\w*)\(", corpo)
    if f and contexto.indice is not None:
        defs = [(a, b) for n, a, b in contexto.indice.funcoes(contexto.caminho) if n == f.group("f")]
        if len(defs) == 1:
            texto += "\n".join(contexto.codigo[defs[0][0]:defs[0][1] + 1])
    return all(re.search(p, texto) for p in (r"\.is_private\(\)", r"\.is_loopback\(\)", r"\.is_link_local\(\)",
                                               r"\.is_unspecified\(\)", r"to_ipv4_mapped|to_canonical|0xfc00|0xfe80"))


def _g3_todos_ok(contexto: _Contexto, clausula: str, a: str) -> bool:
    """The clause holds when NOT every address of `a` passes a recognized predicate (`not all(..)`, `!a.iter().all(..)`)."""
    c, neg = _g3_negacao(clausula)
    if not neg:
        return False
    v = re.escape(a)
    if contexto.linguagem == "python":
        m = re.fullmatch(r"all\(\s*(?P<p>.+?)\s+for\s+(?P<x>[A-Za-z_]\w*)\s+in\s+" + v + r"\s*\)", c, re.S)
        return bool(m) and _g3_predicado_py(contexto, m.group("p"), m.group("x"))
    if contexto.linguagem == "rust":
        m = re.fullmatch(v + r"\.iter\(\)\.all\(\s*\|\s*&?(?P<x>[a-z_]\w*)\s*\|\s*(?P<p>.+)\)", c, re.S)
        return bool(m) and re.search(r"(?<![\w$])" + re.escape(m.group("x")) + r"\b", m.group("p")) is not None \
            and _g3_predicado_rust(contexto, m.group("p"))
    return False


def _g3_resolvido(contexto: _Contexto, a: str, i: int) -> bool:
    """`a` is bound once (before line i) to a resolution, or to a comprehension over a name bound to one."""
    u = _g3_unica(contexto, a, i)
    rx = _G3_RESOLVE.get(contexto.linguagem)
    if not u or rx is None:
        return False
    if rx.search(u[1]):
        return True
    m = re.fullmatch(r"\[.+\s+for\s+\w+\s+in\s+(?P<r>[A-Za-z_]\w*)\s*\]", u[1], re.S) if contexto.linguagem == "python" else None
    v = _g3_unica(contexto, m.group("r"), u[0]) if m else None
    return bool(v) and rx.search(v[1]) is not None


def _g3_verificado(contexto: _Contexto, a: str, i: int) -> bool:
    """C4 rules 1-2: `a` holds resolved addresses and an exiting `if` dominating line i rejects unless all pass."""
    def calcular():
        u = _g3_unica(contexto, a, i)
        if not u or not _g3_resolvido(contexto, a, i):
            return False
        return any(_g3_todos_ok(contexto, d, a) for _, c in _g3_guardas(contexto, u[0], i)
                   for d in _disjuntos(c, contexto.linguagem))
    return _g3_memo(contexto, ("c4_ver", a, i), calcular)


def _g3_resolve_ajudante(contexto: _Contexto, nome: str) -> bool:
    """Python: same-file helper (one definition) whose every return is the checked list or a projection of it
    (`[str(x) for x in A]`, `sorted(A)`, `list(A)`, `A`)."""
    def calcular():
        defs = [(a, b) for n, a, b in contexto.indice.funcoes(contexto.caminho) if n == nome]
        if len(defs) != 1 or any(_reatribui(l, nome) for l in contexto.codigo):
            return False
        ini, fim = defs[0]
        retornos = [(j, l.strip()[len("return"):].strip()) for j, l in enumerate(contexto.codigo[ini:fim + 1], ini)
                    if re.match(r"\s*return\b", l)]
        if not retornos:
            return False
        for j, e in retornos:
            m = re.fullmatch(r"\[\s*(?:str\()?\s*(?P<x>\w+)\s*\)?\s+for\s+(?P=x)\s+in\s+(?P<a>\w+)\s*\]|"
                             r"(?:sorted|list|tuple)\(\s*(?P<b>\w+)\s*\)|(?P<c>\w+)", e)
            a = m and (m.group("a") or m.group("b") or m.group("c"))
            if not a or not _g3_verificado(contexto, a, j):
                return False
        return True
    return _g3_memo(contexto, ("c4_aj", nome), calcular)


def _g3_fixado(contexto: _Contexto, e: str, i: int, nivel: int = 0) -> bool:
    """C4 rule 4: `e` is an element of a checked address list (`A[k]`, `sorted(A)[k]`, `next(iter(A))`, Rust
    `&A[k]`/`&A[..]`/`A.as_slice()`), a helper result as such, or a local name bound once to one."""
    x = re.sub(r"^\s*&\s*\*?\s*", "", e.strip())
    m = re.fullmatch(r"(?:sorted\(\s*(?P<s>.+?)\s*\)|(?P<a>[A-Za-z_]\w*(?:\([^()]*\))?))\s*\[\s*(?:\d+|\.\.)?\s*\]|"
                     r"next\(\s*iter\(\s*(?P<n>.+?)\s*\)\s*\)|(?P<r>[A-Za-z_]\w*)\.as_slice\(\)|(?P<v>[A-Za-z_]\w*)", x)
    if not m:
        return False
    alvo = m.group("s") or m.group("a") or m.group("n") or m.group("r")
    if alvo:
        f = re.fullmatch(r"(?P<f>[A-Za-z_]\w*)\(.*\)", alvo)
        if f and contexto.linguagem == "python":
            return _g3_resolve_ajudante(contexto, f.group("f"))
        return re.fullmatch(r"[A-Za-z_]\w*", alvo) is not None and _g3_verificado(contexto, alvo, i)
    v = m.group("v")
    if contexto.linguagem == "rust" and nivel == 0 and e.strip().startswith("&") and _g3_verificado(contexto, v, i):
        return True  # &A: every address of A is checked (connect tries them in order)
    u = _g3_unica(contexto, v, i)
    return nivel == 0 and bool(u) and _g3_fixado(contexto, u[1], u[0], 1)


def _g3_c4_linha(sinks, contexto: _Contexto, i: int) -> bool:
    """C4 at line i: every sink connects to a pinned checked address (Python socket/HTTP(S)Connection/urllib3 pool
    with redirects off; Rust TcpStream::connect[_timeout])."""
    def calcular():
        logica, ling = contexto.logicas[i][0], contexto.linguagem
        achados = [m for p in sinks for m in p.finditer(logica)]
        if not achados or ling not in ("python", "rust"):
            return False
        for m in achados:
            resto = logica[m.start():]
            if "(" not in resto:
                return False
            args = [a.strip() for a in _argumentos(resto)]
            chamada = resto[:resto.find("(")]
            if ling == "rust":
                if not re.match(r"(?:std::net::)?TcpStream::connect(?:_timeout)?$", chamada.strip()) or not args \
                        or not _g3_fixado(contexto, args[0], i):
                    return False
                continue
            if re.search(r"create_connection$", chamada.strip()):
                tupla = re.fullmatch(r"\(\s*(?P<h>[^,()]+(?:\([^()]*\))?(?:\[[^\]]*\])?)\s*,.*\)", args[0] if args else "", re.S)
                if not tupla or not _g3_fixado(contexto, tupla.group("h"), i):
                    return False
                continue
            if re.search(r"HTTPS?Connection$", chamada.strip()):
                if not args or not _g3_fixado(contexto, args[0], i):
                    return False
                continue
            k = re.fullmatch(r"(?:self\.)?(?P<k>[A-Za-z_]\w*)\.(?:request|urlopen)", chamada.strip())
            u = _g3_unica(contexto, k.group("k"), i) if k else None
            pool = re.fullmatch(r"(?:urllib3\.)?(?:connectionpool\.)?HTTPS?ConnectionPool\((?P<a>.*)\)", u[1], re.S) if u else None
            if not pool:
                return False
            pargs = [a.strip() for a in _argumentos(u[1][u[1].find("("):])]
            if not pargs or "=" in pargs[0] or not _g3_fixado(contexto, pargs[0], u[0]):
                return False
            if not (any(re.fullmatch(r"retries\s*=\s*False", a) for a in pargs)
                    or any(re.fullmatch(r"redirect\s*=\s*False", a) for a in args)):
                return False
        return True
    return _g3_memo(contexto, ("c4", i), calcular)


# ---------------------------------------------------------------- C5: connect-time IP validation hook (Go)

def _g3_go_bloco(contexto: _Contexto, nome: str) -> str | None:
    """Text of the single binding of Go name `nome` in the file (composite literal joined), or None."""
    ligs = _g3_ligacoes(contexto, nome, 0, len(contexto.codigo) - 1)
    if len(ligs) != 1 or contexto.indice is None or _g3_mutadores(contexto, nome)[1] - {contexto.caminho}:
        return None
    return _g3_rhs(contexto, nome, ligs[0])


def _g3_controle_go(contexto: _Contexto, nome: str) -> bool:
    """C5 rule 3: same-file func `nome` parses its address and returns an error when the ip is nil or loopback,
    private, link-local unicast or unspecified (no earlier `return nil`)."""
    def calcular():
        defs = [(a, b) for n, a, b in contexto.indice.funcoes(contexto.caminho) if n == nome]
        if len(defs) != 1:
            return False
        ini, fim = defs[0]
        corpo = "\n".join(contexto.codigo[ini:fim + 1])
        if not re.search(r"net\.SplitHostPort\(|netip\.ParseAddrPort\(", corpo):
            return False
        for h in range(ini + 1, fim):
            r = _g3_if_que_sai(contexto, h)
            if r is None:
                if re.match(r"\s*return\s+nil\b", contexto.codigo[h]):
                    return False
                continue
            corpo_if = " ".join(contexto.codigo[h:r[1] + 1])
            if not re.search(r"\breturn\s+(?:errors\.New|fmt\.Errorf)\(", corpo_if):
                continue
            ds = _disjuntos(r[0], "go")
            ip = next((m.group(1) for d in ds for m in [re.fullmatch(r"(\w+)\s*==\s*nil", d.strip())] if m and m.group(1) != "err"), None)
            if ip is None and not any(re.fullmatch(r"!\s*(\w+)\.IsValid\(\)", d.strip()) for d in ds):
                continue
            ip = ip or next(m.group(1) for d in ds for m in [re.fullmatch(r"!\s*(\w+)\.IsValid\(\)", d.strip())] if m)
            if all(any(re.fullmatch(re.escape(ip) + r"\." + f + r"\(\)", d.strip()) for d in ds)
                   for f in ("IsLoopback", "IsPrivate", "IsLinkLocalUnicast", "IsUnspecified")):
                return True
            return False
        return False
    return _g3_memo(contexto, ("c5_ctl", nome), calcular)


def _g3_cliente_go(contexto: _Contexto, nome: str) -> bool:
    """C5 rules 1-2: Go client `nome` (single binding) is `&http.Client{.. Transport: &http.Transport{DialContext:
    (&net.Dialer{.. Control: F}).DialContext ..}}` (Transport/Dialer possibly through one named binding each), with no
    Proxy other than nil."""
    def calcular():
        rhs = _g3_go_bloco(contexto, nome)
        if not rhs or not re.match(r"&?http\.Client\s*\{", rhs):
            return False
        tr = re.search(r"\bTransport\s*:\s*(?P<t>&?http\.Transport\s*\{|[A-Za-z_]\w*\s*[,}])", rhs)
        if not tr:
            return False
        transporte = rhs[tr.start("t"):] if "{" in tr.group("t") else _g3_go_bloco(contexto, tr.group("t").rstrip(",} "))
        if not transporte or not re.match(r"&?http\.Transport\s*\{", transporte):
            return False
        a = transporte.find("{")
        transporte = transporte[:a + _fim_agrupamento(transporte[a:])]
        proxy = re.search(r"\bProxy\s*:\s*(?P<p>[^,}]+)", transporte)
        if proxy and proxy.group("p").strip() != "nil":
            return False
        dial = re.search(r"\bDialContext\s*:\s*(?:\(\s*&?net\.Dialer\s*(?P<d>\{.*?\})\s*\)|(?P<v>[A-Za-z_]\w*))\.DialContext\b",
                         transporte, re.S)
        if not dial or re.search(r"\bDial\s*:|DialTLS", transporte):
            return False
        dialer = dial.group("d")
        if dialer is None:
            d = _g3_go_bloco(contexto, dial.group("v"))
            dialer = d if d and re.match(r"&?net\.Dialer\s*\{", d) else None
        ctl = re.search(r"\bControl(?:Context)?\s*:\s*(?P<f>[A-Za-z_]\w*)\s*[,}]", dialer or "")
        return bool(ctl) and _g3_controle_go(contexto, ctl.group("f"))
    return _g3_memo(contexto, ("c5_cli", nome), calcular)


def _g3_def_ts(contexto: _Contexto, nome: str) -> str | None:
    """Text of the only same-file TS definition of `nome` (function or const arrow), or None."""
    defs = [(a, b) for n, a, b in contexto.indice.funcoes(contexto.caminho) if n == nome]
    if len(defs) != 1 or len(_g3_ligacoes(contexto, nome, 0, len(contexto.codigo) - 1)) > 1:
        return None
    a, b = defs[0]
    if re.match(r"\s*(?:export\s+)?const\s+" + re.escape(nome) + r"\b[^{]*=>[^{]*;\s*$", contexto.codigo[a]):
        b = a  # one-line arrow: its body ends on its own line
    return "\n".join(contexto.codigo[a:b + 1])


def _g3_predicado_ts(contexto: _Contexto, expr: str, var: str) -> bool:
    """TS address predicate over `var`: a same-file function recognized by body (ipaddr.js `range() === "unicast"`,
    or private + loopback + link-local checks) applied to `var` / `var.address`."""
    m = re.fullmatch(r"(?P<f>[A-Za-z_$][\w$]*)\(\s*" + re.escape(var) + r"(?:\.address)?\s*\)", expr.strip())
    corpo = _g3_def_ts(contexto, m.group("f")) if m else None
    if not corpo:
        return False
    return re.search(r"\.range\(\)\s*===?\s*[\"']unicast[\"']", corpo) is not None or all(
        re.search(p, corpo, re.I) for p in (r"private", r"loopback", r"link-?local"))


def _g3_lookup_ts(contexto: _Contexto, nome: str) -> bool:
    """C5 (TS) rule 2: same-file lookup `nome` calls `dns.lookup(h, {all: true}, ..)` and fails (returns the callback
    with an Error) unless `.every(pred)` holds over the addresses."""
    def calcular():
        corpo = _g3_def_ts(contexto, nome)
        if not corpo or not re.search(r"\bdns\.(?:promises\.)?lookup\([^;]*?\ball\s*:\s*true\b", corpo, re.S) \
                or re.search(r"\.some\(", corpo):
            return False
        defs = [(a, b) for n, a, b in contexto.indice.funcoes(contexto.caminho) if n == nome]
        for h in range(defs[0][0], defs[0][1] + 1):
            r = _g3_if_que_sai(contexto, h) if _IF_SIMPLES.match(contexto.codigo[h]) else None
            if not r or "new Error(" not in " ".join(contexto.codigo[h:r[1] + 1]):
                continue
            for d in _disjuntos(r[0], "typescript"):
                c, neg = _g3_negacao(d)
                e = re.fullmatch(r"[\w$.]+\.every\(\s*\(?\s*(?P<x>[A-Za-z_$][\w$]*)\s*(?::[^)=]*)?\)?\s*=>\s*(?P<p>.+)\)", c, re.S)
                if neg and e and _g3_predicado_ts(contexto, e.group("p"), e.group("x")):
                    return True
        return False
    return _g3_memo(contexto, ("c5_ts_lookup", nome), calcular)


def _g3_literal_ip_ts(contexto: _Contexto, u: str, i: int) -> bool:
    """C5 (TS) rule 3: `u` is a local `new URL(..)` and an exiting `if` dominating line i rejects an IP-literal host
    that fails the predicate (`net.isIP(H) && !pred(H)`, H = u.hostname or a local alias of it)."""
    j = _g3_parseado(contexto, u, i)
    if j is None:
        return False
    for h, cond in _g3_guardas(contexto, j, i):
        for d in _disjuntos(cond, "typescript"):
            partes = _conjuntos(_sem_parenteses_externos(d), "typescript")
            if len(partes) != 2:
                continue
            ip = re.fullmatch(r"(?:net\.)?isIP(?:v4|v6)?\(\s*(?P<h>[^()]+?)\s*\)", partes[0].strip())
            c, neg = _g3_negacao(partes[1])
            if not ip or not neg or not _g3_predicado_ts(contexto, c, ip.group("h")):
                continue
            hh = ip.group("h")
            alvo = hh if re.fullmatch(re.escape(u) + r"\.hostname", hh) else None
            ali = _g3_unica(contexto, hh, h) if alvo is None and re.fullmatch(r"[A-Za-z_$][\w$]*", hh) else None
            if alvo or ali and re.fullmatch(re.escape(u) + r"\.hostname(?:\.replace\([^()]*\))?", ali[1]):
                return True
    return False


def _g3_c5_ts(sinks, contexto: _Contexto, i: int) -> bool:
    """C5 at line i (TS/Node): every sink is core `http(s).get/request(U, {lookup: F | agent: A})` with F proven by
    `_g3_lookup_ts` (directly or through `A = new http(s).Agent({lookup: F})`), and U's IP literals rejected first."""
    logica = contexto.logicas[i][0]
    achados = [m for p in sinks for m in p.finditer(logica)]
    if not achados:
        return False
    for m in achados:
        chamada = re.search(r"(?<![\w$.])https?\.(?:get|request)\($", logica[:m.end()])
        if chamada is None and logica[m.start()] == ".":
            chamada = re.search(r"(?<![\w$.])https?$", logica[:m.start()])
        if chamada is None:
            return False
        resto = logica[chamada.start():]
        args = [a.strip() for a in _argumentos(resto)]
        opts = next((a for a in args[1:] if a.startswith("{")), None)
        if not args or opts is None or not re.fullmatch(r"[A-Za-z_$][\w$]*", args[0]):
            return False
        f = re.search(r"(?<![\w$])lookup\s*:\s*(?P<f>[A-Za-z_$][\w$]*)", opts)
        if f is None:
            a = re.search(r"(?<![\w$])agent\s*:\s*(?P<a>[A-Za-z_$][\w$]*)", opts)
            ag = _g3_def_agente(contexto, a.group("a")) if a else None
            f = re.search(r"(?<![\w$])lookup\s*:\s*(?P<f>[A-Za-z_$][\w$]*)", ag or "")
        if not f or not _g3_lookup_ts(contexto, f.group("f")) or not _g3_literal_ip_ts(contexto, args[0], i):
            return False
    return True


def _g3_def_agente(contexto: _Contexto, nome: str) -> str | None:
    """Options text of `const nome = new http(s).Agent({..})` bound once in the file."""
    ligs = _g3_ligacoes(contexto, nome, 0, len(contexto.codigo) - 1)
    rhs = _g3_rhs(contexto, nome, ligs[0]) if len(ligs) == 1 else None
    m = re.fullmatch(r"new\s+https?\.Agent\(\s*(?P<o>\{.*\})\s*\)", rhs or "", re.S)
    return m.group("o") if m else None


def _g3_c5_linha(sinks, contexto: _Contexto, i: int) -> bool:
    """C5 at line i (Go): every sink is a method call on a hooked client, or the `http.NewRequest` binding of a request
    only ever sent through such a client."""
    if contexto.linguagem == "typescript":
        return _g3_memo(contexto, ("c5_ts", i), lambda: _g3_c5_ts(sinks, contexto, i))
    if contexto.linguagem != "go":
        return False
    logica = contexto.logicas[i][0]
    achados = [m for p in sinks for m in p.finditer(logica)]
    if not achados:
        return False
    for m in achados:
        chamada = re.match(r"(?P<k>[A-Za-z_]\w*)\.(?:Get|Post|Head|PostForm|Do)\(", logica[m.start():])
        if chamada:
            if not _g3_cliente_go(contexto, chamada.group("k")):
                return False
            continue
        req = re.match(r"^\s*(?P<r>[A-Za-z_]\w*)\s*,\s*\w+\s*:?=\s*http\.NewRequest(?:WithContext)?\(", logica)
        if not req:
            return False
        ini, fim, proprio = _g3_escopo(contexto, i)
        uso = re.compile(r"(?<![\w$.])" + re.escape(req.group("r")) + r"\b")
        envios = [k for k in range(i + 1, fim + 1) if uso.search(_sem_textos(contexto.codigo[k]))]
        if not proprio or not envios or not all(
                re.search(r"(?<![\w$.])(?P<k>[A-Za-z_]\w*)\.Do\(\s*" + re.escape(req.group("r")) + r"\s*\)", contexto.codigo[k])
                and _g3_cliente_go(contexto, re.search(r"(?<![\w$.])(?P<k>[A-Za-z_]\w*)\.Do\(", contexto.codigo[k]).group("k"))
                or re.match(r"\s*" + re.escape(req.group("r")) + r"\.Header\.(?:Set|Add)\(", contexto.codigo[k])
                for k in envios):
            return False
    return True


# ---------------------------------------------------------------- C9: custom XML entity resolver without I/O

_G3_IO = {
    "rust": re.compile(r"\bstd::fs\b|\bfs::|\bFile::open\b|\bread_to_string\b|\binclude_(?:str|bytes)!|\breqwest\b|"
                       r"\bureq\b|\bTcpStream\b|\bUdpSocket\b|\bCommand::|\bstd::process\b|\bhyper::|\bsurf::|\bisahc\b|"
                       r"\battohttpc\b|\bcurl::|\bOpenOptions\b"),
}


def _g3_impl_rust(contexto: _Contexto, tipo: str) -> str | None:
    """Text of the only `impl EntityResolver for tipo` block in the analysed files (plus the bodies of same-file fns it
    calls, one level), or None. Computed once per selection."""
    return _g3_memo_selecao(contexto, ("impl", tipo), lambda: _g3_impl_rust_calc(contexto, tipo))


def _g3_impl_rust_calc(contexto: _Contexto, tipo: str) -> str | None:
    blocos = []
    for c in sorted(contexto.indice.com_palavra(tipo)):
        if contexto.indice.arquivos[c][0] != "rust":
            continue
        codigo = contexto.indice.codigo(c)
        _g3_gastar(contexto, codigo)
        for j, l in enumerate(codigo):
            if re.match(r"\s*impl(?:<[^>\n]*>)?\s+(?:quick_xml::de::)?EntityResolver\s+for\s+" + re.escape(tipo) + r"\b", l):
                fim = _fim_chaves(codigo, j)
                texto = "\n".join(codigo[j:fim + 1])
                for f in set(re.findall(r"(?:self\.|Self::|(?<![\w.:]))([a-z_]\w*)\s*\(", texto)):
                    for n, a, b in contexto.indice.funcoes(c):
                        if n == f and not (j <= a <= fim):
                            texto += "\n" + "\n".join(codigo[a:b + 1])
                blocos.append(texto)
    return blocos[0] if len(blocos) == 1 else None


def _g3_c9_linha(sinks, contexto: _Contexto, i: int) -> bool:
    """C9 at line i (Rust quick-xml): every `from_{str,reader}_with_resolver(.., R)` / `.with_resolver(R)` passes a
    resolver whose type's `impl EntityResolver` (in the analysed files) does no file, network or process I/O."""
    if contexto.linguagem != "rust":
        return False
    logica = contexto.logicas[i][0]
    achados = [m for p in sinks for m in p.finditer(logica)]
    usos = list(re.finditer(r"(?:from_str_with_resolver|from_reader_with_resolver|with_resolver)\(", logica))
    if not achados or not usos or any(not any(u.start() <= m.start() < u.end() or m.start() <= u.start() < m.end()
                                              for u in usos) for m in achados):
        return False
    for u in usos:
        args = [a.strip() for a in _argumentos(logica[u.end() - 1:])]
        r = args[-1] if args else ""
        t = re.fullmatch(r"&?(?:mut\s+)?(?P<t>[A-Z]\w*)(?:::(?:default|new)\([^()]*\)|\s*\{[^{}]*\})?", r)
        if not t:
            v = _g3_unica(contexto, re.sub(r"^&\s*(?:mut\s+)?", "", r), i)
            t = re.fullmatch(r"(?P<t>[A-Z]\w*)(?:::(?:default|new)\([^()]*\)|\s*\{[^{}]*\})?", v[1]) if v else None
        bloco = _g3_impl_rust(contexto, t.group("t")) if t else None
        if bloco is None or _G3_IO["rust"].search(bloco):
            return False
    return True


# ---------------------------------------------------------------- C7: option-object merge order (TS)

_G3_PERIGOSAS = {"noent": "true", "dtdload": "true", "nonet": "false", "dtdvalid": "true"}


def _g3_objeto_base(contexto: _Contexto, codigo: list[str], nome: str, chaves: set[str]) -> bool:
    """File-level `const nome = { .. }` literal, bound once, never mutated, setting every key of `chaves` safe."""
    ligs = [j for j, l in enumerate(codigo) if _reatribui(l, nome)]
    if len(ligs) != 1 or not re.match(r"\s*(?:export\s+)?const\s+" + re.escape(nome) + r"\b", codigo[ligs[0]]):
        return False
    texto, _ = _g3_instrucao(codigo, ligs[0])
    m = re.search(r"=\s*(?:Object\.freeze\(\s*)?(?P<o>\{.*\})", texto, re.S)
    if not m or re.search(r"\.\.\.", m.group("o")):
        return False
    n = re.escape(nome)
    if any(re.search(r"(?<![\w$.])" + n + r"\s*(?:\.\s*\w+|\[[^\]\n]*\])\s*=(?!=)|Object\.assign\(\s*" + n + r"\b", l)
           for l in codigo):
        return False
    return all(re.search(r"(?<![\w$])" + k + r"\s*:\s*" + ("false" if v == "true" else "true") + r"\b", m.group("o"))
               for k, v in _G3_PERIGOSAS.items() if k in chaves)


def _g3_merge_seguro(contexto: _Contexto, codigo: list[str], k: str, ini: int, fim: int, chaves: set[str]) -> bool:
    """Inside G (lines ini..fim) parameter k reaches a libxmljs parse only as `...k` followed in the same options object
    by `...BASE` (safe constant) or explicit safe keys, or `Object.assign({}, k, BASE)`; no other use of k."""
    corpo = "\n".join(codigo[ini + 1:fim + 1])
    usos = [u for u in re.finditer(r"(?<![\w$])" + re.escape(k) + r"\b", corpo)
            if corpo[max(0, u.start() - 3):u.start()] == "..." or not corpo[:u.start()].endswith(".")]
    if not usos:
        return False
    ok = 0
    for parse in re.finditer(r"\b(?:libxmljs2?\.)?(?:parseXml|parseXmlString|parseXmlAsync|parseHtml)\(", corpo):
        args = _argumentos(corpo[parse.end() - 1:])
        if len(args) != 2:
            continue
        o = args[1].strip()
        spread = re.fullmatch(r"\{(?P<i>.*)\}", o, re.S)
        if spread:
            itens = [x.strip() for x in _argumentos("(" + spread.group("i") + ")") if x.strip()]
        else:
            a = re.fullmatch(r"Object\.assign\((?P<i>.*)\)", o, re.S)
            if not a:
                continue
            itens = ["..." + x.strip() for x in _argumentos("(" + a.group("i") + ")")]
            if not itens or itens[0] != "...{}":
                continue
            itens = itens[1:]
        if ("..." + k) not in itens:
            continue
        depois = itens[itens.index("..." + k) + 1:]
        protegidas = set()
        for x in depois:
            b = re.fullmatch(r"\.\.\.(?P<b>[A-Za-z_$][\w$]*)", x)
            if b and _g3_objeto_base(contexto, codigo, b.group("b"), chaves):
                protegidas |= chaves
            kv = re.fullmatch(r"(?P<c>\w+)\s*:\s*(?P<v>true|false)", x)
            if kv and kv.group("c") in _G3_PERIGOSAS and kv.group("v") != _G3_PERIGOSAS[kv.group("c")]:
                protegidas.add(kv.group("c"))
            if kv and kv.group("c") in _G3_PERIGOSAS and kv.group("v") == _G3_PERIGOSAS[kv.group("c")]:
                protegidas.discard(kv.group("c"))
        if not chaves <= protegidas:
            return False
        ok += 1
    return ok > 0 and ok == len(usos)


def _g3_c7_linha(sinks, contexto: _Contexto, i: int) -> bool:
    """C7 at line i (TS): every sink is a dangerous option literal inside an object passed as argument k to a function
    G of the analysed files (one definition) that merges k under a safe constant (`_g3_merge_seguro`)."""
    if contexto.linguagem != "typescript" or contexto.indice is None:
        return False
    logica = contexto.logicas[i][0]
    achados = [m for p in sinks for m in p.finditer(logica)]
    chamada = re.search(r"(?<![\w$.])(?P<g>[A-Za-z_$][\w$]*)\(", logica)
    if not achados or not chamada:
        return False
    for chamada in re.finditer(r"(?<![\w$.])(?P<g>[A-Za-z_$][\w$]*)\(", logica):
        fim = chamada.start() + _fim_chamada(logica[chamada.start():])
        dentro = [m for m in achados if chamada.end() <= m.start() < fim]
        if len(dentro) != len(achados):
            continue
        args = _argumentos(logica[chamada.end() - 1:fim])
        pos = next((n for n, a in enumerate(args) if all(re.search(re.escape(m.group(0)), a) for m in achados)
                    and re.fullmatch(r"\s*\{[^{}]*\}\s*", a)), None)
        if pos is None:
            return False
        chaves = {c for c, v in _G3_PERIGOSAS.items() if re.search(r"(?<![\w$])" + c + r"\s*:\s*" + v + r"\b", args[pos])}
        if re.search(r"\.\.\.|\b(?!(?:noent|dtdload|nonet|dtdvalid|noblanks|nocdata|recover|huge|nowarning|noerror|"
                     r"baseUrl|encoding|dtdattr|doctype|implied|nonsclean|nsclean|nobasefix|ignore_enc|xinclude|"
                     r"noxincnode|compact|old10|nodict|oldsax|cdata|pedantic)\s*:)\w+\s*:", args[pos]):
            return False
        g = chamada.group("g")
        return _g3_memo_selecao(contexto, ("c7", g, pos, frozenset(chaves)), lambda: _g3_c7_funcao(contexto, g, pos, chaves))
    return False


def _g3_c7_funcao(contexto: _Contexto, g: str, pos: int, chaves: set[str]) -> bool:
    """The only TS definition of `g` in the analysed files merges its parameter `pos` safely (once per selection)."""
    defs = []
    for c in sorted(contexto.indice.com_palavra(g)):
        if contexto.indice.arquivos[c][0] != "typescript":
            continue
        codigo = contexto.indice.codigo(c)
        _g3_gastar(contexto, codigo)
        defs += [(codigo, a, b) for n, a, b in contexto.indice.funcoes(c) if n == g]
    if len(defs) != 1:
        return False
    codigo, a, b = defs[0]
    params = _parametros("typescript", codigo, a, g)
    return len(params) > pos and _g3_merge_seguro(contexto, codigo, params[pos], a, b, chaves)


# ---------------------------------------------------------------- G3 hook

# Trigger tokens per class: every group needs one of its substrings in the file, else the class never runs (no
# whole-file scan, no charge). C7's sink file holds the dangerous option literal; the merge may live in a helper file.
_G3_GATILHOS = {
    "c1": (("urlsplit(", "urlparse(", "URI(", "URI.create(", "URL(", "url.Parse", "Url::parse("),
           (".hostname", ".getHost(", ".Hostname(", ".host_str(", ".host")),
    "c8": ((".join(", "new URL(", "urljoin(", ".resolve("), ("origin", "netloc", "getHost", "urlsplit(", "urlparse(")),
    "c4": (("getaddrinfo(", "to_socket_addrs(", "lookup_host(", "LookupIP", "LookupNetIP", "LookupHost", "dns.lookup",
            "getAllByName"),),
    "c5": (("Control", "lookup"),),
    "c9": (("esolver",),),
    "c7": (("noent", "dtdload", "nonet", "dtdvalid"),),
}


def _g3_gatilho(contexto: _Contexto, classe: str) -> bool:
    """Cheap substring precheck of the class trigger tokens, once per file."""
    return _g3_memo(contexto, ("gatilho", classe),
                    lambda: all(any(s in contexto.texto for s in grupo) for grupo in _G3_GATILHOS[classe]))


def _g3_credito(sinks, contexto: _Contexto, i: int) -> bool:
    """G3 entry point (ssrf_xxe_redirect only): C1, C8, C4, C5, C9 or C7 clears the sink line i."""
    if contexto.lente is None or contexto.lente.id != "ssrf_xxe_redirect" or not _g3_inteiro(contexto):
        return False
    classes = (("c1", _g3_c1_linha), ("c8", _g3_c8_linha), ("c4", _g3_c4_linha), ("c5", _g3_c5_linha),
               ("c9", _g3_c9_linha), ("c7", _g3_c7_linha))
    return any(_g3_gatilho(contexto, c) and f(sinks, contexto, i) for c, f in classes)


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
