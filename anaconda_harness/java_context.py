"""Resolve named Java declarations using the JDK's syntax parser."""
from base64 import b64encode
import os
from pathlib import Path
import time
from unicodedata import category

from .executables import select
from .processes import capture, temporary_workdir
from .review import ProviderError


_PARSER = Path(__file__).with_name("JavaScope.java").resolve()
_IDENTIFIER_START = {"Lu", "Ll", "Lt", "Lm", "Lo", "Nl", "Sc", "Pc"}
_IDENTIFIER_PART = _IDENTIFIER_START | {"Nd", "Mc", "Mn"}


def is_java_identifier_start(char):
    return category(char) in _IDENTIFIER_START


def _identifier_ignorable(char):
    code = ord(char)
    return category(char) == "Cf" or code <= 8 or 14 <= code <= 27 or 127 <= code <= 159


def is_java_identifier_part(char):
    return category(char) in _IDENTIFIER_PART or _identifier_ignorable(char)


def find_methods(sources, names, repo):
    """Return spans by path, with None for invalid syntax or for an unavailable JDK."""
    windows = os.name == "nt"
    java = select("java.exe" if windows else "java", native_windows=windows, excluded_roots=(repo,))
    if java is None:
        return None
    paths = list(sources)
    payload = b"".join(b64encode(sources[path].removeprefix("\ufeff").encode("utf-8")) + b"\n" for path in paths)
    original_names = {}
    for name in names:
        # The JDK omits identifier-ignorable characters from declaration names.
        declaration_name = "".join(char for char in name if not _identifier_ignorable(char))
        original_names.setdefault(declaration_name, []).append(name)
    # Keep names outside the native Windows code page intact in the child process arguments.
    encoded_names = [b64encode(name.encode("utf-8")).decode("ascii") for name in original_names]
    include_helpers = len(paths) == len(original_names) == 1 and "." not in next(iter(original_names))
    if include_helpers:
        encoded_names.insert(0, "+")
    platform_names = {"SYSTEMROOT", "WINDIR", "PATH", "PATHEXT", "TEMP", "TMP", "TMPDIR"}
    env = {key: os.environ[key] for key in os.environ if key.upper() in platform_names}
    argv = [java, "-Xms16m", "-Xmx160m", "-XX:ActiveProcessorCount=2", "--source", "17", str(_PARSER), *encoded_names]
    matches = {path: {} for path in paths}

    def read(stream):
        raw = stream.read(96 * 1024 + 1)
        if len(raw) > 96 * 1024:
            raise ValueError("A análise Java excedeu o limite de resultados.")
        for row in raw.decode("utf-8").splitlines():
            index, symbol, start, end = row.split("\t")
            offset = int(index)
            first, last = int(start), int(end)
            if not 0 <= offset < len(paths):
                raise ValueError("A análise Java retornou um arquivo inesperado.")
            path = paths[offset]
            if symbol == "!" and first == last == 0:
                matches[path] = None
                continue
            # A qualified symbol with no source lines has an ambiguous declaring type.
            ambiguous_owner = first == last == 0 and "." in symbol and symbol in original_names
            if not ambiguous_owner and not 1 <= first <= last <= len(sources[path]) + 1:
                raise ValueError("A análise Java retornou linhas inválidas.")
            if symbol != "-" and symbol not in original_names and not (include_helpers and symbol in {"+", "="}):
                raise ValueError("A análise Java retornou um símbolo inesperado.")
            for name in original_names.get(symbol, (symbol,)):
                matches[path].setdefault(name, []).append((first, last))
        return matches

    try:
        with temporary_workdir(prefix="anaconda-java-") as work:
            return capture(argv, work, payload, read, time.monotonic() + 20, label="Java", env=env)
    except (OSError, ProviderError, ValueError):
        return None
