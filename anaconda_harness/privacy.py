"""Find possible secrets in already captured source without returning content."""
from __future__ import annotations

import json
import re
import tomllib

from .integrity import unique_object


_PRIVATE_KEY = re.compile(
    r"-----BEGIN (?:(?:RSA|EC|DSA|OPENSSH|ENCRYPTED|PGP|ED25519) )?"
    r"PRIVATE KEY(?: BLOCK)?-----"
)
_TOKEN_BODY = (
    r"(?:"
    r"gh[pousr]_[A-Za-z0-9]{20,255}|"
    r"github_pat_[A-Za-z0-9_]{20,255}|"
    r"glpat-[A-Za-z0-9_-]{20,255}|"
    r"xox[baprs]-[A-Za-z0-9-]{20,255}|"
    r"sk-(?:proj|svcacct|admin|ant)-[A-Za-z0-9_-]{20,255}|"
    r"(?<![A-Za-z0-9])sk-[A-Za-z0-9_-]{20,255}|"  # Do not match the end of words such as task-.
    r"(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{16,255}|"
    r"(?:AKIA|ASIA)[A-Z0-9]{16}"
    r")"
)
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


def _sensitive(name: str) -> bool:
    normalized = name.lower().replace("_", "").replace("-", "")
    return normalized.endswith(_SENSITIVE_SUFFIXES)


def _has_token(line: str) -> bool:
    for match in _TOKEN.finditer(line):
        start, end = match.span()
        if start and end < len(line) and line[start - 1] == "<" and line[end] == ">":
            continue
        if not _placeholder(match.group()):
            return True
    return False


def _has_assignment(line: str, path: str) -> bool:
    shell = path.lower().endswith((".sh", ".bash")) or line.lstrip().startswith("export ")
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
    if path.lower().endswith((".yaml", ".yml")):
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
        return "invalid_configuration"
    pending = [root]
    while pending:
        item = pending.pop()
        if isinstance(item, list):
            pending.extend(item)
        elif isinstance(item, dict):
            for name, value in item.items():
                if isinstance(value, (dict, list)):
                    pending.append(value)
                elif isinstance(value, str) and _sensitive(name) and not _placeholder(value):
                    return "sensitive_assignment"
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
            flags.append({"path": shown, "line": None, "rule": "sensitive_path"})
            continue
        previous = len(flags)
        for number, line in enumerate(files[path].splitlines(), 1):
            if _PRIVATE_KEY.search(line):
                flags.append({"path": path, "line": number, "rule": "private_key_header"})
            if _has_token(line):
                flags.append({"path": path, "line": number, "rule": "recognized_token"})
            if _has_assignment(line, path):
                flags.append({"path": path, "line": number, "rule": "sensitive_assignment"})
        if len(flags) == previous and (rule := _config_flag(path, files[path])):
            flags.append({"path": shown, "line": None, "rule": rule})
    return flags
