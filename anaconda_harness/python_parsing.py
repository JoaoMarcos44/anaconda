"""Share read-only Python module trees during a single source selection."""
from __future__ import annotations

import ast
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
from unicodedata import normalize

from .snapshot import MAX_FILE_BYTES


_PARSER = ContextVar("anaconda_preview_parser", default=None)


def identifier_form(text):
    """Compare identifiers as Python does. Always parse and render the original source."""
    return text if text.isascii() else normalize("NFKC", text)


def parse_text(source, mode="exec"):
    """`ast.parse`, where a source that exhausts the parser is a syntax error too. One such file must not stop a scan."""
    try:
        return ast.parse(source, mode=mode)
    except (MemoryError, OverflowError):
        raise SyntaxError("Python source too complex to parse") from None


@contextmanager
def reuse_module_trees():
    """Keep room for a target, two callers and a package. Never retain source on the session."""
    cached = lru_cache(maxsize=4)(parse_text)

    def parse(source):
        return parse_text(source) if cached is None else cached(source)

    token = _PARSER.set(parse)
    try:
        yield
    finally:
        _PARSER.reset(token)
        cached.cache_clear()
        # A copied Context can outlive its question. Disable the wrapper in that context as well.
        cached = None


def parse_module(source):
    """Only successful parses of the exact text can be reused. Large targets take the normal path."""
    parse = _PARSER.get()
    if (parse is not None and type(source) is str and len(source) <= MAX_FILE_BYTES
            and (source.isascii() or len(source.encode("utf-8", "surrogatepass")) <= MAX_FILE_BYTES)):
        return parse(source)
    return parse_text(source)
