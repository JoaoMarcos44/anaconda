"""Local checks for operator text. No snippets, matched values or fingerprints leave this module."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import os
import sys
import unicodedata

from . import credential_commands as commands, credential_fields as fields, credential_text, lazy_re as re, privacy
from .display import whole_characters
from .languages import language_for


BLOCKED = "Uma mensagem contém um possível segredo. Edite a pergunta ou use /limpar."
MASK = "<redacted>"
_PRIVATE_TURN = ContextVar("anaconda_private_turn", default=lambda: False)


@contextmanager
def private_turn():
    """Keep a hidden turn's reply in memory even if it echoes the question."""
    # A copied context may outlive the request. Keep only its active scopes.
    previous = _PRIVATE_TURN.get()
    active = True
    token = _PRIVATE_TURN.set(lambda: active or previous())
    try:
        yield
    finally:
        active = False
        _PRIVATE_TURN.reset(token)


def in_private_turn() -> bool:
    return _PRIVATE_TURN.get()()


class SensitivePrompt(ValueError):
    """The caller must also discard any attempt to recall this input."""

    def __init__(self):
        super().__init__(BLOCKED)


# Source scanners allow examples, short literals, test tokens and repeated characters.
# A person pasting a value may have a credential with exactly those properties.
_LABEL = re.compile(
    r"(?<![\w-])(?:--)?(?P<name>[a-z_$2][\w$-]{1,127})(?:\[\d{0,8}\])?" + commands.ASSIGN
    + "|" + commands.FLAG, re.I)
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
# A version marker at the end of a complete source operand can follow a space in the file name.
_REVISION = re.compile(r"(?:v|rev|r)[0-9]{1,9}\.[a-z0-9]{1,16}", re.I)
# `icon@2x.png`, `Package@swift-6.2.swift` and `lib@1.4.0.tgz` carry a scale or a full version where an address has its domain.
_FILE_VERSION = re.compile(
    r"[1-4]x\.(?:png|jpe?g|webp|gif|svg|avif|pdf)|swift-\d{1,2}(?:\.\d{1,2}){0,2}\.swift|"
    r"v?\d{1,3}(?:\.\d{1,3}){2,3}\.(?:tgz|zip|whl|jar|js|json|(?:tar\.)?(?:gz|xz|bz2))", re.I)
_FILE_PREFIX = re.compile(
    r"(?:(?:/?(?:ler|read|buscar|search)[ \t]++)(?:(?:defs|callers|calls|imports):[\w.$:#?!*()-]{1,128}@)?)?"
    r"(?:(?:[a-z]:)?[/\\])?[\w.-]++[/\\][\w.+/\\() -]*+", re.I)
_SELECTOR = re.compile(r"\b(?:defs|callers|calls|imports):[\w.$:#?!*-]{0,128}$", re.I)
_URL_LOGIN = re.compile(r"://[^/\s?#@]+@")
_NUMBERS = re.compile(
    r"(?<!\w)(?:\d{3}\.\d{3}\.\d{3}-\d{2}|[a-zA-Z\d]{2}\.[a-zA-Z\d]{3}\.[a-zA-Z\d]{3}/[a-zA-Z\d]{4}-\d{2}|\d{3}-\d{2}-\d{4}|"
    r"\d{11}|(?!([0-9])\1{12})(?:\d[ -]?){12,18}\d|\+?\d{1,3}[ .-]?\(\d{2,3}\)[ .-]?\d{3,5}[ .-]?\d{4}|"
    r"\(\d{2,3}\)\s?\d{3,5}[ .-]?\d{4}|(?:\+55[ .-]?)?\d{2} \d{4,5}-\d{4}|\d{3}-\d{3}-\d{4})(?!\w)")
_LOCATION = re.compile(r"\.([a-zA-Z0-9]{1,16}):$")
_FORMAT = re.compile("[\u00ad\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]")
# Unicode Default_Ignorable_Code_Point, plus NUL for UTF-16 bytes misread as UTF-8.
# Inspect a copy only. Emoji sequences and other visible text must round-trip unchanged.
_INVISIBLE = re.compile(
    r"[\x00\u00ad\u034f\u061c\u115f-\u1160\u17b4-\u17b5\u180b-\u180f\u200b-\u200f\u202a-\u202e"
    r"\u2060-\u206f\u3164\ufe00-\ufe0f\ufeff\uffa0\ufff0-\ufff8\U0001bca0-\U0001bca3\U0001d173-\U0001d17a\U000e0000-\U000e0fff]")
_COMMAND_ARGS = re.compile(r"^\s*(?P<slash>/?)(?P<name>[^\s/:=]++)(?:\s++|[:=]\s*+)\S")
# A pasted private command can be the first argument of a public command or start
# on a later line. Keep a bare keyword in a code sample or a filename intact.
_PASTED_PRIVATE = re.compile(
    r"(?:^|[\r\n\v\f\x1c-\x1e\x85\u2028\u2029])[ \t]*+"
    r"""(?:(?P<goal>/?checkpoint\s++["'\x60]?[ \t]*+(?:objective|objetivo)\s++["'\x60]?[ \t]*+)|"""
    r"(?P<verb>/\S++|[\w-]++)[ \t]++(?:/\S++[ \t]++)*)?"
    r"""["'\x60]?(?P<prefix>/|--)?(?P<name>private|privado|cofre|vault)"""
    r"(?:(?P<assignment>[ \t]*+[:=][ \t]*+)|[ \t]++)(?=\S)", re.I)
# Only unwrap emphasis around words and operators. Never strip punctuation out of a value like "a*b".
_EMPHASIS = re.compile(r"(?<![\w*])(\*{1,3})([\w$][\w$ .-]{0,95}(?:\[\d{0,8}\])?|[:=])\1(?!\*)")
_INLINE_FIELD = re.compile(
    r"(?<!\x60)(\x60{1,2})([\w$][\w$ .-]{0,127}(?:\[\d{0,8}\])?)\1(?=\*{0,3}[ \t]*[:=|])")
_FIELD_MARKUP = (
    r"^([ \t]*+(?:(?:#{1,6}|[-*+])[ \t]++)?)(\*{1,3}|_{1,3})(\x60{0,2})([\w$][\w$ .-]{0,127})\3([:=])\2")
_STYLED_FIELD = re.compile(_FIELD_MARKUP, re.M)
_MASKED_FIELD = re.compile(_FIELD_MARKUP + r"[ \t]++(\x60{0,2})<redacted>\6([.!?]?[ \t]*+\r?)$", re.M | re.I)
_BLOCK_PREFIX = re.compile(r"^(?:#{1,6}|[-*+])[ \t]++")
_TABLE = re.compile(r"\|([\w$ \t.-]{1,128})(?=\|([^|\r\n]*))")
# Only a cookie pair supplies a value. curl also accepts file names in the same option.
_CURL = re.compile(r"\bcurl(?:\.exe)?[ \t]+$", re.I)
_COOKIE_PATH = r"(?:[a-z]:[\\/])?[\w./\\-]{1,256}"
_COOKIE_FILE = re.compile(rf"""(["']?){_COOKIE_PATH}\.(?:txt|cookies|jar)\1(?=\s|$)""", re.I)
_COOKIE_PART = re.compile(rf"""["']?(?:[a-z]:[\\/]?|{_COOKIE_PATH})\Z""", re.I)
_COOKIE_PAIR = re.compile(r"""(?<!\S)(?:-b\s*|--cookie(?:\s+|=))["']?[\w.$-]{1,128}=""", re.I)
# A Wi-Fi QR payload can escape the semicolon in an SSID or put the password first.
_WIFI = re.compile(r"\bwifi:(?:(?:T|S|H|E|PH2|A|I|V|R):(?:\\[^\r\n]|[^;\\\r\n])*+;){0,12}+P:(?=[^;\r\n])", re.I)
_LOGIN_NUMBER = re.compile(rf"\b(?:{fields.LOGIN_CODE})\s+(?=\d)", re.I)
_VALUES = (_BEARER, commands.USER_LOGIN, commands.COMMAND, commands.NET_USE, commands.DOTTED,
           _NUMBERED, _NUMERIC, _BARE_VALUE, _COOKIE_PAIR, _WIFI, _LOGIN_NUMBER)


def _literal(text: str, start: int) -> bool:
    return start < len(text) and not commands.HIDDEN.match(text, start)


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
    for rule in (fields.PHRASE, fields.DISCLOSURE, _LABEL, commands.SHORT_OPTION, *_VALUES):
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
            if rule is fields.PHRASE and fields.topic(text, match, typing=True):
                return True
            if rule is fields.DISCLOSURE:
                if fields.how_to(text, match) or any(word.startswith(part) for word in fields.CONNECTORS + fields.ADJECTIVES):
                    return True
    return False


def _field_name(name: str) -> bool:
    return privacy.credential_name(privacy.unaccented(name), extra=privacy.FIELD_NAMES)


def _private_arguments(text: str, entry: bool) -> bool:
    # The console accepts accented commands. A bare "private" in code is a keyword.
    match = _COMMAND_ARGS.match(text)
    if match and (entry or match["slash"]) and privacy.unaccented(match["name"]).casefold() in {"private", "privado", "cofre", "vault"}:
        return True
    if ("/" not in text and ":" not in text and "=" not in text and "--" not in text
            and "checkpoint" not in text.casefold()):
        return False
    for candidate in _PASTED_PRIVATE.finditer(privacy.unaccented(text)):
        if candidate["goal"]:
            return True
        verb = candidate["verb"]
        assignment = candidate["assignment"]
        if not candidate["prefix"] and not assignment:
            continue
        if not verb:
            # Leave C++ visibility labels such as "private: int count;" intact.
            if candidate["prefix"] or candidate["name"].casefold() in {"privado", "cofre", "vault"} or assignment in (":", "="):
                return True
        elif verb.startswith("/"):
            return True  # An invalid command may still be offered for editing or retry.
        else:
            from .commands import COMMANDS, command_name
            if command_name(verb) in COMMANDS:
                return True
    return False


# Skip an introduction only when it would break a quoted cell. Keep shell commands
# like echo "$TOKEN" | ... intact for _command_cell.
_TABLE_INTRO = re.compile(r'^[^"\r\n,;|\t]++(?<=[ :=])(?="[^"\r\n,;|\t]*+(?:[\r\n,;|\t]|""))')
_COLUMN = re.compile(r"[\w$][\w$ .-]{0,127}(?:\([^()\r\n]{1,64}\))?")
_COLUMN_INDEX = re.compile(r"\[\d{0,8}\]\Z")
_NAMED_COLUMN = re.compile(fields.NAMED_FIELD, re.I)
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
    name = " ".join(_COLUMN_INDEX.sub("", name).split())
    return name if _COLUMN.fullmatch(name) else ""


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
    start, stop, width, labels = header
    if len(row) != width or not all(commands.HIDDEN.fullmatch(row[i].strip()) for i in labels):
        return False
    parts = "".join(lines[start:stop]).split(sep)
    if len(parts) != width:
        return False
    for i in labels:
        parts[i] = MASK
    if 0 in labels and (intro := _TABLE_INTRO.match(lines[start])):
        parts[0] = intro[0] + MASK
    # csv.reader still uses this list. Preserve each physical line and its ending
    # even when a caption collapses to a single mask in the inspection copy.
    masked = iter(sep.join(parts).splitlines())
    for number in range(start, stop):
        line = lines[number]
        lines[number] = next(masked, "") + line[len(line.rstrip("\r\n")):]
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


def _table_exposed(lines, sep, inspect_cells: bool) -> bool:
    import csv

    next_line = 0

    def records():
        # csv.reader can consume several physical lines for one record. A prefix
        # belongs to the introduction only on its first line, never inside a cell.
        for number, line in enumerate(lines):
            if number == next_line and (intro := _TABLE_INTRO.match(line)):
                line = line[intro.end():]
            yield line

    rows = csv.reader(records(), delimiter=sep, skipinitialspace=True)
    columns, pipe_columns = set(), set()
    header = None
    pair = divider = markdown = False
    for row in rows:
        start, next_line = next_line, rows.line_num
        if len(row) < 2:
            markdown = False
        if not row:
            continue
        if sep == "|" and (divider or not markdown):
            cells = [cell.strip() for cell in row if cell.strip()]
            if len(cells) >= 2 and all(_DIVIDER.fullmatch(cell) for cell in cells):
                markdown = True
                if divider:
                    divider = False
                    continue
        # Also align Markdown columns from the right. A command or an optional pipe
        # before the header should not move a password column out of the data rows.
        end = len(row) - int(not row[-1].strip())
        for i, cell in enumerate(row):
            # A quoted cell may contain a log with doubled quotes, or another table.
            # Inspect the decoded contents once, without recursively expanding nested records.
            if inspect_cells and len(row) >= 2 and ('"' in cell or "\n" in cell or "\r" in cell):
                if (_private_arguments(cell, False) or _identifiable(cell, operator=True)
                        or _contains_value(cell, inspect_cells=False)):
                    return True
            labelled = i in columns or end >= 2 and i - end in pipe_columns
            if labelled and cell.strip() and not commands.HIDDEN.fullmatch(cell.strip()):
                return True
        if header and _mask_headings(lines, sep, header, row):
            pair = False
        if pair:
            return True
        header, divider = None, False
        if len(row) < 2 or sep != "\t" and _STATEMENT.match(lines[start]):
            continue
        names = [_column_name(cell) for cell in row]
        labels = {i for i, name in enumerate(names) if _sensitive_column(name)}
        # A Markdown row can name its value in the preceding cell, even without outer pipes.
        if markdown and any(i + 1 < len(row) and _literal(row[i + 1].strip(), 0) for i in labels):
            return True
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
            # A public first heading can follow an introduction ("Compare host").
            # Keep its text intact, and still require exact captions after any sensitive field.
            if pair and 0 not in labels and not _caption(names[0]):
                names[0] = _column_name(row[0].strip().rpartition(" ")[2])
        # Markdown's optional outer pipes are not captions. Preserve their indices
        # for matching the data row, but require actual labels between them.
        first = int(sep == "|" and not row[0].strip())
        last = end if sep == "|" else len(row)
        if last - first >= 2 and all(map(_caption, names[first:last])):
            header = start, next_line, len(row), labels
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


def _checked_table(text: str, *, inspect_cells: bool = True) -> str | None:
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
            if _table_exposed(lines, sep, inspect_cells):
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


def _fenced_value(text: str) -> bool:
    """A field heading can supply its value on the next line, inside a Markdown code block."""
    if "\x60\x60\x60" not in text and "~~~" not in text:
        return False
    previous = fence = ""
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if fence:
            if line.startswith(fence) and not line.strip(fence[0]):
                fence = previous = ""
            elif not commands.HIDDEN.fullmatch(line):
                return True
        elif line.startswith(("\x60\x60\x60", "~~~")):
            name = _BLOCK_PREFIX.sub("", previous).strip("*_\x60").rstrip(":=").strip("*_\x60")
            if _sensitive_column(_column_name(name)):
                fence = line[:len(line) - len(line.lstrip(line[0]))]
            previous = ""
        else:
            previous = line
    return False


def _contains_value(text: str, *, inspect_cells: bool = True) -> bool:
    text = _checked_table(text, inspect_cells=inspect_cells)
    if text is None or _fenced_value(text) or _command_password(text):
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
    for match in fields.declarations(text):
        if _literal(text, match.end()):
            return True
    for match in fields.DISCLOSURE.finditer(text):
        if fields.how_to(text, match):
            predicate = fields.PREDICATE.match(text, match.end())
            if fields.ADVERB.match(text, match.end()) or predicate and text[predicate.end():] == "?":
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
        # A complete address before a source extension, such as a mailbox followed by .py, stays private.
        if match["domain"].count(".") == 1 and language_for(match["domain"]) and (
            start and text[start - 1] in "/\\" or _SELECTOR.search(text, max(0, start - 160), start)
            or match.end() == len(text) and _REVISION.fullmatch(match["domain"]) and _FILE_PREFIX.fullmatch(text, 0, start)
        ):
            continue
        if _FILE_VERSION.fullmatch(match["domain"]):
            continue
        return True
    return False


def _checks(digits: str) -> bool:
    """Whether the last digits confirm the others, as in a card (Luhn) or in a CNPJ. `1735300000000` is a moment in milliseconds."""
    luhn = sum(sum(divmod(int(digit) * (1 + place % 2), 10)) for place, digit in enumerate(reversed(digits)))
    if luhn % 10 == 0:
        return True
    if len(digits) != 14:
        return False
    for size in (12, 13):
        rest = sum(int(digit) * (2 + place % 8) for place, digit in enumerate(reversed(digits[:size]))) % 11
        if int(digits[size]) != (0 if rest < 2 else 11 - rest):
            return False
    return True


def _personal_number(text: str, *, operator: bool = True) -> bool:
    for match in _NUMBERS.finditer(text):
        start = match.start()
        if not operator and match[0].isdecimal() and len(match[0]) > 11 and not _checks(match[0]):
            continue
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
    r"|&(?:quot|apos|colon|equals|commat|lt|gt|amp|lbrack|rbrack|lsqb|rsqb|sol|#(?:[xX][0-9a-fA-F]{1,6}|[0-9]{1,7}));"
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
        # A code span can sit inside bold markup. Keep the original check too:
        # removing the backticks may join a label to the preceding word.
        if structured and text and "\x60" in text:
            plain = _INLINE_FIELD.sub(r"\2", text)
            if plain != text:
                yield _normalized(plain)
        if structured and text and ("*" in text or "_" in text) and (":" in text or "=" in text):
            plain = _STYLED_FIELD.sub(r"\1\4\5", text)
            if plain != text:
                yield plain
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


def _private_marker(text: str) -> bool:
    if "[" not in text:
        return False
    plain = privacy.unaccented(text)
    if privacy.PRIVATE_MARKER.search(plain):
        return True
    return bool(_INVISIBLE.search(plain) and privacy.PRIVATE_MARKER.search(_INVISIBLE.sub("", plain)))


def _identifiable(text: str, *, operator: bool = False) -> bool:
    # The files of a proposal are also checked one by one, with their names.
    if next(privacy.configured_positions(text, operator=operator, path="" if operator else ".diff"), None) is not None:
        return True
    # Only exact tags may omit a span. A near match must stop the turn instead.
    return bool(_private_marker(text) or privacy.credential_format(text)
                or "@" in text and _contact(text) or _personal_number(text, operator=operator))


_CODE_REFERENCE = re.compile(
    r'"(?:\*{3,}|!(?P<batch>[A-Z_][A-Z0-9_]{0,127})!|\$\{\{\s*(?:secrets|env)\.[A-Z_][A-Z0-9_]{0,127}\s*\}\})"')
_BATCH_VARIABLE = re.compile(r'"%([A-Z_][A-Z0-9_]{0,127})%"')


def sensitive_literal(text: str, path: str = "") -> bool:
    """Additional checks for proposed code. A reference like token = os.getenv(...) supplies no value."""
    # A quoted Batch variable like "%DB_PASSWORD%" must survive URL decoding in the inspection copy.
    if "%" in text:
        text = _BATCH_VARIABLE.sub(r'"$\1"', text)
    return any(_has_literal(form, path) for form in _inspection_forms(text))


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


_QUOTED_VALUE = re.compile(r"""(["'\x60])((?:(?!\1)[^\\\r\n]){1,300})\1""")


_NAMES_A_FIELD = re.compile(r"(?:header|cookie|scheme|param|field|name)\Z", re.I)


def _shown(name: str, value: str, path: str) -> bool:
    """`errors.password = "Password is required"`, `AUTH_HEADER = "Authorization"` and `password="secret"` in a test, as in the files of a project."""
    return (credential_text.built_by_the_program(value) or credential_text.fetch_mode(name, value)
            or privacy.credential_name(name) and credential_text.describes(name, value)
            or credential_text.in_a_test(path, value)
            or _NAMES_A_FIELD.search(name) is not None and value.replace("-", "_").isidentifier() and _field_name(value))


def _has_literal(text: str, path: str = "") -> bool:
    if _identifiable(text):
        return True
    for match in _LABEL.finditer(text):
        start = match.end()
        if start == len(text) or not (text[start].isdecimal() or text[start] in "\"'\x60"):
            continue
        name = match["name"] or match["flag"]
        if _field_name(name) and _literal(text, start) and not _environment_reference(text, start):
            if (quoted := _QUOTED_VALUE.match(text, start)) and _shown(name, quoted[2], path) or text[start] in "\"'" and credential_text.closes_a_label(text, start):
                continue
            if fields.inline_example(text, match, name) or match.start() >= 2 and commands.SHELL_SLICE.match(text, match.start() - 2):
                continue
            return True
    return False


def sensitive(text: str, *, entry: bool = False) -> bool:
    """Check one message, before processing, retaining, or forwarding it. Never cache inputs."""
    if not text:
        return False
    # In **Password:** <redacted>, the closing emphasis is not the password. Only unwrap
    # a complete masked line in the inspection copy, never punctuation inside an actual value.
    if "<" in text and ("*" in text or "_" in text):
        text = _MASKED_FIELD.sub(r"\1\4\5 <redacted>\7", text)
    return bool(privacy.privacy_flags({"message": text})) or _sensitive_forms(text, entry)


def sensitive_path(text: str) -> bool:
    """Inspect the path itself without asking the file scanner to check another path."""
    return bool(privacy._content_flags("message", text)) or _sensitive_forms(text, False)


def _sensitive_forms(text: str, entry: bool) -> bool:
    # Git Bash may expand both /checkpoint and its nested /private. Check the
    # original paths before escape decoding can turn a name like \total.py into a tab.
    if (":\\" in text or ":/" in text) and os.environ.get("MSYSTEM"):
        from .cli_arguments import _msys_roots
        paths = text.replace("\\", "/").casefold()
        restored = paths
        for root in sorted(_msys_roots(), key=len, reverse=True):
            restored = restored.replace(root.casefold() + "/", "/")
        if restored != paths and _private_arguments(_normalized(restored), entry):
            return True
    return any(form is None or _private_arguments(form, entry) or _identifiable(form, operator=True) or _contains_value(form)
               for form in _inspection_forms(text, structured=True))


def sensitive_entry(text: str) -> bool:
    """A private command with an argument must not fall back to an ordinary chat or a retry."""
    return sensitive(text, entry=True)


def read_terminal_bytes(fd: int) -> bytes:
    """Read one canonical POSIX terminal record without buffering a second line."""
    import io
    import select

    # A Ctrl+C arriving between the prompt and the blocking read can leave a
    # pending signal. Return to Python regularly even when no key is ready.
    while not select.select([fd], [], [], 0.25)[0]:
        pass
    line = os.read(fd, io.DEFAULT_BUFFER_SIZE)
    if b"\x03" in line:
        raise KeyboardInterrupt
    if not line.endswith(b"\n") or b"\x04" in line:
        raise EOFError
    return line[:-1]


def decode_terminal_line(line: bytes) -> str:
    # Linux keeps at most 4095 bytes and Enter. A full buffer cannot tell
    # an exactly fitting question from one whose tail was silently dropped.
    if sys.platform == "linux" and len(line) >= 4095:
        raise ValueError("A pergunta excede o orçamento de 4094 bytes UTF-8.")
    try:
        return line.decode(sys.stdin.encoding or "utf-8")
    except UnicodeDecodeError:
        raise ValueError("O prompt contém texto UTF-8 inválido.") from None


def read_line(prompt: str) -> str:
    """Avoid Python's automatic readline history when embedded in an interactive interpreter."""
    if sys.stdin is None or not sys.stdin.isatty():
        return input(prompt)
    if os.name == "posix" and sys.stdin is sys.__stdin__:
        print(prompt, end="", flush=True)
        return decode_terminal_line(read_terminal_bytes(sys.stdin.fileno())).removesuffix("\r")
    if os.name == "nt" and "readline" not in sys.modules:
        return input(prompt)
    print(prompt, end="", flush=True)
    line = sys.stdin.readline()
    if not line.endswith("\n"):  # EOF after an unfinished answer must not grant consent.
        raise EOFError
    return line[:-1].removesuffix("\r")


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


def _private_question(text: str, spans: list[tuple[int, int]] | None = None) -> str:
    """Validate the public question before any caller extracts a marked value."""
    if not isinstance(text, str):
        raise SensitivePrompt()
    visible = []
    start, tag = 0, ""
    for match in privacy.PRIVATE_MARKER.finditer(text):
        if not privacy.exact_private_marker(match):
            raise SensitivePrompt()
        name = match[2].lower()
        if not tag and not match[1]:
            visible.extend((text[start:match.start()], MASK))
            start, tag = match.end(), name
        elif match[1] and tag == name:
            if spans is not None:
                spans.append((start, match.start()))
            start, tag = match.end(), ""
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
    if not _INVISIBLE.sub("", question.replace(MASK, "")).strip():
        raise ValueError("Digite uma pergunta.")
    check(question)
    return question


def _copy_form(value: str) -> str:
    normalized = _INVISIBLE.sub("", unicodedata.normalize("NFKC", value))
    return " ".join(privacy.unaccented(normalized).casefold().split())


def _repeated_passage(question: str, text: str, spans: list[tuple[int, int]]) -> bool:
    visible = _copy_form(question).replace(MASK, "\0")
    for start, end in spans:
        passage = _copy_form(whole_characters(text[start:end]))
        if passage in ("", "...", "{}", MASK) or passage not in visible:
            continue
        # Match ordinary words as units, including one-letter keys. A fixed
        # regex keeps all private values out of the pattern cache.
        if passage.isascii() and passage.isalpha():
            if not any(word[0] == passage for word in re.finditer(r"[^\W_]+", visible)):
                continue
        return True
    return False


def without_private(text: str) -> str:
    """Omit marked spans without collecting their contents."""
    spans = []
    question = _private_question(text, spans)
    if spans and _repeated_passage(question, text, spans):
        # The exception can outlive the hidden turn.
        del text, question, spans
        raise SensitivePrompt()
    return question


def has_private_copy(question: str, texts: tuple[str, ...]) -> bool:
    """Check for repeated confidential passages outside the marked spans."""
    visible = _copy_form(question).replace(MASK, "\0")
    return any(_copy_form(text) in visible for text in texts)


def split_private(text: str) -> tuple[str, tuple[str, ...]]:
    """Extract marked values in order only for an explicit vault request."""
    spans = []
    question = _private_question(text, spans)
    try:
        return question, tuple(whole_characters(text[start:end], strict=True) for start, end in spans)
    except UnicodeDecodeError:
        # Discard the decoder's exception and its input bytes before reporting the error.
        pass
    raise ValueError("O prompt contém texto UTF-8 inválido.")


def reply(answer: str) -> dict:
    """One decision for display, structured output, history, copy and follow-up edits."""
    if not sensitive(answer):
        return {"answer": answer}
    from .i18n import tr
    return {"answer": tr("Possible sensitive data. This answer was left out of chat history."), "answer_withheld": True}
