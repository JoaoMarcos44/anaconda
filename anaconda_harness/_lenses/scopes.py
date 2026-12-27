"""Statement context, function scopes, block exits and assignment order."""
from __future__ import annotations

import re

from .patterns import (
    _BELONGS, _CONJUNCTION, _ERROR_RETURNED, _IF_SIMPLE, _LIST, _LITERALS, _LOG, _NEGATION, _OUTPUT,
    _OUTPUT_START, _RETURN_IN, _SIBLING_C, _SIBLING_PY, _compile, _controlled, _fill, _formats_of,
)
from .syntax import (
    _ASSIGNMENT, _c8_end_anonymous, _end_grouping, _end_keys, _end_of_statement, _functions, _identifiers,
    _indent, _logic, _statement, _without_blocks, _without_texts,
)

NEIGHBORHOOD = 3


class _Context:
    """Lazy per-file view used to look for controls in the sink's line, function or file (memoized)."""

    def __init__(self, language: str, lines: list[str], logical, text: str, lens_=None, index=None,
                 code=None, path: str = ""):
        self.language, self.lines, self.logical, self.text = language, lines, logical, text
        self.lens, self.index, self._code, self.path = lens_, index, code, path
        self._functions = None
        self._texts: dict[tuple, str] = {}
        self._searches: dict[tuple, bool] = {}

    def instructions(self) -> "_Context":
        """P1a: the same file seen with each line's logical text extended to its whole statement (`+`/literal
        continuations included); built once per file, only for sinks found on continuation lines."""
        if "_statements" not in self.__dict__:
            logical = list(self.logical)
            for k in range(len(self.lines)):
                end = _end_of_statement(self.lines, k)
                if end > logical[k][1]:
                    logical[k] = (_statement(self.lines, k), end)
            if self.index is not None:
                self.index.spend(len(self.lines) // 8 + 1)
            self._statements = _Context(self.language, self.lines, logical, self.text, self.lens, self.index,
                                         self.code, self.path)
        return self._statements

    @property
    def code(self) -> list[str]:
        """Lines with comments and multi-line string/comment bodies blanked (for guard and control scans)."""
        if self._code is None:
            self._code = _without_blocks(self.language, self.lines)
        return self._code

    def _key(self, name: str, i: int) -> tuple:
        if name in ("linha", "vizinhanca"):
            return (name, i)
        if name == "funcao":
            if self._functions is None:
                self._functions = (self.index.scopes(self.path) if self.index is not None
                                 and self.path in self.index.files and self.index.code(self.path) is self.code
                                 else _scopes(self.language, self.code))
            inside = [(end - start_index, start_index, end) for start_index, end in self._functions if start_index <= i <= end]
            if inside:
                return ("funcao",) + min(inside)[1:]
        return ("arquivo",)

    def _text(self, key: tuple) -> str:
        if key not in self._texts:
            if key[0] == "linha":
                text = self.logical[key[1]][0]
            elif key[0] == "vizinhanca":
                i = key[1]
                text = "\n".join(self.code[max(0, i - NEIGHBORHOOD):i] + [self.logical[i][0]])
            elif key[0] == "funcao":
                text = "\n".join(self.code[key[1]:key[2] + 1])
            else:
                text = "\n".join(self.code)
            self._texts[key] = text
        return self._texts[key]

    def aliases(self, value: str, i: int) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """One level of aliasing inside the sink's function: names assigned from `value`, and the names
        `value` was last assigned from before line `i`."""
        key = self._key("funcao", i)
        memo = ("apelidos", value, key, i)
        if memo not in self._searches:
            start = key[1] if key[0] == "funcao" else 0
            end = key[2] if key[0] == "funcao" else len(self.lines) - 1
            usage = re.compile(r"(?<![\w.$])" + re.escape(value) + r"\b")
            derived, origins = [], ()
            for k in range(start, end + 1):
                m = _ASSIGNMENT.match(self.lines[k])
                if not m:
                    continue
                rest = self.lines[k][m.end():]
                if m.group("t") != value and usage.search(rest):
                    derived.append(m.group("t"))
                elif m.group("t") == value and k < i:
                    origins = tuple(x for x in (_identifiers(rest, None) or _identifiers(rest, None, True))
                                    if x != value)
            self._searches[memo] = (tuple(dict.fromkeys(derived)), origins)
        return self._searches[memo]

    def search(self, model: str, value: str, name: str, i: int) -> bool:
        key = self._key(name, i)
        memo = (model, value, key)
        if memo not in self._searches:
            model = _fill(model, self.index, self.path)
            self._searches[memo] = _compile(model, value).search(self._text(key)) is not None
        return self._searches[memo]


def _disjoint_parts(context: _Context, k: int) -> list[str]:
    """Top-level disjuncts of the condition of the `if` at line k when there are at least two and none assigns
    anything; else []."""
    integer = _condition(context, k)
    if integer is None:
        return []
    integer = integer.strip()
    if integer.startswith("(") and integer.endswith(")") and len(_disjoint(integer, context.language)) == 1:
        integer = integer[1:-1].strip()
    parts = _disjoint(integer, context.language)
    if len(parts) < 2 or any(_ASSIGNS_IN.search(_without_texts(x)) for x in parts):
        return []
    return parts


_ANONYMOUS = {
    "typescript": re.compile(r"=>|\bfunction\s*\*?\s*\("),
    "java": re.compile(r"->"),
    "go": re.compile(r"\bfunc\s*\("),
    "rust": re.compile(r"\|[^|\n]{0,200}\|\s*(?:->\s*[^{\n]{1,80})?\{|\bmove\s*\|"),
    "python": re.compile(r"\blambda\b"),
}


def _scopes(language: str, code: list[str], functions=None) -> list[tuple[int, int]]:
    """Named functions of any name length plus anonymous functions/closures/arrow callbacks."""
    functions = _functions(language, code, minimum=1) if functions is None else functions
    found = [(start_index, end) for _, start_index, end in functions]
    anonymous = _ANONYMOUS.get(language)
    if anonymous is not None:
        for i, line in enumerate(code):
            m = anonymous.search(line)
            if not m:
                continue
            if language != "python" and "{" in line[m.start():]:
                found.append((i, _c8_end_anonymous(code, i, m.start())))
            else:
                found.append((i, i))
    return found


def _scope(context: _Context, i: int) -> tuple[int, int, bool]:
    """Enclosing function of line i; the third item is False when none is recognized (whole-file fallback)."""
    key = context._key("funcao", i)
    uncertain = getattr(context.code, "uncertain", frozenset())
    if key[0] == "funcao" and not any(key[1] <= k <= key[2] for k in uncertain):
        return key[1], key[2], True
    return 0, len(context.lines) - 1, False


def _dominates(context: _Context, k: int, i: int) -> bool:
    """Line k is on every path to line i: nothing between them leaves k's block or opens a sibling branch."""
    code, python = context.code, context.language == "python"
    indent, sibling = _indent(code[k]), (_SIBLING_PY if python else _SIBLING_C)
    if _indent(code[i]) < indent:
        return False
    for j in range(k + 1, i + 1):
        line = code[j]
        if not line.strip():
            continue
        if _indent(line) < indent or (_indent(line) == indent and sibling.match(line)):
            return False
    return True


def _reassigns(line: str, value: str) -> bool:
    text = _without_texts(line)
    if value not in text:
        return False
    name = r"(?<![\w.$])" + re.escape(value) + r"\b"
    if not re.search(name, text):
        return False
    if re.match(r"^\s*(?:for|foreach)\b", text) or re.search(r"\bas\s+" + re.escape(value) + r"\b", text):
        return True
    # every assignment on the line (any operator, after `;`/`,`, nested in parentheses, chained, declarations)
    if re.search(name + r"\s*(?::\s*[^=;,()\n]{1,60})?\s*(?:<<|>>|\*\*|//|\?\?|\|\||&&|[-+*/%&|^:])?=(?![=>~])", text):
        return True
    if re.search(name + _MUTATES, text):  # in-place mutation of the value
        return True
    # tuple / destructuring targets: `v, err := f()`, `a, v = g()`, `let (v, n) = h()`, `const [v] = xs`
    v = re.escape(value)
    target = r"(?:mut\s+)?[\w.$*&]{1,80}\s*(?::\s*\w{1,40}\s*)?"
    if re.search(r"(?:^|[;{]|\b(?:let|const|var|val)\b)\s*[\[({]?\s*(?:" + target + r",\s*){0,20}(?:mut\s+)?(?<![\w.$])" + v
                 + r"\s*(?::\s*\w{1,40}\s*)?(?:,\s*" + target + r"){0,20}[\])}]?\s*:?=(?![=>])", text):
        return True
    return _parameter_closure(text, value)


_MUTATES = (r"\s*\.\s*(?:push_str|push|insert_str|insert|extend|append|add|put|concat|replace_range|truncate)"
         r"\s*\(")


def _parameter_closure(text: str, value: str) -> bool:
    """A closure/lambda parameter list on the line binds the name (Rust `|a, v|`, Java/TS `v ->`/`(v) =>`)."""
    v = re.escape(value)
    return bool(re.search(r"(?<!\|)\|(?!\|)[^|\n]{0,200}(?<![\w$])" + v + r"\b[^|\n]{0,200}\|(?!\|)", text)
                or re.search(r"(?<![\w$.])" + v + r"\s*(?:->|=>)|\([^()\n]{0,200}(?<![\w$.])" + v
                             + r"\b[^()\n]{0,200}\)\s*(?:->|=>)", text))


def _last_assignment(context: _Context, value: str, start_index: int, i: int) -> int | None:
    """Last line before i that (re)binds `value` in the function. Any binding inside a closure/nested function of
    the same function, or a closure parameter on the sink line, counts as a rebinding right before the sink."""
    if _parameter_closure(_without_texts(context.code[i]), value):
        return max(start_index, i - 1)
    key = context._key("funcao", i)
    end = key[2] if key[0] == "funcao" else len(context.code) - 1
    for a, b in context._functions or ():
        if start_index < a <= b <= end and (a, b) != (start_index, end) and any(
                _reassigns(context.code[k], value) for k in range(a, b + 1)):
            return max(start_index, i - 1)
    loop = _loop_reassigns(context, value, start_index, i)
    for k in range(i - 1, max(start_index, loop or start_index) - 1, -1):
        if _reassigns(context.code[k], value):
            return k
    return loop


_LOOP = re.compile(r"^\s*(?:'?\w+\s*:\s*)?(?:for|foreach|while|loop|do)\b")


def _loop_end(context: _Context, start_index: int, i: int) -> int:
    """Last line of the outermost loop (within the function) enclosing line i, or i when no loop encloses it."""
    end = i
    for h, f in _loops(context, start_index, i):
        end = max(end, f)
    return end


def _loops(context: _Context, start_index: int, i: int) -> list[tuple[int, int]]:
    """(header, last line) of every loop enclosing line i with its header at or after ini, innermost first."""
    return [(h, end) for h, end in reversed(_all_loops(context)) if start_index <= h < i and end >= i]


def _all_loops(context: _Context) -> list[tuple[int, int]]:
    """(header, last line) of every loop of the file, by header line; computed once per file and charged to the
    work budget like the other whole-file single-regex scans (1/8 unit per line)."""
    key = ("todos_os_lacos",)
    if key not in context._searches:
        code, loops = context.code, []
        if context.index is not None:  # one regex per line, then one bounded walk per loop (charged below)
            context.index.spend(len(code) // 8 + 1)
        for h, line in enumerate(code):
            if not _LOOP.match(line):
                continue
            if context.language == "python":
                indent, end = _indent(line), h
                for k in range(h + 1, len(code)):
                    if code[k].strip():
                        if _indent(code[k]) <= indent:
                            break
                        end = k
            else:
                end = _end_keys(code, h)
            if context.index is not None:
                context.index.spend((end - h) // 8 + 1)
            loops.append((h, end))
        context._searches[key] = loops
    return context._searches[key]


def _loop_reassigns(context: _Context, value: str, start_index: int, i: int) -> int | None:
    """Header of the innermost loop enclosing the sink whose body (re)binds `value` anywhere, also after the sink:
    the next iteration reaches the sink with that value, so only a guard inside that loop counts."""
    for h, end in _loops(context, start_index, i):
        if any(_reassigns(context.code[k], value) for k in range(i + 1, end + 1)):
            return h
    return None


def _top(text: str) -> list[str]:
    parts, level, start = [], 0, 0
    for k, c in enumerate(text):
        if c in "([{":
            level += 1
        elif c in ")]}":
            level -= 1
        elif c == ";" and level == 0:
            parts.append(text[start:k])
            start = k + 1
    parts.append(text[start:])
    return parts


def _output_type(statement: str) -> str:
    m = _OUTPUT_START.match(statement.strip())
    if not m:
        return ""
    if m.group("x") or m.group("p"):
        return "excecao"
    if m.group("b") or (m.group("r") == "return" and _ERROR_RETURNED.match(m.group("e") or "")):
        return "erro"
    return "retorno"


def _exits_in(text: str) -> str:
    """Exit kind of a guard body made only of straight-line call statements (log, response writes, any call that
    assigns nothing, K15) followed by one exit statement, else ''."""
    parts = [part for part in _top(text) if part.strip()]
    if not parts or not all(_LOG.match(part) or _benign_call(part) for part in parts[:-1]):
        return ""
    return _output_type(parts[-1])


_CALL_START = re.compile(r"^\s*(?:await\s+)?[A-Za-z_$][\w$]*(?:\s*(?:\.|::)\s*[A-Za-z_$][\w$]*){0,6}\s*!?\s*\(")
_CONTROL_IN = re.compile(r"\b(?:if|else|for|while|switch|match|loop|break|continue|goto|return|throw|raise|yield|"
                          r"function|func|lambda|def|fn)\b|=>|[{}]")


def _benign_call(part: str) -> bool:
    """A call statement (possibly chained) that assigns nothing and holds no control flow or closure."""
    stripped = _without_object_literals(_without_texts(part))
    if stripped is None or not _CALL_START.match(stripped) or _ASSIGNS_IN.search(stripped) or _CONTROL_IN.search(stripped):
        return False
    if _OUTPUT.search(stripped):
        return False
    return stripped.rstrip().endswith(")")


def _without_object_literals(stripped: str) -> str | None:
    """M10b-5a: object literals nested in call arguments (`end(JSON.stringify({ error: "x" }))`) become `0` when
    they hold no control flow, closure or assignment (None when one does or the braces do not balance)."""
    output, parentheses, k = [], 0, 0
    while k < len(stripped):
        c = stripped[k]
        if c == "{" and parentheses > 0:
            end = _end_grouping(stripped[k:])
            if end > len(stripped) - k:
                return None
            internal = stripped[k + 1:k + end - 1]
            if _CONTROL_IN.sub("", internal.replace("{", " ").replace("}", " ")) != internal.replace("{", " ").replace("}", " ") \
                    or _ASSIGNS_IN.search(internal):
                return None
            output.append("0")
            k += end
            continue
        parentheses += c == "("
        parentheses -= c == ")" and parentheses > 0
        output.append(c)
        k += 1
    return "".join(output)


def _body_in_line(stripped: str, python: bool) -> str | None:
    """Text after the condition of the `if` on this (string-blanked) line, or None."""
    m = _IF_SIMPLE.match(stripped)
    if not m:
        return None
    k, level = m.end(), 0
    if not python:
        while k < len(stripped) and stripped[k] == " ":
            k += 1
        if k < len(stripped) and stripped[k] == "(":
            for j in range(k, len(stripped)):
                level += stripped[j] in "([{"
                level -= stripped[j] in ")]}"
                if level == 0:
                    return stripped[j + 1:]
            return None
    for j in range(k, len(stripped)):
        c = stripped[j]
        if c in "([" or (c == "{" and (python or level > 0)):
            level += 1
        elif c in ")]}" and level > 0:
            level -= 1
        elif level == 0 and python and c == ":" and not stripped.startswith(":=", j):
            return stripped[j + 1:]
        elif level == 0 and not python and c == "{":
            return stripped[j:]
    return None


def _output(context: _Context, k: int) -> str:
    """Kind of exit ('excecao', 'erro', 'retorno') that the block of the `if` at line k always takes, or ''."""
    code, python = context.code, context.language == "python"
    body = _body_in_line(_without_texts(code[k]), python)
    if body is None:
        return ""
    if _sink_in_branch(context, k, len(code[k]) - len(body)):
        return ""  # K15/L1: a guard whose failure branch itself reaches a sink earns no credit
    text = body.strip()
    if text.startswith("{"):
        text = text[1:]
        closes = text.rfind("}")
        text = text[:closes] if closes >= 0 else text
    if text.strip():
        return _exits_in(text)
    indent, body_lines = _indent(code[k]), []
    for j in range(k + 1, min(k + 40, len(code))):
        line = code[j]
        if not line.strip():
            continue
        if _indent(line) <= indent:
            break
        body_lines.append(_without_texts(line).strip())
    return _exits_in(";".join(body_lines))


def _sink_in_branch(context: _Context, k: int, start: int) -> bool:
    """Some lens sink pattern matches the body of the `if` at line k (its text from column `start`)."""
    if context.lens is None:
        return False
    sinks = dict(context.lens.sinks).get(context.language, ())
    end = _if_end(context, k)
    snippets = [context.code[k][start:]] + context.code[k + 1:end + 1]
    return any(p.search(t) for t in snippets for p in sinks)


def _guard_in_line(context: _Context, value: str, k: int) -> str:
    """`if <negated check of valor>` (no conjunction) whose block always exits: the kind of exit, or ''."""
    line = context.code[k]
    if not (_IF_SIMPLE.match(line) and _NEGATION.search(line)):
        return ""
    stripped = _without_texts(line)
    body = _body_in_line(stripped, context.language == "python")
    if body is None:
        return ""
    end = len(stripped) - len(body)
    if _CONJUNCTION.search(stripped[:end]):
        return ""
    denied = [r"(?<![\w.$])@v@\s+not\s+in\s+(?<![\w.$])" + _LIST + r"\b",
               r"(?<![\w.$])@v@\s+not\s+in\s*[\[{(]\s*" + _LITERALS + r"[\]})]"] + [
        r"(?:\bnot\s+|!\s*)(?:" + g + ")"
        for g in _BELONGS[2:] + (_formats_of(context.lens.id))]
    if not _controlled([((g,), None) for g in denied], line[:end], value, context.index, context.path):
        return ""
    return _output(context, k)


def _base(context: _Context, start_index: int, end: int) -> int | None:
    """Indentation of the top-level statements of the function body that starts at line ini."""
    for j in range(start_index + 1, min(end, len(context.code) - 1) + 1):
        text = context.code[j].strip()
        if text and text not in ("{", "}"):
            return _indent(context.code[j])
    return None


def _if_end(context: _Context, k: int) -> int:
    """Last line of the body of the `if` at line k (k itself for a one-line body)."""
    code, python = context.code, context.language == "python"
    body = _body_in_line(_without_texts(code[k]), python)
    if body is None:
        return k
    text = body.strip()
    if python:
        if text:
            return k
        end = k
        for j in range(k + 1, len(code)):
            if not code[j].strip():
                continue
            if _indent(code[j]) <= _indent(code[k]):
                break
            end = j
        return end
    if text.startswith("{"):
        return k if text.count("{") <= text.count("}") else _end_keys(code, k)
    if text:
        return k
    # brace-less body on the next statement
    return next((j for j in range(k + 1, len(code)) if code[j].strip()), k)


def _after_if(context: _Context, k: int, i: int) -> bool:
    """When line k is an `if`, line i lies after the end of its body (a sink inside the guard's own failure
    branch is not guarded by it)."""
    return not _IF_SIMPLE.match(context.code[k]) or i > _if_end(context, k)


def _at_top(context: _Context, k: int, i: int) -> bool:
    """Line k is a top-level statement of the function enclosing line i (not inside if/try/loop/switch/closure)."""
    start_index, end, own = _scope(context, i)
    if not (own and start_index < k < i) or not _after_if(context, k, i):
        return False
    if context.language == "python":
        return _indent(context.code[k]) == _base(context, start_index, end) and _dominates(context, k, i)
    levels, base = _levels(context, start_index, end)
    if base is None or levels.get(k) != base or context.code[k].lstrip().startswith("}"):
        return False
    previous = next((_without_texts(context.code[j]).strip() for j in range(k - 1, start_index - 1, -1)
                     if context.code[j].strip()), "")
    if _HEAD_WITHOUT_KEYS.match(previous) and not previous.endswith(("{", ";", "}")):
        return False
    return all(levels[j][0] >= base[0] for j in range(k + 1, i + 1))


def _at_loop_top(context: _Context, k: int, i: int) -> bool:
    """Line k is a top-level statement of the body of the innermost loop enclosing line i and dominates i within
    that body (callers separately require that nothing writes the value between k and i)."""
    start_index, end, own = _scope(context, i)
    loops = _loops(context, start_index, i) if own else []
    if not loops:
        return False
    h, _ = loops[0]
    if not h < k < i or not _after_if(context, k, i):
        return False
    code = context.code
    if context.language == "python":
        base = next((_indent(code[j]) for j in range(h + 1, i + 1) if code[j].strip()), None)
        return base is not None and base > _indent(code[h]) and _indent(code[k]) == base and _dominates(context, k, i)
    if "{" not in _without_texts(code[h]) or code[k].lstrip().startswith("}"):
        return False
    levels, _ = _levels(context, start_index, end)
    base = levels.get(h + 1)
    if base is None or base[0] <= levels[h][0] or levels.get(k) != base:
        return False
    previous = next((_without_texts(code[j]).strip() for j in range(k - 1, h - 1, -1) if code[j].strip()), "")
    if _HEAD_WITHOUT_KEYS.match(previous) and not previous.endswith(("{", ";", "}")):
        return False
    return all(levels[j][0] >= base[0] for j in range(k + 1, i + 1))


_HEAD_WITHOUT_KEYS = re.compile(r"^(?:\}\s*)?(?:if|for|while|else|do|foreach)\b")


def _levels(context: _Context, start_index: int, end: int) -> tuple[dict, tuple[int, int] | None]:
    """(brace depth, paren depth) at the start of each line of the function, on blanked code, and the depths just
    inside the function's own opening brace (None when it has none)."""
    memo = ("niveis", start_index, end)
    if memo not in context._searches:
        keys = parens = 0
        base, levels = None, {}
        for j in range(start_index, end + 1):
            levels[j] = (keys, parens)
            for c in _without_texts(context.code[j]):
                if c == "{":
                    keys += 1
                    if base is None:
                        base = (keys, parens)
                elif c == "}":
                    keys -= 1
                elif c == "(":
                    parens += 1
                elif c == ")":
                    parens -= 1
        context._searches[memo] = (levels, base)
    return context._searches[memo]


def _condition(context: _Context, k: int) -> str | None:
    """Text of the condition of the `if` at line k (comments blanked, strings kept), or None."""
    line, stripped = context.code[k], _without_texts(context.code[k])
    if not _IF_SIMPLE.match(line):
        return None
    body = _body_in_line(stripped, context.language == "python")
    if body is None:
        return None
    head = line[:len(stripped) - len(body)].rstrip()
    m = re.match(r"\s*if\s*\((?P<c>.*)\)\s*\{?$", head) or re.match(r"\s*if\s+(?P<c>.*?)\s*[:{]?$", head)
    return m.group("c") if m else None


_ASSIGNS_IN = re.compile(r"(?<![=!<>])=(?![=>])|:=|\+\+|--|\+=|-=")


def _disjoint(condition: str, lang: str) -> list[str]:
    """Top-level `||` / `or` operands of a condition (parentheses and string literals respected)."""
    stripped, parts, level, start, k = _without_texts(condition), [], 0, 0, 0
    while k < len(stripped):
        c = stripped[k]
        if c in "([{":
            level += 1
        elif c in ")]}":
            level -= 1
        elif level == 0 and stripped.startswith("||", k):
            parts.append(condition[start:k])
            start = k = k + 2
            continue
        elif level == 0 and lang == "python" and re.match(r"\sor\s", stripped[k:k + 4]):
            parts.append(condition[start:k])
            start = k = k + 4
            continue
        k += 1
    return [x.strip() for x in parts + [condition[start:]] if x.strip()]


def _file_context(context: _Context) -> _Context:
    """M1a: the whole-file view of a helper-body context (summaries see only the body), for file-level facts."""
    project_index, c = context.index, context.path
    if project_index is None or c not in project_index.files or project_index.code(c) is context.code:
        return context
    key = ("arquivo_ctx", c, context.lens.id if context.lens is not None else None)
    if key not in project_index._summaries:
        lines = project_index.files[c][1]
        project_index._summaries[key] = _Context(context.language, lines, [_logic(lines, i) for i in range(len(lines))],
                                        "\n".join(lines), context.lens, project_index, project_index.code(c), c)
    return project_index._summaries[key]


def _sentinel_excluded(context: _Context, value: str, k: int, i: int) -> bool:
    """A top-level guard between lines k and i exits when `value` is the null sentinel."""
    v = re.escape(value)
    null = re.compile(r"^\s*if\s*\(?\s*(?:!\s*" + v + r"|" + v + r"\s*===?\s*(?:null|undefined|nil)|not\s+" + v
                      + r"|" + v + r"\s+is\s+None)\s*\)?\s*(?:[:{]|return\b|throw\b|$)")
    return any(null.match(context.code[j]) and _at_top(context, j, i) and _output(context, j)
               for j in range(k + 1, i))


def _returns(language: str, body: list[str]) -> list[tuple[int, str, str]] | None:
    """(line, expression, blanked expression) of every return of a helper body; None if one cannot be parsed."""
    returns, total = [], 0
    for j, line in enumerate(body):
        stripped = _without_texts(line)
        total += len(re.findall(r"\breturn\b", stripped))
        returns += [(j, line[m.start("e"):m.end("e")], stripped[m.start("e"):m.end("e")])
                     for m in _RETURN_IN.finditer(stripped)]
    if len(returns) != total:
        return None
    if language == "rust":
        remaining_lines = [(j, l) for j, l in enumerate(body) if l.strip() and l.strip() not in ("}", "{")][1:]
        if remaining_lines and not remaining_lines[-1][1].rstrip().endswith((";", "{", "}")) and "return" not in remaining_lines[-1][1]:
            returns.append((remaining_lines[-1][0], remaining_lines[-1][1], _without_texts(remaining_lines[-1][1])))
    return returns


def _c8_bindings(context: _Context, name: str) -> list[int]:
    """Lines of the file view that (re)bind `name` (the `_constant_base` scan), computed once per file view and
    name: once more sinks are credited, every later sink of a large file asked for the same whole-file scan."""
    memo = context.__dict__.setdefault("_c8_bindings", {})
    if name not in memo:
        code = context.code
        if context.index is not None:
            context.index.spend(len(code) // 8 + 1)
        memo[name] = [j for j in range(len(code)) if _reassigns(code[j], name)]
    return memo[name]
