"""Resolve joins, components, bases and helper file contexts."""
from __future__ import annotations

import re

from .constants import (
    _EXPR_CONFIG, _config_field, _constant_literal, _definition_literal, _local_constant, _shadowed_until,
)
from .containment import _c8_field_info, _constant_base
from .patterns import _CONJUNCTION
from .scopes import (
    _ASSIGNS_IN, _Context, _at_top, _condition, _disjoint, _last_assignment, _output, _reassigns, _scope,
)
from .syntax import _arguments, _balance, _call_end, _indent, _logic, _truncated_statement, _without_texts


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
