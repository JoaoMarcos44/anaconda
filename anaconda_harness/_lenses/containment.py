"""Identify directory bases, initialized path fields and containment checks."""
from __future__ import annotations

import re

from .constants import (
    _BASE_OF_JOIN, _config_base, _constant_literal, _local_constant, _shadowed_until, _value_literal,
)
from .operands import _imported_from_path
from .scopes import (
    _ASSIGNS_IN, _Context, _at_loop_top, _at_top, _c8_bindings, _file_context, _last_assignment, _reassigns,
    _scope,
)
from .syntax import _DEFINITIONS, _TEXTS, _arguments, _end_keys, _end_python, _statement, _without_texts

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


_ROOTED = re.compile(
    r"\bfilepath\.Join\(\s*(?P<b>[A-Za-z_]\w*)\s*,\s*(?:filepath|path)\.Clean\(\s*(?:\"/\"|string\(\s*(?:filepath\.Separator|"
    r"os\.PathSeparator)\s*\))\s*\+\s*[A-Za-z_][\w.]*\s*\)\s*\)")


def _rooted(context: _Context, text: str) -> str:
    """Go: `filepath.Join(B, filepath.Clean("/" + x))` with a constant base B cannot leave B: replaced by a literal."""
    return _ROOTED.sub(lambda m: '"/"' if _constant_base(context, m.group("b")) else m.group(0), text)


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


def _c8_clean(context: _Context, name: str, last_assignment: int | None) -> bool:
    """Java: the value is bound from `StringUtils.cleanPath(..)` (it turns "\\" into "/"), so rejecting "/" covers
    "\\" too."""
    return last_assignment is not None and context.language == "java" and re.search(
        r"\b" + re.escape(name) + r"\s*=\s*(?:org\.springframework\.util\.)?StringUtils\.cleanPath\(",
        context.logical[last_assignment][0]) is not None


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
