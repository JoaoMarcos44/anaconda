"""Shared inputs and expectations for paired Python controls."""
from __future__ import annotations

from dataclasses import dataclass


TARGET = "shop/calc.py"
CALLER = "shop/app.py"
_QUESTION = "Explain total() in shop/calc.py for `checkout`"
_IMPORT = "from .calc import total as fee\n"
_LOCAL = "def checkout(other):\n    from .calc import total as fee\n"


@dataclass(frozen=True)
class Scenario:
    red: str
    blue: str
    positive: str
    negative: str
    anchor: str = "fee()"
    question: str = _QUESTION
    extras: tuple[tuple[str, str], ...] = ()
    proof: tuple[tuple[str, int], ...] = ()
    excluded: tuple[tuple[str, int], ...] = ()
    negative_extras: tuple[tuple[str, str], ...] | None = None
