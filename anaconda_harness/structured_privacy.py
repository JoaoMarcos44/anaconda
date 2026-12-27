"""Inspect data in source files without evaluating configuration or changing the submitted text."""
from __future__ import annotations

from . import credential_records, credential_text, lazy_re as re, privacy, prompt_privacy
from .python_bindings import physical_lines


_FIELD = re.compile(
    r"""(?:^[ \t]*+(?:-[ \t]++)?|(?<=[{,])(?<!\$\{)[ \t]*+)(?:["']([\w .-]{1,128})["']|([\w.-]{1,128}))[ \t]*+[:=][ \t]*+""")
_ATOM = re.compile(credential_records._STRING + r"|(?:" + privacy._ENV_EXPANSION + r"|[^,\]}#$\r\n]++|\$)++")
_BLOCK = re.compile(r"[|>][+\d-]{0,2}(?:[ \t]*+#.*)?")
_LOOPBACK = re.compile(r"(?:https?://)?(?:localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1\])(?::\d{1,5})?/?", re.I)
_DEPENDENCIES = {"dependencies", "devdependencies", "peerdependencies", "optionaldependencies"}
_AUTH = {"basic", "bearer", "digest", "jwt", "oauth", "oauth2", "token"}
_FENCE = re.compile(r"[ \t]*+(`{3,}+|~{3,}+)[ \t]*+(.*)")
_DIVIDER = re.compile(r":?-++:?")
_PIPE = re.compile(r"(?<!\\)\|")
_SPACES = re.compile(r"[ \t]*+")


def _compact(value):
    return privacy._normalize_name("".join(privacy.unaccented(value).split()))


def _configured(name, item):
    if not isinstance(item, str):
        if item is None or isinstance(item, bool):
            return False
        if isinstance(item, int) and privacy.credential_name(name):
            # Preserve short numeric settings and apply the same floor as bare codes in source.
            # Explicit personal fields such as PIN are checked independently, even if shorter.
            return abs(item) >= 10 ** (privacy._MIN_CODE_DIGITS - 1)
        return True  # A PIN can be numeric and a birth date can be a TOML date.
    if item.strip().isdecimal():
        return True  # A repeated digit in a named field still carries a value.
    if privacy.credential_name(name):
        return not (
            privacy._placeholder(item) or privacy._label(name, item) or privacy._renamed(name, item)
            or credential_text.describes(name, item))
    value = item.strip()
    label = _compact(name)
    if label == "address" and _LOOPBACK.fullmatch(value):
        return False
    if label in {"auth", "authorization", "proxyauthorization"}:
        scheme, _, operand = value.partition(" ")
        if scheme.casefold() in _AUTH:
            return not privacy._placeholder(operand)
    # A displayed label such as "Nome completo" does not fill the matching field.
    return not (privacy._placeholder(value) or label == _compact(value))


def contains_value(root):
    """Preserve field names through arrays, never across object boundaries."""
    pending = [("", root)]
    while pending:
        field, item = pending.pop()
        if isinstance(item, list):
            pending.extend((field, value) for value in item)
        elif isinstance(item, dict):
            label = next((value for key, value in item.items() if key.casefold() in credential_records._LABELS
                          and isinstance(value, str) and privacy.setting_name(value)), None)
            for key, value in item.items():
                if (field.casefold() in _DEPENDENCIES and isinstance(value, str)
                        and credential_text._VERSION.fullmatch(value)):
                    continue
                name = label if label and key.casefold() in credential_records._VALUES else key
                pending.append((name, value))
        elif field and privacy.setting_name(field) and _configured(field, item):
            return True
        elif isinstance(item, str) and ("\n" in item or "\r" in item) and any(c in item for c in ",;\t|"):
            if any(_csv(physical_lines(item), 1)):
                return True
    return False


def _unquote(value):
    value = value.strip()
    if len(value) > 1 and value[0] in "'\"\x60" and value[0] == value[-1]:
        return value[1:-1].strip()
    return value


def _assigned(name, line, position, *, sequence=False):
    """Return whether this line holds a literal and whether the sequence continues."""
    if not sequence and line.startswith("[", position):
        sequence = True
        position += 1
    supplied = False
    while True:
        position = _SPACES.match(line, position).end()
        if position == len(line) or line.startswith("#", position):
            return supplied, sequence
        atom = _ATOM.match(line, position)
        if not atom:
            return supplied, False
        value = _unquote(atom[0])
        if value != "~" and _configured(name, value):
            supplied = True
        end = _SPACES.match(line, atom.end()).end()
        if not sequence or not line.startswith(",", end):
            return supplied, False
        position = end + 1


def _settings(lines, start):
    """YAML and properties scalars, list items and fields of inline records."""
    parent = sequence = None
    for number, line in enumerate(lines, start):
        content = line.lstrip()
        indent = len(line) - len(content)
        if not content or content.startswith("#"):
            continue
        if sequence:
            supplied, more = _assigned(sequence, content, 0, sequence=True)
            if not more:
                sequence = None
            if supplied:
                yield number
            if supplied or more:
                continue
            # A closing bracket may be followed by another key in the same mapping.
        if parent:
            level, name = parent
            # A YAML sequence may start at the same indentation as its field.
            if (indent > level or indent == level and content.startswith("- ")) and not _FIELD.match(line):
                supplied, more = _assigned(name, content.removeprefix("- ").lstrip(), 0)
                if more:
                    sequence = name
                if supplied:
                    yield number
                continue
            parent = None
        for match in _FIELD.finditer(line):
            name = match[1] or match[2]
            if not privacy.setting_name(name):
                name = name.rpartition(".")[2]
                if not privacy.setting_name(name):
                    continue
            position = match.end()
            if position == len(line) or line.startswith("#", position) or _BLOCK.fullmatch(line, position):
                column = match.start(1) - 1 if match[1] else match.start(2)
                parent = column, name
            elif not line.startswith("{", position):
                supplied, more = _assigned(name, line, position)
                if more:
                    sequence = name
                if supplied:
                    yield number
                    break


def _supplied(field, value):
    value = _unquote(value)
    if _compact(field.strip().strip("*_`")) in {"auth", "authorization", "proxyauthorization"}:
        scheme, separator, operand = value.partition(" ")
        if separator and scheme.casefold() in _AUTH:
            operand = operand.strip()
            return operand.casefold() != "<redacted>" and not privacy._record_reference(operand)
    return value.isdecimal() or not privacy._placeholder(value)


def _table(rows):
    """Columns with a sensitive caption, or explicit field/value pairs within one row."""
    header = next(rows, None)
    if not header:
        return
    # Preserve word boundaries in camelCase before folding labels such as "Campo".
    columns = {i: name for i, name in enumerate(header[1]) if _sensitive(name)}
    names = [name.strip().strip("*_`").casefold() for name in header[1]]
    keys = [i for i, name in enumerate(names) if name in credential_records._LABELS]
    values = [i for i, name in enumerate(names) if name in credential_records._VALUES]
    for number, row in rows:
        if any(i in columns and _supplied(columns[i], value) for i, value in enumerate(row)):
            yield number
        elif keys and values:
            key = next((row[i] for i in keys if i < len(row) and _sensitive(row[i])), None)
            if key and any(i < len(row) and _supplied(key, row[i]) for i in values):
                yield number


def _sensitive(cell):
    return prompt_privacy._sensitive_column(prompt_privacy._column_name(cell.strip().strip("*_`")))


def _delimited(lines, start, separator):
    import csv

    reader = csv.reader((line + "\n" for line in lines), delimiter=separator, skipinitialspace=True)
    try:
        yield from _table((start + reader.line_num - 1, row) for row in reader if row)
    except csv.Error:
        # Refuse a record that could not be checked in full.
        yield start + max(reader.line_num - 1, 0)


def _csv(lines, start):
    for separator in ("\t", ",", ";", "|"):
        if not any(separator in line for line in lines):
            continue
        first = 0
        if separator == "|":
            # A JSON log can contain several independent Markdown tables and plain pipe data.
            i = 0
            while i < len(lines):
                if end := _markdown_end(lines, i):
                    if first < i:
                        yield from _delimited(lines[first:i], start + first, separator)
                    yield from _markdown(lines, i, end, start)
                    first = i = end
                else:
                    i += 1
        if first < len(lines):
            yield from _delimited(lines[first:], start + first, separator)


def _cells(line):
    text = line.strip().removeprefix("|")
    if not text.endswith("\\|"):
        text = text.removesuffix("|")
    return [cell.strip() for cell in _PIPE.split(text)]


def _markdown_end(lines, i):
    if i + 1 >= len(lines) or "|" not in lines[i] or "|" not in lines[i + 1]:
        return None
    divider = _cells(lines[i + 1])
    if not divider or not all(_DIVIDER.fullmatch(cell) for cell in divider):
        return None
    i += 2
    while i < len(lines) and "|" in lines[i]:
        i += 1
    return i


def _markdown(lines, first, end, start):
    yield from _table((start + i, _cells(lines[i])) for i in range(first, end) if i != first + 1)


def _block(language, lines, start):
    if language in {"csv", "tsv"}:
        yield from _csv(lines, start)
    elif language in {"yaml", "yml", "properties"}:
        yield from _settings(lines, start)
    elif language in {"json", "toml", ""}:
        body = "\n".join(lines)
        if not language and not body.lstrip().startswith(("{", "[")):
            yield from _csv(lines, start)
            return
        rule = privacy._config_flag("example." + (language or "json"), body)
        if rule == privacy.SENSITIVE_ASSIGNMENT_RULE:
            yield None
        elif rule == privacy.INVALID_CONFIGURATION_RULE:
            # A partial code sample is not an invalid file. Check the available fields.
            yield from _settings(lines, start)


def value_lines(path, source):
    """Return Git line numbers or None for a finding in parsed JSON/TOML without source locations."""
    lines = physical_lines(source)
    if path.endswith((".yaml", ".yml", ".properties")):
        yield from _settings(lines, 1)
        return
    if path.endswith((".csv", ".tsv")):
        yield from _csv(lines, 1)
        return
    i = 0
    while i < len(lines):
        if fence := _FENCE.fullmatch(lines[i]):
            info = fence[2].split(maxsplit=1)
            language = info[0].casefold() if info else ""
            i += 1
            start = i
            while i < len(lines):
                closing = lines[i].strip()
                if closing.startswith(fence[1]) and not closing.strip(fence[1][0]):
                    break
                i += 1
            yield from _block(language, lines[start:i], start + 1)
        elif end := _markdown_end(lines, i):
            yield from _markdown(lines, i, end, 1)
            i = end
            continue
        elif "{" in lines[i] and ":" in lines[i]:
            yield from _settings([lines[i]], i + 1)
        i += 1
