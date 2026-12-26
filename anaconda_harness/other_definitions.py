"""Functions and methods of C#, PHP, Kotlin, Swift and Dart, found in the masked text of a file.

Each declaration ends in a body in braces or, in C#, Kotlin and Dart, in one expression. A signature without a body defines nothing.
"""
from __future__ import annotations


from . import lazy_re as re
from .languages import C_SUFFIXES
from .script_definitions import _CONTINUES, _expression_end, _next_code, bracket_pairs

SUFFIXES = frozenset({".cs", ".php", ".kt", ".kts", ".swift", ".dart"})
# A question about a function of these files sends the definition alone, without its dependencies.
ALONE_SUFFIXES = frozenset({*SUFFIXES, *C_SUFFIXES, ".rb"})
_MAX_LINE = 2000
_MAX_SIGNATURE = 120  # lines without brackets, and bracketed parts
_MAX_STATEMENT = 400  # lines
_NAME = r"[^\W\d]\w*"
_MARK, _TYPE_MARK, _STATEMENT_MARK = (re.compile(text) for text in (r"[(\[{;}=)\]]", r"[(\[{;}]", r"[(\[{;})\]]"))

# `[Authorize]` in C#, `#[inline]` in Rust and PHP. The other languages write `@Transactional`.
_BRACKETED = {".cs": "", ".php": "#", ".rs": "#"}
_ANNOTATION_NAME = re.compile(r"@(?!file:)(?:\w+:)?[\w.$]+$")
_CS_TYPE = re.compile(rf"[ \t]*(?:(?:{_NAME})[ \t]+)*?(?:class|struct|interface|enum|record(?:[ \t]+(?:class|struct))?)[ \t]+(?P<name>{_NAME})")
_CS_ATTRIBUTES = re.compile(r"[ \t]*\[[^\[\]]*(?:\[[^\[\]]*\][^\[\]]*)*\]")
_CS_CALL = re.compile(rf"(?P<name>{_NAME})[ \t]*(?:<[^()<>]*(?:<[^()<>]*(?:<[^()<>]*>[^()<>]*)*>[^()<>]*)*>)?[ \t]*\(")
_CS_BEFORE = re.compile(r"[\w\s<>\[\],.?()*&:@]*")
_CS_KEYWORDS = frozenset("if for foreach while switch catch return throw using lock fixed sizeof typeof nameof default base this new await".split())
_CS_RESERVED = frozenset("when "
                         "checked unchecked override virtual sealed abstract extern unsafe required file public private protected internal static readonly partial ref out in params operator where is as "
                         "and or not stackalloc else do yield get set init delegate event".split())
_CS_STATEMENT = frozenset("return throw await else case yield delegate operator event goto var in is as when select from where".split())

_PHP_TYPE = re.compile(rf"[ \t]*(?:(?:abstract|final|readonly)[ \t]+)*(?:class|interface|trait|enum)[ \t]+(?P<name>{_NAME})", re.IGNORECASE)
_PHP_FUNCTION = re.compile(rf"[ \t]*(?:(?:public|private|protected|static|final|abstract)[ \t]+)*function[ \t]+&?[ \t]*(?P<name>{_NAME})[ \t]*(?=\()",
                           re.IGNORECASE)

_SWIFT_TYPE = re.compile(rf"[ \t]*(?:(?:{_NAME})(?:\([^()]*\))?[ \t]+)*?(?:class|struct|enum|extension|protocol|actor)[ \t]+(?!(?:func|var|let|subscript|init)\b)(?:{_NAME}\.)*(?P<name>{_NAME})\b(?![ \t]*[(=])")
_SWIFT_FUNCTION = re.compile(rf"[ \t]*(?:(?:{_NAME})(?:\([^()]*\))?[ \t]+)*?(?:func[ \t]+(?:(?P<name>{_NAME})|`(?P<quoted>[^`]+)`|(?P<operator>[^\w\s(<]+(?:<(?=[ \t]*\())?))|(?P<init>init|subscript)[?!]?)"
                             r"(?=[ \t]*[(<])")

_KT_ANNOTATION = re.compile(r"@(?:\w+:)?[\w.]+(?:\([^()]*\))?")
_KT_TYPE = re.compile(rf"[ \t]*(?:(?:{_NAME})[ \t]+)*?(?:class|interface|object)[ \t]+(?P<name>{_NAME}|`[^`]+`)")
_KT_FUNCTION = re.compile(rf"[ \t]*(?:(?:{_NAME})[ \t]+)*?fun[ \t]+(?P<rest>.*)")
_KT_NAME = re.compile(rf"(?:[^()`]*\.)?[ \t]*(?:(?P<name>{_NAME})|`(?P<quoted>[^`]+)`)[ \t]*(?=\()")
_KT_GOES_ON = re.compile(r"[ \t]*(?:where\b|[:={(,<]|->|async\b|throws\b|rethrows\b)")
_KT_CONSTRUCTOR = re.compile(r"[ \t]*(?:(?:@[\w.]+|public|private|protected|internal)[ \t]+)*constructor\b")
_KT_OPEN = re.compile(r"[:,=<]\s*$|->\s*$|\bwhere\s*$")


_DART_NAME = r"(?!\d)[\w$]+"
_DART_TYPE = re.compile(rf"[ \t]*(?:(?:abstract|base|final|interface|sealed|mixin)[ \t]+)*(?:class|mixin|enum|extension(?:[ \t]+type(?:[ \t]+const)?)?)[ \t]+(?!on\b)(?P<name>{_DART_NAME})")
_DART_GETTER = re.compile(rf"[\w$<>\[\](){{}},.? \t]*\bget[ \t]+(?P<name>{_DART_NAME})[ \t]*(?==>|\{{|async\b|sync\b|$)")
_DART_CALL = re.compile(_CS_CALL.pattern.replace(_NAME, _DART_NAME, 1))
_DART_BEFORE = re.compile(r"[\w$\s<>\[\],.?()*&@]*")
_DART_OPERATOR = re.compile(r"[\w$<>\[\],.? \t]*\boperator[ \t]*(?P<name>==|\[\]=?|<=|>=|<<|>>>?|~/|[-+*/%~<>&|^])[ \t]*(?=\()")
_DART_KEYWORDS = frozenset("if for while switch catch return throw assert super this new await do else case yield rethrow".split())
_DART_ASYNC = re.compile(r"[ \t]*(?:a?sync\b[ \t]*\*?)?[ \t]*")
_DART_LITERAL = re.compile(r"[=?:,(|&>][ \t]*$")
_DART_SWITCH = re.compile(r"\bswitch[ \t]*$")
_DART_RECORD = re.compile(r"\([^()]*\)")  # `({int age, String name}) read() {`


def _dart_body(masked, pairs, line, column):
    """((line, column) before the body, (last line, column after it)) after the parameters, or None without a body."""
    if (start := _next_code(masked, line, column)) is None:
        return None
    line, column = start
    column = _DART_ASYNC.match(masked[line - 1], column).end()
    if (start := _next_code(masked, line, column)) is None:
        return None
    line, column = start
    text = masked[line - 1]
    if text.startswith("=>", column):
        end = _statement_end(masked, pairs, line, column + 2)
        return ((line, column + 1), end) if end else None
    if text[column] == "{":
        return ((line, column), pairs[line, column]) if (line, column) in pairs else None
    if text[column] != ":":
        return None
    # The initializers of a constructor: `Loja(this.nome) : itens = {}, super(key: key) { ... }`.
    for _ in range(_MAX_SIGNATURE):
        if line > len(masked):
            return None
        if (mark := _MARK.search(masked[line - 1], column)) is None:
            line, column = line + 1, 0
            continue
        if mark[0] == "=":
            column = mark.end()
            continue
        close = pairs.get((line, mark.start())) if mark[0] in "([{" else None
        if close is None:
            return None
        before = masked[line - 1][:mark.start()]
        if mark[0] == "{" and not _DART_LITERAL.search(before if before.strip() or line == 1 else masked[line - 2].rstrip()):
            return (line, mark.start()), close
        line, column = close[0], close[1] + 1
        if mark[0] == "(" and _DART_SWITCH.search(before) and (cases := _next_code(masked, line, column)) and cases in pairs:
            line, column = pairs[cases][0], pairs[cases][1] + 1  # `size = switch (kind) { ... }`
    return None


def _dart_declared(masked, pairs, number, text, owner):
    """(name, span) of the function, getter, operator or constructor that this line of Dart declares, or None."""
    if found := _DART_GETTER.match(text):
        span = _dart_body(masked, pairs, number, found.end())
        return (found["name"], span) if span else None
    if found := _DART_OPERATOR.match(text):
        name, column = found["name"], found.end()
    else:
        for call in _DART_CALL.finditer(text):
            name, head, column = call["name"], text[:call.start()], call.end() - 1
            if name == "Function":  # `void Function(int) handler() {`
                continue
            words = re.findall(r"[\w$]+", head)
            if (name in _DART_KEYWORDS or not _DART_BEFORE.fullmatch(_DART_RECORD.sub("", _DART_RECORD.sub("", head))) or not _CS_STATEMENT.difference({"operator", "var"}).isdisjoint(words) or words[-1:] == ["new"]
                    or head.rstrip().endswith(".") and (not owner or words[-1:] != [owner])):  # `Loja.vazia()` is a constructor of Loja
                return None
            break
        else:
            return None
    if (close := pairs.get((number, column))) is None:
        return None
    span = _dart_body(masked, pairs, close[0], close[1] + 1)
    return (name, span) if span else None


def _statement_end(masked, pairs, line, column):
    """(line, column) of the `;` that ends a C# expression, or None."""
    last = min(len(masked), line + _MAX_STATEMENT)
    while line <= last:
        if (mark := _STATEMENT_MARK.search(masked[line - 1], column)) is None:
            line, column = line + 1, 0
        elif mark[0] == ";":
            return line, mark.start()
        elif (close := pairs.get((line, mark.start()))) is None:
            return None
        else:
            line, column = close[0], close[1] + 1
    return last, len(masked[last - 1])  # Cut, so the next declaration starts after this one.


def _signature(masked, pairs, line, column, *, expression, line_ends):
    """((line, column) before the body, (last line, column after it)) from the parameters on, or None without a body."""
    parameters = False
    for _ in range(_MAX_SIGNATURE):
        if line > len(masked):
            return None
        text = masked[line - 1]
        if (mark := _MARK.search(text, column)) is None:
            if line_ends and (column or text.strip()) and not _KT_OPEN.search(text[column:]):
                following = _next_code(masked, line + 1, 0) if line < len(masked) else None
                if following is None or not _KT_GOES_ON.match(masked[following[0] - 1]):
                    return None
            line, column = line + 1, 0
            continue
        char, place = mark[0], (line, mark.start())
        if char in ";})]":
            return None
        if char == "=" and text.startswith("==", place[1]):  # `where A.Index == Int`
            column = place[1] + 2
            continue
        if char == "=":
            arrow = text.startswith("=>", place[1])
            if not parameters or expression != ("=>" if arrow else "="):
                column = place[1] + (2 if arrow else 1)
                if parameters:
                    return None
                continue
            left = place[1] + len(expression)
            if expression == "=>":
                end = _statement_end(masked, pairs, line, left)
                return ((line, left - 1), end) if end else None
            start = _next_code(masked, line, left)
            # The mask leaves a string blank, on this line or below. A comment leaves nothing.
            literal = next((n for n in range((start or (len(masked) + 1,))[0] - 1, line, -1) if masked[n - 1]),
                           line if len(text) > left + 1 else None)
            if literal and not text[left:].strip() and (start is None or not _CONTINUES.match(masked[start[0] - 1])):
                return (line, left - 1), (literal, len(masked[literal - 1]))
            if start is None:
                return None
            end = _expression_end(masked, pairs, *start)
            return ((line, left - 1), end) if end else None
        if (close := pairs.get(place)) is None:
            return None
        if char == "{":
            return (place, close) if parameters else None
        parameters = parameters or char == "("
        line, column = close[0], close[1] + 1
    return None


def _container(suffix, masked, pairs, number, text):
    """(name, last line) of the type whose body starts here, or None."""
    pattern = {".cs": _CS_TYPE, ".php": _PHP_TYPE, ".swift": _SWIFT_TYPE, ".dart": _DART_TYPE}.get(suffix, _KT_TYPE)
    if (found := pattern.match(text)) is None or suffix == ".php" and found["name"].casefold() in ("extends", "implements"):
        return None
    line, column = number, found.end()
    for _ in range(_MAX_SIGNATURE):
        if line > len(masked):
            return None
        current = masked[line - 1]
        mark = _TYPE_MARK.search(current, column)
        if mark is None:
            if suffix in (".kt", ".kts") and (column or current.strip()) and not _KT_OPEN.search(current[column:]):
                following = _next_code(masked, line + 1, 0) if line < len(masked) else None
                if following and masked[following[0] - 1].lstrip().startswith("@"):  # `class A\n  @Inject\n  constructor(...)`
                    after = _KT_CONSTRUCTOR.search(masked[following[0] - 1]) and following or _next_code(masked, following[0] + 1, 0)
                    following = after if after and _KT_CONSTRUCTOR.search(masked[after[0] - 1]) else None
                elif following and not _KT_GOES_ON.match(masked[following[0] - 1]) and not _KT_CONSTRUCTOR.match(masked[following[0] - 1]):
                    following = None
                if following is None:
                    return None
            line, column = line + 1, 0
            continue
        if mark[0] in ";}" or (close := pairs.get((line, mark.start()))) is None:
            return None
        if mark[0] == "{":
            return found["name"].strip("`"), close[0]
        line, column = close[0], close[1] + 1
    return None


def _cs_name(text, owner, before):
    """(name, the column of what follows it) of the method that a line of a C# type declares, or None."""
    for call in _CS_CALL.finditer(text):
        name, head = call["name"], text[:call.start()]
        if name in _CS_KEYWORDS or head.lstrip().startswith("["):  # an attribute over many lines
            return None
        if name in _CS_RESERVED:
            continue
        words = re.findall(r"\w+", head)
        if not _CS_BEFORE.fullmatch(head) or not _CS_STATEMENT.isdisjoint(words) or words[-1:] == ["new"]:
            return None
        if head.rstrip().endswith("."):  # `void IShop.Close()` implements an interface; `shop.Close()` calls it.
            if len(head.split()) < 2:
                return None
        elif owner is None and not head.strip():
            return None  # In a file with statements at the top, a call looks like a declaration without a type.
        elif not head.strip() and name != owner and not re.search(r"[\w>\]?)][ \t]*$", before):
            return None
        return name, call.start() + len(name)
    return None


def _declared(suffix, masked, pairs, number, text, owner):
    """(name, span) of the function that this line declares, or None."""
    if suffix == ".php":
        found = _PHP_FUNCTION.match(text)
        span = found and _signature(masked, pairs, number, found.end(), expression="", line_ends=False)
        return (found["name"], span) if span else None
    if suffix == ".dart":
        return _dart_declared(masked, pairs, number, text, owner)
    if suffix == ".cs":
        named = _cs_name(text, owner, masked[number - 2] if number > 1 else "")
        if named is None:
            return None
        column = text.index("(", named[1])
        span = _signature(masked, pairs, number, column, expression="=>", line_ends=False)
        return (named[0], span) if span else None
    if suffix == ".swift":
        found = _SWIFT_FUNCTION.match(text)
        span = found and _signature(masked, pairs, number, found.end(), expression="", line_ends=True)
        return (found["name"] or found["quoted"] or found["operator"] or found["init"], span) if span else None
    if (found := _KT_FUNCTION.match(text)) is None:
        return None
    start = found.start("rest")
    if text.startswith("<", start):  # `fun <T> List<T>.first()`
        depth = 0
        for start in range(start, len(text)):
            depth += (text[start] == "<") - (text[start] == ">" and text[start - 1] != "-")
            if depth == 0:
                break
        start += 1
    if (name := _KT_NAME.match(text, start)) is None:
        return None
    span = _signature(masked, pairs, number, name.end(), expression="=", line_ends=True)
    return (name["name"] or name["quoted"], span) if span else None


def _annotation_line(suffix, masked, opens, line):
    """The first line of the attributes or annotations that alone fill `line` up to its end, or None."""
    text = masked[line - 1].rstrip()
    while text:
        if text[-1] in ")]" and (place := opens.get((line, len(text) - 1))):
            bracket, line = text[-1], place[0]
            inside, text = masked[line - 1][place[1] + 1:].lstrip(), masked[line - 1][:place[1]].rstrip()
        else:
            bracket = ""
        if (mark := _BRACKETED.get(suffix)) is not None:
            if bracket != "]" or inside.startswith(("assembly:", "module:")) or not text.endswith(mark):
                return None
            text = text.removesuffix(mark).rstrip()
        elif bracket == "]" or (named := _ANNOTATION_NAME.search(text)) is None:
            return None
        else:
            text = text[:named.start()].rstrip()
    return line


def first_line(suffix, masked, opens, number):
    """Where the attributes above a declaration start, or its own line. They can decide who may call it.

    `[Authorize]` and `@Throws` apply to the next declaration even across comments and blank lines. `opens` maps each
    closing bracket to the one that it closes.
    """
    first = line = number
    while line > max(1, number - _MAX_SIGNATURE):
        line -= 1
        if masked[line - 1].strip():
            if (start := _annotation_line(suffix, masked, opens, line)) is None:
                break
            first = line = start
    return first


def find(suffix, masked):
    """[(owner, name, line, line of the body, last line, columns of the body, first line of its attributes)] in source order."""
    masked = [text.replace("\xa0", " ").replace("\ufeff", " ") for text in masked]
    pairs, found, containers, number = bracket_pairs(masked), [], [], 1
    opens = {close: opened for opened, close in pairs.items()}
    while number <= len(masked):
        while containers and containers[-1][1] < number:
            containers.pop()
        text = masked[number - 1]
        if len(text) > _MAX_LINE:
            number += 1
            continue
        if suffix == ".cs":
            while attribute := _CS_ATTRIBUTES.match(text):
                text = " " * attribute.end() + text[attribute.end():]
                if not text.strip():
                    break
        elif suffix != ".php":
            head, quote, rest = text.partition("`")
            text = _KT_ANNOTATION.sub(lambda match: " " * len(match[0]), head) + quote + rest
        if opened := _container(suffix, masked, pairs, number, text):
            containers.append(opened)
        elif declared := _declared(suffix, masked, pairs, number, text, containers[-1][0] if containers else None):
            name, ((line, left), (last, right)) = declared
            start = first_line(suffix, masked, opens, number)
            found.append((containers[-1][0] if containers else "", name, number, line, last, (left, right), start))
            number = last
        number += 1
    return found
