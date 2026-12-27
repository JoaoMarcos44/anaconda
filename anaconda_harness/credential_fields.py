"""Portuguese and English field names used in questions, pasted data and source comments."""
from __future__ import annotations

from . import credential_commands as commands, credential_text, lazy_re as re


_ACCOUNT = (
    r"(?:pin|credencial) de acesso|api[ -]key|key api|private key|access (?:key|token)|(?:auth|refresh) token|secret key|client secret|"
    r"chave (?:de |da )?(?:api(?: do servi[cç]o)?|acesso|pix(?: aleat[oó]ria)?|privada|secreta|seguran[cç]a|"
    r"assinatura|criptografia|recupera[cç][aã]o)|segredo (?:do cliente|da api)|session id|chave ssh privada|"
    r"senha (?:do banco de dados|(?:do )?wi[ -]?fi|que (?:eu )?uso)|palavra[ -]passe|frase de recupera[cç][aã]o|"
    r"credencial de produ[cç][aã]o|token de acesso da conta|pin do (?:cart[aã]o|aplicativo)|"
    r"(?:current|previous|old|new|master|wi[ -]?fi) password|(?:signing|encryption|recovery) key|recovery phrase"
)
_PERSONAL = (
    r"data de nascimento|date of birth|credit card|cart[aã]o de cr[eé]dito|n[uú]mero (?:do cart[aã]o|da conta(?: banc[aá]ria)?)|"
    r"nome (?:(?:completo )?do titular|completo|da m[ãa]e)|full name|matr[ií]cula|t[ií]tulo de eleitor|meu documento|meu nome|my name|"
    r"cpf|cnpj|cnh|ssn|rg(?: do titular)?|passaporte|passport|cep|pix|iban|telefone(?: celular| para contato| residencial)?|"
    r"celular|cel|fone|whatsapp|phone(?: number)?|endere[cç]o(?: residencial| completo| de entrega)?|address|cart[aã]o|"
    r"(?:card|account) number|ag[eê]ncia banc[aá]ria|conta (?:corrente|banc[aá]ria|poupan[cç]a)"
)
_CODE = (
    r"(?:c[oó]digo|token) de (?:acesso|verifica[cç][aã]o|autentica[cç][aã]o|confirma[cç][aã]o|seguran[cç]a|recupera[cç][aã]o)|"
    r"(?:c[oó]digo|code) (?:2fa|mfa)|(?:2fa|mfa|auth|authentication|secret|recovery|backup|security|verification) code|"
    r"one[ -]time (?:code|password|passcode)"
)
LOGIN_CODE = (
    r"c[oó]digo (?:de (?:login|uso [uú]nico|autentica[cç][aã]o de dois fatores|valida[cç][aã]o)|"
    r"(?:recebido )?por sms|do autenticador|tempor[aá]rio)|(?:login|access|sign[ -]?in) code"
)
ADJECTIVES = ("temporária", "temporaria", "temporário", "temporario",
               "provisória", "provisoria", "provisório", "provisorio", "pessoal",
               "atual", "anterior", "antiga", "antigo", "nova", "novo", "mestra", "mestre")
_ADJECTIVE = "(?:" + "|".join(ADJECTIVES) + ")"
_QUALIFIED = rf"(?:senha|token|chave|credencial) {_ADJECTIVE}"
NAMED_FIELD = rf"(?:{_ACCOUNT}|{_PERSONAL}|{_CODE}|{LOGIN_CODE}|{_QUALIFIED})"
PHRASE = re.compile(
    rf"\b(?P<field>{NAMED_FIELD}|"
    r"(?:senha|token) (?:d[oea]|para(?: [ao])?) [\w-]{1,32}|"
    r"password for (?:the )?[\w-]{1,32}|senha|password|passwd|passphrase|secret|segredo|token|"
    r"pin|otp|totp|cvv|cvc|chave|credencia(?:l|is)|credentials?|verifica[cç][aã]o)"
    r"(?:(?P<verb>\s+(?:é|is|era|was)\b)\s*(?P<operator>[:=]\s*)?|" + commands.ASSIGN + r")", re.I)
_QUESTION = re.compile(r"\b(?:como|onde|quando|por que|se|how|where|when|why|if|whether|which) (?:a |o |the )?$", re.I)
_SUBJECT = re.compile(r"\b(?:a|o|the|minha|meu|my) $", re.I)
_PAST_FAILURE = re.compile(r"(?:invalid|inv[aá]lid[oa])\Z", re.I)
_HOW = re.compile(r"\b(?:(?:how|como)(?: [\w-]+){0,5}|is (?:an?|the)) $", re.I)
ADVERB = re.compile(r"(?:com seguran[cç]a|safely|securely|correctly|manager (?:works?|stores?|helps?))\??\s*$", re.I)
PREDICATE = re.compile(
    r"(?:(?:validad|verificad|apagad|armazenad|salv|gravad|definid|lid|usad|protegid|gerad|exigid|"
    r"obrigat[oó]ri|inv[aá]lid|v[aá]lid|p[uú]blic)[oa]|(?:not )?(?:stored|saved|read|used|checked|verified|validated|"
    r"generated|expired|deleted|required|encrypted|invalid|valid))(?=$|\s|[.?!,](?:\s|$|[\x22\x27\x60]))", re.I)
CONNECTORS = ("é", "is", "do", "da", "de", "no", "na", "em", "para", "for", "from", "in",
               "está", "foi", "era", "was", "has", "expires", "expirou")
DISCLOSURE = re.compile(
    rf"\b(?:(?:minha|meu|my)\s+(?:{_QUALIFIED}|senha|password|passphrase|token|secret|segredo|chave|credencial|"
    rf"{_ACCOUNT}|{_PERSONAL})\s++(?:e\s++)?"
    rf"|(?:{_CODE}|{_QUALIFIED}|senha d[oea] [\w-]{{1,32}}|api[_-]key|access[_-]token|client[_-]secret|"
    r"db[_-]password|x[_-]api[_-]key)\s++"
    r"|(?:2fa|mfa|otp|totp|pin|cvv|cvc|cpf|cnpj|ssn|cep)\s+(?=\d))"
    r"(?![:=—–→]|(?:" + "|".join(CONNECTORS) + r")(?=\s|$|[.?!,](?:\s|$))|" + _ADJECTIVE + r"(?=\s|$|[.?!,](?:\s|$)))", re.I)


def topic(text: str, match, *, typing: bool = False) -> bool:
    # "Onde a senha é validada?" asks about the code. "Minha senha é validada" supplies a value.
    if not match["verb"] or match["operator"]:
        return False
    start = match.start()
    if _QUESTION.search(text, max(0, start - 24), start):
        return True
    past = match["verb"].strip().casefold() in {"era", "was"}
    if past and (typing or _PAST_FAILURE.fullmatch(text, match.end())):
        return True
    subject = _SUBJECT.search(text, max(0, start - 8), start)
    if not subject:
        return False
    if typing:
        return True
    predicate = PREDICATE.match(text, match.end())
    return bool(predicate and (text[predicate.end():] == "?" or
                predicate.end() == len(text) and subject[0].casefold() == "the " and text.startswith("not ", match.end())))


def how_to(text: str, match) -> bool:
    return bool(_HOW.search(text, max(0, match.start() - 48), match.start()))


# Session headers can carry an unquoted value without enough context to look
# like a password assignment. Code can also supply a getter instead of a value.
_SESSION = re.compile(
    r"(?<![\w-])(?:jsessionid|phpsessid|asp\.net[_-]?sessionid|connect\.sid|x[-_]session[-_](?:id|key)|"
    r"code[_-]?verifier|x[-_]goog[-_]signature)" + commands.ASSIGN, re.I)
_CALL = re.compile(r"(?:(?:await|new|yield)\s++)*+[\w.]+\s*+\(")
_ATTRIBUTE = re.compile(r"[^\W\d]\w*+(?:\.[^\W\d]\w*+)++(?=\s|[;,)]|$)")
# `code_verifier: str | None = None`, `code_verifier=self._verifier` and `"JSESSIONID=" + session` name a variable or a type.
_VARIABLE = re.compile(
    r"""[^\W\d][^\W\d]*+(?:\??\.[^\W\d]++|(?:\?\.)?\[["']?[^\W\d][^\W\d.]*+["']?\])*+(?=\s*(?:[,;)\]}|=:?]|$))|"""
    r"""["']\s*\+\s*[^\W\d]|(?:\?\.)?\[|={1,2}\s*[^\W\d]""")
_PROSE_TYPES = (".md", ".mdx", ".rst", ".txt", ".adoc", ".log", ".http")
# `*args` and `**kwargs` on a line by themselves do not open a comment.
_STAR = r"^\s*+\*(?=[\s/*]|$|[\w ]{1,60}:)(?!\*\w+(?:[,)(]|$))"
_COMMENT = re.compile(rf'#|//|--(?=\s)|/\*|"""|^\s*+;|{_STAR}')
# In these languages a number sign, two hyphens and a semicolon are code: `#expect(token == nil)`, `"--server.address=127.0.0.1"`.
BRACES = (".c", ".h", ".cc", ".cpp", ".cxx", ".hpp", ".cs", ".java", ".kt", ".kts", ".scala", ".swift", ".go", ".rs", ".dart",
           ".js", ".mjs", ".cjs", ".jsx", ".ts", ".mts", ".cts", ".tsx")
# In these files, a word without quotes is a variable or a type. The files of settings are not among them.
# A whole proposal (`proposta.diff`) is among them because each of its files is also checked with its own name.
PROGRAMS = (*BRACES, ".py", ".pyi", ".rb", ".php", ".diff")
_DASHES = (".sql", ".lua", ".hs", ".elm", ".adb", ".ads")
_DASHES_COMMENT = re.compile(rf'--|#|/\*|{_STAR}')
_BRACES_COMMENT = re.compile(rf'//|/\*|"""|{_STAR}')
_DESCRIPTION = re.compile(r"(?:an? |uma? )(?:secret|segredo|password|senha|token)(?=$|[.,?!](?:\s|$))", re.I)
_STOP = re.compile(r"""[.?!]["'\x60]*+(?:\s|$)""")


_CLOSED = re.compile(r"""[,.;!?\x60"'\]\)}]*+(?:\s|$)""")
_CODE_HOLE = re.compile(r"""(?:["']?\.{3}["']?|<\w+(?:\|\w+)++>|["']\s*\+\s*[\w.]+\s*\+\s*["']|<br\s*/?>|([nx])(?:\.\1){2,}|"""
                        r"""\{\{?\s*[^\W\d][\w.]*(?:![rsa])?\s*\}\}?|(?:self|this)(?:\.[^\W\d]++)++(?:\[\w*\])?|process\.env\.\w+|\)[)\x60"'.,;:]*(?=\s|$))""")
_QUOTED = re.compile(r"""(["'])([^"'\r\n]{4,300})\1""")
_GRAMMAR = re.compile(r"\b(?:before|after|following) (?:a |the )?$", re.I)
_CLAUSE = re.compile(r"(?:[^\W\d_]{1,24} +){2}[^\W\d_]{1,24}\b")


def _written(text: str, start: int) -> bool:
    if start >= len(text) or commands.HIDDEN.match(text, start):
        return False
    ref = commands.VARIABLE.match(text, start) or _CODE_HOLE.match(text, start)
    return not (ref and _CLOSED.match(text, ref.end()))


_ACTION_TEXT = re.compile(r"(?:digite|informe|insira|enter|type) (?:sua?|seu|your|the) [^\W\d_]+[.:!]?\Z", re.I)
_EXAMPLE_END = re.compile(r"""[]})"']{0,4}\x60""")
_OPEN_CODE = re.compile(r"""\x60(?:[\w-]{1,24}: |["'], )?["']?\Z""")
_EXAMPLE_INTRO = re.compile(r"\b(?:such as|for example|por exemplo|como) $", re.I)


def inline_example(text: str, match, name: str) -> bool:
    """Identify quoted examples of empty fields and text shown in the interface."""
    end = match.end()
    colon = match[0].rstrip().endswith(":")
    left = max(0, match.start() - 40)
    if not _OPEN_CODE.search(text, left, match.start()):
        if colon and _EXAMPLE_INTRO.search(text, left, match.start()) and (quoted := _QUOTED.match(text, end)):
            return bool(_ACTION_TEXT.fullmatch(quoted[2]) and _CLOSED.match(text, quoted.end()))
        return False
    if text.startswith("\x60", end):
        return bool(_CLOSED.match(text, end + 1))
    if hole := _CODE_HOLE.match(text, end):
        return bool(_EXAMPLE_END.match(text, hole.end()))
    if colon and (quoted := _QUOTED.match(text, end)):
        value = quoted[2]
        example = value.isidentifier() or _ACTION_TEXT.fullmatch(value) or value.startswith(("https://", "http://"))
        if example and text.startswith("\x60", quoted.end()) and _CLOSED.match(text, quoted.end() + 1):
            return credential_text.describes(name, value)
    return False


def declarations(text: str):
    for match in PHRASE.finditer(text):
        if not (topic(text, match) and PREDICATE.match(text, match.end())):
            yield match


# A type and length constraints in a documented JSON schema do not supply a value.
# Inspect the entire object so that e.g. "default" or "value" still requires review.
_CONSTRAINT = r'(?:"type"\s*:\s*"string"|"(?:min|max)Length"\s*:\s*\d++)'
_STRING_SCHEMA = re.compile(rf'\{{\s*{_CONSTRAINT}(?:\s*,\s*{_CONSTRAINT})*\s*\}}(?=\s*[,}}\]]|\s*$)')


_OWN = re.compile(r"\b(?:my|our|minhas?|meus?|noss[ao]s?) (?:[\w-]+ )?$", re.I)
_COMPARISON = re.compile(r"={1,2}\s*(?:nil|null|none|undefined|true|false)\b", re.I)
_SCOPE = re.compile(r"(?<=\w:):[^\W\d]+\b")  # `Token::Class`
_ARGUMENT = re.compile(r"""[^\s&"'\x60#;,)\]}]+""")
# `{token: string}`, `(token: InjectionToken) => any` and `{username: username, password: password}` in the example of a comment.
_IN_CODE = re.compile(r"(?:<?(?:string|number|boolean|bigint|any|unknown|object|buffer|null|undefined|str|bytes|int|bool|true|false)>?(?:\[\])?|(?P<same>\w+))\s*(?=[,;)}\]|\x60]|=>)|[A-Z]\w*\)\s*=>")
_BREAK = re.compile(r"(?:\*{1,2}\s*)?")
_CREDENTIAL = re.compile(r"(?:pass(?:word|wd|phrase|code)|secret|token|credentials?|key|senha|segredo|chave|credencia(?:l|is))\Z", re.I)


def _talks_about(text: str, match) -> bool:
    """`the token is not a number`, `- token: The token to read` and `no token -> ask again` are sentences, and supply nothing."""
    end = match.end()
    operator = match[0].rstrip()[-1:]
    if operator == ":":
        named = _IN_CODE.match(text, end)
        if _SCOPE.match(text, end) or named and (named["same"] is None or named["same"].casefold() == match["field"].casefold()):
            return True
    if operator == "=":
        return _COMPARISON.match(text, end) is not None
    if match["verb"] and not match["operator"] or operator in "—–→>" and match[0][-1:].isspace():
        return not _OWN.search(text, max(0, match.start() - 40), match.start()) and credential_text.continues(text, end, match["verb"] or "")
    return operator == ":" and _CREDENTIAL.search(match["field"]) is not None and credential_text.explains(text, _BREAK.match(text, end).end())


def supplied_in_source(line: str, path: str) -> bool:
    """Locate values in prose without reinterpreting ordinary code assignments as user input."""
    form = path.lower()
    prose = form.endswith(_PROSE_TYPES)
    opening = _BRACES_COMMENT if form.endswith(BRACES) else _DASHES_COMMENT if form.endswith(_DASHES) else _COMMENT
    comment = None if prose else opening.search(line)
    for match in _SESSION.finditer(line):
        if not prose and (not comment or comment.start() > match.start()) and match[0].rstrip().endswith("="):
            if match[0][-1].isspace() and _ATTRIBUTE.match(line, match.end()):
                continue
        if form.endswith(PROGRAMS) and (not comment or comment.start() > match.start()) and _VARIABLE.match(line, match.end()):
            continue
        if match[0].rstrip().endswith(":") and credential_text.explains(line, match.end()):
            continue
        if _written(line, match.end()) and not _CALL.match(line, match.end()):
            return True

    if not (prose or comment or PHRASE.match(line.lstrip())):
        return False
    text = line[comment.end() if comment else 0:].rstrip().removesuffix("*/").rstrip()
    for match in declarations(text):
        if not match["verb"] and " " not in match["field"] and "-" not in match["field"]:
            if not (prose or comment):
                continue  # A plain token = ... or token: ... in code has the language's own rules.
        end = match.end()
        if match["verb"] and not match["operator"] and (_STOP.match(text, end) or _DESCRIPTION.match(text, end)):
            continue
        if _talks_about(text, match):
            continue
        if match[0].rstrip().endswith("=") and _CALL.match(text, end):
            continue
        if (match["field"].lower() == "token" and _GRAMMAR.search(text, max(0, match.start() - 24), match.start())
                and _CLAUSE.match(text, end)):
            continue
        if prose and match[0].rstrip().endswith(":") and _STRING_SCHEMA.match(text, end):
            continue
        if match[0][-1] == "=" and (argument := _ARGUMENT.match(text, end)) and credential_text.in_a_test(path, argument[0].lower()):
            continue  # `"/thing/#view=edit&token=hunter2"` in a test
        if _written(text, end) and not inline_example(text, match, match["field"]):
            return True
    return False
