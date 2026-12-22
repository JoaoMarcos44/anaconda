"""Find possible secrets in already captured source without returning content."""
from __future__ import annotations

import json
import re
import tomllib

from .integrity import unique_object


# Stable rule IDs shared by serialized reports and display labels.
SENSITIVE_PATH_RULE = "sensitive_path"
PRIVATE_KEY_HEADER_RULE = "private_key_header"
RECOGNIZED_TOKEN_RULE = "recognized_token"
SENSITIVE_ASSIGNMENT_RULE = "sensitive_assignment"
CREDENTIAL_URL_RULE = "credential_url"
INVALID_CONFIGURATION_RULE = "invalid_configuration"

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
)
_TOKEN_PREFIXES = tuple(dict.fromkeys(prefix for prefix, _, _ in _TOKEN_FORMS))
_TOKEN_BODY = "(?:" + "|".join(guard + re.escape(prefix) + suffix for prefix, suffix, guard in _TOKEN_FORMS) + ")"
_TOKEN = re.compile(r"(?<![A-Za-z0-9_])" + _TOKEN_BODY + r"(?![A-Za-z0-9_])")
_PATH_TOKEN = re.compile(_TOKEN_BODY)
_ASSIGNMENT = re.compile(
    r"(?<![A-Za-z0-9_$-])(?P<name_quote>['\"]?)"
    r"(?P<name>[A-Za-z_$][A-Za-z0-9_$-]{0,127})(?P=name_quote)\s*"
    r"(?::\s*[A-Za-z_][A-Za-z0-9_.\[\], |]{0,127}\s*)?"
    r"(?::|=(?!=))\s*(?:[rRuUbB]{1,2})?(?P<quote>['\"`])"
    r"(?P<value>(?:\\[^\r\n]|(?!(?P=quote))[^\\\r\n])*)(?P=quote)"
)
_SHELL_ASSIGNMENT = re.compile(
    r"^\s*(?:export\s+)?(?P<name>[A-Za-z_][A-Za-z0-9_]{0,127})"
    r"\s*=\s*(?P<value>[^\s;'\"#]+)"
)
_YAML_ASSIGNMENT = re.compile(
    r"(?:^\s*(?:-\s+)?|[,{]\s*)(?P<quote>['\"]?)(?P<name>[A-Za-z_][A-Za-z0-9_-]{0,127})"
    r"(?P=quote)\s*:\s*(?P<value>\$\{\{[^}\r\n]+\}\}|[^,'\"#{}\[\]\r\n]+)"
)
_CONFIG_ASSIGNMENT = re.compile(
    r"^\s*(?:export\s+)?(?P<name>[A-Za-z_][A-Za-z0-9_.-]{0,127})"
    r"\s*[=:]\s*(?P<value>[^\s;'\"#]+)"
)
_CONFIG_SUFFIXES = (".properties", ".env", ".ini", ".cfg", ".conf")
_CREDENTIAL_URL = re.compile(
    r"[A-Za-z][A-Za-z0-9+.-]*://(?P<user>[^/\s:@'\"?#]*):(?P<password>[^/\s@'\"?#]+)@"
)
_SCHEMELESS_DSN = re.compile(
    r"(?<![A-Za-z0-9_.-])(?P<user>[A-Za-z0-9_.-]+):(?P<password>[^@\s'\"]+)@(?:tcp|udp|unix)\("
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
    r"changeme|change[-_]me|not[-_]a[-_]real|insert|todo|redacted)(?:[-_]|$)",
    re.IGNORECASE,
)
_REPEATED_TOKEN = re.compile(r"(?:^|[-_])([A-Za-z0-9])\1{7,}$", re.IGNORECASE)
_MASK = re.compile(r"[xX*#_]{3,}\Z")
_REFERENCE = re.compile(r"(?:\$[A-Za-z_][A-Za-z0-9_]*|\$\{[^{}]+\}|"
                        r"\$?\{\{[^{}]+\}\}|%[A-Za-z_][A-Za-z0-9_]*%|<[^<>]+>)\Z")
_SENSITIVE_SUFFIXES = (
    "password", "passwd", "token", "apikey", "secret", "secretkey", "privatekey",
    "clientsecret", "accesskey", "authkey", "credential", "credentials",
)


def _placeholder(value: str) -> bool:
    value = value.strip()
    return (
        not value
        or value.lower() in {"none", "null", "true", "false", "example", "test", "dummy"}
        or _REFERENCE.fullmatch(value) is not None
        or _MASK.fullmatch(value) is not None
        or _PLACEHOLDER_PART.search(value) is not None
        or _REPEATED_TOKEN.search(value) is not None
    )


def _normalize_name(text: str) -> str:
    return text.lower().replace("_", "").replace("-", "")


def _sensitive(name: str) -> bool:
    if _normalize_name(name).endswith(_SENSITIVE_SUFFIXES):
        return True
    segments = _NAME_SEGMENT.findall(name)  # by segment, so bypass and compass stay apart from db_pass
    return bool(segments) and segments[-1].lower() in _PASSWORD_SEGMENTS


def _has_credential_url(line: str) -> bool:
    if "@" not in line:
        return False
    patterns = (_CREDENTIAL_URL,) if "://" in line else ()
    patterns += (_SCHEMELESS_DSN,) if "(" in line else ()
    for pattern in patterns:
        for match in pattern.finditer(line):
            user, password = match.group("user"), match.group("password")
            if not (_placeholder(password) or password.lower() in _URL_PASSWORD_WORDS or password == user):
                return True
    return False


def _has_token(line: str) -> bool:
    if not any(prefix in line for prefix in _TOKEN_PREFIXES):
        return False
    for match in _TOKEN.finditer(line):
        start, end = match.span()
        if start and end < len(line) and line[start - 1] == "<" and line[end] == ">":
            continue
        if not _placeholder(match.group()):
            return True
    return False


def _has_assignment(line: str, path: str) -> bool:
    if ":" not in line and "=" not in line:
        return False
    normalized = _normalize_name(line)
    if not any(suffix in normalized for suffix in _SENSITIVE_SUFFIXES) and "pwd" not in normalized \
            and "pass" not in normalized:
        return False
    if any(not _placeholder(match.group("value")) for match in _CONNECTION_PASSWORD.finditer(line)):
        return True
    path = path.lower()
    name = re.split(r"[\\/]", path)[-1]
    if path.endswith(_CONFIG_SUFFIXES) or name.startswith(".env."):
        match = _CONFIG_ASSIGNMENT.match(line)
        if match and _sensitive(match.group("name")):
            value = match.group("value")
            if not value.startswith(("$", "`")) and not _placeholder(value):
                return True
    shell = path.endswith((".sh", ".bash")) or line.lstrip().startswith("export ")
    for match in _ASSIGNMENT.finditer(line):
        if shell and match.group("quote") == "`":
            continue
        if _sensitive(match.group("name")) and not _placeholder(match.group("value")):
            return True
    if shell:
        match = _SHELL_ASSIGNMENT.match(line)
        if match and _sensitive(match.group("name")):
            value = match.group("value")
            if not value.startswith(("$", "`")) and not _placeholder(value):
                return True
    if path.endswith((".yaml", ".yml")):
        for match in _YAML_ASSIGNMENT.finditer(line):
            if _sensitive(match.group("name")) and not _placeholder(match.group("value")):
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
    pending = [(root, False)]
    while pending:
        item, sensitive = pending.pop()
        if isinstance(item, list):
            pending.extend((value, sensitive) for value in item)
        elif isinstance(item, dict):
            for name, value in item.items():
                pending.append((value, _sensitive(name)))
        elif isinstance(item, str) and sensitive and not _placeholder(item):
            return SENSITIVE_ASSIGNMENT_RULE
    return None


def display_path(path: str) -> str:
    """Withhold a path containing a recognized credential, including embedded filename tokens."""
    if _PRIVATE_KEY.search(path) or any(not _placeholder(match.group()) for match in _PATH_TOKEN.finditer(path)):
        return "[caminho oculto]"
    return path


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
        previous = len(flags)
        for number, line in enumerate(files[path].splitlines(), 1):
            if _PRIVATE_KEY.search(line):
                flags.append({"path": path, "line": number, "rule": PRIVATE_KEY_HEADER_RULE})
            if _has_token(line):
                flags.append({"path": path, "line": number, "rule": RECOGNIZED_TOKEN_RULE})
            if _has_assignment(line, path):
                flags.append({"path": path, "line": number, "rule": SENSITIVE_ASSIGNMENT_RULE})
            if _has_credential_url(line):
                flags.append({"path": path, "line": number, "rule": CREDENTIAL_URL_RULE})
        if len(flags) == previous and (rule := _config_flag(path, files[path])):
            flags.append({"path": shown, "line": None, "rule": rule})
    return flags
