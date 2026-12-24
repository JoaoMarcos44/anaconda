"""Literal import operands. Never resolve, download or execute a referenced module."""
import re


SUPPORTED = frozenset({".js", ".ts", ".tsx", ".rs", ".go", ".cpp", ".cu", ".c", ".mm", ".cs", ".java",
                       ".swift", ".kt", ".php", ".dart", ".scala"})


_MODULE = re.compile(r"(?:(?:node|package|dart):)?[\w@.#][\w@.+$/\\-]*(?:::[\w$]+)*")


def module_name(value):
    """Keep simple qualified names and relative paths, omitting URLs and arbitrary strings."""
    if (0 < len(value) <= 160 and "//" not in value and "\\\\" not in value
            and _MODULE.fullmatch(value) and any(ch.isalnum() for ch in value)):
        return value
    return None


def selector(expression):
    """Keep the leading @ of a scoped package distinct from an optional @Git/path."""
    expression = expression.lstrip()
    at = expression.find("@", 1)
    name, path = (expression, None) if at < 0 else (expression[:at], expression[at + 1:])
    name = name.rstrip()
    prefix = name.endswith("*")
    name = name.removesuffix("*")
    probe = name + "x" if prefix and name.endswith(":") else name
    if not module_name(probe) or name.startswith(("@.", "@/")):
        raise ValueError("Use o nome do módulo ou um prefixo seguido de *.")
    return "imports", name, prefix, path


def reference(node, suffix):
    """Return a literal syntactic source and its own line, preserving scope and alias boundaries."""
    kind, ref = node.type, None
    if suffix in {".js", ".ts", ".tsx"} and kind in {"import_statement", "export_statement"}:
        ref = node.child_by_field_name("source")
    elif suffix in {".ts", ".tsx"} and kind == "import_require_clause":
        ref = node.child_by_field_name("source")
    elif suffix == ".rs" and kind == "extern_crate_declaration":
        ref = node.child_by_field_name("name")
    elif suffix == ".rs" and kind == "use_declaration":
        ref = node.child_by_field_name("argument")
        if ref is not None and ref.type in {"use_as_clause", "scoped_use_list", "use_wildcard"}:
            ref = ref.child_by_field_name("path")
    elif suffix == ".go" and kind == "import_spec":
        ref = node.child_by_field_name("path")
    elif suffix in {".cpp", ".cu", ".c", ".mm"} and kind == "preproc_include":
        ref = node.child_by_field_name("path")
        if ref is None or ref.type not in {"system_lib_string", "string_literal"}:
            return None
    elif suffix == ".cs" and kind == "using_directive":
        ref = next((child for child in reversed(node.named_children)
                    if child.type in {"identifier", "qualified_name"}), None)
    elif suffix in {".java", ".swift"} and kind == "import_declaration":
        ref = next((child for child in node.named_children if child.type in {"identifier", "scoped_identifier"}), None)
    elif suffix == ".kt" and kind == "import":
        ref = next((child for child in node.named_children if child.type == "qualified_identifier"), None)
    elif suffix == ".php" and kind == "namespace_use_declaration" and node.child_by_field_name("body") is not None:
        ref = next((child for child in node.named_children if child.type == "namespace_name"), None)
    elif suffix == ".php" and kind == "namespace_use_clause" and node.parent.type != "namespace_use_group":
        ref = next((child for child in node.named_children if child.type in {"qualified_name", "name"}), None)
    elif suffix == ".dart" and kind == "uri" and node.parent.type == "configurable_uri":
        ref = node
    elif suffix == ".scala" and kind == "import_declaration":
        path = node.children_by_field_name("path")
        if path:
            value = module_name("".join(part.text.decode() for part in path))
            if value and value.encode() in node.text:
                return "import", value, node
    if ref is not None:
        value = ref.text.decode()
        if len(value) >= 2 and (value[0], value[-1]) in {('"', '"'), ("'", "'"), ("<", ">"), (chr(96), chr(96))}:
            value = value[1:-1]
        if module_name(value):
            return "import", value, ref
    return None
