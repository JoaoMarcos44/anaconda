"""Resolve attributes, local validators and helper predicates."""
from __future__ import annotations

import posixpath
import re

from .constants import (
    _BASE_OF_JOIN, _READ_CONFIG, _REBINDS_COMPUTED, _constant_literal, _expr_local, _local_constant,
    _shadowed_until, _value_literal,
)
from .operands import _with_interpolations
from .queries import (
    _LIT_SPAN, _LIT_STR, _balanced_parentheses, _literal_mapping, _top_has, _top_parts,
    _without_functions_literals,
)
from .scopes import (
    _Context, _at_top, _file_context, _guard_in_line, _last_assignment, _output, _reassigns, _returns, _scope,
    _sentinel_excluded,
)
from .syntax import (
    _arguments, _call_end, _first_argument, _identifiers, _indent, _statement, _truncated_statement,
)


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
    if name == "getenv" and re.search(r"(?m)^[^\S\n]*from\s+os\s+import\s+[^\n]*\bgetenv\b", "\n".join(context.code)):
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
            r"^[^\S\n]*(?:from|import|use)\b[^\n]*\b" + re.escape(m.group("f")) + r"\b", "\n".join(_file_context(context).code), re.M):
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
