"""What the text of a pasted error says: the files with their lines, the code that it quotes and the names of the functions.

Each tool writes a place in its own way, and PowerShell adds lines of its own to the output of a program. Nothing here reads the commit.
"""
from __future__ import annotations

from collections import deque
from itertools import groupby, islice
from typing import NamedTuple

from . import lazy_re as re

LONGEST = 64 * 1024
_MOST_LINES, _LONGEST_LINE = 400, 1_000
_FILE = r"(?<![^\s:*?\"'<>|()\[\]`,;])(?P<path>(?:file:/{0,3})?(?:/?[A-Za-z]:(?=[\\/]))?[^\s:*?\"'<>|()\[\]`,;]{0,260}[\w@+\-\])]\.[A-Za-z]\w{0,9})"
# After the path: `:12`, `:12:5`, `(12,5)`, `:[12,5]`, `:line 12`, ` on line 12`, `", line 12`.
# A question about path:12-35 needs the full range, even when the file is too large to capture.
_LINE = (r"(?:\((?P<paren>\d{1,7})(?:[,:]\d+){0,3}\)|:\[(?P<bracket>\d{1,7})(?:,\d+)?\]|:(?:line|linha|linea|ligne|zeile)\s(?P<word>\d{1,7})|"
         r"\s(?:on|na|en)\s(?:line|linha|linea)\s(?P<on>\d{1,7})|\"?,\sline\s(?P<python>\d{1,7})|:(?P<plain>\d{1,7}))(?!\d|-\d)")
_PLACE = re.compile(_FILE + _LINE, re.IGNORECASE)
_LOCATION_SUFFIX = re.compile(r"\.[A-Za-z]\w{0,9}" + _LINE, re.IGNORECASE)
_ALONE = re.compile(r"\s*(?P<path>(?:/?[A-Za-z]:[\\/])?[^:*?\"<>|()`,;]{1,300}\.[A-Za-z]\w{0,9})\s*")  # ESLint writes the file, and then a line for each problem
_BELOW = re.compile(r"\s+(\d{1,7}):\d+\s+(?:error|warning|erro|aviso)\b", re.IGNORECASE)
_JAVA = re.compile(r"\bat\s+(?:[\w.$-]+/)?((?:[\w$]+\.)*)[\w$]+\.[\w$<>]+\(([\w$]+\.(?:java|kt|scala|groovy)):(\d{1,7})\)")
# What PowerShell adds to the text of a program that wrote to its error output.
_SHELL = re.compile(r"^(?:(?:At|No|Em|En|In)\s+(?:line|linha|l[ií]nea|Zeile)\s*:\s*\d+\s.*|\+\s.*|\s+\+\s(?:CategoryInfo|FullyQualifiedErrorId)\b.*)$")
PYTHON = "Traceback (most recent call last)"
# What a checker or a test runner writes right after the place: `: error:`, `:9: F841 `, `: AssertionError`.
_REPORT = re.compile(r"(?::\d+){0,2}\s*[:\-]?\s+(?:fatal\s+)?(?:error|warning|erro|aviso|[A-Z]{1,4}\d{3,5}|(?:\w+\.){0,4}\w*(?:Error|Exception|Warning))\b")
_ABSOLUTE = re.compile(r"(?:file:|(?<![A-Za-z])/?[A-Za-z]:[\\/]|(?<![\w.\\/-])[\\/])[^:\"'()<>|]*$", re.IGNORECASE)  # a folder can have a space
# The text of a tool, not a question that has the word `erro`: `src/naoexiste.py tem erro?` still says that the file is not there.
MESSAGE = re.compile(r"\b[A-Z]\w*(?:Error|Exception|Warning)\b(?::|\s*$)|Traceback \(most recent|FullyQualifiedErrorId|\bcan't open file\b|\bERR(?:OR)?!|"
                      r"^\s*(?:[\w.-]+\s*:?\s+)?(?:error|fatal|erro|aviso|warning|panic|ERROR|FATAL|WARNING|Error)\b(?: [A-Z]\w+)?\s*:|^npm (?:error|warn) |:\s*(?:fatal )?error\b|"
                      r"\bis not recognized as\b|n[ãa]o [ée] reconhecido como|^\s+at [\w.$<>]+ ?\(", re.MULTILINE)
# A package, a program or a permission is missing: the answer is in how to install and run the project.
SETUP = re.compile(r"\bNo module named\b|Cannot find (?:module|package) '(?![./])|\bis not recognized as\b|n[ãa]o [ée] reconhecido como|^npm (?:error|ERR!)|^npm : |\bNU1\d{3}\b|"
                    r"\bCould not (?:install packages|find a version|find or load main class)|PSSecurityException|execu[çc][ãa]o de scripts foi desabilitada", re.MULTILINE)
ANY_FILE = re.compile(r"(?<![^\s:*?\"'<>|()\[\]`,;])(?:file:/{0,3})?(?:/?[A-Za-z]:(?=[\\/]))?[^\s:*?\"'<>|()\[\]`,;]{0,260}\.[A-Za-z]\w{0,9}(?!\w)", re.IGNORECASE)
_CODE_FRAME = re.compile(r"^[\s>]*(\d{1,7})(?:\s*\|\s?|\s{2,})(.*)$")  # `> 7 |   const x` of jest and gcc, `7   const x` of tsc
_CARET = re.compile(r"^[\s|]*[\^~]+[\s\^~]*(?:\w.*)?$")
_FUNCTION = re.compile(r", in (?P<python>[^\W\d][\w.]*)\s*$|\b(?:at|em) (?:async |new )?(?P<script>(?:[\w$]+\.)*[\w$]+) ?(?:\[as [\w$]+\] ?)?\(|"
                       r"\bin [`'](?:block (?:\(\d+ levels\) )?in |rescue in |ensure in )?(?P<ruby>(?:[\w:]+[#.])?\w+[?!]?)'", re.IGNORECASE)
_GO_CALL = re.compile(r"^(?:[\w./-]+\.)?((?:\(\*?\w+\)\.)?\w+)(?:\[\.\.\.\])?\(.*\)$")
_NEAR, _MOST_ALIKE = 8, 10
_NARROWEST = 40  # columns of a window
_OPEN_PATH = re.compile(r"(?:[\\/]|(?<![A-Za-z])[A-Za-z]:(?=[\\/]?$)|\bFile \")[^:*?\"<>|()\[\]\n\\/]{0,120}(?:[(:]\[?\d{0,7}(?:,\d{0,6})?)?$")


class Written(NamedTuple):
    path: str
    line: int
    special: bool  # whether only this module reads the way it is written
    code: str = ""  # the line of code that the error shows
    name: str = ""  # the function that it names, as `Type.name` when the error has its type


def without_shell(text: str) -> str:
    """The text without the lines that PowerShell adds, which cite the command and not the error."""
    if "\n+ " not in text and "FullyQualifiedErrorId" not in text:
        return text
    return "\n".join(line for line in text.split("\n") if not _SHELL.match(line))


def is_message(text: str) -> bool:
    return MESSAGE.search(text) is not None


def before(text: str) -> str:
    """What the person wrote before the error, or the whole text when it has no error."""
    starts = [match.start() for pattern in (MESSAGE, _PLACE, _JAVA) if (match := pattern.search(text[:LONGEST]))]
    return text[:min(starts)] if starts and text[:min(starts)].strip() else text


def _shown_code(lines, at: int, number: int) -> str:
    """The code that the error shows for the place of this line."""
    for line in lines[at + 1:at + 1 + _NEAR]:
        if (frame := _CODE_FRAME.match(line)) and int(frame[1]) == number:
            return frame[2].strip()
    after = lines[at + 1:at + 4]
    if after and lines[at].lstrip().startswith("File \"") and after[0][:1].isspace() and not after[0].lstrip().startswith(("File \"", "[Previous line")):
        return after[0].strip()
    if len(after) > 1 and _CARET.match(after[1]):
        return after[0].strip()
    # pytest writes the function first, with `>` before its line, and the place at the end. So does the frame of Jest.
    for line in reversed(lines[max(0, at - 40):at]):
        if line.lstrip().startswith(">") and (frame := _CODE_FRAME.match(line)):
            return frame[2].strip() if int(frame[1]) == number else ""
        if line.startswith(">"):
            return line[1:].strip()
        if _PLACE.search(line):
            break
    return ""


def _named(lines, at: int, position: int, names) -> str:
    """The function that the error names beside a place, or in the line above as Go does."""
    found = ""
    for match in names:
        if match["python"] or match["ruby"] or match.start() < position:
            found = match["python"] or match["ruby"] or match["script"]
    if not found and at and lines[at][:1] == "\t" and (call := _GO_CALL.match(lines[at - 1])):
        found = call[1]
    return ".".join(re.findall(r"\w+[?!]?", found.replace("$", "_"))[-2:])


def _unwrapped(lines: list[str]) -> list[str]:
    """The lines with each path that the width of the window broke in two. PowerShell and the old console copy the break too."""
    widths = {max(map(len, lines), default=0)}
    if len(lines) > _MOST_LINES:
        # A long block of build output need not share the console width of a traceback.
        half = _MOST_LINES // 2
        widths.add(max(map(len, lines[:half] + lines[-half:])))
    widths = {n for n in widths if _NARROWEST <= n < _LONGEST_LINE}
    if not widths:
        return lines
    found: list[str] = []
    at = 0
    while at < len(lines):
        line, last = lines[at], at
        width = len(line)
        # Only a path that has no end yet goes on in the next line: two whole messages can have the same width.
        while (width in widths and len(lines[last]) == width and _OPEN_PATH.search(lines[last])
               and last + 1 < len(lines) and last - at < 3):
            last += 1
            joined = "".join(lines[at:last + 1])
            if "." in joined and any(match.start() < len(joined) - len(lines[last]) < match.end()
                                     for match in _PLACE.finditer(joined)):
                line = joined
                at = last
                break
        found.append(line)
        at += 1
    return found


def _location_lines(lines):
    """Pair ESLint headers before sampling, without changing distances in the original log."""
    above = ""
    for at, line in enumerate(lines):
        if not line.strip():
            continue
        if above and (below := _BELOW.match(line)):
            yield at, Written(above, int(below[1]), True)
            continue
        above = ""
        if "." not in line:
            continue
        if alone := _ALONE.fullmatch(line):
            above = alone["path"]
        elif _LOCATION_SUFFIX.search(line):
            yield at, None


def written(text: str):
    """The places of the text, in its order."""
    # Each supported location needs a filename extension, possibly on a wrapped line.
    if "." not in text:
        return
    lines = _unwrapped([line[:_LONGEST_LINE] for line in text.split("\n")])
    locations = _location_lines(lines)
    if len(lines) > _MOST_LINES:
        # Python ends with the failing frame. Other runtimes usually put it first.
        half = _MOST_LINES // 2
        locations = (*islice(locations, half), *deque(locations, maxlen=_MOST_LINES - half))
    for at, diagnostic in locations:
        if diagnostic is not None:
            yield diagnostic
            continue
        line = lines[at]
        # One diagnostic can name many places on the same line. Scan its function names only once.
        names = tuple(_FUNCTION.finditer(line))
        for match in _JAVA.finditer(line):
            package = [part for part in match[1].split(".") if part]
            yield Written("/".join([*(package if package and package[0][:1].islower() else []), match[2]]), int(match[3]), False, "", _named(lines, at, match.end(), names))
        could_be_absolute = "/" in line or "\\" in line or "file:" in line.casefold()
        for match in _PLACE.finditer(_JAVA.sub(lambda java: " " * len(java[0]), line)):
            number = int(next(value for value in match.group("paren", "bracket", "word", "on", "python", "plain") if value))
            absolute = could_be_absolute and _ABSOLUTE.search(line, 0, match.end("path")) is not None
            special = absolute or match["plain"] is None and match["python"] is None or bool(_REPORT.match(line, match.end()))
            yield Written(match["path"], number, special, _shown_code(lines, at, number), _named(lines, at, match.start(), names))


def _kind(line: str) -> str:
    """The line without its numbers, names and paths: 80 errors `CS0103` of one build are of one kind."""
    return re.sub(r"(?<![A-Z\d])\d+", "0", ANY_FILE.sub(" ", re.sub(r"\"[^\"]*\"|'[^']*'|\[[^\]]*\]", " ", line))).strip()


def shortened(text: str, limit: int, omitted=lambda count: f"[… {count} …]") -> tuple[str, int]:
    """(a long pasted error that fits the limit, how many lines stay out). Any other text comes back as it is.

    What the person wrote goes, with the start and the end of the error and the first line of each kind of error. Then some
    more of each kind go, while they fit: the frames of a recursion and the same failure in 300 tests say nothing new.
    """
    if len(text.encode("utf-8")) <= limit:
        return text, 0
    # A traceback usually ends in the exception. Keep the original string for word boundaries.
    tail = len(text) - _LONGEST_LINE
    if not (tail > 0 and MESSAGE.search(text, tail)) and not is_message(text):
        return text, 0
    lines = [line if len(line) <= _LONGEST_LINE else f"{line[:_LONGEST_LINE]} […]" for line in text.replace("\r", "").split("\n")]
    typed = len(own.rstrip("\n").split("\n")) if (own := before(text)) != text else 0
    kinds: dict[str, list[int]] = {}
    # Classify consecutive copies once. Only the first few positions of each kind can be selected.
    for line, numbers in groupby(range(typed, len(lines)), lines.__getitem__):
        if line.startswith((">", "E  ")) or ("." in line and _PLACE.search(line)) or MESSAGE.search(line):
            positions = kinds.setdefault(_kind(line), [])
            positions.extend(islice(numbers, _MOST_ALIKE - len(positions)))
    for share in (0.9, 0.7, 0.5, 0.3, 0.1):  # the marks of what stays out also take room
        chosen = _chosen(lines, typed, kinds, int(limit * share))
        shorter = _joined(lines, chosen, omitted)
        if len(shorter.encode("utf-8")) <= limit and any(lines[n].strip() for n in chosen):
            return shorter, len(lines) - len(chosen)
    # A marker on its own loses the question. Let the normal prompt budget check the original.
    return text, 0


def _chosen(lines, typed, kinds, left) -> set[int]:
    """The numbers of the lines to keep, the most useful ones first, while they fit."""
    chosen: set[int] = set()

    def add(numbers) -> None:
        nonlocal left
        for number in numbers:
            if 0 <= number < len(lines) and number not in chosen and (price := len(lines[number].encode("utf-8")) + 1) <= left:
                chosen.add(number)
                left -= price

    add(range(min(typed, 40)))
    add(range(typed, typed + 4))
    add(range(len(lines) - 1, max(typed, len(lines) - 17), -1))
    for turn in range(_MOST_ALIKE):
        for number in sorted(numbers[turn] for numbers in kinds.values() if len(numbers) > turn):
            add((number, number - 1, number + 1) if not turn else (number,))
    return chosen


def _joined(lines, chosen, omitted) -> str:
    """The chosen lines with a mark in each gap. A gap that is shorter than its mark is filled."""
    shown, last = [], -1
    for number in [*sorted(chosen), len(lines)]:
        if gap := number - last - 1:
            mark = omitted(gap)
            if gap <= 2 and len("\n".join(lines[last + 1:number]).encode("utf-8")) <= len(mark.encode("utf-8")):
                shown += lines[last + 1:number]
                chosen.update(range(last + 1, number))
            else:
                shown.append(mark)
        if number < len(lines):
            shown.append(lines[number])
        last = number
    return "\n".join(shown)
