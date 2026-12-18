"""Shared line spans and bounded evidence for optional syntax trees."""
from __future__ import annotations

import re
from bisect import bisect_right


def _line_starts(source):
    # Tree-sitter byte offsets and these starts both index the original UTF-8 blob.
    return [0, *(match.end() for match in re.finditer(rb"\r\n|[\r\n]", source))]


def _lines_for_node(node, starts):
    return range(bisect_right(starts, node.start_byte), bisect_right(starts, node.end_byte - 1) + 1)


def _isolated_node_lines(source, node, starts, *, first=None, trailing=("comment", ";")):
    first = node if first is None else first
    lines = range(bisect_right(starts, first.start_byte), bisect_right(starts, node.end_byte - 1) + 1)
    after_line = starts[lines[-1]] if lines[-1] < len(starts) else len(source)
    if source[starts[lines[0] - 1]:first.start_byte].strip():
        return ()

    end, sibling = node.end_byte, node.next_sibling
    while sibling is not None and sibling.start_byte < after_line:
        if (sibling.type not in trailing or sibling.end_byte > after_line
                or source[end:sibling.start_byte].strip()):
            return ()
        end, sibling = sibling.end_byte, sibling.next_sibling
    return () if source[end:after_line].strip() else lines


def _line(node, starts):
    return bisect_right(starts, node.start_byte)


_STATEMENT_PARENTS = {"statement_block", "block", "statement_list", "match_arm", "expression_case", "default_case",
                      "type_case", "communication_case", "switch_case", "switch_default"}


def _statement_of(node, body):
    """Smallest enclosing statement: the unit sent whole when it writes a field the target reads."""
    while node.parent is not None and node.parent != body and node.parent.type not in _STATEMENT_PARENTS:
        node = node.parent
    return node


def _signature_lines(function, starts):
    return set(range(_line(function, starts), _line(function.child_by_field_name("body"), starts) + 1))


def _write_lines(function, units, starts):
    """Signature, each writing unit and the opening line of every construct enclosing it."""
    body, lines = function.child_by_field_name("body"), _signature_lines(function, starts)
    for unit in units:
        lines.update(_lines_for_node(unit, starts))
        node = unit.parent
        while node is not None and node != body:
            if node.type != "statement_list":
                lines.add(_line(node, starts))
            node = node.parent
    return lines


def _partial_seeds(function, lines, starts):
    """Subtrees fully shown by a partial function: only their names join the closure."""
    return [(part, False) for part in _covered(function, lines, starts, ())]


def _named_nodes(node, *, skip_children_of=None):
    pending = [node]
    while pending:
        child = pending.pop()
        yield child
        if child.type != skip_children_of:
            pending.extend(child.named_children)


def _closure(seeds, references, definitions, skip=()):
    """Expand seeds with same-file definitions; only nodes allowed to call pull in functions."""
    seen, included, pending = {node.id for node, _ in seeds} | set(skip), [], list(seeds)
    while pending:
        node, calls = pending.pop()
        for name in references(node):
            for dependency, function in definitions.get(name, ()):
                if dependency.id in seen or (function and not calls):
                    continue
                seen.add(dependency.id)
                included.append(dependency)
                pending.append((dependency, not function))
    return included


_MAX_FIELD_WRITERS = 6


def _bounded_writers(writers, read):
    """Methods writing a field the target reads, unless the type has too many writers to stay cheap."""
    writers = [(node, fields) for node, fields in writers if fields]
    if len(writers) > _MAX_FIELD_WRITERS:
        return []
    return [node for node, fields in writers if fields & read]


_MAX_HOMONYMS = 3
_MUTATING_METHODS = {
    b"push", b"pop", b"insert", b"remove", b"clear", b"append", b"extend", b"truncate", b"retain", b"drain",
    b"dedup", b"swap", b"sort", b"sort_by", b"sort_by_key", b"sort_unstable", b"reverse", b"push_back",
    b"push_front", b"pop_back", b"pop_front", b"entry", b"get_mut", b"iter_mut", b"swap_remove", b"resize",
    b"fill", b"set", b"delete", b"add", b"shift", b"unshift", b"splice", b"copyWithin",
}

_KINDS = ("tipo", "constante", "chamada", "referência")
_CONSTANT = re.compile(rb"[A-Z][A-Z0-9_]+\Z")
_SKIPPED = {".go": {"import_declaration", "package_clause"}, ".rs": {"use_declaration"}}


def _covered(node, rows, starts, skipped):
    """Largest subtrees whose lines are all selected, outside import declarations."""
    for child in node.named_children:
        if child.type in skipped:
            continue
        span = set(_lines_for_node(child, starts))
        if span <= rows:
            yield child
        elif span & rows:
            yield from _covered(child, rows, starts, skipped)


def _is_called(node, call="call_expression"):
    return node.parent is not None and node.parent.type == call and node.parent.child_by_field_name("function") == node


def _value_kind(node):
    if _is_called(node):
        return "chamada"
    name = node.child_by_field_name("name") or node.child_by_field_name("field") or node.child_by_field_name("property")
    return "constante" if _CONSTANT.match((name or node).text) else "referência"


def _unresolved_entries(found):
    """Order by first use; one entry per name and origin with its strongest kind."""
    kinds, first = {}, {}
    for name, kind, origin, offset in found:
        key = (name, origin)
        if key not in kinds or _KINDS.index(kind) < _KINDS.index(kinds[key]):
            kinds[key] = kind
        first[key] = min(first.get(key, offset), offset)
    return [[name.decode("utf-8", "replace"), kinds[name, origin], origin.decode("utf-8", "replace")]
            for name, origin in sorted(kinds, key=first.get)]


def _typed_or_plain(plain, typed, symbol, members):
    """Explicit members, or a dotted `Type.member` no plain target matches, select a type header and those members."""
    if members:
        return typed(symbol, members) or plain(symbol)
    found = plain(symbol)
    owner, dot, member = symbol.partition(b".")
    if found or not dot or not owner or not member or b"." in member:
        return found
    return typed(owner, {member}) or found
