"""Tell when a question is about what changed: a commit, the last ones, the branch, or edits without a commit."""
from __future__ import annotations

from typing import NamedTuple

from . import lazy_re as re
from .question_usage import _folded


class Changes(NamedTuple):
    kind: str  # "commit", "last", "since", "days" or "pending"
    value: str = ""  # a revision, a number of commits, the base ("" finds it), days back or "week", or "explicit"


# Matched without accents and in lower case, with every position kept.
_NUMBERS = {word: str(number) for number, words in enumerate((
    "dois duas two dos deux zwei due", "tres three trois drei tre", "quatro four cuatro quatre vier", "cinco five cinq funf",
    "seis six sechs", "sete seven siete sept sieben", "oito eight ocho huit acht", "nove nine nueve neuf neun",
    "dez ten diez dix zehn"), 2) for word in words.split()}
_COUNT = r"(\d{1,3}|" + "|".join(_NUMBERS) + ")"
_LAST = (r"(?:ultim[ao]s?|derni(?:er|ere)s?|letzten?|last|latest|(?:most\s+)?recent|newest|ultimi)")
_COMMIT = r"commits?"
_LAST_MANY = re.compile(rf"\b{_LAST}\s+{_COUNT}\s+{_COMMIT}\b|\b{_COUNT}\s+{_LAST}\s+{_COMMIT}\b")
_LAST_ONE = re.compile(rf"\b{_LAST}\s+commit\b|\bcommit\s+(?:mais\s+recente|atual|mas\s+reciente|actual|le\s+plus\s+recent)\b|"
                       rf"\b{_LAST}\s+(?:mudancas?|alteraco?(?:es|ao)|modificaco?(?:es|ao)|changes?|modifications?|cambios?|anderungen)\b|"
                       r"\b(?:mudancas|alteracoes|modificacoes|cambios)\s+(?:mais\s+|mas\s+)?recientes?\b|"
                       r"\b(?:mudancas|alteracoes|modificacoes)\s+(?:mais\s+)?recentes?\b")
_THIS_ONE = re.compile(r"\b(?:o|este|esse|neste|nesse|deste|desse|meu|the|this|that|my|el|mi|ce|le|mon|den|diesen?)\s+commit\s*(?:[?.!,;:]|$)")
_REVISION = r"(HEAD(?:[~^]\d{0,3}){0,4}|[0-9a-fA-F]{7,64})"
_NAMED = re.compile(rf"\bcommit\s+`?{_REVISION}`?(?![\w.~^/-])", re.IGNORECASE)
_HEAD = re.compile(r"(?<![\w./-])`?(HEAD(?:[~^]\d{0,3}){1,4})`?(?![\w.~^/-])")
_REF = r"`?([A-Za-z0-9][\w./-]*(?:[~^]\d{0,3}){0,4})`?"
_ARTICLES = r"(?:(?:a|o|as|os|the|la|le|el|da|do|de|versao|version|tag|branch|ramo|rama|release|commit)\s+)*"
_SINCE = re.compile(rf"\b(?:desde|since|depuis|seit|a\s+partir\s+d[aeo])\s+{_ARTICLES}{_REF}")
_AGAINST = re.compile(r"\b(?:em\s+relacao\s+(?:a|ao)|compar\w*\s+(?:a|ao|com|to|with|con|avec|mit)|contra|against|versus|vs\.?|"
                      rf"relative\s+to|par\s+rapport\s+a|respecto\s+(?:a|de)|gegenuber)\s+{_ARTICLES}"
                      r"`?((?:origin/)?(?:main|master|develop|dev|trunk))`?(?![\w/-])")
_BRANCH = re.compile(r"\b(?:minha|meu|est[ae]|ess[ae]|n?est[ae]|n?ess[ae]|dest[ae]|dess[ae]|[an]a|da|my|this|the|our|current|mi|ma|"
                     r"cette|diesen?)\s+(?:(?:atual|current|feature|git)\s+)?(?:branch|ramo|rama|branche|pr|pull\s+request|merge\s+request)\b")
_THINGS = (r"(?:mudancas?|alteraco(?:es)|alteracao|modificaco(?:es)|modificacao|changes?|edits?|modifications?|cambios?|"
           r"anderungen|modifiche)")
_PENDING = re.compile(r"\b(?:sem\s+commit|sin\s+commit|sans\s+commit|(?:ainda\s+)?nao\s+com+it\w*|uncommitted|un-committed|"
                      r"not\s+(?:yet\s+)?committed|unstaged|pendentes?\s+de\s+commit|non\s+com+it\w*)\b|"
                      rf"\b(?:working\s+(?:tree|copy|directory)|staged|locais|local|pendentes?|pending)\s+{_THINGS}|"
                      rf"\b{_THINGS}\s+(?:locais|staged|pendentes?|(?:in|on)\s+(?:the|my)\s+working\s+(?:tree|copy))\b")
_MINE = re.compile(rf"\b(?:minhas?|meus?|nossas?|my|our|mis?|mes|meinen?|le\s+mie)\s+(?:\w+\s+){{0,2}}?{_THINGS}\b|"
                   r"\bo\s+que\s+(?:eu\s+)?(?:mudei|alterei|modifiquei)\b|\bwhat\s+(?:did\s+i\s+change|i\s+changed)\b")

_ONLY_DIFF = re.compile(r"^\W*(?:git\s+diff|diff)\W*$")

_DAY = (r"(?:(?P<today>hoje|today|hoy|aujourd'hui|heute|oggi)|(?P<yesterday>ontem|yesterday|ayer|hier|gestern|ieri)|"
        r"(?P<week>(?:n?est[ae]|this|cette|diese)\s+(?:semana|week|semaine|woche))|"
        r"(?P<lastweek>(?:ultima|last|past|derniere|letzte)\s+(?:semana|week|semaine|woche)|semana\s+passada|semana\s+pasada)|"
        rf"(?:ultim[oa]s|last|past|derniers|letzten)\s+(?P<days>{_COUNT})\s+(?:dias|days|jours|tagen?)|"
        rf"(?P<ago>{_COUNT})\s+(?:dias\s+atras|days\s+ago))")
_WHAT = rf"(?:mud\w*|alter\w*|chang\w*|cambi\w*|commits?|{_THINGS}|geandert|change)"
_DATED = re.compile(rf"\b{_WHAT}\b[^.?!\n]{{0,60}}?\b{_DAY}\b|\b{_DAY.replace('?P<', '?P<b_')}\b[^.?!\n]{{0,60}}?\b{_WHAT}\b")

# The commit has to be the subject. "Onde o último commit é lido?" is about code that handles commits.
_EFFECT = (r"(?:mud\w*|alter\w*|modific\w*|chang\w*|afet\w*|affect\w*|afect\w*|quebr\w*|break\w*|broke\w*|impact\w*|introdu\w*|"
           r"cambi\w*|rompe\w*|ander\w*|geandert|melhor\w*|improv\w*|pior\w*)")
_ABOUT = re.compile(rf"\b(?:{_EFFECT}|revis\w*|review\w*|analis\w*|analy[sz]\w*|avali\w*|audit\w*|expli\w*|explain\w*|resum\w*|"
                    r"summar\w*|descrev\w*|describ\w*|mostr\w*|show\w*|list\w*|confer\w*|confir\w*|check\w*|verific\w*|corrig\w*|"
                    r"fix\w*|fez|faz|fazem|does|did|do|hizo|hace|bugs?|erros?|errors?|errado|wrong|problem\w*|issues?|falhas?|"
                    r"regress\w*|riscos?|risks?|segur\w*|secur\w*|vulnerab\w*|test\w*|acha|think|opini\w*|aprov\w*|approv\w*|merge|"
                    r"diff|certo|corret\w*|correct\w*|right|pruf\w*|uberpruf\w*|erklar\w*|fasse?|zeig\w*|fallos?|tem|ha|hay|"
                    r"contem|inclui\w*|includes?|contains?|what\s+is\s+in|what\'s\s+in|compar\w*|olh\w*|veja|look|see|ver|leia|read)\b")
_PLACE = re.compile(r"^\W*(?:onde|aonde|donde|where|wo|ou\s+est|em\s+que\s+(?:arquivo|lugar|funcao)|qua(?:l|is)\s+(?:\w+\s+)?"
                    r"(?:funcao|funcoes|metodos?|arquivos?|classes?|modulos?)|which\s+(?:functions?|methods?|files?|class(?:es)?|modules?)|"
                    r"quem|who)\b")
_MANNER = re.compile(r"^\W*(?:como|how|wie|comment|cuando|quando|when|por\s+que|why)\b")
_HANDLER = re.compile(r"\b(?:funcao|metodo|classe|codigo|comando|function|method|class|code|command|funcion|clase|codigo)\s+"
                      r"(?:\S+\s+)?(?:que|that|which|para|to|responsavel|responsible)\b")
_SHORT_WORDS = 6


def _is_subject(folded: str) -> bool:
    if _HANDLER.search(folded):
        return False
    if _PLACE.match(folded) or _MANNER.match(folded):
        # "Por que aparece 'uncommitted changes'?" names the changes without asking what they do.
        return re.search(rf"\b{_EFFECT}\b", re.sub(rf"\b{_THINGS}\b", " ", folded)) is not None
    return _ABOUT.search(folded) is not None or len(folded.split()) <= _SHORT_WORDS


def _days(match) -> Changes:
    found = {name.removeprefix("b_"): value for name, value in match.groupdict().items() if value}
    if "week" in found:
        return Changes("days", "week")
    count = found.get("days") or found.get("ago")
    return Changes("days", _NUMBERS.get(count, count) if count else "0" if "today" in found else "1" if "yesterday" in found else "7")


def asked_changes(question: str) -> Changes | None:
    """What the question asks the changes of, or None when it asks about the code as it is."""
    folded = _folded(question)
    if _ONLY_DIFF.match(folded):
        return Changes("pending")
    if not _is_subject(folded):
        return None
    if match := _PENDING.search(folded):
        return Changes("pending", "explicit")
    if match := _NAMED.search(question) or _HEAD.search(question):
        if not _SINCE.search(folded[:match.end()]):
            return Changes("commit", match[1])
    if match := _LAST_MANY.search(folded):
        count = match[1] or match[2]
        count = _NUMBERS.get(count, count).lstrip("0")
        return Changes("last", count) if count else None
    if match := _DATED.search(folded):
        return _days(match)
    for pattern in (_AGAINST, _SINCE):
        if match := pattern.search(folded):
            start, end = match.span(1)
            return Changes("since", question[start:end].rstrip("."))
    if _LAST_ONE.search(folded) or _THIS_ONE.search(folded):
        return Changes("last", "1")
    if _BRANCH.search(folded):
        return Changes("since")
    return Changes("pending") if _MINE.search(folded) else None
