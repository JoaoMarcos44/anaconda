"""Select TypeScript, Go and Rust excerpts in an isolated parser process."""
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
    repo = Path(repo).resolve()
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


def _interpreter():
    """The base Python on Windows, where the one of a virtual environment is a program that starts it."""
    executable = getattr(sys, "_base_executable", None) if os.name == "nt" else sys.executable
    if not executable or not Path(executable).is_absolute():
        raise OSError("Interpretador Python não localizado.")
    return executable


_NATIVE_PARSERS = {".go": ("Go", "tree_sitter_go"), ".rs": ("Rust", "tree_sitter_rust")}
_INSERTION_PARSERS = {**_NATIVE_PARSERS, ".java": ("Java", "tree_sitter_java")}


def insertion_status(repo, suffix, source, names):
    """Parse the proposed file as data in the bounded worker. Cache only the verdict."""
    from hashlib import sha256
    from .git_cache import current
    from .processes import ProcessLimits, capture, temporary_workdir
    from .review import ProviderError

    # JSX also occurs in plain .js files. Keep TypeScript angle-bracket assertions in non-TSX files.
    label, module = _INSERTION_PARSERS.get(suffix, ("TypeScript", None))
    grammar = suffix if module else ".ts" if suffix in {".ts", ".mts", ".cts"} else ".tsx"
    data = json.dumps((grammar, source, names), ensure_ascii=False, separators=(",", ":")).encode()
    cache = current()
    try:
        root = _parser_path(repo, module) if module else _parser_path(repo)
        if not root:
            return None
        key = ("insertions", root, sha256(data).digest())
        if cache is not None and (kept := cache.answer(key)):
            return kept[0]
        argv = [_interpreter(), "-I", "-S", "-B", str(Path(__file__).resolve()), "--check-insertions", root]
        env = {k: v for k, v in os.environ.items() if k.upper() in {"SYSTEMROOT", "WINDIR"}}
        with temporary_workdir(prefix="anaconda-insert-") as work:
            status = capture(argv, work, data, lambda stream: stream.read(32).strip(), time.monotonic() + 5,
                             env=env, label=label, resource_limits=ProcessLimits(256 * 1024 * 1024, 2))
        if status not in {b"ok", b"syntax", b"conflict"}:
            return None
        answer = status.decode()
        if cache is not None:
            cache.keep_answer(key, (answer,), 1)
        return answer
    except (OSError, ProviderError, ValueError):
        return None


def _excerpt_key(suffix, data, symbol, parser_path, relevant):
    from hashlib import sha256
    return "excerpt", suffix, sha256(data).hexdigest(), symbol, parser_path, relevant


def _dependency_key(suffix, data, name, members, parser_path):
    from hashlib import sha256
    return "dependencies", suffix, sha256(data).hexdigest(), name, members, parser_path


def _keep_dependencies(cache, key, found):
    rows, unresolved = found
    cache.keep_answer(key, (tuple(rows), unresolved), len(rows) + 3 * len(unresolved) + 1)


def _excerpt_variants(source, suffix, symbol, repo, *, relevant=False):
    """The console also asks for the names that the target leaves open, its next request for the same source."""
    from .git_cache import current
    from .processes import capture, temporary_workdir
    from .review import ProviderError
    from .slicing import physical_lines
    from .snapshot import MAX_FILE_BYTES

    cache = current()
    count = 3 if relevant else 2
    empty = tuple({} for _ in range(count))
    data = source.encode("utf-8")
    if len(data) > MAX_FILE_BYTES:
        return empty
    lines = physical_lines(source)

    def kept(variants):
        return tuple({line: lines[line - 1] for line in numbers} for numbers in variants)

    def read(stream, paired):
        # Compact JSON needs at most six bytes per line index, plus list delimiters.
        limit = count * (6 * MAX_FILE_BYTES + 3) + paired * _dependency_limit(len(data))
        raw = stream.read(limit + 1)
        variants = json.loads(raw) if len(raw) <= limit else None
        dependencies = None
        if paired:
            if not isinstance(variants, list) or len(variants) != 2:
                raise ValueError("Linhas do recorte inválidas.")
            variants, dependencies = variants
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
        found = tuple(tuple(sorted(numbers)) for numbers in numbered)
        return found, None if dependencies is None else _dependency_result(dependencies, lines)

    try:
        label, grammar = _NATIVE_PARSERS.get(suffix, ("TypeScript", None))
        parser_path = _parser_path(repo, grammar) if grammar else _parser_path(repo)
        if not parser_path:
            return empty
        key = _excerpt_key(suffix, data, symbol, parser_path, relevant)
        if cache is not None and (variants := cache.answer(key)) is not None:
            return kept(variants)
        env = {key: value for key, value in os.environ.items() if key.upper() in {"SYSTEMROOT", "WINDIR"}}
        argv = [_interpreter(), "-I", "-S", "-B", str(Path(__file__).resolve()), suffix, symbol, parser_path]
        if relevant:
            argv.append("--relevant")

        def ask(paired):
            with temporary_workdir(prefix=f"anaconda-{label.lower()}-") as work:
                return capture([*argv, "--with-deps"] if paired else argv, work, data, lambda stream: read(stream, paired),
                               time.monotonic() + 5, label=label, env=env)

        if cache is None:
            return kept(ask(False)[0])
        try:
            variants, dependencies = ask(True)
        except (OSError, ProviderError, ValueError, RecursionError):
            variants, dependencies = ask(False)  # The second answer never costs the first one.
        cache.keep_answer(key, variants, sum(map(len, variants)) + 1)
        if dependencies is not None:
            _keep_dependencies(cache, _dependency_key(suffix, data, symbol, (), parser_path), dependencies)
        return kept(variants)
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


def _dependency_limit(size):
    return 64 * size + 4096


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


def resolve_batch(entries, *, repo=None, deadline=float("inf"), prefetch=()):
    """Resolve `(path, source, name[, members])` targets in one parser process; an unproven one is `({}, ())`.

    Extra imports may fill the current cache but never start a process or extend its timeout on their own.
    Raises when the process itself fails, so the caller can tell that from targets the parser could not prove.
    """
    from .git_cache import current
    from .processes import capture, temporary_workdir
    from .slicing import physical_lines
    from .snapshot import MAX_FILE_BYTES

    cache, keys = current(), {}
    entries = [_dependency_entry(entry) for entry in entries]
    requested = len(entries)
    if cache is not None:
        entries.extend(_dependency_entry(entry) for entry in prefetch)
    results = [({}, ())] * requested
    repo = Path(__file__).resolve().parents[1] if repo is None else Path(repo)
    paths = {grammar: _parser_path(repo, grammar) for grammar in {_GRAMMARS[entry[0]] for entry in entries}}
    accepted = [index for index, (suffix, source, _, _) in enumerate(entries)
                if paths[_GRAMMARS[suffix]] and len(source.encode("utf-8")) <= MAX_FILE_BYTES]
    sources = dict.fromkeys(entries[index][:2] for index in accepted)
    lines = {key: physical_lines(key[1]) for key in sources}
    if cache is not None:
        for index in accepted:
            suffix, source, name, members = entries[index]
            keys[index] = _dependency_key(suffix, source.encode("utf-8"), name, members, paths[_GRAMMARS[suffix]])
            if (kept := cache.answer(keys[index])) is not None:
                if index < requested:
                    results[index] = {line: lines[suffix, source][line - 1] for line in kept[0]}, kept[1]
                del keys[index]
        accepted = list(keys)
    pending = sum(index < requested for index in accepted)
    if not pending:
        return results
    groups = {}
    for index in accepted:
        groups.setdefault(entries[index][:2], []).append(index)
    payload = json.dumps([[suffix, source, [[entries[index][2], list(entries[index][3])] for index in indices]]
                          for (suffix, source), indices in groups.items()]).encode("utf-8")

    def read(stream):
        limit = _dependency_limit(len(payload) * max(map(len, groups.values())))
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
    argv = [_interpreter(), "-I", "-S", "-B", str(Path(__file__).resolve()), "--deps-batch",
            *sorted({path for path in paths.values() if path})]
    with temporary_workdir(prefix="anaconda-dependencias-") as work:
        found = capture(argv, work, payload, read, min(deadline, time.monotonic() + 5 + pending),
                        label="Dependências", env=env)
    for index, key in keys.items():
        _keep_dependencies(cache, key, found[index])
    return [found.get(index, result) for index, result in enumerate(results)]


def dependency_batch(entries, *, repo=None, deadline=float("inf")):
    """`resolve_batch` for optional context: a failure leaves every target as `({}, ())`."""
    from .review import ProviderError

    entries = list(entries)
    try:
        return resolve_batch(entries, repo=repo, deadline=deadline)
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
