"""Local checks for operator text. No snippets, matched values or fingerprints leave this module."""
from __future__ import annotations

import sys
import unicodedata

from . import credential_commands as commands, lazy_re as re, privacy
from .display import whole_characters
from .languages import language_for


BLOCKED = "Uma mensagem contém um possível segredo. Edite a pergunta ou use /limpar."
MASK = "<redacted>"


class SensitivePrompt(ValueError):
    """The caller must also discard any attempt to recall this input."""

    def __init__(self):
        super().__init__(BLOCKED)


# Source scanners allow examples, short literals, test tokens and repeated characters.
# A person pasting a value may have a credential with exactly those properties.
_LABEL = re.compile(
    r"(?<![\w-])(?:--)?(?P<name>[a-z_$2][\w$-]{1,127})(?:\[\d{0,8}\])?" + commands.ASSIGN
    + "|" + commands.FLAG, re.I)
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
_LOGIN_CODE = (
    r"c[oó]digo (?:de (?:login|uso [uú]nico|autentica[cç][aã]o de dois fatores|valida[cç][aã]o)|"
    r"(?:recebido )?por sms|do autenticador|tempor[aá]rio)|(?:login|access|sign[ -]?in) code"
)
_ADJECTIVES = ("temporária", "temporaria", "temporário", "temporario",
               "provisória", "provisoria", "provisório", "provisorio", "pessoal",
               "atual", "anterior", "antiga", "antigo", "nova", "novo", "mestra", "mestre")
_ADJECTIVE = "(?:" + "|".join(_ADJECTIVES) + ")"
_QUALIFIED = rf"(?:senha|token|chave|credencial) {_ADJECTIVE}"
_NAMED_FIELD = rf"(?:{_ACCOUNT}|{_PERSONAL}|{_CODE}|{_LOGIN_CODE}|{_QUALIFIED})"
_PHRASE = re.compile(
    rf"\b(?:{_NAMED_FIELD}|"
    r"(?:senha|token) (?:d[oea]|para(?: [ao])?) [\w-]{1,32}|"
    r"password for (?:the )?[\w-]{1,32}|senha|password|passwd|passphrase|secret|segredo|token|"
    r"pin|otp|totp|cvv|cvc|chave|credencia(?:l|is)|credentials?|verifica[cç][aã]o)"
    r"(?:(?P<verb>\s+(?:é|is|era|was)\b)\s*(?P<operator>[:=]\s*)?|" + commands.ASSIGN + r")", re.I)
_QUESTION = re.compile(r"\b(?:como|onde|quando|por que|se|how|where|when|why|if|whether|which) (?:a |o |the )?$", re.I)
_SUBJECT = re.compile(r"\b(?:a|o|the|minha|meu|my) $", re.I)
_PAST_FAILURE = re.compile(r"(?:invalid|inv[aá]lid[oa])\Z", re.I)
_HOW = re.compile(r"\b(?:(?:how|como)(?: [\w-]+){0,5}|is (?:an?|the)) $", re.I)
_ADVERB = re.compile(r"(?:com seguran[cç]a|safely|securely|correctly|manager (?:works?|stores?|helps?))\??\s*$", re.I)
_PREDICATE = re.compile(
    r"(?:(?:validad|verificad|apagad|armazenad|salv|gravad|definid|lid|usad|protegid|gerad|exigid|"
    r"obrigat[oó]ri|inv[aá]lid|v[aá]lid|p[uú]blic)[oa]|(?:not )?(?:stored|saved|read|used|checked|verified|validated|"
    r"generated|expired|deleted|required|encrypted|invalid|valid))(?=$|\s|[.?!,](?:\s|$))", re.I)
_CONNECTORS = ("é", "is", "do", "da", "de", "no", "na", "em", "para", "for", "from", "in",
               "está", "foi", "era", "was", "has", "expires", "expirou")
_DISCLOSURE = re.compile(
    rf"\b(?:(?:minha|meu|my)\s+(?:{_QUALIFIED}|senha|password|passphrase|token|secret|segredo|chave|credencial|"
    rf"{_ACCOUNT}|{_PERSONAL})\s++(?:e\s++)?"
    rf"|(?:{_CODE}|{_QUALIFIED}|senha d[oea] [\w-]{{1,32}}|api[_-]key|access[_-]token|client[_-]secret|"
    r"db[_-]password|x[_-]api[_-]key)\s++"
    r"|(?:2fa|mfa|otp|totp|pin|cvv|cvc|cpf|cnpj|ssn|cep)\s+(?=\d))"
    r"(?![:=—–→]|(?:" + "|".join(_CONNECTORS) + r")(?=\s|$|[.?!,](?:\s|$))|" + _ADJECTIVE + r"(?=\s|$|[.?!,](?:\s|$)))", re.I)
# A field without a separator can be ordinary prose. Look for an explicit number or a value with mixed characters.
_NUMBERED = re.compile(r"\b(?:cpf|cnpj|cnh|rg|passaporte)\s+n(?:\.?°|\.?o\.|[uú]mero)(?:\s*[:=]\s*|\s+)", re.I)
_NUMERIC = re.compile(r"\b(?:ag[eê]ncia|nit|pis|pasep)" + commands.ASSIGN + r"(?=\d)", re.I)
_BARE_VALUE = re.compile(
    r"\b(?:senha|password|passwd|passphrase|(?:auth|access|refresh) token|basic|token|"
    r"apikey|dbpassword|secretkey|chave[_-]pix|session[_-]?(?:id|key|cookie))\s+" + commands.MIXED, re.I)
_BEARER = re.compile(r"\bbearer\s+(?!tokens?\b(?:[?.!](?:\s|$)|$))", re.I)
# Treat even an overlong local part as private. Start once per run of possible mailbox characters.
_MAIL_CHAR = r"[\w.!#$%&'*+=?^_\x60{|}~-]"
_EMAIL = re.compile(
    rf"(?<!{_MAIL_CHAR}){_MAIL_CHAR}++@" + r"(?P<domain>[\w-]{1,63}(?:\.[\w-]{1,63}){0,10}\.[a-z]{2,63})(?:\b|(?=_))", re.I)
_SELECTOR = re.compile(r"\b(?:defs|callers|calls|imports):[\w.$:#?!*-]{0,128}$", re.I)
_URL_LOGIN = re.compile(r"://[^/\s?#@]+@")
_NUMBERS = re.compile(
    r"(?<!\w)(?:\d{3}\.\d{3}\.\d{3}-\d{2}|[a-zA-Z\d]{2}\.[a-zA-Z\d]{3}\.[a-zA-Z\d]{3}/[a-zA-Z\d]{4}-\d{2}|\d{3}-\d{2}-\d{4}|"
    r"\d{11}|(?!([0-9])\1{12})(?:\d[ -]?){12,18}\d|\+?\d{1,3}[ .-]?\(\d{2,3}\)[ .-]?\d{3,5}[ .-]?\d{4}|"
    r"\(\d{2,3}\)\s?\d{3,5}[ .-]?\d{4}|(?:\+55[ .-]?)?\d{2} \d{4,5}-\d{4}|\d{3}-\d{3}-\d{4})(?!\w)")
_LOCATION = re.compile(r"\.([a-zA-Z0-9]{1,16}):$")
_FORMAT = re.compile("[\u00ad\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]")
_PRIVATE = re.compile(r"\[\s*(?:/\s*)?(?:privado|private)\b", re.I)
_COMMAND_ARGS = re.compile(r"^\s*(?P<slash>/?)(?P<name>[^\s/:=]++)(?:\s++|[:=]\s*+)\S")
# Only unwrap emphasis around words and operators. Never strip punctuation out of a value like "a*b".
_EMPHASIS = re.compile(r"(?<![\w*])(\*{1,3})([\w$][\w$ .-]{0,95}(?:\[\d{0,8}\])?|[:=])\1(?!\*)")
# Inspect pasted markup locally without parsing a document or resolving entities.
_ELEMENT = re.compile(r"(?<!\w)<((?:[\w.-]{1,64}:)?([a-z_][\w.-]{0,127}))((?:\s[^<>]{0,2048})?/?)>", re.I)
_FIELD = re.compile(r"""\b(?:name|key|id|type)\s*=\s*["']?([\w.-]{1,128})""", re.I)
_VALUE = re.compile(r"""\bvalue\s*=\s*(?:"\s*[^"\s]|'\s*[^'\s]|[^\s/>"'])""", re.I)
_CONTENT = re.compile(r"\s*(?:<!\[CDATA\[)?[^<\s][^<]*")
_TABLE = re.compile(r"\|([\w$ \t.-]{1,128})(?=\|([^|\r\n]*))")
# Only a cookie pair supplies a value. curl also accepts file names in the same option.
_CURL = re.compile(r"\bcurl(?:\.exe)?[ \t]+$", re.I)
_COOKIE_PATH = r"(?:[a-z]:[\\/])?[\w./\\-]{1,256}"
_COOKIE_FILE = re.compile(rf"""(["']?){_COOKIE_PATH}\.(?:txt|cookies|jar)\1(?=\s|$)""", re.I)
_COOKIE_PART = re.compile(rf"""["']?(?:[a-z]:[\\/]?|{_COOKIE_PATH})\Z""", re.I)
_COOKIE_PAIR = re.compile(r"""(?<!\S)(?:-b\s*|--cookie(?:\s+|=))["']?[\w.$-]{1,128}=""", re.I)
# A Wi-Fi QR payload can escape the semicolon in an SSID or put the password first.
_WIFI = re.compile(r"\bwifi:(?:(?:T|S|H|E|PH2|A|I|V|R):(?:\\[^\r\n]|[^;\\\r\n])*+;){0,12}+P:(?=[^;\r\n])", re.I)
_LOGIN_NUMBER = re.compile(rf"\b(?:{_LOGIN_CODE})\s+(?=\d)", re.I)
_VALUES = (_BEARER, commands.USER_LOGIN, commands.COMMAND, commands.NET_USE, commands.DOTTED,
           _NUMBERED, _NUMERIC, _BARE_VALUE, _COOKIE_PAIR, _WIFI, _LOGIN_NUMBER)


def _literal(text: str, start: int) -> bool:
    return start < len(text) and not commands.HIDDEN.match(text, start)


def _topic(text: str, match, *, typing: bool = False) -> bool:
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
    predicate = _PREDICATE.match(text, match.end())
    return bool(predicate and (text[predicate.end():] == "?" or
                predicate.end() == len(text) and subject[0].casefold() == "the " and text.startswith("not ", match.end())))


def _how_to(text: str, match) -> bool:
    return bool(_HOW.search(text, max(0, match.start() - 48), match.start()))


def _curl_file_option(text: str, match) -> bool:
    return (match[0].casefold().rstrip() in {"--cookie", "--cookie="}
            and bool(_CURL.search(text, max(0, match.start() - 16), match.start())))


def unfinished_entry(text: str) -> bool:
    """Allow the operator to finish typing a question or a mask. Never retain a copy of the text."""
    text = _normalized(text)
    start = max(0, len(text) - 320)
    if "\t" in text[start:] and MASK.startswith(text.rsplit("\t", 1)[1].lstrip(" \"'\x60").lower()):
        return True
    if "|" in text:
        for row in _TABLE.finditer(text, start):
            value = row[2].strip()
            if row.end(2) == len(text) and value and MASK.startswith(value.lower()):
                return True
    for rule in (_PHRASE, _DISCLOSURE, _LABEL, commands.SHORT_OPTION, *_VALUES):
        for match in rule.finditer(text, start):
            if rule is _LABEL and _curl_file_option(text, match) and _COOKIE_PART.fullmatch(text, match.end()):
                return True
            if len(text) - match.end() > 24:
                continue
            part = text[match.end():].lower().lstrip("'\x60\"")
            if any(mask.startswith(part) for mask in (MASK, "bearer " + MASK, "basic " + MASK, "token " + MASK)):
                return True
            if rule is _BEARER and "tokens".startswith(part):
                return True
            if rule is _PHRASE and _topic(text, match, typing=True):
                return True
            if rule is _DISCLOSURE:
                if _how_to(text, match) or any(word.startswith(part) for word in _CONNECTORS + _ADJECTIVES):
                    return True
    return False


def _field_name(name: str) -> bool:
    return privacy.credential_name(privacy.unaccented(name), extra=privacy.FIELD_NAMES)


def _private_arguments(text: str, entry: bool) -> bool:
    # The console accepts accented commands. A bare "private" in code is a keyword.
    match = _COMMAND_ARGS.match(text)
    return bool(match and (entry or match["slash"]) and privacy.unaccented(match["name"]).casefold() in {"private", "privado"})


_COLUMN = re.compile(r"[\w$][\w$ .-]{0,127}(?:\([^()\r\n]{1,64}\))?")
_COLUMN_INDEX = re.compile(r"\[\d{0,8}\]\Z")
_NAMED_COLUMN = re.compile(_NAMED_FIELD, re.I)
_DIVIDER = re.compile(r":?-+:?")
# Do not interpret source statements such as "token, count = parse(s)" as column names.
_STATEMENT = re.compile(
    r"\s*(?:from\s+\S+\s+import\s+|(?:async\s+)?def\s+\w+\s*\(|[\w.]+\([^)\r\n]*[,|;]"
    r"|\w+\s+\|=\s+|\w+(?:\s*,\s*\w+)*\s*=\s*(?:[\w.]+\(|[({\[]|\w+,\s*\d+\b))"
)
# Only exact captions can disambiguate a pasted row. A value can itself end with "token".
_CAPTIONS = privacy.FIELD_NAMES | frozenset({
    "password", "passwd", "senha", "token", "apikey", "secret", "passphrase", "clientsecret",
    "accesstoken", "chaveapi", "chavedaapi", "credencial", "dbpassword", "googleapikey",
    "openaiapikey", "anthropicapikey", "githubtoken", "awssecretaccesskey",
    "id", "host", "user", "username", "usuario", "login", "name", "nome", "account", "conta", "email",
    "service", "servico", "site", "role", "perfil", "environment", "ambiente", "status", "url",
})


def _column_name(cell: str) -> str:
    cell = cell.strip()
    if cell.startswith("/") and cell.partition(" ")[0][1:].isalpha():
        cell = cell.partition(" ")[2].lstrip()
    name = cell.strip("\"'\x60").removesuffix("*").rstrip()
    name = _COLUMN_INDEX.sub("", name)
    return " ".join(name.split()) if _COLUMN.fullmatch(name) else ""


def _sensitive_column(name: str) -> bool:
    # Notes like "CPF (titular)" can identify a column. Never exempt the note itself as a caption.
    base = name.partition("(")[0].rstrip()
    compact = base.replace(" ", "")
    return bool(base and (_field_name(compact) or compact.casefold() in {"email", "e-mail", "emailaddress"}
                          or _NAMED_COLUMN.fullmatch(base)))


def _field_suffix(cell: str) -> bool:
    # The first cell can follow a command, several options or a short introduction.
    # "Código de autenticação de dois fatores" spans six words.
    words = cell[-256:].replace("=", " ").replace(":", " ").rsplit(None, 6)
    return any(_sensitive_column(_column_name(" ".join(words[-count:]))) for count in range(1, min(len(words), 6) + 1))


def ends_in_field(text: str) -> bool:
    """A pending Tab after this cell may be a data separator rather than completion."""
    tail = _normalized(text[-256:])
    return _field_suffix(tail.rsplit("\n", 1)[-1].rsplit("\r", 1)[-1].rsplit("\t", 1)[-1])


def _caption(name: str) -> bool:
    compact = privacy.unaccented(name).casefold().replace(" ", "").replace("_", "").replace("-", "")
    return compact in _CAPTIONS or bool(_NAMED_COLUMN.fullmatch(name))


def _mask_headings(lines, sep, header, row) -> bool:
    # A second caption beside "password" looks like a value. Only relax that check
    # when every sensitive column has a complete mask underneath it.
    number, width, labels = header
    if len(row) != width or not all(commands.HIDDEN.fullmatch(row[i].strip()) for i in labels):
        return False
    parts = lines[number].split(sep)
    if len(parts) != width:
        return False
    for i in labels:
        parts[i] = MASK
    lines[number] = sep.join(parts).rstrip("\r\n") + "\n"
    return True


def _command_cell(row, sep: str) -> bool:
    """A command can use a table delimiter without declaring a column."""
    first = row[0].strip()
    if sep == "|" and (command := commands.PIPE_INPUT.match(first)):
        return bool(commands.VARIABLE.fullmatch(first, command.end()))
    if sep == "\t" and first.casefold() == "set-secret" and len(row) % 2:
        # Only exempt a command made of named arguments with every secret masked.
        options = [cell.strip().casefold() for cell in row[1::2]]
        return "-secret" in options and all(
            name == "-name" or name == "-secret" and commands.HIDDEN.fullmatch(value.strip())
            for name, value in zip(options, row[2::2])
        )
    return False


def _table_exposed(lines, sep, rows) -> bool:
    columns, pipe_columns = set(), set()
    header = None
    pair = divider = False
    for row in rows:
        if not row:
            continue
        if divider:
            cells = [cell.strip() for cell in row if cell.strip()]
            if len(cells) >= 2 and all(_DIVIDER.fullmatch(cell) for cell in cells):
                divider = False
                continue
        # Also align Markdown columns from the right. A command or an optional pipe
        # before the header should not move a password column out of the data rows.
        end = len(row) - int(not row[-1].strip())
        for i, cell in enumerate(row):
            labelled = i in columns or end >= 2 and i - end in pipe_columns
            if labelled and cell.strip() and not commands.HIDDEN.fullmatch(cell.strip()):
                return True
        if header and _mask_headings(lines, sep, header, row):
            pair = False
        if pair:
            return True
        header, divider = None, False
        if len(row) < 2 or sep != "\t" and _STATEMENT.match(lines[rows.line_num - 1]):
            continue
        names = [_column_name(cell) for cell in row]
        labels = {i for i, name in enumerate(names) if _sensitive_column(name)}
        if 0 not in labels and _field_suffix(row[0]):
            labels.add(0)
        if 0 in labels and _command_cell(row, sep):
            labels.remove(0)
        if not labels:
            continue
        columns.update(labels)
        if sep == "|":
            pipe_columns.update(i - end for i in labels)
            divider = True
        if sep == "\t":
            pair = any(i + 1 < len(row) and row[i + 1].strip() and not commands.HIDDEN.fullmatch(row[i + 1].strip())
                       for i in labels)
        # Markdown's optional outer pipes are not captions. Preserve their indices
        # for matching the data row, but require actual labels between them.
        first = int(sep == "|" and not row[0].strip())
        last = end if sep == "|" else len(row)
        if last - first >= 2 and all(map(_caption, names[first:last])):
            header = rows.line_num - 1, len(row), labels
    return pair


def _mask_option_keys(text: str) -> str:
    start = 0
    parts = []
    for left, right in commands.masked_option_keys(text):
        if not _sensitive_column(_column_name(text[left:right])):
            continue
        parts.extend((text[start:left], MASK))
        start = right
    if not parts:
        return text
    parts.append(text[start:])
    return "".join(parts)


def _checked_table(text: str) -> str | None:
    """Reject exposed values. Disambiguate verified headings only in the local inspection copy."""
    multiline = "\n" in text or "\r" in text
    if "\t" not in text and not (multiline and any(sep in text for sep in ",;|")):
        return text
    import csv

    if multiline and "," in text and "(" in text:
        text = _mask_option_keys(text)
    lines = text.splitlines(keepends=True)
    for sep in ("\t", ",", ";", "|"):
        if sep not in text or sep != "\t" and not multiline:
            continue
        try:
            if _table_exposed(lines, sep, csv.reader(lines, delimiter=sep, skipinitialspace=True)):
                return None
        except csv.Error:
            # An oversized cell must not hide its contents or any of the following rows.
            return None
    return "".join(lines)


def _command_password(text: str) -> bool:
    for inspection, start, end in commands.password_fields(text):
        if end is None:
            if _literal(inspection, start):
                return True
        elif not commands.HIDDEN.fullmatch(inspection, start, end):
            return True
    return False


def _contains_value(text: str) -> bool:
    text = _checked_table(text)
    if text is None or _command_password(text):
        return True
    if "|" in text:
        for row in _TABLE.finditer(text):
            if _sensitive_column(_column_name(row[1])) and _literal(row[2].strip(), 0):
                return True
    for match in _LABEL.finditer(text):
        name = match["name"] or match["flag"]
        if _field_name(name) and _literal(text, match.end()):
            if _curl_file_option(text, match) and _COOKIE_FILE.match(text, match.end()):
                continue
            return True
    for match in _PHRASE.finditer(text):
        if _topic(text, match) and _PREDICATE.match(text, match.end()):
            continue
        if _literal(text, match.end()):
            return True
    for match in _DISCLOSURE.finditer(text):
        if _how_to(text, match):
            predicate = _PREDICATE.match(text, match.end())
            if _ADVERB.match(text, match.end()) or predicate and text[predicate.end():] == "?":
                continue
        if _literal(text, match.end()):
            return True
    for rule in _VALUES:
        if any(_literal(text, match.end()) for match in rule.finditer(text)):
            return True
    return False


def _contact(text: str) -> bool:
    if _URL_LOGIN.search(text):
        return True
    for match in _EMAIL.finditer(text):
        # A path or selector such as callers:total@shop.py is a source reference.
        start = match.start()
        if language_for(match["domain"]) and (
            start and text[start - 1] in "/\\" or _SELECTOR.search(text, max(0, start - 160), start)
        ):
            continue
        return True
    return False


def _personal_number(text: str) -> bool:
    for match in _NUMBERS.finditer(text):
        start = match.start()
        if match[0].isdecimal():
            # A source reference or a decimal fraction is not an isolated identifier.
            if start >= 2 and text[start - 1] == "." and text[start - 2].isdecimal():
                continue
            suffix = _LOCATION.search(text, max(0, start - 18), start)
            if suffix and language_for("file." + suffix[1]):
                continue
        return True
    return False


def _normalized(text: str) -> str:
    if not text.isascii():
        # History and masking see input before the terminal joins split key records.
        text = whole_characters(text)
        # Preserve the ordinal in "CPF nº". NFKC alone turns it into the preposition in "CPF no cadastro".
        if "º" in text:
            text = re.sub(r"\b([nN]\.?)º", r"\1°", text)
        text = _FORMAT.sub("", unicodedata.normalize("NFKC", text))
    return _EMPHASIS.sub(r"\2", text) if "*" in text else text


# Two inspection passes cover a JSON string in a log record, or a URL inside a query.
# Neither decoding nor normalization changes what an accepted prompt says.
_ESCAPED = re.compile(
    r"""\\(?:["'\\/nrt]|u[0-9a-fA-F]{4}|x[0-9a-fA-F]{2})"""
    r"|&(?:quot|apos|colon|equals|commat|lt|gt|amp|#(?:[xX][0-9a-fA-F]{1,6}|[0-9]{1,7}));"
)


def _unescape(match) -> str:
    value = match[0]
    if value[0] == "&":
        from html import unescape
        return unescape(value)
    # In paths like src\total@abril.py or src\x64@build.cpp, the slash introduces
    # a file name. Dropping it would turn the reference into an apparent email.
    if value[1].isalpha():
        member = _EMAIL.match(match.string, match.start() + 1)
        if member and language_for(member["domain"]):
            return value
    if len(value) > 2:
        return chr(int(value[2:], 16))
    return " " if value[1] in "nrt" else value[1]


# In a pasted JSON log the double quotes wrap the whole table, including
# separators. An ordinary CSV reader would treat it as a single quoted cell.
_SEPARATOR_ESCAPE = re.compile(r"\\(?:[nrt]|u000[9aAdD]|x0[9aAdD])")
_QUOTED = re.compile(r'(?<![^\s:=,\[({])"((?:[^"\\]++|\\.)*+)"')
_SEPARATORS = {r"\n": "\n", r"\r": "\r", r"\t": "\t"}
_WINDOWS_MEMBER = re.compile(r"""\\(t[\w@+.-]{0,250}\.(\w{1,16}))(?::\d+)?["'\]}.?!]*$""")


def _single_file(text: str) -> bool:
    # token\test.py is a path. Real tabs and multi-cell input still need the table check.
    if text.count("\\") != 1 or any(c in text for c in "\t\r\n"):
        return False
    match = _WINDOWS_MEMBER.search(text)
    return bool(match and (language_for(match[1]) or match[2].lower() in {
        "json", "toml", "yaml", "yml", "xml", "properties", "ini", "cfg", "conf", "md", "txt",
    }))


def _log_parts(text: str):
    start = 0
    for quoted in _QUOTED.finditer(text):
        # Leave a lone delimiter between quoted CSV fields in place.
        if _SEPARATOR_ESCAPE.search(quoted[1]) and not _SEPARATOR_ESCAPE.fullmatch(quoted[1]):
            yield text[start:quoted.start(1)]
            yield quoted[1]
            start = quoted.end(1)
    yield text[start:]


def _checked_log(text: str) -> str | None:
    if "\\" not in text or not _SEPARATOR_ESCAPE.search(text):
        return text
    parts = []
    for part in _log_parts(text):
        if _SEPARATOR_ESCAPE.search(part) and not _single_file(part):
            decoded = _normalized(_ESCAPED.sub(lambda m: _SEPARATORS.get(m[0]) or _unescape(m), part))
            checked = _checked_table(decoded)
            if checked is None:
                return None
            # Only replace verified headings in the inspection copy. Other
            # strings still need the usual checks for prose, paths and URLs.
            if checked != decoded:
                part = checked
        parts.append(part)
    return "".join(parts)


def _inspection_forms(text: str, *, structured: bool = False):
    text = _normalized(text)
    for level in range(3):
        if structured:
            text = _checked_log(text)
        yield text
        if structured and text and "[" in text and "," in text:
            for _, line in commands.argument_lines(text, lambda part: _ESCAPED.sub(_unescape, part)):
                yield line
        if level == 2 or not text or not ("%" in text or "\\" in text or "&" in text):
            break
        decoded = text
        if "%" in text:
            from urllib.parse import unquote
            decoded = unquote(text)
            if structured and decoded != text:
                decoded = _checked_log(decoded)
                if decoded is None:
                    yield None
                    return
                if "\\" in decoded:
                    # An encoded Windows share starts with two backslashes.
                    # Check it before unescaping a possible JSON fragment.
                    yield _normalized(decoded)
        if "\\" in decoded or "&" in decoded:
            decoded = _ESCAPED.sub(_unescape, decoded)
        if decoded == text:
            break
        text = _normalized(decoded)


def _marked_up_value(text: str) -> bool:
    for element in _ELEMENT.finditer(text):
        tag, name, attributes = element.groups()
        if not (_field_name(name)
                or any(_field_name(field[1]) for field in _FIELD.finditer(attributes))):
            continue
        if _VALUE.search(attributes):
            return True
        if attributes.endswith("/") or name.casefold() == "input":
            continue
        # A placeholder in prose ("Explain <token> here.") has no body.
        content = _CONTENT.match(text, element.end())
        if content and (text.startswith("</" + tag, content.end()) or
                        text[element.end()] not in " \t\r\n.,:;!?)}]'\"\x60"):
            return True
    return False


def _identifiable(text: str, *, operator: bool = False) -> bool:
    if next(privacy.configured_positions(text, operator=operator), None) is not None:
        return True
    # Only exact tags may omit a span. A near match must stop the turn instead.
    return bool("[" in text and _PRIVATE.search(privacy.unaccented(text)) or privacy.credential_format(text)
                or "@" in text and _contact(text) or _personal_number(text)
                or "<" in text and _marked_up_value(text))


_CODE_REFERENCE = re.compile(
    r'"(?:\*{3,}|!(?P<batch>[A-Z_][A-Z0-9_]{0,127})!|\$\{\{\s*(?:secrets|env)\.[A-Z_][A-Z0-9_]{0,127}\s*\}\})"')
_BATCH_VARIABLE = re.compile(r'"%([A-Z_][A-Z0-9_]{0,127})%"')


def sensitive_literal(text: str) -> bool:
    """Additional checks for proposed code. A reference like token = os.getenv(...) supplies no value."""
    # A quoted Batch variable like "%DB_PASSWORD%" must survive URL decoding in the inspection copy.
    if "%" in text:
        text = _BATCH_VARIABLE.sub(r'"$\1"', text)
    return any(_has_literal(form) for form in _inspection_forms(text))


def _environment_reference(text: str, start: int) -> bool:
    """A complete quoted reference to a named credential, only in proposed code."""
    quote = text[start]
    yaml_quote = quote == "'" and text[max(0, start - 16):start].rstrip().endswith(":")
    if quote != '"' and not yaml_quote:
        return False
    if not yaml_quote and (match := commands.VARIABLE.match(text, start)):
        name = match[0][1:-1].strip("$%{}").rpartition(":")[2]
        if not (name.isupper() and _field_name(name)):
            return False
        end = match.end()
    elif not yaml_quote and (match := _CODE_REFERENCE.match(text, start)):
        if match["batch"] and not _field_name(match["batch"]):
            return False
        end = match.end()
    else:
        closing = privacy.masked_default_end(text, start + 1) or commands.masked_template_end(text, start + 1)
        if closing is None or not text.startswith(quote, closing):
            return False
        end = closing + 1
    if text.startswith("'", end):  # withEnv(['DB_PASSWORD="$TOKEN"'])
        end += 1
    return end == len(text) or text[end].isspace() or text[end] in ",;)]}"


def _has_literal(text: str) -> bool:
    if _identifiable(text):
        return True
    for match in _LABEL.finditer(text):
        start = match.end()
        if start == len(text) or not (text[start].isdecimal() or text[start] in "\"'\x60"):
            continue
        name = match["name"] or match["flag"]
        if _field_name(name) and _literal(text, start) and not _environment_reference(text, start):
            if match.start() >= 2 and commands.SHELL_SLICE.match(text, match.start() - 2):
                continue
            return True
    return False


def sensitive(text: str, *, entry: bool = False) -> bool:
    """Check one message, before processing, retaining, or forwarding it. Never cache inputs."""
    if not text:
        return False
    if privacy.privacy_flags({"message": text}):
        return True
    return any(form is None or _private_arguments(form, entry) or _identifiable(form, operator=True) or _contains_value(form)
               for form in _inspection_forms(text, structured=True))


def sensitive_entry(text: str) -> bool:
    """A private command with an argument must not fall back to an ordinary chat or a retry."""
    return sensitive(text, entry=True)


def read_line(prompt: str) -> str:
    """Avoid Python's automatic readline history when embedded in an interactive interpreter."""
    if "readline" not in sys.modules or not sys.stdin.isatty():
        return input(prompt)
    print(prompt, end="", flush=True)
    line = sys.stdin.readline()
    if not line:
        raise EOFError
    return line.removesuffix("\n").removesuffix("\r")


def check(text: str) -> None:
    if not isinstance(text, str) or sensitive(text):
        raise SensitivePrompt()


def check_messages(messages) -> None:
    """Only forward the fields the chat protocol checks, including in a manually built prompt."""
    if not isinstance(messages, (list, tuple)):
        raise SensitivePrompt()
    for message in messages:
        if (type(message) is not dict or message.keys() != {"role", "content"}
                or message["role"] not in ("user", "assistant", "history_excerpts")):
            raise SensitivePrompt()
        check(message["content"])


def without_private(text: str) -> str:
    """Omit marked spans before any check or action. A malformed pair cancels the whole question."""
    visible = []
    start, tag = 0, ""
    for match in _PRIVATE.finditer(text):
        marker = match.group().lower()
        if not text.startswith("]", match.end()):
            raise SensitivePrompt()
        if not tag and marker in ("[private", "[privado"):
            visible.extend((text[start:match.start()], MASK))
            tag = marker[1:]
        elif tag and marker == "[/" + tag:
            start, tag = match.end() + 1, ""
        else:
            raise SensitivePrompt()
    if tag:
        raise SensitivePrompt()
    visible.append(text[start:])
    question = "".join(visible).strip()
    # Windows getpass reads UTF-16 code units. Combine only the visible text before checking its labels.
    try:
        question = whole_characters(question, strict=True)
    except UnicodeDecodeError:
        raise ValueError("O prompt contém texto UTF-8 inválido.") from None
    if not question.replace(MASK, "").strip():
        raise ValueError("Digite uma pergunta.")
    check(question)
    return question


def reply(answer: str) -> dict:
    """One decision for display, structured output, history, copy and follow-up edits."""
    if not sensitive(answer):
        return {"answer": answer}
    from .i18n import tr
    return {"answer": tr("Possible sensitive data. This answer was left out of chat history."), "answer_withheld": True}
