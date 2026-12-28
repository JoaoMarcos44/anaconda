"""Resolve named Java declarations using the JDK's syntax parser."""
from base64 import b64decode, b64encode
from binascii import Error as Base64Error
from contextlib import suppress
from dataclasses import dataclass, field
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
from threading import Lock
import time
from unicodedata import category
from zipfile import BadZipFile, ZIP_STORED, ZipFile

from . import git_cache, lazy_re as re
from .executables import select
from .processes import capture, temporary_workdir
from .review import ProviderError


_PARSER = Path(__file__).resolve().with_name("JavaScope.java")
_JAVA_BUNDLE_LIMIT = 256 * 1024
_MOST_OUTPUT = 96 * 1024
_CLASS_NAME = r"JavaScope(?:\$[A-Za-z0-9_$]+)?\.class"
_JAVA17_HEADER = b"\xca\xfe\xba\xbe\x00\x00\x00\x3d"
_JAVA_BUNDLE_MANIFEST = "META-INF/anaconda-java.json"
_IDENTIFIER_START = {"Lu", "Ll", "Lt", "Lm", "Lo", "Nl", "Sc", "Pc"}
_IDENTIFIER_PART = _IDENTIFIER_START | {"Nd", "Mc", "Mn"}


_CLOSURE_KINDS = {"chamada", "tipo", "constante", "membro", "referência"}
_CLOSURE_SPANS = {"@", "+", "%"}


@dataclass(frozen=True)
class ClosureResult:
    """Same-file lines of a Java target and the (name, kind, origin) triples it leaves unresolved."""
    rows: dict = field(default_factory=dict)
    unresolved: tuple = ()


class _MethodSpans(dict):
    def __init__(self):
        super().__init__()
        self.compact_imports = []
        self.compact_proven = False


class SyntaxMethods(dict):
    """Methods identified by the local grammar, without JDK dependency information."""


def _syntax_methods(sources, names, repo):
    """Use the isolated outline worker for methods when Java is not installed."""
    from .forensics import native_outlines

    wanted = set(names)
    if not wanted or any(name.count(".") > 1 or any(map(_identifier_ignorable, name)) for name in wanted):
        return None
    # Java expands these escapes before tokenization and ignores some code points in names.
    if any("\\u" in source or any(map(_identifier_ignorable, source.removeprefix("\ufeff"))) for source in sources.values()):
        return None
    matches = {}
    for path, outline in native_outlines(sources, repo).items():
        if outline.get("reason") == "parse_error":
            matches[path] = None
            continue
        if outline["mode"] != "tree_sitter":
            return None
        methods = SyntaxMethods()
        types = [s for s in outline["spans"] if s["kind"] != "method"]
        for name in wanted:
            owner, _, leaf = name.rpartition(".")
            if owner:
                declared = [s for s in types if s["name"] == owner]
                if len(declared) > 1:
                    methods[name] = [(0, 0)]  # The same ambiguity marker as JavaScope.
                    continue
                if not declared:
                    continue
                # The outline only names the direct owner. Do not guess a nested class's qualified name.
                if any(s is not declared[0] and s["line"] <= declared[0]["line"] <= s["end_line"] for s in types):
                    return None
            for span in outline["spans"]:
                if span["kind"] != "method" or span["name"] != leaf or owner and span.get("owner") != owner:
                    continue
                if not span.get("owner") or span.get("isolated") is False:
                    return None
                methods.setdefault(name, []).append((span["line"], span["end_line"]))
        matches[path] = methods
    return matches


def _verified_bundle():
    jar = _PARSER.with_suffix(".jar")
    try:
        if jar.resolve(strict=True) != jar or not jar.is_file():
            return None
        with jar.open("rb") as stream:
            data = stream.read(_JAVA_BUNDLE_LIMIT + 1)
        if len(data) > _JAVA_BUNDLE_LIMIT:
            return None
        with ZipFile(BytesIO(data)) as archive:
            entries = archive.infolist()
            names = {entry.filename for entry in entries}
            if (not {"JavaScope.class", _JAVA_BUNDLE_MANIFEST} <= names or len(names) != len(entries)
                    or sum(entry.file_size for entry in entries) > _JAVA_BUNDLE_LIMIT):
                return None
            classes = {}
            for entry in entries:
                if entry.compress_type != ZIP_STORED or entry.flag_bits:
                    return None
                if entry.filename != _JAVA_BUNDLE_MANIFEST:
                    if not re.fullmatch(_CLASS_NAME, entry.filename):
                        return None
                    bytecode = archive.read(entry)
                    if not bytecode.startswith(_JAVA17_HEADER):
                        return None
                    classes[entry.filename] = sha256(bytecode).hexdigest()
            expected = {
                "schema": 2, "release": 17, "source_sha256": sha256(_PARSER.read_bytes()).hexdigest(),
                "classes": classes,
            }
            if json.loads(archive.read(_JAVA_BUNDLE_MANIFEST)) == expected:
                return data
    except (BadZipFile, OSError, RuntimeError, ValueError):
        return None


def is_java_identifier_start(char):
    return category(char) in _IDENTIFIER_START


def _identifier_ignorable(char):
    code = ord(char)
    return category(char) == "Cf" or code <= 8 or 14 <= code <= 27 or 127 <= code <= 159


def is_java_identifier_part(char):
    return category(char) in _IDENTIFIER_PART or _identifier_ignorable(char)


def _method_arguments(paths, original_names, all_methods):
    if all_methods:
        return ["--all-methods"], False
    encoded = [b64encode(name.encode("utf-8")).decode("ascii") for name in original_names]
    include_helpers = len(paths) == len(original_names) == 1 and "." not in next(iter(original_names))
    if include_helpers:
        encoded.insert(0, "+")
    return encoded, include_helpers


def _digest(source):
    return sha256(source.encode("utf-8")).hexdigest()


def _keep_methods(cache, key, matches):
    kept, items = [], 1
    for methods in matches.values():
        spans = None if methods is None else tuple((name, tuple(found)) for name, found in methods.items())
        items += sum(1 + len(found) for _, found in spans or ())
        kept.append((spans, tuple(getattr(methods, "compact_imports", ())), getattr(methods, "compact_proven", None)))
    cache.keep_answer(key, tuple(kept), items)


def _kept_methods(kept, paths):
    """A new copy for each question, because the caller owns the lists."""
    matches = {}
    for path, (spans, compact_imports, compact_proven) in zip(paths, kept, strict=True):
        methods = None if spans is None else {} if compact_proven is None else _MethodSpans()
        if methods is not None:
            methods.update((name, list(found)) for name, found in spans)
        if isinstance(methods, _MethodSpans):
            methods.compact_imports, methods.compact_proven = list(compact_imports), compact_proven
        matches[path] = methods
    return matches


def _closure_key(java, source, name, require_bundle):
    return "java-closure", java, _digest(source), name, require_bundle


def _keep_closure(cache, key, closure):
    cache.keep_answer(key, (tuple(closure.rows), closure.unresolved), len(closure.rows) + 3 * len(closure.unresolved) + 1)


def _missing_delimiter(source: str) -> bool:
    """Prove a syntax error without trying to lex Java comments or literals."""
    if "\\u" in source:  # The compiler can turn an escape into any delimiter before tokenization.
        return False
    mark = re.search(r"""['"]|/[*/]""", source)
    end = mark.start() if mark else len(source)
    # Count only definite openings and allow every possible closing, even in comments or strings.
    return any(source.count(left, 0, end) > source.count(right) for left, right in ("{}", "()", "[]"))


def find_methods(sources, names, repo, *, require_bundle=False, all_methods=False):
    """Return spans by path, or None when a requested lookup cannot be performed."""
    windows = os.name == "nt"
    java = select("java.exe" if windows else "java", native_windows=windows, excluded_roots=(repo,))
    if java is None:
        return None if require_bundle or all_methods else _syntax_methods(sources, names, repo)
    paths, names = list(sources), tuple(names)
    cache = git_cache.current()
    key = ("java-methods", java, tuple(_digest(sources[path]) for path in paths), names, all_methods, require_bundle)
    if cache is not None and (kept := cache.answer(key)) is not None:
        return _kept_methods(kept, paths)
    if not require_bundle and paths and all(_missing_delimiter(sources[path]) for path in paths):
        return dict.fromkeys(paths)  # Same per-file syntax error as JavaScope.
    payload = b"".join(b64encode(sources[path].removeprefix("\ufeff").encode("utf-8")) + b"\n" for path in paths)
    original_names = {}
    for name in names:
        # The JDK omits identifier-ignorable characters from declaration names.
        declaration_name = "".join(char for char in name if not _identifier_ignorable(char))
        original_names.setdefault(declaration_name, []).append(name)
    # Keep names outside the native Windows code page intact in the child process arguments.
    encoded_names, include_helpers = _method_arguments(paths, original_names, all_methods)
    env = _java_env()
    compact_imports = not all_methods and len(paths) == len(original_names) == 1
    if compact_imports:
        env["ANACONDA_JAVA_IMPORTS"] = "1"
    # The closure of the same target is the next request of a question. The console asks both of one JVM.
    paired = cache is not None and compact_imports and list(original_names) == list(names)
    if paired:
        env["ANACONDA_JAVA_CLOSURE"] = "1"
    matches = {path: _MethodSpans() if compact_imports else {} for path in paths}
    from .slicing import physical_lines

    line_counts = {path: len(physical_lines(sources[path])) for path in paths}

    def read(stream):
        limit = (1 + paired) * _MOST_OUTPUT
        raw = stream.read(limit + 1)
        # The mark is a whole line, the first one when no method was found. Windows ends the lines with CRLF.
        rows, mark, closure = (b"\n" + raw.replace(b"\r\n", b"\n")).partition(b"\n>\n") if paired else (raw, b"", b"")
        if len(raw) > limit or len(rows) > _MOST_OUTPUT:
            raise ValueError("A análise Java excedeu o limite de resultados.")
        if mark:
            source, name = sources[paths[0]], names[0]
            with suppress(ValueError, UnicodeDecodeError, Base64Error):
                found, = _closure_reader([(source, name)])(BytesIO(closure))
                _keep_closure(cache, _closure_key(java, source, name, require_bundle), found)
        for row in rows.decode("utf-8").strip().splitlines():
            index, symbol, start, end = row.split("\t")
            offset = int(index)
            first, last = int(start), int(end)
            if not 0 <= offset < len(paths):
                raise ValueError("A análise Java retornou um arquivo inesperado.")
            path = paths[offset]
            if symbol == "!" and first == last == 0:
                matches[path] = None
                continue
            # A qualified symbol with no source lines has an ambiguous declaring type.
            ambiguous_owner = first == last == 0 and "." in symbol and symbol in original_names
            if not ambiguous_owner and not 1 <= first <= last <= line_counts[path] + 1:
                raise ValueError("A análise Java retornou linhas inválidas.")
            if (symbol != "-" and symbol not in original_names and not (include_helpers and symbol in {"+", "="})
                    and not (compact_imports and symbol in {"%", "~"})
                    and not (all_methods and symbol in {"*", "~", "^"})):
                raise ValueError("A análise Java retornou um símbolo inesperado.")
            if compact_imports and symbol in {"%", "~"}:
                methods = matches[path]
                methods.setdefault("-", []).append((first, last))
                methods.compact_proven = True
                if symbol == "%":
                    methods.compact_imports.append((first, last))
                continue
            for name in original_names.get(symbol, (symbol,)):
                matches[path].setdefault(name, []).append((first, last))
        return matches

    try:
        with temporary_workdir(prefix="anaconda-java-") as work:
            launcher = _java_launcher(work, require_bundle, java)
            if launcher is None:
                return None
            argv = [java, *_JVM, *launcher, *encoded_names]
            found = capture(argv, work, payload, read, time.monotonic() + 20, label="Java", env=env)
        if cache is not None:
            _keep_methods(cache, key, found)
        return found
    except (OSError, ProviderError, ValueError):
        return None


# The process lives for less than a second: the quick compiler and the simple collector save half of that time.
_JVM = ("-Xms16m", "-Xmx160m", "-XX:ActiveProcessorCount=2", "-XX:+IgnoreUnrecognizedVMOptions", "-XX:TieredStopAtLevel=1",
        "-XX:+UseSerialGC")
_COMPILED: dict[tuple[str, str], bytes | None] = {}
_COMPILING = Lock()


def _compiled_bundle(java):
    """The parser compiled once in this process by the JDK of `java`, or None when that JDK cannot do it.

    An installation from the source has no bundle, and `java JavaScope.java` compiles the parser again on every call. The
    classes stay in memory: nothing is kept on disk that another program could change.
    """
    executable = Path(java)
    if not executable.is_absolute():
        return None
    compiler = executable.with_name("javac" + executable.suffix)
    library = executable.parent.parent / "lib"
    release = (library / "ct.sym").is_file()
    modular = (library / "modules").is_file()
    if compiler.is_file() and (release or not modular and not compiler.is_symlink()):
        # System launchers such as macOS /usr/bin/java and javac delegate to
        # a JDK elsewhere. Ask its compiler for the same release explicitly.
        command = [str(compiler), *("-J" + flag for flag in _JVM)]
        release = True
    elif modular:
        # Some modular runtimes ship the compiler without its standalone launcher
        # or historical API archive. These classes only run on this same runtime.
        command = [str(executable), *_JVM, "--module", "jdk.compiler/com.sun.tools.javac.Main"]
    else:
        return None
    command.extend(["--release", "17"] if release else ["-source", "17", "-target", "17", "-Xlint:-options"])
    source = _PARSER.read_bytes()
    key = java, sha256(source).hexdigest()
    with _COMPILING:
        if key not in _COMPILED:
            _COMPILED[key] = _compile(command, source)
        return _COMPILED[key]


def _compile(command, source):
    try:
        with temporary_workdir(prefix="anaconda-javac-") as work:
            parser, classes = Path(work) / "JavaScope.java", Path(work) / "classes"
            parser.write_bytes(source)
            classes.mkdir()
            argv = [*command, "-encoding", "UTF-8", "-proc:none",
                    "-implicit:none", "-classpath", str(classes), "-d", str(classes), str(parser)]
            capture(argv, work, b"", lambda stream: stream.read(4096) and None, time.monotonic() + 15, label="Java", env=_java_env())
            if not (classes / "JavaScope.class").is_file():
                return None
            data = BytesIO()
            with ZipFile(data, "w", ZIP_STORED) as archive:
                for path in sorted(classes.iterdir()):
                    if not re.fullmatch(_CLASS_NAME, path.name) or path.is_symlink():
                        return None
                    with path.open("rb") as stream:
                        bytecode = stream.read(_JAVA_BUNDLE_LIMIT + 1)
                    if not bytecode.startswith(_JAVA17_HEADER) or data.tell() + len(bytecode) > _JAVA_BUNDLE_LIMIT:
                        return None
                    archive.writestr(path.name, bytecode)
        return data.getvalue() if len(data.getvalue()) <= _JAVA_BUNDLE_LIMIT else None
    except (OSError, ProviderError, ValueError):
        return None


def _java_env():
    platform_names = {"SYSTEMROOT", "WINDIR", "PATH", "PATHEXT", "TEMP", "TMP", "TMPDIR"}
    return {key: os.environ[key] for key in os.environ if key.upper() in platform_names}


def _java_launcher(work, require_bundle, java):
    snapshot = Path(work) / "JavaScope.jar"
    # Java splits classpaths on the platform separator even inside a single argument.
    bundle = None
    if os.pathsep not in str(snapshot):
        bundle = _verified_bundle() or (None if require_bundle else _compiled_bundle(java))
    if bundle is not None:
        snapshot.write_bytes(bundle)
        return ["-cp", str(snapshot), "JavaScope"]
    if require_bundle:
        return None
    # Some modular runtimes include jdk.compiler but omit the historical API
    # archive. Explicit --source then fails even for the packaged parser.
    executable = Path(java)
    library = executable.parent.parent / "lib"
    if executable.is_absolute() and (library / "modules").is_file() and not (library / "ct.sym").exists():
        return [str(_PARSER)]
    return ["--source", "17", str(_PARSER)]


def _decoded(text):
    return b64decode(text.encode("ascii"), validate=True).decode("utf-8")


def _closure_reader(entries):
    def read(stream):
        raw = stream.read(_MOST_OUTPUT + 1)
        if len(raw) > _MOST_OUTPUT:
            raise ValueError("A análise Java excedeu o limite de resultados.")
        spans = [[] for _ in entries]
        unresolved = [[] for _ in entries]
        failed = set()
        for row in raw.decode("utf-8").splitlines():
            index, symbol, *fields = row.split("\t")
            offset = int(index)
            if not 0 <= offset < len(entries) or len(fields) != (3 if symbol == "?" else 2):
                raise ValueError("A análise Java retornou um alvo inesperado.")
            if symbol == "?":
                kind, name, origin = fields
                if kind not in _CLOSURE_KINDS:
                    raise ValueError("A análise Java retornou uma espécie inesperada.")
                unresolved[offset].append((_decoded(name), kind, _decoded(origin)))
                continue
            first, last = int(fields[0]), int(fields[1])
            if symbol in {"!", "-"} and first == last == 0:
                failed.add(offset)
                continue
            if symbol not in _CLOSURE_SPANS or not 1 <= first <= last <= len(entries[offset][0].splitlines()) + 1:
                raise ValueError("A análise Java retornou linhas inválidas.")
            spans[offset].append((first, last))
        return [_closure_result(entries[offset][0], spans[offset], unresolved[offset])
                if offset not in failed and spans[offset] else ClosureResult()
                for offset in range(len(entries))]
    return read


def _closure_result(source, spans, unresolved):
    from .slicing import physical_lines

    original = physical_lines(source)
    if any(last > len(original) for _, last in spans):
        return ClosureResult()
    lines = sorted({line for first, last in spans for line in range(first, last + 1)})
    return ClosureResult({line: original[line - 1] for line in lines}, tuple(dict.fromkeys(unresolved)))


def find_closures(entries, repo=None, *, require_bundle=False):
    """Return one ClosureResult per (source, name), empty when the target is absent, ambiguous or Java fails."""
    entries = list(entries)
    empty = [ClosureResult() for _ in entries]
    if not entries:
        return empty
    windows = os.name == "nt"
    java = select("java.exe" if windows else "java", native_windows=windows,
                  excluded_roots=(repo,) if repo is not None else ())
    if java is None:
        return empty
    cache, results = git_cache.current(), list(empty)
    keys = [_closure_key(java, *entry, require_bundle) for entry in entries] if cache is not None else []
    pending = []
    for number, entry in enumerate(entries):
        if cache is None or (kept := cache.answer(keys[number])) is None:
            pending.append(number)
            continue
        from .slicing import physical_lines
        lines = physical_lines(entry[0])
        results[number] = ClosureResult({line: lines[line - 1] for line in kept[0]}, kept[1])
    if not pending:
        return results
    entries = [entries[number] for number in pending]
    payload = b"".join(
        b64encode(source.removeprefix("\ufeff").encode("utf-8")) + b"\t" + b64encode(name.encode("utf-8")) + b"\n"
        for source, name in entries)
    env = _java_env()
    try:
        with temporary_workdir(prefix="anaconda-java-") as work:
            launcher = _java_launcher(work, require_bundle, java)
            if launcher is None:
                return empty
            argv = [java, *_JVM, *launcher, "--closure-deps"]
            found = capture(argv, work, payload, _closure_reader(entries), time.monotonic() + 20,
                            label="Java", env=env)
    except (OSError, ProviderError, ValueError, UnicodeDecodeError, Base64Error):
        return empty
    for number, closure in zip(pending, found, strict=True):
        results[number] = closure
        if cache is not None:
            _keep_closure(cache, keys[number], closure)
    return results
