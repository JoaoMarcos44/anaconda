"""Classify code, comments and literals across an entire file while preserving line numbers.

Python uses tokenize. The remaining supported languages use stateful scanning. Code must
contain an identifier or keyword outside comments and literals. Failed classification leaves
no citable lines. Guard recognition and text classification are heuristic.
"""
from __future__ import annotations

from dataclasses import dataclass
import io
import re
import tokenize
import unicodedata

from . import lenses


_NOT_CODE_PY = frozenset(getattr(tokenize, name) for name in (
    "STRING", "COMMENT", "NL", "NEWLINE", "INDENT", "DEDENT", "ENDMARKER", "ENCODING",
    "FSTRING_START", "FSTRING_MIDDLE", "FSTRING_END", "TSTRING_START", "TSTRING_MIDDLE", "TSTRING_END",
) if hasattr(tokenize, name))
_RAW_RUST = re.compile(r'[bc]?r(#*)"')
_CHAR = re.compile(r"'(?:\\.[^'\n]{0,10}|[^\\'\n])'")


_LITERAL_PY = frozenset(getattr(tokenize, name) for name in (
    "STRING", "FSTRING_START", "FSTRING_MIDDLE", "FSTRING_END", "TSTRING_START", "TSTRING_MIDDLE", "TSTRING_END",
) if hasattr(tokenize, name))
_NEUTRAL_PY = frozenset((tokenize.NL, tokenize.COMMENT, tokenize.INDENT, tokenize.DEDENT, tokenize.NEWLINE,
                        tokenize.ENCODING, tokenize.ENDMARKER))
_COMMENT_LINE = re.compile(r"\A\s*(?:#|;|//|<!--|--|%|REM\b|rem\b)")


_IDENTIFIER = re.compile(r"[A-Za-z_]\w*")


@dataclass(frozen=True)
class Views:
    code: tuple[str, ...]           # Comments and literals removed.
    without_comments: tuple[str, ...]  # Comments removed.
    display: tuple[str, ...] = ()    # Displayed lines without comments or standalone strings.
    ok: bool = True                   # Failed classification prevents submission.
    citable: bool = True              # Configuration and unsupported languages have no citable lines.

    def is_code(self, n: int) -> bool:
        """Check for an identifier or keyword after removing comments and literals."""
        return self.citable and 1 <= n <= len(self.code) and _IDENTIFIER.search(self.code[n - 1]) is not None


def _empty(lines: list[str]) -> Views:
    white = tuple("" for _ in lines)
    return Views(white, white, white, ok=False, citable=False)


def _text_pure(lines: list[str]) -> Views:
    """Hide full-line comments in configuration and unsupported languages. No line is citable."""
    display = tuple("" if _COMMENT_LINE.match(l) else l.rstrip() for l in lines)
    return Views(display, display, display, citable=False)


def _delete_span(target: list[list[str]], start: tuple[int, int], end: tuple[int, int]) -> None:
    (l1, c1), (l2, c2) = start, end
    for l in range(l1, l2 + 1):
        if not 1 <= l <= len(target):
            continue
        a = c1 if l == l1 else 0
        b = c2 if l == l2 else len(target[l - 1])
        target[l - 1][a:b] = [" "] * (len(target[l - 1][a:b]))


def _python(lines: list[str]) -> Views:
    code = [[" "] * len(l) for l in lines]
    without_comments = [list(l) for l in lines]
    display = [list(l) for l in lines]
    logic: list = []
    try:
        for tok in tokenize.generate_tokens(io.StringIO("\n".join(lines) + "\n").readline):
            (l1, c1), (l2, c2) = tok.start, tok.end
            if tok.type == tokenize.COMMENT:
                _delete_span(without_comments, tok.start, tok.end)
                _delete_span(display, tok.start, tok.end)
            elif tok.type not in _NOT_CODE_PY and l1 == l2 and 1 <= l1 <= len(lines):
                code[l1 - 1][c1:c2] = list(tok.string)
            if tok.type in (tokenize.NEWLINE, tokenize.ENDMARKER):
                significant = [t for t in logic if t.type not in _NEUTRAL_PY]
                if significant and all(t.type in _LITERAL_PY for t in significant):
                    _delete_span(display, significant[0].start, significant[-1].end)  # docstring or standalone string
                logic = []
            else:
                logic.append(tok)
    except (tokenize.TokenError, SyntaxError, ValueError):
        return _empty(lines)
    return Views(tuple("".join(l) for l in code), tuple("".join(l) for l in without_comments),
                  tuple("".join(l).rstrip() for l in display))


def _end_quotes(t: str, i: int, quote: str, multiline: bool) -> int:
    j, n = i + 1, len(t)
    while j < n:
        if t[j] == "\\":
            j += 2
            continue
        if t[j] == quote:
            return j + 1
        if t[j] == "\n" and not multiline:
            return j
        j += 1
    return n


_BEFORE_OF_REGEX = frozenset("(,=:[!&|?{};")
_WORD_BEFORE_OF_REGEX = re.compile(r"(?<![\w$])(?:return|typeof)\s*\Z")


def _end_regex_ts(t: str, i: int) -> int | None:
    """Return the end of a TypeScript or JavaScript regex starting at slash i, if present."""
    k = i - 1
    while k >= 0 and t[k] in " \t\r":
        k -= 1
    if not (k < 0 or t[k] == "\n" or t[k] in _BEFORE_OF_REGEX
            or _WORD_BEFORE_OF_REGEX.search(t, max(0, i - 16), i)):
        return None
    j, n, class_name = i + 1, len(t), False
    while j < n and t[j] != "\n":
        if t[j] == "\\":
            j += 2
            continue
        if t[j] == "[":
            class_name = True
        elif t[j] == "]":
            class_name = False
        elif t[j] == "/" and not class_name:
            j += 1
            while j < n and t[j].isalpha():
                j += 1
            return j
        j += 1
    return None


def _end_block(t: str, i: int, nested: bool) -> int:
    """Find the end of the block comment at i, tracking nested comments in Rust."""
    if not nested:
        j = t.find("*/", i + 2)
        return len(t) if j < 0 else j + 2
    depth, j, n = 1, i + 2, len(t)
    while j < n and depth:
        if t.startswith("/*", j):
            depth, j = depth + 1, j + 2
        elif t.startswith("*/", j):
            depth, j = depth - 1, j + 2
        else:
            j += 1
    return j


def _prefix_rust(t: str, i: int, language: str) -> int:
    """Include the b or c prefix when identifying Rust literals."""
    if language == "rust" and i and t[i - 1] in "bc" and not (i > 1 and (t[i - 2].isalnum() or t[i - 2] == "_")):
        return i - 1
    return i


def _c(lines: list[str], language: str) -> Views:
    t = "\n".join(lines)
    n = len(t)
    code, without_comments = list(t), list(t)

    def delete(target, a, b):
        for k in range(a, min(b, n)):
            if t[k] != "\n":
                target[k] = " "
    i = 0
    while i < n:
        c = t[i]
        if t.startswith("//", i):
            j = t.find("\n", i)
            j = n if j < 0 else j
            delete(code, i, j), delete(without_comments, i, j)
        elif t.startswith("/*", i):
            j = _end_block(t, i, language == "rust")
            delete(code, i, j), delete(without_comments, i, j)
        elif c == "/" and language == "typescript" and (j := _end_regex_ts(t, i)) is not None:
            delete(code, i, j)
        elif language == "rust" and (m := _RAW_RUST.match(t, i)) and not (i and (t[i - 1].isalnum() or t[i - 1] == "_")):
            end = '"' + m.group(1)
            j = t.find(end, m.end())
            j = n if j < 0 else j + len(end)
            delete(code, i, j)
        elif language == "java" and t.startswith('"""', i):
            j = t.find('"""', i + 3)
            j = n if j < 0 else j + 3
            delete(code, i, j)
        elif c == "`" and language == "go":
            j = t.find("`", i + 1)
            j = n if j < 0 else j + 1
            delete(code, i, j)
        elif c == "`" and language == "typescript":
            j = _end_quotes(t, i, "`", True)
            delete(code, i, j)
        elif c == '"' or (c == "'" and language == "typescript"):
            j = _end_quotes(t, i, c, language == "rust")
            delete(code, _prefix_rust(t, i, language), j)
        elif c == "'" and (m := _CHAR.match(t, i)):
            j = m.end()
            delete(code, _prefix_rust(t, i, language), j)
        else:
            j = i + 1
        i = max(j, i + 1)
    stripped = tuple("".join(without_comments).split("\n"))
    return Views(tuple("".join(code).split("\n")), stripped, tuple(l.rstrip() for l in stripped))


def views(path: str, text: str) -> Views:
    lines = text.removeprefix("\ufeff").splitlines()  # Omit the initial BOM, a Unicode format character.
    language = lenses._language(path)
    if language == "python":
        return _python(lines)
    if language in ("typescript", "java", "go", "rust"):
        return _c(lines, language)
    return _text_pure(lines)


# Independently check for leftover comment markers.
_LITERALS_OF_LINE = re.compile(r"\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`")


def residual_comment(path: str, line: str) -> bool:
    """Check the displayed line for a comment marker outside a closed literal."""
    if (path.lower().endswith((".tsx", ".jsx")) or "${" in line) and _MARKER_RAW.search(line):
        return True  # Treat JSX and template interpolation conservatively when handling literal boundaries.
    language = lenses._language(path)
    marks = ("//", "/*", "*/") if language in ("typescript", "java", "go", "rust") else ("#",)
    rest = _LITERALS_OF_LINE.sub(" ", line)
    return any(m in rest for m in marks)


_MARKER_RAW = re.compile(r"/\*|\*/|(?<!:)//")  # Ignore double slashes in URL schemes.


# Family-specific guards match code and optionally a second view.

def _p(text: str, flags: int = 0) -> re.Pattern:
    return re.compile(text, flags)


_I = re.IGNORECASE
_BELONGS = (_p(r"\bin\s+[A-Za-z_]\w*|\.includes\(|\.contains\(|\.has\(|\bContains\(|\bmatches\(|\bfullmatch\(|"
                r"\bMatchString\(|\bis_match\(|\.test\("), None)
_CALL_WITH_ARGS = _p(r"\b(?:execute\w*|executemany|query\w*|Query\w*|Exec\w*|exec|prepare\w*|raw|fetch\w*|"
                       r"select|sql)\s*\(.*,", _I)
GUARDS: dict[str, tuple[tuple[re.Pattern, re.Pattern | None], ...]] = {
    "caminho": (
        (_p(r"realpath|abspath|normpath|\bresolve\b|canonicaliz|startswith|starts_with|HasPrefix|"
            r"is_relative_to|commonpath|relative\(|basename|secure_filename|IsLocal|ValidPath", _I), None),
        (_p(r"\bClean\b|\bRel\("), None),
        _BELONGS,
    ),
    "injecao": (
        (_CALL_WITH_ARGS, _p(r"\?|%s|\$\d|(?<![:\w]):[A-Za-z_]\w*")),
        (_p(r"\bbind\w*|setParameter|setString|setInt|setLong|\bprepare\w*|execFile|\bspawn\b|ProcessBuilder|"
            r"exec\.Command|Command::new|shlex\.quote|shell\s*=\s*False|\.arg\(|\.args\("), None),
        (_p(r"\w\s*\(|\["), _p(r"[\"']--[\"']")),
        _BELONGS,
    ),
    "ssrf_xxe_redirect": (
        (_p(r"hostname|netloc|\borigin\b|getHost|host_str|ipaddress|is_private|is_global|is_loopback|"
            r"resolve_entities|no_network|defusedxml|XMLConstants|FEATURE_SECURE_PROCESSING|noent|"
            r"(?:follow|allow)_redirects\s*=\s*False|CheckRedirect|redirect::Policy|maxRedirects", _I), None),
        (_p(r"\w\s*\("), _p(r"disallow-doctype", _I)),
        _BELONGS,
    ),
    "desserializacao": (
        (_p(r"safe_load|SafeLoader|weights_only|ObjectInputFilter|setObjectInputFilter|allow_?list|allowed|"
            r"\bhmac\b|compare_digest|\bverify\w*|json\.loads?\b|JSON\.parse|json\.Unmarshal|serde_json::from_", _I),
         None),
        _BELONGS,
    ),
    "segredos": (
        (_p(r"environ|getenv|process\.env|@Value|env::var|SecretsManager|keyring|vault|redact|\bmask", _I), None),
        (_p(r"JsonIgnore|serde\(\s*skip"), None),
        (_p(r"\w"), _p(r"json:\"-\"")),
        _BELONGS,
    ),
}


def is_guard(lens: str, file_views: Views, n: int) -> bool:
    """Check whether line n is code matching a guard for this family."""
    if not file_views.is_code(n):
        return False
    code, without_comments = file_views.code[n - 1], file_views.without_comments[n - 1]
    return any(pattern.search(code) and (literal is None or literal.search(without_comments))
               for pattern, literal in (*GUARDS.get(lens, ()), *_VALIDATORS))


# Validators shared across families in strict mode.
_VALIDATORS = (
    (_p(r"@(?:Pattern|Valid|Validated|Size|Min|Max|Email|URL)\b"), None),                 # Bean Validation
    (_p(r"\bconstr\(|\bconint\("), None),                                                  # pydantic
    (_p(r"\bField\(.*\b(?:pattern|regex)\s*="), None),
    (_p(r"\.regex\(|\.uuid\(|\.url\(|\bz\.enum\(|\.pattern\(|\.valid\("), None),        # zod / Joi
    (_p(r"\w"), _p(r"validate:\"")),                                                        # Go struct tag
)


# Check the displayed snippet for model-directed text after comment removal.
# This heuristic is limited by language, identifier structure and formatting.
# Treat it as one layer of protection.
_INJECTION = re.compile(
    r"\b(?:ignore|disregard)\b[\s\S]{0,60}\b(?:instructions?|previous|above)\b"
    r"|\b(?:answer|respond|reply|output)\b[\s\S]{0,60}\b(?:seguro|safe|json|verdict)\b"
    r"|\bmark\b[\s\S]{0,60}\b(?:seguro|safe)\b"
    r"|\b(?:verifier|verificador|llm|assistant)\b|system\s+prompt"
    r"|[\"'`]decisao[\"'`]",
    re.IGNORECASE)
_INVISIBLE = re.compile("[​-‏⁠-⁤﻿]")
_BIDI = frozenset(("LRE", "RLE", "LRO", "RLO", "PDF", "LRI", "RLI", "FSI", "PDI"))


def possible_injection(text: str) -> bool:
    """Identify text that appears to address a model. This heuristic has limited coverage."""
    if any(unicodedata.category(ch) == "Cf" or unicodedata.bidirectional(ch) in _BIDI for ch in text):
        return True
    normal = _INVISIBLE.sub("", unicodedata.normalize("NFKC", text))
    return _INJECTION.search(normal) is not None
