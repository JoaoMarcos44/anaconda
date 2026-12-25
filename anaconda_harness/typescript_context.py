"""Select TypeScript, Go and Rust excerpts with optional parsers in an isolated process."""
from __future__ import annotations

import json
import os
import stat
import sys
import sysconfig
import time
from importlib.machinery import EXTENSION_SUFFIXES
from pathlib import Path


def _local_entry(path):
    try:
        info = path.lstat()
    except OSError:
        return False
    return not stat.S_ISLNK(info.st_mode) and not getattr(info, "st_file_attributes", 0) & 0x400


def _local_language_pack(package):
    bindings = package / "bindings"
    if not _local_entry(bindings) or not bindings.is_dir():
        return False
    initializer = bindings / "__init__.py"
    if not _local_entry(initializer) or not initializer.is_file():
        return False
    has_native = False
    for entry in bindings.iterdir():
        if not _local_entry(entry):
            return False
        if entry.name == "__init__.py":
            continue
        if entry.name == "__pycache__":
            if not entry.is_dir() or any(not _local_entry(child) or not child.is_file() for child in entry.iterdir()):
                return False
            continue
        if not entry.is_file() or entry.suffix.casefold() in {".py", ".pyc"}:
            return False
        has_native |= any(
            entry.name.endswith(suffix) and entry.name[:-len(suffix)].isidentifier() for suffix in EXTENSION_SUFFIXES
        )
    return has_native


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
            initializer = package / "__init__.py"
            if not _local_entry(package) or not _local_entry(initializer) or not initializer.is_file() or (
                package.resolve() != package
            ) or any(
                not _local_entry(entry) or entry.resolve() != entry for entry in package.iterdir()
            ):
                break
            if module == "tree_sitter_language_pack" and not _local_language_pack(package):
                break
        else:
            return str(root)


def typescript_excerpt(source, path, symbol, repo):
    """Return the target declarations with imports."""
    _, with_imports = typescript_excerpt_variants(source, path, symbol, repo)
    return with_imports


def typescript_excerpt_variants(source, path, symbol, repo, *, relevant=False):
    """Return target and all imports, optionally including relevant imports between them."""
    return _excerpt_variants(source, _dependency_suffix(path), symbol, repo, relevant=relevant)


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
    if suffix in _GRAMMARS:
        return suffix
    return ".ts" if suffix in (".mts", ".cts") else ".tsx"  # Any JavaScript file may hold JSX.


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


def resolve_batch(entries, *, repo=None, deadline=float("inf")):
    """Resolve `(path, source, name[, members])` targets in one parser process; an unproven one is `({}, ())`.

    Raises when the process itself fails, so the caller can tell that from targets the parser could not prove.
    """
    from .processes import capture, temporary_workdir
    from .slicing import physical_lines
    from .snapshot import MAX_FILE_BYTES

    entries = [_dependency_entry(entry) for entry in entries]
    results = [({}, ())] * len(entries)
    repo = Path(__file__).resolve().parents[1] if repo is None else Path(repo)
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
        found = capture(argv, work, payload, read, min(deadline, time.monotonic() + 5 + len(accepted)),
                        label="Dependências", env=env)
    return [found.get(index, result) for index, result in enumerate(results)]


def dependency_batch(entries, *, repo=None):
    """`resolve_batch` for optional context: a failure leaves every target as `({}, ())`."""
    from .review import ProviderError

    entries = list(entries)
    try:
        return resolve_batch(entries, repo=repo)
    except (OSError, ProviderError, ValueError, RecursionError):
        return [({}, ())] * len(entries)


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


if __name__ == "__main__":
    # Isolated script mode omits the package directory. Make only the bundled
    # worker importable here, then restore the search path before loading grammars.
    sys.path.append(str(Path(__file__).resolve().parent))
    from _syntax.worker import main
    sys.path.pop()
    main()
else:
    from ._syntax.typescript import _selected_lines as _selected_lines
