"""Named declarations from the optional tree-sitter language pack."""
from __future__ import annotations


def _child(node, kind):
    return next((child for child in node.named_children if child.type == kind), None)


def _entry(kind, name, first, last=None):
    if name is None or not name.text:
        return None
    return kind, name.text.decode("utf-8"), first, first if last is None else last


def _dart(node):
    if node.type == "declaration":
        if node.parent is None or node.parent.type != "class_body":
            return None
        body = node.next_sibling
        if body is None or body.type != ";":
            return None
    elif node.type in {"function_signature", "method_signature"}:
        body = node.next_named_sibling
        if body is None or body.type != "function_body":
            return None
    else:
        return None
    signature = node
    if node.type != "function_signature":
        signature = next((child for child in node.named_children if child.type in {
            "function_signature", "getter_signature", "setter_signature",
        }), None)
    if signature is None:
        return None
    name = signature.child_by_field_name("name")
    if name is None or name.type != "identifier":
        return None
    return _entry("function" if node.type == "function_signature" else "method", name, node, body)


def _r(node):
    if node.type != "binary_operator":
        return None
    lhs, rhs = node.child_by_field_name("lhs"), node.child_by_field_name("rhs")
    if lhs is None or lhs.type != "identifier" or rhs is None or rhs.type != "function_definition":
        return None
    if not any(child.type in {"<-", "="} for child in node.children):
        return None
    return _entry("function", lhs, node)


def _elixir(node):
    if node.type != "call":
        return None
    target = node.child_by_field_name("target")
    if target is None or target.type != "identifier" or target.text not in {b"def", b"defp"}:
        return None
    arguments = _child(node, "arguments")
    if arguments is None or not arguments.named_children:
        return None
    name = arguments.named_children[0]
    if name.type == "call":
        name = name.child_by_field_name("target")
    if name is None or name.type != "identifier":
        return None
    return _entry("function", name, node)


def _erlang_parts(node):
    if node is None or node.type != "fun_decl":
        return None
    clause = node.child_by_field_name("clause")
    if clause is None:
        return None
    name, args = clause.child_by_field_name("name"), clause.child_by_field_name("args")
    if name is None or name.type != "atom" or args is None or args.type != "expr_args":
        return None
    arity = sum(child.type != "comment" for child in args.named_children)
    return name, (name.text, arity)


def _erlang(node):
    parts = _erlang_parts(node)
    if parts is None:
        return None
    name, identity = parts
    previous = node.prev_named_sibling
    previous_parts = _erlang_parts(previous)
    if previous_parts is not None and previous_parts[1] == identity and previous.text.rstrip().endswith(b";"):
        return None
    last = node
    while last.text.rstrip().endswith(b";"):
        following = last.next_named_sibling
        following_parts = _erlang_parts(following)
        if following_parts is None or following_parts[1] != identity:
            break
        last = following
    return _entry("function", name, node, last)


def _julia(node):
    if node.type == "function_definition":
        signature = _child(node, "signature")
        call = _child(signature, "call_expression") if signature is not None else None
    elif node.type == "assignment":
        children = node.named_children
        call = children[0] if children and children[0].type == "call_expression" else None
        if not any(child.type == "operator" and child.text == b"=" for child in node.children):
            return None
    else:
        return None
    if call is None or not call.named_children or call.named_children[0].type != "identifier":
        return None
    return _entry("function", call.named_children[0], node)


def _ocaml(node):
    if node.type != "value_definition":
        return None
    bindings = [child for child in node.named_children if child.type == "let_binding"]
    if len(bindings) != 1:
        return None
    binding = bindings[0]
    name, body = binding.child_by_field_name("pattern"), binding.child_by_field_name("body")
    if name is None or name.type != "value_name":
        return None
    if _child(binding, "parameter") is None and (body is None or body.type != "fun_expression"):
        return None
    return _entry("function", name, node)


def _clojure(node):
    if node.type != "list_lit" or node.parent is None or node.parent.type != "source":
        return None
    values = node.named_children
    if len(values) < 2 or values[0].type != "sym_lit" or values[0].text not in {b"defn", b"defn-"}:
        return None
    if values[1].type != "sym_lit":
        return None
    return _entry("function", values[1], node)


def _fsharp(node):
    if node.type != "function_or_value_defn":
        return None
    left = _child(node, "function_declaration_left")
    if left is None:
        return None
    return _entry("function", _child(left, "identifier"), node)


_HANDLERS = {
    ".dart": _dart,
    ".r": _r,
    ".ex": _elixir,
    ".erl": _erlang,
    ".jl": _julia,
    ".ml": _ocaml,
    ".clj": _clojure,
    ".fsx": _fsharp,
}

_DECLARATIONS = {
    ".pl": ("subroutine_declaration_statement", "bareword"),
    ".hs": ("function", "variable"),
    ".sol": ("function_definition", "identifier"),
    ".nim": ("proc_declaration", "identifier"),
    ".gd": ("function_definition", "name"),
    ".fish": ("function_definition", "word"),
    ".tcl": ("procedure", "simple_word"),
    ".gleam": ("function", "identifier"),
}


def candidate(node, suffix):
    """Return the declaration kind, name and boundary nodes, or None."""
    handler = _HANDLERS.get(suffix)
    if handler is not None:
        return handler(node)

    declaration = _DECLARATIONS.get(suffix)
    if declaration is None or node.type != declaration[0]:
        return None
    name = node.child_by_field_name("name")
    if name is None or name.type != declaration[1]:
        return None
    return _entry("function", name, node)
