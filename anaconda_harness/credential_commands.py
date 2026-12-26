"""Shared syntax for recognizing credentials in commands. No shell evaluation or retained inputs."""
from __future__ import annotations

from . import lazy_re as re


ASSIGN = r"""["'\x60]?\s*(?:\]\s*)?(?::=|=>|<-|->|[:=—–→])\s*"""
FLAG = (r"""(?:--|\bsetx(?:\.exe)?(?:\s+/m)?\s+["']?|\baws(?:\.exe)?\s+configure\s+set\s+(?:[\w-]++\.){0,4})"""
        r"""(?P<flag>[a-z][\w-]{1,127})["']?\s+""")
MIXED = r"(?=\d{4}|(?=\S{12})\S{0,63}\d)"
MIXED_VALUE = re.compile(MIXED)
_LOGIN_FLAG = r"(?<![\w-])_*-(?:u(?![|;&])|-(?:proxy-)?user(?=\s|=))"
# For an attached username, all flags in the same run would reach the
# same colon. Start once per run and commit to the first flag.
USER_LOGIN = re.compile(rf"(?:{_LOGIN_FLAG}\s++|(?<![^\s:/])(?>[^\s:/]*?{_LOGIN_FLAG}))[^:/\s]*:")
COMMAND = re.compile(
    r"\b(?:env\s+(?:secret|password|token|api[_-]key)|npm\s+config\s+set\s+(?:\S{1,256}:)?_auth(?:token)?|"
    r"authorization\s+(?:basic|token)|convertto-securestring(?:\s+-(?:string|asplaintext|force)\b){0,3}+"
    r"""(?=\s+(?:['"]|[^\s$-]\S*+\s+-asplaintext\b))|"""
    r"(?:(?:create|alter)\s+(?:user|role)|grant(?:\s++\S++){1,12}\s+to)\s+\S++\s+"
    r"(?:identified\s+by|(?:with\s+)?(?:encrypted\s+)?password))\s+"
    r"|(?<![\w-])-(?:secret|password|apikey|token)\s+", re.I)
NET_USE = re.compile(
    r"""\bnet(?:\.exe)?[ \t]++use[ \t]++(?:(?:[a-z]:|\*)[ \t]++)?(?:"\\\\[^"\n\r]++"|\\\\\S++)[ \t]++"""
    r"""(?:/user:(?:"[^"\r\n]++"|\S++)[ \t]++)?(?![/*])""", re.I)
# The colon of a dotted key can be inside the first of two quoted arguments.
DOTTED = re.compile(r"\b(?:session\.(?:id|key|cookie)|api\.key|access\.key(?:\.id)?|connect\.sid|asp\.net[_-]?sessionid)"
                    + ASSIGN + r"""(?P<item>["']\s*,\s*["'](?=[^\r\n]))?""", re.I)
# The same short option can specify a port in a different command.
_PASSWORD_TOOL = re.compile(
    r"""\b(?:(?P<login>docker|podman|az)(?:\.(?:exe|cmd))?["']?"""
    r"(?:[ \t]++(?:--(?:context|config|host|connection)|-[ch])(?:[ \t]++|=)\S++){0,4}[ \t]+login|"
    r"""(?:(?P<sql>mysql(?:dump|admin)?|mariadb(?:-dump)?)|(?P<redis>redis-cli)|sshpass)(?:\.exe)?["']?)"""
    r"""(?P<args>[ \t]++(?:[^\r\n;&|'"]++|"[^"\r\n]*+"|'[^'\r\n]*+'|['"])*+)""", re.I)
# A literal quote can be escaped again by a log enclosing another JSON log.
_LOG_QUOTE = r"""\\{0,3}["'\x60]"""
PIPE_INPUT = re.compile(
    rf"\b(?:echo(?:[ \t]+-n)?|printf(?:[ \t]+(?:{_LOG_QUOTE})?%s(?:\\n)?(?:{_LOG_QUOTE})?)?)[ \t]++", re.I)
VARIABLE = re.compile(r"""(\\{0,3}")?(?:\$(?:(?:env:)?\w+|\{\w+\})|%\w+%)(?(1)\1)""", re.I)
SHORT_OPTION = re.compile(r"(?<!\S)-(?P<option>[pa])(?P<space>[ \t]++)?=?+(?=\S)")
_OPTION_END = re.compile(r"""["'\x60]?[.?!]?(?=\s|$)""")
_CONTINUED = re.compile(r"(?:[\\^\x60]|(?<=-p)|(?<=-a))\r?\n")
_ARGUMENT = r"""(?:"(?:[^"\\]++|\\.)*+"|'(?:[^'\\]++|\\.)*+')"""
_ARGUMENTS = re.compile(rf"\[\s*+{_ARGUMENT}(?:\s*+,\s*+{_ARGUMENT})++\s*+\]")
_ITEM = re.compile(_ARGUMENT)
HIDDEN = re.compile(
    rf"(?:{_LOG_QUOTE})?(?:(?:bearer|basic|token)\s+)?<redacted>(?:{_LOG_QUOTE})?"
    r"(?=(?:[,.;!?\)\]}]|" + _LOG_QUOTE + r")*+(?:\s|$))", re.I)


# A setting can be named by the caller, an argument or the assignment receiving the value.
_OPTION_LITERAL = r"""(?P<quote>["'\x60])(?P<value>(?:\\[^\r\n]|(?!(?P=quote))[^\\\r\n])*+)(?P=quote)"""
_OR = r"(?:\bor\b|\|\||\?\?)\s*+"
_METHOD = re.compile(
    r"\b(?:get|set|put|append|putenv|setenv|getenv|env|config|fetch|store|parameter|setdefault|"
    r"(?:set|get)(?:item|attribute|value|header|property|environmentvariable))\Z", re.I)
_OPTION = re.compile(
    r"""\(\s*+(?P<q>["'\x60])(?P<key>[\w$][\w.$ -]{0,127})(?P=q)\s*+"""
    r"(?:\)\s*+" + _OR + r"|,\s*+"
    # A configparser fallback can follow both a section and a key.
    r"""(?:(?P<q2>["'])(?P<key2>[\w$][\w.$ -]{0,127})(?P=q2)\s*+,\s*+(?=fallback\b))?"""
    r"(?:(?:default|fallback|value)\s*+[:=]\s*+)?)" + _OPTION_LITERAL, re.I)
_RECEIVER = re.compile(
    r"""(?<![\w-])(?P<target>[\w$-]{1,128})(?:["']\])?\s*+(?:=|:=|:)\s*+(?:[\w$]++\.)*+\Z""")
_DEFAULT_VALUE = (
    r"""\s*+(?P<source>[\w$.]++(?:\(\s*+\)|\[["'][\w.-]++["']\])?)\s*+""" + _OR + _OPTION_LITERAL)
# A fixed leading character lets each scan jump directly to a possible assignment.
_DEFAULTS = tuple(re.compile(prefix + _DEFAULT_VALUE) for prefix in ("=", ":"))
_OR_QUOTED = re.compile(r"""or\s*+["'\x60]""")
_CLOSE_OPTION = re.compile(r"\s*+,?\s*+\)")


# Literal fallbacks in shell and Spring expansions, including a named reference
# to another setting. A numeric slice is a shell operation, not a default.
ENV_BODY = r"(?:[^{}\r\n$]++|\$\{\w+\}|\$)*+"
SHELL_SLICE = re.compile(r"\$\{[A-Za-z_]\w{0,127}:\d{1,9}:\d{1,9}\}")
ENV_FALLBACK = re.compile(
    r"\$\{(?P<name>[A-Za-z_][\w.]{0,127})(?::?[-=]|:(?![?+]|\d{1,9}:\d{1,9}\}))(?P<value>" + ENV_BODY + r")\}")
_BINDING = re.compile(
    r"""(?<![\w.-])(?P<key>[\w$.-]{1,128})["']?(?:\])?\s*+(?:=|:=|:)\s*+["']?\Z""")
_TEMPLATE = re.compile(r"\$?\{\{-?\s*+")
_KEY = r"""[\w.][\w.-]{0,127}+(?:\[\s*+["'][\w.-]{1,128}+["']\s*+\])?+"""
_REFERENCE_KEY = re.compile(_KEY)
_CHOICE = re.compile(rf"(?P<keys>(?:{_KEY}\s*+{_OR}){{1,8}}+)" + _OPTION_LITERAL)
_FILTER = re.compile(rf"(?P<keys>{_KEY})\s*+\|\s*+(?:default|d)(?:(?P<call>\s*+\(\s*+)|\s++)" + _OPTION_LITERAL)
_PREFIX = re.compile(r"default\s++" + _OPTION_LITERAL + rf"\s++(?P<keys>{_KEY})")


_SAFE_VALUE = re.compile(r"(?:<redacted>|\$\{[A-Z_][A-Z0-9_]{0,127}\})?\Z")
_FILTER_END = re.compile(r"\s*+(?:,\s*+(?:true|false)\s*+)?\)", re.I)
_TEMPLATE_END = re.compile(r"\s*+(?:\|\s*+(?:trim|quote)\s*+)?-?\}\}")


def masked_template_end(text: str, start: int) -> int | None:
    """Recognize only a closed expression with an empty, hidden or indirect default."""
    if not (opening := _TEMPLATE.match(text, start)):
        return None
    for pattern in (_CHOICE, _FILTER, _PREFIX):
        match = pattern.match(text, opening.end())
        if not match or not _SAFE_VALUE.fullmatch(match["value"]):
            continue
        end = match.end()
        if pattern is _FILTER and match["call"]:
            if not (closing := _FILTER_END.match(text, end)):
                return None
            end = closing.end()
        if closing := _TEMPLATE_END.match(text, end):
            return closing.end()
    return None


def _binding(text: str, start: int) -> tuple[str, ...]:
    match = _BINDING.search(text, max(0, start - 256), start)
    return (match["key"],) if match else ()


def _template_keys(expression: str):
    for key in _REFERENCE_KEY.finditer(expression):
        name = key[0]
        if name.startswith(("secrets.", "secrets[")):
            yield "secret"
        if "[" in name:
            name = name.partition("[")[2].strip(" \t\r\n\"']")
        yield name.rpartition(".")[2]


def _template_values(text: str):
    # Read the operands only. No expression is evaluated or loaded from the environment.
    for opening in _TEMPLATE.finditer(text):
        for pattern in (_CHOICE, _FILTER, _PREFIX):
            if match := pattern.match(text, opening.end()):
                names = _binding(text, opening.start()) + tuple(_template_keys(match["keys"]))
                yield names, match["value"], match.start("value")
                break


def _receiver(text: str, start: int) -> str | None:
    match = _RECEIVER.search(text, max(0, start - 256), start)
    return match and match["target"]


def _calls(text: str):
    """Find quoted arguments before checking the name of the function to their left."""
    start = 0
    while match := _OPTION.search(text, start):
        # A tuple can contain another call as a string.
        start = match.start("value")
        end = match.start()
        while end and text[end - 1].isspace():
            end -= 1
        if method := _METHOD.search(text, max(0, end - 32), end):
            yield match, method.start()


def masked_option_keys(text: str):
    """A key on a line by itself before a masked default is not a CSV column heading."""
    for match, _ in _calls(text):
        if match["value"] and not HIDDEN.fullmatch(match["value"]):
            continue
        if _CLOSE_OPTION.match(text, match.end()):
            yield match.span("key")
            if match["key2"]:
                yield match.span("key2")


def configuration_values(text: str):
    if "{{" in text:
        yield from _template_values(text)
    if "${" in text:
        for match in ENV_FALLBACK.finditer(text):
            keys = (match["name"],) + _binding(text, match.start())
            yield keys, match["value"], match.start("value")
    if "(" in text:
        for match, start in _calls(text):
            keys = (match["key"], match["key2"], _receiver(text, start))
            yield tuple(key for key in keys if key), match["value"], match.start("value")
    if "||" in text or "??" in text or _OR_QUOTED.search(text):
        for pattern in _DEFAULTS:
            for match in pattern.finditer(text):
                if name := _receiver(text, match.start("source")):
                    yield (name,), match["value"], match.start("value")


def _pipe_input(text: str, previous: int, stop: int):
    prefix = text[previous:stop].rstrip()
    if not prefix.endswith("|"):
        return
    end = previous + len(prefix) - 1
    start = text.rfind("\n", previous, end) + 1
    command = PIPE_INPUT.search(text, max(previous, start), end)
    if command:
        value = text[command.end():end].rstrip()
        if value and not VARIABLE.fullmatch(value):
            yield text, command.end(), command.end() + len(value)


def password_fields(text: str):
    """Yield inspection text, value position and the end of a piped expression, if any."""
    if "-p" not in text and "-a" not in text:
        return
    lower = text.lower()
    if not any(word in lower for word in ("login", "mysql", "mariadb", "redis-cli", "sshpass")):
        return
    if "\n" in text:
        # Preserve offsets into the original source for line-number diagnostics.
        text = _CONTINUED.sub(lambda match: " " * len(match[0]), text)
    previous = 0
    for tool in _PASSWORD_TOOL.finditer(text):
        if tool["login"] and "--password-stdin" in tool["args"]:
            yield from _pipe_input(text, previous, tool.start())
        previous = tool.end()
        option = "a" if tool["redis"] else "p"
        for flag in SHORT_OPTION.finditer(text, *tool.span("args")):
            if flag["option"] != option:
                continue
            start = flag.end()
            if not flag["space"] and _OPTION_END.match(text, start):
                continue
            # mysql -p database prompts separately. Still protect a quoted or
            # token-like value pasted by mistake after the space.
            if tool["sql"] and flag["space"] and text[start] not in "'\"" and not MIXED_VALUE.match(text, start):
                continue
            yield text, start, None


def argument_lines(text: str, decode=None):
    # Inspect flat lists of quoted arguments in logs. No shell or code evaluation.
    for array in _ARGUMENTS.finditer(text):
        parts = []
        for item in _ITEM.finditer(text, *array.span()):
            part = item[0][1:-1]
            if decode:
                part = decode(part)
            # An operator inside an argument is data, not the end of the command.
            if part != "|" and any(c in part for c in ";&|") and not (part[0] in "'\"" and part.endswith(part[0])):
                part = '"' + part + '"'
            parts.append(part)
        yield array.start(), " ".join(parts)
