"""What a short question of the conversation is about: "quem chama?", "quando ela mudou?" and "tem testes?" after "o que faz New?".

The question goes to the model as it was typed. Only the search for the sources reads it with the name of the last subject, and a
note in the sources tells which name that was, to the person in the confirmation and to the model.
"""
from __future__ import annotations

from typing import NamedTuple

from . import lazy_re as re
from . import dependency_context, document_context, error_places, name_history, question_focus
from .question_target import _Frame
from .question_usage import _folded, asked_again, asked_usage, packaged_name
from .type_context import asked_bare, asked_types

_LONGEST = 160
_VERB = r"(?:cham|invoc|us|utiliz|import|call|invok|llam)(?:a|am|amos|ad[ao]s?|ar|e|em|es|s|ed|ing|o|ou|aram)?"
# A question with only these words and a verb has no subject of its own.
_LITTLE = frozenset("""e mas agora entao quem que o a os as qual quais onde aonde donde mais alguem ninguem ainda foi foram eh sao esta estao sendo por quando
ultima vez pela tambem outro outra outros outras algum alguma algo aqui hoje no na projeto codigo repositorio funcao funcoes arquivo arquivos lugar lugares metodo
metodos classe classes teste testes parte partes se eu ela ele quebra quebraria mudar alterar remover apagar renomear posso podemos quien quienes cuando cual cuales
and but now so who what where when which is was were are it else anyone anybody last been being ever did does do has still function functions file files place places
test tests method methods class breaks break would if i change remove delete rename can we in the project code by desde then
mostre me um uma an exemplo exemplos example examples ejemplo ejemplos de of uso usage como how to show give""".split())
_FUNCTION = r"(?:funcao|metodo|classe|tipo|estrutura|interface|trait|enum|struct|function|method|class|type|funcion|clase)"
_FILE = r"(?:arquivo|modulo|file|module|archivo)"
_THIS = r"(?:ess[ae]|est[ae]|aquel[ae]|a\s+mesma|o\s+mesmo|this|that|the|esa|ese)"
_PRONOUN = re.compile(rf"\b(?:(?P<of>d)|(?P<at>n))?(?:{_THIS}\s+(?:(?P<function>{_FUNCTION})|(?P<file>{_FILE}))|(?:ela|ele|isso|isto|it|this|that|eso|esto|ella)(?!\s+(?:{_FUNCTION}|{_FILE})))\b")
_CLITIC = re.compile(rf"^(\W*(?:(?:e|mas|and)\s+)?(?:quem|quien|onde|donde)\s+)(?:mais\s+)?(?:a|o|la|lo|as|os|se)\s+(?={_VERB}\W*$)")
_TESTS = re.compile(r"^\W*(?:(?:e|mas|and|but)\s+)?(?:(?:tem|ha|existem?|possui|are\s+there|is\s+there|hay)\s+(?:algum(?:as?|ns)?\s+|any\s+|a\s+)?(?:testes?|tests?|pruebas?)|"
                    r"os\s+testes|the\s+tests|(?:(?:e|eh|esta|is)\s+)(?:it\s+)?(?:testad[ao]|cobert[ao]|tested|covered)(?:\s+por\s+testes|\s+by\s+tests)?)\W*$")
_HISTORY = re.compile(r"^\W*(?:(?:e|and)\s+)?(?:(?:qual|what)\s+)?(?:(?:e|eh|is)\s+)?(?:(?:o|the|its|el)\s+)?(?:historico|history|historial)\W*$")
# "compare com Default" after a question about New.
_COMPARED = re.compile(r"^\W*(?:(?:e|agora|and|now)\s+)?(?:compare(?:\s+(?:ela|ele|isso|it))?|(?:(?:qual|what(?:'s|\s+is)?)\s+)?(?:(?:e|eh)\s+)?(?:a\s+|the\s+)?(?:diferenca|difference))\s+(?:com|para|pra|with|to|from)\s+(?:(?:a|o|the)\s+)?(?:(?:funcao|metodo|function|method)\s+)?`?([a-z_$][\w$.:]*)`?(?:\(\))?\W*$")
_FIRST_IF = re.compile(r"^\W*(?:(?:e|and)\s+)?(?:se|if)\b[^,?]*(?=,)")


class Subject(NamedTuple):
    name: str  # as the question wrote it, or "" when it was a file
    path: str  # the file where it is, or ""
    cited: bool = False  # the question wrote the file too, so another definition with this name does not matter


def subject(question: str, target, context, previous: Subject | None, rebuilt: bool, declared) -> Subject | None:
    """What the question was about, for the next one. A question without a name keeps the last subject while it keeps its sources.

    `declared` tells whether the scope has a function or a type with an ordinary word as its name: not the last one of `explique melhor`.
    """
    paths, symbols = target
    if error_places.asked(question):  # `corrija isso` is about the file where the error happened
        return Subject("", context.paths[0]) if context is not None and context.paths else None
    if any(isinstance(path, _Frame) for path in paths) or len(paths) > 1 or document_context.asked(question):
        return None
    names = dict.fromkeys((*symbols, *question_focus.named_words(question)))
    if qualified := packaged_name(question):
        names[qualified] = None
    if not names:
        history = name_history.asked(question)
        usage = asked_usage(question) if rebuilt else asked_again(question, context.text)
        words = dict.fromkeys((*(asked_types(question) or ()), *(asked_bare(question) or ()), usage and usage[0], history and history.name))
        names = dict.fromkeys(word for word in words if word and declared(word))
    leaves = {re.split(r"\.|::", name)[-1] for name in names}
    sent = context.paths if context is not None else ()
    if len(leaves) == 1 and sent:
        return Subject(max(names, key=len), paths[0] if paths else sent[0], bool(paths))
    if leaves or not sent:
        return None
    if paths:
        return Subject("", sent[0]) if len(sent) == 1 else None
    return previous if not rebuilt else None


def completed(question: str, about: Subject | None, declared) -> str:
    """The question with the name of the subject in its place, or the same text when it has a subject of its own."""
    if about is None or len(question) > _LONGEST or not question.strip():
        return question
    folded = _folded(question)
    name = f"`{about.name}`" if about.name else about.path
    where = f" em {about.path}" if about.name and about.cited else ""
    if _TESTS.match(folded):
        return f"quais testes cobrem {name}{where}?" if about.name else question
    if _HISTORY.match(folded):
        return f"histórico de {name}{where}"
    if about.name and (match := _COMPARED.match(folded)) and declared(other := question[match.start(1):match.end(1)]):
        return f"compare {name} com `{other}`"
    if match := _PRONOUN.search(folded):
        if match["function"] and not about.name:
            return question
        place = about.path if match["file"] else name
        words = "de " if match["of"] else "em " if match["at"] else ""
        candidate = f"{question[:match.start()]}{words}{place}{question[match.end():]}"
    elif match := _CLITIC.match(folded):
        candidate = _after(question[:match.end(1)] + question[match.end():], name)
    elif all(word in _LITTLE or re.fullmatch(rf"{_VERB}|{name_history._DID}|{name_history._DONE}", word) for word in re.findall(r"\w+", folded)):
        condition = _FIRST_IF.match(folded)
        candidate = f"{question[:condition.end()]} {name}{question[condition.end():]}" if condition else _after(question, name)
    else:
        return question
    return _after(candidate, where.strip()) if _recognized(candidate, "" if about.name else about.path) else question


def _after(question, name):
    end = len(question.rstrip(" \t\n?!.…"))
    return f"{question[:end]} {name}{question[end:]}" if name else question


def _recognized(candidate, path):
    """Only a question about the uses, the tests or the past needs other sources than the ones already sent."""
    return asked_usage(candidate) is not None or name_history.asked(candidate) is not None or bool(path) and dependency_context.asked(candidate, path) is not None


def adds_nothing(found, sent) -> bool:
    """Whether the new sources are the lines and the notes that already went: the turns stay, and nobody confirms the same thing twice."""
    return dict(found.lines_by_path) == dict(sent.lines_by_path) and set(found.notes) <= set(sent.notes)


def note(about: Subject) -> str:
    return f"a pergunta continua o assunto anterior: {about.name or about.path}"
