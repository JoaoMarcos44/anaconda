"""Human views of CLI results for a rich terminal (a real TTY, no --format).

Plain output and ``--format json`` never come here: they keep the ASCII JSON contract.
Every value from the environment or a repository goes through ``display.safe_text``
(or the JSON escaper below) before it gets a style.
"""
from __future__ import annotations

import codecs
import json
import re
import sys
import unicodedata

from . import theme
from .display import safe_text
from .i18n import tr, word
from .local_tools import JOB_FIELDS, JOB_TITLE
from .report_ui import severity as severity_label

_ESCAPED_CATEGORIES = {"Cc", "Cf", "Cs", "Zl", "Zp"}


# ---------------------------------------------------------------- JSON

def _escape(char: str) -> str:
    if unicodedata.category(char) not in _ESCAPED_CATEGORIES:
        return char
    code = ord(char)
    if code > 0xFFFF:
        code -= 0x10000
        return f"\\u{0xD800 + (code >> 10):04x}\\u{0xDC00 + (code & 0x3FF):04x}"
    return f"\\u{code:04x}"


def _unicode_stream(stream) -> bool:
    """True when ``stream`` writes UTF-8/16/32 (or keeps ``str``, like StringIO)."""
    encoding = getattr(stream, "encoding", None)
    if not encoding:
        return True
    try:
        name = codecs.lookup(encoding).name
    except LookupError:
        return False
    return name.startswith(("utf-8", "utf-16", "utf-32"))


def readable_json(value, *, ascii_only: bool = False) -> str:
    """Indented JSON with real letters; controls, format and separator chars stay escaped.

    ``ascii_only`` (for a terminal that is not UTF) escapes every non-ASCII letter too.
    """
    text = json.dumps(value, ensure_ascii=ascii_only, indent=2)
    return "".join(_escape(char) if ord(char) >= 0x7F else char for char in text)


_JSON_TOKEN = re.compile(r'(?P<string>"(?:[^"\\]|\\.)*")(?P<key>\s*:)?|(?P<number>-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)'
                         r"|(?P<literal>true|false|null|NaN|-?Infinity)|(?P<punct>[{}\[\],:])|(?P<space>\s+)")


def json_fragments(text: str) -> theme.Fragments:
    out: theme.Fragments = []
    position = 0
    for match in _JSON_TOKEN.finditer(text):
        if match.start() != position:  # never drop text, even if the tokenizer misses something
            out.append(("", text[position:match.start()]))
        position = match.end()
        if match.group("string") is not None:
            if match.group("key") is not None:
                out += [("class:accent", match.group("string")), ("class:muted", match.group("key"))]
            else:
                out.append(("", match.group("string")))
        elif match.group("number") is not None:
            out.append(("class:info", match.group("number")))
        elif match.group("literal") is not None:
            out.append(("class:warn", match.group("literal")))
        elif match.group("punct") is not None:
            out.append(("class:muted", match.group("punct")))
        else:
            out.append(("", match.group("space")))
    if position < len(text):
        out.append(("", text[position:]))
    return out


def print_json(value, stream=None) -> None:
    stream = sys.stdout if stream is None else stream
    text = readable_json(value, ascii_only=not _unicode_stream(stream))
    theme.emit_fragments(json_fragments(text + "\n"), stream)


# ---------------------------------------------------------------- doctor

_IDENTITY = {"response": "conferida na resposta", "preflight": "conferida antes do envio",
             "unavailable": "indisponível"}
_CAPABILITIES = (("conversation", "conversa"), ("formal_audit", "auditoria formal"))


def _reason(text: str) -> theme.Line:
    """A capability's reason, muted, below it; wrapped lines keep the indent."""
    return theme.Line(" " * 6 + safe_text(text), style="muted")


def doctor_blocks(report: dict, m: theme.Mode) -> list:
    """Checklist of ``local_tools.doctor()``: a missing piece is ✗, a known limitation is !."""
    dot = f" {theme.glyph('dot', m)} "
    python, package = report.get("python") or {}, report.get("package") or {}
    version = package.get("version")
    blocks: list = [
        theme.Title("Instalação", lead=False),
        theme.Field("Python", python.get("version") or "?", indent="  ", tone="ok"),
        theme.Field("Executável", python.get("executable") or "?", indent="  "),
        theme.Field("Pacote", version or "checkout local, sem distribuição instalada", indent="  ",
                    tone="ok" if version else "warn"),
        theme.Title("Executáveis"),
    ]
    for name, item in (report.get("executables") or {}).items():
        found = bool(item.get("available"))
        blocks.append(theme.Field(name, item.get("path") if found else "não encontrado", indent="  ",
                                  tone="ok" if found else "error"))
    blocks.append(theme.Title("Provedores"))
    for name, item in (report.get("providers") or {}).items():
        cli = bool(item.get("cli_available"))
        checksum = "checksum configurado" if item.get("checksum_configured") else "checksum não configurado"
        blocks.append(theme.Field(name, tr(f"CLI {'disponível' if cli else 'não encontrada'}") + dot + tr(checksum),
                                  indent="  ", tone="ok" if cli else "error"))
        capabilities = item.get("capabilities") or {}
        for key, title in _CAPABILITIES:
            capability = capabilities.get(key)
            if not isinstance(capability, dict):
                continue
            supported = bool(capability.get("supported"))
            identity = capability.get("identity_check")
            value = word("suportada" if supported else "não suportada") + (
                f"{dot}{tr(f'identidade {_IDENTITY.get(identity, identity)}')}" if identity else "")
            blocks.append(theme.Field(word(title) if title == "conversa" else title, value, indent="    ", tone="ok" if supported else "warn"))
            if capability.get("reason"):
                blocks.append(_reason(capability["reason"]))
    if settings := report.get("windows_job"):
        blocks.append(theme.Title(JOB_TITLE))
        for key, label in JOB_FIELDS.items():
            confirmed = settings.get(key) is True
            blocks.append(theme.Field(label, word("sim" if confirmed else "não"), indent="  ",
                                      tone="ok" if confirmed else "warn"))
        if settings.get("reason"):
            blocks.append(theme.Note(settings["reason"], "warn"))
    return blocks


def print_doctor(report: dict, stream=None) -> None:
    stream = sys.stdout if stream is None else stream
    m = theme.mode(stream)
    theme.emit_fragments(theme.render(doctor_blocks(report, m), m), stream)


# ---------------------------------------------------------------- skills

def skills_blocks(skills: dict) -> list:
    rows = tuple((name, description) for name, description in skills.items())
    return [theme.Title("Review focuses", note="use --skill FOCUS", lead=False),
            theme.Commands(rows, column=24)]


def print_skills(skills: dict, stream=None) -> None:
    theme.emit(*skills_blocks(skills), stream=stream)


# ---------------------------------------------------------------- rules

_RULE_SEVERITIES = ("HIGH", "MEDIUM", "LOW")


def rules_blocks(rules: list) -> list:
    """``ANA101  Valor padrão mutável  (média)``, the recommendation muted below."""
    blocks: list = [theme.Title("Regras locais", note="análise sem enviar nada", lead=False)]
    for rule in rules:
        severity = rule.get("severity")
        severity = severity_label(severity)[0] if severity in _RULE_SEVERITIES else severity
        blocks.append(theme.Spans((("", "  "), ("accent", safe_text(rule.get("id"))), ("", "  "),
                                   ("title", safe_text(rule.get("name"))), ("muted", f"  ({safe_text(severity)})")),
                                  hang=4))
        if rule.get("recommendation"):
            blocks.append(theme.Line("    " + safe_text(rule["recommendation"]), "muted"))
    return blocks


def print_rules(rules: list, stream=None) -> None:
    theme.emit(*rules_blocks(rules), stream=stream)
