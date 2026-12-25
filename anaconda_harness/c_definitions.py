"""Functions of C and C++, found in the masked text of a file.

A signature may take many lines, so the search goes from one statement to the next. The words between a `;` or a brace
and the `{` that follows say whether the braces hold a namespace, a type, a function or something else. Each statement is
read once, token by token.
"""
from __future__ import annotations

from bisect import bisect_right

from . import lazy_re as re

_TOKEN = re.compile(r"[A-Za-z_]\w*|::|->|\S")
_BRACKET = re.compile(r"[(){}\[\]]")
_MARK = re.compile(r"[({\[;}]")
_WORD = re.compile(r"[A-Za-z_]\w*")
_TYPES = {"class", "struct", "union"}
_ACCESS = {"public", "private", "protected", "signals", "slots", "Q_SIGNALS", "Q_SLOTS"}
# A parenthesis after one of these does not open the parameters of a function with that name.
_NOT_NAMES = frozenset("if for while switch return sizeof alignas alignof decltype noexcept throw catch defined static_assert else do new "
                       "delete requires explicit typeof __typeof__ __attribute__ __declspec asm __asm__ and or not co_await co_return".split())
_CATCH = re.compile(r"\s*+catch\s*+\(")
_MAX_TOKENS = 1_500


class _Text:
    def __init__(self, masked):
        self.text = "\n".join(masked)
        self.starts = [0]
        for line in masked:
            self.starts.append(self.starts[-1] + len(line) + 1)
        self.pairs, stacks, opener = {}, {"(": [], "{": [], "[": []}, {")": "(", "}": "{", "]": "["}
        for match in _BRACKET.finditer(self.text):
            char = match[0]
            if char in stacks:
                stacks[char].append(match.start())
            elif stacks[opener[char]]:
                self.pairs[stacks[opener[char]].pop()] = match.start()

    def place(self, offset):
        """(line, column) of a position in the text."""
        line = bisect_right(self.starts, offset)
        return line, offset - self.starts[line - 1]

    def tokens(self, start, end):
        """[(token, position)] of a statement. A bracketed part is one token, `(` or `[`."""
        found, position = [], start
        while (match := _TOKEN.search(self.text, position, end)) is not None and len(found) < _MAX_TOKENS:
            position = match.end()
            if match[0] in "([{":
                close = self.pairs.get(match.start())
                if close is None or close >= end:
                    return []
                position = close + 1
            found.append((match[0], match.start()))
        return found if match is None else []


def _angles(tokens, index):
    """The index after the `<...>` that starts here, or None when it is a comparison."""
    depth = 0
    for position in range(index, len(tokens)):
        token = tokens[position][0]
        depth += (token == "<") - (token == ">")
        if depth == 0:
            return position + 1
    return None


def _without_prefix(tokens):
    """The statement without access labels and `template <...>`."""
    index = 0
    while index < len(tokens):
        if tokens[index][0] in _ACCESS and index + 1 < len(tokens) and tokens[index + 1][0] == ":":
            index += 2
        elif tokens[index][0] in _ACCESS and index + 2 < len(tokens) and tokens[index + 2][0] == ":":
            index += 3
        elif tokens[index][0] == "template" and index + 1 < len(tokens) and tokens[index + 1][0] == "<":
            if (after := _angles(tokens, index + 1)) is None:
                break
            index = after
        else:
            break
    return tokens[index:]


def _space(words):
    """Whether the braces hold declarations of the same level: a namespace or `extern "C"`."""
    return "namespace" in words[:3] or words == ["extern"]


def _type_name(tokens):
    """The name of the class, struct or union whose body follows, or None."""
    words = [token for token, _ in tokens]
    opening = next((index for index, word in enumerate(words) if word in _TYPES), None)
    if opening is None or "enum" in words[:opening] or "=" in words:
        return None
    if any(word == "(" and words[index - 1] not in {"alignas", "__attribute__", "__declspec"} and not words[index - 1].isupper()
           for index, word in enumerate(words[:opening + 1]) if index):
        return None  # `struct point make(int x) {` returns a struct.
    name, index = None, opening + 1
    while index < len(words):
        word = words[index]
        if word == "(" or word == "[":
            if name is not None and not name.isupper() and words[index - 1] != "alignas":
                return None  # the parameters of a function
        elif word == ":":
            break
        elif word == "<":
            if (after := _angles(tokens, index)) is None:
                return None
            index = after
            continue
        elif word in {"*", "&", ";", ","}:
            return None
        elif _WORD.fullmatch(word) and word not in {"final", "alignas", "__attribute__", "__declspec"}:
            name = word
        index += 1
    return name


def _function_name(tokens):
    """(owner, name) of the function whose body follows, or None."""
    words = [token for token, _ in tokens]
    index = 0
    while index < len(words):
        word = words[index]
        if word == "operator":
            index += 1
            symbol = ""
            while index < len(words) and (words[index] != "(" or not symbol and index + 1 < len(words) and words[index + 1] == "("):
                symbol += "()" if words[index] == "(" else "[]" if words[index] == "[" else words[index]
                index += 1
            return (_owner(words, words.index("operator")), "operator" + symbol) if index < len(words) else None
        if word == "=":
            return None  # an initializer or a lambda
        if word == "(" and index:
            before = words[index - 1]
            at = index - 1
            if before == ">":  # the arguments of a specialization: `get<int>(`
                depth = 0
                while at >= 0:
                    depth += (words[at] == ">") - (words[at] == "<")
                    if depth == 0:
                        break
                    at -= 1
                at -= 1
                before = words[at] if at >= 0 else ""
            if _WORD.fullmatch(before) and before not in _NOT_NAMES:
                after = words[index + 1] if index + 1 < len(words) else ""
                if after == "(" or _WORD.fullmatch(after) and _parameters_follow(words, index + 1):
                    index += 1  # A macro comes first: `DECL(int) f(void) {`.
                    continue
                name = ("~" if at and words[at - 1] == "~" else "") + before
                return _owner(words, at - 1 if name[0] == "~" else at), name
        index += 1
    return None


def _parameters_follow(words, index):
    """Whether another name with parameters comes later, before anything that ends a signature."""
    while index < len(words):
        word = words[index]
        if word in {"const", "noexcept", "override", "final", "throw", "requires", "try", "volatile", "mutable", "__attribute__"} or word in {":", "->"}:
            return False
        if word == "(":
            return _WORD.fullmatch(words[index - 1]) is not None and not words[index - 1].isupper()
        index += 1
    return False


def _owner(words, at):
    """`Shop` in `Shop::close` and `Shop<T>::close`, for the name at this index."""
    if at < 2 or words[at - 1] != "::":
        return ""
    at -= 2
    if words[at] == ">":
        depth = 0
        while at >= 0:
            depth += (words[at] == ">") - (words[at] == "<")
            at -= 1
            if depth == 0:
                break
    return words[at] if at >= 0 and _WORD.fullmatch(words[at]) else ""


def find(masked):
    """[(owner, name, first line, line of the body, last line, columns of the body)] in source order."""
    source = _Text(masked)
    text, pairs, found = source.text, source.pairs, []
    containers = [("", len(text) + 1)]  # (type name or "", where it ends)
    position = start = 0
    while (mark := _MARK.search(text, position)) is not None:
        offset = mark.start()
        while len(containers) > 1 and offset >= containers[-1][1]:
            containers.pop()
        close = pairs.get(offset)
        if mark[0] in ";}" or close is None:
            position = start = offset + 1
            continue
        if mark[0] != "{":
            position = close + 1
            continue
        tokens = _without_prefix(source.tokens(start, offset))
        words = [token for token, _ in tokens]
        if _space(words):
            containers.append((containers[-1][0], close))
            position = start = offset + 1
        elif name := _type_name(tokens):
            containers.append((name, close))
            position = start = offset + 1
        elif tokens and (named := _function_name(tokens)):
            offset, close = _after_initializers(source, offset, tokens)
            while "try" in words and (handler := _CATCH.match(text, close + 1)):  # `int f() try { ... } catch (...) { ... }`
                brace = pairs.get(handler.end() - 1, len(text)) + 1
                brace += len(text[brace:brace + 80]) - len(text[brace:brace + 80].lstrip())
                if text[brace:brace + 1] != "{" or brace not in pairs:
                    break
                close = pairs[brace]
            (line, left), (last, right) = source.place(offset), source.place(close)
            found.append((named[0] or containers[-1][0], named[1], source.place(tokens[0][1])[0], line, last, (left, right)))
            position = start = close + 1
        else:
            position = close + 1
            if not words or words[-1] not in {"=", ",", "("}:
                start = close + 1
    return found


def _after_initializers(source, offset, tokens):
    """The body braces: in `Shop() : a{1}, b{2} { ... }` they come after the braces of the initializers."""
    words = [token for token, _ in tokens]
    if ":" not in words or not _WORD.fullmatch(words[-1]) and words[-1] != ">" or words[-1] in {"const", "noexcept", "override", "final"}:
        return offset, source.pairs[offset]
    position = offset
    while (close := source.pairs.get(position)) is not None:
        following = _TOKEN.search(source.text, close + 1)
        if following is None:
            break
        if following[0] == "{":
            return following.start(), source.pairs.get(following.start(), source.pairs[offset])
        if following[0] != ",":
            break
        brace = _MARK.search(source.text, following.end())
        while brace and brace[0] == "(" and (inner := source.pairs.get(brace.start())) is not None:
            after = _TOKEN.search(source.text, inner + 1)
            if after and after[0] == "{":
                return after.start(), source.pairs.get(after.start(), source.pairs[offset])
            brace = _MARK.search(source.text, inner + 1)
        if not brace or brace[0] != "{":
            break
        position = brace.start()
    return offset, source.pairs[offset]
