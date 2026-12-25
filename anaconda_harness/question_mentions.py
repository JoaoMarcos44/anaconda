"""Find declarations and resolve mentions of code in a question."""
from __future__ import annotations

import ast
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from operator import eq
from pathlib import PurePosixPath

from . import lazy_re as re
from . import c_definitions, other_definitions, ruby_definitions, script_definitions
from .languages import C_SUFFIXES, SCRIPT_SUFFIXES
from .slicing import parse_source
from .source_layout import _MAX_LINE, _PARSE_ERRORS, _masked, _normalized


def _ascii(text):
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")


_DEFINITION_SUFFIXES = frozenset({".py", ".java", ".go", ".rs", *SCRIPT_SUFFIXES, *C_SUFFIXES, ".rb", *other_definitions.SUFFIXES})
_HEADER_LINES = 60
_HEADER_MARK = re.compile(r"[(\[{;]")
_GO_FUNC = re.compile(r"[ \t]*func\b[ \t]*(?:\([ \t]*(?:[\w$]+[ \t]+)?(?:\*[ \t]*)?([A-Za-z_]\w*)[ \t]*"
                      r"(?:\[[^\]]*\][ \t]*)?\)[ \t]*)?([A-Za-z_]\w*)(?=[ \t]*[\[(])")
_RUST_FN = re.compile(r"[ \t]*(?:pub(?:[ \t]*\([^)]*\))?[ \t]+)?(?:(?:const|async|unsafe|extern)[ \t]+)*fn[ \t]+"
                      r"(?:r#)?([A-Za-z_]\w*)")
_RUST_IMPL = re.compile(r"[ \t]*(?:unsafe[ \t]+)?impl\b")
_RUST_IMPL_NAME = re.compile(r"\s*+(?:(?:&|\(|'\w+|(?:mut|dyn|const)\b)\s*+)*+(?:\w+::)*+([A-Za-z_]\w*)")
_RUST_TOKEN = re.compile(r"->|[<>({\[\])};]|\bfor\b(?!\s*<)|\bwhere\b")
_TS_FUNCTION = re.compile(r"[ \t]*(?:export[ \t]+)?(?:default[ \t]+)?(?:async[ \t]+)?function\b[ \t]*(?:\*[ \t]*)?"
                          r"([A-Za-z_$][\w$]*)")
_TYPE_HEADER = re.compile(r"\b(?:class|interface|enum|record|object|trait)[ \t]+([A-Za-z_$][\w$]*)")
_ANNOTATION = re.compile(r"@[\w.]+(?:[ \t]*\([^()]*\))?")
_TYPE_TOKEN = re.compile(r"[\w$<>\[\],.?&]+")
_IDENT = re.compile(r"[A-Za-z_$][\w$]*")
_NOT_MEMBER = frozenset({"if", "for", "while", "switch", "catch", "return", "new", "throw", "else", "do", "try",
                         "synchronized", "super", "this", "function", "await", "yield", "case"})
_NOT_JAVA_MEMBER = _NOT_MEMBER - {"function", "await"}
_STATEMENT = frozenset({"new", "return", "throw", "else", "case", "yield"})  # `new Thing() {` is a value, not a member.
_ANNOTATION_VALUE = re.compile(r"\)[ \t]*default\b")
_COMPACT_CONSTRUCTOR = re.compile(r"[ \t]*(?:(?:public|protected|private)[ \t]+)?([A-Za-z_$][\w$]*)[ \t]*\{[ \t]*")


class _Header:
    """A container header: `group(1)` is its name, like a match object."""

    def __init__(self, name):
        self.name = name

    def group(self, _):
        return self.name


def _rust_impl(masked, number):
    """`impl X`, `impl<T> X<T>` or `impl Trait for X` names X, also over many lines; parsed without backtracking."""
    found = _RUST_IMPL.match(masked[number - 1])
    if not found:
        return None
    head = "\n".join([masked[number - 1][found.end():], *masked[number:number + _HEADER_LINES]])
    angles = others = start = 0
    for token in _RUST_TOKEN.finditer(head):
        text = token[0]
        if text in "<>":
            angles += 1 if text == "<" else -1
            if angles == 0 and not head[:head.find("<")].strip() and not start:
                start = token.end()  # The type parameters of the impl itself.
        elif text in "([":
            others += 1
        elif text in ")]":
            others -= 1
        elif text == "for" and angles == others == 0:
            start = token.end()
        elif text in ("{", ";", "where") and angles <= 0 and others <= 0:
            break
    name = _RUST_IMPL_NAME.match(head, start)
    return _Header(name.group(1)) if name else None


def _declared_member(text, reserved=_NOT_MEMBER):
    """The method a Java/TS class-body line declares, parsed token by token; None when it is not a declaration."""
    text = _ANNOTATION.sub(" ", text)
    paren = text.find("(")
    if paren < 0 or text.rstrip().endswith(";") and "{" not in text:
        return None
    head = text[:paren].rstrip()
    if head.endswith(">"):  # generic method: name<T>(
        cut = head.rfind("<")
        head = head[:cut].rstrip() if cut > 0 else head
    tokens = head.split()
    if not tokens or not _IDENT.fullmatch(tokens[-1]) or tokens[-1] in reserved or not _STATEMENT.isdisjoint(tokens):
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
    attributes: int | None = None  # where the attributes above `first` begin; a Python definition starts at its decorators

    @property
    def start(self):
        """The first line to show: the attributes of a function go with it."""
        return self.attributes or self.first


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


def _c_like_definition(suffix, text, owner, before=""):
    """(owner, leaf) declared by one masked line, else None. `before` is the line above it."""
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
    name = _declared_member(text, _NOT_JAVA_MEMBER if suffix == ".java" else _NOT_MEMBER)
    if suffix == ".java":
        if (compact := _COMPACT_CONSTRUCTOR.fullmatch(text)) and compact[1] == owner:
            return owner, owner
        if _ANNOTATION_VALUE.search(text):
            return None
        if name and name != owner and _ANNOTATION.sub(" ", text).partition("(")[0].strip() == name and not re.search(
                r"[\w$>\]][ \t]*$", _ANNOTATION.sub(" ", before)):
            return None  # An enum constant with a body: without a type, only the constructor is a method.
    return (owner, name) if name else None


def _brace_span(masked, pairs, start):
    """Locations of the body braces for a declaration at `start`; None for `;` first.

    The signature is looked for within _HEADER_LINES lines; the body end comes from the precomputed pairs.
    """
    number, column, last = start, 0, min(len(masked), start + _HEADER_LINES - 1)
    while number <= last:
        if (found := _HEADER_MARK.search(masked[number - 1], column)) is None:
            number, column = number + 1, 0
            continue
        if found[0] == ";":
            return None
        if (close := pairs.get((number, found.start()))) is None:
            return None
        if found[0] == "{":
            return (number, found.start()), close
        number, column = close[0], close[1] + 1
    return None


@lru_cache(maxsize=64)  # One question looks into the same file once for each function it follows.
def _c_like_definitions(path, suffix, source):
    masked = _masked(suffix, source)
    if masked is None:
        return ()
    if suffix in C_SUFFIXES:
        return tuple(Definition(path, f"{owner}.{leaf}" if owner else leaf, owner, leaf, *lines) for owner, leaf, *lines in c_definitions.find(masked))
    if suffix in other_definitions.SUFFIXES:
        return tuple(Definition(path, f"{owner}.{leaf}" if owner else leaf, owner, leaf, *lines)
                     for owner, leaf, *lines in other_definitions.find(suffix, masked))
    pairs, script = script_definitions.bracket_pairs(masked), suffix in SCRIPT_SUFFIXES
    opens = {close: opened for opened, close in pairs.items()}
    found, containers, number = [], [], 1
    while number <= len(masked):
        while containers and containers[-1][1] < number:  # (name, last line, whether it is an object literal)
            containers.pop()
        text = masked[number - 1]
        if len(text) > _MAX_LINE:
            number += 1
            continue
        owner = containers[-1][0] if containers else ""
        header = (_rust_impl(masked, number) if suffix == ".rs" else None) or (
            _TYPE_HEADER.search(text) if suffix != ".go" else None)
        declared = None if header else _c_like_definition(suffix, text, owner, masked[number - 2] if number > 1 else "")
        if script and containers and containers[-1][2] and not header and not declared and (member := _declared_member(text)):
            declared = owner, member  # `export default { close() { ... } }` has no name of its own.
        if declared and suffix != ".java":
            name_end = re.search(rf"(?<![\w$]){re.escape(declared[1])}(?=[ \t]*(?:[(<\[]|$))", text)
            span = script_definitions.body_span(masked, pairs, number, name_end.end(), suffix) if name_end else None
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
            start = other_definitions.first_line(suffix, masked, opens, number)
            found.append(Definition(path, name, declared_owner, leaf, number, signature_end, last, (left, right), start))
            number = last
        number += 1
    return tuple(found)


def definitions(path, source):
    """Functions and methods of one supported file, in source order; [] when the file cannot be read."""
    suffix = PurePosixPath(path).suffix.casefold()
    if suffix == ".py":
        return _python_definitions(path, source)
    if suffix == ".rb":
        return [Definition(path, f"{owner}.{leaf}" if owner else leaf, owner, leaf, *lines)
                for owner, leaf, *lines in ruby_definitions.find(_normalized(source).split("\n"))]
    return list(_c_like_definitions(path, suffix, source)) if suffix in _DEFINITION_SUFFIXES else []


def enclosing(found, line):
    """The innermost definition holding `line`, else None."""
    holding = [d for d in found if d.start <= line <= d.last]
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
# A namespace may come first: `leveldb::DBImpl::Get`, `Jekyll::Site.process`, `App\Models\User::save`.
_NAMESPACE = r"(?:(?:[A-Za-z_]\w*\\)+(?=[A-Za-z_]\w*::)|(?:[A-Za-z_$][\w$]*::)*)"
_QUALIFIED_MENTION = re.compile(rf"(?<![\w$.:/\\]){_NAMESPACE}" r"([A-Za-z_$][\w$]*)\s*(?:\.|::)\s*([A-Za-z_$][\w$]*)(?![\w$])"
                                r"(?!\s*(?:\.|::)\s*[A-Za-z_$])(?![/\\])")
# A colon before a space ends a phrase, as in `total_geral ou soma_geral: qual usar?`.
_PLAIN_MENTION = re.compile(r"(?<![\w$.:/\\])`?([A-Za-z_$][\w$]{2,})`?(?![\w$./\\]|:(?!\s|$))")
# Ruby names a predicate `empty?` and a method that changes its object `save!`.
_PREDICATE_MENTION = re.compile(r"(?<![\w$.:/\\])(?:`(?:([A-Za-z_]\w*)(?:\.|#|::))?([A-Za-z_]\w*[?!])(?:\(\))?`|(?:([A-Za-z_]\w*)(?:\.|#|::))?([A-Za-z_]\w*[?!])\(\))")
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
    predicates = list(_PREDICATE_MENTION.finditer(question))[:64]

    def in_predicate(position):
        return any(match.start() <= position < match.end() for match in predicates)

    for match in _QUALIFIED_MENTION.finditer(question):
        if "." + match.group(2).casefold() in suffixes or in_predicate(match.start()):
            continue
        found.append((match.start(), match.group(1), match.group(2), True))
        qualified_ends.append(match.end())
    found += [(match.start(), match[1] or match[3] or "", match[2] or match[4], False) for match in predicates]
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
        if not _code_like(word, quoted) or in_predicate(match.start()):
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


def as_written(question, names):
    """The names with the class that the question writes before them: `DBImpl.Get` for `Get` in `DBImpl::Get()`."""
    owners = {}
    for _, owner, leaf, _ in _mentions(question, _DEFINITION_SUFFIXES):
        if owner:
            owners.setdefault(leaf, set()).add(owner)
    return tuple(f"{next(iter(owners[name]))}.{name}" if len(owners.get(name, ())) == 1 else name for name in names)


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
