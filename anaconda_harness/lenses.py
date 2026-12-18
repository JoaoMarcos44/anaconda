"""Select lenses from policy-filtered text and bound their contribution to the review prompt.

Selection uses no disk or network access. Questions requiring runtime evidence remain
textual hypotheses for a human reviewer."""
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

FILE = Path(__file__).with_name("lenses.json").resolve()
DEFAULT_FOCUS_BUDGET_BYTES = 8192
INDEX_BUDGET_BYTES = 1200
MAX_LINE = 4096
MAX_JOIN = 12
MAX_SUMMARY = 160
WRAPPER_DEPTH = 2
LANGUAGES = {
    ".py": "python", ".pyi": "python", ".java": "java", ".rs": "rust", ".go": "go",
    **dict.fromkeys((".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs"), "typescript"),
}
CODE = frozenset(LANGUAGES.values())
CONFIG = "config"
CONFIG_SUFFIXES = frozenset((".env", ".properties", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf"))
SCOPES = ("funcao", "arquivo", "linha", "vizinhanca")
NEIGHBORHOOD = 3
MAX_NEUTRALIZATION_ATTEMPTS = 64
LINKS = ("todos", "nenhum")
_ASSIGNMENT = re.compile(
    r"^\s*(?:(?:try|for|using)\s*\(\s*|(?:if|while)\s+let\s+)?(?:(?:let|const|var|final|val|auto)\s+)?(?:mut\s+)?(?:[A-Za-z_][\w.]{0,60}(?:<[^<>=\n]{0,60}>)?(?:\[\])*\s+)?"
    r"(?P<t>[a-z_]\w*)\s*(?:,\s*\w+\s*)?(?::\s*[^=\n]{1,60}?)?(?::=|=)(?![=>])")
_TEXTS = re.compile(
    r"(?P<f>\b[fF][rRbB]?(?P<q>[\"'])(?P<fc>(?:(?!(?P=q))[^\\\n]|\\.){0,4000})(?P=q))"
    r"|\x60(?P<tc>[^\x60]{0,4000})\x60|\"(?:[^\"\\\n]|\\.){0,4000}\"|'(?:[^'\\\n]|\\.){0,4000}'")
_SHELL_DYNAMIC = re.compile(
    r"[\"'](?:/(?:usr/)?bin/)?(?:sh|bash|zsh|dash|ksh|cmd|cmd\.exe|powershell|powershell\.exe|pwsh)[\"']"
    r"[^\n]{0,200}?[\"'](?:-c|/c|/C|-Command|-command)[\"']\s*\)?\s*(?:,|\.args?\(\s*(?:&?\[|vec!\[)?)\s*"
    r"(?![\"'][^\"'\\\n]{0,400}[\"']\s*[,)\]}])")
_SHELL_TEXT = {
    "python": re.compile(r"\b(?:subprocess\.)?(?:run|call|check_call|check_output|Popen)\((?=[^\n]{0,2000}\bshell\s*=\s*True)"
                         r"|\bos\.(?:system|popen)\(|\b(?:subprocess|commands)\.(?:getoutput|getstatusoutput)\("),
    "typescript": re.compile(r"(?<![\w.$])(?:exec|execSync)\(|\b(?:child_process|cp|childProcess)\.(?:exec|execSync)\("),
    "java": re.compile(r"\.exec\(\s*(?!new\s+String\s*\[)"),
}
# Aliases of command-execution functions (`const run = promisify(exec)`, `f = partial(subprocess.run, shell=True)`,
# `Runtime.getRuntime()::exec`, `run := exec.Command`, `let f = Command::new;`): their calls are the same sink.
_ALIASES = {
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
_LITERAL_PURE = re.compile(r"^\s*(?:\"(?:[^\"\\\n]|\\.)*\"|'(?:[^'\\\n]|\\.)*'|\x60[^\x60$]*\x60)\s*$")
_INTERPOLATION = re.compile(r"\$?\{([^{}]{0,200})\}")
_WITHOUT_VALUE = re.compile(
    r"\bas\s+\w+|\.(?:toString|String|as_str|as_path|as_ref|to_string|to_str|to_owned|clone|unwrap|href|display)"
    r"(?:\(\s*\))?|\?")
_BASE_JOIN = re.compile(r"(\b(?:join|Join|resolve|Paths\.get|Path\.of)|\bnew\s+File)\(\s*[A-Za-z_][\w.]*\s*,")
_OPTIONS = re.compile(r"\{[^{}\n]{0,300}\}|\b[a-z_]\w*\s*=(?!=)\s*[\w.]+")
_RECEIVER = re.compile(r"(?<![\w.$])(?<!::)([a-z_][A-Za-z0-9_]*)\s*\.\s*[A-Za-z_]")
_MODULES = frozenset(
    "os path fs fsp shlex pipes subprocess cp child_process requests httpx http https url urllib json re sys io std "
    "strings fmt exec filepath pathlib shutil tarfile zipfile logger logging log console "
    "db conn cur cursor files paths shell_escape shellescape process string bytes bufio base64 hex ioutil gzip zlib "
    "codecs".split())
_PATH = re.compile(  # C7-2: an ALL-UPPERCASE name is data too (credited only when proven a literal constant)
    r"(?<![\w.$])(?<!::)((?:[a-z_][A-Za-z0-9_]*|[A-Z][A-Z0-9_]*(?![a-z]))(?:\s*\.\s*[A-Za-z_]\w*)*)\b")
_OPENS = re.compile(r"\s*\(")
_NOT_DATA = re.compile(r"\s*(?:::|!(?!=)|=(?!=)|:(?!:))")
_IDENT = re.compile(r"(?<![\w.$])(?<!::)([a-z_][A-Za-z0-9_]*)\b(?!\s*(?:\(|\.|::|!|=(?!=)|:(?!:)))")
_WORDS = frozenset(
    "return await new with as if else elif not and or is true false none null nil self this let mut const var "
    "fn func def async yield try catch throw throws raise for while typeof instanceof void del pass lambda "
    "go defer match unsafe static final public private protected err ok".split())
VARIABLE_MARKER = "@v@"
# Cycle 3: one-level interprocedural guards, import lines, composed SQL.
_LIST = "@L@"  # replaced by the literal constant collections defined in the analysed files (see _Index.listas)
_NAME_LIST = re.compile(r"[A-Z_][A-Z0-9_]*|\w*(?i:allow|permit|valid|known|safe|whitelist|suport|aceit)\w*")
_DEFINITION_LIST = re.compile(
    r"^\s*(?:(?:export|const|let|var|static|final|private|public|protected|readonly|pub(?:\([^)\n]*\))?)\s+)*"
    r"(?:[A-Za-z_][\w<>\[\],.?&' ]{0,80}\s+)?(?P<n>[A-Za-z_]\w*)\s*(?::\s*[^=\n]{1,80})?\s*:?=\s*(?P<r>.*)$")
_WRAPPER_LIST = re.compile(
    r"^\s*(?:new\s+\w+(?:<[^>\n]{0,80}>)?\s*\(|(?:frozenset|set|tuple|dict|Set\.of|List\.of|Map\.of|Arrays\.asList|"
    r"\w+::from|vec!|phf_set!|phf_map!)\s*[\(\[{]|map\[[^\]\n]{0,60}\][\w.*\[\]]{0,60}\s*\{|\[\][\w.*]{1,60}\s*\{|&?[\[{(])")
_LITERAL_INITIAL = re.compile(r"^\s*(?:[\"'\x60\d-]|true\b|false\b|b[\"'])")
_LITERALS = r"(?:[\"'][^\"'\n]{0,80}[\"']\s*,?\s*){1,30}"
_BELONGS = (
    r"(?<![\w.$])@v@\s+(?:not\s+)?in\s+(?<![\w.$])" + _LIST + r"\b",
    r"(?<![\w.$])@v@\s+(?:not\s+)?in\s*[\[{(]\s*" + _LITERALS + r"[\]})]",
    r"(?<![\w.$])" + _LIST + r"\.(?:contains|contains_key|containsKey|has|includes)\(\s*&?\*?@v@"
    r"(?:\.as_(?:str|ref|slice)\(\))?\s*\)",  # K17: borrow/view adapters still check v itself
    r"\[\s*" + _LITERALS + r"\]\s*\.includes\(\s*@v@\s*\)",
    r"\bslices\.Contains\(\s*" + _LIST + r"\s*,\s*@v@\s*\)",
    r"(?<![\w.$])" + _LIST + r"\[\s*@v@\s*\]",
    r"\bmatches!\(\s*@v@(?:\.as_str\(\))?\s*,\s*\"[^\"\n]{0,80}\"(?:\s*\|\s*\"[^\"\n]{0,80}\"){0,30}\s*\)",
)
# Cycle 3d: a format check counts only when its pattern is a literal that is anchored (or used with a full-match
# API), has no alternation, no wildcard and only alphanumeric/underscore/dash characters (never `.`, `/`, `\`).
_RA, _RC = "@RA@", "@RC@"  # compiled regex names: anchored literal / literal for full-match APIs (see _Index.regexes)
# Escapes as written in source: raw literals (Python r"", Go ``, JS /re/) carry one backslash per regex escape,
# ordinary string literals (Java, Go "", Rust "", RegExp("")) two; Python non-raw strings accept both.
_E1, _E2, _E12 = r"\\", r"\\\\", r"\\{1,2}"


def _safe(e: str, separators: bool = True, two_dots: bool = False) -> str:
    class_name = r"\[-?(?:[a-z]-[a-z]|[A-Z]-[A-Z]|[0-9]-[0-9]|[A-Za-z0-9_]|" + e + r"[wd]){1,30}-?\]"
    simple = r"(?:(?:" + class_name + r"|[A-Za-z0-9_]|" + e + r"[wd])(?:[+*?]|\{\d{1,3}(?:,\d{0,3})?\})?){1,40}"
    if not separators:
        return simple
    # M10b-4: never-empty atoms joined by single literal separators (`-`, `\.`, and `:` for injection): no two
    # separators touch and the value never starts with one
    atom = r"(?:(?:" + class_name + r"|[A-Za-z0-9_]|" + e + r"[wd])(?:\+|\{[1-9]\d{0,2}(?:,\d{0,3})?\})?)"
    sep = r"(?:-|" + e + r"\." + (r"|:" if two_dots else "") + r")"
    return r"(?:" + simple + r"|" + atom + r"{1,20}(?:" + sep + atom + r"{1,20}){1,10})"


def _anchored(e: str) -> str:
    return r"(?:\^|" + e + r"A)" + _safe(e) + r"(?:\$|" + e + r"[zZ])"


_SAFE = _safe(_E1)


def _formats(dp: bool) -> tuple[str, ...]:
    return (
        r"\bre\.fullmatch\(\s*r([\"'])\^?" + _safe(_E1, True, dp) + r"(?:\$|\\Z)?\1\s*,\s*@v@\s*[,)]",
        r"\bre\.fullmatch\(\s*([\"'])\^?" + _safe(_E12, True, dp) + r"(?:\$|\\{1,2}Z)?\1\s*,\s*@v@\s*[,)]",
        r"\bre\.match\(\s*r([\"'])\^?" + _safe(_E1, True, dp) + r"\\Z\1\s*,\s*@v@\s*[,)]",
        r"\bre\.match\(\s*([\"'])\^?" + _safe(_E12, True, dp) + r"\\{1,2}Z\1\s*,\s*@v@\s*[,)]",
        r"\b" + _RC + r"\.fullmatch\(\s*@v@\s*\)",
        r"\b@v@\.matches\(\s*\"\^?" + _safe(_E2, True, dp) + r"\$?\"\s*\)",
        r"\b" + _RC + r"\.matcher\(\s*@v@\s*\)\.matches\(\)",
        r"/\^" + _safe(_E1, True, dp) + r"\$/i?\.test\(\s*@v@\s*\)",
        r"\b" + _RA + r"\.(?:test|is_match|MatchString)\(\s*&?@v@\s*\)",
        r"\bregexp\.MatchString\(\s*\"\^" + _safe(_E2, True, dp) + r"\$\"\s*,\s*@v@\s*\)",
        r"\bregexp\.MatchString\(\s*\x60\^" + _safe(_E1, True, dp) + r"\$\x60\s*,\s*@v@\s*\)",
        r"\b@v@\.(?:chars|bytes)\(\)\.all\((?:(?:char|u8)::is_(?:ascii_)?(?:alphanumeric|digit)|\|(?P<c>\w)\|\s*"
        r"(?:(?P=c)\.is_(?:ascii_)?(?:alphanumeric|digit)\(\)|\*?(?P=c)\s*==\s*b?'[_-]')(?:\s*\|\|\s*(?:(?P=c)\.is_(?:ascii_)?"
        r"(?:alphanumeric|digit)\(\)|\*?(?P=c)\s*==\s*b?'[_-]')){0,4})\s*\)",
        r"\b@v@\.(?:isalnum|isdigit|isidentifier|isdecimal)\(\)",
    )


_FORMAT = _formats(False)
_FORMAT_INJ = _formats(True)  # M10b-4: `:` separates only for injection
_FORMAT_LENSES = frozenset(("caminho", "injecao"))


def _formats_of(lens_id: str) -> tuple[str, ...]:
    return _FORMAT_INJ if lens_id == "injecao" else _FORMAT if lens_id in _FORMAT_LENSES else ()
_OUTPUT = re.compile(r"\b(?:return|raise|throw|continue|break)\b|panic!|bail!|unreachable!|\babort\(|os\.Exit\(|"
                    r"log\.Fatal|sys\.exit\(")
_THROWS = re.compile(r"\braise\b|\bthrow\b|\bErr\(|errors\.New\(|fmt\.Errorf\(|bail!|panic!|\babort\(")
_SE = re.compile(r"^\s*(?:\}\s*)?(?:if|elif|else\s+if|unless|guard)\b")
_NEGATION = re.compile(r"\bnot\b|!(?!=)")
_IF_DENIED = re.compile(r"^\s*if\s*\(?\s*(?:not\s+|!\s*)"
                        r"(?P<q>(?:self|this)\.|\w+::|\w+\.)?(?P<f>[A-Za-z_]\w*)\s*\(")
_IF_ERROR = re.compile(r"^\s*if\s+(?P<e>\w+)\s*:?=\s*(?P<q>\w+\.)?(?P<f>[A-Za-z_]\w*)\s*\([^\n]*;\s*(?P=e)\s*!=\s*nil")
_ENSURE = re.compile(r"^\s*ensure!\(\s*(?P<q>\w+::)?(?P<f>[A-Za-z_]\w*)\s*\(")
_CALL_LOOSE = re.compile(r"^\s*(?:try\s+|await\s+)?(?P<q>(?:self|this)\.|\w+::)?(?P<f>[a-z_]\w*)\s*\(")
_CALL_RHS = re.compile(r"^\s*(?:await\s+|try\s+)?(?P<q>(?:(?:self|this)\.|[A-Za-z_]\w*(?:\.|::))*)(?P<f>[a-z_]\w*)\s*\(")
_REST_CALL = re.compile(r"^\s*(?:[?!]|\.unwrap\(\)|\.expect\([^()\n]{0,200}\))*\s*;?\s*(?:#.*|//.*)?$")
_RETURN = re.compile(r"^\s*return\b(?P<e>[^\n;]*)")
_CALL_SQL = re.compile(
    r"(?:\.(?:execute|executemany|executescript|executeQuery|executeUpdate|query|query_row|query_map|raw|prepare|"
    r"prepareStatement|createQuery|createNativeQuery|Query|QueryRow|QueryContext|QueryRowContext|Exec|ExecContext|"
    r"Prepare|PrepareContext|exec|Raw|Where|Order)|\bsqlx::query(?:_as|_scalar)?(?:::<[^>\n]{0,80}>)?)\(")
_JOIN_SQL = re.compile(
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
ROLES = ("source", "sink", "guard", "impact", "preconditions")
_KEYS = {"id", "titulo", "resumo", "prioridade", "cwes", "checklist", "controles", "hipoteses_humanas", "sinais"}
_FORBIDDEN = re.compile(
    r"https?://|\b(?:curl|wget|powershell|bash|subprocess|execute|executar|execute-o|rode|rodar|run|"
    r"envie|enviar|dispare|disparar|conecte|payload|exploit)\b", re.IGNORECASE)
_ID = re.compile(r"[a-z][a-z_]{1,39}")
_CWE = re.compile(r"(?:CWE-)?([1-9][0-9]{0,4})", re.IGNORECASE)
_HEADER = ("Lentes de classe de falha (somente leitura estática do texto fornecido; "
              "cite cada etapa ou registre a lacuna):")
_HEADER_INDEX = ("Índice de lentes (nenhum sinal específico encontrado; consulte só se o texto "
                     "sugerir a família):")
_DEFINITIONS = {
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
_RESERVED = {"if", "for", "while", "switch", "catch", "return", "function", "new", "else", "main", "init",
               "__init__", "do", "try", "with", "match", "loop", "fn", "func", "def", "class", "struct", "impl"}


@dataclass(frozen=True)
class Item:
    role: str
    text: str


@dataclass(frozen=True)
class Neutralizer:
    """A sink hit matching `sink` is neutralized when every `controles` template matches in `escopo`,
    `veta` does not, and (with `apaga`) no sink pattern survives once the controlled text is removed.

    With `vincular`, `@v@` is bound to the sink's data: the assigned variable of the sink line, or every
    identifier argument left after `limpa` must pass ("todos"; one level of aliasing inside the function is
    followed), or no identifier may remain in the sink's first argument once `limpa` is removed ("nenhum").
    """
    sink: re.Pattern
    controls: tuple[str, ...] = ()
    vetoes: str | None = None
    scope: str = "funcao"
    deletes: re.Pattern | None = None
    link: str | None = None
    clear: re.Pattern | None = None


@dataclass(frozen=True)
class Lens:
    id: str
    title: str
    summary: str
    priority: int
    cwes: tuple[int, ...]
    checklist: tuple[Item, ...]
    controls: tuple[str, ...]
    human_hypotheses: tuple[str, ...]
    sources: tuple[tuple[str, tuple[re.Pattern, ...]], ...]
    sinks: tuple[tuple[str, tuple[re.Pattern, ...]], ...]
    compounds: tuple[tuple[str, tuple[tuple[re.Pattern, re.Pattern], ...]], ...] = ()
    neutralizers: tuple[tuple[str, tuple[Neutralizer, ...]], ...] = ()


@dataclass(frozen=True)
class Signal:
    path: str
    line: int
    role: str


@dataclass(frozen=True)
class Selection:
    lenses: tuple[Lens, ...]
    signals_by_lens: dict[str, tuple[Signal, ...]]
    omitted: tuple[str, ...]
    index: bool = False
    exhausted: bool = False  # the scan budget ran out: every lens was selected (fail open), not a real selection


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError("lenses.json inválido: " + message)


def _texts(value, field: str) -> tuple[str, ...]:
    _require(isinstance(value, list) and value and all(isinstance(t, str) and t.strip() for t in value),
            f"{field} deve ser lista não vazia de textos")
    for text in value:
        _require(not _FORBIDDEN.search(text), f"{field} contém instrução de execução ou rede")
    return tuple(value)


def _patterns(value, field: str, empty_ok: bool) -> tuple[re.Pattern, ...]:
    _require(isinstance(value, list) and (empty_ok or value) and all(isinstance(p, str) and p for p in value),
            f"{field} deve ser lista de regex")
    try:
        return tuple(re.compile(p) for p in value)
    except re.error:
        raise ValueError(f"lenses.json inválido: regex inválida em {field}") from None


def _compounds(value, field: str) -> tuple[tuple[re.Pattern, re.Pattern], ...]:
    _require(isinstance(value, list) and all(isinstance(c, dict) and set(c) == {"sink", "exige"} for c in value),
            f"{field} deve ser lista de {{sink, exige}}")
    return tuple((_patterns([c["sink"]], field, False)[0], _patterns([c["exige"]], field, False)[0]) for c in value)


def _model(text, field: str, variable: bool) -> str:
    _require(isinstance(text, str) and text, f"{field} deve ser regex")
    _require(variable or VARIABLE_MARKER not in text, f"{field}: {VARIABLE_MARKER} exige grupo (?P<v>...) no sink")
    _patterns([text.replace(VARIABLE_MARKER, "x")], field, False)
    return text


def _neutralizers(value, field: str) -> tuple[Neutralizer, ...]:
    _require(isinstance(value, list) and all(
        isinstance(n, dict) and "sink" in n
        and set(n) <= {"sink", "controle", "veta", "escopo", "apaga", "vincular", "limpa"}
        for n in value), f"{field} deve ser lista de {{sink, controle?, veta?, escopo?, apaga?, vincular?, limpa?}}")
    output = []
    for n in value:
        sink = _patterns([n["sink"]], field, False)[0]
        link = n.get("vincular")
        _require(link is None or link in LINKS, f"{field}.vincular deve ser um de {LINKS}")
        _require(not (link and "v" in sink.groupindex), f"{field}: vincular e (?P<v>...) são exclusivos")
        variable = "v" in sink.groupindex or link == "todos"
        controls = n.get("controle", [])
        _require(isinstance(controls, list), f"{field}.controle deve ser lista")
        _require(n.get("escopo", "funcao") in SCOPES, f"{field}.escopo deve ser um de {SCOPES}")
        output.append(Neutralizer(
            sink, tuple(_model(c, field, variable) for c in controls),
            _model(n["veta"], field, variable) if "veta" in n else None, n.get("escopo", "funcao"),
            _patterns([n["apaga"]], field, False)[0] if "apaga" in n else None, link,
            _patterns([n["limpa"]], field, False)[0] if "limpa" in n else None))
    return tuple(output)


def _signals(value, ident: str) -> tuple[tuple, tuple, tuple, tuple]:
    _require(isinstance(value, dict) and CODE <= set(value) <= CODE | {CONFIG}, f"{ident}: sinais por linguagem")
    sources, sinks, compounds, neutral = {}, {}, {}, {}
    for language, group in sorted(value.items()):
        if language == CONFIG:
            _require(isinstance(group, dict) and set(group) == {"sinks"}, f"{ident}.{language}: só sinks")
            sinks[language] = _patterns(group["sinks"], f"{ident}.{language}.sinks", False)
            continue
        _require(isinstance(group, dict) and {"fontes", "sinks"} <= set(group)
                <= {"fontes", "sinks", "compostos", "neutralizadores"}, f"{ident}.{language}: chaves")
        sources[language] = _patterns(group["fontes"], f"{ident}.{language}.fontes", True)
        sinks[language] = _patterns(group["sinks"], f"{ident}.{language}.sinks", False)
        compounds[language] = _compounds(group.get("compostos", []), f"{ident}.{language}.compostos")
        neutral[language] = _neutralizers(group.get("neutralizadores", []),
                                              f"{ident}.{language}.neutralizadores")
    return tuple(sources.items()), tuple(sinks.items()), tuple(compounds.items()), tuple(neutral.items())


def _checklist(value, ident: str) -> tuple[Item, ...]:
    _require(isinstance(value, list) and all(isinstance(i, dict) and set(i) == {"papel", "texto"} for i in value),
            f"{ident}: checklist")
    _require([i["papel"] for i in value] == list(ROLES), f"{ident}: checklist deve seguir {ROLES}")
    texts = _texts([i["texto"] for i in value], f"{ident}.checklist")
    return tuple(Item(i["papel"], t) for i, t in zip(value, texts))


def _lens(data) -> Lens:
    _require(isinstance(data, dict) and set(data) == _KEYS, "chaves da lente")
    ident = data["id"]
    _require(isinstance(ident, str) and _ID.fullmatch(ident) is not None, "id")
    _require(type(data["prioridade"]) is int and data["prioridade"] > 0, f"{ident}: prioridade")
    cwes = data["cwes"]
    _require(isinstance(cwes, list) and cwes and all(type(c) is int and c > 0 for c in cwes)
            and len(set(cwes)) == len(cwes), f"{ident}: cwes")
    sources, sinks, compounds, neutral = _signals(data["sinais"], ident)
    summary = _texts([data["resumo"]], f"{ident}.resumo")[0]
    _require(len(summary) <= MAX_SUMMARY, f"{ident}: resumo longo")
    return Lens(ident, _texts([data["titulo"]], f"{ident}.titulo")[0], summary, data["prioridade"], tuple(cwes),
                 _checklist(data["checklist"], ident), _texts(data["controles"], f"{ident}.controles"),
                 _texts(data["hipoteses_humanas"], f"{ident}.hipoteses_humanas"), sources, sinks, compounds,
                 neutral)


def validate(data) -> tuple[Lens, ...]:
    """Validate the strict internal schema and return lenses ordered by priority."""
    _require(isinstance(data, dict) and set(data) == {"versao", "lentes"} and data["versao"] == 1, "raiz")
    _require(isinstance(data["lentes"], list) and data["lentes"], "lentes")
    all_items = tuple(_lens(item) for item in data["lentes"])
    for field in ("id", "priority"):
        values = [getattr(l, field) for l in all_items]
        _require(len(set(values)) == len(values), f"{field} repetido")
    cwes = [c for l in all_items for c in l.cwes]
    _require(len(set(cwes)) == len(cwes), "CWE em mais de uma lente")
    return tuple(sorted(all_items, key=lambda l: (l.priority, l.id)))


@lru_cache(maxsize=1)
def load() -> tuple[Lens, ...]:
    return validate(json.loads(FILE.read_text(encoding="utf-8")))


def lens(id_or_cwe: str | int) -> Lens:
    """Find a lens by its id or by a covered CWE ("CWE-89", "89" or 89)."""
    all_items = load()
    if isinstance(id_or_cwe, str):
        for item in all_items:
            if item.id == id_or_cwe:
                return item
        number = _CWE.fullmatch(id_or_cwe.strip())
        id_or_cwe = int(number.group(1)) if number else None
    if type(id_or_cwe) is int:
        for item in all_items:
            if id_or_cwe in item.cwes:
                return item
    raise KeyError(f"Lente desconhecida: {id_or_cwe!r}")


def _language(path: str) -> str | None:
    file = PurePosixPath(path.replace("\\", "/"))
    if file.suffix.lower() in CONFIG_SUFFIXES or file.name.lower().startswith(".env"):
        return CONFIG
    return LANGUAGES.get(file.suffix.lower())


def _balance(text: str) -> int:
    return text.count("(") - text.count(")")


def _logic(lines: list[str], i: int) -> tuple[str, int]:
    """Join a call broken over lines (open parenthesis or leading method chain) up to a ceiling."""
    text, balance, j = lines[i], _balance(lines[i]), i
    while j + 1 < len(lines) and j - i < MAX_JOIN and len(text) < MAX_LINE:
        next_item = lines[j + 1].strip()
        if balance <= 0 and not next_item.startswith("."):
            break
        text, balance, j = f"{text} {next_item}", balance + _balance(next_item), j + 1
    if balance > 0:
        return lines[i], i
    return text, j


@lru_cache(maxsize=1024)
def _union(patterns: tuple) -> tuple[re.Pattern, ...]:
    """The patterns joined in one alternation (group names made unique, global flags scoped); patterns with
    numbered backreferences stay separate. Searching the union is equivalent to searching each pattern."""
    alternatives, separated = [], []
    for k, p in enumerate(patterns):
        source = p.pattern
        if re.search(r"\\[1-9]", source):
            separated.append(p)
            continue
        m = re.match(r"\(\?([aiLmsux]+)\)", source)
        if m:
            source = f"(?{m.group(1)}:{source[m.end():]})"
        source = re.sub(r"\(\?P<(\w+)>", lambda g: f"(?P<{g.group(1)}_{k}>", source)
        source = re.sub(r"\(\?P=(\w+)\)", lambda g: f"(?P={g.group(1)}_{k})", source)
        alternatives.append(f"(?:{source})")
    return ((re.compile("|".join(alternatives)),) if alternatives else ()) + tuple(separated)


def _required_literal(pattern: re.Pattern) -> tuple[str, bool] | None:
    """Longest literal run (>= 3 chars) that every match of the pattern contains, and whether it is
    case-insensitive; None when there is none (then the pattern cannot be prefiltered)."""
    if _sre is None:
        return None
    try:
        tree = _sre.parse(pattern.pattern, pattern.flags)
    except Exception:  # noqa: BLE001 - any parser change disables the prefilter
        return None
    global_ci = bool(tree.state.flags & re.IGNORECASE)

    def best(items, ci):
        finding, literal_run = ("", ci), ""
        for op, av in items:
            if op is _sre.LITERAL and not chr(av).isspace():
                literal_run += chr(av)
                continue
            if len(literal_run) > len(finding[0]):
                finding = (literal_run, ci)
            literal_run = ""
            inside = None
            if op is _sre.SUBPATTERN:
                inside = best(av[3], (ci or bool(av[1] & re.IGNORECASE)) and not av[2] & re.IGNORECASE)
            elif op in (_sre.MAX_REPEAT, _sre.MIN_REPEAT) and av[0] >= 1:
                inside = best(av[2], ci)
            if inside is not None and len(inside[0]) > len(finding[0]):
                finding = inside
        return (literal_run, ci) if len(literal_run) > len(finding[0]) else finding

    literal, ci = best(tree, global_ci)
    return (literal, ci) if len(literal) >= 3 else None


@lru_cache(maxsize=1024)
def _filter(patterns: tuple) -> re.Pattern | None:
    """Regex of required literals: a line can match one of the patterns only if it contains one of them."""
    sensitive, insensitive = set(), set()
    for p in patterns:
        finding = _required_literal(p)
        if finding is None:
            return None
        (insensitive if finding[1] else sensitive).add(finding[0])
    parts = ["|".join(map(re.escape, sorted(sensitive)))] if sensitive else []
    if insensitive:
        parts.append("(?i:" + "|".join(map(re.escape, sorted(insensitive))) + ")")
    return re.compile("|".join(parts)) if parts else None


_MAX_LANGUAGE = 64


def _conjunctions(pattern: re.Pattern) -> tuple[frozenset[tuple[str, bool]], ...] | None:
    """C7-1: requirements of a pattern in conjunctive form: every match contains, for each returned set, at least
    one of its literals (non-space strings with their case-insensitivity). Runs of literals, small character
    classes and finite alternations are expanded into literal sets; alternations of open branches give one set
    made of each branch's best set. None when the pattern cannot be parsed; () when nothing is required."""
    if _sre is None:
        return None
    try:
        tree = _sre.parse(pattern.pattern, pattern.flags)
    except Exception:  # noqa: BLE001 - any parser change disables the prefilter
        return None

    def product(a, b):
        if a is None or b is None or len(a) * len(b) > _MAX_LANGUAGE:
            return None
        return {x + y for x in a for y in b}

    def finite(items):
        collection = {""}
        for op, av in items:
            collection = product(collection, element(op, av))
            if collection is None:
                return None
        return collection

    def element(op, av):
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
        if op is _sre.SUBPATTERN:  # a scoped flag change is handled by `collection` (it knows the case-insensitivity)
            return None if (av[1] | av[2]) & re.IGNORECASE else finite(av[3])
        if op in (_sre.MAX_REPEAT, _sre.MIN_REPEAT) and av[1] <= 2:  # `x?`, `x{1,2}`: finite too
            base, union, current = finite(av[2]), set(), {""}
            if base is None:
                return None
            for k in range(av[1] + 1):
                if k >= av[0]:
                    union |= current
                current = product(current, base)
                if current is None or len(union) > _MAX_LANGUAGE:
                    return None
            return union
        if op is _sre.BRANCH:
            union = set()
            for branch in av[1]:
                f = finite(branch)
                if f is None or len(union | f) > _MAX_LANGUAGE:
                    return None
                union |= f
            return union
        return None

    def quality(collection):
        return (min(len(x) for x, _ in collection), -len(collection))

    def best(sets):
        return max(sets, key=quality) if sets else None

    def collection(items, ci):
        output, literal_run, run_ignore_case = [], {""}, ci

        def closes():
            if literal_run and all(literal_run):
                output.append(frozenset((x, run_ignore_case) for x in literal_run))
        for op, av in items:
            local_ci = ci
            if op is _sre.SUBPATTERN:
                local_ci = (ci or bool(av[1] & re.IGNORECASE)) and not av[2] & re.IGNORECASE
            f = product(literal_run, element(op, av))
            if f is not None:
                literal_run, run_ignore_case = f, run_ignore_case or local_ci
                continue
            closes()
            literal_run, run_ignore_case = {""}, ci
            if op is _sre.SUBPATTERN:
                output += collection(av[3], local_ci)
            elif op in (_sre.MAX_REPEAT, _sre.MIN_REPEAT) and av[0] >= 1:
                output += collection(av[2], ci)
            elif op is _sre.ASSERT and av[0] == 1:  # a positive lookahead matches inside the same text
                output += collection(av[1], ci)
            elif op is _sre.BRANCH:
                branches = [best(collection(branch, ci)) for branch in av[1]]
                if all(r is not None for r in branches):
                    output.append(frozenset().union(*branches))
        closes()
        return output

    return tuple(collection(tree, bool(tree.state.flags & re.IGNORECASE)))


def _trie(words) -> str:
    """B-1: a presence-only regex for a literal set factored by common prefixes (a literal that is a prefix of
    another already suffices). A flat alternation tries every literal at every position: on identifier-heavy text
    it cost up to ~26 ms per 76 KB search; the factored form tries one branch per character."""
    root: dict = {}
    for p in words:
        node = root
        for c in p:
            node = node.setdefault(c, {})
        node[""] = {}

    def emit(node: dict) -> str:
        if "" in node:
            return ""
        branches = [re.escape(c) + emit(child) for c, child in sorted(node.items())]
        return branches[0] if len(branches) == 1 else "(?:" + "|".join(branches) + ")"
    return emit(root)


class _Requirement:
    """A requirement set compiled for a fast presence test: case-sensitive literals searched in the text, case-
    insensitive ASCII literals searched lowercased in the lowercased text when the text is ASCII (exactly what
    IGNORECASE matches there), otherwise one IGNORECASE alternation."""

    def __init__(self, collection):
        sensitive = sorted(x for x, ci in collection if not ci)
        insensitive = sorted(x for x, ci in collection if ci)
        self.sensitive = re.compile(_trie(sensitive)) if sensitive else None
        self.ascii = all(x.isascii() for x in insensitive)
        self.low = re.compile(_trie({x.lower() for x in insensitive})) if insensitive else None
        self.insensitive = re.compile("(?i:" + "|".join(map(re.escape, insensitive)) + ")") if insensitive else None

    def present(self, text: str, low: str | None) -> bool:
        if self.sensitive is not None and self.sensitive.search(text):
            return True
        if self.insensitive is None:
            return False
        if low is not None and self.ascii:
            return self.low.search(low) is not None
        return self.insensitive.search(text) is not None


@lru_cache(maxsize=4096)
def _requirement(collection: frozenset) -> _Requirement:
    return _Requirement(collection)


@lru_cache(maxsize=1024)
def _prefilter(patterns: tuple) -> tuple[_Requirement, tuple[tuple[_Requirement, ...], ...]] | None:
    """C7-1: (every pattern's most selective requirement set joined, each pattern's requirement sets most
    selective first); None when some pattern has no requirement at all."""
    best, by_pattern = set(), []
    for p in patterns:
        sets = _conjunctions(p)
        if not sets:
            return None
        ordered = sorted(sets, key=lambda c: (min(len(x) for x, _ in c), -len(c)), reverse=True)
        best |= ordered[0]
        by_pattern.append(tuple(_requirement(c) for c in ordered))
    return _requirement(frozenset(best)), tuple(by_pattern)


def _live(patterns: tuple, text: str, index=None) -> list[tuple[_Requirement, ...]] | None:
    """C7-1: requirement sets of the patterns whose every requirement occurs in `text` (only those can match
    there); None when some pattern has no requirement (anything may match)."""
    pattern_filter = _prefilter(patterns) if patterns else None
    if pattern_filter is None:
        return None if patterns else []
    low = text.lower() if text.isascii() else None
    fast, by_pattern = pattern_filter
    if not fast.present(text, low):
        return []
    seen: dict[int, bool] = {}  # one search per distinct requirement set

    def present(r):
        if id(r) not in seen:
            seen[id(r)] = r.present(text, low)
        return seen[id(r)]
    live = [conjunctions for conjunctions in by_pattern if all(present(r) for r in conjunctions)]
    return live


def _can_match(patterns: tuple, text: str, index=None) -> bool:
    """C7-1: False only when no pattern can match anywhere in `text` (strict over-approximation)."""
    live = _live(patterns, text, index)
    return live is None or bool(live)


def _can_match_in_targets(patterns: tuple, text: str, targets, index=None) -> bool:
    """C7-1: like `_can_match` over `text`, then (when every live pattern needs two or more literals) all of one
    pattern's requirements must occur in a single target string (a line, a joined statement or a normal form):
    the per-line scan only ever searches such targets, and `text` contains them all."""
    if not _can_match(patterns, text, index):
        return False
    live = _live(patterns, text)
    if live is None or any(len(c) < 2 for c in live):
        return True
    for n, target in enumerate(targets):
        if index is not None and n % 64 == 0:  # B-1: the per-target search is charged for its real work
            index.spend(64 * len(live))  # one unit per conjunction searched, like one unit per scanned line
        low = target.lower() if target.isascii() else None
        if any(all(r.present(target, low) for r in c) for c in live):
            return True
    return False


def _candidate_lines(patterns, text: str, starts: list[int], logical) -> set[int] | None:
    """Lines that may match (literal prefilter over the whole file), or None when it cannot be prefiltered."""
    pattern_filter = _filter(tuple(patterns)) if patterns else None
    if pattern_filter is None:
        return None if patterns else set()
    matching_lines = {bisect_right(starts, m.start()) - 1 for m in pattern_filter.finditer(text)}
    extras = {i for i, (_, end) in enumerate(logical) if end > i and any(k in matching_lines for k in range(i, end + 1))}
    return matching_lines | extras


def _matches_patterns(patterns, lines: list[str], i: int, logic: tuple[str, int]) -> bool:
    union = _union(tuple(patterns))
    line = lines[i].lstrip()  # leading indentation never decides a match; scanning it is quadratic
    text, end = logic
    text = text.lstrip()
    if any(p.search(line) for p in union):
        # P1b: a call left open at the line end is judged on its whole statement (`prepareStatement(` then the
        # literal on the next line): the joined text starts with the line, so only end-of-line effects differ
        return end <= i or any(p.search(text) for p in union)
    if end <= i or not any(p.search(text) for p in union):
        return False
    return any(p.search(text) and not any(p.search(lines[k]) for k in range(i + 1, end + 1))
               for p in patterns)


def _sink_patterns(lens_: Lens, language: str, text: str) -> tuple[re.Pattern, ...]:
    """Sink patterns of a language; a composite sink counts only when its 'exige' occurs in the same file."""
    compounds = dict(lens_.compounds).get(language, ())
    if compounds:  # runs of indentation collapsed: scanning deep indentation with `\s*`-led patterns is quadratic
        text = _WHITESPACE.sub(" ", text)
    contextual = tuple(sink for sink, requires in compounds if requires.search(text))
    if lens_.id == "ssrf_xxe_redirect" and language == "python":
        contextual += _http_clients(text)
    return dict(lens_.sinks).get(language, ()) + contextual


_REQUEST_BY_NAME = re.compile(r"(?<![\w$])(?:[\w$]+\.)*\w*(?i:client|session|http|pool)\w*\.request\(")


def _http_clients(text: str) -> tuple[re.Pattern, ...]:
    """Python `.request(` on an HTTP client: a receiver whose name contains client/session/http/pool, or a name the
    file binds to a client constructor (`s = requests.Session()`, `with httpx.Client() as c`)."""
    names = set()
    for line in text.splitlines():
        if not re.search(r"Session\(|Client\(|PoolManager\(|ConnectionPool\(", line):
            continue
        a = re.match(r"\s*(?:self\.)?(?P<a>[A-Za-z_]\w*)\s*=\s*(?:await\s+)?(?:requests\.Session|httpx\.(?:Async)?Client|urllib3\."
                     r"(?:PoolManager|HTTPS?ConnectionPool)|aiohttp\.ClientSession)\(", line)
        if a:
            names.add(a.group("a"))
        names.update(re.findall(r"(?:requests\.Session|httpx\.(?:Async)?Client|urllib3\.(?:PoolManager|HTTPS?ConnectionPool)|"
                                r"aiohttp\.ClientSession)\([^()\n]{0,200}\)\s+as\s+([A-Za-z_]\w*)", line))
    patterns = [_REQUEST_BY_NAME]
    if names:
        patterns.append(re.compile(r"(?<![\w$.])(?:self\.)?(?:" + "|".join(map(re.escape, sorted(names))) + r")\.request\("))
    return tuple(patterns)


_WHITESPACE = re.compile(r"[ \t]{2,}")
_HAS_SPACE = re.compile(r"\s[.()]|[.(]\s|\b(?:java|javax|jakarta)\.[a-z]")
_SPACE_SCORE = re.compile(r"\s*([.()])\s*")
_QUALIFIED_JAVA = re.compile(r"\b(?:java|javax|jakarta)\.(?:[a-z]\w*\.)+(?=[A-Z])")


def _normal(logical) -> dict[int, str]:
    """Statement starts whose text changes once whitespace around `.`/`(`/`)` and Java package qualifiers are
    removed (`Runtime . getRuntime ( )`, chains split over lines, `new java.io.File(`): the sink scan also reads
    that form."""
    output = {}
    for i, (text, _) in enumerate(logical):
        if (i == 0 or logical[i - 1][1] < i) and _HAS_SPACE.search(text) \
                and not re.match(r"\s*(?:import|use|from|package|mod)\b", text):
            normal = _SPACE_SCORE.sub(r"\1", _QUALIFIED_JAVA.sub("", text))
            if normal != text:
                output[i] = normal
    return output


class _Exhausted(Exception):
    """The global scan budget ran out in the middle of a file: the selection fails open."""


def _no_possible_signal(lens_: Lens, language: str, lines: list[str], logical, normal: dict[int, str], groups,
                        index) -> bool:
    """C7-1: no line of the file can yield any signal of this lens: no required literal of any sink or source
    pattern occurs in the file text nor in its normalized statements, and (injection) no exec alias of the project,
    dynamic exec lookup or interpreter Popen can occur either. Strict over-approximation of the per-line scan."""
    patterns, text = tuple(p for _, ps in groups for p in ps), "\n".join(lines)
    targets = itertools.chain((l.lstrip() for l in lines), (t for i, (t, end) in enumerate(logical) if end > i),
                            normal.values())
    if _can_match_in_targets(patterns, text + "\n" + "\n".join(normal.values()), targets, index):
        return False
    if any(trigger.search(text) for trigger, _ in _R7B_CLASSES.get((lens_.id, language), ())):
        return False  # cycle 7b code-defined sinks: the same whole-file triggers `_recall_7b_sinks` runs them on
    if lens_.id != "injecao":
        return True
    extras = (_EXEC_DYNAMIC,) + ((_POPEN_INTERPRETER, _POPEN_WITH) if language == "python" else ())
    if _can_match(extras, text):
        return False
    if language in _ALIASES:
        names = index.aliases(language) if index is not None else frozenset(
            m.group("a") for m in map(_ALIASES[language].search, text.splitlines()) if m)
        if any(name in text for name in names):
            return False
    return True


def _findings(lens_: Lens, language: str, path: str, lines: list[str], logical, index=None) -> list[Signal]:
    """Line signals; a sink neutralized by a recognized control is reported as 'guard'."""
    text = "\n".join(lines)
    sinks = _sink_patterns(lens_, language, text)
    groups = (("sink", sinks), ("source", dict(lens_.sources).get(language, ())))
    starts, total = [], 0
    for line in lines:
        starts.append(total)
        total += len(line) + 1
    normal = index.normal(path, logical) if index is not None else _normal(logical)
    if _no_possible_signal(lens_, language, lines, logical, normal, groups, index):
        if index is not None:  # C7-1: literal searches over the file, charged like a whole-file scan
            index.spend(len(lines) // 8 + 1)
        return _seg_signals(lens_, language, path, lines, index)  # C8: segredos structural sinks
    candidates = [_candidate_lines(patterns, text, starts, logical) for _, patterns in groups]
    if index is not None:  # regex calls actually made: prefilter bytes, then per candidate line and pattern
        index.spend(len(lines) + len(text) // 64 + sum(
            (len(lines) if cand is None else len(cand) + len(normal)) * len(_union(tuple(patterns)))
            for (_, patterns), cand in zip(groups, candidates)))
    for (_, patterns), cand in zip(groups, candidates):
        if cand is not None:
            cand.update(i for i, n in normal.items() if any(p.search(n) for p in _union(tuple(patterns))))
    findings = []
    for i in range(len(lines)):
        if i % 64 == 0 and index is not None and index.exhausted():
            raise _Exhausted
        findings += [Signal(path, i + 1, "guard" if role == "sink" and _unused_import(language, lines, i, text)
                          else role)
                    for (role, patterns), cand in zip(groups, candidates)
                    if (cand is None or i in cand) and (_matches_patterns(patterns, lines, i, logical[i]) or (
                        i in normal and any(p.search(normal[i]) for p in _union(tuple(patterns)))))]
    # K8: an import line is never a sink by itself when every use of what it imports is a sink line of its own
    lines_sink = {s.line - 1 for s in findings if s.role == "sink"}
    findings = [Signal(s.path, s.line, "guard") if s.role == "sink" and _covered_import(
        language, lines, s.line - 1, lines_sink) else s for s in findings]
    hard: set[int] = set()
    if lens_.id == "injecao" and language in _ALIASES:
        findings, hard = _alias_calls(language, path, lines, logical, findings, index)
    if lens_.id == "injecao" and language == "python":
        extras = _interpreter_stdin(lines)
        hard = hard | extras
        known_lines = {s.line for s in findings if s.role == "sink"}
        findings = _ordered(findings + [Signal(path, n, "sink") for n in sorted(extras - known_lines)])
    if lens_.id == "segredos":  # C8: structural sinks (S1, S2, S4 inbound, S5) are hard
        findings, hard = _seg_merge(findings, hard, _seg_signals(lens_, language, path, lines, index))
    if lens_.id in _R7B_LENSES and index is not None:  # cycle 7b recall sinks defined in code (see that block)
        findings, hard = _with_recall_7b(lens_, language, path, lines, logical, findings, hard, index)
    neutral = dict(lens_.neutralizers).get(language, ())
    if not any(s.role == "sink" for s in findings):
        return findings
    code = index.code(path) if index is not None else None
    context, output, attempts, opened = _Context(language, lines, logical, text, lens_, index, code,
                                                            path), [], 0, False
    for s in findings:
        # Once a sink stays open (or the attempt budget runs out) the lens is selected anyway: stop checking.
        if s.role == "sink" and s.line in hard:
            opened = True
        elif s.role == "sink" and not opened and attempts < MAX_NEUTRALIZATION_ATTEMPTS:
            attempts += 1
            if index is not None:
                index.spend(NEUTRALIZATION_COST * (1 + len(neutral)))
            if _neutralized_statement(neutral, sinks, context, s.line - 1) or _location_target(context, s.line - 1):
                s = Signal(s.path, s.line, "guard")
            else:
                opened = True
        output.append(s)
    return output


def _end_of_statement(lines: list[str], k: int) -> int:
    """Last line of the statement starting at line k (same joining rules as `_statement`)."""
    text, j = lines[k], k
    while j + 1 < len(lines) and j - k < 10:
        current, next_item = text.rstrip(), lines[j + 1].strip()
        continues = (_balance(text) > 0 or current.endswith(("+", "(", ",", "\\", "||", "&&", ":=", "=", "%"))
                    or next_item.startswith(("+", ".", "||", "%", '"', "'", "`", 'f"', "f'")))
        if not continues or not next_item:
            break
        text, j = text + " " + next_item, j + 1
    return j


_REBINDS_COMPUTED = re.compile(r"\bsetattr\(\s*[\w.]+\s*,\s*(?![\"'])|\bglobals\(\)\s*(?:\[|\.\s*update\b)"
                               r"|\bvars\([\w.]*\)\s*\.\s*update\b|__dict__\s*\.\s*update\b|__dict__\s*\[")


def _computed_rebinding(file: _Context) -> bool:
    """B-2: a module's names may be rebound by computed name (`setattr(mod, k, v)`, `globals()[k] = v`,
    `globals()/vars(mod)/mod.__dict__ .update(..)`) in the defining module itself or in any analysed Python file
    that mentions the module (its file stem as a word). One cached, charged scan of all Python files."""
    project_index = file.index
    if project_index is None:
        return True
    if ("religa_computado",) not in project_index._summaries:
        python = [c for c, (l, _) in sorted(project_index.files.items()) if l == "python"]
        project_index.spend(sum(len(project_index.files[c][1]) for c in python) // 8 + 1)
        project_index._summaries[("religa_computado",)] = tuple(c for c in python if any(map(_REBINDS_COMPUTED.search, project_index.code(c))))
    suspected = project_index._summaries[("religa_computado",)]
    if not suspected:
        return False
    trunk = posixpath.splitext(posixpath.basename(file.path))[0]
    if trunk == "__init__":
        trunk = posixpath.basename(posixpath.dirname(file.path)) or trunk
    cite = project_index.with_word(trunk)
    return any(c == file.path or c in cite for c in suspected)


@lru_cache(maxsize=1)
def _expr_local() -> str:  # FA1: a value built only from the source file's location, literals, path helpers, env
    return (r"(?:(?:[(),/+\[\]]|\d|\"[^\"\\\n]*\"|'[^'\\\n]*'|__file__\b|__dirname\b|import\.meta\.url\b"
    r"|(?:os\.path\.(?:dirname|abspath|join|realpath|normpath)|path\.(?:join|resolve|dirname|normalize)"
    r"|(?:pathlib\.)?Path|fileURLToPath|str)\("
    r"|\.(?:resolve|absolute)\(\)|\.parents?\b|(?:\.\.\.)|[A-Z][A-Z0-9_]{0,60}\b|" + _READ_CONFIG.pattern
    + r")[ \t]{0,4}){1,80}")  # (whitespace only after a token: no overlap with the form's `\s*`)


def _local_constant(context: _Context, name: str, depth: int = 0) -> bool:
    """Shared 'trusted base' predicate (location constants); keep name and signature stable.
    FA1: `name` is a module constant (Python: never rebound in the analysed set, as `_CONST_LITERAL`) bound to
    an expression of `__file__`/`__dirname`/`import.meta.url`, path helpers, literals, env/config reads and other
    such constants (up to 3 levels)."""
    if name in ("__dirname", "__file__"):
        return True
    if depth > 3 or not re.fullmatch(r"[A-Za-z_]\w*", name):
        return False
    definition = _definition_literal(context, name, _expr_local())
    if definition is None:
        return False
    file, own = definition
    word = re.compile(r"(?<![\w$.])" + re.escape(own) + r"(?![\w$])")
    line = next((_literal_multiline(file, j) for j, l in enumerate(file.code)
                  if word.search(l) and _reassigns(l, own)), "")
    rhs = _TEXTS.sub('""', line[line.find("=") + 1:])
    others = [n for n in re.findall(r"(?<![\w.])[A-Z][A-Z0-9_]{0,60}\b", rhs) if n != own]
    return all(_local_constant(file, n, depth + 1) or _constant_literal(file, n) for n in others)


_BASE_OF_JOIN = re.compile(r"(?:\bjoin|\bJoin|\bresolve|Paths\.get|Path\.of|new\s+File)\(\s*([A-Za-z_][\w.]*)\s*,")


def _fa1_local_call(context: _Context, text: str, start_index: int, name: str) -> bool:
    """Integration round 5 (skeptic Fix 2): a bare call in FA1's joined tail that is still location/config data:
    Path/fileURLToPath/str, a whole env/config read (`_READ_CONFIG`), a call `_expr_local()` accepts, or a
    bare `getenv(..)` imported `from os` (read as `os.getenv(..)`)."""
    if name in ("Path", "fileURLToPath", "str"):
        return True
    end = start_index + _call_end(text[start_index:])
    call = text[start_index:end]
    if _READ_CONFIG.fullmatch(call) or re.fullmatch(_expr_local(), call):
        return True
    if name == "getenv" and re.search(r"(?m)^\s*from\s+os\s+import\s+[^\n]*\bgetenv\b", "\n".join(context.code)):
        return _READ_CONFIG.fullmatch("os." + call) is not None
    return False


def _location_target(context: _Context, i: int) -> bool:
    """FA1 (caminho): every name the sink statement can read is a location-derived (or literal / env-config)
    module constant: the join bases and the remaining data names and call receivers. A data name in the joined
    tail, or any unresolved call, keeps the sink."""
    if context.lens is None or context.lens.id != "caminho":
        return False
    text = context.logical[i][0]
    if _truncated_statement(context.lines, i):
        return False
    bases = _BASE_OF_JOIN.findall(text)
    join = _BASE_OF_JOIN.search(text)
    if join and any(not _fa1_local_call(context, text, join.end() + m.start(), m.group(1))
                      for m in re.finditer(r"(?<![\w.$])([A-Za-z_]\w*)\s*\(", text[join.end():])):
        return False  # integration (main T-py-ajudante-aninhado-dado): an unresolved bare call in the joined tail
    names = set(_identifiers(text, None, True)) | set(bases)
    names -= {"Path", "fileURLToPath", "str", "f"} if context.language == "python" and re.search(r"\bas\s+f\b", text) \
        else {"Path", "fileURLToPath", "str"}
    if not bases or not names:
        return False
    return all(_local_constant(context, x) and not _shadowed_until(context, x, i) for x in names)


def _literal_class_attribute(context: _Context, x: str) -> bool:
    """FA2 (Python): `self.NAME`/`cls.NAME` where NAME is bound in a class body to one str/int literal, no class
    of the analysed set binds it to anything else, and no analysed Python file assigns `<obj>.NAME` or calls
    `setattr(` / rebinds by computed name."""
    m = re.fullmatch(r"(?:self|cls)\.([A-Za-z_]\w*)", x)
    if m is None or context.language != "python" or context.index is None:
        return False
    name, project_index = m.group(1), context.index
    key = ("atributo_classe", name)
    if key not in project_index._summaries:
        body = re.compile(r"^(\s+)" + re.escape(name) + r"\s*(?::[^=\n]{1,40})?=(?!=)(.*)$")
        literal = re.compile(r"\s*(?:[rbuRBU]{0,2}\"[^\"\\\n]*\"|[rbuRBU]{0,2}'[^'\\\n]*'|-?\d+)\s*(?:#.*)?$")
        external = re.compile(r"\." + re.escape(name) + r"\s*(?:[-+*/%&|^]|//|\*\*|<<|>>)?=(?!=)|\bsetattr\s*\(")
        ok, seen = True, False
        python = [c for c, (l, _) in sorted(project_index.files.items()) if l == "python"]
        for c in sorted(project_index.with_word(name)):
            if project_index.files[c][0] != "python":
                continue
            code = project_index.code(c)
            project_index.spend(len(code) // 8 + 1)
            for k, l in enumerate(code):
                b = body.match(l)
                if b:
                    class_name = next((code[h] for h in range(k - 1, -1, -1) if code[h].strip()
                                   and len(code[h]) - len(code[h].lstrip()) < len(b.group(1))), "")
                    if not re.match(r"\s*class\b", class_name):
                        continue  # a local/function binding: not a class attribute (shadowing is judged elsewhere)
                    if literal.fullmatch(b.group(2)):
                        seen = True
                    else:
                        ok = False
                elif external.search(l):
                    ok = False
        project_index._summaries[key] = ok and seen and not any(
            any(map(_REBINDS_COMPUTED.search, project_index.code(c))) for c in python)
    return project_index._summaries[key]


def _literal_instance_attribute(context: _Context, x: str) -> bool:
    """L1 (extends FA2, Python): `self.NAME` where every `.NAME` assignment in the analysed Python files is
    `self.NAME = <str/int literal>` directly in a `def __init__`, with no class-body binding, no `setattr(` and no
    computed rebinding anywhere."""
    m = re.fullmatch(r"self\.([A-Za-z_]\w*)", x)
    if m is None or context.language != "python" or context.index is None:
        return False
    name, project_index = m.group(1), context.index
    key = ("atributo_instancia", name)
    if key not in project_index._summaries:
        n = re.escape(name)
        assign = re.compile(r"\." + n + r"\s*(?::[^=\n]{1,40})?(?:[-+*/%&|^]|//|\*\*|<<|>>)?=(?!=)")
        own = re.compile(r"^(\s+)self\." + n + r"\s*(?::[^=\n]{1,40})?=(?!=)\s*(?:[rbuRBU]{0,2}\"[^\"\\\n]*\""
                             r"|[rbuRBU]{0,2}'[^'\\\n]*'|-?\d+)\s*(?:#.*)?$")
        body = re.compile(r"^\s+" + n + r"\s*(?::[^=\n]{1,40})?=(?!=)")
        ok, seen = True, False
        python = [c for c, (l, _) in sorted(project_index.files.items()) if l == "python"]
        for c in sorted(project_index.with_word(name)):
            if project_index.files[c][0] != "python":
                continue
            code = project_index.code(c)
            project_index.spend(len(code) // 8 + 1)
            for k, l in enumerate(code):
                if body.match(l):
                    class_name = next((code[h] for h in range(k - 1, -1, -1) if code[h].strip()
                                   and _indent(code[h]) < _indent(l)), "")
                    if re.match(r"\s*class\b", class_name):
                        ok = False  # a class attribute too: FA2 judges that form
                if not assign.search(l):
                    continue
                b = own.match(l)
                function = next((code[h] for h in range(k - 1, -1, -1) if code[h].strip()
                               and _indent(code[h]) < _indent(l)), "") if b else ""
                if b and re.match(r"\s*(?:async\s+)?def\s+__init__\s*\(", function):
                    seen = True
                else:
                    ok = False
        project_index._summaries[key] = ok and seen and not any(
            re.search(r"\bsetattr\s*\(", l) or _REBINDS_COMPUTED.search(l) for c in python for l in project_index.code(c))
    return project_index._summaries[key]


_LIT_STR = r"(?:\"[^\"\\\n]{0,200}\"|'[^'\\\n]{0,200}')"
_LIT_SPAN = r"(?:[rbuf]?" + _LIT_STR + r"|-?\d{1,15})"


def _literal_span(context: _Context, x: str, j: int) -> bool:
    """C1: the last binding of `x` before line j (top level of its function) yields one of finitely many literals:
    a two-literal choice (`c ? "A" : "B"`, `"A" if c else "B"`, Rust `if c { "A" } else { "B" }`), a call of a
    literal-only function, or a lookup in a never-mutated literal-only map (Python/Java `.get` with no default or a
    literal default: a miss is None/null; Python `M[k]` raises; TS needs `Object.hasOwn`/`.has` with the null
    result excluded, since prototype keys reach non-literal values)."""
    if not re.fullmatch(r"[A-Za-z_$][\w$]*", x):
        return False
    start_index, _, own = _scope(context, j)
    if not own:
        return False
    k = _last_assignment(context, x, start_index, j)
    if k is None or not _at_top(context, k, j):
        return False
    line = _statement(context.code, k)
    m = re.match(r"\s*(?:(?:let|const|var|final|String|string|auto)\s+)?(?:mut\s+)?" + re.escape(x)
                 + r"(?:\s*,\s*(?P<ok>\w+))?\s*(?::\s*[\w&'<>\[\] ]{1,40})?\s*:?=(?!=)\s*(?P<r>.*?)\s*;?\s*$", line)
    if not m:
        return False
    rhs, L = m.group("r"), _LIT_SPAN
    if m.group("ok"):  # Go `v, ok := M[k]` then `if !ok { exit }`
        g = re.fullmatch(r"(?P<m>[A-Za-z_]\w*)\[[^\]\n]{1,80}\]", rhs)
        return bool(g and context.language == "go" and m.group("ok") != "_"
                    and _literal_mapping(context, g.group("m")) and _sentinel_excluded(context, m.group("ok"), k, j))
    if (re.fullmatch(r"[^?:\n]{1,200}\?\s*" + L + r"\s*:\s*" + L, rhs)
            or re.fullmatch(L + r"\s+if\s+[^\n]{1,200}?\s+else\s+" + L, rhs)
            or re.fullmatch(r"if\s+[^{}\n]{1,200}\{\s*" + L + r"\s*\}\s*else\s*\{\s*" + L + r"\s*\}", rhs)):
        return True
    if _without_functions_literals(context, rhs).strip() in ('""', ""):
        return bool(rhs.strip())
    g = (re.fullmatch(r"(?P<m>[A-Za-z_]\w*)\.get\(\s*[^,()\n]{1,80}?\s*(?:,\s*(?P<d>" + L + r"))?\s*\)", rhs)
         or re.fullmatch(r"(?P<m>[A-Za-z_]\w*)\.getOrDefault\(\s*[^,()\n]{1,80}?\s*,\s*(?P<d>" + L + r")\s*\)", rhs))
    if g and context.language in ("python", "java") and _literal_mapping(context, g.group("m")):
        return True  # L1: a miss yields None/null, itself a fixed token (no prototype keys in dict/Map)
    g = re.fullmatch(r"(?P<m>[A-Za-z_]\w*)\[[^\]\n]{1,80}\]", rhs)
    if g and context.language == "python" and _literal_mapping(context, g.group("m")):
        return True  # a miss raises KeyError
    g = re.fullmatch(r"(?:Object\.hasOwn\(\s*(?P<m>[A-Za-z_$][\w$]*)\s*,[^()\n]{1,80}\)\s*\?\s*(?P=m)\[[^\]\n]{1,120}\]"
                     r"|(?P<n>[A-Za-z_$][\w$]*)\.has\([^()\n]{1,80}\)\s*\?\s*(?P=n)\.get\([^()\n]{1,80}\))"
                     r"\s*:\s*(?:null|undefined)", rhs)
    if g and context.language == "typescript" and _literal_mapping(context, g.group("m") or g.group("n")):
        return _sentinel_excluded(context, x, k, j)
    return False


_FAILURE_RETURN = re.compile(r"\s*(?:\"\"\s*,\s*(?:false|err\w*|errors\.New\([^()\n]*\)|fmt\.Errorf\([^\n]*\))|None|null|undefined"
                            r"|nil|Err\([^\n]*\))\s*;?\s*")
_NAMES_OF_COMPOSITION = frozenset("fmt Sprintf true false nil format String str f".split())


def _validated_helper(context: _Context, x: str, j: int) -> bool:
    """C4/C5 (injection): `x` is bound, at the top level before line j, from a call of the single analysed helper
    `h(..)` (Go `x, ok := h(..)` with `!ok` excluded; Python/TS `x = h(..)` with the None/null result excluded;
    Rust `let x = h(..)?`), where h, before any success return, rejects each parameter it returns unless that
    parameter passes a recognized anchored format / character-set check (exit with the failure value), and every
    success return is composed only of checked parameters, parameters passed a literal at this call, and literals."""
    if context.index is None or not re.fullmatch(r"[A-Za-z_$][\w$]*", x):
        return False
    start_index, _, own = _scope(context, j)
    k = _last_assignment(context, x, start_index, j) if own else None
    if k is None or not _at_top(context, k, j):
        return False
    m = re.match(r"\s*(?:(?:let|const|var)\s+)?" + re.escape(x) + r"(?:\s*,\s*(?P<ok>\w+))?\s*(?::\s*[\w<>&' ]{1,40})?\s*:?=\s*"
                 r"(?P<f>[a-z_]\w*)\((?P<a>.*)\)\s*(?P<q>\?)?\s*;?\s*$", context.code[k])
    if not m:
        return False
    if m.group("ok"):
        if m.group("ok") == "_" or not _sentinel_excluded(context, m.group("ok"), k, j):
            return False
    elif not (m.group("q") and context.language == "rust") and not _sentinel_excluded(context, x, k, j):
        return False
    defs = [d for d in context.index.defs(context.language, m.group("f"))]
    if len(defs) != 1:
        return False
    c, _definition_start, params, body = defs[0]
    if c != context.path and context.language != "go" and not re.search(
            r"^\s*(?:from|import|use)\b[^\n]*\b" + re.escape(m.group("f")) + r"\b", "\n".join(_file_context(context).code), re.M):
        return False
    if c != context.path and context.language == "go" and posixpath.dirname(c) != posixpath.dirname(context.path):
        return False
    args = _arguments("(" + m.group("a") + ")")
    if len(args) != len(params):
        return False
    literals = {p for p, a in zip(params, args) if re.fullmatch(r"\s*" + _LIT_SPAN + r"\s*", a)}
    helper = _Context(context.language, body, [(l, q) for q, l in enumerate(body)], "\n".join(body), context.lens,
                         context.index, code=body, path=c)
    returns = _returns(context.language, body)
    if not returns:
        return False
    first_return = min(r for r, _, _ in returns)
    validated = set()
    for q in range(1, len(body)):
        if any(_reassigns(body[t], p) for p in params for t in range(1, q)):
            break
        for p in params:
            if _guard_in_line(helper, p, q):
                validated.add(p)
    if not validated:
        return False
    for p in validated:
        if any(_reassigns(body[t], p) for t in range(1, len(body))):
            return False
    success = 0
    for r, e, _ in returns:
        expr = re.sub(r"^\s*return\b", "", e).strip()
        if _FAILURE_RETURN.fullmatch(expr):
            continue
        if r < first_return or not any(_guard_in_line(helper, p, q) for p in validated for q in range(1, r)):
            return False
        expr = re.sub(r",\s*(?:true|nil|Ok\(\s*\))\s*$", "", expr)
        names = re.findall(r"(?<![\w$.])[A-Za-z_$][\w$]*", _with_interpolations(expr))
        if any(n not in validated and n not in literals and n not in _NAMES_OF_COMPOSITION for n in names):
            return False
        success += 1
    return success > 0


_PROFILE_SHELL = frozenset("_./:@+=,-")
_PROFILE_SQL = frozenset("_.")


def _allowed_set(context: _Context, expr: str, p: str) -> frozenset | None:
    """C5: the non-alphanumeric characters a charset predicate over `p` allows (alphanumerics always pass), or
    None when `expr` is not such a predicate. Denylists (`contains`, `any`) are never predicates."""
    v = re.escape(p)
    m = re.fullmatch(r"\s*&?" + v + r"\s*\.\s*(?:chars|bytes)\(\)\s*\.\s*all\(\s*\|(?P<c>\w+)\|\s*(?P<d>.+)\)\s*", expr) or \
        re.fullmatch(r"\s*" + v + r"\.chars\(\)\.allMatch\(\s*(?P<c>\w+)\s*->\s*(?P<d>.+)\)\s*", expr)
    if m:
        extras = set()
        for part in re.split(r"\|\|", m.group("d")):
            part, c = part.strip(), re.escape(m.group("c"))
            if re.fullmatch(r"(?:" + c + r"\.is_(?:ascii_)?(?:alphanumeric|digit|alphabetic|lowercase|uppercase)\(\)"
                            r"|Character\.is(?:LetterOrDigit|Letter|Digit)\(\s*" + c + r"\s*\))", part):
                continue
            q = re.fullmatch(r"\*?" + c + r"\s*==\s*b?'(?P<x>[^'\\]|\\'|\\\\)'", part)
            if not q:
                return None
            extras.add(q.group("x")[-1])
        return frozenset(extras)
    m = re.fullmatch(r"\s*all\(\s*(?P<c>\w+)\s+in\s+(?P<a>" + _LIT_STR + r"|[A-Z_][A-Z0-9_]*)\s+for\s+(?P=c)\s+in\s+" + v
                     + r"\s*\)\s*", expr) or re.fullmatch(r"\s*strings\.Trim\(\s*" + v + r"\s*,\s*(?P<a>\"[^\"\\\n]*\")\s*\)\s*==\s*\"\"\s*", expr)
    if m:
        a = m.group("a")
        text = a[1:-1] if a[:1] in "\"'" else _value_literal(context, a)
        if text is None:
            return None
        return frozenset(ch for ch in text if not ch.isalnum())
    if re.fullmatch(r"\s*(?:" + v + r"\.isascii\(\)\s+and\s+)?" + v + r"\.isalnum\(\)\s*", expr):
        return frozenset()
    return None


def _character_guard(context: _Context, x: str, j: int) -> bool:
    """C5: a top-level `if !pred(x) { exit }` before line j (after x's last binding), where pred is an
    allowed-character predicate inline or the single analysed helper whose body is a conjunction (no top-level
    `||`/`or`) including one over the parameter passed `x`; the allowed punctuation must fit how x is spliced
    at line j: inside '...' of the literal text (no `'`, backslash or newline) or bare (shell/SQL alphabet)."""
    start_index, _, own = _scope(context, j)
    if not own or not re.fullmatch(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*){0,3}", x):
        return False
    base = x.split(".")[0]
    last_assignment = _last_assignment(context, base, start_index, j)
    for q in range(j - 1, start_index, -1):
        if last_assignment is not None and q <= last_assignment:
            return False
        g = re.match(r"\s*if\s*(?P<a>\(?)\s*(?:!\s*|not\s+)(?P<g>[^\n]+?)\s*(?:\{|:)\s*$", context.code[q])
        if not g or not _at_top(context, q, j) or not _output(context, q):
            continue
        cond = _balanced_parentheses(g.group("g"))
        if cond is None:
            continue
        extras = _allowed_set(context, cond, x)
        if extras is None:
            h = re.fullmatch(r"\s*(?P<f>[a-z_]\w*)\((?P<a>[^()\n]*)\)\s*", g.group("g"))
            extras = _helper_predicate(context, h.group("f"), h.group("a"), x) if h else None
        if extras is not None and _fits_profile(context, x, j, extras):
            return True
    return False


def _balanced_parentheses(text: str) -> str | None:
    """C5: the negated condition with unmatched closing parens (of `if (!..)`) dropped and one wrapping pair
    removed; None when parens stay unbalanced."""
    text = text.strip()
    while text.endswith(")") and text.count(")") > text.count("("):
        text = text[:-1].rstrip()
    if text.count(")") != text.count("("):
        return None
    if text.startswith("(") and text.endswith(")") and _outer_pair(text):
        text = text[1:-1].strip()
    return text


def _outer_pair(text: str) -> bool:
    """The first `(` closes at the last character (`(a)` yes, `(a) && (b)` no)."""
    level = 0
    for k, ch in enumerate(text):
        level += (ch == "(") - (ch == ")")
        if level == 0:
            return k == len(text) - 1
    return False


def _helper_predicate(context: _Context, f: str, arguments: str, x: str) -> frozenset | None:
    if context.index is None:
        return None
    defs = context.index.defs(context.language, f)
    if len(defs) != 1 or defs[0][0] != context.path:
        return None
    _c, _start_index, params, body = defs[0]
    args = [re.sub(r"^\s*&|\.as_str\(\)\s*$", "", a).strip() for a in _arguments("(" + arguments + ")")]
    if len(args) != len(params) or x not in args:
        return None
    p = params[args.index(x)]
    if any(_reassigns(l, p) for l in body[1:]):
        return None
    lines = [l.strip() for l in body[1:] if l.strip() not in ("", "{", "}")]
    text = " ".join(lines)
    text = re.sub(r"^return\s+", "", text).rstrip(";").strip()
    if context.language == "python" and len(lines) != 1:
        return None
    if re.search(r"\breturn\b|\blet\b|;", text) or _top_has(text, ("||", " or ")):
        return None
    for part in _top_parts(text, ("&&", " and ")):
        extras = _allowed_set(context, part, p)
        if extras is not None:
            return extras
    return None


def _top_parts(text: str, seps: tuple[str, ...]) -> list[str]:
    parts, level, k, start_index = [], 0, 0, 0
    while k < len(text):
        ch = text[k]
        if ch in "([{":
            level += 1
        elif ch in ")]}":
            level -= 1
        elif ch in "\"'":
            closes = text.find(ch, k + 1)
            k = closes if closes > 0 else k
        elif level == 0:
            sep = next((sp for sp in seps if text.startswith(sp, k)), None)
            if sep:
                parts.append(text[start_index:k]); k += len(sep); start_index = k; continue
        k += 1
    return parts + [text[start_index:]]


def _top_has(text: str, seps: tuple[str, ...]) -> bool:
    return len(_top_parts(text, seps)) > 1


_PAYLOAD_SHELL = re.compile(
    r"[\"'](?:/(?:usr/)?bin/)?(?:sh|bash)[\"'][^\n]{0,200}?[\"']-c[\"']\s*\)?\s*(?:,|\.args?\(\s*)\s*(?P<p>.+)$"
    r"|\bsubprocess\.(?:run|call|check_call|check_output|Popen)\(\s*(?P<q>.+?),\s*shell\s*=\s*True\s*\)")
_INTEGER_WITHOUT_SIGNAL = r"(?:u8|u16|u32|u64|u128|usize)"


def _validated_shell(context: _Context, i: int) -> bool:
    """C4/C5 (injection, shell text): the `sh -c` payload / `shell=True` command at line i is a literal-text
    template (inline, or one top-level binding of a name before i) whose every spliced value is a literal
    constant, an unsigned integer (Rust), or checked by an anchored-format / allowed-character guard with exit
    that fits how it is spliced (quoted or bare)."""
    logic = context.logical[i][0]
    m = _PAYLOAD_SHELL.search(logic)
    if not m:
        return False
    payload = (m.group("p") or m.group("q") or "").strip()
    payload = _first_argument("(" + payload) if m.group("p") else payload
    payload = re.sub(r"^&", "", payload.strip())
    j = i
    if re.fullmatch(r"[A-Za-z_]\w*", payload):
        start_index, _, own = _scope(context, i)
        k = _last_assignment(context, payload, start_index, i) if own else None
        if k is None or not _at_top(context, k, i):
            return False
        assign = re.match(r"\s*(?:let\s+|var\s+|String\s+|final\s+String\s+)?" + re.escape(payload) + r"\s*:?=\s*(?P<r>.+?)\s*;?\s*$",
                         _statement(context.lines, k))
        if not assign:
            return False
        payload, j = assign.group("r"), k
    names = _payload_names(payload)
    if names is None or not names:
        return False
    return all(_shell_value_ok(context, x, j) for x in names)


def _payload_names(payload: str) -> list[str] | None:
    """Values spliced into a shell text: format!/Sprintf/format positional arguments, `{name}` captures,
    f-string fields and `+` operands; None when the text is not built from literals that way."""
    payload = payload.strip()
    f = re.fullmatch(r"(?:format!|fmt\.Sprintf|String\.format)\(\s*(?P<s>\"(?:[^\"\\\n]|\\.)*\")\s*(?P<a>(?:,[^\n]*)?)\)", payload)
    if f:
        names = re.findall(r"\{([A-Za-z_]\w*)(?::\??)?\}", f.group("s"))
        args = _arguments("(" + f.group("a").lstrip(",") + ")") if f.group("a").strip() else []
        return names + [re.sub(r"^&", "", a.strip()) for a in args]
    if re.fullmatch(r"f\"(?:[^\"\\\n]|\\.)*\"|f'(?:[^'\\\n]|\\.)*'", payload):
        return re.findall(r"\{\s*([A-Za-z_][\w.]*)\s*\}", payload) if not re.search(r"\{\s*[^}\w\s]", payload) else None
    parts = _top_parts(payload, ("+",))
    if len(parts) > 1:
        names = []
        for part in parts:
            part = part.strip()
            if re.fullmatch(_LIT_STR, part):
                continue
            if not re.fullmatch(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*){0,3}", part):
                return None
            names.append(part)
        return names
    return None


def _shell_value_ok(context: _Context, x: str, j: int) -> bool:
    if not re.fullmatch(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*){0,3}", x):
        return False
    if "." not in x and _constant_literal(context, x) and not _shadowed_until(context, x, j):
        return True
    if "." not in x and _without_signal(context, x, j):
        return True
    return _character_guard(context, x, j) or ("." not in x and _validated_helper(context, x, j))


def _without_signal(context: _Context, x: str, j: int) -> bool:
    """P5 (Rust): `x` is an unsigned integer: a parameter `x: u64`, `let x: u64 = ..`, or `let x =
    p.into_inner()` / `let Path(x) = p` for an extractor parameter `p: web::Path<u64>` / `Path<u64>`."""
    if context.language != "rust":
        return False
    start_index, _, own = _scope(context, j)
    if not own:
        return False
    head = " ".join(context.code[start_index:start_index + 6])
    v = re.escape(x)
    k = _last_assignment(context, x, start_index, j)
    if k is None or k <= start_index:
        return re.search(r"[(,]\s*(?:mut\s+)?" + v + r"\s*:\s*" + _INTEGER_WITHOUT_SIGNAL + r"\s*[,)]", head) is not None
    if not _at_top(context, k, j):
        return False
    line = context.code[k]
    if re.match(r"\s*let\s+(?:mut\s+)?" + v + r"\s*:\s*" + _INTEGER_WITHOUT_SIGNAL + r"\s*=", line):
        return True
    m = re.match(r"\s*let\s+" + v + r"\s*=\s*([a-z_]\w*)\.into_inner\(\)\s*;", line)
    return bool(m and re.search(r"[(,]\s*" + re.escape(m.group(1)) + r"\s*:\s*(?:web::)?(?:Path|Query)<\s*\(?\s*"
                                + _INTEGER_WITHOUT_SIGNAL + r"\s*\)?\s*>", head))


_QUERY_BY_NAME = re.compile(
    r"(?<![\w$.])(?P<r>(?:this\.|self\.)?[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)?)\.(?:prepareStatement|prepareCall|createQuery|createNativeQuery|executeQuery|executeUpdate|execute|addBatch"
    r"|queryForList|queryForObject|queryForMap|queryForRowSet|query|update|batchUpdate"
    r"|Query|QueryRow|QueryContext|QueryRowContext|Exec|ExecContext|Prepare|PrepareContext)\(\s*(?:ctx\s*,\s*|r\.Context\(\)\s*,\s*)?"
    r"(?P<n>[A-Za-z_]\w*)\s*(?=[,)])")


def _constant_query(sinks, context: _Context, i: int) -> bool:
    """C6/X1 (injection): every query call at line i on a database handle (`_receiver_handle`) whose SQL argument
    is an unshadowed name bound to a literal-only constant (`_sql_constant`) is rewritten to a literal; credit
    when no sink pattern remains in the statement."""
    logic = context.logical[i][0]

    def swap(m: re.Match) -> str:
        if _receiver_handle(context, m.group("r")) and _visible_sql_constant(context, m.group("n"), i):
            return m.group(0)[:m.start("n") - m.start()] + '""'
        return m.group(0)
    swapped = _QUERY_BY_NAME.sub(swap, logic)
    if swapped == logic:
        return False
    return not any(p.search(swapped) for p in sinks)


def _visible_sql_constant(context: _Context, name: str, i: int) -> bool:
    """C6: the constant itself is what line i reads: one-line constants use the whole-file shadow scan; Java
    multi-line `static final` ones must not be rebound by a typed parameter/local/lambda of the enclosing method."""
    if _constant_literal(context, name):
        return not _shadowed_until(context, name, i)
    if not _sql_constant(context, name):
        return False
    start_index, _, own = _scope(context, i)
    if not own:
        return False
    v = re.escape(name)
    return not any(re.search(r"(?<![\w.$])[A-Za-z_][\w.]*(?:<[^<>\n]{0,80}>)?(?:\[\])*\s+" + v + r"\s*(?=[,);=:])|(?<![\w.$])"
                             + v + r"\s*->", l) for l in context.code[start_index:i + 1])


def _sql_constant(context: _Context, name: str, depth: int = 0) -> bool:
    """C6/X1: `name` is an immutable literal constant of its file (`_constant_literal`), or a Java/Kotlin
    `static final String` / `const val` whose initializer statement (joined across lines up to `;`) holds only
    string literals, `+` and other such constants of the same file; bound once in the file."""
    if _constant_literal(context, name):
        return True
    if depth > 2 or context.language != "java":
        return False
    code = _file_context(context).code
    v = re.escape(name)
    defs = [k for k, l in enumerate(code) if re.match(
        r"\s*(?:(?:private|public|protected)\s+)?(?:static\s+final|final\s+static)\s+String\s+" + v + r"\s*=", l)]
    if len(defs) != 1 or any(re.search(r"(?<![\w$.])(?:this\.)?" + v + r"\s*(?:\+|-)?=(?!=)", l)
                             for k, l in enumerate(code) if k != defs[0]):
        return False
    end = next((k for k in range(defs[0], min(len(code), defs[0] + 40)) if ";" in code[k]), None)
    if end is None:
        return False
    text = " ".join(code[defs[0]:end + 1])
    m = re.search(r"\b" + v + r"\s*=\s*(?P<r>[^;]*);", text)
    if not m:
        return False
    for part in _top_parts(m.group("r"), ("+",)):
        part = part.strip()
        if re.fullmatch(r"\"(?:[^\"\\\n]|\\.)*\"", part):
            continue
        if re.fullmatch(r"[A-Z_][A-Z0-9_]*", part) and part != name and _sql_constant(context, part, depth + 1):
            continue
        return False
    return True


_RAW_IN_TEMPLATE = re.compile(r"(?<![\w$])(?:Prisma\.|sql\.)?(?:raw|unsafe|join)\(")


def _raw_interpolation(text: str) -> bool:
    """A `${..}` of the tagged template starting `text` calls raw()/unsafe()/join() over anything but plain
    literals (those fragments are spliced, not bound as parameters)."""
    k = text.find("\x60")
    while k >= 0:
        k = text.find("${", k + 1)
        if k < 0:
            return False
        level, end = 0, None
        for q in range(k + 1, min(len(text), k + 2000)):
            level += (text[q] == "{") - (text[q] == "}")
            if level == 0:
                end = q
                break
        if end is None:
            return True
        inside = text[k + 2:end]
        for c in _RAW_IN_TEMPLATE.finditer(inside):
            args = _arguments(inside[c.end() - 1:])
            if not args or not all(re.fullmatch(r"\s*" + _LIT_STR + r"\s*", a) for a in args):
                return True
        k = end
    return False


def _fits_profile(context: _Context, x: str, j: int, extras: frozenset) -> bool:
    """C5: how x is spliced at line j: every literal fragment around its placeholder single-quoted (shell) allows
    all but `'`, backslash and newline; otherwise the shell (or SQL) alphabet."""
    text = _statement(context.lines, j)
    sql = re.search(r"(?i)\b(?:select|insert|update|delete|where|from)\b", text) is not None
    v = re.escape(x)
    marks = len(re.findall(r"\{(?:" + v + r")?(?::\?)?\}|%s|\+\s*" + v + r"\s*\+", text))
    cited = len(re.findall(r"'[^'\n]{0,200}?\{(?:" + v + r")?(?::\?)?\}[^'\n]{0,200}?'|'%s'|'\"\s*\+\s*" + v
                             + r"\s*\+\s*\"'", text))
    if not sql and marks and marks == cited:
        return not (extras & {"'", "\\", "\n"})
    if sql:
        return extras <= _PROFILE_SQL
    return extras <= _PROFILE_SHELL and ("-" not in extras or "--" in text)


_LENSES_SPAN = frozenset({"injecao", "caminho", "ssrf_xxe_redirect"})


def _read_mapping(context: _Context, x: str, j: int) -> bool:
    """G-B: `x` names (unshadowed) a never-mutated literal-only map, read inline (`M[k]`, `M.get(k)`): every value
    read is one of its literals or the miss token (Python raises / None, Java null, Go zero value, Rust panic).
    TypeScript is excluded: prototype keys reach non-literal members (`_literal_span` needs `Object.hasOwn`)."""
    return (context.language != "typescript" and re.fullmatch(r"[A-Za-z_]\w*", x) is not None
            and _literal_mapping(context, x) and not _shadowed_until(context, x, j))


_READ_OF_MAPPING = re.compile(
    r"(?<![\w$.])(?P<m>[A-Za-z_]\w*)\s*(?:\[\s*[^\[\]\n]{1,80}?\s*\]|\.get\(\s*(?:[^(),\n]|\([^()\n]{0,80}\)){1,120}?\s*(?:,\s*"
    r"(?:[rbu]?\"[^\"\\\n]{0,200}\"|[rbu]?'[^'\\\n]{0,200}'|-?\d{1,15})\s*)?\))")


def _without_mapping_reads(context: _Context, text: str, i: int) -> str:
    """G-B: inline reads `M[k]` / `M.get(k[, literal])` of an unshadowed never-mutated literal-only map replaced by
    `""` (TypeScript excluded, see `_read_mapping`)."""
    if context.language == "typescript":
        return text
    return _READ_OF_MAPPING.sub(lambda m: _neutral(m) if _read_mapping(context, m.group("m"), i) else m.group(0), text)


_PATH_JOIN = re.compile(r"\b(?:os\.path\.join|posixpath\.join|path\.(?:join|resolve)|filepath\.Join|Paths\.get|Path\.of)\(")


_PATH_WRAPPERS = re.compile(r"(?<![\w.$])(?:str|int|float|String|Number|Path|PurePosixPath|os\.fspath|abspath|os\.path\.abspath"
                          r"|os\.path\.normpath|path\.normalize|filepath\.Clean)\(")


_TEXT_LITERAL = re.compile(r'"(?:[^"\\\n]|\\.){0,400}"|\'(?:[^\'\\\n]|\\.){0,400}\'|`[^`]{0,400}`')
_INTERPOLATED = re.compile(r"\{\s{0,4}([A-Za-z_]\w{0,60})")


def _trusted_arguments(sinks, context: _Context, i: int) -> bool:
    """Whole-argument credit (caminho/ssrf; injection with literal/constant/finite-map parts only): every sink call
    of the statement has arguments each built only from trusted parts (`_trusted_expr`)."""
    logic = context.logical[i][0]
    findings = [m for p in sinks for m in p.finditer(logic)]
    if not findings:
        return False
    for m in findings:
        rest = logic[m.start():]
        opens = rest.find("(")
        if opens < 0 or not rest[:opens].strip() or "(" not in m.group(0) and opens > len(m.group(0)) + 2:
            return False
        text = rest[opens:opens + _call_end(rest[opens:])]
        if context.lens.id == "injecao":  # C7-2: the query runs on a proven handle (or a module qualifier)
            receiver = _call_receiver(logic, m.start()) if logic[m.start():m.start() + 1] == "." else ""
            if receiver and not _receiver_handle(context, receiver) and not _qualifier(context, receiver):
                return False
        args = [a for a in _arguments(text) if a.strip()]
        chain = rest[opens + len(text):]
        while (link := re.match(r"\s*\??\.\s*[A-Za-z_]\w*\s*(?:::<[^>]{0,60}>)?\(", chain)):  # builder chain: .arg(..)
            group = chain[link.end() - 1:][:_call_end(chain[link.end() - 1:])]
            args += [a for a in _arguments(group) if a.strip()]
            chain = chain[link.end() - 1 + len(group):]
        if not args or not all(_trusted_expr(context, re.sub(r"^\s*\w+\s*=(?!=)", "", a), i, 0) for a in args):
            return False
    return True


def _trusted_expr(context: _Context, expr: str, i: int, depth: int) -> bool:
    """`expr` (at line i) holds no request data: after the shared trusted-value rewrite and path/text helpers,
    each remaining name is trusted (`_protected`, or a local single top-level assignment from a trusted
    expression) and each call is a trusted helper (`_trusted_helper`, one level)."""
    if depth > 3 or context.index is None:
        return False
    start_index, _, _ = _scope(context, i)
    if i - start_index > _LOCAL_MAX_LINES:  # bounded: per-name predicates scan the scope backwards (unclosed-brace files)
        return False
    context.index.spend(len(expr) // 16 + 1)
    injection = context.lens.id == "injecao"
    text = _without_mapping_reads(context, expr, i) if injection else _without_trusted_values(context, expr, i)
    text = _PATH_WRAPPERS.sub("(", _PATH_JOIN.sub("(", text))
    if context.language == "python":
        text = re.sub(r"\s/\s", " + ", text)  # pathlib `/`
    call = re.fullmatch(r"\s*\(?\s*(?P<f>[A-Za-z_]\w*)\((?P<a>.*)\)\s*\)?\s*", text)
    if call and call.group("f") not in _CONSTRUCTORS and _trusted_helper(
            context, call.group("f"), call.group("a"), i, depth):
        return True
    names = _data_names(text)
    if names is None:
        return False
    names = list(names) + [n for t in _TEXT_LITERAL.findall(text) for n in _INTERPOLATED.findall(t)]  # {p}, ${p}
    for x in names:
        if x in _NEUTRAL:
            continue
        if injection and not (_constant_literal(context, x) and not _shadowed_until(context, x, i)) \
                and not (_assigned_in_scope(context, x, start_index, i) and _literal_span(context, x, i)):
            if not _trusted_local(context, x, i, depth):
                return False
            continue
        if not injection and not _protected(context, x, i) and not _trusted_local(context, x, i, depth):
            return False
    return True


_LOCAL_MAX_LINES = 400


def _assigned_in_scope(context: _Context, x: str, start_index: int, i: int) -> bool:
    """Cheap pre-check: some line of [ini, i) assigns `x` (parameters never do)."""
    if not re.fullmatch(r"[A-Za-z_$][\w$]*", x):
        return False
    pattern = re.compile(r"(?<![\w$.])" + re.escape(x) + r"\s*(?::[^=\n]{1,60})?:?=(?![=>])")
    return any(pattern.search(context.code[k]) for k in range(start_index, i))


def _trusted_local(context: _Context, x: str, i: int, depth: int) -> bool:
    """`x` is a local bound once, at the top level of its function before line i, from a trusted expression."""
    if not re.fullmatch(r"[A-Za-z_$][\w$]*", x):
        return False
    start_index, _, own = _scope(context, i)
    if not own or i - start_index > _LOCAL_MAX_LINES:  # bounded backward scan (unclosed-brace files)
        return False
    context.index.spend((i - start_index) // 8 + 1)
    v = re.escape(x)
    bindings = [k for k in range(start_index, i) if re.match(r"\s*(?:(?:const|let|var|final|auto)\s+)?(?:[\w<>\[\]]+\s+)?" + v
                                                     + r"\s*(?::[^=\n]{1,60})?:?=(?![=>])", context.code[k])]
    if len(bindings) != 1 or any(_reassigns(context.code[k], x) for k in range(start_index, i) if k != bindings[0]):
        return False
    k = bindings[0]
    if not _at_top(context, k, i) or _truncated_statement(context.lines, k):
        return False
    m = re.match(r"\s*(?:(?:const|let|var|final|auto)\s+)?(?:[\w<>\[\]]+\s+)?" + v + r"\s*(?::[^=\n]{1,60})?:?=(?![=>])\s*(?P<r>.+?)\s*;?\s*$",
                 _statement(context.lines, k))
    return bool(m) and _trusted_expr(context, m.group("r"), k, depth + 1)


def _trusted_helper(context: _Context, f: str, arguments: str, i: int, depth: int) -> bool:
    """Trusted-helper return: the single analysed definition of `f` (same language), every argument at THIS call
    trusted, and every return expression of its body trusted with its parameters taken as trusted. Helpers called
    inside it are not followed further (one level); memoized per (lens, file, helper)."""
    if depth >= 3 or context.index is None:  # the helper body is judged at depth 3: no nested helpers
        return False
    args = [a for a in _arguments("(" + arguments + ")") if a.strip()] if arguments.strip() else []
    if not all(_trusted_expr(context, a, i, depth + 1) for a in args):
        return False
    defs = context.index.defs(context.language, f)
    if len(defs) != 1:
        return False
    c, start_index, params, body = defs[0]
    if len(params) != len(args):
        return False
    key = ("ajudante_confiavel", context.lens.id, c, f)
    project_index = context.index
    if key not in project_index._summaries:
        project_index._summaries[key] = False  # recursion guard
        returns = _returns(context.language, body)
        target = _ctx_file(context, c) if c != context.path else _file_context(context)
        ok = bool(returns)
        for r, e, _ in returns or ():
            expr = e
            for p in params:  # the parameters carry this call's trusted arguments
                expr = re.sub(r"(?<![\w$.])" + re.escape(p) + r"(?![\w$])", '""', expr)
            if not _trusted_expr(target, expr, min(start_index + r, len(target.code) - 1), 3):
                ok = False
                break
        project_index._summaries[key] = ok
    return project_index._summaries[key]


def _neutral(m: re.Match) -> str:
    """The literal standing for a trusted value: `0` inside an interpolation (`{..}` / `${..}`), else `""`."""
    before = m.string[:m.start()].rstrip()
    return "0" if before.endswith("{") else '""'


_ATTRIBUTES_OF_ID = r"(?:id|pk|uuid|tenant_id|tenantId|org_id|orgId|user_id|userId)"
_PRINCIPAL = {  # G-D: the session principal object of each framework, then an id-like attribute
    "python": re.compile(r"(?<![\w.])(?P<o>current_user|request\.user|g\.user)\.(?P<a>" + _ATTRIBUTES_OF_ID + r")\b(?!\s*(?:\(|=(?!=)))"),
    "typescript": re.compile(r"(?<![\w.$])(?P<o>req\.user|request\.user|ctx\.state\.user)\s*[!?]?\s*\??\.(?P<a>"
                             + _ATTRIBUTES_OF_ID + r")\b(?!\s*(?:\(|=(?!=)))"),
}
_REQUEST_DATA = re.compile(
    r"\breq\.(?:body|query|params|headers|cookies|get\(|header\()|\brequest\.(?:args|form|json|values|get_json|headers"
    r"|cookies|GET|POST|data|query_params|body|params|META|COOKIES)\b|\bctx\.(?:request\.body|query|params)\b")
_JWT_WITHOUT_VERIFY = {  # cycle 9: a token decoded without signature check is request data
    "typescript": re.compile(r"\bjwt\.decode\("),  # jsonwebtoken: decode never verifies
    "python": re.compile(r"\bjwt\.decode\([^\n]*(?:[\"']verify_signature[\"']\s*:\s*False|\bverify\s*=\s*False)"),
}
_CALL_CHECKS = re.compile(r"(?<![\w$])(?:[A-Za-z_$][\w$]*\.)*[A-Za-z_$]*[vV]erif\w*\s*\(")


def _request_value(file: _Context, expr: str, k: int, depth: int = 0) -> bool:
    """Cycle 9 (G-D): `expr`, read at line k, carries request data: a request token, an unverified JWT decode, or a
    local of its function last bound before k from such an expression (followed up to 3 levels). Arguments of a
    verification call (`jwt.verify(token, key)`) are not followed."""
    if _REQUEST_DATA.search(expr):
        return True
    without_verify = _JWT_WITHOUT_VERIFY.get(file.language)
    if without_verify is not None and without_verify.search(expr):
        return True
    if depth >= 3:
        return False
    text = _without_texts(expr)
    for m in reversed(list(_CALL_CHECKS.finditer(text))):
        end = m.end() - 1 + _call_end(text[m.end() - 1:])
        text = text[:m.start()] + '""' + text[end:]
    start_index, _, own = _scope(file, k)
    if not own:
        return False
    for x in dict.fromkeys(re.findall(r"(?<![\w$.])([A-Za-z_$][\w$]*)(?![\w$])(?!\s*\()", text)):
        j = _last_assignment(file, x, start_index, k)
        if j is None or j == start_index or j >= k:
            continue
        a = re.match(r"\s*(?:(?:const|let|var|final|auto)\s+)?(?:[\w<>\[\]]+\s+)?" + re.escape(x)
                     + r"\s*(?::[^=\n]{1,60})?:?=(?![=>])\s*(?P<r>.+?)\s*;?\s*$", _statement(file.lines, j))
        if a and _request_value(file, a.group("r"), j, depth + 1):
            return True
    return False


def _trusted_principal(context: _Context, obj: str) -> bool:
    """G-D: the principal object is never (re)bound in the analysed files of the language from request data (a
    session/DB load like `g.user = load(session[..])` is fine); `current_user` is never rebound at all. Cycle 9:
    the binding statement is judged with a local walk (`_request_value`: one intermediate variable no longer
    launders a header, and an unverified `jwt.decode(..)` is request data)."""
    if context.index is None:
        return False
    key = ("principal", context.language, obj)
    project_index = context.index
    if key not in project_index._summaries:
        assign = re.compile(r"(?<![\w.$])" + re.escape(obj).replace("\\.", r"\s*\.\s*") + r"\s*(?::[^=\n]{1,60})?=(?![=>])(?P<r>.*)")
        ok = True
        for c in sorted(project_index.with_word(obj.rsplit(".", 1)[-1])):
            if project_index.files[c][0] != context.language:
                continue
            code = project_index.code(c)
            project_index.spend(len(code) // 8 + 1)
            for k, line in enumerate(code):
                a = assign.search(line)
                if a and (obj == "current_user" or _request_value(
                        _ctx_file(context, c) if c != context.path else _file_context(context),
                        _statement(project_index.files[c][1], k), k)):
                    ok = False
        project_index._summaries[key] = ok
    return project_index._summaries[key]


def _without_principal(context: _Context, text: str) -> str:
    pattern = _PRINCIPAL.get(context.language)
    if pattern is None:
        return text
    return pattern.sub(lambda m: _neutral(m) if _trusted_principal(context, m.group("o")) else m.group(0), text)


_PAYLOAD_ORM = re.compile(  # a single persisted entity loaded by the ORM (its primary key is server-generated)
    r"\s*(?:[A-Z]\w*\.query(?:\.\w+\([^\n]*?\))*\.(?:first|one|one_or_none|first_or_404|get|get_or_404)\([^\n]*\)"
    r"|[A-Z]\w*\.objects(?:\.\w+\([^\n]*?\))*\.(?:get|first|last)\([^\n]*\)"
    r"|get_object_or_404\(\s*[A-Z]\w*\b[^\n]*\)|(?:db\.)?session\.get\(\s*[A-Z]\w*\s*,[^\n]*\))\s*$")


def _without_entity_id(context: _Context, text: str, i: int) -> str:
    """G-D (sibling): `obj.id` / `obj.pk` where obj is last bound, at the top level of the function before line i,
    to one ORM-loaded entity (SQLAlchemy `Model.query...first()`, Django `Model.objects...get()`,
    `get_object_or_404(Model, ..)`, `session.get(Model, ..)`) and never rebound otherwise (Python). Cycle 9: never
    `obj.uuid` (a uuid column is often client-supplied: `Model.create(uuid=request.json[..])`)."""
    if context.language != "python":
        return text

    def swap(m: re.Match) -> str:
        obj = m.group("o")
        start_index, _, own = _scope(context, i)
        k = _last_assignment(context, obj, start_index, i) if own else None
        if k is None or not _at_top(context, k, i):
            return m.group(0)
        a = re.match(r"\s*" + re.escape(obj) + r"\s*(?::[^=\n]{1,60})?=(?!=)(?P<r>.*)$", _statement(context.code, k))
        return _neutral(m) if a and _PAYLOAD_ORM.fullmatch(a.group("r")) else m.group(0)
    return re.sub(r"(?<![\w.])(?P<o>[a-z_]\w*)\.(?:id|pk)\b(?!\s*(?:\(|=(?!=)|\.))", swap, text)


def _without_trusted_values(context: _Context, text: str, i: int) -> str:
    """Shared trusted-value rewrite (every lens but segredos): G-B literal-map reads, G-D session-principal ids,
    and (P4 lenses only, so SQL text keeps being judged) G-E inline operator config reads, each replaced by `""`."""
    if context.lens is None or context.lens.id not in _LENSES_SPAN:
        return text
    text = _without_entity_id(context, _without_principal(context, _without_mapping_reads(context, text, i)), i)
    return _without_config(text, context, i) if context.lens.id in _LENSES_P4 else text


_INTEGER_JAVA = r"(?:long|int|short|byte|Long|Integer|Short|Byte)"
_WORDS_NOT_TYPE = frozenset("return case throw else new yield assert await go defer var const range in".split())
_INTEGER_GO = r"(?:u?int(?:8|16|32|64)?|uintptr)"
_INTEGER_RS = r"(?:[ui](?:8|16|32|64|128|size))"


def _typed_integer(context: _Context, x: str, j: int) -> bool:
    """caminho/ssrf (not argv nor SQL): every declaration of `x` in its function (parameters included) has a
    static integer type (Java primitive/boxed integers, Go ints, Rust ints, `web::Path<int>` extractor); the
    compiler keeps every later assignment integer-typed."""
    if context.language not in ("java", "go", "rust") or not re.fullmatch(r"[A-Za-z_]\w*", x):
        return False
    if context.language == "rust" and _without_signal(context, x, j):
        return True
    start_index, end, own = _scope(context, j)
    if not own:
        return False
    v = re.escape(x)
    kind = {"java": r"(?<![\w.$])(?P<t>[A-Za-z_][\w.]*(?:<[^<>\n]{0,80}>)?(?:\[\])*)\s+" + v + r"\s*(?=[,);=:])",
            "go": r"(?<![\w.])" + v + r"\s+(?P<t>\*?[\w.\[\]]+)\s*[,)=]",
            "rust": r"(?<![\w.])(?:mut\s+)?" + v + r"\s*:\s*(?P<t>&?[\w:<>]+)"}[context.language]
    integer = {"java": _INTEGER_JAVA, "go": _INTEGER_GO, "rust": _INTEGER_RS}[context.language]
    seen = 0
    for l in context.code[start_index:j + 1]:
        for m in re.finditer(kind, l):
            if m.group("t") == "var":
                return False  # cycle 9: Java `var x = ..` / `final var x` is typed by its value, not an integer
            if m.group("t") in _WORDS_NOT_TYPE:
                continue  # `return x;`, `case x:`, `throw x;`: x is used, not declared
            if not re.fullmatch(integer, m.group("t")):
                return False
            seen += 1
        if context.language == "go" and re.search(r"(?<![\w.])" + v + r"\s*(?:,\s*\w+\s*)?:=", l):
            if not re.search(r"(?<![\w.])" + v + r"\s*,\s*\w+\s*:=\s*strconv\.(?:Atoi|ParseInt|ParseUint)\(", l):
                return False  # a Go short declaration types x from its value: only the integer parsers are known
            seen += 1
        if context.language == "rust" and re.search(r"\blet\s+(?:mut\s+)?" + v + r"\b(?!\s*:)", l):
            return False  # an inferred Rust binding
    return seen > 0


def _host_list(context: _Context, sequence: str) -> bool:
    """A literal collection of host strings: inline (`{"a", "b"}` / `("a",)` / `["a"]` / Go `[]string{..}`), or a
    name the index proves immutable by construction, literal-only and never passed on (`_Index.listas`, K5: Python
    frozenset/tuple, TS non-exported read-only Set of an ES module, Java Set.of; never a Go map/slice var)."""
    sequence = sequence.strip()
    if re.fullmatch(r"(?:frozenset\(\s*|\[\]string\s*)?[\[({]\s*(?:" + _LIT_STR + r"\s*,?\s*){1,40}[\])}]\s*\)?", sequence):
        return True
    return (context.index is not None and re.fullmatch(r"[A-Za-z_$][\w$]*", sequence) is not None
            and re.fullmatch(context.index.lists(context.path), sequence) is not None)


def _checks_host(context: _Context, text: str, p: str, analyzed: list[str], parsed: bool = False) -> bool:
    """`text` (one top-level conjunct, unnegated) requires the host parsed from `p` to be in a literal host list:
    Python `urlparse(p).hostname in L` / `P.hostname in L` (P = urlparse(p) among `analyzed` lines); TS
    `L.has(new URL(p).hostname)` / `L.includes(u.hostname)` (u = new URL(p))."""
    v = re.escape(p)
    parse = {"python": r"(?:urllib\.parse\.)?urlparse\(\s*" + v + r"\s*\)", "typescript": r"new\s+URL\(\s*" + v + r"\s*\)",
             "go": r"url\.Parse\(\s*" + v + r"\s*\)"}[context.language]
    names = [m.group(1) for l in analyzed for m in [re.match(r"\s*(?:const\s+|let\s+)?([A-Za-z_$][\w$]*)(?:\s*,\s*\w+)?\s*(?::[^=\n]{1,40})?:?="
                                                               r"\s*" + parse + r"\s*;?\s*$", l)] if m]
    if parsed:  # p is itself the parsed URL (`u, err := url.Parse(..)` then `u.String()`)
        names.append(p)
    target = r"(?:\(?\s*" + parse + r"\s*\)?" + ("".join(r"|" + re.escape(n) for n in names)) + r")\.(?:hostname|host|netloc|Hostname\(\)|Host)"
    if context.language == "python":
        m = re.fullmatch(r"\s*\(?\s*" + target + r"\s+in\s+(?P<l>.+?)\s*\)?\s*", text)
    elif context.language == "go":
        m = re.fullmatch(r"\s*(?P<l>[A-Za-z_]\w*)\[\s*" + target + r"\s*\]\s*", text) or re.fullmatch(
            r"\s*slices\.Contains\(\s*(?P<l>[A-Za-z_]\w*|\[\]string\s*\{[^{}\n]*\})\s*,\s*" + target + r"\s*\)\s*", text)
    else:
        m = re.fullmatch(r"\s*(?P<l>[A-Za-z_$][\w$]*)\.(?:has|includes)\(\s*" + target + r"\s*\)\s*", text)
    return bool(m and _host_list(context, m.group("l")))


def _host_guard(context: _Context, x: str, j: int) -> bool:
    """ssrf: a top-level `if not <host check of x>: exit` before line j (after x's last binding), inline or a call of
    the single analysed same-file helper whose returned expression is a top-level conjunction (no `or`/`||`)
    including a host check of the parameter passed x (`_checks_host`). A scheme-only check earns nothing."""
    x = re.sub(r"\.(?:String\(\)|toString\(\)|href|geturl\(\))$", "", x)  # the parsed URL rendered back to text
    if context.language not in ("python", "typescript", "go") or not re.fullmatch(r"[A-Za-z_$][\w$]*", x):
        return False
    start_index, _, own = _scope(context, j)
    if not own:
        return False
    last_assignment = _last_assignment(context, x, start_index, j)
    parsed = last_assignment is not None and re.match(r"\s*(?:const\s+|let\s+)?" + re.escape(x) + r"(?:\s*,\s*\w+)?\s*:?=\s*(?:url\.Parse|new\s+URL|"
                                             r"(?:urllib\.parse\.)?urlparse)\(", context.code[last_assignment]) is not None
    for q in range(j - 1, start_index, -1):
        if last_assignment is not None and q < last_assignment or (last_assignment is not None and q == last_assignment and not parsed):
            return False
        head = re.match(r"\s*if\s*(?P<g>[^\n]+?)\s*(?:\{|:)\s*$", context.code[q]) or re.match(
            r"\s*if\s*(?P<g>\([^\n]+\))\s*\{?\s*(?:throw|return)\b[^\n]*$", context.code[q])  # `if (..) throw ..;`
        if not head or not _at_top(context, q, j) or not _output(context, q):
            continue
        cond = _balanced_parentheses(head.group("g"))
        if cond is None:
            continue
        if parsed and _changed_object(context, x, q + 1, j):
            return False  # the parsed URL checked may be rewritten before the use (`u.hostname = ..`)
        analyzed = context.code[start_index:q]
        for part in _top_parts(cond, ("||", " or ")):  # exits when any part holds: a negated host check suffices
            neg = re.fullmatch(r"\s*(?:!\s*|not\s+)(?P<c>.+?)\s*", part)
            if neg and _checks_host(context, _balanced_parentheses(neg.group("c")) or "", x, analyzed, parsed):
                return True
            outside = re.fullmatch(r"\s*(?P<a>.+?)\s+not\s+in\s+(?P<l>.+?)\s*", part)
            if outside and _checks_host(context, outside.group("a") + " in " + outside.group("l"), x, analyzed, parsed):
                return True
        g = re.fullmatch(r"\s*(?:!\s*|not\s+)(?P<g>.+)", cond)
        if not g:
            continue
        cond = _balanced_parentheses(g.group("g")) or ""
        h = re.fullmatch(r"\s*(?P<f>[A-Za-z_]\w*)\(\s*(?P<a>[^()\n]*)\)\s*", cond)
        if h and _host_helper(context, h.group("f"), h.group("a"), x):
            return True
    return False


def _changed_object(context: _Context, x: str, first_line: int, stop_line: int) -> bool:
    """A parsed URL object `x` is written (`x.field = ..`, `Object.assign(x, ..)`) or passed to any call other
    than the sink's own reading of it, between lines `de` and `ate` (exclusive)."""
    v = re.escape(x)
    write = re.compile(r"(?<![\w$.])" + v + r"\s*\.\s*\w+\s*(?:[-+*/|&]|\?\?)?=(?![=>])|\bObject\.assign\(\s*" + v + r"\b"
                         r"|\w\(\s*(?:[^()\n]*,\s*)?&?" + v + r"\s*[,)]|(?<![\w$.])" + v + r"\s*=(?!=)")
    return any(write.search(context.code[k]) for k in range(first_line, stop_line))


def _host_helper(context: _Context, f: str, arguments: str, x: str) -> bool:
    if context.index is None:
        return False
    defs = context.index.defs(context.language, f)
    if len(defs) != 1 or defs[0][0] != context.path:
        return False
    _c, _start_index, params, body = defs[0]
    args = [a.strip() for a in _arguments("(" + arguments + ")")]
    if len(args) != len(params) or x not in args:
        return False
    p = params[args.index(x)]
    if any(_reassigns(l, p) for l in body[1:]):
        return False
    lines = [l for l in body[1:] if l.strip()]
    return_value = next((k for k, l in enumerate(lines) if re.match(r"\s*return\b", l)), None)
    if return_value is None or any(re.search(r"\breturn\b", l) for l in lines[return_value + 1:]):
        return False
    text = " ".join(l.strip() for l in lines[return_value:]).strip()
    text = re.sub(r"^return\s+", "", text).rstrip(";").strip().rstrip("}").strip().rstrip(";").strip()
    text = _balanced_parentheses(text) or ""
    if not text or _top_has(text, ("||", " or ")):
        return False
    return any(_checks_host(context, part.strip(), p, lines[:return_value]) for part in _top_parts(text, ("&&", " and ")))


def _literal_mapping(context: _Context, name: str) -> bool:
    """C1: `name` is a map constant with only literal keys and values, never written in the analysed files:
    Python module-level dict literal, Java `static final Map.of/ofEntries`, TS `const` object `as const` /
    `Object.freeze` / `new Map([...])`, Go map literal (local or package)."""
    file = _file_context(context)
    key = ("mapa_literal", name)
    if key in file._searches:
        return file._searches[key]
    file._searches[key] = False
    n, lang, code = re.escape(name), context.language, file.code
    start = {
        "python": r"^" + n + r"\s*(?::[^=\n]{1,60})?=\s*(?P<a>\{)",
        "java": r"^\s*(?:(?:private|public|protected|static|final)\s+){2,4}Map\s*<[^=\n]{1,80}>\s+" + n
                + r"\s*=\s*Map\.(?:of|ofEntries)(?P<a>\()",
        "typescript": r"^\s*(?:export\s+)?const\s+" + n + r"\s*(?::[^=\n]{1,80})?=\s*(?:Object\.freeze\(\s*|new\s+Map\(\s*)?(?P<a>[{\[])",
        "go": r"^\s*(?:var\s+)?" + n + r"\s*:?=\s*map\[string\]string\s*(?P<a>\{)",
    }.get(lang)
    if start is None:
        return False
    defs = [(k, re.match(start, l)) for k, l in enumerate(code) if re.match(start, l)]
    if len(defs) != 1:
        return False
    k, m = defs[0]
    text = "\n".join(file.lines[k:k + 200])
    pos = len(file.lines[k][:m.start("a")]) + 0
    level, end, q = 0, None, pos
    while q < len(text):
        ch = text[q]
        if ch in "\"'`":  # skip the whole string literal (its brackets and quotes are data)
            closes = text.find(ch, q + 1)
            if closes < 0:
                return False
            q = closes + 1
            continue
        if ch in "([{":
            level += 1
        elif ch in ")]}":
            level -= 1
            if level == 0:
                end = q
                break
        q += 1
    if end is None:
        return False
    body = re.sub(_LIT_STR, " L ", text[pos + 1:end])
    rest = text[end + 1:].split("\n", 1)[0]
    if lang == "typescript" and not re.match(r"\s*\]?\s*\)?\s*(?:as\s+const\b|\)|\]\))", rest) and "freeze" not in file.lines[k] \
            and "new Map" not in file.lines[k]:
        return False
    body = re.sub(r"Map\.entry\(", "(", body)
    if lang == "typescript":
        body = re.sub(r"(?<![\w$])[A-Za-z_$][\w$]*\s*:", " L :", body)
    if re.sub(r"[\sL,:()\[\]\-\d.]", "", body):
        return False  # a non-literal key or value
    write = re.compile(n + r"\s*\[[^\]\n]{0,120}\]\s*(?:[-+*/|&]|\?\?)?=(?!=)|\b" + n
                         + r"\s*\.\s*(?:update|setdefault|pop|popitem|clear|put|putAll|set|delete|remove)\s*\("
                         r"|\bdel\s+" + n + r"\b|\bdelete\s*\(\s*" + n + r"\b|\b" + n + r"\s*(?:\|=|=(?!=))")
    project_index = context.index
    files = sorted(project_index.with_word(name)) if project_index is not None else [context.path]
    for c in files:
        if project_index is not None and project_index.files[c][0] != lang:
            continue
        lines = project_index.code(c) if project_index is not None else code
        if any(write.search(l) for h, l in enumerate(lines) if not (c == file.path and h == k)):
            return False
    if lang == "python" and project_index is not None and _computed_rebinding(file):
        return False
    file._searches[key] = True
    return True


_PH = r"(?:\"(?:\?|%s|\$\d{1,3}|:\w{1,40}|@p\d{1,3})\"|'(?:\?|%s|\$\d{1,3}|:\w{1,40}|@p\d{1,3})')"
_EXPR_SHORT = r"(?:[^()\[\]\n,]|\((?:[^()\n]|\([^()\n]{0,80}\))*\)){1,120}"
_JOIN_OF_MARKERS = re.compile(  # C3: a join over a sequence whose every element is a placeholder token
    # Python
    r"(?:[rbu]?" + _LIT_STR + r")\.join\(\s*(?:\[\s*" + _PH + r"\s*\]\s*\*\s*" + _EXPR_SHORT + r"|" + _PH
    + r"\s*\*\s*" + _EXPR_SHORT + r"|" + _PH + r"\s+for\s+\w+\s+in\s+" + _EXPR_SHORT
    + r"|f[\"']\$\{(?P<pi>\w+)\}[\"']\s+for\s+(?P=pi)\s+in\s+range\(" + _EXPR_SHORT + r"\))\s*\)"
    # Java
    r"|\bString\.join\(\s*" + _LIT_STR + r"\s*,\s*Collections\.nCopies\(\s*" + _EXPR_SHORT + r",\s*" + _PH + r"\s*\)\s*\)"
    r"|[\w.]+(?:\(\))?\.stream\(\)\.map\(\s*\w+\s*->\s*" + _PH + r"\s*\)\.collect\(\s*(?:Collectors\.)?joining\(\s*"
    + _LIT_STR + r"\s*\)\s*\)"
    # TypeScript
    r"|[\w.$]+\.map\(\s*(?:\(\s*\)|_\w*|\(\s*_\w*\s*\))\s*=>\s*" + _PH + r"\s*\)\.join\(\s*" + _LIT_STR + r"\s*\)"
    r"|[\w.$]+\.map\(\s*\(\s*_\w*\s*,\s*(?P<ti>\w+)\s*\)\s*=>\s*(?:`\$\$\{\s*(?P=ti)\s*(?:\+\s*\d{1,3}\s*)?\}`"
    r"|[\"']\$[\"']\s*\+\s*(?:(?P=ti)|\(\s*(?P=ti)\s*\+\s*\d{1,3}\s*\)))\s*\)"
    r"\.join\(\s*" + _LIT_STR + r"\s*\)"
    # Go
    r"|\bstrings\.TrimSuffix\(\s*strings\.Repeat\(\s*\"\?,\s?\"\s*,\s*" + _EXPR_SHORT + r"\)\s*,\s*\",\s?\"\s*\)"
    r"|\bstrings\.Repeat\(\s*\"\?,\s?\"\s*,\s*" + _EXPR_SHORT + r"\)"
    # Rust
    r"|\bvec!\[\s*" + _PH + r"\s*;\s*" + _EXPR_SHORT + r"\]\.join\(\s*" + _LIT_STR + r"\s*\)"
    r"|\(\s*\d\s*\.\.=?\s*" + _EXPR_SHORT + r"\)\.map\(\s*\|(?P<ri>\w+)\|\s*format!\(\s*\"\$\{(?P=ri)?\}\"\s*"
    r"(?:,\s*(?P=ri)\s*)?\)\s*\)\.collect::<Vec<_*\w*>>\(\)\.join\(\s*" + _LIT_STR + r"\s*\)")


def _without_markers(context: _Context, text: str) -> str:
    """C3: generated placeholder lists replaced by `""` (inline joins, and Go `strings.Join(s, ..)` over a slice
    whose every write in the function is a placeholder built from integers only)."""
    text = _JOIN_OF_MARKERS.sub('""', text)
    if context.language == "go":
        for m in reversed(list(re.finditer(r"\bstrings\.Join\(\s*(?P<s>[a-z_]\w*)\s*,\s*\"[^\"\n]{0,10}\"\s*\)", text))):
            if _slice_of_markers(context, m.group("s"), text):
                text = text[:m.start()] + '""' + text[m.end():]
    return text


def _slice_of_markers(context: _Context, name: str, text: str) -> bool:
    """C3 (Go): every occurrence of slice `name` in its function is its declaration (`make([]string, ..)`,
    `[]string{}`), a write of `"?"` / `fmt.Sprintf("$%d", INT)` / `"$"+strconv.Itoa(INT)` with INT built from loop
    indexes, int literals and `len(..)`, a `len(nome)` or a `strings.Join(nome, "..")`."""
    uses = [k for k, l in enumerate(context.code) if re.search(r"\bstrings\.Join\(\s*" + re.escape(name) + r"\b", l)]
    return bool(uses) and all(_slice_of_markers_in(context, name, k) for k in uses)


def _slice_of_markers_in(context: _Context, name: str, i: int) -> bool:
    start_index, end, own = _scope(context, i)
    if not own:
        return False
    n = re.escape(name)
    indices = set()
    for l in context.code[start_index:end + 1]:
        f = re.match(r"\s*for\s+(\w+)\s*(?:,\s*\w+\s*)?:=\s*range\b|\s*for\s+(\w+)\s*:=\s*\d+\s*;", l)
        if f:
            indices.add(f.group(1) or f.group(2))
    integer = r"(?:\d{1,6}|len\(\s*[\w.]+\s*\)|" + "|".join(map(re.escape, sorted(indices)) or ["(?!)"]) + r")"
    expr_int = integer + r"(?:\s*[-+*]\s*" + integer + r"){0,3}"
    value = (r"(?:\"\?\"|fmt\.Sprintf\(\s*\"[$@:]?p?%d\"\s*,\s*" + expr_int + r"\s*\)|\"[$@]p?\"\s*\+\s*strconv\.Itoa\(\s*"
             + expr_int + r"\s*\))")
    seen = False
    for l in context.code[start_index:end + 1]:
        if not re.search(r"(?<![\w.])" + n + r"(?!\w)", l):
            continue
        stripped = re.sub(r"\bstrings\.Join\(\s*" + n + r"\s*,\s*\"[^\"\n]{0,10}\"\s*\)|\blen\(\s*" + n + r"\s*\)", "", l)
        if not re.search(r"(?<![\w.])" + n + r"(?!\w)", stripped):
            continue
        if re.fullmatch(r"\s*" + n + r"\s*:=\s*(?:make\(\s*\[\]string\s*,[^\n]{1,80}\)|\[\]string\{\s*\})\s*", stripped) \
                or re.fullmatch(r"\s*var\s+" + n + r"\s+\[\]string\s*", stripped):
            continue
        w = re.fullmatch(r"\s*(?P<l>(?:[\w.]+(?:\[[^\]\n]{1,40}\])?\s*,\s*){0,4}" + n + r"\[[^\]\n]{1,40}\]"
                         r"(?:\s*,\s*[\w.]+(?:\[[^\]\n]{1,40}\])?){0,4})\s*=\s*(?P<r>.+?)\s*", stripped)
        a = re.fullmatch(r"\s*" + n + r"\s*=\s*append\(\s*" + n + r"\s*,\s*(?P<r>.+?)\s*\)\s*", stripped)
        if w:
            sides = [x.strip() for x in w.group("l").split(",")]
            position = next(q for q, x in enumerate(sides) if re.match(n + r"\[", x))
            parts = _arguments("(" + w.group("r") + ")") if len(sides) > 1 else [w.group("r")]
            if len(parts) != len(sides) or not re.fullmatch(value, parts[position].strip()):
                return False
            seen = True
        elif a and re.fullmatch(value, a.group("r").strip()):
            seen = True
        else:
            return False
    return seen


_CHOICE_INTERPOLATED = re.compile(
    r"\$\{\s*[^{}?:\n]{1,200}\?\s*" + _LIT_SPAN + r"\s*:\s*" + _LIT_SPAN + r"\s*\}"
    r"|(?<!\{)\{\s*" + _LIT_SPAN + r"\s+if\s+[^{}\n]{1,200}?\s+else\s+" + _LIT_SPAN + r"\s*\}(?!\})")
_CALL_SPAN = re.compile(r"(?<![\w$.])(?P<r>(?:[A-Za-z_$][\w$]*\s*(?:\.|::)\s*){0,6})(?P<f>[a-z_]\w*)\s*\(")


def _without_functions_literals(context: _Context, text: str) -> str:
    """C1: calls of a literal-only function replaced by `""`. A receiver/path-qualified call needs every analysed
    definition of that name to be literal-only and (Rust) typed `-> &'static str`; an unqualified one also needs
    the name defined in this file or named by one of its imports."""
    text = _CHOICE_INTERPOLATED.sub("", text)  # `${c ? "A" : "B"}` / `{"A" if c else "B"}` in a template
    text = _without_markers(context, text)
    if context.index is None:
        return text
    for m in reversed(list(_CALL_SPAN.finditer(text))):
        name, receiver = m.group("f"), m.group("r")
        if not _literal_function(context, name, bool(receiver)):
            continue
        if not receiver and not (any(d[0] == context.path for d in context.index.defs(context.language, name))
                                 or re.search(r"^\s*(?:from|import|use)\b[^\n]*\b" + re.escape(name) + r"\b",
                                              "\n".join(_file_context(context).code), re.M)):
            continue
        end = m.end() + _call_end(text[m.end():])
        text = text[:m.start()] + '""' + text[end:]
    return text


_NAMES_COMMON = frozenset("get set len str format join to_string clone into as_str unwrap map filter".split())


def _literal_function(context: _Context, name: str, qualified: bool) -> bool:
    """C1: every analysed definition named `name` (at least one) returns only string literals: each `return`,
    each Rust/Java match/switch arm and the Rust tail expression. A qualified call (`p.sort.column()`) resolves by
    name only, so for it Rust definitions must also declare `-> &'static str`, and common names never qualify."""
    project_index = context.index
    if name in _NAMES_COMMON or name in _CONSTRUCTORS:
        return False
    key = ("funcao_literal", context.language, name, qualified)
    if key not in project_index._summaries:
        defs = project_index.defs(context.language, name)
        ok = bool(defs)
        for c, start_index, _params, body in defs:
            lines = project_index.files[c][1][start_index:start_index + len(body)]
            if qualified and context.language == "rust" and not re.search(r"->\s*&'static\s+str\b", lines[0]):
                ok = False
            if qualified and context.language != "rust":
                ok = False
            returns = _returns(context.language, body)
            if returns is None:
                ok = False
                break
            values = [re.sub(r"^.*?(?:\breturn\b|=>)", "", lines[r]).strip().rstrip(",;").strip()
                       if re.search(r"\breturn\b|=>", lines[r]) else lines[r].strip().rstrip(",;").strip()
                       for r, _, _ in returns]
            arms = [mm.group("v") for l in lines[1:] for mm in [re.search(r"(?:=>|->)\s*(?P<v>[^,\n]*?)\s*,?\s*$", l)]
                      if mm and re.search(r"\b(?:match|switch|case)\b|=>", l + " ".join(lines))]
            if context.language not in ("rust", "java"):
                arms = []
            all_items = [v for v in values + arms if v and v not in ("{", "}")]
            if not all_items or not all(re.fullmatch(_LIT_STR, v) for v in all_items):
                ok = False
        project_index._summaries[key] = ok
    return project_index._summaries[key]


def _truncated_statement(lines: list[str], k: int) -> bool:
    """R-a: the statement starting at line k goes on past the 10-line join cap (or past 400 lines): the joined
    text is not the whole value, so nothing judged from it may be credited."""
    end = _end_of_statement(lines, k)
    if end - k < 10:
        return False
    text, j = lines[end], end
    while j + 1 < len(lines) and j - k < 400:
        current, next_item = text.rstrip(), lines[j + 1].strip()
        continues = (_balance(text) > 0 or current.endswith(("+", "(", ",", "\\", "||", "&&", ":=", "=", "%"))
                    or next_item.startswith(("+", ".", "||", "%", '"', "'", "`", 'f"', "f'")))
        if not continues or not next_item:
            break
        text, j = next_item, j + 1
    return j > end


def _neutralized_statement(neutral, sinks, context: _Context, i: int) -> bool:
    """P1a: a sink matched on a continuation line (`+ "..."`, `.call(`, a literal continuing a concatenation) is
    judged as its whole logical statement, from the statement's first line."""
    line = context.lines[i].lstrip()
    if i == 0 or not line.startswith(("+", ".", "||", "%", '"', "'", "`", 'f"', "f'")):
        return _neutralized(neutral, sinks, context, i)
    start = next((k for k in range(max(0, i - 10), i) if _end_of_statement(context.lines, k) >= i
                   and not context.lines[k].lstrip().startswith(("+", ".", "||", "%", '"', "'", "`", 'f"', "f'"))),
                  None)
    if start is None:
        return _neutralized(neutral, sinks, context, i)
    if _truncated_statement(context.lines, start):
        return False  # R-a
    context_view = context.instructions()
    return _neutralized(neutral, sinks, context_view, start)


def _alias_calls(language: str, path: str, lines: list[str], logical, findings, index):
    """Calls through an alias of a command-execution function: a sink that no control clears unless every value
    passed is a literal or escaped (then 'guard'). The alias definition line itself is only a reference."""
    definition = _ALIASES[language]
    names = index.aliases(language) if index is not None else frozenset(
        m.group("a") for m in map(definition.search, lines) if m)
    findings = [Signal(s.path, s.line, "guard") if s.role == "sink" and definition.search(lines[s.line - 1])
               else s for s in findings]
    sinks = {s.line for s in findings if s.role == "sink"}
    new, hard = [], set()
    code = index.code(path) if index is not None else _without_blocks(language, lines)
    for i, line in enumerate(code):
        # Dynamic lookup of an exec function (`getattr(subprocess, "run")`, `cp["exec"]`): always an open sink.
        if _EXEC_DYNAMIC.search(line):
            hard.add(i + 1)
            if i + 1 not in sinks:
                new.append(Signal(path, i + 1, "sink"))
    if not names:
        return _ordered(findings + new), hard
    # K10: an alias of a non-shell API defined in this file keeps direct-call semantics (argv checked like a call)
    not_shell = {n for n in names if language == "typescript" and _alias_not_shell(code, n)}
    alternative = "|".join(map(re.escape, sorted(names)))
    call = re.compile(r"(?<![\w.$])(?:" + alternative + r")(?:\s*\(|\.(?:apply|accept|call|run|get|exec)\()")
    usage = re.compile(r"(?<![\w.$])(?:" + alternative + r")\b")
    for i, line in enumerate(code):
        if definition.search(line):
            continue
        stripped = _without_texts(line)
        # Any use of the alias that is not a direct call (passed on, reassigned, returned): the sink stays open.
        if any(not call.match(stripped, u.start()) for u in usage.finditer(stripped)):
            hard.add(i + 1)
            if i + 1 not in sinks:
                new.append(Signal(path, i + 1, "sink"))
                sinks.add(i + 1)
            continue
        m = call.search(stripped)
        if not m:
            continue
        logic = logical[i][0]
        start = logic.find(m.group(0))
        data = _identifiers(_ESCAPES.sub(" ", logic[max(0, start) + len(m.group(0)) - 1:]), None, True)
        if data and not (not_shell and re.match(r"(?:" + "|".join(map(re.escape, not_shell)) + r")\b", m.group(0))):
            hard.add(i + 1)
        if i + 1 not in sinks:
            new.append(Signal(path, i + 1, "sink" if data else "guard"))
    return _ordered(findings + new), hard


_INTERPRETER = r"[\"'](?:/(?:usr/)?bin/)?(?:sh|bash|zsh|dash|python3?|node|ruby|perl)[\"']\s*(?:,\s*[\"']-s?[\"']\s*)?\]"
_POPEN_INTERPRETER = re.compile(r"^(?P<r>\s*)(?P<v>[A-Za-z_]\w*)\s*=\s*(?:subprocess\.)?Popen\(\s*\[\s*" + _INTERPRETER)
# C7-3: `with Popen(["bash"], ...) as p:` binds p too (the header may span lines)
_POPEN_WITH = re.compile(r"^(?P<r>\s*)(?:async\s+)?with\s+(?:subprocess\.)?Popen\(\s*\[\s*" + _INTERPRETER)
_WITH_AS = re.compile(r"\)\s*as\s+(?P<v>[A-Za-z_]\w*)\s*:\s*(?:#.*)?$")
_NOT_LITERAL = r"(?![rbuRBU]{0,2}[\"'][^\"'\n]{0,400}[\"']\s*[,)]|\)|None\b)"


def _interpreter_stdin(lines: list[str]) -> set[int]:
    """L1: `p = Popen(["bash"], stdin=PIPE)` (a literal shell/interpreter reading its program from stdin) and later,
    in the same function, `p.communicate(<non-literal>)` or `p.stdin.write(<non-literal>)`: 1-based sink lines."""
    sinks = set()
    for i, line in enumerate(lines):
        if "Popen" not in line:
            continue
        statement = _statement(lines, i)  # C7-3: a Black-formatted call spans lines
        m = _POPEN_INTERPRETER.match(statement)
        name = m.group("v") if m else None
        if m is None:
            m = _POPEN_WITH.match(statement)
            as_match = _WITH_AS.search(statement) if m else None
            if as_match is None:
                continue
            name = as_match.group("v")
        indent = len(m.group("r").expandtabs())
        definition = next((len(re.match(r"\s*", lines[k]).group(0).expandtabs()) for k in range(i - 1, -1, -1)
                          if re.match(r"\s*(?:async\s+)?def\b", lines[k])
                          and len(re.match(r"\s*", lines[k]).group(0).expandtabs()) < indent), -1)
        v = re.escape(name)
        usage = re.compile(r"(?<![\w.])" + v + r"\s*\.\s*(?:communicate\(\s*(?:input\s*=\s*)?|stdin\s*\.\s*write\(\s*)"
                         + _NOT_LITERAL)
        for k in range(i + 1, len(lines)):
            current = lines[k]
            if current.strip() and not current.lstrip().startswith("#") and len(current) - len(current.lstrip()) <= definition \
                    and definition >= 0:
                break
            if re.match(r"\s*" + v + r"\s*=(?!=)", current):
                break
            if usage.search(current):
                sinks.add(k + 1)
    return sinks


_EXEC_DYNAMIC = re.compile(r"\bgetattr\(\s*(?:subprocess|os|commands|pty)\s*,|\b(?:child_process|childProcess|cp)\s*\[|"
                            r"\brequire\(\s*[\"'](?:node:)?child_process[\"']\s*\)\s*\[")


def _ordered(findings: list[Signal]) -> list[Signal]:
    order = {"sink": 0, "guard": 0, "source": 1}
    return sorted(findings, key=lambda s: (s.line, order.get(s.role, 2)))


class _Context:
    """Lazy per-file view used to look for controls in the sink's line, function or file (memoized)."""

    def __init__(self, language: str, lines: list[str], logical, text: str, lens_=None, index=None,
                 code=None, path: str = ""):
        self.language, self.lines, self.logical, self.text = language, lines, logical, text
        self.lens, self.index, self._code, self.path = lens_, index, code, path
        self._functions = None
        self._texts: dict[tuple, str] = {}
        self._searches: dict[tuple, bool] = {}

    def instructions(self) -> "_Context":
        """P1a: the same file seen with each line's logical text extended to its whole statement (`+`/literal
        continuations included); built once per file, only for sinks found on continuation lines."""
        if "_statements" not in self.__dict__:
            logical = list(self.logical)
            for k in range(len(self.lines)):
                end = _end_of_statement(self.lines, k)
                if end > logical[k][1]:
                    logical[k] = (_statement(self.lines, k), end)
            if self.index is not None:
                self.index.spend(len(self.lines) // 8 + 1)
            self._statements = _Context(self.language, self.lines, logical, self.text, self.lens, self.index,
                                         self.code, self.path)
        return self._statements

    @property
    def code(self) -> list[str]:
        """Lines with comments and multi-line string/comment bodies blanked (for guard and control scans)."""
        if self._code is None:
            self._code = _without_blocks(self.language, self.lines)
        return self._code

    def _key(self, name: str, i: int) -> tuple:
        if name in ("linha", "vizinhanca"):
            return (name, i)
        if name == "funcao":
            if self._functions is None:
                self._functions = (self.index.scopes(self.path) if self.index is not None
                                 and self.path in self.index.files and self.index.code(self.path) is self.code
                                 else _scopes(self.language, self.code))
            inside = [(end - start_index, start_index, end) for start_index, end in self._functions if start_index <= i <= end]
            if inside:
                return ("funcao",) + min(inside)[1:]
        return ("arquivo",)

    def _text(self, key: tuple) -> str:
        if key not in self._texts:
            if key[0] == "linha":
                text = self.logical[key[1]][0]
            elif key[0] == "vizinhanca":
                i = key[1]
                text = "\n".join(self.code[max(0, i - NEIGHBORHOOD):i] + [self.logical[i][0]])
            elif key[0] == "funcao":
                text = "\n".join(self.code[key[1]:key[2] + 1])
            else:
                text = "\n".join(self.code)
            self._texts[key] = text
        return self._texts[key]

    def aliases(self, value: str, i: int) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """One level of aliasing inside the sink's function: names assigned from `value`, and the names
        `value` was last assigned from before line `i`."""
        key = self._key("funcao", i)
        memo = ("apelidos", value, key, i)
        if memo not in self._searches:
            start = key[1] if key[0] == "funcao" else 0
            end = key[2] if key[0] == "funcao" else len(self.lines) - 1
            usage = re.compile(r"(?<![\w.$])" + re.escape(value) + r"\b")
            derived, origins = [], ()
            for k in range(start, end + 1):
                m = _ASSIGNMENT.match(self.lines[k])
                if not m:
                    continue
                rest = self.lines[k][m.end():]
                if m.group("t") != value and usage.search(rest):
                    derived.append(m.group("t"))
                elif m.group("t") == value and k < i:
                    origins = tuple(x for x in (_identifiers(rest, None) or _identifiers(rest, None, True))
                                    if x != value)
            self._searches[memo] = (tuple(dict.fromkeys(derived)), origins)
        return self._searches[memo]

    def search(self, model: str, value: str, name: str, i: int) -> bool:
        key = self._key(name, i)
        memo = (model, value, key)
        if memo not in self._searches:
            model = _fill(model, self.index, self.path)
            self._searches[memo] = _compile(model, value).search(self._text(key)) is not None
        return self._searches[memo]


@lru_cache(maxsize=4096)
def _compile(model: str, value: str) -> re.Pattern:
    return re.compile(model.replace(VARIABLE_MARKER, re.escape(value)))


def _first_argument(text: str) -> str:
    """Text of the first argument of the first call in `text` (up to a top-level comma or the closing paren)."""
    start = text.find("(")
    if start < 0:
        return ""
    level = 0
    for k in range(start + 1, len(text)):
        c = text[k]
        if c in "([{":
            level += 1
        elif c in ")]}":
            if level == 0:
                return text[start + 1:k]
            level -= 1
        elif c == "," and level == 0:
            return text[start + 1:k]
    return text[start + 1:]


def _identifiers(rest: str, clear: re.Pattern | None, receivers: bool = False) -> list[str]:
    if clear is not None:
        rest = clear.sub(" ", rest)
    rest = _TEXTS.sub(lambda m: " " + " ".join(_INTERPOLATION.findall(m.group("fc") or m.group("tc") or "")) + " ",
                        rest)
    rest = _BASE_JOIN.sub(r"\1(", _WITHOUT_VALUE.sub("", rest))
    rest = _OPTIONS.sub(" ", rest)
    data, receivers_ = _paths(rest)
    findings = data + (receivers_ if receivers else [])
    return list(dict.fromkeys(findings))


_WORDS_SQL = frozenset(
    "SELECT FROM WHERE AND OR NOT NULL IS IN LIKE ILIKE ORDER BY GROUP HAVING LIMIT OFFSET INSERT INTO VALUES UPDATE SET "
    "DELETE JOIN LEFT RIGHT INNER OUTER ON AS ASC DESC DISTINCT BETWEEN EXISTS UNION ALL CASE WHEN THEN ELSE END "
    "RETURNING TRUE FALSE COUNT".split())


def _paths(text: str) -> tuple[list[str], list[str]]:
    """Full access paths (`opts.repo`, `job.source`) used as data, and receivers of method calls (`cliente`)."""
    data, receivers = [], []
    for m in _PATH.finditer(text):
        if _NOT_DATA.match(text, m.end()):
            continue
        parts = re.sub(r"\s+", "", m.group(1)).split(".")
        if _OPENS.match(text, m.end()):
            parts = parts[:-1]
            if not parts:
                continue
            destination = receivers
        else:
            destination = data
        if parts[0] in ("self", "this") and len(parts) == 1:
            continue
        if len(parts) == 1 and parts[0] in _WORDS_SQL:  # C7-2: SQL text of a cut string fragment, not a name
            continue
        if parts[0] in _WORDS and parts[0] not in ("self", "this"):
            continue
        if parts[0] in _MODULES and destination is receivers:
            continue
        if parts[0] in _MODULES and len(parts) > 1:
            continue
        destination.append(".".join(parts))
    return data, receivers


def _candidates(logic: str, clear: re.Pattern | None) -> tuple[str | None, list[str]]:
    """Variables carrying the sink's data: the assigned name (if any) and the identifier arguments."""
    assignment = _ASSIGNMENT.match(logic)
    rest = logic[assignment.end():] if assignment else logic
    return (assignment.group("t") if assignment else None), (
        _identifiers(rest, clear) or _identifiers(rest, clear, True))


def _declaration(context: _Context, i: int) -> str:
    """The sink's logical line, prefixed by a declaration left open on the previous line (`T x =` / `x :=`)."""
    logic = context.logical[i][0]
    previous = context.lines[i - 1].rstrip() if i > 0 else ""
    if previous.endswith("=") and not previous.endswith(("==", "!=", "<=", ">=")) and _ASSIGNMENT.match(previous):
        return previous + " " + logic.lstrip()
    return logic


def _mutable_field(context: _Context, value: str) -> bool:
    """`this.x`/`self.x`: a field not declared `final` in the file (any call may rebind it)."""
    m = re.fullmatch(r"(?:this|self)\.(?P<n>\w+)", value)
    if not m:
        return False
    return not any(re.search(r"\bfinal\b[^=;(\n]*\b" + re.escape(m.group("n")) + r"\s*[;=]", l) for l in context.code)


def _calls_method(line: str) -> bool:
    """The line calls something other than an exception constructor or a control keyword."""
    stripped = re.sub(r"\bnew\s+[\w.]+\s*\(|\b(?:if|for|while|switch|catch|return|throw|synchronized)\s*\(", " ", _without_texts(line))
    return re.search(r"[\w$]\s*\(", stripped) is not None


def _mutated_url(context: _Context, name: str, i: int) -> bool:
    """A URL object's host/origin parts are written (`u.host = ..`, `Object.assign(u, ..)`) in the function before
    line i: a host check made on it no longer holds."""
    start_index, _, _ = _scope(context, i)
    n = re.escape(name)
    mutation = re.compile(r"(?<![\w$.])" + n + r"\.(?:host|hostname|href|port|protocol|origin|username|password|pathname)\s*"
                         r"(?:\+)?=(?!=)|\bObject\.assign\(\s*" + n + r"\b")
    return any(mutation.search(_without_texts(context.code[j])) for j in range(start_index, i))


def _stable_derivative(context: _Context, derived: str, value: str, i: int) -> bool:
    """`derived` was last assigned from `value` before line i, and neither name is rebound from there to the sink
    (a check on `u = new URL(base)` says nothing about `base` once `base = base + path`)."""
    usage = re.compile(r"(?<![\w.$])" + re.escape(value) + r"\b")
    lines = context.lines
    for d in range(i - 1, -1, -1):
        m = _ASSIGNMENT.match(lines[d])
        if m and m.group("t") == derived:
            if not usage.search(lines[d][m.end():]):
                return False
            if any(_reassigns(lines[k], value) or _reassigns(lines[k], derived) for k in range(d + 1, i)):
                return False
            return not _mutable_field(context, value) or not any(
                _calls_method(lines[k]) for k in range(d + 1, i) if not re.search(r"(?<![\w$.])" + re.escape(derived)
                                                                                      + r"\b", lines[k]))
    return False


def _linked(n: Neutralizer, context: _Context, i: int, start: int) -> bool:
    logic = context.logical[i][0]
    if n.link == "nenhum":
        argument = _first_argument(logic[start:])
        # C7-2: a name left in the argument counts only when proven a literal constant (any case)
        return (n.clear is not None and n.clear.search(argument) is not None and argument.strip() != ""
                and all(context.lens is not None and context.lens.id != "segredos"
                        and (_constant_literal(context, x) or (context.lens.id in _LENSES_P4
                                                                 and _definition_literal(context, x, _EXPR_CONFIG) is not None))
                        and not _shadowed_until(context, x, i)  # P4: or bound only from env/config reads
                        for x in _identifiers(argument, n.clear, True)))
    text = _reduce_roles(context, _declaration(context, i))
    target, args = _candidates(text, n.clear)
    args = _with_receivers(context, text, n.clear, args)

    def direct(value: str) -> bool:
        return (all(_control_ok(context, c, value, n.scope, i) for c in n.controls)
                and not (n.vetoes is not None and context.search(n.vetoes, value, n.scope, i)))

    def passes(value: str) -> bool:
        if direct(value) and not _mutated_url(context, value, i):
            return True
        derived, origins = context.aliases(value, i)
        if any(direct(y) for y in derived if _stable_derivative(context, y, value, i)
               and _c8_derived_ok(context, n, y, i)) \
                or bool(origins and all(direct(o) for o in origins) and _c8_origins_ok(context, value, i)):
            return True
        # each argument may carry its own proof: a JSON control above, or a code-level guard/allowlist of its own
        return n.link == "todos" and context.lens is not None and context.index is not None \
            and _protected(context, value, i)

    return bool(target and passes(target)) or bool(args and all(passes(v) for v in args))


def _with_receivers(context: _Context, text: str, clear: re.Pattern | None, args: list[str]) -> list[str]:
    """C7-2 (injection): when the statement has data names, the receivers of its calls feed the sink too
    (`base + request.getParameter("id")`); only a plain identifier bound solely to a database driver/handle is
    left out (a call chain never is)."""
    if context.lens is None or context.lens.id != "injecao":
        return args
    assignment = _ASSIGNMENT.match(text)
    rest = text[assignment.end():] if assignment else text
    if not _identifiers(rest, clear):
        return args
    return list(dict.fromkeys(args + [r for r in _identifiers(rest, clear, True)
                                      if r not in args and not _receiver_handle(context, r)
                                      and not _qualifier(context, r)]))


_JAVA_LANG = frozenset("String Math Integer Long Short Byte Double Float Boolean Character Arrays Objects Collections "
                       "List Map Set Optional Stream Collectors System StringBuilder".split())
_GLOBALS_TS = frozenset("JSON Math Object Number String Array Date Promise Buffer Reflect Symbol BigInt Boolean".split())


def _qualifier(context: _Context, name: str) -> bool:
    """Item 2: `name` is a package/module/class qualifier, not a value: a Go import name or alias, a Python
    `import x` / `from m import x` name, a TS default / namespace / named import, a Java imported or java.lang type,
    or a TS built-in namespace object (`JSON`, `Math`, ...)."""
    if "." in name:
        return False
    file = _file_context(context)
    key = ("qualificadores",)
    if key not in file._texts:
        names: set[str] = set()
        text = "\n".join(file.lines)
        lang = context.language
        if lang == "go":
            for m in re.finditer(r"^\s*(?:import\s+)?(?:(?P<a>[A-Za-z_]\w*)\s+)?\"(?P<p>[\w./-]+)\"\s*$", text, re.M):
                names.add(m.group("a") or m.group("p").rsplit("/", 1)[-1])
        elif lang == "python":
            for m in re.finditer(r"^\s*import\s+([\w., ]+?)(?:\s+as\s+(\w+))?\s*$", text, re.M):
                names.update([m.group(2)] if m.group(2) else [x.strip().split(".")[0] for x in m.group(1).split(",")])
            for m in re.finditer(r"^\s*from\s+[\w.]+\s+import\s+\(?([\w, \n]+?)\)?\s*$", text, re.M):
                for part in m.group(1).split(","):
                    parts = part.split()
                    if parts:
                        names.add(parts[-1])
        elif lang == "typescript":
            names |= _GLOBALS_TS
            for m in re.finditer(r"\bimport\s+(?:type\s+)?([^;\n]*?)\s+from\s+[\"']", text):
                names.update(re.findall(r"(?:\*\s*as\s+|\bas\s+)?([A-Za-z_$][\w$]*)", re.sub(r"\b(?:\w+\s+as)\b", " ", m.group(1))))
        elif lang == "java":
            names |= _JAVA_LANG
            names.update(re.findall(r"^\s*import\s+(?:static\s+)?[\w.]*\.([A-Z]\w*)\s*;", text, re.M))
        file._texts[key] = " ".join(sorted(names))
    return name in file._texts[key].split()


_HANDLE_JAVA = frozenset({"Statement", "Connection", "JdbcTemplate", "EntityManager", "DataSource"})
_HANDLE_TS = frozenset({"Pool", "PoolClient", "Client", "Connection", "Database", "Knex", "Sequelize", "DataSource",
                        "EntityManager"})


def _receiver_handle(context: _Context, name: str) -> bool:
    """C7-2: `name` (optionally `this.`/`self.`) is bound, everywhere in its file, only to a database handle:
    Java a field/param/local typed Statement/Connection/JdbcTemplate/EntityManager/DataSource or assigned from
    `.createStatement()`/`.getConnection(..)`; Python the result of `x.cursor()` or `sqlite3.connect(..)` (never a
    parameter); Go a `*sql.DB`/`*sql.Tx`/`*sql.Conn`; TypeScript (extension) a param/field annotated with a driver
    type (`pool: Pool`). Anything else (call chains included) is not a handle."""
    if context.language == "go":
        field = re.fullmatch(r"[A-Za-z_]\w*\.([A-Za-z_]\w*)", name)
        if field:  # Item 2: a struct field statically typed *sql.DB/Tx/Conn (the compiler keeps every binding so)
            types = {t for l in _file_context(context).code
                     for t in re.findall(r"^\s*" + re.escape(field.group(1)) + r"\s+(\*?[\w.]+)\s*(?:`[^`\n]*`)?\s*(?://.*)?$|"
                                         r"\{\s*" + re.escape(field.group(1)) + r"\s+(\*?[\w.]+)\s*\}", l) for t in t if t}
            return bool(types) and types <= {"*sql.DB", "*sql.Tx", "*sql.Conn"}
    m = re.fullmatch(r"(?:(?:this|self)\.)?([A-Za-z_]\w*)", name)
    if m is None or context.language not in ("java", "python", "go", "typescript"):
        return False
    h = m.group(1)
    file = _file_context(context)
    key = ("receptor_handle", h)
    if key in file._searches:
        return file._searches[key]
    if file.index is not None:
        file.index.spend(len(file.code) // 8 + 1)
    file._searches[key] = _only_handle(context.language, file.code, h)
    return file._searches[key]


def _only_handle(language: str, code: list[str], h: str) -> bool:
    n = re.escape(h)
    word = re.compile(r"(?<![\w$])" + n + r"(?![\w$])")
    bindings = 0
    for line in code:
        if not word.search(line):
            continue
        if language == "java":
            types = [t.rsplit(".", 1)[-1] for t in re.findall(
                r"(?<![\w.$])([A-Za-z_][\w.]*)(?:<[^<>\n]{0,80}>)?(?:\[\])*\s+" + n + r"\s*(?=[,);=:])", line)]
            if any(t not in _HANDLE_JAVA for t in types):
                return False
            bindings += len(types)
            if not types:
                assign = re.search(r"(?<![\w$.])(?:this\.)?" + n + r"\s*=(?!=)\s*([^;\n]*)", line)
                if assign:
                    if not re.match(r"[\w.]+\.(?:createStatement|getConnection)\(", assign.group(1).strip()):
                        return False
                    bindings += 1
                elif _reassigns(line, h):
                    return False
        elif language == "python":
            if re.search(r"\bdef\s+\w+\s*\(|\blambda\b|\bglobal\b|\bnonlocal\b", line):
                return False
            if re.search(r"(?:\.cursor\(\s*\)|\bsqlite3\.connect\([^()\n]{0,200}\))\s+as\s+" + n + r"\b", line) or re.match(
                    r"\s*(?:self\.)?" + n + r"\s*=\s*(?:[\w.]+\.cursor\(\s*\)|sqlite3\.connect\([^()\n]{0,200}\))\s*$", line):
                bindings += 1
            elif _reassigns(line, h):
                return False
        elif language == "typescript":  # extension: annotated like the Java typed handles, never otherwise bound
            types = re.findall(r"(?<![\w.$])" + n + r"\s*\??\s*:\s*([\w.]+)", line)
            if any(t.rsplit(".", 1)[-1] not in _HANDLE_TS for t in types):
                return False
            new = re.match(r"\s*(?:export\s+)?const\s+" + n + r"\s*=\s*new\s+(?:[\w$]+\.)?(\w+)\(", line)
            if not types and new and new.group(1) in _HANDLE_TS:
                bindings += 1  # C3 (extension): a const bound once to `new Pool(..)` of a driver type
                continue
            if not types and _reassigns(line, h):
                return False
            bindings += len(types)
        else:  # go: only typed declarations; any other binding (`:=`, `=`, tuple) is not a handle
            types = re.findall(r"(?<![\w.$])" + n + r"\s+(\*?[\w.\[\]]+)", line)
            if any(t not in ("*sql.DB", "*sql.Tx", "*sql.Conn") for t in types):
                return False
            if not types and _reassigns(line, h):
                return False
            bindings += len(types)
    return bindings > 0


# Cycle 9 (x2): a basename value may still be ".." (the parent directory). On a delete / write / move sink, the
# lenses.json controls crediting an unchecked basename binding (TS `path.basename`, Java `FilenameUtils.getName` /
# `getFileName().toString()`, Go `filepath.Base`) are dropped; a basename behind a ".." exclusion is still credited
# by the cycle-8 kinds (`_gb_variable`, `_c8_name`). Read sinks keep the old credit (kept control probes).
_SINK_DESTRUCTIVE = re.compile(
    r"(?:\b(?:rmSync|rm|unlink|unlinkSync|rmdir|rmdirSync|writeFile|writeFileSync|appendFile|appendFileSync|"
    r"createWriteStream|rename|renameSync|copyFile|copyFileSync|rmtree|remove|removedirs|write_text|write_bytes|"
    r"RemoveAll|Remove|WriteFile|OpenFile|Rename|deleteRecursively|deleteIfExists|delete|forceDelete|"
    r"deleteDirectory|writeString|newOutputStream|remove_dir_all|remove_file)\s*\(|\bos\.(?:replace|Create)\s*\("
    r"|\bFiles\.(?:write|move|copy)\s*\(|\bnew\s+(?:FileOutputStream|FileWriter|PrintWriter)\s*\("
    r"|\b(?:fs::write|File::create)\s*\()")
_BASENAME_IN_CONTROL = (
    "path\\.basename\\(|", "|(?:\\b@v@\\s*=\\s*path\\.basename\\()",
    "\\b@v@\\s*=\\s*(?:FilenameUtils\\.getName\\(|[^;\\n]{0,120}\\.getFileName\\(\\)\\.toString\\(\\))|",
    "FilenameUtils\\.getName\\(|", "|[^;\\n]{0,120}\\.getFileName\\(\\)\\.toString\\(\\)",
    "|\\b@v@\\s*:?=\\s*filepath\\.Base\\(")


@lru_cache(maxsize=256)
def _without_basename(n: Neutralizer) -> Neutralizer:
    controls = []
    for c in n.controls:
        for snippet in _BASENAME_IN_CONTROL:
            c = c.replace(snippet, "")
        controls.append(c)
    return n if tuple(controls) == n.controls else replace(n, controls=tuple(controls))


def _neutralized(neutral, sinks, context: _Context, i: int) -> bool:
    line, logic = context.lines[i], context.logical[i][0]
    if context.lens is not None and context.lens.id == "injecao" and _validated_shell(context, i):
        return True  # C4/C5: every value spliced into the shell text is constant, unsigned or format-checked
    if context.lens is not None and context.lens.id in _LENSES_SPAN and _trusted_arguments(sinks, context, i):
        return True  # whole-argument: every argument of every sink call is built only from trusted parts
    if context.lens is not None and context.lens.id == "injecao" and _constant_query(sinks, context, i):
        return True  # C6/X1: the query text is a class/module-level literal constant
    if _SHELL_DYNAMIC.search(logic):
        return False
    shell = context.lens is not None and context.lens.id == "injecao" and _shell_text(context.language, logic)
    if context.lens is not None and context.lens.id == "caminho" and _SINK_DESTRUCTIVE.search(logic):
        neutral = tuple(_without_basename(n) for n in neutral)  # cycle 9 (x2)
    for n in neutral:
        if shell and n.link != "nenhum":
            continue
        m = n.sink.search(line) or n.sink.search(logic)
        if not m:
            continue
        if m.group(0).endswith("\x60") and context.lens is not None and context.lens.id == "injecao" and \
                _raw_interpolation(line[m.start():]):
            continue  # Prisma line scope: a raw fragment spliced into the tagged template is not parametrized
        if n.link is not None:
            start = m.start() if m.string is logic else max(0, logic.find(m.group(0)))
            if _linked(n, context, i, start):
                return True
            continue
        value = (m.groupdict().get("v") or "") if "v" in n.sink.groupindex else ""
        if "v" in n.sink.groupindex and not value:
            continue
        if not all(_control_ok(context, c, value, n.scope, i) for c in n.controls):
            continue
        if n.vetoes is not None and context.search(n.vetoes, value, n.scope, i):
            continue
        if n.deletes is not None and any(p.search(n.deletes.sub(" ", logic)) for p in sinks):
            continue
        return True
    return not shell and _via_helper(sinks, context, i)


@lru_cache(maxsize=1024)
def _alternatives(model: str) -> tuple[str, ...]:
    """Top-level `|` alternatives of a control template."""
    parts, level, class_name, k, start = [], 0, False, 0, 0
    while k < len(model):
        c = model[k]
        if c == "\\":
            k += 2
            continue
        if class_name:
            class_name = c != "]"
        elif c == "[":
            class_name = True
        elif c == "(":
            level += 1
        elif c == ")":
            level -= 1
        elif c == "|" and level == 0:
            parts.append(model[start:k])
            start = k + 1
        k += 1
    return tuple(parts + [model[start:]])


# A control alternative that checks the value (membership, comparison, prefix, host, ok-flag) is a GUARD: it only
# counts as the condition of a top-level `if` of the sink's function that negates it and always exits. Anything
# else that names the value is a TRANSFORM/binding: the nearest matching statement must be a top-level statement
# before the sink with no later rebinding of the value. `assert` checks never count.
_WORDS_GUARD = ("contains", "includes", "==", "!=", "startsWith", "starts_with", "startswith", "HasPrefix",
                    "IsLocal", "IsAbs", "isAbsolute", "is_safe_url", "url_has_allowed", "matches!", "!ok", "Contains",
                    "is_relative_to", "in\\b", "in\\s", "\\[\\s*@v@", "if\\s", "if\\b")


def _is_guard(model: str) -> bool:
    return any(w in model for w in _WORDS_GUARD)


_RECEIVER_LIST = re.compile(r"(?P<r>[\w$.]+?)\s*(?:\.\s*(?:includes|has|contains|containsKey|Contains)\(|\[)"
                             r"|slices\.Contains\(\s*(?P<s>[\w.]+)|\bin\s+(?P<p>[\w.]+)")


def _control_ok(context: _Context, model: str, value: str, scope: str, i: int) -> bool:
    # segredos controls describe the secret's name (read from env / secret store), not a data-flow check
    if VARIABLE_MARKER not in model or (context.lens is not None and context.lens.id == "segredos"):
        return context.search(model, value, scope, i)
    return any(_alternative_ok(context, a, value, scope, i) for a in _alternatives(model))


def _alternative_ok(context: _Context, model: str, value: str, scope: str, i: int) -> bool:
    if VARIABLE_MARKER not in model:
        return context.search(model, value, scope, i)
    if "assert" in model:
        return False
    pattern = _compile(_fill(model, context.index, context.path), value)
    if _is_guard(model):
        return _json_guard(context, pattern, value, i)
    if scope == "linha":
        return pattern.search(context.logical[i][0]) is not None
    return _bound(context, pattern, value, scope, i)


def _json_guard(context: _Context, pattern: re.Pattern, value: str, i: int) -> bool:
    start_index, _, own = _scope(context, i)
    if not own:
        return False
    code = context.code
    if _reassigns(code[i], value):  # the sink statement creates the value: the very next statement guards it
        j = next((x for x in range(context.logical[i][1] + 1, len(code)) if code[x].strip()), None)
        return j is not None and _indent(code[j]) == _indent(code[i]) and _at_top(context, i, j) \
            and _scope(context, j)[:2] == _scope(context, i)[:2] and _guard_line(context, pattern, value, j)
    last_assignment = _last_assignment(context, value, start_index, i)
    for k in range(i - 1, start_index, -1):
        if last_assignment is not None and k <= last_assignment:
            return False
        if _IF_SIMPLE.match(code[k]) and (_at_top(context, k, i) or _at_loop_top(context, k, i)) \
                and _guard_line(context, pattern, value, k):
            return True
    return False


def _guard_line(context: _Context, pattern: re.Pattern, value: str, k: int) -> bool:
    """Line k is `if <negated check matching padrao>` (no conjunction) whose block always exits, and every
    collection it looks values up in is an immutable literal allowlist."""
    line = context.code[k]
    if not _IF_SIMPLE.match(line):
        return False
    stripped = _without_texts(line)
    body = _body_in_line(stripped, context.language == "python")
    if body is None:
        return False
    condition, condition_without = context.lines[k][:len(stripped) - len(body)], stripped[:len(stripped) - len(body)]
    if not _output(context, k):
        return False
    if not _CONJUNCTION.search(condition_without) and re.search(r"\bnot\b|!", condition_without):
        return bool(pattern.search(condition)) and _constant_receivers(context, condition, value)
    # M1d: extra top-level disjuncts never weaken an exit guard (none of them may assign anything)
    parts = _disjoint_parts(context, k)
    return any(not _CONJUNCTION.search(_without_texts(x)) and re.search(r"\bnot\b|!", _without_texts(x))
               and pattern.search(x) and _constant_receivers(context, x, value) for x in parts)


def _disjoint_parts(context: _Context, k: int) -> list[str]:
    """Top-level disjuncts of the condition of the `if` at line k when there are at least two and none assigns
    anything; else []."""
    integer = _condition(context, k)
    if integer is None:
        return []
    integer = integer.strip()
    if integer.startswith("(") and integer.endswith(")") and len(_disjoint(integer, context.language)) == 1:
        integer = integer[1:-1].strip()
    parts = _disjoint(integer, context.language)
    if len(parts) < 2 or any(_ASSIGNS_IN.search(_without_texts(x)) for x in parts):
        return []
    return parts


def _constant_receivers(context: _Context, text: str, value: str) -> bool:
    """Every collection the check looks the value up in is an immutable literal allowlist of the file."""
    lists = re.compile(_fill(_LIST, context.index, context.path))
    for m in _RECEIVER_LIST.finditer(text):
        name = m.group("r") or m.group("s") or m.group("p")
        if name and not name.startswith(value) and not lists.fullmatch(name):
            return False
    return True


def _bound(context: _Context, pattern: re.Pattern, value: str, scope: str, i: int) -> bool:
    start_index, end, own = _scope(context, i)
    code = context.code
    if own and _reassigns(code[i], value):
        # the sink statement creates the value (e.g. a parser factory): its configuration must follow at once, at the
        # same level, before any other use of the value
        usage = re.compile(r"(?<![\w$.])" + re.escape(value) + r"\b")
        for k in range(context.logical[i][1] + 1, end + 1):
            if not usage.search(code[k]):
                continue
            if not re.match(r"\s*" + re.escape(value) + r"\s*\.\s*set\w*\(", code[k]) \
                    or _indent(code[k]) != _indent(code[i]) or not _at_top(context, i, k):
                return False
            if pattern.search(context.logical[k][0]):
                return True
        return False
    if own:
        for k in range(i - 1, start_index - 1, -1):
            if pattern.search(context.logical[k][0]) and _without_comments_ok(code, k):
                return (k == start_index or _at_top(context, k, i)) and not any(
                    _reassigns(code[j], value) for j in range(k + 1, i))
        # a name derived after the sink (not used by the sink itself): its only binding in the function must match
        usage = re.compile(r"(?<![\w$.])" + re.escape(value) + r"\b")
        bindings = [k for k in range(start_index, end + 1) if _reassigns(code[k], value)]
        if not usage.search(context.logical[i][0]) and len(bindings) == 1 and bindings[0] > i \
                and pattern.search(context.logical[bindings[0]][0]):
            return True
    if scope != "arquivo":
        return False
    outside = [k for k in range(len(code)) if context._key("funcao", k)[0] != "funcao"
            and pattern.search(context.logical[k][0]) and _without_comments_ok(code, k)]
    return len(outside) == 1 and not any(_reassigns(code[j], value) for j in range(len(code)) if j != outside[0])


def _without_comments_ok(code: list[str], k: int) -> bool:
    """The statement is code (not blanked away as comment or multi-line literal)."""
    return bool(code[k].strip())


def _shell_text(language: str, logic: str) -> bool:
    """Shell execution whose command string is not a plain literal: only a recognized escape of every value
    (a `nenhum` neutralizer) can clear it."""
    pattern = _SHELL_TEXT.get(language)
    if pattern is None:
        return False
    for m in pattern.finditer(logic):
        if not _LITERAL_PURE.match(_first_argument(logic[m.start():])):
            return True
    return False


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())


def _arguments(text: str) -> list[str]:
    """Top-level arguments of the call whose '(' is the first one in `text`."""
    start = text.find("(")
    if start < 0:
        return []
    args, level, marker = [], 0, start + 1
    for k in range(start + 1, len(text)):
        c = text[k]
        if c in "([{":
            level += 1
        elif c in ")]}":
            if level == 0:
                return args + [text[marker:k]]
            level -= 1
        elif c == "," and level == 0:
            args.append(text[marker:k])
            marker = k + 1
    return args + [text[marker:]]


def _call_end(text: str) -> int:
    """Index just after the call whose '(' is the first one in `text` (len(texto) if unbalanced)."""
    level = 0
    for k in range(text.find("("), len(text)):
        if text[k] == "(":
            level += 1
        elif text[k] == ")":
            level -= 1
            if level == 0:
                return k + 1
    return len(text)


def _imported_names(language: str, m: re.Match) -> list[str]:
    groups = m.groupdict()
    if language in ("go", "java") or (language == "python" and groups.get("m")):
        name = groups.get("a") or (groups.get("m") or "").replace("/", ".").split(".")[-1]
        if language == "go" and re.fullmatch(r"v\d+", name or ""):
            name = (groups.get("m") or "").split("/")[-2]
        return [name] if name else []
    if language == "rust":
        return re.findall(r"\w+", groups.get("n") or "") if groups.get("n") else [(groups.get("m") or "").split("::")[-1]]
    text = groups.get("n") or groups.get("r") or ""
    return [x for x in re.findall(r"(?:\bas\s+)?(\w+)", re.sub(r"\b\w+\s+as\s+", "", text)) if x not in ("type", "as")]


def _unused_import(language: str, lines: list[str], i: int, text: str) -> bool:
    """An import line is not a sink by itself: only when none of the imported names is used in the file."""
    pattern = _IMPORTS.get(language)
    m = pattern.match(lines[i]) if pattern else None
    if not m:
        return False
    names = [n for n in _imported_names(language, m) if n and n != "_"]
    alias = _ALIASES.get(language)
    rest = "\n".join(l for k, l in enumerate(lines)
                      if k != i and not (alias and alias.search(l)) and not (pattern.match(l)))
    return not any(re.search(r"(?<![\w$.])" + re.escape(n) + r"\b", rest) for n in names)


def _covered_import(language: str, lines: list[str], i: int, lines_sink: set[int]) -> bool:
    """The import at line i is used, and only on lines that are sinks themselves (the call sites decide)."""
    pattern = _IMPORTS.get(language)
    m = pattern.match(lines[i]) if pattern else None
    if not m:
        return False
    names = [n for n in _imported_names(language, m) if n and n != "_"]
    usage = re.compile(r"(?<![\w$.])(?:" + "|".join(map(re.escape, names)) + r")\b") if names else None
    uses = [k for k, l in enumerate(lines) if k != i and usage is not None and not pattern.match(l) and usage.search(l)]
    if language == "go":  # M7c: calls of encode-only members are not decoder uses
        return bool(uses) and all(k in lines_sink or all(
            re.match(r"\s*\.\s*(?:NewEncoder|Marshal|MarshalIndent)\(", lines[k][u.end():]) for u in usage.finditer(lines[k]))
            for k in uses)
    return bool(uses) and all(k in lines_sink for k in uses)


def _parameters(language: str, lines: list[str], start_index: int, name: str) -> list[str]:
    head = " ".join(lines[start_index:start_index + 6])
    pos = re.search(r"\b" + re.escape(name) + r"\s*(?:<[^()\n]{0,80}>)?\s*\(", head)
    if not pos:
        return []
    output = []
    for arg in _arguments(head[pos.end() - 1:]):
        arg = re.sub(r"@\w+(?:\([^()]*\))?|\bmut\b|\bfinal\b|&", " ", arg.split("=")[0]).strip()
        words = re.findall(r"[A-Za-z_]\w*", arg.split(":")[0] if ":" in arg else arg)
        if not words:
            continue
        output.append(words[-1] if language == "java" else words[0])
    if output and output[0] in ("self", "cls"):
        output = output[1:]
    return output


class _Summary(NamedTuple):
    """Helper summary: parameter positions checked by a guard that raises/panics (`exc`), that makes the helper
    return an error (`err`), positions for which every return is the positive check (`pred`), and whether every
    returned value is a literal or a checked value (`returns_value`)."""
    exc: frozenset
    err: frozenset
    pred: frozenset
    returns_value: bool
    sentinel: bool = False  # some return is only a null/false sentinel: callers must exclude it before the sink
    first: bool = False  # M4a: every return is a same-length tuple whose first element is checked (no sentinel)


_SUMMARY_EMPTY = _Summary(frozenset(), frozenset(), frozenset(), False)
_ASSIGNMENT_NAME = re.compile(
    r"(?<![\w$.])(?:(?:self|this|cls)\.)?(?P<n>[A-Za-z_]\w*)\s*(?::\s*[\w\[\]<>&;., ]{1,60})?\s*(?::=|(?<![=!<>])=)(?![=>])")
_MUTATION = re.compile(
    r"(?<![\w$])(?:(?:self|this|cls)\.)?(?P<n>[A-Za-z_]\w*)\s*(?:\.\s*(?:add|append|push|update|extend|insert|set|put|"
    r"setdefault|splice|unshift|putAll|addAll|putIfAbsent|merge|compute|computeIfAbsent|entry|insert_str|push_back|"
    r"push_front|appendleft|__setitem__|__ior__)\s*\(|\[[^\]\n]{0,200}\]\s*(?:<<|>>|[-+*/%|&^])?=(?![=>])"
    r"|(?:<<|>>|[-+*/%|&^])=(?![=>]))|\bglobal\s+(?P<g>\w+(?:\s*,\s*\w+){0,20})")
_CAST_OR_ATTRIBUTE = re.compile(  # `NAME as T` casts, and `module.NAME = ...` rebinds from any file
    r"(?<![\w$.])(?P<n>[A-Za-z_]\w*)\s+as\b(?!\s+const\b)|(?<=[\w$\])])(?<!self)(?<!this)(?<!cls)\.\s*(?P<n2>[A-Za-z_]\w*)\s*"
    r"(?:(?:<<|>>|\*\*|//|[-+*/%&|^:])?=)(?![=>])")
_USAGE_LOOSE = re.compile(
    r"(?:(?P<f>\b(?:sorted|join|Join|len|list|tuple|frozenset|set|iter|enumerate|Contains|repr|str|keys|values|freeze|"
    r"unmodifiable\w*)\s*)?\(|[,=]|\breturn)\s*(?:(?:self|this|cls)\.)?(?P<n>[A-Za-z_]\w*)\s*(?=[,);\]}]|$)")
_VALUE_WRAPPERS = re.compile(
    r"\bnew\s+\w+(?:<[^>\n]{0,80}>)?|\b(?:frozenset|set|tuple|dict|Set\.of|List\.of|Map\.of|Map\.entry|Arrays\.asList|"
    r"\w+::from|vec!|phf_set!|phf_map!)|map\[[^\]\n]{0,60}\][\w.*\[\]]{0,60}|\[\][\w.*]{1,60}|<[\w\s,<>?]{1,80}>"
    r"|\bas\s+const\b|\b(?:true|false|True|False|None|null|nil)\b|-?\b\d[\w.]*")
_DEF_REGEX = re.compile(
    r"^\s*(?:(?:pub(?:\([^)\n]*\))?|static|const|let|var|final|private|public|protected|readonly|export)\s+)*"
    r"(?:[\w<>\[\]]+\s+)?(?P<n>[A-Za-z_]\w*)\s*(?::\s*[^=\n]{1,80}?)?\s*:?=\s*(?:Lazy::new\(\s*(?:move\s*)?\|\|\s*)?"
    r"(?:(?:re\.compile|regexp\.MustCompile|regexp\.Compile|Regex::new|Pattern\.compile|new\s+RegExp)\(\s*(?P<raw>r?)"
    r"(?P<h>#{0,3})(?P<q>[\"'\x60])(?P<p>[^\"'\x60\n]{1,300})(?P=q)(?P=h)\s*\)|/(?P<l>[^/\n]{1,300})/(?P<fl>[a-z]{0,4})\s*;?\s*$)")


def _balance_keys(text: str) -> int:
    stripped = _TEXTS.sub(" ", text)
    return sum(stripped.count(c) for c in "([{") - sum(stripped.count(c) for c in ")]}")


def _declaration_text(lines: list[str], k: int, start: int) -> str | None:
    text, j = lines[k][start:], k
    while _balance_keys(text) > 0 and j + 1 < len(lines) and j - k < 200:
        j += 1
        text += "\n" + lines[j]
    return None if _balance_keys(text) > 0 else text


def _only_literals(lines: list[str], k: int, start: int) -> bool:
    """The collection whose value starts at column `start` of line k is built only from literals."""
    text = _declaration_text(lines, k, start)
    if text is None:
        return False
    text = re.sub(r"^\s*Object\.freeze\s*\(", "", text)
    if not _WRAPPER_LIST.match(text):
        return False
    for m in _TEXTS.finditer(text):
        if (m.group("f") and "{" in (m.group("fc") or "")) or "${" in (m.group("tc") or ""):
            return False
    rest = _VALUE_WRAPPERS.sub(" ", _TEXTS.sub(" ", text))
    return re.fullmatch(r"[\s\[\](){},:;&]*", rest) is not None


class _Index:
    """Function summaries over every analyzed file (lazy): which parameters a function checks for a lens, whether
    every value it returns is checked; constant literal allowlists and safe compiled regexes."""

    def __init__(self, files, limit: float = float("inf"), work: float = float("inf")):
        self.files, self.limit, self.work, self.spent, self.timed_out = files, limit, work, 0, False
        self._code = {}
        self._defs, self._summaries, self._lists, self._aliases = None, {}, None, None
        self._regexes, self._count, self._functions, self._scopes = None, None, {}, {}
        self._words: dict[str, frozenset[str]] | None = None

    def with_word(self, name: str) -> frozenset[str]:
        """C7-1: files whose raw text contains `name` as a whole `[\\w$]` token. Blanking only turns characters
        into spaces, so a file where `name` is not a token cannot define, mention or rebind it. Built once."""
        if self._words is None:
            words: dict[str, set[str]] = {}
            for c, (_, lines) in self.files.items():
                self.spend(len(lines) // 8 + 1)
                for w in set(re.findall(r"[\w$]+", "\n".join(lines))):
                    words.setdefault(w, set()).add(c)
            self._words = {w: frozenset(cs) for w, cs in words.items()}
        return self._words.get(name, frozenset())

    def exhausted(self) -> bool:
        """Budget exhausted: deterministic work units first; the wall-clock cap is only a safety net (its trigger
        is logged as non-reproducible). Whole-project facts are then reported as unknown (no suppression)."""
        if self.spent > self.work:
            return True
        if time.monotonic() > self.limit:
            if not self.timed_out:
                _LOG_LENSES.warning("lens selection hit the %.0f s wall-clock cap: result is not reproducible",
                                    TIME_BUDGET_SECONDS)
            self.timed_out = True
            return True
        return False

    def spend(self, units: int) -> None:
        self.spent += units
        if self.exhausted():
            raise _Exhausted

    def functions(self, path: str) -> list[tuple[str, int, int]]:
        if path not in self._functions:
            self._functions[path] = _functions(self.files[path][0], self.code(path), minimum=1)
        return self._functions[path]

    def scopes(self, path: str) -> list[tuple[int, int]]:
        if path not in self._scopes:
            self._scopes[path] = _scopes(self.files[path][0], self.code(path), self.functions(path))
        return self._scopes[path]

    def normal(self, path: str, logical) -> dict[int, str]:
        key = ("normais", path)
        if key not in self._summaries:
            self._summaries[key] = _normal(logical)
        return self._summaries[key]

    def code(self, path: str) -> list[str]:
        """Blanked code of the file, computed on first use; past the budget a new file is never prepared."""
        if path not in self._code:
            if self.exhausted():
                raise _Exhausted
            self.spend(len(self.files[path][1]))
            self._code[path] = _without_blocks(*self.files[path])
        return self._code[path]

    def aliases(self, language: str) -> frozenset:
        if self._aliases is None:
            self._aliases = {}
            for c, (lang, lines) in self.files.items():
                pattern = _ALIASES.get(lang)
                if pattern:
                    # C7-1: a file without the definition's required literals defines no alias (blanking only
                    # turns characters into spaces), so it is not blanked for this
                    if not _can_match((pattern,), "\n".join(lines)):
                        self.spend(len(lines) // 8 + 1)
                        continue
                    self._aliases.setdefault(lang, set()).update(
                        m.group("a") for m in map(pattern.search, self.code(c)) if m)
        return frozenset(self._aliases.get(language, ()))

    def _constants(self, path: str | None) -> set[str]:
        """Names defined in file `path` that could be an allowlist or a regex constant and are bound exactly
        once in all files, never mutated, never passed or aliased as a bare value. C7-1: per-name results are
        cached; only files whose text contains one of the names are blanked and scanned (a line can only change a
        name's count when it mentions it)."""
        if self._count is None:
            self._count, self._candidates = {}, {}
        if path not in self._candidates:
            candidates = set()
            if path in self.files:
                code = self.code(path)
                self.spend(len(code))
                candidates.update(m.group("n") for m in map(_DEFINITION_LIST.match, code)
                                  if m and _NAME_LIST.fullmatch(m.group("n")))
                candidates.update(m.group("n") for m in map(_DEF_REGEX.match, code) if m)
            self._candidates[path] = frozenset(candidates)
        candidates = self._candidates[path]
        new = sorted(candidates - self._count.keys())
        if new:
            count, excluded = {}, set()
            mention = re.compile(r"(?<![\w$])(?:" + "|".join(map(re.escape, new)) + r")(?![\w$])")
            files = frozenset().union(*map(self.with_word, new))
            for c in (c for c in self.files if c in files):
                if self.exhausted():
                    count, excluded = {}, set()
                    break
                code = self.code(c)
                self.spend(len(code))
                starts, total = [], 0
                for line in code:
                    starts.append(total)
                    total += len(line) + 1
                for k in sorted({bisect_right(starts, m.start()) - 1 for m in mention.finditer("\n".join(code))}):
                    line = code[k]
                    stripped = _TEXTS.sub('""', line)
                    for m in _ASSIGNMENT_NAME.finditer(stripped):
                        count[m.group("n")] = count.get(m.group("n"), 0) + 1
                    for m in _MUTATION.finditer(stripped):
                        excluded.update([m.group("n")] if m.group("n") else re.findall(r"\w+", m.group("g")))
                    excluded.update(m.group("n") for m in _USAGE_LOOSE.finditer(stripped) if not m.group("f"))
                    excluded.update(m.group("n") or m.group("n2") for m in _CAST_OR_ATTRIBUTE.finditer(stripped))
            for n in new:
                self._count[n] = count.get(n) == 1 and n not in excluded
        return {n for n in candidates if self._count[n]}

    def lists(self, path: str | None = None) -> str:
        """Regex of the constant collections of file `path` that are immutable, built only from literals, bound
        once and never mutated or passed on (keyed by file: a name in another file or language never counts)."""
        if self._lists is None:
            self._lists = {}
        if path not in self._lists:
            names, constants = set(), self._constants(path)
            if path in self.files:
                lang, lines = self.files[path]
                for k, line in enumerate(self.code(path)):
                    m = _DEFINITION_LIST.match(line)
                    if not m or m.group("n") not in constants or m.group("n") in _WORDS:
                        continue
                    if (_NAME_LIST.fullmatch(m.group("n")) and _immutable(lang, lines, k, m.start("r"))
                            and _only_literals(lines, k, m.start("r"))):
                        names.add(m.group("n"))
            names = sorted(names)[:500]
            self._lists[path] = (r"(?:(?:self|this|cls)\.)?(?:" + "|".join(map(re.escape, names)) + ")"
                                     if names else "(?!)")
        return self._lists[path]

    def regexes(self, path: str | None = None) -> tuple[str, str]:
        """(anchored, full-match) alternations of the names of file `path` bound once to a safe pattern literal."""
        if self._regexes is None:
            self._regexes = {}
        if path not in self._regexes:
            constants, anchored, bodies = self._constants(path), set(), set()
            for line in (self.code(path) if path in self.files else ()):
                m = _DEF_REGEX.match(line)
                if not m or m.group("n") not in constants or (
                        self.files[path][0] == "typescript" and re.match(r"\s*(?:export\s+)?(?:let|var)\b", line)):
                    continue  # M10b-4: a rebindable `let`/`var` binding is never a constant pattern
                if m.group("l") is not None and m.group("fl") not in ("", "i"):
                    continue
                pattern = m.group("p") if m.group("p") is not None else m.group("l")
                is_raw = m.group("l") is not None or m.group("raw") or m.group("q") == "\x60"
                e = _E1 if is_raw else _E12 if self.files[path][0] == "python" else _E2
                if re.fullmatch(_anchored(e), pattern):
                    anchored.add(m.group("n"))
                    bodies.add(m.group("n"))
                elif re.fullmatch(r"\^?" + _safe(e) + r"\$?", pattern):
                    bodies.add(m.group("n"))

            def alternative(names):
                names = sorted(names)[:500]
                return "(?:" + "|".join(map(re.escape, names)) + ")" if names else "(?!)"
            self._regexes[path] = (alternative(anchored), alternative(bodies))
        return self._regexes[path]

    def defs(self, language: str, name: str) -> list[tuple[str, int, list[str], list[str]]]:
        """(file, first line, parameters, blanked body) of each definition (test files included: `summary` keeps
        them for same-file calls only)."""
        if self._defs is None:
            self._defs, self._defs_ready, self._defs_by_file = {}, {}, set()
        # C7-1: only files where `name` is a token can define it; each file is indexed (and charged) once
        order = {c: k for k, c in enumerate(self.files)}
        for c in sorted(self.with_word(name) - self._defs_by_file, key=order.__getitem__):
            lang, lines = self.files[c]
            self._defs_by_file.add(c)
            if lang == CONFIG:  # test files are indexed for same-file calls only (see summary)
                continue
            self.spent += len(lines)
            if self.exhausted():  # an incomplete index could hide a second candidate: report none at all
                self._defs, self._defs_ready = {}, {}
                self._defs_by_file = set(self.files)
                break
            code = self.code(c)
            tests = [(j, _end_keys(code, j)) for j in range(len(code) - 1)
                      if re.search(r"#\[cfg\(test\)\]", lines[j])] if lang == "rust" else []
            for name_, start_index, end in (f for f in self.functions(c) if len(f[0]) >= 3):
                if any(a <= start_index <= b for a, b in tests):
                    continue
                self._defs.setdefault((lang, name_), []).append((c, start_index, end))
        key = (language, name)
        if key not in self._defs_ready:
            self._defs_ready[key] = [(c, start_index, _parameters(language, self.code(c), start_index, name),
                                          self.code(c)[start_index:end + 1])
                                         for c, start_index, end in sorted(self._defs.get(key, []), key=lambda d: (order[d[0]], d[1]))]
        return self._defs_ready[key]

    def cited_outside(self, name: str, path: str) -> bool:
        """`name` occurs (as a whole word) in some analysed file other than `path`."""
        key = ("citado", name)
        if key not in self._summaries:
            ref = re.compile(r"(?<![\w$])" + re.escape(name) + r"(?![\w$])")
            self.spend(sum(len(lines) for _, lines in self.files.values()) // 8)
            self._summaries[key] = frozenset(c for c in self.files if c in self.with_word(name)
                                             and ref.search("\n".join(self.code(c))))
        return bool(self._summaries[key] - {path})

    def attribute_rebound(self, name: str) -> bool:
        """Some analysed file rebinds `x.nome = ...`."""
        key = ("religado", name)
        if key not in self._summaries:
            rebind = re.compile(r"\.\s*" + re.escape(name) + r"\s*=(?!=)")
            self.spend(sum(len(lines) for _, lines in self.files.values()) // 8)
            self._summaries[key] = any(rebind.search("\n".join(self.code(c))) for c in self.files
                                       if c in self.with_word(name))
        return self._summaries[key]

    def classes(self, path: str, line: int) -> tuple[str, ...]:
        """Names of the classes/impl blocks enclosing `line`, innermost first."""
        key = ("classes", path, line)
        if key not in self._summaries:
            self._summaries[key] = _classes(self.files[path][0], self.code(path), line)
        return self._summaries[key]

    def summary(self, lens_: Lens, language: str, name: str, path: str = "", qualifier: str | None = "",
               line: int | None = None, waits: bool = False) -> _Summary:
        """Summary of the single definition the call at `line` of `path` resolves to:
        - unqualified: a function of the same file (module level or a method of an enclosing class), else the one
          named by an explicit import of an analysed file/module;
        - self/this: a method of the caller's own innermost class/impl;
        - a qualifier: case-sensitive class/impl name of the definition's own innermost class (Java: also the file
          name, and no import binding the name to another package), or a module imported under that name.
        Anything else, an async helper called without await, or uncertain lexing in the helper → empty summary."""
        if line is None or path not in self.files:
            return _SUMMARY_EMPTY
        # K16: a helper in a test-named file resolves only for calls from that same file (test doubles never
        # resolve across files)
        candidates = [d for d in self.defs(language, name) if d[0] == path or not _TEST.search(d[0])]
        q = (qualifier or "").strip()
        q = q[:-2] if q.endswith("::") else q[:-1] if q.endswith(".") else q
        own = self.classes(path, line)
        code = self.code(path)
        if q in ("self", "this"):
            selected = [d for d in candidates if d[0] == path and own and self.classes(d[0], d[1])[:1] == own[:1]]
        elif not q:
            selected = [d for d in candidates if d[0] == path and
                          (not self.classes(d[0], d[1]) or self.classes(d[0], d[1])[0] in own)]
            if not selected and not any(d[0] == path for d in candidates):
                module = _imported_module(language, code, name, False)
                selected = [d for d in candidates if module and _matches_module(path, d[0], module, language)
                              and not self.classes(d[0], d[1])]
        elif re.fullmatch(r"[A-Za-z_]\w*", q):
            module = _imported_module(language, code, q, True)
            selected = []
            for d in candidates:
                theirs = self.classes(d[0], d[1])
                if theirs and theirs[0] == q and (language != "java" or (
                        len(theirs) == 1 and PurePosixPath(d[0]).stem == q
                        and _package_ok(code, q, self.code(d[0])))):
                    if language != "rust" or d[0] == path:
                        selected.append(d)
                elif not theirs and language != "java" and module and _matches_module(path, d[0], module, language):
                    selected.append(d)
        else:
            selected = []
        if len(selected) != 1:
            return _SUMMARY_EMPTY
        c, start_index, params, body = selected[0]
        if _ASYNCHRONOUS.search(self.code(c)[start_index]) and not waits:
            return _SUMMARY_EMPTY
        if any(start_index <= k <= start_index + len(body) for k in self.code(c).uncertain):
            return _SUMMARY_EMPTY
        key = (lens_.id, c, start_index)
        if key not in self._summaries:
            self._summaries[key] = _SUMMARY_EMPTY
            self._summaries[key] = _summarize(lens_, language, params, body, self, c)
        return self._summaries[key]


_ASYNCHRONOUS = re.compile(r"\basync\b")
_CLASS = re.compile(r"^\s*(?:(?:pub(?:\([^)\n]*\))?|public|private|protected|static|final|abstract|export|default|"
                     r"sealed|unsafe)\s+)*(?:class|interface|enum|record|struct|trait|object|impl(?:<[^>\n]*>)?)\s+"
                     r"(?:[\w:<>, ]+?\s+for\s+)?(?:\w+::)*(?P<n>[A-Za-z_]\w*)")


def _classes(language: str, code: list[str], line: int) -> tuple[str, ...]:
    names, target = [], line
    for h in range(line, -1, -1):
        m = _CLASS.match(code[h])
        if not m or (h == line and line != target):
            continue
        if language == "python":
            indent = _indent(code[h])
            contains = all(not code[j].strip() or _indent(code[j]) > indent for j in range(h + 1, target + 1)) and h < target
        else:
            contains = h <= target <= _end_keys(code, h) and (h < target or "{" in code[h])
        if contains:
            names.append(m.group("n"))
            target = h
    return tuple(names)


def _imported_module(language: str, code: list[str], name: str, as_module: bool) -> str | None:
    """Module path an import of the caller's file binds `name` to (only analysable, local forms), or None."""
    n = re.escape(name)
    for line in code:
        if language == "python":
            m = re.match(r"\s*from\s+(?P<m>\.*[\w.]*)\s+import\s+(?P<n>[^#\n]+)", line)
            if m and not as_module and re.search(r"(?<![\w.])" + n + r"\s*(?:,|\)|$)", m.group("n")):
                return m.group("m")
            if m and as_module and re.search(r"(?<![\w.])" + n + r"\s*(?:,|\)|$)", m.group("n")):
                return m.group("m") + ("" if m.group("m").endswith(".") else ".") + name
            m = re.match(r"\s*import\s+(?P<m>[\w.]+)(?:\s+as\s+(?P<a>\w+))?\s*$", line)
            if m and as_module and (m.group("a") or m.group("m").split(".")[-1]) == name:
                return m.group("m")
        elif language == "typescript":
            m = re.match(r"\s*import\s+(?P<n>[^;\n]+?)\s+from\s+[\"'](?P<m>\.{1,2}/[^\"'\n]+)[\"']", line)
            if m and (re.search(r"\*\s*as\s+" + n + r"\b", m.group("n")) if as_module
                      else re.search(r"\{[^}]*(?<![\w$])" + n + r"(?![\w$])(?!\s+as\b)[^}]*\}", m.group("n"))):
                return m.group("m")
        elif language == "rust":
            m = re.match(r"\s*use\s+(?P<m>(?:crate|self|super)(?:::\w+)*)::(?P<n>\w+)\s*;", line)
            if m and m.group("n") == name:
                return m.group("m") + ("::" + name if as_module else "")
            m = re.match(r"\s*(?:pub\s+)?mod\s+(?P<n>\w+)\s*;", line)
            if m and as_module and m.group("n") == name:
                return name
    return None


_EXTENSIONS_TS = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")


def _ends_in(path: str, suffix: str) -> bool:
    return path == suffix or path.endswith("/" + suffix)


def _matches_module(importer: str, path: str, module: str, language: str) -> bool:
    """The file is the module an import of `importer` names, resolved against the importer's own path: Python
    relative dots from the importer's package or a dotted path the file path ends with; a TS relative specifier
    from the importer's directory (extensions, index files); Rust `crate::`/`mod` paths the file path ends with.
    Anything else → False (no credit)."""
    folder = posixpath.dirname(importer)
    if language == "python":
        dots = len(module) - len(module.lstrip("."))
        rest = module[dots:].replace(".", "/")
        if dots:
            base = folder
            for _ in range(dots - 1):
                base = posixpath.dirname(base)
            target = posixpath.normpath(posixpath.join(base, rest)) if rest else base
            return bool(target) and not target.startswith("..") and path in (target + ".py", target + "/__init__.py")
        return bool(rest) and (_ends_in(path, rest + ".py") or _ends_in(path, rest + "/__init__.py"))
    if language == "typescript":
        if not module.startswith(("./", "../")):
            return False
        target = posixpath.normpath(posixpath.join(folder, module))
        if target.startswith(".."):
            return False
        return path == target or any(path in (target + e, target + "/index" + e) for e in _EXTENSIONS_TS)
    if language == "rust":
        parts = module.split("::")
        if parts[0] in ("self", "super"):
            return False
        parts = [x for x in parts if x != "crate"]
        if len(parts) == 1 and not module.startswith("crate"):  # `mod x;` beside the importer
            return path in (posixpath.join(folder, parts[0] + ".rs"), posixpath.join(folder, parts[0], "mod.rs"))
        rest = "/".join(parts)
        return bool(rest) and (_ends_in(path, rest + ".rs") or _ends_in(path, rest + "/mod.rs"))
    return False


def _package(code: list[str]) -> str:
    return next((m.group(1) for m in (re.match(r"\s*package\s+([\w.]+)\s*;", l) for l in code) if m), "")


def _package_ok(caller: list[str], class_name: str, definer: list[str]) -> bool:
    """Java: the caller sees the defining file's class — same `package`, or a single-type import `<pkg>.Classe` —
    and no import binds `class_name` to another package. Wildcard imports or no import → False."""
    package, imports = _package(definer), False
    for line in caller:
        m = re.match(r"\s*import\s+(?:static\s+)?([\w.]+)\.(\w+)\s*;", line)
        if m and m.group(2) == class_name:
            if m.group(1) != package or line.lstrip().startswith("import static"):
                return False
            imports = True
    return imports or _package(caller) == package


_TEST = re.compile(r"(?:^|/)(?:tests?|src/test|src/it|src/testFixtures|__tests__|examples|benches)/|_test\.(?:go|py)$|(?:^|/)test_[^/]*\.py$|"
                    r"\.(?:spec|test)\.[jt]sx?$|Tests?\.java$")
_IMMUTABLE = {
    "python": re.compile(r"^\s*(?:frozenset\s*\(|\()"),
    "java": re.compile(r"^\s*(?:(?:Set|List|Map)\.(?:of|copyOf|ofEntries)\s*\(|Collections\.unmodifiable\w*\(|"
                       r"Immutable\w+\.of\s*\()"),
    "typescript": re.compile(r"^\s*Object\.freeze\s*\(|\bas\s+const\b"),
}


def _immutable(language: str, lines: list[str], k: int, start: int) -> bool:
    """The collection is immutable by construction (frozenset/tuple, Set.of/List.of/Map.of, `as const`/freeze,
    Rust const/static). Go has no immutable collection."""
    if language == "rust":
        return re.match(r"^\s*(?:pub(?:\([^)\n]*\))?\s+)?(?:const|static)\s+(?!mut\b)", lines[k]) is not None
    pattern = _IMMUTABLE.get(language)
    if pattern is None:
        return False
    text = _declaration_text(lines, k, start)
    if text is None:
        return False
    if language == "typescript" and re.search(r":\s*(?:Readonly\w*<|readonly\b)", lines[k][:start]):
        return True
    if language == "typescript" and _ts_private_read(lines, k, start):
        return True
    if language == "python" and text.lstrip().startswith("("):
        args = _arguments(_without_texts(text))  # a parenthesized str is not a tuple: needs a top-level comma
        return len(args) >= 2
    return pattern.search(text) is not None


def _ts_private_read(lines: list[str], k: int, start: int) -> bool:
    """K5: a module-level non-exported `const X = new Set([..])` / `new Map([..])` / array literal of a TS/JS ES
    module whose every other occurrence in the file is a read-only lookup (`X.has(`, `X.includes(`, `X.get(`). Not
    exported, so no unanalysed file can mutate it; a classic script (no import/export) shares globals: no credit."""
    m = re.match(r"const\s+(?P<n>[A-Za-z_$][\w$]*)\s*(?::\s*[^=\n]{1,80})?=\s*(?:new\s+(?:Set|Map)\s*(?:<[^>\n]{0,80}>)?"
                 r"\s*\(\s*\[|\[)", lines[k])
    if not m or m.end() > start + 20 or not any(re.match(r"(?:import|export)\b", line) for line in lines):
        return False
    ref = re.compile(r"(?<![\w$.])" + re.escape(m.group("n")) + r"(?![\w$])")
    for j, line in enumerate(lines):
        for r in ref.finditer(_without_texts(line)):
            if j == k and r.start() == m.start("n"):
                continue
            if not re.match(r"\s*\.\s*(?:has|includes|get)\(", line[r.end():]):
                return False
    return True


def _fill(model: str, index, path: str | None = None) -> str:
    if _LIST not in model and _RA not in model and _RC not in model:
        return model
    if index is None:
        lists, ra, rc = "(?!)", "(?!)", "(?!)"
    else:
        lists, (ra, rc) = index.lists(path), index.regexes(path)
    return model.replace(_LIST, lists).replace(_RA, ra).replace(_RC, rc)


def _controlled(models, text: str, value: str, index=None, path: str | None = None) -> bool:
    return any(all(_compile(_fill(c, index, path), value).search(text) for c in controls)
               and not (vetoes and _compile(vetoes, value).search(text)) for controls, vetoes in models)


# --- Cycle 3d: fail-closed guards (positive proof only: own scope, dominance, no reassignment, real exit) ---

_OUTPUT_START = re.compile(
    r"(?P<x>raise|throw)\b|(?P<b>bail!)|(?P<p>panic!|unreachable!|abort\(|os\.Exit\(|log\.Fatal|sys\.exit\(|"
    r"process\.exit\()|(?P<r>return)\b(?P<e>[^;\n]{0,300})")
_LOG = re.compile(r"^\s*(?:[\w$]+\s*(?:\.|::)\s*){0,4}\w*(?:log|Log|LOG|warn|Warn|info|Info|debug|Debug|error|Error|"
                  r"print|Print|trace|Trace)\w*\s*!?\s*\(|^\s*(?:res|resp|response|reply|w|ctx|c)\s*\.\s*(?:status|"
                  r"sendStatus|send|json|end|code|WriteHeader|Write|JSON|String|AbortWithStatus\w*)\s*\(")
_ERROR_RETURNED = re.compile(r"^\s*(?:[\w.]+\s*,\s*){0,3}(?:Err\(|errors\.New\(|fmt\.Errorf\()")
_IF_SIMPLE = re.compile(r"^\s*if\b")
_CONJUNCTION = re.compile(r"\band\b|&&")
_SIBLING_PY = re.compile(r"^\s*(?:else|elif|except|finally|case)\b")
_SIBLING_C = re.compile(r"^\s*(?:\}\s*)?(?:else\b|catch\b|finally\b|case\b|default\s*:|except\b)")
_ASSIGNMENT_OP = re.compile(r"(?:<<|>>|\*\*|//|\?\?|\|\||&&|[-+*/%&|^:])=(?![=>])|(?<![=!<>])=(?![=>~])")
_DENIES_OR = re.compile(r"\bnot\b|!(?!=)|\bor\b|\|\||\bif\b|\?(?![.?])")
_NOT_EMPTY = re.compile(r"!\s*[\w.]+\.is_empty\(\)\s*&&")
_RETURN_IN = re.compile(r"(?:^|[;{:)]|\belse)[ \t]*return\b(?P<e>[^;\n}]*)", re.M)
_SIMPLE = re.compile(r"\s*(?:\"[^\"\n]*\"|'[^'\n]*'|-?\d+(?:\.\d+)?|(?P<i>[A-Za-z_]\w*))\s*")
_CHARACTER_RUST = re.compile(r"'(?:\\.|[^\\'\n])'")


class _Code(list):
    """Blanked lines plus the indices of lines whose lexing is uncertain (no guard credit in their function)."""
    uncertain: frozenset = frozenset()


_LEXICAL = {
    "python": re.compile(r"#|(?<![\w])(?P<pre>[rRbBuUfF]{1,2})?(?P<q>\"\"\"|'''|\"|')"),
    "java": re.compile(r"//|/\*|(?P<q>\"\"\"|\"|')"),
    "typescript": re.compile(r"//|/\*|(?P<q>[\x60\"'])|/"),
    "go": re.compile(r"//|/\*|(?P<q>[\x60\"'])"),
    "rust": re.compile(r"//|/\*|(?<![\w])(?P<raw>[bc]?r(?P<h>#{0,8})\")|(?<![\w])(?P<q>[bc]?\")|'"),
}
_END_QUOTE_LINE = {'"': re.compile(r'(?:[^"\\\n]|\\.)*"', re.S), "'": re.compile(r"(?:[^'\\\n]|\\.)*'", re.S)}
_END_PY = {q: re.compile(r"(?:[^\\" + q[0] + r"\n]|\\.|" + q[0] + r"(?!" + q[0] + r"{2}))*?" + q, re.S)
           if len(q) == 3 else re.compile(r"(?:[^\\" + q + r"\n]|\\.)*" + q, re.S) for q in ('"""', "'''", '"', "'")}
_END_TEXT_BLOCK = re.compile(r'(?:[^\\"]|\\.|"(?!""))*"""', re.S)
_END_RUST = re.compile(r'(?:[^"\\]|\\.)*"', re.S)
_CHAR_JAVA = re.compile(r"'(?:[^'\\\n]|\\.){1,8}'")
_CHAR_GO = re.compile(r"'(?:[^'\\\n]|\\.){1,10}'")
_BEFORE_OF_REGEX = re.compile(r"(?:^|[(,=:\[!&|?{};+\-*%<>~^]|\b(?:return|typeof|case|do|else|in|of|new|delete|void|throw|"
                             r"yield|await))\s*$")
_REGEX_TS = re.compile(r"/(?![*/])(?:[^\\/\[\n]|\\.|\[(?:[^\]\\\n]|\\.)*\])+/[a-z]*")


def _end_template(text: str, p: int) -> tuple[int, bool] | None:
    """End (after the closing backtick) of the template literal starting at p, and whether it has `${`."""
    k, n, expr = p + 1, len(text), False
    while k < n:
        c = text[k]
        if c == "\\":
            k += 2
        elif c == "\x60":
            return k + 1, expr
        elif text.startswith("${", k):
            expr, k, level = True, k + 2, 0
            while k < n:
                c = text[k]
                if c in "\"'":
                    m = _END_QUOTE_LINE[c].match(text, k + 1)
                    if m is None:
                        return None
                    k = m.end()
                    continue
                if c == "\x60":
                    end = _end_template(text, k)
                    if end is None:
                        return None
                    k = end[0]
                    continue
                if c == "{":
                    level += 1
                elif c == "}":
                    if level == 0:
                        break
                    level -= 1
                k += 1
            k += 1
        else:
            k += 1
    return None


def _without_blocks(language: str, lines: list[str]) -> _Code:
    """Blank comments and the bodies of literals that span lines (docstrings, template literals, raw strings, text
    blocks) so guard scans never read text that is not code; single-line literals stay as they are (columns kept).
    Lines whose lexing is uncertain (unterminated or ambiguous literals, Java unicode escapes, nested f-string
    quotes, multi-line templates with `${`) are recorded in `uncertain`."""
    pattern = _LEXICAL.get(language)
    text = "\n".join(lines)
    if pattern is None:
        return _Code(lines)
    starts, total = [], 0
    for line in lines:
        starts.append(total)
        total += len(line) + 1
    chars, uncertain, n, pos = None, set(), len(text), 0

    def line_of(p: int) -> int:
        return bisect_right(starts, p) - 1

    def delete(a: int, b: int) -> None:
        nonlocal chars
        if b <= a:
            return
        if chars is None:
            chars = list(text)
        chars[a:b] = ["\n" if c == "\n" else " " for c in text[a:b]]

    def end_of_line(p: int) -> int:
        f = text.find("\n", p)
        return n if f < 0 else f

    def mark_uncertain(a: int, b: int) -> None:
        uncertain.update(range(line_of(a), line_of(max(a, b - 1)) + 1))

    def literal(a: int, opens: int, closes: int, end: int) -> None:
        """Literal [a, fim) whose content is [abre, fecha): blanked only when it spans lines."""
        if "\n" in text[a:end]:
            delete(opens, closes)

    if language == "java":
        uncertain.update(k for k, line in enumerate(lines) if re.search(r"\\+u", line))
    uncertain.update(k for k, line in enumerate(lines) if len(line) - len(line.lstrip()) >= MAX_INDENT)
    while pos < n:
        m = pattern.search(text, pos)
        if m is None:
            break
        a, tok = m.start(), m.group(0)
        if tok in ("//", "#"):
            end = end_of_line(a)
            delete(a, end)
            pos = end
            continue
        if tok == "/*":
            end = text.find("*/", a + 2)
            if end < 0:
                delete(a, n)
                mark_uncertain(a, n)
                break
            delete(a, end + 2)
            pos = end + 2
            continue
        if language == "typescript" and tok == "/":
            start_line = starts[line_of(a)]
            r = _REGEX_TS.match(text, a) if _BEFORE_OF_REGEX.search(text, start_line, a) else None
            pos = r.end() if r else a + 1
            continue
        if language == "rust" and m.group("raw"):
            closes = '"' + m.group("h")
            end = text.find(closes, m.end())
            if end < 0:
                delete(m.end(), n)
                mark_uncertain(a, n)
                break
            literal(a, m.end(), end, end + len(closes))
            pos = end + len(closes)
            continue
        if tok == "'" and language in ("rust", "java", "go"):
            c = (_CHARACTER_RUST if language == "rust" else _CHAR_JAVA if language == "java" else _CHAR_GO).match(text, a)
            pos = c.end() if c else a + 1
            continue
        q = m.group("q")
        body = m.end()
        if language == "python":
            f = _END_PY[q].match(text, body)
            if f is None:
                end = n if len(q) == 3 else end_of_line(a)
                delete(body, end)
                mark_uncertain(a, end)
                if len(q) == 3:
                    break
                pos = end
                continue
            end = f.end()
            if "f" in (m.group("pre") or "").lower():
                inner = re.sub(r"\{\{|\}\}", "", text[body:end - len(q)])
                if inner.count("{") != inner.count("}"):
                    end = end_of_line(a) if len(q) == 1 else end
                    mark_uncertain(a, end)
                    delete(body, end)
                    pos = end
                    continue
            literal(a, body, end - len(q), end)
            pos = end
            continue
        if q == '"""':
            f = _END_TEXT_BLOCK.match(text, body)
            if f is None:
                delete(body, n)
                mark_uncertain(a, n)
                break
            literal(a, body, f.end() - 3, f.end())
            pos = f.end()
            continue
        if q == "\x60" and language == "typescript":
            f = _end_template(text, a)
            if f is None:
                delete(body, n)
                mark_uncertain(a, n)
                break
            end, expr = f
            if "\n" in text[a:end]:
                delete(body, end - 1)
                if expr:
                    mark_uncertain(a, end)
            pos = end
            continue
        if q == "\x60":
            end = text.find("\x60", body)
            if end < 0:
                delete(body, n)
                mark_uncertain(a, n)
                break
            literal(a, body, end, end + 1)
            pos = end + 1
            continue
        if language == "rust":
            f = _END_RUST.match(text, body)
            if f is None:
                delete(body, n)
                mark_uncertain(a, n)
                break
            literal(a, body, f.end() - 1, f.end())
            pos = f.end()
            continue
        f = _END_QUOTE_LINE[q[-1]].match(text, body)
        if f is None or "\n" in text[a:f.end()]:
            end = end_of_line(a)
            mark_uncertain(a, end)
            pos = end
            continue
        pos = f.end()
    output = _Code(("".join(chars).split("\n")) if chars is not None else list(lines))
    output.uncertain = frozenset(uncertain)
    return output


def _without_texts(line: str) -> str:
    """Blank string literal contents (delimiters and length kept)."""
    return _TEXTS.sub(lambda m: m.group(0)[0] + " " * (len(m.group(0)) - 2) + m.group(0)[-1], line)


_ANONYMOUS = {
    "typescript": re.compile(r"=>|\bfunction\s*\*?\s*\("),
    "java": re.compile(r"->"),
    "go": re.compile(r"\bfunc\s*\("),
    "rust": re.compile(r"\|[^|\n]{0,200}\|\s*(?:->\s*[^{\n]{1,80})?\{|\bmove\s*\|"),
    "python": re.compile(r"\blambda\b"),
}


def _scopes(language: str, code: list[str], functions=None) -> list[tuple[int, int]]:
    """Named functions of any name length plus anonymous functions/closures/arrow callbacks."""
    functions = _functions(language, code, minimum=1) if functions is None else functions
    found = [(start_index, end) for _, start_index, end in functions]
    anonymous = _ANONYMOUS.get(language)
    if anonymous is not None:
        for i, line in enumerate(code):
            m = anonymous.search(line)
            if not m:
                continue
            if language != "python" and "{" in line[m.start():]:
                found.append((i, _c8_end_anonymous(code, i, m.start())))
            else:
                found.append((i, i))
    return found


def _scope(context: _Context, i: int) -> tuple[int, int, bool]:
    """Enclosing function of line i; the third item is False when none is recognized (whole-file fallback)."""
    key = context._key("funcao", i)
    uncertain = getattr(context.code, "uncertain", frozenset())
    if key[0] == "funcao" and not any(key[1] <= k <= key[2] for k in uncertain):
        return key[1], key[2], True
    return 0, len(context.lines) - 1, False


def _dominates(context: _Context, k: int, i: int) -> bool:
    """Line k is on every path to line i: nothing between them leaves k's block or opens a sibling branch."""
    code, python = context.code, context.language == "python"
    indent, sibling = _indent(code[k]), (_SIBLING_PY if python else _SIBLING_C)
    if _indent(code[i]) < indent:
        return False
    for j in range(k + 1, i + 1):
        line = code[j]
        if not line.strip():
            continue
        if _indent(line) < indent or (_indent(line) == indent and sibling.match(line)):
            return False
    return True


def _reassigns(line: str, value: str) -> bool:
    text = _without_texts(line)
    name = r"(?<![\w.$])" + re.escape(value) + r"\b"
    if not re.search(name, text):
        return False
    if re.match(r"^\s*(?:for|foreach)\b", text) or re.search(r"\bas\s+" + re.escape(value) + r"\b", text):
        return True
    # every assignment on the line (any operator, after `;`/`,`, nested in parentheses, chained, declarations)
    if re.search(name + r"\s*(?::\s*[^=;,()\n]{1,60})?\s*(?:<<|>>|\*\*|//|\?\?|\|\||&&|[-+*/%&|^:])?=(?![=>~])", text):
        return True
    if re.search(name + _MUTATES, text):  # in-place mutation of the value
        return True
    # tuple / destructuring targets: `v, err := f()`, `a, v = g()`, `let (v, n) = h()`, `const [v] = xs`
    v = re.escape(value)
    target = r"(?:mut\s+)?[\w.$*&]{1,80}\s*(?::\s*\w{1,40}\s*)?"
    if re.search(r"(?:^|[;{]|\b(?:let|const|var|val)\b)\s*[\[({]?\s*(?:" + target + r",\s*){0,20}(?:mut\s+)?(?<![\w.$])" + v
                 + r"\s*(?::\s*\w{1,40}\s*)?(?:,\s*" + target + r"){0,20}[\])}]?\s*:?=(?![=>])", text):
        return True
    return _parameter_closure(text, value)


_MUTATES = (r"\s*\.\s*(?:push_str|push|insert_str|insert|extend|append|add|put|concat|replace_range|truncate)"
         r"\s*\(")


def _parameter_closure(text: str, value: str) -> bool:
    """A closure/lambda parameter list on the line binds the name (Rust `|a, v|`, Java/TS `v ->`/`(v) =>`)."""
    v = re.escape(value)
    return bool(re.search(r"(?<!\|)\|(?!\|)[^|\n]{0,200}(?<![\w$])" + v + r"\b[^|\n]{0,200}\|(?!\|)", text)
                or re.search(r"(?<![\w$.])" + v + r"\s*(?:->|=>)|\([^()\n]{0,200}(?<![\w$.])" + v
                             + r"\b[^()\n]{0,200}\)\s*(?:->|=>)", text))


def _last_assignment(context: _Context, value: str, start_index: int, i: int) -> int | None:
    """Last line before i that (re)binds `value` in the function. Any binding inside a closure/nested function of
    the same function, or a closure parameter on the sink line, counts as a rebinding right before the sink."""
    if _parameter_closure(_without_texts(context.code[i]), value):
        return max(start_index, i - 1)
    key = context._key("funcao", i)
    end = key[2] if key[0] == "funcao" else len(context.code) - 1
    for a, b in context._functions or ():
        if start_index < a <= b <= end and (a, b) != (start_index, end) and any(
                _reassigns(context.code[k], value) for k in range(a, b + 1)):
            return max(start_index, i - 1)
    loop = _loop_reassigns(context, value, start_index, i)
    for k in range(i - 1, max(start_index, loop or start_index) - 1, -1):
        if _reassigns(context.code[k], value):
            return k
    return loop


_LOOP = re.compile(r"^\s*(?:'?\w+\s*:\s*)?(?:for|foreach|while|loop|do)\b")


def _loop_end(context: _Context, start_index: int, i: int) -> int:
    """Last line of the outermost loop (within the function) enclosing line i, or i when no loop encloses it."""
    end = i
    for h, f in _loops(context, start_index, i):
        end = max(end, f)
    return end


def _loops(context: _Context, start_index: int, i: int) -> list[tuple[int, int]]:
    """(header, last line) of every loop enclosing line i with its header at or after ini, innermost first."""
    return [(h, end) for h, end in reversed(_all_loops(context)) if start_index <= h < i and end >= i]


def _all_loops(context: _Context) -> list[tuple[int, int]]:
    """(header, last line) of every loop of the file, by header line; computed once per file and charged to the
    work budget like the other whole-file single-regex scans (1/8 unit per line)."""
    key = ("todos_os_lacos",)
    if key not in context._searches:
        code, loops = context.code, []
        if context.index is not None:  # one regex per line, then one bounded walk per loop (charged below)
            context.index.spend(len(code) // 8 + 1)
        for h, line in enumerate(code):
            if not _LOOP.match(line):
                continue
            if context.language == "python":
                indent, end = _indent(line), h
                for k in range(h + 1, len(code)):
                    if code[k].strip():
                        if _indent(code[k]) <= indent:
                            break
                        end = k
            else:
                end = _end_keys(code, h)
            if context.index is not None:
                context.index.spend((end - h) // 8 + 1)
            loops.append((h, end))
        context._searches[key] = loops
    return context._searches[key]


def _loop_reassigns(context: _Context, value: str, start_index: int, i: int) -> int | None:
    """Header of the innermost loop enclosing the sink whose body (re)binds `value` anywhere, also after the sink:
    the next iteration reaches the sink with that value, so only a guard inside that loop counts."""
    for h, end in _loops(context, start_index, i):
        if any(_reassigns(context.code[k], value) for k in range(i + 1, end + 1)):
            return h
    return None


def _top(text: str) -> list[str]:
    parts, level, start = [], 0, 0
    for k, c in enumerate(text):
        if c in "([{":
            level += 1
        elif c in ")]}":
            level -= 1
        elif c == ";" and level == 0:
            parts.append(text[start:k])
            start = k + 1
    parts.append(text[start:])
    return parts


def _output_type(statement: str) -> str:
    m = _OUTPUT_START.match(statement.strip())
    if not m:
        return ""
    if m.group("x") or m.group("p"):
        return "excecao"
    if m.group("b") or (m.group("r") == "return" and _ERROR_RETURNED.match(m.group("e") or "")):
        return "erro"
    return "retorno"


def _exits_in(text: str) -> str:
    """Exit kind of a guard body made only of straight-line call statements (log, response writes, any call that
    assigns nothing, K15) followed by one exit statement, else ''."""
    parts = [part for part in _top(text) if part.strip()]
    if not parts or not all(_LOG.match(part) or _benign_call(part) for part in parts[:-1]):
        return ""
    return _output_type(parts[-1])


_CALL_START = re.compile(r"^\s*(?:await\s+)?[A-Za-z_$][\w$]*(?:\s*(?:\.|::)\s*[A-Za-z_$][\w$]*){0,6}\s*!?\s*\(")
_CONTROL_IN = re.compile(r"\b(?:if|else|for|while|switch|match|loop|break|continue|goto|return|throw|raise|yield|"
                          r"function|func|lambda|def|fn)\b|=>|[{}]")


def _benign_call(part: str) -> bool:
    """A call statement (possibly chained) that assigns nothing and holds no control flow or closure."""
    stripped = _without_object_literals(_without_texts(part))
    if stripped is None or not _CALL_START.match(stripped) or _ASSIGNS_IN.search(stripped) or _CONTROL_IN.search(stripped):
        return False
    if _OUTPUT.search(stripped):
        return False
    return stripped.rstrip().endswith(")")


def _without_object_literals(stripped: str) -> str | None:
    """M10b-5a: object literals nested in call arguments (`end(JSON.stringify({ error: "x" }))`) become `0` when
    they hold no control flow, closure or assignment (None when one does or the braces do not balance)."""
    output, parentheses, k = [], 0, 0
    while k < len(stripped):
        c = stripped[k]
        if c == "{" and parentheses > 0:
            end = _end_grouping(stripped[k:])
            if end > len(stripped) - k:
                return None
            internal = stripped[k + 1:k + end - 1]
            if _CONTROL_IN.sub("", internal.replace("{", " ").replace("}", " ")) != internal.replace("{", " ").replace("}", " ") \
                    or _ASSIGNS_IN.search(internal):
                return None
            output.append("0")
            k += end
            continue
        parentheses += c == "("
        parentheses -= c == ")" and parentheses > 0
        output.append(c)
        k += 1
    return "".join(output)


def _body_in_line(stripped: str, python: bool) -> str | None:
    """Text after the condition of the `if` on this (string-blanked) line, or None."""
    m = _IF_SIMPLE.match(stripped)
    if not m:
        return None
    k, level = m.end(), 0
    if not python:
        while k < len(stripped) and stripped[k] == " ":
            k += 1
        if k < len(stripped) and stripped[k] == "(":
            for j in range(k, len(stripped)):
                level += stripped[j] in "([{"
                level -= stripped[j] in ")]}"
                if level == 0:
                    return stripped[j + 1:]
            return None
    for j in range(k, len(stripped)):
        c = stripped[j]
        if c in "([" or (c == "{" and (python or level > 0)):
            level += 1
        elif c in ")]}" and level > 0:
            level -= 1
        elif level == 0 and python and c == ":" and not stripped.startswith(":=", j):
            return stripped[j + 1:]
        elif level == 0 and not python and c == "{":
            return stripped[j:]
    return None


def _output(context: _Context, k: int) -> str:
    """Kind of exit ('excecao', 'erro', 'retorno') that the block of the `if` at line k always takes, or ''."""
    code, python = context.code, context.language == "python"
    body = _body_in_line(_without_texts(code[k]), python)
    if body is None:
        return ""
    if _sink_in_branch(context, k, len(code[k]) - len(body)):
        return ""  # K15/L1: a guard whose failure branch itself reaches a sink earns no credit
    text = body.strip()
    if text.startswith("{"):
        text = text[1:]
        closes = text.rfind("}")
        text = text[:closes] if closes >= 0 else text
    if text.strip():
        return _exits_in(text)
    indent, body_lines = _indent(code[k]), []
    for j in range(k + 1, min(k + 40, len(code))):
        line = code[j]
        if not line.strip():
            continue
        if _indent(line) <= indent:
            break
        body_lines.append(_without_texts(line).strip())
    return _exits_in(";".join(body_lines))


def _sink_in_branch(context: _Context, k: int, start: int) -> bool:
    """Some lens sink pattern matches the body of the `if` at line k (its text from column `start`)."""
    if context.lens is None:
        return False
    sinks = dict(context.lens.sinks).get(context.language, ())
    end = _if_end(context, k)
    snippets = [context.code[k][start:]] + context.code[k + 1:end + 1]
    return any(p.search(t) for t in snippets for p in sinks)


def _guard_in_line(context: _Context, value: str, k: int) -> str:
    """`if <negated check of valor>` (no conjunction) whose block always exits: the kind of exit, or ''."""
    line = context.code[k]
    if not (_IF_SIMPLE.match(line) and _NEGATION.search(line)):
        return ""
    stripped = _without_texts(line)
    body = _body_in_line(stripped, context.language == "python")
    if body is None:
        return ""
    end = len(stripped) - len(body)
    if _CONJUNCTION.search(stripped[:end]):
        return ""
    denied = [r"(?<![\w.$])@v@\s+not\s+in\s+(?<![\w.$])" + _LIST + r"\b",
               r"(?<![\w.$])@v@\s+not\s+in\s*[\[{(]\s*" + _LITERALS + r"[\]})]"] + [
        r"(?:\bnot\s+|!\s*)(?:" + g + ")"
        for g in _BELONGS[2:] + (_formats_of(context.lens.id))]
    if not _controlled([((g,), None) for g in denied], line[:end], value, context.index, context.path):
        return ""
    return _output(context, k)


def _argument_is(argument: str, value: str) -> bool:
    return re.fullmatch(r"\s*&?\*?" + re.escape(value) + r"(?:\.as_str\(\))?\s*", argument) is not None


def _guard_helper(context: _Context, value: str, k: int) -> str:
    """Line k calls a local helper that checks `value` itself and stops the caller on failure: kind of exit or ''."""
    line, lang = context.code[k], context.language
    if context.index is None:
        return ""
    for pattern in (_IF_DENIED, _IF_ERROR, _ENSURE, _CALL_LOOSE):
        m = pattern.match(line)
        if not m:
            continue
        call = line[m.start("f"):]
        end = _call_end(call)
        summary = context.index.summary(context.lens, lang, m.group("f"), context.path, m.group("q"), k,
                                        _awaited(line, m.start("q") if m.group("q") else m.start("f"),
                                                   m.start("f") + end))
        if pattern is _CALL_LOOSE:
            rest = call[end:]
            if not _REST_CALL.match(rest):
                return ""
            error = lang == "rust" and rest.lstrip().startswith("?")
            positions, kind = summary.exc | (summary.err if error else frozenset()), "excecao"
        elif pattern is _ENSURE:
            positions, kind = summary.pred, "erro"
        else:
            stripped = _without_texts(line)
            body = _body_in_line(stripped, lang == "python")
            if body is None or _CONJUNCTION.search(stripped[:len(stripped) - len(body)]):
                return ""
            positions = summary.pred if pattern is _IF_DENIED else summary.err | summary.exc
            kind = _output(context, k)
        arguments = _arguments(call[:end])
        if kind and any(p < len(arguments) and _argument_is(arguments[p], value) for p in positions):
            return kind
        return ""
    return ""


def _base(context: _Context, start_index: int, end: int) -> int | None:
    """Indentation of the top-level statements of the function body that starts at line ini."""
    for j in range(start_index + 1, min(end, len(context.code) - 1) + 1):
        text = context.code[j].strip()
        if text and text not in ("{", "}"):
            return _indent(context.code[j])
    return None


def _if_end(context: _Context, k: int) -> int:
    """Last line of the body of the `if` at line k (k itself for a one-line body)."""
    code, python = context.code, context.language == "python"
    body = _body_in_line(_without_texts(code[k]), python)
    if body is None:
        return k
    text = body.strip()
    if python:
        if text:
            return k
        end = k
        for j in range(k + 1, len(code)):
            if not code[j].strip():
                continue
            if _indent(code[j]) <= _indent(code[k]):
                break
            end = j
        return end
    if text.startswith("{"):
        return k if text.count("{") <= text.count("}") else _end_keys(code, k)
    if text:
        return k
    # brace-less body on the next statement
    return next((j for j in range(k + 1, len(code)) if code[j].strip()), k)


def _after_if(context: _Context, k: int, i: int) -> bool:
    """When line k is an `if`, line i lies after the end of its body (a sink inside the guard's own failure
    branch is not guarded by it)."""
    return not _IF_SIMPLE.match(context.code[k]) or i > _if_end(context, k)


def _at_top(context: _Context, k: int, i: int) -> bool:
    """Line k is a top-level statement of the function enclosing line i (not inside if/try/loop/switch/closure)."""
    start_index, end, own = _scope(context, i)
    if not (own and start_index < k < i) or not _after_if(context, k, i):
        return False
    if context.language == "python":
        return _indent(context.code[k]) == _base(context, start_index, end) and _dominates(context, k, i)
    levels, base = _levels(context, start_index, end)
    if base is None or levels.get(k) != base or context.code[k].lstrip().startswith("}"):
        return False
    previous = next((_without_texts(context.code[j]).strip() for j in range(k - 1, start_index - 1, -1)
                     if context.code[j].strip()), "")
    if _HEAD_WITHOUT_KEYS.match(previous) and not previous.endswith(("{", ";", "}")):
        return False
    return all(levels[j][0] >= base[0] for j in range(k + 1, i + 1))


def _at_loop_top(context: _Context, k: int, i: int) -> bool:
    """Line k is a top-level statement of the body of the innermost loop enclosing line i and dominates i within
    that body (callers separately require that nothing writes the value between k and i)."""
    start_index, end, own = _scope(context, i)
    loops = _loops(context, start_index, i) if own else []
    if not loops:
        return False
    h, _ = loops[0]
    if not h < k < i or not _after_if(context, k, i):
        return False
    code = context.code
    if context.language == "python":
        base = next((_indent(code[j]) for j in range(h + 1, i + 1) if code[j].strip()), None)
        return base is not None and base > _indent(code[h]) and _indent(code[k]) == base and _dominates(context, k, i)
    if "{" not in _without_texts(code[h]) or code[k].lstrip().startswith("}"):
        return False
    levels, _ = _levels(context, start_index, end)
    base = levels.get(h + 1)
    if base is None or base[0] <= levels[h][0] or levels.get(k) != base:
        return False
    previous = next((_without_texts(code[j]).strip() for j in range(k - 1, h - 1, -1) if code[j].strip()), "")
    if _HEAD_WITHOUT_KEYS.match(previous) and not previous.endswith(("{", ";", "}")):
        return False
    return all(levels[j][0] >= base[0] for j in range(k + 1, i + 1))


_HEAD_WITHOUT_KEYS = re.compile(r"^(?:\}\s*)?(?:if|for|while|else|do|foreach)\b")


def _levels(context: _Context, start_index: int, end: int) -> tuple[dict, tuple[int, int] | None]:
    """(brace depth, paren depth) at the start of each line of the function, on blanked code, and the depths just
    inside the function's own opening brace (None when it has none)."""
    memo = ("niveis", start_index, end)
    if memo not in context._searches:
        keys = parens = 0
        base, levels = None, {}
        for j in range(start_index, end + 1):
            levels[j] = (keys, parens)
            for c in _without_texts(context.code[j]):
                if c == "{":
                    keys += 1
                    if base is None:
                        base = (keys, parens)
                elif c == "}":
                    keys -= 1
                elif c == "(":
                    parens += 1
                elif c == ")":
                    parens -= 1
        context._searches[memo] = (levels, base)
    return context._searches[memo]


def _guarded(context: _Context, value: str, i: int) -> bool:
    """A top-level guard of `value` in the sink's own function, after its last assignment, before line i."""
    start_index, _, own = _scope(context, i)
    if not own:
        return False
    last_assignment = _last_assignment(context, value, start_index, i)
    for k in range(i - 1, start_index, -1):
        if last_assignment is not None and k <= last_assignment:
            return False
        if not context.code[k].strip():
            continue
        if (_at_top(context, k, i) or _at_loop_top(context, k, i)) and (
                _guard_in_line(context, value, k) or _guard_helper(context, value, k)
                or _lens_guard(context, value, k, last_assignment)):
            return True
    return False


_NORMALIZES = {
    "java": re.compile(r"\.normalize\(\)|\.toRealPath\(|\.getCanonical(?:Path|File)\(\)"),
    "typescript": re.compile(r"=\s*(?:await\s+)?(?:path\.(?:resolve|normalize)|(?:fs\.|fsp\.)?(?:promises\.)?realpath(?:Sync)?)\("),
    "python": re.compile(r"=\s*(?:os\.path\.)?(?:realpath|abspath|normpath)\(|=.*\.resolve\(\s*(?:strict\s*=\s*\w+\s*)?\)\s*$"),
    "go": re.compile(r":?=\s*.*filepath\.(?:Clean|Abs|EvalSymlinks|Join)\("),
    "rust": re.compile(r"=.*(?:\.canonicalize\(\)|\bfs::canonicalize\(.*\))\s*(?:\.ok\(\)|\.map_err\(.*\))?\s*\?\s*;?\s*$"),
}
# Path containment checks: (negated condition, whether the check compares strings, so the prefix must end with a
# separator: "/srv/data" would let "/srv/data-evil/x" through).
_CONTAINED = {
    "java": (r"!\s*@v@(?P<c>\.(?:getCanonicalPath|getCanonicalFile|toRealPath)\(\))?(?P<n>\.normalize\(\))?\.startsWith\((?P<a>.*)\)", None),
    "typescript": (r"!\s*@v@\.startsWith\((?P<a>.*)\)", True),
    "python": (r"not\s+@v@\.(?P<m>startswith|is_relative_to)\((?P<a>.*)\)", None),
    "go": (r"!\s*strings\.HasPrefix\(\s*@v@\s*,(?P<a>.*)\)", True),
    "rust": (r"!\s*@v@\.starts_with\((?P<a>.*)\)", False),
}
_SEPARATOR = re.compile(r"(?:File\.separator|path\.sep|os\.sep|PathSeparator\)?|[\"']/[\"']|/[\"'])\s*\)?\s*$")
_REJECTS = {
    "java": r"@v@\.(?:contains|indexOf)\(\s*\"(?P<x>\.\.|/|\\\\)\"\s*\)(?:\s*(?:>=\s*0|!=\s*-1))?",
    "typescript": r"@v@\.(?:includes|indexOf)\(\s*[\"'](?P<x>\.\.|/|\\\\)[\"']\s*\)(?:\s*(?:>=\s*0|!==?\s*-1))?"
                  r"|path\.isAbsolute\(\s*@v@\s*\)",
    "python": r"[\"'](?P<x>\.\.|/|\\\\)[\"']\s+in\s+@v@|os\.path\.isabs\(\s*@v@\s*\)",
    "go": r"strings\.Contains(?:Any|Rune)?\(\s*@v@\s*,\s*(?:\"(?P<x>\.\.|/|/\\\\|\\\\/|\\\\)\"|'(?P<y>/)')\s*\)",
    "rust": r"@v@\.contains\(\s*(?:\"(?P<x>\.\.|/|\\\\)\"|'(?P<y>/|\\\\)')\s*\)",
}
_OR = {"python": r"\s+or\s+"}
_FILTER_OIS = re.compile(r"^\s*(?P<v>\w+)\.setObjectInputFilter\(\s*ObjectInputFilter\.Config\.createFilter\(\s*"
                         r"\"(?P<f>[^\"\n]{1,400})\"\s*\)\s*\)\s*;\s*$")


_COMPARES_MAC = re.compile(r"(?:\bhmac\.(?:Equal|compare_digest)|\bMessageDigest\.isEqual|(?<![\w$.])(?:crypto\.)?"
                          r"timingSafeEqual)\(")
_NO_LITERAL = r"[^,()\"'\x60\n]{1,80}?"
_MAC_IN_LINE = (
    r"hmac\.new\(\s*(?P<k>" + _NO_LITERAL + r")\s*,\s*(?:msg\s*=\s*)?@v@\s*,\s*[\w.=\s]{1,80}\)\.(?:hex)?digest\(\)",
    r"hmac\.digest\(\s*(?P<k>" + _NO_LITERAL + r")\s*,\s*@v@\s*,\s*[^()\n]{1,80}\)",
    r"(?:crypto\.)?createHmac\(\s*[^,()\n]{1,80},\s*(?P<k>" + _NO_LITERAL + r")\s*\)\.update\(\s*@v@\s*\)\.digest\([^()\n]{0,20}\)",
)
# Helper bodies computing a keyed MAC of a parameter (@k@ key, @m@ message), per language.
_MAC_HELPER = {
    "go": (r"\bhmac\.New\(\s*[\w.]+\s*,\s*@k@\s*\)", r"\.Write\(\s*@m@\s*\)", r"\.Sum\("),
    "python": (r"\bhmac\.new\(\s*@k@\s*,\s*(?:msg\s*=\s*)?@m@\s*[,)]",),
    "typescript": (r"\bcreateHmac\([^,()\n]{1,80},\s*@k@\s*\)\.update\(\s*@m@\s*\)",),
    "java": (r"\bnew\s+SecretKeySpec\(\s*@k@\b", r"\.doFinal\(\s*@m@\s*\)"),
    "rust": (r"\bnew_from_slice\(\s*&?@k@\b", r"\.update\(\s*&?@m@\s*\)", r"\.(?:finalize|verify_slice)\("),
}


def _mac_verified(context: _Context, value: str, k: int) -> bool:
    """K8: line k is `if !<constant-time compare>(a, b) <exit>` where a or b is a keyed MAC of `value` (inline, or
    through a strictly resolved same-file helper), the key is not a literal, and the other operand is not itself a
    MAC. Known limit (skeptic L1, adversarial only): a key that is a function parameter is accepted, since verifier
    helpers legitimately take their key as an argument."""
    condition = _condition(context, k)
    if condition is None or not _output(context, k):
        return False
    parts = _disjoint_parts(context, k) or [condition]  # M1d/M7a: extra disjuncts only exit more often
    for part in parts:
        denied = re.fullmatch(r"\s*(?:!\s*|not\s+)(?P<x>.*?)\s*", part, re.S)
        m = _COMPARES_MAC.match(denied.group("x")) if denied else None
        if not m:
            continue
        x = denied.group("x")
        end = m.end() - 1 + _call_end(x[m.end() - 1:])
        if x[end:].strip():
            continue
        args = [a.strip() for a in _arguments(x[m.end() - 1:end])]
        # the expected tag must come from outside: a MAC compared with another MAC of the data is always equal
        if len(args) == 2 and any(_mac_of(context, a, value, k) and not _looks_mac(context, b, k)
                                  for a, b in (args, args[::-1])):
            return True
    return False


def _looks_mac(context: _Context, expression: str, k: int) -> bool:
    """`expression` is a MAC computation (inline or a same-file MAC helper over any argument), or a name bound to one
    in the function before line k."""
    names = re.findall(r"(?<![\w$.])[A-Za-z_]\w*", expression)
    if any(_mac_of(context, expression, n, k) for n in names) or re.search(r"\b(?:hmac\.(?:new|digest|New)|createHmac|"
                                                                        r"doFinal|new_from_slice)\b", expression):
        return True
    if re.fullmatch(r"[A-Za-z_]\w*", expression):
        start_index, _, _ = _scope(context, k)
        for j in range(start_index, k):
            m = _ASSIGNMENT.match(context.code[j])
            if m and m.group("t") == expression and _looks_mac(context, context.code[j][m.end():].strip().rstrip(";"), j):
                return True
    return False


def _mac_of(context: _Context, expression: str, value: str, k: int | None = None) -> bool:
    v = re.escape(value)
    if any(re.fullmatch(f.replace("@v@", v), expression) for f in _MAC_IN_LINE):
        return True
    call = re.fullmatch(r"(?:(?P<q>[a-z_]\w*)\.)?(?P<f>[A-Za-z_]\w*)(?P<a>\(.*\))", expression)
    models = _MAC_HELPER.get(context.language)
    if not call or not models or context.index is None or context.path not in context.index.files:
        return False
    code = context.code
    definitions = [(a, b) for n, a, b in context.index.functions(context.path) if n == call.group("f")]
    keys_extra = []
    if call.group("q"):
        # M7b: a Go method on the caller's own receiver (same name and type); its key may be a receiver field
        receiver = _receiver_go(context, k) if context.language == "go" and k is not None else None
        if receiver is None or receiver[0] != call.group("q"):
            return False
        definitions = [(a, b) for a, b in definitions if (_line_receiver(code[a]) or ("", ""))[1] == receiver[1]]
        if len(definitions) == 1:
            keys_extra = [re.escape(_line_receiver(code[definitions[0][0]])[0]) + r"\s*\.\s*[A-Za-z_]\w*"]
    elif context.language == "go":
        definitions = [(a, b) for a, b in definitions if _line_receiver(code[a]) is None]
    keys_extra += _environment_keys(context)  # P13 (cycle 8): a module key bound once from env
    if len(definitions) != 1:
        return False
    start_index, end = definitions[0]
    params = _parameters(context.language, code, start_index, call.group("f"))
    args = [a.strip() for a in _arguments(call.group("a"))]
    if len(args) != len(params) or value not in args:
        return False
    m = params[args.index(value)]
    body = "\n".join(_without_texts(l) for l in code[start_index + 1:end + 1])
    if any(_reassigns(l, p) for l in code[start_index + 1:end + 1] for p in params):
        return False
    for key, arg in [(re.escape(c), a) for c, a in zip(params, args)] + [(c, "") for c in keys_extra]:
        if key == re.escape(m) or re.search(r"[\"'\x60]", arg):
            continue
        if all(re.search(f.replace("@k@", key).replace("@m@", re.escape(m)), body) for f in models):
            return True
    return False


def _line_receiver(line: str) -> tuple[str, str] | None:
    """Go method header `func (r *T) name(`: (receiver name, type)."""
    m = re.match(r"\s*func\s*\(\s*(?P<r>\w+)\s+\*?(?P<t>\w+)\s*\)", line)
    return (m.group("r"), m.group("t")) if m else None


def _receiver_go(context: _Context, k: int) -> tuple[str, str] | None:
    start_index, _, own = _scope(context, k)
    return _line_receiver(context.code[start_index]) if own else None


_GADGETS = ("org.apache.commons.collections", "org.apache.commons.beanutils", "com.sun.", "sun.",
             "org.springframework.", "org.codehaus.groovy.", "com.mchange.", "org.hibernate.", "net.sf.json",
             "com.alibaba.fastjson", "org.apache.xalan", "javax.management.", "java.rmi.", "org.python.", "bsh.",
             "clojure.", "org.apache.commons.fileupload.", "org.jboss.", "org.mozilla.javascript.",
             "org.apache.myfaces.", "com.sun.syndication.", "com.rometools.", "com.vaadin.", "org.apache.wicket.",
             "org.apache.click.", "org.aspectj.", "com.fasterxml.jackson.databind.")
# A gadget deny-list is inherently incomplete: an explicitly allowed exotic gadget class stays an accepted residual risk.
_GADGETS_EXACT = frozenset(("java.net.URL",))  # URLDNS


def _narrow_rule(rule: str) -> bool:
    """One clause of an ObjectInputFilter before the final `!*`: a limit (`maxdepth=..`), a rejection (`!..`), a
    class name, a package pattern with at least 3 segments before the wildcard, or a basic java.lang/util/time/math
    package or class; never a known gadget prefix."""
    if not rule or rule.startswith("!") or re.fullmatch(r"max\w+=\d+", rule):
        return True
    if rule.startswith(_GADGETS) or rule in _GADGETS_EXACT or "/" in rule:
        return False
    basic = r"java\.(?:lang|util|time|math)"
    if re.fullmatch(basic + r"\.\*|" + basic + r"\.[A-Z][\w$]*", rule):
        return True
    package = re.fullmatch(r"(?P<p>[a-z_]\w*(?:\.[a-z_]\w*)*)\.\*\*?", rule)
    if package:
        return package.group("p").count(".") >= 2
    return re.fullmatch(r"[a-z_]\w*(?:\.[a-z_]\w*)+\.[A-Z][\w$]*", rule) is not None


def _shadowed(context: _Context, name: str, k: int) -> bool:
    """`name` is declared as a local or a parameter of the function enclosing line k (it shadows the field)."""
    start_index, _, own = _scope(context, k)
    if not own:
        return True
    declaration = re.compile(r"(?<![\w.$])[A-Za-z_][\w.]*(?:<[^<>\n]{0,80}>)?(?:\[\])?\s+" + re.escape(name) + r"\s*[,);=:]")
    return any(declaration.search(_without_texts(l)) for l in context.code[start_index:k + 1])


def _constant_filter(code: list[str], name: str) -> str | None:
    """K7: the folded pattern of `static final .. NOME = ObjectInputFilter.Config.createFilter("a" + "b" ..);`, a
    field bound once whose initializer concatenates only string literals."""
    n = re.escape(name)
    definitions = [k for k, line in enumerate(code) if re.search(r"(?<![\w.$])" + n + r"\s*=(?!=)", _without_texts(line))]
    if len(definitions) != 1:
        return None
    k = definitions[0]
    text = " ".join(line.strip() for line in code[k:k + 6])
    m = re.match(r"(?:(?:private|public|protected|static|final)\s+){2,4}(?:ObjectInputFilter|var)\s+" + n
                 + r"\s*=\s*ObjectInputFilter\.Config\.createFilter\(\s*(?P<l>\"[^\"\n]{0,400}\"(?:\s*\+\s*\"[^\"\n]{0,400}\"){0,20})"
                 r"\s*\)\s*;", text)
    if not m or not re.search(r"\bstatic\b", text[:m.start("l")]) or not re.search(r"\bfinal\b", text[:m.start("l")]):
        return None
    return "".join(re.findall(r"\"([^\"\n]*)\"", m.group("l")))


def _condition(context: _Context, k: int) -> str | None:
    """Text of the condition of the `if` at line k (comments blanked, strings kept), or None."""
    line, stripped = context.code[k], _without_texts(context.code[k])
    if not _IF_SIMPLE.match(line):
        return None
    body = _body_in_line(stripped, context.language == "python")
    if body is None:
        return None
    head = line[:len(stripped) - len(body)].rstrip()
    m = re.match(r"\s*if\s*\((?P<c>.*)\)\s*\{?$", head) or re.match(r"\s*if\s+(?P<c>.*?)\s*[:{]?$", head)
    return m.group("c") if m else None


def _lens_guard(context: _Context, value: str, k: int, last_assignment: int | None) -> bool:
    """Lens-specific top-level guards whose meaning is fixed: path containment after normalization, a rejection
    list of traversal characters, and a deny-by-default ObjectInputStream filter set before reading."""
    lang, lens_id, v = context.language, context.lens.id, re.escape(value)
    if lens_id == "desserializacao" and _mac_verified(context, value, k):
        return True
    if lens_id == "desserializacao" and _mac_before(context, value, k, last_assignment):  # D1a/P13 (cycle 8)
        return True
    if lens_id == "desserializacao" and lang == "java":
        m = _FILTER_OIS.match(context.code[k])
        pattern_filter = m.group("f") if m and m.group("v") == value else None
        if pattern_filter is None:
            c = re.match(r"\s*(?P<v>\w+)\.setObjectInputFilter\(\s*(?P<n>[A-Z_][A-Z0-9_]*)\s*\)\s*;\s*$", context.code[k])
            pattern_filter = _constant_filter(context.code, c.group("n")) if c and c.group("v") == value \
                and not _shadowed(context, c.group("n"), k) else None
        rules = [r.strip() for r in pattern_filter.split(";")] if pattern_filter else []
        return bool(rules) and rules[-1] == "!*" and "*" not in rules and all(map(_narrow_rule, rules[:-1]))
    if lens_id != "caminho" or lang not in _NORMALIZES:
        return False
    condition = _condition(context, k)
    if condition is None or not _output(context, k):
        return False
    condition = condition.strip()
    if condition.startswith("(") and condition.endswith(")") and lang not in ("java", "typescript"):
        condition = condition[1:-1].strip()
    if _CONJUNCTION.search(_without_texts(condition)):
        return _root_or_contained(context, value, condition, last_assignment)
    if _contained(context, value, condition, last_assignment):
        return True
    parts = _disjoint(condition, lang)
    if all(not _ASSIGNS_IN.search(_without_texts(part)) for part in parts):
        # extra disjuncts never weaken an exit guard (none of them assigns anything)
        if any(_contained(context, value, part, last_assignment) for part in parts) \
                or _relative(context, value, parts, k, last_assignment):
            return True
    if len(parts) < 2:
        return False
    pattern, seen = re.compile(_REJECTS[lang].replace("@v@", v)), set()
    for part in parts:
        m = pattern.fullmatch(part)
        if not m:
            return False
        x = m.groupdict().get("x") or m.groupdict().get("y")
        seen.update(("/" if "/" in x else x,) if x else ("abs",))
    return ".." in seen and bool(seen & {"/", "abs"})


_ASSIGNS_IN = re.compile(r"(?<![=!<>])=(?![=>])|:=|\+\+|--|\+=|-=")


def _disjoint(condition: str, lang: str) -> list[str]:
    """Top-level `||` / `or` operands of a condition (parentheses and string literals respected)."""
    stripped, parts, level, start, k = _without_texts(condition), [], 0, 0, 0
    while k < len(stripped):
        c = stripped[k]
        if c in "([{":
            level += 1
        elif c in ")]}":
            level -= 1
        elif level == 0 and stripped.startswith("||", k):
            parts.append(condition[start:k])
            start = k = k + 2
            continue
        elif level == 0 and lang == "python" and re.match(r"\sor\s", stripped[k:k + 4]):
            parts.append(condition[start:k])
            start = k = k + 4
            continue
        k += 1
    return [x.strip() for x in parts + [condition[start:]] if x.strip()]


def _normalized(context: _Context, last_assignment: int | None) -> bool:
    if last_assignment is None:
        return False
    logic = context.logical[last_assignment][0]
    if _NORMALIZES[context.language].search(logic):
        return True
    m = re.search(r"=\s*(?:await\s+)?(?P<f>resolve|normalize)\(", logic) if context.language == "typescript" else None
    return bool(m) and _imported_from_path(context, m.group("f"))


def _contained(context: _Context, value: str, condition: str, last_assignment: int | None) -> bool:
    """One negated containment check of the normalized value (string prefixes must end with a separator), or the
    Python `os.path.commonpath([v, B]) != B` component-wise form against a constant base."""
    lang, v = context.language, re.escape(value)
    if lang == "python":
        m = re.fullmatch(r"os\.path\.commonpath\(\s*[\[(]\s*(?:" + v + r"\s*,\s*(?P<a>[\w.]+)|(?P<b>[\w.]+)\s*,\s*" + v
                         + r")\s*[\])]\s*\)\s*!=\s*(?P<c>[\w.]+)", condition)
        if m:
            base = m.group("a") or m.group("b")
            return base == m.group("c") and _constant_base(context, base) and _normalized(context, last_assignment)
    shape, textual = _CONTAINED[lang]
    contained = re.fullmatch(shape.replace("@v@", v), condition)
    if not (contained and _arguments("(" + contained.group("a") + ")")[0] == contained.group("a")):
        return False
    canonical = "c" in contained.groupdict() and bool(contained.group("c"))
    normalized = canonical or bool(contained.groupdict().get("n")) or _normalized(context, last_assignment)
    if textual is None:  # java: String unless the value is a Path; python: str.startswith vs Path
        textual = canonical or (lang == "java" and last_assignment is not None and (
            ".getCanonicalPath()" in context.logical[last_assignment][0]
            # integration (x2 java-string-startswith): a String value (`String p = ...toString()`) has a
            # character-prefix startsWith, so "/srv/files2" passes a "/srv/files" check
            or re.search(r"\bString\s+" + v + r"\s*=|\.toString\(\)\s*;?\s*$", context.logical[last_assignment][0]))) \
            or (lang == "python" and contained.group("m") == "startswith")
    return normalized and (not textual or bool(_SEPARATOR.search(contained.group("a")))) \
        and _contained_base_ok(context, contained.group("a"), last_assignment)


# integration round 5 (skeptic Fix 1): the prefix argument of a containment check must be a trusted base
_CONTAINED_SUFFIX = re.compile(
    r"(?:\s*\+\s*(?:File\.separator|os\.sep|path\.sep|string\(\s*(?:os|filepath)\.(?:PathSeparator|Separator)\s*\)"
    r"|\"/\"|'/'|`/`)|\s*\.\s*(?:toString|getCanonicalPath|getCanonicalFile|toRealPath|normalize|toAbsolutePath|"
    r"as_path|canonicalize|resolve|absolute)\(\s*\)(?:\?|\.unwrap\(\))?)$")
_CONTAINED_WRAPPER = re.compile(
    r"(?:os\.path\.(?:realpath|abspath|normpath)|(?:filepath|path)\.(?:Clean|resolve|normalize)|Paths\.get|Path\.of|"
    r"(?:pathlib\.)?Path|(?:std::path::)?(?:Path::new|PathBuf::from)|(?:std::)?fs::canonicalize|fs\.realpathSync|str)"
    r"\(\s*&?(?P<b>[^(),]+?)\s*\)(?:\?|\.ok\(\)\?|\.unwrap\(\))?")
_CONTAINED_RECEIVER = re.compile(
    r"(?:(?:Paths\.get|Path\.of|(?:std::path::)?(?:Path::new|PathBuf::from)|(?:pathlib\.)?Path)\(\s*&?(?P<w>[\w.]+)\s*\)"
    r"|(?<![\w.$:])(?P<r>[A-Za-z_][\w]*(?:\.[A-Za-z_]\w*)*))\s*\.\s*(?:join|resolve)\(")


def _contained_base_raw(a: str) -> str:
    """The base expression of a prefix argument: separators, canonicalizing suffixes and path wrappers removed."""
    b = a.strip()
    for _ in range(6):
        previous = b
        b = _CONTAINED_SUFFIX.sub("", b.strip()).strip().lstrip("&").strip()
        m = _CONTAINED_WRAPPER.fullmatch(b)
        if m:
            b = m.group("b").strip()
        if b == previous:
            break
    return b


def _contained_bases_of_join(context: _Context, last_assignment: int | None) -> set:
    """Base expressions joined on the value's binding line (one hop through a plain name bound just before)."""
    if last_assignment is None:
        return set()
    lines = [last_assignment]
    text = context.logical[last_assignment][0]
    rhs = text[text.find("=") + 1:] if "=" in text else text
    start_index, _, own = _scope(context, last_assignment)
    if own:
        for w in set(re.findall(r"(?<![\w.$])([a-z_]\w*)(?![\w$(])", _without_texts(rhs))):
            k = _last_assignment(context, w, start_index, last_assignment)
            if k is not None and k != last_assignment:
                lines.append(k)
    bases = set()
    for k in lines:
        t = context.logical[k][0]
        bases.update(_BASE_OF_JOIN.findall(t))
        for m in _CONTAINED_RECEIVER.finditer(t):
            r = m.group("w") or m.group("r")
            if r not in ("os.path", "path", "filepath", "path.posix", "std::path", "fs"):
                bases.add(r)
    return {b.lstrip("&").strip() for b in bases}


def _contained_base_ok(context: _Context, a: str, last_assignment: int | None, local: bool = True) -> bool:
    b = _contained_base_raw(a)
    if local and last_assignment is not None and re.fullmatch(r"[A-Za-z_]\w*", b):
        # a local bound once at top level before the join to a trusted base (`base = DESTINO.getCanonicalPath()`,
        # `let root = fs::canonicalize(DATA_ROOT)?`)
        start_index, _, own = _scope(context, last_assignment)
        k = _last_assignment(context, b, start_index, last_assignment) if own else None
        if k is not None and k != last_assignment and _at_top(context, k, last_assignment):
            m = re.match(r"\s*(?:(?:let|const|var|final|String|File|Path|auto)\s+)?(?:mut\s+)?" + re.escape(b)
                         + r"\s*(?::\s*[^=\n]{1,40}?)?\s*:?=\s*(?P<e>.+?)\s*;?\s*$", context.logical[k][0])
            if m and _contained_base_ok(context, m.group("e"), last_assignment, False):
                return True
    lit = re.fullmatch(r"\"([^\"\n]*)\"|'([^'\n]*)'", b)
    if lit:
        return bool((lit.group(1) or lit.group(2) or "").strip("/\\. "))  # never the root ("/") or ""
    if not re.fullmatch(r"(?:(?:self|this)\.)?[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*", b):
        return False
    if b in _contained_bases_of_join(context, last_assignment):
        return True
    k = last_assignment if last_assignment is not None else 0
    return (_constant_base(context, b) or _config_base(context, b) or _c8_field(context, b, k)
            or _local_constant(context, b))


_DIFFERENT = {
    "java": r"!\s*@v@\.equals\(\s*(?P<b>[\w.]+)\s*\)|!\s*(?P<b2>[\w.]+)\.equals\(\s*@v@\s*\)",
    "typescript": r"@v@\s*!==?\s*(?P<b>[\w.$]+)|(?P<b2>[\w.$]+)\s*!==?\s*@v@",
    "python": r"@v@\s*!=\s*(?P<b>[\w.]+)|(?P<b2>[\w.]+)\s*!=\s*@v@",
    "go": r"@v@\s*!=\s*(?P<b>[\w.]+)|(?P<b2>[\w.]+)\s*!=\s*@v@",
    "rust": r"@v@\s*!=\s*(?P<b>[\w.&]+)|(?P<b2>[\w.&]+)\s*!=\s*@v@",
}


def _root_or_contained(context: _Context, value: str, condition: str, last_assignment: int | None) -> bool:
    """`v != B && <negated containment of v in B>`: the only extra value admitted is the root itself."""
    lang = context.language
    stripped = _without_texts(condition)
    parts = [condition[m.start():m.end()] for m in re.finditer(r"[^&]+(?:&(?!&)[^&]*)*", stripped.replace(" and ", " && "))]
    parts = [x.strip() for x in re.split(r"&&|\sand\s", condition)]
    if len(parts) != 2 or any(_ASSIGNS_IN.search(_without_texts(x).replace("!==", "").replace("!=", "")) for x in parts):
        return False
    different = re.compile(_DIFFERENT[lang].replace("@v@", re.escape(value)))
    for equal, containment in (parts, parts[::-1]):
        m = different.fullmatch(equal)
        if not m or not _contained(context, value, containment, last_assignment):
            continue
        base = m.group("b") or m.group("b2")
        argument = re.search(r"\((?P<a>.*)\)\s*$", containment)
        if base and argument and _constant_base(context, base.lstrip("&")) and re.match(
                re.escape(base) + r"(?![\w$.])", argument.group("a").strip().lstrip("&")):
            return True
    return False


def _constant_base(context: _Context, name: str) -> bool:
    """A string literal, or a name bound exactly once in the file, outside any function, and never rebound as an
    attribute anywhere."""
    if re.fullmatch(r"\"[^\"\n]*\"|'[^'\n]*'", name):
        return True
    if not re.fullmatch(r"[A-Za-z_][\w]*", name):
        return False
    context = _file_context(context)  # M1a: a helper summary sees the whole file for this fact
    code = context.code
    bindings = _c8_bindings(context, name)  # cycle 8: memoized per file view
    if len(bindings) != 1 or context._key("funcao", bindings[0])[0] == "funcao":
        return False
    if re.search(r"\bmut\b|\bvar\b|\blet\b", _without_texts(code[bindings[0]])) and context.language in ("rust", "typescript"):
        return False  # M1c: keywords read with string literals blanked ("/var/data" is not `var`)
    if context.language == "java" and not re.search(r"\bfinal\b", code[bindings[0]]):
        return False
    return context.index is None or not context.index.attribute_rebound(name)


_RELATIVE = {
    "python": (r"(?P<r>\w+)\.startswith\(\s*[\"']\.\.[\"']\s*\)",
               r"^\s*@r@\s*=\s*os\.path\.relpath\(\s*@v@\s*,\s*(?P<b>[\w.]+)\s*\)\s*$"),
    "typescript": (r"(?P<r>[\w$]+)\.startsWith\(\s*[\"']\.\.[\"']\s*\)",
                   r"^\s*(?:const|let|var)?\s*@r@\s*=\s*(?P<q>path\.)?relative\(\s*(?P<b>[\w.$]+)\s*,\s*@v@\s*\)\s*;?\s*$"),
    "go": (r"strings\.HasPrefix\(\s*(?P<r>\w+)\s*,\s*\"\.\.\"\s*\)",
           r"^\s*@r@\s*,\s*(?P<e>\w+)\s*:?=\s*filepath\.Rel\(\s*(?P<b>[\w.]+)\s*,\s*@v@\s*\)\s*$"),
}


def _relative(context: _Context, value: str, parts: list[str], k: int, last_assignment: int | None) -> bool:
    """`r = relative(B, v)` bound once after v's last (normalizing) assignment, and a guard exiting when r starts
    with ".." (TS: also when r is absolute; Go: also when Rel failed). Credit goes to v."""
    lang = context.language
    if lang not in _RELATIVE or not _normalized(context, last_assignment):
        return False
    prefix, binding = _RELATIVE[lang]
    start_index, _, own = _scope(context, k)
    if not own:
        return False
    for part in parts:
        m = re.fullmatch(prefix, part)
        if not m:
            continue
        r = m.group("r")
        bindings = [j for j in range(start_index, k) if _reassigns(context.code[j], r)]
        if len(bindings) != 1 or bindings[0] <= last_assignment or not _at_top(context, bindings[0], k):
            continue
        b = re.match(binding.replace("@r@", re.escape(r)).replace("@v@", re.escape(value)),
                     context.logical[bindings[0]][0])
        if not b or not _constant_base(context, b.group("b")):
            continue
        others = [x for x in parts if x is not part]
        if lang == "typescript":
            if not b.group("q") and not _imported_from_path(context, "relative"):
                continue
            absolute = re.compile(r"(?P<q>path\.)?isAbsolute\(\s*" + re.escape(r) + r"\s*\)")
            if not any((a := absolute.fullmatch(x)) and (a.group("q") or _imported_from_path(context, "isAbsolute"))
                       for x in others):
                continue
        if lang == "go" and not any(re.fullmatch(re.escape(b.group("e")) + r"\s*!=\s*nil", x) for x in others):
            continue
        return True
    return False


def _file_context(context: _Context) -> _Context:
    """M1a: the whole-file view of a helper-body context (summaries see only the body), for file-level facts."""
    project_index, c = context.index, context.path
    if project_index is None or c not in project_index.files or project_index.code(c) is context.code:
        return context
    key = ("arquivo_ctx", c, context.lens.id if context.lens is not None else None)
    if key not in project_index._summaries:
        lines = project_index.files[c][1]
        project_index._summaries[key] = _Context(context.language, lines, [_logic(lines, i) for i in range(len(lines))],
                                        "\n".join(lines), context.lens, project_index, project_index.code(c), c)
    return project_index._summaries[key]


def _imported_from_path(context: _Context, name: str) -> bool:
    """TS: `name` is a named import from "path"/"node:path" and no local definition shadows it."""
    context = _file_context(context)
    n = re.escape(name)
    imported = any(re.match(r"\s*import\s*\{[^}]*(?<![\w$])" + n + r"(?![\w$])(?!\s+as\b)[^}]*\}\s*from\s*[\"'](?:node:)?path[\"']",
                             line) for line in context.lines)
    shadow = any(re.search(r"\b(?:function|const|let|var|class)\s+" + n + r"\b", line) for line in context.code)
    return imported and not shadow


def _fixed(context: _Context, value: str, i: int) -> bool:
    """The last assignment of `value` (dominating line i) takes it only from a literal constant collection."""
    start_index, _, own = _scope(context, i)
    if not own:
        return False
    k = _last_assignment(context, value, start_index, i)
    if k is None or not _at_top(context, k, i):
        return False
    lists = _lists_visible(context, i)
    v, line = re.escape(value), context.code[k]
    line_patterns = (
        r"(?<![\w.$])" + v + r"\s*(?::\s*[^=\n]{1,40})?:?=\s*" + _LIST
        + r"(?:\[[^\]\n]{1,80}\]|\.get\(\s*(?:[^,()\n]|\([^()\n]{0,80}\)){1,120}\)"
          r"|\.getOrDefault\(\s*(?:[^,()\n]|\([^()\n]{0,80}\)){1,120},\s*\"[^\"\n]{0,80}\"\s*\))"
          r"\s*;?\s*$",
        r"^\s*for\s+(?:\w+\s*,\s*)?" + v + r"(?:\s*,\s*\w+)?\s+in\s+(?:sorted\(\s*)?" + _LIST + r"\s*\)?\s*:",
        r"^\s*for\s*\(\s*(?:const|let|var)\s+" + v + r"\s+of\s+" + _LIST + r"\s*\)",
        r"^\s*for\s+(?:_|\w+)\s*,\s*" + v + r"\s*:=\s*range\s+" + _LIST + r"\s*\{",
        r"^\s*for\s+" + v + r"\s*(?:,\s*\w+)?\s*:=\s*range\s+" + _LIST + r"\s*\{",
        r"^\s*for\s+&?" + v + r"\s+in\s+&?" + _LIST + r"(?:\.iter\(\))?\s*\{",
        r"^\s*for\s*\(\s*(?:final\s+)?\w+\s+" + v + r"\s*:\s*" + _LIST + r"\s*\)",
    )
    # K11: an inline literal collection iterated in place is an allowlist too
    inline_pattern = (r"(?:" + lists + r"|\[\]string\s*\{\s*" + _LITERALS + r"\}|&?\[\s*" + _LITERALS + r"\]|\(\s*" + _LITERALS
                + r"\)|\{\s*" + _LITERALS + r"\})")
    if any(re.search(f.replace(_LIST, inline_pattern), line) for f in line_patterns):
        return True
    text = "\n".join(context.code[k:i])
    in_block = (
        r"(?<![\w.$])" + v + r"\s*,\s*(?P<ok>\w+)\s*:?=\s*" + _LIST + r"\[[^\]\n]{1,80}\]\s*\n\s*if\s+!\s*(?P=ok)\s*\{"
        r"\s*\n?\s*(?:return\b|panic\()",
        r"(?<![\w.$])" + v + r"\s*=\s*switch\s*\([^)\n]{1,80}\)\s*\{\s*(?:case\s+[^\n;]{1,80}->\s*\"[^\"\n]{0,80}\"\s*;\s*)"
        r"{1,50}default\s*->\s*throw\b",
        r"\blet\s+" + v + r"\s*=\s*match\s+[^{\n]{1,80}\{\s*(?:[^\n]{1,80}=>\s*\"[^\"\n]{0,80}\"\s*,\s*){1,50}"
        r"_\s*=>\s*(?:return\b|bail!|panic!|Err\(|unreachable!)",
    )
    for f in in_block:
        m = re.search(f.replace(_LIST, lists), text)
        if m and m.start() < len(line):
            return True
    return False


def _allowlist(context: _Context, value: str, i: int) -> bool:
    return _guarded(context, value, i) or _fixed(context, value, i)


def _from_helper(context: _Context, value: str, i: int) -> bool:
    """`value` was last assigned (dominating line i) from a local helper whose every returned value is checked."""
    start_index, _, own = _scope(context, i)
    if not own or context.index is None:
        return False
    k = _last_assignment(context, value, start_index, i)
    if k is None or not _at_top(context, k, i):
        return False
    m = _ASSIGNMENT.match(context.code[k])
    if not m or m.group("t") != value:
        return False
    rest = context.code[k][m.end():]
    # `x = c ? h(a) : null` / `x = h(a) if c else None`: an assignment from h(a) once the sentinel is excluded
    ternary = (re.match(r"\s*[^?:\n]{1,200}\?\s*(?P<f>[^?:\n]+?)\s*:\s*(?:null|undefined|nil)\s*;?\s*$", rest)
                or re.match(r"\s*(?P<f>[^\n]+?)\s+if\s+[^\n]{1,200}?\s+else\s+None\s*$", rest))
    if ternary:
        if not _sentinel_excluded(context, value, k, i):
            return False
        rest = " " * ternary.start("f") + ternary.group("f")
    call = _CALL_RHS.match(rest)
    if not call:
        return False
    text = rest[call.start("f"):]
    end = _call_end(text)
    if not _REST_CALL.match(text[end:]):
        return False
    summary = context.index.summary(context.lens, context.language, call.group("f"), context.path,
                                    call.group("q"), k, _awaited(rest, call.start("q"), call.start("f") + end))
    if not summary.returns_value:
        # M4a: `a, b = h(..)` where every return of h is a tuple whose first element is checked: credit `a` only
        tuple_value = re.match(r"\s*(?:(?:let|const|var)\s+)?[\(\[]?\s*" + re.escape(value) + r"\s*,", context.code[k])
        return bool(summary.first and tuple_value and not ternary)
    if summary.sentinel and not ternary:
        ok = re.match(r"\s*(?:(?:let|const|var)\s+)?\(?\s*" + re.escape(value) + r"\s*,\s*(?P<ok>\w+)", context.code[k])
        if ok and ok.group("ok") != "_":
            return _sentinel_excluded(context, ok.group("ok"), k, i)
        return not ok and _sentinel_excluded(context, value, k, i)
    return True


_FIELD_SECRET = re.compile(r"(?i)\bself\.\w*(?:pass(?:wd|word)?|senha|secret|segredo|key|token|credential|cred|private|auth)\w*\b")


def _debug_redacted(context: _Context, i: int) -> bool:
    """K13: line i only `{:?}`-formats one value whose type T is known (`let x = T::new/T::from_*(..)` / `T {..}`)
    and T has exactly one hand-written `impl Debug for T` in the analysed files that never reads a secret-named
    field (a literal stands in for it), with no `derive(.. Debug ..)` on T."""
    line = context.code[i]
    m = re.search(r"!\(\s*\"[^\"\n]{0,200}\"\s*,\s*&?(?P<x>[a-z_]\w*)\s*\)\s*;?\s*$", line)
    if not m or context.index is None or len(re.findall(r"\{[^{}\n]{0,20}\}", line)) != 1:
        return False
    start_index, _, own = _scope(context, i)
    k = _last_assignment(context, m.group("x"), start_index, i) if own else None
    kind = re.match(r"\s*let\s+(?:mut\s+)?" + re.escape(m.group("x")) + r"\s*(?::\s*(?P<a>[A-Z]\w*)\s*)?=\s*(?P<t>[A-Z]\w*)"
                    r"(?:::(?:new|from_\w+|default|load\w*)\(|\s*\{)", context.code[k]) if k is not None else None
    if not kind or (kind.group("a") and kind.group("a") != kind.group("t")) or not _at_top(context, k, i):
        return False
    t = re.escape(kind.group("t"))
    impls, derived = [], False
    for c in context.index.files:
        if context.index.files[c][0] != "rust":
            continue
        code = context.index.code(c)
        for j, l in enumerate(code):
            if re.match(r"\s*impl(?:<[^>\n]{0,80}>)?\s+(?:(?:std::)?fmt::)?Debug\s+for\s+" + t + r"\b", l):
                impls.append((code, j))
            if re.match(r"\s*(?:pub(?:\([^)\n]{0,40}\))?\s+)?(?:struct|enum)\s+" + t + r"\b", l):
                attributes = []
                for a in range(j - 1, max(-1, j - 12), -1):
                    if not code[a].strip().startswith("#["):
                        break
                    attributes.append(code[a])
                derived = derived or any(re.search(r"\bderive\([^)]*\bDebug\b", a) for a in attributes)
    if derived or len(impls) != 1:
        return False
    code, j = impls[0]
    level, end = 0, None
    for f in range(j, min(len(code), j + 200)):
        stripped = _without_texts(code[f])
        level += stripped.count("{") - stripped.count("}")
        if f > j and level <= 0 or (f == j and "{" in stripped and level == 0):
            end = f
            break
    if end is None:
        return False
    return not any(_FIELD_SECRET.search(_without_texts(l)) for l in code[j:end + 1])


_NOT_SHELL = frozenset(("execFile", "execFileSync", "spawn", "spawnSync"))
_SHELL_TS = frozenset(("exec", "execSync"))
_PROGRAM_SHELL = re.compile(r"(?:/bin/)?(?:sh|bash|zsh|dash|ksh|fish|cmd|cmd\.exe|powershell|pwsh)")


def _validated_argv(context: _Context, i: int) -> bool:
    """K10: line i imports child_process non-shell APIs (`execFile`/`spawn`, also through `promisify(..)` aliases) and
    every call of them in the file runs a literal non-shell program with an argv literal whose dynamic elements are
    checked, behind a literal prefix that does not start with `-`, or numeric. Shell APIs used at all: no credit."""
    code = context.code
    m = (re.match(r"\s*import\s*\{(?P<n>[^}\n]*)\}\s*from\s*[\"'](?:node:)?child_process[\"']\s*;?\s*$", code[i])
         or re.match(r"\s*(?:const|let|var)\s*\{(?P<n>[^}\n]*)\}\s*=\s*require\(\s*[\"'](?:node:)?child_process[\"']\s*\)"
                     r"\s*;?\s*$", code[i]))
    if not m:
        return False
    names = {}
    for part in m.group("n").split(","):
        p = re.fullmatch(r"\s*(?P<o>\w+)(?:\s*(?:as|:)\s*(?P<a>\w+))?\s*", part)
        if not p:
            if part.strip():
                return False
            continue
        if p.group("o") not in _NOT_SHELL | _SHELL_TS:
            return False
        names[p.group("a") or p.group("o")] = p.group("o") in _NOT_SHELL
    callables, aliases = {n for n, safe in names.items() if safe}, {}
    for k, line in enumerate(code):
        a = re.match(r"\s*(?:const|let|var)\s+(?P<a>\w+)\s*=\s*(?:util\.)?promisify\(\s*(?P<f>\w+)\s*\)\s*;?\s*$", line)
        if a and a.group("f") in names:
            if not names[a.group("f")]:
                return False  # an alias of a shell API stays a hard sink
            aliases[a.group("a")] = k
    callables |= set(aliases)
    shell = [n for n, safe in names.items() if not safe]
    ref = re.compile(r"(?<![\w$.])(" + "|".join(map(re.escape, sorted(callables | set(shell)))) + r")(?![\w$])") \
        if callables or shell else None
    calls = 0
    for j, line in enumerate(code):
        if j == i or ref is None:
            continue
        blind = _blind(line)
        for r in ref.finditer(blind):
            if aliases.get(r.group(1)) == j and re.match(r"\s*(?:const|let|var)\s+" + r.group(1) + r"\b", line):
                continue
            if r.group(1) not in callables:
                if re.search(r"\(\s*" + r.group(1) + r"\s*\)", blind[:r.end() + 2]) and aliases:
                    continue  # `promisify(exec)` was rejected above; `promisify(execFile)` is the alias itself
                return False
            if re.search(r"promisify\(\s*$", blind[:r.start()]):
                continue
            if not blind[r.end():].lstrip().startswith("(") or not _argv_ok(context, line, r.end(), j):
                return False
            calls += 1
    return calls > 0


def _alias_not_shell(code: list[str], name: str) -> bool:
    """Every definition of alias `name` in this file binds a non-shell child_process API."""
    definitions = [re.match(r"\s*(?:export\s+)?(?:const|let|var)\s+" + re.escape(name) + r"\s*(?::[^=\n]{1,80})?=\s*(?:(?:util\.)?"
                           r"promisify\(\s*)?(?:[\w$]+\.)?(?P<f>\w+)", l) for l in code]
    definitions = [d for d in definitions if d]
    return bool(definitions) and all(d.group("f") in _NOT_SHELL for d in definitions)


_CALL_EXEC = re.compile(
    r"\s*(?:(?:const|let|var)\s+(?:[\w$]+|\{[\w$\s,:]{1,200}\}|\[[\w$\s,]{1,200}\])\s*(?::[^=\n]{1,60})?=\s*"
    r"|return\s+)?(?:await\s+)?(?P<f>[A-Za-z_$][\w$]*)\s*\(")


def _call_argv_ok(context: _Context, i: int) -> bool:
    """K10: line i is one call statement of a non-shell alias or imported non-shell API with a validated argv."""
    line = context.code[i]
    # M10b-5b: the left side (a name or a `{..}` / `[..]` destructuring pattern) has no bearing on argv safety
    m = _CALL_EXEC.match(line)
    if not m:
        return False
    f = m.group("f")
    imported = any(re.match(r"\s*import\s*\{[^}\n]*\b" + re.escape(f) + r"\b[^}\n]*\}\s*from\s*[\"'](?:node:)?child_process[\"']", l)
                    for l in context.code) and f in _NOT_SHELL
    if not (imported or _alias_not_shell(context.code, f)):
        return False
    blind = _blind(line)
    opens = m.end() - 1
    if not re.fullmatch(r"\s*;?\s*", blind[opens + _call_end(blind[opens:]):]):
        return False
    return _argv_ok(context, line, m.start("f") + len(f), i)


def _argv_ok(context: _Context, line: str, start: int, j: int) -> bool:
    blind = _blind(line)
    opens = start + blind[start:].find("(")
    end = opens + _call_end(blind[opens:])
    positions, k = [], opens + 1
    for part in _arguments(blind[opens:end]):
        positions.append((k, k + len(part)))
        k += len(part) + 1
    args = [line[a:b].strip() for a, b in positions]
    program = re.fullmatch(r"[\"'](?P<p>[\w./-]{1,80})[\"']", args[0]) if args else None
    if not program or _PROGRAM_SHELL.fullmatch(program.group("p").rsplit("/", 1)[-1]):
        return False
    if len(args) == 1:
        return True
    argv = args[1]
    if re.fullmatch(r"[A-Za-z_$][\w$]*", argv):
        argv = _constant_argv(context, argv, j) or ""  # M10: a const array bound once, used only here
    sequence = re.fullmatch(r"\[(?P<x>.*)\]", argv, re.S)
    if not sequence or (len(args) > 2 and re.search(r"\bshell\b", args[2])):
        return False
    elements = [e.strip() for e in _arguments("(" + sequence.group("x") + ")") if e.strip()]
    return all(_argv_element(context, e, j, elements[k - 1] if k else "") for k, e in enumerate(elements))


def _constant_argv(context: _Context, name: str, j: int) -> str | None:
    """M10: the array literal of `const nome = [..]`, bound once in the function of line j before it, when every
    other occurrence of `name` is the argv argument at line j (never mutated, aliased or passed elsewhere)."""
    start_index, end, own = _scope(context, j)
    if not own:
        return None
    ref = re.compile(r"(?<![\w$.])" + re.escape(name) + r"(?![\w$])")
    uses = [k for k in range(start_index, end + 1) if ref.search(_without_texts(context.code[k]))]
    definition = [k for k in uses if re.match(r"\s*const\s+" + re.escape(name) + r"\s*(?::[^=\n]{1,40})?=\s*\[", context.code[k])]
    if len(definition) != 1 or sorted(uses) != sorted(definition + [j]) or definition[0] >= j:
        return None
    if len(ref.findall(_without_texts(context.code[j]))) != 1 or not _at_top(context, definition[0], j):
        return None
    text = _statement(context.lines, definition[0])
    m = re.match(r"\s*const\s+" + re.escape(name) + r"\s*(?::[^=\n]{1,40})?=\s*", text)
    rest = text[m.end():].rstrip().rstrip(";").rstrip()
    if not rest.startswith("[") or _end_grouping(_blind(rest)) != len(rest):
        return None
    return rest


def _end_grouping(text: str) -> int:
    """Index just after the bracket group that opens at texto[0] (`[`, `{` or `(`), counting all three kinds."""
    level = 0
    for k, c in enumerate(text):
        if c in "([{":
            level += 1
        elif c in ")]}":
            level -= 1
            if level == 0:
                return k + 1
    return len(text) + 1


def _numeric_ts(context: _Context, e: str, j: int, level: int = 0) -> bool:
    """M10b-2: an expression that always yields a number whatever its arguments: a numeric literal, `Number(..)`,
    `parseInt(..)`, `parseFloat(..)`, `X || n` / `X ?? n` of such forms, `Math.min/max/abs(..)` of such forms, a
    module const bound to a numeric literal, or a const / options field (M10b-1) resolved to such a form."""
    e = _without_parentheses(e)
    if level > 6 or not e:
        return False
    if re.fullmatch(r"\d{1,15}(?:\.\d{1,15})?", e):
        return True
    parts = _disjoint_ts(e)
    if len(parts) > 1:
        return all(_numeric_ts(context, x, j, level + 1) for x in parts)
    blind = _blind(e)
    if re.match(r"(?:Number|parseInt|parseFloat)\s*\(", e) and _call_end(blind) == len(e):
        return True
    m = re.match(r"Math\.(?:min|max|abs)\s*\(", e)
    if m and _call_end(blind) == len(e):
        args = _arguments(e[m.end() - 1:])
        return bool(args) and all(_numeric_ts(context, x, j, level + 1) for x in args)
    return any(_numeric_ts(context, x, k, level + 1) for x, k in _resolved(context, e, j)) and all(
        _numeric_ts(context, x, k, level + 1) for x, k in _resolved(context, e, j))


def _nonnegative(context: _Context, e: str, j: int, level: int = 0) -> bool:
    """A numeric form proven never negative: a non-negative literal, `Math.abs(..)`, `Math.max(K, ..)` with K a
    non-negative literal or module const, or a name guarded by an exiting `x < 0` / `x <= 0` / `x < 1` /
    `!(x >= 0)` check (NaN and Infinity print without a leading `-`)."""
    e = _without_parentheses(e)
    if level > 6 or not e:
        return False
    if re.fullmatch(r"\d{1,15}(?:\.\d{1,15})?", e):
        return True
    blind = _blind(e)
    if re.match(r"Math\.abs\s*\(", e) and _call_end(blind) == len(e):
        return True
    m = re.match(r"Math\.max\s*\(", e)
    if m and _call_end(blind) == len(e):
        return any(_nonnegative(context, x, j, level + 1) and not re.search(r"[(|?]", x)
                   for x in _arguments(e[m.end() - 1:]))
    if re.fullmatch(r"[A-Za-z_$][\w$]*", e) and _guard_not_negative(context, e, j):
        return True
    resolved = _resolved(context, e, j)
    return bool(resolved) and all(_nonnegative(context, x, k, level + 1) for x, k in resolved)


def _without_parentheses(e: str) -> str:
    e = e.strip()
    while e.startswith("(") and _end_grouping(_blind(e)) == len(e):
        e = e[1:-1].strip()
    return e


def _disjoint_ts(e: str) -> list[str]:
    """Top-level `||` / `??` operands of a TS expression."""
    blind, parts, level, start_index, k = _blind(e), [], 0, 0, 0
    while k < len(blind):
        c = blind[k]
        if c in "([{":
            level += 1
        elif c in ")]}":
            level -= 1
        elif level == 0 and blind.startswith(("||", "??"), k):
            parts.append(e[start_index:k])
            start_index, k = k + 2, k + 2
            continue
        k += 1
    return parts + [e[start_index:]]


def _resolved(context: _Context, e: str, j: int) -> list[tuple[str, int]]:
    """The expressions `e` stands for, each with the line whose scope resolves its own names: a module const bound
    once to a numeric literal (not shadowed), a function const bound once before j, or a field of an options
    object (M10b-1); [] when it cannot be resolved."""
    if re.fullmatch(r"[A-Za-z_$][\w$]*", e):
        if _constant_literal(context, e) and not _shadowed_until(context, e, j):
            line = next((x for x in _file_context(context).lines if re.match(r"\s*(?:export\s+)?const\s+" + re.escape(e) + r"\b", x)), "")
            value = re.search(r"=\s*(?P<v>-?\d{1,15}(?:\.\d{1,15})?)\s*;?\s*$", line)
            return [(value.group("v"), j)] if value else []
        definition = _const_local(context, e, j)
        return [(definition[0], definition[1])] if definition else []
    field = re.fullmatch(r"(?P<o>[A-Za-z_$][\w$]*)\.(?P<f>[A-Za-z_$][\w$]*)", e)
    if not field:
        return []
    fields = _constant_object(context, field.group("o"), j)
    if not fields:
        return []
    values = [c.get(field.group("f")) for c in fields]
    return [v for v in values if v is not None] if all(v is not None for v in values) else []


def _const_local(context: _Context, name: str, j: int) -> tuple[str, int] | None:
    """(initializer, line) of `const nome = ..;` bound once in j's function before j."""
    start_index, end, own = _scope(context, j)
    if not own:
        return None
    bindings = [k for k in range(start_index, end + 1) if _reassigns(context.code[k], name)]
    if len(bindings) != 1 or bindings[0] > j:
        return None
    k = bindings[0]
    text = _statement(context.lines, k)
    m = re.match(r"\s*const\s+" + re.escape(name) + r"\s*(?::[^=\n]{1,40})?=\s*(?P<v>[^;]*?)\s*;?\s*$", text)
    if not m:
        m = re.search(r"(?:^|[;{]\s*)const\s+" + re.escape(name) + r"\s*(?::[^=\n]{1,40})?=\s*(?P<v>[^;]{1,400});", text)
    return (m.group("v"), k) if m else None


def _guard_not_negative(context: _Context, name: str, j: int) -> bool:
    """A dominating exiting guard on a const `name` whose condition (or one disjunct, no assignment) is `nome < 0`,
    `nome <= 0`, `nome < 1` or `!(nome >= 0)`."""
    if _const_local(context, name, j) is None:
        return False
    n = re.escape(name)
    test = re.compile(r"\s*(?:" + n + r"\s*(?:<\s*0|<=\s*0|<\s*1)|!\s*\(\s*" + n + r"\s*>=\s*0\s*\))\s*")
    start_index, _, _ = _scope(context, j)
    for k in range(j - 1, start_index, -1):
        if not re.match(r"\s*if\b", context.code[k]) or not _at_top(context, k, j) or not _output(context, k):
            continue
        parts = _disjoint_parts(context, k)
        condition = _condition(context, k)
        if any(test.fullmatch(x) for x in parts or [_without_parentheses(condition or "")]):
            return True
    return False


def _constant_object(context: _Context, name: str, j: int) -> list[dict[str, tuple[str, int]]] | None:
    """Fields of options object `name` (one dict per possible object): `const nome = {..}` or, M10b-1,
    `const nome = [await] h(..)` with h a same-file non-exported ES-module function whose every return is an
    object literal without spread. `name` is bound once in j's function before j, no field is ever written and
    every other use reads a field (never passed on or spread)."""
    start_index, end, own = _scope(context, j)
    if not own:
        return None
    n = re.escape(name)
    bindings = [k for k in range(start_index, end + 1) if _reassigns(context.code[k], name)]
    if len(bindings) != 1 or bindings[0] >= j:
        return None
    k = bindings[0]
    write = re.compile(r"(?<![\w$.])" + n + r"\s*(?:\.\s*[\w$]+|\[[^\]\n]*\])\s*(?:[-+*/%|&^]|\?\?|\|\||&&)?=(?![=>])|"
                         r"\bObject\.assign\(\s*" + n + r"\b")
    usage = re.compile(r"(?<![\w$.])" + n + r"(?![\w$])")
    for x in range(start_index, end + 1):
        text = _without_texts(context.code[x])
        if write.search(text):
            return None
        if x != k and any(not re.match(r"\s*\.\s*[\w$]+(?!\s*\()", text[u.end():]) for u in usage.finditer(text)):
            return None
    statement = _statement(context.lines, k)
    literal = re.match(r"\s*const\s+" + n + r"\s*(?::[^=\n]{1,60})?=\s*(?=\{)", statement)
    if literal:
        fields = _object_fields(statement[literal.end():])
        return [{c: (v, k) for c, v in fields.items()}] if fields is not None else None
    call = re.match(r"\s*const\s+" + n + r"\s*(?::[^=\n]{1,60})?=\s*(?:await\s+)?(?P<f>[A-Za-z_$][\w$]*)\s*\(", statement)
    if not call or context.language != "typescript" or context.index is None:
        return None
    defs = [(a, b) for f, a, b in context.index.functions(context.path) if f == call.group("f")]
    if len(defs) != 1 or not _private(context, call.group("f"), defs[0][0]):
        return None
    a, b = defs[0]
    objects = []
    for x in range(a, b + 1):
        for r in re.finditer(r"\breturn\b", _blind(context.lines[x])):
            rest = context.lines[x][r.end():].lstrip()
            fields = _object_fields(rest) if rest.startswith("{") else None
            if fields is None:
                return None
            # shorthand `{ f }`: h's own const f; anything else stays the expression itself
            objects.append({c: (_const_local(context, v, x) or (v, x)) if v == c else (v, x) for c, v in fields.items()})
    return objects or None


def _object_fields(text: str) -> dict[str, str] | None:
    """`{ a, b: e }` at the start of texto -> {"a": "a", "b": "e"}; None with a spread, computed key or method."""
    end = _end_grouping(_blind(text))
    if end > len(text):
        return None
    body, fields = text[1:end - 1], {}
    for part in _arguments("(" + body + ")"):
        part = part.strip()
        if not part:
            continue
        m = re.fullmatch(r"(?P<k>[A-Za-z_$][\w$]*)\s*(?::\s*(?P<v>.+))?", part, re.S)
        if not m or "..." in part:
            return None
        fields[m.group("k")] = (m.group("v") or m.group("k")).strip()
    return fields


def _protected_field(context: _Context, e: str, j: int) -> bool:
    """`obj.f` of an options object (literal or private helper) never written nor passed, checked exactly as
    `obj.f` by a dominating guard (resolution alone gives no credit)."""
    field = re.fullmatch(r"(?P<o>[A-Za-z_$][\w$]*)\.[A-Za-z_$][\w$]*", e)
    return bool(field) and _constant_object(context, field.group("o"), j) is not None and _guarded(context, e, j)


def _argv_element(context: _Context, e: str, j: int, previous: str = "") -> bool:
    if re.fullmatch(r"\"[^\"\n]*\"|'[^'\n]*'|\x60[^\x60$\n]*\x60|\d+", e):
        return True
    number = re.fullmatch(r"String\((?P<e>.*)\)", e, re.S)
    if number and _call_end(_blind(e)) == len(e) and _numeric_ts(context, number.group("e"), j):
        # a number may print as `-7` / `-Infinity`: credited only when proven non-negative or when it is the value
        # of the preceding literal option (ADVERSARIAL-ONLY residue: that option may really be a flag)
        return _nonnegative(context, number.group("e"), j) or re.fullmatch(r"[\"']-[^\"'\n]*[\"']", previous) is not None
    concatenation = re.fullmatch(r"[\"'](?P<l>[^\"'\n]+)[\"']\s*\+\s*(?P<x>[A-Za-z_$][\w$]*)", e)
    if concatenation:
        return _fixed_prefix(concatenation.group("l")) and (
            _constant_ts(context, concatenation.group("x")) or _protected(context, concatenation.group("x"), j))
    name_ts = r"[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)?"
    model = re.fullmatch(r"\x60(?P<t>(?:[^\x60$\n]|\$\{[^{}\x60\n]{1,200}\}){1,300})\x60", e)
    if model:
        # the text before the first dynamic value (literals and constants) must exist and not start with `-`
        start, dynamic = "", False
        for part in re.split(r"(\$\{[^{}\x60\n]{1,200}\})", model.group("t")):
            internal = re.fullmatch(r"\$\{(.*)\}", part, re.S)
            x = internal.group(1).strip() if internal else None
            if x is not None and re.fullmatch(name_ts, x) and _constant_ts(context, x) and not dynamic:
                start += _value_constant_ts(context, x)
            elif x is not None:
                if re.fullmatch(name_ts, x) and (_protected_field(context, x, j) if "." in x else _protected(context, x, j)):
                    dynamic = True
                elif _numeric_ts(context, x, j):  # M10b-2: a number after a fixed prefix never starts the element
                    dynamic = True
                else:
                    return False
            elif not dynamic:
                start += part
        return not dynamic or _fixed_prefix(start)
    if re.fullmatch(r"[A-Za-z_$][\w$]*", e):
        return _protected(context, e, j) and _without_dash_initial(context, e, j)
    return False


def _constant_ts(context: _Context, name: str) -> bool:
    """A module-level `const NAME = "literal"` bound once."""
    n = re.escape(name)
    definitions = [l for l in context.code if re.search(r"(?<![\w$.])" + n + r"\s*=(?!=)", _without_texts(l))]
    return len(definitions) == 1 and re.match(r"const\s+" + n + r"\s*(?::\s*string\s*)?=\s*[\"'\x60][^\"'\x60$\n]*[\"'\x60]\s*;?\s*$",
                                             definitions[0]) is not None


def _fixed_prefix(prefix: str) -> bool:
    """A literal argv prefix that pins the element: not an option, or a whole `--opt=` whose value follows."""
    return prefix != "" and (not prefix.startswith("-") or re.fullmatch(r"-{1,2}[A-Za-z0-9][\w-]{0,40}=", prefix) is not None)


def _value_constant_ts(context: _Context, name: str) -> str:
    for l in context.code:
        m = re.match(r"const\s+" + re.escape(name) + r"\s*(?::\s*string\s*)?=\s*[\"'\x60](?P<v>[^\"'\x60$\n]*)[\"'\x60]", l)
        if m:
            return m.group("v")
    return ""


def _without_dash_initial(context: _Context, value: str, j: int) -> bool:
    """Every check of `value` before line j in its function is a literal anchored regex whose first atom cannot match
    `-` (so the checked value is never read as an option); membership checks (no regex) are fine."""
    start_index, _, _ = _scope(context, j)
    v = re.escape(value)
    for line in context.code[start_index:j]:
        if not re.search(r"\.(?:test|match|exec)\(\s*" + v + r"\s*\)|\b" + v + r"\.match\(", line):
            continue
        start = r"\^(?P<a>\[(?P<c>[^\]\n]{1,80})\]|\\[wd]|[A-Za-z0-9_])"
        rx = re.search(r"/" + start + r"[^/\n]*/[gimsuy]*\.test\(\s*" + v + r"\s*\)", line)
        named = re.search(r"(?<![\w.$])(?P<n>[A-Za-z_$][\w$]*)\.test\(\s*" + v + r"\s*\)", line) if not rx else None
        if named and context.index is not None and re.fullmatch(context.index.regexes(context.path)[0],
                                                                    named.group("n")):
            # M10b-4: a named anchored regex bound once: its own first atom decides
            definition = next((m for m in map(_DEF_REGEX.match, _file_context(context).code)
                              if m and m.group("n") == named.group("n")), None)
            pattern = (definition.group("l") or definition.group("p") or "") if definition else ""
            rx = re.match(start, pattern)
        if not rx:
            return False
        class_name = rx.group("c")
        if class_name is not None and (class_name.startswith(("-", "^")) or class_name.endswith("-") or "\\-" in class_name):
            return False
    return True


_SLICE_SHORT = (  # a prefix/suffix of at most 4 characters of the parameter @p@
    r"@p@\[\s*(?:0\s*)?:\s*[1-4]\s*\]|@p@\[\s*-[1-4]\s*:\s*\]",
    r"@p@\.(?:slice|substring|substr)\(\s*0\s*,\s*[1-4]\s*\)|@p@\.slice\(\s*-[1-4]\s*\)",
    r"&?@p@\[\s*(?:0\s*)?\.\.\s*[1-4]\s*\]",
)


def _masks_value(context: _Context, name: str) -> bool:
    """K12: a same-file helper whose every return is a literal, a <=4-character slice of its first parameter joined
    with literals, or a conditional of those: its result never carries the secret."""
    if context.index is None or context.path not in context.index.files:
        return False
    definitions = [(a, b) for n, a, b in context.index.functions(context.path) if n == name]
    if len(definitions) != 1:
        return False
    start_index, end = definitions[0]
    code = context.code
    params = _parameters(context.language, code, start_index, name)
    returns = _returns(context.language, code[start_index:end + 1])
    if not params or not returns or any(_reassigns(l, params[0]) for l in code[start_index + 1:end + 1]):
        return False
    line_slice = re.compile("|".join(f.replace("@p@", re.escape(params[0])) for f in _SLICE_SHORT))

    def term(t: str) -> bool:
        t = t.strip()
        return bool(re.fullmatch(r"\"[^\"\n]*\"|'[^'\n]*'|\x60[^\x60$\n]*\x60", t) or line_slice.fullmatch(t))

    def value(e: str) -> bool:
        e = e.strip().rstrip(";").strip()
        cond = (re.fullmatch(r"(?P<a>.+?)\s+if\s+[^\n]+?\s+else\s+(?P<b>.+)", e)
                or re.fullmatch(r"[^?\n]+\?(?P<a>[^:\n]+):(?P<b>.+)", e))
        if cond:
            return value(cond.group("a")) and value(cond.group("b"))
        return all(term(t) for t in e.split("+"))
    return all(value(e) for _, e, _ in returns)


def _without_masks(context: _Context, logic: str) -> str | None:
    """The line with every call `h(x)` to a body-proved masking helper blanked, or None if there is none."""
    swapped, output = False, logic
    for m in reversed(list(re.finditer(r"(?<![\w$.])(?P<f>[A-Za-z_]\w*)\(\s*&?[\w.]{1,80}\s*\)", logic))):
        if _cached_mask_check(context, m.group("f")):  # cycle 7b budget: indexed, memoized K12 lookup
            output, swapped = output[:m.start()] + " " * (m.end() - m.start()) + output[m.end():], True
    return output if swapped else None


def _sentinel_excluded(context: _Context, value: str, k: int, i: int) -> bool:
    """A top-level guard between lines k and i exits when `value` is the null sentinel."""
    v = re.escape(value)
    null = re.compile(r"^\s*if\s*\(?\s*(?:!\s*" + v + r"|" + v + r"\s*===?\s*(?:null|undefined|nil)|not\s+" + v
                      + r"|" + v + r"\s+is\s+None)\s*\)?\s*(?:[:{]|return\b|throw\b|$)")
    return any(null.match(context.code[j]) and _at_top(context, j, i) and _output(context, j)
               for j in range(k + 1, i))


def _returns(language: str, body: list[str]) -> list[tuple[int, str, str]] | None:
    """(line, expression, blanked expression) of every return of a helper body; None if one cannot be parsed."""
    returns, total = [], 0
    for j, line in enumerate(body):
        stripped = _without_texts(line)
        total += len(re.findall(r"\breturn\b", stripped))
        returns += [(j, line[m.start("e"):m.end("e")], stripped[m.start("e"):m.end("e")])
                     for m in _RETURN_IN.finditer(stripped)]
    if len(returns) != total:
        return None
    if language == "rust":
        remaining_lines = [(j, l) for j, l in enumerate(body) if l.strip() and l.strip() not in ("}", "{")][1:]
        if remaining_lines and not remaining_lines[-1][1].rstrip().endswith((";", "{", "}")) and "return" not in remaining_lines[-1][1]:
            returns.append((remaining_lines[-1][0], remaining_lines[-1][1], _without_texts(remaining_lines[-1][1])))
    return returns


def _summarize(lens_: Lens, language: str, params: list[str], body: list[str], index, path: str = "") \
        -> _Summary:
    """Summary of one helper body (already blanked). Fail closed: any unparsed `return` clears pred/retorna."""
    context = _Context(language, body, [(l, j) for j, l in enumerate(body)], "\n".join(body), lens_, index,
                         code=body, path=path)
    exc, err = set(), set()
    base = next((_indent(l) for l in body[1:] if l.strip() and l.strip() not in ("{", "}")), None)
    for k in range(1, len(body)):
        if re.search(r"\b(?:return|yield)\b", _without_texts(body[k])):
            break
        if base is None or _indent(body[k]) != base:
            continue
        for position, name in enumerate(params):
            if any(_reassigns(body[j], name) for j in range(1, k)):
                continue
            kind = _guard_in_line(context, name, k) or _guard_helper(context, name, k)
            if kind == "excecao":
                exc.add(position)
            if kind in ("excecao", "erro"):
                err.add(position)
    returns = _returns(language, body)
    if not returns:
        return _Summary(frozenset(exc), frozenset(err), frozenset(), False)
    positives = [((g.replace(r"\s+(?:not\s+)?in", r"\s+in"),), None)
                 for g in _BELONGS + (_formats_of(lens_.id))]
    fakes = [r for r in returns if r[1].strip().rstrip(";").strip() in ("False", "false")]
    def positive(expression: str, name: str, j: int) -> bool:
        """The expression is the positive check itself, or a conjunction with it as one conjunct (K3): no
        negation/disjunction outside the recognized check. Lens GUARD alternatives count on the name or on a value
        derived from it by a single parse (K2), with constant receivers."""
        rest, found = _NOT_EMPTY.sub(" ", expression), False
        for (g,), _ in positives:
            pattern = _compile(_fill(g, index, path), name)
            if pattern.search(rest):
                rest, found = pattern.sub(" ", rest), True
        for x in [name] + _derived(context, name, j):
            for pattern in _guards_json(context, x):
                if pattern.search(rest) and _constant_receivers(context, rest, x):
                    rest, found = pattern.sub(" ", rest), True
        return found and not _DENIES_OR.search(_without_texts(rest))
    pred = frozenset(
        position for position, name in enumerate(params)
        if len(fakes) < len(returns) and all(r in fakes or positive(r[1], name, r[0]) for r in returns))

    def simple(j: int, expression: str) -> bool:
        for part in _top(expression.strip().rstrip(";").replace(",", ";")):
            if not _part_returned_ok(context, j, part, positives):
                return False
        return True
    returns_value = all(simple(j, expression) for j, expression, _ in returns)
    sentinel = any(all(_SENTINEL.fullmatch(part.strip()) for part in _top(e.strip().rstrip(";").replace(",", ";")))
                    or re.search(r"(?::\s*(?:null|undefined|nil)|\belse\s+None)\s*;?\s*$", e)
                    for _, e, _ in returns)
    tuples = [(j, _top(e.strip().rstrip(";").replace(",", ";"))) for j, e, _ in returns]
    first = (not returns_value and all(len(x) >= 2 and len(x) == len(tuples[0][1]) for _, x in tuples)
                and all(not _SENTINEL.fullmatch(x[0].strip()) and _part_returned_ok(context, j, x[0], positives)
                        for j, x in tuples))
    return _Summary(frozenset(exc), frozenset(err), pred, returns_value, returns_value and sentinel, first)


_SENTINEL = re.compile(r"None|null|nil|undefined|false|False|Optional\.empty\(\)|\(\s*\)")
_WRAPPER = re.compile(r"(?:Ok|Some|Optional\.of|Optional\.ofNullable)\(\s*(?P<x>[^()]*)\)")


def _part_returned_ok(context: _Context, j: int, part: str, positives) -> bool:
    """One returned value: a literal/sentinel, an error (`Err(..)`), or a checked value (possibly wrapped in
    Ok/Some/Optional.of), or `cond ? v : null` / `v if cond else None` where cond is an accepted check of v."""
    part = part.strip()
    wrapper = _WRAPPER.fullmatch(part)
    if wrapper:
        part = wrapper.group("x").strip()
    if _SENTINEL.fullmatch(part) or re.fullmatch(r"Err\(.*\)", part):
        return True
    m = _SIMPLE.fullmatch(part)
    if m:
        name = m.group("i")
        return not name or name in ("true", "True") or _allowlist(context, name, j) \
            or _all_definition_verified(context, name, j) \
            or any(_lens_json_guard(context, x, j) for x in [name] + _derived(context, name, j)) \
            or (context.lens.id == "injecao" and _sql_compound(context, name, j))
    # K11: a SQL fragment the helper composes from literals, placeholders and allowlisted names
    join = (re.fullmatch(r"[rRuU]?(?P<q>[\"'])[^\"'\n]{0,80}(?P=q)\.join\(\s*(?P<n>[A-Za-z_]\w*)\s*\)", part)
              or re.fullmatch(r"strings\.Join\(\s*(?P<n>[A-Za-z_]\w*)\s*,\s*\"[^\"\n]{0,80}\"\s*\)", part))
    if join and context.lens.id == "injecao":
        return _sql_compound(context, join.group("n"), j)
    t = (re.fullmatch(r"(?P<c>[^?:\n]+?)\?\s*(?P<a>[A-Za-z_]\w*)\s*:\s*(?:null|undefined|nil)", part)
         or re.fullmatch(r"(?P<a>[A-Za-z_]\w*)\s+if\s+(?P<c>.+?)\s+else\s+None", part))
    if not t:
        return False
    condition, name = t.group("c").strip(), t.group("a")
    if _DENIES_OR.search(_without_texts(condition)) or _ASSIGNS_IN.search(_without_texts(condition)):
        return False
    if not _constant_receivers(context, condition, name):
        return False
    for x in [name] + _derived(context, name, j):
        for (g,), _ in positives:
            if _compile(_fill(g, context.index, context.path), x).search(condition):
                return True
        if any(p.search(condition) for p in _guards_json(context, x)):
            return True
    return False


_PARSE = r"(?:(?:urllib\.parse\.)?url(?:parse|split)|new\s+URL|url\.Parse|Url::parse|URI\.create|new\s+URI)"


def _derived(context: _Context, name: str, j: int) -> list[str]:
    """Names bound exactly once before line j to a single parse of `name`, with `name` itself never rebound."""
    code = context.code
    if any(_reassigns(code[k], name) for k in range(1, j)):
        return []
    findings = []
    for k in range(1, j):
        m = re.match(r"\s*(?:(?:let|const|var|final)\s+)?(?:[A-Z]\w*\s+)?(?P<d>[a-z_]\w*)\s*(?:,\s*\w+\s*)?:?=\s*"
                     + _PARSE + r"\(\s*" + re.escape(name) + r"\s*\)\s*(?:\?|\.unwrap\(\))?\s*;?\s*$", code[k])
        if m and sum(1 for x in range(len(code)) if _reassigns(code[x], m.group("d"))) == 1:
            findings.append(m.group("d"))
    return findings


def _guards_json(context: _Context, value: str) -> list[re.Pattern]:
    """The lens's own JSON GUARD alternatives for this language, bound to `value`."""
    if context.lens is None:
        return []
    patterns = []
    for n in dict(context.lens.neutralizers).get(context.language, ()):
        for c in n.controls:
            if VARIABLE_MARKER not in c or context.lens.id == "segredos":
                continue
            patterns += [_compile(_fill(a, context.index, context.path), value)
                        for a in _alternatives(c) if VARIABLE_MARKER in a and "assert" not in a and _is_guard(a)]
    return patterns


def _lens_json_guard(context: _Context, value: str, j: int) -> bool:
    """`value` is guarded before line j by a top-level `if` built from one of the lens's JSON GUARD alternatives."""
    return any(_json_guard(context, p, value, j) for p in _guards_json(context, value))


_CALL_UNKNOWN = re.compile(
    r"(?<![\w$.])(?:[a-z_][\w.]*\.)?(?!(?:format|str|int|len|sprintf|Sprintf|concat|join|Join|append|push|"
    r"push_str|WriteString|add|extend|list|tuple|set|sorted)\b)[a-z_]\w*\s*\(")


def _statement(lines: list[str], k: int) -> str:
    """Line k plus its continuation lines (open parentheses, trailing/leading operators, adjacent literals)."""
    text, j = lines[k], k
    while j + 1 < len(lines) and j - k < 10:
        current, next_item = text.rstrip(), lines[j + 1].strip()
        continues = (_balance(text) > 0 or current.endswith(("+", "(", ",", "\\", "||", "&&", ":=", "=", "%"))
                    or next_item.startswith(("+", ".", "||", "%", '"', "'", "`", 'f"', "f'")))
        if not continues or not next_item:
            break
        text, j = text + " " + next_item, j + 1
    return text


def _with_interpolations(text: str) -> str:
    return _TEXTS.sub(lambda m: " " + " ".join(_INTERPOLATION.findall(m.group("fc") or m.group("tc") or "")) + " ",
                       text)


def _sql_compound(context: _Context, value: str, i: int, depth: int = 1, sink: int | None = None) -> bool:
    """A query string built only from literals, placeholders and allowlisted identifiers. Fail closed: every
    occurrence of the builder before the sink must be a recognized assignment/write or a join/len read, and no
    loop enclosing the sink may write the builder anywhere in its body (the next iteration reaches the sink)."""
    start_index, _, own = _scope(context, i)
    if not own:
        return False
    sink = i if sink is None else sink
    v = re.escape(value)
    usage = re.compile(r"(?<![\w.$])" + v + r"\b")
    write = re.compile(
        r"^\s*" + v + r"\s*(?:\+=(?P<r>.*)|\[[^\]\n]{0,80}\]\s*=(?![=>])(?P<x>.*)|\.(?:append|push|push_str|add|extend|"
        r"concat|write|WriteString|insert|update|setdefault|splice|unshift|set|put|insert_str|push_back|push_front|"
        r"appendleft)\((?P<a>.*))|^\s*" + v + r"\s*=\s*append\(\s*" + v + r"\s*,(?P<g>.*)")
    read = re.compile(_JOIN_SQL.pattern + r"|\blen\(\s*" + v + r"\s*\)|\bif\s+(?:not\s+)?" + v + r"\s*:")
    for k in range(sink + 1, _loop_end(context, start_index, sink) + 1):
        if _reassigns(context.code[k], value) or write.search(_statement(context.lines, k)):
            return False
    writes = []
    for k in range(start_index, i):
        code = _with_interpolations(context.code[k])
        if not usage.search(code):
            continue
        line = _statement(context.lines, k)
        m = _ASSIGNMENT.match(line)
        if m and m.group("t") == value:
            writes.append((k, line[m.end():]))
            continue
        e = write.search(line)
        if e:
            writes.append((k, e.group("r") or e.group("x") or e.group("a") or e.group("g") or ""))
            continue
        if usage.search(read.sub(" ", code)):
            return False
    if not writes:
        return False
    return all(_rhs_sql_safe(context, value, k, rhs, depth, sink) for k, rhs in writes)


def _rhs_sql_safe(context: _Context, value: str, k: int, rhs: str, depth: int, sink: int) -> bool:
    """One write of a query builder: only literals, placeholders, allowlisted names and composed builders."""
    if context.lens is not None and context.lens.id == "injecao":
        rhs = _without_functions_literals(context, rhs)  # C1/C3: literal-only calls, literal choices, placeholder lists
    lists = [x for m in _JOIN_SQL.finditer(rhs) for x in m.groups() if x]
    for x in lists:
        if x != value and not (depth and _sql_compound(context, x, k, depth - 1, sink)):
            return False
    rhs = _without_queries_constants(context, rhs, k)
    names = _data_names(_without_choices_literals(_without_numeric(context, _JOIN_SQL.sub(" ", rhs))))
    if names is None:
        return False
    for x in names:
        if x == value:
            continue
        if not (_allowlist(context, x, k)
                or (depth and _sql_compound(context, x, k, depth - 1, sink))):
            return False
    return True


_CONSTRUCTORS = frozenset(
    "format join Join Sprintf sprintf concat push_str append WriteString to_string toString str new String "
    "StringBuilder StringBuffer StringJoiner Builder strings fmt vec Vec with_capacity ArrayList LinkedList List "
    "Arrays asList of".split())
_NEUTRAL = frozenset("new mut let const var final true false True False None null nil if else".split())  # M4b
_LIT_TEXT = r"(?:\"[^\"\n]{0,200}\"|'[^'\n]{0,200}')"
_CHOICE_LITERAL = re.compile(
    r"\(?\s*(?<![\w.$])[A-Za-z_]\w*\s*\?\s*" + _LIT_TEXT + r"\s*:\s*" + _LIT_TEXT + r"\s*\)?"
    r"|" + _LIT_TEXT + r"\s+if\s+(?:not\s+)?[A-Za-z_]\w*\s+else\s+" + _LIT_TEXT)


def _without_choices_literals(text: str) -> str:
    """M4b: a bare name only selecting between two string literals (`c ? " DESC" : " ASC"`) carries no data."""
    return _CHOICE_LITERAL.sub(' "" ', text)
_NAME_OR_CALL = re.compile(
    r"(?<![\w$])(?P<p>[A-Za-z_$][\w$]*(?:\s*(?:\.|::)\s*[A-Za-z_$][\w$]*){0,10})"
    r"(?P<c>\s*(?:<[^<>()\n]{0,60}>)?\s*!?\s*[(\[])?")


_ARGS = r"\((?:[^()\n]|\((?:[^()\n]|\([^()\n]*\))*\))*\)"
_NUMERIC = re.compile(
    r"\bstrconv\.(?:Itoa|FormatInt|FormatUint)" + _ARGS + r"|\bstr\(\s*(?:int|len)" + _ARGS + r"\s*\)"
    r"|(?<![\w.$])len" + _ARGS + r"|\b(?:Integer|Long)\.toString" + _ARGS + r"|\bString\(\s*(?:Number|parseInt)" + _ARGS
    + r"\s*\)|\bString\.valueOf\(\s*(?:Integer\.parseInt|Long\.parseLong)" + _ARGS + r"\s*\)")


def _without_numeric(context: _Context, text: str) -> str:
    """K11: integer-to-string conversions (and same-file helpers whose every return is one) blanked: never SQL text.
    M9a: calls nested inside other calls are scanned too."""
    for m in reversed(list(re.finditer(r"(?<![\w$.])(?P<f>[A-Za-z_]\w*)(?=" + _ARGS + r")", text))):
        kind = _helper_numeric(context, m.group("f"))
        if not kind:
            continue
        end = m.end() + _call_end(text[m.end():])
        args = _arguments(text[m.end():end])
        # M9b: a rune helper is numeric only when its argument is `len(..)` (an arbitrary int may be a quote)
        if kind == "len" and not (len(args) == 1 and re.fullmatch(r"\s*len" + _ARGS + r"\s*", args[0])):
            continue
        text = text[:m.start()] + " 0 " + text[end:]
    return _NUMERIC.sub(" 0 ", text)


def _helper_numeric(context: _Context, name: str) -> str:
    """'sempre' for a same-file helper whose every return converts an int to its decimal text; 'len' for a Go
    `func h(n int) string { return string(rune('0' + n)) }` (one digit only for small non-negative n); else ''."""
    if context.index is None or context.path not in context.index.files or name in _CONSTRUCTORS:
        return ""
    definitions = [(a, b) for n, a, b in context.index.functions(context.path) if n == name]
    if len(definitions) != 1:
        return ""
    start_index, end = definitions[0]
    returns = _returns(context.language, context.code[start_index:end + 1])
    if not returns:
        return ""
    expressions = [e.strip().rstrip(";").strip() for _, e, _ in returns]
    if all(_NUMERIC.fullmatch(e) for e in expressions):
        return "sempre"
    integer = re.match(r"\s*func\s+" + re.escape(name) + r"\(\s*(?P<p>\w+)\s+u?int\d*\s*\)\s*string\b",
                       context.lines[start_index]) if context.language == "go" else None
    if integer and any(_reassigns(l, integer.group("p")) for l in context.code[start_index + 1:end + 1]):
        return ""
    rune = re.compile(r"string\(\s*rune\(\s*'\d'\s*\+\s*" + re.escape(integer.group("p")) + r"\s*\)\s*\)") if integer else None
    if rune is not None and all(rune.fullmatch(_return_original(context, start_index, j, e)) for (j, _, _), e in zip(returns, expressions)):
        return "len"
    return ""


def _return_original(context: _Context, start_index: int, j: int, blind: str) -> str:
    """The returned expression at body line j with its literals restored (`code` blanks rune literals)."""
    m = re.search(r"\breturn\b(?P<e>[^;\n}]*)", context.lines[start_index + j])
    return m.group("e").strip().rstrip(";").strip() if m else blind


def _data_names(text: str) -> list[str] | None:
    """Data names of an expression (uppercase included), or None when it calls anything but a string builder."""
    names = []
    text = re.sub(r"\[\]\s*(?:string|int|int64|any)\s*(?=\{)", " ", text)  # Go slice literal type
    for m in _NAME_OR_CALL.finditer(_with_interpolations(text)):
        parts = re.split(r"\s*(?:\.|::)\s*", m.group("p"))
        call = m.group("c") and "[" not in m.group("c").replace("![", "(")
        if call:
            if parts[-1] not in _CONSTRUCTORS or not all(x in _CONSTRUCTORS for x in parts[:-1]):
                return None
            continue
        if parts[0] in _NEUTRAL and len(parts) == 1:
            continue
        names.append(".".join(parts))
    return names


def _protected(context: _Context, value: str, i: int) -> bool:
    memo = ("protegido", value, i)
    if memo not in context._searches:
        context._searches[memo] = False

        def own(x: str, j: int) -> bool:
            if context.lens.id == "caminho" and context.language == "go" and _from_rooted(context, x, j):
                return True
            # an immutable literal-only collection of the file is itself constant data
            if re.fullmatch(_lists_visible(context, j), x):
                return True
            if context.lens.id in _LENSES_P4 and not _shadowed_until(context, x, j) and (
                    _definition_literal(context, x, _EXPR_CONFIG) is not None or _config_field(context, x)
                    or _structural_config_field(context, x)):
                return True  # P4: a constant or field bound only from env/config reads (operator data)
            if context.lens.id in _LENSES_SPAN and (_literal_span(context, x, j) or _read_mapping(context, x, j)):
                return True  # C1/G-B: the value is one of a finite set of literals (every lens but segredos)
            if context.lens.id in _LENSES_P4 and _typed_integer(context, x, j):
                return True  # a statically integer-typed value cannot carry path/URL text
            if context.lens.id == "ssrf_xxe_redirect" and _host_guard(context, x, j):
                return True  # the URL's parsed host is checked against a literal allowlist, with exit
            if context.lens.id == "injecao" and _character_guard(context, x, j):
                return True  # C5: an allowed-character predicate with exit dominates the use
            if context.lens.id == "injecao" and _validated_helper(context, x, j):
                return True  # C4/C5: returned by a helper that format-checks its input and fails otherwise
            if context.lens.id != "segredos" and (_literal_class_attribute(context, x)
                                                    or _literal_instance_attribute(context, x)):
                return True  # FA2: a class attribute bound only to a literal, never rebound
            if context.lens.id == "caminho" and _local_constant(context, x) and not _shadowed_until(context, x, j):
                return True  # FA1: a module constant derived only from the source file's location
            if context.lens.id != "segredos" and _constant_literal(context, x) \
                    and not _shadowed_until(context, x, j):
                return True  # M2a (for the secrets lens a literal constant is the finding itself)
            if _ga_helper(context, x, j):
                return True  # G-A (cycle 8): checked result of an analysed helper
            return (_allowlist(context, x, j) or _from_helper(context, x, j)
                    or (context.lens.id == "injecao" and _sql_compound(context, x, j))
                    or _all_definition_verified(context, x, j))

        result = own(value, i)
        if not result:
            start_index, _, scope_own = _scope(context, i)
            k = _last_assignment(context, value, start_index, i) if scope_own else None
            m = _ASSIGNMENT.match(context.code[k]) if k is not None else None
            if m and m.group("t") == value and _at_top(context, k, i):
                # M5: the whole logical statement (continuation lines included); a name only selecting between two
                # literals carries no data; an origin may also be reverse-credited (K9)
                right = _without_choices_literals(_statement(context.lines, k)[m.end():])
                trusted = _without_trusted_values(context, right, k)
                if trusted != right:  # G-B/D/E: literal-map reads, principal/entity ids and config carry no data
                    right = trusted
                    joined_names = _data_names(_PATH_JOIN.sub("(", right))  # a join of trusted parts is trusted
                    if joined_names is not None and all(x != value and own(x, k) for x in joined_names):
                        result = True
                if context.lens.id in _LENSES_P4 and _READ_CONFIG.search(right):
                    # P4: env/config reads are operator data; with only those (and literals) the value is credited
                    right = _without_config(right, context, k)
                    if _data_names(right) == []:
                        result = True
                origins = _data_names(right)
                origins = [x for x in origins or () if x != value]
                result = result or (bool(origins) and all(own(o, k) or _all_callers_protected(context, o, k) for o in origins))
        if not result:  # cycle 8: a Java try-with-resources stream over a proven buffer
            result = _resource_java(context, value, i)
        if not result:
            result = _all_callers_protected(context, value, i)
        context._searches[memo] = result
    return context._searches[memo]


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


def _constant_literal(context: _Context, name: str) -> bool:
    """M2a: a name bound exactly once in its file, at top level, to one string/number literal, by a binding the
    language makes immutable (Rust const / static without mut, Go const, Java static final String/int/long, TS
    const). C7-2: Python module-level literal names, never rebound in any analysed file."""
    return _definition_literal(context, name) is not None


# P4 credits path/URL targets only: an env value spliced into SQL text stays judged (SKEPTIC_3E "1-getenv")
_LENSES_P4 = frozenset({"caminho", "ssrf_xxe_redirect"})
_LIT_CFG = r"(?:\"[^\"\\\n]*\"|'[^'\\\n]*'|-?\d+)"
_READ_CONFIG = re.compile(  # P4: env / framework config reads (operator data, never request data)
    r"\bprocess\.env(?:\.[A-Za-z_]\w*|\[\s*[\"'][\w.-]+[\"']\s*\])"
    r"|\bos\.environ(?:\[\s*[\"'][\w.-]+[\"']\s*\]|\.get\(\s*[\"'][\w.-]+[\"']\s*(?:,\s*" + _LIT_CFG + r"\s*)?\))"
    r"|\bos\.getenv\(\s*[\"'][\w.-]+[\"']\s*(?:,\s*" + _LIT_CFG + r"\s*)?\)"
    r"|\bSystem\.getenv\(\s*\"[\w.-]+\"\s*\)|\bos\.Getenv\(\s*\"[\w.-]+\"\s*\)"
    r"|\b(?:std::)?env::var\(\s*\"[\w.-]+\"\s*\)(?:\.unwrap(?:_or(?:_default)?\(\s*(?:" + _LIT_CFG
    + r"(?:\.to_string\(\))?|String::from\(\s*\"[^\"\n]*\"\s*\))?\s*\))?|\?|\.expect\(\s*\"[^\"\n]*\"\s*\))?"
    r"|\b(?:current_)?app\.config\[\s*[\"'][\w.-]+[\"']\s*\]|\bsettings\.[A-Z][A-Z0-9_]*\b")
_EXPR_CONFIG = (r"(?:(?:" + _READ_CONFIG.pattern + r")(?:\s*(?:\?\?|\|\||\bor\b)\s*(?:" + _LIT_CFG + r"|"
                + _READ_CONFIG.pattern + r")){0,3})")


def _without_config(text: str, context: _Context | None = None, i: int | None = None) -> str:
    """P4: env/config reads replaced by `""`. Cycle 9, with a context: not a key the analysed files of the language
    write from request data (`_keys_writes`), nor `settings.X` where `settings` is a parameter or local of the
    file (`_shadowed_until`: a request-bound settings model)."""
    if context is None or context.index is None:
        return _READ_CONFIG.sub('""', text)
    writes = _keys_writes(context)

    def swap(m: re.Match) -> str:
        if writes and (_key_read(m.group(0)) in writes or "*" in writes):
            return m.group(0)
        if m.group(0).startswith("settings.") and _shadowed_until(context, "settings", i or 0):
            return m.group(0)
        return '""'
    return _READ_CONFIG.sub(swap, text)


def _key_read(read: str) -> str:
    m = re.search(r"[\"']([\w.-]+)[\"']", read) or re.search(r"\.([A-Za-z_]\w*)\s*$", read)
    return m.group(1) if m else ""


_WRITE_CONFIG = re.compile(  # cycle 9: writes of one config/env key, then the written value
    r"(?:\b(?:current_)?app\.config|\bos\.environ)\[\s*[\"'](?P<k1>[\w.-]+)[\"']\s*\]\s*=(?![=>])(?P<v1>.*)"
    r"|\bprocess\.env(?:\.(?P<k2>[A-Za-z_]\w*)|\[\s*[\"'](?P<k3>[\w.-]+)[\"']\s*\])\s*=(?![=>])(?P<v2>.*)"
    r"|(?<![\w.])settings\.(?P<k4>[A-Z][A-Z0-9_]*)\s*=(?![=>])(?P<v3>.*)"
    r"|(?:\b(?:current_)?app\.config\.setdefault|\bos\.environ\.setdefault|\bos\.putenv|\bos\.Setenv"
    r"|\b(?:std::)?env::set_var)\(\s*[\"'](?P<k5>[\w.-]+)[\"']\s*,(?P<v4>.*)")
_UPDATES_CONFIG = re.compile(r"(?:\b(?:current_)?app\.config|\bos\.environ)\.update\(")


def _keys_writes(context: _Context) -> frozenset[str]:
    """Cycle 9 (G-E): config/env keys some analysed file of the language writes with request data
    (`_request_value`: direct, or through a local): `app.config[K] =`, `.update(K=..)` / `.update({"K": ..})`,
    `setdefault`, `os.environ[K] =`, `os.putenv`/`os.Setenv`/`env::set_var`, `process.env.K =`, `settings.K =`.
    An `.update(..)` of an opaque mapping built from request data writes every key ("*"). Memoized per language."""
    project_index = context.index
    key = ("chaves_escritas", context.language)
    if key not in project_index._summaries:
        writes = set()
        for c, (l, lines) in sorted(project_index.files.items()):
            if l != context.language or not re.search(r"config|environ|process\.env|settings\.|env::set_var|Setenv|putenv",
                                                       "\n".join(lines)):
                continue
            code = project_index.code(c)
            project_index.spend(len(code) // 8 + 1)
            file = None
            for k, line in enumerate(lines):
                m, u = _WRITE_CONFIG.search(line), _UPDATES_CONFIG.search(line)
                if m is None and u is None:
                    continue
                file = file or (_ctx_file(context, c) if c != context.path else _file_context(context))
                statement = _statement(lines, k)
                if m is not None:
                    k_ = next(g for g in (m.group("k1"), m.group("k2"), m.group("k3"), m.group("k4"), m.group("k5")) if g)
                    if _request_value(file, statement, k):
                        writes.add(k_)
                    continue
                body = statement[statement.find("(", _UPDATES_CONFIG.search(statement).start()):]
                body = body[:_call_end(body)]
                for a in _arguments(body):
                    keyword_arg = re.match(r"\s*(?P<k>[A-Za-z_]\w*)\s*=(?!=)", a)
                    if _request_value(file, a, k):
                        writes.add(keyword_arg.group("k") if keyword_arg else "*")  # a mapping argument: any of its keys
        project_index._summaries[key] = frozenset(writes)
    return project_index._summaries[key]


def _field_rebound_indirect(project_index, language: str, field: str) -> bool:
    """Integration round 5 (skeptic Fix 3): a write the `.f =` scans miss: `setattr(.., "f", ..)`, any `__dict__`
    use, a bulk write on the instance (`setattr(self, ..)`, `Object.assign(this, ..)`, `vars(self).update`), or a
    tuple/destructuring target holding `self.f` / `this.f` (`self.f, self.n = a, b`)."""
    name = re.escape(field)
    target = r"(?:self|this)\s*\.\s*" + name + r"(?![\w$])"
    item = r"(?:[\w.$*]+|" + target + r")"
    tuple_value = re.compile(r"^\s*[(\[]?\s*(?:" + item + r"\s*,\s*)+" + item + r"\s*,?\s*[)\]]?\s*=(?![=>])")
    setattr_ = re.compile(r"\bsetattr\s*\([^\n]*[\"']" + name + r"[\"']"
                          r"|\bsetattr\s*\(\s*(?:self|cls|this)\b|\bObject\.assign\(\s*this\b|\bvars\s*\(\s*self\s*\)")
    for c in sorted(set(project_index.with_word(field)) | set(project_index.with_word("__dict__"))):
        if project_index.files[c][0] != language:
            continue
        for line in project_index.code(c):
            if "__dict__" in line or setattr_.search(line) or (tuple_value.search(line) and re.search(target, line.split("=")[0])):
                return True
    return False


def _config_field(context: _Context, x: str) -> bool:
    """P4: `self.x`/`this.x` whose every assignment in the analysed files of the language is an env/config read
    (a constructor parameter default earns nothing: the field is assigned from the parameter)."""
    m = re.fullmatch(r"(?:self|this)\.([A-Za-z_]\w*)", x)
    if m is None or context.index is None:
        return False
    key = ("campo_config", context.language, m.group(1))
    project_index = context.index
    if key not in project_index._summaries:
        assign = re.compile(r"(?<![\w$])(?:self|this)\s*\.\s*" + re.escape(m.group(1)) + r"\s*(?:[-+*/%|&^]|\?\?|\|\||//)?=(?![=>])(.*)")
        other = re.compile(r"\.\s*" + re.escape(m.group(1)) + r"\s*(?:[-+*/%|&^]|\?\?|\|\||//)?=(?![=>])")
        ok, seen = not _field_rebound_indirect(project_index, context.language, m.group(1)), False
        for c in sorted(project_index.with_word(m.group(1))):
            if project_index.files[c][0] != context.language:
                continue
            for k, line in enumerate(project_index.code(c)):
                a = assign.search(line)
                if a:
                    seen = True
                    rest = _statement(project_index.files[c][1], k)
                    rest = rest[rest.find("=", a.start()) + 1:].strip().rstrip(";")
                    if not (_READ_CONFIG.search(rest) and _data_names(_without_config(rest)) == []):
                        ok = False
                elif other.search(line):
                    ok = False  # rebound through another receiver
        project_index._summaries[key] = ok and seen
    return project_index._summaries[key]


def _definition_literal(context: _Context, name: str, lit: str | None = None) -> tuple[_Context, str] | None:
    """Shared 'trusted base' predicate (literal constants); keep name and signature stable.
    (defining file view, defined name) of a proven literal constant: in the file itself (M2a), or (item 5)
    imported from an analysed file that binds it immutably to a literal (TS named import, Python `from m import`,
    Java static import, Go `pkg.Name`, Rust `use crate::m::NAME`). Never rebound: TS/Java/Go/Rust bindings are
    immutable, and the Python form checks every analysed file."""
    shape = _CONST_LITERAL.get(context.language)
    if shape is None:
        return None
    if lit is not None:
        shape = shape.replace("@lit@", lit)
    file = _file_context(context)
    key = ("definicao_literal", name, lit)
    if key not in file._texts:
        finding = None
        if re.fullmatch(r"[A-Za-z_]\w*", name) and _constant_literal_in(file, name, shape):
            finding = (file, name)
        elif file.index is not None and not _defined_in_file(file, name):
            origin = _origin_imported(file, name)
            if origin is not None:
                other = _ctx_file(file, origin[0])
                if _constant_literal_in(other, origin[1], shape):
                    finding = (other, origin[1])
        file._texts[key] = finding
    return file._texts[key]


def _ctx_file(context: _Context, c: str) -> _Context:
    project_index = context.index
    key = ("arquivo_ctx", c, context.lens.id if context.lens is not None else None)
    if key not in project_index._summaries:
        lines = project_index.files[c][1]
        project_index._summaries[key] = _Context(project_index.files[c][0], lines, [_logic(lines, i) for i in range(len(lines))],
                                        "\n".join(lines), context.lens, project_index, project_index.code(c), c)
    return project_index._summaries[key]


def _defined_in_file(file: _Context, name: str) -> bool:
    """`name` (its first segment) is bound somewhere in the file other than by an import."""
    first = name.split(".")[0]
    word = re.compile(r"(?<![\w$.])" + re.escape(first) + r"(?![\w$])")
    return any(word.search(l) and _reassigns(l, first) and not re.match(r"\s*(?:import|from|use)\b", l)
               for l in file.code)


def _resolve_module(file: _Context, candidates: list[str]) -> str | None:
    """The single analysed file among candidate paths (exact first, then a unique path suffix)."""
    files = file.index.files
    for c in candidates:
        if c in files:
            return c
    for c in candidates:
        suffix = "/" + c.lstrip("./")
        findings = [a for a in files if a.endswith(suffix) or a == c.lstrip("./")]
        if len(findings) == 1:
            return findings[0]
    return None


def _origin_imported(file: _Context, name: str) -> tuple[str, str] | None:
    """Item 5: (defining file, defined name) of an imported name, when the import resolves to one analysed file."""
    lang, text, here = file.language, "\n".join(file.code), posixpath.dirname(file.path)
    if lang == "typescript" and re.fullmatch(r"[A-Za-z_$][\w$]*", name):
        for m in re.finditer(r"\bimport\s*\{([^}]*)\}\s*from\s*[\"'](\.{1,2}/[^\"']+)[\"']", "\n".join(file.lines)):
            for item in m.group(1).split(","):
                parts = item.split()
                if parts and parts[-1] == name and (len(parts) == 1 or (len(parts) == 3 and parts[1] == "as")):
                    base = posixpath.normpath(posixpath.join(here, m.group(2)))
                    c = _resolve_module(file, [base + x for x in ("", ".ts", ".tsx", ".js", "/index.ts")])
                    return (c, parts[0]) if c else None
    elif lang == "python" and re.fullmatch(r"[A-Za-z_]\w*", name):
        for m in re.finditer(r"^\s*from\s+(\.*)([\w.]*)\s+import\s+\(?([\w ,]+)\)?\s*$", text, re.M):
            for item in m.group(3).split(","):
                parts = item.split()
                if parts and parts[-1] == name and (len(parts) == 1 or (len(parts) == 3 and parts[1] == "as")):
                    module = m.group(2).replace(".", "/")
                    if m.group(1):
                        base = here
                        for _ in range(len(m.group(1)) - 1):
                            base = posixpath.dirname(base)
                        paths = [posixpath.join(base, module) + ".py", posixpath.join(base, module, "__init__.py")]
                    else:
                        paths = [module + ".py", module + "/__init__.py"]
                    c = _resolve_module(file, paths)
                    return (c, parts[0]) if c else None
    elif lang == "java" and re.fullmatch(r"[A-Za-z_]\w*", name):
        m = re.search(r"^\s*import\s+static\s+([\w.]+)\.([A-Z]\w*)\.(?:" + re.escape(name) + r"|\*)\s*;", text, re.M)
        if m:
            c = _resolve_module(file, [m.group(1).replace(".", "/") + "/" + m.group(2) + ".java", m.group(2) + ".java"])
            return (c, name) if c else None
    elif lang == "go":
        m = re.fullmatch(r"([a-z_]\w*)\.([A-Za-z_]\w*)", name)
        if m:
            path = next((g.group("p") for g in re.finditer(
                r"^\s*(?:import\s+)?(?:(?P<a>[A-Za-z_]\w*)\s+)?\"(?P<p>[\w./-]+)\"\s*$", text, re.M)
                if (g.group("a") or g.group("p").rsplit("/", 1)[-1]) == m.group(1)), None)
            if path is None:
                return None
            # L2: the package directory is the one whose whole path is a path suffix of the import path; several
            # such directories (or none) give no credit
            directories = {posixpath.dirname(c) for c, (l, _) in file.index.files.items() if l == "go"}
            directories = {d for d in directories if d and (path == d or path.endswith("/" + d))}
            if len(directories) != 1:
                return None
            folder = directories.pop()
            define = [c for c, (l, lines) in sorted(file.index.files.items()) if l == "go"
                       and posixpath.dirname(c) == folder
                       and any(re.match(r"\s*(?:const\s+)?" + re.escape(m.group(2)) + r"\b[^=\n]*=", x) for x in lines)]
            return (define[0], m.group(2)) if len(define) == 1 else None
    elif lang == "rust" and re.fullmatch(r"[A-Za-z_]\w*", name):
        for m in re.finditer(r"^\s*(?:pub\s+)?use\s+(crate|super|self)::((?:\w+::)*)(?:\{([^}]*)\}|(\w+))(?:\s+as\s+(\w+))?\s*;", text, re.M):
            items = [x.strip() for x in (m.group(3) or m.group(4)).split(",")]
            target = next((x.split()[0] for x in items if (x.split()[-1] if x.split() else "") == name), None)
            if m.group(4) and m.group(5):
                target = m.group(4) if m.group(5) == name else None
            if target is None:
                continue
            module = m.group(2).rstrip(":").replace("::", "/")
            if not module:
                return None
            base = "src/" if m.group(1) == "crate" else here + "/"
            c = _resolve_module(file, [base + module + ".rs", base + module + "/mod.rs"])
            return (c, target) if c else None
    return None


def _literal_multiline(file: _Context, j: int) -> str:
    """R-b: a Go raw string / TS template with no `${` opened at the end of definition line j and closed on a later
    line, folded into one line (`= \x60...\x60`) so the single-line literal forms apply; otherwise line j itself."""
    line = file.lines[j]
    if file.language not in ("go", "typescript") or not re.search(r"=\s*\x60[^\x60]*$", line):
        return line
    for k in range(j + 1, min(len(file.lines), j + 200)):
        closure = file.lines[k].find("\x60")
        if closure >= 0:
            body = " ".join(file.lines[j + 1:k]) + " " + file.lines[k][:closure]
            if "${" in body or "\\" in body:
                return line
            # (a bare `$` such as a `$1` placeholder is plain text once `${` is excluded; dropped only for the match)
            return line.rstrip() + body.replace("$", "") + file.lines[k][closure:]
    return line


def _constant_literal_in(file: _Context, name: str, shape: str) -> bool:
    if file.index is not None:  # one prefiltered regex per line: 1/8 unit per line, like the other whole-file scans
        file.index.spend(len(file.code) // 8 + 1)
    context, code = file, file.code
    word = re.compile(r"(?<![\w$.])" + re.escape(name) + r"(?![\w$])")
    bindings = [j for j in range(len(code)) if word.search(code[j]) and _reassigns(code[j], name)]
    if len(bindings) != 1 or file._key("funcao", bindings[0])[0] == "funcao":
        return False
    j = bindings[0]
    if context.language == "java" and not (re.search(r"\bstatic\b", code[j]) and re.search(r"\bfinal\b", code[j])):
        return False
    if context.language == "go" and not (re.match(r"\s*const\b", code[j]) or _in_block_const(code, j)):
        return False
    if not re.match(shape.replace("@n@", re.escape(name)).replace("@lit@", _LIT), _literal_multiline(file, j)):
        return False
    if context.language == "python":
        if file.index is None:
            return False
        n = re.escape(name)
        rebinds = re.compile(r"\bglobal\s+(?:\w+\s*,\s*){0,20}" + n + r"\b|\bsetattr\s*\(|\." + n + r"\s*(?:[-+*/%&|^]|//|\*\*|<<|>>)?=(?!=)")
        for c in sorted(file.index.with_word(name)):
            if file.index.files[c][0] == "python" and any(rebinds.search(l) for l in file.index.code(c)):
                return False
        if _computed_rebinding(file):
            return False
    return True


def _shadowed_until(context: _Context, name: str, j: int) -> bool:
    """M2a/M5 (L1, L2): `name` occurs in a binding position anywhere in its file other than its own single
    top-level definition (conservative whole-file scan; `j` is unused): in any parameter list (types, defaults,
    destructuring and rest included), or as a local, loop target, catch / pattern binding, lambda or closure
    parameter, Go `var (` member or result, or a second declaration. A precise scope would keep leaking."""
    file = _file_context(context)
    key = ("sombreado_arquivo", name)
    if key not in file._searches:
        if name in _parameter_identifiers(file):
            file._searches[key] = True
        else:
            if file.index is not None:  # prefiltered by one word regex per line: 1/8 unit per line
                file.index.spend(len(file.code) // 8 + 1)
            word = re.compile(r"(?<![\w$.])" + re.escape(name) + r"(?![\w$])")
            bindings = [k for k, line in enumerate(file.code)
                        if word.search(_without_texts(line)) and _line_binds(file, line, name, word)]
            file._searches[key] = len(bindings) > 1
    return file._searches[key]


_TYPES_GO = r"(?:\[(?:[^\[\]]|\[[^\[\]]{0,120}\]){0,300}\])?"  # optional type-parameter list (generics); C7-4:
# it may span lines (the header text searched is a 120-char window, so the scan stays bounded)
_HEADER_GO = re.compile(r"\bfunc\s*$|\bfunc\s+\w+\s*" + _TYPES_GO + r"\s*$|\bfunc\s*\([^()\n]*\)\s*\w+\s*"
                           + _TYPES_GO + r"\s*$")
_NOT_HEADER = frozenset("if while for switch return elif and or not in with sizeof typeof await yield else case "
                           "assert print throw new do match when catch synchronized".split())


def _parameter_identifiers(file: _Context) -> frozenset[str]:
    """Every identifier inside any parameter list of the file (headers joined until their parentheses balance;
    a list still open after 80 lines contributes everything it spans)."""
    key = ("identificadores_de_parametros",)
    if key in file._searches:
        return file._searches[key]
    lang = file.language
    text = "\n".join(_without_texts(l) for l in file.code)
    names, closures_func = set(), set()
    if file.index is not None:  # deterministic budget: the scans below are linear in the file
        file.index.spend(len(file.code) // 8 + len(text) // 64 + 1)
    closure, stack = {}, []
    for k, ch in enumerate(text):
        if ch == "(":
            stack.append(k)
        elif ch == ")" and stack:
            closure[stack.pop()] = k
    end_line = [m.start() for m in re.finditer("\n", text)] + [len(text)]
    opening_positions = []  # merged spans of lists still open after 80 lines
    next_item = re.compile(r"\s*(?:->\s*[^{\n]{1,150}?)?(?::\s*[^{;=\n]{0,200}?)?(?:\bthrows\b[^{;\n]{1,200}?)?"
                          r"\s*(?:\{|=>|->)")
    for m in re.finditer(r"\(", text):
        p = m.start()
        before = text[max(0, p - 120):p]
        word = re.search(r"([A-Za-z_$][\w$]*)\s*$", before)
        if lang == "python":
            header = re.search(r"\b(?:def|class)\s+\w+\s*$|\blambda\s*$", before) is not None
        elif lang == "go":
            header = _HEADER_GO.search(before) is not None \
                or (re.search(r"\)\s*$", before) is not None and (p - len(before) + re.search(r"\)\s*$", before).start()) in closures_func)
        elif lang == "rust":
            header = re.search(r"\bfn\s+\w+\s*(?:<[^<>\n]{0,200}>)?\s*$", before) is not None
        else:
            header = None
        k = closure.get(p)
        line_p = bisect_left(end_line, p)
        if k is not None and bisect_left(end_line, k) - line_p >= 80:
            k = None
        if k is None:  # still open after 80 lines (or never closed): the span up to there counts whole
            k = end_line[min(line_p + 80, len(end_line) - 1)]
            level = 1
        else:
            level = 0
        opened = level != 0
        if header is None:  # TS / Java: a list followed by a body, an arrow or a return/throws clause
            header = (word is None or word.group(1) not in _NOT_HEADER) and (
                opened or next_item.match(text, k + 1) is not None)
        if opened:
            if opening_positions and p <= opening_positions[-1][1]:
                opening_positions[-1] = (opening_positions[-1][0], max(opening_positions[-1][1], k))
            else:
                opening_positions.append((p + 1, k))
        elif header:
            names.update(re.findall(r"[A-Za-z_$][\w$]*", text[p + 1:k]))
            if lang == "go" and not opened:
                closures_func.add(k)
    for start_index, end in opening_positions:
        names.update(re.findall(r"[A-Za-z_$][\w$]*", text[start_index:end]))
    file._searches[key] = frozenset(names)
    return file._searches[key]


def _line_binds(file: _Context, line: str, name: str, word: re.Pattern) -> bool:
    """Line binds `name` (any form but parameter lists, which `_parameter_identifiers` covers)."""
    text, n, lang = _without_texts(line), re.escape(name), file.language
    loop = re.match(r"\s*(?:\}\s*)?(?:for|foreach)\b\s*\(?(?P<t>.*?)(?:\s(?:in|of)\s|:=|(?<![:<>=!]):(?!:)|$)", text)
    if loop:
        if word.search(loop.group("t")):
            return True
    elif _reassigns(line, name):
        return True
    declaration = (r"(?<![\w.$])(?!(?:in|of|is|not|and|or|return|else|case|yield|await|new|throw|typeof|instanceof|"
                  r"import|from|as|if|while|elif|assert|del|print|go|defer|chan)\s)[A-Za-z_][\w.]*"
                  r"(?:<[^<>\n]{0,80}>)?(?:\[\])*\s+" + n + r"\s*[,);=:]|\b(?:var|let|const|val)\s+(?:mut\s+)?" + n + r"\b")
    shapes = [declaration,
              r"\bcatch\s*\([^()\n]{0,200}?(?<![\w$.])" + n + r"(?![\w$])",
              r"\binstanceof\s+[\w.<>\[\]]+\s+" + n + r"\b",
              r"\bcase\s+[\w.<>\[\]]+\s+" + n + r"\b",
              r"(?<![\w$.])" + n + r"\s*(?:=>|->)",
              r"\([^()\n]{0,200}\)\s*(?::[^=;{\n]{0,60})?(?:=>|->)"]
    if lang == "rust":
        shapes.append(r"\|[^|\n]{0,200}\|")
    if lang == "python":
        shapes += [r"\blambda\b[^:\n]{0,200}?(?<![\w.])" + n + r"\b", r"\bfor\s+(?:(?!\bin\b)[^\n]){0,80}?(?<![\w.])" + n + r"\b"]
    if lang == "go":
        shapes.append(r"^\s*" + n + r"(?:\s*,\s*\w+)*\s+[\w.*\[\]]+\s*$")
    for shape in shapes:
        for m in re.finditer(shape, text):
            if word.search(m.group(0)) or shape is declaration:
                return True
    return False


def _lists_visible(context: _Context, i: int) -> str:
    """`indice.listas` without the collections whose name is rebound between the top level and line i (L2)."""
    lists = context.index.lists(context.path) if context.index is not None else "(?!)"
    prefix = r"(?:(?:self|this|cls)\.)?(?:"
    if lists == "(?!)" or not lists.startswith(prefix):
        return lists
    names = [n for n in lists[len(prefix):-1].split("|") if not _shadowed_until(context, n, i)]
    return prefix + "|".join(names) + ")" if names else "(?!)"


def _in_block_const(code: list[str], j: int) -> bool:
    """Go: line j sits inside a `const ( … )` block."""
    for x in range(j - 1, -1, -1):
        line = code[x].strip()
        if re.fullmatch(r"const\s*\(", line):
            return True
        if line == ")" or re.match(r"(?:var|func|type|import)\b", line):
            return False
    return False


_SERIALIZES_TS = re.compile(r"(?:JSON\.stringify|\bres\.(?:status\(\s*\d+\s*\)\.)?(?:json|send))\(\s*")
_KEY_SECRET = re.compile(r"(?i)pass(?:wd|word)?|pwd|senha|secret|segredo|api_?key|apikey|credential|credencial|token|"
                            r"private_?key|hash|salt|cvv|cvc|ssn|cpf|card_?number|cartao")


def _only_projections(context: _Context, i: int) -> bool:
    """M8a (K14b): line i is a secret-named field of a TS interface/type (the compound sink), and every whole-value
    serialization in the file (`JSON.stringify(x)`, `res.json(x)`, `res.send(x)`, `{...x}` inside them) serializes
    a name bound once in its function from a projection helper. Inline literals without spread are left to the
    ordinary sinks."""
    if not re.match(r"\s*(?:readonly\s+)?[\w$]+\??\s*:", context.code[i]) or not _in_type_ts(context.code, i):
        return False
    found = False
    for j, line in enumerate(context.code):
        for m in _SERIALIZES_TS.finditer(line):
            found = True
            rest = line[m.end():]
            if rest.startswith("{"):
                body = rest[:_end_grouping(_blind(rest))]
                names = re.findall(r"\.\.\.\s*([A-Za-z_$][\w$]*)", body)
                if "..." in body and len(names) != body.count("..."):
                    return False
            else:
                n = re.match(r"([A-Za-z_$][\w$]*)\s*[),]", rest)
                if not n:
                    return False
                names = [n.group(1)]
            if not all(_from_projection(context, name, j) for name in names):
                return False
    return found


def _in_type_ts(code: list[str], i: int) -> bool:
    """Line i is a member of a TS `interface X {` / `type X = {` declaration."""
    level = 0
    for k in range(i - 1, max(-1, i - 200), -1):
        stripped = _without_texts(code[k])
        level += stripped.count("}") - stripped.count("{")
        if level < 0:
            return re.match(r"\s*(?:export\s+)?(?:declare\s+)?(?:interface\s+[\w$]+[^{]*|type\s+[\w$]+\s*(?:<[^>]*>)?\s*=\s*)\{",
                            code[k]) is not None
    return False


def _from_projection(context: _Context, name: str, j: int) -> bool:
    """`name` is bound exactly once in its function, before line j, by `const nome = [await] f(..)` where f is a
    same-file non-exported function of an ES module whose every return is an object literal with no spread and no
    secret-named key or value."""
    start_index, end, own = _scope(context, j)
    if not own or context.index is None:
        return False
    code = context.code
    bindings = [k for k in range(start_index, end + 1) if _reassigns(code[k], name)]
    if len(bindings) != 1 or bindings[0] >= j:
        return False
    m = re.match(r"\s*const\s+" + re.escape(name) + r"\s*(?::[^=\n]{1,60})?=\s*(?:await\s+)?(?P<f>[A-Za-z_$][\w$]*)\(",
                 code[bindings[0]])
    if not m:
        return False
    f = m.group("f")
    defs = [(a, b) for n, a, b in context.index.functions(context.path) if n == f]
    if len(defs) != 1 or not _private(context, f, defs[0][0]):
        return False
    a, b = defs[0]
    text = "\n".join(context.lines[a:b + 1])
    blind = _blind(text)
    opens = blind.find("(", blind.find(f))
    if opens < 0:
        return False
    body = text[opens + _call_end(blind[opens:]):]
    returns = list(re.finditer(r"\breturn\b", _blind(body)))
    objects = list(re.finditer(r"\breturn\s*\{(?P<o>[^{}]*)\}\s*;?", body))
    if not returns or len(objects) != len(returns):
        return False
    for o in objects:
        content = o.group("o")
        if "..." in content or _KEY_SECRET.search(content):
            return False
        keys = [x.split(":")[0].strip() for x in content.split(",") if x.strip()]
        if any(not re.fullmatch(r"[\w$]+", c) for c in keys):
            return False
    return True


def _query_constant(context: _Context, expression: str, j: int) -> bool:
    """M5: `M.get(k)` / `M.getOrDefault(k, "lit")` / `M[k]` on an immutable literal map is constant data whatever k
    is (a nested call included)."""
    if context.index is None:
        return False
    lists = _lists_visible(context, j)
    m = re.fullmatch(r"(?P<m>" + lists + r")\s*(?:\.(?P<f>get|getOrDefault)\(|\[)", expression[:expression.find("(") + 1]
                     if "(" in expression else "") if lists != "(?!)" else None
    if not m:
        return False
    opens = m.end() - 1
    end = opens + _call_end(_blind(expression)[opens:])
    if expression[end:].strip():
        return False
    args = _arguments(_blind(expression)[opens:end])
    if m.group("f") == "get":
        return len(args) == 1
    if len(args) != 2:
        return False
    pattern = expression[opens + 1 + len(args[0]) + 1:end - 1].strip()
    return re.fullmatch(r"\"[^\"\n]*\"|'[^'\n]*'|\d+", pattern) is not None


def _without_queries_constants(context: _Context, text: str, j: int) -> str:
    """P1a: each `M.get(k)` / `M.getOrDefault(k, "lit")` on an immutable literal map (M5) becomes a literal."""
    lists = _lists_visible(context, j) if context.index is not None else "(?!)"
    if lists == "(?!)":
        return text
    for _ in range(8):
        m = re.search(r"(?<![\w.$])(?:" + lists + r")\s*\.\s*(?:get|getOrDefault)\(", text)
        if not m:
            break
        end = m.start() + _call_end(_blind(text[m.start():]))
        if not _query_constant(context, text[m.start():end], j):
            break
        text = text[:m.start()] + '""' + text[end:]
    return text


def _private(context: _Context, name: str, start_index: int) -> bool:
    """The function defined at line ini can only be reached through direct calls in its own file: a Java `private`
    method in a file without reflection, or a non-exported top-level function of a TS/JS ES module without
    CommonJS exports or eval. Never decorated/annotated. Go (package-visible), Python (`_name` is a convention,
    importable and reachable by dynamic dispatch) and Rust (child modules, `include!`, `#[path]`, macros) get no
    credit: unanalysed files may call them (no closed world)."""
    lang, code = context.language, context.code
    head = _without_texts(code[start_index])
    previous = next((code[j].strip() for j in range(start_index - 1, -1, -1) if code[j].strip()), "")
    if previous.startswith(("@", "#[")) and not previous.startswith("#[inline"):
        return False
    text = "\n".join(code)
    if lang == "java":
        reflection = re.compile(r"\b(?:getDeclaredMethods?|setAccessible|invoke|getMethods?|MethodHandles)\b")
        index = context.index
        if not re.search(r"\bprivate\b", head) or reflection.search(text):
            return False
        if index is None:
            return True
        if ("reflexao_java",) not in index._summaries:  # reflection anywhere in the analysed Java files
            index.spend(sum(len(lines) for l, lines in index.files.values() if l == "java") // 8)
            index._summaries[("reflexao_java",)] = any(
                reflection.search("\n".join(index.code(c))) for c, (l, _) in index.files.items() if l == "java")
        return not index._summaries[("reflexao_java",)]
    if lang == "typescript":
        n = re.escape(name)
        return (bool(re.match(r"(?:async\s+)?function\s*\*?\s*" + n + r"\b", code[start_index]))
                and any(re.match(r"(?:import|export)\b", line) for line in code)
                and not re.search(r"\bmodule\.exports\b|(?<![\w$.])exports\s*(?:\.|\[)|\beval\s*\(|\bnew\s+Function\b"
                                  r"|\bFunction\s*\(", text)
                and not re.search(r"\bexport\s*(?:default\s+" + n + r"\b|\{[^}]*\b" + n + r"\b)", text))
    return False


def _all_callers_protected(context: _Context, value: str, i: int) -> bool:
    """`value` is a never-reassigned parameter of a private function referenced only by direct calls in its own
    file, and every call site passes a literal or a value protected at that call site."""
    start_index, end, own = _scope(context, i)
    if not own or context.index is None or context.path not in context.index.files:
        return False
    if _last_assignment(context, value, start_index, i) is not None:
        return False
    names = [n for n, a, _ in context.index.functions(context.path) if a == start_index]
    if len(names) != 1:
        return False
    name = names[0]
    if sum(1 for n, _, _ in context.index.functions(context.path) if n == name) != 1:
        return False
    params = _parameters(context.language, context.code, start_index, name)
    if value not in params or not _private(context, name, start_index):
        return False
    position = params.index(value)
    ref = re.compile(r"(?<![\w$])" + re.escape(name) + r"(?![\w$])")
    if context.index.cited_outside(name, context.path):
        return False
    calls = []
    for j, line in enumerate(context.code):
        blind = _blind(line)
        for m in ref.finditer(blind):
            if j == start_index:
                continue
            before = blind[:m.start()]
            if not blind[m.end():].lstrip().startswith("(") or re.search(r"(?:::|\bfunction|\bdef|\bfn|\bfunc)\s*$", before):
                return False
            if before.rstrip().endswith(".") and not re.search(r"\b(?:this|self)\s*\.\s*$", before):
                return False
            if start_index <= j <= end:
                return False  # recursion
            calls.append((j, m.start()))
    if not calls:
        return False
    for j, start in calls:
        blind = _blind(context.code[j])[start:]
        opens = blind.find("(")
        positions, k = [], opens + 1
        for part in _arguments(blind[opens:opens + _call_end(blind[opens:])]):
            positions.append((k, k + len(part)))
            k += len(part) + 1
        if position >= len(positions):
            return False
        a, b = positions[position]
        argument = context.code[j][start + a:start + b].strip()
        if re.fullmatch(r"\"[^\"\n]*\"|'[^'\n]*'|\d+", argument):
            continue
        if _query_constant(context, argument, j):
            continue
        if not re.fullmatch(r"[A-Za-z_]\w*", argument) or not _protected(context, argument, j):
            return False
    return True


_CALL_LOCAL = re.compile(r"(?<![\w$.])((?:self|this)\.)?([a-z_]\w*)\s*\(")


def _awaited(text: str, start: int, end: int) -> bool:
    return bool(re.search(r"\bawait\s*$", text[:start]) or re.match(r"\s*\.await\b", text[end:]))


def _without_helpers(context: _Context, text: str, line: int) -> tuple[str, bool]:
    """Remove calls to local helpers whose every returned value is checked for the lens."""
    removed, k = False, 0
    while k < len(text):
        m = _CALL_LOCAL.search(text, k)
        if not m:
            break
        if context.index.summary(context.lens, context.language, m.group(2), context.path,
                                  m.group(1), line,
                                  _awaited(text, m.start(), m.start() + _call_end(text[m.start():]))).returns_value:
            end = m.start() + _call_end(text[m.start():])
            text, removed = text[:m.start()] + " " + text[end:], True
            k = m.start() + 1
        else:
            k = m.end()
    return text, removed


# Bounded nesting of parentheses (4 levels) without `;`: alternatives are disjoint, so no catastrophic backtracking.
_NESTED = r"[^;()]*"
for _ in range(3):
    _NESTED = r"(?:[^;()]|\(" + _NESTED + r"\))*"
_CONSTRUCTION = {
    ("caminho", "java"): re.compile(r"(?:new\s+File\(|Paths\.get\(|Path\.of\(|[\w.]+\.resolve\()[^;()]*\)"
                                    r"(?:\.toAbsolutePath\(\))?(?:\.normalize\(\))?\s*;\s*"),
    ("caminho", "typescript"): re.compile(r"(?:await\s+)?path\.(?:resolve|join|normalize)\([^;()]*\)\s*;?\s*"),
    ("desserializacao", "java"): re.compile(r"new\s+ObjectInputStream\(" + _NESTED + r"\)\s*;\s*"),
    ("caminho", "python"): re.compile(r"(?:(?:os\.path\.)?(?:realpath|abspath|normpath)\((?:[^()]|\((?:[^()]|\([^()]*\))*\))*\)"
                                      r"|\((?:[^()]|\([^()]*\))*\)\.resolve\(\))\s*"),
    ("caminho", "go"): re.compile(r"filepath\.(?:Join|Clean|Abs)\((?:[^()]|\((?:[^()]|\([^()]*\))*\))*\)\s*"),
    ("caminho", "rust"): re.compile(
        r"(?:(?:[\w.&]+|(?:Path|PathBuf)::(?:new|from)\(\s*&?[\w.]+\s*\))\.join\([^()]*\)\.canonicalize\(\)"
        r"|fs::canonicalize\(\s*(?:[\w.&]+|(?:Path|PathBuf)::(?:new|from)\(\s*&?[\w.]+\s*\))\.join\([^()]*\)\s*\))"
        r"\s*(?:\.ok\(\)|\.map_err\([^;]*\))?\s*\?\s*;\s*"),
}


def _verified_in_next(context: _Context, i: int) -> bool:
    """`T = <pure construction>` whose very next statement is the lens guard on T: T is checked before any use, so
    the construction itself is not reachable with unchecked data."""
    if _CONSTRUCTION.get((context.lens.id, context.language)) is None:
        return False
    code = context.code
    for _ in range(20):  # the sink may sit on a continuation line of the declaration
        if i == 0 or (context.logical[i - 1][1] < i and not code[i - 1].rstrip().endswith("=")):
            break
        i -= 1
    return _construction_verified(context, i) is not None


_NESTED_OIS = re.compile(r"\bnew\s+ObjectInputStream\(")
_TRY_RESOURCE = re.compile(r"\s*try\s*\(\s*(?:final\s+)?[\w.<>\[\]]{1,80}\s+(?P<t>\w+)\s*=\s*")


def _construction_verified(context: _Context, i: int) -> str | None:
    """K6: line i starts `T = <pure construction>` (or a single-resource try-with-resources header) and the very
    next statement, in the same block at any depth (the first body statement for `try (..) {`), is the lens guard on
    T. Returns T."""
    construction = _CONSTRUCTION.get((context.lens.id, context.language))
    code = context.code
    if construction is None:
        return None
    declaration = "\n".join(context.lines[i:min(len(code), max(context.logical[i][1], i + 5)) + 1])
    declaration = declaration[:declaration.find(";") if ";" in declaration else len(declaration)]
    if context.lens.id == "desserializacao" and (len(_NESTED_OIS.findall(declaration)) > 1 or re.search(
            r"\.(?:readObject|readUnshared)\(", declaration)):
        return None  # an unfiltered deserialization nested in the constructor argument
    resource = _TRY_RESOURCE.match(code[i])
    if resource:
        end = next((x for x in range(i, min(i + 6, len(code))) if _without_texts(code[x]).rstrip().endswith("{")), None)
        if end is None:
            return None
        text = _without_comment_final("\n".join(code[i:end + 1]))[resource.end():].rstrip()
        if not text.endswith("{") or not construction.fullmatch(re.sub(r"\)\s*\{$", "", text).strip() + ";"):
            return None
        t = resource.group("t")
        j = next((x for x in range(end + 1, min(end + 40, len(code))) if code[x].strip()), None)
        if j is None or _indent(code[j]) <= _indent(code[i]) or not _lens_guard(context, t, j, i):
            return None
        return t
    m = _ASSIGNMENT.match(code[i])
    if not m or re.match(r"\s*(?:try|for|using|if|while)\b", code[i]):
        return None
    end = context.logical[i][1]
    for _ in range(20):  # a declaration left open (`T x =`) continues on the next logical line
        if end + 1 >= len(code) or not code[end].rstrip().endswith("=") or code[end].rstrip().endswith(
                ("==", "!=", "<=", ">=")):
            break
        end = context.logical[end + 1][1]
    text = "\n".join(context.lines[i:end + 1])
    if not construction.fullmatch(_without_comment_final(text[m.end():]).strip()):
        return None
    t = m.group("t")
    for _ in range(2):  # the guard, or `r = relative(B, t)` and then the guard on r
        j = next((x for x in range(end + 1, min(end + 40, len(code))) if code[x].strip()), None)
        if j is None or _indent(code[j]) != _indent(code[i]) or code[j].lstrip().startswith("}"):
            return None
        # consecutive statements at the same indentation of the same function: the same block, at any depth
        if _scope(context, j)[:2] != _scope(context, i)[:2]:
            return None
        if _lens_guard(context, t, j, i):
            return t
        binding = _RELATIVE.get(context.language, (None, None))[1]
        if binding is None or not re.match(binding.replace("@r@", r"[\w$]+").replace("@v@", re.escape(t)),
                                           context.logical[j][0]):
            return None
        end = context.logical[j][1]
    return None


def _all_definition_verified(context: _Context, value: str, i: int) -> bool:
    """K6: every write of `value` in its function is a construction immediately followed by the lens guard, and
    `value` is not used (nor a parameter) before its first definition: every value it can hold was checked."""
    if _CONSTRUCTION.get((context.lens.id, context.language)) is None:
        return False
    start_index, end, own = _scope(context, i)
    if not own:
        return False
    code = context.code
    definitions = [k for k in range(start_index + 1, end + 1) if _reassigns(code[k], value)]
    if not definitions or min(definitions) >= i:
        return False
    ref = re.compile(r"(?<![\w.$])" + re.escape(value) + r"(?![\w$])")
    if any(ref.search(_without_texts(code[k])) for k in range(start_index, min(definitions))):
        return False
    return all(_construction_verified(context, k) == value for k in definitions)


def _without_comment_final(text: str) -> str:
    return re.sub(r"\s*//[^\n]*$", "", text)


def _via_helper(sinks, context: _Context, i: int) -> bool:
    """Sink data checked through a local helper, a dominating early-exit guard, an allowlist or composed SQL."""
    if context.index is None or context.lens is None:
        return False
    if _verified_in_next(context, i):
        return True
    if context.lens.id == "caminho" and _c8_line(sinks, context, i):  # cycle 8 (caminho)
        return True
    if _ga_api_safe(context, sinks, i):
        return True  # G-C (cycle 8): framework API confining the name to a trusted directory
    if _gb_credit(context, sinks, i):
        return True  # cycle 8b: safe path idioms, joined-callback duplicates, inline helpers
    if context.lens.id == "injecao" and context.language == "typescript":
        if _validated_argv(context, i):
            return True
        alias = _CALL_EXEC.match(context.code[i])
        if alias and _alias_not_shell(context.code, alias.group("f")):
            return _call_argv_ok(context, i)  # an exec alias call: only a validated argv clears it
    if context.lens.id == "ssrf_xxe_redirect" and _origin_fixed(sinks, context, i):
        return True
    if context.lens.id == "ssrf_xxe_redirect" and _redirects_validated(sinks, context, i):  # P9 (cycle 8)
        return True
    if context.lens.id == "ssrf_xxe_redirect" and _xxe_hardened(context, i):  # C2/E1 (cycle 8)
        return True
    if context.lens.id == "ssrf_xxe_redirect" and _lxml_safe(sinks, context, i):  # C3 (cycle 8)
        return True
    if context.lens.id == "ssrf_xxe_redirect" and _g3_credit(sinks, context, i):  # G3 C1/C8/C4/C5/C9/C7 (cycle 8)
        return True
    if context.lens.id == "desserializacao" and _ois_filtered(context, i):  # D4 (cycle 8)
        return True
    if context.lens.id == "desserializacao" and _ptv_narrow(context, i):  # D5 (cycle 8)
        return True
    if context.lens.id == "desserializacao" and _unpickler_safe(sinks, context, i):  # D2 (cycle 8)
        return True
    if context.lens.id == "desserializacao" and _torch_safe(sinks, context, i):  # D3 (cycle 8)
        return True
    if context.lens.id == "desserializacao" and _yaml_schema_safe(sinks, context, i):  # D9 (cycle 8)
        return True
    if context.lens.id == "desserializacao" and _bincode_bounded(sinks, context, i):  # D10 (cycle 8)
        return True
    if context.lens.id == "segredos" and context.language == "rust" and _debug_redacted(context, i):
        return True
    if context.lens.id == "segredos" and context.language == "typescript" and _only_projections(context, i):
        return True
    if context.lens.id == "segredos":
        unmasked = _without_masks(context, context.logical[i][0])
        if unmasked is not None and not any(p.search(unmasked) for p in sinks):
            return True
    if context.lens.id == "segredos" and _seg_credit(sinks, context, i):  # C8: S2c, S3, S7, S8, X2
        return True
    if _credit_7b(sinks, context, i):  # cycle 7b recall-sink credits (see that block)
        return True
    declaration = _declaration(context, i)
    markers = context.lens.id == "injecao" and _without_markers(context, declaration) != declaration
    if markers:  # C3: before arrow-callback parameters are blanked (`(_, i) => ..`)
        declaration = _without_markers(context, declaration)
    logic = _reduce_roles(context, declaration)
    numeric = markers or (context.lens.id == "injecao" and _without_numeric(context, logic) != logic)
    if numeric:
        logic = _without_numeric(context, logic)
    if context.lens.id == "caminho" and context.language == "go":
        rooted = _rooted(context, logic)
        destination = _ASSIGNMENT.match(rooted)
        if rooted != logic and not _identifiers(rooted[destination.end():] if destination else rooted, None):
            return True
    if context.lens.id == "injecao":
        without_literals = _without_functions_literals(context, logic)
        if without_literals != logic:  # C1: calls of functions whose every result is a literal carry no data
            logic, numeric = without_literals, True
    if context.lens.id in _LENSES_SPAN:
        without_maps = _without_trusted_values(context, logic, i)
        if without_maps != logic:  # G-B/D/E: literal-map reads, principal ids and operator config carry no request data
            logic, numeric = without_maps, True
            remaining = _without_helpers(context, logic, i)[0]  # injection keeps receivers (C7-2 handle rule)
            if all(_protected(context, v, i) for v in _identifiers(remaining, None, context.lens.id == "injecao")):
                return True  # every other name of the statement is itself trusted
    text, removed = _without_helpers(context, logic, i)
    target, args = _candidates(text, None)
    args = _with_receivers(context, text, None, args)
    if removed and not args:
        return True
    datasets = [args]
    if context.lens.id in ("injecao", "desserializacao"):
        call = _CALL_SQL.search(text) if context.lens.id == "injecao" else None
        if call is None:
            findings = [m for m in (p.search(text) for p in sinks) if m]
            call = min(findings, key=lambda m: m.start()) if findings else None
        receiver = _call_receiver(text, call.start()) if call and context.lens.id == "injecao" else ""
        if receiver and not _receiver_handle(context, receiver) and not _qualifier(context, receiver) and not all(
                _protected(context, v, i) for v in (_identifiers(receiver, None, True) or [receiver])):
            call = None  # C7-2: the object the query runs on is not a proven handle: no credit from its argument
        if call is not None:
            first = _first_argument(text[call.start():])
            if context.lens.id == "injecao" and _join_constant(context, _argument_integer(text[call.start():]), i):
                return True
            data = _identifiers(first, None, True)
            if numeric and not data and context.lens.id == "injecao" and first.strip():
                return True  # the query text is literals and integer conversions only
            datasets.append(data)
    for collection in datasets:
        if collection and all(_protected(context, v, i) for v in collection):
            return True
    if context.lens.id == "injecao" and target:
        # P1a: the sink is the builder's own assignment (judged as a whole statement): same proof as one write
        # (the whole statement: its continuation lines are part of the value, never just the matched line)
        integer = _without_functions_literals(context, _reduce_roles(context, _without_markers(
            context, _statement(context.lines, i))))
        m = _ASSIGNMENT.match(integer)
        if m and m.group("t") == target and not _truncated_statement(context.lines, i) \
                and _rhs_sql_safe(context, target, i, integer[m.end():], 1, i):
            return True
    return bool(target and _protected(context, target, i))


_ORIGIN_LITERAL = re.compile(r"https?://[A-Za-z0-9.-]{1,253}(?::\d{1,5})?(?:/[^\s\"'?#{}\\]{0,200})?")
_BASE_E_SLASH = (  # (?P<b>BASE) immediately followed by a literal "/" (P6a)
    re.compile(r"^\s*[fF][\"'](?:\{(?P<b>[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)?)\}/)"),  # G-E: `self.base` / `cfg.base`
    re.compile(r"^\s*\x60\$\{(?P<b>[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)?)\}/"),
    re.compile(r"^\s*&?(?P<b>[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)?)\s*\+\s*[\"']/"),  # item 5: Go `pkg.Name`
    re.compile(r"^\s*&?format!\(\s*\"\{(?P<b>[A-Za-z_]\w*)\}/"),
    re.compile(r"^\s*&?format!\(\s*\"\{\}/[^\"\n]*\"\s*,\s*&?(?P<b>[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)?)\s*[,)]"),
    re.compile(r"^\s*fmt\.Sprintf\(\s*\"%s/[^\"\n]*\"\s*,\s*(?P<b>[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)?)\s*[,)]"),
)


def _value_literal(context: _Context, name: str) -> str | None:
    """The string literal a proven constant (M2a/C7-2) is bound to."""
    definition = _definition_literal(context, name)
    if definition is None:
        return None
    file, name = definition
    word = re.compile(r"(?<![\w$.])" + re.escape(name) + r"(?![\w$])")
    for j, line in enumerate(file.code):
        if word.search(line) and _reassigns(line, name):
            m = re.search(r"=\s*(?:\"([^\"\\\n]*)\"|'([^'\\\n]*)'|\x60([^\x60$\\\n]*)\x60)", file.lines[j])
            return next((g for g in m.groups() if g is not None), None) if m else None
    return None


_METHODS_URI = frozenset({"path", "pathSegment", "queryParam", "queryParams", "build"})


def _uri_relative(context: _Context, call: str, argument: str) -> bool:
    """P6b: Spring `.uri(b -> b.path("/x").queryParam("k", v).build())` (only path/pathSegment/queryParam/queryParams/
    build) on a client of a file that configures `.baseUrl(..)`: the URI builder only adds a path and a query."""
    if context.language != "java" or not re.match(r"\.\s*uri\(", call):
        return False
    if not any(".baseUrl(" in l for l in context.code) and not (context.index is not None and any(
            context.index.files[c][0] == "java" and any(".baseUrl(" in l for l in context.index.code(c))
            for c in sorted(context.index.with_word("baseUrl")))):
        return False  # the client's base URL is configured in this file or (bean config) another analysed Java file
    m = re.fullmatch(r"\s*(\w+)\s*->\s*\1\s*((?:\.\s*\w+\s*\((?:[^()\n]|\([^()\n]*\)){0,200}\)\s*){1,20})", argument)
    if not m:
        return False
    methods = re.findall(r"\.\s*(\w+)\s*\(", _blind(m.group(2)))
    return bool(methods) and methods[-1] == "build" and all(x in _METHODS_URI for x in methods)


def _origin_fixed(sinks, context: _Context, i: int) -> bool:
    """P6a: every sink call on the line takes as URL `BASE + "/" + ...` (f-string, template, concat, format!,
    Sprintf), where BASE is a proven literal constant `scheme://host[:port][/path]` not shadowed: the authority is
    fixed whatever data follows the "/"."""
    logic = context.logical[i][0]
    findings = [m for p in sinks for m in p.finditer(logic)]
    if not findings:
        return False
    for m in findings:
        rest = logic[m.start():]
        if "(" not in rest:
            return False
        argument = _first_argument(rest)
        if _uri_relative(context, rest, argument):
            continue
        if context.lens.id in _LENSES_P4:  # G-E: an inline operator-config base (`current_app.config["X"]`, `settings.X`)
            read = _BASE_CONFIG_INLINE.search(argument)  # cycle 9: not a key written from request data
            if read and _READ_CONFIG.search(_without_config(read.group(0), context, i)) is None:
                argument = _BASE_CONFIG_INLINE.sub(_BASE_CONFIG, argument, count=1)
        base = next((b.group("b") for b in (f.match(argument) for f in _BASE_E_SLASH) if b), None)
        if base == _BASE_CONFIG:
            continue
        if base is None or _shadowed_until(context, base, i):
            return False
        if _config_base(context, base):
            continue
        value = _value_literal(context, base)
        if value is None or not _ORIGIN_LITERAL.fullmatch(value):
            return False
    return True


_BASE_CONFIG = "ANACONDA_BASE_CONFIG"
_BASE_CONFIG_INLINE = re.compile(r"(?<=^)(\s*&?)(?:" + _EXPR_CONFIG + r")|(?<=\{)\s*(?:" + _EXPR_CONFIG + r")\s*(?=\})")


def _config_base(context: _Context, base: str) -> bool:
    """P4 for ssrf (P6a): BASE is an immutable constant bound to an env/config read (optionally with literal or
    config fallbacks) or a `self.`/`this.` field only ever assigned from one: an operator-set origin, so data after
    the literal "/" cannot change the host."""
    if context.lens is None or context.lens.id not in _LENSES_P4:
        return False
    return (_definition_literal(context, base, _EXPR_CONFIG) is not None or _config_field(context, base)
            or _structural_config_field(context, base))


_ENV_RUST = (r"(?:std::)?env::var\(\s*\"[\w.-]+\"\s*\)\s*(?:\.map_err\([^()\n]{0,200}(?:\([^()\n]{0,80}\)[^()\n]{0,80}){0,3}\)\s*)?"
             r"(?:\?|\.unwrap\(\)|\.expect\(\s*\"[^\"\n]*\"\s*\)|\.unwrap_or(?:_default\(\)|\(\s*" + _LIT_CFG
             + r"(?:\.(?:to_string|to_owned|into)\(\))?\s*\)|_else\(\s*\|_\|\s*" + _LIT_CFG
             + r"(?:\.(?:to_string|to_owned|into)\(\))?\s*\)))"
             r"(?:\.(?:to_string|to_owned|into|clone)\(\))?")
_ENV_GO = r"os\.Getenv\(\s*\"[\w.-]+\"\s*\)"


def _structural_config_field(context: _Context, x: str) -> bool:
    """G-E (P4 lenses): `obj.field` where, in every analysed file of the language, the field is only ever given
    env values: Rust struct-literal inits `field: env::var(..)` (`?`/`expect`/`unwrap_or[_else]` a literal) and Go
    composite-literal inits / `.Field =` assignments from `os.Getenv(..)`; at least one such init, never a
    shorthand init, never any other value. Java: a field annotated `@Value(..)` and never assigned."""
    m = re.fullmatch(r"(?:[A-Za-z_]\w*\.)+([A-Za-z_]\w*)", x)
    if (m is None or context.index is None or context.lens is None or context.lens.id not in _LENSES_P4
            or context.language not in ("rust", "go", "java")):
        return False
    field, project_index = m.group(1), context.index
    key = ("campo_estrutural", context.language, field)
    if key not in project_index._summaries:
        project_index._summaries[key] = _only_field_config(project_index, context.language, field)
    return project_index._summaries[key]


def _only_field_config(project_index, lang: str, field: str) -> bool:
    f = re.escape(field)
    value = _ENV_RUST if lang == "rust" else _EXPR_CONFIG if lang == "java" else _ENV_GO
    seen = False
    for c in sorted(project_index.with_word(field)):
        if project_index.files[c][0] != lang:
            continue
        code, lines = project_index.code(c), project_index.files[c][1]
        project_index.spend(len(code) // 8 + 1)
        kind = False  # inside a `struct X {` / `type X struct {` definition: `field: Type` is a declaration
        level_type = 0
        for k, l in enumerate(code):
            if re.match(r"\s*(?:pub(?:\([^)\n]*\))?\s+)?struct\s+\w+[^{;\n]*\{\s*$|\s*type\s+\w+\s+struct\s*\{\s*$", l):
                kind, level_type = True, 0
            if kind:
                level_type += l.count("{") - l.count("}")
                if level_type <= 0 and "}" in l:
                    kind = False
                continue
            if lang == "java":
                if re.search(r"(?<![\w$])(?:this\.)?" + f + r"\s*(?:[-+*/%|&^]|\?\?)?=(?![=>])", l) and not re.search(
                        r"\b(?:String|URI|URL|int|long)\s+" + f + r"\s*;", l):
                    return False
                if re.search(r"\b(?:String|URI|URL)\s+" + f + r"\s*;", l):
                    if not re.search(r"@Value\(\s*\"\$\{[\w.-]+(?::[^}\n]*)?\}\"\s*\)", lines[k] + " ".join(lines[max(0, k - 2):k])):
                        return False
                    seen = True
                continue
            statement = _statement(lines, k)
            for a in re.finditer(r"(?<![\w$.])" + f + r"\s*:(?![:=])\s*(?P<r>[^,}\n]+(?:\([^()\n]*(?:\([^()\n]*\)[^()\n]*)*\)[^,}\n]*)*)", statement):
                if not re.fullmatch(r"\s*" + value + r"\s*", a.group("r")):
                    return False
                seen = True
            if re.search(r"[{,]\s*" + f + r"\s*[,}]", l):
                return False  # shorthand init from a local of the same name
            if re.search(r"\.\s*" + f + r"\s*=(?!=)", l):
                d = re.search(r"\.\s*" + f + r"\s*=(?!=)\s*(?P<r>.+?)\s*;?\s*$", statement)
                if not d or not re.fullmatch(value, d.group("r").strip()):
                    return False
                seen = True
    return seen


def _call_receiver(text: str, start: int) -> str:
    """C7-2: the receiver expression right before a `.method(` match at `start` (a name path, possibly a call
    chain with balanced parentheses); "" when the call has no receiver."""
    k = start
    if k >= len(text) or text[k] != ".":
        return ""
    j, level = k - 1, 0
    while j >= 0 and k - j <= 400:
        c = text[j]
        if c in ")]":
            level += 1
        elif c in "([":
            if level == 0:
                break
            level -= 1
        elif level == 0 and not (c.isalnum() or c in "_.$"):
            break
        j -= 1
    return text[j + 1:k].strip()


_LITERAL_SIMPLE = re.compile(r'"(?:[^"\\\n]|\\.)*"|\'(?:[^\'\\\n]|\\.)*\'')


def _argument_integer(text: str) -> str:
    """First argument of the first call, with separators inside string literals ignored."""
    blind = _LITERAL_SIMPLE.sub(lambda m: m.group(0)[0] + "x" * (len(m.group(0)) - 2) + m.group(0)[0], text)
    start = blind.find("(") + 1
    return text[start:start + len(_first_argument(blind))] if start else ""


_ROOTED = re.compile(
    r"\bfilepath\.Join\(\s*(?P<b>[A-Za-z_]\w*)\s*,\s*(?:filepath|path)\.Clean\(\s*(?:\"/\"|string\(\s*(?:filepath\.Separator|"
    r"os\.PathSeparator)\s*\))\s*\+\s*[A-Za-z_][\w.]*\s*\)\s*\)")


def _rooted(context: _Context, text: str) -> str:
    """Go: `filepath.Join(B, filepath.Clean("/" + x))` with a constant base B cannot leave B: replaced by a literal."""
    return _ROOTED.sub(lambda m: '"/"' if _constant_base(context, m.group("b")) else m.group(0), text)


def _from_rooted(context: _Context, value: str, i: int) -> bool:
    """`value` was last assigned (dominating line i) exactly a rooted clean join of a constant base."""
    start_index, _, own = _scope(context, i)
    k = _last_assignment(context, value, start_index, i) if own else None
    if k is None or not _at_top(context, k, i):
        return False
    logic = context.logical[k][0]
    m = _ASSIGNMENT.match(logic)
    return bool(m) and m.group("t") == value and re.fullmatch(r"\s*" + _ROOTED.pattern + r"\s*;?\s*",
                                                                logic[m.end():]) is not None \
        and _rooted(context, logic[m.end():]).strip() == '"/"'


# Argument roles of well-known APIs: only these positions carry the sink's data (path, URL, query text); bodies,
# bind parameters and options do not. Any other call keeps every argument (fail closed).
_ROLES = {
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
_NO_DATA = re.compile(r"\s*\.\s*(?:map_err|unwrap_or_else|or_else|catch|pipe)\(")
# Item 3: request-builder parts that never choose the host (query string, headers, body, auth, timeout)
_NO_SSRF_DATA = re.compile(r"\s*\.\s*(?:map_err|unwrap_or_else|or_else|catch|pipe|query|queryParam|queryParams|header|"
                            r"headers|json|body|bodyValue|form|multipart|bearer_auth|basic_auth|timeout|"
                            r"searchParams\s*\.\s*(?:set|append))\(")
_ARROW_HEADER = re.compile(r"(?:\basync\s+)?\(\s*(?:[\w$]+\s*(?::\s*[\w$.<>\[\]| ]{1,60})?\s*,\s*){0,6}"
                             r"(?:[\w$]+\s*(?::\s*[\w$.<>\[\]| ]{1,60})?)?\s*\)\s*(?::\s*[\w$.<>\[\]| ]{1,60})?\s*=>")
# M2b: process-builder I/O redirections carry handles, never command text (injection lens only)
_NO_INJECTION_DATA = re.compile(r"\s*\.\s*(?:map_err|unwrap_or_else|or_else|catch|pipe|stdout|stderr|stdin)\(")


def _blind(text: str) -> str:
    return _LITERAL_SIMPLE.sub(lambda m: m.group(0)[0] + "x" * (len(m.group(0)) - 2) + m.group(0)[0], text)


def _has_sink(context: _Context, snippet: str) -> bool:
    return any(p.search(snippet) for lang, ps in context.lens.sinks if lang == context.language for p in ps)


def _reduce_roles(context: _Context, text: str) -> str:
    """Keep only the dangerous-role arguments of the first well-known API call, and drop error-mapper closures and
    calls chained on a result (`.map_err(|e| ..)`, `.catch(e => ..)`, `.pipe(res)`)."""
    if context.language == "typescript":  # P2f: a callback's parameter list declares names, it passes no data
        text = _ARROW_HEADER.sub(" ", text)
    blind = _blind(text)
    lens_id = context.lens.id if context.lens is not None else None
    no_data = _NO_INJECTION_DATA if lens_id == "injecao" else _NO_SSRF_DATA if lens_id == "ssrf_xxe_redirect" else _NO_DATA
    for m in reversed(list(no_data.finditer(blind))):
        end = m.end() - 1 + _call_end(blind[m.end() - 1:])
        if lens_id == "ssrf_xxe_redirect" and _has_sink(context, text[m.end():end]):
            continue  # L1-3: a callback that itself requests a URL is not a builder argument
        text, blind = text[:m.start()] + text[end:], blind[:m.start()] + blind[end:]
    for pattern, role in _ROLES.get(context.language, ()):
        m = re.search(pattern, blind)
        if not m:
            continue
        opens = m.end() - 1
        end = opens + _call_end(blind[opens:])
        positions, k = [], opens + 1
        for part in _arguments(blind[opens:end]):
            positions.append((k, k + len(part)))
            k += len(part) + 1
        args = [text[a:b] for a, b in positions]
        if role == "copia":
            first = args[0].strip() if args else ""
            content = re.fullmatch(r"[A-Za-z_]\w*", first) and any(
                re.search(r"\b(?:\w*InputStream|byte\s*\[\s*\]|\w*Reader)\s+" + re.escape(first) + r"\b", line)
                for line in context.code)
            keep = (1,) if content else (0, 1)
        elif role == "contexto":
            ctx = args[0].strip() if args else ""
            keep = (1,) if re.fullmatch(r"ctx|\w+\.Context\(\)|context\.\w+\(\)", ctx) else (0, 1)
        elif role == "url1":
            named = [j for j, a in enumerate(args) if re.match(r"\s*url\s*=", a)]
            positional = len(args) > 1 and not re.match(r"\s*\w+\s*=(?!=)", _blind(args[1]))
            keep = tuple(named) or ((1,) if positional else ())
        elif role == "url":
            keep = tuple(j for j, a in enumerate(args) if (j == 0 and "=" not in _blind(a).split("(")[0])
                           or re.match(r"\s*url\s*=", a))
        else:
            keep = role
        if not args or not keep or max(keep) >= len(args) or any(
                a.lstrip().startswith("*") or a.rstrip().endswith("...") for j, a in enumerate(args) if j in keep):
            return text
        return text[:opens + 1] + ", ".join(args[j] for j in keep) + text[end - 1:]
    return text


def _join_constant(context: _Context, argument: str, i: int) -> bool:
    """The query text is only literals joined with `.join(X)` where X is an immutable literal-only collection of
    the file or a composed list proven at the sink (literals/allowlisted parts only)."""
    lists = _lists_visible(context, i)
    join_calls = list(_JOIN_SQL.finditer(argument))
    if not join_calls or not all(re.fullmatch(lists, x) or _protected(context, x, i)
                              for x in (next(g for g in m.groups() if g) for m in join_calls)):
        return False
    rest = _JOIN_SQL.sub(" ", argument)
    return _data_names(rest) == [] and not re.search(r"[\w$]\s*[(\[]", _without_texts(rest))


def _end_python(lines: list[str], start: int, indent: int) -> int:
    for k in range(start + 1, len(lines)):
        line = lines[k]
        if line.strip() and len(line) - len(line.lstrip()) <= indent:
            return k - 1
    return len(lines) - 1


def _end_keys(lines: list[str], start: int) -> int:
    depth, opened = 0, False
    for k in range(start, min(len(lines), start + 2000)):
        depth += lines[k].count("{") - lines[k].count("}")
        opened = opened or "{" in lines[k]
        if opened and depth <= 0:
            return k
        if not opened and k - start >= 2:
            return start
    return start if not opened else len(lines) - 1


def _functions(language: str, lines: list[str], minimum: int = 3) -> list[tuple[str, int, int]]:
    """Return (name, first index, last index) for local function definitions."""
    found = []
    for i, line in enumerate(lines):
        for pattern in _DEFINITIONS[language]:
            m = pattern.match(line)
            if m and m.group(2) not in _RESERVED and len(m.group(2)) >= minimum:
                end = (_end_python(lines, i, len(m.group(1))) if language == "python"
                       else _end_keys(lines, i))
                found.append((m.group(2), i, end))
                break
    return found


def _wrappers(files, signals: dict[str, list[Signal]], index=None) -> None:
    """Record calls to local functions that contain a sink (depth 1-2), per language, as 'wrapper'. C7-1: the
    definitions of a file are only computed (and charged) when it holds a marked sink or a call to a wrapper name."""
    functions: dict[str, list] = {}

    def defs(c):
        if c not in functions:
            l, lines = files[c]
            functions[c] = _functions(l, lines)
            if index is not None:  # definition scan plus the brace walk of every definition
                index.spend(len(lines) + sum(end - start_index + 1 for _, start_index, end in functions[c]) // 32)
        return functions[c]
    for ident, sequence in signals.items():
        marked = {(s.path, s.line) for s in sequence if s.role == "sink"}
        seen: set[str] = set()
        for _ in range(WRAPPER_DEPTH):
            lines_marked: dict[str, list[int]] = {}
            for c2, n in sorted(marked):
                lines_marked.setdefault(c2, []).append(n)
            names = {(files[c][0], name) for c in files if c in lines_marked for name, start_index, end in defs(c)
                     if name not in seen and _any_between(lines_marked[c], start_index + 1, end + 1)}
            if not names:
                break
            seen |= {name for _, name in names}
            new = _calls(files, defs, names, index)
            sequence.extend(s for s in new if s not in sequence)
            marked = {(s.path, s.line) for s in new}


def _any_between(ordered: list[int], a: int, b: int) -> bool:
    k = bisect_left(ordered, a)
    return k < len(ordered) and ordered[k] <= b


def _calls(files, defs, names: set[tuple[str, str]], index=None) -> list[Signal]:
    found = []
    for path, (language, lines) in files.items():
        targets = sorted(n for l, n in names if l == language)
        if not targets:
            continue
        call = re.compile(r"(?<![\w$])(" + "|".join(map(re.escape, targets)) + r")\s*\(")
        if index is not None:
            index.spend(len(lines) // 8 + 1)
        if not call.search("\n".join(lines)):  # `\s*` may cross lines in the joined text: over-approximation
            continue
        definitions = {start_index: name for name, start_index, _ in defs(path)}
        found += [Signal(path, i + 1, "wrapper") for i, line in enumerate(lines)
                    if any(m.group(1) != definitions.get(i) for m in call.finditer(line))]
    return found


# ===================================================================================================================
# Cycle 7b recall sinks defined in code (the pattern-expressible ones, R1/R5/R6/R7 and R2a in TS/Python, live in
# lenses.json). Classes: R2 Mongo filters fed by request data (injecao), R3 whole request headers/body/cookies logged
# and R4 secret-bearing types serialized into a response (segredos), R8 unsigned client-state cookies decoded into a
# struct (desserializacao, CWE-565). Each class judges its own lines: an open line is a sink no later control clears
# (reported in `hard`); a credited one is a 'guard'. The credits reuse the existing machinery (_protected: K8/P13 MAC
# guards, allowlists, helpers; _sem_mascaras: K12). `_R7B_CLASSES` maps (lens, language) to (trigger, class): the
# trigger is a regex over the blanked file and the literal prefilter of the class (a file it does not match is never
# analysed by that class).
# ===================================================================================================================
_R7B_LENSES = frozenset(("injecao", "segredos", "desserializacao"))
_R7B_TARGET = re.compile(r"^\s*(?:(?:let|const|var|val|auto)\s+)?(?:mut\s+)?(?P<lhs>[A-Za-z_]\w*(?:\s*,\s*(?:mut\s+)?"
                       r"[A-Za-z_]\w*)*)\s*(?::\s*[^=\n]{1,80}?)?\s*(?::=|=)(?![=>])")
_R7B_DESTRUCTURES = re.compile(r"^\s*(?:const|let|var)\s*[\[{](?P<lhs>[^\]}=\n]*)[\]}]\s*(?::[^=\n]{1,80})?=(?![=>])")


def _with_recall_7b(lens_: Lens, language: str, path: str, lines: list[str], logical, findings, hard, index):
    """Merge the code-defined recall sinks of the file into the line signals: open lines are added as sinks (and to
    `hard`, so no later control clears them); credited ones as 'guard' when the line has no signal yet."""
    marks = _recall_7b_sinks(lens_, language, path, lines, index, logical)
    if not marks:
        return findings, hard
    open_items = {n for n, opened in marks.items() if opened}
    known_lines = {s.line for s in findings if s.role in ("sink", "guard")}
    new = [Signal(path, n, "sink" if opened else "guard") for n, opened in sorted(marks.items()) if n not in known_lines]
    findings = [Signal(s.path, s.line, "sink") if s.role == "guard" and s.line in open_items else s for s in findings]
    return _ordered(findings + new), hard | open_items


def _recall_7b_sinks(lens_: Lens, language: str, path: str, lines: list[str], index, logical=None) -> dict:
    """{1-based line: open?} of the code-defined recall sinks of one file for one lens (cached per lens and file;
    one whole-file trigger scan charged at 1/8 unit per line)."""
    if index is None or path not in index.files:
        return {}
    key = ("recall7b", lens_.id, path)
    if key in index._summaries:
        return index._summaries[key]
    triggers = _R7B_CLASSES.get((lens_.id, language), ())
    if not any(g.search("\n".join(lines)) for g, _ in triggers):
        # integration: same raw-text test as the cycle-7b prefilter trigger, before paying for the blanked code
        index.spend(len(lines) // 8 + 1)
        index._summaries[key] = {}
        return {}
    code = index.code(path)
    index.spend(len(code) // 8 + 1)
    text, output = "\n".join(code), {}
    classes = [(g, f) for g, f in _R7B_CLASSES.get((lens_.id, language), ()) if g.search(text)]
    if classes:
        logical = logical if logical is not None else _r7b_logical(index, path)
        context = _Context(language, lines, logical, "\n".join(lines), lens_, index, code, path)
        for _, class_name in classes:
            for n, opened in class_name(context).items():
                output[n] = output.get(n, False) or opened
    index._summaries[key] = output
    return output


def _r7b_logical(index, path: str):
    key = ("recall7b_logicas", path)
    if key not in index._summaries:
        lines = index.files[path][1]
        index.spend(len(lines) // 8 + 1)
        index._summaries[key] = [_logic(lines, i) for i in range(len(lines))]
    return index._summaries[key]


def _r7b_starts(context: _Context):
    """Indexes of the lines to judge: every physical line (each class matches its call on the physical line and reads
    the call's logical statement from there; statements inside a callback argument are not continuation lines)."""
    return range(len(context.code))


def _r7b_targets(line: str) -> list[str]:
    """Names bound by an assignment or destructuring on the line."""
    m = _R7B_DESTRUCTURES.match(line) or _R7B_TARGET.match(line)
    if not m:
        return []
    return [n for n in re.findall(r"[A-Za-z_$][\w$]*", m.group("lhs")) if n not in _WORDS]


def _r7b_typeof_guarded(context: _Context, name: str, start_index: int, i: int) -> bool:
    """A top-level `if (typeof x !== "string") <exit>` / `if not isinstance(x, str): <exit>` before line i."""
    lines = [k for k in range(start_index + 1, i) if "typeof" in context.code[k] or "isinstance" in context.code[k]]
    if not lines:  # literal precheck: no per-name pattern is compiled for functions without such a test
        return False
    n = re.escape(name)
    test = re.compile(r"\btypeof\s+" + n + r"\s*!==?\s*[\"']string[\"']|\bnot\s+isinstance\(\s*" + n + r"\s*,\s*str\s*\)")
    return any(_IF_SIMPLE.match(context.code[k]) and test.search(context.code[k]) and _output(context, k)
               and _at_top(context, k, i) for k in lines)


def _r7b_scope(context: _Context, i: int) -> tuple[int, int, bool]:
    """`_scope` through a per-context line -> innermost scope table built once (same choice as `_key`: the
    smallest (span, start, end) enclosing the line), so many lookups per file stay linear."""
    table = getattr(context, "_r7b_owners", None)
    if table is None:
        context._key("funcao", 0)  # fills context._functions exactly as `_scope` would
        scopes = context._functions or []
        table = [None] * len(context.code)
        if context.index is not None:
            context.index.spend(len(table) // 8 + sum(end - start_index + 1 for start_index, end in scopes) // 32 + 1)
        for start_index, end in sorted(scopes, key=lambda e: (e[1] - e[0], e[0], e[1]), reverse=True):
            for k in range(max(start_index, 0), min(end, len(table) - 1) + 1):
                table[k] = (start_index, end)
        context._r7b_owners = table
    owner = table[i] if 0 <= i < len(table) else None
    uncertain = getattr(context.code, "uncertain", frozenset())
    if owner is not None and not any(owner[0] <= k <= owner[1] for k in uncertain):
        return owner[0], owner[1], True
    return 0, len(context.lines) - 1, False


class _SingleFunctionIndex:
    """View of the index whose function list for one file is a single definition (K12 lookups by name)."""

    def __init__(self, index, path: str, definition: tuple[str, int, int]):
        self.files, self._index, self._path, self._definition = index.files, index, path, definition

    def functions(self, path: str):
        return [self._definition] if path == self._path else self._index.functions(path)

    def __getattr__(self, name):
        return getattr(self._index, name)


def _cached_mask_check(context: _Context, name: str) -> bool:
    """`_masks_value` (K12) memoized per (file, helper name), with the definitions looked up in a per-file name index
    built once and charged: the shared body then sees only that helper's definition (same result, linear cost)."""
    index = context.index
    if index is None or context.path not in index.files:
        return False
    memo = ("k12", context.path, name)
    if memo not in index._summaries:
        key = ("k12_definicoes", context.path)
        if key not in index._summaries:
            definitions: dict[str, list] = {}
            for d in index.functions(context.path):
                definitions.setdefault(d[0], []).append(d)
            index.spend(len(index.functions(context.path)) // 8 + 1)
            index._summaries[key] = definitions
        sequence = index._summaries[key].get(name, [])
        if len(sequence) != 1:
            index._summaries[memo] = False
        else:
            _, start_index, end = sequence[0]
            index.spend((end - start_index) // 8 + 1)
            context_view = _Context(context.language, context.lines, context.logical, context.text, context.lens,
                              _SingleFunctionIndex(index, context.path, sequence[0]), context.code, context.path)
            index._summaries[memo] = _masks_value(context_view, name)
    return index._summaries[memo]


# One candidate line judged by a code-defined 7b class: a few anchored regexes plus memoized/indexed lookups (the
# per-function and per-file walks are charged separately, by the lines they visit).
LINE_COST_7B = 5


# --- R3: whole request headers / body / cookies passed to a logger (segredos, CWE-532) ---
_R3_LOG = {
    "typescript": re.compile(r"\b(?:console|logger|log|\w*[lL]ogger|pino|winston)\.(?:log|info|warn|error|debug|trace|fatal)\("),
    "python": re.compile(r"\b(?:logging|logger|log|_log|LOG|LOGGER|\w*_logger|(?:current_)?app\.logger)\."
                         r"(?:debug|info|warning|warn|error|exception|critical|log)\("),
    "go": re.compile(r"\b(?:log|logger|slog|logrus|zap|\w*[lL]og(?:ger)?)\.\w+\("),
    "java": re.compile(r"\b(?:log|logger|LOG|LOGGER)\.(?:trace|debug|info|warn|error)\("),
}
_R3_INTEGER = {  # the whole map/body; a single named pick (`req.headers["user-agent"]`, `.Get(..)`) is not
    "typescript": re.compile(r"(?<![\w$.])(?:req|request|ctx\.request|ctx)\.(?:headers|body|cookies)\b(?!\s*(?:\[|\.|\?\.))"),
    "python": re.compile(r"(?<![\w.])request\.(?:(?:headers|json|form|cookies)\b(?!\s*(?:\[|\.|\())"
                         r"|get_json\([^()\n]*\)(?!\s*(?:\[|\.)))"),
    "go": re.compile(r"(?<![\w.])\w+(?:\.Request)?\.Header\b(?!\s*[.\[{(])|\.Cookies\(\)"),
    "java": re.compile(r"\.getCookies\(\)|\.getParameterMap\(\)"),  # getHeaderNames() alone logs names only
}
_R3_HEADER_JAVA = re.compile(r"\.getHeader\(\s*[a-z]\w*\s*\)")


def _r3_log_integer(context: _Context) -> dict:
    lang, output = context.language, {}
    log, integer = _R3_LOG[lang], _R3_INTEGER[lang]
    for i in _r7b_starts(context):
        if not log.search(context.code[i]):
            continue
        logic = context.logical[i][0]
        opened = bool(integer.search(logic))
        if not opened and lang == "java" and _R3_HEADER_JAVA.search(logic):
            start_index, end, _ = _r7b_scope(context, i)  # a header VALUE read by a variable name inside a getHeaderNames() walk
            context.index.spend((end - start_index) // 8 + 1)
            opened = any(".getHeaderNames()" in context.code[k] for k in range(start_index, end + 1))
        if not opened:
            continue
        # K12 helper lookup walks the file's function list once per call
        context.index.spend(LINE_COST_7B)
        stripped = _without_masks(context, logic)  # K12: a body-proved masking helper applied first
        output[i + 1] = not (stripped is not None and not integer.search(stripped))
    return output


# --- R8: a cookie value (no signed/private jar) decoded into a struct (desserializacao, CWE-565) ---
_R8_SOURCE = {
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
_R8_JAR_RUST = re.compile(r"(?<![\w.])(?P<j>[a-z_]\w*)\s*:\s*&?\s*(?:mut\s+)?(?:[\w:]+::)?(?<!\w)CookieJar\b")
# JSON is data-only: a decoded cookie matters (CWE-565) when it is session-like or drives an identity/authz decision
_R8_NAME_SESSION = re.compile(r"(?i)sess|auth|\bsid\b|_sid\b|token|ident|user|login|jwt|claim")
_R8_NAME_COOKIE = re.compile(r"(?:\.get\(|\[|\.Cookie\(|\.cookie\()\s*[\"'\x60](?P<n>[^\"'\x60\n]{1,80})[\"'\x60]"
                             r"|\bcookies\s*(?:\?\.|\.)\s*(?!get\b)(?P<p>[A-Za-z_$][\w$]*)")
_R8_FIELD = (r"(?:(?i:is_?admin|admin|role|roles|user_?id|uid|perm\w*|scopes?|tenant\w*|account_?id|sub|claims?|"
             r"groups?|privileges?)|is_\w+|[iI]s[A-Z]\w*)")
_R8_TYPE_SESSION = re.compile(r"(?i)session|auth|claims?|identity|principal|user")


def _r8_header(code: list[str], start_index: int, i: int) -> str:
    """The function header (parameter list) starting at line ini, joined until its parentheses balance."""
    text, balance = "", 0
    for k in range(start_index, min(i + 1, start_index + 40)):
        text += " " + _without_texts(code[k])
        balance = text.count("(") - text.count(")")
        if "(" in text and balance <= 0:
            break
    return text


def _r8_relevant(context: _Context, i: int, start_index: int, end: int, source: re.Pattern, names: set[str]) -> bool:
    """The cookie decoded at line i is session-like, or a decoded field drives an identity/authz decision."""
    code, logic = context.code, context.logical[i][0]
    for k in range(start_index, i + 1):
        line = context.lines[k]
        if source.search(line) or (k == i):
            for m in _R8_NAME_COOKIE.finditer(line):
                if _R8_NAME_SESSION.search(m.group("n") or m.group("p") or ""):
                    return True
    m = _R8_DECODE[context.language].search(logic)
    rest = logic[m.start() + _call_end(logic[m.start():]):] if m else ""
    if re.match(r"\s*(?:\?\.|\.|\[\s*[\"']|\.get\(\s*[\"'])\s*" + _R8_FIELD + r"\b", rest):
        return True
    targets = _r7b_targets(code[i])
    if context.language in ("go", "rust"):
        args = _arguments(logic[m.start():]) if m else []
        targets += re.findall(r"&\s*(?:mut\s+)?([a-z_]\w*)", args[1]) if len(args) > 1 else []
        kind = re.search(r":\s*(?P<t>[A-Z]\w*)\s*=", code[i])
        if kind and _R8_TYPE_SESSION.search(kind.group("t")):
            return True
        for a in targets:
            for k in range(start_index, i):
                d = re.search(r"\bvar\s+" + re.escape(a) + r"\s+\*?(?:\w+\.)?(?P<t>[A-Z]\w*)", code[k])
                if d and _R8_TYPE_SESSION.search(d.group("t")):
                    return True
    for a in targets:
        usage = re.compile(r"(?<![\w$.])" + re.escape(a) + r"\s*(?:\?\.|\.|\[\s*[\"']|\.get\(\s*[\"'])\s*" + _R8_FIELD + r"\b")
        if any(usage.search(code[k]) for k in range(i, end + 1)):
            return True
    return False


def _r8_cookie(context: _Context) -> dict:
    lang, output, code = context.language, {}, context.code
    decode, completed_items = _R8_DECODE[lang], {}
    for i in _r7b_starts(context):
        if not decode.search(code[i]):
            continue
        start_index, end, _ = _r7b_scope(context, i)
        done, names = completed_items.get(start_index, (start_index, set()))
        context.index.spend(LINE_COST_7B + max(0, i - done) // 8)
        source = _R8_SOURCE[lang]
        if lang == "rust":  # an unsigned axum/rocket `CookieJar` parameter (Signed/PrivateCookieJar never match)
            jars = _R8_JAR_RUST.findall(_r8_header(code, start_index, i))
            if jars:
                source = re.compile(source.pattern + r"|(?<![\w.])(?:" + "|".join(map(re.escape, jars)) + r")\.get\(\s*\"")
        for k in range(done, i):  # cookie-derived names, extended incrementally per function
            targets = _r7b_targets(code[k])
            if not targets:
                continue
            rest = code[k][code[k].find("=") + 1:]
            if source.search(rest) or (names and re.search(r"(?<![\w$.])(?:" + "|".join(map(re.escape, names)) + r")\b", rest)):
                names.update(targets)
        completed_items[start_index] = (max(done, i), names)
        logic = context.logical[i][0]
        m = decode.search(logic)
        argument = _first_argument(logic[m.start():]) if m else ""
        used = [n for n in names if re.search(r"(?<![\w$.])" + re.escape(n) + r"\b", argument)]
        if not (source.search(argument) or used):
            continue
        context.index.spend((end - i) // 8 + 1)
        if not _r8_relevant(context, i, start_index, end, source, names):
            continue  # a preferences-only JSON cookie: data, not client-held state that grants anything
        if source.search(argument):
            output[i + 1] = True
        else:  # K8/P13 MAC verification (or any other existing credit) of every cookie-derived buffer
            output[i + 1] = not all(_protected(context, n, i) for n in used)
    return output


# --- R2: request data reaching a Mongo filter (injecao, CWE-943) ---
_R2_VERBS = (r"find|findOne|findOneAndUpdate|findOneAndDelete|findOneAndReplace|updateOne|updateMany|deleteOne|deleteMany|"
              r"replaceOne|countDocuments|exists|find_one|find_one_and_update|find_one_and_delete|find_one_and_replace|"
              r"update_one|update_many|delete_one|delete_many|replace_one|count_documents")
_R2_CALL = re.compile(r"\.(?:" + _R2_VERBS + r")\(")
_R2_REQ = {
    "typescript": r"(?:req|request|ctx\.request)\.(?:body|query)",
    "python": r"(?:request\.(?:json|get_json\([^()\n]*\))|json\.loads\(\s*request\.(?:body|data)\s*\))",
}
_R2_REQ_INTEGER = {  # whole request objects (keys are attacker-chosen even where values are strings)
    "typescript": _R2_REQ["typescript"],
    "python": _R2_REQ["python"] + r"|(?:dict\(\s*)?request\.(?:args|form|values)(?:\.to_dict\(\s*\))?\s*\)?",
}
# any request-derived text (a parser turns it into an object)
_R2_REQ_TEXT = {
    "typescript": re.compile(r"^(?:req|request|ctx\.request|ctx)\.(?:body|query|params|headers|cookies)\b"),
    "python": re.compile(r"^request\.(?:json|args|form|values|data|body|get_json|get_data|cookies|headers)\b"),
}
_R2_SEL = {"typescript": r"(?:\??\.[\w$]+|\[[^\]\n]{1,80}\])", "python": r"(?:\[[^\]\n]{1,80}\]|\.get\([^()\n]{1,80}\))"}
# coercions: the result is a string/number/ObjectId, never an operator object
_R2_COERCION = re.compile(
    r"^(?:new\s+)?(?:String|Number|parseInt|parseFloat|Boolean|BigInt|str|int|float|bool|ObjectId|"
    r"(?:mongoose\.)?Types\.ObjectId|(?:bson\.)?ObjectId|escape|escapeRegExp|sanitize)\s*\(")
_R2_COERCION_END = re.compile(r"\.(?:toString|toLowerCase|toUpperCase|trim|lower|upper|strip|toFixed)\(\s*\)\s*$")
# parsers return data (objects included): they propagate, never coerce
_R2_PARSER = re.compile(r"^(?:JSON|EJSON|JSON5|qs|querystring|bson|BSON|json|ujson|orjson)\.(?:parse|loads|deserialize)\s*\(")
# merging request data into an object keeps the whole request object (R2a, one assignment hop)
_R2_MERGE = {
    "typescript": re.compile(r"^(?:await\s+)?(?:Object\.assign\(|(?:_|lodash)\.(?:merge|assign|extend|defaults)\(|"
                             r"\{[^{}\n]{0,300}\.\.\.\s*)"),
    "python": re.compile(r"^(?:dict\(|\{[^{}\n]{0,300}\*\*\s*)"),
}


def _r2_origins(context: _Context, start_index: int, i: int) -> tuple[set[str], set[str]]:
    """(values, containers) bound from the request body/query in lines [ini, i) of the function. A container is a
    whole request object (also merged into another object, or parsed from a request value)."""
    lang = context.language
    req, sel = _R2_REQ[lang], _R2_SEL[lang]
    values, containers = set(), set()
    for k in range(start_index, i):
        line = context.code[k]
        if lang == "typescript":
            d = re.match(r"^\s*(?:const|let|var)\s*\{(?P<n>[^}\n]*)\}\s*(?::[^=\n]{1,80})?=\s*(?:await\s+)?" + req
                         + r"\s*;?\s*$", line)
            if d:
                for part in d.group("n").split(","):
                    part = part.split("=")[0]
                    name = re.findall(r"[\w$]+", part.split(":")[-1])
                    if name:
                        (containers if part.strip().startswith("...") else values).add(name[0])
                continue
        m = re.match(r"^\s*(?:(?:const|let|var)\s+)?(?P<n>[A-Za-z_$][\w$]*)\s*(?::[^=\n]{1,80})?=(?![=>])\s*(?P<r>.+?)\s*;?\s*$",
                     context.logical[k][0] if context.logical[k][1] > k else line)
        if not m:
            continue
        r = m.group("r")
        sources = req + (r"|(?:" + "|".join(map(re.escape, containers)) + ")" if containers else "")
        direct = re.fullmatch(r"(?:await\s+)?(?:" + sources + r")(?P<s>" + sel + r"*)", r)
        if not direct and re.fullmatch(r"(?:await\s+)?(?:" + _R2_REQ_INTEGER[lang] + r")", r):
            containers.add(m.group("n"))
            continue
        if direct:
            (values if direct.group("s") else containers).add(m.group("n"))
        elif _R2_MERGE[lang].match(r) and re.search(
                r"(?<![\w$])(?<![\w$]\.)(?:" + _R2_REQ_INTEGER[lang] + (r"|" + "|".join(map(re.escape, containers))
                                                                     if containers else "")
                + r")(?![\w$])(?!\s*(?:\??\.[\w$]|\[))", r):
            containers.add(m.group("n"))
        elif _R2_PARSER.match(r.removeprefix("await ")) and _r2_value(context, r, values, containers, 0):
            containers.add(m.group("n"))
    return values, containers


def _r2_from_request(context: _Context, expression: str, values: set[str], containers: set[str]) -> bool:
    """The (uncoerced) expression is a request body/query value: `req.body.x`, a bound value, `container.x`."""
    lang, e = context.language, expression.strip()
    roots = _R2_REQ[lang] + (r"|(?:" + "|".join(map(re.escape, containers)) + ")" if containers else "")
    return e in values or re.fullmatch(r"(?:" + roots + r")" + _R2_SEL[lang] + "+", e) is not None


def _r2_integer(context: _Context, expression: str, containers: set[str]) -> bool:
    """The expression is a whole request object (`req.query`, `request.json`, a container name)."""
    lang, e = context.language, expression.strip()
    roots = _R2_REQ_INTEGER[lang] + (r"|(?:" + "|".join(map(re.escape, containers)) + ")" if containers else "")
    return re.fullmatch(r"(?:" + roots + r")", e) is not None


def _r2_coercive(context: _Context, name: str) -> bool:
    """A same-file helper whose every return is a coercion (or a literal): its result is never an operator object."""
    key = ("recall7b_coercivo", context.path, name)
    memo = context.index._summaries
    if key not in memo:
        memo[key] = False
        definitions = [(a, b) for n, a, b in context.index.functions(context.path) if n == name]
        if len(definitions) == 1:
            start_index, end = definitions[0]
            context.index.spend((end - start_index) // 8 + 1)
            returns = _returns(context.language, context.code[start_index:end + 1])
            memo[key] = bool(returns) and all(
                _R2_COERCION.match(e.strip().rstrip(";").strip()) or _R2_COERCION_END.search(e.strip().rstrip(";").strip())
                or _LITERAL_PURE.match(e.strip().rstrip(";")) or re.fullmatch(r"\s*\x60[^\x60]*\x60\s*;?\s*", e)
                for _, e, _ in returns)
    return memo[key]


def _r2_value(context: _Context, expression: str, values: set[str], containers: set[str], level: int) -> bool:
    """The value expression carries an uncoerced request body/query value (or a whole request object)."""
    e = re.sub(r"^\s*await\s+", "", expression.strip())
    if level > 4 or not e:
        return False
    if _r2_from_request(context, e, values, containers) or _r2_integer(context, e, containers):
        return True
    if _R2_COERCION.match(e) or _R2_COERCION_END.search(e) or e[0] in "\"'\x60" or re.fullmatch(r"-?\d[\w.]*", e):
        return False
    if _R2_PARSER.match(e):
        args = _arguments(e)
        return bool(args) and any(_R2_REQ_TEXT[context.language].match(t) is not None
                                  or _r2_value(context, t, values, containers, level + 1)
                                  for t in _r2_text_of(args[0]))
    call = re.match(r"^(?:(?P<q>[\w$.]+)\.)?(?P<f>[A-Za-z_$][\w$]*)\s*\(", e)
    if call and _call_end(e) == len(e):
        if not call.group("q") and _r2_coercive(context, call.group("f")):
            return False
        # an unknown (or pass-through) call keeps its arguments' data
        return any(_r2_value(context, a, values, containers, level + 1) for a in _arguments(e))
    return False


def _r2_text_of(expression: str) -> list[str]:
    """L1: the expressions whose text a parser argument carries: a string coercion (`String(x)`, `str(x)`,
    `x.toString()`, `"" + x`) or a template (`${x}`) only re-texts its data, and the parser rebuilds objects."""
    e = expression.strip()
    m = re.fullmatch(r"(?:String|str)\(\s*(?P<x>.+)\s*\)", e)
    if m and _call_end(e) == len(e):
        return [e] + _r2_text_of(m.group("x"))
    m = re.fullmatch(r"(?P<x>.+?)\s*\.\s*toString\(\s*\)", e)
    if m:
        return [e] + _r2_text_of(m.group("x"))
    if e[:1] == "\x60":
        return [e] + [x for t in re.findall(r"\$\{([^{}]*)\}", e) for x in _r2_text_of(t)]
    parts = [p for p in re.split(r"\s\+\s", e) if p.strip()]
    if len(parts) > 1:
        return [e] + [x for p in parts for x in _r2_text_of(p)]
    return [e]


def _r2_filter(text: str) -> list[str] | None:
    """Top-level value expressions of the object literal starting at texto[0] == '{' (shorthand keys included);
    nested object/array values are skipped."""
    level, parts, marker = 0, [], 1
    blind = _blind(text)
    for k, c in enumerate(blind):
        if c in "([{":
            level += 1
        elif c in ")]}":
            level -= 1
            if level == 0:
                parts.append(text[marker:k])
                break
        elif c == "," and level == 1:
            parts.append(text[marker:k])
            marker = k + 1
    else:
        return None
    values = []
    for part in parts:
        p = part.strip()
        if not p or p.startswith("..."):
            continue
        two = _blind(p).find(":")
        value = p[two + 1:].strip() if two >= 0 else p
        if not value.startswith(("{", "[")):
            values.append(value)
    return values


def _r7b_function(index, path: str, i: int) -> tuple[str, int, int] | None:
    """Innermost named function enclosing line i (per-file line index built once, charged by the span walked)."""
    key = ("recall7b_donos", path)
    if key not in index._summaries:
        functions = sorted(index.functions(path), key=lambda f: (f[1], -f[2]))
        owner = [-1] * len(index.code(path))
        index.spend(len(owner) // 8 + sum(end - start_index + 1 for _, start_index, end in functions) // 32 + 1)
        for n, (_, start_index, end) in enumerate(functions):  # later (inner) definitions overwrite outer ones
            for k in range(start_index, min(end, len(owner) - 1) + 1):
                owner[k] = n
        index._summaries[key] = (functions, owner)
    functions, owner = index._summaries[key]
    return functions[owner[i]] if 0 <= i < len(owner) and owner[i] >= 0 else None


def _r7b_calls(index, language: str) -> dict[str, list[tuple[str, int]]]:
    """Call sites `name(` of every analysed file of the language (built once; 1/8 unit per line)."""
    key = ("recall7b_chamadas", language)
    if key not in index._summaries:
        mapping: dict[str, list[tuple[str, int]]] = {}
        for c, (lang, _) in index.files.items():
            if lang != language:
                continue
            code = index.code(c)
            index.spend(len(code) // 8 + 1)
            for j, line in enumerate(code):
                for m in re.finditer(r"(?<![\w$])([A-Za-z_$][\w$]*)\s*\(", _without_texts(line)):
                    sequence = mapping.setdefault(m.group(1), [])
                    if not sequence or sequence[-1] != (c, j):
                        sequence.append((c, j))
        index._summaries[key] = mapping
    return index._summaries[key]


def _r7b_context(index, lens_: Lens, path: str) -> _Context:
    """One memoized per-file context for scans that judge lines of other files."""
    key = ("recall7b_contexto", lens_.id, path)
    if key not in index._summaries:
        lang, lines = index.files[path]
        index.spend(len(lines) // 8 + 1)
        index._summaries[key] = _Context(lang, lines, _r7b_logical(index, path), "\n".join(lines), lens_,
                                           index, index.code(path), path)
    return index._summaries[key]


def _r2_nosql(context: _Context) -> dict:
    output, code = {}, context.code
    for i in _r7b_starts(context):
        if not _R2_CALL.search(code[i]):
            continue
        logic = context.logical[i][0]
        m = _R2_CALL.search(logic)
        if not m:
            continue
        args = _arguments(logic[m.end() - 1:])
        first = args[0].strip() if args else ""
        if not first or re.match(r"(?:async\s+)?(?:\(|function\b|[\w$]+\s*=>)", first) or "=>" in first:
            continue  # Array.prototype.find(callback) and friends
        start_index, _, own = _r7b_scope(context, i)
        context.index.spend(LINE_COST_7B + (i - start_index) // 8)
        values, containers = _r2_origins(context, start_index, i) if own else (set(), set())
        if not first.startswith("{"):  # R2a: the whole filter is (parsed / merged) request data
            if _r2_value(context, first, values, containers, 0):
                output[i + 1] = True
            continue
        values_filter = _r2_filter(logic[m.end():].lstrip())
        if not values_filter:
            continue
        open_items = []
        for v in values_filter:
            if _r2_value(context, v, values, containers, 0):
                bare = re.fullmatch(r"[A-Za-z_$][\w$]*", v)
                open_items.append(not ((bare and (_r7b_typeof_guarded(context, v, start_index, i) or _protected(context, v, i)))
                                    or _r2_typed_in_route(context, v, start_index, i)))
            elif own and re.fullmatch(r"[A-Za-z_$][\w$]*", v) and not _r7b_typeof_guarded(context, v, start_index, i):
                callers = _r2_callers(context, v, i)  # R2b one level: a repository parameter
                if callers is not None:
                    open_items.append(callers)
        if open_items:
            output[i + 1] = any(open_items)
    return output


_R2_SCALAR = re.compile(r"\btype\s*:\s*(?:[\"'](?:string|integer|number|boolean)[\"']|\[(?P<l>[^\]\n]*)\])|\benum\s*:")
_R2_PART_FASTIFY = {"body": r"body", "query": r"(?:querystring|query)", "params": r"params"}
_R2_EV_SCALAR = r"\.(?:isString|isInt|isNumeric|isFloat|isBoolean|isEmail|isUUID|isMongoId|isAlphanumeric|isAlpha|isISO8601|toInt|toFloat|toBoolean)\("


def _r2_block(text: str, head: str) -> str | None:
    """Body of the first `cabeca {...}` object in texto (balanced braces, strings blanked), or None."""
    m = re.search(head + r"\s*\{", text)
    if not m:
        return None
    blind, level = _blind(text), 0
    for k in range(m.end() - 1, len(text)):
        if blind[k] == "{":
            level += 1
        elif blind[k] == "}":
            level -= 1
            if level == 0:
                return text[m.end():k]
    return None


def _r2_request_field(context: _Context, v: str, start_index: int, i: int) -> tuple[str, str] | None:
    """(request part, field) of a TS operand `req.body.f` / `request.query.f`, or of a name destructured from one."""
    m = re.fullmatch(r"\s*(?:req|request)\.(?P<p>body|query|params)(?:\?\.|\.)(?P<f>[\w$]+)\s*", v)
    if m:
        return m.group("p"), m.group("f")
    if not re.fullmatch(r"[A-Za-z_$][\w$]*", v.strip()):
        return None
    for k in range(i - 1, start_index - 1, -1):
        d = re.match(r"\s*(?:const|let|var)\s*\{(?P<n>[^}\n]*)\}\s*(?::[^=\n]{1,80})?=\s*(?:req|request)\.(?P<p>body|query|params)\b",
                     context.code[k])
        if d:
            for part in d.group("n").split(","):
                key, _, alias = part.split("=")[0].partition(":")
                if (alias or key).strip() == v.strip():
                    return d.group("p"), key.strip()
    return None


def _r2_typed_in_route(context: _Context, v: str, start_index: int, i: int) -> bool:
    """F-027: the same route validates the field as a scalar and rejects on failure: a Fastify route `schema`
    (`properties.f.type` string/integer/number/boolean or `enum`; a type list with 'object'/'array' does not count),
    or express-validator `body('f').isString()`-style chains with a `validationResult` abort in the handler. zod/Joi
    results and class-validator DTOs are not request roots for R2 (never tracked as request data)."""
    if context.language != "typescript":
        return False
    field = _r2_request_field(context, v, start_index, i)
    if field is None:
        return False
    part, f = field
    context.index.spend(LINE_COST_7B)
    route = _r2_function_route(context, start_index)
    if route is None:
        return False
    schema = _r2_block(route, r"\bschema\s*:")
    if schema is not None:
        section = _r2_block(schema, r"\b" + _R2_PART_FASTIFY[part] + r"\s*:")
        props = _r2_block(section, r"\bproperties\s*:") if section is not None else None
        definition = _r2_block(props, r"(?<![\w$])[\"']?" + re.escape(f) + r"[\"']?\s*:") if props is not None else None
        if definition is not None and _r2_def_scalar(definition):
            return True
    body = "\n".join(context.code[start_index:i + 1])
    chain = re.search(r"(?<![\w$.])" + _R2_EV_PART[part] + r"\(\s*[\"']" + re.escape(f) + r"[\"']\s*\)[^\n]*?" + _R2_EV_SCALAR,
                       route)
    aborts = re.search(r"\bvalidationResult\(", body) and re.search(
        r"if\s*\(\s*!\s*[\w$]+\.isEmpty\(\)\s*\)\s*\{?\s*(?:return|throw)\b|\.throw\(\s*\)", body)
    return bool(chain and aborts)


# express-validator location helpers: `body('f')` validates req.body.f only (`check` covers every location)
_R2_EV_PART = {"body": r"(?:body|check)", "query": r"(?:query|check)", "params": r"(?:param|check)"}
_R2_ROUTE = re.compile(r"(?<![\w$.])(?:app|fastify|server|router|instance|api)\.(?:get|post|put|patch|delete|route|all)"
                      r"\s*(?:<[^>\n]*>)?\s*\(")


def _r2_def_scalar(definition: str) -> bool:
    """Every `type:` in the field schema (anyOf/oneOf branches included) is scalar, or the field is an `enum`."""
    types = re.findall(r"\btype\s*:\s*(\[[^\]\n]*\]|[\"'][\w-]*[\"'])", definition)
    if not types:
        return re.search(r"\benum\s*:", definition) is not None and not re.search(r"\b(?:anyOf|oneOf)\s*:", definition)
    return all(re.fullmatch(r"\[?\s*(?:[\"'](?:string|integer|number|boolean|null)[\"']\s*,?\s*)+\]?", t) for t in types)


def _r2_function_route(context: _Context, start_index: int) -> str | None:
    """L1: text of the route call that owns the handler starting at line ini: the call it is an inline argument of,
    or, for a named handler, its only reference in the file when that is an argument of a route call."""
    code = context.code
    before = "\n".join(code[max(0, start_index - 80):start_index + 1])
    cutoff = max((m.end() for m in _R2_ROUTE.finditer(before)), default=None)
    if cutoff is not None:
        route = before[cutoff:]
        blind = _blind(route)
        if 1 + blind.count("(") - blind.count(")") >= 1:  # the route call is still open at the handler: inline
            return route
    function = _r7b_function(context.index, context.path, start_index)
    if function is None or function[1] != start_index:
        return None
    name = re.compile(r"(?<![\w$.])" + re.escape(function[0]) + r"(?![\w$])")
    uses = [(k, m) for k in range(len(code)) if not function[1] <= k <= function[2] for m in name.finditer(code[k])]
    context.index.spend(len(code) // 8 + 1)
    if len(uses) != 1:
        return None
    k, m = uses[0]
    if not re.match(r"\s*\)", code[k][m.end():]):
        return None
    text = "\n".join(code[max(0, k - 40):k] + [code[k][:m.start()]])
    cutoff = max((r.end() for r in _R2_ROUTE.finditer(text)), default=None)
    if cutoff is None:
        return None
    route = text[cutoff:]
    blind = _blind(route)
    return route if blind.count("(") - blind.count(")") == 0 else None


def _r2_callers(context: _Context, parameter: str, i: int) -> bool | None:
    """`parameter` is a parameter of the named function enclosing line i: whether some call of that function in the
    analysed files (same language) passes an uncoerced, unguarded request body/query value in that position; None
    when it is not a parameter. Memoized per (file, function, parameter)."""
    index = context.index
    function = _r7b_function(index, context.path, i)
    if function is None:
        return None
    name, start_index, _ = function
    memo = ("recall7b_parametro", context.path, start_index, parameter)
    if memo in index._summaries:
        return index._summaries[memo]
    index._summaries[memo] = None
    index.spend((i - start_index) // 8 + 1)
    params = _parameters(context.language, context.code, start_index, name)
    if parameter not in params or any(_reassigns(context.code[k], parameter) for k in range(start_index + 1, i)):
        return None
    position = params.index(parameter)
    key = ("recall7b_chamadores", context.lens.id, context.language, name, position)
    if key not in index._summaries:
        index._summaries[key] = False
        sites = _r7b_calls(index, context.language).get(name, ())
        call = None  # compiled on the first real call site (most helpers have none)
        for c, j in sites:
            if _r7b_function(index, c, j) is not None and _r7b_function(index, c, j)[1] == j \
                    and _r7b_function(index, c, j)[0] == name:
                continue  # the definition line itself
            index.spend(LINE_COST_7B)
            other = _r7b_context(index, context.lens, c)
            logic = other.logical[j][0]
            call = call or re.compile(r"(?<![\w$])" + re.escape(name) + r"\s*\(")
            k = call.search(logic)
            args = _arguments(logic[k.start():]) if k else []
            if len(args) <= position:
                continue
            a = args[position].strip()
            caller_start, _, own_c = _r7b_scope(other, j)
            index.spend((j - caller_start) // 8 + 1)
            values, containers = _r2_origins(other, caller_start, j) if own_c else (set(), set())
            if _r2_value(other, a, values, containers, 0) and not (
                    re.fullmatch(r"[A-Za-z_$][\w$]*", a) and (_r7b_typeof_guarded(other, a, caller_start, j)
                                                              or _protected(other, a, j))):
                index._summaries[key] = True
                break
    index._summaries[memo] = index._summaries[key]
    return index._summaries[memo]


_R2_GO_REQUEST = re.compile(r"\.(?:Query|QueryMap|PostFormMap|PostForm|Param|FormValue|QueryParam|QueryParams|FormParams|"
                           r"PostFormValue|DefaultQuery|GetQuery)\(|\b\w+\.(?:Form|PostForm|URL)\b|\.Request\.(?:Form|URL)\b")


def _r2_go_maps_decoded(code: list[str], start_index: int, i: int) -> set[str]:
    """Names of untyped maps (`map[string]interface{}`/`any`, `bson.M`) filled from the request body in [ini, i)."""
    declares = re.compile(r"\bvar\s+(?P<a>\w+)\s+(?:map\[string\](?:interface\{\}|any)|bson\.M)(?!\w)"
                         r"|(?<![\w.])(?P<b>\w+)\s*:=\s*(?:map\[string\](?:interface\{\}|any)|bson\.M)\{\}")
    maps = {m.group("a") or m.group("b") for k in range(start_index, i) for m in declares.finditer(code[k])}
    return {n for n in maps if any(re.search(r"(?:Bind\w*|Decode|Unmarshal)\([^()\n]*&" + re.escape(n) + r"\b", code[k])
                                    for k in range(start_index, i))}


def _r2_go_from_mapping(line: str, raw_value: re.Pattern | None) -> str | None:
    """`code, ok := body["code"]` / `code := body["code"]` (no type assertion to a scalar): the bound name."""
    if raw_value is None:
        return None
    m = re.match(r"\s*(?P<n>[A-Za-z_]\w*)\s*(?:,\s*\w+\s*)?:?=\s*(?P<r>[^\n]*)$", line)
    if not m or not raw_value.match(m.group("r")) or re.search(r"\]\s*\.\(\s*(?:string|int\d*|float\d*|bool)\s*\)", m.group("r")):
        return None
    return m.group("n")


_R2_GO_MAPPING_REQUEST = re.compile(r"\.(?:QueryMap|PostFormMap)\(|\.(?:Request\.)?(?:Form|PostForm)\s*[,}]|\.URL\.Query\(\)\s*[,}]")


def _r2_go_request_literal(rest: str) -> bool:
    """L1: a `bson.M{..}` literal whose KEY is a request accessor read (`bson.M{c.Query("f"): v}`: the client picks
    the field or a `$` operator), or whose value is a whole request map (`c.QueryMap(..)`, `r.Form`). A scalar
    request string as a value (`bson.M{"name": c.Query("name")}`) is not an operator object: not this sink."""
    blind = _blind(rest)
    level, start = 1, 0
    for k, c in enumerate(blind):
        if c in "([{":
            level += 1
        elif c in ")]}":
            level -= 1
            if level == 0:
                break
        elif c == ":" and level == 1 and _R2_GO_REQUEST.search(rest[start:k]):
            return True
        elif c == "," and level == 1:
            start = k + 1
    return _R2_GO_MAPPING_REQUEST.search(rest[:k + 1]) is not None


def _r2_go_mapping(context: _Context) -> dict:
    """R2a Go: `filter[k] = v` on a bson.M/bson.D of the function whose key comes from request data (directly, as a
    name bound from a request accessor, or as a range variable over request data bound by Bind/Decode/Query), or
    whose value is taken from an untyped map decoded from the request body (`body["user"]`, also inside `bson.M{..}`)."""
    output, code = {}, context.code
    for i, line in enumerate(code):
        m = re.match(r"^\s*(?P<m>[A-Za-z_]\w*)\[\s*(?P<k>[^\]\n]+?)\s*\]\s*=(?!=)\s*(?P<v>[^\n]*)", line)
        literal = re.search(r"\bbson\.M\s*\{", line) if not m else None
        if not m and not literal:
            continue
        start_index, _, own = _r7b_scope(context, i)
        if not own:
            continue
        context.index.spend(LINE_COST_7B + (i - start_index) // 8)
        decoded = _r2_go_maps_decoded(code, start_index, i)
        raw_value = re.compile(r"(?<![\w.])(?:" + "|".join(map(re.escape, decoded)) + r")\s*\[") if decoded else None
        if literal:
            rest = line[literal.end():]
            derived = {n for k in range(start_index, i) for n in [_r2_go_from_mapping(code[k], raw_value)] if n}
            uses = re.compile(r":\s*(?:" + "|".join(map(re.escape, derived)) + r")\s*[,}]") if derived else None
            if raw_value is not None and (raw_value.search(rest) or (uses is not None and uses.search(rest))):
                output[i + 1] = True
            elif _r2_go_request_literal(rest):
                output[i + 1] = True
            continue
        mapping = re.escape(m.group("m"))
        if not any(re.search(r"(?<![\w.])" + mapping + r"\s*:?=\s*(?:bson\.(?:M|D)\s*\{|make\(\s*bson\.M\b)|\bvar\s+"
                             + mapping + r"\s*=?\s*bson\.(?:M|D)\b", code[k]) for k in range(start_index, i)):
            continue
        key = m.group("k")
        if _R2_GO_REQUEST.search(key) or (raw_value is not None and raw_value.search(m.group("v"))):
            output[i + 1] = True
            continue
        if not re.fullmatch(r"[a-z_]\w*", key):
            continue
        last_write = next((k for k in range(i - 1, start_index - 1, -1) if _reassigns(code[k], key)), None)
        if last_write is not None and not re.match(r"^\s*for\b", code[last_write]):
            if _R2_GO_REQUEST.search(code[last_write][code[last_write].find("=") + 1:]):  # `field := c.Query("field")`
                output[i + 1] = not _protected(context, key, i)
            continue
        for h in range(i - 1, start_index - 1, -1):
            loop = re.match(r"^\s*for\s+(?P<a>\w+)\s*(?:,\s*(?P<b>\w+)\s*)?:=\s*range\s+(?P<e>[^{\n]+?)\s*\{", code[h])
            if not loop or key not in (loop.group("a"), loop.group("b")) or _end_keys(code, h) < i:
                continue
            expr, root = loop.group("e"), re.match(r"\s*([A-Za-z_]\w*)", loop.group("e"))
            r = re.escape(root.group(1)) if root else None
            of_request = bool(_R2_GO_REQUEST.search(expr)) or bool(r and any(
                re.search(r"(?:Bind\w*|Decode|Unmarshal)\([^()\n]*&" + r + r"\b|(?<![\w.])" + r + r"\s*:?=\s*[^\n]*"
                          + _R2_GO_REQUEST.pattern, code[k]) for k in range(start_index, h)))
            if of_request:
                output[i + 1] = not _protected(context, key, i)
            break
    return output


# --- R4: a value of a secret-bearing auto-serializable type serialized into a response (segredos) ---
_R4_SECRET = re.compile(r"(?i)(?:pass(?:wd|word|phrase)|senha|secret|segredo|api_?key|apikey|access_?key|private_?key|"
                         r"priv_?key|signing_?key|encryption_?key|client_?secret|credential|credencial|"
                         r"token(?!_?(?:types?|count|limit|len|ids?|expir\w*|ttl)$))")
# a secret-named field that only describes the secret (a flag, a counter, a timestamp, a policy) carries none
_R4_NAME_INERT = re.compile(r"(?:At|Expired|Changed|Set|Required|Enabled|Count|Hint|Policy|Length|Type|Types|Expiry|"
                             r"Expires|Ttl)$|_(?:at|expired|changed|set|required|enabled|count|hint|policy|length|type|"
                             r"types|expiry|expires|ttl)$")
_R4_TYPE_INERT = re.compile(
    r"^\s*(?:Option<|Optional<|Optional\[|\*|&)?\s*(?:bool|boolean|Boolean|int|long|short|byte|Integer|Long|Short|"
    r"Double|Float|double|float|BigDecimal|BigInteger|i8|i16|i32|i64|i128|isize|u16|u32|u64|u128|usize|f32|f64|"
    r"int\d*|uint\d*|float\d+|Instant|LocalDateTime|LocalDate|OffsetDateTime|ZonedDateTime|Date|Timestamp|Duration|"
    r"time\.Time|time\.Duration|(?:chrono::)?DateTime<[^<>]*>|NaiveDateTime|NaiveDate|datetime|date|timedelta)"
    r"\s*[>\]]?\s*$")
_R4_RESPONSE = {
    "rust": re.compile(r"(?<![\w:])Json\(|\bserde_json::to_(?:string|string_pretty|vec|value|writer)\(|"
                       r"\bHttpResponse::\w+\(\)\s*\.json\("),
    "go": re.compile(r"\.(?:JSON|IndentedJSON|JSONP|PureJSON|SecureJSON)\(\s*[^,()\n]+,|\bjson\.NewEncoder\([^()\n]*\)\.Encode\("),
    "java": re.compile(r"\bResponseEntity\.ok\(|\bResponseEntity\.(?:status\([^()\n]*\)|created\([^()\n]*\)|accepted\(\))"
                       r"\s*\.body\("),
    "python": re.compile(r"\bjsonify\(|\bJSONResponse\("),
}
_R4_REF = re.compile(r"(?:(?P<q>[A-Za-z_][\w.]*)\.)?(?P<t>[A-Z]\w*)")


def _r4_field_secret(name: str, kind: str) -> bool:
    return bool(_R4_SECRET.search(name)) and not _R4_NAME_INERT.search(name) and not _R4_TYPE_INERT.match(kind)


def _r4_package(index, path: str) -> str:
    """Package of a file: Java `package` declaration, else its directory (Go); Python/Rust: the file itself."""
    lang = index.files[path][0]
    if lang == "java":
        for line in index.code(path)[:60]:
            p = re.match(r"\s*package\s+([\w.]+)\s*;", line)
            if p:
                return p.group(1)
    if lang in ("java", "go"):
        return posixpath.dirname(path.replace("\\", "/"))
    return path


def _r4_imported(index, path: str) -> dict[str, str]:
    """Java: simple name -> package of each single-type import of the file."""
    key = ("recall7b_importados", path)
    if key not in index._summaries:
        output = {}
        if index.files[path][0] == "java":
            for line in index.code(path)[:200]:
                m = re.match(r"\s*import\s+([\w.]+)\.([A-Z]\w*)\s*;", line)
                if m:
                    output[m.group(2)] = m.group(1)
        index._summaries[key] = output
    return index._summaries[key]


def _r4_resolver(index, language: str, package: str, path: str, q: str | None, name: str) -> list[tuple[str, str]]:
    """Index keys a type reference resolves to: an explicit qualifier, then a Java import, then the same package;
    a single candidate; else every candidate (ambiguous, unresolvable: fail closed)."""
    types = _r4_types(index, language)
    candidates = types["por_nome"].get(name, [])
    if not candidates:
        return []
    if q and language == "go":
        return _r4_go_qualified(index, path, q.split(".")[-1], candidates)
    if q and language == "java":
        external = q.split(".")[-1]
        if external[:1].isupper():  # L2: a nested type `Outer.Inner`, indexed under that dotted name
            nested = types["por_nome"].get(external + "." + name, [])
            imported = _r4_imported(index, path).get(external) if path in index.files else None
            if imported is not None:
                return [k for k in nested if k[0] == imported]
            return [k for k in nested if k[0] == package] or nested
        return [k for k in candidates if k[0] == q]
    imported = _r4_imported(index, path).get(name) if path in index.files else None
    if imported is not None:  # a Java single-type import shadows same-package types
        return [k for k in candidates if k[0] == imported]
    same = [k for k in candidates if k[0] == package]
    return same or candidates


def _r4_go_name_package(index, directory: str) -> str:
    """Go `package` clause of the analysed files in a directory (its basename when none is found)."""
    key = ("recall7b_go_pacote", directory)
    if key not in index._summaries:
        name = posixpath.basename(directory)
        for c, (lang, _) in index.files.items():
            if lang == "go" and posixpath.dirname(c.replace("\\", "/")) == directory:
                p = next((m.group(1) for l in index.code(c)[:40] for m in [re.match(r"\s*package\s+(\w+)", l)] if m), None)
                if p:
                    name = p
                    break
        index._summaries[key] = name
    return index._summaries[key]


def _r4_go_imports(index, path: str) -> list[tuple[str | None, str]]:
    """(alias or None, import path) of each import of a Go file."""
    key = ("recall7b_go_importacoes", path)
    if key not in index._summaries:
        output, block = [], False
        for line in index.code(path)[:200]:
            if re.match(r"\s*import\s*\(\s*$", line):
                block = True
                continue
            if block and re.match(r"\s*\)", line):
                block = False
                continue
            m = re.match(r"\s*(?:import\s+)?(?P<a>[A-Za-z_]\w*|\.)?\s*\"(?P<p>[^\"\n]+)\"", line)
            if m and (block or re.match(r"\s*import\b", line)):
                output.append((m.group("a"), m.group("p")))
        index._summaries[key] = output
    return index._summaries[key]


def _r4_go_qualified(index, path: str, q: str, candidates: list) -> list:
    """L2: a Go qualifier resolved through the file's imports: an alias names its import, else the imported
    directory's `package` clause does (versioned dirs `models/v2` keep package `models`); the import path matches a
    type's directory by its trailing path segments. Without a matching import: the directory basename or package."""
    def matches_package(path_imp: str, directory: str) -> bool:
        return path_imp == directory or path_imp.endswith("/" + directory) or (
            posixpath.basename(path_imp) == posixpath.basename(directory) and bool(directory))
    imports = _r4_go_imports(index, path) if path in index.files else []
    output = []
    for alias, path_imp in imports:
        for k in candidates:
            if matches_package(path_imp, k[0]) and (alias or _r4_go_name_package(index, k[0])) == q and k not in output:
                output.append(k)
    if output or imports and any(a == q for a, _ in imports):
        return output
    return [k for k in candidates if posixpath.basename(k[0]) == q or _r4_go_name_package(index, k[0]) == q]


def _r4_types(index, language: str) -> dict:
    """Auto-serializable types of every analysed file of the language, keyed by (package, name): which carry a
    secret-named serialized field, directly or through a field of another such type (cached; 1/8 unit per line,
    one unit per type per fixpoint round)."""
    key = ("recall7b_tipos", language)
    if key not in index._summaries:
        types = {"por_nome": {}, "segredo": set()}
        index._summaries[key] = types  # set before resolution below (which reads `por_nome`)
        direct, refs = {}, {}
        for c, (lang, _) in index.files.items():
            if lang != language:
                continue
            code = index.code(c)
            index.spend(len(code) // 8 + 1)
            package = _r4_package(index, c)
            for name, fields in _R4_PARSERS[language](code):
                k = (package, name)
                types["por_nome"].setdefault(name, [])
                if k not in types["por_nome"][name]:
                    types["por_nome"][name].append(k)
                direct[k] = direct.get(k, False) or any(_r4_field_secret(f, t) for f, t in fields)
                refs.setdefault(k, []).extend((c, m.group("q"), m.group("t")) for _, t in fields
                                              for m in _R4_REF.finditer(t))
        nested = {k: {r for c, q, t in sequence for r in _r4_resolver(index, language, k[0], c, q, t)}
                     for k, sequence in refs.items()}
        secret = {k for k, d in direct.items() if d}
        changed = True
        while changed:
            index.spend(len(nested) + 1)
            new = {k for k, ts in nested.items() if k not in secret and ts & secret}
            secret |= new
            changed = bool(new)
        types["segredo"] = secret
    return index._summaries[key]


def _r4_rust(code: list[str]):
    serializable, deriving = False, None
    for i, line in enumerate(code):
        if deriving is not None or re.match(r"\s*#\[derive\(", line):  # derive lists may span lines
            deriving = (deriving or "") + " " + line
            if ")]" in line:
                serializable = serializable or bool(re.search(r"\bSerialize\b", deriving))
                deriving = None
            continue
        if re.match(r"\s*#\[", line) or not line.strip():
            continue
        m = re.match(r"\s*(?:pub(?:\([^)\n]*\))?\s+)?struct\s+(?P<n>\w+)[^{;(\n]*\{\s*$", line)
        if m and serializable:
            fields, skip = [], False
            for line_c in code[i + 1:_end_keys(code, i)]:
                if re.match(r"\s*#\[serde\([^\n]*\bskip(?:_serializing)?\b(?!_)", line_c):
                    skip = True
                    continue
                if not re.match(r"^\s*(?:pub\S*\s+)?[a-z_]\w*\s*:", line_c):
                    continue
                f = re.match(r"\s*(?:pub(?:\([^)\n]*\))?\s+)?(?P<f>[a-z_]\w*)\s*:\s*(?P<t>.+?),?\s*$", line_c)
                if f and not skip:
                    fields.append((f.group("f"), f.group("t")))
                skip = False  # any field-like line consumes the attribute
            yield m.group("n"), fields
        serializable = False


def _r4_go(code: list[str]):
    for i, line in enumerate(code):
        m = re.match(r"\s*type\s+(?P<n>\w+)\s+struct\s*\{\s*$", line)
        if not m:
            continue
        fields = []
        for line_c in code[i + 1:_end_keys(code, i)]:
            if re.search(r"\bjson:\"-\"", line_c):
                continue
            f = re.match(r"\s*(?P<fs>[A-Z]\w*(?:\s*,\s*[A-Z]\w*)*)\s+(?P<t>[^\x60\n]+?)\s*(?:\x60[^\x60\n]*\x60)?\s*$", line_c)
            e = re.match(r"\s*\*?(?P<t>[A-Z][\w.]*)\s*(?:\x60[^\x60\n]*\x60)?\s*$", line_c)
            if f:
                fields += [(n.strip(), f.group("t")) for n in f.group("fs").split(",")]
            elif e:
                fields.append(("", e.group("t")))
        yield m.group("n"), fields


_R4_JSONIGNORE = re.compile(r"@JsonIgnore\b(?!Properties)|\bWRITE_ONLY\b")


def _r4_java_annotations(body: list[str], k: int) -> str:
    """The annotation lines immediately above line k (up to the previous `;`, `{` or `}`) plus line k itself."""
    parts, j = [body[k]], k - 1
    while j >= 0:
        if re.match(r"\s*(?:$|//|/\*|\*)", body[j]):  # L2: comment and blank lines between annotation and field
            j -= 1
            continue
        if _without_texts(body[j]).rstrip().endswith((";", "{", "}")):
            break
        parts.append(body[j])
        j -= 1
    return " ".join(reversed(parts))


def _r4_java(code: list[str]):
    external: list[tuple[int, str]] = []  # (end line, dotted name) of the enclosing classes (L2: nested types)
    for name, fields, i, end in _r4_java_classes(code):
        external = [(f, n) for f, n in external if f >= i]
        yield name, fields
        if external:
            yield external[-1][1] + "." + name, fields
        external.append((end, (external[-1][1] + "." if external else "") + name))


def _r4_java_classes(code: list[str]):
    for i, line in enumerate(code):
        m = re.match(r"\s*(?:(?:public|private|protected|static|final|abstract)\s+)*(?:class|record)\s+(?P<n>\w+)"
                     r"(?:<[^>\n]*>)?\s*(?P<rc>\([^)\n]*\))?", line)
        if not m:
            continue
        end = _end_keys(code, i)
        body = code[i:end + 1]
        above_class = []
        for j in range(i - 1, max(-1, i - 12), -1):  # class-level annotations
            if not code[j].strip() or _without_texts(code[j]).rstrip().endswith((";", "{", "}")):
                break
            above_class.append(code[j])
        annotations = " ".join(above_class)
        lombok = re.search(r"@(?:Data|Getter|Value)\b", annotations) is not None
        ignored = set()
        for a in re.finditer(r"@JsonIgnoreProperties\((?P<a>[^)]*)\)", " ".join(above_class + [line])):
            if re.search(r"\ballowGetters\s*=\s*true\b", a.group("a")):
                continue  # L2: the listed fields stay serialized
            ignored |= set(re.findall(r"\"([^\"\n]+)\"", a.group("a")))
        fields = []
        if m.group("rc"):
            for comp in _arguments(m.group("rc")):
                c = re.match(r"\s*(?P<a>(?:@[\w.]+(?:\([^)]*\))?\s+)*)(?P<t>[\w<>\[\], .?]+?)\s+(?P<f>\w+)\s*$", comp)
                if c and not _R4_JSONIGNORE.search(c.group("a")) and c.group("f") not in ignored:
                    fields.append((c.group("f"), c.group("t")))
        getters = {}  # property -> hidden by @JsonIgnore
        for g in re.finditer(r"(?P<a>@JsonIgnore\b(?!Properties)[^\n]*\n\s*)?public\s+[^\n(=;]{1,120}?\b(?:get|is)"
                             r"(?P<p>[A-Z]\w*)\s*\(", "\n".join(body)):
            getters[g.group("p")] = getters.get(g.group("p"), False) or bool(g.group("a"))
        level = 0
        for k, line_c in enumerate(body):
            stripped = _without_texts(line_c)
            f = re.match(r"\s*(?:@[\w.]+(?:\([^)\n]*\))?\s*)*(?P<mod>(?:(?:public|private|protected|static|final|transient|"
                         r"volatile)\s+)*)(?P<t>[A-Z][\w<>\[\],.? ]*?|(?:char|byte|int|long|short|boolean|double|float)"
                         r"(?:\s*\[\s*\])*)\s+(?P<f>[a-z]\w*)\s*(?:=[^;\n]*)?;", line_c)
            if level == 1 and f and "static" not in f.group("mod") and f.group("f") not in ignored:
                property_name = f.group("f")[:1].upper() + f.group("f")[1:]
                visible = "public" in f.group("mod") or lombok or getters.get(property_name) is False
                if visible and not _R4_JSONIGNORE.search(_r4_java_annotations(body, k)):
                    fields.append((f.group("f"), f.group("t")))
            level += stripped.count("{") - stripped.count("}")
        yield m.group("n"), fields, i, end


def _r4_python(code: list[str]):
    for i, line in enumerate(code):
        m = re.match(r"(?P<r>\s*)class\s+(?P<n>\w+)\s*(?:\((?P<b>[^)\n]*)\))?\s*:", line)
        if not m:
            continue
        above = " ".join(code[max(0, i - 3):i])
        if not (re.search(r"@(?:dataclasses\.)?dataclass\b", above) or re.search(r"\b(?:BaseModel|SQLModel)\b", m.group("b") or "")):
            continue
        fields, base = [], None
        for line_c in code[i + 1:_end_python(code, i, len(m.group("r"))) + 1]:
            if not line_c.strip():
                continue
            base = _indent(line_c) if base is None else base
            f = re.match(r"\s*(?P<f>[A-Za-z_]\w*)\s*:\s*(?P<t>[^=\n]+?)\s*(?:=\s*(?P<d>.*))?$", line_c)
            if _indent(line_c) != base or not f:
                continue
            if re.search(r"\bexclude\s*=\s*True\b|\bSecret(?:Str|Bytes)\b", f.group("t") + " " + (f.group("d") or "")):
                continue
            fields.append((f.group("f"), f.group("t")))
        yield m.group("n"), fields


_R4_PARSERS = {"rust": _r4_rust, "go": _r4_go, "java": _r4_java, "python": _r4_python}
_R4_DECLARATION = {  # @v@: the serialized name; group t: its declared type text
    "rust": (r"\blet\s+(?:mut\s+)?@v@\s*:\s*&?(?P<t>[^=;\n]+?)\s*=", r"\blet\s+(?:mut\s+)?@v@\s*=\s*&?(?P<t>[A-Z]\w*)\s*(?:\{|::|\()",
             r"(?<![\w.])@v@\s*:\s*&?(?:mut\s+)?(?P<t>[A-Za-z_][\w:<>, ]*)"),
    "go": (r"\bvar\s+@v@\s+\*?(?P<t>[\w.\[\]*]+)", r"(?<![\w.])@v@\s*:?=\s*&?(?P<t>[A-Za-z]\w*(?:\.[A-Z]\w*)?)\s*\{",
           r"(?<![\w.])@v@\s+\*?(?P<t>[A-Za-z][\w.]*)\s*[,)]"),
    "java": (r"\b(?P<t>[A-Z][\w<>, ?.]*)\s+@v@\s*[=;,)]", r"\bvar\s+@v@\s*=\s*new\s+(?P<t>[A-Z][\w.]*)"),
    "python": (r"(?<![\w.])@v@\s*(?::\s*[^=\n]+?)?\s*=\s*(?P<t>[A-Z]\w*)\(", r"(?<![\w.])@v@\s*:\s*(?P<t>[A-Z][\w\[\], .|]*)"),
}


def _r4_argument_type(context: _Context, argument: str, i: int) -> list[tuple[str | None, str]]:
    """(qualifier, type name) references of the serialized value: a literal/constructor, or its declared type."""
    a = re.sub(r"^\s*(?:&\s*(?:mut\s+)?|\*)", "", argument).strip()
    a = re.sub(r"(?:\.clone\(\)|\.to_owned\(\)|\?)+$", "", a).strip()
    literal = re.match(r"(?:new\s+)?(?:(?P<q>[\w.]+)(?:\.|::))?(?P<t>[A-Z]\w*)\s*(?:\{|\(|::new\b|::from\b)", a)
    if literal:
        q = literal.group("q") if context.language in ("go", "java") else None
        return [(q, literal.group("t"))]
    if not re.fullmatch(r"[a-z_]\w*", a):
        return []
    start_index, _, _ = _r7b_scope(context, i)
    for k in range(i, start_index - 1, -1):
        for shape in _R4_DECLARATION[context.language]:
            d = re.search(shape.replace("@v@", re.escape(a)), context.code[k])
            if d:
                return [(m.group("q") if context.language in ("go", "java") else None, m.group("t"))
                        for m in _R4_REF.finditer(d.group("t"))]
    return []


def _r4_serialized(context: _Context) -> dict:
    lang, output, code = context.language, {}, context.code
    response = _R4_RESPONSE[lang]
    types, package = None, None
    for i in _r7b_starts(context):
        if not response.search(code[i]) or any(p.match(code[i]) for p in _DEFINITIONS[lang]):
            continue
        context.index.spend(LINE_COST_7B)
        logic = context.logical[i][0]
        for m in response.finditer(logic):
            args = _arguments(logic[m.end() - 1:]) if logic[m.end() - 1] == "(" else _arguments(logic[m.start():])
            if lang == "go" and m.group(0).startswith("."):
                args = _arguments(logic[m.start():])[1:2]
            if not args:
                continue
            refs = _r4_argument_type(context, args[0], i)
            if not refs:
                continue
            types = _r4_types(context.index, lang) if types is None else types
            package = _r4_package(context.index, context.path) if package is None else package
            if any(k in types["segredo"] for q, t in refs
                   for k in _r4_resolver(context.index, lang, package, context.path, q, t)):
                output[i + 1] = True
    return output


# --- Code-level credits for JSON-defined 7b sinks (called from _via_helper; each credit removes the credited
# expression from the statement and requires that no sink pattern of the lens still matches) ---
_R1_PARSE_GO = re.compile(r"\.Parse\(\s*(?:string\(\s*)?(?P<v>[A-Za-z_]\w*)\s*\)?\s*\)")
_R1_TEMPLATE_PY = re.compile(r"(?:\bTemplate|\.from_string|\brender_template_string)\(\s*(?P<a>[^,)\n][^\n]*)")
_LIT_ARQ = r"(?:[rbu]?[\"'][^\"'{}\n]*[\"']|__file__|os\.path\.dirname\(\s*__file__\s*\))"
_PATH_LITERAL = (r"(?:" + _LIT_ARQ + r"|os\.path\.join\(\s*" + _LIT_ARQ + r"(?:\s*,\s*" + _LIT_ARQ + r")*\s*\))")
_R1_READ_PY = re.compile(
    r"(?:open\(\s*" + _PATH_LITERAL + r"(?:\s*,\s*[^()\n]{0,80})?\)\.read\(\s*\)"
    r"|(?:pathlib\.)?Path\(\s*" + _PATH_LITERAL + r"\s*\)(?:\s*/\s*" + _LIT_ARQ + r")*\.read_text\([^()\n]{0,60}\)"
    r"|(?:pkgutil\.get_data|importlib\.resources\.read_text|resources\.read_text)\(\s*" + _LIT_ARQ + r"\s*,\s*"
    + _LIT_ARQ + r"\s*\)(?:\.decode\([^()\n]{0,30}\))?)")
_R6_ROOT_CONFIG = r"(?:(?:this|self|[a-z]\w{0,20})\.)?(?:cfg|config|conf|settings|opts|options|Config|Settings)\b"
_R6_REQUEST_DATA = re.compile(
    r"\b(?:req|request|r|c|ctx)\.(?:body|query|params|Query|Param|FormValue|URL|PostForm|Form|QueryParam|getParameter)\b"
    r"|getParameter\(|FormValue\(|QueryParam\(|@RequestParam\b|\.Query\(")
_R7_TERNARY = r"^\s*(?P<l>@L@)\.(?:contains|includes|has|containsKey)\(\s*(?P<x>[\w$]+)\s*\)\s*\?\s*(?P=x)\s*:\s*" + _LIT + r"\s*;?\s*$"
_R7_TERNARY_PY = r"^\s*(?P<x>\w+)\s+if\s+(?P=x)\s+in\s+(?P<l>@L@)\s+else\s+" + _LIT + r"\s*$"


def _r1_go_literal(context: _Context, name: str) -> bool:
    """Go: a package-level `//go:embed` variable or a `const` (the template text ships with the binary)."""
    file = _file_context(context)
    key = ("recall7b_embed", name)
    if key not in file._searches:
        if file.index is not None:
            file.index.spend(len(file.lines) // 8 + 1)
        n, lines, finding = re.escape(name), file.lines, False
        bindings = [k for k, l in enumerate(file.code) if _reassigns(l, name) or re.match(r"\s*var\s+" + n + r"\b", l)]
        if len(bindings) == 1 and file._key("funcao", bindings[0])[0] != "funcao":
            k = bindings[0]
            previous = next((lines[j] for j in range(k - 1, -1, -1) if lines[j].strip()), "")
            finding = bool(re.match(r"\s*var\s+" + n + r"\s+(?:string|\[\]byte)\s*$", lines[k])
                          and re.match(r"\s*//go:embed\s", previous)) \
                or bool(re.match(r"\s*(?:const\s+)?" + n + r"\s*(?:string\s*)?=\s*(?:\x60|\")", lines[k])
                        and (re.match(r"\s*const\b", lines[k]) or _in_block_const(file.code, k)))
        file._searches[key] = finding
    return file._searches[key]


def _r1_py_read(context: _Context, expression: str, i: int) -> bool:
    """Python: the template text is a literal-path file read, inline or a name bound once to one (or `f.read()` of a
    `with open(<literal>) as f`)."""
    e = expression.strip()
    if _R1_READ_PY.fullmatch(e):
        return True
    m = re.fullmatch(r"(?P<f>[A-Za-z_]\w*)\.read\(\s*\)", e)
    start_index, _, _ = _r7b_scope(context, i)
    if m:
        opened = re.compile(r"\bwith\s+open\(\s*" + _PATH_LITERAL + r"[^\n]*\)\s+as\s+" + re.escape(m.group("f")) + r"\s*:")
        return any(opened.search(context.code[k]) for k in range(start_index, i))
    if not re.fullmatch(r"[A-Za-z_]\w*", e):
        return False
    bindings = [k for k, l in enumerate(context.code) if _reassigns(l, e)]
    if len(bindings) != 1 or (bindings[0] >= i and context._key("funcao", bindings[0])[0] == "funcao"):
        return False  # bound once: at module level, or before the use
    k = bindings[0]
    a = _ASSIGNMENT.match(context.code[k]) or re.match(r"\s*(?P<t>[A-Z_]\w*)\s*=(?!=)", context.code[k])
    return bool(a) and a.group("t") == e and _r1_py_read(context, context.logical[k][0][a.end():].strip(), k)


def _r6_config(context: _Context, expression: str) -> bool:
    """A dotted name rooted in a config object never assigned from request data in the file (P4: operator data)."""
    e = expression.strip()
    m = re.fullmatch(r"(?P<r>" + _R6_ROOT_CONFIG + r")(?:\.[A-Za-z_]\w*)+", e)
    if not m:
        return False
    root = re.escape(m.group("r").split(".")[-1])
    assigns = re.compile(r"(?<![\w$])" + root + r"(?:\.\w+)*\s*:?=(?!=)\s*(?P<r>.*)")
    file = _file_context(context)
    key = ("recall7b_config", root)
    if key not in file._searches:
        if file.index is not None:
            file.index.spend(len(file.code) // 8 + 1)
        target = re.compile(r"\b(?:Bind\w*|ShouldBind\w*|MustBind\w*|BodyParser|Decode|Unmarshal)\([^()\n]*&\s*" + root + r"\b")
        file._searches[key] = not any(((a := assigns.search(l)) and _R6_REQUEST_DATA.search(a.group("r")))
                                         or target.search(l) for l in file.code)  # L1: a decode/bind target is request data
    return file._searches[key]


def _r7_ternary(context: _Context, value: str, i: int) -> bool:
    """K11-style: `v = ALLOWED.contains(x) ? x : "lit"` / `v = x if x in ALLOWED else "lit"` (top-level, last
    binding before line i): v is an allowlisted value or a literal."""
    start_index, _, own = _r7b_scope(context, i)
    k = _last_assignment(context, value, start_index, i) if own else None
    if k is None or not _at_top(context, k, i):
        return False
    m = _ASSIGNMENT.match(context.code[k])
    if not m or m.group("t") != value:
        return False
    lists = _lists_visible(context, k)
    right = context.lines[k][m.end():]
    return any(re.match(f.replace("@L@", lists), right) for f in (_R7_TERNARY, _R7_TERNARY_PY))


# --- R9.2: the query text passed with a params tuple/array is a local whose binding or rebinding in the same
# function composes non-literal data (the params argument is then no credit). A bare helper parameter is not judged
# here: its callers build the text and are judged at the call site. ---
_R92_CALL = re.compile(r"\.(?:execute|executemany|query)\(\s*(?P<v>[A-Za-z_$][\w$]*)\s*,")


def _r92_extension(lines: list[str], k: int) -> int:
    """Last line of the statement at k, joined past the 10-line cap (the whole value is read, never credited)."""
    j = k
    while j + 1 < len(lines) and j - k < 400:
        current, next_item = _without_texts(lines[j]).rstrip(), lines[j + 1].strip()
        if not (current.endswith(("+", "(", ",", "\\", "=", "%")) or next_item.startswith(("+", ".", "%"))):
            break
        j += 1
    return j


_R92_CONVERSION = (r"(?:int|float|Number|parseInt|parseFloat|Math\.(?:floor|ceil|round|min|max|trunc)|len|range|"
                  r"str\(\s*int|str\(\s*len)")


def _r92_without_numeric(context: _Context, text: str) -> str:
    """R9.2: numeric expressions blanked (K11 `_without_numeric`, plus int/float/Number/parseInt/len/range calls and
    `"?" * n`-style placeholder repeats): never SQL text."""
    text = _without_numeric(context, text)
    conversion = re.compile(r"(?<![\w$.])(?:int|float|Number|parseInt|parseFloat|len|range|Math\.(?:floor|ceil|round|min|max|"
                           r"trunc))(?=\s*\()")
    for m in reversed(list(conversion.finditer(text))):
        end = m.end() + _call_end(text[m.end():])
        text = text[:m.start()] + " 0 " + text[end:]
    text = re.sub(r"(?<![\w$.])(?:str|String)\(\s*0\s*\)", " 0 ", text)
    return re.sub(r"(?:\[\s*)?(?:\"\"|''|``)(?:\s*\])?\s*\*\s*(?:0\b|[A-Za-z_]\w*)", " 0 ", text)  # "?" * n, ["?"] * n


def _r92_numeric(context: _Context, name: str, start_index: int, k: int) -> bool:
    """`name` is last bound (before line k, in the function) to a numeric conversion, a length or an index:
    `limit = int(request.args.get("l", 10))`, `const n = Number(req.query.n) || 10`, `for i in range(len(x))`."""
    n = re.escape(name)
    for j in range(k - 1, start_index - 1, -1):
        line = context.code[j]
        loop = re.match(r"\s*for\s+(?:\(\s*(?:let|const|var)\s+)?" + n + r"\b[^\n]*?\b(?:in\s+range\(|=\s*0\s*;)", line)
        if loop:
            return True
        m = re.match(r"\s*(?:(?:const|let|var)\s+)?" + n + r"\s*(?::[^=\n]{1,40})?=(?![=>])\s*(?P<r>.*?)\s*;?\s*$", line)
        if not m:
            if _reassigns(line, name):
                return False
            continue
        r = _r92_without_numeric(context, m.group("r"))
        return re.fullmatch(r"[\s0()]*(?:(?:\|\||\?\?|or)\s*-?\d+\s*)?", r) is not None
    return False


def _r92_compound(context: _Context) -> dict:
    output, code = {}, context.code
    for i in _r7b_starts(context):
        m = _R92_CALL.search(code[i])
        if not m:
            continue
        v = m.group("v")
        start_index, _, own = _r7b_scope(context, i)
        if not own:
            continue
        context.index.spend(LINE_COST_7B + (i - start_index) // 8)
        binds = re.compile(r"^\s*(?:(?:const|let|var)\s+)?" + re.escape(v) + r"\s*(?::[^=\n]{1,80})?(?P<op>\+=|=)(?![=>])\s*(?P<r>.*)$")
        compounds = []
        for k in range(start_index, i):
            b = binds.match(code[k])
            if not b:
                continue
            end = _r92_extension(code, k)
            right = " ".join([b.group("r")] + [code[j] for j in range(k + 1, end + 1)])
            blind = re.sub(r"([\"'`])x*\1", r"\1\1", _blind(right))  # string bodies emptied
            blind = re.sub(r"`[^`]*`", lambda t: "``" + " ".join(re.findall(r"\$\{[^{}]*\}", t.group(0))), blind)  # template text
            blind = _r92_without_numeric(context, blind)
            names = [t.group(1) for t in re.finditer(r"(?<![\w$.])([A-Za-z_$][\w$]*)", re.sub(
                r"(?<![\w$])[fFrRbBuU]{1,2}(?=[\"'])", "", blind))]
            names = [n for n in names if not _r92_numeric(context, n, start_index, k)]
            names += [n for n in re.findall(r"\{\s*([A-Za-z_]\w*)", " ".join(re.findall(r"(?<![\w$])[fF][rR]?[\"']([^\"'\n]*)", right)))
                      if not _r92_numeric(context, n, start_index, k)]
            names += [n for n in re.findall(r"\$\{\s*([A-Za-z_$][\w$]*)\s*\}", right) if not _r92_numeric(context, n, start_index, k)]
            names += re.findall(r"\$\{(?!\s*[A-Za-z_$][\w$]*\s*\})\s*([A-Za-z_$][\w$]*)", _r92_without_numeric(context, right))
            if any(n != v and n not in ("$", "await", "new", "String", "str", "None", "null", "true", "false", "True", "False")
                   and not _constant_literal(context, n) and not _protected(context, n, k) for n in names):
                compounds.append(k)
        if compounds:
            output[i + 1] = True
    return output


def _credit_7b(sinks, context: _Context, i: int) -> bool:
    """Credits for the cycle 7b JSON sinks whose proof needs code: R1 template text shipped with the program (Go
    `//go:embed`/const, Python literal-path file reads), R6 redirect targets from config objects, and R7 format
    arguments chosen by an allowlist ternary."""
    lens, lang, logic = context.lens.id, context.language, context.logical[i][0]
    swaps = []
    if lens == "injecao" and lang == "go":
        swaps = [m.span("v") for m in _R1_PARSE_GO.finditer(logic) if _r1_go_literal(context, m.group("v"))]
    elif lens == "injecao" and lang == "python":
        for m in _R1_TEMPLATE_PY.finditer(logic):
            opens = logic.rfind("(", 0, m.start("a"))
            arg = _argument_integer(logic[opens:])
            if arg.strip() and (_r1_py_read(context, arg, i) or _c2_source_constant(context, arg)):
                swaps.append((opens + 1, opens + 1 + len(arg)))
    elif lens == "ssrf_xxe_redirect" and re.search(r"\.(?:Redirect|redirect|To)\(|\bRedirectView\(", logic):
        swaps = [(m.start(), m.end()) for m in re.finditer(r"(?<![\w$.])" + _R6_ROOT_CONFIG + r"(?:\.[A-Za-z_]\w*)+", logic)
                  if _r6_config(context, m.group(0))]
    if lens == "injecao" and lang in _C10_SOURCE:
        swaps = swaps + _c10_swaps(context, logic)
    if lens == "injecao" and lang in ("typescript", "python") and re.search(r"\$?\{\s*[A-Za-z_$][\w$]*\s*\}", logic):
        start_index, _, own = _r7b_scope(context, i)
        if own:  # L1: interpolated names last bound to a numeric conversion (`const limit = Number(q) || 10`)
            swaps = swaps + [m.span() for m in re.finditer(r"\$?\{\s*([A-Za-z_$][\w$]*)\s*\}", logic)
                               if _r92_numeric(context, m.group(1), start_index, i)]
    if swaps:
        clean = logic
        for a, b in sorted(swaps, reverse=True):
            clean = clean[:a] + '""' + clean[b:]
        if not any(p.search(clean) for p in sinks):
            return True
    if lens == "injecao":
        _, args = _candidates(_reduce_roles(context, _declaration(context, i)), None)
        if args and any(_r7_ternary(context, v, i) for v in args) and all(
                _r7_ternary(context, v, i) or _protected(context, v, i) for v in args):
            return True
    return False


# --- R9.3: an interpreter launched with its program on stdin, forms the L1 `_interpreter_stdin` does not read
# (`args=` keyword, `env` launcher, `with Popen(..) as p, ..:`, asyncio, `writelines`, `print(.., file=p.stdin)`) ---
_R9_INTERPRETER = r"[\"'](?:/(?:usr/)?bin/)?(?:sh|bash|zsh|dash|python3?|node|ruby|perl|php|pwsh|powershell)[\"']"
_R9_ENV = r"(?:[\"'](?:/(?:usr/)?bin/)?env[\"']\s*,\s*)?"
_R9_THROWS = re.compile(r"(?:\b(?:subprocess\.)?Popen\(\s*(?:args\s*=\s*)?\[\s*|\b(?:asyncio\.)?create_subprocess_exec\(\s*)"
                       + _R9_ENV + _R9_INTERPRETER)


def _r9_stdin(context: _Context) -> dict:
    output, code = {}, context.code
    for i in _r7b_starts(context):
        if "Popen" not in code[i] and "create_subprocess_exec" not in code[i]:
            continue
        logic = context.logical[i][0]
        m = _R9_THROWS.search(logic)
        if not m:
            continue
        context.index.spend(LINE_COST_7B)
        before = re.search(r"(?P<v>[A-Za-z_]\w*)\s*=\s*(?:await\s+)?[\w.]*$", logic[:m.start()].rstrip())
        opens = logic.find("(", m.start())
        after = re.match(r"\s+as\s+(?P<v>[A-Za-z_]\w*)", logic[opens + _call_end(logic[opens:]):]) if opens >= 0 else None
        target = (before or after).group("v") if (before or after) else None
        if target is None:
            continue
        _, end, _ = _r7b_scope(context, i)
        context.index.spend((end - i) // 8 + 1)
        v = re.escape(target)
        usage = re.compile(r"(?<![\w.])" + v + r"\s*\.\s*(?:communicate\(\s*(?:input\s*=\s*)?|stdin\s*\.\s*write(?:lines)?\(\s*)"
                         + _NOT_LITERAL + r"|\bprint\((?![rbuRBU]{0,2}[\"'][^\"'\n]{0,400}[\"']\s*,\s*file\s*=)[^\n]*\bfile\s*=\s*"
                         + v + r"\.stdin\b")
        for k in range(i, end + 1):
            if k > i and re.match(r"\s*" + v + r"\s*=(?!=)", code[k]):
                break
            if usage.search(code[k]) and not _r9_program_constant(context, k):
                output[k + 1] = True
    return output


def _r9_program_constant(context: _Context, k: int) -> bool:
    """L1: the program written to stdin is a proven module literal constant (`p.communicate(SCRIPT.encode())`)."""
    logic = context.logical[k][0]
    m = re.search(r"(?:communicate|write(?:lines)?|print)\(", logic)
    if not m:
        return False
    arg = re.sub(r"^\s*input\s*=\s*", "", _argument_integer(logic[m.end() - 1:]))
    n = re.fullmatch(r"\s*([A-Za-z_]\w*)(?:\.encode\(\s*(?:[\"'][\w-]+[\"'])?\s*\))?\s*", arg)
    return bool(n) and _definition_literal(context, n.group(1), _R9_LIT_ESCAPES) is not None


# C2 template constants: _R9_LIT_ESCAPES plus Rust raw strings `r#"..."#` and implicit literal concatenation
_C2_LIT = (r"(?:(?:[bBrRuU]{0,2}(?:\"\"\"[\s\S]*?\"\"\"|'''[\s\S]*?'''|\"(?:[^\"\\\n]|\\[\s\S])*\"|'(?:[^'\\\n]|\\.)*')"
           r"|r#+\"[\s\S]*?\"#+|\x60[^\x60$\\]*\x60)(?:\s*\\?\s*[bBrRuU]{0,2}(?:\"(?:[^\"\\\n]|\\[\s\S])*\"|'(?:[^'\\\n]|\\.)*'))*)")
# a program text constant may carry escapes (`"set -e\\n..."`) and triple quotes; still one literal, never data
_R9_LIT_ESCAPES = (r"(?:[bBrRuU]{0,2}(?:\"\"\"[\s\S]*?\"\"\"|\'\'\'[\s\S]*?\'\'\'|\"(?:[^\"\\\n]|\\.)*\"|'(?:[^'\\\n]|\\.)*'))")


_R9_GO_QUERY = re.compile(r"\.(?:Query|QueryRow|Exec)(?:Context)?\(")


def _r9_go_request(context: _Context) -> dict:
    """R9 Go: the query text joins a request accessor read (`r.URL.Query().Get(..)`, `c.Query(..)`, `r.FormValue(..)`);
    the generic credit for calls with literal arguments must not clear it."""
    output = {}
    for i in _r7b_starts(context):
        if not _R9_GO_QUERY.search(context.code[i]):
            continue
        logic = context.logical[i][0]
        m = _R9_GO_QUERY.search(logic)
        args = _arguments(logic[m.end() - 1:]) if m else []
        if args and re.fullmatch(r"\s*(?:ctx|c|r\.Context\(\))\s*", args[0]) and len(args) > 1:
            args = args[1:]
        if args and "+" in _blind(args[0]) and _R2_GO_REQUEST.search(args[0]):
            context.index.spend(LINE_COST_7B)
            output[i + 1] = True
    return output


# --- G1 C2: a template/query source that is a proven constant (bare name bound once, at top level, to one literal) ---
_C2_DEFINITION = {
    "rust": r"^(?:pub(?:\([^)\n]*\))?\s+)?(?:const|static)\s+(?!mut\b)@n@\s*:\s*&\s*(?:'static\s+)?str\s*=\s*",
    "go": r"^(?:const\s+)?@n@(?:\s+string)?\s*=\s*",
    "java": r"^\s*(?:(?:private|public|protected|static|final)\s+){2,4}String\s+@n@\s*=\s*",
    "typescript": r"^(?:export\s+)?const\s+@n@\s*(?::\s*string\s*)?=\s*",
    "python": r"^@n@\s*(?::\s*(?:str|Final(?:\[str\])?)\s*)?=\s*",
}
_C2_END = r"\s*;?\s*(?:(?://|#)[^\n]*)?(?:\n|$)"


def _c2_constant(context: _Context, name: str) -> bool:
    """`name` is bound exactly once in its file, at top level (Java: `static final String`; Go: also a `const (..)`
    block line), to one string literal that may span lines (Python triple quotes, Rust `\\`-continued or raw strings,
    Go/TS backtick text without `${`), and no analysed file of the language assigns it again (`global` included)."""
    shape = _C2_DEFINITION.get(context.language)
    if shape is None or not re.fullmatch(r"[A-Za-z_]\w*", name):
        return False
    index = context.index
    key = ("c2_constante", context.path, name)
    if index is not None and key in index._summaries:
        return index._summaries[key]
    lines = context.lines
    definition = re.compile(shape.replace("@n@", re.escape(name)))
    found = [j for j, l in enumerate(lines) if definition.match(l)
               or (context.language == "go" and _in_block_const(context.code, j)
                   and re.match(r"\s*" + re.escape(name) + r"(?:\s+string)?\s*=\s*", l))]
    ok = False
    if len(found) == 1:
        j = found[0]
        rest = "\n".join(lines[j:j + 400])
        m = definition.match(rest) or re.match(r"\s*" + re.escape(name) + r"(?:\s+string)?\s*=\s*", rest)
        ok = re.match(_C2_LIT + _C2_END, rest[m.end():]) is not None
    if ok and index is not None:
        assigns = re.compile(r"(?<![\w$.])" + re.escape(name) + r"\s*(?:[-+*/%|&]|\.\.)?=(?![=>])|\bglobal\s+[^\n]*\b"
                             + re.escape(name) + r"\b")
        for c, (lang, _) in index.files.items():
            if lang != context.language:
                continue
            code = index.code(c)
            index.spend(len(code) // 8 + 1)
            if sum(1 for k, l in enumerate(code) if assigns.search(l)
                   and not (c == context.path and k == found[0])) > 0:
                ok = False
                break
    if index is not None:
        index._summaries[key] = ok
    return ok


def _c2_source_constant(context: _Context, argument: str) -> bool:
    """G1 C2: the template source argument is a literal, Rust `include_str!("..")`, or a C2 constant name; any
    composition (`+`, `%`, `.format`, f-string, `format!`, `.replace(`) is neither and stays judged."""
    a = re.sub(r"^\s*&\s*", "", argument).strip()
    if context.language == "rust" and re.fullmatch(r"include_str!\(\s*\"[^\"\n]*\"\s*\)", a):
        return True
    if re.fullmatch(_C2_LIT, a):
        return True
    return _c2_constant(context, a)


# --- G1 C10: template engines compiling a source argument (index of the source argument per call form) ---
_C10_SOURCE = {
    "rust": ((re.compile(r"\bTera::one_off\(|(?:\bTera::|\.)render_str\(|\.template_from_str\(|\.render_template\("), 0),
             (re.compile(r"\.(?:add_raw_template|add_template|add_template_owned|register_template_string)\("), 1)),
    "typescript": ((re.compile(r"\b(?:ejs\.(?:render|compile)|pug\.(?:render|compile)|[Hh]andlebars\.compile|"
                               r"nunjucks\.renderString|(?:_|lodash)\.template)\("), 0),),
    "java": ((re.compile(r"\bVelocity\.evaluate\("), 3),),
}


def _c10_swaps(context: _Context, logic: str) -> list[tuple[int, int]]:
    """Spans of template-source arguments proven constant (C2) in the statement."""
    swaps = []
    for pattern, position in _C10_SOURCE.get(context.language, ()):
        for m in pattern.finditer(logic):
            opens = m.end() - 1
            args = _arguments(logic[opens:])
            if len(args) <= position or not _c2_source_constant(context, args[position]):
                continue
            start = opens + 1 + sum(len(a) + 1 for a in args[:position])
            swaps.append((start, start + len(args[position])))
    return swaps


# --- G1 C7: a NoSQL query parsed from composed text (JSON / shell syntax) ---
_C7_CALL = {
    "java": re.compile(r"\bnew\s+Basic(?:Query|Update)\(|\b(?:Document|BasicDBObject)\.parse\(|\bcom\.mongodb\.util\.JSON\.parse\("
                       r"|\.executeCommand\("),
    # Python/TS: only the parse call over composed text in place (a plain `json.loads(x)` / `JSON.parse(x)` is far
    # too common to judge through its variable, and the whole-file trigger must cover every line the class judges)
    "python": re.compile(r"(?<![\w.])(?:json|json_util|bson\.json_util)\.loads\(\s*(?:[fF][rR]?[\"']|[\"'][^\"'\n]*[\"']\s*(?:\+|%)"
                         r"|[A-Za-z_][\w.]*(?:\[[^\]\n]{0,80}\])?\s*\+)"),
    "typescript": re.compile(r"(?<![\w$.])E?JSON\.parse\(\s*(?:\x60[^\x60\n]*\$\{|[\"'][^\"'\n]*[\"']\s*\+|[A-Za-z_$][\w$.]*\s*\+)"),
    "go": re.compile(r"\bbson\.Unmarshal(?:Ext)?JSON\("),
}
_C7_COLLECTION = re.compile(r"\.(?:find\w*|update_\w+|update(?:One|Many)|delete_\w+|delete(?:One|Many)|aggregate|"
                         r"count_?[dD]ocuments|replace_?[oO]ne|Find\w*|UpdateOne|UpdateMany|DeleteOne|DeleteMany|"
                         r"Aggregate|CountDocuments)\(")


def _c7_compound(context: _Context, text: str) -> bool:
    """The expression text composes data into a string: `+`, `%`/`.format(`/f-string (Python), `String.format`/
    `.formatted(` (Java), `${..}` templates (TS), `fmt.Sprintf` (Go); literals and C2 constants are not."""
    t = text.strip()
    blind = _blind(t)
    if re.search(r"\$\{", t) and "\x60" in t:
        return True
    if context.language == "python" and re.match(r"[fF][rR]?[\"']", t) and "{" in t:
        return True
    return re.search(r"\+|\bString\.format\(|\.formatted\(|\bfmt\.Sprintf\(|\.format\(|[\"']\s*%\s*[\w(]", blind) is not None


def _c7_nosql_text(context: _Context) -> dict:
    output, code = {}, context.code
    call = _C7_CALL[context.language]
    collection = None
    for i in _r7b_starts(context):
        if not call.search(code[i]):
            continue
        if context.language in ("python", "typescript"):  # the parsed object must be able to reach a collection call
            if collection is None:
                context.index.spend(len(code) // 8 + 1)
                collection = any(_C7_COLLECTION.search(l) for l in code)
            if not collection:
                continue
        context.index.spend(LINE_COST_7B)
        logic = context.logical[i][0]
        for m in call.finditer(logic):
            args = _arguments(logic[m.end() - 1:])
            if not args:
                continue
            a = re.sub(r"^\s*\[\]byte\(\s*(.*)\)\s*$", r"\1", args[0].strip())
            if _c2_source_constant(context, a):
                continue
            if _c7_compound(context, a) or (context.language in ("java", "go") and _c7_variable_compound(context, a, i)):
                output[i + 1] = True
    return output


def _c7_variable_compound(context: _Context, name: str, i: int) -> bool:
    """A bare name whose last binding before line i in the function composes data (or is appended to)."""
    if not re.fullmatch(r"[A-Za-z_$][\w$]*", name):
        return False
    start_index, _, own = _r7b_scope(context, i)
    if not own:
        return False
    context.index.spend((i - start_index) // 8 + 1)
    binds = re.compile(r"^\s*(?:(?:const|let|var|final|String|var\s+\w+)\s+)?(?:[\w<>\[\]]+\s+)?" + re.escape(name)
                      + r"\s*(?::[^=\n]{1,80})?(?P<op>\+=|:?=)(?![=>])\s*(?P<r>.*)$")
    for k in range(i - 1, start_index - 1, -1):
        b = binds.match(context.code[k])
        if b:
            return b.group("op") == "+=" or _c7_compound(context, context.logical[k][0][context.logical[k][0].find("=") + 1:]
                                                         if context.logical[k][1] > k else b.group("r"))
    return False


# --- G1 C9: sqlx QueryBuilder / Separated receiving raw text (`push(format!(..))`, `push(&s)`) ---
_C9_PUSH = re.compile(r"\.push(?:_unseparated)?\(")


def _c9_query_builder(context: _Context) -> dict:
    output, code = {}, context.code
    for i in _r7b_starts(context):
        if ".push" not in code[i]:
            continue
        logic = context.logical[i][0]
        receiver = re.match(r"\s*(?P<r>[a-z_]\w*)\s*\.\s*push(?:_unseparated|_bind)?\(", logic)
        if not receiver:
            continue
        start_index, _, own = _r7b_scope(context, i)
        context.index.spend(LINE_COST_7B + (i - start_index) // 8)
        r = re.escape(receiver.group("r"))
        constructor = re.compile(r"\b" + r + r"\s*(?::\s*(?:sqlx::)?(?:QueryBuilder|Separated)\b[^=\n]*)?=\s*(?:[\w:]*QueryBuilder"
                                r"(?:::<[^>\n]*>)?::new\(|[a-z_]\w*\.separated\()|\b" + r + r"\s*:\s*(?:&\s*mut\s+)?(?:sqlx::)?"
                                r"(?:QueryBuilder|Separated)\b")
        if not any(constructor.search(context.code[k]) or constructor.search(context.logical[k][0])
                   for k in range(start_index if own else 0, i + 1)):
            continue
        for m in _C9_PUSH.finditer(logic):
            args = _arguments(logic[m.end() - 1:])
            if args and not _c2_source_constant(context, args[0]):
                output[i + 1] = True
                break
    return output


_R7B_CLASSES = {
    ("injecao", "typescript"): ((_R2_CALL, _r2_nosql), (_R92_CALL, _r92_compound),
                               (_C7_CALL["typescript"], _c7_nosql_text)),
    ("injecao", "python"): ((_R2_CALL, _r2_nosql), (re.compile(r"Popen|create_subprocess_exec"), _r9_stdin),
                           (_R92_CALL, _r92_compound), (_C7_CALL["python"], _c7_nosql_text)),
    ("injecao", "go"): ((re.compile(r"\bbson\.[MD]\b"), _r2_go_mapping), (_R9_GO_QUERY, _r9_go_request),
                       (_C7_CALL["go"], _c7_nosql_text)),
    ("injecao", "java"): ((_C7_CALL["java"], _c7_nosql_text),),
    ("injecao", "rust"): ((re.compile(r"\bQueryBuilder\b|\.separated\("), _c9_query_builder),),
    ("segredos", "typescript"): ((_R3_LOG["typescript"], _r3_log_integer),),
    ("segredos", "python"): ((_R3_LOG["python"], _r3_log_integer), (_R4_RESPONSE["python"], _r4_serialized)),
    ("segredos", "go"): ((_R3_LOG["go"], _r3_log_integer), (_R4_RESPONSE["go"], _r4_serialized)),
    ("segredos", "java"): ((_R3_LOG["java"], _r3_log_integer), (_R4_RESPONSE["java"], _r4_serialized)),
    ("segredos", "rust"): ((_R4_RESPONSE["rust"], _r4_serialized),),
    ("desserializacao", "python"): ((re.compile(r"(?i)cookie"), _r8_cookie),),
    ("desserializacao", "typescript"): ((re.compile(r"(?i)cookie"), _r8_cookie),),
    ("desserializacao", "go"): ((re.compile(r"(?i)cookie"), _r8_cookie),),
    ("desserializacao", "rust"): ((re.compile(r"(?i)cookie"), _r8_cookie),),
}
# ===================================================================================================================


# Global scan budget. The deterministic one counts work units (lines scanned per lens, lines blanked/indexed, a fixed
# cost per neutralization attempt) and is sized so ~200 files x 2000 lines complete normally; the wall-clock cap is
# a high safety net only. When either runs out, selection FAILS OPEN (all lenses selected, `Selection.esgotado`).
MAX_INDENT = 1024


def _trim(line: str) -> str:
    """Bound a line; deep indentation is capped (not the code after it) so a sink is never cut away. Lines with a
    capped indentation get no guard credit (see _without_blocks)."""
    indent = len(line) - len(line.lstrip())
    if indent > MAX_INDENT:
        line = line[:MAX_INDENT] + line[indent:]
    return line[:MAX_LINE]


WORK_BUDGET = 1_000_000
NEUTRALIZATION_COST = 20
TIME_BUDGET_SECONDS = 120.0
_LOG_LENSES = logging.getLogger(__name__)


# --- Cycle 8 (ssrf_xxe_redirect / desserializacao / segredos owner). New proofs live in this block; existing functions
# only gain one-line hooks. Every whole-file scan below is charged at len(file)//8+1 and memoized per file.

def _chain(expr: str) -> list[tuple[str, str | None]] | None:
    """`a.b(x).c::d(y)` as [(name, args text or None)], or None when the text is not a plain call/field chain."""
    text, k, output = expr.strip(), 0, []
    while True:
        m = re.compile(r"\s*(?:new\s+)?([A-Za-z_$][\w$]*)\s*").match(text, k)
        if not m:
            return None
        k = m.end()
        args = None
        if k < len(text) and text[k] == "(":
            end = k + _call_end(text[k:])
            if end > len(text) or text[end - 1] != ")":
                return None
            args, k = text[k + 1:end - 1], end
        output.append((m.group(1), args))
        rest = text[k:]
        sep = re.match(r"\s*(?:\.|::|\?\.)\s*", rest)
        if not rest.strip():
            return output
        if not sep:
            return None
        k += sep.end()


def _root(expr: str) -> str | None:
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


_READ_ENVIRONMENT = re.compile(  # an env read with no default (P13; a literal default is a literal key)
    r"(?:os\.environ\[\s*[\"'][\w.-]+[\"']\s*\]|os\.environ\.get\(\s*[\"'][\w.-]+[\"']\s*\)|os\.getenv\(\s*[\"'][\w.-]+[\"']\s*\)"
    r"|process\.env\.[A-Za-z_]\w*(?!\s*(?:\?\?|\|\|))|process\.env\[\s*[\"'][\w.-]+[\"']\s*\](?!\s*(?:\?\?|\|\|))"
    r"|System\.getenv\(\s*\"[\w.-]+\"\s*\)|(?:std::)?env::var(?:_os)?\(\s*\"[\w.-]+\"\s*\)\s*(?:\.expect\([^()]*\)|\.unwrap\(\)|\?))")
_WRAPPED_KEY = re.compile(r"(?:\s*\.\s*(?:encode|getBytes|as_bytes|into_bytes|to_vec|bytes)\(\s*[^()]*\))*\s*;?\s*$")


def _from_environment(expr: str) -> bool:
    """The whole expression is one env read without default, possibly re-encoded (`.encode()`, `Buffer.from(..)`)."""
    e = re.sub(r"^\s*(?:Buffer\.from|bytes)\(\s*(.*?)\s*(?:,\s*[\"'][\w-]+[\"']\s*)?\)\s*$", r"\1", expr.strip())
    m = _READ_ENVIRONMENT.match(e.strip())
    return bool(m) and _WRAPPED_KEY.fullmatch(e.strip()[m.end():]) is not None


def _environment_keys(context: _Context) -> list[str]:
    """P13: names bound exactly once, at module/class level (outside any function), to an env read without default;
    never rebound in any analysed file and never shadowed. Go is excluded (os.Getenv yields "" when unset)."""
    file = _file_context(context)
    key = ("p13_chaves",)
    if key not in file._searches:
        names = []
        if context.language in ("python", "typescript", "java", "rust") and file.index is not None:
            file.index.spend(len(file.code) // 8 + 1)
            for j, line in enumerate(file.code):
                m = re.match(r"^\s*(?:(?:pub(?:\([^)\n]*\))?|export|private|public|protected|static|final|const|"
                             r"readonly|let)\s+)*(?:[\w<>\[\]&']+\s+)?(?P<n>[A-Za-z_]\w*)\s*(?::\s*[^=\n]{1,60})?=\s*"
                             r"(?P<lz>Lazy::new\(\s*(?:move\s*)?\|\|\s*)?(?P<r>.+?)(?(lz)\))\s*;?\s*$", line)
                if not m or file._key("funcao", j)[0] == "funcao" or not _from_environment(m.group("r")):
                    continue
                if context.language == "java" and not re.search(r"\bfinal\b", line):
                    continue
                if context.language == "rust" and re.search(r"\bmut\b", line):
                    continue
                name = m.group("n")
                if _shadowed_until(file, name, j) or _rebound_outside(file, name):
                    continue
                names.append(re.escape(name))
        file._searches[key] = names
    return file._searches[key]


def _rebound_outside(file: _Context, name: str) -> bool:
    """Some analysed file rebinds `name` (`global`, `setattr`, `mod.NAME =`, a second binding)."""
    n = re.escape(name)
    rebinds = re.compile(r"\bglobal\s+(?:\w+\s*,\s*){0,20}" + n + r"\b|\bsetattr\s*\(|(?<![\w$])(?:\w+\.)?" + n
                        + r"\s*(?:[-+*/%&|^]|//|\*\*|<<|>>|\?\?|\|\||&&)?=(?![=>])")
    total = 0
    for c in sorted(file.index.with_word(name)):
        code = file.index.code(c)
        total += sum(1 for l in code if rebinds.search(_without_texts(l)))
    return total != 1


def _key_safe(context: _Context, expr: str, k: int, level: int = 0) -> bool:
    """D1 rule 5 / P13: the MAC key is not a literal: a parameter, an env read, a call without literal arguments, or a
    name whose every binding in the analysed files is itself such a key (two levels)."""
    e = re.sub(r"^\s*(?:new\s+SecretKeySpec|Buffer\.from|\[\]byte|bytes)\(\s*(.*?)\s*(?:,[^()]*)?\)\s*$", r"\1", expr.strip())
    e = re.sub(r"(?:\s*\.\s*(?:encode|getBytes|as_bytes|into_bytes|to_vec|bytes|as_ref|expose_secret)\(\s*[^()]*\))+\s*$",
               "", re.sub(r"^&\s*", "", e.strip()))
    if _from_environment(e) or re.fullmatch(r"(?:std::)?env::var\(\s*\"[\w.-]+\"\s*\)|os\.(?:Getenv|LookupEnv)\(\s*\"[\w.-]+\"\s*\)", e):
        return True
    if re.search(r"[\"'`]", e):
        return False
    m = re.fullmatch(r"(?:(?:self|this|[a-z_]\w*)\.)?(?P<n>[A-Za-z_]\w*)", e)
    if not m:
        return re.fullmatch(r"[A-Za-z_][\w.:]*\(\s*\)", e) is not None  # a zero-argument key getter
    name, n = m.group("n"), re.escape(m.group("n"))
    if level >= 2 or context.index is None:
        return False
    memo = vars(context.index).setdefault("_c8_chaves", {})  # per-run cache: the answer depends on (name, level)
    if (name, level) in memo:
        return memo[(name, level)]
    memo[(name, level)] = False
    binds = re.compile(r"(?<![\w$])" + n + r"\s*(?::\s*[^=;,()\n]{1,60})?\s*:?=(?![=>])\s*(?P<r>[^;\n]+)")
    for c in sorted(context.index.with_word(name)):
        code = context.index.code(c)
        context.index.spend(len(code) // 8 + 1)
        for line in code:
            if name not in line:
                continue
            for b in binds.finditer(line):
                if not _key_safe(context, b.group("r"), k, level + 1):
                    return False
    memo[(name, level)] = True
    return True


_CMP_CT = re.compile(r"(?:\bhmac\.(?:compare_digest|Equal)|(?<![\w$.])compare_digest|\bMessageDigest\.isEqual|"
                     r"(?<![\w$.])(?:crypto\.)?timingSafeEqual|\bsubtle\.ConstantTimeCompare)\(")


def _checks_mac(context: _Context, k: int) -> list[tuple[str, str]]:
    """D1a: line k aborts unless a constant-time MAC check passes. Returns (expected, given) operand pairs, or
    ("@obj", M) for a Rust MAC object verified in place. If-form: one disjunct of an exiting `if` is the negated
    compare (other disjuncts only exit more often; none assigns). Rust: `M.verify_slice(..)` / `.verify(..)` whose
    failure propagates (`?`, `.ok()?`, `.map_err(..)?`, `.expect`, `.unwrap()`)."""
    line = context.code[k]
    st = re.match(r"^\s*(?P<m>[a-z_]\w*)\s*\.\s*verify(?:_slice)?\(\s*[^;]*?\)\s*(?:\.ok\(\)\s*\?|\.map_err\([^;]*\)\s*\?|\?|"
                  r"\.expect\([^;]*\)|\.unwrap\(\))\s*;\s*$", line)
    if st and context.language == "rust":
        return [("@obj", st.group("m"))]
    condition = _condition(context, k)
    if condition is None or not _output(context, k):
        return []
    c = condition.strip()
    while c.startswith("(") and c.endswith(")") and len(_disjoint(c, context.language)) == 1 \
            and _end_grouping(c) == len(c):
        c = c[1:-1].strip()
    parts = _disjoint(c, context.language)
    if any(_ASSIGNS_IN.search(_without_texts(p)) for p in parts):
        return []
    output = []
    for p in parts:
        p = p.strip()
        rs = re.fullmatch(r"(?P<m>[a-z_]\w*)\s*\.\s*verify(?:_slice)?\([^;]*\)\s*\.is_err\(\)", p)
        if rs:
            output.append(("@obj", rs.group("m")))
            continue
        neg = re.fullmatch(r"(?:!\s*|not\s+)(?P<x>.*)", p, re.S)
        x = neg.group("x").strip() if neg else None
        if x is None:
            sub = re.fullmatch(r"(?P<x>subtle\.ConstantTimeCompare\(.*\))\s*(?:!=\s*1|==\s*0)", p, re.S)
            x = sub.group("x") if sub else None
        m = _CMP_CT.match(x) if x else None
        if not m or "ConstantTimeCompare" in m.group(0) and neg:
            continue
        end = m.end() - 1 + _call_end(x[m.end() - 1:])
        if x[end:].strip():
            continue
        args = [a.strip() for a in _arguments(x[m.end() - 1:end])]
        if len(args) == 2:
            output += [(args[0], args[1]), (args[1], args[0])]
    return output


def _binding_unique(context: _Context, name: str, start_index: int, k: int) -> tuple[int, str] | None:
    """(line, right-hand side) of the single binding of `name` in lines ini..k-1 (None when 0 or several)."""
    bindings = [j for j in range(start_index, k) if _reassigns(context.code[j], name)]
    if len(bindings) != 1:
        return None
    j = bindings[0]
    m = re.search(r"(?<![\w$.])" + re.escape(name) + r"\s*(?::\s*[^=;,()\n]{1,60})?\s*:?=(?![=>])\s*(?P<r>.+?)\s*;?\s*$",
                  _statement(context.code, j))
    return (j, m.group("r")) if m else None


def _mac_object(context: _Context, obj: str, start_index: int, k: int) -> tuple[str, list[str], int] | None:
    """A stateful MAC object `obj` bound once in the function (Java `Mac.getInstance` + `.init(K)`, Go `hmac.New(H, K)`,
    Rust `X::new_from_slice(K)`, TS `createHmac(A, K)`): (key, messages fed through `.update`/`.Write`, line)."""
    binding = _binding_unique(context, obj, start_index, k)
    if binding is None:
        return None
    j, rhs = binding
    o = re.escape(obj)
    key = None
    m = (re.fullmatch(r"(?:hmac\.New)\(\s*[\w.]+\s*,\s*(?P<k>.+)\)", rhs)
         or re.fullmatch(r"(?:<\s*)?[\w:<>]+?\s*(?:as\s+[\w:]+\s*>)?::new_from_slice\(\s*(?P<k>.+?)\s*\)\s*(?:\.ok\(\)\s*\?|\?|"
                         r"\.expect\([^()]*\)|\.unwrap\(\)|\.map_err\(.*\)\s*\?)", rhs)
         or re.fullmatch(r"(?:crypto\.)?createHmac\(\s*[^,()]+,\s*(?P<k>.+)\)", rhs))
    if m:
        key = m.group("k")
    elif re.fullmatch(r"Mac\.getInstance\(.*\)", rhs):
        inits = [re.match(r"^\s*" + o + r"\.init\(\s*(?P<k>[^;]+?)\s*\)\s*;", context.code[x]) for x in range(j + 1, k)]
        inits = [x for x in inits if x]
        key = inits[0].group("k") if len(inits) == 1 else None
    if key is None:
        return None
    msgs = [x.group("a") for x in (re.match(r"^\s*" + o + r"\s*\.\s*(?:update|Write)\(\s*(?P<a>.+?)\s*\)\s*;?\s*$",
                                            context.code[y]) for y in range(j + 1, k)) if x]
    return key, msgs, j


def _result_mac(context: _Context, expr: str, start_index: int, k: int, level: int = 0) -> tuple[str, list[str], int] | None:
    """D1 rule 2: `expr` is the direct, untruncated result of a keyed MAC (inline or through a name bound once in the
    function): (key, messages, line of the computation)."""
    e = expr.strip()
    e = re.sub(r"\.encode\(\s*(?:[\"'][\w-]+[\"'])?\s*\)$", "", e)
    if re.fullmatch(r"[A-Za-z_]\w*", e):
        binding = _binding_unique(context, e, start_index, k) if level == 0 else None
        if binding is None:
            return None
        r = _result_mac(context, binding[1], start_index, binding[0], 1)
        return (r[0], r[1], binding[0]) if r else None
    py = re.fullmatch(r"hmac\.new\((?P<a>.*)\)\s*\.\s*(?:hex)?digest\(\s*\)", e) or re.fullmatch(r"hmac\.digest\((?P<a>.*)\)", e)
    if py:
        args = [a.strip() for a in _arguments("(" + py.group("a") + ")")]
        if len(args) == 3 and _call_end("(" + py.group("a") + ")") == len(py.group("a")) + 2:
            return args[0], [re.sub(r"^msg\s*=\s*", "", args[1])], k
        return None
    call_chain = _chain(e)
    if not call_chain:
        return None
    names = [n for n, _ in call_chain]
    if names[-1] in ("doFinal", "Sum", "digest") and len(call_chain) >= 2:
        end_args = call_chain[-1][1]
        if names[-1] == "Sum" and (end_args or "").strip() not in ("nil",):
            return None
        if names[-1] == "digest" and call_chain[0][0] in ("createHmac", "crypto"):
            start = 1 if call_chain[0][0] == "crypto" else 0
            if call_chain[start][0] != "createHmac":
                return None
            a = [x.strip() for x in _arguments("(" + (call_chain[start][1] or "") + ")")]
            ups = call_chain[start + 1:-1]
            if len(a) != 2 or not ups or any(n != "update" for n, _ in ups):
                return None
            return a[1], [x for _, x in ups], k
        if len(call_chain) == 2 and call_chain[0][1] is None:  # obj.doFinal(m) / obj.Sum(nil) / obj.digest()
            obj = _mac_object(context, call_chain[0][0], start_index, k)
            if obj is None:
                return None
            msgs = obj[1] + ([end_args] if names[-1] == "doFinal" and (end_args or "").strip() else [])
            return obj[0], msgs, obj[2]
    return None


def _mac_before(context: _Context, value: str, k: int, last_assignment: int | None) -> bool:
    """D1a (with P13 keys): line k aborts unless a constant-time compare of the full keyed MAC over `value` (or over
    one of several MAC parts) with an external tag passes; the key is not a literal; `value` is not rebound between the
    MAC and the decode (`_guarded` checks the guard is after the last binding and dominates the sink)."""
    if context.index is None or context.language not in ("python", "java", "typescript", "go", "rust"):
        return False
    start_index, _, own = _scope(context, k)
    if not own:
        return False
    for expected, supplied in _checks_mac(context, k):
        if expected == "@obj":
            r = _mac_object(context, supplied, start_index, k)
        else:
            if _looks_mac(context, supplied, k) or _result_mac(context, supplied, start_index, k) is not None:
                continue  # the tag must come from outside
            r = _result_mac(context, expected, start_index, k)
        if r is None:
            continue
        key, msgs, line = r
        if (last_assignment is not None and line <= last_assignment) or not _key_safe(context, key, k):
            continue
        if any(_root(m) == value for m in msgs):
            return True
    return False



def _resource_java(context: _Context, value: str, i: int) -> bool:
    """`value` is the single resource of a Java `try (T valor = new XStream(new ByteArrayInputStream(x)))` header, or a
    top-level `T valor = new XStream(..)` declaration (its last binding before line i): it carries exactly the bytes of `x`, so it is protected when `x` is at that header."""
    if context.language != "java" or context.index is None:
        return False
    start_index, _, own = _scope(context, i)
    k = _last_assignment(context, value, start_index, i) if own else None
    m = re.match(r"^\s*(?P<t>try\s*\(\s*)?(?:final\s+)?[\w.<>]+\s+" + re.escape(value) + r"\s*=\s*(?P<r>.+?)"
                 r"(?(t)\)\s*\{?|;)\s*$", context.code[k]) if k is not None else None
    if not m or (not m.group("t") and not _at_top(context, k, i)):
        return False
    e = m.group("r").strip()
    for _ in range(6):
        d = re.fullmatch(r"new\s+(?:ObjectInputStream|ByteArrayInputStream|BufferedInputStream|GZIPInputStream|"
                         r"InflaterInputStream)\(\s*(?P<x>.+)\s*\)", e)
        if not d:
            break
        e = d.group("x").strip()
    return e != m.group("r").strip() and re.fullmatch(r"[A-Za-z_]\w*", e) is not None and _protected(context, e, k)


# P9: redirect validators. `_redirect_validated(contexto, alvo, i)` is the public proof any redirect sink can call.

_BS = r"(?:\"\\\\\"|'\\\\')"  # a one-backslash literal: "\\" or '\\'
_P9_CHECKS = {  # positive predicates (after `!=`/`!==` -> `==` and a leading `!`/`not` are peeled into a flag)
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
_P9_PRINTABLE = r"@v@\.isprintable\(\)"  # positive = no control character (acceptance polarity of CC)
_P9_SIZE = r"(?:@v@\.length\(\)|@v@\.length|len\(\s*@v@\s*\)|@v@\.len\(\))\s*(?:>\s*1|>=\s*2)"


def _without_parentheses_external(c: str) -> str:
    c = c.strip()
    while c.startswith("(") and c.endswith(")") and _end_grouping(c) == len(c):
        c = c[1:-1].strip()
    return c


def _datasets(c: str, lang: str) -> list[str]:
    """Top-level `&&` / `and` operands (string literals and parentheses respected)."""
    stripped, parts, level, start, k = _without_texts(c), [], 0, 0, 0
    while k < len(stripped):
        ch = stripped[k]
        level += ch in "([{"
        level -= ch in ")]}"
        if level == 0 and stripped.startswith("&&", k):
            parts.append(c[start:k])
            start = k = k + 2
            continue
        if level == 0 and lang == "python" and re.match(r"\sand\s", stripped[k:k + 5]):
            parts.append(c[start:k])
            start = k = k + 5
            continue
        k += 1
    return [x.strip() for x in parts + [c[start:]] if x.strip()]


def _check_p9(clause: str, value: str) -> tuple[str, bool] | None:
    """(check, negated) of one clause about `value`, or None."""
    c, neg = _without_parentheses_external(clause), False
    while True:
        m = re.fullmatch(r"(?:!\s*|not\s+)(?P<x>.+)", c, re.S)
        if not m:
            break
        c, neg = _without_parentheses_external(m.group("x")), not neg
    v = re.escape(value)
    if re.fullmatch(_P9_PRINTABLE.replace("@v@", v), c):
        return "CC", not neg
    cmp = re.fullmatch(r"(?P<a>.+?)\s*(?P<o>!==?|===?)\s*(?P<b>.+)", c, re.S)
    if cmp and not cmp.group("a").rstrip().endswith(("!", "=", "<", ">")):
        c, neg = cmp.group("a") + " == " + cmp.group("b"), neg != cmp.group("o").startswith("!")
    for name, patterns in _P9_CHECKS.items():
        if any(re.fullmatch(p.replace("@v@", v), c, re.S) for p in patterns):
            return name, neg
    return None


def _coverage(condition: str, value: str, lang: str, rejection: bool) -> set[str]:
    """Checks that a condition establishes for `value`: an exiting condition (rejeicao) through its disjuncts, an
    accepting one through its conjuncts. A `len > 1 &&` guard only qualifies second-character checks."""
    covers, c = set(), _without_parentheses_external(condition)
    if _ASSIGNS_IN.search(_without_texts(c).replace("==", "  ").replace("!=", "  ").replace("<=", "  ").replace(">=", "  ")):
        return covers
    for part in (_disjoint(c, lang) if rejection else _datasets(c, lang)):
        x = _check_p9(part, value)
        if x and x[1] == (x[0] == "S") if rejection else x and x[1] != (x[0] == "S"):
            covers.add(x[0])
            continue
        if not rejection:
            continue
        parts = _datasets(_without_parentheses_external(part), lang)
        if len(parts) == 2 and re.fullmatch(_P9_SIZE.replace("@v@", re.escape(value)), parts[0]):
            for d in _disjoint(_without_parentheses_external(parts[1]), lang):
                y = _check_p9(d, value)
                if y and y[0] in ("DS", "BS") and not y[1]:
                    covers.add(y[0])
    return covers


_P9_ALL = frozenset(("S", "DS", "BS", "CC"))


def _constant_redirect(context: _Context, expr: str, bases: frozenset = frozenset()) -> bool:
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
        return all(_constant_literal(context, n) and not _shadowed_until(context, n, 0)
                   for n in re.findall(r"\$\{\s*([A-Za-z_$][\w$]*)\s*\}", t.group("c"))) and \
            not re.search(r"\$\{(?!\s*[A-Za-z_$][\w$]*\s*\})", t.group("c"))
    return bool(re.fullmatch(r"[A-Za-z_]\w*", e)) and _constant_literal(context, e) and not _shadowed_until(context, e, 0)


def _parse_constant(context: _Context, rhs: str) -> bool:
    """`Url::parse(C)..`, `new URL(C)`, `urlparse(C)`, `URI.create(C)` of a literal or a literal constant."""
    m = re.fullmatch(r"(?:Url::parse|new\s+URL|(?:urllib\.parse\.)?urlparse|URI\.create|new\s+URI)\(\s*(?P<c>[^(),]+?)\s*\)"
                     r"\s*(?:\.expect\([^()]*\)|\.unwrap\(\)|\?)?\s*;?", rhs.strip())
    return bool(m) and _constant_redirect(context, m.group("c"))


def _bases_constants(context: _Context, start_index: int, end: int) -> frozenset:
    """Names bound exactly once in lines ini..fim to a parse of a constant origin."""
    names = set()
    for j in range(start_index, end + 1):
        m = re.match(r"^\s*(?:(?:let|const|var|final|val)\s+)?(?:[\w.<>]+\s+)?(?P<n>[a-z_]\w*)\s*(?::\s*[^=\n]{1,40})?\s*:?="
                     r"(?![=>])\s*(?P<r>.+?)\s*;?\s*$", context.code[j])
        if m and _parse_constant(context, m.group("r")) and \
                sum(1 for x in range(start_index, end + 1) if _reassigns(context.code[x], m.group("n"))) == 1:
            names.add(m.group("n"))
    return frozenset(names)


def _origins_constants(context: _Context, name: str) -> bool:
    """`name` is a top-level constant collection (`new Set([..])`, `[..]`, `frozenset({..})`, `Set.of(..)`) of exact
    origins (`scheme://host[:port]`, literals or literal constants), bound once and never mutated in the file."""
    file = _file_context(context)
    key = ("p9_origens", name)
    if key not in file._searches:
        ok, n = False, re.escape(name)
        bindings = [j for j, l in enumerate(file.code) if _reassigns(l, name)]
        if len(bindings) == 1 and file._key("funcao", bindings[0])[0] != "funcao":
            m = re.search(n + r"\s*(?::[^=\n]{1,40})?=\s*(?:Object\.freeze\()?(?:new\s+Set\(\s*\[|\[|frozenset\(\s*[\[{(]|Set\.of\(|\{)"
                          r"(?P<e>[^\[\](){}\n]*)", file.code[bindings[0]])
            items = [x.strip() for x in m.group("e").split(",") if x.strip()] if m else []
            values = [x[1:-1] if re.fullmatch(r"\"[^\"\n]*\"|'[^'\n]*'", x) else _value_literal(context, x)
                       if re.fullmatch(r"[A-Za-z_]\w*", x) else None for x in items]
            ok = bool(values) and all(v is not None and re.fullmatch(r"https?://[A-Za-z0-9.-]{1,253}(?::\d{1,5})?", v)
                                       for v in values) \
                and not any(re.search(r"(?<![\w$.])" + n + r"\s*\.\s*(?:add|push|unshift|splice|update|delete|clear)\(", l)
                            for l in file.code)
        file._searches[key] = ok
    return file._searches[key]


def _origin_equal(context: _Context, clause: str, t: str, bases: frozenset, lang: str) -> bool | None:
    """P9a: the clause compares t's origin with a constant origin exactly (True: equal-when-true; False: the clause
    is the negation, i.e. true when different); None when it is not such a comparison."""
    c, neg = _without_parentheses_external(clause), False
    m = re.fullmatch(r"(?:!\s*|not\s+)(?P<x>.+)", c, re.S)
    if m:
        c, neg = _without_parentheses_external(m.group("x")), True
    tt = re.escape(t)
    side = r"(?:" + tt + r"\.origin(?:\(\))?)"
    other = r"(?:" + "|".join([re.escape(b) + r"\.origin(?:\(\))?" for b in sorted(bases)] + [r"new\s+URL\(\s*[^()]+\)\.origin",
                                                                                              r"[A-Za-z_]\w*"]) + r")"
    cmp = re.fullmatch(r"(?P<a>" + side + r"|" + other + r")\s*(?P<o>!==?|===?)\s*(?P<b>" + side + r"|" + other + r")", c)
    if cmp:
        a, b = cmp.group("a"), cmp.group("b")
        o = b if re.fullmatch(side, a) else a if re.fullmatch(side, b) else None
        if o is None:
            return None
        if re.fullmatch(r"[A-Za-z_]\w*", o):
            v = _value_literal(context, o)
            if not (v and re.fullmatch(r"https?://[A-Za-z0-9.-]{1,253}(?::\d{1,5})?", v)):
                return None
        elif o.startswith("new"):
            if not _parse_constant(context, o.replace(".origin", "")):
                return None
        return neg == cmp.group("o").startswith("!")
    has = re.fullmatch(r"(?P<s>[A-Za-z_]\w*)\.(?:has|includes)\(\s*" + side + r"\s*\)", c)
    if has and _origins_constants(context, has.group("s")):
        return not neg
    return None


def _validator_redirect(context: _Context, name: str) -> tuple[int, int | None] | None:
    """P9: the same-file helper `name` (one definition, never rebound) returns only constants or a validated value of
    one parameter: (validated parameter position, base parameter position for P9a or None). Memoized per file."""
    file = _file_context(context)
    key = ("p9_validador", name)
    if key in file._searches:
        return file._searches[key]
    file._searches[key] = None
    defs = [(a, b) for n, a, b in context.index.functions(context.path) if n == name]
    if len(defs) != 1 or any(_reassigns(l, name) for l in file.code):
        return None
    start_index, end = defs[0]
    params = _parameters(context.language, file.code, start_index, name)
    context.index.spend((end - start_index) // 8 + 1)
    for p, position in [(p, n) for n, p in enumerate(params)]:
        if any(_reassigns(file.code[j], p) for j in range(start_index + 1, end + 1)):
            continue
        r = _valid_body(file, params, position, start_index, end)
        if r is not None:
            file._searches[key] = r
            return r
    return None


def _valid_body(file: _Context, params: list[str], position: int, start_index: int, end: int) -> tuple[int, int | None] | None:
    lang, code, p = file.language, file.code, params[position]
    bases_locals = _bases_constants(file, start_index + 1, end)
    if lang == "rust":
        return _valid_rust(file, params, position, start_index, end, bases_locals)
    returns = _returns(lang, code[start_index:end + 1])
    if not returns:
        return None
    base = next((_indent(l) for l in code[start_index + 1:end + 1] if l.strip() and l.strip() not in ("{", "}")), None)
    joined = {}  # P9a (TS): names bound only to `new URL(p, CONST)` in the helper
    for t in set(re.findall(r"(?<![\w$.])([a-z_]\w*)\s*=\s*new\s+URL\(\s*" + re.escape(p) + r"\s*,", "\n".join(code[start_index:end + 1]))):
        bindings = [j for j in range(start_index + 1, end + 1) if _reassigns(code[j], t)]
        ok = all(re.search(re.escape(t) + r"\s*=\s*new\s+URL\(\s*" + re.escape(p) + r"\s*,\s*(?P<b>[^()]+?)\s*\)\s*;?\s*$", code[j])
                 and _constant_redirect(file, re.search(r"new\s+URL\(\s*[^,]+,\s*(?P<b>[^()]+?)\s*\)", code[j]).group("b"))
                 for j in bindings) and not any(re.search(r"(?<![\w$.])" + re.escape(t) + r"\.\w+\s*=(?!=)", code[j])
                                            for j in range(start_index + 1, end + 1))
        if ok and bindings:
            joined[t] = True
    for j, expr, _ in returns:
        j += start_index
        e = _top(expr.strip().rstrip(";").replace(",", ";"))[0].strip() if lang == "go" else expr.strip().rstrip(";").strip()
        if _constant_redirect(file, e, bases_locals):
            continue
        covers, target = set(), e
        ternary = (re.fullmatch(r"(?P<c>[^?\n]+?)\s*\?\s*(?P<a>[^:?\n]+?)\s*:\s*(?P<b>.+)", e) if lang in ("typescript", "java")
                    else re.fullmatch(r"(?P<a>\S+)\s+if\s+(?P<c>.+?)\s+else\s+(?P<b>.+)", e) if lang == "python" else None)
        if ternary:
            if not _constant_redirect(file, ternary.group("b"), bases_locals):
                return None
            target = ternary.group("a").strip()
        root = re.sub(r"\.(?:href|toString\(\))$", "", target)
        rebuilt = _go_rebuilt(file, target, p, start_index, j) if lang == "go" else None
        if rebuilt is not None:  # Go: `url.URL{Path: u.Path, RawQuery: u.RawQuery}.String()` with u = url.Parse(p)
            covers = {"CC", "BS"} if _url_parse_output(file, p, start_index, j, base) else set()
            for h in _outputs_top(file, start_index, j, base):
                covers |= _coverage(_condition(file, h), rebuilt, lang, True)
            if not _P9_ALL <= covers:
                return None
            continue
        if root in joined:
            if not (ternary and _origin_equal(file, ternary.group("c"), root, bases_locals, lang)) and not any(
                    _origin_equal(file, d, root, bases_locals, lang) is False
                    for h in _outputs_top(file, start_index, j, base) for d in _disjoint(_condition(file, h), lang)):
                return None
            continue
        if target != p:
            return None
        if ternary:
            covers |= _coverage(ternary.group("c"), p, lang, False)
        for h in _outputs_top(file, start_index, j, base):
            covers |= _coverage(_condition(file, h), p, lang, True)
        accepts = _if_accepting(file, start_index, j, base)
        if accepts is not None:
            covers |= _coverage(accepts, p, lang, False)
        if lang == "go" and _url_parse_output(file, p, start_index, j, base):
            covers.add("CC")
        if not _P9_ALL <= covers:
            return None
    return position, None


def _go_rebuilt(file: _Context, target: str, p: str, start_index: int, j: int) -> str | None:
    """Go: `target` is `X.String()` where X is bound once to `url.URL{Path: u.Path[, RawQuery: u.RawQuery][, Fragment:
    u.Fragment]}` and u once to `url.Parse(p)`: returns "u.Path" (re-serialization escapes backslashes)."""
    m = re.fullmatch(r"(?P<x>[a-z_]\w*)\.String\(\)", target)
    lx = _binding_unique(file, m.group("x"), start_index, j) if m else None
    c = re.fullmatch(r"&?url\.URL\{\s*(?P<c>[^{}]*)\}", lx[1].strip()) if lx else None
    if not c:
        return None
    fields = [x.strip() for x in c.group("c").split(",") if x.strip()]
    us = {re.fullmatch(r"(?:Path|RawQuery|Fragment)\s*:\s*(?P<u>[a-z_]\w*)\.(?:Path|RawQuery|Fragment)", x) for x in fields}
    if None in us or not any(x.startswith("Path") for x in fields) or len({x.group("u") for x in us}) != 1:
        return None
    u = next(iter(us)).group("u")
    lu = [h for h in range(start_index + 1, j) if re.match(r"^\s*" + re.escape(u) + r"\s*,\s*\w+\s*:?=\s*url\.(?:Parse|ParseRequestURI)\(\s*"
                                                 + re.escape(p) + r"\s*\)\s*$", file.code[h])]
    if len(lu) != 1 or sum(1 for h in range(start_index + 1, j) if _reassigns(file.code[h], u)) != 1 \
            or any(re.search(r"(?<![\w$.])" + re.escape(u) + r"\.\w+\s*=(?!=)", file.code[h]) for h in range(start_index + 1, j)):
        return None
    return u + ".Path"


def _outputs_top(file: _Context, start_index: int, j: int, base: int | None) -> list[int]:
    """Top-level `if` lines of the helper before line j whose block always exits."""
    return [h for h in range(start_index + 1, j) if base is not None and _indent(file.code[h]) == base
            and _condition(file, h) is not None and _output(file, h)]


def _if_accepting(file: _Context, start_index: int, j: int, base: int | None) -> str | None:
    """Condition of the top-level `if` whose only statement is the return at line j (same line or a one-line block)."""
    code = file.code
    if base is not None and _indent(code[j]) == base and _condition(file, j) is not None:
        return _condition(file, j)
    h = j - 1
    if h > start_index and base is not None and _indent(code[h]) == base and _condition(file, h) is not None \
            and _indent(code[j]) > base and (j + 1 >= len(code) or _indent(code[j + 1]) <= base):
        if file.language == "python" or (code[h].rstrip().endswith("{") and code[j + 1].strip().startswith("}")):
            return _condition(file, h)
    return None


def _url_parse_output(file: _Context, p: str, start_index: int, j: int, base: int | None) -> bool:
    """Go: `u, err := url.Parse(p)` at top level, then an exiting `if` with an `err != nil` disjunct (url.Parse
    rejects ASCII control characters)."""
    for h in range(start_index + 1, j):
        m = re.match(r"^\s*\w+\s*,\s*(?P<e>\w+)\s*:?=\s*url\.(?:Parse|ParseRequestURI)\(\s*" + re.escape(p) + r"\s*\)\s*$",
                     file.code[h])
        if m and _indent(file.code[h]) == base:
            return any(re.fullmatch(re.escape(m.group("e")) + r"\s*!=\s*nil", d)
                       for k in _outputs_top(file, h, j, base) for d in _disjoint(_condition(file, k), "go"))
    return False


def _body_rust(text: str) -> str | None:
    """Tail expression of a Rust function body text (from its first `{`)."""
    a = text.find("{")
    if a < 0:
        return None
    end = a + _end_grouping(text[a:])
    body = text[a + 1:end - 1]
    stripped, level, last_index = _without_texts(body), 0, -1
    for k, ch in enumerate(stripped):
        level += ch in "([{"
        level -= ch in ")]}"
        if ch == ";" and level == 0:
            last_index = k
    return body[last_index + 1:].strip() or None


def _arms_rust(expr: str) -> list[tuple[str, str | None, str]] | None:
    """Arms of a Rust `match X { .. }` [(pattern, guard, value)] or of `if C { A } else { B }` [("if", C, A),
    ("else", None, B)]; None when the expression is neither."""
    e = expr.strip()
    m = re.match(r"match\s+(?P<s>[^{]+?)\s*\{", e)
    if m:
        a = m.end() - 1
        if a + _end_grouping(e[a:]) != len(e):
            return None
        body, arms = e[a + 1:-1], []
        stripped, level, start = _without_texts(body), 0, 0
        chunks = []
        for k, ch in enumerate(stripped):
            level += ch in "([{"
            level -= ch in ")]}"
            if ch == "," and level == 0:
                chunks.append(body[start:k])
                start = k + 1
        chunks.append(body[start:])
        for b in (x.strip() for x in chunks if x.strip()):
            q = re.fullmatch(r"(?P<p>[^=]+?)(?:\s+if\s+(?P<g>.+?))?\s*=>\s*(?P<v>.+)", b, re.S)
            if not q:
                return None
            v = q.group("v").strip()
            if v.startswith("{") and v.endswith("}"):
                v = v[1:-1].strip()
            arms.append((q.group("p").strip(), q.group("g"), v))
        return arms
    m = re.match(r"if\s+(?P<c>[^{]+?)\s*\{", e)
    if m:
        a = m.end() - 1
        f1 = a + _end_grouping(e[a:])
        rest = re.match(r"\s*else\s*\{", e[f1:])
        if not rest:
            return None
        b = f1 + rest.end() - 1
        if b + _end_grouping(e[b:]) != len(e):
            return None
        return [("if", m.group("c"), e[a + 1:f1 - 1].strip()), ("else", None, e[b + 1:-1].strip())]
    return None


def _valid_rust(file: _Context, params: list[str], position: int, start_index: int, end: int, bases: frozenset):
    """Rust helper whose tail is `match B.join(p) { Ok(t) if t.origin() == B.origin() => t.., _ => CONST }` (P9a; B a
    local constant parse or a parameter checked at the call site) or `if <P9b checks of p> { p.. } else { CONST }`."""
    p, text = params[position], "\n".join(file.code[start_index:end + 1])
    if re.search(r"(?<![\w$])return\b", _without_texts(text)):
        return None
    tail_expression = _body_rust(text)
    arms = _arms_rust(tail_expression) if tail_expression else None
    if not arms:
        return None
    j = re.match(r"match\s+&?(?P<b>[a-z_]\w*)\.join\(\s*&?" + re.escape(p) + r"\s*\)", tail_expression)
    if j:
        b = j.group("b")
        base_param = params.index(b) if b in params else None
        if base_param is None and b not in bases:
            return None
        all_items = bases | {b}
        for pattern, guard, value in arms:
            if _constant_redirect(file, value, all_items) or re.fullmatch(re.escape(b) + r"\.join\(\s*\"[^\"\n]*\"\s*\)\s*"
                                                                          r"(?:\.unwrap\(\)|\.expect\([^()]*\))\s*\.to_string\(\)", value):
                continue
            t = re.fullmatch(r"Ok\(\s*(?P<t>[a-z_]\w*)\s*\)", pattern)
            if not (t and guard and re.fullmatch(re.escape(t.group("t")) + r"(?:\.to_string\(\)|\.into\(\)|\.as_str\(\)\.to_owned\(\))?",
                                                  value)):
                return None
            if not any(_origin_equal(file, g, t.group("t"), frozenset({b}), "rust") for g in _datasets(guard, "rust")):
                return None
        return position, base_param
    if arms[0][0] == "if":
        _, cond, a = arms[0]
        if not re.fullmatch(re.escape(p) + r"(?:\.to_string\(\)|\.into\(\)|\.to_owned\(\))?", a) or \
                not _constant_redirect(file, arms[1][2], bases):
            return None
        return (position, None) if _P9_ALL <= _coverage(cond, p, "rust", False) else None
    return None


def _call_redirect_ok(context: _Context, expr: str, i: int) -> bool:
    """`expr` calls a P9 validator helper; a P9a base parameter must receive a constant-origin parse."""
    e = re.sub(r"^\s*&\s*|\s*(?:\.as_str\(\)|\.to_string\(\)|\?)\s*$", "", expr.strip())
    m = re.fullmatch(r"(?:(?:this|self|Self)\s*(?:\.|::)\s*)?(?P<f>[A-Za-z_]\w*)\s*(?P<a>\(.*\))", e, re.S)
    if not m or _call_end(m.group("a")) != len(m.group("a")):
        return False
    r = _validator_redirect(context, m.group("f"))
    if r is None:
        return False
    args = [re.sub(r"^&\s*", "", a.strip()) for a in _arguments(m.group("a"))]
    if r[1] is None:
        return True
    start_index, end, own = _scope(context, i)
    return own and len(args) > r[1] and args[r[1]] in _bases_constants(context, start_index, end)


def _redirect_validated(context: _Context, target: str, i: int) -> bool:
    """P9 (public): the redirect target expression `target` at line i is proven safe: a constant, a call to a same-file
    validator helper (every return a constant or the parameter after a same-origin check against a constant base
    (P9a) or the local-path checks: starts with "/", not "//", no backslash, control characters rejected (P9b)), or a
    name whose every binding in its function is one of these (Rust `match`/`if` arms included). Callable by any
    redirect sink (framework redirect APIs, raw `Location` headers)."""
    if context.index is None or context.path not in context.index.files:
        return False
    e = re.sub(r"^\s*&\s*|\s*(?:\.as_str\(\)|\.to_string\(\)|\.as_ref\(\))\s*$", "", target.strip())
    if _constant_redirect(context, e) or _call_redirect_ok(context, e, i):
        return True
    if not re.fullmatch(r"[a-z_]\w*", e):
        return False
    start_index, end, own = _scope(context, i)
    if not own or e in _parameters(context.language, context.code, start_index, "") or \
            e in _parameter_identifiers(_file_context(context)):
        return False
    bindings = [j for j in range(start_index, end + 1) if _reassigns(context.code[j], e)]
    if not bindings:
        return False
    bases = _bases_constants(context, start_index, end)
    guard = _guard_redirect(context, e, i, start_index, bases)
    if guard is not None:  # a dominating check whose failure exits or resets e to a constant: later bindings only
        bindings = [j for j in bindings if j > guard[1]]
        if not bindings:
            return True
    for j in bindings:
        text = _statement(context.code, j) if context.language != "rust" else "\n".join(context.code[j:end + 1])
        m = re.match(r"^\s*(?:(?:let|const|var|final|val)\s+)?(?:[\w.<>]+\s+)?" + re.escape(e) + r"\s*(?P<t>,\s*\w+\s*)?"
                     r"(?::\s*[^=\n]{1,40})?\s*:?=(?![=>])\s*", text)
        if not m:
            return False
        rhs = text[m.end():]
        if context.language == "rust":
            a = rhs.find("match") if rhs.startswith("match") else -1
            if a == 0:
                opens = rhs.find("{")
                rhs = rhs[:opens + _end_grouping(rhs[opens:])]
            else:
                rhs = rhs.split(";")[0]
        rhs = rhs.strip().rstrip(";").strip()
        if _constant_redirect(context, rhs, bases) or _call_redirect_ok(context, rhs, j):
            continue
        arms = _arms_rust(rhs) if context.language == "rust" else None
        if not arms or not all(_constant_redirect(context, v, bases) or _call_redirect_ok(context, v, j)
                                 for _, _, v in arms):
            return False
    return True


_P9_PREDICATES = re.compile(r"(?:url_has_allowed_host_and_scheme|is_safe_url)\(\s*(?:url\s*=\s*)?(?P<v>[a-z_]\w*)\b")


def _guard_redirect(context: _Context, e: str, i: int, start_index: int, bases: frozenset) -> tuple[int, int] | None:
    """(header, last line) of a top-level `if` dominating line i that rejects `e` unless it is safe (a negated
    Django `url_has_allowed_host_and_scheme`/`is_safe_url` of e, or the four P9b checks as disjuncts) and whose
    block exits or only rebinds e to a constant (or a Python `settings.UPPER` value); None otherwise."""
    python = context.language == "python"
    for h in range(i - 1, start_index, -1):
        if not _IF_SIMPLE.match(context.code[h]) or not _at_top(context, h, i):
            continue
        text = _statement(context.code, h)
        m = re.match(r"\s*if\s*(?P<c>.*?)\s*(?::|\{)?\s*$", text, re.S) if python else \
            re.match(r"\s*if\s*(?P<c>\(.*\))\s*\{?\s*$", text, re.S) or re.match(r"\s*if\s+(?P<c>[^{]*?)\s*\{\s*$", text, re.S)
        if not m:
            continue
        c = _without_parentheses_external(m.group("c"))
        neg = re.fullmatch(r"(?:not\s+|!\s*)(?P<x>.+)", c, re.S)
        x = _P9_PREDICATES.match(neg.group("x").strip()) if neg and python else None
        if not ((x and x.group("v") == e and _call_end(neg.group("x").strip()) == len(neg.group("x").strip()))
                or _P9_ALL <= _coverage(c, e, context.language, True)):
            continue
        end_h = _end_of_statement(context.code, h)
        if end_h == h:
            end = _if_end(context, h)
        elif python:
            end = end_h
            for j in range(end_h + 1, len(context.code)):
                if context.code[j].strip() and _indent(context.code[j]) <= _indent(context.code[h]):
                    break
                end = j
        else:
            end = _end_keys(context.code, h)
        body = [l.strip() for l in context.code[end_h + 1:end + 1] if l.strip() and l.strip() not in ("{", "}")]
        if _output(context, h) and end_h == h:
            return h, end
        r = re.fullmatch(re.escape(e) + r"\s*=\s*(?P<r>.+?)\s*;?", body[0]) if len(body) == 1 else None
        if r and (_constant_redirect(context, r.group("r"), bases)
                  or (python and re.fullmatch(r"(?:settings|config|conf)\.[A-Z][A-Z0-9_]*", r.group("r")))):
            return h, end
        if body and _output_type(body[-1]) and len(body) <= 2 and end_h != h:
            return h, end
        return None
    return None


_P9_SINKS = {  # S0 redirect sinks whose target argument position is known: (call regex, argument selector)
    "python": ((re.compile(r"(?<![\w.])(?:redirect|HttpResponseRedirect|HttpResponsePermanentRedirect|RedirectResponse)\("), 0),),
    "java": ((re.compile(r"\.sendRedirect\("), 0), (re.compile(r"\"redirect:\"\s*\+\s*"), "resto")),
    "typescript": ((re.compile(r"\b(?:res|ctx|reply|response)\.redirect\("), "url"),),
    "rust": ((re.compile(r"\bRedirect::(?:to|temporary|permanent|see_other)\("), 0),),
    "go": ((re.compile(r"\bhttp\.Redirect\("), 2),),
}


def _redirects_validated(sinks, context: _Context, i: int) -> bool:
    """P9 hook: every sink match on line i is a known redirect call whose target passes `_redirect_validated`."""
    shapes = _P9_SINKS.get(context.language)
    logic = context.logical[i][0]
    findings = [m for p in sinks for m in p.finditer(logic)]
    if not shapes or not findings:
        return False
    for m in findings:
        shape = next(((rx, sel) for rx, sel in shapes if rx.match(logic, m.start())), None)
        if shape is None:
            return False
        rx, sel = shape
        r = rx.match(logic, m.start())
        if sel == "resto":
            target = logic[r.end():].strip().rstrip(";").strip()
            if len(_top(target.replace("+", ";"))) != 1 or target.endswith(")") and _call_end(target) != len(target):
                return False
        else:
            args = [a.strip() for a in _arguments(logic[r.end() - 1:])]
            if sel == "url":
                args = [a for a in args if not re.fullmatch(r"\d+|(?:HttpStatus|StatusCodes|http\.Status)\.\w+", a)]
                if len(args) != 1:
                    return False
                target = args[0]
            else:
                if len(args) <= sel:
                    return False
                target = re.sub(r"^url\s*=\s*", "", args[sel])
        if not _redirect_validated(context, target, i):
            return False
    return True


def _pattern_ois(context: _Context, expr: str) -> list[str] | None:
    """D4: the `;`-split rules of `ObjectInputFilter.Config.createFilter(P)` (inline, or a static final field) with P
    built only from string literals and `+`; None when not provable."""
    e = expr.strip()
    m = re.fullmatch(r"ObjectInputFilter\.Config\.createFilter\(\s*(?P<l>\"[^\"\n]{0,400}\"(?:\s*\+\s*\"[^\"\n]{0,400}\"){0,20})\s*\)", e)
    if m:
        pattern = "".join(re.findall(r"\"([^\"\n]*)\"", m.group("l")))
    elif re.fullmatch(r"[A-Z_][A-Z0-9_]*", e) and not _shadowed_until(context, e, 0):
        pattern = _constant_filter(context.code, e)
    else:
        pattern = None
    return [r.strip() for r in pattern.split(";")] if pattern else None


def _filter_ois_ok(rules: list[str] | None) -> bool:
    return bool(rules) and rules[-1] == "!*" and "*" not in rules and "**" not in rules \
        and all(map(_narrow_rule, rules[:-1])) \
        and not any(r.startswith(_D4_VENDORS) for r in rules[:-1] if not r.startswith("!"))


def _ois_filtered(context: _Context, i: int) -> bool:
    """D4: every ObjectInputStream construction/read on line i is on a stream `v` whose deny-by-default literal filter
    (`v.setObjectInputFilter(F)`, F ending `!*`, narrow allow rules) is set in the same function before every read of
    `v` and dominates it; or a JVM-wide `ObjectInputFilter.Config.setSerialFilter(F)` with such F is in the files."""
    if context.language != "java" or context.index is None:
        return False
    file = _file_context(context)
    if ("d4_global",) not in file._searches:
        ok = False
        for c in sorted(context.index.with_word("setSerialFilter")):
            if context.index.files[c][0] != "java":
                continue
            for l in context.index.code(c):
                g = re.search(r"ObjectInputFilter\.Config\.setSerialFilter\(\s*(?P<f>.+?)\s*\)\s*;", l)
                if g and _filter_ois_ok(_pattern_ois(file if c == context.path else file, g.group("f"))):
                    ok = True
        file._searches[("d4_global",)] = ok
    if file._searches[("d4_global",)]:
        return True
    logic, code = context.logical[i][0], context.code
    uses = [("decl", m.group("v")) for m in re.finditer(r"\b(?P<v>[a-z_]\w*)\s*=\s*new\s+ObjectInputStream\(", logic)]
    uses += [("le", m.group("v")) for m in re.finditer(r"\b(?P<v>[a-z_]\w*)\s*\.\s*read(?:Object|Unshared)\(", logic)]
    total = len(re.findall(r"\bnew\s+ObjectInputStream\(|\.read(?:Object|Unshared)\(", logic))
    if not uses or len(uses) != total:
        return False
    start_index, end, own = _scope(context, i)
    if not own:
        return False
    for kind, v in uses:
        vv = re.escape(v)
        sets = [h for h in range(start_index, end + 1)
                if (s := re.match(r"^\s*" + vv + r"\.setObjectInputFilter\(\s*(?P<f>.+?)\s*\)\s*;\s*$", code[h]))
                and _filter_ois_ok(_pattern_ois(context, s.group("f")))]
        bindings = [j for j in range(start_index, end + 1) if _reassigns(code[j], v)]
        if len(bindings) != 1 or not sets:
            return False
        h = sets[0]
        first = next((j for j in range(bindings[0] + 1, end + 1) if code[j].strip()
                         and not code[j].strip().startswith(("//", "*", "/*"))), None)
        if h != first:  # the filter must be the first statement after the stream is bound (fail closed, as in S0)
            return False
        reads = [j for j in range(start_index, end + 1) if re.search(r"\b" + vv + r"\s*\.\s*read(?:Object|Unshared|Fields)?\(", code[j])]
        if h < bindings[0] or any(j <= h or not _dominates(context, h, j) for j in reads):
            return False
        if kind == "le" and not (h < i and _dominates(context, h, i)):
            return False
    return True


_D4_VENDORS = ("org.apache.", "org.springframework.", "com.sun.", "sun.", "javax.management", "java.rmi", "org.codehaus.groovy",
               "bsh.", "com.mchange", "org.hibernate", "com.alibaba", "org.jboss", "clojure.", "org.mozilla", "com.fasterxml")
_D5_JDK = frozenset("ArrayList LinkedList HashMap LinkedHashMap TreeMap HashSet LinkedHashSet String Integer Long Short Byte "
                    "Double Float Boolean Character BigDecimal BigInteger LocalDate LocalDateTime LocalTime Instant "
                    "OffsetDateTime ZonedDateTime Duration Period".split())


def _class_declared(context: _Context, name: str) -> bool:
    """A class/record/interface/enum `name` is declared in some analysed Java file."""
    return any(context.index.files[c][0] == "java" and any(
        re.search(r"\b(?:class|record|interface|enum)\s+" + re.escape(name) + r"\b", l) for l in context.index.code(c))
        for c in sorted(context.index.with_word(name)))


def _ptv_narrow(context: _Context, i: int) -> bool:
    """D5: `activateDefaultTyping(ptv, ..)` / `enableDefaultTyping(ptv, ..)` whose validator is an inline
    `BasicPolymorphicTypeValidator.builder()...build()` (or a local bound once to one) where every allowIf* argument is
    narrow: a >=2-segment package prefix ending in "." (not java./javax./gadget vendors), a class declared in the
    analysed files or a concrete JDK value/collection class, or allowIfSubTypeIsArray()."""
    if context.language != "java" or context.index is None:
        return False
    logic = context.logical[i][0]
    calls = list(re.finditer(r"\b(?:enable|activate)DefaultTyping\(", logic))
    if not calls or len(calls) != len(re.findall(r"DefaultTyping\(|LaissezFaire", logic)):
        return False
    start_index, _, own = _scope(context, i)
    for c in calls:
        args = [a.strip() for a in _arguments(logic[c.end() - 1:])]
        if not args or not args[0]:
            return False
        ptv = args[0]
        if re.fullmatch(r"[a-z_]\w*", ptv):
            binding = _binding_unique(context, ptv, start_index, i) if own else None
            if binding is None:
                return False
            ptv = _statement(context.code, binding[0])
            ptv = ptv[ptv.find("=") + 1:].strip().rstrip(";").strip()
        call_chain = _chain(re.sub(r"\s+", " ", ptv))
        if not call_chain or call_chain[0] != ("BasicPolymorphicTypeValidator", None) or call_chain[1][0] != "builder" or call_chain[-1][0] != "build":
            return False
        rules = call_chain[2:-1]
        if not rules:
            return False
        for method, a in rules:
            a = (a or "").strip()
            if method == "allowIfSubTypeIsArray" and not a:
                continue
            if method not in ("allowIfSubType", "allowIfBaseType"):
                return False
            s = re.fullmatch(r"\"(?P<p>[a-z_]\w*(?:\.[a-z_]\w*)+\.)\"", a)
            if s:
                if s.group("p").startswith(("java.", "javax.") + _D4_VENDORS):
                    return False
                continue
            k = re.fullmatch(r"(?:[\w.]+\.)?(?P<n>[A-Z]\w*)\.class", a)
            if not k or k.group("n") in ("Object", "Serializable", "Comparable", "Cloneable"):
                return False
            if k.group("n") not in _D5_JDK and not _class_declared(context, k.group("n")):
                return False
    return True


_D2_INERT = frozenset(
    [("builtins", n) for n in "set frozenset list dict tuple str bytes bytearray int float complex bool slice range".split()]
    + [("datetime", n) for n in "date datetime time timedelta timezone".split()]
    + [("decimal", "Decimal"), ("fractions", "Fraction"), ("collections", "OrderedDict"), ("collections", "deque"),
       ("collections", "Counter"), ("uuid", "UUID")])


def _allowlist_pickle(context: _Context, name: str) -> bool:
    """D2: module-level literal set/frozenset/tuple/dict of exact (module, name) pairs (or "module.name" strings),
    all inert, bound once and never mutated in any analysed file."""
    file = _file_context(context)
    key = ("d2_lista", name)
    if key in file._searches:
        return file._searches[key]
    file._searches[key] = False
    n = re.escape(name)
    defs = [j for j, l in enumerate(file.code) if re.match(r"^" + n + r"\s*(?::[^=\n]{1,40})?=(?!=)", l)]
    if len(defs) != 1 or _rebound_outside(file, name):
        return False
    text = _declaration_text(file.lines, defs[0], file.lines[defs[0]].find("=") + 1)
    if text is None:
        return False
    body = re.sub(r"^\s*(?:frozenset\(|set\(|tuple\()?", "", text.strip())
    if not body or body[0] not in "{([":
        return False
    pairs = re.findall(r"\(\s*[\"']([\w.]+)[\"']\s*,\s*[\"'](\w+)[\"']\s*\)", body)
    names = re.findall(r"(?<![(,]\s)[\"']([\w.]+)\.(\w+)[\"']", re.sub(r"\(\s*[\"'][\w.]+[\"']\s*,\s*[\"']\w+[\"']\s*\)", " ", body))
    rest = re.sub(r"\(\s*[\"'][\w.]+[\"']\s*,\s*[\"']\w+[\"']\s*\)\s*(?::\s*[\w.]+)?|[\"'][\w.]+[\"']\s*(?::\s*[\w.]+)?", " ", body)
    items = pairs + names
    file._searches[key] = bool(items) and re.fullmatch(r"[\s{}()\[\],]*\)?", rest) is not None \
        and all(x in _D2_INERT for x in items) \
        and not any(re.search(r"(?<![\w.])" + n + r"\s*(?:\.\s*(?:add|update|append|extend|insert|setdefault|__setitem__)\(|\[[^\]]*\]\s*=|\|=)", l)
                    for c in sorted(context.index.with_word(name)) for l in context.index.code(c))
    return file._searches[key]


def _unpickler_restricted(context: _Context, class_name: str) -> bool:
    """D2: same-file `class C(pickle.Unpickler)` whose `find_class(self, m, n)` returns a global only under an exact
    `(m, n)` membership in an inert literal allowlist (positive `if` holding just the return, or a dominating
    negated test that raises), and whose last statement raises; or returns `MAP[(m, n)]` in a `try` whose `except
    KeyError` raises."""
    file = _file_context(context)
    headers = [j for j, l in enumerate(file.code)
                  if re.match(r"^class\s+" + re.escape(class_name) + r"\(\s*(?:pickle\.|_pickle\.|cPickle\.)?Unpickler\s*\)\s*:", l)]
    if len(headers) != 1:
        return False
    end_class = _end_python(file.code, headers[0], 0)
    defs = [j for j in range(headers[0] + 1, end_class + 1)
            if re.match(r"^\s+def\s+find_class\(\s*self\s*,\s*(?P<m>\w+)\s*,\s*(?P<n>\w+)\s*\)\s*:", file.code[j])]
    if len(defs) != 1:
        return False
    d = re.match(r"^(\s+)def\s+find_class\(\s*self\s*,\s*(?P<m>\w+)\s*,\s*(?P<n>\w+)\s*\)\s*:", file.code[defs[0]])
    m, n, end = d.group("m"), d.group("n"), _end_python(file.code, defs[0], len(d.group(1)))
    body = [l for l in file.code[defs[0] + 1:end + 1] if l.strip()]
    if not body or any(_reassigns(l, m) or _reassigns(l, n) for l in body):
        return False
    key = r"(?:\(\s*" + m + r"\s*,\s*" + n + r"\s*\)|f[\"']\{" + m + r"\}\.\{" + n + r"\}[\"']|" + m + r"\s*\+\s*[\"']\.[\"']\s*\+\s*" + n + r")"
    super_ = r"return\s+(?:super\(\)|super\(\s*\w+\s*,\s*self\s*\)|(?:pickle\.|_pickle\.)?Unpickler)\.find_class\(\s*(?:self\s*,\s*)?" + m + r"\s*,\s*" + n + r"\s*\)"
    base = _indent(body[0])
    top = [l.strip() for l in body if _indent(l) == base]
    text = "\n".join(l.strip() for l in body)
    pos = re.fullmatch(r"if\s+" + key + r"\s+in\s+(?P<a>[A-Za-z_]\w*)\s*:\n" + super_ + r"\n(?P<r>raise\b.*)", text)
    neg = re.fullmatch(r"if\s+" + key + r"\s+not\s+in\s+(?P<a>[A-Za-z_]\w*)\s*:\nraise\b[^\n]*\n" + super_, text)
    mapping = re.fullmatch(r"try\s*:\nreturn\s+(?P<a>[A-Za-z_]\w*)\[\s*" + key + r"\s*\]\nexcept\s+KeyError(?:\s+as\s+\w+)?\s*:\nraise\b[^\n]*", text)
    finding = pos or neg or mapping
    return bool(finding) and len(top) >= 2 and _allowlist_pickle(context, finding.group("a"))


def _unpickler_safe(sinks, context: _Context, i: int) -> bool:
    """D2 credit: every sink match on line i is an instantiation of a same-file restricted Unpickler subclass."""
    if context.language != "python" or context.index is None:
        return False
    logic = context.logical[i][0]
    declared = set(re.findall(r"(?m)^class\s+(\w+)\(\s*(?:pickle\.|_pickle\.|cPickle\.)?Unpickler\s*\)", context.text))
    instance = re.compile(r"(?<![\w.])(?<!class )(?P<c>\w*Unpickler" + "".join("|" + re.escape(c) for c in sorted(declared))
                           + r")\(")
    classes = [x.group("c") for x in instance.finditer(logic)]
    if not classes or not all(_unpickler_restricted(context, c) for c in classes):
        return False
    return not any(p.search(instance.sub(" (", logic)) for p in sinks)


def _torch_safe(sinks, context: _Context, i: int) -> bool:
    """D3: every `torch.load(` call of the statement passes the literal `weights_only=True` as a top-level argument,
    no other sink matches, and no analysed file widens the weights-only allowlist (`add_safe_globals`,
    `safe_globals(`, `weights_only_unpickler`)."""
    if context.language != "python" or context.index is None:
        return False
    if any(context.index.with_word(w) for w in ("add_safe_globals", "safe_globals", "weights_only_unpickler")):
        return False
    logic = context.logical[i][0]
    calls = list(re.finditer(r"\btorch\.load\(", logic))
    if not calls:
        return False
    for c in calls:
        args = [a.strip() for a in _arguments(logic[c.end() - 1:])]
        if not any(re.fullmatch(r"weights_only\s*=\s*True", a) for a in args):
            return False
    return not any(p.search(re.sub(r"\btorch\.load\(", "torch_ok(", logic)) for p in sinks)


_D9_SCHEMA = re.compile(r"(?:yaml|jsyaml|jsYaml|YAML)\.(?:CORE|JSON|FAILSAFE)_SCHEMA")


def _const_ts(context: _Context, name: str, i: int) -> str | None:
    """Right-hand side of the single `const nome = ...` binding of the file (TS), never otherwise rebound."""
    bindings = [j for j, l in enumerate(context.code) if _reassigns(l, name)]
    if len(bindings) != 1:
        return None
    m = re.match(r"^\s*(?:export\s+)?const\s+" + re.escape(name) + r"\s*(?::[^=\n]{1,60})?=\s*(?P<r>.+?)\s*;?\s*$",
                 _statement(context.code, bindings[0]))
    return m.group("r") if m else None


def _yaml_schema_safe(sinks, context: _Context, i: int) -> bool:
    """D9: every js-yaml `load`/`loadAll` call of the statement takes options whose `schema` resolves (inline, or
    through `const` bindings, no `.extend`) to exactly CORE_SCHEMA, JSON_SCHEMA or FAILSAFE_SCHEMA."""
    if context.language != "typescript":
        return False
    logic = context.logical[i][0]
    calls = list(re.finditer(r"\b(?:yaml|jsyaml|jsYaml|YAML)\.(?:load|loadAll|unsafeLoad)\(", logic))
    if not calls or "unsafeLoad" in logic:
        return False
    for c in calls:
        args = [a.strip() for a in _arguments(logic[c.end() - 1:])]
        options = [a for a in args[1:] if a.startswith("{") or re.fullmatch(r"[A-Za-z_$][\w$]*", a)]
        if not options:
            return False
        o = options[-1]
        if not o.startswith("{"):
            o = _const_ts(context, o, i) or ""
        s = re.search(r"\bschema\s*:\s*(?P<v>[\w$.]+)\s*[,}]", o)
        if not s or len(re.findall(r"\bschema\s*:", o)) != 1 or re.search(r"\.\.\.", o):
            return False
        v = s.group("v")
        for _ in range(2):
            if _D9_SCHEMA.fullmatch(v):
                break
            v = _const_ts(context, v, i) or "" if re.fullmatch(r"[A-Za-z_$][\w$]*", v) else ""
        if not _D9_SCHEMA.fullmatch(v.strip()):
            return False
    rest = re.sub(r"\b(?:yaml|jsyaml|jsYaml|YAML)\.(?:load|loadAll)\(", "yaml_ok(", logic)
    return not any(p.search(rest) for p in sinks)


def _bincode_bounded(sinks, context: _Context, i: int) -> bool:
    """D10: every bincode decode of the statement is bounded by its own options: the receiver chain (inline, or the
    single `let` binding of the receiver variable) or, in bincode 2, the config argument (inline or bound once)
    contains `.with_limit(` / `.with_limit::<N>()`. Free bincode 1 functions (`bincode::deserialize`) never are."""
    if context.language != "rust":
        return False
    logic = context.logical[i][0]
    start_index, _, own = _scope(context, i)
    limit = re.compile(r"\.with_limit(?:::<[^<>()]*>)?\(")

    def bounded(expr: str) -> bool:
        e = expr.strip().lstrip("&").strip()
        if limit.search(e) and re.search(r"\bbincode::", e):
            return True
        if re.fullmatch(r"[a-z_]\w*", e) and own:
            binding = _binding_unique(context, e, start_index, i)
            return binding is not None and bool(limit.search(binding[1])) and "bincode::" in binding[1] and "mut" not in \
                context.code[binding[0]].split("=")[0]
        return False
    found = False
    for m in re.finditer(r"(?P<r>(?:bincode::)?[\w:]*(?:\([^()]*\))?(?:\.\w+(?:::<[^<>]*>)?\([^()]*\))*)\s*\.\s*"
                         r"(?P<f>deserialize\w*)\s*(?:::<[^<>]*>)?\(", logic):
        found = True
        if not bounded(m.group("r")):
            return False
    for m in re.finditer(r"\bbincode::(?:serde::)?(?P<f>decode_from_slice|decode_from_std_read|decode_from_reader|"
                         r"borrow_decode_from_slice)\(", logic):
        found = True
        args = [a.strip() for a in _arguments(logic[m.end() - 1:])]
        if len(args) < 2 or not bounded(args[-1]):
            return False
    if not found:
        return False
    rest = re.sub(r"\bbincode::(?:serde::)?(?:decode_from_slice|decode_from_std_read|decode_from_reader|"
                   r"borrow_decode_from_slice)\(|\.\s*deserialize\w*\s*(?:::<[^<>]*>)?\(", "ok(", logic)
    rest = re.sub(r"\bbincode::", "bc_", rest)
    return not any(p.search(rest) for p in sinks)


_C2_FACTORY = re.compile(r"\b(?P<v>[a-z_]\w*)\s*=\s*(?P<t>DocumentBuilderFactory|SAXParserFactory|XMLInputFactory|"
                         r"TransformerFactory|SchemaFactory|XMLReaderFactory)\.(?:newInstance|newDefaultInstance|"
                         r"newFactory|createXMLReader)\(")
_C2_DOCTYPE = r"setFeature\(\s*\"http://apache\.org/xml/features/disallow-doctype-decl\"\s*,\s*true\s*\)"
_C2_ACCESS = r"set(?:Attribute|Property)\(\s*(?:XMLConstants\.|javax\.xml\.XMLConstants\.)?ACCESS_EXTERNAL_{}\s*,\s*\"\"\s*\)"
_C2_FAKE = r"setFeature\(\s*\"[^\"\n]*{}\"\s*,\s*false\s*\)"


def _hardening_sufficient(kind: str, adjustments: str) -> bool:
    """C2/E2: only sufficient JAXP/StAX hardening sets count (single weak settings are not enough)."""
    def has(p: str) -> bool:
        return re.search(p, adjustments) is not None
    dtd = has(_C2_ACCESS.format("DTD"))
    triple = all(has(_C2_FAKE.format(f)) for f in ("external-general-entities", "external-parameter-entities",
                                                      "load-external-dtd"))
    if kind in ("DocumentBuilderFactory", "SAXParserFactory", "XMLReaderFactory"):
        return has(_C2_DOCTYPE) or triple or (dtd and kind != "XMLReaderFactory")
    if kind == "XMLInputFactory":
        return has(r"setProperty\(\s*XMLInputFactory\.(?:SUPPORT_DTD|IS_SUPPORTING_EXTERNAL_ENTITIES)\s*,\s*"
                   r"(?:false|Boolean\.FALSE)\s*\)")
    if kind == "TransformerFactory":
        return dtd and has(_C2_ACCESS.format("STYLESHEET"))
    return dtd and has(_C2_ACCESS.format("SCHEMA"))  # SchemaFactory


def _xxe_hardened(context: _Context, i: int) -> bool:
    """C2 (E1+E2): every factory created on line i (`V = <Factory>.newInstance()`, at any block depth) receives a
    sufficient hardening set in the straight-line statements that follow in the same block, before any builder/parser
    is derived from V; vetoed by a re-enabling setting or a custom resolver anywhere in the file."""
    if context.language != "java":
        return False
    logic = context.logical[i][0]
    creations = list(_C2_FACTORY.finditer(logic))
    if not creations or len(creations) != len(re.findall(r"Factory\.(?:newInstance|newDefaultInstance|newFactory|"
                                                       r"createXMLReader)\(|new\s+SAX(?:Builder|Reader)\(|"
                                                       r"\.createUnmarshaller\(", logic)):
        return False
    text = "\n".join(context.lines)
    if re.search(r"disallow-doctype-decl\"\s*,\s*false|SUPPORT_DTD\s*,\s*(?:true|Boolean\.TRUE)|"
                 r"set(?:EntityResolver|XMLResolver)\(", text):
        return False
    base = _indent(context.lines[i])
    for c in creations:
        v, adjustments = re.escape(c.group("v")), []
        for j in range(i + 1, min(len(context.lines), i + 60)):
            line = context.lines[j]
            if not line.strip() or line.strip().startswith("//"):
                continue
            if _indent(line) < base:
                break
            if _indent(line) > base:
                continue
            m = re.match(r"^\s*" + v + r"\s*\.\s*(?P<f>set\w+)\(", line)
            if not m:
                break
            adjustments.append(re.sub(r"\s+", " ", _statement(context.lines, j)))
        if not _hardening_sufficient(c.group("t"), "\n".join(adjustments)):
            return False
    return True


_C3_UNSAFE_OPTIONS = re.compile(r"\b(?:load_dtd|dtd_validation|huge_tree_dtd)\s*=\s*True\b|\bno_network\s*=\s*False\b|\*\*|"
                       r"\bresolve_entities\s*=\s*(?!False\b)")


def _constructor_lxml_safe(text: str) -> bool:
    m = re.fullmatch(r"(?:lxml\.)?etree\.XMLParser\((?P<a>.*)\)", re.sub(r"\s+", " ", text.strip()))
    return bool(m) and re.search(r"\bresolve_entities\s*=\s*False\b", m.group("a")) is not None \
        and not _C3_UNSAFE_OPTIONS.search(m.group("a")) and "(" not in m.group("a").replace("etree.", "")


def _parser_lxml(context: _Context, expr: str) -> bool:
    """C3: E is a zero-argument call to a parameterless function of the analysed files whose body is a single
    `return etree.XMLParser(resolve_entities=False, ...)`, or a module-level name bound once to such a constructor."""
    e = expr.strip()
    if _constructor_lxml_safe(e):
        return True
    call = re.fullmatch(r"(?P<f>[A-Za-z_]\w*)\(\s*\)", e)
    name = call.group("f") if call else e if re.fullmatch(r"[A-Z_][A-Z0-9_]*", e) else None
    if name is None or context.index is None:
        return False
    findings = []
    for c in sorted(context.index.with_word(name)):
        if context.index.files[c][0] != "python":
            continue
        code = context.index.code(c)
        context.index.spend(len(code) // 8 + 1)
        if any(".resolvers.add(" in l for l in code):
            return False
        for j, l in enumerate(code):
            if call and re.match(r"^def\s+" + re.escape(name) + r"\(\s*\)\s*(?:->[^:]+)?:", l):
                body = []
                for k in range(j + 1, len(code)):
                    if code[k].strip() and _indent(code[k]) == 0:
                        break
                    body.append(code[k])
                instr = [x.strip() for x in body if x.strip() and not x.strip().startswith("#")]
                text = " ".join(instr)
                r = re.fullmatch(r"(?:(?:\"\"\"|''')?\s*)?return\s+(?P<c>.+)", text)
                findings.append(bool(r) and _constructor_lxml_safe(r.group("c")))
            elif not call and _reassigns(l, name):
                r = re.match(r"^" + re.escape(name) + r"\s*(?::[^=]+)?=\s*(?P<c>.+)$", _statement(code, j))
                findings.append(bool(r) and _indent(l) == 0 and _constructor_lxml_safe(r.group("c")))
    return len(findings) == 1 and findings[0]


def _lxml_safe(sinks, context: _Context, i: int) -> bool:
    """C3: every lxml parse call of the statement passes a parser proven safe by `_parser_lxml`."""
    if context.language != "python":
        return False
    logic = context.logical[i][0]
    calls = list(re.finditer(r"\b(?:lxml\.)?etree\.(?:fromstring|XML|parse)\(", logic))
    if not calls:
        return False
    for c in calls:
        args = [a.strip() for a in _arguments(logic[c.end() - 1:])]
        kw = [a.split("=", 1)[1] for a in args if re.match(r"parser\s*=", a)]
        p = kw[0] if kw else args[1] if len(args) > 1 and "=" not in args[1] else None
        if p is None or not _parser_lxml(context, p):
            return False
    rest = re.sub(r"\b(?:lxml\.)?etree\.(?:fromstring|XML|parse)\(", "lx_ok(", logic)
    return not any(s.search(rest) for s in sinks)


# --- C8 segredos (L1, S1, S2, S2c, S3, S4 inbound, S5, S7, S8, X2) -------------------------------------------------
# Structural sinks (`_seg_signals`) are hard: no credit clears them. Credits (`_seg_credit`) erase only a span proven to
# be consumed or redacted (auth header, consumer API option, non-request `r`, redacted nested field, verification
# kwarg) and re-match every sink pattern of the language on what is left; X2 also reads the in-literal password
# pattern on literal contents only. Every whole-file scan is charged `len // 8 + 1`; the cross-file type index is built
# once per selection and cached on the index.

_SEG_STRONG = re.compile(
    r"[a-z]*?(?:password|passwd|passphrase|secret|segredo|credential|credencial)s?|credenciais|[a-z]*token|pwd|"
    r"senha[a-z]*|creds|(?:api|secret|private|priv|signing|hmac|jwt|pgp|gpg|webhook|encryption|master|access|client|"
    r"auth|session)keys?|chave(?:api|secreta|privada|jwt|acesso|mestra)")
_SEG_KEY = frozenset(("key", "keys", "chave", "chaves"))
_SEG_QUALIFIES = frozenset((
    "api", "secret", "secreta", "secreto", "private", "privada", "priv", "signing", "sign", "signature", "assinatura",
    "hmac", "jwt", "pgp", "gpg", "webhook", "encryption", "encrypt", "enc", "cripto", "criptografia", "master",
    "mestra", "access", "acesso", "client", "auth", "session", "sessao", "cookie", "ssh", "rsa", "aes"))
_SEG_EXCLUDES = frozenset((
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
_SEG_PARTS = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")


@lru_cache(maxsize=8192)
def _seg_secret(name: str) -> bool:
    """L1: a name (identifier, field, env var or key) that denotes a secret, judged on its camelCase/snake_case words:
    a strong word (password, secret, token, senha, credential...), or key/chave with a secret qualifier (api, signing,
    hmac, jwt, pgp, webhook...), and no word that makes it metadata (path, id, name, url, ttl, public, primary...)."""
    parts = [p.lower() for p in _SEG_PARTS.findall(name or "")]
    if not parts or any(p in _SEG_EXCLUDES for p in parts):
        return False
    if any(_SEG_STRONG.fullmatch(p) for p in parts):
        return True
    return any(p in _SEG_KEY for p in parts) and any(p in _SEG_QUALIFIES for p in parts)


def _seg_cache(index) -> dict:
    return index.__dict__.setdefault("_seg8", {}) if index is not None else {}


def _seg_code(index, path: str, language: str, lines: list[str]) -> list[str]:
    return index.code(path) if index is not None else _without_blocks(language, lines)


def _seg_caller(text: str, pos: int) -> str:
    """Callee text (`a.b.c` / `m!`) of the innermost call whose parenthesis encloses position `pos`."""
    level = 0
    for k in range(pos - 1, -1, -1):
        c = text[k]
        if c in ")]}":
            level += 1
        elif c in "([{":
            if level == 0:
                if c != "(":
                    return ""
                m = re.search(r"([\w$.:]+!?)\s*$", text[:k])
                return m.group(1) if m else ""
            level -= 1
    return ""


def _seg_span(text: str, opens: int) -> str:
    """Text of the call/tuple whose opening parenthesis is at `opens` (to its balanced close, or the end)."""
    return text[opens:opens + _call_end(text[opens:])]


_SEG_LITERALS = re.compile(r"\"(?:[^\"\\\n]|\\.)*\"|'(?:[^'\\\n]|\\.)*'|\x60[^\x60]*\x60")
_SEG_PWD_LITERAL = re.compile(r"(?i)\b(?:password|pwd)\s*=\s*(?![$%{<])[^\s;\"'\x60]{3,}")


def _seg_matches(p: re.Pattern, text: str) -> bool:
    """X2b: the in-literal password pattern is read on literal contents only (it could start at a closing quote)."""
    if p.pattern.startswith("(?i)[\\\"'\\x60][^\\\"'\\x60\\n]{0,200}\\b(?:password|pwd)"):
        return any(_SEG_PWD_LITERAL.search(m.group(0)[1:-1]) for m in _SEG_LITERALS.finditer(text))
    return p.search(text) is not None


def _seg_delete(text: str, start_index: int, end: int) -> str:
    return text[:start_index] + " " * (end - start_index) + text[end:]


# S1: env/config read with a non-empty literal fallback, for a secret-named key or receiving name (P4)
_SEG_S1_TRIGGER = re.compile(r"getenv|environ|Getenv|LookupEnv|getProperty|process\.env|env::var|getOrDefault")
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
_SEG_TARGET = re.compile(r"(?P<a>[\w$]+)[\"'\]\s]*(?::[^=:\n]{0,60})?\s*(?::=|=|:)\s*(?:await\s+)?$")


def _seg_go_fallback(code: list[str], i: int, v: str, ok: str | None) -> bool:
    """Go: `v := os.Getenv(N)` then, within the next lines of the function, `if v == "" {` / `if !ok {` assigning
    `v = "<non-empty literal>"`."""
    empty = re.compile(r"\bif\b.*(?:(?<![\w.])" + re.escape(v) + r"\s*==\s*\"\"|len\(\s*" + re.escape(v) + r"\s*\)\s*==\s*0"
                       + (r"|!\s*" + re.escape(ok) + r"\b" if ok else "") + ")")
    assigns = re.compile(r"(?<![\w.])" + re.escape(v) + r"\s*=\s*\"(?!(?i:\d+(?:\.\d+)?[smhd]?|true|false)\")[^\"\n]*[^\"\s]"
                         r"[^\"\n]*\"")
    condition = False
    for k in range(i + 1, min(len(code), i + 9)):
        if re.match(r"\s*func\b", code[k]):
            break
        condition = condition or bool(empty.search(code[k]))
        if condition and assigns.search(code[k]):
            return True
    return False


_SEG_NOT_SECRET = re.compile(r"(?i)\d+(?:\.\d+)?[smhd]?|true|false|none|null|yes|no|on|off")  # F4


def _seg_s1(language: str, code: list[str]) -> set[int]:
    output = set()
    patterns = _SEG_S1.get(language, ())
    for i, line in enumerate(code):
        if not _SEG_S1_TRIGGER.search(line):
            continue
        t = _logic(code, i)[0]
        for p in patterns:
            for m in p.finditer(t):
                name, lit = m.group("n") or m.groupdict().get("n2") or "", m.group("lit")
                if not lit.strip() or "${" in lit or _SEG_NOT_SECRET.fullmatch(lit.strip()):
                    continue
                target = _SEG_TARGET.search(t[:m.start()])
                if _seg_secret(name) or (target is not None and _seg_secret(target.group("a"))):
                    output.add(i)
        if language == "go":
            m = _SEG_GO_ENV.match(line)
            if m and (_seg_secret(m.group("n")) or _seg_secret(m.group("v"))) \
                    and _seg_go_fallback(code, i, m.group("v"), m.group("ok")):
                output.add(i)
        elif language == "typescript":
            m = _SEG_TS_ENV_OBJ.search(t)
            if m and any(x.group("lit").strip() and _seg_secret(x.group("n")) for x in re.finditer(
                    r"(?P<n>[\w$]+)\s*=\s*(?P<q>[\"'\x60])(?P<lit>[^\"'\x60\n]*)(?P=q)", m.group("corpo"))):
                output.add(i)
    return output


# S4 (inbound part): a credential read from the URL query (CWE-598)
_SEG_QUERY_NAMES = frozenset(("access_token", "api_key", "apikey", "secret", "password", "passwd", "senha", "jwt",
                              "auth_token", "id_token", "refresh_token", "client_secret", "accesstoken", "authtoken"))
# F1: bare key/session/auth/token in a query are usually lookup keys or one-time confirmation/reset/CSRF tokens
_SEG_QUERY_OUTSIDE = frozenset(("page_token", "pagetoken", "next_token", "nexttoken", "continuation_token", "sync_token",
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


def _seg_name_query(name: str) -> bool:
    low = name.lower()
    return low not in _SEG_QUERY_OUTSIDE and (low in _SEG_QUERY_NAMES or _seg_secret(name))


def _seg_java_get(code: list[str], i: int) -> bool:
    """The handler owning line i is mapped for GET (its nearest mapping annotation above)."""
    for k in range(i, max(-1, i - 16), -1):
        if re.search(r"@(?:Post|Put|Patch|Delete)Mapping\b", code[k]):
            return False
        if re.search(r"@GetMapping\b", code[k]):
            return True
        if re.search(r"@RequestMapping\b", code[k]):
            return "RequestMethod." not in code[k] or "RequestMethod.GET" in code[k]
    return False


def _seg_s4(language: str, code: list[str], types) -> set[int]:
    output = set()
    for i, line in enumerate(code):
        for p in _SEG_S4.get(language, ()):
            for m in p.finditer(line):
                name = m.group("n") or m.groupdict().get("n2") or ""
                if _seg_name_query(name) and (language != "java" or _seg_java_get(code, i)):
                    output.add(i)
        if language == "typescript":
            m = _SEG_TS_QUERY_OBJ.search(line)
            if m and any(_seg_name_query(x) for x in re.findall(r"(?<![\w$:])([\w$]+)\s*(?=[,}=:]|$)", m.group("corpo"))):
                output.add(i)
        elif language == "rust":
            for m in re.finditer(r"\bQuery<\s*(?P<t>\w+)\s*>", line):
                if any(_seg_name_query(c[0]) for info in types.get(m.group("t"), ()) for c in info.fields):
                    output.add(i)
    return output


# S5: exception/error text flowing into an HTTP response body (CWE-209); logging is never a sink
_SEG_S5_RESPONSE = {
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
_SEG_S5_TEXT = {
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


def _seg_vars_error(language: str, text: str) -> frozenset[str]:
    """F3: names BOUND to an exception/error: `catch (x)`, `.catch(x =>`, an error-handler parameter, a parameter
    typed Exception/Error, `Err(x)`, `map_err(|x|`, a match arm of an enum variant carrying an `..Error` payload,
    Go `error` results (a later target of a multi-target `:=` from a call, or an err-named single target)."""
    names = set()
    for p in _SEG_S5_VARS.get(language, ()):
        if language == "go" and p.pattern.startswith("(?:^"):
            for m in p.finditer(text):
                target = m.group(0)
                if "," in target.split("=")[0] or re.match(r"(?i)err|erro|falha", m.group(1)):
                    names.add(m.group(1))
            continue
        names |= {m for m in p.findall(text) if m != "_"}
    if language == "rust":
        variants = set(re.findall(r"\b([A-Z]\w*)\s*\(\s*[\w:]*(?:Error|Erro)\w*\s*\)\s*,", text))
        for v in variants:
            names |= set(re.findall(r"::" + v + r"\(\s*(\w+)\s*\)\s*=>", text))
    if language == "typescript" and re.search(r"\{[^{}\n]*\berror\b[^{}\n]*\}\s*=\s*(?:await\s+)?[\w$.]+\.(?:validate|"
                                               r"safeParse|validateAsync|safeParseAsync|parseAsync)\(", text):
        names.discard("error")  # a schema-validation result, not an exception
    return frozenset(names)


def _seg_handler_java(code: list[str], i: int) -> bool:
    for k in range(i, max(-1, i - 60), -1):
        if re.match(r"\s*(?:public|protected|private)\b[^;=]*\(", code[k]):
            return any("@ExceptionHandler" in code[a] for a in range(max(0, k - 6), k))
    return False


_SEG_STACK = {
    "java": re.compile(r"\.getStackTrace\(\)|\bExceptionUtils\.getStackTrace\("),
    "go": re.compile(r"\bdebug\.Stack\(\)|\bruntime\.Stack\("),
    "typescript": re.compile(r"(?<![\w$])[\w$]+\s*\??\.\s*stack\b"),
    "rust": re.compile(r"\bBacktrace::(?:capture|force_capture)\(|\.backtrace\(\)"),
}


def _seg_text_error(language: str, snippet: str, errors: frozenset[str], allow_plain_text: bool = False) -> bool:
    """Error text in a response: a stack trace always; otherwise the message of a bound error. Go (precision
    decision): `%+v` of a bound error (pkg/errors stack) always; a plain `err.Error()` / `%v` / `%s` only when
    `allow_plain_text` (the response is a 5xx)."""
    if _SEG_STACK[language].search(snippet):
        return True
    if language == "go":
        for m in re.finditer(r"\bfmt\.(?:Sprint\w*|Errorf|Fprint\w*)\(", snippet):
            args = [a.strip() for a in _arguments(snippet[m.start():])]
            output_format = next((a for a in args if a.startswith(('"', "\x60"))), "")
            if not any(a.lstrip("&") in errors for a in args):
                continue
            if "%+v" in output_format or (allow_plain_text and (re.search(r"%[-# 0-9.]*[vsq]", output_format) or not output_format)):
                return True
        return allow_plain_text and any(m.group("e") in errors for m in _SEG_S5_TEXT["go"].finditer(snippet))
    for m in _SEG_S5_TEXT[language].finditer(snippet):
        name = next((g for g in m.groups() if g), "")
        if name in errors:
            return True
    return False


def _seg_bodies_response(language: str, t: str) -> list[str]:
    bodies = []
    for m in _SEG_S5_RESPONSE[language].finditer(t):
        if m.group(0).startswith("("):
            bodies.append(_seg_span(t, m.start()))
        elif m.group(0).endswith("("):
            bodies.append(_seg_span(t, m.end() - 1))
        else:
            end = t.find(";", m.end())
            bodies.append(t[m.end():end if end >= 0 else len(t)])
    return bodies


_SEG_5XX = re.compile(r"\b5\d\d\b|\b(?:http|fiber)\.Status(?:InternalServerError|NotImplemented|BadGateway|"
                      r"ServiceUnavailable|GatewayTimeout|HTTPVersionNotSupported|VariantAlsoNegotiates|"
                      r"InsufficientStorage|LoopDetected|NotExtended|NetworkAuthenticationRequired)\b")
_SEG_GO_STATUS_BEFORE = re.compile(r"\.WriteHeader\(\s*(?P<s>[^()\n]{1,60})\)")


def _seg_s5_go(code: list[str], i: int, t: str, errors: frozenset[str]) -> bool:
    """Go S5 on one statement: per response call, stack forms always; plain error text only when the same call
    carries a 5xx status (`http.Error(w, .., 500)`, `c.JSON(http.StatusInternalServerError, ..)`,
    `ctx.Status(500).SendString(..)`) or, for a raw writer, `w.WriteHeader(5xx)` is on one of the 3 lines before."""
    for m in _SEG_S5_RESPONSE["go"].finditer(t):
        opens = m.end() - 1 if m.group(0).endswith("(") else m.start()
        body = _seg_span(t, opens)
        call = _without_texts(t[m.start():opens] + body)
        five = _SEG_5XX.search(call) is not None
        if not five and re.match(r"(?:w\.Write|fmt\.Fprint|json\.NewEncoder)", m.group(0)):
            five = any(_SEG_5XX.search(x.group("s")) for k in range(max(0, i - 3), i)
                        for x in _SEG_GO_STATUS_BEFORE.finditer(code[k]))
        if _seg_text_error("go", body, errors, five):
            return True
    return False


def _seg_s5(language: str, code: list[str]) -> set[int]:
    if language not in _SEG_S5_RESPONSE:
        return set()
    errors = _seg_vars_error(language, "\n".join(code))
    output = set()
    for i, line in enumerate(code):
        t = _logic(code, i)[0]
        if language == "go":
            if _SEG_S5_RESPONSE["go"].search(t) and _seg_s5_go(code, i, t, errors):
                output.add(i)
        elif _SEG_S5_RESPONSE[language].search(t):
            if any(_seg_text_error(language, c, errors) for c in _seg_bodies_response(language, t)):
                output.add(i)
        if language == "java" and re.match(r"\s*return\s+(?:Map\.of\(|new\s+[A-Z]\w*\()", t) \
                and _seg_text_error("java", t, errors) and _seg_handler_java(code, i):
            output.add(i)
        if language == "rust":
            m = re.match(r"\s*let\s+(?:mut\s+)?(?P<v>\w+)\s*(?::[^=\n]{1,60})?=(?!=)", t)
            if m and _seg_text_error("rust", t[m.end():], errors):
                usage = re.compile(r"(?<![\w.])" + re.escape(m.group("v")) + r"\b")
                for k in range(i + 1, min(len(code), i + 16)):
                    if re.match(r"\s*(?:pub\s+)?(?:async\s+)?fn\b", code[k]):
                        break
                    tk = _logic(code, k)[0]
                    if any(usage.search(c) for c in _seg_bodies_response("rust", tk)):
                        output.add(i)
                        break
    return output


# S2: an object of a type with a plain-text secret field rendered with the default formatting into a log/print
class _SecretType(NamedTuple):
    name: str
    fields: tuple  # (name, type, excluded from repr, excluded from dumps)
    render: str  # "padrao" (default rendering lists fields), "proprio" (own override), "objeto" (identity only)
    body: str  # override body, literals blanked
    pointer: bool  # Go: the String/Format override has a pointer receiver
    redacts: bool  # a string/newtype whose own rendering prints only literals
    path: str
    start_index: int  # override lines (0-based) when render == "proprio", else the type's lines
    end: int


_SEG_TYPE_TRIGGER = {
    "java": re.compile(r"\brecord\s|@Data\b|@ToString\b|@Value\b|toString"),
    "go": re.compile(r"\bstruct\b|\bfunc\b"),
    "python": re.compile(r"BaseModel|BaseSettings|dataclass|\battr|\bdef\s"),
    "rust": re.compile(r"\bDebug\b|\bstruct\b"),
}
_SEG_LEXICAL_RAW = re.compile(r"(?i)pass|pwd|senha|secret|segredo|token|key|chave|cred")


def _seg_keys(stripped: str) -> dict[int, int]:
    """Offset of every `{` of the literal-blanked text to the offset of its matching `}` (one pass)."""
    stack, pairs = [], {}
    for k, c in enumerate(stripped):
        if c == "{":
            stack.append(k)
        elif c == "}" and stack:
            pairs[stack.pop()] = k
    return pairs


def _seg_block(stripped: str, pairs: dict[int, int], after: int) -> tuple[int, int] | None:
    opens = stripped.find("{", after)
    return (opens, pairs[opens]) if opens >= 0 and opens in pairs else None


def _seg_types_java(path: str, stripped: str, line_of) -> list[_SecretType]:
    pairs, output = _seg_keys(stripped), []

    def override(start_index: int, end: int):
        m = re.compile(r"\bString\s+toString\s*\(\s*\)\s*\{").search(stripped, start_index, end)
        if not m:
            return None
        b = _seg_block(stripped, pairs, m.end() - 1)
        return (stripped[b[0]:b[1]], line_of(m.start()), line_of(b[1])) if b else None
    for m in re.finditer(r"\brecord\s+(?P<n>[A-Z]\w*)\s*(?:<[^>\n]*>)?\s*\((?P<c>[^()]*)\)", stripped):
        fields = []
        for comp in re.split(r",(?![^<>]*>)", m.group("c")):
            comp = re.sub(r"@[\w.]+(?:\([^()]*\))?", " ", comp).split()
            if len(comp) >= 2:
                fields.append((comp[-1], " ".join(comp[:-1]), False, False))
        b = _seg_block(stripped, pairs, m.end())
        s = override(*b) if b else None
        end = line_of(b[1]) if b else line_of(m.end())
        output.append(_SecretType(m.group("n"), tuple(fields), "proprio" if s else "padrao", s[0] if s else "", False,
                              False, path, s[1] if s else line_of(m.start()), s[2] if s else end))
    for m in re.finditer(r"(?m)^[ \t]*(?:(?:public|private|protected|static|final|abstract)\s+)*class\s+(?P<n>[A-Z]\w*)"
                         r"[^{;\n]*\{", stripped):
        b = _seg_block(stripped, pairs, m.end() - 1)
        if not b:
            continue
        before = stripped[max(0, m.start() - 400):m.start()]
        lombok = re.search(r"@(?:lombok\.)?(?:Data|ToString|Value)\b(?![.\w])", before.split("}")[-1].split(";")[-1])
        body, fields, level, start, previous = stripped[b[0] + 1:b[1]], [], 0, 0, ""
        for k, c in enumerate(body + "\n"):
            if c == "\n":
                line = body[start:k]
                f = re.match(r"\s*(?P<a>(?:@[\w.]+(?:\([^()\n]*\))?\s*)*)(?:(?:private|protected|public|final|transient|"
                             r"volatile)\s+)*(?P<t>[\w.]+(?:<[^;=\n]*>)?(?:\[\])*)\s+(?P<n>\w+)\s*(?:=[^;\n]*)?;", line)
                if level == 0 and f and "static" not in line and f.group("t") not in ("return", "throw", "new"):
                    outside = "ToString.Exclude" in f.group("a") or "ToString.Exclude" in previous
                    fields.append((f.group("n"), f.group("t"), outside, outside))
                if line.strip():
                    previous = line
                start = k + 1
            elif c == "{":
                level += 1
            elif c == "}":
                level -= 1
        s = override(*b)
        render = "proprio" if s else ("padrao" if lombok else "objeto")
        output.append(_SecretType(m.group("n"), tuple(fields), render, s[0] if s else "", False, False, path,
                              s[1] if s else line_of(m.start()), s[2] if s else line_of(b[1])))
    return output


def _seg_types_go(path: str, stripped: str, line_of) -> tuple[list[_SecretType], dict[str, tuple[str, bool]]]:
    pairs, output, methods = _seg_keys(stripped), [], {}
    for m in re.finditer(r"(?m)^func\s*\(\s*(?:(?P<r>\w+)\s+)?(?P<p>\*?)\s*(?P<n>\w+)\s*\)\s*(?P<f>String|GoString|Format)"
                         r"\s*\(", stripped):
        b = _seg_block(stripped, pairs, m.end())
        if b:
            methods.setdefault(m.group("n"), []).append((m.group("f"), m.group("p") == "*", stripped[b[0] + 1:b[1]],
                                                         m.group("r") or "", line_of(m.start()), line_of(b[1])))

    def own(name: str):
        ms = [x for x in methods.get(name, ()) if x[0] in ("String", "Format")]
        return ms[0] if ms else None
    for m in re.finditer(r"(?m)^type\s+(?P<n>\w+)\s+struct\s*\{", stripped):
        b = _seg_block(stripped, pairs, m.end() - 1)
        if not b:
            continue
        fields = []
        for line in stripped[b[0] + 1:b[1]].splitlines():
            f = re.match(r"\s*(?P<ns>[A-Za-z_]\w*(?:\s*,\s*[A-Za-z_]\w*)*)\s+(?P<t>[*\[\]\w.]+)", line)
            if f:
                fields += [(n.strip(), f.group("t"), False, False) for n in f.group("ns").split(",")]
        s = own(m.group("n"))
        output.append(_SecretType(m.group("n"), tuple(fields), "proprio" if s else "padrao", s[2] if s else "",
                              bool(s and s[1]), False, path, s[4] if s else line_of(m.start()),
                              s[5] if s else line_of(b[1])))
    for m in re.finditer(r"(?m)^type\s+(?P<n>\w+)\s+(?:string|\[\]byte)\s*$", stripped):
        s = own(m.group("n"))
        literal = bool(s) and not s[1] and re.fullmatch(r"\s*return\s+\"\s*\"\s*", s[2]) is not None
        output.append(_SecretType(m.group("n"), (), "proprio" if s else "padrao", s[2] if s else "", bool(s and s[1]),
                              literal, path, line_of(m.start()), line_of(m.start())))
    funcs = {}
    for m in re.finditer(r"(?m)^func\s+(?P<f>\w+)\s*(?:\[[^\]\n]*\])?\s*\([^)]*\)\s*\(?\s*(?P<p>\*?)\s*(?:\w+\.)?"
                         r"(?P<t>[A-Z]\w*)", stripped):
        funcs[m.group("f")] = (m.group("t"), m.group("p") == "*")
    return output, funcs


def _seg_types_python(path: str, code: list[str]) -> tuple[list[_SecretType], dict[str, tuple[str, bool]]]:
    output, funcs = [], {}
    for k, line in enumerate(code):
        f = re.match(r"\s*(?:async\s+)?def\s+(?P<f>\w+)\s*\(.*\)\s*->\s*(?:Optional\[)?(?P<t>[A-Z]\w*)", line)
        if f:
            funcs[f.group("f")] = (f.group("t"), False)
        m = re.match(r"(?P<r>\s*)class\s+(?P<n>\w+)\s*(?:\((?P<b>[^)]*)\))?\s*:", line)
        if not m:
            continue
        decorators = []
        for a in range(k - 1, max(-1, k - 6), -1):
            if not code[a].strip().startswith("@"):
                break
            decorators.append(code[a])
        pydantic = re.search(r"\b(?:BaseModel|BaseSettings)\b", m.group("b") or "")
        dataclass = any(re.search(r"@(?:dataclasses\.)?dataclass\b|@attr\.s\b|@attrs?\.(?:define|frozen|mutable)\b|"
                                  r"@(?:define|frozen)\b", d) for d in decorators)
        end = _end_python(code, k, len(m.group("r")))
        body = [l for l in code[k + 1:end + 1]]
        indents = [len(l) - len(l.lstrip()) for l in body if l.strip()]
        if not indents:
            continue
        r0, fields, override = min(indents), [], None
        for j, l in enumerate(body):
            if not l.strip() or len(l) - len(l.lstrip()) != r0:
                continue
            c = re.match(r"\s*(?P<n>[a-z_]\w*)\s*:\s*(?P<t>[^=#\n]+?)\s*(?:=\s*(?P<d>.*))?$", l)
            if c and "ClassVar" not in c.group("t"):
                d = c.group("d") or ""
                fields.append((c.group("n"), c.group("t"), bool(re.search(r"\brepr\s*=\s*False", d)),
                               bool(re.search(r"\bexclude\s*=\s*True", d))))
            if re.match(r"\s*def\s+__(?:repr|str)__\b", l):
                end_m = _end_python(code, k + 1 + j, r0)
                override = ("\n".join(_without_texts(x) for x in code[k + 1 + j:end_m + 1]), k + 1 + j, end_m)
        render = "proprio" if override else ("padrao" if pydantic or dataclass else "objeto")
        output.append(_SecretType(m.group("n"), tuple(fields), render, override[0] if override else "", False, False, path,
                              override[1] if override else k, override[2] if override else end))
    return output, funcs


def _seg_types_rust(path: str, stripped: str, line_of) -> list[_SecretType]:
    pairs, output, impls = _seg_keys(stripped), [], {}
    for m in re.finditer(r"(?m)^[ \t]*impl(?:<[^>\n]*>)?\s+(?:(?:std::)?fmt::)?Debug\s+for\s+(?P<n>\w+)", stripped):
        b = _seg_block(stripped, pairs, m.end())
        if b:
            impls.setdefault(m.group("n"), []).append((stripped[b[0]:b[1]], line_of(m.start()), line_of(b[1])))
    for m in re.finditer(r"(?m)^[ \t]*(?:pub(?:\([^)\n]*\))?\s+)?struct\s+(?P<n>\w+)\s*(?:<[^>{;\n]*>)?\s*(?P<k>[{(])", stripped):
        above = []
        for l in reversed(stripped[max(0, m.start() - 800):m.start()].splitlines()[-12:]):  # m starts a line
            if l.strip() and not l.strip().startswith("#["):
                break
            above.append(l)
        attributes = "\n".join(above)
        derived = re.search(r"\bderive\([^)]*\bDebug\b", attributes) is not None
        fields = []
        if m.group("k") == "{":
            b = _seg_block(stripped, pairs, m.start("k"))
            if not b:
                continue
            for line in stripped[b[0] + 1:b[1]].splitlines():
                f = re.match(r"\s*(?:pub(?:\([^)\n]*\))?\s+)?(?P<n>\w+)\s*:\s*(?P<t>[^,\n]+?)\s*,?\s*$", line)
                if f:
                    fields.append((f.group("n"), f.group("t"), False, False))
            end = line_of(b[1])
        else:
            inside = _seg_span(stripped, m.start("k"))[1:-1]
            fields = [(str(j), t.strip(), False, False) for j, t in enumerate(re.split(r",(?![^<>]*>)", inside))
                      if t.strip()]
            end = line_of(m.end())
        im = impls.get(m.group("n"), [])
        render = "proprio" if im and not derived else ("padrao" if derived else "objeto")
        body = im[0][0] if im else ""
        redacts = render == "proprio" and re.search(r"\bself\b", body) is None
        output.append(_SecretType(m.group("n"), tuple(fields), render, body, False, redacts, path,
                              im[0][1] if render == "proprio" else line_of(m.start()),
                              im[0][2] if render == "proprio" else end))
    return output


def _seg_types_possible(language: str, raw: str) -> bool:
    """Budget (integration): a raw-text necessary condition for the file to yield any type or function entry.
    Blanking keeps columns and only turns characters into spaces, so every non-blank character of a match on the
    blanked code is in the raw text: Python entries need `class` or `->`; Go entries need `type` (struct and
    string types) or a capitalized return type, which is never the name right after a line-start `func`."""
    if language == "python":
        return "class" in raw or "->" in raw
    if language == "go":
        return "type" in raw or re.search(r"[A-Z]", re.sub(r"(?m)^func[ \t]+\w+", "", raw)) is not None
    return True


def _seg_types(index, language: str, path: str, lines: list[str]):
    """Types (and Go/py function return types) defined in the analysed files of a language: name -> [_SecretType]."""
    cache = _seg_cache(index)
    key = ("tipos", language) if index is not None else None
    if key in cache:
        return cache[key]
    files = {c: l for c, (lg, l) in index.files.items() if lg == language} if index is not None \
        else {path: lines}
    types, funcs = {}, {}
    trigger = _SEG_TYPE_TRIGGER.get(language)
    for c, ls in files.items():
        raw = "\n".join(ls)
        if index is not None:
            index.spend(len(ls) // 8 + 1)
        if trigger is None or not trigger.search(raw):
            continue
        if not _seg_types_possible(language, raw):
            continue
        code = _seg_code(index, c, language, ls)
        if index is not None:
            index.spend(len(code) // 8 + 1)
        if language == "python":
            findings, fs = _seg_types_python(c, code)
            funcs.update(fs)
        else:
            stripped = "\n".join(_without_texts(l) for l in code)
            starts = [0]
            for l in code:
                starts.append(starts[-1] + len(l) + 1)

            def line_of(off: int, _i=starts) -> int:
                return bisect_right(_i, off) - 1
            if language == "java":
                findings = _seg_types_java(c, stripped, line_of)
            elif language == "go":
                findings, fs = _seg_types_go(c, stripped, line_of)
                funcs.update(fs)
            elif language == "rust":
                findings = _seg_types_rust(c, stripped, line_of)
            else:
                findings = []
        for t in findings:
            types.setdefault(t.name, []).append(t)
    result = (types, funcs)
    if key is not None:
        cache[key] = result
    return result


_SEG_PLAIN = {
    "java": re.compile(r"(?:java\.lang\.)?(?:String|CharSequence)|char\s*\[\]|byte\s*\[\]"),
    "go": re.compile(r"\*?string|\[\]byte"),
    "python": re.compile(r"str|bytes|Optional\[(?:str|bytes)\]|(?:str|bytes)\s*\|\s*None|None\s*\|\s*(?:str|bytes)"),
    "rust": re.compile(r"String|&(?:'\w+\s*)?(?:mut\s+)?str|Vec<u8>|Option<(?:String|&(?:'\w+\s*)?str)>|Box<str>|"
                       r"Cow<(?:'\w+,\s*)?str>"),
}
_SEG_WRAPPERS = re.compile(r"^(?:&\s*(?:'\w+\s+)?(?:mut\s+)?|\*|(?:web::|axum::|extract::)?(?:Json|Form|Query|Data|Box|Arc|Rc|"
                            r"Option|Optional|Mutex|RwLock)<)")


def _seg_base(kind: str) -> str:
    """The type name behind transparent wrappers and qualifiers (`web::Json<a::T>` -> `T`)."""
    t = kind.strip()
    for _ in range(4):
        m = _SEG_WRAPPERS.match(t)
        if not m:
            break
        t = t[m.end():].rstrip(">").strip() if m.group(0).endswith("<") else t[m.end():].strip()
    t = re.sub(r"<.*$", "", t)
    return re.split(r"::|\.", t)[-1].strip() if t else ""


def _seg_plain(language: str, kind: str, types) -> bool:
    t = kind.strip()
    if _SEG_PLAIN[language].fullmatch(t):
        return True
    base = _seg_base(t)
    for info in types.get(base, ()):
        if language == "go" and not info.fields and not info.redacts:
            return True  # a named string type with no redacting String()
        if language == "rust" and len(info.fields) == 1 and info.render == "padrao" \
                and _SEG_PLAIN["rust"].fullmatch(info.fields[0][1].strip()):
            return True  # a derived-Debug newtype over a plain string
    return False


def _seg_reference(language: str, body: str, field: str) -> bool:
    """The override body reads the field other than through a masking call."""
    body = re.sub(r"\b(?:mask|mascar|redact|ocult|hash|truncar|censurar|anonimiz)\w*\([^()\n]{0,120}\)", " ", body,
                   flags=re.I)
    if language == "rust":
        return re.search(r"\bself\s*\.\s*" + re.escape(field) + r"\b", body) is not None
    if language == "python":
        return re.search(r"\bself\s*\.\s*" + re.escape(field) + r"\b", body) is not None
    if language == "go":
        return re.search(r"\.\s*" + re.escape(field) + r"\b", body) is not None
    return re.search(r"(?<![\w\"])" + re.escape(field) + r"\b(?!\s*=)", body) is not None


def _seg_leaks(language: str, types, name: str, shape: str, pointer: bool = False, depth: int = 0) -> bool:
    """The default/own rendering of type `name` (form "repr", or Python "dump") prints a plain secret field."""
    if depth > 2:
        return False
    for info in types.get(name, ()):
        own = info.render == "proprio" and not (language == "python" and shape == "dump") \
            and (not info.pointer or pointer)
        if info.render == "objeto" or (info.redacts and own):
            continue
        if own:
            for field, kind, _, _ in info.fields:
                if not _seg_reference(language, info.body, field):
                    continue
                sub = _seg_base(kind)
                if (_seg_secret(field) and _seg_plain(language, kind, types)) or (
                        sub and sub != name and sub in types
                        and _seg_leaks(language, types, sub, shape, False, depth + 1)):
                    return True
            continue
        for field, kind, outside_repr, outside_dump in info.fields:
            if (outside_dump if shape == "dump" else outside_repr):
                continue
            if _seg_secret(field) and _seg_plain(language, kind, types):
                return True
            sub = _seg_base(kind)
            if language == "go" and field[:1].islower() and _seg_secret(field) and sub in types:
                return True  # fmt cannot call String() on an unexported field: the raw value is printed
            if sub and sub != name and sub in types and _seg_leaks(language, types, sub, shape, False, depth + 1):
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


def _seg_resolver(language: str, code: list[str], i: int, name: str, funcs) -> tuple[str, bool] | None:
    """Static type (and Go pointer-ness) of `name` at line i: its closest declaration or constructor/factory binding."""
    v = re.escape(name)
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
    }[language]
    for k in range(i, max(-1, i - 400), -1):
        line = code[k]
        if name not in line:
            continue
        for p in pads:
            m = re.search(p, line)
            if not m:
                continue
            if language in ("go", "python") and p is not pads[-1] and line[:m.start()].rstrip().endswith(","):
                return None  # F2: `cfg, err := f()` binds err to a later result (an `error`), never to f's struct
            if m.groupdict().get("f"):
                r = funcs.get(m.group("f"))
                if r:
                    return r
                continue
            return _seg_base(m.group("t")), bool(m.groupdict().get("p"))
    if language == "java":  # a field declared below the use
        for line in code[i:]:
            m = re.search(pads[0], line) if name in line else None
            if m:
                return _seg_base(m.group("t")), False
    return None


def _seg_arguments_log(language: str, t: str, m: re.Match) -> list[tuple[str, str]]:
    """(expression, form) of each value a log/print call renders: form "repr", or Python "dump"."""
    args = [a.strip() for a in _arguments(t[m.end() - 1:])]
    output = []
    if language == "rust":
        body = ",".join(args)
        output += [(x, "repr") for x in re.findall(r"(?:^|[,(=])\s*\?\s*&?(?:self\.)?(\w+)", body)]
        output += [(x, "repr") for x in re.findall(r"\{(\w+):#?\?\}", body)]
        if args and re.search(r"\{:#?\?\}", args[0]):
            output += [(re.sub(r"^&", "", a), "repr") for a in args[1:] if re.fullmatch(r"&?\w+", a)]
        return output
    if language == "go" and args and args[0].startswith('"') and "%" in args[0] \
            and not re.search(r"%[-+# 0-9.]*[vs]", args[0]):
        return []
    for a in args:
        for part in re.split(r"\s\+\s|^\+|\+$", a) if language == "java" else [a]:
            part = part.strip()
            x = re.fullmatch(r"&?(?:this\.|self\.)?(\w+)", part)
            if x:
                output.append((x.group(1), "repr"))
                continue
            if language == "python":
                d = re.fullmatch(r"(?:(?:dataclasses\.)?asdict|vars)\(\s*(\w+)\s*\)|(\w+)\.(?:model_dump|dict|"
                                 r"model_dump_json|json)\(\s*\)|(\w+)\.__dict__", part)
                if d:
                    output.append((next(g for g in d.groups() if g), "dump"))
                    continue
                r = re.fullmatch(r"(?:repr|str)\(\s*(\w+)\s*\)", part)
                if r:
                    output.append((r.group(1), "repr"))
                    continue
                output += [(y, "repr") for y in re.findall(r"\{\s*(\w+)\s*(?:![rs])?\s*\}", part)
                          if part[:2].lower() in ("f\"", "f'")]
    return output


def _seg_s2(language: str, code: list[str], types, funcs, index) -> set[int]:
    if language not in _SEG_LOG or not types:
        return set()
    output = set()
    for i, line in enumerate(code):
        if not _SEG_LOG[language].search(line):
            continue
        t = _logic(code, i)[0]
        for m in _SEG_LOG[language].finditer(t):
            for name, shape in _seg_arguments_log(language, t, m):
                if index is not None:  # the backward declaration scan (at most 400 lines)
                    index.spend(min(i, 400) // 16 + 1)
                r = _seg_resolver(language, code, i, name, funcs)
                if r and r[0] in types and _seg_leaks(language, types, r[0], shape, r[1]):
                    output.add(i)
    return output


_SEG_TRIGGER = {
    "python": re.compile(r"environ|getenv|request\.(?:args|GET|query_params)|log|print"),
    "java": re.compile(r"getProperty|getOrDefault|getenv|RequestParam|getMessage|getLocalizedMessage|getStackTrace|"
                       r"toString|valueOf|catch|Exception|log|System\.|String\.format"),
    "go": re.compile(r"Getenv|LookupEnv|Query|Error\(\)|log|fmt|slog|Stack\("),
    "typescript": re.compile(r"process\.env|query|Query|message|stack|String\(|toString|\$\{"),
    "rust": re.compile(r"env::var|Query<|format!|to_string|!\("),
}


def _seg_signals(lens_: Lens, language: str, path: str, lines: list[str], index) -> list[Signal]:
    """C8 segredos structural sinks of one file (S1, S2, S4 inbound, S5): hard sink lines."""
    if lens_.id != "segredos" or language not in _SEG_TRIGGER:
        return []
    if index is not None:
        index.spend(len(lines) // 8 + 1)
    if not _SEG_TRIGGER[language].search("\n".join(lines)):
        return []
    code = _seg_code(index, path, language, lines)
    if index is not None:
        index.spend(4 * (len(code) // 8 + 1))  # four whole-file passes
    types, funcs = _seg_types(index, language, path, lines) if language in ("java", "go", "python", "rust") \
        else ({}, {})
    cache = _seg_cache(index)
    if ("vazantes", language) not in cache:  # some analysed type can print a plain secret at all
        cache[("vazantes", language)] = any(_seg_leaks(language, types, n, f, p) for n in types
                                             for f in ("repr", "dump") for p in (False, True))
    lines_sink = _seg_s1(language, code) | _seg_s4(language, code, types) | _seg_s5(language, code)
    if cache[("vazantes", language)]:
        lines_sink |= _seg_s2(language, code, types, funcs, index)
    return [Signal(path, k + 1, "sink") for k in sorted(lines_sink)]


def _seg_merge(findings: list[Signal], hard: set[int], new: list[Signal]) -> tuple[list[Signal], set[int]]:
    known_lines = {s.line for s in findings if s.role == "sink"}
    return _ordered(findings + [s for s in new if s.line not in known_lines]), hard | {s.line for s in new}


# Credits
_SEG_AUTH = r"(?:(?:proxy-)?authorization|x-api-key|api-key|x-[\w-]{1,40}-token)"
_SEG_PY_HEADERS = re.compile(r"\bheaders\s*=\s*\{|\.headers\.update\(\s*\{|\bheaders\s*=\s*dict\(")
_SEG_PY_AUTH_ITEM = re.compile(
    r"(?i)[\"']" + _SEG_AUTH + r"[\"']\s*:\s*(?:[fF][\"'](?:bearer|basic|token)\s+\{[^{}\"'\n]{1,120}\}[\"']|"
    r"[\"'](?:bearer|basic|token) ?[\"']\s*\+\s*[\w.\[\]\"'()]{1,120}?(?=\s*[,}])|[\w.\[\]()]{1,120}?(?=\s*[,}]))")
_SEG_PY_AUTH_OTHERS = re.compile(
    r"(?i)\.headers\[\s*[\"']" + _SEG_AUTH + r"[\"']\s*\]\s*=\s*(?:[fF][\"'](?:bearer|basic|token)\s+\{[^{}\"'\n]{1,120}\}"
    r"[\"']|[\"'](?:bearer|basic|token) ?[\"']\s*\+\s*[\w.\[\]()]{1,120}|[\w.\[\]()]{1,120})|\bauth\s*=\s*\(\s*[\w.\"']+\s*,"
    r"\s*[\w.\[\]()]+\s*\)|\bHTTP(?:Basic|Digest)Auth\(\s*[\w.\"']+\s*,\s*[\w.\[\]()]+\s*\)")
_SEG_GO_AUTH = re.compile(r"(?i)\.Header\.(?:Set|Add)\(\s*\"" + _SEG_AUTH + r"\"\s*,\s*(?:\"(?:bearer|basic|token) ?\"\s*\+\s*)?"
                          r"[\w.()]{1,120}\s*\)|\.SetBasicAuth\(\s*[\w.()\"]+\s*,\s*[\w.()]+\s*\)")
_SEG_RS_AUTH = re.compile(
    r"\.bearer_auth\(\s*&?[\w.]+(?:\(\))?\s*\)|\.basic_auth\(\s*&?[\w.\"]+\s*,\s*(?:Some\(\s*&?[\w.]+(?:\(\))?\s*\)|None)\s*\)|"
    r"\.header\(\s*(?:(?:(?:reqwest::|http::)?header::)?AUTHORIZATION|\"(?i:authorization)\")\s*,\s*(?:format!\(\s*"
    r"\"(?i:bearer|basic|token) \{\w*\}\"\s*(?:,\s*&?[\w.]+(?:\(\))?\s*)?\)|&?[\w.]+(?:\(\))?)\s*\)")
_SEG_CONSUMERS = {
    "typescript": r"(?:(?<![\w$.])(?:session|cookieSession|cookieParser|expressjwt|expressJwt|createTransport|"
                  r"createConnection|createPool|createClient)|\bjwt\.(?:sign|verify)|\bmongoose\.connect|\bnew\s+"
                  r"(?:\w*Pool|\w*Client|Sequelize|Redis|\w*Strategy))\s*\(",
    "python": r"(?:\bcreate_engine|\bredis\.(?:Strict)?Redis|\bboto3\.(?:client|resource)|\bjwt\.(?:encode|decode)|"
              r"\bpsycopg2?\.connect|\bpymysql\.connect|\.login)\s*\(",
}
_SEG_CONSUMER = {k: re.compile(v + r"\s*$") for k, v in _SEG_CONSUMERS.items()}
_SEG_CONSUMER_IN = {k: re.compile(v) for k, v in _SEG_CONSUMERS.items()}
_SEG_PAR = re.compile(r"(?<![\w$.])(?P<k>[\w$]+|[\"'][\w$-]+[\"'])\s*[:=]\s*(?P<v>(?:this\.|self\.|[\w$]+\.)*[\w$]+"
                      r"(?:\(\s*\))?(?:\[[^\[\]\n]{1,60}\])?)(?=\s*(?:[,})]|$))")
_SEG_CHECKS = re.compile(r"(?i)(?:^|\.)(?:authenticate\w*|login|log_in|sign_?in|check_password|verify_password|"
                           r"check_credentials|verify_credentials|verify)$")
_SEG_GO_REQ = re.compile(r",\s*&?(?P<r>r|req|request)(?:\.(?:Header|Form|PostForm))?\s*\)")


_SEG_OPTIONS_CREDENTIAL = frozenset(("secret", "password", "pass", "passwd", "key", "privatekey", "passphrase",
                                    "clientsecret", "apikey", "awssecretaccesskey", "awssessiontoken", "senha", "segredo"))


def _seg_option_credential(key: str) -> bool:
    """R2: a known credential option of a consuming API (`secret`, `password`, `privateKey`, `apiKey`...)."""
    return re.sub(r"[_$-]", "", key).lower() in _SEG_OPTIONS_CREDENTIAL


def _seg_args_jwt(text: str, opens: int) -> int:
    """For `jwt.sign/verify/encode/decode(`: offset where argument index 2 starts (pairs before it are the payload
    or the key itself, never credited); the call end when there is no third argument."""
    end = opens + _call_end(text[opens:])
    level, commas = 0, 0
    for k in range(opens + 1, end):
        c = text[k]
        if c in "([{":
            level += 1
        elif c in ")]}":
            level -= 1
        elif c == "," and level == 0:
            commas += 1
            if commas == 2:
                return k + 1
    return end


def _seg_deletes_pairs(text: str, start_index: int, end: int) -> str:
    """Erase the credential-option `key: value` pairs (non-literal value) at the top object level of texto[ini:fim]."""
    level, positions = 0, []
    for k in range(start_index, end):
        c = text[k]
        if c in "([{":
            level += 1
        elif c in ")]}":
            level -= 1
        positions.append(level)
    for m in reversed(list(_SEG_PAR.finditer(text, start_index, end))):
        key = m.group("k").strip("\"'")
        if positions[m.start() - start_index] <= 1 and _seg_option_credential(key):
            text = _seg_delete(text, m.start(), m.end())
    return text


def _seg_consumer(context: _Context, i: int, t: str) -> str:
    """S8: an options object that is the direct argument of a secret-consuming API (session, jwt, pools, clients)."""
    pattern = _SEG_CONSUMER.get(context.language)
    if pattern is None:
        return t
    for m in list(_SEG_CONSUMER_IN[context.language].finditer(t)):
        opens = m.end() - 1
        start_index = _seg_args_jwt(t, opens) if "jwt." in m.group(0) else opens + 1
        t = _seg_deletes_pairs(t, start_index, opens + _call_end(t[opens:]))
    # the pair sits on its own line inside an object opened on an earlier line
    code, level = context.code, 0
    for k in range(i - 1, max(-1, i - 30), -1):
        stripped = _without_texts(code[k])
        for col in range(len(stripped) - 1, -1, -1):
            if stripped[col] in "}":
                level += 1
            elif stripped[col] == "{":
                if level == 0:
                    before = "\n".join(code[max(0, k - 1):k] + [stripped[:col]]).rstrip()
                    if pattern.search(before) and "jwt." not in pattern.search(before).group(0) \
                            and not re.search(r"[{}]", _without_texts(t)):
                        return _seg_deletes_pairs(t, 0, len(t))
                    return t
                level -= 1
    return t


def _seg_tostring_redacted(context: _Context, i: int, t: str) -> str:
    """S2c: inside a type's own toString(), `+ field` where the field's declared type is an analysed type whose
    rendering never prints a plain secret."""
    if context.language != "java" or context.index is None:
        return t
    types, _ = _seg_types(context.index, "java", context.path, context.lines)
    for infos in types.values():
        for info in infos:
            if info.path != context.path or info.render != "proprio" or not info.start_index <= i <= info.end:
                continue
            for field, kind, _, _ in info.fields:
                base = _seg_base(kind)
                if base in types and not _seg_leaks("java", types, base, "repr"):
                    for m in reversed(list(re.finditer(r"\+\s*(?:this\.)?" + re.escape(field) + r"\b(?:\(\s*\))?", t))):
                        t = _seg_delete(t, m.start() + 1, m.end())
    return t


_SEG_NOT_REQUEST = re.compile(r"\s*(?:chi\.NewRouter|chi\.NewMux|mux\.NewRouter|gin\.New|gin\.Default|http\.NewServeMux|"
                                 r"echo\.New|fiber\.New|httprouter\.New)\(")


def _seg_request_go(context: _Context, i: int, t: str) -> str:
    """S7: GO sink 4 counts `r` only as a top-level argument of the log call, and not when the closest visible
    binding of the name before the line is a known non-request constructor (`r := chi.NewRouter()`) or a declared
    non-request type (`r *mux.Router`). Any other `:=` (`http.NewRequest`, `.WithContext`, unknown) or no visible
    binding: kept."""
    for m in reversed(list(_SEG_GO_REQ.finditer(t))):
        name = re.escape(m.group("r"))
        top = re.fullmatch(r"(?:log|fmt|logger|slog)\.\w+", _seg_caller(t, m.start("r"))) is not None
        other = False
        if top:
            binds = re.compile(r"(?<![\w.])" + name + r"\s*(?:,\s*\w+\s*)?:?=\s*(?P<rhs>[^\n]*)|\bvar\s+" + name
                              + r"\s+(?P<tv>[*\w.\[\]]+)|[(,]\s*" + name + r"\s+(?P<t>[*\w.\[\]]+)")
            for k in range(i - 1, max(-1, i - 300), -1):
                b = binds.search(context.code[k])
                if b:
                    kind = b.group("t") or b.group("tv")
                    other = (_SEG_NOT_REQUEST.match(b.group("rhs")) is not None) if b.group("rhs") is not None \
                        else kind != "*http.Request"
                    break
        if not top or other:
            t = _seg_delete(t, m.start("r"), m.end("r"))
    return t


def _seg_field_redacted(context: _Context, i: int, t: str) -> str:
    """S2 credit on the Go/Rust field-declaration composites (secret-named field + `%+v` / derived Debug + `{:?}` in
    the file): the field's type redacts its own rendering (a local type whose String()/Debug prints only literals,
    exported in Go; `secrecy` types in Rust). Not when the file also serializes (JSON) or uses `%#v`."""
    types, _ = _seg_types(context.index, context.language, context.path, context.lines)
    if context.language == "go":
        m = re.match(r"\s*(?P<n>[A-Z]\w*)\s+(?P<t>\*?[\w.]+)\s*(?:\x60[^\x60]*\x60)?\s*$", t)
        if m and not re.search(r"%#v|json\.Marshal|json\.NewEncoder|\.(?:JSON|IndentedJSON)\(", context.text) \
                and any(x.redacts for x in types.get(_seg_base(m.group("t")), ())):
            return " " * len(t)
    elif context.language == "rust":
        m = re.match(r"\s*(?:pub(?:\([^)\n]*\))?\s+)?\w+\s*:\s*(?P<t>[^,\n]+?)\s*,\s*$", t)
        serializes = re.search(r"#\[derive\([^)]*\bSerialize\b", context.text) \
            and re.search(r"serde_json::to_|serde_yaml::to_|\bJson\(|json!\(", context.text)
        if m and not serializes and (re.search(r"\bSecret(?:String|Box|Vec|Slice)?\b|\bsecrecy::", m.group("t"))
                                    or any(x.redacts for x in types.get(_seg_base(m.group("t")), ()))):
            return " " * len(t)
    return t


def _seg_verification_py(t: str) -> str:
    """X2a: a `password=<name|attribute|call>` keyword argument of a credential-verification call is consumption, not
    storage. A quoted literal value is never credited (R1)."""
    for m in reversed(list(re.finditer(r"(?<=[(,])\s*(?P<k>password|passwd|senha|pwd)\s*=(?!=)\s*(?![rbuRBUfF]{0,2}[\"'])"
                                       r"(?=[A-Za-z_])", t, re.I))):
        if _SEG_CHECKS.search(_seg_caller(t, m.start("k"))):
            t = _seg_delete(t, m.start("k"), m.end("k"))
    return t


def _seg_closes(text: str, opens: int) -> int:
    """Index after the bracket that closes the one at `opens` (any of `([{`; the end when unbalanced)."""
    level = 0
    for k in range(opens, len(text)):
        if text[k] in "([{":
            level += 1
        elif text[k] in ")]}":
            level -= 1
            if level == 0:
                return k + 1
    return len(text)


def _seg_auth_py(t: str) -> str:
    """S3 (python): an auth-header entry of `headers=`/`headers.update(`, `headers[...] =`, `auth=(u, X)`."""
    for m in _SEG_PY_HEADERS.finditer(t):
        opens = m.end() - 1
        end = _seg_closes(t, opens)
        for x in reversed(list(_SEG_PY_AUTH_ITEM.finditer(t, opens, end))):
            t = _seg_delete(t, x.start(), x.end())
    for x in reversed(list(_SEG_PY_AUTH_OTHERS.finditer(t))):
        t = _seg_delete(t, x.start(), x.end())
    return t


def _seg_credit(sinks, context: _Context, i: int) -> bool:
    """C8 segredos credits: erase consumed/redacted spans of the sink statement, then no sink may match what is left."""
    t = context.logical[i][0]
    if not any(p.search(t) for p in sinks):
        return False  # the line was flagged on another form of its text: not judged here
    if context.index is not None:
        context.index.spend(len(sinks) // 4 + 1)
    lang = context.language
    if lang == "python":
        t = _seg_verification_py(_seg_auth_py(t))
    elif lang == "go":
        t = _SEG_GO_AUTH.sub(lambda m: " " * len(m.group(0)), t)
        if _SEG_GO_REQ.search(t):
            t = _seg_request_go(context, i, t)
    elif lang == "rust":
        t = _SEG_RS_AUTH.sub(lambda m: " " * len(m.group(0)), t)
    if lang in ("go", "rust") and "(" not in t:
        t = _seg_field_redacted(context, i, t)
    if lang in _SEG_CONSUMER:
        t = _seg_consumer(context, i, t)
    if lang == "java" and "+" in t:
        t = _seg_tostring_redacted(context, i, t)
    return not any(_seg_matches(p, t) for p in sinks)


# --- Cycle 8, caminho lens: C4 (path profile), C11-C16 and the P2/P3/P8/P12 leftovers -------------------------------
# A path value at a line has a KIND, proven only from the analysed text:
#   "base"    a trusted directory: a proven literal constant (`_constant_literal`, so P4 and location constants apply
#             after the merge), a single top-level binding (`_constant_base`), a trusted struct/instance field, or a
#             top-level TS const built only from literals by path.resolve/join;
#   "caminho" a path proven inside a trusted base (containment guard with abort, or a join of a base with components);
#   "comp"    a relative name that cannot leave a directory (C14 guards, C4 path-profile regex, IsLocal, all-Normal
#             components, secure_filename, uuid, integer text, Rust `file_name()`/`enclosed_name()`);
#   "raiz"    Go `filepath.Clean("/" + x)`: only safe as a component of filepath.Join (absolute elsewhere);
#   "nome"    a basename (`os.path.basename`, `filepath.Base`, `path.basename`, `getName`): it may still be "..";
#   "param"   the helper's own raw parameter, never rebound. NOT trusted anywhere (integration: trusting it relies on
#             the callers, a closed-world credit); kept as a kind so the binding walk stops there.
# Anything else is "" and keeps the lens. Every scan is charged to the deterministic budget and memoized per file.

_C8_DEPTH = 6
_C8_SAFE = frozenset(("base", "caminho", "comp"))
_C8_UUID = re.compile(r"(?:uuid\.)?uuid4\(\)(?:\.hex)?|str\(\s*(?:uuid\.)?uuid4\(\)\s*\)|(?:crypto\.)?randomUUID\(\)|"
                      r"uuidv4\(\)|uuid\.New(?:String)?\(\)(?:\.String\(\))?|Uuid::new_v4\(\)(?:\.to_string\(\))?|"
                      r"UUID\.randomUUID\(\)(?:\.toString\(\))?")
_C8_TRANSPARENT = frozenset("ok unwrap expect to_path_buf as_path clone into to_owned to_string toString as_ref display "
                             "to_str toFile unwrap_or_default as_os_str".split())
_C8_NORMALIZES = frozenset("canonicalize normalize toAbsolutePath toRealPath getCanonicalPath getCanonicalFile absolute "
                          "toPath".split())
_C8_PARENT = frozenset("parent getParentFile getParent".split())
_C8_BOX = frozenset("lower upper toLowerCase toUpperCase to_ascii_lowercase to_lowercase to_uppercase".split())
# join-like calls: (regex on the callee, an absolute component replaces the base, Go rooted components allowed)
_C8_JOINS = {
    "python": ((r"os\.path\.join", True, False), (r"(?:pathlib\.)?(?:Pure|Posix)?Path", True, False)),
    "typescript": ((r"path\.(?:posix\.)?join", False, False), (r"path\.(?:posix\.)?resolve", True, False)),
    "go": ((r"filepath\.Join", False, True), (r"path\.Join", False, False)),
    "java": ((r"Paths\.get|Path\.of", False, False), (r"new\s+File", False, False)),
    "rust": (),
}
_C8_UNARY = {  # one-argument wrappers whose result keeps the argument's kind
    "python": r"os\.path\.(?:realpath|abspath|normpath)|(?:pathlib\.)?(?:Pure|Posix)?Path|str",
    "typescript": r"path\.(?:posix\.)?(?:resolve|normalize|join)|(?:fs\.|fsp\.)?(?:promises\.)?realpath(?:Sync)?|String",
    "go": r"filepath\.(?:Clean|Abs|EvalSymlinks|FromSlash)|path\.Clean",
    "java": r"Paths\.get|Path\.of|new\s+File|Objects\.requireNonNullElse|String\.valueOf|Files\.createDirector(?:y|ies)",
    "rust": r"(?:std::)?(?:fs::)?canonicalize|(?:std::)?(?:path::)?(?:Path::new|PathBuf::from)|(?:tokio::)?fs::canonicalize",
}
_C8_PARENTS = {"python": r"os\.path\.dirname", "typescript": r"path\.dirname", "go": r"filepath\.Dir|path\.Dir",
            "java": r"$^", "rust": r"$^"}
_C8_BASENAME = {"python": r"os\.path\.basename", "typescript": r"path\.(?:posix\.)?basename", "go": r"filepath\.Base",
                "java": r"FilenameUtils\.getName", "rust": r"$^"}
_C8_SANITIZER = {"python": r"(?:werkzeug\.utils\.)?secure_filename", "typescript": r"$^", "go": r"$^", "java": r"$^",
                "rust": r"$^"}
# C13: archive readers that take a stream (never a path), and archive opens that take a path
_C8_READER = re.compile(r"\btar\.NewReader\(|\bzip\.NewReader\(|\bnew\s+ZipInputStream\(|\.getNextEntry\(|\bZipEntry\b|"
                        r"\bZipArchive::new\(|\btar::Archive::new\(|\.by_index\(")
_C8_OPENS_FILE = re.compile(r"\b(?:zipfile\.ZipFile|tarfile\.open|tarfile\.TarFile|zip\.OpenReader)\(|"
                              r"\bnew\s+(?:ZipFile|JarFile)\(")
_C8_BINDING = re.compile(r"\bos\.(?:Symlink|Link|symlink|link)\(|\bcreateSymbolicLink\(|\bcreateLink\(|"
                         r"\b(?:unix::)?fs::(?:symlink|hard_link|soft_link)\(|\bsymlink(?:Sync)?\(|\bfs\.link(?:Sync)?\(|"
                         r"\.makelink\(|\bLinkname\b|\blinkname\b|\blink_name\(|\bgetLinkName\(")
_C8_UPLOAD_PY = re.compile(r"^\s*(?:request\.(?:FILES|files)\s*(?:\.get\(|\[)|io\.BytesIO\()")
_C8_PURE = frozenset(
    "join Join resolve normalize realpath abspath normpath canonicalize Path PurePath PosixPath get of File new from Clean "
    "Abs EvalSymlinks FromSlash toAbsolutePath toRealPath getCanonicalPath getCanonicalFile ok map_err unwrap expect "
    "to_owned to_string toString to_path_buf as_path clone getOriginalFilename getSubmittedFileName cleanPath "
    "requireNonNullElse file_name and_then to_str str String basename dirname Base Dir secure_filename getName "
    "getFileName toPath enclosed_name name unwrap_or_default into".split())
_C8_CHECK = frozenset(
    "Rel relpath relative commonpath components all any matches starts_with startsWith startswith contains includes "
    "is_relative_to isAbsolute IsAbs IsLocal isabs test exec fullmatch match is_match MatchString matcher".split())


def _c8_active(context: _Context) -> bool:
    return context.lens is not None and context.lens.id == "caminho" and context.index is not None


def _c8_memo(context: _Context, key: tuple, calculate):
    if key not in context._searches:
        context._searches[key] = ""  # a cycle (a name defined from itself) resolves to unknown
        context._searches[key] = calculate()
    return context._searches[key]


def _c8_literal(text: str) -> str | None:
    """Content of a plain string literal (Rust raw strings included), or None."""
    m = re.fullmatch(r"r?#?\"([^\"\\\n]*)\"#?|'([^'\\\n]*)'|\x60([^\x60$\\\n]*)\x60", text.strip())
    return next((g for g in m.groups() if g is not None), None) if m else None


def _c8_type_literal(value: str) -> str:
    """A literal as a path piece: "" when it climbs, "base" when absolute, else "comp" (a fixed relative piece)."""
    parts = re.split(r"[/\\]", value)
    if ".." in parts:
        return ""
    return "base" if value.startswith(("/", "\\")) or re.match(r"[A-Za-z]:", value) else "comp"


def _c8_closes(blind: str, opens: int) -> int:
    """Index just after the group opened at `opens` (len when unbalanced)."""
    level = 0
    for k in range(opens, len(blind)):
        if blind[k] in "([{":
            level += 1
        elif blind[k] in ")]}":
            level -= 1
            if level == 0:
                return k + 1
    return len(blind)


def _c8_args(text: str, opens: int) -> list[str]:
    """Top-level arguments of the call whose '(' is at `opens` (string literals respected)."""
    blind = _blind(text)
    end = _c8_closes(blind, opens)
    parts, k = [], opens + 1
    for part in _arguments(blind[opens:end]):
        parts.append(text[k:k + len(part)])
        k += len(part) + 1
    return [p for p in parts if p.strip()] if parts != [""] else []


def _c8_receiver(text: str, dot: int) -> int:
    """Start index of the receiver expression ending right before index `dot` (names, `.`/`::` paths, balanced
    call or index groups, literals)."""
    blind, j = _blind(text), dot - 1
    while j >= 0 and blind[j] == " ":
        j -= 1
    while j >= 0:
        c = blind[j]
        if c in ")]":
            level = 0
            while j >= 0:
                level += blind[j] in ")]"
                level -= blind[j] in "(["
                if level == 0:
                    break
                j -= 1
            j -= 1
            continue
        if c.isalnum() or c in "_$.:!&":
            j -= 1
            continue
        if c in "\"'" and j > 0:
            start_index = blind.rfind(c, 0, j)
            if start_index < 0:
                break
            j = start_index - 1
            continue
        break
    start = j + 1
    while start < dot and blind[start] in "&. ":
        start += 1
    return start


_C8_MODULE = re.compile(
    r"(?:os(?:\.path)?|path(?:\.posix)?|filepath|fs(?:\.promises)?|fsp|io|strings|shutil|tarfile|zipfile|pathlib|"
    r"werkzeug(?:\.utils)?|url|urllib(?:\.parse)?|regexp|re|uuid|crypto|Paths|Path|Files|Objects|StringUtils|"
    r"FilenameUtils|String|Long|Integer|UUID|Pattern|fmt|http)")


def _c8_final(text: str) -> tuple[str, str, list[str]] | None:
    """`text` is (or ends with) a call: (receiver or "", callee name, arguments). A module/class qualifier is kept
    in the callee name (`os.path.join`, `Paths.get`); a value receiver is returned apart (`self.root`, `Path::new(x)`)."""
    t = text.rstrip()
    blind = _blind(t)
    if not blind.endswith(")"):
        return None
    level, j = 0, len(blind) - 1
    while j >= 0:
        level += blind[j] == ")"
        level -= blind[j] == "("
        if level == 0:
            break
        j -= 1
    if j <= 0:
        return None
    before = t[:j].rstrip()
    m = re.search(r"(?:\bnew\s+)?[A-Za-z_$][\w$]*(?:\s*::\s*[A-Za-z_$][\w$]*)*!?$", before)
    if not m:
        return None
    name, args = re.sub(r"\s+", " ", m.group(0)).rstrip("!"), _c8_args(t, j)
    prefix = before[:m.start()].rstrip()
    if not prefix:
        return "", name, args
    if not prefix.endswith("."):
        return None
    receiver = prefix[:-1].strip()
    if _C8_MODULE.fullmatch(receiver):
        return "", receiver + "." + name, args
    if receiver[_c8_receiver(receiver, len(receiver)):] != receiver.lstrip("&*").strip():
        return None
    return receiver, name, args


def _c8_expr(context: _Context, expr: str, k: int, depth: int = 0) -> str:
    """Kind of the expression `expr` read at line k (see the header of this block)."""
    if depth > _C8_DEPTH:
        return ""
    lang = context.language
    e = re.sub(r"^(?:\s*(?:await|try)\s+|\s*&\s*(?:mut\s+)?|\s*\*)+", "", expr).strip()
    e = re.sub(r"(?:\s*[?;])+$", "", e).strip()
    if not e:
        return ""
    if e.startswith("(") and _c8_closes(_blind(e), 0) == len(e):
        return _c8_expr(context, e[1:-1], k, depth)
    value = _c8_literal(e)
    if value is not None:
        return _c8_type_literal(value)
    if _NUMERIC.fullmatch(e) or _C8_UUID.fullmatch(e):
        return "comp"
    if re.fullmatch(r"(?:self\.|this\.)?[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*", e):
        return _c8_name(context, e, k, depth + 1)
    output_format = _c8_format(context, e, k, depth)
    if output_format is not None:
        return output_format
    if lang == "python" and re.search(r"[^/]/[^/=]", _blind(e)):
        parts = _c8_parts(e, "/")
        if len(parts) > 1:
            return _c8_join(context, parts[0], parts[1:], k, depth, True, False)
    call = _c8_final(e)
    if call is None:
        return ""
    receiver, name, args = call
    short = re.split(r"\.|::", name)[-1].strip()
    if receiver:
        if short in _C8_TRANSPARENT or short in ("map_err", "unwrap_or_else") or (
                short in ("and_then", "map") and len(args) == 1
                and re.fullmatch(r"\s*\|\s*(\w+)\s*\|\s*\1\s*\.\s*to_str\(\)\s*", args[0])):
            return _c8_expr(context, receiver, k, depth)
        if short in _C8_BOX:
            return "comp" if _c8_expr(context, receiver, k, depth) == "comp" else ""
        if short in _C8_NORMALIZES or short in _C8_PARENT or (short == "resolve" and not args):
            kind = _c8_expr(context, receiver, k, depth)
            return kind if kind in ("base", "caminho") else ""
        if short in ("join", "resolve", "joinpath") and args:
            return _c8_join(context, receiver, args, k, depth, True, False)
        if lang == "rust" and short == "enclosed_name" and not args:
            return "comp"
        if lang == "rust" and short == "file_name" and not args and _c8_path_rust(context, receiver, k):
            return "comp"  # std::path::Path::file_name: None for "..", "/" and "."
        if lang == "java" and (short == "getFileName" or (short == "getName" and not args)):
            return "nome"
        return ""
    patterns = (_C8_SANITIZER[lang], _C8_BASENAME[lang], _C8_PARENTS[lang], _C8_UNARY[lang])
    if re.fullmatch(patterns[0], name) and len(args) == 1:
        return "comp"
    if re.fullmatch(patterns[1], name) and len(args) == 1:
        return "nome"
    if re.fullmatch(patterns[2], name) and len(args) == 1:
        kind = _c8_expr(context, args[0], k, depth)
        return kind if kind in ("base", "caminho") else ""
    for pattern, overlaps, root in _C8_JOINS.get(lang, ()):
        if re.fullmatch(pattern, name) and len(args) >= 2:
            return _c8_join(context, args[0], args[1:], k, depth, overlaps, root)
    if lang == "go" and re.fullmatch(r"(?:filepath|path)\.Clean", name) and len(args) == 1:
        rooted = re.fullmatch(r"\s*(?:\"/\"|string\(\s*(?:filepath\.Separator|os\.PathSeparator)\s*\))\s*\+\s*[^+]+",
                              args[0])
        if rooted and name.startswith("filepath"):
            return "raiz"
    if re.fullmatch(patterns[3], name) and args:
        if lang == "java" and name in ("Objects.requireNonNullElse", "Files.createDirectories", "Files.createDirectory"):
            return _c8_expr(context, args[0], k, depth)
        if len(args) == 1:
            kind = _c8_expr(context, args[0], k, depth)
            return kind if kind in ("base", "caminho", "comp", "nome") else ""
        return ""
    if re.fullmatch(r"[a-z_]\w*", name):
        return _c8_helper(context, name, k, depth + 1)
    return ""


def _c8_path_rust(context: _Context, receiver: str, k: int) -> bool:
    """The receiver is a std::path value: `Path::new(..)`/`PathBuf::from(..)`, or a local bound to one (a request
    field's own `file_name()` is the client name, not a path component)."""
    construction = r"\s*&?(?:std::path::)?(?:Path::new|PathBuf::from)\("
    if re.match(construction, receiver):
        return True
    if not re.fullmatch(r"[a-z_]\w*", receiver):
        return False
    start_index, _, own = _scope(context, k)
    j = _last_assignment(context, receiver, start_index, k) if own else None
    a = _ASSIGNMENT.match(context.logical[j][0]) if j is not None and j != start_index else None
    return bool(a and a.group("t") == receiver and re.match(construction, context.logical[j][0][a.end():]))


def _c8_parts(text: str, separator: str) -> list[str]:
    """Top-level operands of a binary operator (literals and groups respected)."""
    blind, parts, level, start = _blind(text), [], 0, 0
    for k, c in enumerate(blind):
        if c in "([{":
            level += 1
        elif c in ")]}":
            level -= 1
        elif c == separator and level == 0 and not blind.startswith(separator * 2, k) and (k == 0 or blind[k - 1] != separator):
            parts.append(text[start:k])
            start = k + 1
    return [p.strip() for p in parts + [text[start:]]]


def _c8_join(context: _Context, base: str, components: list[str], k: int, depth: int, overlaps: bool,
               root: bool) -> str:
    """A join of `base` with `components`: "caminho" when the base is trusted and no component can leave it."""
    type_base = _c8_expr(context, base, k, depth)
    if type_base not in ("base", "caminho"):  # integration: a raw parameter is no base (closed-world callers refused)
        return ""
    for c in components:
        value = _c8_literal(c)
        if value is not None:
            kind = _c8_type_literal(value)
            if kind == "" or (kind == "base" and overlaps):
                return ""
            continue
        kind = _c8_expr(context, c, k, depth)
        if not (kind == "comp" or (kind == "raiz" and root)):
            return ""
    return "caminho"


def _c8_format(context: _Context, e: str, k: int, depth: int) -> str | None:
    """C11a/C14: a string built from literals and safe pieces (f-string, template, format!, Sprintf, `+`). It is a
    single component when no literal holds a separator or "..", every piece is "comp"/"nome", and some literal
    character other than "." (or a uuid) is present, so the result is never "." or "..". None: not a format."""
    lang = context.language
    pieces, literals = None, None
    m = re.fullmatch(r"[fF]([\"'])(.*)\1", e) if lang == "python" else None
    if m:
        literals = re.sub(r"\{[^{}]*\}", "\0", m.group(2)).split("\0")
        pieces = re.findall(r"\{([^{}!:]*)(?:![rsa])?(?::[^{}]*)?\}", m.group(2))
    m = re.fullmatch(r"\x60([^\x60]*)\x60", e) if lang == "typescript" else None
    if m:
        literals = re.sub(r"\$\{[^{}]*\}", "\0", m.group(1)).split("\0")
        pieces = re.findall(r"\$\{([^{}]*)\}", m.group(1))
    m = re.fullmatch(r"(?:format!|fmt\.Sprintf|String\.format)\(\s*\"([^\"\\]*)\"\s*,(.*)\)", e, re.S)
    if m:
        literals = re.split(r"\{\}|%s|%d|%v", m.group(1))
        pieces = [a for a in _arguments("(" + m.group(2) + ")")]
        if len(literals) != len(pieces) + 1 or "{" in m.group(1).replace("{}", ""):
            return ""
    if pieces is None and "+" in _blind(e) and lang != "python":
        parts = _c8_parts(e, "+")
        if len(parts) < 2:
            return None
        literals, pieces = [], []
        for p in parts:
            value = _c8_literal(p)
            (literals if value is not None else pieces).append(value if value is not None else p)
    if pieces is None:
        return None
    text_fixed = "".join(literals)
    if re.search(r"[/\\]|\.\.", text_fixed):
        return ""
    has_marker = bool(re.search(r"[^.]", text_fixed))
    for p in pieces:
        if _C8_UUID.fullmatch(p.strip()):
            has_marker = True
            continue
        kind = _c8_expr(context, p, k, depth)
        if kind not in ("comp", "nome"):
            return ""
    return "comp" if has_marker or not pieces else ""


def _c8_base_name(context: _Context, name: str, k: int) -> bool:
    """A trusted directory name: a proven literal constant (P4/location constants via `_constant_literal`), a
    single top-level binding, a TS const of a literal-only path call, or a trusted field."""
    if re.fullmatch(r"[A-Za-z_]\w*", name):
        if (_constant_literal(context, name) or _constant_base(context, name) or _local_constant(context, name)
                or _config_base(context, name)) and not _shadowed_until(context, name, k):
            return True  # integration: FA1 location constants and P4 env/config bases (`_LENSES_P4`) are bases too
        if context.language == "typescript" and _c8_const_ts(context, name):
            return True
        if context.language == "java" and _c8_field_java(context, name):
            return True
        return False
    return _c8_field(context, name, k) or _config_base(context, name)  # P4: a field only ever set from config


def _c8_const_ts(context: _Context, name: str) -> bool:
    """TS: `const N = path.resolve|join(<literals / __dirname only>)` bound once at top level."""
    file = _file_context(context)
    bindings = [j for j, l in enumerate(file.code) if _reassigns(l, name)]
    if len(bindings) != 1 or file._key("funcao", bindings[0])[0] == "funcao":
        return False
    m = re.match(r"\s*(?:export\s+)?const\s+" + re.escape(name) + r"\s*(?::\s*\w+\s*)?=\s*path\.(?:resolve|join)\((?P<a>[^()]*)\)"
                 r"\s*;?\s*$", file.lines[bindings[0]])
    return bool(m) and all(_c8_literal(a) is not None and _c8_type_literal(_c8_literal(a)) or a.strip() == "__dirname"
                           for a in _arguments("(" + m.group("a") + ")"))


def _c8_field_java(context: _Context, name: str) -> bool:
    """Java: a `final` field initialized once from literals only (`Paths.get("/srv/x").toAbsolutePath().normalize()`,
    `new File("/opt/x")`)."""
    file = _file_context(context)
    bindings = [j for j, l in enumerate(file.code) if _reassigns(l, name)]
    if len(bindings) != 1 or file._key("funcao", bindings[0])[0] == "funcao":
        return False
    m = re.match(r"\s*(?:(?:private|public|protected|static|final)\s+)*final\s+(?:(?:static)\s+)?(?:Path|File|String)\s+"
                 + re.escape(name) + r"\s*=\s*(?P<e>[^;]*);\s*$", file.lines[bindings[0]])
    if not m:
        return False
    e = m.group("e")
    return bool(re.fullmatch(r"(?:Paths\.get|Path\.of|new\s+File)\(\s*\"[^\"]*\"\s*\)(?:\.(?:toAbsolutePath|normalize|"
                             r"toRealPath|getCanonicalFile)\(\))*", e.strip())) and ".." not in e


def _c8_field(context: _Context, field: str, k: int) -> bool:
    """P2a/C12: a field of the current object used as a base (`self.root`, `this.root`, the Go method receiver's
    `s.Dir` / `h.Root`). Trusted when no analysed file writes it outside a constructor (`__init__`, `constructor`,
    `new`/`open`/`New*`; Rust/Go struct literals are definitions) and no definition reads a request source."""
    m = re.fullmatch(r"(?P<r>\w+)\.(?P<f>[A-Za-z_]\w*)", field)
    if not m:
        return False
    if m.group("r") not in ("self", "this") and not (context.language == "go" and m.group("r") == _c8_receiver_go(context, k)):
        return False
    return _c8_field_info(context, m.group("f"))[0]


def _c8_receiver_go(context: _Context, k: int) -> str:
    """Name of the receiver of the Go method enclosing line k ("" when none)."""
    start_index, _, own = _scope(context, k)
    m = re.match(r"\s*func\s*\(\s*(?P<r>\w+)\s+\*?\w+", context.code[start_index]) if own else None
    return m.group("r") if m else ""


_C8_TYPE_ANNOTATED = re.compile(r"\s*(?:&|[A-Z]|(?:str|string|bool|int\w*|uint\w*|u8|u16|u32|u64|usize|i8|i16|i32|i64|"
                              r"isize|f32|f64|number|any|unknown|Option|Vec|Box|Arc|Rc|dyn|impl)\b)")


def _c8_field_info(context: _Context, f: str) -> tuple[bool, bool]:
    """(trusted, normalized at every definition) for field `f` over the analysed files of the language.
    Integration round 3 (configuration-time base, same trust level as P4 operator config): every write is in a
    constructor (`__init__`, `constructor`, `new`/`open`/`init`/`from_*`, Go `New*`, a Java constructor; Rust/Go
    struct literals are definitions, Rust shorthand `Self { f }` included), no write reads a request source, and no
    VISIBLE construction site (constructor call, `new X(..)`, `X::new(..)`, struct literal) passes a request-derived
    value. Constructor parameters are then accepted as the origin. A field that is never written proves nothing."""
    project_index, lang = context.index, context.language
    key = ("c8_campo", context.lens.id, lang, f)  # integration: `fontes` depend on the lens (G-A: 3 lenses)
    if key in project_index._summaries:
        return project_index._summaries[key]
    project_index._summaries[key] = (False, False)
    sources = dict(context.lens.sources).get(lang, ())
    write = re.compile(r"\.\s*" + re.escape(f) + r"\s*(?:[-+*/%|&]|\?\?)?=(?![=>])")
    literal = re.compile(r"(?<![\w.$])" + re.escape(f) + r"\s*:(?!:)") if lang in ("rust", "go") else None
    short = re.compile(r"(?:\bSelf|\b[A-Z]\w*)\s*\{(?:[^{}]*,)?\s*" + re.escape(f) + r"\s*(?=[,}])") \
        if lang == "rust" else None
    normalizes = re.compile(r"(?:canonicalize|realpath|resolve|Abs|EvalSymlinks|toRealPath|normalize|getCanonical\w+)\(")
    trusted, normalized, any_value, types = True, True, False, set()
    for c in sorted(project_index.with_word(f)):
        if project_index.files[c][0] != lang:
            continue
        code, lines = project_index.code(c), project_index.files[c][1]
        project_index.spend(len(code) // 8 + 1)
        constructors = _c8_constructors(project_index, c, lang)
        for j, line in enumerate(code):
            stripped = _without_texts(line)
            owner = next(((n, a) for n, a, b in constructors if a <= j <= b), None)
            definition, w = None, write.search(stripped)
            if w:
                definition = _statement(lines, j)[w.end():]
                if owner is None:
                    trusted = False
            elif literal is not None and (d := literal.search(stripped)) and not _C8_TYPE_ANNOTATED.match(stripped[d.end():]) \
                    and not re.match(r"\s*(?:pub\s+)?(?:fn|struct)\b", stripped):
                definition = line[d.end():]
                kind = re.search(r"([A-Z]\w*)\s*\{[^{}]*$", stripped[:d.start()])
                if kind and kind.group(1) != "Self":
                    types.add(("literal", kind.group(1)))
                if owner is None and _c8_request(project_index, c, j, definition, sources):
                    trusted = False  # a struct literal outside a constructor is itself a construction site
            elif short is not None and owner is not None and short.search(stripped):
                definition = f
            if definition is None:
                continue
            any_value = True
            if owner is not None:
                definition = _c8_binding_in_constructor(code, lines, definition, owner[1], j)
                types.add(_c8_name_of_construction(lang, code, owner[0], owner[1]))
            if any(p.search(definition) for p in sources):
                trusted = False
            if not normalizes.search(re.split(r",\s*\w+\s*:", definition)[0]):
                normalized = False
    if trusted and any_value and _c8_construction_with_request(project_index, lang, types - {None}, sources):
        trusted = False
    result = (trusted and any_value, normalized and any_value)
    project_index._summaries[key] = result
    return result


def _c8_class(lang: str, code: list[str], a: int) -> str | None:
    """Name of the class (`class X`) or Rust `impl X` enclosing the function that starts at line a."""
    pattern = r"^\s*impl(?:<[^>]*>)?\s+(?:[\w:]+\s+for\s+)?([A-Z]\w*)" if lang == "rust" else \
        r"^\s*(?:export\s+)?(?:(?:public|private|protected|abstract|final|static|default)\s+)*class\s+([A-Za-z_]\w*)"
    for k in range(a, -1, -1):
        m = re.match(pattern, code[k])
        if m:
            return m.group(1)
    return None


def _c8_constructor(lang: str, code: list[str], n: str, a: int) -> bool:
    if n in ("__init__", "constructor", "new", "open", "init") or n.startswith("from_") or re.match(r"New[A-Z]", n):
        return True
    return lang == "java" and n == _c8_class(lang, code, a)


_C8_DEF_JAVA = (re.compile(r"^(\s*)(?:(?:public|protected|private)\s+)?([A-Z]\w*)\s*\([^)\n]*\)\s*(?:throws[^{\n]*)?\{"),)


def _c8_constructors(project_index, c: str, lang: str) -> list[tuple[str, int, int]]:
    """Constructors of file c, found with the definition patterns directly: `ind.funcoes` drops reserved names
    (`__init__`, `new`, `init`), so k8 never saw Python or Rust constructors (integration round 3)."""
    key = ("c8_construtores", c)
    if key not in project_index._summaries:
        code, found = project_index.code(c), []
        project_index.spend(len(code) // 8 + 1)
        for i, line in enumerate(code):
            for pattern in _DEFINITIONS.get(lang, _C8_DEF_JAVA if lang == "java" else ()):
                m = pattern.match(line)
                if m and _c8_constructor(lang, code, m.group(2), i):
                    end = _end_python(code, i, len(m.group(1))) if lang == "python" else _end_keys(code, i)
                    found.append((m.group(2), i, end))
                    break
        project_index._summaries[key] = found
    return project_index._summaries[key]


def _c8_name_of_construction(lang: str, code: list[str], n: str, a: int) -> tuple[str, str] | None:
    """How the constructor is called from outside: ("funcao", NewX) for Go, ("classe", X) otherwise."""
    if lang == "go":
        return ("funcao", n)
    class_name = _c8_class(lang, code, a)
    return ("classe", class_name) if class_name else None


def _c8_binding_in_constructor(code: list[str], lines: list[str], definition: str, a: int, j: int) -> str:
    """A written bare local (`Root: abs`, `Self { root }`) is read through its last binding in the constructor."""
    m = re.match(r"\s*([A-Za-z_]\w*)\s*(?:[,;})]|$)", definition)
    if not m:
        return definition
    for k in range(j - 1, a - 1, -1):
        b = re.match(r"\s*(?:let\s+(?:mut\s+)?|const\s+|var\s+)?" + re.escape(m.group(1))
                     + r"\b(?:\s*,\s*\w+)*\s*(?::\s*[^=\n]{1,60})?:?=(?!=)", code[k])
        if b:
            return _statement(lines, k)[b.end():]
    return definition


def _c8_request(project_index, c: str, j: int, text: str, sources) -> bool:
    """`text` (arguments at line j of file c) reads a request source, directly or through a name bound from one in
    the enclosing function."""
    if any(p.search(text) for p in sources):
        return True
    start_index, end = next(((a, b) for _, a, b in project_index.functions(c) if a <= j <= b), (0, j))
    code, lines = project_index.code(c), project_index.files[c][1]
    for name in set(re.findall(r"(?<![\w.$])([a-z_]\w*)\b(?!\s*\()", _TEXTS.sub('""', text))):
        for k in range(start_index, min(end, j) + 1):
            if _reassigns(code[k], name) and any(p.search(_statement(lines, k)) for p in sources):
                return True
    return False


def _c8_construction_with_request(project_index, lang: str, types: set, sources) -> bool:
    """Some visible construction site of the field's owner passes a request-derived value."""
    patterns = []
    for shape, name in types:
        n = re.escape(name)
        if shape == "funcao":
            patterns.append(r"(?<![\w.])" + n + r"\(")
        elif shape == "literal":
            patterns.append(r"(?<![\w.])" + n + r"\s*\{")
        elif lang == "python":
            patterns.append(r"(?<![\w.])" + n + r"\(")
        elif lang == "rust":
            patterns.append(r"(?<![\w.])" + n + r"::(?:new|open|init|from_\w+)\s*\(|(?<![\w.])" + n + r"\s*\{")
        else:
            patterns.append(r"\bnew\s+" + n + r"\s*\(")
    if not patterns:
        return False
    site = re.compile("|".join(patterns))
    for c, (l, lines) in sorted(project_index.files.items()):
        if l != lang or not any(name in "\n".join(lines) for _, name in types):
            continue
        code = project_index.code(c)
        project_index.spend(len(code) // 8 + 1)
        for j, line in enumerate(code):
            for m in site.finditer(_without_texts(line)):
                if _c8_request(project_index, c, j, _statement(lines, j)[m.end():], sources):
                    return True
    return False


def _c8_name(context: _Context, name: str, k: int, depth: int = 0) -> str:
    """Kind of the name `name` as read at line k."""
    if depth > _C8_DEPTH:
        return ""
    return _c8_memo(context, ("c8_nome", name, k), lambda: _c8_name_calc(context, name, k, depth))


def _c8_name_calc(context: _Context, name: str, k: int, depth: int) -> str:
    if _c8_base_name(context, name, k):
        return "base"
    if "." in name and not name.startswith(("self.", "this.")):
        return ""
    start_index, end, own = _scope(context, k)
    if not own:
        return ""
    context.index.spend((k - start_index) // 8 + 1)
    last_assignment = _last_assignment(context, name, start_index, k)
    if last_assignment == start_index:
        last_assignment = None  # the function header itself (a parameter list)
    pattern = _c8_pattern(context, name, start_index, k)
    if pattern is not None and (last_assignment is None or pattern > last_assignment):
        last_assignment = pattern
    guard = _c8_guards(context, name, k, last_assignment)
    if guard in ("caminho", "comp"):
        return guard
    if _c8_positive(context, name, k, last_assignment):
        return "caminho"
    if last_assignment is None:
        return "param" if _c8_parameter(context, name, start_index, end) else ""
    kind = _c8_binding(context, name, last_assignment, k, depth)
    if kind == "nome" and guard == "pontos":
        return "comp"
    return kind if kind != "param" else ""


def _c8_pattern(context: _Context, name: str, start_index: int, k: int) -> int | None:
    """Rust: the last line before k (in the function) that binds `name` in an option/result pattern: `let Some(n) =
    .. else`, `if let Some(n) =`, `while let Some(n) =`, or a match arm `Some(n) =>` (P2d)."""
    if context.language != "rust":
        return None
    n = re.escape(name)
    pattern = re.compile(r"\b(?:let|if\s+let|while\s+let)\s+(?:Some|Ok)\(\s*(?:mut\s+)?" + n + r"\s*\)\s*=(?!=)|"
                        r"^\s*(?:Some|Ok)\(\s*(?:mut\s+)?" + n + r"\s*\)\s*=>")
    for j in range(k - 1, start_index, -1):
        if pattern.search(context.code[j]):
            line = context.code[j]
            if re.search(r"\b(?:if|while)\s+let\b", line) and not _c8_in_true_branch(context, j, k):
                return None
            return j
    return None


def _c8_end_anonymous(code: list[str], i: int, start: int) -> int:
    """Last line of an anonymous function whose header starts at column `start` of line i. Braces before the
    header on that line (`}, async (req, res) => {` closing an options object) are not counted (cycle-8 fix: the
    callback used to end on its own header line)."""
    if not code[i][:start].strip().startswith("}"):
        return _end_keys(code, i)
    depth, opened = 0, False
    for k in range(i, min(len(code), i + 2000)):
        text = code[k][start:] if k == i else code[k]
        depth += text.count("{") - text.count("}")
        opened = opened or "{" in text
        if opened and depth <= 0:
            return k
    return len(code) - 1 if opened else i


def _c8_bindings(context: _Context, name: str) -> list[int]:
    """Lines of the file view that (re)bind `name` (the `_constant_base` scan), computed once per file view and
    name: once more sinks are credited, every later sink of a large file asked for the same whole-file scan."""
    memo = context.__dict__.setdefault("_c8_bindings", {})
    if name not in memo:
        code = context.code
        if context.index is not None:
            context.index.spend(len(code) // 8 + 1)
        memo[name] = [j for j in range(len(code)) if _reassigns(code[j], name)]
    return memo[name]


def _c8_parameter(context: _Context, name: str, start_index: int, end: int) -> bool:
    """`name` is a parameter of the function starting at ini and is never rebound in it."""
    head = " ".join(context.code[start_index:min(start_index + 6, end + 1)])
    head = head[:head.find("{")] if "{" in head else head
    if context.language == "python":  # integration: the header ends at `):` (the body's calls are no parameters)
        end_head = re.search(r"\)\s*(?:->[^:\n]*)?:", head)
        head = head[:end_head.start() + 1] if end_head else head
    if not re.search(r"[(,]\s*(?:mut\s+)?" + re.escape(name) + r"\s*(?::|\s+[\w*&\[\]]|,|\))", head):
        return False
    return not any(_reassigns(context.code[j], name) for j in range(start_index + 1, end + 1))


def _c8_binding(context: _Context, name: str, j: int, k: int, depth: int) -> str:
    """Kind given by the binding of `name` at line j, valid at line k."""
    code = context.code
    line = context.logical[j][0]
    n = re.escape(name)
    # Rust `let Some(n) = E else { exit }`, `if let Some(n) = E {`, `while let`, and match arms `Some(n) =>` (P2d)
    m = re.match(r"\s*(?:let|if\s+let|while\s+let)\s+(?:Some|Ok)\(\s*(?:mut\s+)?" + n + r"\s*\)\s*=\s*(?P<e>.+?)\s*(?:else\s*\{.*|\{.*)?$",
                 line)
    if m and context.language == "rust":
        return _c8_option(context, m.group("e"), j, depth)
    m = re.match(r"\s*(?:Some|Ok)\(\s*" + n + r"\s*\)\s*=>", line)
    if m and context.language == "rust":
        head = next((x for x in range(j - 1, max(-1, j - 30), -1) if re.match(r"\s*match\b", code[x])), None)
        if head is None:
            return ""
        e = re.match(r"\s*match\s+(?P<e>.+?)\s*\{\s*$", context.logical[head][0])
        return _c8_option(context, e.group("e"), head, depth) if e else ""
    if not _c8_dominates(context, j, k):
        return ""
    a = _ASSIGNMENT.match(line)
    if not a or a.group("t") != name or re.match(r"\s*(?:for|try|using|while|if)\b", line):
        return ""
    rhs = _statement(context.lines, j)[a.end():] if context.logical[j][1] == j else line[a.end():]
    if re.match(r"\s*[,)]", rhs):
        return ""
    if context.language == "go" and re.match(r"\s*(?:" + n + r")\s*,\s*\w+\s*:?=", line[len(re.match(r"\s*", line).group(0)):]):
        pass  # `v, err := h(..)`: the value is the first result
    return _c8_expr(context, rhs, j, depth)


def _c8_option(context: _Context, e: str, j: int, depth: int) -> str:
    """The value inside `Some(..)`/`Ok(..)` of the option-returning expression `e`."""
    e = re.sub(r"\.(?:ok|cloned|as_deref)\(\)\s*$", "", e.strip())
    return _c8_expr(context, e, j, depth)


def _c8_dominates(context: _Context, j: int, k: int) -> bool:
    """Line j (a statement or an `if` whose body ends before k) is on every path to line k in the same function:
    top level of the function or of the innermost loop, or the same block by indentation (multi-line loop headers
    included)."""
    if not _after_if(context, j, k):
        return False
    if _at_top(context, j, k) or _at_loop_top(context, j, k):
        return True
    start_index, _, own = _scope(context, k)
    return own and start_index < j < k and _dominates(context, j, k) and _scope(context, j)[:2] == _scope(context, k)[:2]


def _c8_output(context: _Context, g: int, k: int) -> bool:
    """The `if` at g always leaves: return/raise/throw..., or `continue` in the loop that encloses line k."""
    if _output(context, g):
        return True
    if not _at_loop_top(context, g, k):
        return False
    body = _body_in_line(_without_texts(context.code[g]), context.language == "python")
    text = (body or "").strip().strip("{}").strip().rstrip(";").strip()
    if not text:
        end = _if_end(context, g)
        text = " ".join(_without_texts(context.code[x]).strip() for x in range(g + 1, end + 1)).strip().strip("{}")
        text = text.strip().rstrip(";").strip()
    return text == "continue"


def _c8_guards(context: _Context, name: str, k: int, last_assignment: int | None) -> str:
    """Strongest kind proven for `name` at line k by a dominating `if` that always exits, after its last binding:
    "caminho" (containment), "comp" (single-component checks), "pontos" (rejects "", "." and "..") or ""."""
    start_index, _, own = _scope(context, k)
    if not own:
        return ""
    code, finding = context.code, ""
    for g in range(k - 1, (last_assignment if last_assignment is not None else start_index), -1):
        if not _IF_SIMPLE.match(code[g]) or not _c8_dominates(context, g, k):
            continue
        if not _c8_output(context, g, k):
            continue
        if _lens_guard(context, name, g, last_assignment):
            return "caminho"
        kind = _c8_condition(context, name, g, last_assignment)
        if kind in ("caminho", "comp"):
            return kind
        finding = finding or kind
    return finding


def _c8_condition(context: _Context, name: str, g: int, last_assignment: int | None) -> str:
    """Kind proven for `name` when the condition of the `if` at g is false (extra disjuncts only narrow)."""
    condition = _condition(context, g)
    if condition is None:
        return ""
    lang = context.language
    condition = condition.strip()
    while condition.startswith("(") and _c8_closes(_blind(condition), 0) == len(condition):
        condition = condition[1:-1].strip()
    parts = _disjoint(condition, lang)
    if not parts or any(_ASSIGNS_IN.search(_without_texts(p).replace("!==", "").replace("!=", "").replace("===", "")
                                            .replace("==", "").replace(">=", "").replace("<=", "")) for p in parts):
        return ""
    if any(_CONJUNCTION.search(_without_texts(p)) for p in parts) and len(parts) == 1:
        return ""
    if _c8_rel_go(context, name, parts, g, last_assignment):
        return "caminho"
    if _c8_commonpath(context, name, parts, last_assignment):
        return "caminho"
    n = re.escape(name)
    rejects = set()
    for p in parts:
        p = p.strip()
        if _c8_regex_guard(context, name, p):
            return "comp"
        if _c8_normal_guard(context, name, p, g, last_assignment):
            return "comp"
        if lang == "go" and re.fullmatch(r"!\s*filepath\.IsLocal\(\s*" + n + r"\s*\)", p):
            return "comp"
        target = r"(?:" + n + r")"
        text = r"(?:\"(?P<a>[^\"\n]*)\"|'(?P<b>[^'\n]*)'|(?P<c>std::path::MAIN_SEPARATOR|File\.separator|path\.sep|os\.sep))"
        m = (re.fullmatch(target + r"(?:\.to_string_lossy\(\))?\.(?:contains|includes|indexOf|find)\(\s*" + text
                          + r"\s*\)(?:\s*(?:>=\s*0|!==?\s*-1|\.is_some\(\)))?", p)
             or re.fullmatch(text + r"\s+in\s+" + target, p)
             or re.fullmatch(r"strings\.Contains(?:Rune|Any)?\(\s*" + target + r"\s*,\s*" + text + r"\s*\)", p))
        if m:
            x = m.group("a") if m.group("a") is not None else m.group("b") if m.group("b") is not None else "/"
            x = x.replace("\\\\", "\\")
            if ".." in x:
                rejects.add("..")
            if "/" in x:
                rejects.add("/")
            if "\\" in x:
                rejects.add("\\")
            continue
        m = re.fullmatch(target + r"\s+in\s+[\[({](?P<l>[^\])}\n]*)[\])}]", p) if lang == "python" else None
        if m:
            items = {_c8_literal(x.strip()) for x in m.group("l").split(",") if x.strip()}
            if {"..", "."} <= items and "" in items:
                rejects.add("pontos")
            continue
        if re.fullmatch(r"(?:not\s+|!\s*)" + target, p):
            rejects.add("vazio")
    if {"..", "/"} <= rejects and ("\\" in rejects or _c8_clean(context, name, last_assignment)):
        return "comp"
    return "pontos" if "pontos" in rejects else ""


def _c8_clean(context: _Context, name: str, last_assignment: int | None) -> bool:
    """Java: the value is bound from `StringUtils.cleanPath(..)` (it turns "\\" into "/"), so rejecting "/" covers
    "\\" too."""
    return last_assignment is not None and context.language == "java" and re.search(
        r"\b" + re.escape(name) + r"\s*=\s*(?:org\.springframework\.util\.)?StringUtils\.cleanPath\(",
        context.logical[last_assignment][0]) is not None


def _c8_rel_go(context: _Context, name: str, parts: list[str], g: int, last_assignment: int | None) -> bool:
    """P2b: `rel, err := filepath.Rel(B, v)` after v's last binding (a Join/Clean), B trusted, and the exit condition
    holds `err != nil` plus `rel == ".."` with `HasPrefix(rel, ".."+sep)` (or "../"), or `HasPrefix(rel, "..")`, or
    `!filepath.IsLocal(rel)`."""
    if context.language != "go" or last_assignment is None or not re.search(r"filepath\.(?:Join|Clean|Abs)\(",
                                                                      context.logical[last_assignment][0]):
        return False
    start_index, _, _ = _scope(context, g)
    for j in range(g - 1, last_assignment, -1):
        m = re.match(r"\s*(?P<r>\w+)\s*,\s*(?P<e>\w+)\s*:?=\s*filepath\.Rel\(\s*(?P<b>[\w.]+)\s*,\s*" + re.escape(name)
                     + r"\s*\)\s*;?\s*$", context.code[j])
        if not m:
            continue
        if not _at_top(context, j, g) and not _at_loop_top(context, j, g):
            return False
        r, e = re.escape(m.group("r")), re.escape(m.group("e"))
        if any(_reassigns(context.code[x], m.group("r")) or _reassigns(context.code[x], name)
               for x in range(j + 1, g)):
            return False
        if _c8_name(context, m.group("b"), j) not in ("base", "caminho"):
            return False
        txt = [re.sub(r"\s+", "", p) for p in parts]
        error = any(re.fullmatch(e + r"!=nil", p) for p in txt)
        equal = any(re.fullmatch(r + r'==\"\.\."|\"\.\."==' + r, p) for p in txt)
        sep = any(re.fullmatch(r"strings\.HasPrefix\(" + r + r',\"\.\."\+string\((?:filepath\.Separator|os\.PathSeparator)\)\)', p)
                  or re.fullmatch(r"strings\.HasPrefix\(" + r + r',\"\.\./\"\)', p) for p in txt)
        dots = any(re.fullmatch(r"strings\.HasPrefix\(" + r + r',\"\.\."\)', p) for p in txt)
        local = any(re.fullmatch(r"!filepath\.IsLocal\(" + r + r"\)", p) for p in txt)
        return (error and ((equal and sep) or dots)) or local
    return False


def _c8_commonpath(context: _Context, name: str, parts: list[str], last_assignment: int | None) -> bool:
    """Python `os.path.commonpath([B, v]) != B` with v normalized and B a trusted, normalized base (a local too)."""
    if context.language != "python" or last_assignment is None or not _normalized(context, last_assignment):
        return False
    v = re.escape(name)
    for p in parts:
        m = re.fullmatch(r"os\.path\.commonpath\(\s*[\[(]\s*(?:" + v + r"\s*,\s*(?P<a>[\w.]+)|(?P<b>[\w.]+)\s*,\s*" + v
                         + r")\s*[\])]\s*\)\s*!=\s*(?P<c>[\w.]+)", p.strip())
        if not m:
            continue
        base = m.group("a") or m.group("b")
        if base != m.group("c"):
            continue
        if _c8_name(context, base, last_assignment) in ("base", "caminho") and _c8_base_normalized(context, base, last_assignment):
            return True
    return False


def _c8_base_normalized(context: _Context, base: str, k: int) -> bool:
    """The base is normalized where it is defined: a local bound from a normalization call, a field normalized at
    every definition, or a literal constant without "." / ".." segments."""
    if re.fullmatch(r"(?:self|this|\w+)\.\w+", base):
        return _c8_field(context, base, k) and _c8_field_info(context, base.split(".")[-1])[1]
    if _constant_literal(context, base):
        value = _value_literal(context, base)
        return value is not None and not re.search(r"(?:^|[/\\])\.\.?(?:[/\\]|$)", value)
    start_index, _, own = _scope(context, k)
    j = _last_assignment(context, base, start_index, k + 1) if own else None
    if j is None:
        file = _file_context(context)
        bindings = [x for x, l in enumerate(file.code) if _reassigns(l, base)]
        return len(bindings) == 1 and bool(_NORMALIZES[context.language].search(file.logical[bindings[0]][0])) \
            if context.language in _NORMALIZES else False
    return bool(_NORMALIZES.get(context.language) and _NORMALIZES[context.language].search(context.logical[j][0]))


def _c8_regex_guard(context: _Context, name: str, p: str) -> bool:
    """C4 (path profile): a negated full match of `name` against a literal or constant regex whose language is a
    subset of [A-Za-z0-9_.-] and rejects "", "." and ".."."""
    n, lang = re.escape(name), context.language
    shapes = {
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
    for shape in shapes.get(lang, ()):
        m = re.fullmatch(shape, p.strip())
        if not m:
            continue
        full = lang == "java" or m.groupdict().get("f") == "fullmatch"
        source = _c8_regex_source(context, m.group("r"))
        if source is not None and _c8_profile_path(source[0], source[1], full):
            return True
    return False


def _c8_regex_source(context: _Context, r: str) -> tuple[str, str] | None:
    """(pattern text, flags) of an inline regex literal or of a constant bound once at top level to one."""
    lang = context.language
    m = re.fullmatch(r"/(?P<p>(?:[^/\\\n]|\\.)+)/(?P<f>[a-z]*)", r)
    if m:
        return m.group("p"), m.group("f")
    value = _c8_literal(r[1:] if r[:1] in "rR" and lang == "python" else r)
    if value is not None:
        return (value.replace("\\\\", "\\") if lang == "java" else value), ""
    if not re.fullmatch(r"[A-Za-z_$][\w$]*", r):
        return None
    file = _file_context(context)
    bindings = [j for j, l in enumerate(file.code) if _reassigns(l, r)]
    if len(bindings) != 1 or file._key("funcao", bindings[0])[0] == "funcao":
        return None
    text = _statement(file.lines, bindings[0])
    m = re.search(r"=\s*/(?P<p>(?:[^/\\\n]|\\.)+)/(?P<f>[a-z]*)\s*;?\s*$", text) if lang == "typescript" else None
    if m:
        return m.group("p"), m.group("f")
    m = re.search(r"(?:re\.compile|regexp\.MustCompile|Regex::new|Pattern\.compile)\(\s*(?P<q>[rR]?\"(?:[^\"\\\n]|\\.)*\"|"
                  r"[rR]?'(?:[^'\\\n]|\\.)*'|r#?\"[^\"\n]*\"#?|\x60[^\x60\n]*\x60)\s*(?P<resto>[,)])", text)
    if not m or (m.group("resto") == "," and lang in ("python", "java")):
        return None  # flags (re.M, Pattern.MULTILINE, ...) are not read: fail open
    q = m.group("q")
    if lang == "java":
        return q[1:-1].replace("\\\\", "\\"), ""
    if lang == "go" and q.startswith('"'):
        return q[1:-1].replace("\\\\", "\\"), ""
    return re.sub(r"^[rR]?#?[\"'\x60]|[\"'\x60]#?$", "", q), ""


def _c8_profile_path(pattern: str, flags: str, full: bool) -> bool:
    """C4 path profile: anchored at both ends (no multiline flag), no top-level `|`, no wildcard / negated class /
    broad escape, alphabet within [A-Za-z0-9_.-], and "", "." and ".." all rejected."""
    if "m" in flags or "(?m" in pattern or "(?s" in pattern:
        return False
    body = pattern
    if not full:
        if not (body.startswith(("^", "\\A")) and re.search(r"(?<!\\)(?:\$|\\z|\\Z)$", body)):
            return False
    body = re.sub(r"^(?:\^|\\A)", "", body)
    body = re.sub(r"(?<!\\)(?:\$|\\z|\\Z)$", "", body)
    level, k, class_name = 0, 0, False
    while k < len(body):
        c = body[k]
        if c == "\\":
            esc = body[k + 1:k + 2]
            if esc not in ("d", "w", ".", "-", "_") and not esc.isalnum() or esc in ("s", "S", "W", "D", "p", "P", "b",
                                                                                    "B", "n", "r", "t", "x", "u"):
                if esc not in ("d", "w"):
                    return False
            k += 2
            continue
        if class_name:
            if c == "]":
                class_name = False
            elif c == "^" and body[k - 1] == "[":
                return False
            elif not (c.isascii() and (c.isalnum() or c in "_.-")):
                return False
        elif c == "[":
            class_name = True
        elif c == "(":
            level += 1
            if body[k + 1:k + 3] == "?:":
                k += 3
                continue
            if body[k + 1:k + 2] == "?":
                return False
        elif c == ")":
            level -= 1
        elif c == "|" and level == 0:
            return False
        elif c == ".":
            return False
        elif c in "*+?{},":
            pass
        elif not (c.isascii() and (c.isalnum() or c in "_-")):
            return False
        k += 1
    try:
        compiled = re.compile(body)
    except (re.error, OverflowError, RecursionError):
        return False
    return not any(compiled.fullmatch(x) for x in ("", ".", ".."))


def _c8_normal_guard(context: _Context, name: str, p: str, g: int, last_assignment: int | None) -> bool:
    """Rust: `!v.components().all(|c| matches!(c, Component::Normal(_)))`, or a flag bound once (after v's last
    binding) to that check and negated here; also `v.components().any(|c| matches!(c, ParentDir | RootDir |
    Prefix(_)))` (or its flag) used positively."""
    if context.language != "rust":
        return False
    n = re.escape(name)
    all_items = (r"(?:std::path::)?Component::Normal\(\s*_\s*\)")
    shape_all = n + r"\s*\.\s*components\(\)\s*\.\s*all\(\s*\|\s*(?P<c>\w+)\s*\|\s*matches!\(\s*(?P=c)\s*,\s*" + all_items + r"\s*\)\s*\)"
    shape_any = (n + r"\s*\.\s*components\(\)\s*\.\s*any\(\s*\|\s*(?P<c>\w+)\s*\|\s*matches!\(\s*(?P=c)\s*,\s*(?P<l>[^()]*(?:\([^()]*\)[^()]*)*)\)\s*\)")

    def any_ok(m) -> bool:
        items = {re.sub(r"\s+|std::path::|Component::|\(\s*_\s*\)", "", x) for x in m.group("l").split("|")}
        return {"ParentDir", "RootDir", "Prefix"} <= items

    p = p.strip()
    if re.fullmatch(r"!\s*" + shape_all, p):
        return True
    m = re.fullmatch(shape_any, p)
    if m and any_ok(m):
        return True
    flag = re.fullmatch(r"(?P<neg>!\s*)?(?P<f>[a-z_]\w*)", p)
    if not flag:
        return False
    start_index, _, _ = _scope(context, g)
    for j in range(g - 1, (last_assignment if last_assignment is not None else start_index), -1):
        if not _reassigns(context.code[j], flag.group("f")):
            continue
        if not (_at_top(context, j, g) or _at_loop_top(context, j, g)):
            return False
        text = re.sub(r"\s+", " ", context.logical[j][0])
        a = re.fullmatch(r"\s*let\s+" + re.escape(flag.group("f")) + r"\s*(?::\s*bool\s*)?=\s*(?P<e>.+?)\s*;\s*", text)
        if not a:
            return False
        e = a.group("e")
        if flag.group("neg") and re.fullmatch(shape_all, e):
            return True
        m = re.fullmatch(shape_any, e)
        return bool(not flag.group("neg") and m and any_ok(m))
    return False


def _c8_positive(context: _Context, name: str, k: int, last_assignment: int | None) -> bool:
    """P2c: line k lies in the true branch of `if <containment of nome> && X` (no top-level disjunction), after
    nome's last binding, with nome normalized there and a trusted, normalized base."""
    if last_assignment is None or not _normalized(context, last_assignment):
        return False
    code, lang = context.code, context.language
    for g in range(k - 1, last_assignment, -1):
        if not _IF_SIMPLE.match(code[g]) or _indent(code[g]) >= _indent(code[k]):
            continue
        if not _c8_in_true_branch(context, g, k):
            return False
        condition = _condition(context, g)
        if condition is None:
            return False
        cond = condition.strip()
        if len(_disjoint(cond, lang)) != 1:
            return False
        for part in re.split(r"&&|\band\b", cond):
            part = part.strip()
            m = re.fullmatch(re.escape(name) + r"\.(?:starts_with|startsWith|startswith|is_relative_to)\(\s*&?(?P<b>[\w.]+)"
                             r"(?P<s>\s*\+\s*(?:path\.sep|os\.sep|File\.separator|[\"']/[\"']))?\s*\)", part)
            if not m:
                continue
            textual = lang in ("typescript", "go") or (lang == "python" and "startswith" in part) or (
                lang == "java" and ".getCanonicalPath()" in context.logical[last_assignment][0])
            if textual and not m.group("s"):
                continue
            base = m.group("b")
            if _c8_name(context, base, g) in ("base", "caminho") and _c8_base_normalized(context, base, g):
                return True
        return False
    return False


def _c8_in_true_branch(context: _Context, g: int, k: int) -> bool:
    """Line k (k > g) is inside the true branch of the `if` at line g."""
    code = context.code
    if context.language == "python":
        for x in range(g + 1, k + 1):
            if code[x].strip() and _indent(code[x]) <= _indent(code[g]):
                return False
        return True
    level, opened = 0, False
    for x in range(g, k):
        for c in _without_texts(code[x]):
            if c == "{":
                level += 1
                opened = True
            elif c == "}":
                level -= 1
                if opened and level == 0:
                    return False
    return opened and level > 0


def _c8_helper(context: _Context, name: str, k: int, depth: int) -> str:
    """C16: a call to a helper defined once in the analysed files of the language: "caminho" when every return of
    its body is a failure (None/null/nil/Err/empty with an error) or a value whose kind there is base/caminho/comp."""
    project_index, lang = context.index, context.language
    key = ("c8_ajudante", lang, name)
    if key in project_index._summaries:
        return project_index._summaries[key]
    project_index._summaries[key] = ""
    definitions = []
    for c in sorted(project_index.with_word(name)):
        if project_index.files[c][0] == lang:
            definitions += [(c, a, b) for n, a, b in project_index.functions(c) if n == name]
    if len(definitions) != 1:
        return ""
    c, start_index, end = definitions[0]
    target = _c8_context_of(context, c)
    returns = _returns(lang, target.code[start_index:end + 1])
    if not returns:
        return ""
    types = []
    for j, _, blind in returns:
        e = _c8_return(target, start_index + j, blind)
        if e is None:
            return ""  # integration: a failure return must be excluded at the call site; G-A (`_ga_helper`) judges that
        types.append(_c8_expr(target, e, start_index + j, depth))
    result = "caminho" if types and all(t in _C8_SAFE for t in types) else ""
    project_index._summaries[key] = result
    return result


def _c8_return(context: _Context, j: int, blind: str) -> str | None:
    """The returned value at line j, or None for a failure return."""
    m = re.search(r"\breturn\b(?P<e>[^;\n}]*)", context.lines[j])
    e = (m.group("e") if m else context.lines[j]).strip().rstrip(";").strip()
    parts = _arguments("(" + e + ")") if "," in _blind(e) else [e]
    if len(parts) > 1:  # Go (value, err): a failure unless the error is nil
        if parts[-1].strip() != "nil":
            return None
        e = parts[0].strip()
    if re.fullmatch(r"None|null|nil|undefined|false|False|\"\"|Err\(.*\)|Optional\.empty\(\)|", e):
        return None
    m = re.fullmatch(r"(?:Some|Ok|Optional\.of)\((?P<v>.*)\)", e)
    return m.group("v") if m else e


def _c8_context_of(context: _Context, path: str) -> _Context:
    """Whole-file context of another analysed file (cached in the index)."""
    if path == context.path:
        return _file_context(context)
    project_index = context.index
    key = ("arquivo_ctx", path, context.lens.id)
    if key not in project_index._summaries:
        lines = project_index.files[path][1]
        project_index.spend(len(lines) // 8 + 1)
        project_index._summaries[key] = _Context(project_index.files[path][0], lines, [_logic(lines, i) for i in range(len(lines))],
                                        "\n".join(lines), context.lens, project_index, project_index.code(path), path)
    return project_index._summaries[key]


def _c8_construction_guarded(context: _Context, i: int) -> bool:
    """C12/C14/C15: line i binds T to a pure construction (joins, normalization, name reads; no effect) and, before
    any other use of T, a later statement of the same block proves T: an exit guard, a positive containment branch
    (P2c), or `rel := Rel(B, T)` / a check flag followed by such a guard. The construction line is then credited;
    every effect on T is still judged on its own line."""
    code = context.code
    a = _ASSIGNMENT.match(code[i])
    if not a or re.match(r"\s*(?:for|try|using|while|if)\b", code[i]):
        return False
    t = a.group("t")
    end = context.logical[i][1]
    rhs = _statement(context.lines, i)[a.end():]
    calls = re.findall(r"(?<![\w$])([A-Za-z_]\w*)\s*(?:<[^<>()\n]*>)?\s*!?\s*\(", _blind(rhs))
    if any(c not in _C8_PURE for c in calls):
        return False
    start_index, _, own = _scope(context, i)
    if not own:
        return False
    usage = re.compile(r"(?<![\w$.])" + re.escape(t) + r"(?![\w$])")
    g = end
    while g + 1 < min(len(code), end + 60):
        g += 1
        line = code[g]
        if not line.strip():
            continue
        if _scope(context, g)[:2] != _scope(context, i)[:2] or _indent(line) < _indent(code[i]):
            return False
        if _IF_SIMPLE.match(line) and _indent(line) == _indent(code[i]):
            if _c8_output(context, g, g + 1) and (_lens_guard(context, t, g, i) or _c8_condition(
                    context, t, g, i) in ("caminho", "comp") or (_c8_condition(context, t, g, i) == "pontos"
                                                                    and _c8_expr(context, rhs, i) == "nome")):
                return True
            body = next((x for x in range(g + 1, min(len(code), g + 40)) if code[x].strip()), None)
            return body is not None and usage.search(_without_texts(code[body])) is not None \
                and _c8_positive(context, t, body, i)
        if not usage.search(_without_texts(line)):
            continue
        if _reassigns(line, t):
            return False
        # a check binding: T appears only as a receiver or as an argument of a check call
        b = _ASSIGNMENT.match(line)
        stripped = _blind(context.logical[g][0])
        if not b or any(p.search(context.logical[g][0]) for p in dict(context.lens.sinks).get(context.language, ())):
            return False
        names = re.findall(r"(?<![\w$])(?<!::)([a-z_]\w*|[A-Z]\w*(?=\s*\())\s*!?\s*\(", stripped[b.end():])
        if any(x not in _C8_CHECK and x not in ("matches", "string") and not (
                x[0].isupper() and context.language != "go") for x in names):
            return False
        g = context.logical[g][1]
    return False


def _c8_file(context: _Context, text: str, m: re.Match, i: int) -> bool:
    """C13: an archive reader over a stream is not a path operation when no analysed file of the language
    materializes link entries; an archive opened by path needs a safe path. Per-entry writes and bulk extraction
    calls stay sinks of their own lines."""
    project_index, lang = context.index, context.language
    key = ("c8_ligacoes", lang)
    if key not in project_index._summaries:
        binding = False
        for c, (l, lines) in project_index.files.items():
            if l != lang:
                continue
            project_index.spend(len(lines) // 8 + 1)
            binding = binding or any(_C8_BINDING.search(x) for x in project_index.code(c))
        project_index._summaries[key] = binding
    if project_index._summaries[key]:
        return False
    if _C8_READER.match(text, m.start()) or _C8_READER.search(text[m.start():m.end() + 1]):
        return True
    opens = text.find("(", m.start())
    args = _c8_args(text, opens) if opens >= 0 else []
    if not args:
        return False
    first = args[0].strip()
    if lang == "python" and re.match(r"fileobj\s*=", first):
        return True
    if lang == "python" and re.fullmatch(r"[a-z_]\w*", first):
        start_index, _, own = _scope(context, i)
        j = _last_assignment(context, first, start_index, i) if own else None
        if j is not None and _at_top(context, j, i):
            b = _ASSIGNMENT.match(context.logical[j][0])
            if b and b.group("t") == first and _C8_UPLOAD_PY.match(context.logical[j][0][b.end():]):
                return True
    return _c8_expr(context, first, i) in ("base", "caminho")


def _c8_upload(context: _Context, i: int) -> bool:
    """P12/C15 (Go): `fh, err := c.FormFile(..)` (or `f, fh, err := r.FormFile(..)`) where the header is only
    opened or sized in its function: the client file name is never read and the upload is never saved by name."""
    line = context.logical[i][0]
    m = re.match(r"\s*(?P<a>\w+)\s*,\s*(?P<b>\w+)(?:\s*,\s*(?P<c>\w+))?\s*:?=\s*(?:\w+\.)+FormFile\(\s*\"[^\"]*\"\s*\)\s*;?\s*$",
                 line)
    if not m:
        return False
    header = m.group("b") if m.group("c") else m.group("a")
    if header == "_":
        return True
    start_index, end, own = _scope(context, i)
    if not own:
        return False
    usage = re.compile(r"(?<![\w$.])" + re.escape(header) + r"(?![\w$])")
    allowed = re.compile(r"(?<![\w$.])" + re.escape(header) + r"\s*\.\s*(?:Open\(\)|Size\b|Header\b)")
    for j in range(i + 1, end + 1):
        stripped = _without_texts(context.code[j])
        if len(usage.findall(stripped)) != len(allowed.findall(stripped)):
            return False
    return True


_C8_ONLY_NAME = re.compile(r"(?:Path::new|PathBuf::from)\(\s*&?[\w.]+\s*\)\s*\.\s*(?:file_name|extension|file_stem)\(\)")


def _c8_match(context: _Context, text: str, m: re.Match, i: int) -> bool:
    """One sink match on the statement is accounted for by a cycle-8 rule."""
    lang = context.language
    snippet = text[m.start():]
    window = text[m.start():m.end() + 1]
    if _C8_READER.search(window) or _C8_OPENS_FILE.search(window):
        return _c8_file(context, text, m, i)
    if lang == "go" and re.match(r"\.FormFile\(", snippet):
        return _c8_upload(context, i)
    if lang == "rust" and _C8_ONLY_NAME.match(text, m.start()):
        return True  # C15: the path is only read for its last component, never opened
    if lang == "typescript" and re.match(r"res\.(?:sendFile|download)\(", snippet):
        return _c8_send_ts(context, text, m.start(), i)
    blind = _blind(text)
    if re.match(r"\.\s*(?:join|resolve)\(", snippet):
        start = _c8_receiver(text, m.start())
        receiver = text[start:m.start()].strip()
        if _c8_url(context, receiver, i):
            return True  # P8: URL resolution, judged by the ssrf lens
        end = _c8_closes(blind, m.start() + snippet.find("("))
        return _c8_expr(context, text[start:end], i) in _C8_SAFE
    if snippet.startswith("."):
        return False  # any other method sink (extractall, unpack, save with the client name, ...) stays
    if lang == "python" and re.search(r"\s/\s|\)\s*/", window):
        return _c8_pathlib(context, text, m, i)
    opens = text.find("(", m.start())
    if opens < 0 or not re.fullmatch(r"(?:new\s+)?[\w.:$]+\s*", text[m.start():opens]):
        return False
    name = re.sub(r"\s+", " ", text[m.start():opens].strip())
    end = _c8_closes(blind, opens)
    if _c8_expr(context, text[m.start():end], i) in _C8_SAFE:
        return True
    args = _c8_args(text, opens)
    roles = _c8_roles(context, name, args)
    return roles is not None and all(_c8_expr(context, args[p], i) in _C8_SAFE for p in roles)


def _c8_roles(context: _Context, name: str, args: list[str]) -> tuple[int, ...] | None:
    """Positions of the path arguments of an effect call (None: not a known effect call)."""
    if not args:
        return None
    short = re.split(r"\.|::", name)[-1]
    if re.fullmatch(r"(?:shutil\.(?:copy\w*|move)|os\.(?:rename|replace|symlink|link|Rename|Symlink|Link)|"
                    r"(?:std::)?(?:tokio::)?(?:os::unix::)?fs::(?:copy|rename|hard_link|symlink)|fs\.(?:promises\.)?(?:copyFile|rename|symlink|link)"
                    r"(?:Sync)?|Files\.move)", name) or name in ("copyFile", "rename", "copyFileSync", "renameSync"):
        return (0, 1) if len(args) >= 2 else None
    if name == "Files.copy":
        if len(args) >= 2 and context.language == "java" and re.fullmatch(
                r"\s*[a-z_]\w*(?:\.[a-z_]\w*)*\.(?:getInputStream|openStream)\(\s*\)\s*", args[0]):
            return (1,)  # Files.copy(InputStream, Path): only the target is a path
        return (1,) if len(args) >= 2 and re.fullmatch(r"\s*[a-z_]\w*\s*", args[0]) and context.language == "java" \
            and _c8_flow_java(context, args[0].strip()) else (0, 1) if len(args) >= 2 else None
    if name == "http.ServeFile":
        return (2,) if len(args) == 3 else None
    if short in ("join", "Join", "resolve", "get", "of", "File", "Path", "new", "from"):
        return None
    return (0,)


def _c8_flow_java(context: _Context, name: str) -> bool:
    return any(re.search(r"\b\w*(?:InputStream|Reader)\s+" + re.escape(name) + r"\b", l) for l in context.code)


def _c8_pathlib(context: _Context, text: str, m: re.Match, i: int) -> bool:
    """Python pathlib `A / b` sink match: the division expression around the match."""
    if context.language != "python":
        return False
    blind = _blind(text)
    end = m.end()
    while end < len(blind) and (blind[end].isalnum() or blind[end] in "_."):
        end += 1
    start = m.start()
    while start > 0 and (blind[start - 1].isalnum() or blind[start - 1] in "_."):
        start -= 1
    return _c8_expr(context, text[start:end], i) in _C8_SAFE


def _c8_url(context: _Context, receiver: str, i: int) -> bool:
    """P8: the receiver is a URL value (bound from Url::parse/Url::join/url.Parse/new URL/URI.create)."""
    url = r"(?:Url::parse|Url::join|url::Url::parse|reqwest::Url::parse|url\.Parse|new\s+URL|URI\.create|new\s+URI)\("
    if re.match(r"\s*" + url, receiver):
        return True
    if not re.fullmatch(r"[a-z_]\w*", receiver):
        return False
    start_index, _, own = _scope(context, i)
    j = _last_assignment(context, receiver, start_index, i) if own else None
    if j is None or not (_at_top(context, j, i) or _at_loop_top(context, j, i)):
        return False
    a = _ASSIGNMENT.match(context.logical[j][0])
    if not a or a.group("t") != receiver:
        return False
    rhs = context.logical[j][0][a.end():]
    return re.match(r"\s*(?:" + url + r"|[a-z_]\w*\.join\()", rhs) is not None and (
        re.match(r"\s*" + url, rhs) is not None or _c8_url(context, re.match(r"\s*([a-z_]\w*)", rhs).group(1), j))


def _c8_send_ts(context: _Context, text: str, start: int, i: int) -> bool:
    """P3/weak-credit fix: `res.sendFile(p, { root: R, .. })` (or download with options.root) is safe whatever p is
    when R is a trusted base other than "/"; otherwise the path argument itself must be safe."""
    opens = text.find("(", start)
    args = _c8_args(text, opens)
    if not args:
        return False
    for a in args[1:]:
        r = re.search(r"(?:^|[{,])\s*root\s*:\s*(?P<r>[^,{}]+?)\s*(?:,|\})", a)
        if r:
            root = r.group("r").strip()
            value = _c8_literal(root)
            if value is None and re.fullmatch(r"[A-Za-z_$][\w$]*", root) and _c8_base_name(context, root, i):
                value = _value_literal(context, root) or ("x" if _c8_const_ts(context, root) else None)
            return value is not None and value.strip() not in ("", "/", "\\") and not re.fullmatch(r"[A-Za-z]:[/\\]?", value)
    return _c8_expr(context, args[0], i) in _C8_SAFE


def _c8_line(sinks, context: _Context, i: int) -> bool:
    """Cycle-8 statement credit for the caminho lens: every sink match on the statement is accounted for."""
    if not _c8_active(context):
        return False

    def calculate() -> bool:
        context.index.spend(NEUTRALIZATION_COST)
        if _c8_construction_guarded(context, i):
            return True
        text = context.logical[i][0]
        if context.language == "typescript":
            text = _ARROW_HEADER.sub(lambda m: " " * len(m.group(0)), text)
        blind = _blind(text)
        findings = [m for p in sinks for m in p.finditer(blind)]
        return bool(findings) and all(_c8_match(context, text, m, i) for m in findings)
    return bool(_c8_memo(context, ("c8_linha", i), calculate))


def _c8_derived_ok(context: _Context, n: Neutralizer, derived: str, i: int) -> bool:
    """C11a: in the caminho lens a name DERIVED from the sink's value credits it only through a guard on that name
    (a containment check of `t = realpath(join(B, v))` speaks for v); a sanitizer binding (`f = secure_filename(v)`)
    credits only its result, never its argument."""
    if context.lens is None or context.lens.id != "caminho":
        return True
    return any(_is_guard(a) and _alternative_ok(context, a, derived, n.scope, i)
               for c in n.controls for a in _alternatives(c) if VARIABLE_MARKER in a)


_C8_PRESERVES = frozenset("lower upper toLowerCase toUpperCase to_ascii_lowercase to_lowercase ToLower Clean uuid4 hex "
                         "NewString New new_v4 randomUUID str String format Sprintf to_string toString to_owned clone "
                         "Base basename secure_filename join Join resolve normalize realpath abspath normpath canonicalize "
                         "Abs EvalSymlinks dirname Dir parent toPath Path PathBuf from new get of File ok unwrap expect "
                         "as_path to_path_buf".split())


def _c8_origins_ok(context: _Context, value: str, i: int) -> bool:
    """C11b: in the caminho lens the value's last binding passes the checked origin through containment-preserving
    operations only: a decoder or any other call between the guard and the sink breaks the credit."""
    if context.lens is None or context.lens.id != "caminho":
        return True
    start_index, _, own = _scope(context, i)
    k = _last_assignment(context, value, start_index, i) if own else None
    if k is None:
        return True
    a = _ASSIGNMENT.match(context.logical[k][0])
    if not a or a.group("t") != value:
        return False
    calls = re.findall(r"(?<![\w$])([A-Za-z_]\w*)\s*!?\s*\(", _blind(context.logical[k][0][a.end():]))
    return all(c in _C8_PRESERVES for c in calls)


# ----------------------------------------------------------------------------------------------------------------
# Cycle 8 G-A / G-C (all names `_ga_`). G-A: a sink argument bound from a call of a helper defined in the analysed
# files is credited when every value the helper hands back is either null-like (excluded at the call site: guard
# with exit, Rust `?` / `Some(p) =>` arm / `if let`, Java `orElseThrow`) or a value the lens's own inline guards
# credit when that return is judged as a synthetic sink of the lens in the helper's file. G-C: framework file APIs
# that confine a name to a directory (werkzeug/Django safe_join, Go os.OpenInRoot / http.Dir) with a trusted root.
# Hooks (outside this block): `_protected.own` (G-A) and `_via_helper` (G-C).

_GA_LENSES = frozenset(("caminho", "ssrf_xxe_redirect", "injecao"))
_GA_SINK = {  # the synthetic sink a returned value is judged as (the lens's own guards decide)
    "caminho": {"python": "open(@)", "typescript": "fs.readFileSync(@);", "go": "os.Open(@)",
                "rust": "std::fs::read(@);", "java": "Files.readAllBytes(@);"},
    "ssrf_xxe_redirect": {"python": "requests.get(@)", "typescript": "fetch(@);", "go": "http.Get(@)",
                          "rust": "reqwest::get(@);", "java": "new URL(@).openStream();"},
}
_GA_NULL = re.compile(r"\s*(?:None|null|undefined|nil|Option::None|\"\"|''|Optional\.empty\(\)|Err\(.*\))\s*;?\s*")
_GA_WRAPPER = re.compile(r"\s*(?P<w>Some|Ok|Optional\.of|Optional\.ofNullable)\(\s*(?P<v>.*?)\s*\)\s*;?\s*")
_GA_ERROR_GO = re.compile(r"\s*(?:errors\.New\(.*\)|fmt\.Errorf\(.*\)|Err[A-Z]\w*|&?[A-Z]\w*Error\{.*\})\s*")
_GA_CALL = (r"(?P<aw>await\s+|try\s+)?(?P<q>(?:(?:self|this)\.|[A-Za-z_]\w*(?:\.|::))?)(?P<f>[A-Za-z_]\w*)\s*\(")
_GA_ASSIGN = re.compile(r"^\s*(?:(?:let|const|var|final|val)\s+)?(?:mut\s+)?(?:[A-Z][\w.]*(?:<[\w<>, ?.]*>)?(?:\[\])?\s+)?"
                       r"(?P<x>[A-Za-z_$][\w$]*)(?:\s*,\s*(?P<e>[A-Za-z_]\w*))?\s*(?::\s*[^=\n]{1,80}?)?\s*:?=\s*"
                       + _GA_CALL)
_GA_REST = {  # what may follow the helper call in the binding statement, and the exclusion it gives
    "propagado": re.compile(r"\s*(?:\.ok_or(?:_else)?\([^\n]*\)\s*)?\?\s*;\s*$|\s*\.orElseThrow\([^\n]*\)\s*;\s*$"),
    "simples": re.compile(r"\s*;?\s*$"),
}
_GA_ROOT_API = {  # G-C: framework calls confining their name argument to their (first) directory argument
    "go": re.compile(r"(?<![\w.])(?:os\.OpenInRoot|http\.Dir)\("),
}


def _ga_memo(index) -> dict:
    return vars(index).setdefault("_ga_memo", {})


def _ga_definition(context: _Context, name: str, q: str, k: int):
    """(file, first line, last line) of the single analysed definition the call at line k resolves to (the same
    resolution as `_Index.summary`; Go: also a plain function of the same package directory), else None."""
    project_index, language, path = context.index, context.language, context.path
    candidates = [d for d in project_index.defs(language, name) if d[0] == path or not _TEST.search(d[0])]
    q = q.strip()
    q = q[:-2] if q.endswith("::") else q[:-1] if q.endswith(".") else q
    own, code = project_index.classes(path, k), project_index.code(path)
    if q in ("self", "this"):
        selected = [d for d in candidates if d[0] == path and own and project_index.classes(d[0], d[1])[:1] == own[:1]]
    elif not q:
        selected = [d for d in candidates if d[0] == path and
                      (not project_index.classes(d[0], d[1]) or project_index.classes(d[0], d[1])[0] in own)]
        if not selected and not any(d[0] == path for d in candidates):
            if language == "go":
                selected = [d for d in candidates if posixpath.dirname(d[0]) == posixpath.dirname(path)
                              and not re.match(r"\s*func\s*\(", project_index.code(d[0])[d[1]])]
            else:
                module = _imported_module(language, code, name, False)
                selected = [d for d in candidates if module and _matches_module(path, d[0], module, language)
                              and not project_index.classes(d[0], d[1])]
    elif re.fullmatch(r"[A-Za-z_]\w*", q) and language in ("python", "typescript", "rust"):
        module = _imported_module(language, code, q, True)
        selected = [d for d in candidates if not project_index.classes(d[0], d[1]) and module
                      and _matches_module(path, d[0], module, language)]
    else:
        selected = []
    if len(selected) != 1:
        return None
    c, start_index, _, body = selected[0]
    if any(start_index <= x <= start_index + len(body) for x in getattr(project_index.code(c), "uncertain", ())):
        return None
    return c, start_index, start_index + len(body) - 1


def _ga_shadowed(context: _Context, name: str, c: str, start_index: int) -> bool:
    """The helper name is rebound in the caller's file or the helper's file (any binding but its definition)."""
    project_index = context.index
    memo, key = _ga_memo(project_index), ("sombreado", context.lens.id, context.path, name, c, start_index)
    if key not in memo:
        memo[key] = _ga_shadowed_in(context, name, c, start_index)
    return memo[key]


def _ga_shadowed_in(context: _Context, name: str, c: str, start_index: int) -> bool:
    project_index = context.index
    for file in dict.fromkeys((context.path, c)):
        code = project_index.code(file)
        project_index.spend(len(code) // 8 + 1)
        if name in _parameter_identifiers(_ga_file(context, file)):
            return True
        if any(_reassigns(line, name) for j, line in enumerate(code) if not (file == c and j == start_index)):
            return True
    return False


def _ga_outputs(language: str, code: list[str], start_index: int, end: int):
    """[(line, kind, start, end, value)] of every way the helper body hands a value back: kind 'nulo' (null-like),
    'erro' (a Go error result), 'valor' (`value` at columns start..end of the line, to be judged). Python/TS falling
    off the end is a 'nulo'. None when some exit cannot be parsed (fail closed)."""
    outputs = []
    for j in range(start_index + 1, end + 1):
        stripped = _without_texts(code[j])
        if re.search(r"\byield\b", stripped) or (language == "python" and re.match(r"\s*(?:async\s+)?def\s", stripped)):
            return None
        findings = list(_RETURN_IN.finditer(stripped))
        if len(findings) != len(re.findall(r"\breturn\b", stripped)):
            return None
        for m in findings:
            expr = m.group("e").strip()
            end_e = m.end("e")
            if language != "python" and stripped[end_e:end_e + 1] == ";":
                end_e += 1
            if _balance(expr) != 0 or (language != "python" and stripped[m.end("e"):m.end("e") + 1] not in (";", "}", "")):
                return None
            outputs.append(_ga_classifies(language, code, j, stripped.index("return", m.start()), end_e, expr))
        if language == "rust":
            text = stripped.strip()
            if re.search(r"\bbreak\s+[^\s;']", text):
                return None
            if "=>" in text:
                arm = text.split("=>", 1)[1].strip().rstrip(",").strip()
                if not (arm.endswith("{") or arm.startswith("return") or _GA_NULL.fullmatch(arm)
                        or arm.endswith(";")):
                    return None
                continue
            if (not text or j == start_index or text.endswith((";", "{", ",", "(", "[", "&&", "||", "+", "=", "-", "*", "|"))
                    or text == "}" or text.startswith("return")):
                continue
            if text.endswith(("}", ")", "]")) and re.fullmatch(r"[)\]}]+", text):
                return None
            if text.endswith("}"):
                return None
            start = len(stripped) - len(stripped.lstrip())
            outputs.append(_ga_classifies(language, code, j, start, start + len(text), text))
    if any(s is None for s in outputs):
        return None
    if language in ("python", "typescript"):
        base = next((_indent(l) for l in code[start_index + 1:end + 1] if l.strip() and l.strip() not in ("{", "}")), None)
        last_assignment = next((l for l in reversed(code[start_index + 1:end + 1]) if l.strip() and l.strip() not in ("}", "};")), "")
        if base is None or _indent(last_assignment) != base or not re.match(r"\s*(?:return\b|raise\b|throw\b)", last_assignment):
            outputs.append((end, "nulo", 0, 0, ""))
    return outputs


def _ga_classifies(language: str, code: list[str], j: int, a: int, b: int, expr: str):
    expr = expr.strip().rstrip(";").strip()
    if expr.startswith("return"):
        expr = expr[len("return"):].strip()
    if language == "go":
        parts = [x.strip() for x in _arguments("(" + expr + ")")] if expr else []
        if len(parts) == 2:
            if parts[1] == "nil":
                expr = parts[0]
            elif _GA_ERROR_GO.fullmatch(parts[1]) or (parts[1] == "err" and re.search(
                    r"\bif\b[^{\n]*\berr\s*!=\s*nil\s*\{\s*$", next((_without_texts(code[t]) for t in range(j - 1, -1, -1)
                                                                    if code[t].strip()), ""))):
                return (j, "erro", a, b, "")
            else:
                return None
        elif len(parts) != 1:
            return None
    if not expr or _GA_NULL.fullmatch(expr):
        return (j, "nulo", a, b, "")
    wrapper = _GA_WRAPPER.fullmatch(expr)
    if wrapper:
        expr = wrapper.group("v")
        if not expr or _GA_NULL.fullmatch(expr) or _GA_WRAPPER.fullmatch(expr):
            return None
    return (j, "valor", a, b, expr)


def _ga_verdict(context: _Context, c: str, start_index: int, end: int):
    """(credited, may hand back a null, may hand back a Go error) for the helper at c[ini..fim]; memoized per
    selection (recursive calls of a helper under evaluation get no credit)."""
    project_index, lens_ = context.index, context.lens
    memo, key = _ga_memo(project_index), ("veredito", lens_.id, c, start_index)
    if key in memo:
        return memo[key]
    memo[key] = (False, True, True)
    language, lines = project_index.files[c]
    code = project_index.code(c)
    outputs = _ga_outputs(language, code, start_index, end)
    values = [s for s in outputs or () if s[1] == "valor"]
    ok = bool(values) and all(_ga_return_ok(context, c, j, a, b, v) for j, _, a, b, v in values)
    if ok and lens_.id == "caminho":
        ok = _ga_bases_ok(context, c, start_index, end)
    result = (ok, any(s[1] == "nulo" for s in outputs or ()), any(s[1] == "erro" for s in outputs or ()))
    memo[key] = result
    return result


class _GaContext(_Context):
    """Synthetic helper view: a check on a value derived from the returned one never credits the returned value."""

    def aliases(self, value: str, i: int) -> tuple[tuple[str, ...], tuple[str, ...]]:
        return (), super().aliases(value, i)[1]


def _ga_return_ok(context: _Context, c: str, j: int, a: int, b: int, value: str) -> bool:
    """The helper's file with this return replaced by the lens's synthetic sink of `value`: the lens's own inline
    guards (dominating checks with exit, containment, allowlists) credit that sink."""
    project_index, lens_ = context.index, context.lens
    language, lines = project_index.files[c]
    model = _GA_SINK.get(lens_.id, {}).get(language)
    if model is None:
        return False
    reversed_value = _ga_reversed(language, lines, project_index.code(c), j, a, b, model.replace("@", value))
    if reversed_value is not None:
        new, j = reversed_value
    else:
        new = list(lines)
        new[j] = lines[j][:a] + model.replace("@", value) + lines[j][b:]
    text = "\n".join(new)
    project_index.spend(len(text) // 8 + 1 + len(new))
    logical = [_logic(new, k) for k in range(len(new))]
    sinks = _sink_patterns(lens_, language, text)
    if not any(p.search(new[j]) or p.search(logical[j][0]) for p in sinks):
        return False
    synthetic = _GaContext(language, new, logical, text, lens_, project_index, _without_blocks(language, new), c)
    neutral = dict(lens_.neutralizers).get(language, ())
    return _neutralized_statement(neutral, sinks, synthetic, j) or _location_target(synthetic, j)


def _ga_binding(context: _Context, x: str, j: int):
    """How `x` (used at line j) is bound from a helper call: (line, qualifier, name, await, exclusion kind, error
    name) with kind 'propagado' (Rust `?`, `.ok_or(..)?`, Java `.orElseThrow(..)`), 'braco' (`Some(x) =>` arm or
    `if let Some(x) =` block) or 'simples' (a top-level assignment dominating j); None otherwise."""
    code = context.code
    start_index, _, own = _scope(context, j)
    if not own:
        return None
    if context.language == "rust":
        arm = _ga_arm(context, x, start_index, j)
        if arm is not None:
            return arm
    k = _last_assignment(context, x, start_index, j)
    if k is None or not _at_top(context, k, j):
        return None
    text = code[k]
    m = _GA_ASSIGN.match(text)
    if not m or m.group("x") != x:
        return None
    end = m.start("f") + _call_end(text[m.start("f"):])
    if end > len(text) or text[end - 1:end] != ")":
        return None
    for kind, rest in _GA_REST.items():
        if rest.match(text[end:]):
            return k, m.group("q"), m.group("f"), bool(m.group("aw")), kind, m.group("e")
    return None


def _ga_arm(context: _Context, x: str, start_index: int, j: int):
    """Rust: line j lies in the `Some(x) =>`/`Ok(x) =>` arm of `match h(..) {` or the block of `if let Some(x) =
    h(..) {`, with `x` not rebound in between."""
    code, v = context.code, re.escape(x)
    indent_j = _indent(code[j])
    for a in range(j, start_index, -1):
        line = code[a]
        if not line.strip():
            continue
        if a < j and _indent(line) >= indent_j:
            continue
        arm = re.match(r"\s*(?:Some|Ok)\(\s*" + v + r"\s*\)\s*=>", line)
        head = re.match(r"\s*(?:\}\s*else\s+)?if\s+let\s+(?:Some|Ok)\(\s*" + v + r"\s*\)\s*=\s*" + _GA_CALL, line)
        if head and a < j:
            end = head.start("f") + _call_end(line[head.start("f"):])
            if not re.match(r"\s*\{\s*$", line[end:]) or any(_reassigns(code[t], x) for t in range(a + 1, j)):
                return None
            return a, head.group("q"), head.group("f"), bool(head.group("aw")), "braco", None
        if arm:
            if any(_reassigns(code[t], x) for t in range(a + 1, j)) or (a < j and not arm.group(0).rstrip().endswith(
                    "=>")):
                return None
            for h in range(a - 1, start_index, -1):
                if not code[h].strip():
                    continue
                if _indent(code[h]) >= _indent(line):
                    continue
                header_match = re.match(r"\s*(?:let\s+[A-Za-z_]\w*\s*=\s*)?(?:return\s+)?match\s+" + _GA_CALL, code[h])
                if not header_match:
                    return None
                end = header_match.start("f") + _call_end(code[h][header_match.start("f"):])
                if not re.match(r"\s*\{\s*$", code[h][end:]):
                    return None
                return h, header_match.group("q"), header_match.group("f"), bool(header_match.group("aw")), "braco", None
            return None
        if a < j:
            return None
    return None


def _ga_excluded(context: _Context, x: str, error: str | None, k: int, j: int, null: bool, failure_go: bool) -> bool:
    """The call site leaves the helper's null / Go error results out before line j."""
    if failure_go:
        if not error or error == "_":
            return False
        e = re.escape(error)
        checks = re.compile(r"^\s*if\s+" + e + r"\s*!=\s*nil\s*\{")
        if not any(checks.match(context.code[t]) and _at_top(context, t, j) and _output(context, t)
                   and not any(_reassigns(context.code[u], error) for u in range(k + 1, t)) for t in range(k + 1, j)):
            return False
    if null:
        v = re.escape(x)
        empty = re.compile(r"^\s*if\s+\(?\s*" + v + r"\s*===?\s*\"\"\s*\)?\s*\{")
        return _sentinel_excluded(context, x, k, j) or any(
            empty.match(context.code[t]) and _at_top(context, t, j) and _output(context, t) for t in range(k + 1, j))
    return True


def _ga_helper(context: _Context, x: str, j: int) -> bool:
    """G-A: `x` at line j is the checked result of an analysed helper (see the block comment)."""
    if context.index is None or context.lens is None or context.lens.id not in _GA_SINK \
            or not re.fullmatch(r"[A-Za-z_$][\w$]*", x):
        return False
    memo = ("ga_ajudante", x, j)
    if memo in context._searches:
        return context._searches[memo]
    context._searches[memo] = False
    if _scope(context, j)[0] == j:  # the sink line opens a callback: judge the call in the enclosing function
        opened = _ga_without_closure(context, j)
        context._searches[memo] = opened is not None and _ga_helper(opened, x, j)
        return context._searches[memo]
    if _gb_value(context, x, j):
        context._searches[memo] = True
        return True
    binding = _ga_binding(context, x, j)
    result = False
    if binding is not None:
        k, q, name, waits, kind, error = binding
        definition = _ga_definition(context, name, q, k)
        if definition is None and name == "safe_join" and context.lens.id == "caminho":
            result = _ga_safe_join(context, x, binding, j)
        elif definition is not None and not _ga_shadowed(context, name, definition[0], definition[1]):
            c, start_index, end = definition
            asynchronous = _ASYNCHRONOUS.search(context.index.code(c)[start_index])
            ok, null, failure_go = _ga_verdict(context, c, start_index, end)
            result = ok and (waits or not asynchronous) and (
                kind in ("propagado", "braco") or _ga_excluded(context, x, error, k, j, null, failure_go))
    context._searches[memo] = result
    return result


_GA_CLOSURE = re.compile(r"(?:,\s*)?(?:async\s+)?(?:\([^()\n]*\)|[A-Za-z_$][\w$]*)\s*(?::\s*[\w<>\[\]|]+\s*)?=>\s*\{\s*$"
                       r"|(?:,\s*)?(?:function\s*\w*|func)\s*\([^()\n]*\)[^{\n]*\{\s*$|(?:,\s*)?(?:move\s+)?\|[^|\n]*\|\s*\{\s*$"
                       r"|(?:,\s*)?\(?[\w, ]*\)?\s*->\s*\{\s*$")


def _ga_without_closure(context: _Context, j: int):
    """The file seen with the callback opened at the end of line j cut away (its body blanked, the call closed),
    so the call's other arguments are judged in the enclosing function. None when the line has another shape."""
    start_index, end, own = _scope(context, j)
    line = context.code[j]
    m = _GA_CLOSURE.search(line)
    if not own or m is None or context.language == "python" or end <= j:
        return None
    memo = _ga_memo(context.index)
    key = ("sem_fecho", context.lens.id, context.path, j)
    if key not in memo:
        context.index.spend(len(context.code) // 8 + 1)
        closure = re.sub(r"\S", " ", line[m.start():])
        code = _Code(context.code[:j] + [line[:m.start()] + ");" + closure[2:]]
                         + [" " * len(l) for l in context.code[j + 1:end + 1]] + context.code[end + 1:])
        code.uncertain = getattr(context.code, "uncertain", frozenset())
        memo[key] = _Context(context.language, code, [(l, k) for k, l in enumerate(code)], "\n".join(code),
                                context.lens, context.index, code, context.path)
    return memo[key]


_GA_OUTPUT_NULL = {"python": "return None", "typescript": "return null;", "java": "return null;", "rust": "return None;"}


def _ga_deny(condition: str, python: bool) -> str | None:
    """De Morgan negation of a conjunction of simple checks (None when a part has a top-level disjunction)."""
    stripped = _without_texts(condition)
    if re.search(r"\|\||\bor\b", stripped) or _balance(condition) != 0:
        return None
    parts, marker = [], 0
    separator = re.compile(r"\s+and\s+" if python else r"\s*&&\s*")
    for m in separator.finditer(stripped):
        before = stripped[:m.start()]
        if before.count("(") - before.count(")") == 0 and before.count("[") - before.count("]") == 0:
            parts.append(condition[marker:m.start()].strip())
            marker = m.end()
    parts.append(condition[marker:].strip())
    denied = []
    for part in parts:
        if re.search(r"(?<![=!<>])==(?!=)", _without_texts(part)) and part.count("==") == 1 and "!=" not in part:
            denied.append(part.replace("==", "!=", 1))
        elif python:
            denied.append(part[4:] if part.startswith("not ") else "not " + part)
        else:
            denied.append(part[1:] if part.startswith("!") and not part.startswith("!=") else "!" + part)
    return (" or " if python else " || ").join(denied)


def _ga_reversed(language: str, lines: list[str], code: list[str], r: int, a: int, b: int, sink: str):
    """The positive form `if C { return v } else { return null }` (or `if C: return v` then a null exit) rewritten
    as the equivalent early exit `if not C { return null }` followed by the sink of v; None for any other shape."""
    if language not in _GA_OUTPUT_NULL or r < 1 or code[r][:a].strip() not in ("",) or code[r][b:].strip():
        return None
    python = language == "python"
    h = r - 1
    header_match = re.match(r"(?P<i>\s*)if\s*(?:\((?P<c>.*)\)|(?P<d>[^{:]*?))\s*(?P<f>\{|:)\s*$", code[h])
    if not header_match or _indent(code[h]) >= _indent(code[r]) or (header_match.group("f") == ":") != python:
        return None
    condition = _ga_deny((header_match.group("c") or header_match.group("d") or "").strip(), python)
    if not condition:
        return None
    indent, new = header_match.group("i"), list(lines)

    def null(k: int) -> bool:
        text = _without_texts(code[k]).strip().rstrip(";").strip()
        text = text[len("return"):].strip() if text.startswith("return") else text
        return bool(re.match(r"(?:raise|throw)\b", text)) or bool(_GA_NULL.fullmatch(text))
    rest = [k for k in range(r + 1, min(len(code), r + 5)) if code[k].strip()]
    if python:
        if not rest or _indent(code[rest[0]]) != len(indent) or not null(rest[0]):
            return None
        new[h] = indent + "if " + condition + ":"
        new[r] = lines[r][:a] + _GA_OUTPUT_NULL[language]
        new[rest[0]] = indent + sink
        return new, rest[0]
    if len(rest) >= 3 and re.fullmatch(r"\s*\}\s*else\s*\{\s*", code[rest[0]]) and null(rest[1]) \
            and re.fullmatch(r"\s*\}\s*", code[rest[2]]):
        end, sink_index = rest[2], rest[1]
    elif len(rest) >= 2 and re.fullmatch(r"\s*\}\s*", code[rest[0]]) and null(rest[1]) \
            and _indent(code[rest[1]]) == len(indent):
        end, sink_index = None, rest[1]
    else:
        return None
    new[h] = indent + "if " + ("(" + condition + ")" if language in ("java", "typescript") else condition) + " {"
    new[r] = lines[r][:a] + _GA_OUTPUT_NULL[language]
    new[rest[0]] = indent + "}"
    new[sink_index] = indent + sink
    if end is not None:
        new[end] = ""
    return new, sink_index


def _ga_file(context: _Context, c: str) -> _Context:
    """Whole-file view of analysed file c (the same cached view `_file_context` builds)."""
    project_index = context.index
    key = ("arquivo_ctx", c, context.lens.id if context.lens is not None else None)
    if key not in project_index._summaries:
        lines = project_index.files[c][1]
        project_index.spend(len(lines) // 8 + 1)
        project_index._summaries[key] = _Context(project_index.files[c][0], lines, [_logic(lines, i) for i in range(len(lines))],
                                        "\n".join(lines), context.lens, project_index, project_index.code(c), c)
    return project_index._summaries[key]


def _ga_root(context: _Context, expr: str, i: int, depth: int = 0) -> bool:
    """G-C: a directory expression that carries no request data: literals, path joins of names the engine already
    proves constant/config (`_protected`), or a call of an argument-less analysed helper every return of which is
    such an expression."""
    expr = expr.strip()
    if not expr:
        return False
    call = re.fullmatch(r"(?P<q>(?:(?:self|this)\.)?)(?P<f>[A-Za-z_]\w*)\(\s*\)", expr)
    if call:
        if depth >= 2:
            return False
        definition = _ga_definition(context, call.group("f"), call.group("q"), i)
        if definition is None or _ga_shadowed(context, call.group("f"), definition[0], definition[1]):
            return False
        c, start_index, end = definition
        outputs = _ga_outputs(context.index.files[c][0], context.index.code(c), start_index, end)
        file = _ga_file(context, c)
        return bool(outputs) and all(s[1] == "valor" and _ga_root(file, s[4], s[0], depth + 1)
                                    for s in outputs)
    text = re.sub(r"(?<![\w.])(?:os\.path\.join|filepath\.Join|path\.join|path\.resolve|str|Path)\(", "(", expr)
    if context.lens.id in _LENSES_P4:
        text = _without_config(text, context, i)
    names = _data_names(text)
    return names is not None and all(_protected(context, n, i) for n in names)


def _ga_api_safe(context: _Context, sinks, i: int) -> bool:
    """G-C: the sink statement is a Go call that confines its name argument to its directory argument
    (`os.OpenInRoot`, `http.Dir(root)`), the directory carries no request data and nothing else in the statement is
    a sink. (Flask `send_from_directory` already has a line-scope neutralizer in lenses.json.)"""
    pattern = _GA_ROOT_API.get(context.language)
    if pattern is None or context.lens is None or context.lens.id != "caminho" or context.index is None:
        return False
    text = context.logical[i][0]
    m = pattern.search(text)
    if m is None or _truncated_statement(context.lines, i):
        return False
    end = m.start() + _call_end(text[m.start():])
    args = _arguments(text[m.start():end])
    rest = text[:m.start()] + " x " + text[end:]
    if not args or any(p.search(rest) for p in sinks):
        return False
    return _ga_root(context, args[0], i)


def _ga_safe_join(context: _Context, x: str, binding, j: int) -> bool:
    """G-C: `x = safe_join(base, ..)` imported from werkzeug/flask (None on escape: the None must be excluded) or
    from Django's `django.utils._os` (raises), with a base that carries no request data."""
    k, q, name, _, kind, _ = binding
    module = _imported_module("python", context.code, "safe_join", False) if not q else None
    if context.language != "python" or q or kind != "simples" or module is None:
        return False
    if context.index.defs("python", "safe_join") or _ga_shadowed(context, "safe_join", context.path, -1):
        return False
    line = context.code[k]
    start = re.search(r"(?<![\w.])safe_join\(", line).start()
    args = _arguments(line[start:])
    if len(args) < 2 or not _ga_root(context, args[0], k):
        return False
    if module == "django.utils._os":
        return True
    return module in ("werkzeug.security", "werkzeug.utils", "flask") and _ga_excluded(context, x, None, k, j, True,
                                                                                        False)


# Containment checks of a helper: (call, index of the base argument). The base of every such check must be
# trusted: a literal / constant / P4 config, a configuration-time field, or a local itself proven contained in a
# trusted base. A per-call parameter is never a trusted base (no closed-world caller reasoning).
_GA_CONTAINMENT = (
    (re.compile(r"\.(?:startsWith|starts_with|startswith|is_relative_to|relative_to)\("), 0),
    (re.compile(r"(?<![\w.])strings\.HasPrefix\("), 1),
    (re.compile(r"(?<![\w.])filepath\.Rel\("), 0),
    (re.compile(r"(?<![\w.])(?:path\.)?relative\("), 0),
    (re.compile(r"(?<![\w.])os\.path\.relpath\("), 1),
)
_GA_SEPARATOR = re.compile(r"\s*\+\s*(?:path\.sep|os\.sep|File\.separator|[\"'][/\\]{1,2}[\"']|string\(\s*filepath\.Separator\s*\)"
                           r"|string\(\s*os\.PathSeparator\s*\))\s*$")


def _ga_bases_ok(context: _Context, c: str, start_index: int, end: int) -> bool:
    """Every containment check in the helper body compares against a trusted base."""
    file = _ga_file(context, c)
    code = file.code
    for t in range(start_index + 1, end + 1):
        line = code[t]
        for pattern, position in _GA_CONTAINMENT:
            for m in pattern.finditer(line):
                args = _arguments(line[m.end() - 1:])
                if len(args) <= position or not _ga_base(file, args[position], t, start_index, end, 0):
                    return False
        common = re.search(r"commonpath\([^\n]*\)\s*[!=]=\s*(?P<b>[\w.]+)", line)
        if common and not _ga_base(file, common.group("b"), t, start_index, end, 0):
            return False
    return True


def _ga_base(file: _Context, expr: str, t: int, start_index: int, end: int, depth: int) -> bool:
    expr = _GA_SEPARATOR.sub("", expr.strip()).strip().lstrip("&").strip()
    expr = re.sub(r"\.(?:toString|as_path|to_path_buf|clone)\(\)$", "", expr)
    if re.fullmatch(r"[rbuRBU]?(?:\"[^\"\n]*\"|'[^'\n]*'|\x60[^\x60$\n]*\x60)", expr):
        return True
    field = re.fullmatch(r"(?:self|this|[a-z]\w{0,3})\.(?P<f>[A-Za-z_]\w*)", expr)
    if field:
        return _ga_field_trusted(file, field.group("f"))
    if not re.fullmatch(r"[A-Za-z_$][\w$]*", expr) or depth > 2:
        return False
    head = _gb_header(file, start_index)  # cycle 8b fix: Python header ends at its colon
    if re.search(r"(?<![\w$.])" + re.escape(expr) + r"(?![\w$])", head):
        return False  # a per-call parameter is never a trusted base
    bindings = [k for k in range(start_index + 1, end + 1) if _reassigns(file.code[k], expr)]
    if not bindings:  # module level: literal constant, location constant or operator config only
        return not _shadowed_until(file, expr, t) and (
            _constant_base(file, expr) or _constant_literal(file, expr) or _local_constant(file, expr)
            or _definition_literal(file, expr, _EXPR_CONFIG) is not None or _config_field(file, expr))
    if len(bindings) != 1 or bindings[0] >= t:
        return False
    # a local base: itself the checked value of a containment check against a trusted base
    v = re.escape(expr)
    for k in range(bindings[0] + 1, t):
        line = file.code[k]
        for pattern, position in _GA_CONTAINMENT:
            for m in pattern.finditer(line):
                before = line[:m.start()]
                args = _arguments(line[m.end() - 1:])
                target = re.search(r"(?<![\w.$])" + v + r"\s*$", before) if position == 0 and m.group(0).startswith(".") \
                    else None
                if target and args and _ga_base(file, args[0], k, start_index, end, depth + 1):
                    return True
    return False


def _ga_field_trusted(file: _Context, field: str) -> bool:
    """A configuration-time field. Integration round 4: ONE field-trust rule for caminho/G-A, `_c8_field_info`
    (writes only in constructors, no request source in any write, no visible construction site passing request
    data, at least one write)."""
    if file.index is None or file.lens is None:
        return False
    return _c8_field_info(file, field)[0]


# ----------------------------------------------------------------------------------------------------------------
# Cycle 8b (all names `_gb_`): safe path idioms. Hook: one line in `_via_helper` (`_gb_credit`), plus the
# value form reached through the existing G-A hook (`_ga_helper` calls `_gb_value`).
# - duplicate joined line: a callback header (line ending in `=> {` / `function (..) {`) whose joined statement only repeats sinks that later lines of the
#   callback report (and judge) on their own (any lens);
# - confined join: a path join whose base is trusted (`_ga_base`) and whose other parts are confined components:
#   clean-to-root (Go `Clean("/"+x)`, TS `path.posix.normalize("/"+x)` / `normalize(x).replace(/^(\.\.(\/|\\|$))+/,
#   "")`, Python `normpath("/"+x).lstrip("/")`), basename family with a fixed suffix or an exiting `..` check,
#   Rust `file_name()`, Rocket `<p..>` PathBuf segments; a trusted `os.DirFS(root)`;
# - D-044: `v := Join(B, ..)` checked right after by `filepath.Rel(B, v)` with a `..` exit;
# - D-057: an inline call of an analysed helper (G-A verdict, no null/error result) as the sink argument.

_GB_SEP_LIT = r"(?:[\"']/[\"']|os\.sep)"
_GB_CLEAR = {  # clean-to-root component forms, per language: (regex, kind)
    "go": ((re.compile(r"(?:filepath|path)\.Clean\(\s*\"/\"\s*\+\s*(?P<v>.+)\)"), "limpa"),),
    "typescript": ((re.compile(r"path\.posix\.normalize\(\s*[\"'`]/[\"'`]\s*\+\s*(?P<v>.+)\)"), "limpa"),
                   (re.compile(r"path(?:\.posix)?\.normalize\((?P<v>.+)\)\.replace\(\s*/\^\(\\\.\\\.\(\\/\|\\\\\|\$\)\)\+/"
                               r"\s*,\s*(?:\"\"|''|``)\s*\)"), "limpa")),
    "python": ((re.compile(r"os\.path\.normpath\(\s*" + _GB_SEP_LIT + r"\s*\+\s*(?P<v>.+)\)\.lstrip\(\s*" + _GB_SEP_LIT
                           + r"\s*\)"), "limpa_raiz"),),
}
_GB_BASE_NAME = {  # basename-family forms
    "go": re.compile(r"(?:filepath|path)\.Base\((?P<v>.+)\)"),
    "typescript": re.compile(r"path(?:\.posix)?\.basename\((?P<v>.+)\)"),
    "python": re.compile(r"os\.path\.basename\((?P<v>.+)\)|(?:pathlib\.)?(?:Pure)?Path\((?P<w>.+)\)\.name"),
    "java": re.compile(r"FilenameUtils\.getName\((?P<v>.+)\)|(?:Paths\.get|Path\.of)\((?P<w>.+)\)\.getFileName\(\)"
                       r"(?:\.toString\(\))?"),
}
_GB_RUST_NAME = re.compile(r"(?:std::path::)?Path::new\((?P<v>.+)\)\.file_name\(\)\s*\?")
_GB_SUFFIX = re.compile(r"(?P<e>.+?)\s*\+\s*(?:\"[^\"/\\\n]+\"|'[^'/\\\n]+')")
_GB_JOIN = {  # join calls: (regex, how the base is found, component kinds accepted)
    "go": ((re.compile(r"(?<![\w.])(?:filepath|path)\.Join\("), "arg", {"limpa", "nome", "nome_sufixo", "local"}),),
    "typescript": ((re.compile(r"(?<![\w.$])path(?:\.posix)?\.join\("), "arg", {"limpa", "nome", "nome_sufixo"}),
                   (re.compile(r"(?<![\w.$])path(?:\.posix)?\.resolve\("), "arg", {"nome", "nome_sufixo"})),
    "python": ((re.compile(r"(?<![\w.])os\.path\.join\("), "arg", {"limpa_raiz", "nome", "nome_sufixo"}),),
    "java": ((re.compile(r"\.resolve\("), "receptor", {"nome", "nome_sufixo"}),),
    "rust": ((re.compile(r"\.join\("), "receptor", {"nome", "nome_sufixo", "segmentos"}),),
}
_GB_WRAPPER_BASE = re.compile(r"^(?:(?:std::path::)?(?:PathBuf::from|Path::new)|Paths\.get|Path\.of|path\.resolve|"
                               r"filepath\.Clean)\(\s*(?P<b>[^(),]+?)\s*\)$")


def _gb_credit(context: _Context, sinks, i: int) -> bool:
    if context.lens is None or context.index is None:
        return False
    if _gb_duplicate(context, sinks, i):
        return True
    text = context.logical[i][0]
    if _truncated_statement(context.lines, i):
        return False
    new = _gb_without_inline(context, text, i)
    if context.lens.id == "caminho" and _gb_only_component(context, i):
        return True
    if context.lens.id == "caminho":
        new = _gb_without_joins(context, new, i)
        if _gb_rel_in_next(context, i) is not None:
            return True
    if new == text:
        return False
    if not any(p.search(new) for p in sinks):
        return True
    _, args = _candidates(new, None)
    return not args and not _identifiers(new, None, True)


def _gb_duplicate(context: _Context, sinks, i: int) -> bool:
    """Line i matches no sink itself; its joined statement does only through later lines that match on their own
    (each a signal judged by itself). With those lines blanked, neither the joined text nor its normalized form
    matches any sink."""
    lines = context.lines
    logic, end = context.logical[i]
    if end <= i or any(p.search(lines[i]) for p in sinks) or not _GA_CLOSURE.search(context.code[i]):
        return False  # only a line that opens a callback body: the later lines are whole statements of their own
    parts = [lines[i]]
    for k in range(i + 1, end + 1):
        parts.append(" " * len(lines[k].strip()) if any(p.search(lines[k]) for p in sinks) else lines[k].strip())
    reduced = " ".join(parts)
    normal = _SPACE_SCORE.sub(r"\1", _QUALIFIED_JAVA.sub("", reduced))
    return not any(p.search(reduced) or p.search(normal) for p in sinks)


def _gb_without_inline(context: _Context, text: str, i: int) -> str:
    """D-057: an inline call `h(..)` of an analysed helper whose every result is credited (G-A verdict) and never
    null/error is replaced by a literal."""
    if context.lens.id not in _GA_SINK:
        return text
    for m in reversed(list(re.finditer(r"(?<![\w$.])(?P<q>(?:(?:self|this)\.)?)(?P<f>[a-z_]\w*)\(", text))):
        if m.group("f") in _RESERVED or m.start() == 0 and context.language != "go":
            continue
        definition = _ga_definition(context, m.group("f"), m.group("q"), i)
        if definition is None or _ga_shadowed(context, m.group("f"), definition[0], definition[1]):
            continue
        if _ASYNCHRONOUS.search(context.index.code(definition[0])[definition[1]]):
            continue
        ok, null, failure = _ga_verdict(context, *definition)
        if ok and not null and not failure:
            end = m.start() + _call_end(text[m.start():])
            text = text[:m.start()] + '"x"' + text[end:]
    return text


def _gb_without_joins(context: _Context, text: str, i: int) -> str:
    """Replace every confined join (trusted base, confined components) and trusted `os.DirFS(root)` by a literal."""
    lang = context.language
    if lang == "go":
        for m in reversed(list(re.finditer(r"(?<![\w.])os\.DirFS\(", text))):
            end = m.start() + _call_end(text[m.start():])
            args = _arguments(text[m.start():end])
            if len(args) == 1 and _gb_base_ok(context, args[0], i):
                text = text[:m.start()] + '"x"' + text[end:]
    for pattern, shape, types in _GB_JOIN.get(lang, ()):
        for m in reversed(list(pattern.finditer(text))):
            end = m.end() - 1 + _call_end(text[m.end() - 1:])
            if end > len(text) or text[end - 1:end] != ")":
                continue
            args = [a.strip() for a in _arguments(text[m.end() - 1:end])]
            if shape == "arg":
                start, base, parts = m.start(), args[0] if args else "", args[1:]
            else:
                start = _gb_start_receiver(text, m.start())
                base, parts = text[start:m.start()], args
            if start is None or not parts or not _gb_base_ok(context, base, i):
                continue
            if all(_gb_component(context, p, i, types) for p in parts):
                text = text[:start] + '"x"' + text[end:]
    return text


def _gb_start_receiver(text: str, end: int) -> int | None:
    """Start of the receiver expression ending at `end` (a dotted name or one wrapped call like `Path::new("x")`)."""
    m = re.search(r"(?:(?:std::path::)?(?:PathBuf::from|Path::new)|Paths\.get|Path\.of)\([^()]*\)$|"
                  r"(?<![\w$.:])[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*$", text[:end])
    return m.start() if m else None


def _gb_base_ok(context: _Context, base: str, i: int) -> bool:
    base = base.strip().lstrip("&").strip()
    m = _GB_WRAPPER_BASE.match(base)
    if m:
        base = m.group("b").strip().lstrip("&")
    start_index, end, own = _scope(context, i)
    if not own:
        return False
    return _ga_base(context, base, i, start_index, end, 0)


def _gb_component(context: _Context, part: str, i: int, types: set) -> bool:
    part = part.strip().lstrip("&").strip()
    if re.fullmatch(r"\"[^\"\n]*\"|'[^'\n]*'", part):
        return ".." not in part
    kind = _gb_type(context, part)
    if kind in types and kind != "nome":
        return True
    suffix = _GB_SUFFIX.fullmatch(part)
    if suffix and "nome_sufixo" in types:
        e = suffix.group("e").strip()
        if _gb_type(context, e) == "nome" or (re.fullmatch(r"[A-Za-z_]\w*", e)
                                               and _gb_variable(context, e, i, False) == "nome"):
            return True
    if re.fullmatch(r"[A-Za-z_]\w*", part):
        if "segmentos" in types and _gb_segments(context, part, i):
            return True
        kind = _gb_variable(context, part, i, True)
        return kind is not None and kind in types
    return False


def _gb_type(context: _Context, e: str) -> str | None:
    """Kind of a confined component expression written inline (balanced, whole expression), or None."""
    e = e.strip()
    if _balance(e) != 0:
        return None
    for pattern, kind in _GB_CLEAR.get(context.language, ()):
        if pattern.fullmatch(e):
            return kind
    name = _GB_BASE_NAME.get(context.language)
    if name is not None and name.fullmatch(e):
        return "nome"
    if context.language == "rust" and _GB_RUST_NAME.fullmatch(e):
        return "nome_rust"
    return None


def _gb_variable(context: _Context, x: str, i: int, requires_guard: bool) -> str | None:
    """Kind of the value of `x` at line i: bound once at top level (dominating, never rebound) to a confined form.
    A basename value counts as confined only behind an exiting check that excludes "..": kind 'nome' then;
    without requires_guard, a basename value is returned as 'nome' (a literal suffix follows)."""
    start_index, _, own = _scope(context, i)
    if not own:
        return None
    k = _last_assignment(context, x, start_index, i)
    if k is None or not _at_top(context, k, i) or k == i:
        return None
    m = re.match(r"\s*(?:(?:let|const|var|final|String|Path)\s+)?(?:mut\s+)?" + re.escape(x)
                 + r"\s*(?::\s*[^=\n]{1,40}?)?\s*:?=\s*(?P<e>.+?)\s*;?\s*$", context.code[k])
    if not m:
        return None
    kind = _gb_type(context, m.group("e"))
    if kind == "nome_rust":
        return "nome"
    if kind != "nome":
        return kind
    if not requires_guard:
        return "nome"
    v = re.escape(x)
    excludes = re.compile(r"(?<![\w.$])" + v + r"\s*===?\s*[\"']\.\.[\"']|[\"']\.\.[\"']\s*===?\s*" + v + r"(?![\w$])"
                        r"|(?<![\w.$])" + v + r"\s+in\s+[\(\[\{][^\n]*[\"']\.\.[\"']|(?<![\w.$])" + v
                        + r"\.equals\(\s*\"\.\.\"\s*\)|\"\.\.\"\.equals\(\s*" + v + r"\s*\)")
    for t in range(k + 1, i):
        condition = _condition(context, t)
        if condition is None or not _at_top(context, t, i) or not _output(context, t):
            continue
        if _CONJUNCTION.search(_without_texts(condition)) or _ASSIGNS_IN.search(re.sub(r"[!=<>]==?", " ", _without_texts(condition))):
            continue
        if any(excludes.search(p) for p in _disjoint(condition.strip().strip("()"), context.language)):
            return "nome"
    return None


def _gb_segments(context: _Context, x: str, i: int) -> bool:
    """Rust/Rocket: `x: PathBuf` is a parameter of the enclosing fn and the route attribute binds `<x..>`
    (FromSegments rejects `..`), with x never rebound in the function."""
    start_index, _, own = _scope(context, i)
    if not own or not re.search(r"\b" + re.escape(x) + r"\s*:\s*PathBuf\b", context.code[start_index]):
        return False
    if any(_reassigns(context.code[t], x) for t in range(start_index + 1, i + 1)):
        return False
    for t in range(start_index - 1, max(-1, start_index - 4), -1):
        line = context.lines[t].strip()
        if not line.startswith("#["):
            break
        if re.match(r"#\[(?:get|post|put|delete|patch|head|route)\b", line) and "<" + x + "..>" in line:
            return True
    return False


def _gb_rel_in_next(context: _Context, i: int) -> int | None:
    """D-044 (Go): line i is `v := filepath.Join(B, ..)`; before any other use of v, `r, e := filepath.Rel(B2, v)`
    and a top-level exiting guard `e != nil || r == ".." || strings.HasPrefix(r, ".."+sep)` (or a plain ".." prefix)
    follow, B2 trusted. Every later use of v sits behind that guard. Returns the first line after the guard."""
    if context.language != "go":
        return None
    m = re.match(r"\s*(?P<v>[a-z_]\w*)\s*:?=\s*filepath\.Join\(", context.code[i])
    if not m:
        return None
    v = m.group("v")
    usage = re.compile(r"(?<![\w.])" + re.escape(v) + r"\b")
    start_index, end, own = _scope(context, i)
    if not own:
        return None
    rel = None
    for t in range(i + 1, min(end, i + 12)):
        line = context.code[t]
        if not line.strip():
            continue
        if rel is None:
            r = re.match(r"\s*(?P<r>\w+)\s*,\s*(?P<e>\w+)\s*:?=\s*filepath\.Rel\(\s*(?P<b>[\w.]+)\s*,\s*" + re.escape(v)
                         + r"\s*\)\s*$", line)
            if not r or not _at_top(context, t, t + 1) or not _gb_base_ok(context, r.group("b"), t):
                return None
            rel = r
            continue
        if usage.search(line):
            return None
        condition = _condition(context, t)
        after = next((u for u in range(t + 1, end + 1) if context.code[u].strip()
                       and _indent(context.code[u]) <= _indent(line) and not context.code[u].lstrip().startswith("}")),
                      None)
        if condition is None or after is None or not _at_top(context, t, after) or not _output(context, t):
            return None
        parts = {re.sub(r"\s+", "", p) for p in _disjoint(condition.strip(), "go")}
        r_, e_ = rel.group("r"), rel.group("e")
        error = e_ + "!=nil" in parts
        prefix = ("strings.HasPrefix(" + r_ + ',"..")') in parts or (
            r_ + '==".."' in parts and any(p in parts for p in (
                "strings.HasPrefix(" + r_ + ',".."+string(filepath.Separator))',
                "strings.HasPrefix(" + r_ + ',"../")', "strings.HasPrefix(" + r_ + ',".."+"/")')))
        ok = error and prefix and not any(_reassigns(context.code[u], v) for u in range(t + 1, end + 1))
        return after if ok else None
    return None


def _gb_value(context: _Context, x: str, j: int) -> bool:
    """`x` is bound once at top level (dominating j) to a confined join (caminho)."""
    if context.lens.id != "caminho":
        return False
    start_index, _, own = _scope(context, j)
    if not own:
        return False
    k = _last_assignment(context, x, start_index, j)
    if k is None or not _at_top(context, k, j):
        return False
    after = _gb_rel_in_next(context, k)
    if after is not None and j >= after:
        return True  # D-044: checked by filepath.Rel right after its join
    m = re.match(r"\s*(?:(?:let|const|var|final)\s+)?(?:[A-Z]\w*\s+)?(?:mut\s+)?" + re.escape(x)
                 + r"\s*(?::\s*[^=\n]{1,40}?)?\s*:?=\s*(?P<e>.+?)\s*;?\s*$", context.logical[k][0])
    if not m or _truncated_statement(context.lines, k):
        return False
    return _gb_without_joins(context, m.group("e"), k).strip() == '"x"'


def _gb_header(file: _Context, start_index: int) -> str:
    """Text of the function header starting at line ini (its parameter list), without the body."""
    if file.language == "python":
        parts = []
        for k in range(start_index, min(len(file.code), start_index + 8)):
            parts.append(file.code[k])
            if _balance(" ".join(parts)) <= 0 and _without_texts(file.code[k]).rstrip().endswith(":"):
                break
        return " ".join(parts)
    return " ".join(file.code[start_index:start_index + 4]).split("{")[0]


def _gb_only_component(context: _Context, i: int) -> bool:
    """The statement only binds a name to a confined component form (clean-to-root / basename family): no I/O
    happens here, and every later use of the name is a signal judged on its own."""
    m = re.match(r"\s*(?:(?:let|const|var|final|String|Path)\s+)?(?:mut\s+)?[A-Za-z_]\w*\s*(?::\s*[^=\n]{1,40}?)?\s*:?=\s*"
                 r"(?P<e>.+?)\s*;?\s*$", context.logical[i][0])
    return bool(m) and _gb_type(context, m.group("e")) in ("limpa", "limpa_raiz")



# ---------------------------------------------------------------- G3 (cycle 8): ssrf_xxe_redirect classes
# C1 exact-host allowlist, C8 join onto a trusted base + origin equality, C4 resolve/check-all/pin, C5 connect-time
# IP hook, C9 custom XML entity resolver without I/O, C7 option-object merge order. Every credit is reached only from
# the one `_g3_credit` hook in `_via_helper` (ssrf_xxe_redirect only); results are memoized per file view of one
# selection and every whole-file scan is charged to the work budget.

def _g3_spend(context: _Context, text) -> None:
    """Charge one whole-file scan: 1/8 unit per character, plus one (bounds real work on very long lines too)."""
    if context.index is not None:
        n = len(text) if isinstance(text, str) else sum(len(l) + 1 for l in text)
        context.index.spend(n // 8 + 1)


def _g3_memo(context: _Context, key: tuple, calculation):
    """Per-file, per-selection memo (a key in progress reads as 'not credited': recursion fails closed)."""
    key = ("g3",) + key
    if key not in context._searches:
        context._searches[key] = False
        context._searches[key] = calculation()
    return context._searches[key]


def _g3_integer(context: _Context) -> bool:
    """The context is a whole analysed file (not a helper-body summary view)."""
    project_index = context.index
    return project_index is not None and context.path in project_index.files and project_index.code(context.path) is context.code


def _g3_statement(code: list[str], j: int, limit: int = 40) -> tuple[str, int]:
    """Statement starting at line j joined until (), [] and {} balance and no trailing operator continues it."""
    text, level, k = "", 0, j
    while k < len(code) and k - j < limit:
        stripped = _without_texts(code[k])
        text = (text + " " + code[k].strip()) if text else code[k]
        level += sum(stripped.count(c) for c in "([{") - sum(stripped.count(c) for c in ")]}")
        next_item = code[k + 1].strip() if k + 1 < len(code) else ""
        if level <= 0 and not stripped.rstrip().endswith(("||", "&&", "+", ",", "\\", "=", ".")) \
                and not next_item.startswith((".", "||", "&&", "+", "?", ":")):
            return text, k
        k += 1
    return text, k


_G3_BINDS = (r"^\s*(?:(?:let|const|var|final|val|mut|static|pub|private|public|protected|readonly|export)\s+)*"
            r"(?:[\w.<>\[\]?]+(?:<[^=\n]{{0,80}}>)?\s+)?(?:\*\s*)?{n}(?:\s*,\s*\w+)?(?:\s*:\s*[^=\n]{{1,80}})?\s*:?="
            r"(?![=>])\s*(?P<r>.+?)\s*;?\s*$")


def _g3_rhs(context: _Context, name: str, j: int) -> str | None:
    """Right-hand side of the (single) binding of `name` at line j (whole statement), or None."""
    text, _ = _g3_statement(context.code, j)
    m = re.match(_G3_BINDS.format(n=re.escape(name)), text, re.S)
    return m.group("r").strip() if m else None


def _g3_bindings(context: _Context, name: str, start_index: int, end: int) -> list[int]:
    """Lines of the function that (re)bind or mutate `name` (assignments, `x.f = ..`, `x[k] = ..`, setters, push)."""
    n = re.escape(name)
    mutates = re.compile(r"(?<![\w$.])" + n + r"\s*(?:\.\s*\w+\s*|\[[^\]\n]*\]\s*)(?:[-+*/|&]|<<|>>)?=(?![=>])|"
                      r"(?<![\w$.])" + n + r"\s*\.\s*(?:set_\w+|set[A-Z]\w*|clear|remove|discard|pop|delete|"
                      r"splice|unshift)\s*\(|\bdelete\(\s*" + n + r"\s*,")
    continuations = _g3_continuations(context)
    walrus = re.compile(r"(?<![\w$.])" + n + r"\s*:=")
    return [j for j in range(start_index, end + 1)
            if (_reassigns(context.code[j], name) if j not in continuations else walrus.search(_without_texts(context.code[j])))
            or mutates.search(_without_texts(context.code[j]))]


def _g3_continuations(context: _Context) -> frozenset:
    """Lines that continue a statement opened on an earlier line (inside `(`/`[` or after a trailing operator): their
    `name, value,` argument lists are not destructuring bindings."""
    def calculate():
        code, output, level = context.code, set(), 0
        _g3_spend(context, code)
        for k, line in enumerate(code):
            if level > 0:
                output.add(k)
            stripped = _without_texts(line)
            level = max(0, level + stripped.count("(") + stripped.count("[") - stripped.count(")") - stripped.count("]"))
            if level == 0 and stripped.rstrip().endswith(("||", "&&", "+", "\\")) and k + 1 < len(code):
                output.add(k + 1)
        return frozenset(output)
    return _g3_memo(context, ("continuacoes",), calculate)


def _g3_scope(context: _Context, i: int) -> tuple[int, int, bool]:
    """`_scope` of line i, skipping a one-line callback opened on line i itself (the call's arguments live outside)."""
    start_index, end, own = _scope(context, i)
    if own and start_index == end == i and i > 0:
        outside = _scope(context, i - 1)
        if outside[2] and outside[0] < i <= outside[1]:
            return outside
    if (not own or start_index == end) and context.language == "rust":
        return _g3_memo(context, ("escopo_rs", i), lambda: _g3_fn_rust(context, i) or (start_index, end, own))
    return start_index, end, own


_G3_FN_RS = re.compile(r"\s*(?:pub(?:\([^()]*\))?\s+)?(?:const\s+)?(?:async\s+)?(?:unsafe\s+)?fn\s+[a-z_]\w*")


def _g3_fn_rust(context: _Context, i: int) -> tuple[int, int, bool] | None:
    """Rust fn whose signature spans several lines (the engine's fn index sees only its first line): nearest
    `fn` header above line i whose body (opened by the first `) [-> T] {` line) contains line i."""
    code = context.code
    for j in range(i, -1, -1):
        if not _G3_FN_RS.match(code[j]):
            continue
        k = next((k for k in range(j, min(i, j + 40) + 1) if re.search(r"\)\s*(?:->\s*[^{};]+)?\{\s*$", code[k])), None)
        if k is None or any("{" in code[x] or ";" in code[x] for x in range(j, k)):
            return None
        end = _end_keys(code, k)
        return (j, end, True) if k < i <= end else None
    return None


def _g3_unique(context: _Context, name: str, i: int) -> tuple[int, str] | None:
    """(line, rhs) of the only binding of local `name` in the function of line i, placed before i, never mutated."""
    start_index, end, own = _g3_scope(context, i)
    if not own or not re.fullmatch(r"[A-Za-z_]\w*", name or ""):
        return None
    bindings = _g3_bindings(context, name, start_index, end)
    if len(bindings) != 1 or not start_index < bindings[0] < i:
        return None
    rhs = _g3_rhs(context, name, bindings[0])
    return (bindings[0], rhs) if rhs is not None else None


def _g3_if_that_exits(context: _Context, h: int, sinks=()) -> tuple[str, int] | None:
    """(condition, last body line) of the `if` at line h whose body always exits (header on one or more lines)."""
    code, python = context.code, context.language == "python"
    if not _IF_SIMPLE.match(code[h]):
        return None
    end_h = _end_of_statement(code, h)
    if end_h == h:
        c = _condition(context, h)
        return (c, _if_end(context, h)) if c is not None and _output(context, h) else None
    text = " ".join(l.strip() for l in code[h:end_h + 1])
    m = re.match(r"\s*if\s*(?P<c>.*?)\s*:\s*$", text, re.S) if python else (
        re.match(r"\s*if\s*(?P<c>\(.*\))\s*\{\s*$", text, re.S) or re.match(r"\s*if\s+(?P<c>[^{]*?)\s*\{\s*$", text, re.S))
    if not m:
        return None
    if python:
        end = end_h
        for j in range(end_h + 1, len(code)):
            if code[j].strip() and _indent(code[j]) <= _indent(code[h]):
                break
            end = j
        body = code[end_h + 1:end + 1]
    else:
        end = _end_keys(code, h)
        body = code[end_h + 1:end]
    body = [_without_texts(l).strip() for l in body if l.strip()]
    if not body or not _exits_in(";".join(body)) or any(p.search(l) for l in body for p in sinks):
        return None
    c = m.group("c")
    return (c[1:-1] if not python and c.startswith("(") and _end_grouping(c) == len(c) else c), end


def _g3_dominates(context: _Context, h: int, i: int) -> bool:
    """Line h is on every path to line i inside their function: same or enclosing block, no sibling branch opened
    between them (else/catch/case/except), no brace-less header right before h."""
    start_index, end, own = _g3_scope(context, i)
    if not (own and start_index < h < i):
        return False
    if context.language == "python":
        return _dominates(context, h, i)
    code = context.code
    levels, base = _levels(context, start_index, end)
    if base is None or levels[h][0] < base[0] or code[h].lstrip().startswith("}"):
        return False
    previous = next((_without_texts(code[j]).strip() for j in range(h - 1, start_index - 1, -1) if code[j].strip()), "")
    if _HEAD_WITHOUT_KEYS.match(previous) and not previous.endswith(("{", ";", "}")):
        return False
    d = levels[h][0]
    return all(levels[j][0] > d or (levels[j][0] == d and not _SIBLING_C.match(code[j])) for j in range(h + 1, i + 1))


def _g3_guards(context: _Context, first_line: int, i: int) -> list[tuple[int, str]]:
    """(line, condition) of every exiting `if` after line `de` that dominates line i and ends before it."""
    def calculate():
        sinks = dict(context.lens.sinks).get(context.language, ()) if context.lens is not None else ()
        output = []
        for h in range(first_line + 1, i):
            if not _IF_SIMPLE.match(context.code[h]):
                continue
            r = _g3_if_that_exits(context, h, sinks)
            if r and r[1] < i and _g3_dominates(context, h, i):
                output.append((h, r[0]))
        return output
    return _g3_memo(context, ("guardas", first_line, i), calculate)


def _g3_negation(clause: str) -> tuple[str, bool]:
    """Clause without outer parentheses and leading `!`/`not` (second item: an odd number of negations)."""
    c, neg = _without_parentheses_external(clause), False
    while True:
        m = re.fullmatch(r"(?:!\s*|not\s+)(?P<x>.+)", c, re.S)
        if not m or (m.group(0).startswith("!") and m.group("x").startswith("=")):
            return c, neg
        c, neg = _without_parentheses_external(m.group("x")), not neg


_G3_FOLLOWS = re.compile(r"follow_redirects\s*=\s*True|allow_redirects\s*=\s*True|Redirect\.(?:ALWAYS|NORMAL)\b|"
                       r"CheckRedirect\s*:\s*func\s*\([^)]*\)\s*error\s*\{\s*return\s+nil\b|redirect\s*:\s*[\"']follow[\"']|"
                       r"followRedirects?\s*:\s*true|maxRedirects\s*:\s*[1-9]|redirect::Policy::(?:limited|custom)|"
                       r"\.redirect\(\s*(?:reqwest::)?(?:redirect::)?Policy::(?:limited|custom)")


def _g3_follows_redirects(context: _Context) -> bool:
    """The file visibly configures some client to follow redirects (defaults are neither credited nor penalized)."""
    def calculate():
        _g3_spend(context, context.text)
        return any(_G3_FOLLOWS.search(l) for l in context.code)
    return _g3_memo(context, ("segue",), calculate)


def _g3_base_trusted(context: _Context, expr: str, i: int) -> bool:
    """C8 base B. P4 GLUE POINT: operator config/env bases (P4) are accepted here once the P4 line is merged; for now
    only a literal absolute URL constant (P6): a literal `scheme://host[:port][/path]`, a proven literal constant
    bound to one, or a name bound once in the function to a parse of one (`Url::parse(C)`, `new URL(C)`,
    `URI.create(C)`, `urlparse(C)`)."""
    e = re.sub(r"^\s*&\s*", "", expr.strip())
    lit = re.fullmatch(r"\"([^\"\\\n]*)\"|'([^'\\\n]*)'", e)
    if lit:
        return _ORIGIN_LITERAL.fullmatch(next(g for g in lit.groups() if g is not None)) is not None
    if re.fullmatch(r"(?:self|this)\.[A-Za-z_]\w*", e) and _config_base(context, e):
        return True  # integration P4 glue: a field only ever assigned from env/config (F-155 DI/config base)
    if not re.fullmatch(r"[A-Za-z_]\w*", e):
        return False
    if _config_base(context, e) and not _shadowed_until(context, e, i):
        return True  # integration P4 glue: an immutable constant bound to env/config reads (`_LENSES_P4` scope)
    if _constant_literal(context, e) and not _shadowed_until(context, e, 0):
        value = _value_literal(context, e)
        return value is not None and _ORIGIN_LITERAL.fullmatch(value) is not None
    start_index, end, own = _g3_scope(context, i)
    return own and e in _bases_constants(context, start_index, end)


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


def _g3_parse(lang: str, rhs: str) -> list[str] | None:
    """Arguments of `rhs` when it is exactly a URL parse call (plus an allowed error-propagation suffix)."""
    if lang not in _G3_PARSE or rhs is None:
        return None
    start, suffix = _G3_PARSE[lang]
    r = rhs.strip()
    if not re.match(start, r):
        return None
    end = _call_end(r)
    if end >= len(r) and not r.endswith(")"):
        return None
    if not re.fullmatch(suffix, r[end:].strip().rstrip(";").strip(), re.S):
        return None
    return [a.strip() for a in _arguments(r[:end])]


def _g3_parsed(context: _Context, name: str, i: int) -> int | None:
    """Line of the only binding of `name` (function of line i, before i, never mutated) to a URL parse."""
    u = _g3_unique(context, name, i)
    return u[0] if u and _g3_parse(context.language, u[1]) is not None else None


def _g3_expr_host(lang: str, e: str, p: str) -> bool:
    """`e` is the host of parsed URL `p`, optionally lowercased once and/or with a null default."""
    e = e.strip()
    for _ in range(4):
        previous = e
        e = _without_parentheses_external(re.sub(r"^&\s*", "", e))
        if lang == "python":
            e = re.sub(r"^(.*?)\.lower\(\)$|^(.*?)\s+or\s+(?:\"\"|'')$", lambda m: m.group(1) or m.group(2), e, flags=re.S)
        elif lang == "java":
            t = re.fullmatch(r"(?P<a>.+?)\s*==\s*null\s*\?\s*\"\"\s*:\s*(?P<b>.+)", e, re.S)
            if t and re.fullmatch(re.escape(p) + _G3_HOST[lang], t.group("a").strip()):
                e = t.group("b")
            e = re.sub(r"^(.*?)\.toLowerCase\(\s*(?:Locale\.\w+)?\s*\)$", r"\1", e, flags=re.S)
        elif lang == "go":
            e = re.sub(r"^strings\.ToLower\((.*)\)$", r"\1", e, flags=re.S)
        elif lang == "typescript":
            e = re.sub(r"^(.*?)\.toLowerCase\(\)$|^(.*?)\s*\?\?\s*(?:\"\"|'')$", lambda m: m.group(1) or m.group(2), e,
                       flags=re.S)
        elif lang == "rust":
            e = re.sub(r"^(.*?)\.(?:unwrap_or\(\s*\"\"\s*\)|unwrap_or_default\(\)|to_ascii_lowercase\(\)|to_lowercase\(\))$",
                       r"\1", e, flags=re.S)
        if e == previous:
            break
    return re.fullmatch(re.escape(p) + _G3_HOST.get(lang, r"(?!)"), e.strip()) is not None


def _g3_e_host(context: _Context, e: str, p: str, h: int) -> bool:
    """`e` is p's host expression, or a local alias bound once (before line h) to one."""
    if _g3_expr_host(context.language, e, p):
        return True
    name = re.sub(r"^&\s*", "", e.strip())
    u = _g3_unique(context, name, h) if re.fullmatch(r"[A-Za-z_]\w*", name) else None
    return bool(u) and _g3_expr_host(context.language, u[1], p)


_G3_ITEMS = r"\s*(?:(?:\"[^\"\\\n]+\"|'[^'\\\n]+')\s*,\s*)*(?:\"[^\"\\\n]+\"|'[^'\\\n]+')\s*,?\s*"


def _g3_collection(context: _Context, name: str) -> bool:
    """C1 rule 3: `name` is a file-level constant collection of string literals (set/frozenset/tuple/list, Set.of,
    new Set([..]), array literal, map[string]bool{..: true}, Rust array/HashSet::from), bound once in the analysed
    files, never mutated. A Python str (substring `in`) is not a collection."""
    def calculate():
        if context.index is None or not re.fullmatch(r"[A-Za-z_]\w*", name):
            return False
        code, lang = context.code, context.language
        _g3_spend(context, code)
        bindings = _g3_bindings(context, name, 0, len(code) - 1)
        if len(bindings) != 1 or context._key("funcao", bindings[0])[0] == "funcao":
            return False
        text, _ = _g3_statement(code, bindings[0])
        head = text.split("=", 1)[0]
        r = _g3_rhs(context, name, bindings[0])
        if r is None:
            return False
        r = re.sub(r"\s*as\s+const\s*$", "", r.strip())
        items = _G3_ITEMS
        shapes = {
            "python": r"(?:frozenset|set|tuple)\(\s*[\[{(]" + items + r"[\]})]\s*\)|\{" + items + r"\}|\[" + items + r"\]|"
                      r"\(\s*(?:(?:\"[^\"\\\n]+\"|'[^'\\\n]+')\s*,\s*)+(?:(?:\"[^\"\\\n]+\"|'[^'\\\n]+')\s*)?\)",
            "java": r"(?:Set|List)\.of\(" + items + r"\)",
            "typescript": r"(?:Object\.freeze\()?(?:new\s+Set\(\s*\[" + items + r"\]\s*\)|\[" + items + r"\])\)?",
            "go": r"map\[string\]bool\s*\{\s*(?:\"[^\"\\\n]+\"\s*:\s*true\s*,\s*)*\"[^\"\\\n]+\"\s*:\s*true\s*,?\s*\}",
            "rust": r"&?\[" + items + r"\]|(?:std::collections::)?HashSet::from\(\s*\[" + items + r"\]\s*\)",
        }
        if not re.fullmatch(shapes.get(lang, r"(?!)"), r, re.S):
            return False
        if lang == "typescript" and not re.search(r"\bconst\b", head):
            return False
        if lang == "rust" and (not re.search(r"\b(?:const|static)\b", head) or re.search(r"\bmut\b", head)):
            return False
        mutate, go_loose = _g3_mutators(context, name)
        return not mutate and not (go_loose - {context.path})
    return _g3_memo(context, ("colecao", name), calculate)


def _g3_memo_selection(context: _Context, key: tuple, calculation):
    """Per-selection memo shared by every file (cross-file facts are computed once, not once per file)."""
    memo = vars(context.index).setdefault("_g3_memo", {})
    if key not in memo:
        memo[key] = False
        memo[key] = calculation()
    return memo[key]


def _g3_mutators(context: _Context, name: str) -> tuple[frozenset, frozenset]:
    """Analysed files that may mutate or rebind module constant `name`: a mutating method call, an item write, or a
    qualified rebinding (`mod.NAME = ..`); second item: Go files with an unqualified write (package scope is shared)."""
    def calculate():
        n = re.escape(name)
        mutates = re.compile(r"(?<![\w$])(?:\w+\.)?" + n + r"\s*(?:\.\s*(?:add|update|append|extend|insert|push|put|set|clear|"
                          r"remove|discard|pop|delete|splice|unshift|difference_update|intersection_update)\s*\(|"
                          r"\[[^\]\n]*\]\s*=(?!=))|\bdelete\(\s*" + n + r"\s*,|\bglobal\s+(?:\w+\s*,\s*)*" + n + r"\b|"
                          r"(?<![\w$])\w+\." + n + r"\s*(?:[-+|&]|\|\|)?=(?![=>])")
        loose = re.compile(r"(?<![\w$.])" + n + r"\s*(?:[-+|&]|\|\|)?=(?![=>])")
        output, loose_items = set(), set()
        for c in sorted(context.index.with_word(name)):
            lang, other = context.index.files[c][0], context.index.code(c)
            _g3_spend(context, other)
            if any(mutates.search(_without_texts(l)) for l in other):
                output.add(c)
            if lang == "go" and any(loose.search(_without_texts(l)) for l in other):
                loose_items.add(c)
        return frozenset(output), frozenset(loose_items)
    return _g3_memo_selection(context, ("mutadores", name), calculate)


def _g3_outside_of_list(context: _Context, clause: str, p: str, h: int) -> bool:
    """C1 rule 3: the clause holds exactly when p's host is NOT in a proven constant collection (or differs from a
    literal host)."""
    c, neg = _g3_negation(clause)
    lang = context.language
    m = None
    if lang == "python":
        m = re.fullmatch(r"(?P<h>.+?)\s+(?P<n>not\s+)?in\s+(?P<c>[A-Za-z_]\w*)", c, re.S)
        if m:
            neg = neg != bool(m.group("n"))
    elif lang == "go":
        m = re.fullmatch(r"(?P<c>[A-Za-z_]\w*)\[(?P<h>.+)\]", c, re.S)
    else:
        m = re.fullmatch(r"(?P<c>[A-Za-z_]\w*)\s*\.\s*(?:contains|has|includes)\((?P<h>.+)\)", c, re.S)
        if m and _call_end(c[m.start("c"):]) != len(c) - m.start("c"):
            m = None
    if m:
        return neg and _g3_e_host(context, m.group("h"), p, h) and _g3_collection(context, m.group("c"))
    lit = r"(?:\"[A-Za-z0-9.-]+\"|'[A-Za-z0-9.-]+')"
    eq = re.fullmatch(r"(?P<a>.+?)\s*(?P<o>!==?|===?)\s*(?P<b>.+)", c, re.S)
    if eq:
        a, b = eq.group("a").strip(), eq.group("b").strip()
        h_e = a if re.fullmatch(lit, b) else b if re.fullmatch(lit, a) else None
        return h_e is not None and (neg != eq.group("o").startswith("!")) and _g3_e_host(context, h_e, p, h)
    if lang == "java":
        q = re.fullmatch(r"(?P<l>" + lit + r")\.equals(?:IgnoreCase)?\((?P<h>.+)\)|(?P<h2>.+)\.equals(?:IgnoreCase)?\((?P<l2>"
                         + lit + r")\)", c, re.S)
        if q:
            return neg and _g3_e_host(context, q.group("h") or q.group("h2"), p, h)
    return False


def _g3_schema_outside(context: _Context, clause: str, p: str) -> bool:
    """C1 rule 5: the clause holds when p's scheme is not http(s) (`!=`, `not in (..)`, `!"https".equals(..)`, or a
    conjunction of such inequalities)."""
    parts = _datasets(_without_parentheses_external(clause), context.language)
    if len(parts) > 1:
        return all(_g3_schema_outside(context, x, p) for x in parts)
    c, neg = _g3_negation(clause)
    v, lang = re.escape(p), context.language
    lhs = {"python": v + r"\.scheme", "java": v + r"\.getScheme\(\)", "go": v + r"\.Scheme", "typescript": v + r"\.protocol",
           "rust": v + r"\.scheme\(\)"}.get(lang)
    if lhs is None:
        return False
    lit = r"[\"']https?:?[\"']"
    m = re.fullmatch(r"(?:" + lhs + r"\s*(?P<o>!==?|===?)\s*" + lit + r"|" + lit + r"\s*(?P<o2>!==?|===?)\s*" + lhs + r")", c)
    if m and lang != "java":
        return neg != (m.group("o") or m.group("o2")).startswith("!")
    if lang == "python":
        t = re.fullmatch(lhs + r"\s+(?P<n>not\s+)?in\s+[(\[{]\s*" + lit + r"\s*(?:,\s*" + lit + r"\s*)*,?\s*[)\]}]", c)
        return bool(t) and neg != bool(t.group("n"))
    if lang == "java":
        t = re.fullmatch(lit + r"\.equals(?:IgnoreCase)?\(\s*" + lhs + r"\s*\)|" + lhs + r"\.equals(?:IgnoreCase)?\(\s*"
                         + lit + r"\s*\)", c)
        return bool(t) and neg
    return False


def _g3_c1_guarded(context: _Context, p: str, j: int, i: int) -> bool:
    """C1 rules 3-5: exiting `if`s after p's parse (line j) dominating line i reject a host outside a constant
    collection and a scheme other than http(s)."""
    def calculate():
        host = schema = False
        for h, cond in _g3_guards(context, j, i):
            for d in _disjoint(cond, context.language):
                host = host or _g3_outside_of_list(context, d, p, h)
                schema = schema or _g3_schema_outside(context, d, p)
        return host and schema
    return _g3_memo(context, ("c1_guarda", p, j, i), calculate)


_G3_FIELDS = {"python": r"\.(?:path|query|fragment|params)", "java": r"\.(?:getRawPath|getRawQuery|getPath|getQuery)\(\)",
              "go": r"\.(?:Path|RawQuery|EscapedPath\(\)|RequestURI\(\)|Fragment)", "typescript": r"\.(?:pathname|search|hash)",
              "rust": r"\.(?:path\(\)|query\(\)\.unwrap_or\(\s*\"\"\s*\))"}


def _g3_field(context: _Context, e: str, p: str) -> bool:
    """A path/query part of p, optionally with a literal default (`or "/"`, `|| "/"`), or a literal."""
    e = _without_parentheses_external(e.strip())
    if re.fullmatch(r"\"[^\"\\\n{}$]*\"|'[^'\\\n{}]*'", e):
        return True
    e = re.sub(r"\s*(?:\bor\b|\|\||\?\?)\s*(?:\"[^\"\n]*\"|'[^'\n]*')$", "", e)
    return re.fullmatch(re.escape(p) + _G3_FIELDS.get(context.language, r"(?!)"), e.strip()) is not None


def _g3_parts(context: _Context, rhs: str) -> list[tuple[str, str]] | None:
    """(kind, text) pieces of a string built by f-string/template/`+`/format!: ('lit', s) or ('expr', e)."""
    r, lang = rhs.strip(), context.language
    f = re.fullmatch(r"[fF]\"([^\"\\\n]*)\"|[fF]'([^'\\\n]*)'", r) if lang == "python" else \
        re.fullmatch(r"\x60([^\x60\\\n]*)\x60", r) if lang == "typescript" else None
    if f:
        body, parts = next(g for g in f.groups() if g is not None), []
        opens = r"\{" if lang == "python" else r"\$\{"
        for k, chunk in enumerate(re.split(opens + r"([^{}]*)\}", body)):
            if k % 2:
                parts.append(("expr", chunk))
            elif chunk:
                if "{" in chunk or "}" in chunk:
                    return None
                parts.append(("lit", chunk))
        return parts
    if lang == "rust":
        m = re.fullmatch(r"format!\(\s*\"(?P<f>[^\"\\\n]*)\"\s*,(?P<a>.*)\)", r, re.S)
        if not m:
            return None
        args = [a.strip() for a in _arguments("(" + m.group("a") + ")") if a.strip()]
        chunks = re.split(r"\{\}", m.group("f"))
        if len(chunks) != len(args) + 1 or re.search(r"[{}]", "".join(chunks)):
            return None
        parts = []
        for k, chunk in enumerate(chunks):
            if chunk:
                parts.append(("lit", chunk))
            if k < len(args):
                parts.append(("expr", args[k]))
        return parts
    terms = _top(_without_texts(r).replace("+", ";")) if "+" in r else None
    if not terms or len(terms) < 2:
        return None
    parts, k = [], 0
    for t in terms:
        raw = r[k:k + len(t)]
        k += len(t) + 1
        lit = re.fullmatch(r"\s*(?:\"([^\"\\\n]*)\"|'([^'\\\n]*)')\s*", raw)
        parts.append(("lit", next(g for g in lit.groups() if g is not None)) if lit else ("expr", raw.strip()))
    return parts


def _g3_reconstruction(context: _Context, rhs: str, i: int) -> str | None:
    """C1 rule 6: `rhs` rebuilds a URL as "<literal scheme>://" + H + <path/query parts of P>, H being P's checked
    host: returns P."""
    parts = _g3_parts(context, rhs)
    if not parts or len(parts) < 2 or parts[0][0] != "lit" or not re.fullmatch(r"https?://", parts[0][1]) \
            or parts[1][0] != "expr":
        return None
    host = parts[1][1]
    start_index, _, own = _g3_scope(context, i)
    if not own:
        return None
    for p in sorted(set(re.findall(r"(?<![\w$.])([A-Za-z_]\w*)\s*\.", rhs + " " + host))):
        if _g3_parsed(context, p, i) is None or not _g3_e_host(context, host, p, i):
            continue
        rest = parts[2:]
        if rest and rest[0][0] == "lit" and not rest[0][1].startswith(("/", "?", "#")):
            continue
        if all(t == "lit" and not re.search(r"[@\\]", x) or t == "expr" and _g3_field(context, x, p) for t, x in rest):
            return p
    return None


def _g3_t_reconstructed(context: _Context, name: str, i: int) -> str | None:
    """`name` is first bound to a rebuild (rule 6) and then only extended with `+=` of P's parts: returns P."""
    start_index, end, own = _g3_scope(context, i)
    if not own or not re.fullmatch(r"[A-Za-z_]\w*", name):
        return None
    bindings = [j for j in _g3_bindings(context, name, start_index, end) if j < i or j == i]
    after = [j for j in _g3_bindings(context, name, start_index, end) if j > i]
    if not bindings or after and _loops(context, start_index, i):
        return None
    rhs = _g3_rhs(context, name, bindings[0])
    p = _g3_reconstruction(context, rhs, bindings[0]) if rhs else None
    if p is None:
        return None
    for j in bindings[1:]:
        m = re.match(r"^\s*" + re.escape(name) + r"\s*\+=\s*(?P<r>.+?)\s*;?\s*$", context.code[j])
        parts = _g3_parts(context, m.group("r")) if m else None
        if parts is None and m and _g3_field(context, m.group("r"), p):
            continue
        if not parts or not all(t == "lit" and not re.search(r"[@\\]", x) or t == "expr" and _g3_field(context, x, p)
                                 for t, x in parts):
            return None
    return p


def _g3_c1_url(context: _Context, arg: str, i: int) -> str | None:
    """Rule 6: the sink URL argument is P, P's serialization, or a name holding a rebuild from P: returns P."""
    a = re.sub(r"^\s*&\s*|^\s*(?:String|str)\((.*)\)\s*$", r"\1", arg.strip()).strip()
    m = re.fullmatch(r"(?P<p>[A-Za-z_]\w*)" + _G3_SERIAL.get(context.language, ""), a)
    if m and _g3_parsed(context, m.group("p"), i) is not None:
        return m.group("p")
    return _g3_t_reconstructed(context, a, i) if re.fullmatch(r"[A-Za-z_]\w*", a) else None


def _g3_c1_line(sinks, context: _Context, i: int) -> bool:
    """C1 at sink line i: every sink match is either a request taking a guarded P (or its rebuild), the rebuild
    binding itself, or the parse site of a P whose every consuming request sink is credited (rule 8)."""
    def calculate():
        if _g3_follows_redirects(context):
            return False
        logic = context.logical[i][0]
        findings = [m for p in sinks for m in p.finditer(logic)]
        if not findings:
            return False
        start_index, end, own = _g3_scope(context, i)
        if not own:
            return False
        target = re.match(r"^\s*(?:(?:let|const|var|final|val|mut)\s+)*(?:[\w.<>\[\]?]+\s+)?(?P<t>[A-Za-z_]\w*)"
                        r"(?:\s*:\s*[^=\n]{1,60})?\s*\+?:?=(?![=>])", context.code[i])
        t = target.group("t") if target else None
        if t is not None:
            p = _g3_t_reconstructed(context, t, i)
            if p is not None:
                j = _g3_parsed(context, p, i)
                return j is not None and _g3_c1_guarded(context, p, j, i)
            if _g3_parsed(context, t, i + 1) == i:  # rule 8: the parse site of P
                return _g3_c1_consumers(sinks, context, t, i, end)
        for m in findings:
            rest = logic[m.start():]
            if "(" not in rest:
                return False
            p = _g3_c1_url(context, _first_argument(rest), i)
            j = _g3_parsed(context, p, i) if p else None
            if j is None or not _g3_c1_guarded(context, p, j, i):
                return False
        return True
    return _g3_memo(context, ("c1", i), calculate)


def _g3_c1_consumers(sinks, context: _Context, p: str, i: int, end: int) -> bool:
    usage = re.compile(r"(?<![\w$.])" + re.escape(p) + r"\b")
    uses = [k for k in range(i + 1, end + 1) if usage.search(_without_texts(context.code[k]))
            and any(s.search(context.logical[k][0]) for s in sinks)]
    return bool(uses) and all(_g3_c1_line(sinks, context, k) for k in uses)


# ---------------------------------------------------------------- C8: join onto a trusted base + origin equality

def _g3_join(context: _Context, rhs: str) -> str | None:
    """Base expression B of a join `B.join(x)` (Rust Url), `new URL(x, B)`, `urljoin(B, x)`, `B.resolve(x)`
    (java.net.URI), with an error-propagation suffix for Rust; None when rhs is not a join."""
    r, lang = rhs.strip(), context.language
    if lang == "rust":
        m = re.fullmatch(r"&?(?P<b>[A-Za-z_]\w*)\.join\((?P<a>.*)\)\s*(?:\?|\.unwrap\(\)|\.expect\([^()]*\)|"
                         r"\.map_err\(.*\)\s*\?)", r, re.S)
    elif lang == "typescript":
        m = re.fullmatch(r"new\s+URL\((?P<a>.*)\)", r, re.S)
        if m:
            args = _arguments(r[r.find("("):])
            return args[1].strip() if len(args) == 2 and _call_end(r) == len(r) else None
    elif lang == "python":
        m = re.fullmatch(r"(?:urllib\.parse\.|parse\.)?urljoin\((?P<a>.*)\)", r, re.S)
        if m:
            args = _arguments(r[r.find("("):])
            return args[0].strip() if len(args) == 2 and _call_end(r) == len(r) else None
    elif lang == "java":
        m = re.fullmatch(r"(?P<b>[A-Za-z_]\w*)\.resolve\((?P<a>.*)\)(?:\.normalize\(\))?", r, re.S)
    else:
        return None
    return m.group("b") if m else None


def _g3_same_origin(context: _Context, clause: str, t: str, b: str) -> bool | None:
    """True: the clause holds when t's origin equals base b's; False: when it differs; None: other clause."""
    lang, c = context.language, None
    c, neg = _g3_negation(clause)
    tt, bb = re.escape(t), re.escape(b)
    if lang in ("rust", "typescript"):
        side_t = tt + r"\.origin(?:\(\))?"
        side_b = r"(?:" + bb + r"\.origin(?:\(\))?|new\s+URL\(\s*" + bb + r"\s*\)\.origin)"
        m = re.fullmatch(r"(?:" + side_t + r"\s*(?P<o>!==?|===?)\s*" + side_b + r"|" + side_b + r"\s*(?P<o2>!==?|===?)\s*"
                         + side_t + r")", c)
        return None if not m else neg == (m.group("o") or m.group("o2")).startswith("!")
    if lang == "python":
        side_t = r"(?:urllib\.parse\.)?url(?:split|parse)\(\s*" + tt + r"\s*\)\[\s*:\s*2\s*\]"
        side_b = r"(?:urllib\.parse\.)?url(?:split|parse)\(\s*" + bb + r"\s*\)\[\s*:\s*2\s*\]"
        m = re.fullmatch(r"(?:" + side_t + r"\s*(?P<o>[!=]=)\s*" + side_b + r"|" + side_b + r"\s*(?P<o2>[!=]=)\s*" + side_t + r")", c)
        return None if not m else neg == (m.group("o") or m.group("o2")).startswith("!")
    return None


def _g3_java_origin(context: _Context, disjoint: list[str], t: str, b: str) -> bool:
    """Java: the rejecting disjuncts cover scheme, host and port inequality between t and base b."""
    tt, bb, covers = re.escape(t), re.escape(b), set()
    for d in disjoint:
        c, neg = _g3_negation(d)
        for name, get in (("s", "getScheme"), ("h", "getHost")):
            if neg and re.fullmatch(r"(?:" + tt + r"\." + get + r"\(\)\.equals(?:IgnoreCase)?\(\s*" + bb + r"\." + get + r"\(\)\s*\)|"
                                    + bb + r"\." + get + r"\(\)\.equals(?:IgnoreCase)?\(\s*" + tt + r"\." + get + r"\(\)\s*\)|"
                                    r"Objects\.equals\(\s*(?:" + tt + "|" + bb + r")\." + get + r"\(\)\s*,\s*(?:" + tt + "|" + bb
                                    + r")\." + get + r"\(\)\s*\))", c):
                covers.add(name)
        if not neg and re.fullmatch(r"(?:" + tt + "|" + bb + r")\.getPort\(\)\s*!=\s*(?:" + tt + "|" + bb + r")\.getPort\(\)", c) \
                and c.count(t + ".getPort") == 1:
            covers.add("p")
    return covers == {"s", "h", "p"}


def _g3_c8_target(context: _Context, t: str, i: int) -> bool:
    """C8: t is bound once to a join onto a trusted base, and its use at line i is guarded by origin equality with
    that base (exiting `if`, or a Rust `match` guard whose other arms abort or yield a constant)."""
    def calculate():
        start_index, end, own = _g3_scope(context, i)
        if not own:
            return False
        bindings = _g3_bindings(context, t, start_index, end)
        if len(bindings) != 1 or not bindings[0] < i:
            return False
        j, lang = bindings[0], context.language
        if lang == "rust":
            text = "\n".join(context.code[j:end + 1])
            m = re.match(r"^\s*let\s+(?:mut\s+)?" + re.escape(t) + r"(?:\s*:\s*[^=\n]{1,60})?\s*=\s*", text)
            rhs = text[m.end():] if m else ""
            if rhs.startswith("match"):
                opens = rhs.find("{")
                rhs = rhs[:opens + _end_grouping(rhs[opens:])]
                return _g3_c8_match(context, rhs, i)
            rhs = rhs.split(";")[0]
            if _g3_c8_helper(context, rhs):
                return True
        else:
            rhs = _g3_rhs(context, t, j)
        b = _g3_join(context, rhs or "")
        if b is None or not _g3_base_trusted(context, b, i):
            return False
        guards = _g3_guards(context, j, i)
        if lang == "java":
            return any(_g3_java_origin(context, _disjoint(c, lang), t, b) for _, c in guards)
        return any(_g3_same_origin(context, d, t, b) is False for _, c in guards for d in _disjoint(c, lang))
    return _g3_memo(context, ("c8", t, i), calculate)


def _g3_c8_match(context: _Context, rhs: str, i: int) -> bool:
    """Rust `match B.join(x) { Ok(t) if t.origin() == B.origin() [&& ..] => t, _ => <exit or constant> }`, or
    `match x.and_then(|n| B.join(n).ok()) { Some(t) if <same guard> => t.., _ => .. }`; B a trusted base. A fallback
    arm may also be `B.join("literal")` (a fixed path on the trusted origin)."""
    m = re.match(r"match\s+&?(?P<b>[A-Za-z_]\w*)\.join\(", rhs)
    some = None if m else re.match(r"match\s+[^{]+?\.and_then\(\s*\|\s*(?P<n>[a-z_]\w*)\s*\|\s*"
                                   r"(?P<b>[A-Za-z_]\w*)\.join\(\s*&?(?P=n)\s*\)\.ok\(\)\s*\)\s*\{", rhs)
    m = m or some
    arms = _arms_rust(rhs) if m else None
    if not arms or not _g3_base_trusted(context, m.group("b"), i):
        return False
    b, ok = m.group("b"), False
    fixed = re.escape(b) + r"\.join\(\s*\"[^\"\n]*\"\s*\)\s*(?:\.unwrap\(\)|\.expect\([^()]*\))\s*(?:\.to_string\(\)|\.into\(\))?"
    for pattern, guard, value in arms:
        q = re.fullmatch(r"(?:Some|Ok)\(\s*(?P<t>[a-z_]\w*)\s*\)", pattern)
        if q and q.group(0).startswith("Some") != bool(some):
            return False
        if q and guard and re.fullmatch(re.escape(q.group("t")) + r"(?:\.clone\(\)|\.to_string\(\)|\.into\(\)|"
                                         r"\.as_str\(\)\.to_owned\(\))?", value):
            if not any(_g3_same_origin(context, g, q.group("t"), b) for g in _datasets(guard, "rust")):
                return False
            ok = True
        elif not (_output_type(value) or _constant_redirect(context, value) or re.fullmatch(fixed, value)):
            return False
    return ok


def _g3_c8_helper(context: _Context, expr: str) -> bool:
    """Rust: `expr` calls a same-file fn (one definition, never rebound, no `return`) whose tail expression is a C8
    match (`_g3_c8_match`) on a base bound inside the helper: the helper proves the property on every path."""
    e = re.sub(r"^\s*&\s*|\s*(?:\.as_str\(\)|\.to_string\(\)|\?)\s*$", "", expr.strip())
    m = re.fullmatch(r"(?P<f>[a-z_]\w*)\s*(?P<a>\(.*\))", e, re.S)
    if context.language != "rust" or not m or _call_end(m.group("a")) != len(m.group("a")):
        return False

    def calculate():
        defs = [(a, b) for n, a, b in context.index.functions(context.path) if n == m.group("f")]
        if len(defs) != 1:
            return False
        a, b = defs[0]
        text = "\n".join(context.code[a:b + 1])
        if re.search(r"(?<![\w$])return\b", _without_texts(text)):
            return False
        tail_expression = _body_rust(text)
        return bool(tail_expression) and tail_expression.startswith("match") and _g3_c8_match(context, tail_expression, b)
    return _g3_memo(context, ("c8_aj", m.group("f")), calculate)


def _g3_c8_line(sinks, context: _Context, i: int) -> bool:
    """C8 at line i: every request sink takes T (or its serialization) proven by `_g3_c8_target`."""
    if _g3_follows_redirects(context):
        return False
    logic = context.logical[i][0]
    findings = [m for p in sinks for m in p.finditer(logic)]
    if not findings:
        return False
    for m in findings:
        rest = logic[m.start():]
        if "(" not in rest:
            return False
        a = re.sub(r"^\s*&\s*", "", _first_argument(rest).strip())
        t = re.fullmatch(r"(?P<t>[A-Za-z_]\w*)(?:\.href|\.toString\(\)|\.as_str\(\)|\.to_string\(\)|\.clone\(\)|\.toURL\(\))?", a)
        if _g3_c8_helper(context, a):
            continue
        if not t or not _g3_c8_target(context, t.group("t"), i):
            return False
    return True


# ---------------------------------------------------------------- C4: resolve, check all addresses, pin

_G3_RESOLVE = {
    "python": re.compile(r"\bsocket\.getaddrinfo\(|\bgetaddrinfo\("),
    "rust": re.compile(r"\.to_socket_addrs\(\)|\blookup_host\("),
    "go": re.compile(r"\bnet\.(?:LookupIP|LookupNetIP|LookupHost)\(|\.Lookup(?:IP|NetIP|IPAddr|Host)\("),
}


def _g3_predicate_py(context: _Context, expr: str, var: str) -> bool:
    """Python predicate over loop variable `var`: `<..var..>.is_global`, or a same-file function returning it."""
    e = expr.strip()
    if re.fullmatch(r"(?:ipaddress\.ip_address\(\s*)?" + re.escape(var) + r"(?:\[[^\]\n]*\])*\s*\)?\.is_global", e):
        return True
    m = re.fullmatch(r"(?P<f>[A-Za-z_]\w*)\(\s*" + re.escape(var) + r"\s*\)", e)
    if not m or context.index is None:
        return False
    defs = [(a, b) for n, a, b in context.index.functions(context.path) if n == m.group("f")]
    if len(defs) != 1:
        return False
    body = [l.strip() for l in context.code[defs[0][0] + 1:defs[0][1] + 1] if l.strip() and not l.strip().startswith("#")]
    return len(body) == 1 and re.fullmatch(r"return\s+(?:ipaddress\.ip_address\(\s*\w+\s*\)|\w+)\.is_global", body[0]) is not None


def _g3_predicate_rust(context: _Context, body: str) -> bool:
    """Rust predicate: a closure body calling a same-file fn (or inline) covering private, loopback, link-local and
    unspecified, plus IPv6 handling."""
    text = body
    f = re.search(r"(?<![\w.:])(?P<f>[a-z_]\w*)\(", body)
    if f and context.index is not None:
        defs = [(a, b) for n, a, b in context.index.functions(context.path) if n == f.group("f")]
        if len(defs) == 1:
            text += "\n".join(context.code[defs[0][0]:defs[0][1] + 1])
    return all(re.search(p, text) for p in (r"\.is_private\(\)", r"\.is_loopback\(\)", r"\.is_link_local\(\)",
                                               r"\.is_unspecified\(\)", r"to_ipv4_mapped|to_canonical|0xfc00|0xfe80"))


def _g3_all_ok(context: _Context, clause: str, a: str) -> bool:
    """The clause holds when NOT every address of `a` passes a recognized predicate (`not all(..)`, `!a.iter().all(..)`)."""
    c, neg = _g3_negation(clause)
    if not neg:
        return False
    v = re.escape(a)
    if context.language == "python":
        m = re.fullmatch(r"all\(\s*(?P<p>.+?)\s+for\s+(?P<x>[A-Za-z_]\w*)\s+in\s+" + v + r"\s*\)", c, re.S)
        return bool(m) and _g3_predicate_py(context, m.group("p"), m.group("x"))
    if context.language == "rust":
        m = re.fullmatch(v + r"\.iter\(\)\.all\(\s*\|\s*&?(?P<x>[a-z_]\w*)\s*\|\s*(?P<p>.+)\)", c, re.S)
        return bool(m) and re.search(r"(?<![\w$])" + re.escape(m.group("x")) + r"\b", m.group("p")) is not None \
            and _g3_predicate_rust(context, m.group("p"))
    return False


def _g3_resolved(context: _Context, a: str, i: int) -> bool:
    """`a` is bound once (before line i) to a resolution, or to a comprehension over a name bound to one."""
    u = _g3_unique(context, a, i)
    rx = _G3_RESOLVE.get(context.language)
    if not u or rx is None:
        return False
    if rx.search(u[1]):
        return True
    m = re.fullmatch(r"\[.+\s+for\s+\w+\s+in\s+(?P<r>[A-Za-z_]\w*)\s*\]", u[1], re.S) if context.language == "python" else None
    v = _g3_unique(context, m.group("r"), u[0]) if m else None
    return bool(v) and rx.search(v[1]) is not None


def _g3_verified(context: _Context, a: str, i: int) -> bool:
    """C4 rules 1-2: `a` holds resolved addresses and an exiting `if` dominating line i rejects unless all pass."""
    def calculate():
        u = _g3_unique(context, a, i)
        if not u or not _g3_resolved(context, a, i):
            return False
        return any(_g3_all_ok(context, d, a) for _, c in _g3_guards(context, u[0], i)
                   for d in _disjoint(c, context.language))
    return _g3_memo(context, ("c4_ver", a, i), calculate)


def _g3_resolve_helper(context: _Context, name: str) -> bool:
    """Python: same-file helper (one definition) whose every return is the checked list or a projection of it
    (`[str(x) for x in A]`, `sorted(A)`, `list(A)`, `A`)."""
    def calculate():
        defs = [(a, b) for n, a, b in context.index.functions(context.path) if n == name]
        if len(defs) != 1 or any(_reassigns(l, name) for l in context.code):
            return False
        start_index, end = defs[0]
        returns = [(j, l.strip()[len("return"):].strip()) for j, l in enumerate(context.code[start_index:end + 1], start_index)
                    if re.match(r"\s*return\b", l)]
        if not returns:
            return False
        for j, e in returns:
            m = re.fullmatch(r"\[\s*(?:str\()?\s*(?P<x>\w+)\s*\)?\s+for\s+(?P=x)\s+in\s+(?P<a>\w+)\s*\]|"
                             r"(?:sorted|list|tuple)\(\s*(?P<b>\w+)\s*\)|(?P<c>\w+)", e)
            a = m and (m.group("a") or m.group("b") or m.group("c"))
            if not a or not _g3_verified(context, a, j):
                return False
        return True
    return _g3_memo(context, ("c4_aj", name), calculate)


def _g3_pinned(context: _Context, e: str, i: int, level: int = 0) -> bool:
    """C4 rule 4: `e` is an element of a checked address list (`A[k]`, `sorted(A)[k]`, `next(iter(A))`, Rust
    `&A[k]`/`&A[..]`/`A.as_slice()`), a helper result as such, or a local name bound once to one."""
    x = re.sub(r"^\s*&\s*\*?\s*", "", e.strip())
    m = re.fullmatch(r"(?:sorted\(\s*(?P<s>.+?)\s*\)|(?P<a>[A-Za-z_]\w*(?:\([^()]*\))?))\s*\[\s*(?:\d+|\.\.)?\s*\]|"
                     r"next\(\s*iter\(\s*(?P<n>.+?)\s*\)\s*\)|(?P<r>[A-Za-z_]\w*)\.as_slice\(\)|(?P<v>[A-Za-z_]\w*)", x)
    if not m:
        return False
    target = m.group("s") or m.group("a") or m.group("n") or m.group("r")
    if target:
        f = re.fullmatch(r"(?P<f>[A-Za-z_]\w*)\(.*\)", target)
        if f and context.language == "python":
            return _g3_resolve_helper(context, f.group("f"))
        return re.fullmatch(r"[A-Za-z_]\w*", target) is not None and _g3_verified(context, target, i)
    v = m.group("v")
    if context.language == "rust" and level == 0 and e.strip().startswith("&") and _g3_verified(context, v, i):
        return True  # &A: every address of A is checked (connect tries them in order)
    u = _g3_unique(context, v, i)
    return level == 0 and bool(u) and _g3_pinned(context, u[1], u[0], 1)


def _g3_c4_line(sinks, context: _Context, i: int) -> bool:
    """C4 at line i: every sink connects to a pinned checked address (Python socket/HTTP(S)Connection/urllib3 pool
    with redirects off; Rust TcpStream::connect[_timeout])."""
    def calculate():
        logic, lang = context.logical[i][0], context.language
        findings = [m for p in sinks for m in p.finditer(logic)]
        if not findings or lang not in ("python", "rust"):
            return False
        for m in findings:
            rest = logic[m.start():]
            if "(" not in rest:
                return False
            args = [a.strip() for a in _arguments(rest)]
            call = rest[:rest.find("(")]
            if lang == "rust":
                if not re.match(r"(?:std::net::)?TcpStream::connect(?:_timeout)?$", call.strip()) or not args \
                        or not _g3_pinned(context, args[0], i):
                    return False
                continue
            if re.search(r"create_connection$", call.strip()):
                tuple_value = re.fullmatch(r"\(\s*(?P<h>[^,()]+(?:\([^()]*\))?(?:\[[^\]]*\])?)\s*,.*\)", args[0] if args else "", re.S)
                if not tuple_value or not _g3_pinned(context, tuple_value.group("h"), i):
                    return False
                continue
            if re.search(r"HTTPS?Connection$", call.strip()):
                if not args or not _g3_pinned(context, args[0], i):
                    return False
                continue
            k = re.fullmatch(r"(?:self\.)?(?P<k>[A-Za-z_]\w*)\.(?:request|urlopen)", call.strip())
            u = _g3_unique(context, k.group("k"), i) if k else None
            pool = re.fullmatch(r"(?:urllib3\.)?(?:connectionpool\.)?HTTPS?ConnectionPool\((?P<a>.*)\)", u[1], re.S) if u else None
            if not pool:
                return False
            pargs = [a.strip() for a in _arguments(u[1][u[1].find("("):])]
            if not pargs or "=" in pargs[0] or not _g3_pinned(context, pargs[0], u[0]):
                return False
            if not (any(re.fullmatch(r"retries\s*=\s*False", a) for a in pargs)
                    or any(re.fullmatch(r"redirect\s*=\s*False", a) for a in args)):
                return False
        return True
    return _g3_memo(context, ("c4", i), calculate)


# ---------------------------------------------------------------- C5: connect-time IP validation hook (Go)

def _g3_go_block(context: _Context, name: str) -> str | None:
    """Text of the single binding of Go name `name` in the file (composite literal joined), or None."""
    bindings = _g3_bindings(context, name, 0, len(context.code) - 1)
    if len(bindings) != 1 or context.index is None or _g3_mutators(context, name)[1] - {context.path}:
        return None
    return _g3_rhs(context, name, bindings[0])


def _g3_control_go(context: _Context, name: str) -> bool:
    """C5 rule 3: same-file func `name` parses its address and returns an error when the ip is nil or loopback,
    private, link-local unicast or unspecified (no earlier `return nil`)."""
    def calculate():
        defs = [(a, b) for n, a, b in context.index.functions(context.path) if n == name]
        if len(defs) != 1:
            return False
        start_index, end = defs[0]
        body = "\n".join(context.code[start_index:end + 1])
        if not re.search(r"net\.SplitHostPort\(|netip\.ParseAddrPort\(", body):
            return False
        for h in range(start_index + 1, end):
            r = _g3_if_that_exits(context, h)
            if r is None:
                if re.match(r"\s*return\s+nil\b", context.code[h]):
                    return False
                continue
            body_if = " ".join(context.code[h:r[1] + 1])
            if not re.search(r"\breturn\s+(?:errors\.New|fmt\.Errorf)\(", body_if):
                continue
            ds = _disjoint(r[0], "go")
            ip = next((m.group(1) for d in ds for m in [re.fullmatch(r"(\w+)\s*==\s*nil", d.strip())] if m and m.group(1) != "err"), None)
            if ip is None and not any(re.fullmatch(r"!\s*(\w+)\.IsValid\(\)", d.strip()) for d in ds):
                continue
            ip = ip or next(m.group(1) for d in ds for m in [re.fullmatch(r"!\s*(\w+)\.IsValid\(\)", d.strip())] if m)
            if all(any(re.fullmatch(re.escape(ip) + r"\." + f + r"\(\)", d.strip()) for d in ds)
                   for f in ("IsLoopback", "IsPrivate", "IsLinkLocalUnicast", "IsUnspecified")):
                return True
            return False
        return False
    return _g3_memo(context, ("c5_ctl", name), calculate)


def _g3_client_go(context: _Context, name: str) -> bool:
    """C5 rules 1-2: Go client `name` (single binding) is `&http.Client{.. Transport: &http.Transport{DialContext:
    (&net.Dialer{.. Control: F}).DialContext ..}}` (Transport/Dialer possibly through one named binding each), with no
    Proxy other than nil."""
    def calculate():
        rhs = _g3_go_block(context, name)
        if not rhs or not re.match(r"&?http\.Client\s*\{", rhs):
            return False
        tr = re.search(r"\bTransport\s*:\s*(?P<t>&?http\.Transport\s*\{|[A-Za-z_]\w*\s*[,}])", rhs)
        if not tr:
            return False
        transport = rhs[tr.start("t"):] if "{" in tr.group("t") else _g3_go_block(context, tr.group("t").rstrip(",} "))
        if not transport or not re.match(r"&?http\.Transport\s*\{", transport):
            return False
        a = transport.find("{")
        transport = transport[:a + _end_grouping(transport[a:])]
        proxy = re.search(r"\bProxy\s*:\s*(?P<p>[^,}]+)", transport)
        if proxy and proxy.group("p").strip() != "nil":
            return False
        dial = re.search(r"\bDialContext\s*:\s*(?:\(\s*&?net\.Dialer\s*(?P<d>\{.*?\})\s*\)|(?P<v>[A-Za-z_]\w*))\.DialContext\b",
                         transport, re.S)
        if not dial or re.search(r"\bDial\s*:|DialTLS", transport):
            return False
        dialer = dial.group("d")
        if dialer is None:
            d = _g3_go_block(context, dial.group("v"))
            dialer = d if d and re.match(r"&?net\.Dialer\s*\{", d) else None
        ctl = re.search(r"\bControl(?:Context)?\s*:\s*(?P<f>[A-Za-z_]\w*)\s*[,}]", dialer or "")
        return bool(ctl) and _g3_control_go(context, ctl.group("f"))
    return _g3_memo(context, ("c5_cli", name), calculate)


def _g3_def_ts(context: _Context, name: str) -> str | None:
    """Text of the only same-file TS definition of `name` (function or const arrow), or None."""
    defs = [(a, b) for n, a, b in context.index.functions(context.path) if n == name]
    if len(defs) != 1 or len(_g3_bindings(context, name, 0, len(context.code) - 1)) > 1:
        return None
    a, b = defs[0]
    if re.match(r"\s*(?:export\s+)?const\s+" + re.escape(name) + r"\b[^{]*=>[^{]*;\s*$", context.code[a]):
        b = a  # one-line arrow: its body ends on its own line
    return "\n".join(context.code[a:b + 1])


def _g3_predicate_ts(context: _Context, expr: str, var: str) -> bool:
    """TS address predicate over `var`: a same-file function recognized by body (ipaddr.js `range() === "unicast"`,
    or private + loopback + link-local checks) applied to `var` / `var.address`."""
    m = re.fullmatch(r"(?P<f>[A-Za-z_$][\w$]*)\(\s*" + re.escape(var) + r"(?:\.address)?\s*\)", expr.strip())
    body = _g3_def_ts(context, m.group("f")) if m else None
    if not body:
        return False
    return re.search(r"\.range\(\)\s*===?\s*[\"']unicast[\"']", body) is not None or all(
        re.search(p, body, re.I) for p in (r"private", r"loopback", r"link-?local"))


def _g3_lookup_ts(context: _Context, name: str) -> bool:
    """C5 (TS) rule 2: same-file lookup `name` calls `dns.lookup(h, {all: true}, ..)` and fails (returns the callback
    with an Error) unless `.every(pred)` holds over the addresses."""
    def calculate():
        body = _g3_def_ts(context, name)
        if not body or not re.search(r"\bdns\.(?:promises\.)?lookup\([^;]*?\ball\s*:\s*true\b", body, re.S) \
                or re.search(r"\.some\(", body):
            return False
        defs = [(a, b) for n, a, b in context.index.functions(context.path) if n == name]
        for h in range(defs[0][0], defs[0][1] + 1):
            r = _g3_if_that_exits(context, h) if _IF_SIMPLE.match(context.code[h]) else None
            if not r or "new Error(" not in " ".join(context.code[h:r[1] + 1]):
                continue
            for d in _disjoint(r[0], "typescript"):
                c, neg = _g3_negation(d)
                e = re.fullmatch(r"[\w$.]+\.every\(\s*\(?\s*(?P<x>[A-Za-z_$][\w$]*)\s*(?::[^)=]*)?\)?\s*=>\s*(?P<p>.+)\)", c, re.S)
                if neg and e and _g3_predicate_ts(context, e.group("p"), e.group("x")):
                    return True
        return False
    return _g3_memo(context, ("c5_ts_lookup", name), calculate)


def _g3_literal_ip_ts(context: _Context, u: str, i: int) -> bool:
    """C5 (TS) rule 3: `u` is a local `new URL(..)` and an exiting `if` dominating line i rejects an IP-literal host
    that fails the predicate (`net.isIP(H) && !pred(H)`, H = u.hostname or a local alias of it)."""
    j = _g3_parsed(context, u, i)
    if j is None:
        return False
    for h, cond in _g3_guards(context, j, i):
        for d in _disjoint(cond, "typescript"):
            parts = _datasets(_without_parentheses_external(d), "typescript")
            if len(parts) != 2:
                continue
            ip = re.fullmatch(r"(?:net\.)?isIP(?:v4|v6)?\(\s*(?P<h>[^()]+?)\s*\)", parts[0].strip())
            c, neg = _g3_negation(parts[1])
            if not ip or not neg or not _g3_predicate_ts(context, c, ip.group("h")):
                continue
            hh = ip.group("h")
            target = hh if re.fullmatch(re.escape(u) + r"\.hostname", hh) else None
            host_alias = _g3_unique(context, hh, h) if target is None and re.fullmatch(r"[A-Za-z_$][\w$]*", hh) else None
            if target or host_alias and re.fullmatch(re.escape(u) + r"\.hostname(?:\.replace\([^()]*\))?", host_alias[1]):
                return True
    return False


def _g3_c5_ts(sinks, context: _Context, i: int) -> bool:
    """C5 at line i (TS/Node): every sink is core `http(s).get/request(U, {lookup: F | agent: A})` with F proven by
    `_g3_lookup_ts` (directly or through `A = new http(s).Agent({lookup: F})`), and U's IP literals rejected first."""
    logic = context.logical[i][0]
    findings = [m for p in sinks for m in p.finditer(logic)]
    if not findings:
        return False
    for m in findings:
        call = re.search(r"(?<![\w$.])https?\.(?:get|request)\($", logic[:m.end()])
        if call is None and logic[m.start()] == ".":
            call = re.search(r"(?<![\w$.])https?$", logic[:m.start()])
        if call is None:
            return False
        rest = logic[call.start():]
        args = [a.strip() for a in _arguments(rest)]
        opts = next((a for a in args[1:] if a.startswith("{")), None)
        if not args or opts is None or not re.fullmatch(r"[A-Za-z_$][\w$]*", args[0]):
            return False
        f = re.search(r"(?<![\w$])lookup\s*:\s*(?P<f>[A-Za-z_$][\w$]*)", opts)
        if f is None:
            a = re.search(r"(?<![\w$])agent\s*:\s*(?P<a>[A-Za-z_$][\w$]*)", opts)
            agent_def = _g3_def_agent(context, a.group("a")) if a else None
            f = re.search(r"(?<![\w$])lookup\s*:\s*(?P<f>[A-Za-z_$][\w$]*)", agent_def or "")
        if not f or not _g3_lookup_ts(context, f.group("f")) or not _g3_literal_ip_ts(context, args[0], i):
            return False
    return True


def _g3_def_agent(context: _Context, name: str) -> str | None:
    """Options text of `const nome = new http(s).Agent({..})` bound once in the file."""
    bindings = _g3_bindings(context, name, 0, len(context.code) - 1)
    rhs = _g3_rhs(context, name, bindings[0]) if len(bindings) == 1 else None
    m = re.fullmatch(r"new\s+https?\.Agent\(\s*(?P<o>\{.*\})\s*\)", rhs or "", re.S)
    return m.group("o") if m else None


def _g3_c5_line(sinks, context: _Context, i: int) -> bool:
    """C5 at line i (Go): every sink is a method call on a hooked client, or the `http.NewRequest` binding of a request
    only ever sent through such a client."""
    if context.language == "typescript":
        return _g3_memo(context, ("c5_ts", i), lambda: _g3_c5_ts(sinks, context, i))
    if context.language != "go":
        return False
    logic = context.logical[i][0]
    findings = [m for p in sinks for m in p.finditer(logic)]
    if not findings:
        return False
    for m in findings:
        call = re.match(r"(?P<k>[A-Za-z_]\w*)\.(?:Get|Post|Head|PostForm|Do)\(", logic[m.start():])
        if call:
            if not _g3_client_go(context, call.group("k")):
                return False
            continue
        req = re.match(r"^\s*(?P<r>[A-Za-z_]\w*)\s*,\s*\w+\s*:?=\s*http\.NewRequest(?:WithContext)?\(", logic)
        if not req:
            return False
        start_index, end, own = _g3_scope(context, i)
        usage = re.compile(r"(?<![\w$.])" + re.escape(req.group("r")) + r"\b")
        sends = [k for k in range(i + 1, end + 1) if usage.search(_without_texts(context.code[k]))]
        if not own or not sends or not all(
                re.search(r"(?<![\w$.])(?P<k>[A-Za-z_]\w*)\.Do\(\s*" + re.escape(req.group("r")) + r"\s*\)", context.code[k])
                and _g3_client_go(context, re.search(r"(?<![\w$.])(?P<k>[A-Za-z_]\w*)\.Do\(", context.code[k]).group("k"))
                or re.match(r"\s*" + re.escape(req.group("r")) + r"\.Header\.(?:Set|Add)\(", context.code[k])
                for k in sends):
            return False
    return True


# ---------------------------------------------------------------- C9: custom XML entity resolver without I/O

_G3_IO = {
    "rust": re.compile(r"\bstd::fs\b|\bfs::|\bFile::open\b|\bread_to_string\b|\binclude_(?:str|bytes)!|\breqwest\b|"
                       r"\bureq\b|\bTcpStream\b|\bUdpSocket\b|\bCommand::|\bstd::process\b|\bhyper::|\bsurf::|\bisahc\b|"
                       r"\battohttpc\b|\bcurl::|\bOpenOptions\b"),
}


def _g3_impl_rust(context: _Context, kind: str) -> str | None:
    """Text of the only `impl EntityResolver for tipo` block in the analysed files (plus the bodies of same-file fns it
    calls, one level), or None. Computed once per selection."""
    return _g3_memo_selection(context, ("impl", kind), lambda: _g3_impl_rust_calc(context, kind))


def _g3_impl_rust_calc(context: _Context, kind: str) -> str | None:
    blocks = []
    for c in sorted(context.index.with_word(kind)):
        if context.index.files[c][0] != "rust":
            continue
        code = context.index.code(c)
        _g3_spend(context, code)
        for j, l in enumerate(code):
            if re.match(r"\s*impl(?:<[^>\n]*>)?\s+(?:quick_xml::de::)?EntityResolver\s+for\s+" + re.escape(kind) + r"\b", l):
                end = _end_keys(code, j)
                text = "\n".join(code[j:end + 1])
                for f in set(re.findall(r"(?:self\.|Self::|(?<![\w.:]))([a-z_]\w*)\s*\(", text)):
                    for n, a, b in context.index.functions(c):
                        if n == f and not (j <= a <= end):
                            text += "\n" + "\n".join(code[a:b + 1])
                blocks.append(text)
    return blocks[0] if len(blocks) == 1 else None


def _g3_c9_line(sinks, context: _Context, i: int) -> bool:
    """C9 at line i (Rust quick-xml): every `from_{str,reader}_with_resolver(.., R)` / `.with_resolver(R)` passes a
    resolver whose type's `impl EntityResolver` (in the analysed files) does no file, network or process I/O."""
    if context.language != "rust":
        return False
    logic = context.logical[i][0]
    findings = [m for p in sinks for m in p.finditer(logic)]
    uses = list(re.finditer(r"(?:from_str_with_resolver|from_reader_with_resolver|with_resolver)\(", logic))
    if not findings or not uses or any(not any(u.start() <= m.start() < u.end() or m.start() <= u.start() < m.end()
                                              for u in uses) for m in findings):
        return False
    for u in uses:
        args = [a.strip() for a in _arguments(logic[u.end() - 1:])]
        r = args[-1] if args else ""
        t = re.fullmatch(r"&?(?:mut\s+)?(?P<t>[A-Z]\w*)(?:::(?:default|new)\([^()]*\)|\s*\{[^{}]*\})?", r)
        if not t:
            v = _g3_unique(context, re.sub(r"^&\s*(?:mut\s+)?", "", r), i)
            t = re.fullmatch(r"(?P<t>[A-Z]\w*)(?:::(?:default|new)\([^()]*\)|\s*\{[^{}]*\})?", v[1]) if v else None
        block = _g3_impl_rust(context, t.group("t")) if t else None
        if block is None or _G3_IO["rust"].search(block):
            return False
    return True


# ---------------------------------------------------------------- C7: option-object merge order (TS)

_G3_DANGEROUS = {"noent": "true", "dtdload": "true", "nonet": "false", "dtdvalid": "true"}


def _g3_object_base(context: _Context, code: list[str], name: str, keys: set[str]) -> bool:
    """File-level `const nome = { .. }` literal, bound once, never mutated, setting every key of `keys` safe."""
    bindings = [j for j, l in enumerate(code) if _reassigns(l, name)]
    if len(bindings) != 1 or not re.match(r"\s*(?:export\s+)?const\s+" + re.escape(name) + r"\b", code[bindings[0]]):
        return False
    text, _ = _g3_statement(code, bindings[0])
    m = re.search(r"=\s*(?:Object\.freeze\(\s*)?(?P<o>\{.*\})", text, re.S)
    if not m or re.search(r"\.\.\.", m.group("o")):
        return False
    n = re.escape(name)
    if any(re.search(r"(?<![\w$.])" + n + r"\s*(?:\.\s*\w+|\[[^\]\n]*\])\s*=(?!=)|Object\.assign\(\s*" + n + r"\b", l)
           for l in code):
        return False
    return all(re.search(r"(?<![\w$])" + k + r"\s*:\s*" + ("false" if v == "true" else "true") + r"\b", m.group("o"))
               for k, v in _G3_DANGEROUS.items() if k in keys)


def _g3_merge_safe(context: _Context, code: list[str], k: str, start_index: int, end: int, keys: set[str]) -> bool:
    """Inside G (lines ini..fim) parameter k reaches a libxmljs parse only as `...k` followed in the same options object
    by `...BASE` (safe constant) or explicit safe keys, or `Object.assign({}, k, BASE)`; no other use of k."""
    body = "\n".join(code[start_index + 1:end + 1])
    uses = [u for u in re.finditer(r"(?<![\w$])" + re.escape(k) + r"\b", body)
            if body[max(0, u.start() - 3):u.start()] == "..." or not body[:u.start()].endswith(".")]
    if not uses:
        return False
    ok = 0
    for parse in re.finditer(r"\b(?:libxmljs2?\.)?(?:parseXml|parseXmlString|parseXmlAsync|parseHtml)\(", body):
        args = _arguments(body[parse.end() - 1:])
        if len(args) != 2:
            continue
        o = args[1].strip()
        spread = re.fullmatch(r"\{(?P<i>.*)\}", o, re.S)
        if spread:
            items = [x.strip() for x in _arguments("(" + spread.group("i") + ")") if x.strip()]
        else:
            a = re.fullmatch(r"Object\.assign\((?P<i>.*)\)", o, re.S)
            if not a:
                continue
            items = ["..." + x.strip() for x in _arguments("(" + a.group("i") + ")")]
            if not items or items[0] != "...{}":
                continue
            items = items[1:]
        if ("..." + k) not in items:
            continue
        after = items[items.index("..." + k) + 1:]
        protected = set()
        for x in after:
            b = re.fullmatch(r"\.\.\.(?P<b>[A-Za-z_$][\w$]*)", x)
            if b and _g3_object_base(context, code, b.group("b"), keys):
                protected |= keys
            kv = re.fullmatch(r"(?P<c>\w+)\s*:\s*(?P<v>true|false)", x)
            if kv and kv.group("c") in _G3_DANGEROUS and kv.group("v") != _G3_DANGEROUS[kv.group("c")]:
                protected.add(kv.group("c"))
            if kv and kv.group("c") in _G3_DANGEROUS and kv.group("v") == _G3_DANGEROUS[kv.group("c")]:
                protected.discard(kv.group("c"))
        if not keys <= protected:
            return False
        ok += 1
    return ok > 0 and ok == len(uses)


def _g3_c7_line(sinks, context: _Context, i: int) -> bool:
    """C7 at line i (TS): every sink is a dangerous option literal inside an object passed as argument k to a function
    G of the analysed files (one definition) that merges k under a safe constant (`_g3_merge_safe`)."""
    if context.language != "typescript" or context.index is None:
        return False
    logic = context.logical[i][0]
    findings = [m for p in sinks for m in p.finditer(logic)]
    call = re.search(r"(?<![\w$.])(?P<g>[A-Za-z_$][\w$]*)\(", logic)
    if not findings or not call:
        return False
    for call in re.finditer(r"(?<![\w$.])(?P<g>[A-Za-z_$][\w$]*)\(", logic):
        end = call.start() + _call_end(logic[call.start():])
        inside = [m for m in findings if call.end() <= m.start() < end]
        if len(inside) != len(findings):
            continue
        args = _arguments(logic[call.end() - 1:end])
        pos = next((n for n, a in enumerate(args) if all(re.search(re.escape(m.group(0)), a) for m in findings)
                    and re.fullmatch(r"\s*\{[^{}]*\}\s*", a)), None)
        if pos is None:
            return False
        keys = {c for c, v in _G3_DANGEROUS.items() if re.search(r"(?<![\w$])" + c + r"\s*:\s*" + v + r"\b", args[pos])}
        if re.search(r"\.\.\.|\b(?!(?:noent|dtdload|nonet|dtdvalid|noblanks|nocdata|recover|huge|nowarning|noerror|"
                     r"baseUrl|encoding|dtdattr|doctype|implied|nonsclean|nsclean|nobasefix|ignore_enc|xinclude|"
                     r"noxincnode|compact|old10|nodict|oldsax|cdata|pedantic)\s*:)\w+\s*:", args[pos]):
            return False
        g = call.group("g")
        return _g3_memo_selection(context, ("c7", g, pos, frozenset(keys)), lambda: _g3_c7_function(context, g, pos, keys))
    return False


def _g3_c7_function(context: _Context, g: str, pos: int, keys: set[str]) -> bool:
    """The only TS definition of `g` in the analysed files merges its parameter `pos` safely (once per selection)."""
    defs = []
    for c in sorted(context.index.with_word(g)):
        if context.index.files[c][0] != "typescript":
            continue
        code = context.index.code(c)
        _g3_spend(context, code)
        defs += [(code, a, b) for n, a, b in context.index.functions(c) if n == g]
    if len(defs) != 1:
        return False
    code, a, b = defs[0]
    params = _parameters("typescript", code, a, g)
    return len(params) > pos and _g3_merge_safe(context, code, params[pos], a, b, keys)


# ---------------------------------------------------------------- G3 hook

# Trigger tokens per class: every group needs one of its substrings in the file, else the class never runs (no
# whole-file scan, no charge). C7's sink file holds the dangerous option literal; the merge may live in a helper file.
_G3_TRIGGERS = {
    "c1": (("urlsplit(", "urlparse(", "URI(", "URI.create(", "URL(", "url.Parse", "Url::parse("),
           (".hostname", ".getHost(", ".Hostname(", ".host_str(", ".host")),
    "c8": ((".join(", "new URL(", "urljoin(", ".resolve("), ("origin", "netloc", "getHost", "urlsplit(", "urlparse(")),
    "c4": (("getaddrinfo(", "to_socket_addrs(", "lookup_host(", "LookupIP", "LookupNetIP", "LookupHost", "dns.lookup",
            "getAllByName"),),
    "c5": (("Control", "lookup"),),
    "c9": (("esolver",),),
    "c7": (("noent", "dtdload", "nonet", "dtdvalid"),),
}


def _g3_trigger(context: _Context, class_name: str) -> bool:
    """Cheap substring precheck of the class trigger tokens, once per file."""
    return _g3_memo(context, ("gatilho", class_name),
                    lambda: all(any(s in context.text for s in group) for group in _G3_TRIGGERS[class_name]))


def _g3_credit(sinks, context: _Context, i: int) -> bool:
    """G3 entry point (ssrf_xxe_redirect only): C1, C8, C4, C5, C9 or C7 clears the sink line i."""
    if context.lens is None or context.lens.id != "ssrf_xxe_redirect" or not _g3_integer(context):
        return False
    classes = (("c1", _g3_c1_line), ("c8", _g3_c8_line), ("c4", _g3_c4_line), ("c5", _g3_c5_line),
               ("c9", _g3_c9_line), ("c7", _g3_c7_line))
    return any(_g3_trigger(context, c) and f(sinks, context, i) for c, f in classes)


def select(texts_by_path: dict[str, str]) -> Selection:
    """Select lenses whose sink signals occur in already-authorized, in-memory source text."""
    if not isinstance(texts_by_path, dict) or not all(
            isinstance(c, str) and isinstance(t, str) for c, t in texts_by_path.items()):
        raise ValueError("Informe um dicionário caminho → texto já lido do inventário autorizado.")
    all_items, signals, omitted, files = load(), {}, [], {}
    for path in sorted(texts_by_path):
        language = _language(path)
        if language is None:
            omitted.append(path)
            continue
        files[path] = (language, [_trim(line) for line in texts_by_path[path].splitlines()])
    exhausted = False
    index = _Index(files, time.monotonic() + TIME_BUDGET_SECONDS, WORK_BUDGET)
    for path, (language, lines) in files.items():
        logical = [_logic(lines, i) for i in range(len(lines))]
        for item in all_items:
            try:
                index.spend(0)
                signals.setdefault(item.id, []).extend(_findings(item, language, path, lines, logical, index))
            except _Exhausted:
                exhausted = True
                break
        if exhausted:
            break
    try:
        if exhausted or index.exhausted():
            raise _Exhausted
        _wrappers(files, signals, index)
    except _Exhausted:
        exhausted = True
    selected = tuple(l for l in all_items
                       if (exhausted and files) or any(s.role == "sink" for s in signals.get(l.id, ())))
    return Selection(selected, {l.id: tuple(signals.get(l.id, ())) for l in selected}, tuple(omitted),
                   index=bool(files) and not selected, exhausted=exhausted and bool(files))


def _block(item: Lens) -> str:
    cwes = ", ".join(f"CWE-{c}" for c in item.cwes)
    lines = [f"[{item.id}] {item.title} ({cwes})"]
    lines += [f"- {i.role}: {i.text}" for i in item.checklist]
    lines.append("- Controles esperados: " + "; ".join(item.controls) + ".")
    lines += [f"- Hipótese para verificação humana: {h}" for h in item.human_hypotheses]
    return "\n".join(lines)


def text_index() -> str:
    """Compact index of every lens (title plus one-line checklist) for selections without signals."""
    lines = [_HEADER_INDEX] + [f"[{l.id}] {l.title}: {l.summary}" for l in load()]
    text = "\n".join(lines)
    _require(len(text.encode("utf-8")) <= INDEX_BUDGET_BYTES, "índice acima do orçamento")
    return text


def focus(lenses: Iterable[Lens], *, budget_bytes: int = DEFAULT_FOCUS_BUDGET_BYTES, index: bool = False) -> str:
    """Render lens guidance for case_focus, cutting lower-priority lenses to fit the byte budget.

    With no lens and indice=True (Selection.indice), return the compact index instead of "".
    """
    ordered = sorted(dict.fromkeys(lenses), key=lambda l: (l.priority, l.id))
    if not ordered:
        return text_index() if index else ""
    blocks = [_block(item) for item in ordered]
    for count in range(len(blocks), -1, -1):
        parts = [_HEADER, *blocks[:count]]
        if count < len(blocks):
            parts.append("Lentes omitidas pelo orçamento: " + ", ".join(l.id for l in ordered[count:]) + ".")
        text = "\n".join(parts)
        if len(text.encode("utf-8")) <= budget_bytes:
            return text
    raise ValueError("Orçamento de bytes insuficiente para o foco das lentes.")
