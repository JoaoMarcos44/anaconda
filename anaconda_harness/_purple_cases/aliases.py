"""Copies, imports and later changes within Python functions."""
from __future__ import annotations

from . import CALLER, Scenario, _IMPORT, _LOCAL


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


_HEADERS = {
    "header-import": _reuse_import(
        "Replace a function import inside the block chosen by that function.",
        "Resolve the condition against the import visible before entering the block.",
        "from .{primary} import total as fee\nif fee():\n    from .{secondary} import total as fee", (2,),
    ),
    "header-delete": _reuse_import(
        "Delete a module member in a branch that already called it.",
        "Preserve the call made before the possible deletion.",
        "from . import {primary} as rates\nif rates.total(): del rates.total", (2,), "rates.total()",
    ),
    "header-match": _reuse_import(
        "Change a copied module name after evaluating a match subject.",
        "Keep the earlier call with the import and copy that supplied the subject.",
        "from . import {primary} as rates\nunit = rates\nmatch unit.total():\n    case _: unit = None",
        (2, 3), "unit.total()",
    ),
    "header-iterable": _reuse_import(
        "Replace a member in a loop whose iterable is built from its result.",
        "Distinguish constructing a tuple once from evaluating the loop body repeatedly.",
        "from . import {primary} as rates\nfor amount in (rates.total(),):\n    rates.total = None",
        (2,), "rates.total()",
    ),
    "header-manager": _reuse_import(
        "Rebind a function name in the body of a context manager.",
        "Use the import in effect when evaluating the context expression.",
        "from .{primary} import total as fee\nfrom contextlib import nullcontext\n"
        "with nullcontext(fee()) as amount:\n    fee = None", (2,),
    ),
    "header-earlier": _reuse_import(
        "Write through a second module name before evaluating the condition.",
        "Honor the earlier write while delaying the change in the branch itself.",
        "from . import calc as rates, other as spare\nfrom . import {secondary} as unit\n"
        "unit.total = spare.total\nif rates.total(): rates.total = None", (2,), "rates.total()",
    ),
    "header-managers": _reuse_import(
        "Bind a member in one context manager before another calls it.",
        "Apply earlier context bindings in order and delay changes from the body.",
        "from . import calc as rates, other as spare\nfrom . import {secondary} as unit\n"
        "from contextlib import nullcontext as hold\n"
        "with hold(spare.total) as unit.total, hold(rates.total()) as amount:\n    del rates.total",
        (2,), "rates.total()",
    ),
}
