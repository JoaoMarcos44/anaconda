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


_GO_FUNCTIONS = {"function_declaration", "method_declaration"}
_GO_SPECS = {"type_spec", "type_alias", "const_spec", "var_spec"}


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


_MAX_FIELD_WRITERS = 6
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


def _bounded_writers(writers, read):
    """Methods writing a field the target reads, unless the type has too many writers to stay cheap."""
    writers = [(node, fields) for node, fields in writers if fields]
    if len(writers) > _MAX_FIELD_WRITERS:
        return []
    return [node for node, fields in writers if fields & read]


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


_MAX_HOMONYMS = 3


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
_MUTATING_METHODS = {
    b"push", b"pop", b"insert", b"remove", b"clear", b"append", b"extend", b"truncate", b"retain", b"drain",
    b"dedup", b"swap", b"sort", b"sort_by", b"sort_by_key", b"sort_unstable", b"reverse", b"push_back",
    b"push_front", b"pop_back", b"pop_front", b"entry", b"get_mut", b"iter_mut", b"swap_remove", b"resize",
    b"fill", b"set", b"delete", b"add", b"shift", b"unshift", b"splice", b"copyWithin",
}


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


_TS_FUNCTIONS = {"function_declaration", "generator_function_declaration", "function_signature"}
_TS_TYPES = {"class_declaration", "abstract_class_declaration", "interface_declaration", "type_alias_declaration",
             "enum_declaration"}
_TS_CLASSES = {"class_declaration", "abstract_class_declaration"}
_TS_NAMES = {"identifier", "type_identifier", "shorthand_property_identifier"}
_TS_METHODS = {"method_definition", "method_signature", "abstract_method_signature"}


def _ts_declaration(statement):
    return statement.child_by_field_name("declaration") if statement.type == "export_statement" else statement


def _ts_definitions(root):
    definitions = {}
    for statement in root.named_children:
        node = _ts_declaration(statement)
        if node is None:
            continue
        if node.type in _TS_FUNCTIONS | _TS_TYPES:
            entries = [(node.child_by_field_name("name"), node.type in _TS_FUNCTIONS)]
        elif node.type in {"lexical_declaration", "variable_declaration"}:
            entries = [(declarator.child_by_field_name("name"), (value := declarator.child_by_field_name("value"))
                        is not None and value.type in {"arrow_function", "function_expression"})
                       for declarator in node.named_children if declarator.type == "variable_declarator"]
        else:
            continue
        for name, function in entries:
            if name is not None and name.type in {"identifier", "type_identifier"}:
                definitions.setdefault(name.text, []).append((statement, function))
    return definitions


def _ts_references(node):
    return {part.text for part in _named_nodes(node) if part.type in _TS_NAMES}


def _ts_member_names(node, owner):
    for part in _named_nodes(node):
        if part.type != "member_expression":
            continue
        target, member = part.child_by_field_name("object"), part.child_by_field_name("property")
        if member is not None and (target.type == "this" or (target.type == "identifier" and target.text == owner)):
            yield member.text


def _ts_this_field(expression):
    while expression is not None:
        if expression.type == "member_expression":
            target = expression.child_by_field_name("object")
            if target.type == "this":
                return expression.child_by_field_name("property").text
            expression = target
        elif expression.type in {"subscript_expression", "parenthesized_expression", "non_null_expression"}:
            expression = expression.child_by_field_name("object") or expression.named_children[0]
        else:
            return None
    return None


def _ts_part_write(part):
    if part.type in {"assignment_expression", "augmented_assignment_expression"}:
        return _ts_this_field(part.child_by_field_name("left"))
    if part.type == "update_expression" or part.type == "unary_expression" and part.children[0].text == b"delete":
        return _ts_this_field(part.child_by_field_name("argument"))
    if part.type == "call_expression" and (function := part.child_by_field_name("function")).type == \
            "member_expression" and function.child_by_field_name("property").text in _MUTATING_METHODS:
        return _ts_this_field(function.child_by_field_name("object"))
    return None


def _ts_written_fields(node):
    return {_ts_part_write(part) for part in _named_nodes(node)} - {None}


def _ts_field_writers(members, target, read):
    methods = [member for member in members if member.type == "method_definition" and member != target]
    return _bounded_writers([(member, _ts_written_fields(member)) for member in methods], read)


def _ts_write_units(method, fields):
    body = method.child_by_field_name("body")
    return [_statement_of(part, body) for part in _named_nodes(body) if _ts_part_write(part) in fields]


def _ts_parameter_fields(method):
    """Fields declared by constructor parameter properties (`private x`, `readonly y`)."""
    parameters = method.child_by_field_name("parameters")
    return {name.text for parameter in (parameters.named_children if parameters else ())
            if any(child.type in {"accessibility_modifier", "readonly", "override_modifier"} for child in parameter.children)
            and (name := parameter.child_by_field_name("pattern")) is not None}


def _ts_partial_methods(members, target, picked, used, fields, starts):
    """Writers and the constructor not sent whole, as `(method, lines)` with only the read-field writes."""
    shown, partial = {member.id for member in picked}, []
    writers = _ts_field_writers(members, target, used)
    if fields:
        writers += [member for member in members if member.type == "method_definition"
                    and member.child_by_field_name("name").text == b"constructor"]
    for method in writers:
        if method.id in shown or method.child_by_field_name("body") is None:
            continue
        shown.add(method.id)
        units = _ts_write_units(method, used)
        if units or _ts_parameter_fields(method) & fields:
            partial.append((method, _write_lines(method, units, starts)))
    return partial


def _ts_decorators(member):
    """Decorators written right before a class member, which tree-sitter keeps as its siblings."""
    decorators, sibling = [], member.prev_named_sibling
    while sibling is not None and sibling.type == "decorator":
        decorators.append(sibling)
        sibling = sibling.prev_named_sibling
    return decorators


def _ts_class_target(root, symbol, starts):
    owner, _, name = symbol.partition(b".")
    classes = [(statement, node) for statement in root.named_children
               if (node := _ts_declaration(statement)) is not None and node.type in _TS_CLASSES
               and (identifier := node.child_by_field_name("name")) is not None and identifier.text == owner]
    if b"." in name or len(classes) != 1:
        return None
    statement, node = classes[0]
    body = node.child_by_field_name("body")
    members = [member for member in body.named_children if member.child_by_field_name("name") is not None]
    targets = [member for member in members if member.type == "method_definition"
               and member.child_by_field_name("name").text == name and member.child_by_field_name("body") is not None]
    if len(targets) != 1:
        return None
    target, = targets
    own = [target, *(member for member in members if member.type == "method_signature"
                      and member.child_by_field_name("name").text == name)]
    own += [decorator for member in own for decorator in _ts_decorators(member)]
    used = set(_ts_member_names(target, owner))
    methods = {member.child_by_field_name("name").text for member in members if member.type in _TS_METHODS}
    picked = [member for member in members if member != target
              and member.child_by_field_name("name").text in used]
    partial = _ts_partial_methods(members, target, picked, used, used - methods, starts)
    header = [part for part in node.named_children if part != body]
    if statement.type == "export_statement":
        header += [part for part in statement.named_children if part.type == "decorator"]
    seeds = [*((part, True) for part in own), *((part, True) for part in header),
             *((decorator, True) for member in picked for decorator in _ts_decorators(member)),
             *((member, member.type not in _TS_METHODS) for member in picked),
             *(seed for method, lines in partial for seed in _partial_seeds(method, lines, starts))]
    lines = {*range(_line(statement, starts), _line(body, starts) + 1),
             *(line for part in own for line in _lines_for_node(part, starts))}
    return lines, seeds, owner, {line for _, span in partial for line in span}


def _ts_target(root, symbol, starts):
    """Return the target lines and closure seeds for a TS function or `Class.method`."""
    if b"." in symbol:
        return _ts_class_target(root, symbol, starts)
    declarations, implementations = [], 0
    for statement in root.named_children:
        node = _ts_declaration(statement)
        if node is None:
            continue
        if node.type in {"function_signature", "function_declaration"}:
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
        return None
    lines = {line for declaration in declarations for line in _lines_for_node(declaration, starts)}
    return lines, [(declaration, True) for declaration in declarations], None, set()


def _ts_closure(root, found, starts):
    core, seeds, owner, extra = found
    definitions = _ts_definitions(root)
    definitions.pop(owner, None)
    imports = [statement for statement in root.named_children
               if (node := _ts_declaration(statement)) is not None and node.type == "import_statement"]
    nodes = [node for node, _ in seeds] + _closure(seeds, _ts_references, definitions)
    closure = core | extra | {line for node in nodes if node.parent.type in {"program", "class_body"}
                      for line in _lines_for_node(node, starts)}
    return core, nodes, closure, imports


def _selected_lines(source, symbol, tsx, *, relevant=False):
    from tree_sitter import Language, Parser
    from tree_sitter_typescript import language_tsx, language_typescript

    grammar = language_tsx() if tsx else language_typescript()
    root = Parser(Language(grammar)).parse(source).root_node
    empty = ([], [], []) if relevant else ([], [])
    starts = _line_starts(source)
    found = None if root.has_error else _ts_target(root, symbol, starts)
    if found is None:
        return empty
    core, nodes, closure, imports = _ts_closure(root, found, starts)
    widest = sorted(closure | {line for node in imports for line in _lines_for_node(node, starts)})
    if relevant:
        needed = _ts_relevant_imports(root, nodes, imports, starts, tsx)
        return sorted(core), sorted(closure | needed), widest
    return sorted(core), widest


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


def _ts_import_origins(root):
    """Local import binding -> (exported name or None for a namespace, module text)."""
    origins = {}
    for statement in root.named_children:
        module = statement.child_by_field_name("source") if statement.type == "import_statement" else None
        clauses = [clause for clause in statement.named_children if clause.type == "import_clause"] if module else []
        for entry in (entry for clause in clauses for entry in clause.named_children):
            if entry.type == "identifier":
                origins[entry.text] = (entry.text, module.text[1:-1])
            elif entry.type == "namespace_import":
                origins.update((name.text, (None, module.text[1:-1])) for name in entry.named_children
                               if name.type == "identifier")
            elif entry.type == "named_imports":
                for specifier in entry.named_children:
                    name = specifier.child_by_field_name("name")
                    local = specifier.child_by_field_name("alias") or name
                    if name is not None and local.type == "identifier":
                        origins[local.text] = (name.text, module.text[1:-1])
    return origins


def _ts_kind(node):
    if node.type in {"type_identifier", "nested_type_identifier"} or node.parent.type == "new_expression":
        return "tipo"
    return _value_kind(node)


def _ts_unresolved(nodes, root):
    origins = _ts_import_origins(root)
    for part in (part for node in nodes for part in _named_nodes(node)):
        if part.type not in _TS_NAMES or part.text not in origins:
            continue
        name, origin = origins[part.text]
        if name is not None:
            yield name, _ts_kind(part), origin, part.start_byte
            continue
        parent, field = part.parent, {"member_expression": "property", "nested_type_identifier": "name"}
        if parent.type in field and parent.named_children[0] == part:
            yield parent.child_by_field_name(field[parent.type]).text, _ts_kind(parent), origin, part.start_byte


def _typed_or_plain(plain, typed, symbol, members):
    """Explicit members, or a dotted `Type.member` no plain target matches, select a type header and those members."""
    if members:
        return typed(symbol, members) or plain(symbol)
    found = plain(symbol)
    owner, dot, member = symbol.partition(b".")
    if found or not dot or not owner or not member or b"." in member:
        return found
    return typed(owner, {member}) or found


_TS_BODIES = {"class_body", "interface_body", "object_type", "enum_body"}


def _ts_member_name(member):
    if member.type == "property_identifier":
        return member.text
    name = member.child_by_field_name("name")
    return None if name is None else name.text


def _ts_type_members(root, symbol, members, starts):
    entries = [(statement, node) for statement in root.named_children
               if (node := _ts_declaration(statement)) is not None and node.type in _TS_TYPES
               and (name := node.child_by_field_name("name")) is not None and name.text == symbol]
    if len(entries) != 1:
        return None
    statement, node = entries[0]
    body = node.child_by_field_name("body") or node.child_by_field_name("value")
    if body is None or body.type not in _TS_BODIES:
        return None
    found = [member for member in body.named_children if _ts_member_name(member) in members]
    if {_ts_member_name(member) for member in found} != members:
        return None
    lines = {*range(_line(statement, starts), _line(body, starts) + 1),
             *(line for member in found for line in _lines_for_node(member, starts))}
    seeds = [*((part, True) for part in node.named_children if part != body),
             *((member, member.type not in _TS_METHODS) for member in found)]
    return lines, seeds, symbol, set()


def _ts_found(root, symbol, starts):
    found = _ts_target(root, symbol, starts)
    if found is not None:
        return found
    entries = _ts_definitions(root).get(symbol, [])
    if b"." in symbol or len(entries) != 1 or entries[0][1]:
        return None
    statement = entries[0][0]
    return set(_lines_for_node(statement, starts)), [(statement, True)], None, set()


def _ts_dependency_rows(root, symbol, starts, members=frozenset()):
    found = _typed_or_plain(lambda name: _ts_found(root, name, starts),
                            lambda name, wanted: _ts_type_members(root, name, wanted, starts), symbol, members)
    if found is None:
        return set()
    _, nodes, closure, imports = _ts_closure(root, found, starts)
    used = {name for node in nodes for name in _ts_references(node)}
    return closure | {line for statement in imports
                      if not (names := set(_ts_import_bindings(statement))) or names & used
                      for line in _lines_for_node(statement, starts)}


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


def _dependency_parser(suffix):
    from tree_sitter import Language, Parser

    if suffix == ".go":
        from tree_sitter_go import language
        return Parser(Language(language())), _go_dependency_rows, _go_unresolved
    if suffix == ".rs":
        from tree_sitter_rust import language
        return Parser(Language(language())), _rust_dependency_rows, _rust_unresolved
    from tree_sitter_typescript import language_tsx, language_typescript
    grammar = language_tsx() if suffix == ".tsx" else language_typescript()
    return Parser(Language(grammar)), (lambda _, *args: _ts_dependency_rows(*args)), _ts_unresolved


def _target_dependencies(source, suffix, root, starts, symbol, members, kinds):
    rows, unresolved = kinds
    selected = set() if root.has_error else rows(source, root, symbol, starts, frozenset(members))
    if not selected:
        return {"rows": [], "unresolved": []}
    nodes = list(_covered(root, selected, starts, _SKIPPED.get(suffix, {"import_statement"})))
    return {"rows": sorted(selected), "unresolved": _unresolved_entries(unresolved(nodes, root))}


def _dependencies(source, suffix, symbol, members=()):
    """Closure rows plus names it uses but the file does not define, as `[name, kind, origin]`."""
    parser, rows, unresolved = _dependency_parser(suffix)
    root, starts = parser.parse(source).root_node, _line_starts(source)
    return _target_dependencies(source, suffix, root, starts, symbol, members, (rows, unresolved))


_EMPTY_DEPENDENCIES = {"rows": [], "unresolved": []}


def _dependency_group(suffix, source, targets):
    """Parse one source once and resolve each `[name, members]` target in it."""
    try:
        parser, rows, unresolved = _dependency_parser(suffix)
        root, starts = parser.parse(source).root_node, _line_starts(source)
    except (ValueError, RecursionError):
        return [_EMPTY_DEPENDENCIES] * len(targets)
    results = []
    for name, members in targets:
        try:
            results.append(_target_dependencies(source, suffix, root, starts, name.encode("utf-8"),
                                                [member.encode("utf-8") for member in members], (rows, unresolved)))
        except (ValueError, RecursionError):
            results.append(_EMPTY_DEPENDENCIES)
    return results


def _dependency_batch(groups):
    return [_dependency_group(suffix, source.encode("utf-8"), targets) for suffix, source, targets in groups]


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
    """Return a unique Rust function or `Type.method` with its same-file dependencies."""
    _, rows = _excerpt_variants(source, ".rs", symbol, repo)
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
        # An empty wider variant means the target was proven but its closure was not.
        if (numbered[-1] and not numbered[0]) or any(
            larger and not smaller <= larger for smaller, larger in zip(numbered, numbered[1:])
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


_GRAMMARS = {".go": "tree_sitter_go", ".rs": "tree_sitter_rust", ".ts": "tree_sitter_typescript",
             ".tsx": "tree_sitter_typescript"}
_DEPENDENCY_KINDS = {"tipo", "constante", "chamada", "membro", "referência"}


def _dependency_suffix(path):
    suffix = Path(path).suffix.casefold()
    return suffix if suffix in _GRAMMARS else ".ts"


def _dependency_result(result, lines):
    """Validate one script result into `({line: text}, ((name, kind, origin), ...))`."""
    rows, unresolved = result.get("rows") if isinstance(result, dict) else None,         result.get("unresolved") if isinstance(result, dict) else None
    if not isinstance(rows, list) or not isinstance(unresolved, list) or any(
        type(line) is not int or not 1 <= line <= len(lines) for line in rows
    ) or any(
        not isinstance(entry, list) or len(entry) != 3 or not all(isinstance(part, str) for part in entry)
        or entry[1] not in _DEPENDENCY_KINDS for entry in unresolved
    ):
        raise ValueError("Dependências inválidas.")
    if not rows:
        return {}, ()
    return {line: lines[line - 1] for line in sorted(set(rows))}, tuple(tuple(entry) for entry in unresolved)


def _dependency_entry(entry):
    """`(path, source, name[, members])` -> `(suffix, source, name, members)`."""
    path, source, name, *rest = entry
    return _dependency_suffix(path), source, name, tuple(rest[0] or ()) if rest else ()


def dependency_batch(entries, *, repo=None):
    """Resolve `(path, source, name[, members])` targets in one parser process; failures become `({}, ())`.

    Members (names a caller uses from a type) reduce a type target to its header and those members.
    """
    from .processes import capture, temporary_workdir
    from .review import ProviderError
    from .slicing import physical_lines
    from .snapshot import MAX_FILE_BYTES

    entries = [_dependency_entry(entry) for entry in entries]
    results = [({}, ())] * len(entries)
    repo = Path(__file__).resolve().parents[1] if repo is None else Path(repo)
    try:
        paths = {grammar: _parser_path(repo, grammar) for grammar in {_GRAMMARS[entry[0]] for entry in entries}}
        accepted = [index for index, (suffix, source, _, _) in enumerate(entries)
                    if paths[_GRAMMARS[suffix]] and len(source.encode("utf-8")) <= MAX_FILE_BYTES]
        if not accepted:
            return results
        groups = {}
        for index in accepted:
            groups.setdefault(entries[index][:2], []).append(index)
        lines = {key: physical_lines(key[1]) for key in groups}
        payload = json.dumps([[suffix, source, [[entries[index][2], list(entries[index][3])] for index in indices]]
                              for (suffix, source), indices in groups.items()]).encode("utf-8")

        def read(stream):
            limit = 64 * len(payload) * max(map(len, groups.values())) + 4096
            raw = stream.read(limit + 1)
            decoded = json.loads(raw) if len(raw) <= limit else None
            if not isinstance(decoded, list) or len(decoded) != len(groups) or any(
                not isinstance(found, list) or len(found) != len(indices)
                for found, indices in zip(decoded, groups.values())
            ):
                raise ValueError("Dependências inválidas.")
            return {index: _dependency_result(result, lines[key])
                    for (key, indices), found in zip(groups.items(), decoded) for index, result in zip(indices, found)}

        env = {key: value for key, value in os.environ.items() if key.upper() in {"SYSTEMROOT", "WINDIR"}}
        argv = [sys.executable, "-I", "-S", "-B", str(Path(__file__).resolve()), "--deps-batch",
                *sorted({path for path in paths.values() if path})]
        with temporary_workdir(prefix="anaconda-dependencias-") as work:
            found = capture(argv, work, payload, read, time.monotonic() + 5 + len(accepted), label="Dependências",
                            env=env)
    except (OSError, ProviderError, ValueError, RecursionError):
        return results
    return [found.get(index, result) for index, result in enumerate(results)]


def target_with_unresolved(path, source, name, *, repo=None, members=None):
    """Return the target closure rows and the `(name, kind, origin)` it uses from other files.

    `members`, when given for a type, keeps only its header and those members.
    """
    result, = dependency_batch([(path, source, name, members)], repo=repo)
    return result


def dependency_rows(path, source, name, *, repo=None, members=None):
    """Return the rows of a function, method, type or constant with its same-file closure."""
    rows, _ = target_with_unresolved(path, source, name, repo=repo, members=members)
    return rows


if __name__ == "__main__" and sys.argv[1] == "--deps-batch":
    sys.path.extend(sys.argv[2:])
    print(json.dumps(_dependency_batch(json.loads(sys.stdin.buffer.read())), separators=(",", ":")))
elif __name__ == "__main__":
    suffix, symbol, parser_path, *mode = sys.argv[1:]
    sys.path.append(parser_path)
    data, name = sys.stdin.buffer.read(), symbol.encode("utf-8")
    if mode == ["--deps"]:
        rows = _dependencies(data, suffix, name)
    elif suffix == ".go":
        rows = _selected_go_lines(data, name)
    elif suffix == ".rs":
        rows = _selected_rust_lines(data, name)
    else:
        rows = _selected_lines(data, name, suffix == ".tsx", relevant=mode == ["--relevant"])
    print(json.dumps(rows, separators=(",", ":")))
