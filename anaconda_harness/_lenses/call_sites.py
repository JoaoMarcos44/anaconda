"""Shared call-site evidence and cached checks for code-defined rules."""
from __future__ import annotations

import re

from .catalog import Lens
from .patterns import _IF_SIMPLE
from .scopes import _Context, _at_top, _output, _reassigns, _returns
from .syntax import _WORDS, _logic, _parameters, _without_texts

_SLICE_SHORT = (  # a prefix/suffix of at most 4 characters of the parameter @p@
    r"@p@\[\s*(?:0\s*)?:\s*[1-4]\s*\]|@p@\[\s*-[1-4]\s*:\s*\]",
    r"@p@\.(?:slice|substring|substr)\(\s*0\s*,\s*[1-4]\s*\)|@p@\.slice\(\s*-[1-4]\s*\)",
    r"&?@p@\[\s*(?:0\s*)?\.\.\s*[1-4]\s*\]",
)


def _masks_value(context: _Context, name: str) -> bool:
    """K12: a same-file helper whose every return is a literal, a <=4-character slice of its first parameter joined
    with literals, or a conditional of those: its result never carries the secret."""
    if context.index is None or context.path not in context.index.files:
        return False
    definitions = [(a, b) for n, a, b in context.index.functions(context.path) if n == name]
    if len(definitions) != 1:
        return False
    start_index, end = definitions[0]
    code = context.code
    params = _parameters(context.language, code, start_index, name)
    returns = _returns(context.language, code[start_index:end + 1])
    if not params or not returns or any(_reassigns(l, params[0]) for l in code[start_index + 1:end + 1]):
        return False
    line_slice = re.compile("|".join(f.replace("@p@", re.escape(params[0])) for f in _SLICE_SHORT))

    def term(t: str) -> bool:
        t = t.strip()
        return bool(re.fullmatch(r"\"[^\"\n]*\"|'[^'\n]*'|\x60[^\x60$\n]*\x60", t) or line_slice.fullmatch(t))

    def value(e: str) -> bool:
        e = e.strip().rstrip(";").strip()
        cond = (re.fullmatch(r"(?P<a>.+?)\s+if\s+[^\n]+?\s+else\s+(?P<b>.+)", e)
                or re.fullmatch(r"[^?\n]+\?(?P<a>[^:\n]+):(?P<b>.+)", e))
        if cond:
            return value(cond.group("a")) and value(cond.group("b"))
        return all(term(t) for t in e.split("+"))
    return all(value(e) for _, e, _ in returns)


def _without_masks(context: _Context, logic: str) -> str | None:
    """The line with every call `h(x)` to a body-proved masking helper blanked, or None if there is none."""
    swapped, output = False, logic
    for m in reversed(list(re.finditer(r"(?<![\w$.])(?P<f>[A-Za-z_]\w*)\(\s*&?[\w.]{1,80}\s*\)", logic))):
        if _cached_mask_check(context, m.group("f")):  # cycle 7b budget: indexed, memoized K12 lookup
            output, swapped = output[:m.start()] + " " * (m.end() - m.start()) + output[m.end():], True
    return output if swapped else None


_R7B_TARGET = re.compile(r"^\s*(?:(?:let|const|var|val|auto)\s+)?(?:mut\s+)?(?P<lhs>[A-Za-z_]\w*(?:\s*,\s*(?:mut\s+)?"
                       r"[A-Za-z_]\w*)*)\s*(?::\s*[^=\n]{1,80}?)?\s*(?::=|=)(?![=>])")
_R7B_DESTRUCTURES = re.compile(r"^\s*(?:const|let|var)\s*[\[{](?P<lhs>[^\]}=\n]*)[\]}]\s*(?::[^=\n]{1,80})?=(?![=>])")


def _r7b_logical(index, path: str):
    key = ("recall7b_logicas", path)
    if key not in index._summaries:
        lines = index.files[path][1]
        index.spend(len(lines) // 8 + 1)
        index._summaries[key] = [_logic(lines, i) for i in range(len(lines))]
    return index._summaries[key]


def _r7b_starts(context: _Context):
    """Indexes of the lines to judge: every physical line (each class matches its call on the physical line and reads
    the call's logical statement from there; statements inside a callback argument are not continuation lines)."""
    return range(len(context.code))


def _r7b_targets(line: str) -> list[str]:
    """Names bound by an assignment or destructuring on the line."""
    m = _R7B_DESTRUCTURES.match(line) or _R7B_TARGET.match(line)
    if not m:
        return []
    return [n for n in re.findall(r"[A-Za-z_$][\w$]*", m.group("lhs")) if n not in _WORDS]


def _r7b_typeof_guarded(context: _Context, name: str, start_index: int, i: int) -> bool:
    """A top-level `if (typeof x !== "string") <exit>` / `if not isinstance(x, str): <exit>` before line i."""
    lines = [k for k in range(start_index + 1, i) if "typeof" in context.code[k] or "isinstance" in context.code[k]]
    if not lines:  # literal precheck: no per-name pattern is compiled for functions without such a test
        return False
    n = re.escape(name)
    test = re.compile(r"\btypeof\s+" + n + r"\s*!==?\s*[\"']string[\"']|\bnot\s+isinstance\(\s*" + n + r"\s*,\s*str\s*\)")
    return any(_IF_SIMPLE.match(context.code[k]) and test.search(context.code[k]) and _output(context, k)
               and _at_top(context, k, i) for k in lines)


def _r7b_scope(context: _Context, i: int) -> tuple[int, int, bool]:
    """`_scope` through a per-context line -> innermost scope table built once (same choice as `_key`: the
    smallest (span, start, end) enclosing the line), so many lookups per file stay linear."""
    table = getattr(context, "_r7b_owners", None)
    if table is None:
        context._key("funcao", 0)  # fills context._functions exactly as `_scope` would
        scopes = context._functions or []
        table = [None] * len(context.code)
        if context.index is not None:
            context.index.spend(len(table) // 8 + sum(end - start_index + 1 for start_index, end in scopes) // 32 + 1)
        for start_index, end in sorted(scopes, key=lambda e: (e[1] - e[0], e[0], e[1]), reverse=True):
            for k in range(max(start_index, 0), min(end, len(table) - 1) + 1):
                table[k] = (start_index, end)
        context._r7b_owners = table
    owner = table[i] if 0 <= i < len(table) else None
    uncertain = getattr(context.code, "uncertain", frozenset())
    if owner is not None and not any(owner[0] <= k <= owner[1] for k in uncertain):
        return owner[0], owner[1], True
    return 0, len(context.lines) - 1, False


class _SingleFunctionIndex:
    """View of the index whose function list for one file is a single definition (K12 lookups by name)."""

    def __init__(self, index, path: str, definition: tuple[str, int, int]):
        self.files, self._index, self._path, self._definition = index.files, index, path, definition

    def functions(self, path: str):
        return [self._definition] if path == self._path else self._index.functions(path)

    def __getattr__(self, name):
        return getattr(self._index, name)


def _cached_mask_check(context: _Context, name: str) -> bool:
    """`_masks_value` (K12) memoized per (file, helper name), with the definitions looked up in a per-file name index
    built once and charged: the shared body then sees only that helper's definition (same result, linear cost)."""
    index = context.index
    if index is None or context.path not in index.files:
        return False
    memo = ("k12", context.path, name)
    if memo not in index._summaries:
        key = ("k12_definicoes", context.path)
        if key not in index._summaries:
            definitions: dict[str, list] = {}
            for d in index.functions(context.path):
                definitions.setdefault(d[0], []).append(d)
            index.spend(len(index.functions(context.path)) // 8 + 1)
            index._summaries[key] = definitions
        sequence = index._summaries[key].get(name, [])
        if len(sequence) != 1:
            index._summaries[memo] = False
        else:
            _, start_index, end = sequence[0]
            index.spend((end - start_index) // 8 + 1)
            context_view = _Context(context.language, context.lines, context.logical, context.text, context.lens,
                              _SingleFunctionIndex(index, context.path, sequence[0]), context.code, context.path)
            index._summaries[memo] = _masks_value(context_view, name)
    return index._summaries[memo]


# One candidate line judged by a code-defined 7b class: a few anchored regexes plus memoized/indexed lookups (the
# per-function and per-file walks are charged separately, by the lines they visit).
LINE_COST_7B = 5


def _r7b_function(index, path: str, i: int) -> tuple[str, int, int] | None:
    """Innermost named function enclosing line i (per-file line index built once, charged by the span walked)."""
    key = ("recall7b_donos", path)
    if key not in index._summaries:
        functions = sorted(index.functions(path), key=lambda f: (f[1], -f[2]))
        owner = [-1] * len(index.code(path))
        index.spend(len(owner) // 8 + sum(end - start_index + 1 for _, start_index, end in functions) // 32 + 1)
        for n, (_, start_index, end) in enumerate(functions):  # later (inner) definitions overwrite outer ones
            for k in range(start_index, min(end, len(owner) - 1) + 1):
                owner[k] = n
        index._summaries[key] = (functions, owner)
    functions, owner = index._summaries[key]
    return functions[owner[i]] if 0 <= i < len(owner) and owner[i] >= 0 else None


def _r7b_calls(index, language: str) -> dict[str, list[tuple[str, int]]]:
    """Call sites `name(` of every analysed file of the language (built once; 1/8 unit per line)."""
    key = ("recall7b_chamadas", language)
    if key not in index._summaries:
        mapping: dict[str, list[tuple[str, int]]] = {}
        for c, (lang, _) in index.files.items():
            if lang != language:
                continue
            code = index.code(c)
            index.spend(len(code) // 8 + 1)
            for j, line in enumerate(code):
                for m in re.finditer(r"(?<![\w$])([A-Za-z_$][\w$]*)\s*\(", _without_texts(line)):
                    sequence = mapping.setdefault(m.group(1), [])
                    if not sequence or sequence[-1] != (c, j):
                        sequence.append((c, j))
        index._summaries[key] = mapping
    return index._summaries[key]


def _r7b_context(index, lens_: Lens, path: str) -> _Context:
    """One memoized per-file context for scans that judge lines of other files."""
    key = ("recall7b_contexto", lens_.id, path)
    if key not in index._summaries:
        lang, lines = index.files[path]
        index.spend(len(lines) // 8 + 1)
        index._summaries[key] = _Context(lang, lines, _r7b_logical(index, path), "\n".join(lines), lens_,
                                           index, index.code(path), path)
    return index._summaries[key]
