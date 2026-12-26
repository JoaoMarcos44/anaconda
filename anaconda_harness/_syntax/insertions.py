"""Check new function names in a proposed file, inside the isolated syntax worker."""
from __future__ import annotations

from collections import Counter

from .common import _named_nodes
from .member_owner import member_owner


def _go_fields(spec):
    """Explicit and embedded fields share names with methods on the same receiver."""
    kind = spec.child_by_field_name("type")
    if not kind or kind.type != "struct_type":
        return
    for group in kind.named_children:
        for field in group.named_children:
            if field.type != "field_declaration":
                continue
            if names := field.children_by_field_name("name"):
                yield from (name.text for name in names)
                continue
            target = field.child_by_field_name("type")
            if target.type == "generic_type":
                target = target.child_by_field_name("type")
            if target.type == "qualified_type":
                target = target.child_by_field_name("name")
            yield target.text


def _go_bindings(root):
    from .go import _go_definitions, _go_import_name
    for name, bindings in _go_definitions(root).items():
        for _, function in bindings:
            yield (b"", name), function
    for item in root.named_children:
        if item.type == "import_declaration":
            for spec in _named_nodes(item):
                if spec.type == "import_spec" and (name := _go_import_name(spec)):
                    yield (b"", name), False
        elif item.type == "type_declaration":
            for spec in item.named_children:
                if spec.type == "type_spec":
                    owner = spec.child_by_field_name("name").text
                    for name in _go_fields(spec):
                        yield (owner, name), False
        elif item.type == "method_declaration" and (owner := member_owner(item, ".go")):
            yield (owner.text, item.child_by_field_name("name").text), True


def _rust_bindings(root):
    from .rust import _rust_definitions, _rust_name, _rust_type_name
    for name, bindings in _rust_definitions(root).items():
        for node, function in bindings:
            # Unit and tuple structs introduce a constructor in the value namespace.
            if node.type == "struct_item":
                body = node.child_by_field_name("body")
                if body and body.type == "field_declaration_list":
                    continue
            elif node.type not in {"function_item", "const_item", "static_item", "use_declaration"}:
                continue
            yield (b"", name.removeprefix(b"r#")), function
    for item in root.named_children:
        # A new inherent method cannot be placed in an implementation of a trait.
        if item.type != "impl_item" or item.child_by_field_name("trait"):
            continue
        owner = _rust_type_name(item.child_by_field_name("type"))
        if owner and (body := item.child_by_field_name("body")):
            for member in body.named_children:
                if member.type in {"function_item", "const_item"}:
                    yield (owner, _rust_name(member)), member.type == "function_item"


def _java_bindings(root):
    for node in _named_nodes(root, skip_children_of="block"):
        if node.type == "method_declaration" and (owner := member_owner(node, ".java")):
            yield (owner.text, node.child_by_field_name("name").text), node.child_by_field_name("body") is not None


def check_insertions(root, suffix, inserted):
    """Each requested binding must resolve to exactly one function of the intended owner."""
    if root.has_error:
        return "syntax"
    bindings = {".go": _go_bindings, ".rs": _rust_bindings, ".java": _java_bindings}
    wanted = {(owner.encode(), name.encode()) for owner, name in inserted}
    counts = Counter()
    for key, function in bindings[suffix](root):
        if key in wanted:
            if not function:
                return "conflict"
            counts[key] += 1
    return "ok" if all(counts[key] == 1 for key in wanted) else "conflict"
