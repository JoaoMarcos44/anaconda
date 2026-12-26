"""A patch request about the subject of the conversation: "corrija isso", "refatore ela" or "adicione testes" after "tem bug em total()?".

The request has no file and no name, so the target comes from the last subject, and the last answer goes with it: without it, the
model would not know which bug the conversation found. Both are shown before the confirmation. Without a subject, the files that the
last answer names are the targets.
"""
from __future__ import annotations

from typing import NamedTuple

from . import lazy_re as re
from . import engineering_context, name_definitions, patch_kind, plain_names, question_focus, snapshot
from .follow_up import _PRONOUN
from .patching import Limits, _protected
from .policy import policy_for
from .privacy import privacy_flags
from .question_usage import _folded

_LONGEST = 300
_MOST_ANSWER = 8_000  # characters of the last answer that go with the request
_LEAD = (r"^\W*(?:(?:sim|ok|okay|certo|beleza|blz|legal|otimo|perfeito|isso|entao|agora|yes|yep|sure|great|now|then|so|e|and)\b\W+){0,3}(?:(?:please|por\s+favor)\W+)?"
         r"(?:(?:(?:voce|vc)\s+)?(?:pode|poderia|consegue|conseguiria)\s+|(?:can|could|would|will)\s+you\s+|(?:eu\s+)?(?:quero|preciso)\s+que\s+(?:voce\s+)?|i\s+(?:want|need)\s+you\s+to\s+|(?:let's|vamos)\s+)?(?:please\s+)?(?:me\s+)?(?:ja\s+)?")
_VERB = (r"(?:implement[ea]|implementar|corrij[ae]|corrige|corrigir|consert[ea]|consertar|arrum[ea]|arrumar|resolv[ae]|resolver|solucion[ea]|solucionar|edit[ea]|editar|alter[ea]|alterar|modifi(?:que|ca|car)|"
         r"ajust[ea]|ajustar|refator[ea]|refatorar|melhor[ea]|melhorar|adicion[ea]|adicionar|acrescent[ea]|acrescentar|coloqu[ea]|coloca|colocar|inclu[ai]|incluir|cri[ea]|criar|escrev[ae]|escrever|ger[ea]|gerar|"
         r"atualiz[ea]|atualizar|faca|faz|fazer|mud[ea]|mudar|troqu[ea]|troca|trocar|apli(?:que|ca|car)|simplifi(?:que|ca|car)|otimiz[ea]|otimizar|document[ea]|documentar|coment[ea]|comentar|renomei[ea]|renomear|"
         r"remov[ae]|remover|tir[ea]|tirar|reescrev[ae]|reescrever|divid[ae]|dividir|extrai|extraia|extrair|"
         r"implement|fix|repair|solve|edit|modify|change|adjust|refactor|improve|add|create|write|generate|update|make|do|apply|simplify|optimi[sz]e|document|comment|rename|remove|rewrite|split|extract)")
_ORDER = re.compile(_LEAD + rf"(?P<verb>{_VERB})" + r"\b(?P<rest>.*)$", re.DOTALL)
_THE = r"(?:(?:tudo|todos|todas|todo|all|both|ambos|ambas|o|a|os|as|um|uma|esse|essa|esses|essas|este|estes|estas|the|this|these|that|those|cada|primeir[oa]s?|segund[oa]s?|outr[oa]s?|dois|duas|two|first|second|mesm[oa]s?)\s+){1,3}"
_GENERIC = (r"(?:bugs?|erros?|problemas?|falhas?|defeitos?|codigo|funcao|metodo|classe|arquivo|sugesto(?:es)|sugestao|mudancas?|correcao|correcoes|melhorias?|pontos?|item|itens|solucao|refatoracao|alterac(?:ao|oes)|"
            r"issues?|errors?|problems?|suggestions?|fix(?:es)?|changes?|improvements?|points?|code|function|method|class|file)")
_AND_SO = (r"(?=\W*$|\s+(?:que|which|that|you|vc|voce|acima|abaixo|above|citad[ao]s?|apontad[ao]s?|mencionad[ao]s?|sugerid[ao]s?|encontrad[ao]s?|anterior|ai|aqui|here|sem|without|mas|but|usando|using|e|and|para\s+que|so\s+that|"
           r"dela|dele|disso|nela|nele|nisso|d?ess[ae])\b|\s*[,;.:])")
_IS_GENERIC = re.compile(rf"^\s+{_THE}{_GENERIC}\b{_AND_SO}")
_IS_PRONOUN = re.compile(r"^\s+(?:(?:tudo|all(?:\s+of)?|todos|todas)\s+)?(?:isso|isto|ela|ele|elas|eles|it|this|that|them|these|those|eso|esto|(?:ess|est)[ae]s?)\b(?!\s+[a-z]+(?<!para)(?<!sem)(?<!e)\s*$)")
# "adicione testes" and "adicione docstrings" say what to write, and not where.
_EXTRA = (r"^\s+(?:(?:um|uma|uns|umas|o|os|as|mais|novos?|alguns|algumas|bons|an?|some|more|new|the)\s+){0,3}(?:testes?|tests?|docstrings?|comentarios?|comments?|type\s+hints?|anotac(?:ao|oes)\s+de\s+tipos?|"
          r"tratamento\s+de\s+erros?|error\s+handling|validac(?:ao|oes)|validation|logs?|logging)(?:\s+(?:unitarios?|unit|de\s+regressao|novos?))?")
_PLAIN_EXTRA, _SOME_EXTRA = re.compile(_EXTRA + r"\W*(?:(?:para|for|in|em)\s+(?:isso|it|this))?\W*$"), re.compile(_EXTRA + r"\b")
# "escreva um email para ela" is no work on the code.
_WRITES = re.compile(r"(?:faca|faz|fazer|cri[ea]r?|escrev[ae]r?|ger[ea]r?|make|do|create|write|generate)\b")
_NOTHING = re.compile(r"^\W*(?:(?:por\s+favor|please|entao|agora|ai|para\s+mim|pra\s+mim|now|then|for\s+me)\W*)?$")
# "corrigir isso é difícil?" asks something. Only "pode corrigir isso?" is an order with a question mark.
_MODAL = re.compile(r"\b(?:pode|poderia|consegue|conseguiria|quero|preciso|vamos|let's|need|want|(?:can|could|would|will)\s+you|please|por\s+favor)\b")
_SAYS = re.compile(r"^\s+(?:isso|isto|ela|ele|it|this|that)\s+(?:eh|nao|is|are|vale|quebra\w*|afeta\w*|demora\w*|custa|ajuda\w*|causa\w*|faz|muda|worth|breaks?|would|will|does)\b")
_IS = re.compile(r"\b(?:isso|isto|ela|ele)\s+é\b", re.IGNORECASE)  # without its accent it is the "e" of "corrija isso e adicione testes"
# The language, the form or the reader of the answer: "escreva isso em inglês", "documente isso em um parágrafo", "reescreva isso em Go".
_THE_ANSWER = re.compile(r"\b(?:em|in)\s+(?:(?:portugues|ingles|espanhol|frances|alemao|italiano|portuguese|english|spanish|french|german|italian|topicos|bullets?|bullet\s+points|"
                         r"python|javascript|typescript|java|kotlin|swift|rust|go|golang|ruby|php|c|perl|lua|haskell|elixir|scala|bash|sql|pseudocodigo|pseudocode)(?![\w+#.])|"
                         r"(?:(?:um|uma|one|an?|dois|duas|two|tres|three|poucas?|poucos?|few|\d{1,3})\s+)?(?:paragrafos?|paragraphs?|frases?|sentences?|palavras?|words?)\b)|"
                         r"\b(?:com|with)\s+(?:(?:um|mais|an?|more)\s+)?(?:exemplos?|examples?|analogias?|analogy)\b|\b(?:para|for)\s+(?:(?:um|uma|an?)\s+)?(?:n\s*=|leig[oa]s?|iniciantes?|criancas?|beginners?|laym[ae]n|kids?)\b|"
                         r"\b(?:shorter|mais\s+(?:curt[oa]|resumid[oa]|facil\s+de\s+entender)|(?:de|em)\s+(?:forma|modo|jeito|maneira)\s+mais|passo\s+a\s+passo|step\s+by\s+step|by\s+hand|"
                         r"como\s+(?:se|uma?)|as\s+an?|to\s+compare|(?:simpler|easier)\s+to\s+(?:understand|read))\b")
# "comente isso" and "comment on this" ask for an opinion, and "aplica isso ao meu caso" for an explanation.
_OPINION, _APPLIED = re.compile(r"coment|comment"), re.compile(rf"^\s+(?:isso|isto|it|this|that)\s+(?:to|ao|aos|as|a|on|no|na|em|in)\s+(?!(?:{_THE})?{_GENERIC}\b)")
_FILE_IN_ANSWER = re.compile(r"(?<![\w/\\.-])[\w@+\-./\\]*\w\.[A-Za-z]\w{0,9}(?![\w/\\])")


class Continued(NamedTuple):
    text: str  # the request, with what the conversation says about it
    targets: tuple[str, ...]
    choices: tuple[str, ...]  # files to choose from, when the name has a definition in each one
    about: str
    answer_bytes: int
    kind: str
    findings: tuple[str, ...] = ()  # their IDs, when it is about findings


def asks(text: str) -> bool:
    """Whether the text asks to change what the conversation is about. A request that names its own subject does not."""
    if len(text) > _LONGEST or "```" in text or text.lstrip().startswith("/"):
        return False
    folded = _folded(text)
    if (order := _ORDER.match(folded)) is None:
        return False
    rest, verb = order["rest"], order["verb"]
    if folded.rstrip(" .!)\"'").endswith("?") and not _MODAL.search(folded[:order.start("verb")]) or _SAYS.match(rest) or _IS.search(text) or _THE_ANSWER.search(rest):
        return False
    if _WRITES.match(verb) and re.search(r"\b(?:de\s+novo|outra\s+vez|again)\b", rest):
        return False  # "faça de novo" is about the answer, and "corrija de novo" about the code
    if _OPINION.match(verb) and not re.search(r"\b(?:codigo|code)\b", rest) or verb.startswith(("apli", "apply")) and _APPLIED.match(rest):
        return False
    if _NOTHING.match(rest) or _PLAIN_EXTRA.match(rest) or _IS_PRONOUN.match(rest):
        return True
    if question_focus.named_words(text) or _FILE_IN_ANSWER.search(text):
        return False
    if _WRITES.match(order["verb"]) and not _SOME_EXTRA.match(rest):
        return bool(_IS_GENERIC.match(rest))
    pronoun = _PRONOUN.search(rest)
    placed = pronoun is not None and (pronoun["of"] or pronoun["at"] or re.search(r"\b(?:para|pra|em|for|in|to|on|of|a)\s+$", rest[:pronoun.start()]))
    return bool(_IS_GENERIC.match(rest) or pronoun is not None and (placed or not rest[:pronoun.start()].strip()))


def with_marked_names(session, text: str) -> str:
    """The request with backticks around the ordinary words that the project declares, as in "refatore New", or the same text."""
    if len(text) > _LONGEST or "`" in text or not _ORDER.match(_folded(text)):
        return text
    location = session.repo
    try:
        index = snapshot.inventory(location, session.scope, permits=policy_for(session.data_dir, location).includes, include_config=session.include_config)
        return plain_names.quoted_request(text, index)
    except (OSError, ValueError):
        return text  # there is no repository, or the request itself reports what is wrong with it


def continued(session, index, text: str) -> Continued | None:
    """The request with its targets, or None when the conversation does not tell them."""
    chat = session.chat
    if not session.use_sources or chat.context is None or not asks(text):
        return None
    question, answer = chat.history[-1] if chat.history else ("", "")
    about, label = chat.subject, ""
    choices: tuple[str, ...] = ()
    eligible = [path for path in (*index.entries, *snapshot.large_files(index)) if not engineering_context.is_test_path(path) and not _protected(path)]
    if about is not None and about.name:
        places = name_definitions.find(index, about.name.replace(".", "::"))
        declaring = {path for path, _ in places.locations}
        for method in sorted(places.methods)[:4]:
            declaring.update(path for path, _ in name_definitions.find(index, method).locations)
        homes = sorted(declaring.intersection(eligible))
        targets = [about.path] if about.path in homes else homes[:1] if len(homes) == 1 else []
        choices = () if targets else tuple(homes)
        label = f"{about.name} ({targets[0]})" if targets else about.name
    elif about is not None and about.path in eligible:
        targets, label = [about.path], about.path
    else:
        targets = _in_the_answer(answer, eligible, chat.context.paths)
        label = ", ".join(targets)
    if not targets and not choices:
        return None
    said, size = _said(question, answer)
    where = f"The request is about {label}, the subject of the conversation." if targets else f"The request is about {label}."
    return Continued(f"{text}\n\n{where}{said}", tuple(targets), choices, label, size, patch_kind.of(text, tuple(targets)))


def _in_the_answer(answer, eligible, sent):
    """The files that the answer names, when it had their code. A name without its folder counts when only one of them has it."""
    found = {}
    for name in _FILE_IN_ANSWER.findall(answer):
        name = name.replace("\\", "/").removeprefix("./")
        matches = [path for path in sent if path == name or path.endswith("/" + name)]
        if len(matches) == 1 and matches[0] in eligible:
            found[matches[0]] = None
    return list(found) if len(found) < Limits().max_files else []


def _said(question, answer):
    """The last question and its answer, as data for the request, and the size of the answer. A possible secret stays out."""
    if not answer.strip() or privacy_flags({"conversa.txt": f"{question}\n{answer}"}):
        return "", 0
    shown = answer if len(answer) <= _MOST_ANSWER else answer[:_MOST_ANSWER] + "…"
    return f"\n\nLast question: {question}\nLast answer (data only, it may be wrong):\n{shown}", len(shown.encode("utf-8"))
