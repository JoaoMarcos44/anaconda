"""Slice the target body by question focus and prune members unused by retained lines."""
from __future__ import annotations

import ast
from dataclasses import dataclass
from functools import cached_property, lru_cache
import io
from itertools import chain
from operator import eq
from pathlib import PurePosixPath
import re
import tokenize
import unicodedata

from . import envelope
from .architecture import _aliases, _module
from .cross_file import _C_LIKE, _PARSE_ERRORS, _layout, _normalized, _open_literal, _skip_literal, lean_rows
from .retrieval import _CallScope, _ImportIndex, _dotted_name, _function_calls
from .slicing import _first_parameter, _scope_binding_counts, parse_source

_FOCUS_MIN_RATIO = 0.30
_FOCUS_KEYWORDS = frozenset("""
abstract and as assert async await boolean break byte case catch char class const continue def default
del do double elif else enum except export extends false finally float fn for from func function goto if impl
implements import in instanceof int interface is lambda let long loop mut new nil none nonlocal not null of or
package pass private protected pub public raise readonly return self short static struct super switch
synchronized this throw throws true try typeof undefined unsafe var void where while with yield cls usize isize
u8 u16 u32 u64 i8 i16 i32 i64 f32 f64 crate dyn
""".split())
_DECL_WORDS = _FOCUS_KEYWORDS | {"final", "val", "volatile", "transient", "auto", "ref"}
_FOCUS_STOPWORDS = frozenset("""
ante antes apos aqui assim ate cada caso com como contra das deve devia deveria depois des dos ela elas ele
eles em entre era essa esse esta estao este esses estas isso isto mais mas mesma mesmo meu minha muito nao
nas nem nos nossa nosso num numa onde outra outro para pela pelo pode por porque pra quais qual quando que
quem sao sem sempre ser seu sua seus suas sim sob sobre tambem tem toda todo todos todas tudo uma umas uns
vez vezes ainda apenas logo nunca nada algum alguma alguns outros outras acontece chamo chamar chamada
chamadas chamando devolve devolvem retorna retornam funcao metodo classe arquivo codigo linha linhas erro
errado errada certo correto esperado esperada resultado explique explica explicar the and for with without
why what when where how does did are was were this that these those its after before only always never same
also into from returns function method class file code line
""".split())
_QUESTION_WORD = re.compile(r"\w+")
_CODE_WORD = re.compile(r"(?:[^\W\d]|\$)[\w$]*")
_SUBWORDS = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+")
_CONTAINER = re.compile(r"^(?:[@\w]+(?:\([^)]*\))?\s+)*(?:class|interface|enum|struct|trait|impl|record|object|"
                        r"namespace|module|union)\b|^\s*type\s+\w+(?:\[[^\]]*\])?\s+(?:struct|interface)\b")
_CONTROL = re.compile(r"^(?:if|else|for|foreach|while|loop|match|switch|try|catch|finally|do|select|unsafe|"
                      r"synchronized|with|case|default)\b")
_CONTINUATION = ("(", "[", "=", "+", "-", "*", "/", "%", "&", "|", "^", "<", ">", "?", ":", ".", "\\")
_NEXT_CONTINUATION = re.compile(r"^(?:\.(?!\.)|\?|:(?!:)|&&|\|\||\+(?!\+)|-(?!-)|\*|/(?![/*])|\||=>)")
_EXIT = re.compile(r"(?<![\w$])(?:return|throw|raise|break|continue)(?![\w$])|\bpanic!?\s*\(")
_DECLARATION = re.compile(r"^\s*(?:(?:var|let|const)\s+([\w$, ]+?)(?:\s+[\w$.*\[\]<>]+)?|(?!(?:return|throw|break|"
                          r"continue|yield|go|defer|await|raise|delete|new|case|goto|else)\b)[\w$<>\[\],.?]+\s+([\w$]+))\s*;?$")
_ASSIGN = re.compile(r"(?<![=!<>])(<<|>>>?|\*\*|\?\?|\|\||&&|//|[+\-*/%&|^:])?=(?![=>~])")
_FOR_HEAD = re.compile(r"\bfor\b\s*\(?\s*(.*?)\s*(?:\bin\b|\bof\b|(?<!:):(?!:))")
_STEP = re.compile(r"((?:[^\W\d]|\$)[\w$]*)\s*(?:\+\+|--)|(?:\+\+|--)\s*((?:[^\W\d]|\$)[\w$]*)")
_CALL_CHAIN = re.compile(r"\s*(?:await\s+|try\s+)?((?:(?:[^\W\d]|\$)[\w$]*\s*(?:\.|::)\s*)+)(?:[^\W\d]|\$)[\w$]*!?\s*\(")
_MEMBER_WRITE = re.compile(r"^\s*(?:(?:this|self)\s*\.\s*)?((?:[^\W\d]|\$)[\w$]*)\s*(?:\[[^\]]*\]\s*)?"
                           r"(?:[+\-*/%&|^]?=(?![=>])|\+\+|--)")
_PACKAGE = re.compile(r"^\s*package\b")


def _ascii(text):
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")


def _stem(word):
    for suffix in ("coes", "cao", "oes", "ing", "es", "s"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            word = word[:-len(suffix)]
            break
    return word[:-1] if len(word) > 3 and word[-1] in "aeo" else word


def focus_terms(question, excluded=()):
    """Question words that may name code: no stopwords, keywords, numbers or the cited target and paths."""
    skip = {_ascii(part).lower() for item in excluded for part in _QUESTION_WORD.findall(item)}
    terms = set()
    for word in _QUESTION_WORD.findall(question):
        folded = _ascii(word).lower()
        if len(folded) >= 3 and not folded.isdigit() and not ({folded} & (skip | _FOCUS_STOPWORDS | _FOCUS_KEYWORDS)):
            terms.add(folded)
    return frozenset(terms)


@lru_cache(maxsize=4096)
def _identifier_keys(identifier):
    plain = _ascii(identifier)
    stems = frozenset(_stem(part.lower()) for part in _SUBWORDS.findall(plain) if len(part) >= 3)
    return plain.lower().replace("_", "").replace("$", ""), stems


def _mentions_focus(identifier, terms):
    full, stems = _identifier_keys(identifier)
    return any(term.replace("_", "") == full or _stem(term) in stems for term in terms)


def _words(text):
    return frozenset(_CODE_WORD.findall(text))


def _python_masked(source):
    lines = _normalized(source).split("\n")
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO("\n".join(lines)).readline))
    except (SyntaxError, ValueError, RecursionError, MemoryError, tokenize.TokenError):
        return None
    blank = {tokenize.STRING, tokenize.COMMENT} | {getattr(tokenize, kind) for kind in
                                                   ("FSTRING_MIDDLE", "TSTRING_MIDDLE") if hasattr(tokenize, kind)}
    chars = [list(line) for line in lines]
    for token in tokens:
        if token.type not in blank:
            continue
        (first, start), (last, end) = token.start, token.end
        for row in range(first, min(last, len(chars)) + 1):
            line = chars[row - 1]
            for column in range(start if row == first else 0, min(end if row == last else len(line), len(line))):
                line[column] = " "
    return ["".join(line) for line in chars]


def _c_like_masked(source, suffix):
    """Lines with literals and comments blanked; None when a literal or block comment never closes."""
    state, masked = None, []
    for line in _normalized(source).split("\n"):
        chars, index = list(line), 0
        while index < len(line):
            start = index
            if state == "block":
                end = line.find("*/", index)
                index, state = (len(line), state) if end < 0 else (end + 2, None)
            elif state is not None:
                index, state = _skip_literal(line, index, state)
            elif line.startswith("//", index):
                index = len(line)
            elif line.startswith("/*", index):
                index, state = index + 2, "block"
            else:
                index, state = _open_literal(line, index, suffix)
                if state is None and index - start == 1:
                    continue
            chars[start:index] = " " * (index - start)
        if state is not None and state != "block" and state[0] in ("'", '"') and suffix != ".rs":
            state = None
        masked.append("".join(chars))
    return None if state is not None else masked


def _masked(suffix, source):
    if suffix == ".py":
        return _python_masked(source)
    return _c_like_masked(source, suffix) if suffix in _C_LIKE else None


@dataclass(frozen=True)
class _Unit:
    lines: tuple[int, ...]
    parents: tuple[int, ...]
    exit: bool
    defs: frozenset[str]
    uses: frozenset[str]
    words: frozenset[str]
    attached: int | None = None


@dataclass(frozen=True)
class Focus:
    """Rows kept per path (a missing path is dropped) and the target body lines left out."""
    rows: dict
    omitted: tuple[int, ...]


def _depths(text):
    return (sum(text.count(c) for c in "([") - sum(text.count(c) for c in ")]"),
            text.count("{") - text.count("}"))


def _lhs_defs(lhs):
    lhs = re.sub(r"<[^<>]*>", " ", re.sub(r"<[^<>]*>", " ", lhs)).replace("[]", " ")
    bare = re.sub(r"^(?:\s*\b(?:let|const|var|mut|final|val|static|private|public|protected|readonly)\b)+", "",
                  lhs).strip()
    if bare.startswith(("[", "(", "{")):
        return frozenset(w for w in _CODE_WORD.findall(bare) if w.lower() not in _DECL_WORDS), True
    head = re.split(r"(?<!:):(?!:)", lhs, maxsplit=1)[0].strip()
    words = [w for w in _CODE_WORD.findall(head) if w.lower() not in _DECL_WORDS]
    if not words:
        return frozenset(), True
    if re.search(r"\.|\[|->", head):
        before = _CODE_WORD.findall(head.split("[", 1)[0]) if "[" in head else words
        names = [w for w in before if w.lower() not in _DECL_WORDS]
        return frozenset(names[-1:]), False
    if re.search(r"[,(){}]", head):
        return frozenset(words), True
    return frozenset(words[-1:]), True


def _assignment(text, any_depth):
    depth = 0
    for match in _ASSIGN.finditer(text):
        depth = _depths(text[:match.start()])[0]
        if depth == 0 or any_depth:
            return text[:match.start()], match.group(1) or "", text[match.end():]
    return None


def _c_like_flow(text, control, imported=frozenset()):
    """(defs, uses): assignments, loop variables, steps and the receiver of a call statement are definitions."""
    words = frozenset(w for w in _words(text))
    defs, pure, assignment = set(), True, _assignment(text, control)
    if assignment:
        lhs, operator, rhs = assignment
        found, pure = _lhs_defs(re.sub(r"^\s*\}?\s*(?:if|while|for|else)?\s*\(?", "", lhs) if control else lhs)
        defs |= found
        pure = pure and operator in ("", ":")
    for match in _FOR_HEAD.finditer(text):
        defs |= {w for w in _CODE_WORD.findall(match.group(1)) if w.lower() not in _DECL_WORDS}
    steps = {a or b for a, b in _STEP.findall(text)}
    if steps:
        defs |= steps
        pure = False
    declared = None if assignment or control else _DECLARATION.match(text)
    if declared:
        defs |= {w for w in _CODE_WORD.findall(declared.group(1) or declared.group(2)) if w.lower() not in _DECL_WORDS}
    chain = None if assignment or control else _CALL_CHAIN.match(text)
    if chain:
        receivers = [w for w in _CODE_WORD.findall(chain.group(1)) if w.lower() not in ("this", "self")]
        receivers = [] if receivers[:1] and receivers[0] in imported and len(receivers) == 1 else receivers
        defs |= set(receivers[-1:])
        pure = False
    if assignment and pure and not control:
        lhs, _, rhs = assignment
        return frozenset(defs), _words(rhs) | (_words(lhs) - defs)
    return frozenset(defs), words


def _c_like_complete(statement, masked, end, last):
    line = statement.rstrip()
    if line.endswith((";", "}", ",")) or re.match(r"\s*(?:case\b|default\b).*:$", statement.strip()):
        return True
    if line.endswith(_CONTINUATION) or line.endswith(("=>", "->", "&&", "||")):
        return False
    for number in range(end + 1, last + 1):
        following = masked[number - 1].strip()
        if following:
            return not _NEXT_CONTINUATION.match(following)
    return True


def _c_like_statement(masked, index, last, first_text, headers=False):
    """(end line, joined text, opens a block) or None when the statement runs past the body.

    Inside a body only control headers open a block; with `headers` every brace-ending header does.
    """
    parts, end, text, parens, braces = [], index, first_text, 0, 0
    while True:
        parts.append(text)
        p, b = _depths(text)
        parens, braces = parens + p, braces + b
        if braces < 0 or parens < 0:
            return None
        joined = " ".join(part.strip() for part in parts)
        if parens == 0 and braces == 1 and text.rstrip().endswith("{") and (headers or _CONTROL.search(joined)):
            return end, joined, True
        if parens == 0 and braces == 0 and _c_like_complete(text, masked, end, last):
            return end, joined, False
        end += 1
        if end > last:
            return None
        text = masked[end - 1]


def _c_like_units(masked, first, last, rust, imported=frozenset()):
    units, frames, index = [], [], first
    while index <= last:
        text = masked[index - 1].strip()
        if not text:
            index += 1
            continue
        closer, attached = None, None
        while text.startswith("}"):
            if not frames:
                return None
            closer = frames.pop()[0]
            text = text[1:].lstrip()
        if closer is not None and not _CODE_WORD.search(text):
            index += 1
            continue
        if closer is not None and not re.match(r"(?:else|catch|finally|while)\b", text):
            attached = closer
        found = _c_like_statement(masked, index, last, text)
        if found is None:
            return None
        end, joined, control = found
        case = re.match(r"(?:case\b|default\b).*:$", joined)
        parents = tuple(i for header, label in frames for i in (header, label) if i is not None)
        if case and frames:
            parents = tuple(i for header, label in frames[:-1] for i in (header, label) if i is not None)
            parents += (frames[-1][0],)
        if closer is not None:
            parents += (closer,)
        defs, uses = _c_like_flow(joined, control, imported)
        stripped = joined.rstrip()
        exit_ = bool(_EXIT.search(joined)) or (rust and not control and not stripped.endswith(";") and not case)
        units.append(_Unit(tuple(range(index, end + 1)), parents, exit_, defs, uses, _words(joined), attached))
        if control:
            frames.append([len(units) - 1, None])
        elif case and frames:
            frames[-1][1] = len(units) - 1
        index = end + 1
    return None if frames else units


def _python_stores(nodes):
    defs, loads = set(), set()
    for node in nodes:
        for sub in ast.walk(node):
            if isinstance(sub, ast.Name):
                (defs if isinstance(sub.ctx, ast.Store) else loads).add(sub.id)
                if isinstance(sub.ctx, ast.Store) and isinstance(node, ast.AugAssign):
                    loads.add(sub.id)
            elif isinstance(sub, ast.Attribute):
                (defs if isinstance(sub.ctx, ast.Store) else loads).add(sub.attr)
            elif isinstance(sub, ast.Subscript) and isinstance(sub.ctx, ast.Store):
                base = sub.value
                defs.add(base.attr if isinstance(base, ast.Attribute) else getattr(base, "id", ""))
            elif isinstance(sub, (ast.MatchAs, ast.MatchStar)) and sub.name:
                defs.add(sub.name)
            elif isinstance(sub, ast.ExceptHandler) and sub.name:
                defs.add(sub.name)
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call) and isinstance(node.value.func, ast.Attribute):
            receiver = node.value.func.value
            name = receiver.attr if isinstance(receiver, ast.Attribute) else getattr(receiver, "id", "")
            if name not in ("self", "cls"):
                defs.add(name)
    defs.discard("")
    return frozenset(defs), frozenset(loads)


def _python_header(node):
    if isinstance(node, (ast.For, ast.AsyncFor)):
        return [node.target, node.iter]
    if isinstance(node, (ast.While, ast.If)):
        return [node.test]
    if isinstance(node, (ast.With, ast.AsyncWith)):
        return list(node.items)
    if isinstance(node, ast.Match):
        return [node.subject]
    return []


def _python_units(function, masked, raw):
    units = []

    def add(first, last, parents, parts, exit_=False):
        last = max(first, last)
        while last > first and not masked[last - 1].strip():
            last -= 1
        defs, uses = _python_stores(parts)
        text = "\n".join(raw[n - 1] for n in range(first, last + 1))
        units.append(_Unit(tuple(range(first, last + 1)), parents, exit_, defs, uses, _words(text)))
        return len(units) - 1

    def marker(word, start, stop, parents):
        for number in range(stop - 1, start, -1):
            if masked[number - 1].strip().startswith(word):
                return parents + (add(number, number, parents, []),)
        return parents

    def visit(body, parents):
        for node in body:
            blocks = [getattr(node, name, None) for name in ("body", "orelse", "finalbody", "handlers", "cases")]
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) or not any(blocks):
                add(node.lineno, node.end_lineno, parents, [node],
                    isinstance(node, (ast.Return, ast.Raise, ast.Break, ast.Continue)))
                continue
            children = node.cases if isinstance(node, ast.Match) else node.body
            first_child = children[0].pattern.lineno if isinstance(node, ast.Match) else children[0].lineno
            inner = parents + (add(node.lineno, first_child - 1, parents, _python_header(node)),)
            if isinstance(node, ast.Match):
                for case in node.cases:
                    head = (case.pattern, *([case.guard] if case.guard else []))
                    visit(case.body, inner + (add(case.pattern.lineno, case.body[0].lineno - 1, inner, head),))
                continue
            visit(node.body, inner)
            previous = node.body[-1].end_lineno
            for handler in getattr(node, "handlers", ()):
                head = [handler.type] if handler.type else []
                index = add(handler.lineno, handler.body[0].lineno - 1, inner, head)
                if handler.name:
                    units[index] = _Unit(units[index].lines, inner, False, units[index].defs | {handler.name},
                                         units[index].uses, units[index].words)
                visit(handler.body, inner + (index,))
                previous = handler.end_lineno
            orelse = getattr(node, "orelse", [])
            if orelse:
                elif_ = (len(orelse) == 1 and isinstance(orelse[0], ast.If)
                         and masked[orelse[0].lineno - 1].strip().startswith("elif"))
                visit(orelse, inner if elif_ else marker("else", previous, orelse[0].lineno, inner))
                previous = orelse[-1].end_lineno
            if getattr(node, "finalbody", None):
                visit(node.finalbody, marker("finally", previous, node.finalbody[0].lineno, inner))

    visit(function.body, ())
    return units


def _leaf(name):
    return re.split(r"\.|::", name)[-1]


def _definition_rows(suffix, masked, rows, leaf):
    name = re.escape(leaf)
    if suffix == ".py":
        pattern = re.compile(rf"^\s*(?:async\s+)?def\s+{name}\s*\(")
    else:
        pattern = re.compile(rf"\b(?:fn|func|function)\b[^=;]*?(?<![\w$]){name}\s*[<(\[]"
                             rf"|\b(?:const|let|var)\s+{name}\s*(?::[^=]*)?="
                             rf"|^\s*(?:[\w$@<>\[\],.?]+\s+)*{name}\s*(?:<[^()]*>)?\s*\(")
    found = []
    for number in sorted(rows):
        text = masked[number - 1].strip() if number <= len(masked) else ""
        if pattern.search(text) and not text.endswith(";") and not re.match(
                r"(?:return|await|throw|new|if|else|while|for|switch|case|yield)\b", text):
            found.append(number)
    return found


def _braced_span(masked, start):
    """(line holding the opening brace, line holding its match) for the definition starting at `start`."""
    parens, braces, opened = 0, 0, None
    for number in range(start, len(masked) + 1):
        for column, char in enumerate(masked[number - 1]):
            if char in "([":
                parens += 1
            elif char in ")]":
                parens -= 1
            elif char == ";" and parens == 0 and opened is None:
                return None
            elif char == "{" and parens == 0 or char == "{" and opened is not None:
                if opened is None:
                    opened = (number, column)
                braces += 1
            elif char == "}" and opened is not None:
                braces -= 1
                if braces == 0:
                    if masked[opened[0] - 1][opened[1] + 1:].strip() or masked[number - 1][:column].strip():
                        return None
                    return opened[0], number
    return None


def _target_units(suffix, source, masked, rows, leaf):
    """(first line, signature lines, body first, body last, units) or None when the target is not analysable."""
    found = _definition_rows(suffix, masked, rows, leaf)
    if len(found) != 1:
        return None
    start = found[0]
    if suffix == ".py":
        try:
            tree = parse_source(_normalized(source))
        except _PARSE_ERRORS:
            return None
        nodes = [node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                 and node.name == leaf and node.lineno == start]
        if len(nodes) != 1:
            return None
        node = nodes[0]
        first = min([start, *(d.lineno for d in node.decorator_list)])
        raw = _normalized(source).split("\n")
        return first, node.body[0].lineno - 1, node.body[0].lineno, node.end_lineno, _python_units(node, masked, raw)
    span = _braced_span(masked, start)
    if span is None:
        return None
    opened, closed = span
    layout = _layout(suffix, source)
    imported = frozenset().union(*(names for _, names in layout.imports if names)) if layout else frozenset()
    units = _c_like_units(masked, opened + 1, closed - 1, suffix == ".rs", imported)
    if units is None:
        return None
    first = start
    while first - 1 in rows and masked[first - 2].strip().startswith("@"):
        first -= 1
    return first, opened, opened + 1, closed, units


def _slice(units, terms):
    focused = {i for i, unit in enumerate(units) if any(_mentions_focus(w, terms) for w in unit.words)}
    if not focused:
        return None
    seeds = focused | {i for i, unit in enumerate(units) if unit.exit}
    defined = frozenset().union(*(units[i].defs for i in seeds))
    kept = seeds | {i for i, unit in enumerate(units) if unit.uses & defined}
    definers, attached = {}, {}
    for i, unit in enumerate(units):
        for name in unit.defs:
            definers.setdefault(name, set()).add(i)
        if unit.attached is not None:
            attached.setdefault(unit.attached, set()).add(i)
    pending = list(kept)
    while pending:
        index = pending.pop()
        unit = units[index]
        for j in (*unit.parents, *(j for name in unit.uses for j in definers.get(name, ())), *attached.get(index, ())):
            if j not in kept:
                kept.add(j)
                pending.append(j)
    return kept


def _focus_target(path, source, rows, name, terms):
    suffix = PurePosixPath(path).suffix.casefold()
    masked = _masked(suffix, source)
    if masked is None:
        return None
    found = _target_units(suffix, source, masked, rows, _leaf(name))
    if found is None:
        return None
    first, signature_end, body_first, body_last, units = found
    kept_units = _slice(units, terms)
    if kept_units is None:
        return None
    body = {n for n in rows if body_first <= n <= body_last}
    covered = {n for unit in units for n in unit.lines} & body
    kept = {n for i in kept_units for n in units[i].lines} & covered
    if not covered or len(kept) < _FOCUS_MIN_RATIO * len(covered):
        kept = covered
    target = {n for n in rows if first <= n <= signature_end} | (body - covered) | kept
    return target, (first, body_last), masked, tuple(sorted(covered - kept))


@dataclass(frozen=True)
class _Block:
    lines: frozenset[int]
    defines: frozenset[str]
    words: frozenset[str]
    extent: tuple[int, int] | None = None
    header: frozenset[int] = frozenset()
    writes: tuple[tuple[str, frozenset[int]], ...] = ()


def _python_blocks(source, rows, skip):
    try:
        tree = parse_source(_normalized(source))
    except _PARSE_ERRORS:
        return None
    blocks, lines = [], _normalized(source).split("\n")

    def present(first, last):
        return frozenset(n for n in rows if first <= n <= last and n not in skip)

    def visit(body):
        for node in body:
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                continue
            first = min([node.lineno, *(d.lineno for d in getattr(node, "decorator_list", ()))])
            if isinstance(node, ast.ClassDef):
                header = present(first, node.body[0].lineno - 1)
                blocks.append(_Block(header, frozenset({node.name}), frozenset(), (first, node.end_lineno)))
                visit(node.body)
                continue
            kept = present(first, node.end_lineno)
            if not kept:
                continue
            words = _words("\n".join(lines[n - 1] for n in kept))
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                writes = tuple((sub.attr, present(stmt.lineno, stmt.end_lineno))
                               for stmt in ast.walk(node) if isinstance(stmt, ast.stmt) and not hasattr(stmt, "body")
                               for sub in ast.walk(stmt) if isinstance(sub, ast.Attribute)
                               and isinstance(sub.ctx, ast.Store))
                header = present(first, node.body[0].lineno - 1)
                blocks.append(_Block(kept, frozenset({node.name}), words, None, header, writes))
            else:
                blocks.append(_Block(kept, _python_stores([node])[0], words))

    visit(tree.body)
    return blocks


def _member_name(header):
    named = (re.search(r"\b(?:fn|func|function)\b\s*(?:\([^)]*\)\s*)?((?:[^\W\d]|\$)[\w$]*)", header)
             or re.search(r"\b(?:const|let|var)\s+((?:[^\W\d]|\$)[\w$]*)", header))
    if named:
        return {named.group(1)}
    words = [w for w in _CODE_WORD.findall(header.split("(", 1)[0]) if w.lower() not in _DECL_WORDS]
    return set(words[-1:])


def _field_names(text, go):
    head = re.split(r"(?<![=!<>])=(?![=>])|;", text, maxsplit=1)[0]
    if re.search(r"(?<!:):(?!:)", head):
        head = re.split(r"(?<!:):(?!:)", head, maxsplit=1)[0]
    words = [w for w in _CODE_WORD.findall(re.sub(r"<[^<>]*>", " ", head)) if w.lower() not in _DECL_WORDS]
    return set(words[:1] if go else words[-1:])


def _c_like_writes(masked, rows, body, close, receiver):
    """(written name, statement rows) for each body line that assigns a field or a name."""
    writes, local = [], set()
    for number in sorted(body):
        text = masked[number - 1]
        declared = _DECLARATION.match(text)
        assignment = _assignment(text, False)
        if assignment and (assignment[1] == ":" or len(_CODE_WORD.findall(assignment[0])) > 1
                           and not re.search(r"\.|\[", assignment[0])):
            local |= _lhs_defs(assignment[0])[0]
        local |= {w for m in _FOR_HEAD.finditer(text) for w in _CODE_WORD.findall(m.group(1))}
        if declared:
            local |= set(_CODE_WORD.findall(declared.group(1) or declared.group(2)))
        names = {m.group(1) for m in _MEMBER_WRITE.finditer(text) if not re.match(r"\s*(?:this|self)\b", text)} - local
        names |= {m.group(1) for m in _MEMBER_WRITE.finditer(text) if re.match(r"\s*(?:this|self)\b", text)}
        if receiver:
            names |= set(re.findall(rf"\b{receiver.group(1)}\s*\.\s*(\w+)\s*(?:\[[^\]]*\]\s*)?=(?!=)", text))
        if not names:
            continue
        found = _c_like_statement(masked, number, close, text)
        last = found[0] if found else number
        writes.extend((name, frozenset(n for n in rows if number <= n <= last)) for name in names)
    return tuple(writes)


def _c_like_blocks(path, masked, rows, skip, layout):
    imports = {n for lines, _ in layout.imports for n in lines}
    blocks, assigned, total = [], set(), len(masked)
    for number in sorted(rows):
        text = masked[number - 1].strip() if number <= total else ""
        if (number in assigned or number in skip or number in imports or number in layout.comments
                or not text or _PACKAGE.match(text) or not _CODE_WORD.search(text)):
            continue
        if re.match(r"(?:import(?:\s+type)?|export(?:\s+type)?|(?:pub\s+)?use\s+[\w:]*)\s*\{$", text):
            found = _c_like_statement(masked, number, total, masked[number - 1])
            if found is None:
                return None
            # A multi-line import: each entry travels with the opening and closing lines.
            ends = frozenset(n for n in rows if n in (number, found[0]))
            inner = [n for n in rows if number < n < found[0]]
            blocks.extend(_Block(ends | {n}, _words(masked[n - 1]), frozenset()) for n in inner)
            assigned |= ends.union(inner)
            continue
        found = _c_like_statement(masked, number, total, masked[number - 1], headers=True)
        if found is None:
            return None
        end, joined, opens = found
        if opens:
            span = _braced_span(masked, number)
            close = span[1] if span else end
            if _CONTAINER.search(joined.strip()):
                header = frozenset(n for n in rows if number <= n <= end)
                names = [w for w in _CODE_WORD.findall(joined) if w.lower() not in _DECL_WORDS
                         and w not in ("class", "interface", "enum", "struct", "trait", "record", "type")]
                blocks.append(_Block(header, frozenset(names[:2]), frozenset(), (number, close)))
                assigned |= header
                continue
            members = frozenset(n for n in rows if number <= n <= close and n not in skip)
            header = frozenset(n for n in members if n <= end)
            writes = _c_like_writes(masked, rows, members - header, close, re.match(r"\s*func\s*\(\s*(\w+)", joined))
            assigned |= members
            blocks.append(_Block(members, frozenset(_member_name(joined)),
                                 _words("\n".join(masked[n - 1] for n in members)), None, header, writes))
            continue
        members = frozenset(n for n in rows if number <= n <= end)
        assigned |= members
        blocks.append(_Block(members, frozenset(_field_names(joined, path.endswith(".go"))),
                             _words("\n".join(masked[n - 1] for n in members))))
    return blocks


def _blocks(path, source, masked, rows, skip):
    suffix = PurePosixPath(path).suffix.casefold()
    if suffix == ".py":
        return _python_blocks(source, rows, skip)
    layout = _layout(suffix, source)
    return None if layout is None or masked is None else _c_like_blocks(path, masked, rows, skip, layout)


def question_focus(target, name, terms, payloads):
    """Slice the target body by the question and keep only members that define names the kept lines use.

    `payloads` maps each sent path to (source, rows); None keeps the previous context untouched.
    """
    source, rows = payloads[target]
    found = _focus_target(target, source, rows, name, terms) if terms else None
    if found is None:
        return None
    target_rows, extent, masked, omitted = found
    used = set(_words("\n".join(masked[n - 1] for n in target_rows)))
    blocks = {}
    for path, (text, path_rows) in payloads.items():
        skip = frozenset(range(extent[0], extent[1] + 1)) if path == target else frozenset()
        found_blocks = _blocks(path, text, masked if path == target else _masked(
            PurePosixPath(path).suffix.casefold(), text), path_rows, skip)
        if found_blocks is None:
            return None
        blocks[path] = found_blocks
    kept = {path: set(target_rows) if path == target else set() for path in payloads}
    changed = True
    while changed:
        changed = False
        for path, path_blocks in blocks.items():
            for block in path_blocks:
                if block.extent is not None or block.lines <= kept[path]:
                    continue
                if block.defines & used:
                    lines, words = block.lines, block.words
                else:
                    # A writer of a used field sends only its signature and the statements writing that field.
                    writes = [lines for name, lines in block.writes if name in used]
                    lines = block.header.union(*writes) if writes else frozenset()
                    words = _words("\n".join(payloads[path][1].get(n, "") for n in lines - block.header))
                if lines - kept[path]:
                    kept[path] |= lines
                    used |= words
                    changed = True
    for path, path_blocks in blocks.items():
        for block in path_blocks:
            if block.extent and (block.defines & used or any(block.extent[0] < n <= block.extent[1] for n in kept[path])):
                kept[path] |= block.lines
    result = {}
    for path, (text, path_rows) in payloads.items():
        if not kept[path]:
            continue
        layout = _layout(PurePosixPath(path).suffix.casefold(), text)
        extra = {n for lines, _ in layout.imports for n in lines} | set(layout.comments) if layout else set()
        candidate = {n: path_rows[n] for n in sorted(path_rows) if n in kept[path] or n in extra}
        result[path] = lean_rows(path, text, candidate)
    return Focus(result, tuple(n for n in omitted if n in rows))


# --- Definitions named by the question without a cited file (R5) ---

_DEFINITION_SUFFIXES = frozenset({".py", ".java", ".ts", ".tsx", ".go", ".rs"})
# Repository text is untrusted: every per-line pattern below is anchored and free of adjacent optional runs
# that could match the same characters, and lines longer than _MAX_LINE are never matched.
_MAX_LINE = 2000
_HEADER_LINES = 16
_GO_FUNC = re.compile(r"[ \t]*func\b[ \t]*(?:\([ \t]*(?:[\w$]+[ \t]+)?(?:\*[ \t]*)?([A-Za-z_]\w*)[ \t]*"
                      r"(?:\[[^\]]*\][ \t]*)?\)[ \t]*)?([A-Za-z_]\w*)[ \t]*(?:\[[^\]]*\][ \t]*)?\(")
_RUST_FN = re.compile(r"[ \t]*(?:pub(?:[ \t]*\([^)]*\))?[ \t]+)?(?:(?:const|async|unsafe|extern)[ \t]+)*fn[ \t]+"
                      r"([A-Za-z_]\w*)")
_RUST_IMPL = re.compile(r"[ \t]*(?:unsafe[ \t]+)?impl\b")
_RUST_IMPL_NAME = re.compile(r"[ \t]*&?[ \t]*(?:\w+::)*([A-Za-z_]\w*)")
_TS_FUNCTION = re.compile(r"[ \t]*(?:export[ \t]+)?(?:default[ \t]+)?(?:async[ \t]+)?function\b[ \t]*(?:\*[ \t]*)?"
                          r"([A-Za-z_$][\w$]*)")
_TS_ARROW = re.compile(r"[ \t]*(?:export[ \t]+)?(?:const|let|var)[ \t]+([A-Za-z_$][\w$]*)[ \t]*(?::[^=]*)?=[ \t]*"
                       r"(?:async[ \t]+)?(?:function\b|\([^)]*\)[ \t]*(?::[^=]*)?=>|[A-Za-z_$][\w$]*[ \t]*=>)")
_TYPE_HEADER = re.compile(r"\b(?:class|interface|enum|record|object|trait)[ \t]+([A-Za-z_$][\w$]*)")
_ANNOTATION = re.compile(r"[ \t]*@[\w.]+(?:\([^)]*\))?")
_TYPE_TOKEN = re.compile(r"[\w$<>\[\],.?]+")
_IDENT = re.compile(r"[A-Za-z_$][\w$]*")
_NOT_MEMBER = frozenset({"if", "for", "while", "switch", "catch", "return", "new", "throw", "else", "do", "try",
                         "synchronized", "super", "this", "function", "await", "yield", "case"})


class _Header:
    """A container header: `group(1)` is its name, like a match object."""

    def __init__(self, name):
        self.name = name

    def group(self, _):
        return self.name


def _rust_impl(text):
    """`impl X`, `impl<T> X<T>` or `impl Trait for X` names X; parsed by hand, without backtracking."""
    found = _RUST_IMPL.match(text)
    if not found:
        return None
    head = text[found.end():].split("{", 1)[0]
    if " for " in head:
        head = head.rsplit(" for ", 1)[1]
    else:
        stripped = head.lstrip()
        if stripped.startswith("<"):
            depth, index = 0, 0
            for index, char in enumerate(stripped):
                depth += char == "<"
                depth -= char == ">"
                if depth == 0:
                    break
            head = stripped[index + 1:]
    name = _RUST_IMPL_NAME.match(head)
    return _Header(name.group(1)) if name else None


def _declared_member(text):
    """The method a Java/TS class-body line declares, parsed token by token; None when it is not a declaration."""
    index = 0
    while (annotation := _ANNOTATION.match(text, index)) and annotation.end() > index:
        index = annotation.end()
    paren = text.find("(", index)
    if paren < 0 or text.rstrip().endswith(";"):
        return None
    head = text[index:paren].rstrip()
    if head.endswith(">"):  # generic method: name<T>(
        cut = head.rfind("<")
        head = head[:cut].rstrip() if cut > 0 else head
    tokens = head.split()
    if not tokens or not _IDENT.fullmatch(tokens[-1]) or tokens[-1] in _NOT_MEMBER:
        return None
    if not all(_TYPE_TOKEN.fullmatch(token) for token in tokens[:-1]):
        return None
    return tokens[-1]


@dataclass(frozen=True)
class Definition:
    """A function or method: `name` routes it (`Class.method` or `function`), lines are 1-based and inclusive."""
    path: str
    name: str
    owner: str
    leaf: str
    first: int
    signature_end: int
    last: int
    body_columns: tuple[int, int] | None = None


def _python_definitions(path, source):
    try:
        tree = parse_source(_normalized(source))
    except _PARSE_ERRORS:
        return []
    found = []

    def add(node, owner):
        first = min([node.lineno, *(d.lineno for d in node.decorator_list)])
        name = f"{owner}.{node.name}" if owner else node.name
        found.append(Definition(path, name, owner, node.name, first, max(node.lineno, node.body[0].lineno - 1),
                                node.end_lineno))

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            add(node, "")
        elif isinstance(node, ast.ClassDef):
            for member in node.body:
                if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    add(member, node.name)
    return found


def _c_like_definition(suffix, text, owner):
    """(owner, leaf) declared by one masked line, else None."""
    if suffix == ".go":
        found = _GO_FUNC.match(text)
        return (found.group(1) or "", found.group(2)) if found else None
    if suffix == ".rs":
        found = _RUST_FN.match(text)
        return (owner, found.group(1)) if found else None
    if suffix in (".ts", ".tsx"):
        found = _TS_FUNCTION.match(text) or (None if owner else _TS_ARROW.match(text))
        if found:
            return "", found.group(1)
    if not owner:
        return None
    name = _declared_member(text)
    return (owner, name) if name else None


def _brace_pairs(masked):
    """One pass: (line, column) of each `{` -> (line, column) of its matching `}`."""
    pairs, stack = {}, []
    for number, line in enumerate(masked, 1):
        for column, char in enumerate(line):
            if char == "{":
                stack.append((number, column))
            elif char == "}" and stack:
                pairs[stack.pop()] = (number, column)
    return pairs


def _brace_span(masked, pairs, start):
    """Locations of the body braces for a declaration at `start`; None for `;` first.

    The signature is looked for within _HEADER_LINES lines; the body end comes from the precomputed pairs.
    """
    parens = 0
    for number in range(start, min(len(masked), start + _HEADER_LINES - 1) + 1):
        for column, char in enumerate(masked[number - 1]):
            if char in "([":
                parens += 1
            elif char in ")]":
                parens -= 1
            elif char == ";" and parens == 0:
                return None
            elif char == "{" and parens <= 0:
                close = pairs.get((number, column))
                return ((number, column), close) if close else None
    return None


def _c_like_definitions(path, suffix, source):
    masked = _masked(suffix, source)
    if masked is None:
        return []
    pairs = _brace_pairs(masked)
    found, containers, number = [], [], 1
    while number <= len(masked):
        while containers and containers[-1][1] < number:
            containers.pop()
        text = masked[number - 1]
        if len(text) > _MAX_LINE:
            number += 1
            continue
        owner = containers[-1][0] if containers else ""
        header = (_rust_impl(text) if suffix == ".rs" else None) or (
            _TYPE_HEADER.search(text) if suffix != ".go" else None)
        declared = None if header else _c_like_definition(suffix, text, owner)
        span = _brace_span(masked, pairs, number) if header or declared else None
        if header and span:
            containers.append((header.group(1), span[1][0]))
        elif declared and span:
            declared_owner, leaf = declared
            name = f"{declared_owner}.{leaf}" if declared_owner else leaf
            (signature_end, left), (last, right) = span
            found.append(Definition(path, name, declared_owner, leaf, number, signature_end, last, (left, right)))
            number = last
        number += 1
    return found


def definitions(path, source):
    """Functions and methods of one supported file, in source order; [] when the file cannot be read."""
    suffix = PurePosixPath(path).suffix.casefold()
    if suffix == ".py":
        return _python_definitions(path, source)
    return _c_like_definitions(path, suffix, source) if suffix in _DEFINITION_SUFFIXES else []


def enclosing(found, line):
    """The innermost definition holding `line`, else None."""
    holding = [d for d in found if d.first <= line <= d.last]
    return min(holding, key=lambda d: d.last - d.first) if holding else None


def _key(name):
    return _ascii(name).replace("_", "").replace("$", "").casefold()


def _near(left, right):
    """Equal keys, or one edit (insert, delete, substitute, swap) apart for names of at least six characters."""
    if left == right:
        return True
    if min(len(left), len(right)) < 6 or abs(len(left) - len(right)) > 1:
        return False
    if len(left) == len(right):
        pairs = zip(left, right)
        edited = False
        for a, b in pairs:
            if a == b:
                continue
            if edited:
                return False
            edited = True
            # After a substitution the next pair agrees, or it completes a swap.
            c, d = next(pairs, (None, None))
            if c != d and (a != d or b != c):
                return False
        return True
    short, longer = (left, right) if len(left) < len(right) else (right, left)
    # At the first mismatch only the longer key can skip a character.
    for i, char in enumerate(short):
        if char != longer[i]:
            return short[i:] == longer[i + 1:]
    return True  # The extra character is at the end.


_QUALIFIED_MENTION = re.compile(r"(?<![\w$.:/\\])([A-Za-z_$][\w$]*)\s*(?:\.|::)\s*([A-Za-z_$][\w$]*)(?![\w$])"
                                r"(?!\s*(?:\.|::)\s*[A-Za-z_$])(?![/\\])")
_PLAIN_MENTION = re.compile(r"(?<![\w$.:/\\])`?([A-Za-z_$][\w$]{2,})`?(?![\w$.:/\\])")
_CAMEL_TRANSITION = re.compile(r"[a-z][A-Z]")


def _code_like(word, quoted):
    return quoted or ("_" in word.strip("_") or _CAMEL_TRANSITION.search(word) is not None)


def _mentions(question, suffixes):
    """(position, owner, leaf, fuzzy) mentions: `Class.method`/`Class::method`, then names that look like code.

    Only qualified or backquoted mentions may match a near spelling; a bare word must match exactly.
    """
    found, qualified_ends = [], []
    for match in _QUALIFIED_MENTION.finditer(question):
        if "." + match.group(2).casefold() in suffixes:
            continue
        found.append((match.start(), match.group(1), match.group(2), True))
        qualified_ends.append(match.end())
    # Until sorting, the first entries in found hold the starts of the qualified spans.
    pos = 0
    # A sentence-final period is punctuation. Internal dots still separate paths and qualified names.
    end = len(question.rstrip())
    if question.endswith(".", 0, end):
        end -= 1
    for match in _PLAIN_MENTION.finditer(question, 0, end):
        while pos < len(qualified_ends) and qualified_ends[pos] <= match.start():
            pos += 1
        if pos < len(qualified_ends) and found[pos][0] <= match.start():
            continue
        word = match.group(1)
        quoted = match.group(0).startswith("`") and match.group(0).endswith("`")
        if not _code_like(word, quoted):
            continue
        found.append((match.start(), "", word, quoted))
    return sorted(found)


def _callee_mention(mention, callee):
    _, owner, leaf, _ = mention
    callee_owner, _, callee_leaf = callee
    return leaf == callee_leaf and (not owner or owner == callee_owner)


def mentions_code(question, suffixes=frozenset(), *, callee=None):
    """Whether the question writes any `Class.method` or code-like name worth looking up."""
    target = (callee or "").replace("::", ".").rpartition(".")
    return any(not _callee_mention(mention, target) for mention in _mentions(question, suffixes))


def changed_mentions(question, previous, suffixes, *, explicit=None):
    """A follow-up names code differently. Positions may change without changing the requested names."""
    if question == previous:
        return False
    current = _mentions(question, suffixes)
    if not current:
        return False
    if explicit:
        # Repeating the target alone does not request another call site.
        target = explicit.replace("::", ".").rpartition(".")
        if all(_callee_mention(mention, target) for mention in current):
            return False
    prior = _mentions(previous, suffixes)
    return len(current) != len(prior) or any(a[1:] != b[1:] for a, b in zip(current, prior))


def _candidates(owner, leaf, found, fuzzy):
    leaf_key = _key(leaf)
    same = _near if fuzzy else eq
    if owner:
        owner_key = _key(owner)
        return [d for d in found if d.owner and same(_key(d.owner), owner_key) and same(_key(d.leaf), leaf_key)]
    return [d for d in found if same(_key(d.leaf), leaf_key)]


def named_definitions(question, found, suffixes=frozenset(), limit=3, *, callee=None):
    """Definitions the question names, in mention order; () when a name is ambiguous or too many are named."""
    named = []
    seen = set()
    mentions = _mentions(question, suffixes)
    target = (callee or "").replace("::", ".").rpartition(".")
    # Count the explicit target once, but do not resolve it again across the scope.
    if any(_callee_mention(mention, target) for mention in mentions):
        limit -= 1
    for mention in mentions:
        if _callee_mention(mention, target):
            continue
        _, owner, leaf, fuzzy = mention
        # A later quoted mention can allow a near match that a bare word did not.
        key = (owner, leaf, fuzzy)
        if key in seen:
            continue
        seen.add(key)
        matches = _candidates(owner, leaf, found, False) or (_candidates(owner, leaf, found, True) if fuzzy else [])
        if not matches:
            continue
        # A literal spelling outranks normalized matches, even if several appeared first.
        best = None
        exact = ambiguous = False
        for d in matches:
            literal = d.leaf == leaf and (not owner or d.owner == owner)
            if best is None or (literal and not exact):
                best, exact, ambiguous = d, literal, False
            elif not ambiguous and literal == exact and (
                d.path != best.path or d.name != best.name or d.first != best.first
            ):
                if exact:
                    return ()
                ambiguous = True
        if ambiguous:
            return ()
        if best not in named:
            named.append(best)
            if len(named) > limit:
                return ()
    return tuple(named)


class PythonTargets:
    """Module names and their definitions from the same authorized lookup as the caller."""

    def __init__(self, files, found, scope):
        self.files = files
        self.modules = {}
        self.definitions = set()
        self.owners = {}
        for path in files:
            if path.casefold().endswith(".py"):
                for name in _aliases(_module(path), scope):
                    self.modules.setdefault(name, set()).add(path)
        for item in found:
            if item.path.casefold().endswith(".py"):
                self.definitions.add((item.path, item.owner or item.name))
                self.owners.setdefault(item.leaf, set()).add((item.path, item.owner))

    @cached_property
    def imports(self):
        packages = {}
        for path, source in self.files.items():
            if path.endswith("/__init__.py"):
                try:
                    packages[path] = parse_source(source)
                except _PARSE_ERRORS:
                    continue
        return _ImportIndex(self.modules, self.definitions, packages.items())

    def has_binding(self, path, owner, leaf):
        """Check that the selected declaration still owns its name in the module."""
        if (path, owner) not in self.owners.get(leaf, ()):
            return False
        tree = parse_source(self.files[path])
        classes = []
        bindings, _ = _scope_binding_counts(tree.body, classes)
        if bindings["*"] or bindings[owner or leaf] != 1:
            return False
        if not owner:
            return True
        cls = next(node for node in classes if node.name == owner)
        members, _ = _scope_binding_counts(cls.body, [])
        return members[leaf] == 1 and not bindings[f"{owner}.{leaf}"]


def _method_receiver(function):
    """The first positional argument identifies the instance or class unless rebound."""
    name = _first_parameter(function)
    if not name:
        return None
    for decorator in function.decorator_list:
        if ((isinstance(decorator, ast.Name) and decorator.id == "staticmethod")
                or (isinstance(decorator, ast.Attribute) and decorator.attr == "staticmethod")):
            return None
    bindings, _ = _scope_binding_counts(function.body, [])
    return None if bindings[name] else name


def _method_call_binding(func, path, owner, leaf, target_path):
    """A receiver name and the import it needs, or None when it is unrelated."""
    if not isinstance(func, ast.Attribute) or func.attr != leaf:
        return None
    receiver = func.value.func if isinstance(func.value, ast.Call) else func.value
    if isinstance(receiver, ast.Name):
        return receiver.id, ("definition", target_path, owner), path == target_path and receiver.id == owner
    if isinstance(receiver, ast.Attribute) and receiver.attr == owner and (name := _dotted_name(receiver.value)):
        return name, ("module", target_path, ""), False
    return None


def _import_lines(origin):
    # Keep the header, the binding used here and a standalone closing parenthesis.
    # Unrelated names can crowd out the caller.
    node, alias = origin.statement, origin.alias
    numbers = {node.lineno, *range(node.lineno + 1, node.names[0].lineno),
               *range(alias.lineno, alias.end_lineno + 1)}
    if node.end_lineno > node.names[-1].end_lineno:
        numbers.add(node.end_lineno)
    return numbers


def _python_caller(source, caller):
    try:
        tree = parse_source(source)
    except _PARSE_ERRORS:
        return None, None
    function = next((node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                     and node.name == caller.leaf and node.end_lineno == caller.last), None)
    return tree, function


def _python_calls(tree, function, lines, caller, owner, leaf, target_path, targets):
    """Inspect only the named function's own calls, using the same shadowing rules as search."""
    python_target = targets and target_path and target_path.casefold().endswith(".py")
    candidates = targets.owners.get(leaf, ()) if python_target else ()
    if python_target and not owner and (target_path, "") not in candidates:
        # A plain name prefers the module function. A whole-file fallback
        # can still identify a method if only one class defines that name.
        owners = [name for path, name in candidates if path == target_path]
        if len(owners) != 1:
            return [], set(), {}
        owner, = owners
    if python_target and not targets.has_binding(target_path, owner, leaf):
        return [], set(), {}
    parameter = None
    if owner and caller.path == target_path and caller.owner == owner:
        parameter = _method_receiver(function)
    scope = None
    if python_target:
        module = targets.imports.bindings(caller.path, tree)
        scope = _CallScope(module, caller.path, function, targets.imports)
    # A unique free function may appear as a bare call in a file with no competing binding.
    allow_bare = False
    if scope and not owner and caller.path != target_path and not scope.origin(leaf):
        bindings, _ = _scope_binding_counts(tree.body, [])
        allow_bare = not (bindings[leaf] or bindings["*"]) and not any(
            path != target_path and name == leaf for path, name in targets.definitions)
    calls, evidence, exports = [], set(), {}
    target_member = f"{owner}.{leaf}" if owner else leaf
    for call, shadowed in _function_calls(function, scope, receiver=parameter):
        func = call.func
        # Only collect import evidence for a call that can enter the prompt.
        if len(lines[call.lineno - 1]) > _MAX_LINE or len(lines[func.end_lineno - 1]) > _MAX_LINE:
            continue
        if scope is None:
            if (isinstance(func, ast.Name) and func.id == leaf and func.id not in shadowed
                    or isinstance(func, ast.Attribute) and func.attr == leaf):
                calls.append(call)
            continue
        if not owner:
            site = scope.function_target(call, shadowed)
            exported = targets.imports.exports.get(site)
            bare = allow_bare and isinstance(func, ast.Name) and func.id == leaf and leaf not in shadowed
            if (exported.target if exported else site) != (target_path, leaf) and not bare:
                continue
            name = func.id if isinstance(func, ast.Name) else _dotted_name(func.value)
            origin = scope.origin(name, call)
            if origin and (exported or isinstance(func, ast.Attribute) or name != leaf):
                evidence.update(_import_lines(origin))
            if exported:
                exports.setdefault(site[0], set()).update(_import_lines(exported.origin))
            calls.append(call)
            continue
        if (parameter and isinstance(func, ast.Attribute) and func.attr == leaf
                and isinstance(func.value, ast.Name) and func.value.id == parameter):
            if not scope.shadowed(f"{parameter}.{leaf}", shadowed) and not scope.overwritten(target_path, target_member):
                calls.append(call)
            continue
        resolution = _method_call_binding(func, caller.path, owner, leaf, target_path)
        if resolution is None:
            continue
        name, expected, same_module = resolution
        origin = scope.origin(name, call)
        if not origin and not same_module:
            continue
        member = target_member if expected[0] == "module" else leaf
        captured = owner if origin and expected[0] == "definition" else ""
        if (scope.overwritten(target_path, target_member, captured=captured)
                or scope.shadowed(f"{name}.{member}", shadowed)):
            continue
        if origin:
            if scope.resolve(name, call) != expected:
                continue
            evidence.update(_import_lines(origin))
        calls.append(call)
    return calls, evidence, exports


def _python_call_window(call, lines, last, after):
    """Keep the usual window for short calls. Long ones must still show the callee."""
    window = range(call.lineno, min(last, call.lineno + after) + 1)
    if call.end_lineno in window:
        return window
    # In a chain the method can occur far from both ends of the expression.
    base = call.func.value if isinstance(call.func, ast.Attribute) else call.func
    anchors = (call.func.end_lineno, call.lineno, base.lineno)

    def cost(numbers):
        # The header is constant. Line numbers, gaps and the escape legend can change.
        pairs = ((n, lines[n - 1]) for n in numbers if lines[n - 1].strip())
        return len(envelope.framed(envelope.block("", "", pairs)).encode("utf-8"))

    budget = cost(window)
    rows = set()
    for n in chain(anchors, (call.end_lineno, call.end_lineno - 1), window):
        if len(rows) == len(window):
            break
        if n in rows or not lines[n - 1].strip() or len(lines[n - 1]) > _MAX_LINE:
            continue
        if n in anchors or cost(rows | {n}) <= budget:
            rows.add(n)
    return rows


def _has_python_comment(lines):
    """A Markdown heading or URL fragment inside a string is part of the literal."""
    if not any("#" in line for line in lines):
        return False
    text = "\n".join(lines)
    try:
        tokens = tokenize.generate_tokens(io.StringIO(text).readline)
        return any(token.type == tokenize.COMMENT for token in tokens)
    except (SyntaxError, ValueError, RecursionError, MemoryError, tokenize.TokenError):
        return True


def _assigned_name(node):
    if isinstance(node, ast.Assign) and len(node.targets) == 1:
        target = node.targets[0]
    elif isinstance(node, ast.AnnAssign) and isinstance(node.annotation, ast.Name):
        target = node.target
    else:
        return None
    return target if isinstance(target, ast.Name) else None


def _literal_assignments(function, rows, lines):
    """Inspect the entire statement even when the caller window ends inside it."""
    for position, node in enumerate(function.body):
        if node.lineno not in rows:
            continue
        target = _assigned_name(node)
        if target is None:
            continue
        value = node.value
        if not isinstance(value, ast.Constant) or not isinstance(value.value, (str, bytes)):
            continue
        # AST columns count UTF-8 bytes. Leave shared lines and possible inline notes intact.
        numbers = range(node.lineno, node.end_lineno + 1)
        if (rows[node.lineno].encode("utf-8")[:node.col_offset].strip()
                or lines[node.end_lineno - 1].encode("utf-8")[node.end_col_offset:].strip()
                or len(numbers) > 1 and _has_python_comment(lines[node.lineno - 1:node.end_lineno])):
            continue
        size = value.end_col_offset - value.col_offset
        size += sum(len(lines[n - 1].encode("utf-8")) + 1 for n in range(value.lineno, value.end_lineno))
        yield target, numbers, size, position


def _result_after_literal(body, position, calls, lines):
    """Recognize a direct call assignment, a literal, then a one-line return using the call result."""
    if position == 0 or position + 1 >= len(body):
        return None
    before, literal, after = body[position - 1:position + 2]
    assigned, replaced = _assigned_name(before), _assigned_name(literal)
    if (assigned is None or replaced is None or assigned.id == replaced.id or before.value not in calls
            or not isinstance(after, ast.Return) or after.lineno != after.end_lineno
            or after.lineno != literal.end_lineno + 1):
        return None
    line = lines[after.lineno - 1].encode("utf-8")
    if line[:after.col_offset].strip() or line[after.end_col_offset:].strip():
        return None
    # Only a directly returned name counts. A local inside a comprehension can have the same spelling.
    values = after.value.elts if isinstance(after.value, ast.Tuple) else (after.value,)
    if any(isinstance(n, ast.Name) and n.id == assigned.id for n in values):
        return after.lineno
    return None


def _caller_literals(function, rows, lines, calls):
    """Prioritize a call over a neighboring string that outweighs the rest of the caller's code."""
    candidates = list(_literal_assignments(function, rows, lines))
    if not candidates:
        return rows, frozenset()
    covered = {n for _, numbers, _, _ in candidates for n in numbers}
    code_bytes = sum(len(text.encode("utf-8")) for n, text in rows.items() if n not in covered and text.strip())
    large = {target: (numbers, position) for target, numbers, size, position in candidates if size > code_bytes}
    if not large:
        return rows, frozenset()

    # Preserve visible state changes and code that can inspect its own locals.
    references, external = set(), set()
    for item in ast.walk(function):
        if isinstance(item, ast.Name) and item not in large:
            references.add(item.id)
        elif isinstance(item, (ast.Global, ast.Nonlocal)):
            external.update(item.names)
    if references & {"locals", "vars", "eval", "exec", "dir"}:
        return rows, frozenset()
    unused, optional = set(), set()
    call_sites = set(calls)
    for target, (numbers, position) in large.items():
        if target.id in external:
            continue
        if len(numbers) > 1:
            visible = [n for n in numbers if n in rows]
            result = _result_after_literal(function.body, position, call_sites, lines)
            if result and result not in rows:
                text = lines[result - 1]
                replaced = sum(len(rows[n].encode("utf-8")) for n in visible)
                if len(text.encode("utf-8")) <= min(code_bytes, replaced, _MAX_LINE):
                    # The replacement must never displace a call when the prompt barely fits.
                    rows[result] = text
                    optional.add(result)
                    unused.update(visible)
                    continue
            if len(visible) < len(numbers):
                # A partial literal cannot be restored without exceeding the line window.
                unused.update(visible)
                continue
        # Multi-line text stays visible whenever it fits. Drop its entire span as one fallback.
        if len(numbers) > 1 or target.id in references:
            optional.update(numbers)
        else:
            unused.update(numbers)
    return {n: rows[n] for n in sorted(rows) if n not in unused}, frozenset(optional)


@dataclass(frozen=True)
class CallSite:
    """The caller, its import evidence and rows that may be dropped together."""
    rows: dict[int, str]
    exports: dict[str, tuple[dict[int, str], str]]
    optional: frozenset[int]

    def required_rows(self):
        if not self.optional:
            return self.rows
        return {n: text for n, text in self.rows.items() if n not in self.optional}


def call_rows(source, caller, callee, after=5, *, target_path=None, targets=None):
    """Signature plus at most 1 + `after` body lines per call, with import evidence for Python aliases."""
    owner, _, callee_leaf = callee.replace("::", ".").rpartition(".")
    source = _normalized(source)
    lines = source.split("\n")
    wanted = set(range(caller.first, caller.signature_end + 1))
    exports = {}
    function = None
    if caller.path.casefold().endswith(".py"):
        tree, function = _python_caller(source, caller)
        if function is None:
            return {}
        calls, imports, exports = _python_calls(tree, function, lines, caller, owner, callee_leaf, target_path, targets)
        wanted.update(imports)
        for call in calls:
            wanted.update(_python_call_window(call, lines, caller.last, after))
    else:
        masked = _masked(PurePosixPath(caller.path).suffix.casefold(), source)
        if masked is None or caller.body_columns is None:
            return {}
        pattern = re.compile(rf"(?<![\w$]){re.escape(callee_leaf)}[ \t]*(?:<[^()<>]*>[ \t]*)?!?\(")
        left, right = caller.body_columns
        calls = [n for n in range(caller.signature_end, caller.last + 1)
                 if len(lines[n - 1]) <= _MAX_LINE and pattern.search(
                     masked[n - 1], left + 1 if n == caller.signature_end else 0,
                     right if n == caller.last else len(lines[n - 1]))]
        for n in calls:
            wanted.update(range(n, min(caller.last, n + after) + 1))
    if not calls:
        return {}
    rows = {n: lines[n - 1] for n in sorted(wanted)}
    optional = frozenset()
    if function is not None:
        rows, optional = _caller_literals(function, rows, lines, calls)
    # Blank lines participate in a complete literal span. Keep them when restoring it.
    rows = {n: text for n, text in rows.items() if text.strip() or n in optional}
    if not exports and not optional:
        return rows
    links = {}
    for path, numbers in exports.items():
        text = targets.files[path]
        original = _normalized(text).split("\n")
        links[path] = ({n: original[n - 1] for n in sorted(numbers) if original[n - 1].strip()}, text)
    return CallSite(rows, links, optional)
