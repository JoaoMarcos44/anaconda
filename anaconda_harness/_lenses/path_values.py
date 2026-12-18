"""Classify path expressions, bindings and guards."""
from __future__ import annotations

import re

from .containment import (
    _c8_base_name, _c8_base_normalized, _c8_clean, _c8_literal, _c8_normal_guard, _c8_regex_guard,
    _c8_type_literal, _normalized,
)
from .guards import _lens_guard
from .patterns import _CONJUNCTION, _IF_SIMPLE
from .queries import _NUMERIC
from .scopes import (
    _ASSIGNS_IN, _Context, _after_if, _at_loop_top, _at_top, _body_in_line, _condition, _disjoint, _dominates,
    _file_context, _if_end, _last_assignment, _output, _reassigns, _returns, _scope,
)
from .syntax import _ASSIGNMENT, _arguments, _blind, _indent, _logic, _statement, _without_texts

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


def _c8_active(context: _Context) -> bool:
    return context.lens is not None and context.lens.id == "caminho" and context.index is not None


def _c8_memo(context: _Context, key: tuple, calculate):
    if key not in context._searches:
        context._searches[key] = ""  # a cycle (a name defined from itself) resolves to unknown
        context._searches[key] = calculate()
    return context._searches[key]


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
