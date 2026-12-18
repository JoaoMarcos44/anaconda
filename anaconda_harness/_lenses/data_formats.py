"""Data format and parser configuration checks."""
from __future__ import annotations

import re

from .constants import _shadowed_until
from .guards import _constant_filter, _narrow_rule
from .index import _declaration_text
from .integrity_checks import _binding_unique, _chain, _rebound_outside
from .scopes import _Context, _dominates, _file_context, _reassigns, _scope
from .syntax import _arguments, _end_python, _indent, _statement


def _pattern_ois(context: _Context, expr: str) -> list[str] | None:
    """D4: the `;`-split rules of `ObjectInputFilter.Config.createFilter(P)` (inline, or a static final field) with P
    built only from string literals and `+`; None when not provable."""
    e = expr.strip()
    m = re.fullmatch(r"ObjectInputFilter\.Config\.createFilter\(\s*(?P<l>\"[^\"\n]{0,400}\"(?:\s*\+\s*\"[^\"\n]{0,400}\"){0,20})\s*\)", e)
    if m:
        pattern = "".join(re.findall(r"\"([^\"\n]*)\"", m.group("l")))
    elif re.fullmatch(r"[A-Z_][A-Z0-9_]*", e) and not _shadowed_until(context, e, 0):
        pattern = _constant_filter(context.code, e)
    else:
        pattern = None
    return [r.strip() for r in pattern.split(";")] if pattern else None


def _filter_ois_ok(rules: list[str] | None) -> bool:
    return bool(rules) and rules[-1] == "!*" and "*" not in rules and "**" not in rules \
        and all(map(_narrow_rule, rules[:-1])) \
        and not any(r.startswith(_D4_VENDORS) for r in rules[:-1] if not r.startswith("!"))


def _ois_filtered(context: _Context, i: int) -> bool:
    """D4: every ObjectInputStream construction/read on line i is on a stream `v` whose deny-by-default literal filter
    (`v.setObjectInputFilter(F)`, F ending `!*`, narrow allow rules) is set in the same function before every read of
    `v` and dominates it; or a JVM-wide `ObjectInputFilter.Config.setSerialFilter(F)` with such F is in the files."""
    if context.language != "java" or context.index is None:
        return False
    file = _file_context(context)
    if ("d4_global",) not in file._searches:
        ok = False
        for c in sorted(context.index.with_word("setSerialFilter")):
            if context.index.files[c][0] != "java":
                continue
            for l in context.index.code(c):
                g = re.search(r"ObjectInputFilter\.Config\.setSerialFilter\(\s*(?P<f>.+?)\s*\)\s*;", l)
                if g and _filter_ois_ok(_pattern_ois(file if c == context.path else file, g.group("f"))):
                    ok = True
        file._searches[("d4_global",)] = ok
    if file._searches[("d4_global",)]:
        return True
    logic, code = context.logical[i][0], context.code
    uses = [("decl", m.group("v")) for m in re.finditer(r"\b(?P<v>[a-z_]\w*)\s*=\s*new\s+ObjectInputStream\(", logic)]
    uses += [("le", m.group("v")) for m in re.finditer(r"\b(?P<v>[a-z_]\w*)\s*\.\s*read(?:Object|Unshared)\(", logic)]
    total = len(re.findall(r"\bnew\s+ObjectInputStream\(|\.read(?:Object|Unshared)\(", logic))
    if not uses or len(uses) != total:
        return False
    start_index, end, own = _scope(context, i)
    if not own:
        return False
    for kind, v in uses:
        vv = re.escape(v)
        sets = [h for h in range(start_index, end + 1)
                if (s := re.match(r"^\s*" + vv + r"\.setObjectInputFilter\(\s*(?P<f>.+?)\s*\)\s*;\s*$", code[h]))
                and _filter_ois_ok(_pattern_ois(context, s.group("f")))]
        bindings = [j for j in range(start_index, end + 1) if _reassigns(code[j], v)]
        if len(bindings) != 1 or not sets:
            return False
        h = sets[0]
        first = next((j for j in range(bindings[0] + 1, end + 1) if code[j].strip()
                         and not code[j].strip().startswith(("//", "*", "/*"))), None)
        if h != first:  # the filter must be the first statement after the stream is bound (fail closed, as in S0)
            return False
        reads = [j for j in range(start_index, end + 1) if re.search(r"\b" + vv + r"\s*\.\s*read(?:Object|Unshared|Fields)?\(", code[j])]
        if h < bindings[0] or any(j <= h or not _dominates(context, h, j) for j in reads):
            return False
        if kind == "le" and not (h < i and _dominates(context, h, i)):
            return False
    return True


_D4_VENDORS = ("org.apache.", "org.springframework.", "com.sun.", "sun.", "javax.management", "java.rmi", "org.codehaus.groovy",
               "bsh.", "com.mchange", "org.hibernate", "com.alibaba", "org.jboss", "clojure.", "org.mozilla", "com.fasterxml")
_D5_JDK = frozenset("ArrayList LinkedList HashMap LinkedHashMap TreeMap HashSet LinkedHashSet String Integer Long Short Byte "
                    "Double Float Boolean Character BigDecimal BigInteger LocalDate LocalDateTime LocalTime Instant "
                    "OffsetDateTime ZonedDateTime Duration Period".split())


def _class_declared(context: _Context, name: str) -> bool:
    """A class/record/interface/enum `name` is declared in some analysed Java file."""
    return any(context.index.files[c][0] == "java" and any(
        re.search(r"\b(?:class|record|interface|enum)\s+" + re.escape(name) + r"\b", l) for l in context.index.code(c))
        for c in sorted(context.index.with_word(name)))


def _ptv_narrow(context: _Context, i: int) -> bool:
    """D5: `activateDefaultTyping(ptv, ..)` / `enableDefaultTyping(ptv, ..)` whose validator is an inline
    `BasicPolymorphicTypeValidator.builder()...build()` (or a local bound once to one) where every allowIf* argument is
    narrow: a >=2-segment package prefix ending in "." (not java./javax./gadget vendors), a class declared in the
    analysed files or a concrete JDK value/collection class, or allowIfSubTypeIsArray()."""
    if context.language != "java" or context.index is None:
        return False
    logic = context.logical[i][0]
    calls = list(re.finditer(r"\b(?:enable|activate)DefaultTyping\(", logic))
    if not calls or len(calls) != len(re.findall(r"DefaultTyping\(|LaissezFaire", logic)):
        return False
    start_index, _, own = _scope(context, i)
    for c in calls:
        args = [a.strip() for a in _arguments(logic[c.end() - 1:])]
        if not args or not args[0]:
            return False
        ptv = args[0]
        if re.fullmatch(r"[a-z_]\w*", ptv):
            binding = _binding_unique(context, ptv, start_index, i) if own else None
            if binding is None:
                return False
            ptv = _statement(context.code, binding[0])
            ptv = ptv[ptv.find("=") + 1:].strip().rstrip(";").strip()
        call_chain = _chain(re.sub(r"\s+", " ", ptv))
        if not call_chain or call_chain[0] != ("BasicPolymorphicTypeValidator", None) or call_chain[1][0] != "builder" or call_chain[-1][0] != "build":
            return False
        rules = call_chain[2:-1]
        if not rules:
            return False
        for method, a in rules:
            a = (a or "").strip()
            if method == "allowIfSubTypeIsArray" and not a:
                continue
            if method not in ("allowIfSubType", "allowIfBaseType"):
                return False
            s = re.fullmatch(r"\"(?P<p>[a-z_]\w*(?:\.[a-z_]\w*)+\.)\"", a)
            if s:
                if s.group("p").startswith(("java.", "javax.") + _D4_VENDORS):
                    return False
                continue
            k = re.fullmatch(r"(?:[\w.]+\.)?(?P<n>[A-Z]\w*)\.class", a)
            if not k or k.group("n") in ("Object", "Serializable", "Comparable", "Cloneable"):
                return False
            if k.group("n") not in _D5_JDK and not _class_declared(context, k.group("n")):
                return False
    return True


_D2_INERT = frozenset(
    [("builtins", n) for n in "set frozenset list dict tuple str bytes bytearray int float complex bool slice range".split()]
    + [("datetime", n) for n in "date datetime time timedelta timezone".split()]
    + [("decimal", "Decimal"), ("fractions", "Fraction"), ("collections", "OrderedDict"), ("collections", "deque"),
       ("collections", "Counter"), ("uuid", "UUID")])


def _allowlist_pickle(context: _Context, name: str) -> bool:
    """D2: module-level literal set/frozenset/tuple/dict of exact (module, name) pairs (or "module.name" strings),
    all inert, bound once and never mutated in any analysed file."""
    file = _file_context(context)
    key = ("d2_lista", name)
    if key in file._searches:
        return file._searches[key]
    file._searches[key] = False
    n = re.escape(name)
    defs = [j for j, l in enumerate(file.code) if re.match(r"^" + n + r"\s*(?::[^=\n]{1,40})?=(?!=)", l)]
    if len(defs) != 1 or _rebound_outside(file, name):
        return False
    text = _declaration_text(file.lines, defs[0], file.lines[defs[0]].find("=") + 1)
    if text is None:
        return False
    body = re.sub(r"^\s*(?:frozenset\(|set\(|tuple\()?", "", text.strip())
    if not body or body[0] not in "{([":
        return False
    pairs = re.findall(r"\(\s*[\"']([\w.]+)[\"']\s*,\s*[\"'](\w+)[\"']\s*\)", body)
    names = re.findall(r"(?<![(,]\s)[\"']([\w.]+)\.(\w+)[\"']", re.sub(r"\(\s*[\"'][\w.]+[\"']\s*,\s*[\"']\w+[\"']\s*\)", " ", body))
    rest = re.sub(r"\(\s*[\"'][\w.]+[\"']\s*,\s*[\"']\w+[\"']\s*\)\s*(?::\s*[\w.]+)?|[\"'][\w.]+[\"']\s*(?::\s*[\w.]+)?", " ", body)
    items = pairs + names
    file._searches[key] = bool(items) and re.fullmatch(r"[\s{}()\[\],]*\)?", rest) is not None \
        and all(x in _D2_INERT for x in items) \
        and not any(re.search(r"(?<![\w.])" + n + r"\s*(?:\.\s*(?:add|update|append|extend|insert|setdefault|__setitem__)\(|\[[^\]]*\]\s*=|\|=)", l)
                    for c in sorted(context.index.with_word(name)) for l in context.index.code(c))
    return file._searches[key]


def _unpickler_restricted(context: _Context, class_name: str) -> bool:
    """D2: same-file `class C(pickle.Unpickler)` whose `find_class(self, m, n)` returns a global only under an exact
    `(m, n)` membership in an inert literal allowlist (positive `if` holding just the return, or a dominating
    negated test that raises), and whose last statement raises; or returns `MAP[(m, n)]` in a `try` whose `except
    KeyError` raises."""
    file = _file_context(context)
    headers = [j for j, l in enumerate(file.code)
                  if re.match(r"^class\s+" + re.escape(class_name) + r"\(\s*(?:pickle\.|_pickle\.|cPickle\.)?Unpickler\s*\)\s*:", l)]
    if len(headers) != 1:
        return False
    end_class = _end_python(file.code, headers[0], 0)
    defs = [j for j in range(headers[0] + 1, end_class + 1)
            if re.match(r"^\s+def\s+find_class\(\s*self\s*,\s*(?P<m>\w+)\s*,\s*(?P<n>\w+)\s*\)\s*:", file.code[j])]
    if len(defs) != 1:
        return False
    d = re.match(r"^(\s+)def\s+find_class\(\s*self\s*,\s*(?P<m>\w+)\s*,\s*(?P<n>\w+)\s*\)\s*:", file.code[defs[0]])
    m, n, end = d.group("m"), d.group("n"), _end_python(file.code, defs[0], len(d.group(1)))
    body = [l for l in file.code[defs[0] + 1:end + 1] if l.strip()]
    if not body or any(_reassigns(l, m) or _reassigns(l, n) for l in body):
        return False
    key = r"(?:\(\s*" + m + r"\s*,\s*" + n + r"\s*\)|f[\"']\{" + m + r"\}\.\{" + n + r"\}[\"']|" + m + r"\s*\+\s*[\"']\.[\"']\s*\+\s*" + n + r")"
    super_ = r"return\s+(?:super\(\)|super\(\s*\w+\s*,\s*self\s*\)|(?:pickle\.|_pickle\.)?Unpickler)\.find_class\(\s*(?:self\s*,\s*)?" + m + r"\s*,\s*" + n + r"\s*\)"
    base = _indent(body[0])
    top = [l.strip() for l in body if _indent(l) == base]
    text = "\n".join(l.strip() for l in body)
    pos = re.fullmatch(r"if\s+" + key + r"\s+in\s+(?P<a>[A-Za-z_]\w*)\s*:\n" + super_ + r"\n(?P<r>raise\b.*)", text)
    neg = re.fullmatch(r"if\s+" + key + r"\s+not\s+in\s+(?P<a>[A-Za-z_]\w*)\s*:\nraise\b[^\n]*\n" + super_, text)
    mapping = re.fullmatch(r"try\s*:\nreturn\s+(?P<a>[A-Za-z_]\w*)\[\s*" + key + r"\s*\]\nexcept\s+KeyError(?:\s+as\s+\w+)?\s*:\nraise\b[^\n]*", text)
    finding = pos or neg or mapping
    return bool(finding) and len(top) >= 2 and _allowlist_pickle(context, finding.group("a"))


def _unpickler_safe(sinks, context: _Context, i: int) -> bool:
    """D2 credit: every sink match on line i is an instantiation of a same-file restricted Unpickler subclass."""
    if context.language != "python" or context.index is None:
        return False
    logic = context.logical[i][0]
    declared = set(re.findall(r"(?m)^class\s+(\w+)\(\s*(?:pickle\.|_pickle\.|cPickle\.)?Unpickler\s*\)", context.text))
    instance = re.compile(r"(?<![\w.])(?<!class )(?P<c>\w*Unpickler" + "".join("|" + re.escape(c) for c in sorted(declared))
                           + r")\(")
    classes = [x.group("c") for x in instance.finditer(logic)]
    if not classes or not all(_unpickler_restricted(context, c) for c in classes):
        return False
    return not any(p.search(instance.sub(" (", logic)) for p in sinks)


def _torch_safe(sinks, context: _Context, i: int) -> bool:
    """D3: every `torch.load(` call of the statement passes the literal `weights_only=True` as a top-level argument,
    no other sink matches, and no analysed file widens the weights-only allowlist (`add_safe_globals`,
    `safe_globals(`, `weights_only_unpickler`)."""
    if context.language != "python" or context.index is None:
        return False
    if any(context.index.with_word(w) for w in ("add_safe_globals", "safe_globals", "weights_only_unpickler")):
        return False
    logic = context.logical[i][0]
    calls = list(re.finditer(r"\btorch\.load\(", logic))
    if not calls:
        return False
    for c in calls:
        args = [a.strip() for a in _arguments(logic[c.end() - 1:])]
        if not any(re.fullmatch(r"weights_only\s*=\s*True", a) for a in args):
            return False
    return not any(p.search(re.sub(r"\btorch\.load\(", "torch_ok(", logic)) for p in sinks)


_D9_SCHEMA = re.compile(r"(?:yaml|jsyaml|jsYaml|YAML)\.(?:CORE|JSON|FAILSAFE)_SCHEMA")


def _const_ts(context: _Context, name: str, i: int) -> str | None:
    """Right-hand side of the single `const nome = ...` binding of the file (TS), never otherwise rebound."""
    bindings = [j for j, l in enumerate(context.code) if _reassigns(l, name)]
    if len(bindings) != 1:
        return None
    m = re.match(r"^\s*(?:export\s+)?const\s+" + re.escape(name) + r"\s*(?::[^=\n]{1,60})?=\s*(?P<r>.+?)\s*;?\s*$",
                 _statement(context.code, bindings[0]))
    return m.group("r") if m else None


def _yaml_schema_safe(sinks, context: _Context, i: int) -> bool:
    """D9: every js-yaml `load`/`loadAll` call of the statement takes options whose `schema` resolves (inline, or
    through `const` bindings, no `.extend`) to exactly CORE_SCHEMA, JSON_SCHEMA or FAILSAFE_SCHEMA."""
    if context.language != "typescript":
        return False
    logic = context.logical[i][0]
    calls = list(re.finditer(r"\b(?:yaml|jsyaml|jsYaml|YAML)\.(?:load|loadAll|unsafeLoad)\(", logic))
    if not calls or "unsafeLoad" in logic:
        return False
    for c in calls:
        args = [a.strip() for a in _arguments(logic[c.end() - 1:])]
        options = [a for a in args[1:] if a.startswith("{") or re.fullmatch(r"[A-Za-z_$][\w$]*", a)]
        if not options:
            return False
        o = options[-1]
        if not o.startswith("{"):
            o = _const_ts(context, o, i) or ""
        s = re.search(r"\bschema\s*:\s*(?P<v>[\w$.]+)\s*[,}]", o)
        if not s or len(re.findall(r"\bschema\s*:", o)) != 1 or re.search(r"\.\.\.", o):
            return False
        v = s.group("v")
        for _ in range(2):
            if _D9_SCHEMA.fullmatch(v):
                break
            v = _const_ts(context, v, i) or "" if re.fullmatch(r"[A-Za-z_$][\w$]*", v) else ""
        if not _D9_SCHEMA.fullmatch(v.strip()):
            return False
    rest = re.sub(r"\b(?:yaml|jsyaml|jsYaml|YAML)\.(?:load|loadAll)\(", "yaml_ok(", logic)
    return not any(p.search(rest) for p in sinks)


def _bincode_bounded(sinks, context: _Context, i: int) -> bool:
    """D10: every bincode decode of the statement is bounded by its own options: the receiver chain (inline, or the
    single `let` binding of the receiver variable) or, in bincode 2, the config argument (inline or bound once)
    contains `.with_limit(` / `.with_limit::<N>()`. Free bincode 1 functions (`bincode::deserialize`) never are."""
    if context.language != "rust":
        return False
    logic = context.logical[i][0]
    start_index, _, own = _scope(context, i)
    limit = re.compile(r"\.with_limit(?:::<[^<>()]*>)?\(")

    def bounded(expr: str) -> bool:
        e = expr.strip().lstrip("&").strip()
        if limit.search(e) and re.search(r"\bbincode::", e):
            return True
        if re.fullmatch(r"[a-z_]\w*", e) and own:
            binding = _binding_unique(context, e, start_index, i)
            return binding is not None and bool(limit.search(binding[1])) and "bincode::" in binding[1] and "mut" not in \
                context.code[binding[0]].split("=")[0]
        return False
    found = False
    for m in re.finditer(r"(?P<r>(?:bincode::)?[\w:]*(?:\([^()]*\))?(?:\.\w+(?:::<[^<>]*>)?\([^()]*\))*)\s*\.\s*"
                         r"(?P<f>deserialize\w*)\s*(?:::<[^<>]*>)?\(", logic):
        found = True
        if not bounded(m.group("r")):
            return False
    for m in re.finditer(r"\bbincode::(?:serde::)?(?P<f>decode_from_slice|decode_from_std_read|decode_from_reader|"
                         r"borrow_decode_from_slice)\(", logic):
        found = True
        args = [a.strip() for a in _arguments(logic[m.end() - 1:])]
        if len(args) < 2 or not bounded(args[-1]):
            return False
    if not found:
        return False
    rest = re.sub(r"\bbincode::(?:serde::)?(?:decode_from_slice|decode_from_std_read|decode_from_reader|"
                   r"borrow_decode_from_slice)\(|\.\s*deserialize\w*\s*(?:::<[^<>]*>)?\(", "ok(", logic)
    rest = re.sub(r"\bbincode::", "bc_", rest)
    return not any(p.search(rest) for p in sinks)


_C2_FACTORY = re.compile(r"\b(?P<v>[a-z_]\w*)\s*=\s*(?P<t>DocumentBuilderFactory|SAXParserFactory|XMLInputFactory|"
                         r"TransformerFactory|SchemaFactory|XMLReaderFactory)\.(?:newInstance|newDefaultInstance|"
                         r"newFactory|createXMLReader)\(")
_C2_DOCTYPE = r"setFeature\(\s*\"http://apache\.org/xml/features/disallow-doctype-decl\"\s*,\s*true\s*\)"
_C2_ACCESS = r"set(?:Attribute|Property)\(\s*(?:XMLConstants\.|javax\.xml\.XMLConstants\.)?ACCESS_EXTERNAL_{}\s*,\s*\"\"\s*\)"
_C2_FAKE = r"setFeature\(\s*\"[^\"\n]*{}\"\s*,\s*false\s*\)"


def _hardening_sufficient(kind: str, adjustments: str) -> bool:
    """C2/E2: only sufficient JAXP/StAX hardening sets count (single weak settings are not enough)."""
    def has(p: str) -> bool:
        return re.search(p, adjustments) is not None
    dtd = has(_C2_ACCESS.format("DTD"))
    triple = all(has(_C2_FAKE.format(f)) for f in ("external-general-entities", "external-parameter-entities",
                                                      "load-external-dtd"))
    if kind in ("DocumentBuilderFactory", "SAXParserFactory", "XMLReaderFactory"):
        return has(_C2_DOCTYPE) or triple or (dtd and kind != "XMLReaderFactory")
    if kind == "XMLInputFactory":
        return has(r"setProperty\(\s*XMLInputFactory\.(?:SUPPORT_DTD|IS_SUPPORTING_EXTERNAL_ENTITIES)\s*,\s*"
                   r"(?:false|Boolean\.FALSE)\s*\)")
    if kind == "TransformerFactory":
        return dtd and has(_C2_ACCESS.format("STYLESHEET"))
    return dtd and has(_C2_ACCESS.format("SCHEMA"))  # SchemaFactory


def _xxe_hardened(context: _Context, i: int) -> bool:
    """C2 (E1+E2): every factory created on line i (`V = <Factory>.newInstance()`, at any block depth) receives a
    sufficient hardening set in the straight-line statements that follow in the same block, before any builder/parser
    is derived from V; vetoed by a re-enabling setting or a custom resolver anywhere in the file."""
    if context.language != "java":
        return False
    logic = context.logical[i][0]
    creations = list(_C2_FACTORY.finditer(logic))
    if not creations or len(creations) != len(re.findall(r"Factory\.(?:newInstance|newDefaultInstance|newFactory|"
                                                       r"createXMLReader)\(|new\s+SAX(?:Builder|Reader)\(|"
                                                       r"\.createUnmarshaller\(", logic)):
        return False
    text = "\n".join(context.lines)
    if re.search(r"disallow-doctype-decl\"\s*,\s*false|SUPPORT_DTD\s*,\s*(?:true|Boolean\.TRUE)|"
                 r"set(?:EntityResolver|XMLResolver)\(", text):
        return False
    base = _indent(context.lines[i])
    for c in creations:
        v, adjustments = re.escape(c.group("v")), []
        for j in range(i + 1, min(len(context.lines), i + 60)):
            line = context.lines[j]
            if not line.strip() or line.strip().startswith("//"):
                continue
            if _indent(line) < base:
                break
            if _indent(line) > base:
                continue
            m = re.match(r"^\s*" + v + r"\s*\.\s*(?P<f>set\w+)\(", line)
            if not m:
                break
            adjustments.append(re.sub(r"\s+", " ", _statement(context.lines, j)))
        if not _hardening_sufficient(c.group("t"), "\n".join(adjustments)):
            return False
    return True


_C3_UNSAFE_OPTIONS = re.compile(r"\b(?:load_dtd|dtd_validation|huge_tree_dtd)\s*=\s*True\b|\bno_network\s*=\s*False\b|\*\*|"
                       r"\bresolve_entities\s*=\s*(?!False\b)")


def _constructor_lxml_safe(text: str) -> bool:
    m = re.fullmatch(r"(?:lxml\.)?etree\.XMLParser\((?P<a>.*)\)", re.sub(r"\s+", " ", text.strip()))
    return bool(m) and re.search(r"\bresolve_entities\s*=\s*False\b", m.group("a")) is not None \
        and not _C3_UNSAFE_OPTIONS.search(m.group("a")) and "(" not in m.group("a").replace("etree.", "")


def _parser_lxml(context: _Context, expr: str) -> bool:
    """C3: E is a zero-argument call to a parameterless function of the analysed files whose body is a single
    `return etree.XMLParser(resolve_entities=False, ...)`, or a module-level name bound once to such a constructor."""
    e = expr.strip()
    if _constructor_lxml_safe(e):
        return True
    call = re.fullmatch(r"(?P<f>[A-Za-z_]\w*)\(\s*\)", e)
    name = call.group("f") if call else e if re.fullmatch(r"[A-Z_][A-Z0-9_]*", e) else None
    if name is None or context.index is None:
        return False
    findings = []
    for c in sorted(context.index.with_word(name)):
        if context.index.files[c][0] != "python":
            continue
        code = context.index.code(c)
        context.index.spend(len(code) // 8 + 1)
        if any(".resolvers.add(" in l for l in code):
            return False
        for j, l in enumerate(code):
            if call and re.match(r"^def\s+" + re.escape(name) + r"\(\s*\)\s*(?:->[^:]+)?:", l):
                body = []
                for k in range(j + 1, len(code)):
                    if code[k].strip() and _indent(code[k]) == 0:
                        break
                    body.append(code[k])
                instr = [x.strip() for x in body if x.strip() and not x.strip().startswith("#")]
                text = " ".join(instr)
                r = re.fullmatch(r"(?:(?:\"\"\"|''')?\s*)?return\s+(?P<c>.+)", text)
                findings.append(bool(r) and _constructor_lxml_safe(r.group("c")))
            elif not call and _reassigns(l, name):
                r = re.match(r"^" + re.escape(name) + r"\s*(?::[^=]+)?=\s*(?P<c>.+)$", _statement(code, j))
                findings.append(bool(r) and _indent(l) == 0 and _constructor_lxml_safe(r.group("c")))
    return len(findings) == 1 and findings[0]


def _lxml_safe(sinks, context: _Context, i: int) -> bool:
    """C3: every lxml parse call of the statement passes a parser proven safe by `_parser_lxml`."""
    if context.language != "python":
        return False
    logic = context.logical[i][0]
    calls = list(re.finditer(r"\b(?:lxml\.)?etree\.(?:fromstring|XML|parse)\(", logic))
    if not calls:
        return False
    for c in calls:
        args = [a.strip() for a in _arguments(logic[c.end() - 1:])]
        kw = [a.split("=", 1)[1] for a in args if re.match(r"parser\s*=", a)]
        p = kw[0] if kw else args[1] if len(args) > 1 and "=" not in args[1] else None
        if p is None or not _parser_lxml(context, p):
            return False
    rest = re.sub(r"\b(?:lxml\.)?etree\.(?:fromstring|XML|parse)\(", "lx_ok(", logic)
    return not any(s.search(rest) for s in sinks)
