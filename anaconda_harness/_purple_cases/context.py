"""Line selection and cost for callers with intervening text."""
from __future__ import annotations

from . import CALLER, Scenario, _IMPORT, _QUESTION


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
