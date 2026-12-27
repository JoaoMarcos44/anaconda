"""Inspect name/value records without evaluating configuration or resolving external resources."""
from __future__ import annotations

import json

from . import credential_text, lazy_re as re


_LABELS = {"name", "key", "id", "type", "field", "nome", "chave", "tipo", "campo"}
_VALUES = {"value", "valor"}
# Keep quoted delimiters together. A string cannot consume a physical newline or backtrack over escapes.
_STRING = r"""(?:"(?:[^"\\\r\n]++|\\[^\r\n])*+"|'(?:[^'\\\r\n]++|\\[^\r\n])*+')"""
_FIELD = r"""(?:name|key|id|type|field|nome|chave|tipo|campo|value|valor)"""
_TOKEN = re.compile(rf"""(?P<comma>,\s*+)?(?P<part>{_STRING}|[{{}}]|(?<![\w.-]){_FIELD}\b)""", re.I)
_COMMA = re.compile(r"\s*+,")
_SCALAR = re.compile(rf"""\s*+[:=]\s*+(?P<item>{_STRING}|[^\s,{{}}\[\]"']++)""")
_ENTRY = re.compile(rf"""(?P<indent>[ \t]*+)(?P<list>-[ \t]++)?["']?(?P<key>[\w.-]{{1,128}})["']?[ \t]*+[:=][ \t]*+""", re.I)
_COMMENTED = re.compile(rf"({_STRING})[ \t]++#")
_SEQUENCE_ITEM = re.compile(rf"""[ \t]*+(?P<item>{_STRING}|[^\[\],\r\n]++)[ \t]*+(?P<end>[,\]])""")
_BLOCK = re.compile(r"[|>][+\d-]{0,2}$")


def _unquote(value):
    if value.startswith('"') and value.endswith('"') and "\\" in value:
        try:
            return json.loads(value)
        except ValueError:
            pass
    if len(value) >= 2 and value[0] in "'\"" and value[0] == value[-1]:
        return value[1:-1]
    return value


class _Record:
    def __init__(self):
        self.names = []
        self.values = []

    def add(self, key, raw, position):
        if key in _LABELS:
            self.names.append(_unquote(raw))
        elif key in _VALUES and raw not in {"null", "~"}:
            self.values.append((_unquote(raw).strip(), position))

    def supplied(self, sensitive):
        if self.values and any(sensitive(name) for name in self.names):
            yield from self.values


def _objects(text, sensitive):
    """Group only siblings, retaining duplicate fields and the positions of the original scalars."""
    stack = [_Record()]
    for token in _TOKEN.finditer(text):
        if token["part"] == "{":
            stack.append(_Record())
        elif token["part"] == "}":
            yield from stack.pop().supplied(sensitive)
            if not stack:
                stack.append(_Record())
        else:
            key = _unquote(token["part"]).casefold()
            if key in _LABELS or key in _VALUES:
                if item := _SCALAR.match(text, token.end()):
                    if len(stack) > 1 or token["comma"] or _COMMA.match(text, item.end()):
                        stack[-1].add(key, item["item"], item.start("item"))
    # The opening or closing brace need not be present in a diff fragment.
    for record in stack:
        yield from record.supplied(sensitive)


def _rows(text, sensitive):
    """Follow indentation and sequence boundaries in YAML, and section boundaries in INI and TOML."""
    records = {}
    block = None
    start = 0
    for row in text.splitlines(keepends=True):
        offset = start
        start += len(row)
        content = row.lstrip(" \t")
        if not content.strip():
            continue
        indent = len(row) - len(content)
        if block is not None:
            level, literal = block
            if not literal and content.startswith(("#", ";")):
                continue
            if indent > level:
                records[level].add("value", content.strip(), offset + indent)
                block = None
                continue
            block = None
        if content.startswith(("#", ";")):
            continue
        # A JSON member terminated by a comma belongs to the brace scanner, even at zero indentation.
        member = content.startswith('"') and content.rstrip().endswith(",")
        entry = None if member else _ENTRY.match(row)
        if entry:
            indent = entry.end("list") if entry["list"] else entry.end("indent")
        while records:
            last = next(reversed(records))
            if last < indent or last == indent and entry and not entry["list"]:
                break
            yield from records.pop(last).supplied(sensitive)
        if not entry:
            continue
        if indent not in records:
            records[indent] = _Record()
        key = entry["key"].casefold()
        raw = row[entry.end():].strip()
        if quoted := _COMMENTED.match(raw):
            raw = quoted[1]
        elif not raw.startswith(('"', "'")):
            raw = raw.partition(" #")[0]
        if key in _VALUES and (not raw or _BLOCK.fullmatch(raw)):
            block = indent, bool(raw)
        elif key in _VALUES and raw.startswith("["):
            position = 1
            while item := _SEQUENCE_ITEM.match(raw, position):
                records[indent].add(key, item["item"].strip(), offset + entry.end() + item.start("item"))
                if item["end"] == "]":
                    break
                position = item.end()
        elif raw and not raw.startswith(("#", "{", "[")):
            records[indent].add(key, raw, offset + entry.end())
    for record in records.values():
        yield from record.supplied(sensitive)


# Inspect pasted markup locally. Never load a document or resolve external entities.
_ELEMENT = re.compile(r"<((?:[\w.-]{1,64}:)?([a-z_][\w.-]{0,127}))((?:\s(?:[^<>]++|<redacted>)*+)?/?)>", re.I)
_ATTR = re.compile(rf"""\b(?P<key>{_FIELD})\s*+=\s*+(?P<item>"[^"]*+"?|'[^']*+'?|[^\s"']++)""", re.I)
_CONTENT = re.compile(r"\s*+(?P<item>[^<\s][^<]*+)")
# `"reset/<uidb64>/<token>/"` and `"<td name='token'>" + token` go on with code, not with the text of an element.
_CODE_AFTER = re.compile(r"""/["'](?=[\s,)])|[/\\]?["'][^<\w\r\n]*(?:[\r\n]|$|[+.]\s*[^\W\d])|/[^<\w\r\n]*(?:[\r\n]|$)""")
_CDATA = re.compile(r"\s*+<!\[CDATA\[\s*+(?P<item><?[^<]*+)")


# `/// <param name="token">The <see cref="JsonToken"/> to write.</param>` documents an argument of C#.
_DOCUMENTED = re.compile(r"[^<\r\n]*+<(?:/param>|(?:see|paramref|typeparamref|c)\b)")
_DOC_LINE = re.compile(r"\s*(?:///|/?\*)")


def _explained(text, element):
    start = max(text.rfind("\n", 0, element.start()), text.rfind("\r", 0, element.start())) + 1
    if not _DOC_LINE.match(text, start):
        return False
    body = text[element.end():text.index("<", element.end())]
    return (credential_text.explains(body, 0) or credential_text.continues(body, 0)
            or body.strip().casefold() in {"a", "an", "the"} and not text.startswith("</", element.end() + len(body)))


def _markup(text, sensitive):
    for element in _ELEMENT.finditer(text):
        tag, name, attributes = element.groups()
        record = _Record()
        record.names.append(name)
        for field in _ATTR.finditer(attributes.removesuffix("/")):
            raw = field["item"]
            position = element.start(3) + field.start("item")
            interior = raw.lstrip("\"'")
            position += len(raw) - len(interior.lstrip())
            record.add(field["key"].casefold(), raw, position)
        yield from record.supplied(sensitive)
        if name.casefold() == "param" and _DOCUMENTED.match(text, element.end()) and _explained(text, element):
            continue
        if attributes.endswith("/") or name.casefold() == "input" or not any(map(sensitive, record.names)):
            continue
        if data := _CDATA.match(text, element.end()):
            yield data["item"].partition("]]>")[0].strip(), data.start("item")
            continue
        # A placeholder in prose ("Explain <token> here.") has no body.
        content = _CONTENT.match(text, element.end())
        if not content:
            continue
        closed = text.startswith("</" + tag, content.end())
        if not closed and _CODE_AFTER.match(text, element.end()):
            continue
        if not closed and element.start():
            # Named regex groups, generic types and user:<password>@host are not markup.
            previous = text[element.start() - 1]
            if previous.isalnum() or previous == "_" or previous == ":" and text.startswith("@", element.end()):
                continue
        if closed or text[element.end()] not in " \t\r\n.,:;!?)}]'\"\x60":
            yield content["item"].strip(), content.start("item")


_ESCAPED_KEY = re.compile(r"\\u00[4567][0-9a-f]")
_VALUE_CHECK = re.compile(r"""val(?:ue|or)["']?\s*+[:=]""")
_END_LABEL = re.compile(r"""[,\n\r{}\[\]"'#;]""")
_NAME_CHECK = re.compile(r"""(?:name|key|id|type|field|nome|chave|tipo|campo)["']?\s*+[:=]\s*+""")


def _possible(text, sensitive):
    """Avoid parsing ordinary source. Escaped JSON keys must be checked on the original text."""
    lower = text.lower()
    if "\\u" in lower and _ESCAPED_KEY.search(lower):
        return True
    if not _VALUE_CHECK.search(lower):
        return False
    if len(lower) != len(text):
        return True
    for match in _NAME_CHECK.finditer(lower):
        # Bound the lookahead even for repeated keys on a single line. A long field is inspected in full below.
        start = match.end()
        label = text[start:start + 160]
        if label.startswith(("'", '"')):
            stop = label.find(label[0], 1)
            if stop < 0 or "\\" in label[:stop]:
                return True
            label = label[1:stop].strip()
        else:
            label = _END_LABEL.split(label, 1)[0].strip()
            if len(label) == 160:
                return True
        # A quoted name can hold only spaces, as in `{"name": " ", "value": 3}`.
        if label and (sensitive(label) or sensitive(label.split(maxsplit=1)[0])):
            return True
    return False


def contains_setting(item: dict, sensitive) -> bool:
    """A decoded object may supply a setting in separate fields just like its textual form."""
    return any(key.casefold() in _VALUES and value not in (None, "", "<redacted>", [], {})
               for key, value in item.items()) and any(
        key.casefold() in _LABELS and isinstance(name, str) and sensitive(name) for key, name in item.items()
    )


# In a program, `value: Any` and `value=event.to_dict()` name a type and call a function. A comment can still paste a setting.
_EXPRESSION = re.compile(r"(?:>\s*+)?(?:(?:await|new|yield)\s++)*+(?:\(|_*+[^\W\d]++(?:\??\.\w++)*+(?:(?=\s*(?:[,;)\]}|=#]|$))|[\[(]))", re.M)
_COMMENT_LINE = re.compile(r"\s*(?:#|//|/?\*|--|<!--)")


def _named_by_the_program(text, position):
    start = max(text.rfind("\n", 0, position), text.rfind("\r", 0, position)) + 1
    return _EXPRESSION.match(text, position) is not None and not _COMMENT_LINE.match(text, start)


def _supplied_by(found, text, code):
    return (item for item in found if not (code and _named_by_the_program(text, item[1])))


def values(text, sensitive, *, code=False):
    if "<" in text and ">" in text:
        yield from _markup(text, sensitive)
    if ":" not in text and "=" not in text:
        return
    if not _possible(text, sensitive):
        return
    if "{" in text or "," in text:
        yield from _supplied_by(_objects(text, sensitive), text, code)
    if "\n" in text or "\r" in text:
        yield from _supplied_by(_rows(text, sensitive), text, code)
