"""Additional expression and constant-source checks."""
from __future__ import annotations

import re

from .call_sites import LINE_COST_7B, _r7b_scope, _r7b_starts
from .command_arguments import _NOT_LITERAL
from .constants import _LIT, _constant_literal, _definition_literal, _in_block_const, _lists_visible
from .operands import _argument_integer, _declaration, _reduce_roles
from .queries import _without_numeric
from .request_values import _R2_GO_REQUEST
from .scopes import _Context, _at_top, _file_context, _last_assignment, _reassigns
from .syntax import _ASSIGNMENT, _arguments, _blind, _call_end, _candidates, _without_texts
from .value_flow import _protected

# --- Code-level credits for JSON-defined 7b sinks (called from _via_helper; each credit removes the credited
# expression from the statement and requires that no sink pattern of the lens still matches) ---
_R1_PARSE_GO = re.compile(r"\.Parse\(\s*(?:string\(\s*)?(?P<v>[A-Za-z_]\w*)\s*\)?\s*\)")
_R1_TEMPLATE_PY = re.compile(r"(?:\bTemplate|\.from_string|\brender_template_string)\(\s*(?P<a>[^,)\n][^\n]*)")
_LIT_ARQ = r"(?:[rbu]?[\"'][^\"'{}\n]*[\"']|__file__|os\.path\.dirname\(\s*__file__\s*\))"
_PATH_LITERAL = (r"(?:" + _LIT_ARQ + r"|os\.path\.join\(\s*" + _LIT_ARQ + r"(?:\s*,\s*" + _LIT_ARQ + r")*\s*\))")
_R1_READ_PY = re.compile(
    r"(?:open\(\s*" + _PATH_LITERAL + r"(?:\s*,\s*[^()\n]{0,80})?\)\.read\(\s*\)"
    r"|(?:pathlib\.)?Path\(\s*" + _PATH_LITERAL + r"\s*\)(?:\s*/\s*" + _LIT_ARQ + r")*\.read_text\([^()\n]{0,60}\)"
    r"|(?:pkgutil\.get_data|importlib\.resources\.read_text|resources\.read_text)\(\s*" + _LIT_ARQ + r"\s*,\s*"
    + _LIT_ARQ + r"\s*\)(?:\.decode\([^()\n]{0,30}\))?)")
_R6_ROOT_CONFIG = r"(?:(?:this|self|[a-z]\w{0,20})\.)?(?:cfg|config|conf|settings|opts|options|Config|Settings)\b"
_R6_REQUEST_DATA = re.compile(
    r"\b(?:req|request|r|c|ctx)\.(?:body|query|params|Query|Param|FormValue|URL|PostForm|Form|QueryParam|getParameter)\b"
    r"|getParameter\(|FormValue\(|QueryParam\(|@RequestParam\b|\.Query\(")
_R7_TERNARY = r"^\s*(?P<l>@L@)\.(?:contains|includes|has|containsKey)\(\s*(?P<x>[\w$]+)\s*\)\s*\?\s*(?P=x)\s*:\s*" + _LIT + r"\s*;?\s*$"
_R7_TERNARY_PY = r"^\s*(?P<x>\w+)\s+if\s+(?P=x)\s+in\s+(?P<l>@L@)\s+else\s+" + _LIT + r"\s*$"


def _r1_go_literal(context: _Context, name: str) -> bool:
    """Go: a package-level `//go:embed` variable or a `const` (the template text ships with the binary)."""
    file = _file_context(context)
    key = ("recall7b_embed", name)
    if key not in file._searches:
        if file.index is not None:
            file.index.spend(len(file.lines) // 8 + 1)
        n, lines, finding = re.escape(name), file.lines, False
        bindings = [k for k, l in enumerate(file.code) if _reassigns(l, name) or re.match(r"\s*var\s+" + n + r"\b", l)]
        if len(bindings) == 1 and file._key("funcao", bindings[0])[0] != "funcao":
            k = bindings[0]
            previous = next((lines[j] for j in range(k - 1, -1, -1) if lines[j].strip()), "")
            finding = bool(re.match(r"\s*var\s+" + n + r"\s+(?:string|\[\]byte)\s*$", lines[k])
                          and re.match(r"\s*//go:embed\s", previous)) \
                or bool(re.match(r"\s*(?:const\s+)?" + n + r"\s*(?:string\s*)?=\s*(?:\x60|\")", lines[k])
                        and (re.match(r"\s*const\b", lines[k]) or _in_block_const(file.code, k)))
        file._searches[key] = finding
    return file._searches[key]


def _r1_py_read(context: _Context, expression: str, i: int) -> bool:
    """Python: the template text is a literal-path file read, inline or a name bound once to one (or `f.read()` of a
    `with open(<literal>) as f`)."""
    e = expression.strip()
    if _R1_READ_PY.fullmatch(e):
        return True
    m = re.fullmatch(r"(?P<f>[A-Za-z_]\w*)\.read\(\s*\)", e)
    start_index, _, _ = _r7b_scope(context, i)
    if m:
        opened = re.compile(r"\bwith\s+open\(\s*" + _PATH_LITERAL + r"[^\n]*\)\s+as\s+" + re.escape(m.group("f")) + r"\s*:")
        return any(opened.search(context.code[k]) for k in range(start_index, i))
    if not re.fullmatch(r"[A-Za-z_]\w*", e):
        return False
    bindings = [k for k, l in enumerate(context.code) if _reassigns(l, e)]
    if len(bindings) != 1 or (bindings[0] >= i and context._key("funcao", bindings[0])[0] == "funcao"):
        return False  # bound once: at module level, or before the use
    k = bindings[0]
    a = _ASSIGNMENT.match(context.code[k]) or re.match(r"\s*(?P<t>[A-Z_]\w*)\s*=(?!=)", context.code[k])
    return bool(a) and a.group("t") == e and _r1_py_read(context, context.logical[k][0][a.end():].strip(), k)


def _r6_config(context: _Context, expression: str) -> bool:
    """A dotted name rooted in a config object never assigned from request data in the file (P4: operator data)."""
    e = expression.strip()
    m = re.fullmatch(r"(?P<r>" + _R6_ROOT_CONFIG + r")(?:\.[A-Za-z_]\w*)+", e)
    if not m:
        return False
    root = re.escape(m.group("r").split(".")[-1])
    assigns = re.compile(r"(?<![\w$])" + root + r"(?:\.\w+)*\s*:?=(?!=)\s*(?P<r>.*)")
    file = _file_context(context)
    key = ("recall7b_config", root)
    if key not in file._searches:
        if file.index is not None:
            file.index.spend(len(file.code) // 8 + 1)
        target = re.compile(r"\b(?:Bind\w*|ShouldBind\w*|MustBind\w*|BodyParser|Decode|Unmarshal)\([^()\n]*&\s*" + root + r"\b")
        file._searches[key] = not any(((a := assigns.search(l)) and _R6_REQUEST_DATA.search(a.group("r")))
                                         or target.search(l) for l in file.code)  # L1: a decode/bind target is request data
    return file._searches[key]


def _r7_ternary(context: _Context, value: str, i: int) -> bool:
    """K11-style: `v = ALLOWED.contains(x) ? x : "lit"` / `v = x if x in ALLOWED else "lit"` (top-level, last
    binding before line i): v is an allowlisted value or a literal."""
    start_index, _, own = _r7b_scope(context, i)
    k = _last_assignment(context, value, start_index, i) if own else None
    if k is None or not _at_top(context, k, i):
        return False
    m = _ASSIGNMENT.match(context.code[k])
    if not m or m.group("t") != value:
        return False
    lists = _lists_visible(context, k)
    right = context.lines[k][m.end():]
    return any(re.match(f.replace("@L@", lists), right) for f in (_R7_TERNARY, _R7_TERNARY_PY))


# --- R9.2: the query text passed with a params tuple/array is a local whose binding or rebinding in the same
# function composes non-literal data (the params argument is then no credit). A bare helper parameter is not judged
# here: its callers build the text and are judged at the call site. ---
_R92_CALL = re.compile(r"\.(?:execute|executemany|query)\(\s*(?P<v>[A-Za-z_$][\w$]*)\s*,")


def _r92_extension(lines: list[str], k: int) -> int:
    """Last line of the statement at k, joined past the 10-line cap (the whole value is read, never credited)."""
    j = k
    while j + 1 < len(lines) and j - k < 400:
        current, next_item = _without_texts(lines[j]).rstrip(), lines[j + 1].strip()
        if not (current.endswith(("+", "(", ",", "\\", "=", "%")) or next_item.startswith(("+", ".", "%"))):
            break
        j += 1
    return j


_R92_CONVERSION = (r"(?:int|float|Number|parseInt|parseFloat|Math\.(?:floor|ceil|round|min|max|trunc)|len|range|"
                  r"str\(\s*int|str\(\s*len)")


def _r92_without_numeric(context: _Context, text: str) -> str:
    """R9.2: numeric expressions blanked (K11 `_without_numeric`, plus int/float/Number/parseInt/len/range calls and
    `"?" * n`-style placeholder repeats): never SQL text."""
    text = _without_numeric(context, text)
    conversion = re.compile(r"(?<![\w$.])(?:int|float|Number|parseInt|parseFloat|len|range|Math\.(?:floor|ceil|round|min|max|"
                           r"trunc))(?=\s*\()")
    for m in reversed(list(conversion.finditer(text))):
        end = m.end() + _call_end(text[m.end():])
        text = text[:m.start()] + " 0 " + text[end:]
    text = re.sub(r"(?<![\w$.])(?:str|String)\(\s*0\s*\)", " 0 ", text)
    return re.sub(r"(?:\[\s*)?(?:\"\"|''|``)(?:\s*\])?\s*\*\s*(?:0\b|[A-Za-z_]\w*)", " 0 ", text)  # "?" * n, ["?"] * n


def _r92_numeric(context: _Context, name: str, start_index: int, k: int) -> bool:
    """`name` is last bound (before line k, in the function) to a numeric conversion, a length or an index:
    `limit = int(request.args.get("l", 10))`, `const n = Number(req.query.n) || 10`, `for i in range(len(x))`."""
    n = re.escape(name)
    for j in range(k - 1, start_index - 1, -1):
        line = context.code[j]
        loop = re.match(r"\s*for\s+(?:\(\s*(?:let|const|var)\s+)?" + n + r"\b[^\n]*?\b(?:in\s+range\(|=\s*0\s*;)", line)
        if loop:
            return True
        m = re.match(r"\s*(?:(?:const|let|var)\s+)?" + n + r"\s*(?::[^=\n]{1,40})?=(?![=>])\s*(?P<r>.*?)\s*;?\s*$", line)
        if not m:
            if _reassigns(line, name):
                return False
            continue
        r = _r92_without_numeric(context, m.group("r"))
        return re.fullmatch(r"[\s0()]*(?:(?:\|\||\?\?|or)\s*-?\d+\s*)?", r) is not None
    return False


def _r92_compound(context: _Context) -> dict:
    output, code = {}, context.code
    for i in _r7b_starts(context):
        m = _R92_CALL.search(code[i])
        if not m:
            continue
        v = m.group("v")
        start_index, _, own = _r7b_scope(context, i)
        if not own:
            continue
        context.index.spend(LINE_COST_7B + (i - start_index) // 8)
        binds = re.compile(r"^\s*(?:(?:const|let|var)\s+)?" + re.escape(v) + r"\s*(?::[^=\n]{1,80})?(?P<op>\+=|=)(?![=>])\s*(?P<r>.*)$")
        compounds = []
        for k in range(start_index, i):
            b = binds.match(code[k])
            if not b:
                continue
            end = _r92_extension(code, k)
            right = " ".join([b.group("r")] + [code[j] for j in range(k + 1, end + 1)])
            blind = re.sub(r"([\"'`])x*\1", r"\1\1", _blind(right))  # string bodies emptied
            blind = re.sub(r"`[^`]*`", lambda t: "``" + " ".join(re.findall(r"\$\{[^{}]*\}", t.group(0))), blind)  # template text
            blind = _r92_without_numeric(context, blind)
            names = [t.group(1) for t in re.finditer(r"(?<![\w$.])([A-Za-z_$][\w$]*)", re.sub(
                r"(?<![\w$])[fFrRbBuU]{1,2}(?=[\"'])", "", blind))]
            names = [n for n in names if not _r92_numeric(context, n, start_index, k)]
            names += [n for n in re.findall(r"\{\s*([A-Za-z_]\w*)", " ".join(re.findall(r"(?<![\w$])[fF][rR]?[\"']([^\"'\n]*)", right)))
                      if not _r92_numeric(context, n, start_index, k)]
            names += [n for n in re.findall(r"\$\{\s*([A-Za-z_$][\w$]*)\s*\}", right) if not _r92_numeric(context, n, start_index, k)]
            names += re.findall(r"\$\{(?!\s*[A-Za-z_$][\w$]*\s*\})\s*([A-Za-z_$][\w$]*)", _r92_without_numeric(context, right))
            if any(n != v and n not in ("$", "await", "new", "String", "str", "None", "null", "true", "false", "True", "False")
                   and not _constant_literal(context, n) and not _protected(context, n, k) for n in names):
                compounds.append(k)
        if compounds:
            output[i + 1] = True
    return output


def _credit_7b(sinks, context: _Context, i: int) -> bool:
    """Credits for the cycle 7b JSON sinks whose proof needs code: R1 template text shipped with the program (Go
    `//go:embed`/const, Python literal-path file reads), R6 redirect targets from config objects, and R7 format
    arguments chosen by an allowlist ternary."""
    lens, lang, logic = context.lens.id, context.language, context.logical[i][0]
    swaps = []
    if lens == "injecao" and lang == "go":
        swaps = [m.span("v") for m in _R1_PARSE_GO.finditer(logic) if _r1_go_literal(context, m.group("v"))]
    elif lens == "injecao" and lang == "python":
        for m in _R1_TEMPLATE_PY.finditer(logic):
            opens = logic.rfind("(", 0, m.start("a"))
            arg = _argument_integer(logic[opens:])
            if arg.strip() and (_r1_py_read(context, arg, i) or _c2_source_constant(context, arg)):
                swaps.append((opens + 1, opens + 1 + len(arg)))
    elif lens == "ssrf_xxe_redirect" and re.search(r"\.(?:Redirect|redirect|To)\(|\bRedirectView\(", logic):
        swaps = [(m.start(), m.end()) for m in re.finditer(r"(?<![\w$.])" + _R6_ROOT_CONFIG + r"(?:\.[A-Za-z_]\w*)+", logic)
                  if _r6_config(context, m.group(0))]
    if lens == "injecao" and lang in _C10_SOURCE:
        swaps = swaps + _c10_swaps(context, logic)
    if lens == "injecao" and lang in ("typescript", "python") and re.search(r"\$?\{\s*[A-Za-z_$][\w$]*\s*\}", logic):
        start_index, _, own = _r7b_scope(context, i)
        if own:  # L1: interpolated names last bound to a numeric conversion (`const limit = Number(q) || 10`)
            swaps = swaps + [m.span() for m in re.finditer(r"\$?\{\s*([A-Za-z_$][\w$]*)\s*\}", logic)
                               if _r92_numeric(context, m.group(1), start_index, i)]
    if swaps:
        clean = logic
        for a, b in sorted(swaps, reverse=True):
            clean = clean[:a] + '""' + clean[b:]
        if not any(p.search(clean) for p in sinks):
            return True
    if lens == "injecao":
        _, args = _candidates(_reduce_roles(context, _declaration(context, i)), None)
        if args and any(_r7_ternary(context, v, i) for v in args) and all(
                _r7_ternary(context, v, i) or _protected(context, v, i) for v in args):
            return True
    return False


# --- R9.3: an interpreter launched with its program on stdin, forms the L1 `_interpreter_stdin` does not read
# (`args=` keyword, `env` launcher, `with Popen(..) as p, ..:`, asyncio, `writelines`, `print(.., file=p.stdin)`) ---
_R9_INTERPRETER = r"[\"'](?:/(?:usr/)?bin/)?(?:sh|bash|zsh|dash|python3?|node|ruby|perl|php|pwsh|powershell)[\"']"
_R9_ENV = r"(?:[\"'](?:/(?:usr/)?bin/)?env[\"']\s*,\s*)?"
_R9_THROWS = re.compile(r"(?:\b(?:subprocess\.)?Popen\(\s*(?:args\s*=\s*)?\[\s*|\b(?:asyncio\.)?create_subprocess_exec\(\s*)"
                       + _R9_ENV + _R9_INTERPRETER)


def _r9_stdin(context: _Context) -> dict:
    output, code = {}, context.code
    for i in _r7b_starts(context):
        if "Popen" not in code[i] and "create_subprocess_exec" not in code[i]:
            continue
        logic = context.logical[i][0]
        m = _R9_THROWS.search(logic)
        if not m:
            continue
        context.index.spend(LINE_COST_7B)
        before = re.search(r"(?P<v>[A-Za-z_]\w*)\s*=\s*(?:await\s+)?[\w.]*$", logic[:m.start()].rstrip())
        opens = logic.find("(", m.start())
        after = re.match(r"\s+as\s+(?P<v>[A-Za-z_]\w*)", logic[opens + _call_end(logic[opens:]):]) if opens >= 0 else None
        target = (before or after).group("v") if (before or after) else None
        if target is None:
            continue
        _, end, _ = _r7b_scope(context, i)
        context.index.spend((end - i) // 8 + 1)
        v = re.escape(target)
        usage = re.compile(r"(?<![\w.])" + v + r"\s*\.\s*(?:communicate\(\s*(?:input\s*=\s*)?|stdin\s*\.\s*write(?:lines)?\(\s*)"
                         + _NOT_LITERAL + r"|\bprint\((?![rbuRBU]{0,2}[\"'][^\"'\n]{0,400}[\"']\s*,\s*file\s*=)[^\n]*\bfile\s*=\s*"
                         + v + r"\.stdin\b")
        for k in range(i, end + 1):
            if k > i and re.match(r"\s*" + v + r"\s*=(?!=)", code[k]):
                break
            if usage.search(code[k]) and not _r9_program_constant(context, k):
                output[k + 1] = True
    return output


def _r9_program_constant(context: _Context, k: int) -> bool:
    """L1: the program written to stdin is a proven module literal constant (`p.communicate(SCRIPT.encode())`)."""
    logic = context.logical[k][0]
    m = re.search(r"(?:communicate|write(?:lines)?|print)\(", logic)
    if not m:
        return False
    arg = re.sub(r"^\s*input\s*=\s*", "", _argument_integer(logic[m.end() - 1:]))
    n = re.fullmatch(r"\s*([A-Za-z_]\w*)(?:\.encode\(\s*(?:[\"'][\w-]+[\"'])?\s*\))?\s*", arg)
    return bool(n) and _definition_literal(context, n.group(1), _R9_LIT_ESCAPES) is not None


# C2 template constants: _R9_LIT_ESCAPES plus Rust raw strings `r#"..."#` and implicit literal concatenation
_C2_LIT = (r"(?:(?:[bBrRuU]{0,2}(?:\"\"\"[\s\S]*?\"\"\"|'''[\s\S]*?'''|\"(?:[^\"\\\n]|\\[\s\S])*\"|'(?:[^'\\\n]|\\.)*')"
           r"|r#+\"[\s\S]*?\"#+|\x60[^\x60$\\]*\x60)(?:\s*\\?\s*[bBrRuU]{0,2}(?:\"(?:[^\"\\\n]|\\[\s\S])*\"|'(?:[^'\\\n]|\\.)*'))*)")

# a program text constant may carry escapes (`"set -e\\n..."`) and triple quotes; still one literal, never data
_R9_LIT_ESCAPES = (r"(?:[bBrRuU]{0,2}(?:\"\"\"[\s\S]*?\"\"\"|\'\'\'[\s\S]*?\'\'\'|\"(?:[^\"\\\n]|\\.)*\"|'(?:[^'\\\n]|\\.)*'))")

_R9_GO_QUERY = re.compile(r"\.(?:Query|QueryRow|Exec)(?:Context)?\(")


def _r9_go_request(context: _Context) -> dict:
    """R9 Go: the query text joins a request accessor read (`r.URL.Query().Get(..)`, `c.Query(..)`, `r.FormValue(..)`);
    the generic credit for calls with literal arguments must not clear it."""
    output = {}
    for i in _r7b_starts(context):
        if not _R9_GO_QUERY.search(context.code[i]):
            continue
        logic = context.logical[i][0]
        m = _R9_GO_QUERY.search(logic)
        args = _arguments(logic[m.end() - 1:]) if m else []
        if args and re.fullmatch(r"\s*(?:ctx|c|r\.Context\(\))\s*", args[0]) and len(args) > 1:
            args = args[1:]
        if args and "+" in _blind(args[0]) and _R2_GO_REQUEST.search(args[0]):
            context.index.spend(LINE_COST_7B)
            output[i + 1] = True
    return output


# --- G1 C2: a template/query source that is a proven constant (bare name bound once, at top level, to one literal) ---
_C2_DEFINITION = {
    "rust": r"^(?:pub(?:\([^)\n]*\))?\s+)?(?:const|static)\s+(?!mut\b)@n@\s*:\s*&\s*(?:'static\s+)?str\s*=\s*",
    "go": r"^(?:const\s+)?@n@(?:\s+string)?\s*=\s*",
    "java": r"^\s*(?:(?:private|public|protected|static|final)\s+){2,4}String\s+@n@\s*=\s*",
    "typescript": r"^(?:export\s+)?const\s+@n@\s*(?::\s*string\s*)?=\s*",
    "python": r"^@n@\s*(?::\s*(?:str|Final(?:\[str\])?)\s*)?=\s*",
}
_C2_END = r"\s*;?\s*(?:(?://|#)[^\n]*)?(?:\n|$)"


def _c2_constant(context: _Context, name: str) -> bool:
    """`name` is bound exactly once in its file, at top level (Java: `static final String`; Go: also a `const (..)`
    block line), to one string literal that may span lines (Python triple quotes, Rust `\\`-continued or raw strings,
    Go/TS backtick text without `${`), and no analysed file of the language assigns it again (`global` included)."""
    shape = _C2_DEFINITION.get(context.language)
    if shape is None or not re.fullmatch(r"[A-Za-z_]\w*", name):
        return False
    index = context.index
    key = ("c2_constante", context.path, name)
    if index is not None and key in index._summaries:
        return index._summaries[key]
    lines = context.lines
    definition = re.compile(shape.replace("@n@", re.escape(name)))
    found = [j for j, l in enumerate(lines) if definition.match(l)
               or (context.language == "go" and _in_block_const(context.code, j)
                   and re.match(r"\s*" + re.escape(name) + r"(?:\s+string)?\s*=\s*", l))]
    ok = False
    if len(found) == 1:
        j = found[0]
        rest = "\n".join(lines[j:j + 400])
        m = definition.match(rest) or re.match(r"\s*" + re.escape(name) + r"(?:\s+string)?\s*=\s*", rest)
        ok = re.match(_C2_LIT + _C2_END, rest[m.end():]) is not None
    if ok and index is not None:
        assigns = re.compile(r"(?<![\w$.])" + re.escape(name) + r"\s*(?:[-+*/%|&]|\.\.)?=(?![=>])|\bglobal\s+[^\n]*\b"
                             + re.escape(name) + r"\b")
        for c, (lang, _) in index.files.items():
            if lang != context.language:
                continue
            code = index.code(c)
            index.spend(len(code) // 8 + 1)
            if sum(1 for k, l in enumerate(code) if assigns.search(l)
                   and not (c == context.path and k == found[0])) > 0:
                ok = False
                break
    if index is not None:
        index._summaries[key] = ok
    return ok


def _c2_source_constant(context: _Context, argument: str) -> bool:
    """G1 C2: the template source argument is a literal, Rust `include_str!("..")`, or a C2 constant name; any
    composition (`+`, `%`, `.format`, f-string, `format!`, `.replace(`) is neither and stays judged."""
    a = re.sub(r"^\s*&\s*", "", argument).strip()
    if context.language == "rust" and re.fullmatch(r"include_str!\(\s*\"[^\"\n]*\"\s*\)", a):
        return True
    if re.fullmatch(_C2_LIT, a):
        return True
    return _c2_constant(context, a)


# --- G1 C10: template engines compiling a source argument (index of the source argument per call form) ---
_C10_SOURCE = {
    "rust": ((re.compile(r"\bTera::one_off\(|(?:\bTera::|\.)render_str\(|\.template_from_str\(|\.render_template\("), 0),
             (re.compile(r"\.(?:add_raw_template|add_template|add_template_owned|register_template_string)\("), 1)),
    "typescript": ((re.compile(r"\b(?:ejs\.(?:render|compile)|pug\.(?:render|compile)|[Hh]andlebars\.compile|"
                               r"nunjucks\.renderString|(?:_|lodash)\.template)\("), 0),),
    "java": ((re.compile(r"\bVelocity\.evaluate\("), 3),),
}


def _c10_swaps(context: _Context, logic: str) -> list[tuple[int, int]]:
    """Spans of template-source arguments proven constant (C2) in the statement."""
    swaps = []
    for pattern, position in _C10_SOURCE.get(context.language, ()):
        for m in pattern.finditer(logic):
            opens = m.end() - 1
            args = _arguments(logic[opens:])
            if len(args) <= position or not _c2_source_constant(context, args[position]):
                continue
            start = opens + 1 + sum(len(a) + 1 for a in args[:position])
            swaps.append((start, start + len(args[position])))
    return swaps


# --- G1 C7: a NoSQL query parsed from composed text (JSON / shell syntax) ---
_C7_CALL = {
    "java": re.compile(r"\bnew\s+Basic(?:Query|Update)\(|\b(?:Document|BasicDBObject)\.parse\(|\bcom\.mongodb\.util\.JSON\.parse\("
                       r"|\.executeCommand\("),
    # Python/TS: only the parse call over composed text in place (a plain `json.loads(x)` / `JSON.parse(x)` is far
    # too common to judge through its variable, and the whole-file trigger must cover every line the class judges)
    "python": re.compile(r"(?<![\w.])(?:json|json_util|bson\.json_util)\.loads\(\s*(?:[fF][rR]?[\"']|[\"'][^\"'\n]*[\"']\s*(?:\+|%)"
                         r"|[A-Za-z_][\w.]*(?:\[[^\]\n]{0,80}\])?\s*\+)"),
    "typescript": re.compile(r"(?<![\w$.])E?JSON\.parse\(\s*(?:\x60[^\x60\n]*\$\{|[\"'][^\"'\n]*[\"']\s*\+|[A-Za-z_$][\w$.]*\s*\+)"),
    "go": re.compile(r"\bbson\.Unmarshal(?:Ext)?JSON\("),
}
_C7_COLLECTION = re.compile(r"\.(?:find\w*|update_\w+|update(?:One|Many)|delete_\w+|delete(?:One|Many)|aggregate|"
                         r"count_?[dD]ocuments|replace_?[oO]ne|Find\w*|UpdateOne|UpdateMany|DeleteOne|DeleteMany|"
                         r"Aggregate|CountDocuments)\(")


def _c7_compound(context: _Context, text: str) -> bool:
    """The expression text composes data into a string: `+`, `%`/`.format(`/f-string (Python), `String.format`/
    `.formatted(` (Java), `${..}` templates (TS), `fmt.Sprintf` (Go); literals and C2 constants are not."""
    t = text.strip()
    blind = _blind(t)
    if re.search(r"\$\{", t) and "\x60" in t:
        return True
    if context.language == "python" and re.match(r"[fF][rR]?[\"']", t) and "{" in t:
        return True
    return re.search(r"\+|\bString\.format\(|\.formatted\(|\bfmt\.Sprintf\(|\.format\(|[\"']\s*%\s*[\w(]", blind) is not None


def _c7_nosql_text(context: _Context) -> dict:
    output, code = {}, context.code
    call = _C7_CALL[context.language]
    collection = None
    for i in _r7b_starts(context):
        if not call.search(code[i]):
            continue
        if context.language in ("python", "typescript"):  # the parsed object must be able to reach a collection call
            if collection is None:
                context.index.spend(len(code) // 8 + 1)
                collection = any(_C7_COLLECTION.search(l) for l in code)
            if not collection:
                continue
        context.index.spend(LINE_COST_7B)
        logic = context.logical[i][0]
        for m in call.finditer(logic):
            args = _arguments(logic[m.end() - 1:])
            if not args:
                continue
            a = re.sub(r"^\s*\[\]byte\(\s*(.*)\)\s*$", r"\1", args[0].strip())
            if _c2_source_constant(context, a):
                continue
            if _c7_compound(context, a) or (context.language in ("java", "go") and _c7_variable_compound(context, a, i)):
                output[i + 1] = True
    return output


def _c7_variable_compound(context: _Context, name: str, i: int) -> bool:
    """A bare name whose last binding before line i in the function composes data (or is appended to)."""
    if not re.fullmatch(r"[A-Za-z_$][\w$]*", name):
        return False
    start_index, _, own = _r7b_scope(context, i)
    if not own:
        return False
    context.index.spend((i - start_index) // 8 + 1)
    binds = re.compile(r"^\s*(?:(?:const|let|var|final|String|var\s+\w+)\s+)?(?:[\w<>\[\]]+\s+)?" + re.escape(name)
                      + r"\s*(?::[^=\n]{1,80})?(?P<op>\+=|:?=)(?![=>])\s*(?P<r>.*)$")
    for k in range(i - 1, start_index - 1, -1):
        b = binds.match(context.code[k])
        if b:
            return b.group("op") == "+=" or _c7_compound(context, context.logical[k][0][context.logical[k][0].find("=") + 1:]
                                                         if context.logical[k][1] > k else b.group("r"))
    return False


# --- G1 C9: sqlx QueryBuilder / Separated receiving raw text (`push(format!(..))`, `push(&s)`) ---
_C9_PUSH = re.compile(r"\.push(?:_unseparated)?\(")


def _c9_query_builder(context: _Context) -> dict:
    output, code = {}, context.code
    for i in _r7b_starts(context):
        if ".push" not in code[i]:
            continue
        logic = context.logical[i][0]
        receiver = re.match(r"\s*(?P<r>[a-z_]\w*)\s*\.\s*push(?:_unseparated|_bind)?\(", logic)
        if not receiver:
            continue
        start_index, _, own = _r7b_scope(context, i)
        context.index.spend(LINE_COST_7B + (i - start_index) // 8)
        r = re.escape(receiver.group("r"))
        constructor = re.compile(r"\b" + r + r"\s*(?::\s*(?:sqlx::)?(?:QueryBuilder|Separated)\b[^=\n]*)?=\s*(?:[\w:]*QueryBuilder"
                                r"(?:::<[^>\n]*>)?::new\(|[a-z_]\w*\.separated\()|\b" + r + r"\s*:\s*(?:&\s*mut\s+)?(?:sqlx::)?"
                                r"(?:QueryBuilder|Separated)\b")
        if not any(constructor.search(context.code[k]) or constructor.search(context.logical[k][0])
                   for k in range(start_index if own else 0, i + 1)):
            continue
        for m in _C9_PUSH.finditer(logic):
            args = _arguments(logic[m.end() - 1:])
            if args and not _c2_source_constant(context, args[0]):
                output[i + 1] = True
                break
    return output
