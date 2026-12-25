"""Patterns compile on first use, and every one of them is a valid pattern."""
import importlib
import pkgutil
import re
import subprocess
import sys

import pytest

import anaconda_harness
from anaconda_harness import lazy_re


def test_a_lazy_pattern_answers_like_the_real_one():
    lazy, real = lazy_re.compile(r"(?P<nome>\w+)=(\d+)", re.IGNORECASE), re.compile(r"(?P<nome>\w+)=(\d+)", re.IGNORECASE)
    text = "a=1 b=22 c=x"
    assert set(vars(lazy)) == {"_source"}
    assert lazy.search(text)["nome"] == "a" and [match.span() for match in lazy.finditer(text, 3)] == [match.span() for match in real.finditer(text, 3)]
    assert lazy.match(text, 4, 7)[0] == real.match(text, 4, 7)[0] and lazy.fullmatch("a=1") and not lazy.fullmatch(text)
    assert lazy.sub("-", text) == real.sub("-", text) and lazy.subn("-", text, 1) == real.subn("-", text, 1)
    assert lazy.findall(text) == real.findall(text) and lazy.split(text) == real.split(text)
    assert (lazy.pattern, lazy.flags, lazy.groups, dict(lazy.groupindex), repr(lazy)) == (real.pattern, real.flags, real.groups, dict(real.groupindex), repr(real))
    with pytest.raises(AttributeError):
        lazy.outra
    assert lazy_re.compile(real) is real and lazy_re.escape("a.b") == re.escape("a.b") and lazy_re.IGNORECASE is re.IGNORECASE
    with pytest.raises(AttributeError):
        lazy_re.nada


def _inside(value, depth=0):
    if isinstance(value, lazy_re.LazyPattern):
        yield value
    elif depth < 4 and isinstance(value, dict):
        for item in value.values():
            yield from _inside(item, depth + 1)
    elif depth < 4 and isinstance(value, (tuple, list, set, frozenset)):
        for item in value:
            yield from _inside(item, depth + 1)


def test_every_pattern_of_the_package_is_valid():
    found = 0
    for info in pkgutil.iter_modules(anaconda_harness.__path__):
        if info.name in {"__main__"}:
            continue
        for name, value in vars(importlib.import_module(f"anaconda_harness.{info.name}")).items():
            for pattern in _inside(value):
                found += 1
                re.compile(*pattern._source), name
    assert found > 400


def test_opening_the_program_compiles_few_patterns():
    code = ("import re, sys\nreal, count = re._compile, []\nre._compile = lambda p, f: (count.append(sys._getframe(2).f_globals.get('__name__', '')), real(p, f))[1]\n"
            "import anaconda_harness.cli\nprint(sum(name.startswith('anaconda_harness') for name in count))")
    assert int(subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, encoding="utf-8", check=True).stdout) < 140
