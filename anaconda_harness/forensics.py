"""Static source identity and bounded, optional syntax outlines of authorized Git text."""
from __future__ import annotations

import ast
from collections import Counter
from contextlib import suppress
import hashlib
import json
import os
from pathlib import Path
import time

from . import git_cache
from ._syntax.module_refs import module_name
from ._syntax.outline import SYMBOL_KINDS, _GRAMMARS, grammar_suffix
from ._syntax.web import COMPONENTS
from .java_context import find_methods
from .languages import language_for
from .privacy import display_path
from .processes import ProcessLimits, capture, temporary_workdir
from .python_bindings import parse_source, physical_lines
from .review import ProviderError
from .typescript_context import _interpreter, _parser_path

MAX_REPORT_SPANS = 64
MAX_REPORT_IMPORTS = 64
_MAX_OUTPUT = 1024 * 1024
_BATCH_SECONDS = 10
_RETRY_SECONDS = 10  # Shared by every file of a failed batch.
_FILE_SECONDS = 4
_PARSER_LIMITS = ProcessLimits(memory_bytes=256 * 1024 * 1024, max_processes=2)


def language_counts(paths):
    return dict(sorted(Counter(name for path in paths if (name := language_for(path))).items()))


def _text(reason):
    return {"mode": "text", "reason": reason, "spans": []}


def _valid_details(details, lines, kind, name, first, last):
    if not isinstance(details, dict) or details.keys() - {"isolated", "name_line", "owner", "owner_line"}:
        return False
    if "isolated" in details and details["isolated"] is not False:
        return False
    if "name_line" in details:
        at = details["name_line"]
        if type(at) is not int or not first < at <= last or name not in lines[at - 1]:
            return False
    if "owner" in details or "owner_line" in details:
        owner, at = details.get("owner"), details.get("owner_line")
        if (kind != "method" or not isinstance(owner, str) or not owner.replace("$", "_").isidentifier()
                or type(at) is not int or not 1 <= at <= last or owner not in lines[at - 1]):
            return False
    return True


def _decoded_spans(rows, source):
    if not isinstance(rows, list):
        return _text("parse_error")
    lines = physical_lines(source)
    spans, imports = [], []
    for row in rows:
        if not isinstance(row, list) or len(row) not in (4, 5):
            return _text("parse_error")
        kind, name, first, last = row[:4]
        details = row[4] if len(row) == 5 else {}
        if (not isinstance(kind, str) or kind not in SYMBOL_KINDS or not isinstance(name, str) or not name
                or not name.isprintable() or type(first) is not int or type(last) is not int
                or not 1 <= first <= last <= len(lines) or not _valid_details(details, lines, kind, name, first, last)
                or not any(name in lines[i] for i in range(first - 1, last))):
            return _text("parse_error")
        if kind == "import":
            if module_name(name) and display_path(name) == name:
                imports.append({"line": first, "module": name})
            continue
        spans.append({"kind": kind, "name": name, "line": first, "end_line": last, **details})
    return {"mode": "tree_sitter", "spans": spans, "imports": imports}


def _required_modules(suffix):
    modules = {_GRAMMARS[suffix][0]}
    if suffix in COMPONENTS:
        modules.update(_GRAMMARS[s][0] for s in (".js", ".ts", ".css", ".scss"))
    if "tree_sitter_language_pack" in modules:
        modules.update(("tree_sitter_c_sharp", "tree_sitter_yaml", "tree_sitter_embedded_template"))
    return modules


def _outline_key(suffix, text):
    return "outline", suffix, hashlib.sha256(text.encode("utf-8")).hexdigest()


def native_outlines(sources, repo):
    """Batch only eligible grammars in the same isolated runner used for dependency excerpts."""
    result, pending, roots, cache = {}, {}, {}, git_cache.current()
    for path, source in sources.items():
        if path.casefold().endswith((".py", ".pyw", ".pyi")):
            try:
                result[path] = python_outline(parse_source(source))
            except (SyntaxError, RecursionError, ValueError):
                result[path] = _text("parse_error")
            continue
        suffix = grammar_suffix(path, source)
        if suffix is None:
            result[path] = _text("text_only")
            continue
        modules = _required_modules(suffix)
        for grammar in modules - roots.keys():
            try:
                roots[grammar] = _parser_path(repo, grammar)
            except (OSError, RuntimeError):
                roots[grammar] = None
        if any(roots[grammar] is None for grammar in modules):
            result[path] = _text("parser_unavailable")
            continue
        text = source.removeprefix("\ufeff")
        if cache is not None and (kept := cache.answer(_outline_key(suffix, text))) is not None:
            result[path] = _decoded_spans(*kept, source)
            continue
        pending[path] = (suffix, text)
    if not pending:
        return result

    env = {key: value for key, value in os.environ.items() if key.upper() in {"SYSTEMROOT", "WINDIR"}}
    script = Path(__file__).resolve().with_name("typescript_context.py")
    try:
        executable = _interpreter()
    except OSError:
        return {**result, **{path: _text("parser_unavailable") for path in pending}}
    argv = [executable, "-I", "-S", "-B", str(script), "--outline", *sorted(set(filter(None, roots.values())))]
    try:
        result.update(_parse(argv, env, pending, sources, time.monotonic() + _BATCH_SECONDS))
        return result
    except _PARSER_ERRORS:
        if len(pending) == 1:
            return {**result, **{path: _text("parse_error") for path in pending}}
    # One hostile file can exhaust the limits of the whole batch. Give the others a process each, smallest first.
    limit = time.monotonic() + _RETRY_SECONDS
    for path in sorted(pending, key=lambda path: (len(pending[path][1]), path)):
        result[path] = _text("parse_error")
        now = time.monotonic()
        if now < limit:
            with suppress(*_PARSER_ERRORS):
                result.update(_parse(argv, env, {path: pending[path]}, sources, min(limit, now + _FILE_SECONDS)))
    return result


_PARSER_ERRORS = (OSError, ProviderError, ValueError, RecursionError)


def _parse(argv, env, pending, sources, deadline):
    cache = git_cache.current()  # here, because the reading happens in another thread

    def read(stream):
        raw = stream.read(_MAX_OUTPUT + 1)
        items = json.loads(raw) if len(raw) <= _MAX_OUTPUT else None
        if not isinstance(items, list) or len(items) != len(pending):
            raise ValueError("Resposta inválida do analisador de código.")
        if cache is not None:
            for key, rows in zip(pending.values(), items, strict=True):
                cache.keep_answer(_outline_key(*key), (rows,), 4 * len(rows) + 1 if isinstance(rows, list) else 1)
        return {path: _decoded_spans(rows, sources[path]) for path, rows in zip(pending, items, strict=True)}

    data = json.dumps(list(pending.values()), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    with temporary_workdir(prefix="anaconda-outline-") as work:
        return capture(argv, work, data, read, deadline, label="Tree-sitter", env=env, resource_limits=_PARSER_LIMITS)


def outlines(sources: dict[str, str], repo: Path) -> dict:
    """Describe an already bounded, privacy-checked batch. Never open any source by path."""
    result = native_outlines(sources, repo)
    java = {p: text for p, text in sources.items() if p.casefold().endswith(".java")
            and result[p].get("reason") == "parser_unavailable"}
    if not java:
        return result
    methods = find_methods(java, (), repo, all_methods=True)
    for path, source in java.items():
        if methods is None:
            result[path] = _text("parser_unavailable")
        elif methods.get(path) is None:
            result[path] = _text("parse_error")
        else:
            count = len(physical_lines(source))
            spans = [{"kind": "method", "line": first, "end_line": last}
                     for first, last in methods[path].get("*", ()) if 1 <= first <= last <= count]
            result[path] = {"mode": "java_methods", "spans": spans}
    return result


def python_outline(tree):
    spans, imports = [], []
    functions = (ast.FunctionDef, ast.AsyncFunctionDef)
    for parent in ast.walk(tree):
        for node in ast.iter_child_nodes(parent):
            if isinstance(node, (ast.ClassDef, *functions)):
                kind = "class" if isinstance(node, ast.ClassDef) else "method" if isinstance(parent, ast.ClassDef) else "function"
                spans.append({"kind": kind, "name": node.name, "line": node.lineno, "end_line": node.end_lineno,
                              **({"owner": parent.name, "owner_line": parent.lineno} if kind == "method" else {})})
            elif isinstance(node, ast.Import):
                imports.extend({"line": alias.lineno, "module": alias.name} for alias in node.names
                               if module_name(alias.name) and display_path(alias.name) == alias.name)
            elif isinstance(node, ast.ImportFrom) and node.module:
                name = "." * node.level + node.module
                if module_name(name) and display_path(name) == name:
                    imports.append({"line": node.lineno, "module": name})
    return {"mode": "python_ast", "spans": sorted(spans, key=lambda item: item["line"]),
            "imports": sorted(imports, key=lambda item: item["line"])}


def manifest(eligible, files, trees, repo):
    """Bind navigation metadata to the exact UTF-8 bytes without saving source bodies."""
    details = outlines({p: text for p, text in files.items() if p not in trees}, repo)
    records = []
    for path, source in files.items():
        info = python_outline(trees[path]) if path in trees else details[path]
        spans = info["spans"]
        imports = info.get("imports", [])
        stored = [{key: value[:160] if key in {"name", "owner"} else value for key, value in span.items()}
                  for span in spans[:MAX_REPORT_SPANS]]
        raw = source.encode("utf-8")
        records.append({"path": path, "language": language_for(path), "bytes": len(raw),
                        "lines": len(physical_lines(source)), "sha256": hashlib.sha256(raw).hexdigest(),
                        **info, "spans": stored, "omitted_spans": len(spans) - len(stored),
                        "imports": imports[:MAX_REPORT_IMPORTS],
                        "omitted_imports": max(0, len(imports) - MAX_REPORT_IMPORTS)})
    modes = Counter(record["mode"] for record in records)
    structure = {"parsed_files": len(records) - modes["text"], "text_files": modes["text"],
                 "modes": dict(sorted(modes.items()))}
    return {"eligible_languages": language_counts(eligible), "languages": language_counts(files),
            "structure": structure, "files": records}
