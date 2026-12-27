"""Parse, mask and compact committed source by language, preserving line numbers."""
from __future__ import annotations

import ast
import io
import tokenize
from dataclasses import dataclass
from functools import lru_cache
from pathlib import PurePosixPath

from . import lazy_re as re
from . import ruby_definitions
from .languages import C_SUFFIXES, SCRIPT_SUFFIXES
from .python_parsing import parse_module

# CPython reports an exhausted parser stack, such as thousands of `elif`, as MemoryError.
_PARSE_ERRORS = (SyntaxError, ValueError, RecursionError, OverflowError, MemoryError)

_GO_PACKAGE = re.compile(r"^[ \t]*package[ \t]+(\w+)", re.MULTILINE)

# Limit per-line scans of repository text in layout, definition and caller analysis.
_MAX_LINE = 2000
_MAX_STATEMENT_LINES = 50

_LANGUAGES = {".py": "python", ".rs": "script", ".go": "script", ".java": "java", **dict.fromkeys(SCRIPT_SUFFIXES, "script")}

# Line numbers show the gaps, so omit lines that carry only structure.
_STRUCTURE = re.compile(r"^[\s{}()\[\];,]*$")
_JAVA_IMPORT = re.compile(r"^\s*import\s+(?:static\s+)?([\w.]+?)(\.\*)?\s*;\s*$")
_GO_IMPORT = re.compile(r'^\s*(?:import\s+)?(?:([\w.]+)\s+)?"([^"]+)"\s*$')
_RUST_RAW = re.compile(r'b?r(#*)"')
_CHAR = re.compile(r"'(?:\\[^']*|[^\\'\n])'")
_IDENTIFIER = re.compile(r"^[A-Za-z_$][\w$]*$")
_C_LIKE = {".java", ".go", ".rs", ".cs", ".php", ".kt", ".kts", ".swift", ".dart", *C_SUFFIXES, *SCRIPT_SUFFIXES}


@dataclass(frozen=True)
class _Layout:
    protected: frozenset[int]
    comments: frozenset[int]
    imports: tuple[tuple[tuple[int, ...], frozenset[str] | None], ...]
    scoped_imports: frozenset[int] = frozenset()


def _normalized(source):
    return source.replace("\r\n", "\n").replace("\r", "\n")


def _python_layout(source):
    """Lines inside multi-line strings are protected; tokenizer and parser must both accept the file."""
    text = _normalized(source).removeprefix("\ufeff")
    try:
        tree = parse_module(text)
        tokens = list(tokenize.generate_tokens(io.StringIO(text).readline))
    except (SyntaxError, ValueError, RecursionError, MemoryError, tokenize.TokenError):
        return None
    starts = {getattr(tokenize, kind, None) for kind in ("FSTRING_START", "TSTRING_START")} - {None}
    ends = {getattr(tokenize, kind, None) for kind in ("FSTRING_END", "TSTRING_END")} - {None}
    protected, comments, code, opened = set(), set(), set(), []
    shared, semicolon = set(), 0
    skip = {tokenize.NL, tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT, tokenize.ENDMARKER}
    for token in tokens:
        if token.type == tokenize.COMMENT:
            comments.add(token.start[0])
            continue
        if token.type in skip:
            continue
        if token.start[0] == semicolon:
            shared.add(semicolon)
        if token.type == tokenize.OP and token.string == ";":
            semicolon = token.start[0]
        code.update(range(token.start[0], token.end[0] + 1))
        protected.update(range(token.start[0] + 1, token.end[0] + 1))
        if token.type in starts:
            opened.append(token.start[0])
        elif token.type in ends and opened:
            protected.update(range(opened.pop() + 1, token.end[0] + 1))
    imports, scoped = [], set()
    top_level = set(tree.body)
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            if node.lineno in shared or node.end_lineno in shared:
                # The adjacent statement can use other imports. Treat this group as code.
                protected.update(range(node.lineno, node.end_lineno + 1))
                continue
            if node not in top_level:
                # Keep the closing delimiter when a scoped import spans several rows.
                scoped.update(range(node.lineno, node.end_lineno + 1))
            elif isinstance(node, ast.ImportFrom) and node.end_lineno > node.names[-1].end_lineno:
                # A retained parenthesized import needs its closing line. An
                # unused import is still dropped as one unit in lean_rows().
                protected.add(node.end_lineno)
            names = {alias.asname or (alias.name if isinstance(node, ast.ImportFrom) else alias.name.split(".")[0])
                     for alias in node.names}
            imports.append((tuple(range(node.lineno, node.end_lineno + 1)), None if "*" in names else frozenset(names)))
    return _Layout(frozenset(protected | scoped), frozenset(comments - code), tuple(imports), frozenset(scoped))


def _skip_literal(line, index, state):
    """Advance inside a literal; returns (index, state) with state None once it closes on this line."""
    delimiter, escapes = state
    if isinstance(escapes, tuple):
        return (_dart_end if delimiter == "dart" else _template_end)(line, index, escapes)
    if escapes == _HEREDOC:
        closing = re.match(rf"\s*{re.escape(delimiter)}\b", line) if index == 0 else None
        return (closing.end(), None) if closing else (len(line), state)
    while index < len(line):
        if escapes is True and line[index] == "\\":
            index += 2
        elif escapes == _DOUBLED and line.startswith('""', index):
            index += 2
        elif line.startswith(delimiter, index):
            return index + len(delimiter), None
        else:
            index += 1
    return index, state


# How a quote enters a literal that does not end with the line: `""` in a C# verbatim string, the name of a PHP heredoc.
_DOUBLED, _HEREDOC = "doubled", "heredoc"
_PHP_OPEN, _PHP_HEREDOC = re.compile(r"<\?(?:php\b|=|(?=\s|$))", re.IGNORECASE), re.compile(r"<<<[ \t]*(['\"]?)(\w+)\1[ \t]*$")

def _template_end(line, index, nesting):
    """(index, state) in a Kotlin string. `"${if (a) "b" else "c"}"` holds other strings inside its code, also over lines."""
    nesting = list(nesting)  # a quote inside a string, a brace inside its code
    while index < len(line) and nesting:
        char = line[index]
        if nesting[-1] == '"':
            if char == "\\":
                index += 1
            elif char == '"':
                nesting.pop()
            elif line.startswith("${", index):
                nesting.append("{")
                index += 1
        elif char == "}":
            nesting.pop()
        elif char in '"{':
            nesting.append(char)
        index += 1
    return min(index, len(line)), ('"', tuple(nesting)) if nesting and nesting[-1] == "{" else None


def _dart_raw(line, index):
    """Whether the quote here opens `r'raw'`, which has neither escapes nor code."""
    return line[max(0, index - 1):index] == "r" and not (index > 1 and (line[index - 2].isalnum() or line[index - 2] in "_$"))


def _dart_end(line, index, nesting):
    """(index, state) in a string of Dart: both quotes, three of them over lines, and `'${items.map((i) => '${i.name}')}'`."""
    nesting = list(nesting)
    while index < len(line) and nesting:
        if (inside := nesting[-1]) != "{":
            if line[index] == "\\":
                index += 1
            elif line.startswith(inside, index):
                index += len(inside) - 1
                nesting.pop()
            elif line.startswith("${", index):
                nesting.append("{")
                index += 1
        elif line[index] == "}":
            nesting.pop()
        elif line[index] == "{":
            nesting.append("{")
        elif line[index] in "'\"":
            quote = line[index] * 3 if line.startswith(line[index] * 3, index) else line[index]
            if _dart_raw(line, index) and (closing := line.find(quote, index + len(quote))) > 0:
                index = closing
            else:
                nesting.append(quote)
            index += len(quote) - 1
        index += 1
    while nesting and len(nesting[-1]) == 1 and nesting[-1] != "{":  # a string without its end
        nesting.pop()
    return min(index, len(line)), ("dart", tuple(nesting)) if nesting else None


_REGEX = re.compile(r"/(?![*/ ])(?:[^/\\\[]|\\.|\[(?:[^\]\\]|\\.){0,500}+\]){1,1000}+/[a-z]*")
_BEFORE_REGEX = re.compile(r"(?:^|[(,=:\[!&|?{;+*%~^-]|=>|\b(?:return|typeof|case|in|of|delete|void|throw|new|do|else|yield|await))\s*$")


def _swift_string_end(line, index):
    """The end of a string on its line. `"\\(names["a"] ?? "")"` holds other strings inside its code."""
    nesting = ['"']
    while index < len(line) and nesting:
        char = line[index]
        if nesting[-1] == '"':
            if char == "\\":
                if line.startswith("(", index + 1):
                    nesting.append("(")
                index += 1
            elif char == '"':
                nesting.pop()
        elif char == ")":
            nesting.pop()
        elif char in '"(':
            nesting.append(char)
        index += 1
    return min(index, len(line))


def _regex_end(line, index):
    """The end of the regular expression of a script that starts here, or None: a `/` after a value divides.

    `/['"]/` holds a quote that opens no string, so the rest of the file kept being read as one.
    """
    if not _BEFORE_REGEX.search(line[max(0, index - 24):index]):
        return None
    found = _REGEX.match(line, index)
    return found.end() if found else None


# Text where no literal or comment can start, passed over at once. A raw string of Rust starts with r or b.
_PLAIN, _PLAIN_RUST, _PLAIN_PHP = (re.compile(text) for text in (r"[^\"'`/]+", r"[^\"'`/rb]+", r"[^\"'`/#<?]+"))
_DIRECTIVE = re.compile(r"[ \t]*#[ \t]*(\w+)[ \t]*(.*)")
_NOT_CODE = re.compile(r"\"(?:\\.|[^\"\\])*+\"|'(?:\\.|[^'\\])*+'|//.*|/\*.*?\*/|[^{}\"'/]+")
_CPP_RAW = re.compile(r'(?<![\w])(?:u8|[uUL])?R"([^()\\ ]{0,16})\(')
_MULTILINE = {".rs", ".php"}  # An ordinary string may hold a line break.


def _open_literal(line, index, suffix):
    if line[index] == "/" and suffix in SCRIPT_SUFFIXES and (end := _regex_end(line, index)):
        return end, None
    if (suffix in (".java", ".kt", ".kts") or suffix == ".swift" and line[index - 1:index] != "#") and line.startswith('"""', index):
        return index + 3, ('"""', suffix in (".java", ".swift"))
    if suffix == ".swift" and line[index] == '"' and line[index - 1:index] == "#":  # `#"a "quoted" word"#`
        hashes = index - len(line[max(0, index - 8):index].rstrip("#")) - max(0, index - 8)
        return index + (3 if line.startswith('"""', index) else 1), (('"""' if line.startswith('"""', index) else '"') + "#" * hashes, False)
    if suffix == ".swift" and line[index] == '"' and not line.startswith('"""', index):
        return _swift_string_end(line, index + 1), None
    if suffix == ".dart" and line[index] in "'\"":
        quote = line[index] * 3 if line.startswith(line[index] * 3, index) else line[index]
        if not _dart_raw(line, index):
            return _dart_end(line, index + len(quote), (quote,))
        if len(quote) == 3:
            return index + 3, (quote, False)
        return (line.find(quote, index + 1) + 1 or len(line)), None
    if suffix in (".kt", ".kts") and line[index] == '"':
        return index + 1, ('"', ('"',))
    if suffix == ".cs" and line[index] == '"':
        if "@" in line[max(0, index - 2):index]:
            return index + 1, ('"', _DOUBLED)
        if quotes := re.compile(r'"{3,}').match(line, index):
            return quotes.end(), (quotes[0], False)
    if suffix in C_SUFFIXES and line[index] == '"' and (raw := _CPP_RAW.search(line, max(0, index - 3), index + 20)) and raw.end() > index:
        return raw.end(), (f'){raw[1]}"', False)
    if suffix == ".php" and (found := _PHP_HEREDOC.match(line, index)):
        return found.end(), (found[2], _HEREDOC)
    raw = _RUST_RAW.match(line, index) if suffix == ".rs" else None
    if raw and (index == 0 or not (line[index - 1].isalnum() or line[index - 1] == "_")):
        return raw.end(), ('"' + raw.group(1), False)
    char = line[index]
    if (char == '"' or char == "`" and suffix not in (".rs", ".cs", ".kt", ".kts", ".swift", *C_SUFFIXES)
            or char == "'" and (suffix in SCRIPT_SUFFIXES or suffix == ".php")):
        return index + 1, (char, not (char == "`" and suffix == ".go"))
    if char == "'":
        quoted = _CHAR.match(line, index)
        return (quoted.end() if quoted else index + 1), None
    return index + 1, None


def _left_out(lines):
    """The lines of `#else` branches whose braces do not pair up on their own, so only the first branch counts.

    `#if A` / `void f() {` / `#else` / `void f(int x) {` / `#endif` opens one function, not two.
    """
    groups, left_out = [], set()

    def end(number):
        group = groups.pop()
        group[-1][1] = number
        chosen = group[1] if group[0][4] and len(group) > 1 else group[0]
        if any(net or low < 0 for _, _, net, low, _ in group):
            left_out.update(n for branch in group if branch is not chosen for n in range(branch[0], branch[1]))
            if groups:
                outer = groups[-1][-1]
                outer[3] = min(outer[3], outer[2] + chosen[3])
                outer[2] += chosen[2]

    for number, line in enumerate(lines, 1):
        if directive := _DIRECTIVE.match(line):
            word = directive[1]
            if word in ("if", "ifdef", "ifndef"):
                never = word == "if" and directive[2].strip() in ("0", "false")
                groups.append([[number + 1, 0, 0, 0, never]])  # first line, end, braces left open, lowest depth, never compiled
            elif word in ("else", "elif", "elifdef", "elifndef") and groups:
                groups[-1][-1][1] = number
                groups[-1].append([number + 1, 0, 0, 0, False])
            elif word == "endif" and groups:
                end(number)
        elif groups and ("{" in line or "}" in line):
            branch = groups[-1][-1]
            for char in _NOT_CODE.sub("", line):
                branch[2] += (char == "{") - (char == "}")
                branch[3] = min(branch[3], branch[2])
    return frozenset(left_out)


_PLAIN_OF = {".rs": _PLAIN_RUST, ".php": _PLAIN_PHP}


def _spans(source, suffix):
    """For each line, (state before it, state after it, [(start, end, kind)]) with kind "code", "text" or "comment"."""
    state = "html" if suffix == ".php" else None
    preprocessed = suffix == ".cs" or suffix in C_SUFFIXES
    left_out, continued = _left_out(_normalized(source).split("\n")) if preprocessed else frozenset(), False
    for number, line in enumerate(_normalized(source).split("\n"), 1):
        before = state
        directive = _DIRECTIVE.match(line) if preprocessed and state is None else None
        if directive or continued or number in left_out and state is None:
            continued = (directive is not None or continued) and suffix != ".cs" and line.endswith("\\")
            yield None, None, [(0, len(line), "comment")]
            continue
        state, spans = _line_spans(line, state, suffix)
        yield before, state, spans


def _line_spans(line, state, suffix):
    """(state after the line, its spans)."""
    index, spans, plain = 0, [], _PLAIN_OF.get(suffix, _PLAIN)
    while index < len(line):
        start, kind = index, "comment"
        if state == "block":
            end = line.find("*/", index)
            index, state = (len(line), state) if end < 0 else (end + 2, None)
        elif state == "html":
            found, kind = _PHP_OPEN.search(line, index), "text"
            index, state = (found.end(), None) if found else (len(line), state)
        elif state is not None:
            kind = "text"
            index, state = _skip_literal(line, index, state)
        elif run := plain.match(line, index):
            index, kind = run.end(), "code"
        elif line.startswith("//", index) or suffix == ".php" and line[index] == "#" and not line.startswith("#[", index):
            closing = line.find("?>", index) if suffix == ".php" else -1
            index = len(line) if closing < 0 else closing
        elif line.startswith("/*", index):
            index, state = index + 2, "block"
        elif suffix in (".kt", ".kts") and line[index] == "`" and (closing := line.find("`", index + 1)) > 0:
            index, kind = closing + 1, "code"  # `fun `a name with spaces`()`
        elif suffix == ".php" and line.startswith("?>", index):
            index, state, kind = index + 2, "html", "text"
        else:
            index, state = _open_literal(line, index, suffix)
            kind = "code" if state is None and index - start == 1 else "text"
        spans.append((start, index, kind))
    if state not in (None, "block", "html") and state[0] in ("'", '"') and suffix not in _MULTILINE and state[1] in (True, ('"',)):
        state = None
    return state, spans


def _c_like_lines(source, suffix):
    """(protected, comment-only) line numbers; None when a literal or block comment never closes."""
    protected, comments, state = set(), set(), None
    lines = _normalized(source).split("\n")
    for number, (before, state, spans) in enumerate(_spans(source, suffix), 1):
        if before not in (None, "block"):
            protected.add(number)
        kinds = {kind for start, end, kind in spans if kind != "code" or not lines[number - 1][start:end].isspace()}
        inside = before not in (None, "block") and bool(spans) and spans[0][2] == "text"
        if (before == "block" or "comment" in kinds) and not kinds & {"code"} and sum(k[2] == "text" for k in spans) <= inside:
            comments.add(number)
    return None if state not in (None, "html") else (protected, comments)


def _ts_names(clause):
    names = set()
    inner = re.search(r"\{([^}]*)\}", clause)
    outer = re.sub(r"\{[^}]*\}", "", clause)
    for part in (inner.group(1).split(",") if inner else []) + outer.split(","):
        part = re.sub(r"^\s*(?:type\s+)?(?:\*\s+as\s+)?", "", part).strip()
        name = part.split(" as ")[-1].strip()
        if name and not _IDENTIFIER.match(name):
            return None
        if name:
            names.add(name)
    return frozenset(names) or None


def _rust_names(path):
    if "*" in path:
        return None
    head, brace, group = path.partition("{")
    items = group.rstrip().removesuffix("}").split(",") if brace else [path]
    if brace and ("{" in group or not group.rstrip().endswith("}")):
        return None
    names = set()
    for item in filter(None, (item.strip() for item in items)):
        alias = item.split(" as ")[-1].strip()
        name = alias if " as " in item else alias.split("::")[-1]
        names.add(head.rstrip(":").split("::")[-1] if name == "self" else name)
    return frozenset(names) or None


def _go_name(alias, path):
    if alias in ("_", "."):
        return None
    if alias:
        return frozenset({alias})
    segments = path.split("/")
    last = segments[-1] if not re.fullmatch(r"v\d+", segments[-1]) or len(segments) == 1 else segments[-2]
    return frozenset({last.replace("-", "_")})


def _squeezed(text):
    """One space for each whitespace run: boolean matches on it cannot backtrack over long runs."""
    return " ".join(text.split())


_REQUIRED = re.compile(r"(?:const|let|var) (\{[^{}]*\}|[\w$]+) ?= ?require\( ?(?P<quote>['\"])([^'\"]*)(?P=quote) ?\)")


def ts_import(statement):
    """(clause, module) of `import CLAUSE from "module"`, parsed by hand; None for anything else.

    `const { a: b } = require("module")` gives the clause of the same import: `{ a as b }`.
    """
    text = _squeezed(statement)
    if text.endswith(";"):
        text = text[:-1].rstrip()
    if required := _REQUIRED.fullmatch(text):
        clause = required[1]
        return (re.sub(r" ?: ?", " as ", clause) if clause.startswith("{") else f"* as {clause}"), required[3]
    if not text.startswith("import ") or len(text) < 2 or text[-1] not in "'\"":
        return None
    opening = text.rfind(text[-1], 0, len(text) - 1)
    module = text[opening + 1:-1]
    head = text[:opening].rstrip()
    if opening < 0 or "'" in module or '"' in module or not head.endswith(" from"):
        return None
    clause = head[len("import "):-len(" from")].strip()
    clause = clause[len("type "):].strip() if clause.startswith("type ") else clause
    return (clause, module) if clause and not any(char in clause for char in ";'\"") else None


def rust_use(statement):
    """The path of `[pub[(..)]] use PATH;`, parsed by hand; None for anything else."""
    text = _squeezed(statement)
    if not text.endswith(";"):
        return None
    text = text[:-1].rstrip()
    if text.startswith("pub"):
        rest = text[3:]
        if rest.startswith("("):
            close = rest.find(")")
            if close < 0:
                return None
            rest = rest[close + 1:]
        if not rest.startswith(" "):
            return None
        text = rest.lstrip()
    if not text.startswith("use "):
        return None
    path = text[4:].strip()
    return path if path and ";" not in path else None


def statements(source, starts, ends):
    """Statements beginning on a line that starts with one of `starts`, joined until a line ends with `ends`.

    Each statement spans at most _MAX_STATEMENT_LINES lines; longer lines are skipped, so the scan is linear.
    """
    lines = _normalized(source).split("\n")
    for number, line in enumerate(lines):
        stripped = line.lstrip()
        if len(line) > _MAX_LINE or not stripped.startswith(starts):
            continue
        parts = []
        for following in lines[number:number + _MAX_STATEMENT_LINES]:
            if len(following) > _MAX_LINE:
                break
            parts.append(following)
            if following.rstrip().endswith(ends):
                yield " ".join(parts)
                break


def _c_like_imports(lines, suffix, skipped):
    imports, block = [], None
    for number, line in enumerate(lines, 1):
        if number in skipped or len(line) > _MAX_LINE:
            continue
        if suffix == ".go":
            if block is not None:
                if line.strip() == ")":
                    names = [names for _, names in block[1]]
                    union = None if None in names else frozenset().union(*names)
                    imports.append(((block[0],), union))
                    imports.extend(block[1])
                    block = None
                    continue
                entry = _GO_IMPORT.match(_squeezed(line.split("//")[0]))
                if entry:
                    block[1].append(((number,), _go_name(entry.group(1), entry.group(2))))
                continue
            if _squeezed(line) in ("import (", "import("):
                block = (number, [])
            elif line.lstrip().startswith("import"):
                single = _GO_IMPORT.match(_squeezed(line))
                if single:
                    imports.append(((number,), _go_name(single.group(1), single.group(2))))
        elif suffix == ".java":
            found = _JAVA_IMPORT.match(_squeezed(line))
            if found:
                imports.append(((number,), None if found.group(2) else frozenset({found.group(1).split(".")[-1]})))
        elif suffix == ".rs":
            found = rust_use(line)
            if found:
                imports.append(((number,), _rust_names(found)))
        else:
            found = ts_import(line)
            if found:
                imports.append(((number,), _ts_names(found[0])))
    return imports


def _c_like_layout(source, suffix):
    found = _c_like_lines(source, suffix)
    if found is None:
        return None
    protected, comments = found
    lines = _normalized(source).split("\n")
    imports = _c_like_imports(lines, suffix, protected | comments)
    return _Layout(frozenset(protected), frozenset(comments), tuple(imports))


@lru_cache(maxsize=16)
def _layout(suffix, source):
    if suffix == ".py":
        return _python_layout(source)
    return _c_like_layout(source, suffix) if suffix in _C_LIKE else None


def caller_rows(path, source, rows):
    """Omit standalone comments from call sites, keeping literal text, imports and closing delimiters."""
    layout = _layout(PurePosixPath(path).suffix.casefold(), source)
    if layout is None:
        return rows
    comments = layout.comments - layout.protected
    return {n: text for n, text in rows.items() if n not in comments}


def _kept_comments(rows, comments, code):
    """A comment stays right above a sent line or indented between sent lines of one contiguous run."""
    before, seen = set(), False
    for number in sorted(rows):
        seen = seen and number - 1 in rows
        if number in comments and seen:
            before.add(number)
        seen = seen or number in code
    kept, below, after = set(), False, False
    for number in sorted(rows, reverse=True):
        if number + 1 not in rows:
            below, after = False, False
        if number in code:
            below, after = True, True
        elif number in comments:
            if below or after and number in before and rows[number][:1].isspace():
                kept.add(number)
        else:
            below = False
    return kept


def lean_rows(path, source, rows, *, keep_comments=False):
    """Drop blank and punctuation-only lines, imports whose names no other sent line uses and loose comments.

    `keep_comments` (whole-file fallback) keeps every comment line: they may explain units or intent.

    Lines inside multi-line literals always stay; an unknown or unparsable layout keeps the rows unchanged,
    and a block is never emptied.
    """
    rows = dict(rows)
    layout = _layout(PurePosixPath(path).suffix.casefold(), source) if rows else None
    if layout is None:
        return rows
    structure = {n for n, text in rows.items() if n not in layout.protected and _STRUCTURE.match(text)}
    comments = (layout.comments - layout.protected) & rows.keys()
    imported = {n for lines, _ in layout.imports for n in lines}
    code = rows.keys() - structure - comments
    used = set(re.findall(r"[\w$]+", "\n".join(rows[n] for n in sorted(code - imported))))
    dropped = set()
    for lines, names in layout.imports:
        if names is not None and not names & used:
            dropped.update(lines)
    code -= dropped
    kept = code | (comments if keep_comments else _kept_comments(rows, comments, code))
    return {n: rows[n] for n in sorted(kept)} if kept else rows


_PACKAGE = re.compile(r"^\s*package\s+[\w.]+\s*;?\s*$")
_RENAMED = re.compile(r"\bas\b")


def dependency_rows(path, source, rows, requested):
    """A dependency block keeps its definitions, not its own imports or `package` line (the second hop).

    Kept: an import of a requested name (a re-export is its definition), renamed imports, imports without names
    (side effects, wildcards), `__future__` imports; a block that would be left empty keeps every row.
    """
    rows = dict(rows)
    suffix = PurePosixPath(path).suffix.casefold()
    layout = _layout(suffix, source) if rows else None
    if layout is None:
        return rows
    lines = _normalized(source).split("\n")
    dropped = set()
    for numbers, names in layout.imports:
        text = " ".join(lines[n - 1] for n in numbers if n <= len(lines))
        if not names or names & requested or "__future__" in text or suffix == ".go" and _GO_RENAMED.match(text):
            continue
        if suffix != ".go" and _RENAMED.search(text):
            continue
        dropped.update(numbers)
    for numbers, _ in layout.imports if suffix == ".go" else ():
        header = numbers[0]
        if header not in dropped or _squeezed(lines[header - 1]) not in ("import (", "import("):
            continue
        closing = next((n for n in range(header + 1, len(lines) + 1) if lines[n - 1].strip() == ")"), None)
        inner = set(range(header + 1, closing or header + 1))
        if closing is None or any(n in rows and n not in dropped for n in inner):
            dropped.discard(header)  # A kept entry keeps its `import (` ... `)` frame.
        else:
            dropped.add(closing)
    if suffix in (".java", ".go"):
        dropped.update(n for n in rows if n not in layout.protected and _PACKAGE.match(rows[n]))
    kept = {n: text for n, text in rows.items() if n not in dropped}
    return kept if kept else rows


# The keyword itself is never the alias: `import "os"` must not read as `import` renaming "os".
_GO_RENAMED = re.compile(r'^\s*(?:import\s+)?(?!import\b)[\w.]+\s+"')


def _python_masked(source):
    lines = _normalized(source).split("\n")
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO("\n".join(lines)).readline))
    except (SyntaxError, ValueError, RecursionError, MemoryError, tokenize.TokenError):
        return None
    blank = {tokenize.STRING, tokenize.COMMENT} | {getattr(tokenize, kind) for kind in
                                                   ("FSTRING_MIDDLE", "TSTRING_MIDDLE") if hasattr(tokenize, kind)}
    chars = [list(line) for line in lines]
    for token in tokens:
        if token.type not in blank:
            continue
        (first, start), (last, end) = token.start, token.end
        for row in range(first, min(last, len(chars)) + 1):
            line = chars[row - 1]
            for column in range(start if row == first else 0, min(end if row == last else len(line), len(line))):
                line[column] = " "
    return ["".join(line) for line in chars]


_SPECIAL = re.compile(r"[\"'`/]")


def _masked_line(line, spans):
    cut = False
    while spans and (spans[-1][2] == "comment" or cut and spans[-1][2] == "code" and line[spans[-1][0]:spans[-1][1]].isspace()):
        cut = bool(spans.pop())
    return "".join(line[start:end] if kind == "code" else " " * (min(end, len(line)) - start) for start, end, kind in spans)


def _c_like_masked(source, suffix):
    """Lines with literals and comments blanked; None when a literal or block comment never closes.

    A comment at the end of a line is cut, so blanks there are a string: `a ||  // why` goes on and `a + "b"` does not.
    """
    text = _normalized(source)
    masked, state, special = [], None, _SPECIAL.search
    if suffix == ".php":
        for line, (_, state, spans) in zip(text.split("\n"), _spans(source, suffix)):
            masked.append(_masked_line(line, spans))
    else:
        lines = text.split("\n")
        preprocessed = "#" in text and (suffix == ".cs" or suffix in C_SUFFIXES)
        left_out, continued = _left_out(lines) if preprocessed else frozenset(), False
        for number, line in enumerate(lines, 1):
            if preprocessed and (continued or state is None and (number in left_out or "#" in line and _DIRECTIVE.match(line))):
                # As in `_spans`: a directive goes on after a line that ends with a backslash.
                directive = state is None and _DIRECTIVE.match(line) is not None
                state, continued = None, (directive or continued) and suffix != ".cs" and line.endswith("\\")
                masked.append("")
            elif state is None and special(line) is None:
                masked.append(line)  # most lines: nothing opens a comment or a string
            elif state == "block" and "*/" not in line:
                masked.append("")
            else:
                state, spans = _line_spans(line, state, suffix)
                masked.append(_masked_line(line, spans))
    return None if state not in (None, "html") else masked


@lru_cache(maxsize=32)
def _masked(suffix, source):
    if suffix == ".py":
        masked = _python_masked(source)
    elif suffix == ".rb":
        masked = ruby_definitions.masked(_normalized(source).split("\n"))
    else:
        masked = _c_like_masked(source, suffix) if suffix in _C_LIKE else None
    return None if masked is None else tuple(masked)
