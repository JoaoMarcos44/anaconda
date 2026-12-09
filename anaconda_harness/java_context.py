"""Resolve named Java declarations using the JDK's syntax parser."""
from base64 import b64encode
import os
from pathlib import Path
import time

from .executables import select
from .processes import capture, temporary_workdir
from .review import ProviderError


_PARSER = Path(__file__).with_name("JavaScope.java").resolve()


def find_methods(sources, names, repo):
    """Return spans by path, with None for invalid syntax or for an unavailable JDK."""
    windows = os.name == "nt"
    java = select("java.exe" if windows else "java", native_windows=windows, excluded_roots=(repo,))
    if java is None:
        return None
    paths = list(sources)
    payload = b"".join(b64encode(sources[path].removeprefix("\ufeff").encode("utf-8")) + b"\n" for path in paths)
    platform_names = {"SYSTEMROOT", "WINDIR", "PATH", "PATHEXT", "TEMP", "TMP", "TMPDIR"}
    env = {key: os.environ[key] for key in os.environ if key.upper() in platform_names}
    argv = [java, "-Xms16m", "-Xmx160m", "-XX:ActiveProcessorCount=2", "--source", "17", str(_PARSER), *names]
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
            if not 1 <= first <= last <= len(sources[path]) + 1:
                raise ValueError("A análise Java retornou linhas inválidas.")
            if symbol != "-" and symbol not in names:
                raise ValueError("A análise Java retornou um símbolo inesperado.")
            matches[path].setdefault(symbol, []).append((first, last))
        return matches

    try:
        with temporary_workdir(prefix="anaconda-java-") as work:
            return capture(argv, work, payload, read, time.monotonic() + 20, label="Java", env=env)
    except (OSError, ProviderError, ValueError):
        return None
