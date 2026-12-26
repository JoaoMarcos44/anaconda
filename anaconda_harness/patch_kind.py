"""What a patch request asks for, because that decides what its new tests have to prove.

A fix or a feature needs a test that fails before the patch and passes with it. That is impossible for a request that keeps the
behavior: tests for the code as it is, a refactoring or a faster version. There, the new tests describe the behavior, so they pass on
the base commit too. A patch that only changes documents has nothing to execute.
"""
from __future__ import annotations

from pathlib import PurePosixPath

from . import lazy_re as re
from . import snapshot
from .engineering_context import is_test_path
from .languages import C_SUFFIXES, SCRIPT_SUFFIXES
from .question_usage import _folded

# A new Python test cannot import these. It can reach them through what the project builds, as with an extension in C.
_FOREIGN = (*C_SUFFIXES, *SCRIPT_SUFFIXES, ".go", ".java", ".kt", ".kts", ".cs", ".php", ".rs", ".rb", ".swift", ".dart", ".scala", ".vue", ".svelte")

CHANGE, TESTS, SAME, DOCUMENTS = "", "testes", "mesmo comportamento", "documentos"
_LONGEST = 2_000
_THE = r"(?:(?:o|a|os|as|d[eoa]s?|n[oa]s?|em|ao?|para|por|ess[ae]s?|dess[ae]s?|ness[ae]s?|est[ae]s?|dest[ae]s?|nest[ae]s?|the|this|these|that|those|of|in|to|for|from|all|tod[oa]s?|cada|each|every|um|uma|an)\s+){0,4}"
# What is surely code. An ordinary word is not: "divida o total" and "limpe o nome" ask for something else at run time.
_KIND = r"(?:codigos?|funco?es|funcao|metodos?|classes?|modulos?|arquivos?|implementac(?:ao|oes)|logica|lacos?|loops?|trechos?|codes?|functions?|methods?|class|modules?|files?|implementations?|logic|codebase)"
_CODE = (rf"{_THE}(?:{_KIND}(?:\s+(?:d[eoa]s?|of|in|em|n[oa]s?)\s+{_THE}(?:`[^`\n]{{1,120}}`|[\w.:/\\-]+(?:\(\))?))?(?:\s+[\w./\\-]+(?:\(\)|\.[a-z]\w{{0,9}}))?|`[^`\n]{{1,120}}`|[\w.:]+\(\)|[\w./\\-]*\w\.(?:py|pyi|js|ts|tsx|jsx|go|rs|java|kt|rb|php|c|h|cc|cpp|cs|swift)|\w+_\w+|"
         r"isso|isto|ela|ele|elas|eles|dela|dele|nela|nele|disso|nisso|it|this|them|that)")
_SMALLER = (r"(?:\s+(?:em|into)\s+(?:(?:duas|dois|tres|varias|algumas|two|three|several|a|uma|partes|pedacos)\s+)?(?:(?:menores|smaller|separadas?|separate|helper)\s+)?(?:funcoes|funcao|metodos?|classes|modulos|partes|functions?|methods?|modules?|parts|pieces|helpers?)(?:\s+(?:menores|separadas?|auxiliar(?:es)?))?|"
            r"\s+(?:para|to|as)\s+(?:uma|a|outra|another)\s+(?:nova\s+|new\s+|separate\s+)?(?:funcao|metodo|classe|function|method|class|helper)(?:\s+(?:separad[oa]|auxiliar|propri[oa]))?)?")
_WRITE = (r"(?:adicion[ea]|adicionar|acrescent[ea]|acrescentar|cri[ea]|criar|escrev[ae]|escrever|ger[ea]|gerar|faca|faz|fazer|implement[ea]|implementar|add|write|create|generate|make|"
          r"inclu[ai]|incluir|include|coloqu[ea]|colocar)")
_MORE = r"(?:aument[ea]|aumentar|increase|improve|melhor[ea]|melhorar|complet[ea]|completar)"
_SOME = r"(?:(?:um|uma|uns|umas|o|a|os|as|mais|novos?|alguns|algumas|an|some|more|new|the|bons|boa|good|me)\s+){0,3}"
_FINE = r"(?:rapid[ao]s?|legive(?:l|is)|simples|clar[ao]s?|limp[ao]s?|eficientes?|organizad[ao]s?|curt[ao]s?|fast(?:er)?|readable|simpler?|clean(?:er)?|clear(?:er)?|efficient|shorter|maintainable)"
_QUALITY = r"(?:legibilidade|readability|desempenho|performance|velocidade|speed|estrutura|structure|organizacao|organization|nomes\s+das\s+variaveis|variable\s+names)"
_NOTES = r"(?:docstrings?|comentarios?|comments?|type\s+(?:hints?|annotations?)|anotac(?:ao|oes)\s+de\s+tipos?|tipos|documentacao|documentation)"
_WASTE = (r"(?:(?:codigos?|code|imports?|funco?es|funcao|variave(?:l|is)|functions?|variables?|parametros?|parameters?)\s+(?:mort[oa]s?|duplicad[oa]s?|repetid[oa]s?|nao\s+usad[oa]s?|sem\s+uso|inutilizad[oa]s?)|"
          r"(?:duplicac(?:ao|oes)|repetic(?:ao|oes)|duplication|repetition)(?:\s+(?:de|of|in)\s+(?:codigo|code))?|(?:dead|duplicate[d]?|repeated|unused|redundant)\s+(?:code|imports?|variables?|functions?|parameters?))")
_WHERE = rf"(?:\s+{_CODE})?"
_TEST = r"(?:casos?\s+de\s+testes?|test\s+cases?|testes?|tests?|cobertura\s+(?:de|dos)\s+testes?|test\s+coverage)(?:\s+(?:unitarios?|automatizados?|de\s+(?:regressao|unidade|integracao)))?"
_KEPT = r"(?:sem\s+(?:mudar|alterar|quebrar)|mantendo|mantenha|preserv\w+|without\s+(?:changing|breaking)|keep(?:ing)?|preserv\w+)\s+(?:o\s+|a\s+|the\s+|seu\s+|its\s+|current\s+)*(?:comportamento|behaviou?r|assinatura|signature|api|interface|testes?|tests?)(?:\s+(?:atual|externo|publica|public|current))?"
# One part of a request, from its first to its last word. A part that none of these describes asks for another behavior.
_KEEPS = re.compile("|".join((
    r"(?:refator\w*|refactor\w*|reorgani[sz]\w*|reestrutur\w*|restructure)\b(?!.*\b(?:para|to|and|so)\s+(?!(?:usar|use|ficar|be|ser|seguir|follow|reduzir|reduce|separar|separate|uma?|outra?|a|another|funcoes|functions|classes|modulos|modules)\b)).*",
    rf"(?:simplifi(?:que|car|ca|y)|otimiz[ea]r?|optimi[sz]e|aceler[ea]r?|speed\s+up|limp[ea]r?|clean(?:\s*up)?|formate|formatar|format|reformat\w*|documente|documentar|document|comente|comentar|comment|divid[ae]|dividir|split|extrai\w*|extract|separe|separar|quebre|break\s+up)(?:\s+{_CODE}{_SMALLER})?",
    r"(?:extrai\w*|extract|separe|separar|mova|mover|move)\s+(?:\S+\s+){1,5}(?:para|em|to|into)\s+(?:uma|outra|a|another)\s+(?:nova\s+|new\s+|separate\s+)?(?:funcao|metodo|classe|function|method|class)(?:\s+(?:separad[ao]|auxiliar|propri[ao]))?",
    rf"(?:{_WRITE}\s+)?{_SOME}{_NOTES}{_WHERE}", rf"{_MORE}\s+{_SOME}{_NOTES}{_WHERE}",
    rf"(?:(?:remov[ae]|remover|remove|elimin[ea]|eliminar|eliminate|delete|apague|tire|limpe|clean\s+up|reduz[ae]|reduce)\s+)?{_SOME}{_WASTE}{_WHERE}", rf"(?:deduplicat?e|deduplique)\s+{_CODE}",
    rf"(?:deixe|deixar|torne|tornar|faca|make)\s+{_CODE}\s+(?:mais\s+|more\s+){{0,2}}{_FINE}", rf"(?:mais\s+|more\s+){_FINE}",
    rf"(?:{_MORE}\s+)?{_SOME}{_QUALITY}{_WHERE}", _KEPT,
)))
_TESTS = re.compile("|".join((
    rf"(?:{_WRITE}|{_MORE})\s+{_SOME}(?:(?:unit|regression|automated)\s+)?{_TEST}(?:\s+(?:para|pra|for|d[eoa]s?|of|to|em|n[oa]s?|in|on|que\s+cobr\w+|covering|that\s+cover|with|com|usando|using)\s+(?:pytest|\S+(?:\s+(?!(?:ao|quando|se|when|if|before|after|antes|depois)\b)\S+){{0,3}}))?",
    rf"(?:{_MORE}\s+)?{_SOME}(?:cobertura|coverage)\s+{_CODE}", rf"(?:test[ea]|testar|cubra|cobrir|cover)\s+{_CODE}(?:\s+(?:com|with)\s+{_SOME}{_TEST})?",
    rf"(?:cubra|cobrir|cover)\s+\S+\s+(?:com|with)\s+{_SOME}{_TEST}",
)))
_JUST_CODE = re.compile(_CODE)
_POLITE = re.compile(r"^(?:(?:por\s+favor|please|agora|now|entao|then|ok|okay|sim|yes|certo|tambem|also|depois|so|just|apenas|only|beleza|(?:(?:voce|vc)\s+)?(?:pode|poderia|consegue)|(?:can|could|would|will)\s+you|(?:eu\s+)?(?:quero|preciso)\s+que\s+(?:voce\s+)?|i\s+(?:want|need)\s+you\s+to|let's|vamos|me|ja)\s+)+")
_PARTS = re.compile(r"[;,!?\n]+|\.(?=\s|$)|\s+(?:e|and|y|mas|but|tambem|depois|then)\s+")
# Any of these asks for another behavior, whatever else the request says.
_CHANGES = re.compile(r"\b(?:corrij\w*|corrig\w*|consert\w*|arrum\w*|fix\w*|repair\w*|resolv\w*|solucion\w*|bugs?|erros?|errors?|falhas?|defeitos?|mude|muda|altere|change|modifi\w*|"
                      r"permit\w*|aceit\w*|allow\w*|accept\w*|support\w*|suport\w*|retorn\w*|devolv\w*|returns?|raise|lance|lancar|renome\w*|rename\w*|novo\s+(?:comando|recurso|parametro)|new\s+(?:feature|command|parameter)|"
                      r"feature|funcionalidade)\b")


def of(request: str, targets=()) -> str:
    """The kind of the request that the operator wrote, without the context that the console adds to it.

    Only a request whose every part surely keeps the behavior does without the test that fails first. In doubt, it is a change.
    """
    if targets and all(map(snapshot.is_document_path, targets)):
        return DOCUMENTS
    if len(request) > _LONGEST:
        return CHANGE
    text, found = _folded(request), set()
    if _CHANGES.search(text):
        return CHANGE
    for part in _PARTS.split(text):
        part = _POLITE.sub("", part.strip(" \t.:") + " ").strip()
        if not part:
            continue
        if _TESTS.fullmatch(part):
            found.add(TESTS)
        elif _KEEPS.fullmatch(part):
            found.add(SAME)
        elif not found or not _JUST_CODE.fullmatch(part):  # the second name of "refatore a() e b()"
            return CHANGE
    return SAME if SAME in found else TESTS if found else CHANGE


def out_of_reach(index, targets) -> bool:
    """Whether pytest has no way to run these files: all are in another language, and no test in Python writes the name of one."""
    if not targets or not all(path.casefold().endswith(_FOREIGN) for path in targets):
        return False
    tests = [path for path in index.entries if path.casefold().endswith(".py") and is_test_path(path)]
    modules = {PurePosixPath(path).stem.casefold() for path in index.entries if path.casefold().endswith(".py")}
    # `import preco` is about preco.py when the project has one, and only `preco.ts` is about the other file.
    names = "|".join(sorted({re.escape(name if (stem := PurePosixPath(name).stem).casefold() in modules else stem)
                             for name in (PurePosixPath(path).name for path in targets)}))
    sources = snapshot.read_inventory(index, tests).files.values() if tests else ()
    if len(sources) < len(tests):
        return False  # too many to read, so nothing says that no test uses them
    return not any(re.search(rf"(?<![^\W_])(?:{names})(?![^\W_])", text, re.IGNORECASE) for text in sources)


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
