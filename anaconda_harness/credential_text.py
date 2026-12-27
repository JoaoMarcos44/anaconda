"""Text about a credential, which is not one: `forgotPassword: "Forgot your password?"` and `token: "https://api.example.com/oauth/token"`.

A project with a sign-in screen has many such lines. Without this check, the secret filter would keep its files out of every question.
Each form accepts only words, addresses and names. A value with a digit inside a word, with mixed case or with symbols stays a possible secret.

The last functions read the comments of a program. `# If the token is not valid, ask again` and `/// - password: The password of the account` go on
with a sentence. In `# the password is caixaazul`, the next word is not one that continues a sentence, so it stays a possible secret.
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
_SCHEME = re.compile(r"(?i:bearer|basic|token|digest|dpop) (?:%s|\{[^\W\d]?\w{0,40}\})?\Z")
_BUILT = re.compile(r"(?i:(?:bearer|basic|token|digest|dpop)\s+)?\$\{(?!\w+:)(?:[^{}|?]|\?(?!\?))+\}(?:[ :.=-]?\$\{(?!\w+:)[^{}|?]+\})*=?(?:; ?[\w-]{1,16}(?:=[\w/]{1,16})?)*\Z")
_FIXTURE = re.compile(r"(?:[a-z]{1,16}|[A-Z][a-z]{1,15})\d{0,3}\Z|\d{1,4}\Z")
_PAIR = re.compile(r"\s?[A-Za-z-]{1,24}=(?:[a-z]{1,16}|/)")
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


def name_of_a_token(name: str, value: str) -> bool:
    """`token: "access_token"` and `TOKEN: 'jwtToken'` say where the token is."""
    segments = [segment.casefold() for segment in _SEGMENT.findall(value)]
    return (value.isidentifier() and not any(map(str.isdigit, value)) and 2 <= len(segments) <= 6 and all(len(segment) <= 14 for segment in segments)
            and segments[-1] in ("token", "tokens", "credential", "credentials") and not {"my", "secret", "super", "prod", "dev"}.intersection(segments)
            and name.casefold().endswith(("token", "tokens", "credential", "credentials")))


def built_by_the_program(value: str) -> bool:
    """`Bearer ${token}`, `Bearer {token}` and the `"Bearer "` before `+ token`, with no default value inside the braces."""
    return _BUILT.match(value) is not None or _SCHEME.match(value) is not None


def fetch_mode(name: str, value: str) -> bool:
    return name.casefold() == "credentials" and value in _FETCH


_AFTER_A_LABEL = re.compile(r"""\s*(?:[;)\]}]|,\s*(?:$|(?!["']?(?:value|valor|default|content|text|data)\b)["']?[^\W\d][\w-]*["']?\s*[:=](?!=)))""", re.I | re.M)


def closes_a_label(text: str, quote: int) -> bool:
    """The quote after the colon of `print("Password: ", end="")` ends a string. It does not start the value."""
    mark = text[quote]
    line = text[max(text.rfind("\n", 0, quote), text.rfind("\r", 0, quote)) + 1:quote]
    other = "'" if mark == '"' else '"'
    return line.count(mark) % 2 == 1 and other not in line[line.rfind(mark):] and _AFTER_A_LABEL.match(text, quote + 1) is not None


def is_test(path: str) -> bool:
    return _TEST.search(path) is not None


def in_a_test(path: str, value: str) -> bool:
    """`password="password123"` in a test: a word that anyone would type. A real one has more than that, and stays out."""
    pairs = value.split(";") if "=" in value else ()  # `Set-Cookie: user=gin; path=/`
    return (_FIXTURE.match(value) is not None or bool(pairs) and all(map(_PAIR.fullmatch, pairs))) and is_test(path)


def describes(name: str, value: str) -> bool:
    """Whether the value of a name such as `password` or `api_token` is a text, an address or a name, and not the credential."""
    value = value.strip()
    if not value or len(value) > _LONGEST:
        return False
    if "\\u" in value:  # messages_es.properties
        value = _ESCAPED.sub(lambda match: chr(int(match[1], 16)), value)
    folded = name.casefold()
    if fetch_mode(name, value) or _VERSION.match(value) or len(value) <= 3 and folded.endswith(("token", "key", "credentials")):
        return True
    return _ONLY_HOLES.match(value) is not None or value == "*" or _address(value) or _phrase(name, value) or _of_an_action(name, value) or name_of_a_token(name, value)


# Each list is closed on purpose. An unknown word after `the password is` counts as the password.
_ADVERBS = frozenset(
    "not never already still also always only now then just currently initially originally exactly too very so no longer probably usually really actually "
    "automatically either neither both yet even again likely sometimes often otherwise therefore last first explicitly implicitly fully partially properly correctly safely securely "
    "directly immediately completely manually dynamically statically temporarily permanently randomly simply strictly mostly merely publicly previously recently newly successfully "
    "internally locally globally specifically typically generally normally commonly frequently rarely essentially effectively actively nearly entirely separately silently "
    "não nunca já ainda também sempre só somente apenas agora então muito nem automaticamente".split())
_ARTICLES = frozenset("a an the this that these those any another one each every some o os as um uma este esta esse essa".split())
_LINKS = frozenset(
    "at in on by with to of from for as into under over between within without through via per than that what where when how why whether if because about like "
    "out off after before until while and or but nor be being been has have had it they we you he she its their then so unless since during against across according "
    "unlike once twice per-request else is are was were can cannot could should must may might will would does "
    "de do da dos das em no na nos nas por pelo pela com sem para que quando onde como se até entre e ou mas pois porque ele ela".split())
# What can happen to a credential, and how it can be. Nothing but the end, a mark or a word of this module can follow: `correct horse battery` is a password.
_STATES = frozenset(
    "sent set reset read written rewritten built held kept found lost left cut made given taken known unknown shown hidden bound tied used put gone done split chosen broken stolen "
    "forbidden forgotten overridden overwritten withheld withdrawn proven spent run meant "
    "correct incorrect right wrong valid invalid missing present absent available unavailable accessible empty blank null nil none true false undefined unset unique equal "
    "equivalent sufficient insufficient compatible incompatible consistent inconsistent visible invisible malformed identical different same similar more less greater smaller larger longer shorter long short big small large new old secure insecure safe unsafe strong weak plain plaintext "
    "public private external internal local global remote optional mandatory necessary unnecessary active inactive ready fresh stale current recent "
    "readable writable mutable immutable opaque transparent static dynamic constant variable random numeric textual binary raw special normal regular ordinary "
    "good bad better worse best worst okay ok fine able unable due subject specific generic common rare possible impossible responsible important relevant irrelevant "
    "urgent case-sensitive read-only write-only single-use one-time short-lived long-lived reachable unreachable reusable replaceable usable unusable "
    "pending redundant part all nothing something anything everything many few enough "
    "igual diferente correto correta incorreto incorreta certo certa errado errada ausente presente vazio vazia nulo nula novo nova antigo antiga curto curta longo longa "
    "opcional necessário necessária único única seguro segura fraco fraca forte maior menor lido lida escrito escrita feito feita".split())
_LITERALS = frozenset("null nil none true false undefined".split())
_DASHES = frozenset(("", "-", "–", "—", "->", "→", "/", "#"))
_FIRST_WORD = re.compile(r"([^\W\d_]{1,20})[\"'\x60,.;:)]{0,3}(?=\s|$)")
_USAGE = frozenset("option options flag flags argument arguments parameter parameters command commands endpoint endpoints header headers opção opções".split())
_INTO = frozenset("to as para como".split())
_ASSIGNED = re.compile(r"(?:(?:re)?set|changed|updated|switched|stored|saved|trocad[oa]|alterad[oa]|mudad[oa]|definid[oa])\Z", re.I)
_COUNTS = frozenset("zero one two three four five six seven eight nine ten several dois duas três quatro cinco seis sete oito nove dez vários várias".split())
_PARTICIPLE_PT = re.compile(
    r"(?:validad|verificad|apagad|armazenad|salv|gravad|definid|usad|protegid|gerad|exigid|inválid|válid|públic|privad|enviad|passad|guardad|trocad|alterad|mudad|"
    r"cifrad|criptografad|descartad|aceit|recusad|rejeitad|comparad|calculad|carregad|criad|mantid|recebid|informad|digitad|preenchid|removid|renovad|revogad|"
    r"expirad|bloquead|liberad|associad|ligad|obtid|pedid|retornad|devolvid|convertid|obrigatóri|temporári)[oa]s?\Z")
_UNITS = frozenset("characters character chars char bytes byte bits bit digits digit letters letter words minutes minute seconds second hours hour days day times "
                   "caracteres dígitos letras minutos segundos horas dias vezes".split())
_COMPARED = re.compile(r"(?:[<>]=?|[!=]=)\s")
_SENTENCE = re.compile(r"[^\r\n]{0,400}?(?=[.;!?][\"'\x60)\]*]*(?:\s|$)|[\r\n]|$)|[^\r\n]{400}")
_TAG = re.compile(r"</?[A-Za-z][^<>\r\n]{0,80}>")
_EDGES = "\"'\x60*_()[]{}<>,:.;!?"
_NUMBER = re.compile(r"[-+#§]?\d{1,3}(?:[.,]\d{1,2})?(?:st|nd|rd|th|%|s|ms|kb|mb)?\Z|\d{1,3}(?:\.\d{1,3}){3}(?:/\d{1,2})?\Z", re.I)
_STANDARD = re.compile(r"(?:RFC|ISO|FIPS|IEEE|NIST)\Z")
_LINK = re.compile(r"\]\(https?://[^\s()]*\)")
_TECHNICAL = re.compile(
    r"(?:base(?:16|32|58|62|64)(?:url)?|sha-?\d{1,3}|md5|utf-?(?:8|16|32)|latin-?1|oauth-?\d?(?:\.\d)?|ipv[46]|http/?[123](?:\.\d)?|x\.?509|pkcs-?\d{1,2}|[hrep]s(?:256|384|512)|"
    r"ed25519|aes-?\d{3}|argon2\w{0,2}|pbkdf2|u?int\d{1,2}|2fa|m2m|e\.164|v\d{1,2}(?:\.\d{1,2})?|rfc-?\d{3,5}|python-?[23]|es\d{1,4})\Z", re.I)
_SYMBOL = re.compile(r"[@$%^&|~\\+=#]")
# In the explanation of a parameter, these tell what the credential is for.
_EXPLAINS = frozenset(
    "of for used uses use using must should will would can may if when which that as with from containing contains required optional default string value values "
    "usado usada usados usadas quando deve deverá pode opcional obrigatório obrigatória valor valores".split())
_OPENS = frozenset(
    "new optional required standard current existing additional custom default raw plain encrypted hashed your user's client's should must used only "
    "novo nova opcional atual".split())


def _clause(text: str, start: int) -> list[str] | None:
    """The words up to the end of the sentence, or None if one of them could be a value."""
    words = _LINK.sub("]", _TAG.sub(" ", _SENTENCE.match(text, start)[0])).split()
    for number, word in enumerate(words, 1):
        bare = word.strip(_EDGES)
        if word.endswith((":", "=")) and number < len(words) and (len(words) - number < 3 or not _ordinary(words, number)):
            return None  # `the password is as follows: caixaazul`
        if number > 1 and bare.casefold() in _INTO and _ASSIGNED.match(words[number - 2]) and number < len(words) and not _ordinary(words, number):
            return None  # `the password was changed to caixaazul`
        if len(bare) > 40 or _SYMBOL.search(bare.removeprefix("@")) and any(map(str.isalnum, bare)):  # `{@link` and `++` are fine
            return None
        if any(map(str.isdigit, bare)) and not (_NUMBER.match(bare) or _TECHNICAL.match(bare)
                                                or number > 1 and len(bare) <= 5 and bare.isdigit() and _STANDARD.match(words[number - 2].strip(_EDGES))):
            return None
    return words


def _participle(word: str) -> bool:
    letters = word.replace("-", "")
    return letters.isalpha() and letters.islower() and (len(letters) > 4 and letters.endswith("ed") or len(letters) > 6 and letters.endswith(("able", "ible"))
                                                        or _PARTICIPLE_PT.match(letters) is not None)


def _name_after_an_article(word: str) -> bool:
    letters = word.replace("-", "").removesuffix("'s")
    return letters.isalpha() and _natural(letters) or _TECHNICAL.match(word) is not None


def _known(word: str) -> bool:
    plain = word.casefold().removesuffix("'s")
    return (plain in _LINKS or plain in _STATES or plain in _ADVERBS or plain in _ARTICLES or _participle(word)
            or word.islower() and word.isalpha() and len(word) > 4 and word.endswith(("ly", "ing", "mente")))


def _ordinary(words: list[str], position: int) -> bool:
    """Whether the word at this position is part of the sentence, and so is the next one."""
    word = words[position].strip(_EDGES)
    if not word or _TECHNICAL.match(word):  # `***` hides the value
        return True
    alone = word.casefold() in _STATES and words[position][-1].isalnum() and position + 1 < len(words)
    return _known(word) and not (alone and not _known(words[position + 1].strip(_EDGES)))


def continues(text: str, start: int, verb: str = "is") -> bool:
    """Whether a sentence goes on after `the token is`, as in `the token is not the beginning of an array`."""
    if _COMPARED.match(text, start):
        return True
    raw = _clause(text, start) or []
    words = [word.strip(_EDGES) for word in raw]
    position = next((number for number, word in enumerate(words) if word.casefold() not in _ADVERBS), None)
    if position is None:
        return bool(words)  # the sentence goes on in the next line
    word, following = words[position], [bare for bare in words[position + 1:] if bare]
    plain = word.casefold()
    if plain in _LINKS:
        return True
    if plain in _ARTICLES:
        if not following or not any(map(str.isalnum, following[0])):
            return True
        # `a number` describes. `the caixaazul`, and `a caixaazul` in Portuguese, can also name the value, unless the sentence goes on.
        definite = plain in {"the", "o", "os", "as"} or plain == "a" and verb.strip().casefold() in {"é", "era"}
        return _name_after_an_article(following[0]) and (not definite or _known(following[0]) or len(following) > 1 and _known(following[1]))
    if plain in _COUNTS or word.isdecimal() and len(word) <= 3:
        return bool(following) and following[0].casefold() in _UNITS
    if plain in _STATES and (word.islower() or plain in _LITERALS) or _participle(word):
        ended = raw[position][-1:] in ",;:.!?)" or not words[position + 1:] or words[position + 1] in _DASHES
        return ended or _known(following[0])
    return word.islower() and word.isalpha() and len(word) > 5 and word.endswith("ing") and (bool(following) or position > 0)


def links(text: str, start: int) -> bool:
    """Whether a word that only joins others is in the place of a value, as in `the --password and --user options`."""
    word = _FIRST_WORD.match(text, start)
    return word is not None and (word[1].casefold() in _LINKS or word[1].casefold() in _USAGE)


def explains(text: str, start: int) -> bool:
    """Whether the text after `password:` tells what the parameter is, as in `password: The password of the account`."""
    if text[start:start + 1] in ("", '"', "'", "\x60"):
        return False
    words = [bare for word in _clause(text, start) or [] if (bare := word.strip(_EDGES))]
    if len(words) < 2:
        return words in (["OPTIONAL"], ["REQUIRED"], ["RECOMMENDED"])  # as in the RFCs
    first, others = words[0].casefold(), [word.casefold() for word in words[1:]]
    if first in _ARTICLES:
        return (not _EXPLAINS.isdisjoint(others) or any(_NOUN.match(_plain(word)) for word in others)) and _natural(words[1].replace("-", "")) or "\x60" in text[start:]
    return len(words) > 2 and not _EXPLAINS.isdisjoint(others) and (first in _OPENS or len(words) > 3 and _NOUN.match(_plain(first)) is not None)
