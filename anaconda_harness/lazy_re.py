"""`re` with patterns that compile when they are first used.

The modules hold about 500 patterns, and compiling them took more than half of the time to open the program, although one
command uses a few. `from . import lazy_re as re` in a module changes only `re.compile`.
"""
from __future__ import annotations

import re

_NAMES = ("search", "match", "fullmatch", "finditer", "findall", "sub", "subn", "split", "scanner", "pattern", "flags", "groups", "groupindex")


class LazyPattern:
    """Every use after the first reads the methods of the real pattern from the instance, without going through this class."""

    def __init__(self, pattern, flags=0):
        self._source = pattern, flags

    def __getattr__(self, name):
        if name not in _NAMES:
            raise AttributeError(name)
        real = re.compile(*self._source)
        self.__dict__.update({attribute: getattr(real, attribute) for attribute in _NAMES})
        return self.__dict__[name]

    def __repr__(self):
        return repr(re.compile(*self._source))


def compile(pattern, flags=0):  # noqa: A001 - it takes the place of `re.compile`
    return LazyPattern(pattern, flags) if isinstance(pattern, (str, bytes)) else re.compile(pattern, flags)


def __getattr__(name):
    return getattr(re, name)
