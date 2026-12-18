"""Rust declaration lookup, implementation context and unresolved references."""
from __future__ import annotations

from bisect import bisect_right

from .common import (
    _CONSTANT, _MAX_HOMONYMS, _MUTATING_METHODS, _bounded_writers, _closure, _is_called, _isolated_node_lines,
    _line, _line_starts, _named_nodes, _partial_seeds, _statement_of, _typed_or_plain, _value_kind, _write_lines,
)

_RUST_ITEMS = {"function_item", "struct_item", "enum_item", "union_item", "type_item", "trait_item",
               "const_item", "static_item", "macro_definition"}
_RUST_MEMBERS = {"function_item", "const_item", "type_item"}
_RUST_ORDER_TRAITS = {b"Ord", b"PartialOrd", b"PartialEq", b"Eq", b"Hash"}
_RUST_ORDER_USES = {
    b"sort", b"sort_by", b"sort_by_key", b"sort_unstable", b"sort_unstable_by", b"sort_unstable_by_key",
    b"min", b"max", b"min_by", b"max_by", b"min_by_key", b"max_by_key", b"cmp", b"partial_cmp", b"eq", b"ne",
    b"lt", b"le", b"gt", b"ge", b"clamp", b"BinaryHeap", b"BTreeMap", b"BTreeSet", b"HashMap", b"HashSet",
    b"Reverse", b"binary_search", b"binary_search_by", b"dedup", b"contains", b"contains_key", b"is_sorted",
}
_RUST_COMPARISONS = {b"<", b">", b"<=", b">=", b"==", b"!="}


def _rust_name(node):
    name = node.child_by_field_name("name")
    return None if name is None else name.text.removeprefix(b"r#")


def _rust_type_name(kind):
    if kind is not None and kind.type == "generic_type":
        kind = kind.child_by_field_name("type")
    if kind is not None and kind.type == "scoped_type_identifier":
        kind = kind.child_by_field_name("name")
    return kind.text if kind is not None and kind.type == "type_identifier" else None


def _rust_use_names(node):
    if node is None:
        return
    if node.type == "identifier":
        yield node.text
    elif node.type == "scoped_identifier":
        yield node.child_by_field_name("name").text
    elif node.type == "use_as_clause":
        yield node.child_by_field_name("alias").text
    elif node.type == "use_wildcard":
        yield b"*"
    elif node.type == "scoped_use_list":
        yield from _rust_use_names(node.child_by_field_name("list"))
    elif node.type == "use_list":
        for child in node.named_children:
            yield from _rust_use_names(child)


def _rust_definitions(root):
    definitions = {}
    for node in root.named_children:
        if node.type in _RUST_ITEMS and (name := _rust_name(node)):
            definitions.setdefault(name, []).append((node, node.type == "function_item"))
        elif node.type == "use_declaration":
            for name in set(_rust_use_names(node.child_by_field_name("argument"))):
                definitions.setdefault(name, []).append((node, False))
    return definitions


def _rust_references(node):
    if node.type == "use_declaration":
        return set()
    return {part.text.removeprefix(b"r#") for part in _named_nodes(node) if part.type in {"identifier", "type_identifier"}}


def _rust_first(node):
    first, previous = node, node.prev_named_sibling
    while previous is not None and previous.type in {"attribute_item", "line_comment", "block_comment"}:
        if previous.type == "attribute_item":
            first = previous
        previous = previous.prev_named_sibling
    return first


def _rust_item_lines(source, node, starts):
    return _isolated_node_lines(source, node, starts, first=_rust_first(node),
                                trailing=("line_comment", "block_comment", ";", ","))


def _rust_impl_shell(source, impl, starts):
    body = impl.child_by_field_name("body")
    if not _rust_item_lines(source, impl, starts):
        return ()
    opening, closing = bisect_right(starts, body.start_byte), bisect_right(starts, body.end_byte - 1)
    line_end = starts[opening] if opening < len(starts) else len(source)
    if (opening == closing or source[body.start_byte + 1:line_end].strip()
            or source[starts[closing - 1]:body.end_byte - 1].strip()):
        return ()
    return tuple(range(bisect_right(starts, _rust_first(impl).start_byte), opening + 1))


def _rust_impls(root, owner):
    return [node for node in root.named_children if node.type == "impl_item"
            and node.child_by_field_name("body") is not None
            and _rust_type_name(node.child_by_field_name("type")) == owner]


def _rust_member_names(node, owner):
    for part in _named_nodes(node):
        if part.type == "field_expression" and part.child_by_field_name("value").type == "self":
            yield part.child_by_field_name("field").text
        elif part.type == "scoped_identifier" and (path := part.child_by_field_name("path")) is not None \
                and path.text in {b"Self", owner}:
            yield part.child_by_field_name("name").text.removeprefix(b"r#")


_RUST_ASSIGNMENTS = {"assignment_expression", "compound_assignment_expr"}


def _rust_self_field(expression):
    while expression is not None:
        if expression.type == "field_expression":
            value = expression.child_by_field_name("value")
            if value.type == "self":
                return expression.child_by_field_name("field").text
            expression = value
        elif expression.type in {"index_expression", "parenthesized_expression", "reference_expression"}:
            expression = expression.named_children[0] if expression.named_children else None
        else:
            return None
    return None


def _rust_part_write(part):
    if part.type in _RUST_ASSIGNMENTS:
        return _rust_self_field(part.child_by_field_name("left"))
    if part.type == "call_expression" and (function := part.child_by_field_name("function")).type == \
            "field_expression" and function.child_by_field_name("field").text in _MUTATING_METHODS:
        return _rust_self_field(function.child_by_field_name("value"))
    return None


def _rust_written_fields(node):
    return {_rust_part_write(part) for part in _named_nodes(node)} - {None}


def _rust_write_units(member, fields):
    body = member.child_by_field_name("body")
    return [_statement_of(part, body) for part in _named_nodes(body) if _rust_part_write(part) in fields]


def _rust_initializer_field(field):
    if field.type == "field_initializer":
        return field.child_by_field_name("field").text
    return field.named_children[0].text if field.type == "shorthand_field_initializer" else None


def _rust_constructor_units(member, owner, fields):
    """Initializers of read fields in owner literals, plus self-field writes."""
    units = _rust_write_units(member, fields)
    for part in _named_nodes(member.child_by_field_name("body")):
        if part.type == "struct_expression" and _rust_type_name(part.child_by_field_name("name")) in {owner, b"Self"}:
            units += [field for field in part.child_by_field_name("body").named_children
                      if _rust_initializer_field(field) in fields]
    return units


def _rust_read_fields(target):
    return {part.child_by_field_name("field").text for part in _named_nodes(target)
            if part.type == "field_expression" and part.child_by_field_name("value").type == "self"}


def _rust_initialized_fields(node, owner):
    """Fields set by struct literals of the owner type built inside the node."""
    for part in _named_nodes(node):
        if part.type == "struct_expression" and _rust_type_name(part.child_by_field_name("name")) in {owner, b"Self"}:
            for field in part.child_by_field_name("body").named_children:
                if field.type == "field_initializer":
                    yield field.child_by_field_name("field").text
                elif field.type == "shorthand_field_initializer":
                    yield field.named_children[0].text


def _rust_constructors(members, target, owner):
    """Associated functions without a receiver that initialize a field the target reads."""
    read = _rust_read_fields(target)
    return [(container, member) for container, member in members
            if member.type == "function_item" and member != target
            and not any(parameter.type == "self_parameter"
                        for parameter in member.child_by_field_name("parameters").named_children)
            and read & set(_rust_initialized_fields(member, owner))]


def _rust_field_writers(members, target):
    read = _rust_read_fields(target)
    candidates = [(container, member) for container, member in members
                  if member.type == "function_item" and member != target]
    writers = {member.id for member in _bounded_writers([(member, _rust_written_fields(member))
                                                          for _, member in candidates], read)}
    return [(container, member) for container, member in candidates if member.id in writers]


def _rust_orders(nodes):
    for node in nodes:
        for part in _named_nodes(node):
            if part.type in {"identifier", "field_identifier", "type_identifier"} and part.text in _RUST_ORDER_USES:
                return True
            if part.type == "binary_expression" and part.child_by_field_name("operator").text in _RUST_COMPARISONS:
                return True
    return False


def _rust_order_impls(root, nodes, owners):
    if not _rust_orders(nodes):
        return []
    local = set(owners) | {_rust_name(node) for node in nodes
                           if node.type in {"struct_item", "enum_item", "union_item", "type_item"}}
    impls = []
    for node in root.named_children:
        trait = node.child_by_field_name("trait") if node.type == "impl_item" else None
        if trait is not None and _rust_type_name(trait) in _RUST_ORDER_TRAITS \
                and _rust_type_name(node.child_by_field_name("type")) in local:
            impls.append(node)
    return impls


def _rust_local_methods(root):
    methods = {}
    for impl in root.named_children:
        body = impl.child_by_field_name("body") if impl.type == "impl_item" else None
        owner = _rust_type_name(impl.child_by_field_name("type")) if body is not None else None
        for member in body.named_children if owner else ():
            if member.type == "function_item":
                methods.setdefault(_rust_name(member), []).append((owner, impl, member))
    return methods


def _rust_declared_type(kind):
    while kind is not None and kind.type == "reference_type":
        kind = kind.child_by_field_name("type")
    return _rust_type_name(kind) or b""


def _rust_field_types(root, owner):
    for node in root.named_children:
        body = node.child_by_field_name("body") if node.type == "struct_item" and _rust_name(node) == owner else None
        if body is not None:
            return {field.child_by_field_name("name").text: field.child_by_field_name("type")
                    for field in body.named_children if field.type == "field_declaration"}
    return {}


def _rust_typed_bindings(target, body):
    patterns = [pattern for node in _named_nodes(body) for pattern in (
        node.named_children if node.type == "closure_parameters" else [node.child_by_field_name("pattern")])]
    rebound = {part.text for pattern in patterns if pattern is not None
               for part in _named_nodes(pattern) if part.type == "identifier"}
    return {pattern.text: parameter.child_by_field_name("type")
            for parameter in target.child_by_field_name("parameters").named_children if parameter.type == "parameter"
            and (pattern := parameter.child_by_field_name("pattern")).type == "identifier"
            and pattern.text not in rebound}


def _rust_receiver_type(value, bindings, fields, owner):
    """Declared type of a method receiver: its name, b"" when not a local named type, None when unknown."""
    if value.type == "self":
        return owner or b""
    if value.type == "identifier" and value.text in bindings:
        return _rust_declared_type(bindings[value.text])
    if value.type == "field_expression" and value.child_by_field_name("value").type == "self":
        kind = fields.get(value.child_by_field_name("field").text)
        return None if kind is None else _rust_declared_type(kind)
    return None


def _rust_call(function, bindings, fields, owner):
    if function.type == "field_expression":
        return function.child_by_field_name("field").text, _rust_receiver_type(
            function.child_by_field_name("value"), bindings, fields, owner)
    path = function.child_by_field_name("path") if function.type == "scoped_identifier" else None
    if path is None:
        return None, b""
    kind = path.child_by_field_name("name").text if path.type == "scoped_identifier" else path.text
    return function.child_by_field_name("name").text.removeprefix(b"r#"), (owner or b"") if kind == b"Self" else kind


def _rust_called_methods(root, target, owner):
    """Same-file `(impl, method)` the target calls, by receiver type; None when an untyped call is too ambiguous."""
    methods, body = _rust_local_methods(root), target.child_by_field_name("body")
    bindings, fields = _rust_typed_bindings(target, body), _rust_field_types(root, owner) if owner else {}
    called = []
    for part in _named_nodes(body):
        if part.type != "call_expression":
            continue
        name, kind = _rust_call(part.child_by_field_name("function"), bindings, fields, owner)
        candidates = [(impl, member) for local, impl, member in methods.get(name, ())
                      if member != target and kind in {None, local}]
        if kind is None and len(candidates) > _MAX_HOMONYMS:
            return None
        called += candidates
    return called


_RUST_ORDER_METHODS = {b"Ord": b"cmp", b"PartialOrd": b"partial_cmp"}


def _rust_order_methods(impl, lean):
    """The comparison method of an Ord/PartialOrd impl whose shell stands on its own lines, else None."""
    method = _RUST_ORDER_METHODS.get(_rust_type_name(impl.child_by_field_name("trait")))
    if method is None or lean is None or not _rust_impl_shell(lean[0], impl, lean[1]):
        return None
    return [member for member in impl.child_by_field_name("body").named_children
            if member.type == "function_item" and _rust_name(member) == method]


def _rust_closure(root, seeds, owners, *, skip=(), lean=None):
    """Closure nodes, plus the order impl shells and methods kept apart when `lean=(source, starts)`."""
    definitions, shells, methods, handled = _rust_definitions(root), [], [], set(skip)
    while True:
        nodes = [node for node, _ in seeds] + _closure(seeds, _rust_references, definitions, skip)
        seen = {node.id for node in nodes} | handled
        extra = [node for node in _rust_order_impls(root, nodes + methods, owners) if node.id not in seen]
        if not extra:
            nodes += [node for node, _ in definitions.get(b"*", ()) if node.id not in seen]
            return nodes, shells, methods
        for impl in extra:
            handled.add(impl.id)
            kept = _rust_order_methods(impl, lean)
            if kept is None:
                seeds = seeds + [(impl, False)]
                continue
            shells.append(impl)
            methods += kept
            header = [part for part in (impl.child_by_field_name("type"), impl.child_by_field_name("trait")) if part]
            seeds = seeds + [(part, False) for part in [*header, *kept]]


def _rust_lines(source, starts, nodes, shells):
    lines = set()
    for node in nodes:
        span = _rust_item_lines(source, node, starts)
        if not span:
            return None
        lines.update(span)
    for impl in shells:
        span = _rust_impl_shell(source, impl, starts)
        if not span:
            return None
        lines.update(span)
    return lines


def _selected_rust_method_lines(source, root, symbol, starts):
    owner, _, name = symbol.replace(b"::", b".").partition(b".")
    impls = _rust_impls(root, owner.removeprefix(b"r#"))
    members = [(impl, member) for impl in impls for member in impl.child_by_field_name("body").named_children
               if member.type in _RUST_MEMBERS]
    targets = [(impl, member) for impl, member in members
               if member.type == "function_item" and _rust_name(member) == name.removeprefix(b"r#")]
    if b"." in name or len(targets) != 1 or targets[0][1].child_by_field_name("body") is None:
        return [], []
    impl, target = targets[0]
    owner = owner.removeprefix(b"r#")
    core = _rust_lines(source, starts, [target], [impl])
    used = set(_rust_member_names(target, owner))
    siblings = [(container, member) for container, member in members
                if member != target and _rust_name(member) in used]
    called = _rust_called_methods(root, target, owner)
    if called is None:
        return [], []
    seen = {member.id for _, member in siblings}
    for container, member in called:
        if member.id not in seen:
            seen.add(member.id)
            siblings.append((container, member))
    partial = _rust_partial_members(members, target, owner, seen, starts)
    own = {member.id for _, member in members}
    struct = _rust_lean_struct(source, root, owner, [target, *(member for _, member in siblings if member.id in own
                                                                and member.type == "function_item")], starts)
    shells = {impl.id: impl, **{container.id: container for container, _ in siblings},
              **{container.id: container for container, _, _ in partial}}
    header = [part for shell in shells.values()
              for part in (shell.child_by_field_name("type"), shell.child_by_field_name("trait")) if part]
    seeds = [(target, True), *((part, True) for part in header),
             *((member, member.type != "function_item") for _, member in siblings),
             *(seed for _, member, lines in partial for seed in _partial_seeds(member, lines, starts))]
    skip, lean_lines = (), set()
    if struct is not None:
        item, kept, lean_lines = struct
        seeds, skip = seeds + [(field, True) for field in kept], (item.id,)
    nodes, order_shells, order_methods = _rust_closure(root, seeds, {owner}, skip=skip, lean=(source, starts))
    shown = {member.id for _, member in [*members, *siblings]} - {member.id for _, member, _ in partial}
    shown |= {method.id for method in order_methods}
    expanded = _rust_lines(source, starts, [node for node in nodes if node.id in shown or node.parent == root],
                           [*shells.values(), *order_shells])
    if core is None or expanded is None:
        return [], []
    return sorted(core), sorted(expanded.union(core, lean_lines, *(lines for _, _, lines in partial)))


def _rust_partial_members(members, target, owner, whole, starts):
    """Writers and constructors not sent whole, as `(impl, function, lines)` keeping only the read-field writes."""
    read, partial, seen = _rust_read_fields(target), [], set(whole)
    found = [*((container, member, _rust_write_units(member, read))
               for container, member in _rust_field_writers(members, target)),
             *((container, member, _rust_constructor_units(member, owner, read))
               for container, member in _rust_constructors(members, target, owner))]
    for container, member, units in found:
        if units and member.id not in seen:
            seen.add(member.id)
            partial.append((container, member, _write_lines(member, units, starts)))
    return partial


def _rust_lean_struct(source, root, owner, functions, starts):
    """`(struct, kept fields, lines)`: header plus the fields the functions read; None when not reducible."""
    items = [node for node in root.named_children if node.type == "struct_item" and _rust_name(node) == owner]
    body = items[0].child_by_field_name("body") if len(items) == 1 else None
    if body is None or body.type != "field_declaration_list" or not _rust_item_lines(source, items[0], starts) or any(
            _line(field, starts) <= _line(body, starts) for field in body.named_children):
        return None
    read = set().union(*(_rust_read_fields(function) for function in functions))
    kept = [field for field in body.named_children if field.type == "field_declaration" and _rust_name(field) in read]
    spans = [_rust_item_lines(source, field, starts) for field in kept]
    if not all(spans):
        return None
    header = range(_line(_rust_first(items[0]), starts), _line(body, starts) + 1)
    return items[0], kept, {*header, *(line for span in spans for line in span)}


def _selected_rust_lines(source, symbol):
    from tree_sitter import Language, Parser
    from tree_sitter_rust import language

    root = Parser(Language(language())).parse(source).root_node
    if root.has_error:
        return [], []
    starts = _line_starts(source)
    if b"." in symbol or b"::" in symbol:
        return _selected_rust_method_lines(source, root, symbol, starts)
    symbol = symbol.removeprefix(b"r#")
    matches = [node for node in root.named_children if node.type == "function_item" and _rust_name(node) == symbol]
    if len(matches) != 1:
        return [], []
    node, = matches
    if node.child_by_field_name("body") is None:
        return [], []
    for parameter in node.child_by_field_name("parameters").named_children:
        pattern = parameter.child_by_field_name("pattern")
        if parameter.type == "self_parameter" or (pattern is not None and pattern.text == b"self"):
            return [], []
    called = _rust_called_methods(root, node, None)
    if called is None:
        return [], []
    shells = {impl.id: impl for impl, _ in called}
    header = [part for impl in shells.values()
              for part in (impl.child_by_field_name("type"), impl.child_by_field_name("trait")) if part]
    seeds = [(node, True), *((part, True) for part in header), *((member, False) for _, member in called)]
    members = {member.id for _, member in called}
    core = _rust_lines(source, starts, [node], ())
    nodes, order_shells, order_methods = _rust_closure(root, seeds, set(), lean=(source, starts))
    members |= {method.id for method in order_methods}
    expanded = _rust_lines(source, starts, [item for item in nodes if item.parent == root or item.id in members],
                           [*shells.values(), *order_shells])
    if not core or expanded is None:
        return [], []
    return sorted(core), sorted(expanded)


_RUST_EXTERNAL = {b"std", b"core", b"alloc"}
_RUST_PRELUDE = set(b"""
    Self String Vec Option Result Box Some None Ok Err drop Default Clone Copy Send Sync Sized Unpin ToString
    ToOwned Iterator IntoIterator DoubleEndedIterator ExactSizeIterator Extend FromIterator Fn FnMut FnOnce
    PartialEq Eq PartialOrd Ord Debug Hash From Into TryFrom TryInto AsRef AsMut Drop
""".split())


def _rust_use_origins(node, prefix=b""):
    """Name bound by a `use` -> (original name, full path)."""
    if node is None:
        return {}
    joined = (lambda text: prefix + b"::" + text if prefix else text)
    if node.type in {"identifier", "scoped_identifier"}:
        path = joined(node.text)
        return {path.rsplit(b"::", 1)[-1]: (path.rsplit(b"::", 1)[-1], path)}
    if node.type == "use_as_clause":
        path = joined(node.child_by_field_name("path").text)
        return {node.child_by_field_name("alias").text: (path.rsplit(b"::", 1)[-1], path)}
    if node.type == "scoped_use_list":
        scope = node.child_by_field_name("path")
        return _rust_use_origins(node.child_by_field_name("list"), joined(scope.text) if scope else prefix)
    if node.type == "use_list":
        return {name: origin for child in node.named_children for name, origin in _rust_use_origins(child, prefix).items()}
    return {}


class _RustNames:
    """Classify Rust names left unresolved by the same-file closure."""

    def __init__(self, root, nodes):
        self.local = {name for name, entries in _rust_definitions(root).items()
                      if any(node.type != "use_declaration" for node, _ in entries)}
        self.uses = {name: origin for node in root.named_children if node.type == "use_declaration"
                     for name, origin in _rust_use_origins(node.child_by_field_name("argument")).items()}
        parts = [part for node in nodes for part in _named_nodes(node)]
        patterns = [pattern for part in parts for pattern in (
            part.named_children if part.type == "closure_parameters" else [part.child_by_field_name("pattern")])]
        self.bound = {part.text for pattern in patterns if pattern is not None
                      for part in _named_nodes(pattern) if part.type == "identifier"}
        self.generics = {part.text for node in parts if node.type == "type_parameters"
                         for part in _named_nodes(node) if part.type == "type_identifier"}

    def name(self, name, kind):
        if name in self.local or name in _RUST_PRELUDE:
            return None
        original, path = self.uses.get(name, (name, b""))
        return None if path.split(b"::")[0] in _RUST_EXTERNAL else (original, kind, path)

    def scoped(self, path, name, kind):
        first, *rest = path.text.split(b"::")
        if first in {b"crate", b"super"}:
            return name, kind, path.text
        if first not in self.uses or first in self.local:
            return None
        original, origin = self.uses[first]
        if origin.split(b"::")[0] in _RUST_EXTERNAL:
            return None
        if original[:1].isupper():
            return original, "tipo", origin
        return name, kind, b"::".join([origin, *rest])

    def classify(self, part):
        parent = part.parent
        if part.type == "type_identifier" and parent.type != "scoped_type_identifier" and part.text not in self.generics:
            return self.name(part.text, "tipo")
        if part.type in {"scoped_identifier", "scoped_type_identifier"} and parent.type not in {
                "scoped_identifier", "scoped_type_identifier"} and part.child_by_field_name("path") is not None:
            kind = "tipo" if part.type == "scoped_type_identifier" else _value_kind(part)
            return self.scoped(part.child_by_field_name("path"), part.child_by_field_name("name").text, kind)
        if part.type == "identifier" and part.text not in self.bound and parent.type != "scoped_identifier" and (
                _is_called(part) or _CONSTANT.match(part.text)):
            return self.name(part.text, _value_kind(part))
        return None


def _rust_unresolved(nodes, root):
    names = _RustNames(root, nodes)
    for part in (part for node in nodes for part in _named_nodes(node)):
        if (entry := names.classify(part)) is not None:
            yield *entry, part.start_byte


def _rust_type_members(source, root, symbol, members, starts):
    items = [node for node in root.named_children if node.type in {"struct_item", "enum_item", "union_item", "trait_item"}
             and _rust_name(node) == symbol]
    body = items[0].child_by_field_name("body") if len(items) == 1 else None
    if body is None:
        return None
    parts = [part for part in body.named_children if part.type in {
        "field_declaration", "enum_variant", "function_signature_item", *_RUST_MEMBERS} and _rust_name(part) in members]
    owned = [(impl, member) for impl in _rust_impls(root, symbol) for member in impl.child_by_field_name("body").named_children
             if member.type in _RUST_MEMBERS and _rust_name(member) in members]
    if not members <= {_rust_name(part) for part in parts} | {_rust_name(member) for _, member in owned}:
        return None
    shells = {impl.id: impl for impl, _ in owned}
    header = [part for impl in shells.values()
              for part in (impl.child_by_field_name("type"), impl.child_by_field_name("trait")) if part]
    seeds = [*((part, True) for part in [*parts, *header]),
             *((member, member.type != "function_item") for _, member in owned)]
    nodes, order_shells, order_methods = _rust_closure(root, seeds, {symbol}, skip=(items[0].id,), lean=(source, starts))
    shown = {part.id for part in parts} | {member.id for _, member in owned} | {method.id for method in order_methods}
    lines = _rust_lines(source, starts, [node for node in nodes if node.id in shown or node.parent == root],
                        [*shells.values(), *order_shells])
    if lines is None:
        return None
    return lines | set(range(_line(_rust_first(items[0]), starts), _line(body, starts) + 1))


def _rust_plain_rows(source, root, symbol, starts):
    entries = [] if b"." in symbol or b"::" in symbol else _rust_definitions(root).get(symbol, [])
    if len(entries) != 1 or entries[0][1] or entries[0][0].type == "use_declaration":
        return set(_selected_rust_lines(source, symbol)[1])
    impls = [node for node in _rust_impls(root, symbol) if node.child_by_field_name("trait") is None
             or _rust_type_name(node.child_by_field_name("trait")) in _RUST_ORDER_TRAITS]
    seeds = [(entries[0][0], True), *((impl, True) for impl in impls)]
    nodes = [node for node in _rust_closure(root, seeds, {symbol})[0] if node.parent == root]
    return _rust_lines(source, starts, nodes, ()) or set()


def _rust_dependency_rows(source, root, symbol, starts, members=frozenset()):
    return _typed_or_plain(lambda name: _rust_plain_rows(source, root, name, starts),
                           lambda name, wanted: _rust_type_members(source, root, name, wanted, starts),
                           symbol, members) or set()
