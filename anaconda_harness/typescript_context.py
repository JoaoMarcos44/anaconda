"""Select top-level declarations using optional syntax parsers."""
from bisect import bisect_right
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


def _selected_go_lines(source, symbol):
    from tree_sitter import Language, Parser
    from tree_sitter_go import language

    root = Parser(Language(language())).parse(source).root_node
    if root.has_error:
        return [], []
    matches = [node for node in root.named_children
               if node.type in {"function_declaration", "method_declaration"}
               and (name := node.child_by_field_name("name")) is not None and name.text == symbol]
    if len(matches) != 1:
        return [], []
    node, = matches
    if node.type != "function_declaration" or node.child_by_field_name("body") is None:
        return [], []
    starts = _line_starts(source)
    lines = list(_lines_for_node(node, starts))
    after_line = starts[lines[-1]] if lines[-1] < len(starts) else len(source)
    if source[starts[lines[0] - 1]:node.start_byte].strip():
        return [], []

    end, sibling = node.end_byte, node.next_sibling
    while sibling is not None and sibling.start_byte < after_line:
        if (sibling.type not in {"comment", ";"} or sibling.end_byte > after_line
                or source[end:sibling.start_byte].strip()):
            return [], []
        end, sibling = sibling.end_byte, sibling.next_sibling
    if source[end:after_line].strip():
        return [], []
    return lines, lines


def _selected_lines(source, symbol, tsx):
    from tree_sitter import Language, Parser
    from tree_sitter_typescript import language_tsx, language_typescript

    grammar = language_tsx() if tsx else language_typescript()
    root = Parser(Language(grammar)).parse(source).root_node
    if root.has_error:
        return [], []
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
        return [], []
    starts = _line_starts(source)

    def line_numbers(nodes):
        return {line for node in nodes for line in _lines_for_node(node, starts)}

    base = line_numbers(declarations)
    return sorted(base), sorted(base | line_numbers(imports))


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


def typescript_excerpt_variants(source, path, symbol, repo):
    """Return target declarations and the same lines expanded with imports."""
    suffix = ".tsx" if Path(path).suffix.casefold() == ".tsx" else ".ts"
    return _excerpt_variants(source, suffix, symbol, repo)


def go_excerpt(source, symbol, repo):
    """Return a unique top-level Go function, with complete original lines."""
    rows, _ = _excerpt_variants(source, ".go", symbol, repo)
    return rows


def _excerpt_variants(source, suffix, symbol, repo):
    from .processes import capture, temporary_workdir
    from .review import ProviderError
    from .slicing import physical_lines
    from .snapshot import MAX_FILE_BYTES

    data = source.encode("utf-8")
    if len(data) > MAX_FILE_BYTES:
        return {}, {}
    lines = physical_lines(source)

    def read(stream):
        # Each list needs at most six bytes per physical line.
        limit = 12 * MAX_FILE_BYTES + 6
        raw = stream.read(limit + 1)
        variants = json.loads(raw) if len(raw) <= limit else None
        if not isinstance(variants, list) or len(variants) != 2 or any(
            not isinstance(numbers, list) or any(type(line) is not int or not 1 <= line <= len(lines) for line in numbers)
            for numbers in variants
        ):
            raise ValueError("Linhas do recorte inválidas.")
        base, with_imports = (set(numbers) for numbers in variants)
        if not base <= with_imports or (with_imports and not base):
            raise ValueError("Linhas do recorte inválidas.")
        return tuple({line: lines[line - 1] for line in sorted(numbers)} for numbers in (base, with_imports))

    try:
        parser_path = _parser_path(repo, "tree_sitter_go") if suffix == ".go" else _parser_path(repo)
        if not parser_path:
            return {}, {}
        label = "Go" if suffix == ".go" else "TypeScript"
        env = {key: value for key, value in os.environ.items() if key.upper() in {"SYSTEMROOT", "WINDIR"}}
        argv = [sys.executable, "-I", "-S", "-B", str(Path(__file__).resolve()), suffix, symbol, parser_path]
        with temporary_workdir(prefix=f"anaconda-{label.lower()}-") as work:
            return capture(argv, work, data, read, time.monotonic() + 5, label=label, env=env)
    except (OSError, ProviderError, ValueError, RecursionError):
        return {}, {}


if __name__ == "__main__":
    suffix, symbol, parser_path = sys.argv[1:]
    sys.path.append(parser_path)
    data, name = sys.stdin.buffer.read(), symbol.encode("utf-8")
    rows = _selected_go_lines(data, name) if suffix == ".go" else _selected_lines(data, name, suffix == ".tsx")
    print(json.dumps(rows))
