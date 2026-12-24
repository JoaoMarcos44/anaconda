"""Passive inventories of named declarations with physical source ranges."""
from __future__ import annotations

import importlib
import re
from bisect import bisect_right
from pathlib import PurePosixPath

from . import additional, declarations, module_refs, web


_GRAMMARS = {
    ".rs": ("tree_sitter_rust", "language"),
    ".go": ("tree_sitter_go", "language"),
    ".ts": ("tree_sitter_typescript", "language_typescript"),
    ".tsx": ("tree_sitter_typescript", "language_tsx"),
    ".js": ("tree_sitter_javascript", "language"),
    ".c": ("tree_sitter_c", "language"),
    ".cpp": ("tree_sitter_cpp", "language"),
    ".cs": ("tree_sitter_c_sharp", "language"),
    ".java": ("tree_sitter_java", "language"),
    ".php": ("tree_sitter_php", "language_php"),
    ".rb": ("tree_sitter_ruby", "language"),
    ".kt": ("tree_sitter_kotlin", "language"),
    ".swift": ("tree_sitter_swift", "language"),
    ".scala": ("tree_sitter_scala", "language"),
    ".bash": ("tree_sitter_bash", "language"),
    ".lua": ("tree_sitter_lua", "language"),
    ".ps1": ("tree_sitter_powershell", "language"),
    ".zig": ("tree_sitter_zig", "language"),
    ".html": ("tree_sitter_html", "language"),
    ".css": ("tree_sitter_css", "language"),
    ".zsh": ("tree_sitter_zsh", "language"),
    ".bat": ("tree_sitter_batch", "language"),
    ".vb": ("tree_sitter_vb_dotnet", "language"),
    ".groovy": ("tree_sitter_groovy", "language"),
    ".fsi": ("tree_sitter_fsharp", "language_signature"),
}

_BUNDLED = {
    ".astro": "astro", ".vue": "vue", ".svelte": "svelte", ".scss": "scss", ".graphql": "graphql",
    ".sql": "sql", ".prisma": "prisma", ".proto": "proto", ".luau": "luau",
    ".dart": "dart", ".r": "r", ".pl": "perl", ".hs": "haskell", ".ex": "elixir", ".erl": "erlang",
    ".sol": "solidity", ".jl": "julia", ".nim": "nim", ".ml": "ocaml", ".clj": "clojure",
    ".fsx": "fsharp", ".gd": "gdscript", ".fish": "fish", ".tcl": "tcl", ".gleam": "gleam",
    ".m": "matlab", ".mm": "objc", ".f90": "fortran", ".pas": "pascal", ".adb": "ada", ".d": "d",
    ".sv": "verilog", ".vhdl": "vhdl", ".cu": "cuda", ".elm": "elm", ".lisp": "commonlisp",
    ".mli": "ocaml_interface", ".cmake": "cmake", ".make": "make", ".dockerfile": "dockerfile",
    ".asm": "asm", ".cob": "cobol", ".hx": "haxe",
}
_GRAMMARS.update({suffix: ("tree_sitter_language_pack", name) for suffix, name in _BUNDLED.items()})
_FILENAMES = {"rakefile": ".rb", "dockerfile": ".dockerfile", "containerfile": ".dockerfile", "jenkinsfile": ".groovy",
              "makefile": ".make", "gnumakefile": ".make", "cmakelists.txt": ".cmake"}
_ALIASES = {
    ".jsx": ".js", ".mjs": ".js", ".cjs": ".js", ".mts": ".ts", ".cts": ".ts",
    ".cc": ".cpp", ".cxx": ".cpp", ".hpp": ".cpp", ".hh": ".cpp", ".hxx": ".cpp",
    ".sh": ".bash", ".kts": ".kt", ".psm1": ".ps1", ".rake": ".rb",
    ".h": ".cpp", ".htm": ".html", ".graphqls": ".graphql", ".gql": ".graphql", ".exs": ".ex",
    ".pm": ".pl", ".cljc": ".clj", ".cljs": ".clj", ".nims": ".nim", ".fs": ".fsx",
    ".f": ".f90", ".f03": ".f90", ".f08": ".f90", ".f95": ".f90", ".for": ".f90",
    ".dpr": ".pas", ".ads": ".adb", ".svh": ".sv", ".vhd": ".vhdl", ".cuh": ".cu", ".lsp": ".lisp",
    ".cmd": ".bat", ".gradle": ".groovy", ".hrl": ".erl", ".s": ".asm", ".cbl": ".cob",
    ".php5": ".php", ".php7": ".php", ".php8": ".php", ".phtml": ".php",
}

_SIMPLE_NAMES = {"identifier", "field_identifier", "property_identifier", "private_property_identifier", "type_identifier",
                 "name", "simple_identifier", "word", "function_name"}
_JS_FUNCTIONS = {"function_declaration", "generator_function_declaration", "function_signature"}
_JS_METHODS = {"method_definition", "method_signature", "abstract_method_signature"}
_JS_VALUES = {"arrow_function", "function_expression", "generator_function"}
_SIGNATURES_WITH_TERMINATOR = {"function_signature", "method_signature", "abstract_method_signature",
                               "class_specifier", "struct_specifier", "union_specifier", "enum_specifier"}
SYMBOL_KINDS = frozenset({"function", "method", "type", "class", "enum", "record", "interface", "struct",
                          "module", "trait", "macro", "element", "selector", "mixin", "procedure", "table",
                          "schema", "index", "view", "operation", "target", "stage", "import", "label"})


_OBJC_SOURCE = re.compile(r"(?:\A|[\r\n])[ \t]*(?:@(?:implementation|interface|protocol|class)\b|#import\b)")


def grammar_suffix(path, source=None):
    name = PurePosixPath(path).name.casefold()
    if name in _FILENAMES:
        return _FILENAMES[name]
    ext = PurePosixPath(name).suffix
    if ext in {".h", ".m"} and source and _OBJC_SOURCE.search(source.removeprefix("\ufeff")):
        return ".mm"
    suffix = _ALIASES.get(ext, ext)
    return suffix if suffix in _GRAMMARS else None


def supports_definitions(path):
    return path.casefold().endswith((".py", ".pyw", ".pyi")) or grammar_suffix(path) is not None


def supports_imports(path, source=None):
    suffix = grammar_suffix(path, source)
    return (path.casefold().endswith((".py", ".pyw", ".pyi")) or (suffix == ".m" and source is None)
            or suffix in module_refs.SUPPORTED or suffix in web.COMPONENTS)


def _name(node, *, rust=False):
    if node is None or node.type not in _SIMPLE_NAMES:
        return None
    name = node.text.decode("utf-8")
    return name.removeprefix("r#") if rust else name


def _wrapper(node):
    """Include syntax belonging to a declaration, such as an export or template."""
    while node.parent is not None:
        parent = node.parent
        if parent.type == "export_statement" and parent.child_by_field_name("declaration") == node:
            node = parent
        elif parent.type == "template_declaration" and parent.named_children[-1] == node:
            node = parent
        else:
            break
    return node


def _rust_method(node):
    parent = node.parent
    return (parent is not None and parent.type == "declaration_list" and parent.parent is not None
            and parent.parent.type in {"impl_item", "trait_item"})


def _cpp_method(node):
    parent = node.parent
    while parent is not None and parent.type in {"template_declaration", "field_declaration_list"}:
        if parent.type == "field_declaration_list" and parent.parent is not None:
            return parent.parent.type in {"class_specifier", "struct_specifier", "union_specifier"}
        parent = parent.parent
    return False


def _c_function_name(declarator):
    """Follow declarators without confusing a function pointer for a function."""
    seen_function = False
    while declarator is not None:
        kind = declarator.type
        if kind in _SIMPLE_NAMES:
            return _name(declarator) if seen_function else None
        if kind == "function_declarator":
            if seen_function:
                return None
            seen_function = True
        elif kind in {"pointer_declarator", "reference_declarator"}:
            if seen_function:
                return None
        elif kind in {"qualified_identifier", "template_function"}:
            declarator = declarator.child_by_field_name("name")
            continue
        elif kind not in {"parenthesized_declarator", "attributed_declarator"}:
            return None
        child = declarator.child_by_field_name("declarator")
        if child is None and kind == "parenthesized_declarator":
            children = declarator.named_children
            child = children[0] if len(children) == 1 else None
        declarator = child
    return None


def _js_function(value):
    """Parentheses and type-only annotations preserve the literal function value."""
    while value is not None and value.type in {"parenthesized_expression", "as_expression", "satisfies_expression"}:
        value = next((child for child in value.named_children if child.type != "comment"), None)
    return value if value is not None and value.type in _JS_VALUES else None


def _js_export_name(node):
    left = node.child_by_field_name("left")
    if left is None or left.type != "member_expression":
        return None
    function = _js_function(node.child_by_field_name("right"))
    owner = left.child_by_field_name("object")
    if function is None or owner is None:
        return None
    key = left.child_by_field_name("property")
    if owner.text == b"module" and _name(key) == "exports":
        return function.child_by_field_name("name")
    return key if owner.text in (b"exports", b"module.exports") else None


def _js_binding(node):
    if not _js_function(node.child_by_field_name("value")):
        return None
    name = _name(node.child_by_field_name("name"))
    for direction in ("prev_named_sibling", "next_named_sibling"):
        sibling = getattr(node, direction)
        while sibling is not None and sibling.type == "comment":
            sibling = getattr(sibling, direction)
        if sibling is not None and sibling.type == "variable_declarator":
            return "function", name, node
    return "function", name, _wrapper(node.parent)


def _candidate(node, suffix):
    kind = node.type
    if suffix == ".rs" and kind in {"function_item", "function_signature_item"}:
        name = _name(node.child_by_field_name("name"), rust=True)
        return ("method" if _rust_method(node) else "function", name, node)
    if suffix == ".go":
        if kind in {"function_declaration", "method_declaration", "method_elem"}:
            name = _name(node.child_by_field_name("name"))
            return ("function" if kind == "function_declaration" else "method", name, node)
    if suffix in {".js", ".ts", ".tsx"}:
        if kind in _JS_FUNCTIONS | _JS_METHODS:
            name = _name(node.child_by_field_name("name"))
            return ("method" if kind in _JS_METHODS else "function", name, _wrapper(node))
        if kind == "variable_declarator" and node.parent.type in {"lexical_declaration", "variable_declaration"}:
            return _js_binding(node)
        if kind in {"pair", "public_field_definition", "field_definition"}:
            if _js_function(node.child_by_field_name("value")):
                key = {"pair": "key", "public_field_definition": "name", "field_definition": "property"}[kind]
                return ("method", _name(node.child_by_field_name(key)), node)
        if kind == "assignment_expression" and node.parent.type == "expression_statement":
            if (name := _name(_js_export_name(node))) is not None:
                return ("function", name, node.parent)
    if suffix in {".c", ".cpp", ".cu", ".mm"} and kind in {"function_definition", "declaration", "field_declaration"}:
        declarators = node.children_by_field_name("declarator")
        if len(declarators) == 1:
            name = _c_function_name(declarators[0])
            member = suffix in {".cpp", ".cu"} and _cpp_method(node)
            return ("method" if member else "function", name, _wrapper(node))
    if suffix in {".cs", ".java", ".php", ".groovy", ".vb"} and kind in {
            "method_declaration", "constructor_declaration", "compact_constructor_declaration",
            "annotation_type_element_declaration"}:
        return ("method", _name(node.child_by_field_name("name")), node)
    if suffix == ".cs" and kind == "local_function_statement":
        return ("function", _name(node.child_by_field_name("name")), node)
    if suffix == ".rb" and kind in {"method", "singleton_method"}:
        return ("method", _name(node.child_by_field_name("name")), node)
    if suffix == ".ps1" and kind == "function_statement":
        name = next((child for child in node.named_children if child.type == "function_name"), None)
        return ("function", _name(name), node)
    if ((suffix in {".kt", ".swift", ".scala", ".lua", ".luau", ".zig"} and kind == "function_declaration")
            or (suffix == ".swift" and kind == "protocol_function_declaration")
            or (suffix in {".php", ".bash", ".zsh", ".scala"} and kind == "function_definition")):
        name = node.child_by_field_name("name")
        if suffix in {".lua", ".luau"} and name is not None and name.type == "method_index_expression":
            return ("method", _name(name.child_by_field_name("method")), node)
        if suffix in {".lua", ".luau"} and name is not None and name.type == "dot_index_expression":
            return ("function", _name(name.child_by_field_name("field")), node)
        method = node.parent is not None and node.parent.type in {
            "class_body", "template_body", "protocol_body", "enum_class_body"}
        return ("method" if method else "function", _name(name), node)
    return None


def _physical_range(source, starts, first, last, offset):
    begin, stop = offset + first.start_byte, offset + last.end_byte
    while stop > begin and source[stop - 1] == 10:
        stop -= 1
    if stop <= begin:
        return None
    start = bisect_right(starts, begin)
    end = bisect_right(starts, stop - 1)
    line_end = starts[end] - 1 if end < len(starts) else len(source)
    trailing = source[stop:line_end].strip()
    if (first.type in _SIGNATURES_WITH_TERMINATOR or first.type.startswith("create_")) and trailing == b";":
        trailing = b""
    isolated = first.type != "variable_declarator" and not (source[starts[start - 1]:begin].strip() or trailing)
    return start, end, isolated


def _kotlin_member_separators(parser, source):
    """The Kotlin grammar requires a trailing separator in some single-line class bodies."""
    def class_end(tree, pos):
        token = tree.descendant_for_byte_range(pos, pos + 1)
        return token if token is not None and token.type == "}" and token.parent.type == "class_body" else None

    # A newline in the probe is legal even inside empty function bodies, unlike a semicolon.
    # Reparse the original lines, adding separators only after unterminated class members.
    probe_source = source.replace(b"}", b"\n}")
    probe = parser.parse(probe_source).root_node
    ends = []
    for i, match in enumerate(re.finditer(b"}", source), 1):
        end = class_end(probe, match.start() + i)
        if end is None:
            continue
        member = end.prev_named_sibling
        while member is not None and member.is_extra:
            member = member.prev_named_sibling
        if member is None:
            continue
        tail = probe_source[member.end_byte:end.start_byte - 1].lstrip(b" \t")
        if not tail.startswith((b";", b"\n")):
            ends.append(match.start())
    if not ends:
        raise ValueError("Incomplete Kotlin tree")
    points = [0, *ends, len(source)]
    adjusted = b";".join(source[a:b] for a, b in zip(points, points[1:]))
    root = parser.parse(adjusted).root_node
    if any(class_end(root, end + i) is None for i, end in enumerate(ends, 1)):
        raise ValueError("Ambiguous Kotlin class boundary")
    return root, adjusted


def _parse(suffix, source):
    tree_sitter = importlib.import_module("tree_sitter")
    module, entry = _GRAMMARS[suffix]
    if suffix in _BUNDLED:
        # Use the fixed, locally installed binding. Never use a grammar downloader.
        module, entry = f"{module}.bindings.{entry}", "language"
    language = tree_sitter.Language(getattr(importlib.import_module(module), entry)())
    parser = tree_sitter.Parser(language)
    root = parser.parse(source).root_node
    if root.has_error and suffix == ".kt":
        root, source = _kotlin_member_separators(parser, source)
    if root.has_error:
        raise ValueError("Incomplete syntax tree")
    return root, source


def _symbol(node, suffix, detailed):
    if detailed:
        if reference := module_refs.reference(node, suffix):
            return reference
        named = declarations.named_type(node, suffix)
        if named:
            kind, name, boundary = named
            return kind, name, _wrapper(boundary)
    return (_candidate(node, suffix) or additional.candidate(node, suffix)
            or declarations.candidate(node, suffix) or web.candidate(node, suffix))


def _location(node, candidate, language, source, starts, offset, detailed):
    kind, name, first = candidate[:3]
    if not name:
        return None
    if language == ".rs" and kind != "import":
        while (attribute := first.prev_named_sibling) is not None and attribute.type == "attribute_item":
            first = attribute
    lines = _physical_range(source, starts, first, candidate[-1], offset)
    if lines is None or (not detailed and not lines[2]):
        return None
    start, end, isolated = lines
    row = (kind, name, start, end)
    if not detailed or kind == "import":
        return offset + first.start_byte, row
    details = {} if isolated else {"isolated": False}
    if start != end:
        token = node.child_by_field_name("name")
        if language in {".js", ".ts", ".tsx"} and node.type == "assignment_expression":
            token = _js_export_name(node)
        if token is not None and token.text in (name.encode(), b"r#" + name.encode()):
            name_line = bisect_right(starts, offset + token.start_byte)
            if start < name_line <= end:
                details["name_line"] = name_line
    if kind == "method":
        from .member_owner import member_owner
        owner = member_owner(node, language)
        if owner is not None:
            owner_name = owner.text.decode("utf-8").removeprefix("r#")
            if owner_name.replace("$", "_").isidentifier():
                details.update(owner=owner_name, owner_line=bisect_right(starts, offset + owner.start_byte))
    return offset + first.start_byte, (*row, details) if details else row


def outline(suffix: str, source: bytes, *, detailed=False) -> list[tuple] | None:
    """By default return isolated declarations. The inventory can also locate types and shared lines."""
    if not isinstance(suffix, str) or not isinstance(source, bytes):
        return None
    suffix = suffix.lower()
    if suffix not in _GRAMMARS:
        return None
    try:
        source.decode("utf-8")
        source = source.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
        if suffix == ".m" and _OBJC_SOURCE.search(source.decode("utf-8")):
            suffix = ".mm"
        root, source = _parse(suffix, source)
        starts = [0]
        starts.extend(index + 1 for index, byte in enumerate(source) if byte == 10)
        found = []
        pending = [(root, suffix, 0)]
        while pending:
            node, language, offset = pending.pop()
            if language in web.COMPONENTS and (embedded := web.embedded(node)):
                inner, body = embedded
                subtree, _ = _parse(inner, body.text)
                pending.append((subtree, inner, offset + body.start_byte))
                continue
            candidate = _symbol(node, language, detailed)
            if candidate and (location := _location(node, candidate, language, source, starts, offset, detailed)):
                found.append(location)
            pending.extend((child, language, offset) for child in reversed(node.named_children))
        found.sort(key=lambda entry: entry[0])
        return [row for _, row in found]
    except (ImportError, AttributeError, RuntimeError, TypeError, ValueError, OSError):
        return None
