"""The types that a question names: "o que é a classe Footer?" sends the declaration, its fields and its methods.

A type is not a function, so its question used to carry whole files that write the name, and often not the one that declares
it. The declaration is found in the text of the authorized files. A long type keeps its fields and the signatures of its
methods, and the short methods go whole while they fit.
"""
from __future__ import annotations

import ast
import time
from itertools import takewhile
from pathlib import PurePosixPath
from typing import NamedTuple

from . import lazy_re as re
from . import chat_context, name_definitions, question_focus, scope_lookup, snapshot
from .chat_context import SourceContext
from .context_callers import _MAX_HOMONYMS, _TINY_SCOPE, _called, _crowd_note, _definition_rows, _homonyms, _read_all, _same_name_note, _with_companions
from .engineering_context import is_test_path
from .languages import C_SUFFIXES
from .partial_sources import _attach_citations
from .privacy import privacy_flags
from .question_mentions import _ascii
from .review_order import _ASIDE
from .slicing import parse_source, physical_lines
from .source_layout import _masked

_SECONDS = 4.0
_MAX_NAMES = 6
_MOST_BYTES = 8 * 1024 * 1024
_WHOLE_BYTES = 6_000  # a type up to this size goes whole
_OTHER_BYTES = 2_500  # each homonym
_CROWD_BYTES = 1_000  # each one of a name with many declarations
_DOC_LINES = 12
_MOST_DOC_LINES = 150
_MAX_LINE = 2_000
_MOST_IN_FILE = 20  # a file does not declare one type more often. Text made to be slow would.
_KIND = (r"(?:classes?|class|structs?|estruturas?|tipos?|types?|interfaces?|enums?|traits?|m[oó]dulos?|modules?|records?|registros?|"
         r"protocolos?|protocols?|unions?|typedefs?|clase|classe|klasse|Klasse|estructura|structure|enumera[cç][aã]o)")
_AFTER_KIND = re.compile(rf"(?i:\b{_KIND})[ \t]+`?([A-Za-z_]\w*)(?:::|\.)?([A-Za-z_]\w*)?`?")
_BEFORE_KIND = re.compile(r"\b(_*[A-Z]\w+)[ \t]+(?:class|struct|type|interface|enum|trait|record)\b")
# After an acronym, a capitalized word ends a longer noun: `JSON Schema`.
_CAPITAL = re.compile(r"(?<=[\w,;:)`\"'][ \t])(?<![A-Z]{2}[ \t])(_*[A-Z][A-Za-z0-9_]{2,})(?![\w(]|\.\w|::)")
_NOUN_CAPITAL = re.compile(r"\b(?:[Nn][oa]|[Dd][oae]|[Ee]m|[oa]|the|in|of|with|com)[ \t]+(_*[A-Z][A-Za-z0-9_]{2,})(?![\w(]|\.\w|::|[ \t]+[A-Z])")
# `para que serve config?` names something without saying what it is. It counts only when the scope declares it. After an
# article the word is an ordinary one: `how does the session expire?` does not ask for a function called `session`. In
# Portuguese and Spanish the article also goes before a name (`como funciona o fechar?`), so there the word must end the phrase.
# Neither does the first word of a longer noun: `how does error handling work?` is not about a function called `error`.
_NAME = r"([A-Za-z_]\w{2,})(?![\w(/]|\.\w|::)"
_ENDS = r"(?=[ \t]*(?:[^\w \t]|$)|[ \t]+(?:and|or|in|from|for|to|with|when|if|on|at|by|that|which|used|called|please|step|again|here|\w+ly|" \
        r"e|ou|em|n[ao]s?|numa?|com|quando|se|para|por|que|ao|aqui|mesmo|passo|\w+mente|y|o|en|con|cuando|si|aqu[ií])\b)"
_NOUN = r"(?![ \t]+(?!(?:\w+ly|also|even|still|implement|reference|mention|increment|decrement)\b)(?:\w+(?:ing|ments?|tions?|sions?|ness|ity|ance|ence)|" \
        r"\w+[ \t]+(?:do|works?|mean|behave|fail|happen|get|look|flow|go|run|change|start|end|differ|relate|interact))\b)"
_FUNCTION = r"(?:fun[cç][aã]o|m[eé]todo|rotina|function|method|routine|funci[oó]n)"
_IMPLIED = re.compile(rf"(?i:\b(?:what|how)[ \t]+does[ \t]+(?!(?:the|an?)\b){_NAME}{_NOUN}|"
                      rf"\b(?:what[ \t]+is|explain|describe)[ \t]+(?!(?:the|an?)\b){_NAME}{_ENDS}|"
                      r"\b(?:o[ \t]+que[ \t]+(?:faz|[eé])|para[ \t]+que[ \t]+serve|como[ \t]+funciona|explique|explica|descreva|detalhe|"
                      r"qu[eé][ \t]+(?:es|hace)|para[ \t]+qu[eé][ \t]+sirve)[ \t]+"
                      rf"(?:(?!(?:os?|as?|uma?|el|las?|una?)\b)|(?:os?|as?|uma?|el|las?|una?)[ \t]+(?=\w+[ \t]*(?:[^\w \t]|$))){_NAME}{_ENDS}|"
                      rf"\b{_FUNCTION}[ \t]+(?!(?:que|para|com|d[aeo]s?|that|which|with|from|for|does|and)\b){_NAME}|\bthe[ \t]+{_NAME}(?=[ \t]+(?:function|method|routine)\b))")
# The same without a verb that names it: `qual a complexidade de parse?`, `parse pode falhar?`, `onde está definida parse?`, `is parse safe?`.
# There is no article, which would make the word an ordinary one, and the scope has to declare a function written just like it.
_STATE = (r"(?:[eé]|est[aá]|pode|trata|retorna|recebe|falha|lan[cç]a|devolve|precisa|deveria|deve|demora|altera|muda|is|can|returns?|handles?|throws?|"
          r"fails?|raises?|should|needs?|takes?|puede|devuelve|recibe|faz)")
_TRAIT = (r"(?:safe|unsafe|correct|slow|fast|thread|pure|idempotent|recursive|async|asynchronous|deprecated|ok|okay|right|wrong|buggy|broken|efficient|"
          r"needed|necessary|blocking|reentrant|deterministic|atomic|public|private|exported)")
_DECLARES = r"(?:func|function|def|fn|fun|sub|class|struct|interface|trait|enum|type|record|object|module|public|private|protected|static|const)"
_GOES_ON = r"(?:(?:e|mas|ent[aã]o|agora|ok|certo|and|but|so|now|then|y|pero)[ \t,]+){0,2}"
_SLOTS = tuple(re.compile(pattern) for pattern in (
    r"(?i:\b(?:complexidade|par[aâ]metros?|argumentos?|retorno|assinatura|comportamento|objetivo|prop[oó]sito|implementa[cç][aã]o|defini[cç][aã]o|"
    r"corpo|c[oó]digo|bugs?|erros?|falhas?|problemas?|complexity|parameters?|arguments?|signature|purpose|behaviou?r|implementation|definition|body|"
    rf"issues?|problems?)[ \t]+(?:de|em|of|in|with|com|en)[ \t]+{_NAME}\W*$)",
    rf"(?i:^\W*{_GOES_ON}(?:(?:por favor|please)[ \t,]+)?" r"(?:revise|revisa|review|simplifique|simplify|refatore|refactor|otimize|optimi[sz]e|documente|document|comente|"
    rf"analise|analy[sz]e|audite|audit|melhore|improve|corrija|conserte|fix|resuma|summari[sz]e)[ \t]+{_NAME}\W*$)",
    rf"(?i:\b(?:par[aâ]metros|argumentos|valores|valor|erros|exce[cç][oõ]es|tipo|parameters|arguments|values|errors)[ \t]+(?:que[ \t]+|does[ \t]+)?{_NAME}[ \t]+"
    r"(?:recebe|retorna|aceita|lan[cç]a|devolve|pode|espera|takes?|returns?|accepts?|throws?|expects?)\b)",
    r"(?i:\bonde[ \t]+(?:fica|(?:est[aá]|[eé]|foi)[ \t]+(?:definid|declarad|implementad|escrit)[ao]|est[aá])[ \t]+"
    rf"(?:{_FUNCTION}[ \t]+)?{_NAME}\W*$)",
    rf"(?i:\bonde[ \t]+{_NAME}[ \t]+(?:fica|(?:est[aá]|[eé]|foi)[ \t]+(?:definid|declarad|implementad|escrit)[ao])\W*$)",
    rf"(?i:\bwhere[ \t]+is[ \t]+{_NAME}(?:[ \t]+(?:defined|declared|implemented|located))?\W*$)",
    r"(?i:\b(?:que[ \t]+fait|comment[ \t]+fonctionne|[aà][ \t]+quoi[ \t]+sert|was[ \t]+macht|wie[ \t]+funktioniert|cosa[ \t]+fa|come[ \t]+funziona)[ \t]+"
    rf"{_NAME}\W*$)",
))
# In a conversation these often speak of a variable of the sources that are there: `por que error é nil?`.
_STATES = tuple(re.compile(pattern) for pattern in (
    rf"(?i:^\W*{_GOES_ON}(?:{_FUNCTION}[ \t]+)?{_NAME}[ \t]+{_STATE}\b)",
    rf"(?i:\b(?:por[ \t]*que|porque|quando|when|se|if|why)[ \t]+(?:does[ \t]+|is[ \t]+)?{_NAME}[ \t]+(?:{_STATE}|fail|return|throw|so)\b)",
    rf"(?i:\b(?:o[ \t]+que|oq|qu[eé]|what)[ \t]+(?:does[ \t]+)?{_NAME}[ \t]+(?:retorna|recebe|faz|devolve|aceita|lan[cç]a|espera|returns?|takes?|"
    r"accepts?|throws?|devuelve|recibe|hace)\b)",
    rf"(?i:^\W*is[ \t]+{_NAME}[ \t]+(?:\w+[ \t]+)?{_TRAIT}\b)",
    r"(?i:^\W*(?:(?:e|and|y|et|und)[ \t]+(?:(?:quanto[ \t]+)?(?:ao?|à)[ \t]+)?|(?:what|how)[ \t]+about[ \t]+))(_*[A-Z]\w{2,})\W*$",
))
_NO_SLOT = frozenset("""isso isto aquilo ele ela eles elas esse essa este esta esses essas quem qual quais que onde aonde como quando quanto quantos por porque
cada algo tudo nada este deste desse desta dessa nele nela dele dela aqui ali agora hoje sempre nunca tambem ainda mais menos muito what where which who whom whose why how when
there here this that these those they them she her his him its you your our everything something nothing anything all any some each every also still
never always codigo code projeto project repositorio repository arquivo file sistema system aplicacao app funcao function metodo method classe class""".split())
_PROPERTY = re.compile(r"[ \t]*@(?:(?:[\w.]+\.)?(?:cached_)?property|\w+\.(?:setter|getter|deleter))\b")
_NOTE = r"//|/\*|\*|#(?![ \t]*(?:include|define|if|endif|else|pragma)\b|\[)"
_COMMENT = re.compile(rf"[ \t]*(?:{_NOTE}|@Override\b)")
_ABOVE = re.compile(rf"[ \t]*(?:{_NOTE}|#\[|@[A-Za-z]|\[[A-Za-z])")  # comments, attributes and annotations
_PAIRS = re.compile(r"[{}()\[\];]")


class Type(NamedTuple):
    path: str
    name: str
    first: int
    last: int
    extends: bool  # a Swift extension: it adds to a type that another place declares


def asked(question):
    """(names that the question surely writes as code or after a word such as `class`, other capitalized words)."""
    after = [match[2] or match[1] for match in _AFTER_KIND.finditer(question)]
    named = [name for name in question_focus.named_words(question) if scope_lookup.split(name)[1] not in after]
    strong = [name for name in dict.fromkeys((*after, *named)) if len(name) > 2]
    known = {scope_lookup.split(name)[1] for name in strong}
    weak = [name for name in dict.fromkeys((*_CAPITAL.findall(question), *implied(question), *_slots(question))) if name not in known]
    return strong[:_MAX_NAMES], weak[:_MAX_NAMES]


def asked_types(question):
    """The types that a question names after a word such as `class`, or None. A follow-up with another one needs other sources."""
    after = [match[2] or match[1] for match in _AFTER_KIND.finditer(question)]
    return tuple(name for name in (*after, *_BEFORE_KIND.findall(question)) if len(name) > 2) or None


def implied(question):
    """The bare word that a question asks about, as in `explique fechar`."""
    return tuple(dict.fromkeys(match[match.lastindex] for match in _IMPLIED.finditer(question)))[:2]


def _slots(question, patterns=(*_SLOTS, *_STATES)):
    """The bare words that a question about one function has in the place of its name. They count only when the scope declares them."""
    if len(question) > 400:
        return ()
    found = (match[match.lastindex] for pattern in patterns if (match := pattern.search(question)))
    return tuple(dict.fromkeys(name for name in found if _ascii(name).casefold() not in _NO_SLOT))[:2]


def bare_names(question):
    """The ordinary words that stand where a question about one function or type has its name: not `o que é um mutex?`."""
    names = dict.fromkeys((*implied(question), *_slots(question), *_NOUN_CAPITAL.findall(question)))
    return tuple(name for name in names if not re.search(rf"(?i:\b(?:uma?|an?|una?)[ \t]+){re.escape(name)}\b", question))[:3]


def asked_bare(question):
    """The names of `bare_names` that a follow-up surely asks about, or None. Another one can need other sources."""
    if _after_article(question):
        return None
    named = (*implied(question), *_slots(question, _SLOTS), *(name for name in _slots(question, _STATES) if name[0].isupper()))
    return tuple(dict.fromkeys(named))[:2] or None


def implied_function(index, _names, question, sent=""):
    """The function that a question names without parentheses, as in `o que faz fechar?`, when the scope has it.

    `como funciona o config?` is less clear. A name that only the tests declare, or that many places declare, is there an
    ordinary word, and the files about it answer better. A follow-up about a function that was already `sent` keeps its sources.
    """
    words = implied(question)
    less_clear = not words or bool(sent)
    words = (asked_bare(question) or ()) if sent else words or _slots(question) or tuple(dict.fromkeys(_CAPITAL.findall(question)))[:2]
    if sent and any(_in_the_sources(word, sent) for word in words):
        return None
    found = words and (_homonyms(index, words) or _called(index, words, " ".join(f"`{word}`" for word in words), required=False)) or None
    if found is not None and all(word.isupper() for word in words) and found[0].leaf not in words:
        return None  # `how does DNS work?` is about a subject, unless the code declares the name like that
    if found is None or not less_clear and not _after_article(question):
        return found
    target, _source, others, crowd = found
    if crowd or less_clear and target.leaf not in words or not implied(question) and _is_a_subject(index, found):
        return None
    return None if all(is_test_path(item.path) for item in (target, *(item for item, *_ in others))) else found


def _is_a_subject(index, found):
    """Whether an ordinary word means more than the function called like it, as `session` in `why does session fail?`.

    A file or a type also has the name, the project only declares a property, or only an example declares the function in a
    file that can go. Then the files about the word answer, as they do when no function has it.
    """
    target, source, others, _crowd = found
    word, places = target.leaf, [(target, source), *((item, text) for item, _, text in others)]
    held = {flag["path"] for flag in privacy_flags({item.path: text for item, text in places})}
    aside = _ASIDE - set(index.scope.casefold().split("/"))
    if all(item.path in held or aside & set(item.path.casefold().split("/")[:-1]) for item, _ in places):
        return True
    if not word.islower():
        return False
    files = {path for path in name_definitions.readable(index) if PurePosixPath(path).stem.strip("_").casefold() in {word, f"{word}s"} and not is_test_path(path)}
    if files and not any(item.path in files and not item.owner for item, _ in places) or all(_is_property(item, text) for item, text in places):
        return True
    return any(not is_test_path(path) for path, _ in name_definitions.find(index, word[0].upper() + word[1:]).locations)


def _is_property(item, source):
    """Whether a decorator of Python makes this method an attribute. The definition begins at its decorators."""
    decorators = takewhile(lambda line: line.lstrip().startswith("@"), physical_lines(source)[item.first - 1:])
    return item.path.casefold().endswith(".py") and any(_PROPERTY.match(line) for line in decorators)


def _in_the_sources(word, text):
    """Whether the sources declare the name or use it as a variable. A function that they only call is another subject."""
    name = rf"(?<![\w$.]){re.escape(word)}\b"
    shown = re.compile(rf"\b{_DECLARES}\b[^={{]*{name}|{name}(?![ \t]*(?:\(|[<\[][\w,. *]{{0,80}}[>\]]\(|!\())")
    lines = (line.partition("|") for line in text.split("\n") if word in line and len(line) <= _MAX_LINE)
    return any(number.strip().isdecimal() and shown.search(code) for number, _, code in lines)


def _after_article(question):
    return any(re.search(r"(?i:\b(?:os?|as?|uma?|el|las?|una?))[ \t]+\w+$", match[0]) for match in _IMPLIED.finditer(question))


def types(path, source, name, *, associated=False):
    """The declarations of a type with this name in one file, in source order. `associated` ones are lines of a Rust `impl`."""
    suffix = PurePosixPath(path).suffix.casefold()
    if suffix == ".py":
        return _python(path, source, name)
    rows = _masked(suffix, source)
    if not rows:
        return []
    found = [(line, kind) for line, kind in name_definitions._types(rows, name, False) if associated or not _associated(suffix, rows[line - 1])]
    lines = {line for line, _ in found}
    if suffix in C_SUFFIXES:
        found += [(line, kind) for line, kind in name_definitions._c_names(rows, source.split("\n"), name, False)
                  if kind == "type" and line not in lines]
    result = []
    for line, _ in found[:_MOST_IN_FILE]:
        first, last = _ruby_end(rows, line) if suffix == ".rb" else _span(rows, line, name)
        result.append(Type(path, name, first, last, re.match(r"[ \t]*(?:\w+[ \t]+)*extension\b", rows[line - 1]) is not None))
    return sorted(set(result), key=lambda item: item.first)


def _python(path, source, name):
    # The parser is slow, and a common word is in hundreds of files that declare no class with it.
    if not re.search(rf"\bclass[\s\\]++{re.escape(name)}\b", source):
        return []
    try:
        tree = parse_source(source)
    except (SyntaxError, ValueError, RecursionError, OverflowError, MemoryError):
        return []
    return [Type(path, name, min([node.lineno, *(item.lineno for item in node.decorator_list)]), node.end_lineno, False)
            for node in ast.walk(tree) if isinstance(node, ast.ClassDef) and node.name == name]


def _associated(suffix, row):
    """`type Output = u8;` inside an `impl` of Rust names a part of a trait, not a type of its own."""
    return suffix == ".rs" and re.match(r"[ \t]+type\b", row) is not None


def _ruby_end(rows, line):
    indent = len(rows[line - 1]) - len(rows[line - 1].lstrip())
    if re.search(r"(?:;|\b)[ \t]*end\b[ \t]*$", rows[line - 1]):
        return line, line
    for number in range(line + 1, len(rows) + 1):
        row = rows[number - 1]
        if row.strip() and len(row) - len(row.lstrip()) <= indent:
            return line, number if row.strip().startswith("end") else number - 1
    return line, len(rows)


def _span(rows, line, name):
    """(first, last line) of a declaration with braces, or of one that ends in a `;` or with its line."""
    if (closing := re.match(r"\}", rows[line - 1])) and name in rows[line - 1]:  # `} item;` ends a typedef
        depth = 0
        for number in range(line, 0, -1):
            row = rows[number - 1]
            for char in reversed(re.findall(r"[{}]", row[:closing.end()] if number == line else row)):
                depth += (char == "}") - (char == "{")
                if not depth and char == "{":
                    before = rows[number - 1].partition("{")[0].strip()
                    return (number if before or number == 1 else number - 1), line
        return line, line
    depth, parens = 0, 0
    start = rows[line - 1].find(name)
    for number in range(line, min(len(rows), line + 5_000) + 1):
        row = rows[number - 1]
        if len(row) > _MAX_LINE:
            return line, max(line, number - 1)
        for char in _PAIRS.findall(row, max(start, 0) if number == line else 0):
            if char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth <= 0 and not re.match(r"\s*[|&]", "\n".join(rows[number:number + 2])):
                    return line, number
            elif char in "([":
                parens += 1
            elif char in ")]":
                parens -= 1
            elif char == ";" and not depth and parens <= 0:
                return line, number
        if not depth and parens <= 0 and not _goes_on(rows, number):
            return line, number
    return line, line


def _goes_on(rows, number):
    """Whether a declaration without its body yet continues on the next line with code."""
    row = rows[number - 1].rstrip()
    after = next((text.strip() for text in rows[number:number + 4] if text.strip()), "")
    return row.endswith((",", ":", "=", "|", "&", "<", "->")) or row.strip() == "where" or bool(
        re.match(r"(?:[{:|&<(=]|(?:extends|implements|where|with|permits|final|sealed|struct|interface)\b)", after))


def _rows(item, source, limit):
    """({line: text}, whether something was left out) of a type within a number of bytes, always its first lines."""
    lines = physical_lines(source)
    size = lambda numbers: sum(len(lines[n - 1].encode("utf-8")) + 7 for n in numbers)
    found = question_focus.definitions(item.path, source)
    inside = [d for d in found if item.first <= d.first and d.last <= item.last]
    # Go, Rust and C++ write the methods after the type. An opening such as `impl Item {` goes with them.
    outside = [d for d in found if d.owner == item.name and d not in inside]
    whole = [n for n in range(item.first, item.last + 1) if n <= len(lines) and lines[n - 1].strip()]
    bodies = {n for d in inside for n in range(d.signature_end + 1, d.last + 1)}
    chosen = _documentation(lines, item.first) + whole
    cut = size(chosen) > limit
    if cut:
        chosen = [n for n in chosen if n not in bodies and (not _COMMENT.match(lines[n - 1]) or n < item.first)]
        while len(chosen) > 1 and size(chosen) > limit:
            chosen.pop()
    used, numbers = size(chosen), set(chosen)
    for method in sorted(outside, key=lambda d: d.first):
        signature = [n for n in range(method.start, method.signature_end + 1) if lines[n - 1].strip()]
        if used + size(signature) > limit:
            cut = True
            break
        numbers.update(signature)
        used += size(signature)
    for method in sorted([*(inside if cut else ()), *outside], key=lambda d: (d.last - d.first, d.first)):
        body = [n for n in range(method.first, method.last + 1) if lines[n - 1].strip() and n not in numbers]
        if method.first not in numbers or used + size(body) > limit:
            cut = cut or bool(body)
            continue
        numbers.update(body)
        used += size(body)
    return {n: lines[n - 1] for n in sorted(numbers)}, cut


def _documentation(lines, first):
    """The beginning of the comment right above a declaration, where the summary is, and its annotations."""
    start = first
    while start > 1 and first - start < _MOST_DOC_LINES and _ABOVE.match(lines[start - 2]) and len(lines[start - 2]) <= 300:
        start -= 1
    above = [n for n in range(start, first) if lines[n - 1].strip(" \t*/#")]
    return [n for position, n in enumerate(above) if position < _DOC_LINES or lines[n - 1].lstrip().startswith(("@", "[", "#["))]


def _files(index, names, path, deadline):
    """{path: text} of the files up to the size of an excerpt that write one of the names, or None out of time."""
    entries = {name: entry for name, entry in name_definitions.readable(index, path).items()
               if entry.size <= scope_lookup.MAX_EXCERPT_FILE_BYTES and name_definitions.understood(name)}
    small = [name for name in entries if name in index.entries]
    if not scope_lookup.exceeds_capture(index, small):
        # One capture holds the scope. Only the files above its limit need another look.
        texts = _read_all(index, small) or {}
        entries = {name: entry for name, entry in entries.items() if name not in index.entries}
        return texts | (_scanned(index, names, entries, deadline) or {}) if entries else texts
    return _scanned(index, names, entries, deadline)


def _scanned(index, names, entries, deadline):
    if not scope_lookup._scannable(entries):
        return None
    word = re.compile(rb"(?<![\w$])(?:" + b"|".join(re.escape(name.encode("utf-8")) for name in names) + rb")(?![\w$])")
    texts, used = {}, 0
    for name, contents in snapshot.scan(index, entries, deadline):
        if word.search(contents) and (text := snapshot.text_of(contents)[0]) is not None:
            used += len(contents)
            if used > _MOST_BYTES:
                return None
            texts[name] = text
    return texts


def _rank(item, blocked):
    return item.path in blocked, item.extends, item.last == item.first, is_test_path(item.path), item.path.count("/"), item.path, item.first


def select(index, revision, budget, question, path=None):
    """The context of the types that the question names, or None when it names none or a function comes first."""
    if path is None and sum(entry.size for entry in index.entries.values()) <= _TINY_SCOPE:
        return None
    try:
        found = _find(index, question, path)
    except Exception:  # noqa: BLE001 - a refinement over untrusted text: the previous route answers instead
        return None
    return found and _context(revision, budget, *found)


def _find(index, question, path):
    deadline = time.monotonic() + _SECONDS
    strong, weak = asked(question)
    if not strong and not weak:
        return None
    names = [scope_lookup.split(name) for name in (*strong, *weak)]
    texts = _files(index, [leaf for _, leaf in names], path, deadline)
    if not texts:
        return None
    chosen, functions = [], []
    for owner, name in names if strong else names[len(strong):]:
        if time.monotonic() >= deadline:
            return None
        writing = {file: source for file, source in texts.items() if name in source}
        methods = [d for file, source in writing.items() for d in question_focus.definitions(file, source)
                   if d.leaf == name and d.owner == owner] if owner else []
        found = [] if methods else (
            [item for file, source in writing.items() for item in types(file, source, name)]
            or [item for file, source in writing.items() if file.endswith(".rs") for item in types(file, source, name, associated=True)])
        if found:
            chosen.append((name, found))
            continue
        same = methods or [d for file, source in writing.items() for d in question_focus.definitions(file, source) if d.leaf == name]
        if same and not chosen:
            return None  # The question is about a function first. Its own route brings what it depends on.
        functions += same[:_MAX_HOMONYMS]
    return (chosen, functions, texts) if chosen else None


def _context(revision, budget, chosen, functions, texts):
    blocked = {file for file, source in texts.items() if privacy_flags({file: source})}
    ordered, notes = [], []
    for name, found in chosen:
        found = sorted(found, key=lambda item: _rank(item, blocked))
        if len(found) > _MAX_HOMONYMS:
            notes.append(_crowd_note(len(found), name))
        ordered.append(found[:_MAX_HOMONYMS])
    target = ordered[0][0]
    chat_context._refuse_secrets({target.path: texts[target.path]})
    limit = min(budget, _WHOLE_BYTES + _OTHER_BYTES)
    rows, cut = _rows(target, texts[target.path], limit)
    context = _block(revision, target, rows)
    while context.size_bytes > budget and len(rows) > 1:
        rows, cut = dict(list(rows.items())[:len(rows) * 3 // 4]), True
        context = _block(revision, target, rows)
    if context.size_bytes > budget:
        return None
    others = [item for group in ordered for item in group if item is not target and item.path not in blocked]
    companions, each = [], _OTHER_BYTES if len(chosen[0][1]) <= _MAX_HOMONYMS else _CROWD_BYTES
    for item in others:
        part, short = _rows(item, texts[item.path], _WHOLE_BYTES if item.name != target.name else each)
        companions.append((item, part, texts[item.path]))
        cut = cut or short
    context = _with_companions(context, companions, budget, role="tipo")
    if functions:
        context = _with_companions(context, [(d, _definition_rows(texts[d.path], d), texts[d.path]) for d in functions if d.path not in blocked], budget)
    sent = [(item.path, item.name) for item in (target, *others) if item.path in context.paths]
    if not notes:
        notes.append(_same_name_note(sent))
    if cut:
        notes.append(f"tipo longo, métodos fora das fontes ou só pela assinatura: {target.name}")
    note = "\n".join(filter(None, notes))
    noted = _attach_citations(context, note, "", ()) if note else context
    return noted if noted.size_bytes <= budget else context


def _block(revision, item, rows):
    text = chat_context._numbered_source(f"tipo: {item.name}", {"path": item.path, "lines": sorted(rows.items())})
    return SourceContext(revision, (item.path,), text, tuple(sorted(rows)))
