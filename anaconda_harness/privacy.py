"""Find possible secrets in already captured source without returning content."""
from __future__ import annotations

import json
from itertools import chain
import tomllib
import unicodedata

from . import credential_commands as commands, credential_fields, credential_records, credential_text, lazy_re as re
from .integrity import unique_object
from .languages import language_for


# Stable rule IDs shared by serialized reports and display labels.
SENSITIVE_PATH_RULE = "sensitive_path"
PRIVATE_KEY_HEADER_RULE = "private_key_header"
PRIVATE_SPAN_RULE = "private_span"
RECOGNIZED_TOKEN_RULE = "recognized_token"
SENSITIVE_ASSIGNMENT_RULE = "sensitive_assignment"
CREDENTIAL_URL_RULE = "credential_url"
INVALID_CONFIGURATION_RULE = "invalid_configuration"

# Include incomplete markers so a missing bracket cannot turn hidden prose into public text.
PRIVATE_MARKER = re.compile(r"\[\s*+(/?)\s*+(private|privado|confidential|confidencial)\b\]?", re.I)
_BRACKET_TEXT = re.compile(r"[\[［][^\[\]［］\r\n]*+")
_END_OF_LINE = re.compile(r"[ \t]*+(?:[\r\n]|\Z)")
_INDEX_END = re.compile(r"[ \t]*+(?:[\r\n\[\]().,;:+*/%=<>!&|?{}#-]|\Z)")
_FORMAT_SLOT = re.compile(r"\{[A-Za-z_]\w*\}")
_FORMAT_PREFIX = re.compile(r"""(?<!\w)(?:fr?|rf)["'][^"'\r\n]*+\Z""", re.I)
_PRIVATE_KEY = re.compile(
    r"-----BEGIN (?:(?:RSA|EC|DSA|OPENSSH|ENCRYPTED|PGP|ED25519) )?"
    r"PRIVATE KEY(?: BLOCK)?-----"
)
_TOKEN_FORMS = (
    ("gh", r"[pousr]_[A-Za-z0-9]{20,255}", ""),
    ("github_pat_", r"[A-Za-z0-9_]{20,255}", ""),
    ("glpat-", r"[A-Za-z0-9_-]{20,255}", ""),
    ("xox", r"[baprs]-[A-Za-z0-9-]{20,255}", ""),
    ("sk-", r"(?:proj|svcacct|admin|ant)-[A-Za-z0-9_-]{20,255}", ""),
    ("sk-", r"[A-Za-z0-9_-]{20,255}", r"(?<![A-Za-z0-9])"),  # Skip the end of words such as task-.
    ("sk_", r"(?:live|test)_[A-Za-z0-9]{16,255}", ""),
    ("rk_", r"(?:live|test)_[A-Za-z0-9]{16,255}", ""),
    ("AKIA", r"[A-Z0-9]{16}", ""),
    ("ASIA", r"[A-Z0-9]{16}", ""),
    ("AIza", r"[A-Za-z0-9_-]{35}", ""),
    ("ya29.", r"[A-Za-z0-9_-]{30,255}", ""),
    ("eyJ", r"[A-Za-z0-9_-]{8,2048}\.eyJ[A-Za-z0-9_-]{8,4096}\.[A-Za-z0-9_-]{16,1024}", ""),
    ("npm_", r"[A-Za-z0-9]{36}", ""),
    ("pypi-", r"AgE[A-Za-z0-9_-]{50,1024}", ""),
    ("hf_", r"[A-Za-z0-9]{34}", ""),
    ("SG.", r"[A-Za-z0-9_-]{16,32}\.[A-Za-z0-9_-]{32,64}", ""),
    ("whsec_", r"[A-Za-z0-9+/]{24,255}", ""),
    ("xapp-", r"[0-9]-[A-Za-z0-9-]{20,255}", ""),
    ("gldt-", r"[A-Za-z0-9_-]{20,255}", ""),
    ("glrt-", r"[A-Za-z0-9_-]{20,255}", ""),
    ("dop_v1_", r"[a-f0-9]{64}", ""),
    ("shpat_", r"[a-fA-F0-9]{32}", ""),
    ("hvs.", r"[A-Za-z0-9_-]{24,512}", ""),
    ("dapi", r"[a-f0-9]{32}", ""),
    ("lin_api_", r"[A-Za-z0-9]{32,64}", ""),
    ("ATATT3x", r"[A-Za-z0-9_=-]{32,512}", ""),
    ("AGE-SECRET-KEY-1", r"[A-Z0-9]{50,70}", ""),
    ("APP_USR-", r"[0-9]{10,20}-[0-9]{6}-[a-f0-9]{32}(?:-[0-9]{4,20})?", ""),
    ("hooks.slack.com/services/", r"T[A-Za-z0-9]{6,20}/B[A-Za-z0-9]{6,20}/[A-Za-z0-9]{16,64}", ""),
    ("discord.com/api/webhooks/", r"[0-9]{15,22}/[A-Za-z0-9_-]{40,128}", ""),
    ("discordapp.com/api/webhooks/", r"[0-9]{15,22}/[A-Za-z0-9_-]{40,128}", ""),
)


def _any_of(*literals: str) -> re.Pattern:
    """One scan for the literals that a rule needs. Drop those that contain another one."""
    shortest = dict.fromkeys(text for text in literals if not any(other != text and other in text for other in literals))
    groups = {}
    # A presence check needs only one hit per line. Anchor each alternative on an infrequent
    # letter, then check the skipped prefix with a fixed-width lookbehind. The ranking only
    # affects speed, including for letters absent from this English frequency list.
    frequency = " etaoinshrdlucmfwypvbgkjqxz"
    for word in shortest:
        anchor = max(word, key=frequency.find)
        index = word.index(anchor)
        prefix = "(?<=" + re.escape(word[:index + 1]) + ")" if index else ""
        groups.setdefault(anchor, []).append(prefix + re.escape(word[index + 1:]))
    return re.compile("|".join(re.escape(key) + "(?:" + "|".join(rest) + ")" for key, rest in groups.items()))


_TOKEN_HINTS = _any_of(*(prefix for prefix, _, _ in _TOKEN_FORMS), ":AA", "uthorization", "UTHORIZATION")
_TELEGRAM_TOKEN = re.compile(r"(?<![A-Za-z0-9_])[0-9]{8,10}:AA[A-Za-z0-9_-]{33}(?![A-Za-z0-9_-])")
_AUTHORIZATION = re.compile(
    r"authorization['\"]?\s*[:=,]\s*(?:[fbru]{0,2}['\"])?(?:bearer|basic|token)\s+(?P<value>[A-Za-z0-9._~+/-]{16,4096}=*)",
    re.IGNORECASE)
_TOKEN_BODY = "(?:" + "|".join(guard + re.escape(prefix) + suffix for prefix, suffix, guard in _TOKEN_FORMS) + ")"
_TOKEN = re.compile(r"(?<![A-Za-z0-9_])" + _TOKEN_BODY + r"(?![A-Za-z0-9_])")
_PATH_TOKEN = re.compile(_TOKEN_BODY)
_ASSIGNMENT = re.compile(
    r"(?<![A-Za-z0-9_$-])(?:\$(?:env|global|script):)?(?P<name_quote>['\"]?)"
    r"(?P<name>[A-Za-z_$][A-Za-z0-9_$-]{0,127})(?P=name_quote)\s*(?:\]\s*|\{[^{}\r\n]{0,64}\}\s*)?"
    r"(?::\s*[A-Za-z_&][A-Za-z0-9_.\[\], |&]{0,127}\s*|\bAs\s+[A-Za-z][A-Za-z0-9_.]{0,63}\s*|:\s*&'[a-z_]{1,32}\s+str\s*)?"
    r"(?::=|=>|<-|:|=(?!=))\s*(?:[rRuUbB]{1,2})?(?P<quote>\"\"\"|\'\'\'|['\"`])"
    r"(?P<value>(?:\\[^\r\n]|(?!(?P=quote))[^\\\r\n])*)(?P=quote)"
)
_DEFINE = re.compile(r"^\s*#\s*define\s+(?P<name>[A-Za-z_]\w{0,127})\s+L?\"(?P<value>[^\"\r\n]*)\"")
_DSL_CALL = re.compile(r"^\s*(?P<name>[A-Za-z_]\w{0,127})\s*\(?\s*(?P<quote>['\"])(?P<value>[^'\"\r\n]*)(?P=quote)")
_SQL_PASSWORD = re.compile(
    r"\b(?:identified\s+(?:with\s+\S+\s+)?by|(?:with|encrypted|login|user\s+\S+)\s+password|set\s+password\s*=)"
    r"\s*=?\s*(?:password\s*)?\(?\s*N?(?P<quote>['\"])(?P<value>[^'\"\r\n]*)(?P=quote)", re.IGNORECASE)
_HTML_PASSWORD = re.compile(
    r"<input\b(?=[^<>]*\btype\s*=\s*['\"]?password\b)[^<>]*\bvalue\s*=\s*(?P<quote>['\"])(?P<value>[^'\"<>\r\n]*)(?P=quote)",
    re.IGNORECASE)
_PAIR = r"(?P<name>[A-Za-z_][A-Za-z0-9_.-]{0,127})"
_VALUE = r"(?P<value>\"[^\"\r\n]*\"|'[^'\r\n]*'|[^\s;'\"#&|]+)"
_DOCKER = re.compile(r"^\s*(?:ENV|ARG)\s", re.IGNORECASE)
# Assignments without quotes, by language. Files with these names are eligible sources as well.
_UNQUOTED = {
    "Dockerfile": (re.compile(rf"(?<!\S){_PAIR}={_VALUE}"),
                   re.compile(rf"^\s*ENV\s+{_PAIR}\s+(?!=){_VALUE}", re.IGNORECASE)),
    "Batch": (re.compile(r"(?:^|[&(])\s*@?set\s+(?:/[ap]\s+)?\"?(?P<name>[A-Za-z_][A-Za-z0-9_.-]{0,127})=(?P<value>[^\"&\r\n]+)",
                         re.IGNORECASE),
              re.compile(rf"\bsetx\s+(?:/m\s+)?{_PAIR}\s+{_VALUE}", re.IGNORECASE)),
    "Make": (re.compile(rf"^\s*(?:export\s+|override\s+)*{_PAIR}\s*(?:[:?+]{{0,3}}=)\s*{_VALUE}"),),
    "Fish": (re.compile(rf"(?:^|;)\s*set\s+(?:-[A-Za-z]+\s+|--[a-z]+\s+)*{_PAIR}\s+{_VALUE}"),),
    "Groovy": (_DSL_CALL, re.compile(rf"(?<=['\"]){_PAIR}=(?P<value>[^\s'\"]+)")),
    "SQL": (_SQL_PASSWORD,),
}
_SHELL_LANGUAGES = frozenset({"Bash", "Shell", "Zsh"})
_SHELL_ASSIGNMENT = re.compile(
    r"^\s*(?:export\s+)?(?P<name>[A-Za-z_][A-Za-z0-9_]{0,127})"
    r"\s*=\s*(?P<value>[^\s;'\"#]+)"
)
# Commands can appear inside comments, logs and strings passed to a subprocess.
_EMBEDDED_ENV = re.compile(
    r"""(?<![\w.-])(?P<command>(?i:export|env|set|-e|--env)\s++"?|(?i:\$env:)|//\s*+|/\*\s*+|["'\x60])?"""
    + _PAIR + r"(?P<equals>\s*+=\s*+)(?![=>])")
_ENV_EXPANSION = r"(?:\$?\{\{" + commands.ENV_BODY + r"\}\}|\$\{" + commands.ENV_BODY + r"\})"
_ENV_FALLBACK = commands.ENV_FALLBACK
_MIN_CODE_DIGITS = 4
_EMBEDDED_VALUE = re.compile(
    r"""<[^<>\r\n]++>(?=$|[\s,'"\x60;)\]])|(?:""" + _ENV_EXPANSION + r"""|[^\s,'"=$\x60;\\&|()\[\]]++|\$)++""")
_YAML_ASSIGNMENT = re.compile(
    r"(?:^\s*(?:-\s+)?|(?<!\$)[,{]\s*)(?P<quote>['\"]?)(?P<name>[A-Za-z_][A-Za-z0-9_-]{0,127})"
    r"(?P=quote)\s*:\s*+(?P<value>(?:" + _ENV_EXPANSION + r"""|[^$,'"#{}\[\]\r\n]++|\$)++)"""
)
_CONFIG_ASSIGNMENT = re.compile(
    r"^\s*(?:export\s+)?(?P<name>[A-Za-z_][A-Za-z0-9_.-]{0,127})"
    r"\s*[=:]\s*(?P<value>[^\s;'\"#]+)"
)
_CONFIG_SUFFIXES = (".properties", ".env", ".ini", ".cfg", ".conf")
# Try a scheme once per run of possible scheme characters, even with a numeric prefix before it.
_CREDENTIAL_URL = re.compile(
    r"(?<![A-Za-z0-9+.-])[0-9+.-]*[A-Za-z][A-Za-z0-9+.-]*://(?P<user>[^/\s:@'\"?#]*):(?P<password>[^/\s@'\"?#]+)@"
)
# A failed transport still consumes the field. Retrying after each colon is quadratic on a long paste.
_SCHEMELESS_DSN = re.compile(
    r"(?<![A-Za-z0-9_.-])(?P<user>[A-Za-z0-9_.-]+):(?P<password>[^@\s'\"]+)(?P<transport>@(?:tcp|udp|unix)\()?"
)
_CONNECTION_PASSWORD = re.compile(
    r"[;'\"`]\s*(?:password|pwd)\s*=\s*(?P<value>[^;'\"`\r\n]*)", re.IGNORECASE
)
_URL_PASSWORD_WORDS ={"password", "pass", "pwd", "secret", "senha"}
_NAME_SEGMENT = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+")
_PASSWORD_SEGMENTS = {"pwd", "pass", "passphrase"}
_PLACEHOLDER_PART = re.compile(
    r"^(?:(?:gh[pousr]_|github_pat_|glpat-|xox[baprs]-|sk-(?:proj-)?|"
    r"(?:sk|rk)_(?:live|test)_))?(?:your|replace|placeholder|example|dummy|"
    r"changeme|change[-_]me|not[-_]a[-_]real|insert|todo|redacted|"
    r"sua|seu|exemplo|substitua|troque|trocar|insira|coloque|preencha|digite|ficticia|ficticio)(?:[-_]|$)",
    re.IGNORECASE,
)
_REPEATED_TOKEN = re.compile(r"(?:^|[-_])([A-Za-z0-9])\1{7,}$", re.IGNORECASE)
_MASK = re.compile(r"[xX*#_.…-]{3,}\Z")
_REFERENCE = re.compile(r"(?:\$(?:(?i:env):)?[A-Za-z_][A-Za-z0-9_]*|\$\{[^{}]+\}|\$\([^()]+\)|![A-Za-z_][A-Za-z0-9_]*!|"
                        r"\$?\{\{[^{}]+\}\}|%[A-Za-z_][A-Za-z0-9_]*%|<[^<>]+>)\Z")
_JOINED_REFERENCE = re.compile(r"\$\{[A-Z_][A-Z0-9_]{0,127}\}(?:[-./:](?:<redacted>|\$\{[A-Z_][A-Z0-9_]{0,127}\})?){1,8}\Z")
_SENSITIVE_SUFFIXES = (
    "password", "passwd", "token", "apikey", "secret", "secretkey", "privatekey",
    "clientsecret", "accesskey", "authkey", "credential", "credentials",
    "signingkey", "encryptionkey", "masterkey", "sshkey",
    # Portuguese names used in the same roles.
    "senha", "segredo", "credencial", "credenciais", "chaveapi", "chavedeapi", "apichave", "chavesecreta",
    "chaveprivada", "chaveacesso", "chavedeacesso", "chavemestra",
)
# Every rule in _has_assignment needs one of these in the normalized text.
_NAME_HINTS = _any_of(*_SENSITIVE_SUFFIXES, "pwd", "pass", "identified", "authorization", "securestring",
                      "phpsessid", "codeverifier", "xgoogsignature", "código ", "codigo ", "chave",
                      "nome completo", "nome do", "nome da", "endereço", "endereco", "address", "conta ",
                      "cartão", "cartao", "agência ", "agencia ", "frase ", "data de ", "date of ",
                      "credit card", "full name", "phone", "my name", "telefone", "api key", "key api", "cpf", "cnpj",
                      "ssn", "iban", "cnh", "pix", "celular", "fone", "whatsapp", "cvv", "cvc", "matrícula", "matricula",
                      "code mfa", "code 2fa", "session id", "totp",
                      "número d", "numero d", "verificação", "verificacao", "private key", "access key", "signing key",
                      "encryption key", "recovery ", "2fa code", "mfa code", "auth code", "authentication code",
                      "backup code", "security code", "verification code", "one time ", "onetime ", "login code", "access code",
                      "sign in code", "signin code", "título de ", "titulo de ", "meu ", "card number", "account number",
                      "session.id", "session.key", "session.cookie", "connect.sid", "sessionid", "sessionkey", "api.key", "access.key", "npm", "auth=")
# These abbreviations are words. Looking for 'rg' in 'arg', or 'cep' in 'exception',
# would send large sections of ordinary source code through every assignment check.
_SHORT_FIELDS = tuple(re.compile(word + r"(?<=\b" + word + r")\b") for word in ("rg", "cep", "cel", "pin", "otp"))
# Portuguese puts the noun first: senha_banco and SENHA_SMTP correspond to db_password and SMTP_PASSWORD.
_PORTUGUESE_PASSWORD = re.compile(
    r"(?:.*[^a-z])?senhas?(?:d[eoa])?(?:banco(?:dedados)?|bd|db|smtp|email|admin|administrador|root|usuario|api|app|"
    r"mestra|atual|anterior|antiga|nova|servidor|producao|prod|acesso|rede|wifi|postgres|mysql|redis|sistema|certificado)\Z")
_CONCATENATION = re.compile(r"\s*[+.]\s*[\w$.()\[\]]+\s*[+.]\s*")
_LABEL = re.compile(r"[^\W\d_]+(?:[ '-][^\W\d_]+)*[ .:!?…*]*\Z")


def _placeholder(value: str) -> bool:
    value = value.strip()
    if fallback := _ENV_FALLBACK.fullmatch(value):
        value = fallback["value"].strip()
    return (
        not value
        or value.lower() in {"none", "null", "true", "false", "example", "test", "dummy", "exemplo", "teste", "?"}
        or _REFERENCE.fullmatch(value) is not None
        or value.startswith("$") and _JOINED_REFERENCE.fullmatch(value) is not None
        or "{{" in value and commands.masked_template_end(value, 0) == len(value)
        or _MASK.fullmatch(value) is not None
        or _PLACEHOLDER_PART.search(value) is not None
        or _REPEATED_TOKEN.search(value) is not None
    )


def masked_default_end(text: str, start: int) -> int | None:
    """A complete variable expansion with an empty, masked or indirect fallback value."""
    match = _ENV_FALLBACK.match(text, start)
    if match and match["name"].isupper() and _placeholder(match["value"]):
        return match.end()
    return None


def unaccented(name: str) -> str:
    if name.isascii():
        return name
    return "".join(c for c in unicodedata.normalize("NFD", name) if not unicodedata.combining(c))


def _normalize_name(text: str) -> str:
    return text.lower().replace("_", "").replace("-", "")


def credential_name(name: str, *, extra: frozenset[str] = frozenset()) -> bool:
    """Also accept caller-specific labels in normalized form."""
    normalized = _normalize_name(name)
    if normalized in extra or normalized.endswith(_SENSITIVE_SUFFIXES) or _PORTUGUESE_PASSWORD.fullmatch(normalized):
        return True
    segments = _NAME_SEGMENT.findall(name)  # by segment, so bypass and compass stay apart from db_pass
    return bool(segments) and segments[-1].lower() in _PASSWORD_SEGMENTS


def _dsns(text: str):
    if "(" in text and "@" in text:
        for match in _SCHEMELESS_DSN.finditer(text):
            if match["transport"]:
                yield match


def credential_format(text: str) -> bool:
    """Check even example values and credentials adjacent to other characters in operator input."""
    return bool(_PRIVATE_KEY.search(text) or _PATH_TOKEN.search(text) or _TELEGRAM_TOKEN.search(text)
                or any(_dsns(text)))


def _has_credential_url(line: str) -> bool:
    if "@" not in line:
        return False
    urls = _CREDENTIAL_URL.finditer(line) if "://" in line else ()
    for match in chain(urls, _dsns(line)):
        user, password = match.group("user"), match.group("password")
        if not (_placeholder(password) or password.lower() in _URL_PASSWORD_WORDS or password == user):
            return True
    return False


def _has_token(line: str) -> bool:
    if ":AA" in line and any(not _REPEATED_TOKEN.search(match.group()) for match in _TELEGRAM_TOKEN.finditer(line)):
        return True
    if "uthorization" in line or "UTHORIZATION" in line:
        if any(any(char.isdigit() for char in value) and not _placeholder(value)
               for value in (match.group("value") for match in _AUTHORIZATION.finditer(line))):
            return True
    for match in _TOKEN.finditer(line):
        start, end = match.span()
        if start and end < len(line) and line[start - 1] == "<" and line[end] == ">":
            continue
        if not _placeholder(match.group()):
            return True
    return False


def _literal_value(value: str) -> bool:
    """An unquoted value holds a literal unless it expands a variable or runs a command."""
    if len(value) > 1 and value[0] == value[-1] and value[0] in "'\"":
        value = value[1:-1]
    value = value.strip()
    return not value.startswith(("$", "`", "%", "!")) and not _placeholder(value)


def _spliced(value: str) -> bool:
    """Code between two string literals, as in ``", senha=" + senha + "]"``, is not a literal value."""
    return _CONCATENATION.fullmatch(value) is not None


def _assignments(line: str):
    """Yield assignments, including one inside the string given to an unrelated name."""
    position = 0
    while match := _ASSIGNMENT.search(line, position):
        if match["quote"] in ("'", '"') and credential_text.closes_a_label(line, match.start("quote")):
            position = match.end("quote")
            continue
        yield match
        # A YAML command such as run: TOKEN="..." also fits the optional type annotation.
        position = match.end() if credential_name(match.group("name")) else match.end("name")


def _renamed(name: str, value: str) -> bool:
    """A field map such as {"api_key": "apiKey"} spells the same name in two styles."""
    return name != value and value.isidentifier() and _normalize_name(name) == _normalize_name(value)


def _same_name(name: str, value: str) -> bool:
    """`API_TOKEN=parser.get("default", "api_token")` reads the setting that has the name of the variable."""
    return value.isidentifier() and "_" in value and _normalize_name(name) == _normalize_name(value)


def _label(name: str, value: str) -> bool:
    """Portuguese interface text such as senha: "Digite sua senha" describes a field instead of filling it."""
    normalized = _normalize_name(name)
    return ("senha" in normalized or "credencia" in normalized or "segredo" in normalized) and (
        " " in value.strip() and (value.strip()[0].isupper() or value.strip().endswith((".", "?", "!", ":", "…"))) or value.strip().casefold() in {"senha", "senhas", "segredo", "credencial", "credenciais"}
    ) and _LABEL.fullmatch(value.strip()) is not None


# Unlike an operator prompt, a program can legitimately reference variables and fields.
_COMMAND_FLAG = re.compile(commands.FLAG + r"|--(?P<equal>[a-z][\w-]{1,127})=\s*", re.I)
_LOGIN_OPTION = re.compile(r"-(?<![A-Za-z0-9-]-)u|--(?:proxy-)?user(?=\s|=)")
FIELD_NAMES = frozenset({
    "auth", "authorization", "proxyauthorization", "bearer", "cookie", "setcookie", "sessionid",
    "jsessionid", "phpsessid", "asp.netsessionid", "connect.sid", "xsessionid", "xsessionkey", "xgoogsignature",
    "passwordconfirm", "pincode", "codeverifier", "logincode", "accesscode", "palavrapasse",
    "sessionkey", "sessioncookie", "xauth", "xkey", "signature", "xsignature", "xamzsignature", "sig",
    "accesskeyid", "awsaccesskeyid", "passwordadmin", "passcode", "pin", "otp", "totp", "2fa", "cvv", "cvc",
    "cpf", "cnpj", "rg", "ssn", "passport", "passaporte", "telefone", "phone", "celular", "cartao", "cardnumber",
    "creditcard", "endereco", "address", "pix", "iban", "birthdate", "dob", "nascimento", "mfa", "cep",
    "recoverycode", "backupcode", "onetimecode", "securitycode", "verificationcode", "chavepix", "accountnumber",
    "authcode", "authheader", "authenticationcode", "mfacode", "2facode", "secretcode", "codigodeautenticacao",
    "cnh", "fone", "cel", "whatsapp", "datadenascimento", "nomecompleto", "nomedamae", "titulodeeleitor",
    "tokenpessoal", "chavepessoal", "credencialdeacesso", "pindeacesso", "telefoneresidencial",
    "fullname", "phonenumber", "dateofbirth", "numerodocartao", "numerodaconta",
    "datanascimento", "matricula", "enderecoresidencial", "senhatemporaria", "senhaprovisoria", "chavedeseguranca", "tokendesessao",
})
_SETTING_NAMES = FIELD_NAMES | {"email", "emailaddress"}
_COMMAND_NAMES = frozenset({"awsaccesskeyid", "accesskeyid", "authorization", "sessionid", "sessionkey"})
_OPERAND = re.compile(
    r""""(?:[^"\\\r\n]++|\\.)*+"|'(?:[^'\\\r\n]++|\\.)*+'|[^\s'";&|\x60]+""")
_QUOTED_END = re.compile(r"""(?:\\{0,3}["'])+(?=\s|$|[,}\])])""")
_EXPANSION = re.compile(r"(?:%[0-9]|\$\d+|\$\([^\r\n]+\)|\\\([^()\r\n]+\))")  # the last is of Swift


def _supplied(text: str, start: int, end: int | None = None) -> bool:
    if end is not None:
        if commands.HIDDEN.fullmatch(text, start, end):
            return False
        value = text[start:end]
    else:
        if commands.HIDDEN.match(text, start):
            return False
        # In a JSON string, the quotes around a shell variable may themselves be escaped.
        if reference := commands.VARIABLE.match(text, start):
            stop = reference.end()
            if stop == len(text) or text[stop].isspace() or _QUOTED_END.match(text, stop):
                return False
        match = _OPERAND.match(text, start)
        if not match:
            return False
        value = match[0]
    if len(value) > 1 and value[0] == value[-1] and value[0] in "'\"":
        value = value[1:-1]
    return not (_placeholder(value) or _EXPANSION.fullmatch(value))


_MINUS = re.compile(r"(?:\(\?|[)\]])-u[^\s:]*:\Z")
_SLICE = re.compile(r"\[-u\w+:\]")


def _minus(text: str, match) -> bool:
    """`(?-u:\\b)` in a regular expression, `f(a)-used(b):0` in JavaScript and `rows[-unread:]` in Python are not `-u user:password`."""
    return _MINUS.search(text[max(0, match.start() - 2):match.end()]) is not None or _SLICE.search(text, match.start(), match.end() + 1) is not None


def _command_arguments(text: str):
    if "-u" in text and ":" in text and _LOGIN_OPTION.search(text):
        for match in commands.USER_LOGIN.finditer(text):
            if _supplied(text, match.end()) and not _minus(text, match):
                yield match.end()
    if "\\\\" in text and "net" in text.lower():
        for match in commands.NET_USE.finditer(text):
            if _supplied(text, match.end()):
                yield match.end()
    for inspection, start, end in commands.password_fields(text):
        if _supplied(inspection, start, end):
            yield start


_NEXT_OPTION = re.compile(r"""--[a-z]|[-/]\s|\[[a-z][\w-]{0,31}\](?=["'\s]|$)""")


def _about_the_option(line: str, start: int) -> bool:
    """`the --password and --user options` `--token - Token of the server` and `--secret [key]` give no value."""
    return _NEXT_OPTION.match(line, start) is not None or credential_text.links(line, start)


def _command_field(line: str) -> bool:
    for match in _COMMAND_FLAG.finditer(line):
        name = match["flag"] or match["equal"]
        sensitive = credential_name(name, extra=_COMMAND_NAMES) or match["equal"] and name.lower() == "auth"
        if sensitive and _supplied(line, match.end()) and not (match["flag"] and _about_the_option(line, match.end())):
            return True
    if any(_supplied(line, match.end()) and not (match[0][0] in "aA" and credential_text.links(line, match.end()))
           for match in commands.COMMAND.finditer(line)):
        return True
    if "." not in line:
        return False
    for match in commands.DOTTED.finditer(line):
        start = match.end()
        if start < len(line) and (match["item"] or line[start] in "'\"" or line[start].isdigit()
                                  or commands.MIXED_VALUE.match(line, start)):
            if _supplied(line, start):
                return True
    return False


def setting_name(name: str) -> bool:
    return credential_name("".join(unaccented(name).split()), extra=_SETTING_NAMES)


_FILLED_LATER = re.compile(r"\{(?:[^\W\d]\w{0,63})?\}|%s|%\([^\W\d]\w{0,63}\)s|\.{3}|…")  # `<password>{password}</password>` in a program
_TEMPLATE_VARIABLE = re.compile(r"\$\{\{\s*+(?:secrets|vars|env)\.[A-Za-z_]\w*+\s*+\}\}")


def _record_reference(value: str) -> bool:
    """Only a complete variable or an indirect fallback can stand in for a supplied record."""
    if fallback := _ENV_FALLBACK.fullmatch(value):
        value = fallback["value"].strip()
        if not value or commands.HIDDEN.fullmatch(value):
            return True
    return bool(commands.VARIABLE.fullmatch(value) or _TEMPLATE_VARIABLE.fullmatch(value) or _FILLED_LATER.fullmatch(value))


def configured_positions(text: str, *, operator: bool = False, path: str = ""):
    """Identify literal settings by position. Never put the value in a finding."""
    for names, value, position in commands.configuration_values(text):
        if not value or commands.HIDDEN.fullmatch(value) or credential_text.in_a_test(path, value):
            continue
        if not operator and (credential_text.built_by_the_program(value) or any(credential_text.fetch_mode(name, value) for name in names)):
            continue
        if not operator and (_placeholder(value) or value in {"dev", "development", "testing", "local"}):
            continue
        if any(map(setting_name, names)) and (operator or not any(_same_name(name, value) for name in names)):
            yield position
    json_file = path.endswith(".json")
    for value, position in credential_records.values(text, setting_name, code=path.endswith(credential_fields.PROGRAMS)):
        # Only bare JSON booleans are switches. In a quoted string, position points at the opening quote.
        if json_file and value in {"false", "true"} and text.startswith(value, position):
            continue
        # A literal in an explicit record may be a short password or even a word such as "test".
        if value and not commands.HIDDEN.fullmatch(value) and (operator or not _record_reference(value)):
            yield position


def _value_lines(source: str, path: str) -> set[int]:
    """Report the line with the value, including multiline calls and shell continuations."""
    positions = set(_command_arguments(source))
    positions.update(configured_positions(source, path=path))
    if "[" in source and "," in source:
        for start, command in commands.argument_lines(source):
            if any(_command_arguments(command)) or _command_field(command):
                positions.add(start)
    return _line_numbers(source, sorted(positions))


_MEMBER = re.compile(r"\[PRIVATE\.[A-Z][A-Z\d_]*\]")  # `this[PRIVATE.CONNECT]()`
_JSDOC = re.compile(r"\*\s*@(?:param|prop(?:erty)?)\s+\{[^{}\r\n]*\}\s+\Z")  # `* @property {boolean} [private] Make the file private.`


def exact_private_marker(tag) -> bool:
    return tag[0].isascii() and tag[0] == f"[{tag[1]}{tag[2]}]"


def _unpaired_marker(tag) -> bool:
    """Keep an index expression or a closing tag shown alone in documentation."""
    source = tag.string
    if _MEMBER.match(source, tag.start()):
        return False
    if not exact_private_marker(tag):
        return True
    before = source[max(0, tag.start() - 64):tag.start()]
    if not tag[1] and _JSDOC.search(before):
        return False
    if tag[1]:
        return not (before.rstrip(" \t").endswith(":") and _END_OF_LINE.match(source, tag.end()))
    if before and (before[-1].isalnum() or before[-1] in "_])"):
        return not _INDEX_END.match(source, tag.end())
    return True


def _marked_positions(source: str):
    """Keep stand-alone code references and unfilled examples. Never rewrite submitted source."""
    if "[" not in source:
        return
    opening = None
    for tag in PRIVATE_MARKER.finditer(source):
        if not tag[1]:
            if opening is not None and _unpaired_marker(opening):
                yield opening.start()
            opening = tag
            continue
        if opening is None:
            if _unpaired_marker(tag):
                yield tag.start()
            continue
        start = opening.start()
        value = source[opening.end():tag.start()].strip()
        paired = exact_private_marker(opening) and exact_private_marker(tag) and opening[2].lower() == tag[2].lower()
        opening = None
        if paired and value in {"", "…", "...", "<redacted>", "{}"}:
            continue
        # Only a nearby f-string prefix makes a braced identifier a slot.
        # Bound the lookbehind so repeated markers cannot rescan the whole line.
        if paired and _FORMAT_SLOT.fullmatch(value) and _FORMAT_PREFIX.search(source, max(0, start - 256), start):
            continue
        yield start
    if opening is not None and _unpaired_marker(opening):
        yield opening.start()


def _marked_lines(source: str) -> set[int]:
    lines = _line_numbers(source, _marked_positions(source))
    if (source.isascii() and "\0" not in source) or ("[" not in source and "［" not in source):
        return lines
    # Check unusual tag spellings without normalizing the source or changing its offsets.
    from .prompt_privacy import _private_marker
    positions = (part.start() for part in _BRACKET_TEXT.finditer(source)
                 if (not part[0].isascii() or "\0" in part[0])
                 and _private_marker(unicodedata.normalize("NFKC", part[0])))
    return lines | _line_numbers(source, positions)


def _line_numbers(source: str, positions) -> set[int]:
    lines = set()
    previous, number = 0, 1
    for position in positions:
        number += (source.count("\n", previous, position) + source.count("\r", previous, position)
                   - source.count("\r\n", previous, position))
        lines.add(number)
        previous = position
    return lines


def _unquoted_assignment(line: str, language: str | None) -> bool:
    patterns = _UNQUOTED.get(language or "", ())
    if language == "Dockerfile" and not _DOCKER.match(line):
        patterns = ()
    for pattern in patterns:
        for match in pattern.finditer(line):
            name = match.groupdict().get("name")
            if (name is None or credential_name(name)) and _literal_value(match.group("value")):
                return True
    return False


# A .NET assembly publishes the hash of its key, and `samples_per_token` is a number.
_DECLARATION = re.compile(r"0x[0-9a-f]{1,8}\b(?!\w)", re.I)  # `POLICY_CREATE_SECRET = 0x00000020`
_TYPE = re.compile(r"\s*(?:export\s+)?(?:declare\s+)?type\s+\w+(?:<[^<>]*>)?\s*=")  # of TypeScript
_PUBLIC_TOKEN = re.compile(r"(?:PublicKey|_per_)Token\Z", re.I)


def _attribute(value: str) -> bool:
    return "." in value and all(part.isidentifier() for part in value.split("."))


def _embedded_environment(line: str, path: str, language: str | None) -> bool:
    if "${" in line:
        for match in _ENV_FALLBACK.finditer(line):
            if credential_name(match["name"]) and not _placeholder(match["value"]):
                return True
    if "=" not in line:
        return False
    path = path.lower()
    script = language in _SHELL_LANGUAGES or path.endswith((".yml", ".yaml", ".md", ".log", ".rst"))
    for field in _EMBEDDED_ENV.finditer(line):
        if not credential_name(field["name"]) or _PUBLIC_TOKEN.search(field["name"]) or _DECLARATION.match(line, field.end()) or _TYPE.match(line):
            continue
        # Read operands separately so that cmd=DB_PASSWORD=... still visits the inner assignment.
        start = field.end()
        expansion = start + 1 if line.startswith(('"', "'"), start) else start
        default = _ENV_FALLBACK.match(line, expansion)
        if default and not _placeholder(default["value"]):
            return True
        operand = _EMBEDDED_VALUE.match(line, start)
        if not operand or line.startswith(("(", "["), operand.end()):
            continue
        value = operand[0]
        if not _supplied(line, start, operand.end()) or _same_name(field["name"], value) or credential_text.name_of_a_token(field["name"], value):
            continue
        in_text = path.endswith((".txt", ".diff")) and (not field.start() or line[field.start() - 1].isspace())
        if field["command"] or ((script or in_text) and field["equals"] == "="):
            return True
        # Outside a command, a bare identifier often denotes a variable or an attribute in code.
        if value.isdecimal() and len(value) >= _MIN_CODE_DIGITS:
            return True
        if len(value) >= 8 and any(c.isdecimal() for c in value) and not _attribute(value):
            return True
    return False


def _has_assignment(line: str, path: str) -> bool:
    if credential_fields.supplied_in_source(line, path):
        return True
    language = language_for(path)
    if _command_field(line) or _unquoted_assignment(line, language) or _embedded_environment(line, path, language):
        return True
    if "define" in line and (match := _DEFINE.match(line)):
        return credential_name(match.group("name")) and not (_placeholder(match.group("value")) or credential_text.describes(match.group("name"), match.group("value")))
    if "nput" in line or "NPUT" in line:
        if any(not _placeholder(match.group("value")) for match in _HTML_PASSWORD.finditer(line)):
            return True
    if ":" not in line and "=" not in line and "<-" not in line:
        return False
    if any(not _placeholder(match.group("value")) for match in _CONNECTION_PASSWORD.finditer(line)):
        return True
    path = path.lower()
    name = re.split(r"[\\/]", path)[-1]
    if path.endswith(_CONFIG_SUFFIXES) or name.startswith(".env."):
        match = _CONFIG_ASSIGNMENT.match(line)
        if match and credential_name(match.group("name")):
            value = match.group("value")
            # An interface text has spaces, and the pattern stops at the first one.
            if not value.startswith(("$", "`")) and not _placeholder(value) and not credential_text.describes(match.group("name"), line[match.start("value"):]):
                return True
    shell = language in _SHELL_LANGUAGES or path.endswith((".sh", ".bash")) or line.lstrip().startswith("export ")
    for match in _assignments(line):
        if shell and match.group("quote") == "`":
            continue
        name, value = match.group("name"), match.group("value")
        if match.group("name_quote") and line[:match.start()].rstrip().endswith("?"):
            continue  # `shown ? "hidePassword" : "showPassword"` names no value
        if credential_name(name) and not (_placeholder(value) or _label(name, value) or _spliced(value) or _renamed(name, value) or credential_text.describes(name, value) or credential_text.in_a_test(path, value)):
            return True
    if shell:
        match = _SHELL_ASSIGNMENT.match(line)
        if match and credential_name(match.group("name")):
            value = match.group("value")
            if not value.startswith(("$", "`")) and not _placeholder(value):
                return True
    if path.endswith((".yaml", ".yml")):
        for match in _YAML_ASSIGNMENT.finditer(line):
            value = match.group("value")
            if credential_name(match.group("name")) and not (_placeholder(value) or _label(match.group("name"), value) or credential_text.describes(match.group("name"), value)):
                return True
    return False


def _config_flag(path, source):
    """Check decoded JSON/TOML field names and scalars without retaining their values."""
    if not path.casefold().endswith((".json", ".toml")):
        return None
    try:
        root = json.loads(source, object_pairs_hook=unique_object) if path.casefold().endswith(".json") else tomllib.loads(source)
    except (ValueError, RecursionError, OverflowError):
        return INVALID_CONFIGURATION_RULE
    from .structured_privacy import contains_value
    return SENSITIVE_ASSIGNMENT_RULE if contains_value(root) else None


def path_token(path: str) -> bool:
    """Recognize provider tokens even when embedded in a filename."""
    return bool(_PRIVATE_KEY.search(path) or any(
        not _placeholder(match.group()) for match in _PATH_TOKEN.finditer(path)))


_PLAIN_NAME = re.compile(r"[A-Za-z_./\\-]+")


def display_path(path: str) -> str:
    """Withhold a credential, a personal identifier or an explicit disclosure in a Git path."""
    if path_token(path):
        return "[caminho oculto]"
    if not _PLAIN_NAME.fullmatch(path):
        from .prompt_privacy import sensitive_path
        if sensitive_path(path):
            return "[caminho oculto]"
    return path


def public_preview(value):
    """Hide private paths in plan, index and policy values before printing or retaining them."""
    if isinstance(value, str):
        return display_path(value)
    if isinstance(value, list):
        return [public_preview(item) for item in value]
    if isinstance(value, dict):
        return {key: public_preview(item) for key, item in value.items()}
    return value


def _source_segments(text: str):
    """Inspect every splitlines segment but only CR, LF and CRLF advance a Git source line."""
    if not any(mark in text for mark in "\v\f\x1c\x1d\x1e\x85\u2028\u2029"):
        return enumerate(text.splitlines(), 1)
    from .python_bindings import physical_lines
    return ((number, segment) for number, row in enumerate(physical_lines(text), 1) for segment in row.splitlines())


def _name_lines(source: str) -> set[int]:
    """Scan the normalized text once, counting physical lines even if a dash-only row disappears."""
    if "\r" in source:
        source = source.replace("\r\n", "\n").replace("\r", "\n")
    text = source.lower()
    result = set()
    normalized = text.replace("_", "").replace("-", "")
    for pattern in (*_SHORT_FIELDS, _NAME_HINTS):
        body = normalized if pattern is _NAME_HINTS else text
        previous, number = 0, 1
        for match in pattern.finditer(body):
            number += body.count("\n", previous, match.start())
            result.add(number)
            previous = match.end()
    return result


def privacy_flags(files: dict[str, str]) -> list[dict]:
    """Return deterministic path/line/rule warnings for possible sensitive content.

    Only in-memory text is inspected; no source snippets or matched values are
    returned. Heuristics are conservative and do not establish that content is
    safe or that a detected value is an active credential.
    """
    flags = []
    for path in sorted(files):
        shown = display_path(path)
        if shown != path:
            flags.append({"path": shown, "line": None, "rule": SENSITIVE_PATH_RULE})
            continue
        flags.extend(_content_flags(path, files[path]))
    return flags


def _content_flags(path: str, source: str) -> list[dict]:
    """Inspect content independently of the path used to label it."""
    flags = []
    # Look for the literals that each rule needs in the whole text, then only in the lines that have them.
    keys, tokens = "PRIVATE KEY" in source, _TOKEN_HINTS.search(source)
    names, urls = _name_lines(source), "@" in source
    value_lines = _value_lines(source, path.lower())
    if path.lower().endswith((".md", ".mdx", ".csv", ".tsv", ".yml", ".yaml", ".properties")):
        from .structured_privacy import value_lines as structured_lines
        value_lines.update(structured_lines(path.lower(), source))
    marked = _marked_lines(source)
    lines = _source_segments(source) if keys or tokens or names or urls or value_lines or marked else ()
    for number, line in lines:
        if number in marked:
            marked.remove(number)
            flags.append({"path": path, "line": number, "rule": PRIVATE_SPAN_RULE})
        if keys and _PRIVATE_KEY.search(line):
            flags.append({"path": path, "line": number, "rule": PRIVATE_KEY_HEADER_RULE})
        if tokens and _TOKEN_HINTS.search(line) and _has_token(line):
            flags.append({"path": path, "line": number, "rule": RECOGNIZED_TOKEN_RULE})
        if number in value_lines or number in names and _has_assignment(line, path):
            value_lines.discard(number)
            flags.append({"path": path, "line": number, "rule": SENSITIVE_ASSIGNMENT_RULE})
        if urls and _has_credential_url(line):
            flags.append({"path": path, "line": number, "rule": CREDENTIAL_URL_RULE})
    if not flags:
        rule = SENSITIVE_ASSIGNMENT_RULE if None in value_lines else _config_flag(path, source)
        if rule:
            flags.append({"path": path, "line": None, "rule": rule})
    return flags


# A patch hunk can start inside a configuration object or stop in the middle of a credential list.
# Locate list boundaries only. The normal parser still interprets the keys, values and nested objects.
_CONFIG_STRING = r"""(?<!\\)(?:"(?:[^"\\\r\n]++|\\.)*+"|'[^'\r\n]*+')"""
_ARRAY_FIELD = re.compile(rf"(?<![\w-])(?P<key>{_CONFIG_STRING}|[A-Za-z_][\w.-]{{0,127}})[ \t]*[:=]\s*\[")
_ARRAY_TOKENS = re.compile(rf"{_CONFIG_STRING}|#[^\r\n]*|[\[\]]")


def sensitive_fragment(path: str, text: str) -> bool:
    """An incomplete JSON or TOML hunk is not by itself a privacy warning."""
    flags = privacy_flags({path: text})
    if not flags or flags[0]["rule"] != INVALID_CONFIGURATION_RULE:
        return bool(flags)
    position = 0
    while field := _ARRAY_FIELD.search(text, position):
        position = field.end()
        name = field["key"].strip("'")
        if name.startswith('"'):
            try:
                name = json.loads(name)
            except ValueError:
                continue
        if not credential_name(name):
            continue
        depth = 1
        for token in _ARRAY_TOKENS.finditer(text, position):
            if token[0] == "[":
                depth += 1
            elif token[0] == "]":
                depth -= 1
                if not depth:
                    position = token.end()
                    break
        if depth:
            position = len(text)
        assignment = text[field.start():position]
        if depth:
            # Close only the local inspection copy. Never complete missing data or change the proposal.
            assignment = assignment.rstrip().removesuffix(",") + "]" * depth
        if path.casefold().endswith(".json"):
            assignment = "{" + assignment + "}"
        if _config_flag(path, assignment):
            return True
    return False
