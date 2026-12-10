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
    r"(?<![\w.$])" + _LISTA + r"\.(?:contains|contains_key|containsKey|has|includes)\(\s*&?\*?@v@\s*\)",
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


def _seguro(e: str) -> str:
    classe = r"\[-?(?:[a-z]-[a-z]|[A-Z]-[A-Z]|[0-9]-[0-9]|[A-Za-z0-9_]|" + e + r"[wd]){1,30}-?\]"
    return r"(?:(?:" + classe + r"|[A-Za-z0-9_]|" + e + r"[wd])(?:[+*?]|\{\d{1,3}(?:,\d{0,3})?\})?){1,40}"


def _ancorado(e: str) -> str:
    return r"(?:\^|" + e + r"A)" + _seguro(e) + r"(?:\$|" + e + r"[zZ])"


_SEGURO = _seguro(_E1)
_FORMATO = (
    r"\bre\.fullmatch\(\s*r([\"'])\^?" + _seguro(_E1) + r"(?:\$|\\Z)?\1\s*,\s*@v@\s*[,)]",
    r"\bre\.fullmatch\(\s*([\"'])\^?" + _seguro(_E12) + r"(?:\$|\\{1,2}Z)?\1\s*,\s*@v@\s*[,)]",
    r"\bre\.match\(\s*r([\"'])\^?" + _seguro(_E1) + r"\\Z\1\s*,\s*@v@\s*[,)]",
    r"\bre\.match\(\s*([\"'])\^?" + _seguro(_E12) + r"\\{1,2}Z\1\s*,\s*@v@\s*[,)]",
    r"\b" + _RC + r"\.fullmatch\(\s*@v@\s*\)",
    r"\b@v@\.matches\(\s*\"\^?" + _seguro(_E2) + r"\$?\"\s*\)",
    r"\b" + _RC + r"\.matcher\(\s*@v@\s*\)\.matches\(\)",
    r"/\^" + _seguro(_E1) + r"\$/i?\.test\(\s*@v@\s*\)",
    r"\b" + _RA + r"\.(?:test|is_match|MatchString)\(\s*&?@v@\s*\)",
    r"\bregexp\.MatchString\(\s*\"\^" + _seguro(_E2) + r"\$\"\s*,\s*@v@\s*\)",
    r"\bregexp\.MatchString\(\s*\x60\^" + _seguro(_E1) + r"\$\x60\s*,\s*@v@\s*\)",
    r"\b@v@\.(?:chars|bytes)\(\)\.all\((?:(?:char|u8)::is_(?:ascii_)?(?:alphanumeric|digit)|\|(?P<c>\w)\|\s*"
    r"(?:(?P=c)\.is_(?:ascii_)?(?:alphanumeric|digit)\(\)|\*?(?P=c)\s*==\s*b?'[_-]')(?:\s*\|\|\s*(?:(?P=c)\.is_(?:ascii_)?"
    r"(?:alphanumeric|digit)\(\)|\*?(?P=c)\s*==\s*b?'[_-]')){0,4})\s*\)",
    r"\b@v@\.(?:isalnum|isdigit|isidentifier|isdecimal)\(\)",
)
_FORMATO_LENTES = frozenset(("caminho", "injecao"))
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
    return dict(lente_.sinks).get(linguagem, ()) + contextuais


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
    duros: set[int] = set()
    if lente_.id == "injecao" and linguagem in _APELIDOS:
        achados, duros = _chamadas_de_apelidos(linguagem, caminho, linhas, logicas, achados, indice)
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
        if dados:
            duros.add(i + 1)
        if i + 1 not in sinks:
            novos.append(Sinal(caminho, i + 1, "sink" if dados else "guard"))
    return _ordenados(achados + novos), duros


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


def _vinculado(n: Neutralizador, contexto: _Contexto, i: int, inicio: int) -> bool:
    logica = contexto.logicas[i][0]
    if n.vincular == "nenhum":
        argumento = _primeiro_argumento(logica[inicio:])
        return (n.limpa is not None and n.limpa.search(argumento) is not None and argumento.strip() != ""
                and not _identificadores(argumento, n.limpa, True))
    alvo, args = _candidatos(_declaracao(contexto, i), n.limpa)

    def direto(valor: str) -> bool:
        return (all(_controle_ok(contexto, c, valor, n.escopo, i) for c in n.controles)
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
        if _IF_SIMPLES.match(codigo[k]) and _no_topo(contexto, k, i) and _linha_guarda(contexto, padrao, valor, k):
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
    if _CONJUNCAO.search(condicao_sem) or not re.search(r"\bnot\b|!", condicao_sem):
        return False
    return bool(padrao.search(condicao)) and _receptores_constantes(contexto, condicao, valor) \
        and bool(_saida(contexto, k))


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
    r"(?:(?P<f>\b(?:sorted|len|list|tuple|frozenset|set|iter|enumerate|Contains|repr|str|keys|values|freeze|"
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
                if not m or m.group("n") not in constantes:
                    continue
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
        """(file, first line, parameters, blanked body) of each definition; test files are never indexed."""
        if self._defs is None:
            self._defs, self._defs_prontas = {}, {}
            self.gasto += sum(len(linhas) for _, linhas in self.arquivos.values())
            for c, (ling, _) in self.arquivos.items():
                if ling == CONFIG or _TESTE.search(c):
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
        candidatos = self.defs(linguagem, nome)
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
    if linguagem == "python" and texto.lstrip().startswith("("):
        args = _argumentos(_sem_textos(texto))  # a parenthesized str is not a tuple: needs a top-level comma
        return len(args) >= 2
    return padrao.search(texto) is not None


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
_RETORNO_EM = re.compile(r"(?:^|[;{:])[ \t]*return\b(?P<e>[^;\n}]*)", re.M)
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
    """(header, last line) of every loop enclosing line i, innermost first."""
    codigo, achados = contexto.codigo, []
    for h in range(i - 1, ini - 1, -1):
        if not _LACO.match(codigo[h]):
            continue
        if contexto.linguagem == "python":
            recuo, fim = _recuo(codigo[h]), h
            for k in range(h + 1, len(codigo)):
                if codigo[k].strip():
                    if _recuo(codigo[k]) <= recuo:
                        break
                    fim = k
        else:
            fim = _fim_chaves(codigo, h)
        if fim >= i:
            achados.append((h, fim))
    return achados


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
    """Exit kind of a guard body made only of log calls followed by one exit statement, else ''."""
    partes = [parte for parte in _topo(texto) if parte.strip()]
    if not partes or not all(_LOG.match(parte) for parte in partes[:-1]):
        return ""
    return _tipo_saida(partes[-1])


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
        for g in _PERTENCE[2:] + (_FORMATO if contexto.lente.id in _FORMATO_LENTES else ())]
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


def _no_topo(contexto: _Contexto, k: int, i: int) -> bool:
    """Line k is a top-level statement of the function enclosing line i (not inside if/try/loop/switch/closure)."""
    ini, fim, proprio = _escopo(contexto, i)
    if not (proprio and ini < k < i):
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
        if _no_topo(contexto, k, i) and (_guarda_em_linha(contexto, valor, k) or _guarda_ajudante(contexto, valor, k)
                                         or _guarda_da_lente(contexto, valor, k, ultima)):
            return True
    return False


_NORMALIZA = {
    "java": re.compile(r"\.normalize\(\)|\.toRealPath\(|\.getCanonical(?:Path|File)\(\)"),
    "typescript": re.compile(r"=\s*(?:await\s+)?(?:path\.(?:resolve|normalize)|(?:fs\.|fsp\.)?(?:promises\.)?realpath(?:Sync)?)\("),
    "python": re.compile(r"=\s*(?:os\.path\.)?(?:realpath|abspath|normpath)\(|=.*\.resolve\(\s*(?:strict\s*=\s*\w+\s*)?\)\s*$"),
    "go": re.compile(r":?=\s*.*filepath\.(?:Clean|Abs|EvalSymlinks)\("),
    "rust": re.compile(r"=.*\.canonicalize\(\)"),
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
    if lente_id == "desserializacao" and ling == "java":
        m = _FILTRO_OIS.match(contexto.codigo[k])
        regras = [r.strip() for r in m.group("f").split(";")] if m and m.group("v") == valor else []
        return bool(regras) and regras[-1] == "!*" and "*" not in regras
    if lente_id != "caminho" or ling not in _NORMALIZA:
        return False
    condicao = _condicao(contexto, k)
    if condicao is None or not _saida(contexto, k):
        return False
    condicao = condicao.strip()
    if condicao.startswith("(") and condicao.endswith(")") and ling not in ("java", "typescript"):
        condicao = condicao[1:-1].strip()
    if _CONJUNCAO.search(_sem_textos(condicao)):
        return False
    forma, textual = _CONTIDO[ling]
    contido = re.fullmatch(forma.replace("@v@", v), condicao)
    if contido and _argumentos("(" + contido.group("a") + ")")[0] == contido.group("a"):
        canonico = "c" in contido.groupdict() and bool(contido.group("c"))
        normalizado = canonico or (ultima is not None and bool(_NORMALIZA[ling].search(contexto.logicas[ultima][0])))
        if textual is None:  # java: String unless the value is a Path; python: str.startswith vs Path
            textual = canonico or (ling == "java" and ultima is not None
                                   and ".getCanonicalPath()" in contexto.logicas[ultima][0]) \
                or (ling == "python" and contido.group("m") == "startswith")
        return normalizado and (not textual or bool(_SEPARADOR.search(contido.group("a"))))
    partes = [x.strip() for x in re.split(_OU.get(ling, r"\|\|"), condicao)]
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


def _fixo(contexto: _Contexto, valor: str, i: int) -> bool:
    """The last assignment of `valor` (dominating line i) takes it only from a literal constant collection."""
    ini, _, proprio = _escopo(contexto, i)
    if not proprio:
        return False
    k = _ultima_atribuicao(contexto, valor, ini, i)
    if k is None or not _no_topo(contexto, k, i):
        return False
    listas = contexto.indice.listas(contexto.caminho) if contexto.indice is not None else "(?!)"
    v, linha = re.escape(valor), contexto.codigo[k]
    na_linha = (
        r"(?<![\w.$])" + v + r"\s*(?::\s*[^=\n]{1,40})?:?=\s*" + _LISTA
        + r"(?:\[[^\]\n]{1,80}\]|\.get\(\s*[^,()\n]{1,80}\))\s*;?\s*$",
        r"^\s*for\s+(?:\w+\s*,\s*)?" + v + r"(?:\s*,\s*\w+)?\s+in\s+(?:sorted\(\s*)?" + _LISTA + r"\s*\)?\s*:",
        r"^\s*for\s*\(\s*(?:const|let|var)\s+" + v + r"\s+of\s+" + _LISTA + r"\s*\)",
        r"^\s*for\s+(?:_|\w+)\s*,\s*" + v + r"\s*:=\s*range\s+" + _LISTA + r"\s*\{",
        r"^\s*for\s+" + v + r"\s*(?:,\s*\w+)?\s*:=\s*range\s+" + _LISTA + r"\s*\{",
        r"^\s*for\s+&?" + v + r"\s+in\s+&?" + _LISTA + r"(?:\.iter\(\))?\s*\{",
        r"^\s*for\s*\(\s*(?:final\s+)?\w+\s+" + v + r"\s*:\s*" + _LISTA + r"\s*\)",
    )
    if any(re.search(f.replace(_LISTA, listas), linha) for f in na_linha):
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
    chamada = _CHAMADA_RHS.match(resto)
    if not chamada:
        return False
    texto = resto[chamada.start("f"):]
    fim = _fim_chamada(texto)
    return bool(_RESTO_CHAMADA.match(texto[fim:])) and contexto.indice.resumo(
        contexto.lente, contexto.linguagem, chamada.group("f"), contexto.caminho, chamada.group("q"), k,
        _aguardada(resto, chamada.start("q"), chamada.start("f") + fim)).retorna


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
                 for g in _PERTENCE + (_FORMATO if lente_.id in _FORMATO_LENTES else ())]
    falsos = [r for r in retornos if r[1].strip().rstrip(";").strip() in ("False", "false")]
    def positivo(expressao: str, nome: str) -> bool:
        """The expression is the positive check itself: no negation/disjunction outside the recognized check."""
        resto, achou = _NAO_VAZIO.sub(" ", expressao), False
        for (g,), _ in positivos:
            padrao = _compilar(_preencher(g, indice, caminho), nome)
            if padrao.search(resto):
                resto, achou = padrao.sub(" ", resto), True
        return achou and not _NEGA_OU.search(_sem_textos(resto))
    pred = frozenset(
        posicao for posicao, nome in enumerate(params)
        if len(falsos) < len(retornos) and all(r in falsos or positivo(r[1], nome) for r in retornos))

    def simples(j: int, expressao: str) -> bool:
        for parte in _topo(expressao.strip().rstrip(";").replace(",", ";")):
            m = _SIMPLES.fullmatch(parte)
            if not m:
                return False
            nome = m.group("i")
            if nome and nome not in ("None", "null", "nil", "true", "false", "True", "False") \
                    and not _lista_permitida(contexto, nome, j):
                return False
        return True
    retorna = all(simples(j, expressao) for j, expressao, _ in retornos)
    return _Resumo(frozenset(exc), frozenset(err), pred, retorna)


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
        nomes = _nomes_de_dados(_JUNCAO_SQL.sub(" ", rhs))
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
_NEUTRAS = frozenset("new mut let const var final true false True False None null nil".split())
_NOME_OU_CHAMADA = re.compile(
    r"(?<![\w$])(?P<p>[A-Za-z_$][\w$]*(?:\s*(?:\.|::)\s*[A-Za-z_$][\w$]*){0,10})"
    r"(?P<c>\s*(?:<[^<>()\n]{0,60}>)?\s*!?\s*[(\[])?")


def _nomes_de_dados(texto: str) -> list[str] | None:
    """Data names of an expression (uppercase included), or None when it calls anything but a string builder."""
    nomes = []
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
            return (_lista_permitida(contexto, x, j) or _de_ajudante(contexto, x, j)
                    or (contexto.lente.id == "injecao" and _sql_composta(contexto, x, j)))

        resultado = proprio(valor, i)
        if not resultado:
            ini, _, escopo_proprio = _escopo(contexto, i)
            k = _ultima_atribuicao(contexto, valor, ini, i) if escopo_proprio else None
            m = _ATRIBUICAO.match(contexto.codigo[k]) if k is not None else None
            if m and m.group("t") == valor and _no_topo(contexto, k, i):
                origens = _nomes_de_dados(contexto.linhas[k][m.end():])
                origens = [x for x in origens or () if x != valor]
                resultado = bool(origens) and all(proprio(o, k) for o in origens)
        contexto._buscas[memo] = resultado
    return contexto._buscas[memo]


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


_CONSTRUCAO = {
    ("caminho", "java"): re.compile(r"(?:new\s+File\(|Paths\.get\(|Path\.of\(|[\w.]+\.resolve\()[^;()]*\)"
                                    r"(?:\.toAbsolutePath\(\))?(?:\.normalize\(\))?\s*;\s*"),
    ("caminho", "typescript"): re.compile(r"(?:await\s+)?path\.(?:resolve|join|normalize)\([^;()]*\)\s*;?\s*"),
    ("desserializacao", "java"): re.compile(r"new\s+ObjectInputStream\((?:[^;()]|\([^;()]*\))*\)\s*;\s*"),
    ("caminho", "python"): re.compile(r"(?:(?:os\.path\.)?(?:realpath|abspath|normpath)\((?:[^()]|\((?:[^()]|\([^()]*\))*\))*\)"
                                      r"|\((?:[^()]|\([^()]*\))*\)\.resolve\(\))\s*"),
    ("caminho", "go"): re.compile(r"filepath\.(?:Join|Clean|Abs)\((?:[^()]|\((?:[^()]|\([^()]*\))*\))*\)\s*"),
    ("caminho", "rust"): re.compile(r"[\w.&]+\.join\([^()]*\)\.canonicalize\(\)\??\s*;\s*"),
}


def _verificado_em_seguida(contexto: _Contexto, i: int) -> bool:
    """`T = <pure construction>` at top level whose very next statement is the lens guard on T: T is checked
    before any use, so the construction itself is not reachable with unchecked data."""
    construcao = _CONSTRUCAO.get((contexto.lente.id, contexto.linguagem))
    codigo = contexto.codigo
    fim = contexto.logicas[i][1]
    for _ in range(20):  # the sink may sit on a continuation line of the declaration
        if i == 0 or (contexto.logicas[i - 1][1] < i and not codigo[i - 1].rstrip().endswith("=")):
            break
        i -= 1
    m = _ATRIBUICAO.match(codigo[i]) if construcao else None
    if not m or re.match(r"\s*(?:try|for|using|if|while)\b", codigo[i]):
        return False
    fim = max(fim, contexto.logicas[i][1])
    texto = "\n".join(contexto.linhas[i:fim + 1])
    if not construcao.fullmatch(_sem_comentario_final(texto[m.end():]).strip()):
        return False
    j = next((x for x in range(fim + 1, min(fim + 40, len(codigo))) if codigo[x].strip()), None)
    if j is None or _recuo(codigo[j]) != _recuo(codigo[i]) or codigo[j].lstrip().startswith("}"):
        return False
    return _escopo(contexto, j)[:2] == _escopo(contexto, i)[:2] and _no_topo(contexto, i, j) \
        and _guarda_da_lente(contexto, m.group("t"), j, i)


def _sem_comentario_final(texto: str) -> str:
    return re.sub(r"\s*//[^\n]*$", "", texto)


def _por_ajudante(sinks, contexto: _Contexto, i: int) -> bool:
    """Sink data checked through a local helper, a dominating early-exit guard, an allowlist or composed SQL."""
    if contexto.indice is None or contexto.lente is None:
        return False
    if _verificado_em_seguida(contexto, i):
        return True
    logica = _declaracao(contexto, i)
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
            conjuntos.append(_identificadores(_primeiro_argumento(texto[chamada.start():]), None, True))
    for conjunto in conjuntos:
        if conjunto and all(_protegido(contexto, v, i) for v in conjunto):
            return True
    return bool(alvo and _protegido(contexto, alvo, i))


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
