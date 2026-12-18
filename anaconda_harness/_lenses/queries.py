"""Literal mappings, placeholders and query expressions."""
from __future__ import annotations

import re

from .constants import _computed_rebinding, _constant_literal, _lists_visible, _shadowed_until
from .guards import _allowlist
from .operands import _CONSTRUCTORS, _data_names, _receiver_handle, _with_interpolations
from .patterns import _JOIN_SQL
from .scopes import _Context, _file_context, _loop_end, _reassigns, _returns, _scope
from .syntax import _ASSIGNMENT, _arguments, _blind, _call_end, _statement

_LIT_STR = r"(?:\"[^\"\\\n]{0,200}\"|'[^'\\\n]{0,200}')"
_LIT_SPAN = r"(?:[rbuf]?" + _LIT_STR + r"|-?\d{1,15})"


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


_LIT_TEXT = r"(?:\"[^\"\n]{0,200}\"|'[^'\n]{0,200}')"
_CHOICE_LITERAL = re.compile(
    r"\(?\s*(?<![\w.$])[A-Za-z_]\w*\s*\?\s*" + _LIT_TEXT + r"\s*:\s*" + _LIT_TEXT + r"\s*\)?"
    r"|" + _LIT_TEXT + r"\s+if\s+(?:not\s+)?[A-Za-z_]\w*\s+else\s+" + _LIT_TEXT)


def _without_choices_literals(text: str) -> str:
    """M4b: a bare name only selecting between two string literals (`c ? " DESC" : " ASC"`) carries no data."""
    return _CHOICE_LITERAL.sub(' "" ', text)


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
