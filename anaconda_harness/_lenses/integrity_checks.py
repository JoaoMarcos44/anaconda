"""Track keys, calls and integrity checks within a file."""
from __future__ import annotations

import re

from .constants import _shadowed_until
from .scopes import (
    _ASSIGNS_IN, _Context, _condition, _disjoint, _disjoint_parts, _file_context, _output, _reassigns, _scope,
)
from .syntax import _ASSIGNMENT, _arguments, _call_end, _end_grouping, _parameters, _statement, _without_texts

_COMPARES_MAC = re.compile(r"(?:\bhmac\.(?:Equal|compare_digest)|\bMessageDigest\.isEqual|(?<![\w$.])(?:crypto\.)?"
                          r"timingSafeEqual)\(")
_NO_LITERAL = r"[^,()\"'\x60\n]{1,80}?"
_MAC_IN_LINE = (
    r"hmac\.new\(\s*(?P<k>" + _NO_LITERAL + r")\s*,\s*(?:msg\s*=\s*)?@v@\s*,\s*[\w.=\s]{1,80}\)\.(?:hex)?digest\(\)",
    r"hmac\.digest\(\s*(?P<k>" + _NO_LITERAL + r")\s*,\s*@v@\s*,\s*[^()\n]{1,80}\)",
    r"(?:crypto\.)?createHmac\(\s*[^,()\n]{1,80},\s*(?P<k>" + _NO_LITERAL + r")\s*\)\.update\(\s*@v@\s*\)\.digest\([^()\n]{0,20}\)",
)

# Helper bodies computing a keyed MAC of a parameter (@k@ key, @m@ message), per language.
_MAC_HELPER = {
    "go": (r"\bhmac\.New\(\s*[\w.]+\s*,\s*@k@\s*\)", r"\.Write\(\s*@m@\s*\)", r"\.Sum\("),
    "python": (r"\bhmac\.new\(\s*@k@\s*,\s*(?:msg\s*=\s*)?@m@\s*[,)]",),
    "typescript": (r"\bcreateHmac\([^,()\n]{1,80},\s*@k@\s*\)\.update\(\s*@m@\s*\)",),
    "java": (r"\bnew\s+SecretKeySpec\(\s*@k@\b", r"\.doFinal\(\s*@m@\s*\)"),
    "rust": (r"\bnew_from_slice\(\s*&?@k@\b", r"\.update\(\s*&?@m@\s*\)", r"\.(?:finalize|verify_slice)\("),
}


def _mac_verified(context: _Context, value: str, k: int) -> bool:
    """K8: line k is `if !<constant-time compare>(a, b) <exit>` where a or b is a keyed MAC of `value` (inline, or
    through a strictly resolved same-file helper), the key is not a literal, and the other operand is not itself a
    MAC. Known limit (skeptic L1, adversarial only): a key that is a function parameter is accepted, since verifier
    helpers legitimately take their key as an argument."""
    condition = _condition(context, k)
    if condition is None or not _output(context, k):
        return False
    parts = _disjoint_parts(context, k) or [condition]  # M1d/M7a: extra disjuncts only exit more often
    for part in parts:
        denied = re.fullmatch(r"\s*(?:!\s*|not\s+)(?P<x>.*?)\s*", part, re.S)
        m = _COMPARES_MAC.match(denied.group("x")) if denied else None
        if not m:
            continue
        x = denied.group("x")
        end = m.end() - 1 + _call_end(x[m.end() - 1:])
        if x[end:].strip():
            continue
        args = [a.strip() for a in _arguments(x[m.end() - 1:end])]
        # the expected tag must come from outside: a MAC compared with another MAC of the data is always equal
        if len(args) == 2 and any(_mac_of(context, a, value, k) and not _looks_mac(context, b, k)
                                  for a, b in (args, args[::-1])):
            return True
    return False


def _looks_mac(context: _Context, expression: str, k: int) -> bool:
    """`expression` is a MAC computation (inline or a same-file MAC helper over any argument), or a name bound to one
    in the function before line k."""
    names = re.findall(r"(?<![\w$.])[A-Za-z_]\w*", expression)
    if any(_mac_of(context, expression, n, k) for n in names) or re.search(r"\b(?:hmac\.(?:new|digest|New)|createHmac|"
                                                                        r"doFinal|new_from_slice)\b", expression):
        return True
    if re.fullmatch(r"[A-Za-z_]\w*", expression):
        start_index, _, _ = _scope(context, k)
        for j in range(start_index, k):
            m = _ASSIGNMENT.match(context.code[j])
            if m and m.group("t") == expression and _looks_mac(context, context.code[j][m.end():].strip().rstrip(";"), j):
                return True
    return False


def _mac_of(context: _Context, expression: str, value: str, k: int | None = None) -> bool:
    v = re.escape(value)
    if any(re.fullmatch(f.replace("@v@", v), expression) for f in _MAC_IN_LINE):
        return True
    call = re.fullmatch(r"(?:(?P<q>[a-z_]\w*)\.)?(?P<f>[A-Za-z_]\w*)(?P<a>\(.*\))", expression)
    models = _MAC_HELPER.get(context.language)
    if not call or not models or context.index is None or context.path not in context.index.files:
        return False
    code = context.code
    definitions = [(a, b) for n, a, b in context.index.functions(context.path) if n == call.group("f")]
    keys_extra = []
    if call.group("q"):
        # M7b: a Go method on the caller's own receiver (same name and type); its key may be a receiver field
        receiver = _receiver_go(context, k) if context.language == "go" and k is not None else None
        if receiver is None or receiver[0] != call.group("q"):
            return False
        definitions = [(a, b) for a, b in definitions if (_line_receiver(code[a]) or ("", ""))[1] == receiver[1]]
        if len(definitions) == 1:
            keys_extra = [re.escape(_line_receiver(code[definitions[0][0]])[0]) + r"\s*\.\s*[A-Za-z_]\w*"]
    elif context.language == "go":
        definitions = [(a, b) for a, b in definitions if _line_receiver(code[a]) is None]
    keys_extra += _environment_keys(context)  # P13 (cycle 8): a module key bound once from env
    if len(definitions) != 1:
        return False
    start_index, end = definitions[0]
    params = _parameters(context.language, code, start_index, call.group("f"))
    args = [a.strip() for a in _arguments(call.group("a"))]
    if len(args) != len(params) or value not in args:
        return False
    m = params[args.index(value)]
    body = "\n".join(_without_texts(l) for l in code[start_index + 1:end + 1])
    if any(_reassigns(l, p) for l in code[start_index + 1:end + 1] for p in params):
        return False
    for key, arg in [(re.escape(c), a) for c, a in zip(params, args)] + [(c, "") for c in keys_extra]:
        if key == re.escape(m) or re.search(r"[\"'\x60]", arg):
            continue
        if all(re.search(f.replace("@k@", key).replace("@m@", re.escape(m)), body) for f in models):
            return True
    return False


def _line_receiver(line: str) -> tuple[str, str] | None:
    """Go method header `func (r *T) name(`: (receiver name, type)."""
    m = re.match(r"\s*func\s*\(\s*(?P<r>\w+)\s+\*?(?P<t>\w+)\s*\)", line)
    return (m.group("r"), m.group("t")) if m else None


def _receiver_go(context: _Context, k: int) -> tuple[str, str] | None:
    start_index, _, own = _scope(context, k)
    return _line_receiver(context.code[start_index]) if own else None


def _chain(expr: str) -> list[tuple[str, str | None]] | None:
    """`a.b(x).c::d(y)` as [(name, args text or None)], or None when the text is not a plain call/field chain."""
    text, k, output = expr.strip(), 0, []
    while True:
        m = re.compile(r"\s*(?:new\s+)?([A-Za-z_$][\w$]*)\s*").match(text, k)
        if not m:
            return None
        k = m.end()
        args = None
        if k < len(text) and text[k] == "(":
            end = k + _call_end(text[k:])
            if end > len(text) or text[end - 1] != ")":
                return None
            args, k = text[k + 1:end - 1], end
        output.append((m.group(1), args))
        rest = text[k:]
        sep = re.match(r"\s*(?:\.|::|\?\.)\s*", rest)
        if not rest.strip():
            return output
        if not sep:
            return None
        k += sep.end()


def _root(expr: str) -> str | None:
    """Data root of a message/decode expression: wrappers that only re-encode the same bytes are peeled
    (`x.encode()`, `x.as_bytes()`, `Buffer.from(x, ..)`, `[]byte(x)`, base64/hex decodes, `&x`, `x.ok()?`)."""
    e = expr.strip()
    for _ in range(8):
        e = re.sub(r"^&\s*(?:mut\s+)?", "", e.strip())
        e = re.sub(r"(?:\s*\.\s*(?:ok|unwrap|as_ref|as_slice|as_str|to_vec|into_bytes|as_bytes|encode|getBytes|"
                   r"toString|bytes|to_string|clone)\(\s*[^()]*\)|\s*\?)+$", "", e)
        m = re.fullmatch(r"(?:Buffer\.from|\[\]byte|bytes|base64\.\w+|(?:B64|BASE64\w*|URL_SAFE\w*|STANDARD\w*|general_purpose::"
                         r"\w+|base64::\w+(?:::\w+)*)\.decode|Base64\.get\w*Decoder\(\)\.decode|base64\.\w+\.DecodeString|"
                         r"hex::decode|bytes\.fromhex)\(\s*(?P<x>[^,]+?)\s*(?:,[^()]*)?\)", e)
        if not m:
            break
        e = m.group("x")
    return e if re.fullmatch(r"(?:(?:self|this)\.)?[A-Za-z_$][\w$]*", e) else None


_READ_ENVIRONMENT = re.compile(  # an env read with no default (P13; a literal default is a literal key)
    r"(?:os\.environ\[\s*[\"'][\w.-]+[\"']\s*\]|os\.environ\.get\(\s*[\"'][\w.-]+[\"']\s*\)|os\.getenv\(\s*[\"'][\w.-]+[\"']\s*\)"
    r"|process\.env\.[A-Za-z_]\w*(?!\s*(?:\?\?|\|\|))|process\.env\[\s*[\"'][\w.-]+[\"']\s*\](?!\s*(?:\?\?|\|\|))"
    r"|System\.getenv\(\s*\"[\w.-]+\"\s*\)|(?:std::)?env::var(?:_os)?\(\s*\"[\w.-]+\"\s*\)\s*(?:\.expect\([^()]*\)|\.unwrap\(\)|\?))")
_WRAPPED_KEY = re.compile(r"(?:\s*\.\s*(?:encode|getBytes|as_bytes|into_bytes|to_vec|bytes)\(\s*[^()]*\))*\s*;?\s*$")


def _from_environment(expr: str) -> bool:
    """The whole expression is one env read without default, possibly re-encoded (`.encode()`, `Buffer.from(..)`)."""
    e = re.sub(r"^\s*(?:Buffer\.from|bytes)\(\s*(.*?)\s*(?:,\s*[\"'][\w-]+[\"']\s*)?\)\s*$", r"\1", expr.strip())
    m = _READ_ENVIRONMENT.match(e.strip())
    return bool(m) and _WRAPPED_KEY.fullmatch(e.strip()[m.end():]) is not None


def _environment_keys(context: _Context) -> list[str]:
    """P13: names bound exactly once, at module/class level (outside any function), to an env read without default;
    never rebound in any analysed file and never shadowed. Go is excluded (os.Getenv yields "" when unset)."""
    file = _file_context(context)
    key = ("p13_chaves",)
    if key not in file._searches:
        names = []
        if context.language in ("python", "typescript", "java", "rust") and file.index is not None:
            file.index.spend(len(file.code) // 8 + 1)
            for j, line in enumerate(file.code):
                m = re.match(r"^\s*(?:(?:pub(?:\([^)\n]*\))?|export|private|public|protected|static|final|const|"
                             r"readonly|let)\s+)*(?:[\w<>\[\]&']+\s+)?(?P<n>[A-Za-z_]\w*)\s*(?::\s*[^=\n]{1,60})?=\s*"
                             r"(?P<lz>Lazy::new\(\s*(?:move\s*)?\|\|\s*)?(?P<r>.+?)(?(lz)\))\s*;?\s*$", line)
                if not m or file._key("funcao", j)[0] == "funcao" or not _from_environment(m.group("r")):
                    continue
                if context.language == "java" and not re.search(r"\bfinal\b", line):
                    continue
                if context.language == "rust" and re.search(r"\bmut\b", line):
                    continue
                name = m.group("n")
                if _shadowed_until(file, name, j) or _rebound_outside(file, name):
                    continue
                names.append(re.escape(name))
        file._searches[key] = names
    return file._searches[key]


def _rebound_outside(file: _Context, name: str) -> bool:
    """Some analysed file rebinds `name` (`global`, `setattr`, `mod.NAME =`, a second binding)."""
    n = re.escape(name)
    rebinds = re.compile(r"\bglobal\s+(?:\w+\s*,\s*){0,20}" + n + r"\b|\bsetattr\s*\(|(?<![\w$])(?:\w+\.)?" + n
                        + r"\s*(?:[-+*/%&|^]|//|\*\*|<<|>>|\?\?|\|\||&&)?=(?![=>])")
    total = 0
    for c in sorted(file.index.with_word(name)):
        code = file.index.code(c)
        total += sum(1 for l in code if rebinds.search(_without_texts(l)))
    return total != 1


def _key_safe(context: _Context, expr: str, k: int, level: int = 0) -> bool:
    """D1 rule 5 / P13: the MAC key is not a literal: a parameter, an env read, a call without literal arguments, or a
    name whose every binding in the analysed files is itself such a key (two levels)."""
    e = re.sub(r"^\s*(?:new\s+SecretKeySpec|Buffer\.from|\[\]byte|bytes)\(\s*(.*?)\s*(?:,[^()]*)?\)\s*$", r"\1", expr.strip())
    e = re.sub(r"(?:\s*\.\s*(?:encode|getBytes|as_bytes|into_bytes|to_vec|bytes|as_ref|expose_secret)\(\s*[^()]*\))+\s*$",
               "", re.sub(r"^&\s*", "", e.strip()))
    if _from_environment(e) or re.fullmatch(r"(?:std::)?env::var\(\s*\"[\w.-]+\"\s*\)|os\.(?:Getenv|LookupEnv)\(\s*\"[\w.-]+\"\s*\)", e):
        return True
    if re.search(r"[\"'`]", e):
        return False
    m = re.fullmatch(r"(?:(?:self|this|[a-z_]\w*)\.)?(?P<n>[A-Za-z_]\w*)", e)
    if not m:
        return re.fullmatch(r"[A-Za-z_][\w.:]*\(\s*\)", e) is not None  # a zero-argument key getter
    name, n = m.group("n"), re.escape(m.group("n"))
    if level >= 2 or context.index is None:
        return False
    memo = vars(context.index).setdefault("_c8_chaves", {})  # per-run cache: the answer depends on (name, level)
    if (name, level) in memo:
        return memo[(name, level)]
    memo[(name, level)] = False
    binds = re.compile(r"(?<![\w$])" + n + r"\s*(?::\s*[^=;,()\n]{1,60})?\s*:?=(?![=>])\s*(?P<r>[^;\n]+)")
    for c in sorted(context.index.with_word(name)):
        code = context.index.code(c)
        context.index.spend(len(code) // 8 + 1)
        for line in code:
            if name not in line:
                continue
            for b in binds.finditer(line):
                if not _key_safe(context, b.group("r"), k, level + 1):
                    return False
    memo[(name, level)] = True
    return True


_CMP_CT = re.compile(r"(?:\bhmac\.(?:compare_digest|Equal)|(?<![\w$.])compare_digest|\bMessageDigest\.isEqual|"
                     r"(?<![\w$.])(?:crypto\.)?timingSafeEqual|\bsubtle\.ConstantTimeCompare)\(")


def _checks_mac(context: _Context, k: int) -> list[tuple[str, str]]:
    """D1a: line k aborts unless a constant-time MAC check passes. Returns (expected, given) operand pairs, or
    ("@obj", M) for a Rust MAC object verified in place. If-form: one disjunct of an exiting `if` is the negated
    compare (other disjuncts only exit more often; none assigns). Rust: `M.verify_slice(..)` / `.verify(..)` whose
    failure propagates (`?`, `.ok()?`, `.map_err(..)?`, `.expect`, `.unwrap()`)."""
    line = context.code[k]
    st = re.match(r"^\s*(?P<m>[a-z_]\w*)\s*\.\s*verify(?:_slice)?\(\s*[^;]*?\)\s*(?:\.ok\(\)\s*\?|\.map_err\([^;]*\)\s*\?|\?|"
                  r"\.expect\([^;]*\)|\.unwrap\(\))\s*;\s*$", line)
    if st and context.language == "rust":
        return [("@obj", st.group("m"))]
    condition = _condition(context, k)
    if condition is None or not _output(context, k):
        return []
    c = condition.strip()
    while c.startswith("(") and c.endswith(")") and len(_disjoint(c, context.language)) == 1 \
            and _end_grouping(c) == len(c):
        c = c[1:-1].strip()
    parts = _disjoint(c, context.language)
    if any(_ASSIGNS_IN.search(_without_texts(p)) for p in parts):
        return []
    output = []
    for p in parts:
        p = p.strip()
        rs = re.fullmatch(r"(?P<m>[a-z_]\w*)\s*\.\s*verify(?:_slice)?\([^;]*\)\s*\.is_err\(\)", p)
        if rs:
            output.append(("@obj", rs.group("m")))
            continue
        neg = re.fullmatch(r"(?:!\s*|not\s+)(?P<x>.*)", p, re.S)
        x = neg.group("x").strip() if neg else None
        if x is None:
            sub = re.fullmatch(r"(?P<x>subtle\.ConstantTimeCompare\(.*\))\s*(?:!=\s*1|==\s*0)", p, re.S)
            x = sub.group("x") if sub else None
        m = _CMP_CT.match(x) if x else None
        if not m or "ConstantTimeCompare" in m.group(0) and neg:
            continue
        end = m.end() - 1 + _call_end(x[m.end() - 1:])
        if x[end:].strip():
            continue
        args = [a.strip() for a in _arguments(x[m.end() - 1:end])]
        if len(args) == 2:
            output += [(args[0], args[1]), (args[1], args[0])]
    return output


def _binding_unique(context: _Context, name: str, start_index: int, k: int) -> tuple[int, str] | None:
    """(line, right-hand side) of the single binding of `name` in lines ini..k-1 (None when 0 or several)."""
    bindings = [j for j in range(start_index, k) if _reassigns(context.code[j], name)]
    if len(bindings) != 1:
        return None
    j = bindings[0]
    m = re.search(r"(?<![\w$.])" + re.escape(name) + r"\s*(?::\s*[^=;,()\n]{1,60})?\s*:?=(?![=>])\s*(?P<r>.+?)\s*;?\s*$",
                  _statement(context.code, j))
    return (j, m.group("r")) if m else None


def _mac_object(context: _Context, obj: str, start_index: int, k: int) -> tuple[str, list[str], int] | None:
    """A stateful MAC object `obj` bound once in the function (Java `Mac.getInstance` + `.init(K)`, Go `hmac.New(H, K)`,
    Rust `X::new_from_slice(K)`, TS `createHmac(A, K)`): (key, messages fed through `.update`/`.Write`, line)."""
    binding = _binding_unique(context, obj, start_index, k)
    if binding is None:
        return None
    j, rhs = binding
    o = re.escape(obj)
    key = None
    m = (re.fullmatch(r"(?:hmac\.New)\(\s*[\w.]+\s*,\s*(?P<k>.+)\)", rhs)
         or re.fullmatch(r"(?:<\s*)?[\w:<>]+?\s*(?:as\s+[\w:]+\s*>)?::new_from_slice\(\s*(?P<k>.+?)\s*\)\s*(?:\.ok\(\)\s*\?|\?|"
                         r"\.expect\([^()]*\)|\.unwrap\(\)|\.map_err\(.*\)\s*\?)", rhs)
         or re.fullmatch(r"(?:crypto\.)?createHmac\(\s*[^,()]+,\s*(?P<k>.+)\)", rhs))
    if m:
        key = m.group("k")
    elif re.fullmatch(r"Mac\.getInstance\(.*\)", rhs):
        inits = [re.match(r"^\s*" + o + r"\.init\(\s*(?P<k>[^;]+?)\s*\)\s*;", context.code[x]) for x in range(j + 1, k)]
        inits = [x for x in inits if x]
        key = inits[0].group("k") if len(inits) == 1 else None
    if key is None:
        return None
    msgs = [x.group("a") for x in (re.match(r"^\s*" + o + r"\s*\.\s*(?:update|Write)\(\s*(?P<a>.+?)\s*\)\s*;?\s*$",
                                            context.code[y]) for y in range(j + 1, k)) if x]
    return key, msgs, j


def _result_mac(context: _Context, expr: str, start_index: int, k: int, level: int = 0) -> tuple[str, list[str], int] | None:
    """D1 rule 2: `expr` is the direct, untruncated result of a keyed MAC (inline or through a name bound once in the
    function): (key, messages, line of the computation)."""
    e = expr.strip()
    e = re.sub(r"\.encode\(\s*(?:[\"'][\w-]+[\"'])?\s*\)$", "", e)
    if re.fullmatch(r"[A-Za-z_]\w*", e):
        binding = _binding_unique(context, e, start_index, k) if level == 0 else None
        if binding is None:
            return None
        r = _result_mac(context, binding[1], start_index, binding[0], 1)
        return (r[0], r[1], binding[0]) if r else None
    py = re.fullmatch(r"hmac\.new\((?P<a>.*)\)\s*\.\s*(?:hex)?digest\(\s*\)", e) or re.fullmatch(r"hmac\.digest\((?P<a>.*)\)", e)
    if py:
        args = [a.strip() for a in _arguments("(" + py.group("a") + ")")]
        if len(args) == 3 and _call_end("(" + py.group("a") + ")") == len(py.group("a")) + 2:
            return args[0], [re.sub(r"^msg\s*=\s*", "", args[1])], k
        return None
    call_chain = _chain(e)
    if not call_chain:
        return None
    names = [n for n, _ in call_chain]
    if names[-1] in ("doFinal", "Sum", "digest") and len(call_chain) >= 2:
        end_args = call_chain[-1][1]
        if names[-1] == "Sum" and (end_args or "").strip() not in ("nil",):
            return None
        if names[-1] == "digest" and call_chain[0][0] in ("createHmac", "crypto"):
            start = 1 if call_chain[0][0] == "crypto" else 0
            if call_chain[start][0] != "createHmac":
                return None
            a = [x.strip() for x in _arguments("(" + (call_chain[start][1] or "") + ")")]
            ups = call_chain[start + 1:-1]
            if len(a) != 2 or not ups or any(n != "update" for n, _ in ups):
                return None
            return a[1], [x for _, x in ups], k
        if len(call_chain) == 2 and call_chain[0][1] is None:  # obj.doFinal(m) / obj.Sum(nil) / obj.digest()
            obj = _mac_object(context, call_chain[0][0], start_index, k)
            if obj is None:
                return None
            msgs = obj[1] + ([end_args] if names[-1] == "doFinal" and (end_args or "").strip() else [])
            return obj[0], msgs, obj[2]
    return None


def _mac_before(context: _Context, value: str, k: int, last_assignment: int | None) -> bool:
    """D1a (with P13 keys): line k aborts unless a constant-time compare of the full keyed MAC over `value` (or over
    one of several MAC parts) with an external tag passes; the key is not a literal; `value` is not rebound between the
    MAC and the decode (`_guarded` checks the guard is after the last binding and dominates the sink)."""
    if context.index is None or context.language not in ("python", "java", "typescript", "go", "rust"):
        return False
    start_index, _, own = _scope(context, k)
    if not own:
        return False
    for expected, supplied in _checks_mac(context, k):
        if expected == "@obj":
            r = _mac_object(context, supplied, start_index, k)
        else:
            if _looks_mac(context, supplied, k) or _result_mac(context, supplied, start_index, k) is not None:
                continue  # the tag must come from outside
            r = _result_mac(context, expected, start_index, k)
        if r is None:
            continue
        key, msgs, line = r
        if (last_assignment is not None and line <= last_assignment) or not _key_safe(context, key, k):
            continue
        if any(_root(m) == value for m in msgs):
            return True
    return False
