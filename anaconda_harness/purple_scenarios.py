"""Paired static inputs and line expectations for offline Python context exercises."""
from __future__ import annotations

from dataclasses import dataclass


SIGNALS = {
    "missed": "missed calls", "false_positives": "false positives", "incomplete_evidence": "incomplete evidence",
    "extra_evidence": "unnecessary lines",
}


TARGET = "shop/calc.py"
CALLER = "shop/app.py"
_QUESTION = "Explain total() in shop/calc.py for `checkout`"
_IMPORT = "from .calc import total as fee\n"
_MODULES = "from . import calc as price\nfrom . import calc as alias\ndef checkout(other):\n"
_LOCAL = "def checkout(other):\n    from .calc import total as fee\n"
_UNICODE = "    value = fee()\n    label: str = '" + "京都" * 225 + "'\n    return value, label\n"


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


_MODULE = "from . import calc as bill\n"
_OTHER_MODULE = "from . import other as bill\n"
_CHECKOUT = "def checkout(other):\n"
_MEMBER = _MODULE + _CHECKOUT
_LOCAL_COPY = _IMPORT + _CHECKOUT
_CALLBACK = "    return callback()\n"
_ALIASES = {
    "copy-local": Scenario(
        "Copy the imported function or a parameter into the same local name.",
        "Keep only the imported target, including the assignment that selected it.",
        _LOCAL_COPY + "    callback = fee\n" + _CALLBACK,
        _LOCAL_COPY + "    callback = other\n" + _CALLBACK,
        anchor="callback()", proof=((CALLER, 3),),
    ),
    "copy-module": Scenario(
        "Bind a module-level callback to one of two homonymous exports.",
        "Resolve the callback in its defining module and retain both binding lines.",
        _IMPORT + "callback = fee\n" + _CHECKOUT + _CALLBACK,
        "from .other import total as fee\ncallback = fee\n" + _CHECKOUT + _CALLBACK,
        anchor="callback()", proof=((CALLER, 2),),
    ),
    "capture-before-write": Scenario(
        "Move a module member replacement across the assignment that captures its value.",
        "Preserve the earlier capture and omit the replacement.",
        _MEMBER + "    callback = bill.total\n    bill.total = other\n" + _CALLBACK,
        _MEMBER + "    bill.total = other\n    callback = bill.total\n" + _CALLBACK,
        anchor="callback()", proof=((CALLER, 3),),
    ),
    "copy-namespace": Scenario(
        "Copy a module reference while switching its import to a different file.",
        "Resolve the member against the imported file and show the namespace assignment.",
        _MEMBER + "    rates = bill\n    return rates.total()\n",
        _OTHER_MODULE + _CHECKOUT + "    rates = bill\n    return rates.total()\n",
        anchor="rates.total()", proof=((CALLER, 3),),
    ),
    "write-through-copy": Scenario(
        "Change an unrelated field or replace the target through a second module reference.",
        "Recognize the shared module identity before selecting a call through the original name.",
        _MEMBER + "    rates = bill\n    rates.unit = other\n    return bill.total()\n",
        _MEMBER + "    rates = bill\n    rates.total = other\n    return bill.total()\n",
        anchor="bill.total()",
    ),
    "loop-over-copy": Scenario(
        "Reuse a callback name as an iteration variable inside a comprehension.",
        "Retain the assignment only for the call that uses its value.",
        _LOCAL_COPY + "    callback = fee\n    return [callback() for item in other]\n",
        _LOCAL_COPY + "    callback = fee\n    return [callback() for callback in other]\n",
        anchor="callback()", proof=((CALLER, 3),),
    ),
    "local-import-copy": Scenario(
        "Assign an annotated callback from a local import or a parameter.",
        "Keep the local import and the annotated assignment together with the call.",
        _LOCAL + "    callback: object = fee\n" + _CALLBACK,
        _LOCAL + "    callback: object = other\n" + _CALLBACK,
        anchor="callback()", proof=((CALLER, 2), (CALLER, 3)),
    ),
    "copy-reexport": Scenario(
        "Pass a package export through two assignments or shadow the result with a parameter.",
        "Include the export, the import and both assignments when the call is proven.",
        "from . import price\nfee = price\ncallback = fee\ndef checkout():\n" + _CALLBACK,
        "from . import price\nfee = price\ncallback = fee\ndef checkout(callback):\n" + _CALLBACK,
        anchor="callback()", extras=(("shop/__init__.py", "from .calc import total as price\n"),),
        proof=(("shop/__init__.py", 1), (CALLER, 2), (CALLER, 3)),
    ),
}


def _receipt(red, blue, labels, result="amount", *, named=None, keep=(), omit=()):
    """Share the receipt layout and vary only the import between controls."""
    source = "def checkout():\n    amount = fee()\n" + "".join(
        f"    {name} = {text!r}\n" for name, text in labels
    ) + f"    return {result}\n"
    return Scenario(
        red, blue, _IMPORT + source, "from .other import total as fee\n" + source,
        question=_QUESTION + (f" and its `{named}`" if named else ""),
        proof=tuple((CALLER, i) for i in (*keep, 4 + len(labels))),
        excluded=tuple((CALLER, i) for i in omit),
    )


_RECEIPT_LINES = (("heading", "春の市" * 8), ("subtitle", "Fresh fruit " * 6),
                  ("address", "Green Hill " * 6), ("footer", "🍐🌱" * 9))
_LABELS = {
    "unused-labels": _receipt(
        "Place four unused strings between the call and its return.",
        "Keep the call and return together without the unused strings.",
        _RECEIPT_LINES, omit=(4, 5, 6, 7),
    ),
    "returned-labels": _receipt(
        "Return all four labels alongside the computed amount.",
        "Preserve the call and full return even when their supporting text cannot fit.",
        _RECEIPT_LINES, "amount, heading, subtitle, address, footer",
    ),
    "requested-label": _receipt(
        "Ask about a receipt title that the return does not use.",
        "Include the requested title as well as the actual call and return.",
        (("receipt_title", "Basket summary " * 9),), named="receipt_title", keep=(4,),
    ),
    "mixed-labels": _receipt(
        "Return just the subtitle among four neighboring labels.",
        "Include the subtitle while omitting unrelated text.",
        _RECEIPT_LINES, "amount, subtitle", keep=(5,), omit=(4, 6, 7),
    ),
    "visible-locals": _receipt(
        "Inspect local variables at the return statement.",
        "Keep both assignments when the function can observe them.",
        _RECEIPT_LINES[:2], "amount, locals()", keep=(4, 5),
    ),
}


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


def _local_case(red, blue, positive, negative, anchor="fee()", proof=()):
    start = "from . import calc, other\ndef checkout():\n"

    def source(statements):
        return start + "".join(f"    {line}\n" for line in statements)

    return Scenario(red, blue, source(positive), source(negative), anchor, proof=tuple((CALLER, n) for n in proof))


_LOCALS = {
    "saved-local": _local_case(
        "Copy a function from a local variable and then delete that variable.",
        "Resolve the saved value and show both assignments.",
        ["temp = calc.total", "fee = temp", "del temp", "return fee()"],
        ["temp = other.total", "fee = temp", "del temp", "return fee()"], proof=(3, 4),
    ),
    "last-local": _local_case(
        "Reuse one variable for two different modules before calling a member.",
        "Use the last assignment in force at the call.",
        ["temp = other", "temp = calc", "return temp.total()"],
        ["temp = calc", "temp = other", "return temp.total()"], "temp.total()", (4,),
    ),
    "rename-local": _local_case(
        "Replace a module reference with its own member.",
        "Read the old value on the right before storing the new value on the left.",
        ["fee = calc", "fee = fee.total", "return fee()"],
        ["fee = other", "fee = fee.total", "return fee()"], proof=(3, 4),
    ),
    "result-local": _local_case(
        "Use a function variable to store the result of its call.",
        "Resolve the call before replacing the variable with the result.",
        ["fee = calc.total", "fee = fee()", "return fee"],
        ["fee = other.total", "fee = fee()", "return fee"], proof=(3,),
    ),
    "released-write": _local_case(
        "Replace a member through a local alias that is then discarded.",
        "Ignore an unrelated write and retain the effect of a write to the target.",
        ["temp = calc", "temp.unit = other.total", "temp = None", "return calc.total()"],
        ["temp = calc", "temp.total = other.total", "temp = None", "return calc.total()"], "calc.total()",
    ),
    "redirected-write": _local_case(
        "Switch modules before replacing a member through a local alias.",
        "Invalidate calls only on the module that received the write.",
        ["temp = calc", "temp = other", "temp.total = other.total", "return calc.total()"],
        ["temp = other", "temp = calc", "temp.total = other.total", "return calc.total()"], "calc.total()",
    ),
}


def _spaced(red, blue, between, *, keep=(), returned="amount"):
    source = ("def checkout():\n    amount = fee()\n" + between + f"    return {returned}\n")
    result = len(source.splitlines()) + 1
    return Scenario(
        red, blue, _IMPORT + source, "from .other import total as fee\n" + source,
        proof=tuple((CALLER, n) for n in (*keep, result)),
        excluded=tuple((CALLER, n) for n in range(4, result) if n not in keep),
    )


_COMMENT = "    # " + "explain the price " * 14 + "\n"
_LABEL = "    banner = '" + "春の市" * 16 + "'\n"
_SPACING = {
    "comment-gap": _spaced(
        "Separate a calculated amount from its return by a block of standalone comments.",
        "Select the return with the call and keep the comment block out of the preview.",
        "    # quarterly total\n" * 8,
    ),
    "blank-gap": _spaced(
        "Put a long run of blank lines before the return.",
        "Use the next statement to recover the returned amount without intervening whitespace.",
        "\n" * 12,
    ),
    "comment-weight": _spaced(
        "Insert a large comment beside an unused receipt banner.",
        "Measure the banner against visible code so the comment cannot make it look inexpensive.",
        _COMMENT + _LABEL,
    ),
    "spaced-label": _spaced(
        "Leave a gap after an unused banner and before the returned result.",
        "Exclude the banner and recover the result across the gap.",
        _LABEL + "    # currency conversion\n" * 8,
    ),
    "inline-label": _spaced(
        "Add an inline note to the banner assignment after a standalone comment.",
        "Preserve the annotated statement in full.",
        _COMMENT + _LABEL.rstrip() + "  # units printed on the receipt\n", keep=(5,),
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


def _reuse_import(red, blue, body, lines, anchor="fee()", *, argument=""):
    """Switch the provider while keeping the same local statements and call site."""
    def source(primary, secondary):
        statements = body.format(primary=primary, secondary=secondary)
        return f"def checkout({argument}):\n    " + statements.replace("\n", "\n    ") + "\n"

    return Scenario(red, blue, source("calc", "other"), source("other", "calc"), anchor=anchor,
                    proof=tuple((CALLER, line) for line in lines))


_IMPORTS = {
    "import-self": _reuse_import(
        "Replace a local module name with one of its functions.",
        "Resolve the member against the import before replacing the name.",
        "from . import {primary} as fee\nfee = fee.total\nreturn fee()", (2, 3),
    ),
    "import-delete": _reuse_import(
        "Save a member under two names and delete the imported name.",
        "Retain the function captured by the remaining name.",
        "from . import {primary} as unit\nunit = fee = unit.total\ndel unit\nreturn fee()", (2, 3),
    ),
    "import-write": _reuse_import(
        "Replace the imported module before assigning one of its members.",
        "Apply the write to the current module and check the call through another name.",
        "from . import calc, other\nfrom . import {primary} as unit\nunit = {secondary}\n"
        "unit.total = other.total\nreturn calc.total()", (2,), "calc.total()",
    ),
    "import-earlier": _reuse_import(
        "Change a member before reusing the imported name for another module.",
        "Keep the earlier write on its original module only.",
        "from . import calc, other\nfrom . import {secondary} as unit\nunit.total = other.total\n"
        "unit = calc\nreturn unit.total()", (2, 5), "unit.total()",
    ),
    "import-restore": _reuse_import(
        "Import the original module again after temporarily binding another one.",
        "Use the most recent import and drop the intervening copy.",
        "from . import {primary} as unit\nfrom . import {secondary} as temp\nunit = temp\n"
        "from . import {primary} as unit\nreturn unit.total()", (5,), "unit.total()",
    ),
    "import-between": _reuse_import(
        "Capture a function between two imports of a different module.",
        "Keep the intervening value in the saved function after the second import.",
        "from . import {secondary} as unit\nfrom . import {primary} as source\nunit = source\n"
        "fee = unit.total\nfrom . import {secondary} as unit\nreturn fee()", (3, 4, 5),
    ),
    "import-conditional": _reuse_import(
        "Assign a module member in a conditional after changing the local import.",
        "Check which module the name denotes when the conditional starts.",
        "from . import calc, other\nfrom . import {primary} as unit\nunit = {secondary}\n"
        "if other: unit.total = other.total\nreturn calc.total()", (2,), "calc.total()",
    ),
    "import-window": Scenario(
        "Move a conditional write across the capture of a local import's member.",
        "Keep an earlier capture and reject a capture after a possible change.",
        "def checkout():\n    from . import calc as unit, other\n    fee = unit.total\n"
        "    if other: unit.total = other.total\n    return fee()\n",
        "def checkout():\n    from . import calc as unit, other\n    if other: unit.total = other.total\n"
        "    fee = unit.total\n    return fee()\n",
        proof=((CALLER, 2), (CALLER, 3)),
    ),
}


_DETAIL = "    note: str = '" + "receipt " * 14 + "'\n"
_PAUSE = "    # inventory notes\n" * 8
_RETURNS = {
    "return-two": _spaced(
        "Put two long labels after the call and separate the return with comments.",
        "Show the direct return without introducing the unused labels.",
        _LABEL + _DETAIL + _PAUSE,
    ),
    "return-between": _spaced(
        "Move the comments between two unused labels.",
        "Count assignments in the window independently of the number of comment lines.",
        _LABEL + _PAUSE + _DETAIL,
    ),
    "return-mixed": _spaced(
        "Combine a byte string, a Unicode banner and a gap of blank lines.",
        "Keep the result without spending the window on either constant.",
        "    stub = b'" + "price " * 20 + "'\n" + _LABEL + "\n" * 7,
    ),
    "return-four": _spaced(
        "Put four constants between the call and its result, followed by comments.",
        "Recover the return at the five-statement limit and omit all four unused values.",
        _LABEL + _DETAIL + "    city = '" + "東京" * 20 + "'\n    shop = '" + "grocery " * 15 + "'\n" + _PAUSE,
    ),
    "return-used": _spaced(
        "Return one of two labels alongside the amount after a comment block.",
        "Include the used assignment and the return while excluding the other label.",
        _LABEL + _DETAIL + _PAUSE, keep=(5,), returned="amount, note",
    ),
    "return-near": _spaced(
        "Place the return immediately after two unrelated labels.",
        "Keep the call even at a budget that cannot also fit its result.",
        _LABEL + _DETAIL,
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


_REIMPORTS = {
    "switch-latest": _reuse_import(
        "Import functions from two modules into the same local name.",
        "Use the second function for a call after both imports.",
        "from .{secondary} import total as fee\nfrom .{primary} import total as fee\nreturn fee()", (3,),
    ),
    "switch-same-name": _reuse_import(
        "Import two functions with the same spelling without an alias.",
        "Show which local import supplies the bare call.",
        "from .{secondary} import total\nfrom .{primary} import total\nreturn total()", (3,), "total()",
    ),
    "switch-first": _reuse_import(
        "Change the module after computing the amount.",
        "Use the earlier import at the original call site.",
        "import shop.{primary} as unit\namount = unit.total()\nimport shop.{secondary} as unit\nreturn amount",
        (2,), "unit.total()",
    ),
    "switch-captured": _reuse_import(
        "Keep a copy of a function while replacing its original local name.",
        "Use the import in force at the copy.",
        "from .{primary} import total as price\nfee = price\nfrom .{secondary} import total as price\nreturn fee()",
        (2, 3),
    ),
    "switch-member": _reuse_import(
        "Select a function through a module name and then restore the first module.",
        "Keep the intervening import and the member capture.",
        "from . import {secondary} as unit\nfrom . import {primary} as unit\nfee = unit.total\n"
        "from . import {secondary} as unit\nreturn fee()", (3, 4),
    ),
    "switch-write": _reuse_import(
        "Write a member through one import before changing its local name.",
        "Invalidate a call through another alias of the modified module only.",
        "from . import calc, other\nfrom . import {secondary} as unit\nunit.total = other.total\n"
        "from . import {primary} as unit\nreturn calc.total()", (2,), "calc.total()",
    ),
    "switch-restore": _reuse_import(
        "Write to one module and use the same name for another one.",
        "Do not transfer a member change to the next module.",
        "from . import other\nfrom . import {secondary} as unit\nunit.total = other.total\n"
        "from . import {primary} as unit\nreturn unit.total()", (5,), "unit.total()",
    ),
    "switch-after": _reuse_import(
        "Rebind the imported module before changing one of its members.",
        "Check earlier aliases against the module modified by the later import.",
        "from . import calc, other\nfrom . import {primary} as unit\nfrom . import {secondary} as unit\n"
        "unit.total = other.total\nreturn calc.total()", (2,), "calc.total()",
    ),
}


_BRANCHES = {
    "branch-before": _reuse_import(
        "Conditionally change a local import after the call.",
        "Resolve the earlier call from the first import.",
        "from . import {primary} as unit\nvalue = unit.total()\nif flag: unit = None\nreturn value",
        (2,), "unit.total()", argument="flag",
    ),
    "branch-capture": _reuse_import(
        "Copy a member before a conditional change to its module name.",
        "Retain the original capture even if a later import is uncertain.",
        "from . import {primary} as unit\nfee = unit.total\nif flag: from . import {secondary} as unit\nreturn fee()",
        (2, 3), argument="flag",
    ),
    "branch-import": _reuse_import(
        "Import a module directly after a conditional alternative.",
        "Use the new direct import at the call.",
        "from . import {secondary} as unit\nif flag: unit = None\nfrom . import {primary} as unit\nreturn unit.total()",
        (4,), "unit.total()", argument="flag",
    ),
    "branch-reset": _reuse_import(
        "Set the module explicitly after a conditional import.",
        "Show the direct assignment and its source.",
        "from . import calc, other\nfrom . import {secondary} as unit\nif flag: unit = other\n"
        "unit = {primary}\nreturn unit.total()", (2, 5), "unit.total()", argument="flag",
    ),
    "branch-write": _reuse_import(
        "Change an attribute before a conditional assignment to the local module name.",
        "Remember the change when reading the original module through a second name.",
        "from . import calc, other\nfrom . import {secondary} as unit\nunit.total = other.total\n"
        "if flag: unit = calc\nreturn calc.total()", (2,), "calc.total()", argument="flag",
    ),
    "branch-copy": _reuse_import(
        "Copy a possible module through a chained assignment before changing its attribute.",
        "Exclude a call whose destination depends on a previous branch.",
        "from . import calc, other\nfrom . import {secondary} as unit\nif flag: unit = other\n"
        "unit = copy = unit\ncopy.total = other.total\nreturn calc.total()", (2,), "calc.total()", argument="flag",
    ),
    "branch-temp": _reuse_import(
        "Change a module name through a temporary import in one branch.",
        "Carry the imported module through the possible assignment and subsequent write.",
        "from . import calc, other\nfrom . import other as unit\nif flag:\n    from . import {secondary} as temp\n"
        "    unit = temp\nunit.total = other.total\nreturn calc.total()", (2,), "calc.total()", argument="flag",
    ),
    "branch-iteration": _reuse_import(
        "Use a module attribute as an iteration target after a conditional import.",
        "Check each possible receiver before including another call to that member.",
        "from . import calc, other\nfrom . import {secondary} as unit\nif flag: unit = other\n"
        "seen = [0 for unit.total in (other.total,)]\nreturn calc.total()", (2,), "calc.total()", argument="flag",
    ),
}


_SUITES = {
    "core": _SCENARIOS, "regressions": _REGRESSIONS, "aliases": _ALIASES,
    "labels": _LABELS, "exports": _EXPORTS, "lifetime": _LIFETIME, "locals": _LOCALS,
    "spacing": _SPACING, "chains": _CHAINS, "imports": _IMPORTS, "returns": _RETURNS,
    "facades": _FACADES, "reimports": _REIMPORTS, "branches": _BRANCHES,
}
SUITE_NAMES = (*_SUITES, "all")


def scenarios_for(name: str) -> dict[str, Scenario]:
    if name == "all":
        scenarios = {}
        for suite in _SUITES.values():
            if scenarios.keys() & suite.keys():
                raise ValueError("Identificador repetido entre conjuntos Purple Team.")
            scenarios.update(suite)
        return scenarios
    if name not in _SUITES:
        raise ValueError("Conjunto Purple Team desconhecido.")
    return _SUITES[name]


def select_scenarios(suite, requested):
    """Validate the full selection before measuring. The catalog fixes the order and the input hash."""
    cases = scenarios_for(suite)
    if requested is None:
        return cases
    names = [requested] if isinstance(requested, str) else list(requested)
    if not names or any(not isinstance(name, str) or name not in cases for name in names):
        raise ValueError(f"Cenário desconhecido. Consulte purple-team --suite {suite} --list.")
    selected = set(names)
    if len(selected) != len(names):
        raise ValueError("Cenário repetido. Use cada ID uma única vez com --scenario.")
    return {name: case for name, case in cases.items() if name in selected}
