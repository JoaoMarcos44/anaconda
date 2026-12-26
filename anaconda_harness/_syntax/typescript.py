"""TypeScript declarations, imports, class members and unresolved references."""
from __future__ import annotations

import re
from itertools import takewhile

from .common import (
    _MUTATING_METHODS, _bounded_writers, _closure, _line, _line_starts, _lines_for_node, _named_nodes,
    _partial_seeds, _statement_of, _typed_or_plain, _value_kind, _write_lines,
)

_TS_FUNCTIONS = {"function_declaration", "generator_function_declaration", "function_signature"}
_TS_TYPES = {"class_declaration", "abstract_class_declaration", "interface_declaration", "type_alias_declaration",
             "enum_declaration"}
_TS_CLASSES = {"class_declaration", "abstract_class_declaration"}
_TS_NAMES = {"identifier", "type_identifier", "shorthand_property_identifier"}
_TS_METHODS = {"method_definition", "method_signature", "abstract_method_signature"}


def _ts_declaration(statement):
    return statement.child_by_field_name("declaration") if statement.type == "export_statement" else statement


def _ts_required(statement):
    """[(binding pattern, exported name or None for the whole module, module text)] of `const { a } = require("m")`."""
    found = []
    if statement.type not in {"lexical_declaration", "variable_declaration"}:
        return found
    for declarator in statement.named_children:
        value = declarator.child_by_field_name("value") if declarator.type == "variable_declarator" else None
        name = None
        if value is not None and value.type == "member_expression":
            name, value = value.child_by_field_name("property").text, value.child_by_field_name("object")
        if value is None or value.type != "call_expression" or value.child_by_field_name("function").text != b"require":
            return []
        arguments = value.child_by_field_name("arguments").named_children
        if len(arguments) != 1 or arguments[0].type != "string":
            return []
        found.append((declarator.child_by_field_name("name"), name, arguments[0].text[1:-1]))
    return found


def _ts_required_names(pattern, name):
    """(local name, exported name or None for the module) of each binding of one `require`."""
    if pattern.type == "identifier":
        yield pattern.text, name
    elif pattern.type == "object_pattern":
        for part in pattern.named_children:
            local = part.child_by_field_name("value") if part.type == "pair_pattern" else (
                part.child_by_field_name("left") if part.type == "object_assignment_pattern" else part)
            if local is not None and local.type in {"identifier", "shorthand_property_identifier_pattern"}:
                key = part.child_by_field_name("key") if part.type == "pair_pattern" else local
                yield local.text, key.text


def _ts_is_import(node):
    return node.type == "import_statement" or bool(_ts_required(node))


def _ts_exported(statement):
    """(name, whether it is a function) of `exports.name = ...` and `module.exports.name = ...`."""
    node = statement.named_children[0] if statement.type == "expression_statement" and statement.named_children else None
    left = node.child_by_field_name("left") if node is not None and node.type == "assignment_expression" else None
    if left is None or left.type != "member_expression" or left.child_by_field_name("object").text not in {
            b"exports", b"module.exports"}:
        return None
    return left.child_by_field_name("property"), node.child_by_field_name("right").type in {"arrow_function", "function_expression"}


def _ts_definitions(root):
    definitions = {}
    for statement in root.named_children:
        node = _ts_declaration(statement)
        if node is None or _ts_required(node):
            continue
        if exported := _ts_exported(node):
            entries = [exported]
        elif node.type in _TS_FUNCTIONS | _TS_TYPES:
            entries = [(node.child_by_field_name("name"), node.type in _TS_FUNCTIONS)]
        elif node.type in {"lexical_declaration", "variable_declaration"}:
            entries = [(declarator.child_by_field_name("name"), (value := declarator.child_by_field_name("value"))
                        is not None and value.type in {"arrow_function", "function_expression"})
                       for declarator in node.named_children if declarator.type == "variable_declarator"]
        else:
            continue
        for name, function in entries:
            if name is not None and name.type in {"identifier", "type_identifier", "property_identifier"}:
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
               if (node := _ts_declaration(statement)) is not None and _ts_is_import(node)]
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
    for pattern, name, _ in _ts_required(statement):
        yield from (local for local, _ in _ts_required_names(pattern, name))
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


def _binding_names(pattern):
    """Names introduced by a declarator, without the property keys or default expressions it reads."""
    if pattern is None:
        return
    if pattern.type in {"identifier", "shorthand_property_identifier_pattern"}:
        yield pattern.text
    elif pattern.type == "pair_pattern":
        yield from _binding_names(pattern.child_by_field_name("value"))
    elif pattern.type in {"assignment_pattern", "object_assignment_pattern"}:
        yield from _binding_names(pattern.child_by_field_name("left"))
    elif pattern.type in {"array_pattern", "object_pattern", "rest_pattern"}:
        for child in pattern.named_children:
            yield from _binding_names(child)


def _member_key(member):
    key = member.child_by_field_name("name")
    if key is not None and key.type == "computed_property_name":
        key = key.named_children[0] if key.named_child_count == 1 else None
        if key is None or key.type != "string":
            return None
    if key is not None:
        return key.text[1:-1] if key.type == "string" else key.text
    return None


def check_insertions(root, inserted):
    """A new function must have one binding in its own scope in the proposed file."""
    from collections import Counter

    if root.has_error:
        return "syntax"
    counts = Counter()
    for statement in root.named_children:
        node = _ts_declaration(statement)
        if node is None:
            continue
        if node.type == "import_statement":
            counts.update((b"", name) for name in _ts_import_bindings(node))
        elif node.type in {"lexical_declaration", "variable_declaration"}:
            for part in node.named_children:
                if part.type == "variable_declarator":
                    counts.update((b"", name) for name in _binding_names(part.child_by_field_name("name")))
        elif node.type in _TS_FUNCTIONS | _TS_CLASSES | {"enum_declaration"}:
            name = node.child_by_field_name("name")
            if name is None:
                continue
            counts[b"", name.text] += 1
            if node.type in _TS_CLASSES:
                body = node.child_by_field_name("body")
                counts.update((name.text, key) for member in body.named_children if (key := _member_key(member)))
    if any(counts[owner.encode(), name.encode()] != 1 for owner, name in inserted):
        return "conflict"
    return "ok"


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
    allowed = {"comment", "empty_statement", ";"}
    for group in _ts_line_groups(root, starts):
        if not any(node.start_byte in selected_starts for node, _ in group) or any(
            node.type not in allowed and not _ts_is_import(node) for node, _ in group
        ):
            continue
        included = {line for node, span in group if _ts_is_import(node) for line in span}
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


def _ts_import_origins(root):
    """Local import binding -> (exported name or None for a namespace, module text)."""
    origins = {}
    for statement in root.named_children:
        for pattern, name, module in _ts_required(statement):
            origins.update((local, (exported, module)) for local, exported in _ts_required_names(pattern, name))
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
