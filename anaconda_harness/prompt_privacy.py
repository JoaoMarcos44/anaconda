"""Local checks for operator text. No snippets, matched values or fingerprints leave this module."""
from __future__ import annotations

import sys
import unicodedata

from . import lazy_re as re, privacy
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
    r"""(?<![\w-])(?:--)?(?P<name>[a-z_$2][\w$-]{0,127})["'\x60]?\s*"""
    r"""(?:\]\s*)?(?::=|=>|<-|[:=])\s*|(?<!\S)--(?P<flag>[a-z][\w-]{0,127})\s+""", re.I)
_EXTRA = frozenset({
    "auth", "authorization", "proxyauthorization", "bearer", "cookie", "setcookie", "sessionid",
    "sessionkey", "sessioncookie", "xauth", "xkey", "signature", "xamzsignature", "sig",
    "accesskeyid", "passcode", "pin", "otp", "totp", "2fa", "cvv", "cvc", "cpf", "cnpj", "rg",
    "ssn", "passport", "passaporte", "telefone", "phone", "celular", "cartao", "cardnumber",
    "creditcard", "endereco", "address", "pix", "iban", "birthdate", "dob", "nascimento", "mfa",
    "recoverycode", "backupcode", "onetimecode", "securitycode", "chavepix", "accountnumber",
})
_PHRASE = re.compile(
    r"\b(?:api[ -]key|private key|access (?:key|token)|auth token|secret key|client secret|"
    r"chave (?:de |da )?(?:api|acesso|pix|privada|secreta)|(?:c[oó]digo|token) de (?:acesso|verifica[cç][aã]o)|"
    r"data de nascimento|date of birth|credit card|cart[aã]o de cr[eé]dito|n[uú]mero do cart[aã]o|"
    r"senha(?: (?:d[oa]|de) [\w-]{1,32})?|password|passwd|passphrase|secret|segredo|token|"
    r"cpf|cnpj|ssn|telefone|celular|phone(?: number)?|endere[cç]o|address|pin|otp|cvv|cvc|cart[aã]o|"
    r"chave|credencial|credential)"
    r"(?:\s+(?:é|is)\b\s*[:=]?|\s*[:=])\s*", re.I)
_DISCLOSURE = re.compile(
    r"\b(?:(?:minha|meu|my)\s+(?:senha|password|token|secret|segredo|chave (?:da |de )?api|api[ -]key)\s+(?:e\s+)?"
    r"|(?:api[_-]key|access[_-]token|client[_-]secret|db[_-]password|x[_-]api[_-]key)\s+)"
    r"(?![é:]|is\b|=|<redacted>|(?:do|da|de|for|from|in|está|foi|was|has|expires|expirou)\b)", re.I)
_BEARER = re.compile(r"\bbearer\s+(?!tokens?\b(?:\s*[?.!]|$))", re.I)
_EMAIL = re.compile(
    r"(?<![\w.+/\\-])[\w.!#$%&'*+=?^_\x60{|}~-]{1,64}@(?P<domain>[\w-]{1,63}(?:\.[\w-]{1,63}){0,10}\.[a-z]{2,63})\b", re.I)
_SELECTOR = re.compile(r"\b(?:defs|callers|calls|imports):[\w.$:#?!*-]{0,128}$", re.I)
_URL_LOGIN = re.compile(r"://[^/\s?#@]+@")
_NUMBERS = re.compile(
    r"(?<!\w)(?:\d{3}\.\d{3}\.\d{3}-\d{2}|\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}|\d{3}-\d{2}-\d{4}|"
    r"\d{11}|(?!([0-9])\1{12})(?:\d[ -]?){12,18}\d|\+?\d{1,3}[ .-]?\(\d{2,3}\)[ .-]?\d{4,5}[ .-]?\d{4}|"
    r"\(\d{2,3}\)\s?\d{4,5}[ .-]?\d{4}|(?:\+55[ .-]?)?\d{2} \d{4,5}-\d{4}|\d{3}-\d{3}-\d{4})(?!\w)")
_LOCATION = re.compile(r"\.([a-zA-Z0-9]{1,16}):$")
_FORMAT = re.compile("[\u00ad\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]")
_PRIVATE = re.compile(r"\[\s*(?:/\s*)?(?:privado|private)\b", re.I)
_PRIVATE_ARGS = re.compile(r"^\s*/(?:private|privado)(?:\s+|=)\S", re.I)
_BARE_PRIVATE_ARGS = re.compile(r"^\s*(?:private|privado)(?:\s+|=)\S", re.I)
_HIDDEN = re.compile(r"""["'\x60]?(?:(?:bearer|basic|token)\s+)?<redacted>["'\x60]?(?=$|[\s,.;!?\)\]}])""", re.I)


def _literal(text: str, start: int) -> bool:
    return start < len(text) and not _HIDDEN.match(text, start)


def _contains_value(text: str) -> bool:
    for match in _LABEL.finditer(text):
        name = match["name"] or match["flag"]
        if privacy.credential_name(name, extra=_EXTRA) and _literal(text, match.end()):
            return True
    return any(_literal(text, found.end()) for rule in (_PHRASE, _BEARER, _DISCLOSURE) for found in rule.finditer(text))


def _contact(text: str) -> bool:
    if _URL_LOGIN.search(text):
        return True
    for match in _EMAIL.finditer(text):
        # A selector such as callers:total@shop.py is a reference to a source file.
        if not (language_for(match["domain"]) and _SELECTOR.search(text, max(0, match.start() - 160), match.start())):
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


def sensitive(text: str) -> bool:
    """Check one message, before processing, retaining, or forwarding it. Never cache inputs."""
    if not text:
        return False
    if privacy.privacy_flags({"message": text}):
        return True
    if not text.isascii():
        text = _FORMAT.sub("", unicodedata.normalize("NFKC", text))
    return bool(
        _PRIVATE.search(text) or _PRIVATE_ARGS.match(text) or privacy.credential_format(text)
        or "@" in text and _contact(text)
        or _personal_number(text) or _contains_value(text)
    )


def sensitive_entry(text: str) -> bool:
    """A private command with an argument must not fall back to an ordinary chat or a retry."""
    return bool(_BARE_PRIVATE_ARGS.match(text)) or sensitive(text)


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
    for message in messages:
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
