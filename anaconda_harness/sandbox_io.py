"""Minimal process environment and bounded output for disposable command runs."""
import locale
from typing import Mapping


OUTPUT_LIMIT = 64_000
_TRUNCATION_MARKER = "\n[saída truncada]\n"
_ALLOWED_NAMES = frozenset({"PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "LANG", "LC_ALL", "TZ"})
_FORBIDDEN_FRAGMENTS = ("TOKEN", "KEY", "SECRET", "PASSWORD")
_FORBIDDEN_PREFIXES = ("GH_", "GITHUB_", "OPENAI_", "ANTHROPIC_")


def _forbidden(name: str) -> bool:
    uppercase = name.upper()
    return any(t in uppercase for t in _FORBIDDEN_FRAGMENTS) or uppercase.startswith(_FORBIDDEN_PREFIXES)


def minimal_environment(origin: Mapping[str, str], temporary: str) -> dict[str, str]:
    environment = {
        name: value for name, value in origin.items()
        if name.upper() in _ALLOWED_NAMES and not _forbidden(name)
    }
    environment.update(TEMP=temporary, TMP=temporary, TMPDIR=temporary)
    # Exclude the user profile and fix hash order so iteration noise cannot count as improvement.
    environment.update(
        HOME=temporary, USERPROFILE=temporary, PYTHONNOUSERSITE="1", PYTHONHASHSEED="0",
        GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0", PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
        COLUMNS="76",  # the console shows this output with a margin inside 80 columns
    )
    return environment


def _read_bounded(stream, parts: list[bytes]) -> None:
    bytes_read = 0
    while block := stream.read(65536):
        if bytes_read < OUTPUT_LIMIT:
            parts.append(block[:OUTPUT_LIMIT - bytes_read])
        bytes_read += len(block)
    if bytes_read > OUTPUT_LIMIT:
        parts.append(_TRUNCATION_MARKER.encode())


def _output_text(raw: bytes, *, windows: bool) -> str:
    """The output of the tests. On Windows a program writes accents to a pipe in the code page of the system, unless it chose UTF-8."""
    if not windows:
        return raw.decode("utf-8", errors="replace")
    lines = []
    for line in raw.split(b"\n"):
        try:
            lines.append(line.decode("utf-8"))
        except UnicodeDecodeError:
            lines.append(line.decode(locale.getencoding(), errors="replace"))
    return "\n".join(lines)
