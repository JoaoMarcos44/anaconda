"""Resolve explicit names, file references and tracebacks in a question."""
from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from pathlib import PurePosixPath
from unicodedata import category

from . import lazy_re as re
from .java_context import is_java_identifier_part, is_java_identifier_start
from .languages import SCRIPT_SUFFIXES
from .other_definitions import ALONE_SUFFIXES
from .snapshot import CITED_DATA_EXTENSIONS, MAX_FILES, SOURCE_EXTENSIONS

_QUOTED_REFERENCE = re.compile(r"""`([^`\n]+)`|"([^"\n]+)"|(?<!\w)'([^'\n]+)'""")
_REFERENCE_CHUNK = re.compile(r'''[^\s`"()\[\]{};]+''')
_POSIX_WORD = re.compile(r"(?:[A-Za-z]:)?[\w./-]+")
_SOURCE_SUFFIXES = SOURCE_EXTENSIONS | CITED_DATA_EXTENSIONS
# People ask in their own language. The labels and the small words beside a file cover the common ones; a name with
# parentheses or backticks works in any language.
_FUNCTION_LABEL = (r"fun[cç][aã]o|function|funci[oó]n|fonction|funzione|funktion|funkcj[aęi]|functie|"
                   r"функци[а-я]{1,3}|関数|函数|函數|함수")
_METHOD_LABEL = r"m[eé]todo|method|m[eé]thode|metod[aęy]|метод[а-я]{0,3}|メソッド|方法|메서드"
_FILE_LABEL = r"arquivo|file|archivo|fichero|fichier|datei|plik\w{0,2}|файл[а-я]{0,3}|ファイル|文件|檔案|파일"
_NAMED_DEFINITION = re.compile(rf"(?<![A-Za-zÀ-ɏЀ-ӿ_])({_FUNCTION_LABEL}|{_METHOD_LABEL})\s*`([^`\r\n]+)`", re.IGNORECASE)
_IS_METHOD_LABEL = re.compile(_METHOD_LABEL, re.IGNORECASE)
_JAVA_UNICODE_ESCAPE = re.compile(r"\\u+[0-9a-fA-F]{4}")
_JAVA_SIGNATURE_ARGUMENTS = re.compile(r"\(([^)]*)\)")
_JAVA_SIGNATURE_LABEL = re.compile(rf"(?:{_METHOD_LABEL})\s*[`\"']?$", re.IGNORECASE)
_JAVA_PRIMITIVE_TYPES = {"boolean", "byte", "char", "short", "int", "long", "float", "double"}
_NEW_JAVA_METHOD_PREFIX = re.compile(
    r"\b(?:(?:novo|nuevo|nuovo)\s+m[eé]todo|new\s+method|nouvelle\s+m[eé]thode|neuen?\s+methode)\s+`?", re.IGNORECASE)
_NEW_JAVA_FILE_OR_CLASS = re.compile(
    r"\b(?:nov[oa]\s+(?:arquivo|classe)|(?:arquivo|classe)\s+nov[oa]|new\s+(?:java\s+)?(?:file|class)|"
    r"nuev[oa]\s+(?:archivo|fichero|clase)|nuov[oa]\s+(?:file|classe)|nouve(?:au|lle)\s+(?:fichier|classe)|"
    r"neuen?\s+(?:datei|klasse))\b",
    re.IGNORECASE,
)
_EXPLICIT_FREE_FUNCTION_SUFFIXES = {".go", ".rs"}
_LANGUAGE_QUALIFIED_SUFFIXES = {".go", ".py", ".rs", *SCRIPT_SUFFIXES, *ALONE_SUFFIXES}
_ADJACENT_BEFORE = re.compile(
    r"\s*(?:[,:—–-]\s*)?(?:(?:em|de|do|da|no|na|in|of|from|en|del|dans|du|nel|nella|di|della|im|aus|von|w|z|в|из|на)\s+)?"
    rf"(?:(?:(?:o|the|el|le|il|der|dem|das)\s+)?(?:{_FILE_LABEL}|m[óo]dulo|module|modul)\s+)?\(?\s*", re.IGNORECASE)
_ADJACENT_AFTER = re.compile(
    r"\s*\)?\s*(?:[,:—–-]\s*)?(?:(?:a|o|the|la|el|le|il|die)\s+)?(?:(?:の|内の|中的|里的|裡的|的|의|에\s*있는)\s*)?"
    rf"(?:(?:{_FUNCTION_LABEL}|{_METHOD_LABEL})\s*)?", re.IGNORECASE)
_QUALIFIER_AFTER = re.compile(r"\s*(?:\.|::)\s*[^\W\d]")
_LINE_SUFFIX = re.compile(r":(\d+)(?::(\d+))?$")
_LINE_AFTER = re.compile(r":(\d+)(?::\d+)?(?![\w/])(?!:(?!\s|$))")  # Rust ends a panic location with `:`
_PYTHON_FRAME_LINE = re.compile(r"\s*,\s*line\s+(\d+)")  # Python traceback: File "/abs/x.py", line N
# Chinese, Japanese, Korean, Thai, Lao, Burmese and Khmer: text can touch a name without a space.
_UNSPACED = "\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u3005-\u3007\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uf900-\ufaff"
_UNSPACED_CHAR = re.compile(f"[{_UNSPACED}]")
_MIXED_WORD = re.compile(r"[\w$./\\:~-]+")
_SPACED_RUN = re.compile(f"[^{_UNSPACED}]+")
_LATIN_EXTENSION = re.compile(r".+\.[A-Za-z0-9]+")
_LINE_NUMBER = re.compile(r"(?::\d+){0,2}")
_WIDE_CALL = re.compile("(?<=[A-Za-z0-9_$])（）")
_QUALIFIED_CALL = re.compile(r"(?<![\w.])(\w+)\.(\w+)\(\)")
_RUST_BLOCK_DELIMITER = re.compile(r"/\*|\*/")

# Rust uses Unicode Pattern_White_Space. A line comment ends at LF.
_RUST_SPACE_WITHOUT_LF = "\t\v\f\r \x85\u200e\u200f\u2028\u2029"
_RUST_WHITESPACE = "\n" + _RUST_SPACE_WITHOUT_LF
_RUST_COMMENT_START = re.compile(
    rf"/\*|(?:^|(?<=\.)|(?<=::)|(?<=\*/))[{re.escape(_RUST_SPACE_WITHOUT_LF)}]*//", re.MULTILINE
)


def _path_letters(text):
    """Keep Unicode marks inside words. Match offsets in this view, then slice the literal Git spelling."""
    if text.isascii():
        return text
    return "".join("_" if category(char).startswith("M") else char for char in text)


def _unquoted_reference_words(question, start, end):
    segment = question[start:end]
    if "\\" in segment and ('"' in segment or "`" in segment):
        raise ValueError("Aspas não fechadas; cite o caminho inteiro.")
    for chunk in _REFERENCE_CHUNK.finditer(question, start, end):
        word = chunk.group()
        if "\\" in word:
            yield word, False, chunk.start(), chunk.end()
        else:
            for token in _POSIX_WORD.finditer(_path_letters(word)):
                yield word[token.start():token.end()], False, chunk.start() + token.start(), chunk.start() + token.end()


def _reference_words(question):
    """Keep quoted and Windows references intact while preserving POSIX tokenization."""
    start = 0
    for match in _QUOTED_REFERENCE.finditer(question):
        preceding = None
        for chunk in _REFERENCE_CHUNK.finditer(question, start, match.start()):
            if chunk.end() == match.start():
                preceding = chunk
        if preceding is not None and "\\" in preceding.group():
            raise ValueError("Caminho parcialmente citado; use aspas no caminho inteiro.")
        reference = next(part for part in match.groups() if part)
        drive_start = match.start() - 2
        drive = drive_start >= start and re.fullmatch(r"[A-Za-z]:", question[drive_start:match.start()])
        if drive and (drive_start == 0 or not re.match(r"\w", question[drive_start - 1])):
            yield from _unquoted_reference_words(question, start, drive_start)
            yield question[drive_start:match.start()] + reference, True, drive_start, match.end()
        else:
            yield from _unquoted_reference_words(question, start, match.start())
            yield reference, True, match.start(), match.end()
        start = match.end()
    yield from _unquoted_reference_words(question, start, len(question))


def _separate(text, exists):
    parts, position = [], 0
    for word in _MIXED_WORD.finditer(_path_letters(text)):
        token = text[word.start():word.end()]
        if not _UNSPACED_CHAR.search(token):
            continue
        # `get合計()` is an identifier, and `docs/メモ2.py` can be a real file.
        if text.startswith("(", word.end()) and _UNSPACED_CHAR.match(token[-1]):
            continue
        shown, last = [], 0
        name = _LATIN_EXTENSION.match(token)
        if (name and _UNSPACED_CHAR.search(name[0]) and PurePosixPath(name[0]).suffix.casefold() in _SOURCE_SUFFIXES
                and exists(name[0])):
            last = _LINE_NUMBER.match(token, name.end()).end()
            shown = [token[:last], " " if last < len(token) else ""]
        for run in _SPACED_RUN.finditer(token, last):
            if not re.search(r"[^\W\d_]", run[0]) or re.fullmatch(r"\.\w+", run[0]):
                continue  # a number, or the extension of `メモ.py`
            before = run.start() > last and run[0][0] != "_"
            after = run.end() < len(token) and run[0][-1] not in "/\\_"
            shown += [token[last:run.start()], " " if before else "", run[0], " " if after else ""]
            last = run.end()
        parts += [text[position:word.start()], *shown, token[last:]]
        position = word.end()
    return "".join([*parts, text[position:]])


_WORD = re.compile(r"""[^\s`"'<>|;,]+""")
_ODD = re.compile(r"[@\[\]()+$~=&!#%{}]")
_MAX_ODD_PATHS = 4


def _odd_word(question, position, end):
    """The next word with a character that ends a path. One pass: a pasted file can be a single long word."""
    return next((word for word in _WORD.finditer(question, position, end) if _ODD.search(word[0])), None)


# `src\\web\\a.py`, between spaces, quotes or the end of the sentence. `C:\\x.py`, `a\\b.py:10` and `a.py,b.py` have rules of their own.
_WINDOWS_PATH = re.compile(r"(?<![\w\\/:.,$%?*<>|&=~@+-])(?:\.{1,2}\\)*[\w@.+-]*\w(?:\\[\w@.+-]+)*\\?(?=[.?!)]*(?:[,;:]?\s|$|[`\"']))")
_FOLDER_WORD = re.compile(r"(?i)(?:\b(?:pasta|diret[oó]rio|pacote|m[oó]dulo|folder|directory|package|module|carpeta|paquete)s?[ \t]+[`\"']?|\\)$")


def posix_paths(question, exists):
    """The question with `/` in the paths written as in Windows. Only the selection of the sources reads this copy.

    A regular expression, a namespace of PHP and `a\\nb` also have a backslash, so only the path of a source, a folder
    of the scope and what the question calls a folder change.
    """
    if "\\" not in question:
        return question

    def changed(match):
        path = match[0].replace("\\", "/")
        if "/" not in path:
            return match[0]
        if re.search(r"[@+]", path) and not exists(path.removeprefix("./")):
            return match[0]  # with one of these characters, only the whole name of a file or folder counts
        known = PurePosixPath(path.rstrip("./")).suffix.casefold() in _SOURCE_SUFFIXES or path.endswith("/")
        return path if known or _FOLDER_WORD.search(match.string, 0, match.start()) or exists(f"{path.rstrip('/').removeprefix('./')}/") else match[0]

    def quoted(match):
        text = next(part for part in match.groups() if part)
        path = text.replace("\\", "/")
        if path == text or re.match(r"[A-Za-z]:|/|.*:\d+$", path, re.DOTALL):
            return match[0]
        return match[0].replace(text, path) if PurePosixPath(path).suffix.casefold() in _SOURCE_SUFFIXES or exists(path.rstrip("/") + "/") else match[0]

    parts, position = [], 0
    for reference in (*_QUOTED_REFERENCE.finditer(question), None):
        end = reference.start() if reference else len(question)
        text = question[position:end]
        # A quote that nothing closes has an error of its own.
        parts += [text if '"' in text or "`" in text else _WINDOWS_PATH.sub(changed, text), quoted(reference) if reference else ""]
        position = reference.end() if reference else end
    return "".join(parts)


def quote_paths(question, exists):
    """The question with backticks around a path such as ``app/[id]/page.tsx`` or ``@equipe/ui/index.ts``.

    Outside quotes, those characters end a path. ``exists(path)`` tells a file of the scope from ordinary text, and
    ``exists(path + "/")`` a folder.
    """
    question = posix_paths(question, exists)
    parts, position, checked = [], 0, 0
    for quoted in (*_QUOTED_REFERENCE.finditer(question), None):
        end = quoted.start() if quoted else len(question)
        while position < end and checked < _MAX_ODD_PATHS and (word := _odd_word(question, position, end)):
            name = _LATIN_EXTENSION.match(word[0])
            path = name[0].removeprefix("./") if name else ""
            opening = path.startswith("(") and path.count("(") > path.count(")")
            path = path[opening:]
            # `A.java$total()` names a method, and the sign is not in the name of the file.
            if ("/" in path or _ODD.search(path)) and PurePosixPath(path).suffix.casefold() in _SOURCE_SUFFIXES:
                checked += 1
                if exists(path):
                    start = word.start() + word[0].index(path)
                    last = _LINE_NUMBER.match(question, start + len(path)).end()
                    parts += [question[position:start], f"`{question[start:last]}`"]
                    position = last
                    continue
            parts.append(question[position:word.end()])
            position = word.end()
        parts.append(question[position:quoted.end() if quoted else len(question)])
        position = quoted.end() if quoted else position
    return "".join(parts)


def separate_scripts(question, exists=lambda name: False):
    """The question with a space between a name and the script it touches, such as ``谁调用了total()``.

    Only target selection reads this copy; the model gets the question as typed. Quoted text stays as it is, and
    ``exists(path)`` keeps a file whose name mixes scripts.
    """
    if not _UNSPACED_CHAR.search(question):
        return question
    question = _WIDE_CALL.sub("()", question)
    parts, position = [], 0
    for quoted in _QUOTED_REFERENCE.finditer(question):
        parts += [_separate(question[position:quoted.start()], exists), quoted[0]]
        position = quoted.end()
    return "".join([*parts, _separate(question[position:], exists)])


def _java_identifier(name):
    return bool(name and is_java_identifier_start(name[0]) and all(map(is_java_identifier_part, name)))


def _java_signature_name(question, end):
    while end and question[end - 1].isspace():
        end -= 1
    start = end
    while start and (question[start - 1] == "." or is_java_identifier_part(question[start - 1])):
        start -= 1
    name = question[start:end]
    return (name, start) if name and all(map(_java_identifier, name.split("."))) else ("", start)


def _java_parameter_type(parameters):
    text = parameters.lstrip()
    if text.startswith("final "):
        text = text[6:].lstrip()
    if text.startswith("@"):
        return True
    end = 0
    while end < len(text) and (text[end] == "." or is_java_identifier_part(text[end])):
        end += 1
    name = text[:end].rsplit(".", 1)[-1]
    return bool(name and (name in _JAVA_PRIMITIVE_TYPES or name[0].isupper() and not name.isupper()))


def _java_signature(question):
    quoted_files = [(match.start(), match.end()) for match in _QUOTED_REFERENCE.finditer(question)
                    if PurePosixPath(next(part for part in match.groups() if part).replace("\\", "/"))
                    .suffix.casefold() in _SOURCE_SUFFIXES]
    for match in _JAVA_SIGNATURE_ARGUMENTS.finditer(question, 0, question.rfind(")") + 1):
        name, start = _java_signature_name(question, match.start())
        if not name or not match[1].strip():
            continue
        if any(first <= start and match.end() <= last for first, last in quoted_files):
            continue
        if _JAVA_SIGNATURE_LABEL.search(question[:start]) or _java_parameter_type(match[1]):
            return name
    return ""


def _guard_java_signature(question, paths, context_paths):
    candidates = paths or context_paths
    if any(path.casefold().endswith(".java") for path in candidates):
        name = _java_signature(question)
        if name:
            raise ValueError(f"Esta assinatura Java com parâmetros não pode ser selecionada por tipo. "
                             f"Informe o método `{name}` sem parênteses.")


def _rust_without_trailing_comments(prefix):
    trimmed = prefix.rstrip(_RUST_WHITESPACE)
    if not trimmed.endswith("*/") and "//" not in prefix:
        return trimmed
    first, end = None, 0
    while (comment := _RUST_COMMENT_START.search(prefix, end)) is not None:
        start = comment.start()
        if first is None or prefix[end:start].strip(_RUST_WHITESPACE):
            first = start
        if comment[0].endswith("//"):
            newline = prefix.find("\n", comment.end())
            if newline < 0:
                return None
            end = newline + 1
            continue
        depth = 1
        for token in _RUST_BLOCK_DELIMITER.finditer(prefix, comment.end()):
            depth += 1 if token[0] == "/*" else -1
            if not depth:
                end = token.end()
                break
        else:
            return None
    if first is not None and not prefix[end:].strip(_RUST_WHITESPACE):
        return prefix[:first].rstrip(_RUST_WHITESPACE)
    return trimmed


def _qualified_free_call(question, start, path_spans, rust):
    prefix = question[:start]
    if rust:
        prefix = _rust_without_trailing_comments(prefix)
        if prefix is not None and prefix.endswith(("`", '"', "'")):
            prefix = _rust_without_trailing_comments(prefix[:-1])
        if prefix is None or re.search(r":\s*:$", prefix):
            return True
    else:
        prefix = prefix.rstrip()
    # Unquoted path spans include trailing periods, while quoted spans end at the quote.
    return prefix.endswith(".") and (len(prefix) == start or not any(
        len(prefix) in (path_end, path_end + 1) for _, path_end in path_spans
    ))


def _symbol_targets(question, path_spans, names, qualified, *, file_suffix="", new_positions=None):
    rust = file_suffix == ".rs"
    new_java_methods = ({match.end() for match in _NEW_JAVA_METHOD_PREFIX.finditer(question)}
                        if file_suffix == ".java" else set())
    trace_lines = _trace_line_spans(question) if "()" in question else ()
    for call in re.finditer(r"\(\)", question):
        previous = bisect_right(trace_lines, call.start(), key=lambda span: span[0]) - 1
        if previous >= 0 and call.start() < trace_lines[previous][1]:
            continue
        start = end = call.start()
        while start:
            char = question[start - 1]
            if not (is_java_identifier_part(char) or ("a" + char).isidentifier()
                    or (char == "\\" and _JAVA_UNICODE_ESCAPE.match(question, start - 1, end))):
                break
            start -= 1
        if start < end:
            if rust and question[max(0, start - 2):start] == "r#":
                start -= 2
            if file_suffix in _EXPLICIT_FREE_FUNCTION_SUFFIXES and _qualified_free_call(
                question, start, path_spans, rust
            ):
                return set()
            names.append((question[start:end], start, call.end()))
    targets = set()
    for name, start, end in names:
        previous = bisect_right(path_spans, start, key=lambda span: span[0]) - 1
        if previous >= 0 and end <= path_spans[previous][1]:
            continue
        if rust:
            name = name.removeprefix("r#")
        parts = _JAVA_UNICODE_ESCAPE.split(name)
        if len(parts) > 1 and ((start, end) in qualified
                               or all(is_java_identifier_part(char) for part in parts for char in part)):
            raise ValueError("Use o identificador como lido pelo JDK, sem escape Unicode.")
        name_start = start + 1 if question.startswith("`", start) else start
        new_method = name_start in new_java_methods and _java_identifier(name)
        if new_method and new_positions is not None:
            new_positions.add(name_start)
        if not new_method and ((start, end) in qualified or name.isidentifier() or _java_identifier(name)):
            targets.add(name)
    return targets


def _qualified_reference(question, definitions, path_spans):
    def outside_path(match):
        return not any(start <= match.start() and match.end() <= end for start, end in path_spans)

    calls = [match for match in _QUALIFIED_CALL.finditer(question) if outside_path(match)]
    parentheses = [match for match in re.finditer(r"\(\)", question) if outside_path(match)]
    if not definitions and len(calls) == len(parentheses) == 1:
        owner, method = calls[0].groups()
        if owner[0].isupper() and owner.isidentifier() and method.isidentifier():
            return f"{owner}.{method}"
    if len(definitions) == 1 and not parentheses:
        definition, = definitions
        parts = definition[2].split(".")
        if _IS_METHOD_LABEL.fullmatch(definition[1]) and len(parts) == 2 and all(map(str.isidentifier, parts)):
            return definition[2]
    return ""


def _adjacent_name(text, suffix):
    name = text.strip().removesuffix("()")
    java = suffix == ".java"
    if java and "::" in name:
        return ""
    parts = name.replace("::", ".").split(".")
    if suffix == ".rs":
        parts = [part.removeprefix("r#") for part in parts]
    valid = _java_identifier if java else str.isidentifier
    if not all(map(valid, parts)) or (not java and len(parts) > 2):
        return ""
    return ".".join(parts)


def _outside(spans, start, end):
    return not any(first <= start and end <= last for first, last in spans)


def _preferred_method(question, name, path_spans):
    """A type named beside the file yields to its single qualified method cited in the question."""
    if "." in name:
        return name
    pattern = rf"(?<![\w.:]){re.escape(name)}\s*(?:\.|::)\s*([^\W\d]\w*)"
    methods = {f"{name}.{match[1]}" for match in re.finditer(pattern, question)
               if _outside(path_spans, match.start(), match.end())}
    return methods.pop() if len(methods) == 1 else name


class _AdjacentNames(tuple):
    """Try these names in order in the cited file, then fall back to the file."""


class _ComparedNames(tuple):
    """Both names in an explicit comparison refer to the cited Python file."""


_PYTHON_OPERAND = r"(`[^\W\d]\w*(?:\(\))?`|[^\W\d]\w*\(\))"
_PYTHON_COMPARISON = re.compile(
    rf"\s*(?:compare|comparar|diferen[çc]a entre|difference between)\s+{_PYTHON_OPERAND}"
    rf"\s+(?:e|com|and|with|to|vs\.?|versus)\s+{_PYTHON_OPERAND}", re.I)


def _compared_names(question, span):
    start, end = span
    match = _PYTHON_COMPARISON.match(question, 0, start)
    if (not match or match.end() == start or not _ADJACENT_BEFORE.fullmatch(question, match.end(), start)
            or question[end:].strip(" \t.?!")):
        return None
    names = {operand.strip("`").removesuffix("()") for operand in match.groups()}
    if len(names) == 2 and all(name.isidentifier() for name in names):
        return _ComparedNames(sorted(names))


def _single_symbol(names):
    return len(names) == 1 or isinstance(names, _AdjacentNames)


def _reordered_caller(left, right):
    """Moving the path can turn a single callee into two ordered alternatives."""
    return any(isinstance(pair, _AdjacentNames) and len(pair) == 2 and single == (pair[1],)
               for pair, single in ((left, right), (right, left)))


_CALL_FOR = re.compile(
    r"(?<![\w.:`])(`?)([^\W\d]\w*)\(\)\1(?:[ \t]+\w+)*?[ \t]+(?:for|para|pour|per|für|для)[ \t]+`([^`\n]+)`", re.I
)


def _adjacent_python_names(question, adjacent, path_spans):
    """In 'total() for `checkout` in calc.py', either function may live in the cited file."""
    if adjacent.isidentifier() and question.count("()") == 1:
        pair = _CALL_FOR.search(question)
        if (pair and pair[3] == adjacent and pair[2] != adjacent and pair[2].isidentifier()
                and _ADJACENT_BEFORE.fullmatch(question, pair.end(), path_spans[0][0])):
            # Keep both in the conversation key. A different callee needs a new selection.
            return _AdjacentNames((adjacent, pair[2]))
    return _AdjacentNames((adjacent,))


def _adjacent_target(question, path_spans, suffix):
    """Return the backquoted symbol beside the cited file and whether it was written as a call or labeled."""
    quoted = [match for match in _QUOTED_REFERENCE.finditer(question)
              if match[1] and _outside(path_spans, match.start(), match.end())]
    labeled = {match.span(2) for match in _NAMED_DEFINITION.finditer(question)}
    names, explicit = set(), False
    for path_start, path_end in path_spans:
        for match in quoted:
            if match.end() <= path_start:
                gap, pattern = question[match.end():path_start], _ADJACENT_BEFORE
            elif match.start() >= path_end:
                gap, pattern = question[path_end:match.start()], _ADJACENT_AFTER
            else:
                continue
            prefix = question[:match.start()]
            glued = (prefix[-1:].isalnum() or prefix[-1:] == "_") and not _UNSPACED_CHAR.match(prefix[-1:])
            qualified = (prefix.rstrip().endswith((".", "::")) or glued
                         or _QUALIFIER_AFTER.match(question, match.end()))
            if gap.strip() and pattern.fullmatch(gap) and not qualified:
                names.add(_adjacent_name(match[1], suffix))
                explicit = explicit or match.span(1) in labeled or match[1].strip().endswith("()")
    if len(names) != 1 or not (name := names.pop()):
        return "", False
    return _preferred_method(question, name, path_spans), explicit


class _Frame(str):
    """A path cited as a trace frame (`path:line`, line already dropped): used only if it names one scoped file."""


_JAVA_FRAME = re.compile(r"\bat[ \t]+((?:[\w.$-]+/)?)([\w$]+(?:\.[\w$]+)*)\.[\w$<>]+\(([\w$]+\.java):(\d+)\)")
_JAVA_LIBRARY = re.compile(r"(?:java|javax|jdk|sun|com\.sun|kotlin|scala|org\.junit|junit)\.")
_LIBRARY_PATH = re.compile(r"site-packages|dist-packages|node_modules|/rustlib/|\.cargo/registry|/go/pkg/mod/|"
                           r"/usr/(?:local/)?go/src/|/usr/lib/go|GOROOT|<frozen|node:internal|/lib/python\d")


@dataclass(frozen=True)
class _TraceFrame:
    path: str
    line: int
    python: bool = False


class _InvalidTraceLine(ValueError):
    """The trace contains a line number the interpreter cannot convert."""


def _trace_line_number(raw):
    try:
        return int(raw)
    except ValueError as error:
        raise _InvalidTraceLine("Referência de linha inválida. Confira o número da linha.") from error


def _path_reference(question, raw, quoted, end):
    """Normalize a literal or a trace the same way for target selection and frame ordering."""
    name = raw.rstrip(".")
    windows = "\\" in name
    label = None
    if windows and not quoted:
        label = re.match(r"^(?:arquivo|file|caminho|path):", name, re.I)
        if label:
            name = name[label.end():]
        name = name.rstrip(".?:!,")
    name = name.replace("\\", "/")
    # POSIX tokenization stops before the colon. A quoted or Windows path includes it.
    location = _LINE_SUFFIX.search(name) if quoted or windows else _LINE_AFTER.match(question, end)
    python = False
    if location:
        if windows and location[2] is None:
            # A single :N after a Windows path has always meant the entire file.
            return name[:location.start()], label, None
        path = name[:location.start()] if quoted or windows else name
    elif quoted and (location := _PYTHON_FRAME_LINE.match(question, end)):
        path, python = name, True
    else:
        return name, label, None
    if PurePosixPath(path).suffix.casefold() not in _SOURCE_SUFFIXES:
        return name, label, None
    return _Frame(path), label, _TraceFrame(path, _trace_line_number(location[1]), python)


def _question_frames(question):
    """Trace frames in question order: Java `at pkg.Tipo.m(Tipo.java:N)`, `path:line[:col]`, Python `File "p", line N`.

    Library frames (JDK packages, site-packages, node_modules, Go/Rust toolchains) are left out; a Java frame
    names its file by package path, never by the bare file name.
    """
    return [frame for _, frame in _located_frames(question) if frame is not None]


def _located_frames(question):
    """(start, frame) of every trace frame in question order; a library frame is (start, None)."""
    frames, java_spans = [], []
    for match in _JAVA_FRAME.finditer(question):
        java_spans.append(match.span())
        module, qualified, filename, line = match.groups()
        if module or _JAVA_LIBRARY.match(qualified + "."):
            frames.append((match.start(), None))
            continue
        package = qualified.split("$", 1)[0].rsplit(".", 1)[0] if "." in qualified else ""
        path = f"{package.replace('.', '/')}/{filename}" if package else filename
        frames.append((match.start(), _TraceFrame(path, _trace_line_number(line))))
    # References and Java spans are both ordered. Skip a Java frame's filename
    # without rescanning the stack for each word.
    span = 0
    for raw, quoted, start, end in _reference_words(question):
        while span < len(java_spans) and java_spans[span][1] <= start:
            span += 1
        if span < len(java_spans) and java_spans[span][0] <= start:
            continue
        _, _, frame = _path_reference(question, raw, quoted, end)
        if frame is not None and frame.line > 0:
            frames.append((start, None if _LIBRARY_PATH.search(frame.path) else frame))
    return sorted(frames, key=lambda item: item[0])


def _trace_line_spans(question):
    """Spans of the lines a pasted trace is made of: each frame line led by at most one word (`File`, `at`, `3:`),
    the indented source line right after it and the one- or two-word function line right before it.

    A `name()` read there is code the trace quotes, not a target the operator names.
    """
    starts = [start for start, _ in _located_frames(question)]
    if not starts:
        return []
    lines, offset = [], 0
    for line in question.splitlines(keepends=True):
        lines.append((offset, offset + len(line), line))
        offset += len(line)
    spans = set()
    for start in starts:
        number = bisect_right(lines, start, key=lambda row: row[0]) - 1
        first, last, _ = lines[number]
        if len(question[first:start].split()) > 1:
            continue
        spans.add((first, last))
        if number + 1 < len(lines) and lines[number + 1][2][:1].isspace() and lines[number + 1][2].strip():
            spans.add(lines[number + 1][:2])
        if number and 0 < len(lines[number - 1][2].split()) <= 2:
            spans.add(lines[number - 1][:2])
    return sorted(spans)


def _frame_match(frame, available):
    """(scoped file, matched components) a frame names by its longest component suffix, else (None, 0)."""
    parts = frame.split("/")
    if re.match(r"^[A-Za-z]:", frame) or frame.startswith("//") or ".." in parts:
        return None, 0
    parts = [part for part in parts if part not in ("", ".")]
    if not parts:
        return None, 0
    # Compare component suffixes in one inventory pass, even for deep build paths.
    best, depth = None, 0
    suffix = "/" + parts[-1]
    for path in available:
        if path != parts[-1] and not path.endswith(suffix):
            continue
        matched = 0
        for left, right in zip(reversed(parts), reversed(path.split("/"))):
            if left != right:
                break
            matched += 1
        if matched > depth:
            best, depth = path, matched
        elif matched == depth and path != best:
            best = None
    return (best, depth) if best is not None else (None, 0)


def _frame_file(frame, available):
    """The one scoped file a frame names by its longest matching component suffix, else None."""
    return _frame_match(frame, available)[0]


def _question_target(question, *, java_scope="", go_scope=""):
    """Recognize literal filenames and explicit function notation only in scoped conversations."""
    definitions = list(_NAMED_DEFINITION.finditer(question))
    names = [(match[2], match.start(2) - 1, match.end()) for match in definitions]
    qualified = {(match.start(2) - 1, match.end()) for match in definitions
                 if _IS_METHOD_LABEL.fullmatch(match[1]) and "." in match[2]
                 and all(map(_java_identifier, _JAVA_UNICODE_ESCAPE.sub("a", match[2]).split(".")))}
    paths = set()
    path_spans = []
    for raw, quoted, start, end in _reference_words(question):
        if (start, end) in qualified:
            continue
        windows = "\\" in raw
        name, label, _ = _path_reference(question, raw, quoted, end)
        suffix = PurePosixPath(name).suffix.casefold()
        named_file = start > 0 and re.search(rf"\b(?:{_FILE_LABEL})\s+$", question[max(0, start - 20):start], re.I)
        parts = re.split(r"[/?:*<>|,']", name) if windows else ()
        source_part = any(PurePosixPath(part).suffix.casefold() in _SOURCE_SUFFIXES for part in parts)
        if windows and not quoted:
            terminal = raw.rstrip(".,?:!")
            if ("," in terminal or terminal.endswith("'")) and (
                suffix in _SOURCE_SUFFIXES or source_part or named_file or label
            ):
                raise ValueError("Referência ambígua: use aspas no caminho inteiro ou vírgula e espaço.")
        if (suffix in _SOURCE_SUFFIXES or source_part or (named_file and (suffix or name.startswith(".")))
                or not windows and PurePosixPath(name).name.casefold() == "go.mod"):
            tail = name[2:] if re.match(r"^[A-Za-z]:", name) else name
            if windows and any(char in tail for char in "?*:<>|"):
                raise ValueError("Caminho Windows inválido na pergunta.")
            paths.add(name)
            path_spans.append((start, end))
    cited = next(iter(paths)) if len(paths) == 1 else ""
    suffix = PurePosixPath(cited).suffix.casefold() if cited else ""
    if not paths and go_scope.casefold().endswith(".go"):
        suffix = ".go"
    scoped_proposal = (not paths and java_scope.casefold().endswith(".java")
                       and len(tuple(_NEW_JAVA_METHOD_PREFIX.finditer(question))) == 1
                       and not _NEW_JAVA_FILE_OR_CLASS.search(question))
    if scoped_proposal:
        suffix = ".java"
    method_requested = suffix in _EXPLICIT_FREE_FUNCTION_SUFFIXES and any(
        _IS_METHOD_LABEL.fullmatch(match[1]) for match in definitions
    )
    new_positions = set()
    if (suffix == ".py" and len(path_spans) == 1 and not isinstance(cited, _Frame)
            and (pair := _compared_names(question, path_spans[0]))):
        return (cited,), pair
    adjacent, explicit = _adjacent_target(question, path_spans, suffix) if len(paths) == 1 else ("", False)
    if (method_requested and "." not in adjacent
            or suffix == ".java" and _NEW_JAVA_METHOD_PREFIX.search(question)):
        adjacent = ""
    go_method = _qualified_reference(question, definitions, path_spans) if suffix == ".go" else ""
    if adjacent and not explicit and suffix == ".py":
        return tuple(paths), _adjacent_python_names(question, adjacent, path_spans)
    if adjacent:
        functions = {adjacent}
    elif go_method:
        functions = {go_method}
        if not paths:
            paths.add(go_scope)
    else:
        functions = set() if method_requested else _symbol_targets(
            question, path_spans, names, qualified, file_suffix=suffix,
            new_positions=new_positions if scoped_proposal else None,
        )
        # Only qualify a call the ordinary selector accepted outside a trace.
        # A prefix matching the file itself can name a module function.
        if suffix == ".py" and len(functions) == 1 and not isinstance(cited, _Frame):
            member, = functions
            if f".{member}()" in question:
                method = _qualified_reference(question, definitions, path_spans)
                if method and method.partition(".")[0] != PurePosixPath(cited).stem:
                    functions = {method}
    if new_positions:
        paths.add(java_scope)
    if max(len(paths), len(functions)) > MAX_FILES:
        raise ValueError(f"O lote aceita até {MAX_FILES} alvos. Reduza o escopo da pergunta.")
    names = _AdjacentNames if adjacent and not explicit else tuple
    return tuple(sorted(paths)), names(sorted(functions))
