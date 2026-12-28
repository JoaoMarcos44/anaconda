"""Select whole files, cited data and version metadata within the prompt budget."""
from __future__ import annotations

import ast
import re
import time
from itertools import chain
from pathlib import PurePosixPath

from . import chat_context, cross_file, envelope, privacy, question_focus, snapshot as snapshots
from .languages import SCRIPT_SUFFIXES
from .path_spelling import spelled
from .review import ProviderError
from .slicing import parse_source, physical_lines
from .snapshot import CITED_DATA_EXTENSIONS, _scope, inventory

from .chat_context import (
    SourceContext, _DEPENDENCY_FLOOR, _DEPENDENCY_SLACK, _WHOLE_ROLE, _dependency_block, _refuse_secrets, _sized,
)
from .question_target import _Frame, _frame_file
from .target_context import _covered_imports, _fit_dependencies, _requested_imports


def _cited_data_name(filename):
    """A cited data path as the inventory may admit it; "" when it is not a valid scoped path."""
    try:
        return _scope(filename)
    except ValueError:
        return ""


def _cited_path(filename):
    """The cited path relative to the repository. One such as `C:\\x.py` or `../x.py` is never looked for."""
    try:
        return _scope(filename)
    except ValueError:
        raise ValueError(f"O caminho citado não é relativo ao repositório: {envelope.escape(privacy.display_path(str(filename)))}. "
                         "Cite um arquivo do projeto, como src/loja.py.") from None


def _cited_scope(filename):
    return None if isinstance(filename, _Frame) else _cited_path(filename)


def _without_frames(target, available):
    """Frames become the scoped file they name or vanish; a target made only of ignored frames is no target."""
    filenames, functions = target
    if not any(isinstance(name, _Frame) for name in filenames):
        return target
    resolved = {name if not isinstance(name, _Frame) else _frame_file(name, available) for name in filenames}
    resolved.discard(None)
    if not resolved:
        return (), ()
    return tuple(sorted(resolved)), functions


class _InferenceTimeout(Exception):
    """The inference ran past its time budget; the caller keeps the previous route."""


def _check_deadline(deadline):
    if time.monotonic() > deadline:
        raise _InferenceTimeout()


_WHOLE_DEFINITIONS = 8
_DEFINITION_SCRIPTS = (".py", ".go", ".rs", *SCRIPT_SUFFIXES)
_TS_NAMED_IMPORT = re.compile(r"""^[ \t]*import[ \t]+(?:type[ \t]+)?\{([^{}]{0,4000})\}[ \t]*from[ \t]*['"]([^'"\n]+)['"]""",
                              re.MULTILINE)
_JS_REQUIRED = re.compile(r"""^[ \t]*(?:const|let|var)[ \t]*\{([^{}]{0,4000})\}[ \t]*=[ \t]*require\([ \t]*['"]([^'"\n]+)['"]""", re.MULTILINE)
_RUST_PATH_USE = re.compile(r"^[ \t]*(?:pub(?:\([^)\n]*\))?[ \t]+)?use[ \t]+((?:crate|super|self)(?:::\w+)*)::"
                            r"(?:\{([^{}]{0,4000})\}|(\w+))[ \t]*;", re.MULTILINE)
_JAVA_TYPE_IMPORT = re.compile(r"^[ \t]*import[ \t]+((?:\w+\.)+([A-Z]\w*))[ \t]*;", re.MULTILINE)
_MAX_IMPORTED_NAMES = 64


def _kind(name):
    return "constante" if name.isupper() else "tipo" if name[:1].isupper() else "chamada"


def _imported_names(path, source):
    """Unresolved names a whole file imports from the repository and uses, including at module level.

    Each import is (name, local name, origin, its lines); use is checked against one word set of the other lines.
    """
    suffix = PurePosixPath(path).suffix.casefold()
    entries = []
    if suffix == ".py":
        try:
            tree = parse_source(source)
        except (SyntaxError, ValueError, RecursionError, OverflowError):
            return []
        for node in tree.body:
            if isinstance(node, ast.ImportFrom) and node.module != "__future__":
                lines = range(node.lineno, node.end_lineno + 1)
                origin = "." * node.level + (node.module or "")
                entries.extend((alias.name, alias.asname or alias.name, origin, lines)
                               for alias in node.names if alias.name != "*")
    else:
        def lines_of(match):
            first = source.count("\n", 0, match.start()) + 1
            return range(first, first + match.group(0).count("\n") + 1)

        if suffix in SCRIPT_SUFFIXES:
            for match in chain(_TS_NAMED_IMPORT.finditer(source), _JS_REQUIRED.finditer(source)):
                for part in match[1].split(","):
                    original, _, local = (item.strip() for item in part.replace("type ", "").replace(":", " as ").partition(" as "))
                    if original:
                        entries.append((original, local or original, match[2], lines_of(match)))
        elif suffix == ".rs":
            for match in _RUST_PATH_USE.finditer(source):
                for name in (match[2].split(",") if match[2] else [match[3]]):
                    name = name.strip()
                    if re.fullmatch(r"\w+", name) and name != "self":
                        entries.append((name, name, match[1], lines_of(match)))
        elif suffix == ".java":
            entries.extend((match[2], match[2], match[1], lines_of(match))
                           for match in _JAVA_TYPE_IMPORT.finditer(source))
    if not entries:
        return []
    skipped = {number for *_, lines in entries for number in lines}
    words = set(re.findall(r"[\w$]+", "\n".join(line for number, line in enumerate(physical_lines(source), 1)
                                                  if number not in skipped)))
    found = [cross_file.Unresolved(name, "tipo" if suffix == ".java" else _kind(name), origin)
             for name, local, origin, _ in entries if local in words]
    return list(dict.fromkeys(found))[:_MAX_IMPORTED_NAMES]


def _file_unresolved(path, source, root, deadline, *, index=None):
    """Names a whole file uses from elsewhere: its repository imports plus what its first functions call."""
    found = list(_imported_names(path, source))
    if path.casefold().endswith(_DEFINITION_SCRIPTS):
        names = [definition.name for definition in question_focus.definitions(path, source)[:_WHOLE_DEFINITIONS]]
        _check_deadline(deadline)
        cross_file.prepare_targets(path, source, names, root, deadline, index=index, imports=found)
        for name in names:
            _check_deadline(deadline)
            found.extend(cross_file.unresolved_names(path, source, name, root) or ())
    return list(dict.fromkeys(found))


def _whole_file_dependencies(index, revision, files, question=""):
    """Dependency files of the whole files sent, merged by path and capped like a single target's."""
    merged, names = {}, {}
    deadline = time.monotonic() + chat_context._INFERENCE_SECONDS
    try:
        with cross_file.question_cache():
            for path, source in files.items():
                if not cross_file.has_candidates(path, index.entries):
                    continue
                unresolved = _file_unresolved(path, source, revision.root, deadline, index=index)
                if not unresolved:
                    continue
                _check_deadline(deadline)
                dependencies, _ = cross_file.collect(index, path, source, unresolved, revision.root,
                                                     question=question, deadline=deadline)
                for item in dependencies:
                    if item.path in files or (item.path not in merged and len(merged) >= cross_file.MAX_FILES):
                        continue
                    merged[item.path] = {**merged.get(item.path, {}), **dict(item.rows)}
                    names[item.path] = [*names.get(item.path, ()), *(n for n in item.names
                                                                     if n not in names.get(item.path, ()))]
    except (OSError, ValueError, SyntaxError, RecursionError, OverflowError, ProviderError, _InferenceTimeout):
        # Dependencies are a bonus: a Git, parser or provider failure (or a slow file) leaves the cited files alone.
        return []
    return [cross_file.Dependency(path, tuple(sorted(rows.items())), tuple(names[path]))
            for path, rows in merged.items()]


def _whole_files_context(index, revision, files, raw_text, budget, question=""):
    """Cited whole files without structure-only lines, numbered, then the files defining what they use."""
    raw = SourceContext(revision, tuple(files), raw_text)
    deadline = time.monotonic() + chat_context._INFERENCE_SECONDS
    rows = {}
    for path, source in files.items():
        if time.monotonic() > deadline:
            return raw  # Leaner files are a refinement: past the deadline the cited files go as they are.
        rows[path] = cross_file.lean_rows(path, source, dict(enumerate(physical_lines(source), 1)), keep_comments=True)
    trimmed = any(len(rows[path]) < len(physical_lines(source)) for path, source in files.items())
    dependencies = _whole_file_dependencies(index, revision, files, question)
    if not trimmed and not dependencies:
        return raw
    def render(selected, base):
        # With one cited file every dependency comes from its own imports, so covered imports can go.
        covered = {path: _covered_imports(path, files[path], rows[path], selected) if len(files) == 1 else set()
                   for path in files}
        kept = {path: {n: text for n, text in rows[path].items() if n not in covered[path]} for path in files}
        cited = [chat_context._numbered_source(_WHOLE_ROLE, {"path": path, "lines": list(kept[path].items())}) for path in files]
        return SourceContext(revision, (*files, *(item.path for item in selected)),
                             "\n".join([*cited, *map(_dependency_block, selected)]), (), base,
                             lines_by_path=(*((path, tuple(kept[path])) for path in files),
                                            *((item.path, tuple(n for n, _ in item.rows)) for item in selected)),
                             restorable=tuple((path, tuple(sorted(covered[path]))) for path in files if covered[path]))

    lean = render([], None)
    if lean.size_bytes > budget:
        return raw
    limit = min(budget, max(int(raw.size_bytes * _DEPENDENCY_SLACK), raw.size_bytes + _DEPENDENCY_FLOOR))
    fitted = _fit_dependencies(lean, dependencies, limit, render)
    # Only a dependency that actually fits can justify a larger numbered representation.
    if fitted is lean and lean.size_bytes >= raw.size_bytes:
        return raw
    return _requested_imports(fitted, lean, question, limit)


def _is_data(path):
    pure = PurePosixPath(path)
    return not isinstance(path, _Frame) and (pure.suffix.casefold() in CITED_DATA_EXTENSIONS or pure.name.casefold() == "go.mod")


def _capture_limit(limit, *, excerpt=False):
    """`excerpt`: a definition of the file could still go alone."""
    if excerpt:
        return ValueError(f"Arquivo citado ausente da captura por exceder o limite de {limit // 1024} KiB por arquivo. "
                          "Pergunte por uma função dele, como nome(), para enviar só o recorte.")
    return ValueError(f"Arquivo citado ausente da captura por exceder o limite de {limit // 1024} KiB por arquivo.")


def _data_file(revision, candidates, *, cited):
    """(path, text) of the one candidate data file in the authorized scope, read through its own inventory.

    A file the question cites by path is admitted even with /config off (`cited_data`: never hidden or
    secret-labelled); otherwise only the /config opt-in admits it. Policy, secret-name and size filters stay.
    """
    found = {}
    seen = set()
    for candidate in candidates:
        try:
            path = _scope(candidate)
        except ValueError:
            continue
        # A root-relative and a scope-relative spelling can name the same Git path.
        if path in seen:
            continue
        seen.add(path)
        if revision.scope != "." and path != revision.scope and not path.startswith(revision.scope + "/"):
            continue
        index = inventory(revision.location, path, missing_ok=True, permits=revision.policy.includes,
                          include_config=revision.include_config, cited_data=cited)
        if (index.repo, index.commit) != (revision.root, revision.commit):
            raise ValueError("O commit mudou durante a preparação. Repita a pergunta.")
        if cited and path in index.size_limits:
            raise _capture_limit(index.size_limits[path])
        if path in index.entries:
            text = snapshots.read_inventory(index, [path]).files.get(path)
            if text is None:
                raise ValueError("Um arquivo citado ficou fora dos limites de captura. Confira /indexar e /escopo.")
            found[path] = text
    return found.popitem() if len(found) == 1 else None


def _cited_data_files(revision, names):
    """(cited data files, each resolved like a cited source file; names absent or ambiguous in the scope).

    A secret one is an error.
    """
    files, missing = {}, []
    for name in names:
        literal = _cited_data_name(name)
        found = _data_file(revision, (literal, f"{revision.scope}/{literal}") if literal else (), cited=True)
        if found is None and literal and (real := spelled(revision.root, literal)) != literal:
            found = _data_file(revision, (real,), cited=True)
        if found is None:
            missing.append(str(name))
            continue
        files[found[0]] = found[1]
    _refuse_secrets(files)
    return files, missing


def _data_block(path, source):
    rows = [(number, text) for number, text in enumerate(physical_lines(source), 1) if text.strip()]
    block = chat_context._numbered_source("dados citados sem linhas vazias", {"path": path, "lines": rows})
    return tuple(number for number, _ in rows), block


def _data_blocks(files):
    return {path: _data_block(path, source) for path, source in files.items()}


def _with_optional_data(context, blocks, budget):
    """Optional references compete for remaining space in order."""
    texts = [context.text] if context.text else []
    lines = list(context.lines_by_path)
    for path, (numbers, block) in blocks.items():
        if path in context.paths:
            continue  # Cited and also named by the code: one block.
        if _sized("\n".join([*texts, block])) > budget:
            continue
        texts.append(block)
        lines.append((path, numbers))
    if len(lines) == len(context.paths):
        return context
    return SourceContext(context.revision, tuple(path for path, _ in lines), "\n".join(texts), context.lines,
                         context, lines_by_path=tuple(lines), restorable=context.restorable)


# Whole files travel as JSON (`\"`); numbered rows keep the source quote (`"`).
_DATA_LITERAL = re.compile(r"""(?:\\?"|'|`)((?:[\w-]+/)*[\w.-]+\.(?:json|ya?ml|toml))(?:\\?"|'|`)""")
_MAX_REFERENCED_DATA = 3


def _with_referenced_data(context, revision, budget, cited_paths=()):
    """Data files the sent code names by a literal path, unique in the authorized scope; only with /config on."""
    if not revision.include_config:
        return context
    references = []
    for match in _DATA_LITERAL.finditer(context.text):
        reference = match[1].removeprefix("./")
        if reference not in references and ".." not in reference.split("/"):
            references.append(reference)
            if len(references) == _MAX_REFERENCED_DATA:
                break
    files = {}
    for reference in references:
        directories = [str(PurePosixPath(p).parent) for p in context.paths]
        candidates = [reference, *(f"{d}/{reference}" for d in directories if d != "."),
                      *([f"{revision.scope}/{reference}"] if revision.scope != "." else [])]
        try:
            found = _data_file(revision, candidates, cited=False)
        except (OSError, ValueError):
            # Referenced data is a bonus: the confirmed code context stands on its own.
            continue
        if found and found[0] not in context.paths and found[0] not in cited_paths and not privacy.privacy_flags(dict([found])):
            files[found[0]] = found[1]
    context = _with_optional_data(context, _data_blocks(files), budget) if files else context
    try:
        return _with_go_version(context, revision, budget, cited_paths)
    except (OSError, ValueError):
        return context  # The version line is a bonus, like referenced data.


# /config only: the `go X.Y[.Z]` line of the go.mod nearest a Go target; no other go.mod line ever travels.
_GO_VERSION_LINE = re.compile(r"go \d+\.\d+(?:\.\d+)?\s*")


def _with_go_version(context, revision, budget, cited_paths=()):
    target = context.paths[0] if context.paths else ""
    if not target.casefold().endswith(".go"):
        return context
    for directory in PurePosixPath(target).parents:
        name = "go.mod" if str(directory) == "." else f"{directory}/go.mod"
        if name in cited_paths:
            return context  # The operator explicitly requested the full data block.
        # Reuses the cited-data admission of go.mod for its strict `go X.Y` line only; no other line is sent.
        data = _data_file(revision, [name], cited=True)
        if data is None:
            continue
        rows = [(n, text) for n, text in enumerate(physical_lines(data[1]), 1) if _GO_VERSION_LINE.fullmatch(text)]
        if not rows or data[0] in context.paths:
            return context
        text = "\n".join([context.text, chat_context._numbered_source("dado", {"path": data[0], "lines": rows[:1]})])
        if _sized(text) > budget:
            return context
        return SourceContext(context.revision, (*context.paths, data[0]), text, context.lines, context,
                             lines_by_path=(*context.lines_by_path, (data[0], (rows[0][0],))),
                             restorable=context.restorable)
    return context
