"""Bounded lexical operations, statements, identifiers and function boundaries."""
from __future__ import annotations

import re
from bisect import bisect_right

from .catalog import CONFIG, Signal

MAX_LINE = 4096
MAX_JOIN = 12
_ASSIGNMENT = re.compile(
    r"^\s*(?:(?:try|for|using)\s*\(\s*|(?:if|while)\s+let\s+)?(?:(?:let|const|var|final|val|auto)\s+)?(?:mut\s+)?(?:[A-Za-z_][\w.]{0,60}(?:<[^<>=\n]{0,60}>)?(?:\[\])*\s+)?"
    r"(?P<t>[a-z_]\w*)\s*(?:,\s*\w+\s*)?(?::\s*[^=\n]{1,60}?)?(?::=|=)(?![=>])")
_TEXTS = re.compile(
    r"(?P<f>\b[fF][rRbB]?(?P<q>[\"'])(?P<fc>(?:(?!(?P=q))[^\\\n]|\\.){0,4000})(?P=q))"
    r"|\x60(?P<tc>[^\x60]{0,4000})\x60|\"(?:[^\"\\\n]|\\.){0,4000}\"|'(?:[^'\\\n]|\\.){0,4000}'")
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
_IMPORTS = {
    "python": re.compile(r"^\s*(?:import\s+(?P<m>[\w.]+)(?:\s+as\s+(?P<a>\w+))?\s*$|from\s+[\w.]+\s+import\s+(?P<n>[^#\n]+))"),
    "typescript": re.compile(r"^\s*(?:import\s+(?:type\s+)?(?P<n>[^;\n]*?)\s*from\s*[\"'][^\"'\n]+[\"']|import\s*[\"'][^\"'\n]+[\"']"
                             r"|(?:const|let|var)\s+(?P<r>\{[^}\n]*\}|\w+)\s*=\s*require\(\s*[\"'][^\"'\n]+[\"']\s*\))\s*;?\s*$"),
    "go": re.compile(r"^\s*(?:import\s+)?(?:(?P<a>[\w.]+)\s+)?\"(?P<m>[\w./-]+)\"\s*$"),
    "rust": re.compile(r"^\s*(?:pub\s+)?use\s+(?P<m>[\w:]+?)(?:::\{(?P<n>[^}\n]*)\})?\s*;\s*$"),
    "java": re.compile(r"^\s*import\s+(?:static\s+)?(?P<m>[\w.]+)\s*;\s*$"),
}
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


def _ordered(findings: list[Signal]) -> list[Signal]:
    order = {"sink": 0, "guard": 0, "source": 1}
    return sorted(findings, key=lambda s: (s.line, order.get(s.role, 2)))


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


_WORD_BOUNDARY = re.compile(r"\b")
_PARAMETER_LIST = re.compile(r"\s*(?:<[^()\n]{0,80}>)?\s*\(")


def _parameters(language: str, lines: list[str], start_index: int, name: str) -> list[str]:
    head = " ".join(lines[start_index:start_index + 6])
    # Usually the first occurrence is the declaration. Avoid compiling a
    # per-name pattern unless we need to search for a later occurrence.
    start = head.find(name)
    if start < 0:
        return []
    pos = _WORD_BOUNDARY.match(head, start) and _PARAMETER_LIST.match(head, start + len(name))
    if not pos:
        pos = re.search(r"\b" + re.escape(name) + _PARAMETER_LIST.pattern, head)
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


_MAX_TEMPLATES = 32  # one inside another. Deeper text is not code that a person wrote.


def _end_template(text: str, p: int, depth: int = 0) -> tuple[int, bool] | None:
    """End (after the closing backtick) of the template literal starting at p, and whether it has `${`."""
    if depth > _MAX_TEMPLATES:
        return None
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
                    end = _end_template(text, k, depth + 1)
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


def _awaited(text: str, start: int, end: int) -> bool:
    return bool(re.search(r"\bawait\s*$", text[:start]) or re.match(r"\s*\.await\b", text[end:]))


_LITERAL_SIMPLE = re.compile(r'"(?:[^"\\\n]|\\.)*"|\'(?:[^\'\\\n]|\\.)*\'')


def _blind(text: str) -> str:
    return _LITERAL_SIMPLE.sub(lambda m: m.group(0)[0] + "x" * (len(m.group(0)) - 2) + m.group(0)[0], text)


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


MAX_INDENT = 1024


_LONG_LINE = 256
_MAX_GAP = 64
_GAP = re.compile(r"\s{%d,}" % (_MAX_GAP + 1))
_INNER_GAP = re.compile(r"(?<=\S)" + _GAP.pattern)


def _trim(line: str) -> str:
    """Bound a line; deep indentation and wide gaps are capped (not the code after them) so a sink is never cut away.
    Lines with a capped indentation get no guard credit (see _without_blocks)."""
    indent = len(line) - len(line.lstrip())
    if indent > MAX_INDENT:
        line = line[:MAX_INDENT] + line[indent:]
    if len(line) > _LONG_LINE:
        line = _INNER_GAP.sub(" " * _MAX_GAP, line)
    return line[:MAX_LINE]


def _scan_lines(language: str, text: str) -> list[str]:
    """Lines read by the scan. A long comment in a line of code becomes a short gap: once blanked, it would be a run of
    thousands of spaces, which the patterns with several optional parts take minutes to reject."""
    lines = [_trim(line) for line in text.splitlines()]
    if all(len(line) <= _LONG_LINE for line in lines):
        return lines
    code = _without_blocks(language, lines)
    for i, line in enumerate(lines):
        if len(line) <= _LONG_LINE:
            continue
        parts, start = [], 0
        for gap in _GAP.finditer(code[i]):
            comment = line[gap.start():gap.end()].strip()
            if comment.startswith(("//", "#")) or comment.startswith("/*") and comment.endswith("*/"):
                parts.append(line[start:gap.start()] + " " * _MAX_GAP)
                start = gap.end()
        if parts:
            lines[i] = "".join(parts) + line[start:]
    return lines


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
