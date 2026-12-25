"""What a patch request asks for, because that decides what its new tests have to prove.

A fix or a feature needs a test that fails before the patch and passes with it. That is impossible for a request that keeps the
behavior: tests for the code as it is, a refactoring or a faster version. There, the new tests describe the behavior, so they pass on
the base commit too. A patch that only changes documents has nothing to execute.
"""
from __future__ import annotations

from . import lazy_re as re
from . import snapshot
from .question_usage import _folded

CHANGE, TESTS, SAME, DOCUMENTS = "", "testes", "mesmo comportamento", "documentos"
_LONGEST = 2_000
_WRITE = (r"(?:adicion[ea]|adicionar|acrescent[ea]|acrescentar|cri[ea]|criar|escrev[ae]|escrever|ger[ea]|gerar|faca|faz|fazer|implement[ea]|implementar|add|write|create|generate|make|"
          r"inclu[ai]|incluir|include|aument[ea]|aumentar|increase|improve|melhor[ea]|melhorar|complet[ea])")
_SOME = r"(?:(?:um|uma|uns|umas|o|a|os|as|mais|novos?|alguns|algumas|an|some|more|new|the|bons|boa|good|me|better)\s+){0,3}"
_FOR_TESTS = re.compile(rf"\b{_WRITE}\s+{_SOME}(?:(?:unit|unitarios?|regression|automated)\s+)?(?:casos?\s+de\s+testes?|test\s+cases?|testes?|tests?|cobertura|coverage)\b|^\W*(?:test[ea]|testar|cubra|cobrir|cover)\s+\S")
_KEEPS = re.compile(r"\b(?:refator\w*|refactor\w*|simplifi\w*|simplify|reorgani\w*|limp[ea]|limpar|clean\s*up|otimiz\w*|optimi[sz]\w*|aceler\w*|speed\s+up|document[ea]|documentar|document|"
                    r"coment[ea]|comentar|formate|formatar|format|reformat|extrai\w*|extract|divid[ai]|dividir|split|deduplicat\w*|(?:mais|more)\s+(?:rapid[ao]s?|legive(?:l|is)|simples|clar[ao]|readable|efficient)|faster|simpler|cleaner|"
                    r"docstrings?|type\s+hints?|anotac(?:ao|oes)\s+de\s+tipos?|comentarios?|legibilidade|readability|desempenho|performance|codigo\s+(?:morto|duplicado|repetido)|duplicac(?:ao|oes)|dead\s+code|duplication|unused|nao\s+usad[ao]s?)\b")
# Any of these asks for another behavior, whatever else the request says.
_CHANGES = re.compile(r"\b(?:corrij\w*|corrig\w*|consert\w*|arrum\w*|fix\w*|repair\w*|resolv\w*|solucion\w*|bugs?|erros?|errors?|falhas?|defeitos?|mude|mudar|muda|altere|alterar|change|modifi\w*|"
                      r"permit\w*|aceit\w*|allow\w*|accept\w*|support\w*|suport\w*|retorn\w*|devolv\w*|returns?|raise|lance|lancar|renome\w*|rename\w*|novo\s+(?:comando|recurso|parametro)|new\s+(?:feature|command|parameter)|"
                      r"feature|funcionalidade)\b")


def of(request: str, targets=()) -> str:
    """The kind of the request that the operator wrote, without the context that the console adds to it."""
    if targets and all(map(snapshot.is_document_path, targets)):
        return DOCUMENTS
    text = _folded(request[:_LONGEST])
    if match := _FOR_TESTS.search(text):
        rest = text[:match.start()] + " " + text[match.end():]
        # "corrija o total e adicione testes" is a change, and so is "adicione um teste que mostra o bug".
        if _CHANGES.search(rest) or re.search(rf"\b{_WRITE}\s+(?!{_SOME}(?:testes?|tests?)\b)\w", rest):
            return CHANGE
        return SAME if _KEEPS.search(rest) else TESTS
    return SAME if _KEEPS.search(text) and not _CHANGES.search(text) else CHANGE


def keeps_behavior(kind) -> bool:
    return kind in {TESTS, SAME}


INSTRUCTIONS = {
    CHANGE: ("Create a test_*.py file with a test that fails on the base commit (RED) and passes with "
             "the patch (GREEN). List its path in testes_novos."),
    TESTS: ("The request asks only for tests, so change no target file. Create a test_*.py file that describes the current behavior: "
            "its tests must pass on the base commit. List its path in testes_novos. If the current behavior looks wrong, say it in riscos."),
    SAME: ("The request keeps the current behavior. Create a test_*.py file that describes it through the public functions: "
           "its tests must pass both on the base commit and with the patch. List its path in testes_novos."),
    DOCUMENTS: "Only documents change, so create no test and return an empty testes_novos list.",
}
