"""Evaluate the controls applicable to a matched statement."""
from __future__ import annotations

import re
from dataclasses import replace
from functools import lru_cache

from .call_sites import _without_masks
from .catalog import Neutralizer
from .client_options import _g3_credit
from .command_arguments import (
    _CALL_EXEC, _SHELL_DYNAMIC, _alias_not_shell, _call_argv_ok, _debug_redacted, _shell_text, _validated_argv,
)
from .constants import _EXPR_CONFIG, _LENSES_P4, _constant_literal, _definition_literal, _shadowed_until
from .containment import _rooted
from .data_formats import (
    _bincode_bounded, _lxml_safe, _ois_filtered, _ptv_narrow, _torch_safe, _unpickler_safe, _xxe_hardened,
    _yaml_schema_safe,
)
from .expressions import _credit_7b
from .helpers import _ga_api_safe, _gb_credit
from .host_checks import _origin_fixed
from .operands import (
    _argument_integer, _call_receiver, _declaration, _mutated_url, _qualifier, _receiver_handle, _reduce_roles,
    _stable_derivative, _with_receivers,
)
from .path_checks import _c8_derived_ok, _c8_line, _c8_origins_ok
from .patterns import _CALL_SQL
from .queries import (
    _constant_query, _raw_interpolation, _rhs_sql_safe, _without_functions_literals, _without_markers,
    _without_numeric,
)
from .redaction import _seg_credit
from .redirects import _redirects_validated
from .scopes import _Context, _reassigns, _scope
from .summaries import _control_ok, _verified_in_next
from .syntax import (
    _ASSIGNMENT, _blind, _call_end, _candidates, _end_grouping, _end_of_statement, _first_argument, _identifiers,
    _statement, _truncated_statement, _without_texts,
)
from .validators import _validated_shell
from .value_flow import (
    _LENSES_SPAN, _join_constant, _private, _protected, _trusted_arguments, _without_helpers,
    _without_trusted_values,
)


def _neutralized_statement(neutral, sinks, context: _Context, i: int) -> bool:
    """P1a: a sink matched on a continuation line (`+ "..."`, `.call(`, a literal continuing a concatenation) is
    judged as its whole logical statement, from the statement's first line."""
    line = context.lines[i].lstrip()
    if i == 0 or not line.startswith(("+", ".", "||", "%", '"', "'", "`", 'f"', "f'")):
        return _neutralized(neutral, sinks, context, i)
    start = next((k for k in range(max(0, i - 10), i) if _end_of_statement(context.lines, k) >= i
                   and not context.lines[k].lstrip().startswith(("+", ".", "||", "%", '"', "'", "`", 'f"', "f'"))),
                  None)
    if start is None:
        return _neutralized(neutral, sinks, context, i)
    if _truncated_statement(context.lines, start):
        return False  # R-a
    context_view = context.instructions()
    return _neutralized(neutral, sinks, context_view, start)


def _linked(n: Neutralizer, context: _Context, i: int, start: int) -> bool:
    logic = context.logical[i][0]
    if n.link == "nenhum":
        argument = _first_argument(logic[start:])
        # C7-2: a name left in the argument counts only when proven a literal constant (any case)
        return (n.clear is not None and n.clear.search(argument) is not None and argument.strip() != ""
                and all(context.lens is not None and context.lens.id != "segredos"
                        and (_constant_literal(context, x) or (context.lens.id in _LENSES_P4
                                                                 and _definition_literal(context, x, _EXPR_CONFIG) is not None))
                        and not _shadowed_until(context, x, i)  # P4: or bound only from env/config reads
                        for x in _identifiers(argument, n.clear, True)))
    text = _reduce_roles(context, _declaration(context, i))
    target, args = _candidates(text, n.clear)
    args = _with_receivers(context, text, n.clear, args)

    def direct(value: str) -> bool:
        return (all(_control_ok(context, c, value, n.scope, i) for c in n.controls)
                and not (n.vetoes is not None and context.search(n.vetoes, value, n.scope, i)))

    def passes(value: str) -> bool:
        if direct(value) and not _mutated_url(context, value, i):
            return True
        derived, origins = context.aliases(value, i)
        if any(direct(y) for y in derived if _stable_derivative(context, y, value, i)
               and _c8_derived_ok(context, n, y, i)) \
                or bool(origins and all(direct(o) for o in origins) and _c8_origins_ok(context, value, i)):
            return True
        # each argument may carry its own proof: a JSON control above, or a code-level guard/allowlist of its own
        return n.link == "todos" and context.lens is not None and context.index is not None \
            and _protected(context, value, i)

    return bool(target and passes(target)) or bool(args and all(passes(v) for v in args))


# Cycle 9 (x2): a basename value may still be ".." (the parent directory). On a delete / write / move sink, the
# lenses.json controls crediting an unchecked basename binding (TS `path.basename`, Java `FilenameUtils.getName` /
# `getFileName().toString()`, Go `filepath.Base`) are dropped; a basename behind a ".." exclusion is still credited
# by the cycle-8 kinds (`_gb_variable`, `_c8_name`). Read sinks keep the old credit (kept control probes).
_SINK_DESTRUCTIVE = re.compile(
    r"(?:\b(?:rmSync|rm|unlink|unlinkSync|rmdir|rmdirSync|writeFile|writeFileSync|appendFile|appendFileSync|"
    r"createWriteStream|rename|renameSync|copyFile|copyFileSync|rmtree|remove|removedirs|write_text|write_bytes|"
    r"RemoveAll|Remove|WriteFile|OpenFile|Rename|deleteRecursively|deleteIfExists|delete|forceDelete|"
    r"deleteDirectory|writeString|newOutputStream|remove_dir_all|remove_file)\s*\(|\bos\.(?:replace|Create)\s*\("
    r"|\bFiles\.(?:write|move|copy)\s*\(|\bnew\s+(?:FileOutputStream|FileWriter|PrintWriter)\s*\("
    r"|\b(?:fs::write|File::create)\s*\()")
_BASENAME_IN_CONTROL = (
    "path\\.basename\\(|", "|(?:\\b@v@\\s*=\\s*path\\.basename\\()",
    "\\b@v@\\s*=\\s*(?:FilenameUtils\\.getName\\(|[^;\\n]{0,120}\\.getFileName\\(\\)\\.toString\\(\\))|",
    "FilenameUtils\\.getName\\(|", "|[^;\\n]{0,120}\\.getFileName\\(\\)\\.toString\\(\\)",
    "|\\b@v@\\s*:?=\\s*filepath\\.Base\\(")


@lru_cache(maxsize=256)
def _without_basename(n: Neutralizer) -> Neutralizer:
    controls = []
    for c in n.controls:
        for snippet in _BASENAME_IN_CONTROL:
            c = c.replace(snippet, "")
        controls.append(c)
    return n if tuple(controls) == n.controls else replace(n, controls=tuple(controls))


def _neutralized(neutral, sinks, context: _Context, i: int) -> bool:
    line, logic = context.lines[i], context.logical[i][0]
    if context.lens is not None and context.lens.id == "injecao" and _validated_shell(context, i):
        return True  # C4/C5: every value spliced into the shell text is constant, unsigned or format-checked
    if context.lens is not None and context.lens.id in _LENSES_SPAN and _trusted_arguments(sinks, context, i):
        return True  # whole-argument: every argument of every sink call is built only from trusted parts
    if context.lens is not None and context.lens.id == "injecao" and _constant_query(sinks, context, i):
        return True  # C6/X1: the query text is a class/module-level literal constant
    if _SHELL_DYNAMIC.search(logic):
        return False
    shell = context.lens is not None and context.lens.id == "injecao" and _shell_text(context.language, logic)
    if context.lens is not None and context.lens.id == "caminho" and _SINK_DESTRUCTIVE.search(logic):
        neutral = tuple(_without_basename(n) for n in neutral)  # cycle 9 (x2)
    for n in neutral:
        if shell and n.link != "nenhum":
            continue
        m = n.sink.search(line) or n.sink.search(logic)
        if not m:
            continue
        if m.group(0).endswith("\x60") and context.lens is not None and context.lens.id == "injecao" and \
                _raw_interpolation(line[m.start():]):
            continue  # Prisma line scope: a raw fragment spliced into the tagged template is not parametrized
        if n.link is not None:
            start = m.start() if m.string is logic else max(0, logic.find(m.group(0)))
            if _linked(n, context, i, start):
                return True
            continue
        value = (m.groupdict().get("v") or "") if "v" in n.sink.groupindex else ""
        if "v" in n.sink.groupindex and not value:
            continue
        if not all(_control_ok(context, c, value, n.scope, i) for c in n.controls):
            continue
        if n.vetoes is not None and context.search(n.vetoes, value, n.scope, i):
            continue
        if n.deletes is not None and any(p.search(n.deletes.sub(" ", logic)) for p in sinks):
            continue
        return True
    return not shell and _via_helper(sinks, context, i)


_SERIALIZES_TS = re.compile(r"(?:JSON\.stringify|\bres\.(?:status\(\s*\d+\s*\)\.)?(?:json|send))\(\s*")
_KEY_SECRET = re.compile(r"(?i)pass(?:wd|word)?|pwd|senha|secret|segredo|api_?key|apikey|credential|credencial|token|"
                            r"private_?key|hash|salt|cvv|cvc|ssn|cpf|card_?number|cartao")


def _only_projections(context: _Context, i: int) -> bool:
    """M8a (K14b): line i is a secret-named field of a TS interface/type (the compound sink), and every whole-value
    serialization in the file (`JSON.stringify(x)`, `res.json(x)`, `res.send(x)`, `{...x}` inside them) serializes
    a name bound once in its function from a projection helper. Inline literals without spread are left to the
    ordinary sinks."""
    if not re.match(r"\s*(?:readonly\s+)?[\w$]+\??\s*:", context.code[i]) or not _in_type_ts(context.code, i):
        return False
    found = False
    for j, line in enumerate(context.code):
        for m in _SERIALIZES_TS.finditer(line):
            found = True
            rest = line[m.end():]
            if rest.startswith("{"):
                body = rest[:_end_grouping(_blind(rest))]
                names = re.findall(r"\.\.\.\s*([A-Za-z_$][\w$]*)", body)
                if "..." in body and len(names) != body.count("..."):
                    return False
            else:
                n = re.match(r"([A-Za-z_$][\w$]*)\s*[),]", rest)
                if not n:
                    return False
                names = [n.group(1)]
            if not all(_from_projection(context, name, j) for name in names):
                return False
    return found


def _in_type_ts(code: list[str], i: int) -> bool:
    """Line i is a member of a TS `interface X {` / `type X = {` declaration."""
    level = 0
    for k in range(i - 1, max(-1, i - 200), -1):
        stripped = _without_texts(code[k])
        level += stripped.count("}") - stripped.count("{")
        if level < 0:
            return re.match(r"\s*(?:export\s+)?(?:declare\s+)?(?:interface\s+[\w$]+[^{]*|type\s+[\w$]+\s*(?:<[^>]*>)?\s*=\s*)\{",
                            code[k]) is not None
    return False


def _from_projection(context: _Context, name: str, j: int) -> bool:
    """`name` is bound exactly once in its function, before line j, by `const nome = [await] f(..)` where f is a
    same-file non-exported function of an ES module whose every return is an object literal with no spread and no
    secret-named key or value."""
    start_index, end, own = _scope(context, j)
    if not own or context.index is None:
        return False
    code = context.code
    bindings = [k for k in range(start_index, end + 1) if _reassigns(code[k], name)]
    if len(bindings) != 1 or bindings[0] >= j:
        return False
    m = re.match(r"\s*const\s+" + re.escape(name) + r"\s*(?::[^=\n]{1,60})?=\s*(?:await\s+)?(?P<f>[A-Za-z_$][\w$]*)\(",
                 code[bindings[0]])
    if not m:
        return False
    f = m.group("f")
    defs = [(a, b) for n, a, b in context.index.functions(context.path) if n == f]
    if len(defs) != 1 or not _private(context, f, defs[0][0]):
        return False
    a, b = defs[0]
    text = "\n".join(context.lines[a:b + 1])
    blind = _blind(text)
    opens = blind.find("(", blind.find(f))
    if opens < 0:
        return False
    body = text[opens + _call_end(blind[opens:]):]
    returns = list(re.finditer(r"\breturn\b", _blind(body)))
    objects = list(re.finditer(r"\breturn\s*\{(?P<o>[^{}]*)\}\s*;?", body))
    if not returns or len(objects) != len(returns):
        return False
    for o in objects:
        content = o.group("o")
        if "..." in content or _KEY_SECRET.search(content):
            return False
        keys = [x.split(":")[0].strip() for x in content.split(",") if x.strip()]
        if any(not re.fullmatch(r"[\w$]+", c) for c in keys):
            return False
    return True


def _via_helper(sinks, context: _Context, i: int) -> bool:
    """Sink data checked through a local helper, a dominating early-exit guard, an allowlist or composed SQL."""
    if context.index is None or context.lens is None:
        return False
    if _verified_in_next(context, i):
        return True
    if context.lens.id == "caminho" and _c8_line(sinks, context, i):  # cycle 8 (caminho)
        return True
    if _ga_api_safe(context, sinks, i):
        return True  # G-C (cycle 8): framework API confining the name to a trusted directory
    if _gb_credit(context, sinks, i):
        return True  # cycle 8b: safe path idioms, joined-callback duplicates, inline helpers
    if context.lens.id == "injecao" and context.language == "typescript":
        if _validated_argv(context, i):
            return True
        alias = _CALL_EXEC.match(context.code[i])
        if alias and _alias_not_shell(context.code, alias.group("f")):
            return _call_argv_ok(context, i)  # an exec alias call: only a validated argv clears it
    if context.lens.id == "ssrf_xxe_redirect" and _origin_fixed(sinks, context, i):
        return True
    if context.lens.id == "ssrf_xxe_redirect" and _redirects_validated(sinks, context, i):  # P9 (cycle 8)
        return True
    if context.lens.id == "ssrf_xxe_redirect" and _xxe_hardened(context, i):  # C2/E1 (cycle 8)
        return True
    if context.lens.id == "ssrf_xxe_redirect" and _lxml_safe(sinks, context, i):  # C3 (cycle 8)
        return True
    if context.lens.id == "ssrf_xxe_redirect" and _g3_credit(sinks, context, i):  # G3 C1/C8/C4/C5/C9/C7 (cycle 8)
        return True
    if context.lens.id == "desserializacao" and _ois_filtered(context, i):  # D4 (cycle 8)
        return True
    if context.lens.id == "desserializacao" and _ptv_narrow(context, i):  # D5 (cycle 8)
        return True
    if context.lens.id == "desserializacao" and _unpickler_safe(sinks, context, i):  # D2 (cycle 8)
        return True
    if context.lens.id == "desserializacao" and _torch_safe(sinks, context, i):  # D3 (cycle 8)
        return True
    if context.lens.id == "desserializacao" and _yaml_schema_safe(sinks, context, i):  # D9 (cycle 8)
        return True
    if context.lens.id == "desserializacao" and _bincode_bounded(sinks, context, i):  # D10 (cycle 8)
        return True
    if context.lens.id == "segredos" and context.language == "rust" and _debug_redacted(context, i):
        return True
    if context.lens.id == "segredos" and context.language == "typescript" and _only_projections(context, i):
        return True
    if context.lens.id == "segredos":
        unmasked = _without_masks(context, context.logical[i][0])
        if unmasked is not None and not any(p.search(unmasked) for p in sinks):
            return True
    if context.lens.id == "segredos" and _seg_credit(sinks, context, i):  # C8: S2c, S3, S7, S8, X2
        return True
    if _credit_7b(sinks, context, i):  # cycle 7b recall-sink credits (see that block)
        return True
    declaration = _declaration(context, i)
    markers = context.lens.id == "injecao" and _without_markers(context, declaration) != declaration
    if markers:  # C3: before arrow-callback parameters are blanked (`(_, i) => ..`)
        declaration = _without_markers(context, declaration)
    logic = _reduce_roles(context, declaration)
    numeric = markers or (context.lens.id == "injecao" and _without_numeric(context, logic) != logic)
    if numeric:
        logic = _without_numeric(context, logic)
    if context.lens.id == "caminho" and context.language == "go":
        rooted = _rooted(context, logic)
        destination = _ASSIGNMENT.match(rooted)
        if rooted != logic and not _identifiers(rooted[destination.end():] if destination else rooted, None):
            return True
    if context.lens.id == "injecao":
        without_literals = _without_functions_literals(context, logic)
        if without_literals != logic:  # C1: calls of functions whose every result is a literal carry no data
            logic, numeric = without_literals, True
    if context.lens.id in _LENSES_SPAN:
        without_maps = _without_trusted_values(context, logic, i)
        if without_maps != logic:  # G-B/D/E: literal-map reads, principal ids and operator config carry no request data
            logic, numeric = without_maps, True
            remaining = _without_helpers(context, logic, i)[0]  # injection keeps receivers (C7-2 handle rule)
            if all(_protected(context, v, i) for v in _identifiers(remaining, None, context.lens.id == "injecao")):
                return True  # every other name of the statement is itself trusted
    text, removed = _without_helpers(context, logic, i)
    target, args = _candidates(text, None)
    args = _with_receivers(context, text, None, args)
    if removed and not args:
        return True
    datasets = [args]
    if context.lens.id in ("injecao", "desserializacao"):
        call = _CALL_SQL.search(text) if context.lens.id == "injecao" else None
        if call is None:
            findings = [m for m in (p.search(text) for p in sinks) if m]
            call = min(findings, key=lambda m: m.start()) if findings else None
        receiver = _call_receiver(text, call.start()) if call and context.lens.id == "injecao" else ""
        if receiver and not _receiver_handle(context, receiver) and not _qualifier(context, receiver) and not all(
                _protected(context, v, i) for v in (_identifiers(receiver, None, True) or [receiver])):
            call = None  # C7-2: the object the query runs on is not a proven handle: no credit from its argument
        if call is not None:
            first = _first_argument(text[call.start():])
            if context.lens.id == "injecao" and _join_constant(context, _argument_integer(text[call.start():]), i):
                return True
            data = _identifiers(first, None, True)
            if numeric and not data and context.lens.id == "injecao" and first.strip():
                return True  # the query text is literals and integer conversions only
            datasets.append(data)
    for collection in datasets:
        if collection and all(_protected(context, v, i) for v in collection):
            return True
    if context.lens.id == "injecao" and target:
        # P1a: the sink is the builder's own assignment (judged as a whole statement): same proof as one write
        # (the whole statement: its continuation lines are part of the value, never just the matched line)
        integer = _without_functions_literals(context, _reduce_roles(context, _without_markers(
            context, _statement(context.lines, i))))
        m = _ASSIGNMENT.match(integer)
        if m and m.group("t") == target and not _truncated_statement(context.lines, i) \
                and _rhs_sql_safe(context, target, i, integer[m.end():], 1, i):
            return True
    return bool(target and _protected(context, target, i))
