"""Find declarations and resolve mentions of code in a question."""
from __future__ import annotations

import ast
import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from operator import eq
from pathlib import PurePosixPath

from . import script_definitions
from .languages import SCRIPT_SUFFIXES
from .slicing import parse_source
from .source_layout import _MAX_LINE, _PARSE_ERRORS, _masked, _normalized


def _ascii(text):
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")


_DEFINITION_SUFFIXES = frozenset({".py", ".java", ".go", ".rs", *SCRIPT_SUFFIXES})
_HEADER_LINES = 16
_GO_FUNC = re.compile(r"[ \t]*func\b[ \t]*(?:\([ \t]*(?:[\w$]+[ \t]+)?(?:\*[ \t]*)?([A-Za-z_]\w*)[ \t]*"
                      r"(?:\[[^\]]*\][ \t]*)?\)[ \t]*)?([A-Za-z_]\w*)[ \t]*(?:\[[^\]]*\][ \t]*)?\(")
_RUST_FN = re.compile(r"[ \t]*(?:pub(?:[ \t]*\([^)]*\))?[ \t]+)?(?:(?:const|async|unsafe|extern)[ \t]+)*fn[ \t]+"
                      r"([A-Za-z_]\w*)")
_RUST_IMPL = re.compile(r"[ \t]*(?:unsafe[ \t]+)?impl\b")
_RUST_IMPL_NAME = re.compile(r"[ \t]*+&?[ \t]*+(?:\w+::)*([A-Za-z_]\w*)")
_TS_FUNCTION = re.compile(r"[ \t]*(?:export[ \t]+)?(?:default[ \t]+)?(?:async[ \t]+)?function\b[ \t]*(?:\*[ \t]*)?"
                          r"([A-Za-z_$][\w$]*)")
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
    if suffix in SCRIPT_SUFFIXES:
        if found := _TS_FUNCTION.match(text):
            return "", found.group(1)
    if not owner:
        return None
    if suffix in SCRIPT_SUFFIXES and "<" in text.partition("(")[0]:
        return None  # `pick<M extends Exact<...>>(` needs the brackets, which script_definitions follows.
    name = _declared_member(text)
    return (owner, name) if name else None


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


@lru_cache(maxsize=64)  # One question looks into the same file once for each function it follows.
def _c_like_definitions(path, suffix, source):
    masked = _masked(suffix, source)
    if masked is None:
        return ()
    pairs, script = script_definitions.bracket_pairs(masked), suffix in SCRIPT_SUFFIXES
    found, containers, number = [], [], 1
    while number <= len(masked):
        while containers and containers[-1][1] < number:  # (name, last line, whether it is an object literal)
            containers.pop()
        text = masked[number - 1]
        if len(text) > _MAX_LINE:
            number += 1
            continue
        owner = containers[-1][0] if containers else ""
        header = (_rust_impl(text) if suffix == ".rs" else None) or (
            _TYPE_HEADER.search(text) if suffix != ".go" else None)
        declared = None if header else _c_like_definition(suffix, text, owner)
        if script and containers and containers[-1][2] and not header and not declared and (member := _declared_member(text)):
            declared = owner, member  # `export default { close() { ... } }` has no name of its own.
        if script and declared:
            name_end = re.search(rf"(?<![\w$]){re.escape(declared[1])}(?=[ \t]*[(<])", text)
            span = script_definitions.body_span(masked, pairs, number, name_end.end()) if name_end else None
        else:
            span = _brace_span(masked, pairs, number) if header or declared else None
        if script and not span and not header:
            if other := script_definitions.find(masked, pairs, number, containers[-1][::2] if containers else None):
                *declared, span = other
            elif opened := script_definitions.object_header(masked, pairs, number):
                containers.append((*opened, True))
        if header and span:
            containers.append((header.group(1), span[1][0], False))
        elif declared and span:
            declared_owner, leaf = declared
            name = f"{declared_owner}.{leaf}" if declared_owner else leaf
            (signature_end, left), (last, right) = span
            found.append(Definition(path, name, declared_owner, leaf, number, signature_end, last, (left, right)))
            number = last
        number += 1
    return tuple(found)


def definitions(path, source):
    """Functions and methods of one supported file, in source order; [] when the file cannot be read."""
    suffix = PurePosixPath(path).suffix.casefold()
    if suffix == ".py":
        return _python_definitions(path, source)
    return list(_c_like_definitions(path, suffix, source)) if suffix in _DEFINITION_SUFFIXES else []


def enclosing(found, line):
    """The innermost definition holding `line`, else None."""
    holding = [d for d in found if d.first <= line <= d.last]
    return min(holding, key=lambda d: d.last - d.first) if holding else None


def _key(name):
    return _ascii(name).replace("_", "").replace("$", "").casefold()


def same_name(left, right):
    """`total_pedido`, `totalPedido` and `TotalPedido` are the same name in different conventions."""
    return _key(left) == _key(right)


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


# Keep a spaced dot inside quoted code. Elsewhere a period followed by a space ends the sentence.
_SENTENCE_DOT = re.compile(r"`[A-Za-z_$][\w$]*\.\s+[A-Za-z_$][\w$]*(?:\(\))?`|(?<=[\w$`])\.(?=\s)")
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
    # Use the same boundary for both patterns without shifting any source positions.
    question = _SENTENCE_DOT.sub(lambda match: " " if match[0] == "." else match[0], question)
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


_CALLED = re.compile(r"(?<![\w$])([A-Za-z_$][\w$]*)\(")


def named_words(question, suffixes=_DEFINITION_SUFFIXES):
    """Every name the question writes as code: `Class.method`, names in backticks or with underscores and `name()`."""
    names = [f"{owner}.{leaf}" if owner else leaf for _, owner, leaf, _ in _mentions(question, suffixes)]
    leaves = {name.rpartition(".")[2] for name in names}
    called = (match.group(1) for match in _CALLED.finditer(question))
    return tuple(dict.fromkeys([*names, *(name for name in called if name not in leaves)]))


def mentioned_locals(question, function):
    """Use exact spellings when the question names an assignment inside a caller."""
    return {name for _, owner, name, _ in _mentions(question, _DEFINITION_SUFFIXES)
            if not owner or owner == function}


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
