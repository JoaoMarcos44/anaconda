"""Share read-only Python module trees during a single source selection."""
from __future__ import annotations

import ast
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache

from .snapshot import MAX_FILE_BYTES


_PARSER = ContextVar("anaconda_preview_parser", default=None)


@contextmanager
def reuse_module_trees():
    """Keep room for a target, two callers and a package. Never retain source on the session."""
    cached = lru_cache(maxsize=4)(ast.parse)

    def parse(source):
        return ast.parse(source) if cached is None else cached(source)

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
    return ast.parse(source)
