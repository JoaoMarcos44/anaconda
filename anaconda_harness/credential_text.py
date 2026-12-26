"""Text about a credential, which is not one: `forgotPassword: "Forgot your password?"` and `token: "https://api.example.com/oauth/token"`.

A project with a sign-in screen has many such lines. Without this check, the secret filter would keep its files out of every question.
Each form accepts only words, addresses and names. A value with a digit inside a word, with mixed case or with symbols stays a possible secret.
"""
from __future__ import annotations

import unicodedata

from . import lazy_re as re

_LONGEST, _LONGEST_WORD = 300, 20
_HOLE = r"(?:\$?\{\{?[\w\s.$()\[\]?:|'\"-]{0,60}\}?\}|\\\([^()\r\n]{0,60}\)|%(?:\(\w{1,40}\))?[sdr])"
_ONLY_HOLES = re.compile(rf"(?=.*(?:[{{%]|\\\()){_HOLE}(?:[\s:;,.'\"/|*-]{{0,6}}{_HOLE}){{0,8}}[\s:;,.'\"*-]{{0,6}}\Z")
_WORD = r"[^\W\d_]+(?:(?:['’]{1,2}|-)[^\W\d_]+)*"
_PIECE = rf"(?:{_WORD}|\d{{1,3}}|{_HOLE})"
_PHRASE = re.compile(rf"[¿¡(]?{_PIECE}(?:[.,;:!?…。，、)]{{0,3}}[\s/(¿¡]{{1,3}}{_PIECE}){{0,40}}[\s.,:!?…*)。？！：]{{0,4}}\Z")
_WORDS = re.compile(r"[^\W\d_]+")
# What people call a credential in the languages of most interfaces, without accents.
_NOUN = re.compile(
    r"(?:passwords?|passphrases?|passcodes?|tokens?|secrets?|credentials?|keys?|senhas?|segredos?|credencia(?:l|is|les)|credenzial[ei]|chaves?|contrase(?:nas?|nyes|nya)|claves?|llaves?|"
    r"passe|cles?|passw(?:or|oer)t(?:er)?|kennwort|schlussel|wachtwoord(?:en)?|sleutel|adgangskoder?|kodeord|losenord|passord|salasana|heslo|haslo|jelszo|parol[aei]?|lozinka|zaporka|geslo|slaptazodis|sifre|kata)\Z")
# A name that says what to do with the credential, or what is wrong with it, holds a text, a route or an event.
_ACTIONS = frozenset(
    "show hide forgot forgotten reset change update invalid missing expired wrong incorrect create delete remove revoke generate regenerate copy read verify validate enter lost recover request require required "
    "mostrar esconder ocultar esqueci esqueceu redefinir trocar alterar mudar recuperar criar gerar copiar invalida invalido informe digite olvide cambiar restablecer".split())
_SEGMENT = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+")
_EVENT = re.compile(r"[A-Za-z]{1,20}(?:[-_.][A-Za-z]{1,20}){0,7}\Z")
_FETCH = frozenset(("include", "same-origin", "omit"))  # what `fetch(url, {credentials: ...})` takes
_FIXTURE = re.compile(r"(?:[a-z]{1,16}|[A-Z][a-z]{1,15})\d{0,3}\Z|\d{1,4}\Z")
_TEST = re.compile(r"(?i)(?:^|/)(?:tests?|__tests__|specs?)/|(?:^|/)(?:test_[^/]*|tests?\.\w+)\Z|[_.-](?:test|tests|spec)\.\w+\Z|(?-i:Tests?)\.\w+\Z")
_VERSION = re.compile(r"[\^~<>=v ]{0,3}\d{1,4}(?:\.(?:\d{1,4}|[x*])){1,3}(?:-(?:alpha|beta|rc|next)[.\d]{0,6})?\Z")  # `"jsonwebtoken": "^9.0.2"`
_ESCAPED = re.compile(r"\\u([0-9a-fA-F]{4})")
_HOST = r"(?:https?://[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63}){0,6}(?::\d{1,5})?|" + _HOLE + r")"
_STEP = rf"(?:v?\d{{1,3}}(?:\.\d{{1,2}}){{0,2}}|[A-Za-z]{{1,24}}\d{{0,2}}(?:[._-][A-Za-z\d]{{1,24}}){{0,5}}|:\w{{1,40}}|{_HOLE})"
_ADDRESS = re.compile(rf"(?:{_HOST}|{_HOLE}[A-Za-z]{{1,20}})?(?:/{_STEP}){{1,12}}/?(?:\?\w{{1,20}}={_HOLE})?\Z")


def _plain(word: str) -> str:
    return "".join(char for char in unicodedata.normalize("NFKD", word.casefold().replace("ł", "l").replace("ø", "o").replace("ı", "i")) if not unicodedata.combining(char))


def _another_script(text: str) -> bool:
    """Whether a letter is not of the Latin alphabet. Keys and tokens are ASCII."""
    return any(char.isalpha() and ord(char) > 0x24F and not 0x1E00 <= ord(char) <= 0x1EFF for char in text)


def _natural(word: str) -> bool:
    return len(word) <= _LONGEST_WORD and (word.islower() or word.istitle() or word.isupper() and len(word) <= 12)


def _address(value: str) -> bool:
    if ("/" not in value or not _ADDRESS.match(value)):
        return False
    steps = value.split("://", 1)[-1].split("?", 1)[0].split("/")[1:]
    # A webhook address is a secret, and its steps look like one: many capitals, or digits among the letters.
    return all(sum(char.isupper() for char in step) <= 3 and sum(char.isdigit() for char in step) <= 3 for step in steps if step[:1] not in ("{", "$", ":", "\\"))


def _phrase(name: str, value: str) -> bool:
    if _another_script(value):
        return all(word.isalpha() and _natural(word) for word in re.findall(r"[A-Za-z0-9]+", value))
    a_token = name.casefold().endswith(("token", "tokens", "apikey", "api_key"))  # it has no spaces
    if not _PHRASE.match(value.replace("_", " ") if a_token and " " in value else value):
        return False
    words = _WORDS.findall(value)
    if not words or not all(map(_natural, words)):
        return False
    if " " not in value:  # `Senha`, `Palavra-passe:`
        return words[0].istitle() and len(words) <= 2 and (not value.isascii() or any(_NOUN.match(_plain(word)) for word in words))
    if not value.isascii() or any(_NOUN.match(_plain(word)) for word in words):
        return True
    sentence = value[0].isupper() or value.endswith((".", "?", "!", ":", "…"))
    return a_token and (len(words) < 3 or sentence) or len(words) >= 3 and words[0][0].isupper() and name.casefold().endswith(("credential", "credentials", "credencial", "credenciais"))


def _of_an_action(name: str, value: str) -> bool:
    """`resetPassword: "reset-password"`, `showPassword: "Show"`."""
    segments = [_plain(segment) for segment in _SEGMENT.findall(name)]
    if len(segments) < 2 or not _ACTIONS.intersection(segments[:-1]):
        return False
    words = _SEGMENT.findall(value)
    if not words or not all(map(_natural, words)) or len(words) > 6 and " " not in value:
        return False
    if _EVENT.match(value.rstrip(" .:?!…")):
        return any(_plain(word) in _ACTIONS or _plain(word) in segments or _NOUN.match(_plain(word)) for word in words)
    return " " in value and value[0].isupper() and _PHRASE.match(value) is not None


def _name_of_a_token(name: str, value: str) -> bool:
    """`token: "access_token"` and `TOKEN: 'jwtToken'` say where the token is."""
    segments = [segment.casefold() for segment in _SEGMENT.findall(value)]
    return (value.isidentifier() and not any(map(str.isdigit, value)) and 2 <= len(segments) <= 6 and all(len(segment) <= 14 for segment in segments)
            and segments[-1] in ("token", "tokens", "credential", "credentials") and not {"my", "secret", "super", "prod", "dev"}.intersection(segments)
            and name.casefold().endswith(("token", "tokens", "credential", "credentials")))


def in_a_test(path: str, value: str) -> bool:
    """`password="password123"` in a test: a word that anyone would type. A real one has more than that, and stays out."""
    return _FIXTURE.match(value) is not None and _TEST.search(path) is not None


def describes(name: str, value: str) -> bool:
    """Whether the value of a name such as `password` or `api_token` is a text, an address or a name, and not the credential."""
    value = value.strip()
    if not value or len(value) > _LONGEST:
        return False
    if "\\u" in value:  # messages_es.properties
        value = _ESCAPED.sub(lambda match: chr(int(match[1], 16)), value)
    folded = name.casefold()
    if folded == "credentials" and value in _FETCH or _VERSION.match(value) or len(value) <= 3 and folded.endswith(("token", "key", "credentials")):
        return True
    return _ONLY_HOLES.match(value) is not None or value == "*" or _address(value) or _phrase(name, value) or _of_an_action(name, value) or _name_of_a_token(name, value)
