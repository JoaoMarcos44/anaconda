"""Copies during module setup, chained assignments and reexports."""
from __future__ import annotations

from . import CALLER, Scenario, _IMPORT


def _assigned_export(red, blue, positive, negative, proof, *, client=None, anchor="fee()"):
    package = "shop/__init__.py"
    source = client or "from . import price as fee\ndef checkout(): return fee()\n"
    return Scenario(red, blue, source, source, anchor=anchor,
                    extras=((package, positive),), negative_extras=((package, negative),),
                    proof=tuple((package, n) for n in proof))


_BASE = "from .calc import total as base\nprice = base\n"
_SOURCE = "from . import calc as costs\n"
_EXPORTS = {
    "assigned-export": _assigned_export(
        "Publish one of two homonymous functions under a package name using an assignment.",
        "Include the import and assignment from the package that exposes the target.",
        _BASE, "from .other import total as base\nprice = base\n", (1, 2),
    ),
    "export-member-order": _assigned_export(
        "Move a member replacement across a package-level capture.",
        "Keep the function only when the package captured it before replacement.",
        _SOURCE + "price = costs.total\ncosts.total = None\n",
        _SOURCE + "costs.total = None\nprice = costs.total\n", (1, 2),
        client="import shop as store\ndef checkout(): return store.price()\n", anchor="store.price()",
    ),
    "export-namespace": _assigned_export(
        "Copy a namespace and change a member before publishing its value.",
        "Track the namespace and all lines of the annotated capture, excluding an unrelated write.",
        _SOURCE + "rates = costs\ncosts.unit = 1\nprice: object = (\n    rates.total\n)\n",
        _SOURCE + "rates = costs\ncosts.total = None\nprice: object = (\n    rates.total\n)\n", (1, 2, 4, 5, 6),
    ),
    "export-replaced": _assigned_export(
        "Overwrite the package alias or an unrelated setting after the assignment.",
        "Reject the changed export and retain a stable one.",
        _BASE + "version = 2\n", _BASE + "price = None\n", (1, 2),
    ),
}


_TEMP = "from . import calc as temp\n"
_RETIRED = "temp = None\n"
_SAVED = "saved = temp\n" + _RETIRED + "price = saved.total\n"
_LASTING = "from . import calc as book\n"
_CAPTURE = "fee = temp\n"
_ALTERNATE = "from .other import total as temp\n"
_REAL = "from .calc import total as temp\n"
_FEE_CALL = "def checkout(): return fee()\n"
_LIFETIME = {
    "retired-import": _assigned_export(
        "Delete a private name after publishing the function it held.",
        "Keep the import and the capture even though the original spelling disappeared.",
        _REAL + "price = temp\ndel temp\n",
        _ALTERNATE + "price = temp\ndel temp\n", (1, 2),
    ),
    "retired-namespace": _assigned_export(
        "Replace the temporary module name before reading a member through a second name.",
        "Resolve the member on the saved module and show both steps of the copy.",
        _TEMP + _SAVED, "from . import other as temp\n" + _SAVED, (1, 2, 4),
    ),
    "capture-before-release": _assigned_export(
        "Replace a member before or after the capture and then discard the module name.",
        "Restore the captured function only when the member was intact at that point.",
        _TEMP + "price = temp.total\ntemp.total = None\n" + _RETIRED,
        _TEMP + "temp.total = None\nprice = temp.total\n" + _RETIRED, (1, 2),
    ),
    "retired-write": _assigned_export(
        "Delete a second import after using it to modify the shared module.",
        "Remember a change to the requested member through the discarded name.",
        _LASTING + _TEMP + "temp.unit = None\ndel temp\nprice = book.total\n",
        _LASTING + _TEMP + "temp.total = None\ndel temp\nprice = book.total\n", (1, 5),
    ),
    "reused-module-name": _assigned_export(
        "Write to a member through a temporary copy of one of two modules and reuse its name.",
        "Only the module held by the temporary name at the write changes.",
        _LASTING + "from . import other\ntemp = other\ntemp.total = None\ntemp = book\nprice = book.total\n",
        _LASTING + "from . import other\ntemp = book\ntemp.total = None\ntemp = other\nprice = book.total\n",
        (1, 6),
    ),
    "later-client-import": Scenario(
        "Import a different function into the same name after the caller module copied it.",
        "Use the first import as evidence for the copy and exclude the unrelated replacement.",
        _REAL + _CAPTURE + _ALTERNATE + _FEE_CALL,
        _ALTERNATE + _CAPTURE + _REAL + _FEE_CALL,
        proof=((CALLER, 2),), excluded=((CALLER, 3),),
    ),
}


_CHAIN_IMPORT = "from . import calc as rates, other as backup\n"
_CHAINS = {
    "chain-local": Scenario(
        "Assign one import to two local names, then call the first one.",
        "Retain the import, the shared assignment and the correct local call.",
        _IMPORT + "def checkout():\n    charge = keep = fee\n    return charge()\n",
        "from .other import total as fee\ndef checkout():\n    charge = keep = fee\n    return charge()\n",
        anchor="charge()", proof=((CALLER, 3),),
    ),
    "chain-module": Scenario(
        "Share a module between three names and delete the first name.",
        "Resolve the last name after its sibling disappears.",
        _CHAIN_IMPORT + "a = b = c = rates\ndel a\ndef checkout(): return c.total()\n",
        _CHAIN_IMPORT + "a = b = c = backup\ndel a\ndef checkout(): return c.total()\n",
        anchor="c.total()", proof=((CALLER, 2),),
    ),
    "chain-source": Scenario(
        "Replace the source name while capturing a member into two local names.",
        "Read the original member once before updating either name.",
        _CHAIN_IMPORT + "def checkout():\n    unit = rates\n    unit = fee = unit.total\n    return fee()\n",
        _CHAIN_IMPORT + "def checkout():\n    unit = backup\n    unit = fee = unit.total\n    return fee()\n",
        proof=((CALLER, 3), (CALLER, 4)),
    ),
    "chain-capture": Scenario(
        "Move an attribute replacement across a shared capture.",
        "Only a capture before the replacement preserves the original function.",
        _CHAIN_IMPORT + "unit = fee = rates.total\nrates.total = backup.total\ndef checkout(): return fee()\n",
        _CHAIN_IMPORT + "rates.total = backup.total\nunit = fee = rates.total\ndef checkout(): return fee()\n",
        proof=((CALLER, 2),),
    ),
    "chain-write": Scenario(
        "Change the member through the second name of a shared local module.",
        "Reject a call through the original module if its member has changed.",
        _CHAIN_IMPORT + "def checkout():\n    unit = copy = backup\n    copy.total = backup.total\n    return rates.total()\n",
        _CHAIN_IMPORT + "def checkout():\n    unit = copy = rates\n    copy.total = backup.total\n    return rates.total()\n",
        anchor="rates.total()",
    ),
    "chain-export": _assigned_export(
        "Expose an imported function under two names in the package initializer.",
        "Include both package lines that prove which function was exported.",
        "from .calc import total\nfee = price = total\n",
        "from .other import total\nfee = price = total\n", (1, 2),
    ),
}


def _facade(red, blue, positive, negative, proof, *, client=None, anchor="fee()", imports=(), omit=()):
    path = "shop/api.py"
    source = client or "from .api import price as fee\ndef checkout(): return fee()\n"
    return Scenario(
        red, blue, source, source, anchor=anchor, extras=((path, positive),), negative_extras=((path, negative),),
        proof=tuple((path, n) for n in proof) + tuple((CALLER, n) for n in imports),
        excluded=tuple((path, n) for n in omit),
    )


_SPLIT_NAMES = " import (\n    total as spare,\n    total,\n)\n"
_PRICE = "from .calc import total as price\n"
_RATES = "def checkout():\n    from . import calc as rates\n"
_LOAD = "    import shop.api\n"
_CHANGE = "    rates.total = None\n"
_PUBLIC_CALL = "    from .api import price as fee\n    return fee()\n"
_FACADES = {
    "facade-split": _facade(
        "Move a function out of a public module and keep the old import path.",
        "Show the matching name and parentheses without an unused sibling import.",
        "from .calc" + _SPLIT_NAMES, "from .other" + _SPLIT_NAMES, (1, 3, 4), omit=(2,),
        client="from .api import total\ndef checkout(): return total()\n", anchor="total()",
    ),
    "facade-renamed": _facade(
        "Expose a renamed function from one of two modules with the same original name.",
        "Resolve a qualified call through the public module to the actual definition.",
        "from shop.calc import total as price\n", "from shop.other import total as price\n", (1,),
        client="import shop.api as menu\ndef checkout(): return menu.price()\n", anchor="menu.price()",
    ),
    "facade-capture": _facade(
        "Release a temporary name after copying its value to a public name.",
        "Keep the original import and both captures across the two files.",
        _BASE + "base = None\n", "from .other import total as base\nprice = base\nbase = None\n", (1, 2),
        client="from . import api\ndef checkout():\n    fee = api.price\n    return fee()\n", imports=(3,), omit=(3,),
    ),
    "facade-overwrite": _facade(
        "Change the public name or an unrelated setting after the import.",
        "Reject a replaced name and omit the unrelated setting from the proof.",
        _PRICE + "version = 2\n", _PRICE + "price = None\n", (1,), omit=(2,),
    ),
    "facade-member": _facade(
        "Move an assignment to a member across the public capture.",
        "Use the member only if it was intact when the module read it.",
        _SOURCE + "price = costs.total\ncosts.total = None\n",
        _SOURCE + "costs.total = None\nprice = costs.total\n", (1, 2), omit=(3,),
    ),
    "facade-local": _facade(
        "Import the forwarded name inside the calling function.",
        "Retain the local import and the module import together.",
        _PRICE, "from .other import total as price\n", (1,),
        client="def checkout():\n    from .api import price as fee\n    return fee()\n", imports=(2,),
    ),
    "facade-load": Scenario(
        "Change the original member just before or after the public module first loads.",
        "Require the earlier load when a later import relies on the captured value.",
        _RATES + _LOAD + _CHANGE + _PUBLIC_CALL, _RATES + _CHANGE + _LOAD + _PUBLIC_CALL,
        extras=(("shop/api.py", _PRICE),), proof=((CALLER, 3), (CALLER, 5), ("shop/api.py", 1)),
    ),
}
