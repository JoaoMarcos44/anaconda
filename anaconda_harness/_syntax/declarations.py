"""Conservative declaration shapes for native grammars and build languages."""

_KINDS = {
    "class_declaration": "class", "class_definition": "class", "abstract_class_declaration": "class",
    "interface_declaration": "interface", "record_declaration": "record", "enum_declaration": "enum",
    "struct_declaration": "struct", "type_alias_declaration": "type", "object_declaration": "type",
    "struct_item": "struct", "enum_item": "enum", "trait_item": "trait", "union_item": "type",
    "type_item": "type", "mod_item": "module", "macro_definition": "macro", "contract_declaration": "type",
    "object_definition": "type", "trait_definition": "trait",
    "class_specifier": "class", "struct_specifier": "struct", "enum_specifier": "enum", "union_specifier": "type",
}
_NAME_TYPES = {"identifier", "type_identifier", "simple_identifier", "constant", "name"}


def _child(node, *kinds):
    return next((part for part in node.named_children if part.type in kinds), None) if node is not None else None


def named_type(node, suffix):
    kind = node.type
    label = _KINDS.get(kind)
    if suffix == ".java" and kind == "annotation_type_declaration":
        label = "interface"
    if suffix == ".vb" and kind in {"class_block", "module_block"}:
        label = kind.removesuffix("_block")
    if suffix in {".js", ".ts", ".tsx"} and kind == "class":
        label = "class"
    if suffix == ".kt" and kind == "companion_object":
        label = "type"
    if suffix == ".kt" and kind == "class_declaration":
        if any(child.type == "interface" for child in node.children):
            label = "interface"
        elif _child(node, "enum_class_body") is not None:
            label = "enum"
    if suffix == ".swift" and kind in {"class_declaration", "protocol_declaration"}:
        token = node.child_by_field_name("declaration_kind")
        if token is not None:
            label = {"struct": "struct", "class": "class", "enum": "enum", "actor": "type",
                     "protocol": "interface"}.get(token.type)
    if suffix == ".rb" and kind in {"class", "module"}:
        label = kind
    if suffix == ".go" and kind in {"type_alias", "type_spec"}:
        label = "type"
    if not label:
        return None
    name = node.child_by_field_name("name")
    if name is None or name.type not in _NAME_TYPES:
        return None
    if kind.endswith("_specifier") and node.child_by_field_name("body") is None:
        return None
    if suffix == ".go" and node.parent.type == "type_declaration" and node.parent.named_child_count == 1:
        node = node.parent
    return label, name.text.decode().removeprefix("r#"), node


def candidate(node, suffix):
    kind = node.type
    label, name = "function", None
    if suffix == ".dockerfile" and kind == "from_instruction":
        label, name = "stage", node.child_by_field_name("as")
    elif suffix == ".make" and kind == "rule":
        targets = _child(node, "targets")
        if targets is not None and targets.named_child_count == 1:
            label, name = "target", _child(targets, "word")
    elif suffix == ".cmake" and kind in {"function_def", "macro_def"}:
        command = _child(node, "function_command", "macro_command")
        arg = _child(_child(command, "argument_list"), "argument")
        name = _child(arg, "unquoted_argument")
        label = "macro" if kind == "macro_def" else "function"
    elif suffix == ".m" and kind == "function_definition":
        name = node.child_by_field_name("name")
    elif suffix == ".mm" and kind in {"method_definition", "method_declaration"}:
        label, name = "method", _child(node, "identifier")
    elif suffix == ".mm" and kind in {"class_implementation", "class_interface", "protocol_declaration"}:
        label = "class" if kind == "class_implementation" else "interface"
        name = _child(node, "identifier")
    elif suffix == ".f90" and kind in {"function", "subroutine"}:
        header = _child(node, "function_statement", "subroutine_statement")
        if header is not None:
            name = header.child_by_field_name("name")
    elif suffix == ".pas" and kind == "defProc":
        header = node.child_by_field_name("header")
        if header is not None:
            name = header.child_by_field_name("name")
    elif suffix == ".adb" and kind == "subprogram_body":
        header = _child(node, "function_specification", "procedure_specification")
        if header is not None:
            name = header.child_by_field_name("name")
    elif suffix == ".elm" and kind == "value_declaration":
        name = _child(node.child_by_field_name("functionDeclarationLeft"), "lower_case_identifier")
    elif suffix == ".d" and kind == "function_declaration":
        name = _child(node, "identifier")
    elif suffix == ".sv" and kind == "module_declaration":
        label, name = "module", _child(_child(node, "module_header"), "simple_identifier")
    elif suffix == ".vhdl" and kind == "entity_declaration":
        label, name = "module", node.child_by_field_name("name")
    elif suffix == ".lisp" and kind == "list_lit" and node.parent.type == "source":
        header = _child(_child(node, "defun"), "defun_header")
        if header is not None:
            name = header.child_by_field_name("function_name")
    elif suffix == ".mli" and kind == "value_specification" and _child(node, "function_type") is not None:
        name = _child(node, "value_name")
    elif suffix == ".asm" and kind == "label":
        label, name = "label", _child(node, "ident")
    elif suffix == ".bat" and kind == "label":
        value = node.text.decode().removeprefix(":").strip()
        if value.replace("-", "_").isidentifier():
            return "label", value, node
    elif suffix == ".cob" and kind == "program_definition":
        label, name = "module", _child(_child(node, "identification_division"), "program_name")
    elif suffix == ".erl" and kind == "record_decl":
        label, name = "record", node.child_by_field_name("name")
    elif suffix == ".erl" and kind == "pp_define":
        lhs = node.child_by_field_name("lhs")
        if lhs is not None:
            label, name = "macro", lhs.child_by_field_name("name")
    elif suffix == ".fsi" and kind == "value_definition" and _child(node, "curried_spec") is not None:
        name = _child(node, "value_declaration_left")
    elif suffix == ".hx" and kind == "function_declaration":
        label, name = "method", node.child_by_field_name("name")
    return (label, name.text.decode(), node) if name is not None else None
