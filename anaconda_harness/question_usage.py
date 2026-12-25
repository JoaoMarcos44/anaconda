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
_PLAIN = re.compile(r"\s*(?:(?:a|o|as|os|la|el|las|los|le|les|il|the|die|das|der|den|l')\s+)?"
                    r"(?:(?:funcao|metodo|classe|constante|variavel|funcion|clase|function|method|class|constant|variable|"
                    r"fonction|methode|funzione|funktion|klasse)\s+)?`?((?:[a-z_$][\w$]*(?:\.|::))?[a-z_$][\w$]*)`?")


def _folded(question):
    """Lower case without accents, one character for each one, so positions stay the same."""
    return "".join((_ascii(char) or " ")[0].lower() for char in question)


_COMPARES = re.compile(r"\b(?:compar\w*|diferenc\w*|difference|differ\w*|diferenci\w*|versus|vs|vergleich\w*|unterschied\w*|"
                       r"confront\w*|equivalentes?|equivalent|semelhan\w*|parecid\w*)\b")


def asks_comparison(question):
    """Whether every name the question writes matters, not only the first one."""
    return _COMPARES.search(_folded(question)) is not None


def asks_about_tests(question):
    """Whether the uses that matter are the ones in tests."""
    folded = _folded(question)
    return any(pattern.search(folded) for pattern in _ABOUT_TESTS)


def asked_usage(question):
    """(name, whether the question writes it as code) of what it asks the uses of, or None."""
    folded = _folded(question)
    marks = [match for pattern in _BEFORE_NAME if (match := pattern.search(folded))]
    names = [(start, f"{owner}.{leaf}" if owner else leaf) for start, owner, leaf, _ in _mentions(question, _DEFINITION_SUFFIXES)]
    leaves = {name.rpartition(".")[2] for _, name in names}
    names += [(match.start(), match.group(1)) for match in _CALLED.finditer(question) if match.group(1) not in leaves]
    names.sort()
    for mark in sorted(marks, key=lambda match: match.start()):
        if after := next((name for start, name in names if start >= mark.end() - 1), None):
            return after, True
    if names and any(pattern.search(folded) for pattern in (*_AROUND_NAME, *_ABOUT_TESTS)):
        return names[0][1], True
    for mark in marks:
        if plain := _PLAIN.match(folded, mark.end()):
            return question[plain.start(1):plain.end(1)], False
    return None
