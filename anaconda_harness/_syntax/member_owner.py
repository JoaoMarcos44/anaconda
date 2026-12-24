"""Locate a method's declaring type through its syntax tree alone."""
from __future__ import annotations


_NAME_TYPES = {"identifier", "type_identifier", "name", "simple_identifier", "constant"}
_BODY_TYPES = {
    ".java": {"class_body", "interface_body", "enum_body", "annotation_type_body"},
    ".hx": {"block"},
    ".js": {"class_body"},
    ".ts": {"class_body", "interface_body"},
    ".tsx": {"class_body", "interface_body"},
    ".cs": {"declaration_list"},
    ".php": {"declaration_list"},
    ".kt": {"class_body", "enum_class_body"},
    ".swift": {"class_body", "enum_class_body", "protocol_body"},
    ".scala": {"template_body"},
    ".dart": {"class_body"},
}
_DECLARATIONS = {
    ".java": {"class_declaration", "interface_declaration", "record_declaration",
              "enum_declaration", "annotation_type_declaration"},
    ".hx": {"class_declaration"},
    ".js": {"class_declaration", "class"},
    ".ts": {"class_declaration", "abstract_class_declaration", "class", "interface_declaration"},
    ".tsx": {"class_declaration", "abstract_class_declaration", "class", "interface_declaration"},
    ".cs": {"class_declaration", "interface_declaration", "struct_declaration", "record_declaration"},
    ".php": {"class_declaration", "interface_declaration", "trait_declaration", "enum_declaration"},
    ".kt": {"class_declaration", "object_declaration", "companion_object"},
    ".swift": {"class_declaration", "protocol_declaration"},
    ".scala": {"class_definition", "object_definition", "trait_definition"},
    ".dart": {"class_definition"},
}
_METHODS = {
    ".java": {"method_declaration", "constructor_declaration", "compact_constructor_declaration",
              "annotation_type_element_declaration"},
    ".hx": {"function_declaration"},
    ".js": {"method_definition", "field_definition", "public_field_definition", "pair"},
    ".ts": {"method_definition", "method_signature", "abstract_method_signature", "field_definition",
            "public_field_definition", "pair"},
    ".tsx": {"method_definition", "method_signature", "abstract_method_signature", "field_definition",
             "public_field_definition", "pair"},
    ".cs": {"method_declaration", "constructor_declaration"},
    ".php": {"method_declaration", "constructor_declaration"},
    ".kt": {"function_declaration"},
    ".swift": {"function_declaration", "protocol_function_declaration"},
    ".scala": {"function_definition", "function_declaration"},
    ".dart": {"method_signature", "declaration"},
}


def _name(node):
    name = node.child_by_field_name("name")
    return name if name is not None and name.type in _NAME_TYPES and not name.is_missing else None


def _body_owner(node, suffix):
    if node.type not in _METHODS[suffix]:
        return None
    body = node.parent
    if suffix == ".java" and body is not None and body.type == "enum_body_declarations":
        body = body.parent
    if body is None or body.type not in _BODY_TYPES[suffix]:
        return None
    declaration = body.parent
    if declaration is None or declaration.type not in _DECLARATIONS[suffix]:
        return None
    if suffix != ".kt" and declaration.child_by_field_name("body") != body:
        return None
    if suffix == ".swift":
        kind = declaration.child_by_field_name("declaration_kind")
        if kind is not None and kind.type == "extension":
            target = declaration.child_by_field_name("name")
            if target is None or target.type != "user_type" or target.named_child_count != 1:
                return None
            name = target.named_child(0)
            return name if name.type == "type_identifier" and not name.is_missing else None
    return _name(declaration)


def _rust_owner(node):
    if node.type not in {"function_item", "function_signature_item"}:
        return None
    body = node.parent
    if body is None or body.type != "declaration_list":
        return None
    declaration = body.parent
    if declaration is None or declaration.child_by_field_name("body") != body:
        return None
    if declaration.type == "trait_item":
        return _name(declaration)
    if declaration.type != "impl_item":
        return None
    target = declaration.child_by_field_name("type")
    if target is None:
        return None
    if target.type == "generic_type":
        target = target.child_by_field_name("type")
    elif declaration.child_by_field_name("type_parameters") is not None:
        # A bare target could be a type parameter in a blanket implementation.
        return None
    return target if target is not None and target.type == "type_identifier" and not target.is_missing else None


def _go_owner(node):
    if node.type == "method_elem":
        interface = node.parent
        declaration = interface.parent if interface is not None and interface.type == "interface_type" else None
        if (declaration is None or declaration.type not in {"type_spec", "type_alias"}
                or declaration.child_by_field_name("type") != interface):
            return None
        return _name(declaration)
    if node.type != "method_declaration" or node.parent is None or node.parent.type != "source_file":
        return None
    receiver = node.child_by_field_name("receiver")
    if receiver is None:
        return None
    parameters = [child for child in receiver.named_children if child.type != "comment"]
    if len(parameters) != 1 or parameters[0].type != "parameter_declaration":
        return None
    parameter = parameters[0]
    if len(parameter.children_by_field_name("name")) > 1:
        return None
    target = parameter.child_by_field_name("type")
    if target is not None and target.type == "pointer_type":
        children = [child for child in target.named_children if child.type != "comment"]
        target = children[0] if len(children) == 1 else None
    if target is not None and target.type == "generic_type":
        target = target.child_by_field_name("type")
    return target if target is not None and target.type == "type_identifier" and not target.is_missing else None


def _ruby_owner(node):
    if node.type not in {"method", "singleton_method"}:
        return None
    if node.type == "singleton_method":
        receiver = node.child_by_field_name("object")
        if receiver is None or receiver.type != "self":
            return None
    body = node.parent
    declaration = body.parent if body is not None and body.type == "body_statement" else None
    if declaration is None or declaration.type not in {"class", "module"}:
        return None
    name = _name(declaration)
    return name if name is not None and name.type == "constant" else None


def _cpp_owner(node):
    if node.type not in {"function_definition", "field_declaration", "declaration"}:
        return None
    body = node.parent
    while body is not None and body.type == "template_declaration":
        body = body.parent
    if body is None or body.type != "field_declaration_list":
        return None
    declaration = body.parent
    if (declaration is None or declaration.type not in {"class_specifier", "struct_specifier", "union_specifier"}
            or declaration.child_by_field_name("body") != body):
        return None
    return _name(declaration)


def _objc_owner(node):
    declaration = node.parent
    if node.type == "method_definition":
        if declaration is None or declaration.type != "implementation_definition":
            return None
        declaration = declaration.parent
        kinds = {"class_implementation"}
    elif node.type == "method_declaration":
        kinds = {"class_interface", "protocol_declaration"}
    else:
        return None
    if declaration is None or declaration.type not in kinds:
        return None
    return next((child for child in declaration.named_children
                 if child.type == "identifier" and not child.is_missing), None)


def member_owner(node, suffix):
    """Return the original simple type-name node, or None when no owner is clear."""
    if suffix == ".groovy":
        return _body_owner(node, ".java")
    if suffix == ".vb" and node.type == "method_declaration":
        parent = node.parent
        return _name(parent) if parent is not None and parent.type in {"module_block", "class_block"} else None
    if suffix in _BODY_TYPES:
        return _body_owner(node, suffix)
    if suffix == ".rs":
        return _rust_owner(node)
    if suffix == ".go":
        return _go_owner(node)
    if suffix == ".rb":
        return _ruby_owner(node)
    if suffix in {".cpp", ".cu"}:
        return _cpp_owner(node)
    if suffix == ".mm":
        return _objc_owner(node)
    return None
