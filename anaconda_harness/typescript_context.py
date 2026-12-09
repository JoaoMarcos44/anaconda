"""Select top-level declarations using optional syntax parsers."""
from bisect import bisect_right
from itertools import takewhile
import json
import os
from pathlib import Path
import re
import sys
import sysconfig
import time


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


# Exact paths with known package declarations. Unknown implicit names are left out.
_GO_STANDARD_NAMES = {
    path: path.rsplit(b"/", 1)[-1]
    for path in b"""
        archive/tar archive/zip bufio bytes cmp compress/bzip2 compress/flate compress/gzip compress/lzw
        compress/zlib container/heap container/list container/ring context crypto crypto/aes crypto/cipher
        crypto/ecdh crypto/ecdsa crypto/ed25519 crypto/hmac crypto/md5 crypto/rand crypto/rsa crypto/sha1
        crypto/sha256 crypto/sha512 crypto/subtle crypto/tls crypto/x509 database/sql database/sql/driver
        debug/buildinfo embed encoding encoding/asn1 encoding/base32 encoding/base64 encoding/binary
        encoding/csv encoding/gob encoding/hex encoding/json encoding/pem encoding/xml errors expvar
        flag fmt go/ast go/build go/constant go/format go/parser go/printer go/scanner go/token go/types
        hash hash/adler32 hash/crc32 hash/crc64 hash/fnv hash/maphash html html/template image image/color
        image/draw image/gif image/jpeg image/png index/suffixarray io io/fs io/ioutil iter log log/slog
        maps math math/big math/bits math/cmplx math/rand mime mime/multipart net net/http net/http/httptest
        net/netip net/smtp net/textproto net/url os os/exec os/signal os/user path path/filepath reflect
        regexp regexp/syntax runtime runtime/debug runtime/metrics runtime/pprof runtime/trace slices sort
        strconv strings sync sync/atomic syscall testing testing/fstest testing/quick text/scanner
        text/tabwriter text/template time unicode unicode/utf16 unicode/utf8 unsafe
    """.split()
} | {b"math/rand/v2": b"rand"}

_GO_PARAMETERS = {"parameter_declaration", "variadic_parameter_declaration"}
_GO_NAMED_BINDINGS = _GO_PARAMETERS | {"type_parameter_declaration", "var_spec", "const_spec", "type_spec", "type_alias"}
_GO_SHORT_DECLARATION_SCOPES = {
    "block", "if_statement", "for_statement", "expression_switch_statement", "type_switch_statement",
    "expression_case", "type_case", "communication_case", "default_case",
}


def _named_nodes(node, *, skip_children_of=None):
    pending = [node]
    while pending:
        child = pending.pop()
        yield child
        if child.type != skip_children_of:
            pending.extend(child.named_children)


def _go_bound_names(node):
    if node.type in _GO_NAMED_BINDINGS:
        return [name.text for name in node.children_by_field_name("name")
                if name.type in {"identifier", "type_identifier"}]
    if node.type == "type_switch_statement":
        bindings = node.child_by_field_name("alias")
    elif node.type in {"short_var_declaration", "range_clause", "receive_statement"} and any(
        child.type == ":=" for child in node.children
    ):
        bindings = node.child_by_field_name("left")
    else:
        return ()
    return () if bindings is None else [name.text for name in bindings.named_children if name.type == "identifier"]


def _go_shadow_span(node, body):
    parent = node.parent
    if node.type in _GO_PARAMETERS and parent.type == "parameter_list" and parent.parent.type == "func_literal":
        closure_body = parent.parent.child_by_field_name("body")
        return closure_body.start_byte, closure_body.end_byte
    if node.type == "short_var_declaration":
        while parent.type in {"statement_list", "labeled_statement", "for_clause"}:
            parent = parent.parent
        if parent.type in _GO_SHORT_DECLARATION_SCOPES:
            return node.end_byte, parent.end_byte
    if ((node.type == "range_clause" and parent.type == "for_statement")
            or (node.type == "receive_statement" and parent.type == "communication_case")):
        return node.end_byte, parent.end_byte
    # Unknown boundaries keep the original whole-body shadow.
    return body.start_byte, body.end_byte


def _go_qualifiers(nodes):
    for node in nodes:
        if node.type == "qualified_type":
            package = node.child_by_field_name("package")
            yield package.text, package.start_byte
        elif node.type == "selector_expression":
            operand = node.child_by_field_name("operand")
            if operand.type == "identifier":
                yield operand.text, operand.start_byte


def _go_shadow_spans(signature, body, body_nodes):
    shadow_spans = {}
    for node in signature:
        for name in _go_bound_names(node):
            shadow_spans.setdefault(name, []).append((body.start_byte, body.end_byte))
    for node in body_nodes:
        names = _go_bound_names(node)
        if names:
            span = _go_shadow_span(node, body)
            for name in names:
                shadow_spans.setdefault(name, []).append(span)
    return shadow_spans


def _go_unshadowed(references, shadow_spans):
    return {name for name, offset in references
            if not any(start <= offset < end for start, end in shadow_spans.get(name, ()))}


def _go_import_name(spec):
    name = spec.child_by_field_name("name")
    if name is not None:
        return name.text if name.type == "package_identifier" else None
    return _GO_STANDARD_NAMES.get(spec.child_by_field_name("path").text[1:-1])


def _go_import_matches(root, used):
    matches = {}
    for declaration in root.named_children:
        if declaration.type == "import_declaration":
            for spec in _named_nodes(declaration):
                if spec.type == "import_spec" and (name := _go_import_name(spec)) in used:
                    row_node = declaration if spec.parent == declaration else spec
                    matches.setdefault(name, []).append(row_node)
    return matches


def _go_direct_calls(body):
    for node in _named_nodes(body, skip_children_of="func_literal"):
        if node.type == "call_expression":
            callee = node.child_by_field_name("function")
            if callee.type == "identifier":
                yield callee.text, callee.start_byte


def _go_dependency_lines(source, root, declarations, target, body, starts, type_declaration=None):
    signature = [node for child in target.named_children if child != body for node in _named_nodes(child)]
    body_nodes = list(_named_nodes(body))
    shadow_spans = _go_shadow_spans(signature, body, body_nodes)
    type_parameters = {name for node in signature if node.type == "type_parameter_declaration"
                       for name in _go_bound_names(node)}
    used = {name for name, _ in _go_qualifiers(signature) if name not in type_parameters}
    if type_declaration is not None:
        type_nodes = list(_named_nodes(type_declaration))
        type_parameters = {name for node in type_nodes if node.type == "type_parameter_declaration"
                           for name in _go_bound_names(node)}
        used.update(name for name, _ in _go_qualifiers(type_nodes) if name not in type_parameters)
    used.update(_go_unshadowed(_go_qualifiers(body_nodes), shadow_spans))
    imports = _go_import_matches(root, used)
    if imports:
        return {line for nodes in imports.values() if len(nodes) == 1
                for line in _isolated_node_lines(source, nodes[0], starts)}

    calls = _go_unshadowed(_go_direct_calls(body), shadow_spans) - {b"init", b"_"}
    helpers = [node for name, node in declarations if node != target and name in calls]
    if len(helpers) != 1:
        return ()
    helper, = helpers
    if helper.type != "function_declaration" or helper.child_by_field_name("body") is None:
        return ()
    return _isolated_node_lines(source, helper, starts)


def _go_receiver_name(node):
    receiver = node.child_by_field_name("receiver")
    if receiver is None or len(receiver.named_children) != 1:
        return None
    parameter, = receiver.named_children
    if parameter.type != "parameter_declaration" or len(parameter.children_by_field_name("name")) > 1:
        return None
    kind = parameter.child_by_field_name("type")
    if kind is not None and kind.type == "pointer_type" and len(kind.named_children) == 1:
        kind, = kind.named_children
    if kind is not None and kind.type == "generic_type":
        kind = kind.child_by_field_name("type")
    return kind.text if kind is not None and kind.type == "type_identifier" else None


def _go_receiver_shadowed(root, owner, target_spec):
    if _go_import_matches(root, {owner}) or any(
        owner in _go_bound_names(node) for node in _named_nodes(root) if node != target_spec
    ):
        return True
    for node in root.named_children:
        if node.type != "method_declaration":
            continue
        receiver = node.child_by_field_name("receiver")
        if receiver is not None and any(
            argument.text == owner for part in _named_nodes(receiver) if part.type == "type_arguments"
            for argument in _named_nodes(part) if argument.type == "type_identifier"
        ):
            return True
    return False


def _selected_go_method_lines(source, root, declarations, symbol, starts):
    parts = symbol.split(b".")
    if len(parts) != 2:
        return [], []
    owner, name = parts
    types = [(declaration, spec) for declaration in root.named_children if declaration.type == "type_declaration"
             for spec in declaration.named_children if spec.type in {"type_spec", "type_alias"}
             and (identifier := spec.child_by_field_name("name")) is not None and identifier.text == owner]
    methods = [node for method_name, node in declarations
               if method_name == name and node.type == "method_declaration" and _go_receiver_name(node) == owner]
    if len(types) != 1 or len(methods) != 1:
        return [], []
    declaration, spec = types[0]
    underlying = spec.child_by_field_name("type")
    if (spec.type != "type_spec" or len(declaration.named_children) != 1
            or underlying is None or underlying.type == "interface_type"
            or _go_receiver_shadowed(root, owner, spec)):
        return [], []
    node, = methods
    body = node.child_by_field_name("body")
    if body is None:
        return [], []
    type_lines = _isolated_node_lines(source, declaration, starts)
    method_lines = _isolated_node_lines(source, node, starts)
    if not type_lines or not method_lines:
        return [], []
    lines = sorted(set(type_lines).union(method_lines))
    extras = _go_dependency_lines(source, root, declarations, node, body, starts, declaration)
    return lines, sorted(set(lines).union(extras))


def _selected_go_lines(source, symbol):
    from tree_sitter import Language, Parser
    from tree_sitter_go import language

    root = Parser(Language(language())).parse(source).root_node
    if root.has_error:
        return [], []
    declarations = [(name.text, node) for node in root.named_children
                    if node.type in {"function_declaration", "method_declaration"}
                    and (name := node.child_by_field_name("name")) is not None]
    if b"." in symbol:
        return _selected_go_method_lines(source, root, declarations, symbol, _line_starts(source))
    matches = [node for name, node in declarations if name == symbol]
    if len(matches) != 1:
        return [], []
    node, = matches
    body = node.child_by_field_name("body")
    if node.type != "function_declaration" or body is None:
        return [], []
    starts = _line_starts(source)
    lines = list(_isolated_node_lines(source, node, starts))
    if not lines:
        return [], []
    return lines, sorted(set(lines).union(_go_dependency_lines(source, root, declarations, node, body, starts)))


def _selected_rust_lines(source, symbol):
    from tree_sitter import Language, Parser
    from tree_sitter_rust import language

    root = Parser(Language(language())).parse(source).root_node
    if root.has_error:
        return [], []
    symbol = symbol.removeprefix(b"r#")
    matches = [node for node in root.named_children if node.type == "function_item"
               and node.child_by_field_name("name").text.removeprefix(b"r#") == symbol]
    if len(matches) != 1:
        return [], []
    node, = matches
    if node.child_by_field_name("body") is None:
        return [], []
    for parameter in node.child_by_field_name("parameters").named_children:
        pattern = parameter.child_by_field_name("pattern")
        if parameter.type == "self_parameter" or (pattern is not None and pattern.text == b"self"):
            return [], []

    first, previous = node, node.prev_named_sibling
    while previous is not None and previous.type in {"attribute_item", "line_comment", "block_comment"}:
        if previous.type == "attribute_item":
            first = previous
        previous = previous.prev_named_sibling
    lines = list(_isolated_node_lines(source, node, _line_starts(source), first=first,
                                      trailing=("line_comment", "block_comment", ";")))
    return lines, lines


def _ts_import_bindings(statement):
    for clause in statement.named_children:
        if clause.type not in {"import_clause", "import_require_clause"}:
            continue
        for entry in clause.named_children:
            if entry.type == "identifier":
                yield entry.text
            elif entry.type == "namespace_import":
                yield from (name.text for name in entry.named_children if name.type == "identifier")
            elif entry.type == "named_imports":
                for specifier in entry.named_children:
                    name = specifier.child_by_field_name("alias") or specifier.child_by_field_name("name")
                    if name is not None and name.type == "identifier":
                        yield name.text


def _ts_line_groups(root, starts):
    group, last = [], 0
    for node in root.children:
        span = _lines_for_node(node, starts)
        if not span:
            continue
        if group and span[0] > last:
            yield group
            group = []
        group.append((node, span))
        last = span[-1]
    if group:
        yield group


def _ts_import_lines(root, selected_starts, starts):
    lines = set()
    allowed = {"import_statement", "comment", "empty_statement", ";"}
    for group in _ts_line_groups(root, starts):
        if not any(node.start_byte in selected_starts for node, _ in group) or any(
            node.type not in allowed for node, _ in group
        ):
            continue
        included = {line for node, span in group if node.type == "import_statement" for line in span}
        first_span, last_span = group[0][1], group[-1][1]
        # A comment sharing a line must fit entirely inside the original import lines.
        if len(included) == last_span[-1] - first_span[0] + 1:
            lines.update(included)
    return lines


def _ts_relevant_imports(root, declarations, imports, starts, tsx):
    nodes = [node for declaration in declarations for node in _named_nodes(declaration)]
    if tsx and any(node.type.startswith("jsx_") for node in nodes):
        leading_comments = takewhile(lambda node: node.type == "comment", root.named_children)
        runtimes = {runtime for comment in leading_comments for runtime in re.findall(rb"@jsxRuntime\s+(\w+)", comment.text)}
        if runtimes != {b"automatic"}:
            return set()

    used = set()
    for node in nodes:
        if node.type not in {"identifier", "type_identifier", "shorthand_property_identifier"}:
            continue
        parent = node.parent
        if parent.type == "nested_type_identifier" and node == parent.child_by_field_name("name"):
            continue
        if parent.type in {"jsx_opening_element", "jsx_closing_element", "jsx_self_closing_element"}:
            if node.text[:1].islower():
                continue
        used.add(node.text)
    selected_starts = {statement.start_byte for statement in imports
                       if not (bindings := set(_ts_import_bindings(statement))) or bindings & used}
    return _ts_import_lines(root, selected_starts, starts) if selected_starts else set()


def _selected_lines(source, symbol, tsx, *, relevant=False):
    from tree_sitter import Language, Parser
    from tree_sitter_typescript import language_tsx, language_typescript

    grammar = language_tsx() if tsx else language_typescript()
    root = Parser(Language(grammar)).parse(source).root_node
    empty = ([], [], []) if relevant else ([], [])
    if root.has_error:
        return empty
    imports, declarations = [], []
    implementations = 0
    for statement in root.named_children:
        node = statement
        if node.type == "export_statement":
            node = node.child_by_field_name("declaration")
            if node is None:
                continue
        if node.type == "import_statement":
            imports.append(statement)
        elif node.type in {"function_signature", "function_declaration"}:
            name = node.child_by_field_name("name")
            if name is not None and name.text == symbol:
                declarations.append(statement)
                implementations += node.type == "function_declaration"
        elif node.type == "lexical_declaration" and node.children[0].type == "const":
            bindings = [child for child in node.named_children if child.type == "variable_declarator"]
            if len(bindings) != 1:
                continue
            name, value = (bindings[0].child_by_field_name(field) for field in ("name", "value"))
            if name is not None and name.text == symbol and value is not None and value.type in {
                "arrow_function", "function_expression"
            }:
                declarations.append(statement)
                implementations += 1
    if implementations != 1:
        return empty
    starts = _line_starts(source)

    def line_numbers(nodes):
        return {line for node in nodes for line in _lines_for_node(node, starts)}

    base = line_numbers(declarations)
    widest = sorted(base | line_numbers(imports))
    if relevant:
        needed = _ts_relevant_imports(root, declarations, imports, starts, tsx)
        return sorted(base), sorted(base | needed), widest
    return sorted(base), widest


def _parser_path(repo, grammar="tree_sitter_typescript"):
    """Use wheel locations in the running interpreter, with no CWD or .pth lookup."""
    repo = repo.resolve()
    roots = {Path(sysconfig.get_path(kind)).resolve() for kind in ("purelib", "platlib")}
    for root in sorted(roots):
        if root.is_relative_to(repo):
            continue
        for module in ("tree_sitter", grammar):
            package = root / module
            if repo.is_relative_to(package):
                break
            if not (package / "__init__.py").is_file() or package.resolve() != package or any(
                entry.resolve() != entry for entry in package.iterdir()
            ):
                break
        else:
            return str(root)


def typescript_excerpt(source, path, symbol, repo):
    """Return the target declarations with imports."""
    _, with_imports = typescript_excerpt_variants(source, path, symbol, repo)
    return with_imports


def typescript_excerpt_variants(source, path, symbol, repo, *, relevant=False):
    """Return target and all imports, optionally including relevant imports between them."""
    suffix = ".tsx" if Path(path).suffix.casefold() == ".tsx" else ".ts"
    return _excerpt_variants(source, suffix, symbol, repo, relevant=relevant)


def go_excerpt(source, symbol, repo):
    """Return a unique Go function or explicitly qualified method, with original lines."""
    rows, _ = go_excerpt_variants(source, symbol, repo)
    return rows


def go_excerpt_variants(source, symbol, repo):
    """Return the Go target and its expansion with imports or one direct same-file helper."""
    return _excerpt_variants(source, ".go", symbol, repo)


def rust_excerpt(source, symbol, repo):
    """Return a unique Rust free function with its outer attributes."""
    rows, _ = _excerpt_variants(source, ".rs", symbol, repo)
    return rows


_NATIVE_PARSERS = {".go": ("Go", "tree_sitter_go"), ".rs": ("Rust", "tree_sitter_rust")}


def _excerpt_variants(source, suffix, symbol, repo, *, relevant=False):
    from .processes import capture, temporary_workdir
    from .review import ProviderError
    from .slicing import physical_lines
    from .snapshot import MAX_FILE_BYTES

    count = 3 if relevant else 2
    empty = tuple({} for _ in range(count))
    data = source.encode("utf-8")
    if len(data) > MAX_FILE_BYTES:
        return empty
    lines = physical_lines(source)

    def read(stream):
        # Compact JSON needs at most six bytes per line index, plus list delimiters.
        limit = count * (6 * MAX_FILE_BYTES + 3)
        raw = stream.read(limit + 1)
        variants = json.loads(raw) if len(raw) <= limit else None
        if not isinstance(variants, list) or len(variants) != count or any(
            not isinstance(numbers, list) or any(type(line) is not int or not 1 <= line <= len(lines) for line in numbers)
            for numbers in variants
        ):
            raise ValueError("Linhas do recorte inválidas.")
        numbered = [set(numbers) for numbers in variants]
        if (numbered[-1] and not numbered[0]) or any(
            not smaller <= larger for smaller, larger in zip(numbered, numbered[1:])
        ):
            raise ValueError("Linhas do recorte inválidas.")
        return tuple({line: lines[line - 1] for line in sorted(numbers)} for numbers in numbered)

    try:
        label, grammar = _NATIVE_PARSERS.get(suffix, ("TypeScript", None))
        parser_path = _parser_path(repo, grammar) if grammar else _parser_path(repo)
        if not parser_path:
            return empty
        env = {key: value for key, value in os.environ.items() if key.upper() in {"SYSTEMROOT", "WINDIR"}}
        argv = [sys.executable, "-I", "-S", "-B", str(Path(__file__).resolve()), suffix, symbol, parser_path]
        if relevant:
            argv.append("--relevant")
        with temporary_workdir(prefix=f"anaconda-{label.lower()}-") as work:
            return capture(argv, work, data, read, time.monotonic() + 5, label=label, env=env)
    except (OSError, ProviderError, ValueError, RecursionError):
        return empty


if __name__ == "__main__":
    suffix, symbol, parser_path, *mode = sys.argv[1:]
    sys.path.append(parser_path)
    data, name = sys.stdin.buffer.read(), symbol.encode("utf-8")
    if suffix == ".go":
        rows = _selected_go_lines(data, name)
    elif suffix == ".rs":
        rows = _selected_rust_lines(data, name)
    else:
        rows = _selected_lines(data, name, suffix == ".tsx", relevant=mode == ["--relevant"])
    print(json.dumps(rows, separators=(",", ":")))
