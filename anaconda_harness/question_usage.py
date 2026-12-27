"""Tell when a question asks who uses a name: who calls it, where it is used or what a change to it breaks."""
from __future__ import annotations


from . import lazy_re as re
from .question_mentions import _CALLED, _DEFINITION_SUFFIXES, _ascii, _mentions

# Matched on the question without accents, in lower case and with every position kept.
_USE = (r"(?:cham|invoc|us|utiliz|import|consom|consum|execut|depend|referenc|llam|call|invok|import|refer|appell|utilis|"
        r"invoqu|chiam|utilizz)")
_FORMS = r"(?:a|am|amos|an|e|em|en|es|s|ent|ano|ing|ed|ada|adas|ado|ados|ee|ees|es|ata|ate|ati|ato)?"
_VERB = rf"\b{_USE}{_FORMS}\b"
_THINGS = (r"(?:funco?es|metodos?|arquivos?|lugares?|modulos?|partes?|classes?|pontos?|testes?|trechos?|servicos?|telas?|"
           r"funciones|archivos|clases|functions?|methods?|files?|places?|modules?|parts?|tests?|fonctions?|fichiers?|"
           r"funzioni|metodi|funktionen|methoden|dateien)")
# The name comes after these: "quem chama total()". In "o que total() chama" it is the caller.
_BEFORE_NAME = tuple(re.compile(pattern) for pattern in (
    rf"\b(?:quem|quien|quienes|who|qui|chi)\s+(?:\w+\s+){{0,2}}?{_VERB}",
    r"\bwer\s+(?:ruft|benutzt|verwendet|nutzt)\b",
    r"\bwhat\s+(?:else\s+)?(?:calls|uses|invokes|imports|references)\b",
    rf"\b(?:quais|que|qual|quantos|quantas|cuales|cuantos|cuantas|which|what|how many|quelles?|quels?|quali|welche)\s+"
    rf"(?:\w+\s+)?{_THINGS}\s+(?:\w+\s+)?(?:{_VERB}|rufen|benutzen|verwenden)",
    r"\b(?:chamadores|chamadas|usos|usuarios|referencias|llamadas|callers|usages|uses|references|call\s*sites|appelants|"
    r"chiamanti|aufrufer)\s+(?:a|de|do|da|para|of|to|for|del|di|von)\b",
    r"\b(?:quem|o que|what|que|quien)\s+(?:depende|depends)\s+(?:de|do|da|on)\b",
))
# How to use it: the calls that the project already has are the best examples. An ordinary word here is more often a subject.
_HOW_TO_USE = tuple(re.compile(pattern) for pattern in (
    r"\b(?:exemplos?|ejemplos?|examples?)\s+(?:(?:de|do|of|on|for|how|como)\s+){0,2}(?:to\s+)?(?:uso|usar|chamada|chamar|using|usage|use|calling|call|llamar)\b",
    r"^\W*(?:como|how)\s+(?:(?:eu|se|do|i|we|to|can|should|devo|posso)\s+){0,3}(?:uso|usar|usa|use|chamar|chamo|chama|call|utilizar|utilizo)\b",
    r"\b(?:usage|use)\s+examples?\s+(?:of|for)\b",
))
# "Who calls it?" needs exactly one preceding symbol to identify the callee.
_ITS_CALLERS = re.compile(
    r"\b(?:and|also|then|e|tambem|depois)\s+(?:(?:list|show|identify|liste|mostre|identifique)\s+)?"
    r"(?:its (?:callers|call sites)|who (?:calls|invokes|uses) (?:it|this function)|seus chamadores|"
    r"quem (?:[ao] (?:chama|invoca|usa)|(?:chama|invoca|usa) (?:essa|esta) funcao))\b")
# Here even an ordinary word such as "total" has a subject, a source file and a caller clause.
_CITED_SUBJECT = re.compile(
    r"^[ \t]*(?:explain|how does|what does|explique|explica|como funciona|o que faz)[ \t]+"
    r"(?:(?:(?:the|a|o)[ \t]+)?(?:function|funcao|method|metodo)[ \t]+)?"
    r"(?P<tick>`?)(?P<name>[^\W\d]\w{0,79})(?:\(\))?(?P=tick)[ \t]+"
    r"(?:in|from|em|no|na)[ \t]+(?:(?:the|o)[ \t]+)?(?:(?:file|arquivo)[ \t]+)?"
    r"(?P<quote>[\x22'`]?)[\w./\\-]+\.py(?P=quote)[ \t]+(?:(?:work|do)[ \t]+)?")
# The name can sit anywhere: "onde total() é usada", "se eu mudar total() o que quebra".
_AROUND_NAME = tuple(re.compile(pattern) for pattern in (
    rf"\b(?:onde|aonde|donde|em que lugar(?:es)?|em quais lugares|where|dove)\b[^.;\n]{{0,120}}?{_VERB}",
    r"\bou\s+(?:est|sont)\b[^.;\n]{0,120}?\b(?:appele|utilise|invoque)",
    r"\bwo\s+(?:wird|werden)\b[^.;\n]{0,120}?\b(?:aufgerufen|verwendet|benutzt|genutzt)\b",
    r"\bse\s+(?:eu\s+|a gente\s+|voce\s+)?(?:mudar|alterar|remover|renomear|apagar|trocar|tirar|excluir)\b",
    r"\bsi\s+(?:cambio|elimino|renombro|modifico|quito)\b", r"\bif\s+(?:i|we|you)\s+(?:change|rename|remove|delete|modify)\b",
    r"\bsi\s+je\s+(?:change|modifie|supprime|renomme)\b", r"\bwenn\s+ich\b[^.;\n]{0,80}?\b(?:andere|losche|entferne)\b",
    r"^\W*(?:quando|cuando|when|quand|wann)\b[^.;\n]{0,120}?\b(?:chamad|executad|invocad|usad|llamad|called|invoked|used|appele|"
    r"aufgerufen)",
    r"\bimpacto?\s+(?:de|em|ao|of|on)\b", r"\b(?:o\s+que|what)\s+(?:quebra|quebraria|breaks|would\s+break)\b",
))
_TEST = r"(?:testes?|tests?|pruebas?|essais?|tester)"
# "Quais testes cobrem total()?" and "total() tem teste?", but not "crie testes para total()".
_ABOUT_TESTS = tuple(re.compile(pattern) for pattern in (
    rf"(?<!\bpor )\b(?:quais|que|qual|quantos|existem?|tem|ha|which|what|how many|are there|is there|any|hay|cuales|cuantas|quels?|welche)\s+"
    rf"(?:\w+\s+){{0,2}}?{_TEST}\b",
    rf"\b(?:tem|possui|tiene|has|have)\s+(?:\w+\s+)?{_TEST}\b",
    r"\b(?:e|esta|estao|is|are|esta|est|wird)\s+(?:\w+\s+)?(?:testad[ao]s?|cobert[ao]s?|tested|covered|probad[ao]s?|testee?|getestet)\b",
    r"\b(?:is|are)\b[^.;\n]{0,80}?\b(?:tested|covered)\b",
))
_NAME = (r"(?:(?:a|o|as|os|la|el|las|los|le|les|il|the|die|das|der|den|l')\s+)?"
         r"(?:(?:funcao|metodo|classe|constante|variavel|funcion|clase|function|method|class|constant|variable|"
         r"fonction|methode|funzione|funktion|klasse)\s+)?`?((?:[a-z_$][\w$]*(?:\.|::))*[a-z_$][\w$]*)`?(?:\(\))?")
_ARTICLE = re.compile(r"\b(?:a|o|as|os|la|el|las|los|le|les|il|the|die|das|der|den)\s+$")
_FUNCTION = re.compile(r"\b(?:funcao|metodo|classe|funcion|clase|function|method|class|fonction|methode|funzione|funktion|klasse)\s+`?$")
_DECLARES = r"(?:func|function|def|fn|fun|sub|class|struct|interface|trait|enum|type|record|object|module)"
_PLAIN = re.compile(rf"\s*(?:(?:de|do|da|dos|das|del|di|von|of|on)\s+)?{_NAME}")
_PLACE = r"(?:onde|aonde|donde|em\s+que\s+lugar(?:es)?|em\s+quais\s+lugares|where|dove|por\s+quem)"
_IS = r"(?:e|eh|sao|foi|esta|estao|is|are|viene|sendo|being|ainda|still|hoje|mesmo|currently|actually|ever|even)"
_CHANGE = (r"(?:apagar|remover|excluir|deletar|tirar|renomear|mudar|alterar|trocar|delete|remove|rename|drop|change|modify|"
           r"eliminar|borrar|renombrar|cambiar|quitar|supprimer|renommer)")
_COVERS = r"(?:cobre[m]?|testa[m]?|exercita[m]?|chama[m]?|usa[m]?|covers?|tests?|exercises?|calls?|uses?|cubren?|prueban?)"
# The same questions around a name that can be an ordinary word: "onde Default é usada?", "alguém usa parse?", "posso apagar New?".
_AROUND_PLAIN = tuple(re.compile(pattern) for pattern in (
    rf"\b{_PLACE}\s+{_NAME}\s+(?:{_IS}\s+){{1,3}}{_VERB}",
    rf"\b{_PLACE}\s+(?:{_IS}\s+){{1,3}}{_VERB}\s+{_NAME}",
    rf"\b{_PLACE}\s+(?:(?:se|eu|nos|a\s+gente|do|does|did|we|i|you|they|voces?)\s+){{0,3}}(?:{_VERB}|(?:us|cham|invoc|utiliz|import)o)\s+{_NAME}",
    rf"\b(?:where|dove)\s+(?:is|are|viene|e)\s+{_NAME}\s+(?:{_IS}\s+)?{_VERB}",
    rf"\b{_PLACE}\s+(?:does\s+)?{_NAME}\s+(?:{_IS}\s+)?(?:aparecem?|appears?|mencionad[ao]|mentioned)\b",
    rf"\bou\s+(?:est|sont)\s+(?:appele|utilise|invoque)e?s?\s+{_NAME}",
    rf"^\W*{_NAME}\s+(?:{_IS}\s+){{1,3}}{_VERB}(?!\s+(?:para|pra|to|for|como|as)\b)",
    rf"^\W*(?:is|are)\s+{_NAME}\s+(?:{_IS}\s+)?{_VERB}",
    rf"\b(?:alguem|ninguem|algum(?:a)?\s+\w+|anyone|anybody|anything|someone|something|nobody|nothing|alguien|nadie)\s+"
    rf"(?:(?:ainda|mais|still|else|aqui)\s+)?{_VERB}\s+{_NAME}",
    rf"\b(?:posso|podemos|da\s+(?:para|pra)|e\s+seguro|seria\s+seguro|can\s+(?:i|we)|safe\s+to|puedo|podemos|je\s+peux)\s+"
    rf"{_CHANGE}\s+{_NAME}",
    rf"\b(?:se|if|si)\s+(?:(?:eu|a\s+gente|voce|nos|i|we|you)\s+)?{_CHANGE}\s+{_NAME}",
))
_TESTS_OF_PLAIN = tuple(re.compile(pattern) for pattern in (
    rf"^\W*{_NAME}\s+(?:tem|possui|tiene|has|have)\s+(?:\w+\s+)?{_TEST}\b",
    # Not "crie um teste que cobre total".
    rf"(?:^\W*|\b(?:alguns|algum|quais|qual|que|existem?|tem|ha|os|which|what|any|hay|algunas?|cuales)\s+){_TEST}\s+(?:que\s+|that\s+)?"
    rf"{_COVERS}\s+{_NAME}",
    rf"^\W*(?:is|are)\s+{_NAME}\s+(?:\w+\s+)?(?:tested|covered)\b",
    rf"^\W*{_NAME}\s+(?:{_IS}\s+){{1,2}}(?:testad|cobert)[ao]s?\b",
    rf"^\W*(?:como|how\s+(?:do\s+(?:i|we)|can\s+(?:i|we)|should\s+(?:i|we)|to))\s+(?:testar|testo|test|testear|probar)\s+{_NAME}\W*$",
))
_NO_NAME = frozenset("""isso isto aquilo ele ela eles elas esse essa este esta esses essas it this that them they these those cada algo tudo
alguem ninguem qual quais que quem de do da dos das um uma uns umas no na em por para com sem se e ou mais algum alguma nenhum nenhuma
any some all each here there aqui ali funcao funcoes metodo metodos classe classes arquivo arquivos codigo function functions method
methods class file files code eso esto""".split())


def _folded(question):
    """Lower case without accents, one character for each one, so positions stay the same."""
    return "".join((_ascii(char) or " ")[0].lower() for char in question)


_COMPARES = re.compile(r"\b(?:compar\w*|diferenc\w*|difference|differ\w*|diferenci\w*|versus|vs|vergleich\w*|unterschied\w*|"
                       r"confront\w*|equivalentes?|equivalent|semelhan\w*|parecid\w*)\b|\bqual\s+(?:\w+\s+)?(?:usar|uso|escolher|preferir)\b|"
                       r"\bem\s+vez\s+d[eoa]\b|\bao\s+inves\s+d[eoa]\b|\b(?:instead\s+of|rather\s+than)\b|\bwhich\s+(?:one\s+)?(?:should|to\s+use|is\s+better)\b|"
                       r"\bmesma\s+coisa\b|\bsame\s+thing\b")


def cited_subject(question, *, folded=None):
    """A single Python name in a direct explanation and caller request. Verify its declaration separately."""
    if len(question) > 600:
        return None
    text = (folded if folded is not None else _folded(question)).rstrip(" \t.?!")
    lead = _CITED_SUBJECT.match(text)
    if not lead or lead["name"] in _NO_NAME or not _ITS_CALLERS.fullmatch(text, lead.end()):
        return None
    return question[lead.start("name"):lead.end("name")]


def asks_comparison(question):
    """Whether every name the question writes matters, not only the first one."""
    return _COMPARES.search(_folded(question)) is not None


_END = 400  # A question stands before or after the code that is pasted with it, and a longer text would cost too much.


def _plain_marks(folded, patterns):
    """(match, where its text starts) of each pattern that asks around an ordinary word."""
    starts = [0] if len(folded) <= 2 * _END else [0, len(folded) - _END]
    for start in starts:
        text = folded if len(starts) == 1 else folded[start:start + _END]
        yield from ((match, start) for pattern in patterns if (match := pattern.search(text)))


def asks_about_tests(question):
    """Whether the uses that matter are the ones in tests."""
    folded = _folded(question)
    return any(pattern.search(folded) for pattern in _ABOUT_TESTS) or any(_plain_marks(folded, _TESTS_OF_PLAIN))


def usage_key(question, sources=""):
    """What makes two questions about uses need different sources: the name and whether only the tests matter. None for any other question."""
    return (*found, asks_about_tests(question)) if (found := asked_again(question, sources)) else None


def asked_usage(question):
    """(name, whether the question writes it as code) of what it asks the uses of, or None."""
    return found[0] if (found := _asked(question)) else None


def packaged_name(question):
    """A qualified usage question chooses its package even when the last subject had the same leaf."""
    if question.count(".") >= 2 and (asked := asked_usage(question)) and asked[0].count(".") >= 2:
        return asked[0]
    return None


def asked_again(question, sources):
    """The same for a follow-up. `where is the result used?` and `alguém usa data?` speak of what the sources already have."""
    if (found := _asked(question)) is None:
        return None
    (name, as_code), loose = found
    return None if sources and loose and not as_code and (loose == "article" and name.islower() or _is_a_variable(name, sources)) else (name, as_code)


def _is_a_variable(name, sources):
    """Whether the numbered lines use the name as a value and do not declare a function or a type with it."""
    word = rf"(?<![\w$.\"'`]){re.escape(name)}\b"
    declared, used = re.compile(rf"\b{_DECLARES}[ \t]+(?:\([^()]*\)[ \t]*)?{word}"), re.compile(rf"{word}(?![ \t]*[(\"'`]|[ \t]+[^\W\d])|{word}(?=[ \t]+(?:is|in|if|else)\b)")
    lines = [code for number, _, code in (line.partition("|") for line in sources.split("\n") if name in line) if number.strip().isdecimal()]
    return not any(declared.search(code) for code in lines) and any(used.search(code) for code in lines)


# Keep the package as well as the module in `shop.prices.total()`. File paths are not symbols.
_DOTTED = re.compile(r"(?<![\w$.:/\\])([^\W\d]\w*(?:\.[^\W\d]\w*){2,})(?=\(|`)")


def _asked(question):
    """((name, whether it is written as code), how surely it is one: "", "word" or "article" before an ordinary word), or None."""
    folded = _folded(question)
    marks, using = ([match for pattern in patterns if (match := pattern.search(folded))] for patterns in (_BEFORE_NAME, _HOW_TO_USE))
    names = [(start, f"{owner}.{leaf}" if owner else leaf) for start, owner, leaf, _ in _mentions(question, _DEFINITION_SUFFIXES)]
    names += [(match.start(), match[1]) for match in _DOTTED.finditer(question)
              if "." + match[1].rpartition(".")[2].casefold() not in _DEFINITION_SUFFIXES]
    leaves = {name.rpartition(".")[2] for _, name in names}
    names += [(match.start(), match.group(1)) for match in _CALLED.finditer(question) if match.group(1) not in leaves]
    names.sort()
    for mark in sorted((*marks, *using), key=lambda match: match.start()):
        if after := next((name for start, name in names if start >= mark.end() - 1), None):
            return (after, True), ""
    if len(names) == 1 and _ITS_CALLERS.search(folded, names[0][0]):
        return (names[0][1], True), ""
    if not names and (subject := cited_subject(question, folded=folded)):
        return (subject, False), ""
    if names and any(pattern.search(folded) for pattern in (*_AROUND_NAME, *_ABOUT_TESTS)):
        return (names[0][1], True), ""
    plain = [(match, 0) for mark in marks if (match := _PLAIN.match(folded, mark.end()))]
    plain += [(match, 0) for mark in using if (match := _PLAIN.match(folded, mark.end())) and question[match.start(1)].isupper()]
    for match, offset in (*plain, *_plain_marks(folded, (*_AROUND_PLAIN, *_TESTS_OF_PLAIN))):
        if match[1] not in _NO_NAME:
            start, end = match.start(1) + offset, match.end(1) + offset
            name = next((name for at, name in names if start <= at < end), None)
            before = folded[max(0, start - 12):start]
            loose = "" if (match, offset) in plain or _FUNCTION.search(before) else "article" if _ARTICLE.search(before) else "word"
            return ((name, True) if name else (question[start:end], False)), loose
    return None
