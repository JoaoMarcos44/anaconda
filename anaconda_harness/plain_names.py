"""Put backticks around the ordinary words that are functions of the project: "compare New e Default" names two of them.

A name with parentheses, underscores or backticks is code for every route. An ordinary word only counts here when it stands in
the place of a name and the scope declares a function or a type written just like it. The question that goes to the model is
never changed: the backticks only guide the search for the sources.
"""
from __future__ import annotations

from collections import OrderedDict
import hashlib

from . import lazy_re as re
from . import name_definitions
from .question_mentions import _code_like
from .question_usage import _folded
from .type_context import _NO_SLOT

_LONGEST = 600
_MOST_KNOWN = 256
_KNOWN: OrderedDict[tuple, bool] = OrderedDict()
_THING = r"(?:(?:funcao|funcoes|metodos?|classes?|functions?|methods?|class|funcion|funciones)\s+)?"
_NAME = rf"(?:(?:a|o|as|os|the|el|la)\s+)?{_THING}`?([a-z_$][\w$]*(?:(?:\.|::)[a-z_$][\w$]*)?)`?(?:\(\))?"
_AND = r"(?:\s*,\s*|\s+(?:e|and|com|with|to|ou|or|vs\.?|versus|y|et|und|contra|against|ao?)\s+)"
# Matched without accents and in lower case, with every position kept.
_PAIRS = tuple(re.compile(pattern) for pattern in (
    rf"\b(?:compar\w*|diferenc\w*|difference|relac\w*|relation\w*|semelhanca\w*|similarit\w*)\s+(?:(?:de|entre|between|of)\s+)?{_NAME}{_AND}{_NAME}",
    rf"\b(?:explique|explica|explain|descreva|describe|detalhe|fazem|what\s+do|revise|review|mostre|show)\s+{_NAME}(?:\s*,\s*|\s+(?:e|and|y|et|und)\s+){_NAME}",
    rf"^\W*{_NAME}\s+(?:vs\.?|versus|ou|or|e|and)\s+{_NAME}",
    rf"\b(?:usar|uso|use|using|preferir|prefer|escolher|choose|chamar|call)\s+{_NAME}\s+(?:em\s+vez\s+d[eoa]|ao\s+inves\s+d[eoa]|instead\s+of|over|"
    rf"rather\s+than|ou|or|e|and)\s+{_NAME}",
    rf"^\W*(?:does\s+)?{_NAME}\s+(?:chama|usa|calls?|uses?|invoca|invokes?|depende\s+d[eoa]|depends?\s+on)\s+{_NAME}\W*$",
    rf"^\W*(?:is\s+)?{_NAME}\s+(?:(?:e|eh|is|sao|are)\s+)?(?:mais\s+\w+|igual|equivalente|parecid[ao]|diferente|melhor|pior|the\s+same|similar|equivalent|"
    rf"different|better|faster|slower|worse)\s+(?:(?:do\s+)?que|ao?|de|as|to|than|from)\s+{_NAME}",
))
_ORDERS = tuple(re.compile(pattern) for pattern in (
    r"\b(?:refator\w*|refactor|renomei\w*|rename|melhor\w*|improve|otimiz\w*|optimi[sz]e|simplifi\w*|corrij\w*|consert\w*|fix|mud\w*|alter\w*|change|modif\w*|"
    r"atualiz\w*|update|document\w*|test[ea]?|remov\w*|delete|apagu\w*|reescrev\w*|rewrite|extrai\w*|extract|divid\w*|split|convert\w*|aceler\w*|"
    rf"make|faca|deixe)\s+{_NAME}",
    rf"\b(?:em|na|no|in|to|de|da|do|of|para|for|dentro\s+de|inside)\s+{_NAME}(?=\W*$|\s*[,.;:]|\s+(?:para|to|que|so|com|with|quando|when|e|and|se|if)\b)",
))


def declared(index, name: str) -> bool:
    """Whether the scope declares a function or a type written just like this word."""
    # Two policies can select the same number of files with different declarations.
    paths = hashlib.sha256()
    for path in name_definitions.readable(index):
        paths.update(path.encode("utf-8") + b"\0")
    key = index.repo, index.commit, index.scope, paths.digest(), name
    if key not in _KNOWN:
        found = name_definitions.find(index, name.replace(".", "::"))
        _KNOWN[key] = bool(found.locations or found.methods)
        while len(_KNOWN) > _MOST_KNOWN:
            _KNOWN.popitem(last=False)
    return _KNOWN[key]


def _marked(question, spans):
    for start, end in sorted(spans, reverse=True):
        question = f"{question[:start]}`{question[start:end]}`{question[end:]}"
    return question


def _is_code(question, start, end):
    around = question[start - 1:start] == "`" or question[end:end + 2] == "()"
    return around or "." in question[start:end] or ":" in question[start:end] or _code_like(question[start:end], False)


def quoted(question: str, read_index) -> str:
    """The question with the two functions that it compares marked as code. `read_index` runs only when it can name them."""
    if len(question) > _LONGEST:
        return question
    folded, index = _folded(question), None
    for pattern in _PAIRS:
        if (match := pattern.search(folded)) is None or any(name in _NO_SLOT for name in match.groups()):
            continue
        spans = [match.span(number) for number in (1, 2)]
        plain = [span for span in spans if not _is_code(question, *span)]
        if not plain:
            return question
        index = index or read_index()
        if all(declared(index, question[start:end]) for start, end in plain):
            return _marked(question, plain)
    return question


def quoted_request(request: str, index) -> str:
    """A patch request with the functions that it names marked as code, as in `refatore New`."""
    folded, spans = _folded(request[:_LONGEST]), set()
    for pattern in _ORDERS:
        for match in list(pattern.finditer(folded))[:8]:
            start, end = match.span(1)
            if match[1] not in _NO_SLOT and len(match[1]) > 2 and not _is_code(request, start, end) and declared(index, request[start:end]):
                spans.add((start, end))
    return _marked(request, spans)
