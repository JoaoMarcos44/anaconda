"""Syntactic boundaries in markup and schemas. No includes or URLs are resolved."""
import re


COMPONENTS = frozenset({".html", ".vue", ".svelte", ".astro"})
_SCRIPT_LANGUAGES = {"js": ".js", "javascript": ".js", "jsx": ".js", "ts": ".ts", "typescript": ".ts",
                     "tsx": ".tsx"}
_SCRIPT_TYPES = {"", "module", "text/javascript", "application/javascript", "text/ecmascript",
                 "application/ecmascript", "application/typescript", "text/typescript"}
_SQL_OBJECTS = {"create_function": "function", "create_procedure": "procedure", "create_table": "table",
                "create_view": "view", "create_index": "index", "create_schema": "schema"}
_GRAPHQL_TYPES = {"object_type_definition", "input_object_type_definition", "interface_type_definition",
                  "scalar_type_definition", "union_type_definition", "enum_type_definition"}
_STATIC_ID = re.compile(r"[\w$][\w$-]*")


def _child(node, *kinds):
    return next((part for part in node.named_children if part.type in kinds), None)


def _attributes(node):
    start = _child(node, "start_tag", "self_closing_tag")
    if start is None:
        return None
    attrs = {}
    for child in start.named_children:
        if child.type != "attribute":
            continue
        name = _child(child, "attribute_name")
        if name is None:
            return None
        key = name.text.decode().casefold()
        if key in attrs or key in {":src", "v-bind:src", "v-bind", ":type", "v-bind:type"}:
            return None
        if key not in {"type", "lang", "src", "id"}:
            continue
        value = _child(child, "attribute_value", "quoted_attribute_value")
        if value is None and key != "src":
            return None
        attrs[key] = value.text.decode().strip("'\"") if value else ""
    return attrs


def embedded(node):
    """Return a fixed local grammar and its raw text node for an inline language."""
    if node.type == "frontmatter":
        body = _child(node, "frontmatter_js_block")
        return (".ts", body) if body is not None else None
    if node.type not in {"script_element", "style_element"}:
        return None
    attrs = _attributes(node)
    body = _child(node, "raw_text")
    if attrs is None or "src" in attrs or body is None:
        return None
    mime = attrs.get("type", "").partition(";")[0].strip().casefold()
    if node.type == "style_element":
        if mime not in {"", "text/css", "text/scss"}:
            return None
        default = "scss" if mime == "text/scss" else "css"
        language = {"css": ".css", "scss": ".scss"}.get(attrs.get("lang", default).casefold())
    else:
        if mime not in _SCRIPT_TYPES:
            return None
        default = "ts" if mime.endswith("typescript") else "js"
        language = _SCRIPT_LANGUAGES.get(attrs.get("lang", default).casefold())
    return (language, body) if language else None


def _style_name(node):
    # For a complex or grouped selector there isn't a single unambiguous name.
    selectors = _child(node, "selectors")
    if selectors is None or selectors.named_child_count != 1:
        return None
    base = selectors.named_child(0)
    if base.type == "tag_name":
        return base
    if base.type in {"class_selector", "id_selector"} and base.named_child_count == 1:
        return _child(base, "class_name", "id_name")
    return None


def candidate(node, suffix):
    kind = node.type
    name = label = None
    if suffix in COMPONENTS and kind == "element":
        value = (_attributes(node) or {}).get("id", "")
        if _STATIC_ID.fullmatch(value):
            return "element", value, node
    elif suffix in {".css", ".scss"}:
        if kind == "rule_set":
            label, name = "selector", _style_name(node)
        elif kind in {"mixin_statement", "function_statement"}:
            label, name = kind.partition("_")[0], node.child_by_field_name("name")
    elif suffix == ".sql" and kind in _SQL_OBJECTS:
        label = _SQL_OBJECTS[kind]
        if kind == "create_index":
            name = node.child_by_field_name("column")
        elif kind == "create_schema":
            name = _child(node, "identifier")
        else:
            ref = _child(node, "object_reference")
            if ref is not None:
                name = ref.child_by_field_name("name")
    elif suffix == ".graphql" and kind in _GRAPHQL_TYPES | {"operation_definition", "fragment_definition"}:
        label = "type" if kind in _GRAPHQL_TYPES else "operation"
        name = _child(node, "name", "fragment_name")
    elif suffix == ".proto" and kind in {"message", "enum", "service"}:
        label, name = "type", _child(node, "message_name", "enum_name", "service_name")
    elif suffix == ".prisma" and kind in {"model_block", "enum_block", "type_alias"}:
        label, name = "type", _child(node, "identifier")
    if name is not None:
        value = name.text.decode().strip('"')
        if _STATIC_ID.fullmatch(value):
            return label, value, node
    return None
