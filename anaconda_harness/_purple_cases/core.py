"""Basic call relationships and regression examples."""
from __future__ import annotations

from . import CALLER, Scenario, _IMPORT, _LOCAL


_MODULES = "from . import calc as price\nfrom . import calc as alias\ndef checkout(other):\n"
_UNICODE = "    value = fee()\n    label: str = '" + "京都" * 225 + "'\n    return value, label\n"


_SCENARIOS = {
    "alias-switch": Scenario(
        "Point the same alias at a different function with the same name.",
        "Resolve the call to the imported file and keep its import line.",
        _IMPORT + "def checkout(): return fee()\n",
        "from .other import total as fee\ndef checkout(): return fee()\n",
    ),
    "loop-shadow": Scenario(
        "Reuse an imported name as the loop variable of a comprehension.",
        "Exclude calls to a loop variable from the imported function's callers.",
        _IMPORT + "def checkout(rows): return [fee() for item in rows]\n",
        _IMPORT + "def checkout(rows): return [fee() for fee in rows]\n",
    ),
    "member-order": Scenario(
        "Move a replacement through a second module alias across the call.",
        "Resolve the original member only before the replacement.",
        _MODULES + "    value = price.total()\n    alias.total = other\n    return value\n",
        _MODULES + "    alias.total = other\n    value = price.total()\n    return value\n",
        anchor="price.total()",
    ),
    "comprehension-write": Scenario(
        "Write a different attribute or replace the target through a comprehension variable.",
        "Check both aliases before linking the comprehension body to the original function.",
        _MODULES + "    return [price.total() for alias.unit in (other,)]\n",
        _MODULES + "    return [price.total() for alias.total in (other,)]\n",
        anchor="price.total()",
    ),
    "local-rebinding": Scenario(
        "Move a local reassignment across the imported call.",
        "Keep the last active import and discard calls to its replacement.",
        _LOCAL + "    value = fee()\n    fee = other\n    return value\n",
        _LOCAL + "    fee = other\n    value = fee()\n    return value\n",
        proof=((CALLER, 2),),
    ),
    "package-export": Scenario(
        "Offer two package exports with the same original function name.",
        "Require the matching package export alongside the correct caller.",
        "from shop import fee\ndef checkout(): return fee()\n",
        "from shop import tax as fee\ndef checkout(): return fee()\n",
        extras=(("shop/__init__.py", "from .calc import total as fee\nfrom .other import total as tax\n"),),
        proof=(("shop/__init__.py", 1),),
    ),
    "unicode-window": Scenario(
        "Put a large UTF-8 literal next to a real call and next to a parameter call.",
        "Keep the imported call and its result inside the budget without selecting the parameter call.",
        _IMPORT + "def checkout():\n" + _UNICODE,
        _IMPORT + "def checkout(fee):\n" + _UNICODE,
        proof=((CALLER, 5),),
    ),
    "two-callers": Scenario(
        "Let optional text in the first caller compete with a second named caller.",
        "Preserve both valid calls before expanding the optional text.",
        _IMPORT + "def checkout(): return fee() * 2\n",
        _IMPORT + "def checkout(fee): return fee() * 2\n",
        question="Explain total() in shop/calc.py for `invoice` and `checkout`",
        extras=(("shop/cart.py", _IMPORT + "def invoice():\n    value = fee()\n"
                 + "    label = '" + "行" * 300 + "'\n    return value, label\n"),),
        proof=(("shop/cart.py", 1), ("shop/cart.py", 3)),
    ),
}


def _invoice_text(red, blue, literal):
    body = f"    amount = fee()\n    title: str = {literal}\n    return amount, title\n"
    caller = _IMPORT + "def checkout():\n" + body
    return Scenario(red, blue, caller, _IMPORT + "def checkout(fee):\n" + body,
                     proof=((CALLER, len(caller.splitlines())),))


_REGRESSIONS = {
    "caller-before-file": Scenario(
        "Name the caller before the file and hide the package import behind a parameter in the control.",
        "Keep the definition in the cited file and the reexport used by the real caller.",
        "from . import price as fee\ndef checkout(): return fee()\n",
        "from . import price as fee\ndef checkout(fee): return fee()\n",
        question="Explain total() for `checkout` in shop/calc.py",
        extras=(("shop/__init__.py", "from .calc import total as price\n"),),
        proof=(("shop/__init__.py", 1),),
    ),
    "manager-entry": Scenario(
        "Reuse the imported name as a context manager target and move the call into the body.",
        "Link the call in the manager input to the import and exclude the call after entry.",
        _LOCAL + "    with other(fee()) as fee:\n        return fee\n",
        _LOCAL + "    with other() as fee:\n        return fee()\n",
        proof=((CALLER, 2),),
    ),
    "markdown-title": _invoice_text(
        "Put a Markdown heading and a blank line in a large invoice title.",
        "Preserve the call and return even when the title cannot fit.",
        "'''# Invoice\n\n" + "京都" * 225 + "\nEnd'''",
    ),
    "clipped-result": _invoice_text(
        "Extend the local text beyond the six-line caller window.",
        "Keep the call and the short return beyond the text in the preview.",
        "'''Invoice\n" + "Item " * 280 + "\n" + "More items\n" * 7 + "End'''",
    ),
}
