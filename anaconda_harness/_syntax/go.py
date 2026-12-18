"""Go declaration lookup, receiver context and unresolved references."""
from __future__ import annotations

from .common import (
    _MAX_HOMONYMS, _bounded_writers, _closure, _isolated_node_lines, _line, _line_starts, _named_nodes,
    _partial_seeds, _statement_of, _typed_or_plain, _value_kind, _write_lines,
)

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


_GO_FUNCTIONS = {"function_declaration", "method_declaration"}
_GO_SPECS = {"type_spec", "type_alias", "const_spec", "var_spec"}


def _go_split_function(node):
    body = node.child_by_field_name("body") if node.type in _GO_FUNCTIONS else None
    if body is None:
        return None, None, None
    signature = [part for child in node.named_children if child != body for part in _named_nodes(child)]
    body_nodes = list(_named_nodes(body))
    return signature, body_nodes, _go_shadow_spans(signature, body, body_nodes)


def _go_binding_offsets(nodes):
    for node in nodes:
        if node.type in _GO_NAMED_BINDINGS:
            yield from (name.start_byte for name in node.children_by_field_name("name"))
        elif _go_bound_names(node):
            bindings = node.child_by_field_name("alias" if node.type == "type_switch_statement" else "left")
            yield from (name.start_byte for name in bindings.named_children)


def _go_references(node):
    nodes = list(_named_nodes(node))
    type_parameters = {name for part in nodes if part.type == "type_parameter_declaration"
                       for name in _go_bound_names(part)}
    signature, body_nodes, spans = _go_split_function(node)
    if signature is None:
        return {part.text for part in nodes if part.type in {"identifier", "type_identifier"}} - type_parameters
    bindings = set(_go_binding_offsets(body_nodes))
    names = [(part.text, part.start_byte) for part in body_nodes
             if part.type in {"identifier", "type_identifier"} and part.start_byte not in bindings]
    return _go_unshadowed(names, spans) | (
        {part.text for part in signature if part.type == "type_identifier"} - type_parameters)


def _go_packages(node):
    nodes = list(_named_nodes(node))
    type_parameters = {name for part in nodes if part.type == "type_parameter_declaration"
                       for name in _go_bound_names(part)}
    signature, body_nodes, spans = _go_split_function(node)
    if signature is None:
        return {name for name, _ in _go_qualifiers(nodes)} - type_parameters
    used = {name for name, _ in _go_qualifiers(signature)} - type_parameters
    return used | _go_unshadowed(_go_qualifiers(body_nodes), spans)


def _go_definitions(root):
    definitions = {}
    for node in root.named_children:
        if node.type == "function_declaration":
            entries = [(name, node, True) for name in node.children_by_field_name("name")]
        elif node.type in {"type_declaration", "const_declaration", "var_declaration"}:
            specs = [spec for spec in _named_nodes(node) if spec.type in _GO_SPECS
                     and node in (spec.parent, spec.parent.parent)]
            entries = [(name, _go_definition_node(node, specs, spec), False)
                       for spec in specs for name in spec.children_by_field_name("name")]
        else:
            continue
        for name, definition, function in entries:
            definitions.setdefault(name.text, []).append((definition, function))
    return definitions


def _go_definition_node(declaration, specs, spec):
    """A grouped spec stands alone unless an implicit const value repeats an earlier one."""
    if len(specs) == 1 or (declaration.type == "const_declaration"
                           and any(item.child_by_field_name("value") is None for item in specs)):
        return declaration
    return spec


def _go_top(node):
    while node.parent is not None and node.parent.parent is not None:
        node = node.parent
    return node


def _go_node_lines(source, node, starts):
    if node.type not in _GO_SPECS or node.parent.type == "source_file":
        return _isolated_node_lines(source, node, starts)
    declaration = _go_top(node)
    span = _isolated_node_lines(source, node, starts)
    return {*span, _line(declaration, starts)} if span else _isolated_node_lines(source, declaration, starts)


def _go_closure_lines(source, root, starts, seeds, *, hidden=(), skip=()):
    """Lines of seeds and their same-file closure; `hidden` seeds only lend their names (their lines come apart)."""
    closure = _closure([*seeds, *hidden], _go_references, _go_definitions(root), skip)
    included = [node for node, _ in seeds] + closure
    lines = set()
    for node in included:
        span = _go_node_lines(source, node, starts)
        if not span:
            return None
        lines.update(span)
    named = included + [node for node, _ in hidden]
    imports = _go_import_matches(root, {name for node in named for name in _go_packages(node)})
    lines.update(line for nodes in imports.values() if len(nodes) == 1
                 for line in _isolated_node_lines(source, nodes[0], starts))
    return lines


def _go_sibling_methods(root, owner, target):
    receiver = target.child_by_field_name("receiver")
    names = [name.text for parameter in receiver.named_children for name in parameter.children_by_field_name("name")]
    if not names:
        return []
    used = {node.child_by_field_name("field").text for node in _named_nodes(target.child_by_field_name("body"))
            if node.type == "selector_expression" and node.child_by_field_name("operand").text == names[0]}
    return [node for node in root.named_children if node.type == "method_declaration" and node != target
            and _go_receiver_name(node) == owner and node.child_by_field_name("name").text in used]


_GO_WRITING_BUILTINS = {b"delete", b"copy", b"clear"}


def _receiver_variable(node):
    receiver = node.child_by_field_name("receiver")
    names = [name.text for parameter in receiver.named_children for name in parameter.children_by_field_name("name")]
    return names[0] if len(names) == 1 else None


def _go_field_base(expression, receiver):
    """Return the receiver field at the root of an index, slice or selector chain."""
    while expression is not None:
        if expression.type == "selector_expression":
            operand = expression.child_by_field_name("operand")
            if operand.type == "identifier" and operand.text == receiver:
                return expression.child_by_field_name("field").text
            expression = operand
        elif expression.type in {"index_expression", "slice_expression", "parenthesized_expression"}:
            expression = expression.child_by_field_name("operand") or expression.named_children[0]
        else:
            return None
    return None


def _go_part_writes(part, receiver):
    """Receiver fields one statement-level part writes."""
    if part.type in {"assignment_statement", "inc_statement", "dec_statement"}:
        targets = part.child_by_field_name("left") or part.named_children[0]
        expressions = targets.named_children if targets.type == "expression_list" else [targets]
        return {_go_field_base(expression, receiver) for expression in expressions} - {None}
    if part.type == "call_expression" and part.child_by_field_name("function").text in _GO_WRITING_BUILTINS:
        arguments = part.child_by_field_name("arguments").named_children
        return {_go_field_base(arguments[0], receiver)} - {None} if arguments else set()
    return set()


def _go_written_fields(node):
    receiver, body = _receiver_variable(node), node.child_by_field_name("body")
    if receiver is None or body is None:
        return set()
    return {field for part in _named_nodes(body) for field in _go_part_writes(part, receiver)}


def _go_write_units(node, fields):
    body, receiver = node.child_by_field_name("body"), _receiver_variable(node)
    return [_statement_of(part, body) for part in _named_nodes(body) if _go_part_writes(part, receiver) & fields]


def _go_assigned_fields(part):
    """Fields assigned through any variable, as constructors do on the value they build."""
    if part.type not in {"assignment_statement", "inc_statement", "dec_statement"}:
        return set()
    targets = part.child_by_field_name("left") or part.named_children[0]
    return {expression.child_by_field_name("field").text for expression in (
        targets.named_children if targets.type == "expression_list" else [targets])
        if expression.type == "selector_expression"}


def _go_constructor_units(node, owner, fields):
    body, units = node.child_by_field_name("body"), []
    for part in _named_nodes(body):
        if _go_assigned_fields(part) & fields:
            units.append(_statement_of(part, body))
        elif part.type == "composite_literal" and (kind := part.child_by_field_name("type")) is not None \
                and _go_type_name(kind) == owner:
            elements = part.child_by_field_name("body").named_children
            if any(element.type != "keyed_element" for element in elements):
                units.append(_statement_of(part, body))
            units += [element for element in elements if element.type == "keyed_element"
                      and element.named_children[0].text in fields]
    return units


def _go_receiver_reads(node):
    receiver, body = _receiver_variable(node), node.child_by_field_name("body")
    if receiver is None or body is None:
        return set()
    return {part.child_by_field_name("field").text for part in _named_nodes(body)
            if part.type == "selector_expression" and part.child_by_field_name("operand").text == receiver}


def _go_field_writers(root, owner, target):
    if _receiver_variable(target) is None:
        return []
    read = _go_receiver_reads(target)
    methods = [node for node in root.named_children if node.type == "method_declaration" and node != target
               and _go_receiver_name(node) == owner]
    return _bounded_writers([(node, _go_written_fields(node)) for node in methods], read)


def _go_returns(result, owner):
    kinds = [result] if result.type != "parameter_list" else [
        parameter.child_by_field_name("type") for parameter in result.named_children]
    for kind in kinds:
        if _go_type_name(kind) == owner:
            return True
    return False


def _go_constructors(root, owner):
    for node in root.named_children:
        result, body = node.child_by_field_name("result"), node.child_by_field_name("body")
        if node.type == "function_declaration" and result is not None and body is not None and _go_returns(
            result, owner
        ) and any(part.type == "composite_literal" and (kind := part.child_by_field_name("type")) is not None
                  and _go_type_name(kind) == owner for part in _named_nodes(body)):
            yield node


def _go_receiver_name(node):
    receiver = node.child_by_field_name("receiver")
    if receiver is None or len(receiver.named_children) != 1:
        return None
    parameter, = receiver.named_children
    if parameter.type != "parameter_declaration" or len(parameter.children_by_field_name("name")) > 1:
        return None
    return _go_type_name(parameter.child_by_field_name("type"))


def _go_type_name(kind):
    if kind is not None and kind.type == "pointer_type" and len(kind.named_children) == 1:
        kind, = kind.named_children
    if kind is not None and kind.type == "generic_type":
        kind = kind.child_by_field_name("type")
    return kind.text if kind is not None and kind.type == "type_identifier" else None


def _go_field_types(root, owner):
    for declaration in root.named_children:
        for spec in declaration.named_children if declaration.type == "type_declaration" else ():
            kind = spec.child_by_field_name("type")
            if spec.type == "type_spec" and spec.child_by_field_name("name").text == owner                     and kind is not None and kind.type == "struct_type":
                return {name.text: field.child_by_field_name("type") for fields in kind.named_children
                        for field in fields.named_children if field.type == "field_declaration"
                        for name in field.children_by_field_name("name")}
    return {}


def _go_typed_bindings(node, body):
    rebound = {name for part in _named_nodes(body) for name in _go_bound_names(part)}
    lists = [node.child_by_field_name(field) for field in ("receiver", "parameters")]
    return {name.text: parameter.child_by_field_name("type") for names in lists if names is not None
            for parameter in names.named_children if parameter.type in _GO_PARAMETERS
            for name in parameter.children_by_field_name("name") if name.text not in rebound}


def _go_operand_type(operand, bindings, fields, receiver):
    """Declared type of a call receiver: its name, b"" when not a plain named type, None when unknown."""
    if operand.type == "identifier" and operand.text in bindings:
        return _go_type_name(bindings[operand.text]) or b""
    if operand.type == "selector_expression" and receiver in bindings:
        base, field = operand.child_by_field_name("operand"), operand.child_by_field_name("field").text
        if base.type == "identifier" and base.text == receiver and field in fields:
            return _go_type_name(fields[field]) or b""
    return None


def _go_called_methods(root, target):
    """Same-file methods the target calls, by receiver type; None when an untyped call is too ambiguous."""
    methods = {}
    for node in root.named_children:
        if node.type == "method_declaration" and node != target:
            methods.setdefault(node.child_by_field_name("name").text, []).append(node)
    body = target.child_by_field_name("body")
    bindings = _go_typed_bindings(target, body)
    owner = _go_receiver_name(target) if target.type == "method_declaration" else None
    fields = _go_field_types(root, owner) if owner else {}
    receiver = _receiver_variable(target) if owner else None
    selectors = [function for part in _named_nodes(body) if part.type == "call_expression"
                 and (function := part.child_by_field_name("function")).type == "selector_expression"]
    packages = _go_import_matches(root, {selector.child_by_field_name("operand").text for selector in selectors})
    called = []
    for selector in selectors:
        operand, name = selector.child_by_field_name("operand"), selector.child_by_field_name("field").text
        if operand.type == "identifier" and operand.text in packages and operand.text not in bindings:
            continue
        kind, candidates = _go_operand_type(operand, bindings, fields, receiver), methods.get(name, [])
        if kind is None and len(candidates) > _MAX_HOMONYMS:
            return None
        called += [node for node in candidates if kind is None or _go_receiver_name(node) == kind]
    return called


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
    if not types and len(methods) == 1:
        return _go_detached_method_lines(source, root, methods[0], owner, starts)
    if len(types) != 1 or len(methods) != 1:
        return [], []
    declaration, spec = types[0]
    underlying = spec.child_by_field_name("type")
    if (spec.type != "type_spec" or underlying is None or underlying.type == "interface_type"
            or _go_receiver_shadowed(root, owner, spec)):
        return [], []
    node, = methods
    body = node.child_by_field_name("body")
    if body is None:
        return [], []
    grouped = len(declaration.named_children) != 1
    # A grouped `type ( ... )` spec stands for its declaration: its own lines plus the `type (` line.
    type_node = spec if grouped else declaration
    type_lines = _go_node_lines(source, spec, starts) if grouped else _isolated_node_lines(source, declaration, starts)
    method_lines = _isolated_node_lines(source, node, starts)
    if not type_lines or not method_lines:
        return [], []
    called = _go_called_methods(root, node)
    whole = [*_go_sibling_methods(root, owner, node), *(called or ())]
    read = set().union(*(_go_receiver_reads(method) for method in [node, *whole] if _go_receiver_name(method) == owner))
    lean = _go_kept_fields(source, type_node, underlying, read, starts)
    if lean is not None and grouped:
        lean = (lean[0] | {_line(declaration, starts)}, lean[1])
    core = sorted(set(method_lines) | (set(type_lines) if lean is None else lean[0]))
    if called is None:
        return core, []
    partial = _go_partial_writers(source, root, owner, node, whole, read, starts)
    if partial is None:
        return core, []
    type_seeds = [(type_node, True)] if lean is None else [(field, True) for field in lean[1]]
    seeds = [(node, True), *type_seeds, *((method, False) for method in whole)]
    hidden = [seed for function, lines in partial for seed in _partial_seeds(function, lines, starts)]
    expanded = _go_closure_lines(source, root, starts, seeds, hidden=hidden,
                                 skip=() if lean is None else (declaration.id, spec.id))
    # A proven method whose closure cannot be isolated reports no expansion, never a partial one.
    if expanded is None:
        return core, []
    return core, sorted(expanded.union(core, *(lines for _, lines in partial)))


def _go_detached_method_lines(source, root, node, owner, starts):
    """Receiver type declared in another file of the package (Go forbids foreign or interface receivers),
    pointer or value receiver alike: the unique method is proven on its own, the type comes as a dependency."""
    if _go_import_matches(root, {owner}) or node.child_by_field_name("body") is None:
        return [], []
    lines = list(_isolated_node_lines(source, node, starts))
    if not lines:
        return [], []
    called = _go_called_methods(root, node)
    if called is None:
        return lines, []
    whole = [*_go_sibling_methods(root, owner, node), *called]
    expanded = _go_closure_lines(source, root, starts, [(node, True), *((method, False) for method in whole)])
    return lines, [] if expanded is None else sorted(expanded.union(lines))


def _go_kept_fields(source, declaration, underlying, read, starts):
    """Struct header lines plus the fields read (and embedded ones); None when they are not on lines of their own."""
    if underlying.type != "struct_type" or not underlying.named_children:
        return None
    fields = underlying.named_children[0]
    if any(_line(field, starts) <= _line(fields, starts) for field in fields.named_children):
        return None
    kept = [field for field in fields.named_children if field.type == "field_declaration" and (
        not (names := field.children_by_field_name("name")) or any(name.text in read for name in names))]
    spans = [_isolated_node_lines(source, field, starts) for field in kept]
    if not all(spans):
        return None
    header = range(_line(declaration, starts), _line(fields, starts) + 1)
    return {*header, *(line for span in spans for line in span)}, kept


def _go_partial_writers(source, root, owner, target, whole, read, starts):
    """Writers and constructors not sent whole, as `(function, lines)`; None when one shares its lines."""
    shown = {method.id for method in whole}
    found = [(writer, _go_write_units(writer, read)) for writer in _go_field_writers(root, owner, target)
             if writer.id not in shown]
    found += [(function, _go_constructor_units(function, owner, read)) for function in _go_constructors(root, owner)]
    partial = []
    for function, units in found:
        if not units:
            continue
        if not _isolated_node_lines(source, function, starts):
            return None
        partial.append((function, _write_lines(function, units, starts)))
    return partial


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
    called = _go_called_methods(root, node)
    if called is None:
        return lines, []
    expanded = _go_closure_lines(source, root, starts, [(node, True), *((method, False) for method in called)])
    return lines, [] if expanded is None else sorted(expanded)


_GO_BUILTINS = set(b"""
    any bool byte comparable complex64 complex128 error float32 float64 int int8 int16 int32 int64 rune string
    uint uint8 uint16 uint32 uint64 uintptr true false iota nil _ append cap clear close complex copy delete imag
    len make max min new panic print println real recover
""".split())


def _go_import_origins(root):
    """Every imported package name, and the import path of those outside the standard library."""
    names, origins = set(), {}
    for spec in (spec for node in root.named_children if node.type == "import_declaration"
                 for spec in _named_nodes(node) if spec.type == "import_spec"):
        path, alias = spec.child_by_field_name("path").text[1:-1], spec.child_by_field_name("name")
        name = alias.text if alias is not None else path.rsplit(b"/", 1)[-1]
        names.update({name, _go_import_name(spec)})
        if path not in _GO_STANDARD_NAMES and (alias is None or alias.type == "package_identifier"):
            origins[name] = path
    return names, origins


def _go_kind(node):
    return "tipo" if node.type in {"type_identifier", "qualified_type"} or (
        node.parent.type == "composite_literal" and node.parent.child_by_field_name("type") == node
    ) else _value_kind(node)


def _go_literal_key(node):
    parent = node.parent
    return parent.type == "literal_element" and parent.parent.type == "keyed_element" \
        and parent.parent.named_children[0] == parent


def _go_unresolved(nodes, root):
    local, (imported, origins) = _go_definitions(root), _go_import_origins(root)
    for node in nodes:
        references, packages = _go_references(node), _go_packages(node)
        generics = {name for part in _named_nodes(node) if part.type == "type_parameter_declaration"
                    for name in _go_bound_names(part)}
        for part in _named_nodes(node):
            if part.type in {"identifier", "type_identifier"}:
                if part.text in references and not _go_literal_key(part) and part.text not in (
                        local.keys() | imported | generics | _GO_BUILTINS):
                    yield part.text, _go_kind(part), b"", part.start_byte
            elif part.type in {"selector_expression", "qualified_type"}:
                package = part.named_children[0]
                if package.text in origins and package.text in packages:
                    yield part.named_children[-1].text, _go_kind(part), origins[package.text], part.start_byte


def _go_type_members(source, root, symbol, members, starts):
    types = [(declaration, spec) for declaration in root.named_children if declaration.type == "type_declaration"
             for spec in declaration.named_children if spec.type == "type_spec"
             and spec.child_by_field_name("name").text == symbol]
    if len(types) != 1:
        return None
    declaration, spec = types[0]
    kind = spec.child_by_field_name("type")
    if kind is None or kind.type not in {"struct_type", "interface_type"}:
        return None
    container = kind.named_children[0] if kind.type == "struct_type" and kind.named_children else kind
    parts = [part for part in container.named_children if part.type in {"field_declaration", "method_elem"}
             and {name.text for name in part.children_by_field_name("name")} & members]
    methods = [method for method in root.named_children if method.type == "method_declaration"
               and _go_receiver_name(method) == symbol and method.child_by_field_name("name").text in members]
    names = {name.text for part in parts for name in part.children_by_field_name("name")}
    if not members <= names | {method.child_by_field_name("name").text for method in methods}:
        return None
    seeds = [*((part, True) for part in parts), *((method, False) for method in methods)]
    lines = _go_closure_lines(source, root, starts, seeds, skip=(declaration.id,))
    if lines is None:
        return None
    return lines | set(range(_line(spec, starts), _line(container, starts) + 1)) | {_line(declaration, starts)}


def _go_plain_rows(source, root, symbol, starts):
    entries = [] if b"." in symbol else _go_definitions(root).get(symbol, [])
    if len(entries) == 1 and not entries[0][1]:
        return _go_closure_lines(source, root, starts, [(entries[0][0], True)]) or set()
    return set(_selected_go_lines(source, symbol)[1])


def _go_dependency_rows(source, root, symbol, starts, members=frozenset()):
    return _typed_or_plain(lambda name: _go_plain_rows(source, root, name, starts),
                           lambda name, wanted: _go_type_members(source, root, name, wanted, starts),
                           symbol, members) or set()
