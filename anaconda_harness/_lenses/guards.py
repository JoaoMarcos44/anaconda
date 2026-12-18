"""Guards, returns, field references and disjoint conditions."""
from __future__ import annotations

import re

from .constants import _lists_visible
from .containment import _NORMALIZES, _contained, _relative, _root_or_contained
from .integrity_checks import _mac_before, _mac_verified
from .patterns import (
    _CALL_LOOSE, _CALL_RHS, _CONJUNCTION, _ENSURE, _IF_DENIED, _IF_ERROR, _LIST, _LITERALS, _REST_CALL,
)
from .scopes import (
    _ASSIGNS_IN, _Context, _at_loop_top, _at_top, _body_in_line, _condition, _disjoint, _guard_in_line,
    _last_assignment, _output, _scope, _sentinel_excluded,
)
from .syntax import _ASSIGNMENT, _arguments, _awaited, _call_end, _without_texts


def _argument_is(argument: str, value: str) -> bool:
    return re.fullmatch(r"\s*&?\*?" + re.escape(value) + r"(?:\.as_str\(\))?\s*", argument) is not None


def _guard_helper(context: _Context, value: str, k: int) -> str:
    """Line k calls a local helper that checks `value` itself and stops the caller on failure: kind of exit or ''."""
    line, lang = context.code[k], context.language
    if context.index is None:
        return ""
    for pattern in (_IF_DENIED, _IF_ERROR, _ENSURE, _CALL_LOOSE):
        m = pattern.match(line)
        if not m:
            continue
        call = line[m.start("f"):]
        end = _call_end(call)
        summary = context.index.summary(context.lens, lang, m.group("f"), context.path, m.group("q"), k,
                                        _awaited(line, m.start("q") if m.group("q") else m.start("f"),
                                                   m.start("f") + end))
        if pattern is _CALL_LOOSE:
            rest = call[end:]
            if not _REST_CALL.match(rest):
                return ""
            error = lang == "rust" and rest.lstrip().startswith("?")
            positions, kind = summary.exc | (summary.err if error else frozenset()), "excecao"
        elif pattern is _ENSURE:
            positions, kind = summary.pred, "erro"
        else:
            stripped = _without_texts(line)
            body = _body_in_line(stripped, lang == "python")
            if body is None or _CONJUNCTION.search(stripped[:len(stripped) - len(body)]):
                return ""
            positions = summary.pred if pattern is _IF_DENIED else summary.err | summary.exc
            kind = _output(context, k)
        arguments = _arguments(call[:end])
        if kind and any(p < len(arguments) and _argument_is(arguments[p], value) for p in positions):
            return kind
        return ""
    return ""


def _guarded(context: _Context, value: str, i: int) -> bool:
    """A top-level guard of `value` in the sink's own function, after its last assignment, before line i."""
    start_index, _, own = _scope(context, i)
    if not own:
        return False
    last_assignment = _last_assignment(context, value, start_index, i)
    for k in range(i - 1, start_index, -1):
        if last_assignment is not None and k <= last_assignment:
            return False
        if not context.code[k].strip():
            continue
        if (_at_top(context, k, i) or _at_loop_top(context, k, i)) and (
                _guard_in_line(context, value, k) or _guard_helper(context, value, k)
                or _lens_guard(context, value, k, last_assignment)):
            return True
    return False


_REJECTS = {
    "java": r"@v@\.(?:contains|indexOf)\(\s*\"(?P<x>\.\.|/|\\\\)\"\s*\)(?:\s*(?:>=\s*0|!=\s*-1))?",
    "typescript": r"@v@\.(?:includes|indexOf)\(\s*[\"'](?P<x>\.\.|/|\\\\)[\"']\s*\)(?:\s*(?:>=\s*0|!==?\s*-1))?"
                  r"|path\.isAbsolute\(\s*@v@\s*\)",
    "python": r"[\"'](?P<x>\.\.|/|\\\\)[\"']\s+in\s+@v@|os\.path\.isabs\(\s*@v@\s*\)",
    "go": r"strings\.Contains(?:Any|Rune)?\(\s*@v@\s*,\s*(?:\"(?P<x>\.\.|/|/\\\\|\\\\/|\\\\)\"|'(?P<y>/)')\s*\)",
    "rust": r"@v@\.contains\(\s*(?:\"(?P<x>\.\.|/|\\\\)\"|'(?P<y>/|\\\\)')\s*\)",
}
_OR = {"python": r"\s+or\s+"}
_FILTER_OIS = re.compile(r"^\s*(?P<v>\w+)\.setObjectInputFilter\(\s*ObjectInputFilter\.Config\.createFilter\(\s*"
                         r"\"(?P<f>[^\"\n]{1,400})\"\s*\)\s*\)\s*;\s*$")

_GADGETS = ("org.apache.commons.collections", "org.apache.commons.beanutils", "com.sun.", "sun.",
             "org.springframework.", "org.codehaus.groovy.", "com.mchange.", "org.hibernate.", "net.sf.json",
             "com.alibaba.fastjson", "org.apache.xalan", "javax.management.", "java.rmi.", "org.python.", "bsh.",
             "clojure.", "org.apache.commons.fileupload.", "org.jboss.", "org.mozilla.javascript.",
             "org.apache.myfaces.", "com.sun.syndication.", "com.rometools.", "com.vaadin.", "org.apache.wicket.",
             "org.apache.click.", "org.aspectj.", "com.fasterxml.jackson.databind.")

# A gadget deny-list is inherently incomplete: an explicitly allowed exotic gadget class stays an accepted residual risk.
_GADGETS_EXACT = frozenset(("java.net.URL",))  # URLDNS


def _narrow_rule(rule: str) -> bool:
    """One clause of an ObjectInputFilter before the final `!*`: a limit (`maxdepth=..`), a rejection (`!..`), a
    class name, a package pattern with at least 3 segments before the wildcard, or a basic java.lang/util/time/math
    package or class; never a known gadget prefix."""
    if not rule or rule.startswith("!") or re.fullmatch(r"max\w+=\d+", rule):
        return True
    if rule.startswith(_GADGETS) or rule in _GADGETS_EXACT or "/" in rule:
        return False
    basic = r"java\.(?:lang|util|time|math)"
    if re.fullmatch(basic + r"\.\*|" + basic + r"\.[A-Z][\w$]*", rule):
        return True
    package = re.fullmatch(r"(?P<p>[a-z_]\w*(?:\.[a-z_]\w*)*)\.\*\*?", rule)
    if package:
        return package.group("p").count(".") >= 2
    return re.fullmatch(r"[a-z_]\w*(?:\.[a-z_]\w*)+\.[A-Z][\w$]*", rule) is not None


def _shadowed(context: _Context, name: str, k: int) -> bool:
    """`name` is declared as a local or a parameter of the function enclosing line k (it shadows the field)."""
    start_index, _, own = _scope(context, k)
    if not own:
        return True
    declaration = re.compile(r"(?<![\w.$])[A-Za-z_][\w.]*(?:<[^<>\n]{0,80}>)?(?:\[\])?\s+" + re.escape(name) + r"\s*[,);=:]")
    return any(declaration.search(_without_texts(l)) for l in context.code[start_index:k + 1])


def _constant_filter(code: list[str], name: str) -> str | None:
    """K7: the folded pattern of `static final .. NOME = ObjectInputFilter.Config.createFilter("a" + "b" ..);`, a
    field bound once whose initializer concatenates only string literals."""
    n = re.escape(name)
    definitions = [k for k, line in enumerate(code) if re.search(r"(?<![\w.$])" + n + r"\s*=(?!=)", _without_texts(line))]
    if len(definitions) != 1:
        return None
    k = definitions[0]
    text = " ".join(line.strip() for line in code[k:k + 6])
    m = re.match(r"(?:(?:private|public|protected|static|final)\s+){2,4}(?:ObjectInputFilter|var)\s+" + n
                 + r"\s*=\s*ObjectInputFilter\.Config\.createFilter\(\s*(?P<l>\"[^\"\n]{0,400}\"(?:\s*\+\s*\"[^\"\n]{0,400}\"){0,20})"
                 r"\s*\)\s*;", text)
    if not m or not re.search(r"\bstatic\b", text[:m.start("l")]) or not re.search(r"\bfinal\b", text[:m.start("l")]):
        return None
    return "".join(re.findall(r"\"([^\"\n]*)\"", m.group("l")))


def _lens_guard(context: _Context, value: str, k: int, last_assignment: int | None) -> bool:
    """Lens-specific top-level guards whose meaning is fixed: path containment after normalization, a rejection
    list of traversal characters, and a deny-by-default ObjectInputStream filter set before reading."""
    lang, lens_id, v = context.language, context.lens.id, re.escape(value)
    if lens_id == "desserializacao" and _mac_verified(context, value, k):
        return True
    if lens_id == "desserializacao" and _mac_before(context, value, k, last_assignment):  # D1a/P13 (cycle 8)
        return True
    if lens_id == "desserializacao" and lang == "java":
        m = _FILTER_OIS.match(context.code[k])
        pattern_filter = m.group("f") if m and m.group("v") == value else None
        if pattern_filter is None:
            c = re.match(r"\s*(?P<v>\w+)\.setObjectInputFilter\(\s*(?P<n>[A-Z_][A-Z0-9_]*)\s*\)\s*;\s*$", context.code[k])
            pattern_filter = _constant_filter(context.code, c.group("n")) if c and c.group("v") == value \
                and not _shadowed(context, c.group("n"), k) else None
        rules = [r.strip() for r in pattern_filter.split(";")] if pattern_filter else []
        return bool(rules) and rules[-1] == "!*" and "*" not in rules and all(map(_narrow_rule, rules[:-1]))
    if lens_id != "caminho" or lang not in _NORMALIZES:
        return False
    condition = _condition(context, k)
    if condition is None or not _output(context, k):
        return False
    condition = condition.strip()
    if condition.startswith("(") and condition.endswith(")") and lang not in ("java", "typescript"):
        condition = condition[1:-1].strip()
    if _CONJUNCTION.search(_without_texts(condition)):
        return _root_or_contained(context, value, condition, last_assignment)
    if _contained(context, value, condition, last_assignment):
        return True
    parts = _disjoint(condition, lang)
    if all(not _ASSIGNS_IN.search(_without_texts(part)) for part in parts):
        # extra disjuncts never weaken an exit guard (none of them assigns anything)
        if any(_contained(context, value, part, last_assignment) for part in parts) \
                or _relative(context, value, parts, k, last_assignment):
            return True
    if len(parts) < 2:
        return False
    pattern, seen = re.compile(_REJECTS[lang].replace("@v@", v)), set()
    for part in parts:
        m = pattern.fullmatch(part)
        if not m:
            return False
        x = m.groupdict().get("x") or m.groupdict().get("y")
        seen.update(("/" if "/" in x else x,) if x else ("abs",))
    return ".." in seen and bool(seen & {"/", "abs"})


def _fixed(context: _Context, value: str, i: int) -> bool:
    """The last assignment of `value` (dominating line i) takes it only from a literal constant collection."""
    start_index, _, own = _scope(context, i)
    if not own:
        return False
    k = _last_assignment(context, value, start_index, i)
    if k is None or not _at_top(context, k, i):
        return False
    lists = _lists_visible(context, i)
    v, line = re.escape(value), context.code[k]
    line_patterns = (
        r"(?<![\w.$])" + v + r"\s*(?::\s*[^=\n]{1,40})?:?=\s*" + _LIST
        + r"(?:\[[^\]\n]{1,80}\]|\.get\(\s*(?:[^,()\n]|\([^()\n]{0,80}\)){1,120}\)"
          r"|\.getOrDefault\(\s*(?:[^,()\n]|\([^()\n]{0,80}\)){1,120},\s*\"[^\"\n]{0,80}\"\s*\))"
          r"\s*;?\s*$",
        r"^\s*for\s+(?:\w+\s*,\s*)?" + v + r"(?:\s*,\s*\w+)?\s+in\s+(?:sorted\(\s*)?" + _LIST + r"\s*\)?\s*:",
        r"^\s*for\s*\(\s*(?:const|let|var)\s+" + v + r"\s+of\s+" + _LIST + r"\s*\)",
        r"^\s*for\s+(?:_|\w+)\s*,\s*" + v + r"\s*:=\s*range\s+" + _LIST + r"\s*\{",
        r"^\s*for\s+" + v + r"\s*(?:,\s*\w+)?\s*:=\s*range\s+" + _LIST + r"\s*\{",
        r"^\s*for\s+&?" + v + r"\s+in\s+&?" + _LIST + r"(?:\.iter\(\))?\s*\{",
        r"^\s*for\s*\(\s*(?:final\s+)?\w+\s+" + v + r"\s*:\s*" + _LIST + r"\s*\)",
    )
    # K11: an inline literal collection iterated in place is an allowlist too
    inline_pattern = (r"(?:" + lists + r"|\[\]string\s*\{\s*" + _LITERALS + r"\}|&?\[\s*" + _LITERALS + r"\]|\(\s*" + _LITERALS
                + r"\)|\{\s*" + _LITERALS + r"\})")
    if any(re.search(f.replace(_LIST, inline_pattern), line) for f in line_patterns):
        return True
    text = "\n".join(context.code[k:i])
    in_block = (
        r"(?<![\w.$])" + v + r"\s*,\s*(?P<ok>\w+)\s*:?=\s*" + _LIST + r"\[[^\]\n]{1,80}\]\s*\n\s*if\s+!\s*(?P=ok)\s*\{"
        r"\s*\n?\s*(?:return\b|panic\()",
        r"(?<![\w.$])" + v + r"\s*=\s*switch\s*\([^)\n]{1,80}\)\s*\{\s*(?:case\s+[^\n;]{1,80}->\s*\"[^\"\n]{0,80}\"\s*;\s*)"
        r"{1,50}default\s*->\s*throw\b",
        r"\blet\s+" + v + r"\s*=\s*match\s+[^{\n]{1,80}\{\s*(?:[^\n]{1,80}=>\s*\"[^\"\n]{0,80}\"\s*,\s*){1,50}"
        r"_\s*=>\s*(?:return\b|bail!|panic!|Err\(|unreachable!)",
    )
    for f in in_block:
        m = re.search(f.replace(_LIST, lists), text)
        if m and m.start() < len(line):
            return True
    return False


def _allowlist(context: _Context, value: str, i: int) -> bool:
    return _guarded(context, value, i) or _fixed(context, value, i)


def _from_helper(context: _Context, value: str, i: int) -> bool:
    """`value` was last assigned (dominating line i) from a local helper whose every returned value is checked."""
    start_index, _, own = _scope(context, i)
    if not own or context.index is None:
        return False
    k = _last_assignment(context, value, start_index, i)
    if k is None or not _at_top(context, k, i):
        return False
    m = _ASSIGNMENT.match(context.code[k])
    if not m or m.group("t") != value:
        return False
    rest = context.code[k][m.end():]
    # `x = c ? h(a) : null` / `x = h(a) if c else None`: an assignment from h(a) once the sentinel is excluded
    ternary = (re.match(r"\s*[^?:\n]{1,200}\?\s*(?P<f>[^?:\n]+?)\s*:\s*(?:null|undefined|nil)\s*;?\s*$", rest)
                or re.match(r"\s*(?P<f>[^\n]+?)\s+if\s+[^\n]{1,200}?\s+else\s+None\s*$", rest))
    if ternary:
        if not _sentinel_excluded(context, value, k, i):
            return False
        rest = " " * ternary.start("f") + ternary.group("f")
    call = _CALL_RHS.match(rest)
    if not call:
        return False
    text = rest[call.start("f"):]
    end = _call_end(text)
    if not _REST_CALL.match(text[end:]):
        return False
    summary = context.index.summary(context.lens, context.language, call.group("f"), context.path,
                                    call.group("q"), k, _awaited(rest, call.start("q"), call.start("f") + end))
    if not summary.returns_value:
        # M4a: `a, b = h(..)` where every return of h is a tuple whose first element is checked: credit `a` only
        tuple_value = re.match(r"\s*(?:(?:let|const|var)\s+)?[\(\[]?\s*" + re.escape(value) + r"\s*,", context.code[k])
        return bool(summary.first and tuple_value and not ternary)
    if summary.sentinel and not ternary:
        ok = re.match(r"\s*(?:(?:let|const|var)\s+)?\(?\s*" + re.escape(value) + r"\s*,\s*(?P<ok>\w+)", context.code[k])
        if ok and ok.group("ok") != "_":
            return _sentinel_excluded(context, ok.group("ok"), k, i)
        return not ok and _sentinel_excluded(context, value, k, i)
    return True
