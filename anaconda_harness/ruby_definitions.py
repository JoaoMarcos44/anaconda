"""Methods of Ruby, found by the indentation of `def` and its `end`, as every style guide writes them."""
from __future__ import annotations

from . import lazy_re as re


_DEF = re.compile(r"([ \t]*)(?:(?:private|protected|public|private_class_method|public_class_method|module_function|memoize|helper_method)[ \t(]+)?"
                  r"def[ \t]+(?:[A-Za-z_]\w*\.)?(?P<name>[A-Za-z_]\w*[?!=]?|\[\]=?|[-+*/%<>=!~^&|]{1,3}@?|`)(?P<rest>.*)")
_TYPE = re.compile(r"([ \t]*)(?:class|module)[ \t]+(?:::)?(?:\w+::)*(?P<name>[A-Z]\w*)(?P<rest>.*)")
_END = re.compile(r"([ \t]*)end\b")
_ONE_LINE = re.compile(r"\bend\b[ \t;)]*(?:#.*)?$")
_ENDLESS = re.compile(r"[ \t]*(?:\((?:[^()]|\([^()]*\))*\))?[ \t]*=(?![=~])")
_HEREDOC = re.compile(r"(?<![\w)\]])<<([~-]?)(['\"`]?)([A-Za-z_]\w*)\2")
_TEXT = re.compile(r"\"(?:\\.|#\{[^{}]*\}|[^\"\\])*+\"|'(?:\\.|[^'\\])*+'|(?:(?<=\s)|^)#(?!\{).*")
_MAX_LINE = 2_000


def code_lines(lines):
    """The lines with the text of heredocs, of `=begin` comments and what follows `__END__` left blank."""
    result, waiting, comment = [], [], False
    for number, line in enumerate(lines):
        if waiting:
            indented, name = waiting[0]
            if (line.strip() if indented else line) == name:
                waiting.pop(0)
            result.append("")
        elif comment or line.startswith("=begin"):
            comment = not line.startswith("=end")
            result.append("")
        elif line == "__END__":
            return result + [""] * (len(lines) - number)
        else:
            result.append(line)
            if "<<" in line and len(line) <= _MAX_LINE and not line.lstrip().startswith("#"):
                waiting = [(bool(mark[1]), mark[3]) for mark in _HEREDOC.finditer(line) if mark[1] or mark[2] or mark[3].isupper()]
    return result


def masked(lines):
    """The lines without comments, heredocs and the text of one-line strings. `"#{total(1)}"` keeps its code."""
    return [_TEXT.sub(_blank, line) if len(line) <= _MAX_LINE else line for line in code_lines(lines)]


def _blank(match):
    text = match[0]
    if text[0] == "#":
        return ""
    if text[0] != '"' or "#{" not in text:
        return " " * len(text)
    parts = re.split(r"(#\{[^{}]*\})", text)
    return "".join(part if part.startswith("#{") else " " * len(part) for part in parts)


def find(lines):
    """[(owner, name, first line, signature line, last line)] in source order."""
    lines = code_lines(lines)
    ends, found, containers, following = {}, [], [], {}
    for number in range(len(lines), 0, -1):  # From the bottom: the next `end` of each indentation.
        text = lines[number - 1]
        if len(text) > _MAX_LINE or not text.strip():
            continue
        indent = text[:len(text) - len(text.lstrip())]
        ends[number] = following.get(indent)
        if _END.match(text):
            following[indent] = number
    number = 1
    while number <= len(lines):
        text = lines[number - 1]
        while containers and containers[-1][1] < number:
            containers.pop()
        if len(text) > _MAX_LINE:
            number += 1
            continue
        if (kind := _TYPE.match(text)) and not _ONE_LINE.search(kind["rest"]) and ends.get(number):
            containers.append((kind["name"], ends[number]))
        elif declared := _DEF.match(text):
            alone = _ONE_LINE.search(declared["rest"]) or _ENDLESS.match(declared["rest"])
            if last := number if alone else ends.get(number):
                signature, depth = number, 0
                for signature in range(number, min(last, number + 30) + 1):
                    depth += lines[signature - 1].count("(") - lines[signature - 1].count(")")
                    if depth <= 0:
                        break
                found.append((containers[-1][0] if containers else "", declared["name"], number, signature, last))
                number = last
        number += 1
    return found
