"""Conservative, side-effect-free classification of development requests."""

from dataclasses import dataclass
import unicodedata

from . import lazy_re as re
from .languages import SOURCE_EXTENSIONS


@dataclass(frozen=True)
class Intent:
    action: str
    repository: str | None = None
    rsi: bool = False


def request_intent(text: str, command: tuple[str, str] | None) -> Intent | None:
    """Explicit commands win. A bare verb may also start an ordinary sentence."""
    if command is None:
        return detect_intent(text)
    name, argument = command
    if text.lstrip().startswith("/") or not argument or argument.startswith("-"):
        return None
    if name == "/buscar" and re.match(
            r"(?:for|the|por|a|as|o|os|nos|arquivos?|files?|tests?|testes?|repos?|reposit[oó]rios?|repositories)\b",
            argument, re.I):
        intent = detect_intent(text)
        return intent if intent and intent.action in {"explore", "repositories"} else None
    return detect_intent(text) if name in {"/update", "/implementar"} else None


_NAME = r"[\w]+(?:[.-][\w]+)*"
_REPO_AFTER = re.compile(
    rf"""\b(?:reposit[oó]rio|repository|repo|projeto|project)\s+(?:(?:chamado|named)\s+)?["']?(?P<name>{_NAME})""",
    re.IGNORECASE,
)
# From the start of the word only: trying every part of a long one takes quadratic time.
_REPO_BEFORE = re.compile(rf"(?<!\w)(?<!\w[.-])(?P<name>{_NAME})\s+(?:repository|repo|project|projeto)\b", re.IGNORECASE)
_NOT_REPO_NAMES = {
    "a", "aberto", "about", "across", "after", "against", "an", "and", "ao", "aos", "as", "at",
    "ate", "atual", "before", "behind", "below", "between", "by", "com", "contra", "current", "da",
    "das", "de", "desde", "do", "dos", "e", "em", "entre", "existing", "existente", "for", "from",
    "in", "into", "local", "my", "na", "nas", "no", "nos", "o", "of", "on", "or", "os", "over",
    "para", "pela", "pelas", "pelo", "pelos", "por", "que", "sem", "sob", "sobre", "the", "through",
    "to", "um", "uma", "under", "until", "using", "via", "with", "within", "without",
    "active", "ativo", "esse", "este", "meu", "that", "this", "your", "named", "chamado",
    "arquivo", "arquivos", "file", "files", "teste", "testes", "test", "tests",
    "structure", "estrutura", "content", "contents", "conteudo", "code", "codigo", "new", "novo", "nova",
    "find", "search", "look", "locate", "where", "which", "show", "list", "explore", "inspect", "examine",
    "busque", "buscar", "procure", "procurar", "encontre", "localize", "liste", "listar", "mostre",
    "mostrar", "explorar", "mapear", "mapeie",
}
_REQUEST_PREFIX = (
    r"(?:^|[.!?;,\n]|\b(?:and|e)\b|^in (?:the )?[\w.-]+ (?:repository|repo)\b|"
    r"^(?:no|na) (?:repositorio|repo|projeto) [\w.-]+\b)\s*"
    r"(?:(?:please|por favor)\s*,?\s*)?"
    r"(?:(?:(?:voce\s+)?(?:pode|poderia|consegue|conseguiria)|"
    r"(?:can|could|would|will)\s+you)\s+|"
    r"i\s+(?:need|want)\s+you\s+to\s+|(?:eu\s+)?(?:quero|preciso)\s+(?:que\s+)?(?:voce\s+)?)?"
)
_IMPLEMENT = re.compile(
    _REQUEST_PREFIX
    + r"(?:implemente|implementa|implementar|implement|corrija|corrige|corrigir|conserte|consertar|arrume|"
    r"fix|repair|edite|editar|edit|altere|alterar|modifique|modificar|modify|change|"
    r"ajuste|ajustar|adjust|refatore|refatorar|refactor|melhore|melhorar|improve|"
    r"adicione|adicionar|acrescente|add|crie|criar|create|desenvolva|develop|atualize|update|"
    r"faca|fazer|make|mude)"
    r"\b\s*(?P<target>[^.!?;\n]*)"
)
_DEVELOPMENT = re.compile(
    r"\b(?:repositorio|repository|repo|projeto|project|arquivos?|files?|codigo|code|software|"
    r"programa|program|app|aplicacao|application|website|site|sistema|system|feature|"
    r"funcionalidade|recurso|function|funcao|metodo|method|classe|class|bug|erro|error|"
    r"falha|issue|defeito|documentacao|documentation|readme|docs|interface|ui|ux|pagina|page|"
    r"botao|button|login|authentication|autenticacao|busca|search|checkout|design|layout|"
    r"dark mode|modo escuro|patch|modelo|model|modelos|models|tela|screen|endpoint|api|"
    r"filtro|filter)\b"
)
_SUFFIXES = SOURCE_EXTENSIONS | {".md", ".json", ".yaml", ".yml", ".toml", ".properties"}
_NEW_PROJECT = re.compile(
    r"\b(?:crie|criar|create|build|start|faca|make|implemente|implement)\s+"
    r"(?:(?:um|uma|a|an|the)\s+)?(?:(?:novo|nova|new|brand-new)\s+)?"
    r"(?:projeto|project|repositorio|repository|repo|app|aplicacao|aplicativo|"
    r"application|site|website|sistema|system)\b"
)
_PROJECT = r"\b(?:projeto|project|repositorio|repository|repo|app|aplicacao|application|website|sistema)\b"
_RSI_REQUEST = re.compile(
    r"\b(?:(?:aplique|aplicar|rode|rodar|execute|executar|faca|use|usar|utilize|"
    r"apply|run|using|with|com|usando)\s+(?:(?:o|a|the)\s+)?rsi)\b"
)
_PREVIEW = re.compile(r"\b(?:previa|pre-visualizacao|previsualizacao|preview)\b")
_PREVIEW_REQUEST = re.compile(
    _REQUEST_PREFIX + r"(?:faca|fazer|mostre|mostrar|gere|gerar|quero|show|make|generate|preview|previa)\b"
)
_EXPLAIN = re.compile(
    r"^\s*(?:(?:please|por favor),?\s+)?(?:explique|explica|explicar|descreva|explique-me|explain|describe|"
    r"transcreva|transcrever|transcribe|traduza|traduzir|translate|repita|repeat|comando|command|"
    r"(?:(?:segue\s+a|a|here is (?:a|the))\s+)?(?:transcricao|transcript|transcription))\b"
)
_DISCUSSION = re.compile(r"^\s*(?:como|por que|porque|o que|what|why|how|should|is it|voce acha)\b")
# "alterar total() quebra algo?" asks something, and "pode alterar total()?" is a request.
_ASKED = re.compile(r"^\W*(?:(?:e|mas|and)\s+)?(?:implementar|corrigir|consertar|arrumar|editar|alterar|modificar|ajustar|refatorar|melhorar|adicionar|criar|fazer|mudar|remover)\b[^\n]*\?\W*$")
# What the chat writes about a function, and not a change in the code: "faça uma tabela de total()".
_WRITTEN = re.compile(
    r"\b(?:crie|criar|faca|fazer|make|create)\s+(?:(?:me|nos)\s+)?(?:(?:um|uma|uns|umas|o|a|an|the|some|outr[oa]|mais|breve|pequen[oa]|short|small|simple)\s+){0,3}"
    r"(?:resumo|tabela|diagrama|fluxograma|desenho|exemplo|comparacao|revisao|analise|lista|pergunta|explicacao|summary|table|diagram|flowchart|drawing|example|comparison|review|analysis|list|question|"
    r"explanation|sense)s?\b[^.;\n]{0,60}?(?:`[a-z_][\w.]*`|\b\w+\(\)|\b(?:d|n)?ess[ae]\s+(?:funcao|metodo|classe)\b|\bthis\s+(?:function|method|class)\b)|"
    r"^\W*(?:melhore|melhorar|improve|corrija|corrigir|ajuste|ajustar)\s+(?:a|sua|the|your)\s+(?:explicacao|resposta|explanation|answer)\b"
)
_NEGATION = re.compile(r"\b(?:nao|nunca|jamais|never|dont|don't|do not)\b")
_LOCAL_ONLY = re.compile(
    r"(?:^|\s)--(?:preview|previa)\b|\b(?:(?:do not|dont|don't|never|without) send(?:ing)?|"
    r"(?:nao|sem|nunca) envi(?:e|ar)|local only|offline|apenas localmente)\b"
)
_SEND_NOTHING = re.compile(
    r"\b(?:nao|sem|nunca)\s+envi(?:e|ar|em)\s+(?:nada|codigo|(?:o|meu|nenhum)\s+codigo|as\s+fontes|(?:o|os)\s+arquivos?)\b|"
    r"\b(?:(?:do\s+not|dont|don't|never)\s+send|without\s+sending)\s+(?:anything|(?:any|my|the)\s+(?:code|files?|sources?))\b|"
    r"\b(?:apenas|somente|so)\s+localmente\b|\b(?:local\s+only|only\s+locally)\b|"
    r"\b(?:no|sin)\s+envi(?:es|ar|e)\s+(?:nada|el\s+codigo|mi\s+codigo)\b|\bsolo\s+localmente\b|"
    r"\bn'envo(?:ie|yez)\s+(?:rien|pas\s+(?:le|mon)\s+code)\b|\bsans\s+rien\s+envoyer\b|"
    r"\b(?:sende|schicke?)\s+nichts\b|\bnichts\s+(?:senden|schicken|gesendet)\b|\bnon\s+inviare\s+(?:niente|nulla)\b"
)
_SEND_NOTHING_WORDS = ("不要发送", "别发送", "不要發送", "送信しない", "送らないで", "보내지 마", "전송하지 마")
_NEGATED_PREVIEW = re.compile(
    r"\b(?:nao|nunca|never|dont|don't|do not)\s+"
    r"(?:(?:faca|mostre|gere|show|make|generate)\s+)?(?:(?:uma|a|the)\s+)?"
    r"(?:previa|pre-visualizacao|previsualizacao|preview)\b"
)
_READ = re.compile(
    _REQUEST_PREFIX
    + r"(?:(?:read|ler|leia)\s+|(?:show|mostre|mostrar)\s+(?:(?:me|nos)\s+)?"
    r"(?:(?:the|o)\s+)?(?:contents?|conteudo)\s+(?:of|do|da|de)\s+)"
    r"(?:(?:the|o|a|um|uma)\s+)?(?:(?:file|arquivo)\s+)?"
    r"(?:(?P<quote>[\"'])(?P<quoted_path>[\w][\w./\\ -]*)(?P=quote)|(?P<path>[\w][\w./\\-]*))"
)
# "Abra src/loja.py", with nothing else to answer: the whole request is the file, and maybe its line and repository.
_OPEN = re.compile(
    r"(?:(?:please|por favor)\s*,?\s*)?"
    r"(?:(?:(?:voce\s+)?(?:pode|poderia|consegue)|(?:can|could|would|will)\s+you|(?:eu\s+)?(?:quero|queria|preciso)|"
    r"(?:i\s+want|i\s+need|let\s+me|i'd\s+like)(?:\s+to)?)\s+)?(?:me\s+)?"
    r"(?:abra|abre|abrir|open(?:\s+up)?|veja|ver|see|view|mostra|exiba|exibe|exibir|display)\s+"
    r"(?:(?:me|nos|(?:pra|para)\s+mim)\s+)?(?:(?:the|o|a)\s+)?(?:(?:file|arquivo)\s+)?"
    r"(?P<quote>[\"'`]?)(?P<path>\w[\w./\\-]*\.\w+)(?P=quote)"
    r"(?P<line>:\d+|,?\s+(?:(?:na|at|on)\s+)?(?:linha|line)\s+\d+)?"
    rf"(?:\s+(?:no|do|in|from|of)\s+(?:(?:the|o)\s+)?(?:{_NAME}\s+)?(?:repositorio|repository|repo|projeto|project)(?:\s+{_NAME})?)?"
    r"(?:\s*,?\s*(?:please|por favor))?\s*[.!?]*"
)
_SEARCH_IN_REPO = re.compile(
    r"\b(?:busque|buscar|procure|procurar|encontre|localize|find|search|look for|locate|where|onde)\s+"
    r"(?P<target>.{1,300}?)\s+(?:no|na|do|da|em|in|inside|within)\s+"
    rf"(?:(?:the|o|a)\s+)?(?:{_NAME}\s+)?(?:repositorio|repository|repo|projeto|project)\b"
)
_REPOSITORIES = re.compile(r"\b(?:repositorios?|repositories|repository|repos?|projects|projetos)\b")
_SHORT_SYMBOL_REQUEST = re.compile(
    r"^\s*(?:(?:please|por favor)\s*,?\s+)?"
    r"(?:find|locate|look\s+for|search\s+for|procure(?:\s+por)?|buscar\s+por|"
    r"busque(?:\s+por)?|encontre|localize|where\s+is|onde\s+(?:fica|est[aá]))\s+"
    r"(?:(?P<quoted>`(?P<quoted_name>[^\W\d]\w*)`)|(?P<bare>[^\W\d]\w*))"
    r"(?P<context>\s+(?:in\s+(?:the\s+)?(?:code|(?:[\w.-]+\s+)?(?:repository|repo|project))|"
    r"(?:no|na|em)\s+(?:c[oó]digo|reposit[oó]rio|repo|projeto)(?:\s+[\w.-]+)?))?"
    r"(?:\s*[,.;!?]\s*(?:(?:do\s+not|don't|dont|never)\s+send(?:\s+anything)?|"
    r"n[aã]o\s+envie(?:\s+nada)?))?\s*[?.!]?\s*$",
    re.IGNORECASE,
)


# What only reading the code can answer. A list of files or lines would not.
_ANALYSIS = re.compile(
    r"\b(?:riscos?|risks?|riesgos?|problemas?|problems?|issues?|bugs?|erros?|errors?|falhas?|defeitos?|vulnerab\w*|vulnerabilit\w*|"
    r"seguranca|security|seguridad|diferencas?|differences?|diferencias?|complexidade|complexity|exemplos?|examples?|"
    r"melhori\w*|melhor|improvements?|better|faz|fazem|does|retorna\w*|returns?|devolv\w*|causa\w*|causes?|motivos?|reasons?|"
    r"impactos?|impacts?|efeitos?|effects?|objetivo|purpose|papel|role|significa|means?|quebra\w*|breaks?|"
    r"desempenho|performance|parametros?|parameters?|argumentos?|arguments?|excec\w*|exceptions?|validac\w*|lento|slow)\b"
)


_LIST_OF_FILES = re.compile(
    r"\b(?:find|locate|look for|search for|busque|buscar|procure|procurar|encontre|localize|liste|listar|list|show|mostre)\s+"
    r"(?:(?:me|all|todos?|todas?|the|os?|as?)\s+){0,2}(?:files?|arquivos?|tests?|testes?|definition|definicao|definicoes)\b"
)
# "Leia src/loja.py e explique" needs more than the text of the file.
_READ_AND = re.compile(
    r"\b(?:expli\w*|explain\w*|resum\w*|summar\w*|dig[ao]|diz|tell|avali\w*|revis\w*|review\w*|analis\w*|analy[sz]\w*|"
    r"suger\w*|sugir\w*|suggest\w*|comente|critique|traduz\w*|translate)\b"
)


def _asks_about_code(text: str, normalized: str, also=None) -> bool:
    """Whether the request asks for an explanation, uses, tests, a comparison or changes instead of a place."""
    from .question_changes import asked_changes  # lazy: they load the source readers
    from .question_usage import asked_usage, asks_about_tests, asks_comparison
    if _LOCAL_ONLY.search(normalized):
        return False
    if (asks_comparison(text) or asked_changes(text) is not None or asked_usage(text) is not None
            or asks_about_tests(text) and re.search(r"\w\(\)|`\w", text)):
        return True
    words = re.sub(r"\S*[./\\_(`]\S*", " ", normalized)  # errors.py is a file, not a question about errors
    return bool(_ANALYSIS.search(words) and not _LIST_OF_FILES.search(words) or also and also.search(words))


def _normalize(text: str) -> str:
    return "".join(char for char in unicodedata.normalize("NFKD", text.casefold())
                   if not unicodedata.combining(char))


def _short_symbol(text: str) -> str | None:
    """Extract a clearly marked code identifier from a short lookup request."""
    match = _SHORT_SYMBOL_REQUEST.fullmatch(text)
    if not match:
        return None
    name = match.group("quoted_name") or match.group("bare")
    if name.isidentifier() and (match.group("quoted") or ("_" in name and any(c.isalpha() for c in name))
                                or (match.group("context") and re.search(r"[a-z][A-Z]", name))):
        return name
    return None


def _repository(text: str) -> str | None:
    for pattern in (_REPO_BEFORE, _REPO_AFTER):
        for match in pattern.finditer(text):
            name = match.group("name")
            if _normalize(name) not in _NOT_REPO_NAMES:
                return name
    if re.search(r"\b(?:in|on|of|no|do|em|explore)\s+anaconda\b", text, re.I):
        return "anaconda"
    return None


def named_repository(text: str) -> str | None:
    """The repository that a question names: "no repositório loja", "in the loja repo"."""
    return _repository(text)


def keep_local(text: str) -> None:
    """A question always goes to the model: refuse the one that says to send nothing. /ask still sends it."""
    normalized = _normalize(text)
    if _SEND_NOTHING.search(normalized) or any(_normalize(words) in normalized for words in _SEND_NOTHING_WORDS):
        raise ValueError("You asked to send nothing, and a question always goes to the model. Use /search or /read to look "
                         "locally, or /ask TEXT to send it.")


def detect_intent(text: str) -> Intent | None:
    """Identify explicit requests while leaving ordinary conversation untouched."""
    stripped = re.sub(r"```.*?(?:```|$)", " ", text, flags=re.DOTALL).strip()
    normalized = _normalize(stripped)
    if (not stripped or stripped.startswith(("/", "$", ">", "```"))
            or (stripped[0] in "\"'“”" and stripped[-1] in "\"'“”")
            or re.match(r"^(?:anaconda|git|python|npm)\s+", normalized)
            or _EXPLAIN.search(normalized)):
        return None

    if (_NEW_PROJECT.search(normalized)
            or (re.search(_PROJECT, normalized) and re.search(r"\b(?:do zero|from scratch)\b", normalized))):
        return None

    repository = _repository(stripped)
    literal = (bool(re.search(r"\b\w+\(\)|`[a-z_][\w.]*`", normalized))
               or any(suffix in _SUFFIXES for suffix in re.findall(r"\.\w+", normalized)))
    technical = literal or bool(_DEVELOPMENT.search(normalized))
    if (_PREVIEW.search(normalized) and _PREVIEW_REQUEST.search(normalized)
            and (technical or re.search(r"\b(?:changes?|mudancas?|alteracao|alteracoes)\b", normalized))
            and not _NEGATED_PREVIEW.search(normalized) and not _DISCUSSION.search(normalized)):
        return Intent("preview", repository, bool(_RSI_REQUEST.search(normalized)))
    if _DISCUSSION.search(normalized):
        return None

    rsi = bool(_RSI_REQUEST.search(normalized) or normalized == "rsi")
    cited = any(suffix in _SUFFIXES for suffix in re.findall(r"\.\w+", normalized))
    for match in () if not rsi and (_ASKED.search(normalized) or not cited and _WRITTEN.search(normalized)) else _IMPLEMENT.finditer(normalized):
        target = match.group("target").strip()
        if target and (rsi or technical) and target not in {"ele", "ela", "isso", "isto", "it", "this", "that"}:
            if _LOCAL_ONLY.search(normalized):
                return Intent("preview", repository, rsi)
            # A negated instruction and a reported symptom ("does not work") have different scopes.
            if _NEGATION.search(normalized, 0, match.start()):
                return None
            return Intent("implement", repository, rsi)

    if rsi:
        return None if _NEGATION.search(normalized) else Intent("rsi", repository, True)
    if _NEGATION.search(_LOCAL_ONLY.sub(" ", normalized)):
        return None
    if (opened := _OPEN.fullmatch(normalized)) and "." + opened["path"].rsplit(".", 1)[1] in SOURCE_EXTENSIONS | {".md"}:
        return Intent("read", repository)
    read = _READ.search(normalized)
    if read:
        path = (read.group("quoted_path") or read.group("path")).rstrip(".")
        if "." in path and "." + path.rsplit(".", 1)[1] in SOURCE_EXTENSIONS | {".md"}:
            if repository or not _asks_about_code(stripped, normalized, _READ_AND):
                return Intent("read", repository)
            return None
    if _short_symbol(stripped):
        return Intent("explore", repository)
    file_query = re.search(r"\b(?:arquivos?|files?|metodo|method|funcao|function|definition|definicao|testes?|tests?)\b",
                           normalized)
    lookup = re.search(r"\b(?:onde|qual|quais|busque|buscar|procure|procurar|encontre|localize|liste|listar|mostre|"
                       r"find|search|look for|locate|where|which|show|list)\b", normalized)
    if (literal or file_query) and lookup:
        # The model answers with the code, after the usual confirmation. Only a repository to look for stays local.
        return Intent("explore", repository) if repository or not _asks_about_code(stripped, normalized) else None
    if lookup and re.search(r"\b(?:classe|class)\s+[A-Z_]\w*\b", stripped):
        return Intent("explore", repository)
    if lookup and repository and (named := _REPO_AFTER.search(stripped)):
        if _DEVELOPMENT.search(_normalize(stripped[named.end():])):
            return Intent("explore", repository)
    search_in_repo = _SEARCH_IN_REPO.search(normalized)
    if search_in_repo and not _REPOSITORIES.search(search_in_repo.group("target")):
        return Intent("explore", repository)
    if re.search(r"\b(?:onde|where)\b", normalized) and (
            re.search(r"\bwhere\s+(?:is|was)\s+(?:the\s+)?[a-z_]\w*(?:\(\))?\s+defined\b", normalized)
            or (re.search(r"\b(?:defined|definid[oa]s?)\b", normalized)
                and re.search(r"\b[A-Za-z]\w*_\w+\b", stripped))):
        return Intent("explore", repository)
    if (technical or repository) and re.search(
            _REQUEST_PREFIX + r"(?:explore|explorar|inspect|examine|mapear|mapeie)\b", normalized):
        return Intent("explore", repository)
    if (lookup or re.search(r"\b(?:mostrar|discover)\b", normalized)) and _REPOSITORIES.search(normalized):
        return Intent("repositories", repository)
    return None
