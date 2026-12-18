"""Resolve declared types, visible fields and uses in log arguments."""
from __future__ import annotations

import re
from bisect import bisect_right
from typing import NamedTuple

from .response_fields import _seg_cache, _seg_code, _seg_secret, _seg_span
from .syntax import _arguments, _end_python, _logic, _without_texts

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
