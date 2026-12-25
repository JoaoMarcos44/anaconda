"""Function forms of JavaScript and TypeScript beyond `function name()` and class methods.

`const sum = (a) => a + 1`, a member of an object, a class field that holds a function, `Shop.prototype.close = function`
and a function inside `memo(...)`. The text comes masked, without comments and string contents, so brackets are code.
"""
from __future__ import annotations


from . import lazy_re as re
from .languages import SCRIPT_SUFFIXES

_NAME = r"[A-Za-z_$][\w$]*"
_WRAPPERS = r"(?:(?:React\.)?(?:memo|forwardRef|useCallback|observer|debounce|throttle|asyncHandler|catchAsync)(?:<[^<>()]*>)?\([ \t]*){0,2}"
_TYPED = r"(?::(?:[^=]|=>)*+)?"
_ASSIGNED = re.compile(rf"[ \t]*(?:export[ \t]+)?(?:const|let|var)[ \t]+(?P<leaf>{_NAME})[ \t]*{_TYPED}=(?![=>])[ \t]*{_WRAPPERS}")
_ATTACHED = re.compile(rf"[ \t]*(?:(?:module\.)?exports|(?:{_NAME}\.)*?(?P<owner>{_NAME})(?:\.prototype)?)\.(?P<leaf>{_NAME})[ \t]*=(?![=>])[ \t]*{_WRAPPERS}")
_PROPERTY = re.compile(rf"[ \t]*(?P<leaf>{_NAME})[ \t]*:[ \t]*{_WRAPPERS}")
_FIELD = re.compile(rf"[ \t]*(?:(?:public|private|protected|static|readonly|override)[ \t]+)*#?(?P<leaf>{_NAME})[ \t]*{_TYPED}"
                    rf"=(?![=>])[ \t]*{_WRAPPERS}")
_MEMBER = re.compile(r"[ \t]*(?:(?:public|private|protected|static|override|async|get|set)[ \t]+)*(?:async[ \t]*)?\*?[ \t]*#?"
                     rf"(?P<leaf>{_NAME})(?=[ \t]*[<(])")
_NOT_MEMBER = {"if", "for", "while", "switch", "return", "new", "super", "this", "function", "await", "yield", "typeof"}
_OBJECT = re.compile(rf"[ \t]*(?:(?:export[ \t]+)?(?:const|let|var)[ \t]+(?P<name>{_NAME})[ \t]*(?::[^={{]*)?=|export[ \t]+default\b|"
                     r"(?:module\.)?exports[ \t]*=)[ \t]*(?:[\w$.]+\([ \t]*)?\{[ \t]*$")
_START = re.compile(rf"(?:async\b[ \t]*)?(?:(?P<function>function\b)|(?:<[^<>()]*>[ \t]*)?(?P<paren>\()|(?P<single>{_NAME})(?=[ \t]*=>))")
_ARROW = re.compile(r"[ \t]*(?::[^=]*)?=>[ \t]*")
_GOES_ON = re.compile(r"(?:=>|&&|\|\||\?\?|[-+*/%?:=<|&^.])[ \t]?$")  # More blanks at the end are a string that the mask left.
_CONTINUES = re.compile(r"[ \t]*(?:\?|:|&&|\|\||[-+*/%.|&^]|=[^>]|(?:else|catch|finally|instanceof|in|as|is|and|or)\b)")
_FUNCTION_NAME = re.compile(rf"function\b[ \t]*\*?[ \t]*(?:{_NAME})?")
_IN_TYPE = re.compile(r"(?:^|[:|&,<=([?]|=>|\b(?:is|extends|keyof|readonly|typeof))[ \t]*$")
_IN_GO_TYPE = re.compile(r"\b(?:struct|interface)[ \t]*$")
_NO_TYPE = re.compile(r"(?!)")
_NEXT_DECLARATION = re.compile(r"[ \t]*(?:export|import|function|async|const|let|var|class|interface|type|enum|declare|abstract|public|private|"
                               r"protected|static)\b")
_MAX_SIGNATURE = 120  # lines
_CLOSERS = {")": "(", "]": "[", "}": "{"}
_MAX_EXPRESSION = 200  # lines
_MAX_COMMENT = 60  # lines


def bracket_pairs(masked):
    """One pass: (line, column) of each opening bracket -> (line, column) of the one that closes it."""
    pairs, stacks = {}, {"(": [], "[": [], "{": []}
    for number, line in enumerate(masked, 1):
        for column, char in enumerate(line):
            if char in stacks:
                stacks[char].append((number, column))
            elif char in _CLOSERS and stacks[_CLOSERS[char]]:
                pairs[stacks[_CLOSERS[char]].pop()] = (number, column)
    return pairs


def object_header(masked, pairs, number):
    """(name or "", last line) of the object that this line opens, or None."""
    text = masked[number - 1]
    if (found := _OBJECT.match(text)) is None or (close := pairs.get((number, text.rindex("{")))) is None:
        return None
    return found["name"] or "", close[0]


def _next_code(masked, line, column):
    """The next (line, column) that is not blank, a few lines ahead at most. Comments are blank."""
    for number in range(line, min(len(masked), line + _MAX_COMMENT) + 1):
        text = masked[number - 1]
        while column < len(text) and text[column].isspace():
            column += 1
        if column < len(text):
            return number, column
        column = 0
    return None


def _expression_end(masked, pairs, line, column):
    """(line, column after the last character) of the expression that starts here, or None when a bracket stays open."""
    last = min(len(masked), line + _MAX_EXPRESSION)
    while line <= last:
        text = masked[line - 1]
        while column < len(text):
            char = text[column]
            if char in "([{":
                if (close := pairs.get((line, column))) is None:
                    return None
                line, column = close[0], close[1] + 1
                text = masked[line - 1]
                continue
            if char in ")]};,":
                return line, column
            column += 1
        # A line left with nothing is a comment. One left with blanks is a string, which only an operator above it needs.
        following = next((n for n in range(line + 1, min(len(masked), line + _MAX_COMMENT) + 1) if masked[n - 1]), None)
        if following is None or not (_GOES_ON.search(text) or _CONTINUES.match(masked[following - 1])):
            return line, len(text)
        line, column = following, 0
    return last, len(masked[last - 1])  # Long expressions are cut, so the next declaration starts after this one.


def body_span(masked, pairs, line, column, suffix=".ts"):
    """((line, column) of the `{` of the body, of its `}`) for the function whose name ends here, or None without a body.

    The type parameters and the return type can hold braces too: `f<T extends {}>(a: T): { ok: boolean } {` and
    `func names() map[string]struct{} {`.
    """
    script, in_type = suffix in SCRIPT_SUFFIXES, {".go": _IN_GO_TYPE, ".rs": _NO_TYPE}.get(suffix, _IN_TYPE)
    brackets = {".go": "<>", ".rs": ""}.get(suffix, "")  # `<-chan` opens nothing in Go.
    angles, parameters, previous, limit = 0, False, "", min(len(masked), line + _MAX_SIGNATURE)
    while line <= limit:
        text, blank = masked[line - 1], 0
        if script and parameters and column == 0 and _NEXT_DECLARATION.match(text):
            return None  # An overload without a semicolon.
        while column < len(text):
            char = text[column]
            if char.isspace():
                blank += 1
            else:
                previous += "x" if blank > 2 and column > blank else ""  # The mask left a string type blank.
                blank = 0
            if char in "([{":
                if (close := pairs.get((line, column))) is None:
                    return None
                if char == "{" and parameters and angles <= 0 and not in_type.search(previous):
                    return (line, column), close
                if char == "{" and not parameters and angles <= 0:
                    return None
                parameters = parameters or char == "(" and angles <= 0
                line, column, previous = close[0], close[1] + 1, ")"
                text = masked[line - 1]
                continue
            if char == ";" or char in ")]}":
                return None
            if char in brackets:
                pass
            elif char == "<":
                angles += 1
            elif char == ">" and not previous.endswith(("=", "-")):
                angles -= 1
            if not char.isspace():
                previous = (previous + char)[-12:]
            elif previous[-1:].isalnum():
                previous += " "
            column += 1
        line, column = line + 1, 0
    return None


def _function(masked, pairs, line, column):
    """((signature line, column), (last line, column)) of the function expression that starts here, or None."""
    text = masked[line - 1]
    if (start := _START.match(text, column)) is None:
        return None
    if start["function"]:
        return body_span(masked, pairs, line, _FUNCTION_NAME.match(text, start.start("function")).end())
    if start["paren"]:
        if (close := pairs.get((line, start.start("paren")))) is None:
            return None
        line, column = close[0], close[1] + 1
    else:
        column = start.end()
    if (arrow := _ARROW.match(masked[line - 1], column)) is None:
        return None
    text, left = masked[line - 1], masked[line - 1].index("=>", column) + 1
    if arrow.end() == len(text) > left + 2:
        return (line, left), (line, len(text))  # The mask left a string or a template blank.
    if (body := _next_code(masked, line, arrow.end())) is None:
        return None
    if masked[body[0] - 1][body[1]] == "{":
        close = pairs.get(body)
        return (body, close) if close else None
    end = _expression_end(masked, pairs, *body)
    return ((line, left), end) if end else None


def find(masked, pairs, number, container):
    """(owner, leaf, span) of the function that this line declares, or None.

    `container` is None at the top of the file, or (name, whether it is an object literal).
    """
    text = masked[number - 1]
    if container is None:
        found = _ASSIGNED.match(text) or _ATTACHED.match(text)
        owner = found.groupdict().get("owner") or "" if found else ""
    else:
        owner, literal = container
        found = (_PROPERTY if literal else _FIELD).match(text)
        if found is None and (member := _MEMBER.match(text)) and member["leaf"] not in _NOT_MEMBER and not text.lstrip().startswith("catch "):
            span = body_span(masked, pairs, number, member.end())
            return (owner, member["leaf"], span) if span else None
    if found is None or (start := _next_code(masked, number, found.end())) is None:
        return None
    span = _function(masked, pairs, *start)
    return (owner, found["leaf"], span) if span else None
