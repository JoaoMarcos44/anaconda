"""Shared patterns for assignments, control flow and literal formats."""
from __future__ import annotations

import re
from functools import lru_cache

from .catalog import VARIABLE_MARKER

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


@lru_cache(maxsize=4096)
def _compile(model: str, value: str) -> re.Pattern:
    return re.compile(model.replace(VARIABLE_MARKER, re.escape(value)))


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
NEUTRALIZATION_COST = 20
