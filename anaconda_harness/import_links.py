"""Which files of the scope depend on which, in the languages other than Python.

Scripts, C, Dart and Ruby name a file, so the operand of the import is resolved against the paths of the commit. Go names a
directory, and Rust names modules. Java, Kotlin, C#, PHP and Swift name types, so a type written in a file links to the
file that declares it, when the package or an import makes it visible. So do the names of a Go package, and the
constants of Ruby whose file has the name that autoloading asks for. Nothing is downloaded or executed, and a name with
no file, or with more than one, makes no link.
"""
from __future__ import annotations

import json
import posixpath
from collections import Counter, defaultdict
from functools import cached_property
from pathlib import PurePosixPath
from typing import NamedTuple

from . import lazy_re as re
from .languages import C_SUFFIXES, SCRIPT_SUFFIXES
from .name_imports import references
from .slicing import physical_lines
from .source_layout import _masked

TYPED = frozenset({".java", ".kt", ".kts", ".cs", ".php", ".swift"})
SUFFIXES = frozenset({*SCRIPT_SUFFIXES, *C_SUFFIXES, *TYPED, ".go", ".rs", ".rb", ".dart"})
# These files load or expand in the order of the imports, so a cycle among them can fail. The others only name types.
ORDERED = frozenset({*SCRIPT_SUFFIXES, *C_SUFFIXES, ".rb"})
_TYPED_SCRIPT = (".ts", ".tsx", ".d.ts", ".mts", ".cts")
_PLAIN_SCRIPT = (".js", ".jsx", ".mjs", ".cjs")
_SCRIPT_ORDER = (*_TYPED_SCRIPT, *_PLAIN_SCRIPT, ".vue", ".svelte")
_COMPILED = {".js": (".ts", ".tsx", ".d.ts"), ".jsx": (".tsx",), ".mjs": (".mts", ".d.mts"), ".cjs": (".cts", ".d.cts"),
             ".ts": (".d.ts",), ".tsx": (".d.ts",), ".mts": (".d.mts",), ".cts": (".d.cts",)}
# A name after `.` belongs to a type or a package. `$name` is a PHP variable, and `->name` and `::name` are its members.
MANIFESTS = frozenset({"go.mod", "package.json", "pubspec.yaml"})  # what gives the name of a module or package of the project
_GO_MODULE = re.compile(r"(?m)^module[ \t]+\"?([^\s\"/][^\s\"]*)")
_DART_PACKAGE = re.compile(r"(?m)^name:[ \t]*[\"']?(\w+)")
_NAMED = re.compile(r"(?:(?<![\w$.])|(?<=\.\.))[^\W\d]\w*")
_NAMED_PHP = re.compile(r"(?<![\w$\\])(?<!->)(?<!::)[^\W\d]\w*(?!\\)")
_QUALIFIED = re.compile(r"(?<![\w$.\\])[^\W\d]\w*(?:[.\\]\w+){1,12}")
_ROOTED = re.compile(r"(?<!\w)\\(\w+(?:\\\w+)*)")
_PACKAGE = {
    ".java": re.compile(r"[ \t]*package[ \t]+([\w.]+)"), ".kt": re.compile(r"[ \t]*package[ \t]+([\w.`]+)"),
    ".cs": re.compile(r"[ \t]*namespace[ \t]+([\w.]+)"), ".php": re.compile(r"[ \t]*namespace[ \t]+([\w\\]+)"),
}
_PACKAGE[".kts"] = _PACKAGE[".kt"]
_TYPE = re.compile(r"(?<![\w.$])(?:(namespace|extension)|class|interface|enum|record|struct|trait|object|protocol|actor|typealias|delegate)"
                   r"[ \t]+(?:class[ \t]+|struct[ \t]+)?([A-Z_]\w*)|[{}]")
_TOP_KOTLIN = re.compile(r"(?:(?:public|internal|(?P<own>private)|inline|suspend|infix|operator|tailrec|const|expect|actual|lateinit|external)[ \t]+)*"
                         r"(?:fun(?:[ \t]*<[^>]*>)?|val|var|typealias)[ \t]+(?:[\w<>?, .*]+\.)?(?P<name>[\w]+)")
_PRIVATE = re.compile(r"\b(?:file)?private[ \t]+(?:\w+[ \t]+)*$")
_IMPORT_KOTLIN = re.compile(r"[ \t]*import[ \t]+([\w.`]+?)(\.\*)?(?:[ \t]+as[ \t]+(\w+))?[ \t]*;?[ \t]*$")
_IMPORT_JAVA = re.compile(r"[ \t]*import[ \t]+(?:static[ \t]+)?([\w.]+?)(\.\*)?[ \t]*;")
_IMPORT_SWIFT = re.compile(r"[ \t]*(?:@\w+(?:\([^()]*\))?[ \t]+)*(?:(?:public|internal|private|package|fileprivate)[ \t]+)?import[ \t]+(?:(?:struct|class|enum|protocol|typealias|func|var|let)[ \t]+)?(\w+)")
_MODULE_SWIFT = re.compile(r"(?:^|/)(?:Sources|Tests|Benchmarks|Plugins)/([^/]+)/")  # the folders of the Swift package manager
_USING = re.compile(r"[ \t]*(?:global[ \t]+)?using[ \t]+(?:static[ \t]+)?(?:\w+[ \t]*=[ \t]*)?([\w.]+)[ \t]*;")
_USE_PHP = re.compile(r"use[ \t]+(?:function[ \t]+|const[ \t]+)?\\?([\w\\]+)(?:[ \t]+as[ \t]+(\w+))?[ \t]*([;,{])")
_RUST_USE = re.compile(r"\buse[ \t\n]+([^;]{1,4000});|\bmod[ \t]+(\w+)[ \t\n]*\{|[{}]")
_RUST_MOD = re.compile(r"[ \t]*(?:pub(?:[ \t]*\([^()]*\))?[ \t]+)?mod[ \t]+(\w+)[ \t]*;")
_RUBY = re.compile(r"[ \t]*(require_relative|require|load|autoload)\b")
_RUBY_FILE = re.compile(r"[ \t(]*(?::\w+[ \t]*,[ \t]*)?[\"']([^\"'#\\]+)[\"']")
_RUBY_TYPE = re.compile(r"^[ \t]*(?:class|module)[ \t]+((?:[A-Z]\w*::)*)([A-Z]\w*)")
_RUBY_NAME = re.compile(r"(?<![\w:.@$])(?:::)?((?:[A-Z]\w*::)*)([A-Z]\w*[a-z]\w*)(?!\w|[ \t]*=[^=~>])")
_RUBY_LIBRARY = frozenset("""Array Benchmark Comparable Complex Data Date DateTime Digest Dir Encoding Enumerable Enumerator Etc Exception Fiber File FileUtils
    Find Float Forwardable Hash Integer Kernel Logger Marshal Math Method Module Monitor Mutex Net Numeric Object Observable Open3 Pathname Proc Process
    Queue Random Range Rational Regexp Resolv SecureRandom Set Shellwords Signal Singleton Socket StandardError String StringIO Struct Symbol Tempfile
    Thread Time Timeout Zlib""".split())
_GO_PACKAGE = re.compile(r"package[ \t]+(\w+)")
_GO_BODY = re.compile(r"\b(?:struct|interface)[ \t]*\{[ \t]*$")
_GO_FIELD = re.compile(r"[ \t]+\w+(?:,[ \t]*\w+)*(?=[ \t]+\S|\()")
_GO_METHOD = re.compile(r"(func[ \t]*\([^()]*\))[ \t]*\w+")
_NAMED_GO = re.compile(r"(?:(?<![\w.])|(?<=\.\.\.))[A-Z]\w*+(?![ \t]*:(?!=))")  # not the field of a literal
_GO_TOP = re.compile(r"(?:func[ \t]+|type[ \t]+)([A-Z]\w*)")
_GO_GROUP = re.compile(r"[ \t]+([A-Z]\w*)[ \t]+(?:struct|interface|func|map|\*|\[|[\w.]+[ \t]*$)")
_TYPE_ONLY = re.compile(r"[ \t]*(?:import|export)[ \t]+type\b(?![ \t]*(?:from\b|,|=))")
_FROM = re.compile(r"\bfrom\b|;[ \t]*$")


_MOST_NESTED = 24  # types or modules one inside the other


class Links(NamedTuple):
    edges: dict[tuple[str, str], bool]  # (file, file or Go folder with a final "/") -> whether it is only a deferred import
    files: Counter  # suffix -> files that were read
    missing: list[tuple[str, str]]  # (file, what it imports) when the project should have that file or folder and has not


def module_names(manifests: dict[str, str]) -> dict[str, dict[str, str | None]]:
    """Map each module or package to its folder. A duplicate npm name is local but its folder is unknown."""
    found = {name: {} for name in MANIFESTS}
    for path, text in manifests.items():
        folder, _, name = path.rpartition("/")
        if name == "go.mod":
            module = match[1] if (match := _GO_MODULE.search(text)) else None
        elif name == "pubspec.yaml":
            module = match[1] if (match := _DART_PACKAGE.search(text)) else None
        else:
            try:
                value = json.loads(text)
            except (ValueError, RecursionError):
                continue
            module = value.get("name") if isinstance(value, dict) else None
        if module and isinstance(module, str):
            if name == "package.json" and module in found[name]:
                found[name][module] = None
            else:
                found[name].setdefault(module, folder)
    return found


def link(files: dict[str, str], names: dict[str, dict[str, str | None]] | None = None, others=frozenset(), *, on_script=None) -> Links:
    """The links among these files. The caller decides which ones to read, and `names` comes from `module_names`.

    `others` has every path of the commit, so an import of a file that was not read does not count as a missing one.
    `on_script` can keep the source, target, line and deferred flag of each resolved script import before aggregation.
    """
    names, tree = names or {}, _Tree(files, others)
    edges, missing, read = {}, [], Counter()
    groups = defaultdict(dict)
    for path, source in files.items():
        suffix = PurePosixPath(path).suffix.casefold()
        family = ("script" if suffix in SCRIPT_SUFFIXES else "c" if suffix in C_SUFFIXES else ".kt" if suffix == ".kts" else suffix)
        if suffix in SUFFIXES:
            groups["typed" if suffix in {".java", ".kt", ".kts"} else family][path] = source
            read[suffix] += 1
    for family, group in groups.items():
        if family == "script":
            found = _scripts(group, tree, names.get("package.json", {}), on_script)
        elif family == ".go":
            found = _go(group, tree, names.get("go.mod", {}))
        elif family == ".dart":
            found = _dart(group, tree, names.get("pubspec.yaml", {}))
        else:
            found = {"c": _includes, ".rb": _ruby, ".rs": _rust}.get(family, _types)(group, tree)
        for source, target, deferred in found:
            if target is None:
                missing.append((source, deferred))
            elif source != target:
                edges[source, target] = edges.get((source, target), True) and deferred
    return Links(edges, read, missing)


class _Tree:
    """What exists in the commit besides the files that were read."""

    def __init__(self, files, others):
        self.paths = files.keys() | others

    @cached_property
    def folders(self):
        return {"/".join(parts[:end]) for path in self.paths if (parts := path.split("/")) for end in range(len(parts))}


# Files that name files. A target of None comes with the name that has no file.


def _by_suffix(paths):
    """{the last parts of a path: the paths that end with them}."""
    ends = defaultdict(set)
    for path in paths:
        parts = path.split("/")
        for start in range(len(parts)):
            ends["/".join(parts[start:])].add(path)
    return ends


def _alias_file(path, ends, module, typed):
    """Choose the nearest alias root. Extension preference only breaks ties inside that same root."""
    roots = {}
    for ending in _script_options(module[2:], typed):
        for candidate in ends.get(ending, ()):
            roots.setdefault(candidate.removesuffix(ending), candidate)
    return roots.get(_nearest(path, roots))


def _scripts(files, tree, packages, on_script):
    known, ends = set(files), _by_suffix(files)
    for path, source in files.items():
        lines = physical_lines(source)
        script = path.endswith(_TYPED_SCRIPT)
        typed = _type_only(lines) if script else frozenset()
        for number, module in references(path, source) or ():
            if module.startswith("."):
                base = posixpath.normpath(posixpath.join(posixpath.dirname(path), module))
                target = _script_file(known, base, script)
                if target is None:
                    # A style sheet, an image or data is no code, and `./a.config` can name `a.config.js`.
                    code = PurePosixPath(base).suffix in {"", *_SCRIPT_ORDER}
                    if code and base not in tree.folders and _script_file(tree.paths, base, script) is None:
                        yield path, None, module
                    continue
            elif module.startswith(("@/", "~/")):
                # The usual aliases of the source folder, which is in the settings of the project.
                target = _alias_file(path, ends, module, script)
                if target is None:
                    continue
            elif (target := _package_file(known, packages, module, script)) is None:
                continue  # an external package
            line = lines[number - 1] if number <= len(lines) else ""
            deferred = number in typed or re.search(r"\bimport[ \t]*\(", line) is not None
            if on_script is not None and path != target:
                on_script(path, target, number, deferred)
            yield path, target, deferred


def _dart(files, tree, packages):
    """`../loja.dart` starts at the file, and `package:loja/loja.dart` in the `lib` folder of that package."""
    for path, source in files.items():
        for _, module in references(path, source) or ():
            scheme, colon, inner = module.partition(":")
            if not colon:
                target = posixpath.normpath(posixpath.join(posixpath.dirname(path), module))
            elif scheme == "package" and (name := inner.partition("/"))[0] in packages:
                target = posixpath.normpath(posixpath.join(packages[name[0]], "lib", name[2]))
            else:
                continue  # the language or another package
            if target in files:
                yield path, target, False
            elif target not in tree.paths and not re.search(r"\.\w+\.dart$", target):  # `loja.g.dart` is generated and often has no commit
                yield path, None, module


def _script_file(known, base, typed):
    return next((option for option in _script_options(base, typed) if option in known), None)


def _script_options(base, typed):
    """The files that an operand can name. The compiler of TypeScript reads `a.ts` or `a.d.ts` for `./a.js`."""
    stem, suffix = posixpath.splitext(base)
    compiled = [stem + other for other in _COMPILED.get(suffix, ())]
    order = _SCRIPT_ORDER if typed else (*_PLAIN_SCRIPT, *_SCRIPT_ORDER)
    first = compiled if typed and suffix in {".js", ".jsx", ".mjs", ".cjs"} else []
    index = "index" if base == "." else f"{base}/index"  # the examples and the tests of a library import its root
    return [*first, base, *compiled, *(base + other for other in order), *(index + other for other in order)]


def _package_file(known, packages, module, typed):
    """The source of a package of the same project. Its `main` often names a file that only the build creates."""
    parts = module.split("/")
    size = 2 if module.startswith("@") else 1
    if (folder := packages.get("/".join(parts[:size]))) is None:
        return None
    inner = "/".join(parts[size:]) or "index"
    options = (_script_file(known, posixpath.join(folder, start, inner), typed) for start in ("src", "", "lib"))
    return next((option for option in options if option), None)


def _type_only(lines):
    """The lines of `import type ... from`, which the compiler erases."""
    found, inside = set(), False
    for number, line in enumerate(lines, 1):
        inside = inside or _TYPE_ONLY.match(line) is not None
        if inside:
            found.add(number)
            inside = _FROM.search(line) is None
    return found


def _includes(files, _tree):
    """An include with no file makes no link and no notice, since quotes also name the headers of other projects."""
    ends = _by_suffix(files)
    for path, source in files.items():
        lines = physical_lines(source.removeprefix("\ufeff"))
        for number, name in references(path, source) or ():
            quoted = re.match(r'[ \t]*#[ \t]*(?:include|import)[ \t]*"', lines[number - 1]) is not None
            beside = posixpath.normpath(posixpath.join(posixpath.dirname(path), name))
            if quoted and beside in files:
                yield path, beside, False
            elif quoted or "/" in name:  # <string.h> is the system's, even in a project with a file named so
                if target := _nearest(path, ends.get(re.sub(r"^(?:\.\./)+", "", posixpath.normpath(name)), ())):
                    yield path, target, False


def _nearest(path, options):
    """The option that shares the most folders with `path`. Two equally near ones make no link."""
    if len(options) < 2:
        return next(iter(options), None)
    parts = path.split("/")[:-1]
    shared = {option: sum(1 for _ in _common(parts, option.split("/")[:-1])) for option in options}
    best = max(shared.values())
    near = [option for option, number in shared.items() if number == best]
    return near[0] if len(near) == 1 else None


def _common(first, second):
    for one, other in zip(first, second):
        if one != other:
            return
        yield one


def _ruby(files, tree):
    ends = _by_suffix(files)
    for path, source in files.items():
        for _, word, operand, inside in ruby_operands(source):
            name = operand if operand.endswith(".rb") else operand + ".rb"
            deferred = word == "autoload" or inside
            if word == "require_relative" or name.startswith("."):
                target = posixpath.normpath(posixpath.join(posixpath.dirname(path), name))
                if target in files:
                    yield path, target, deferred
                elif target not in tree.paths and not any(f"{target.removesuffix('.rb')}{other}" in tree.paths for other in (".c", ".so", ".rb.erb")):
                    yield path, None, operand
            else:
                options = {option for option in ends.get(name, ()) if "/" in name or _on_load_path(option, name, path)}
                if target := _nearest(path, options):
                    yield path, target, deferred


    yield from _ruby_constants(files)


def ruby_operands(source):
    """(line, `require` or a word like it, the file that it names, whether it is inside a method)."""
    for number, (line, row) in enumerate(zip(physical_lines(source), _masked(".rb", source) or ()), 1):
        if (match := _RUBY.match(row)) and (operand := _RUBY_FILE.match(line, match.end())):
            yield number, match[1], operand[1], re.match(r"[ \t]{4}", line) is not None


def _ruby_constants(files):
    """`Site` links to the `site.rb` that declares it, which is how Rails and `autoload` find a constant."""
    declared, used = defaultdict(set), {}
    for path, source in files.items():
        rows = _masked(".rb", source) or ()
        # `module Jekyll` around the code of a file only opens the name again.
        used[path] = {name for row in rows for name in _RUBY_NAME.findall(_RUBY_TYPE.sub("", row))}
        stem = PurePosixPath(path).stem.replace("_", "")
        for row in rows:
            if (match := _RUBY_TYPE.match(row)) and match[2].casefold() == stem:
                declared[match[2]].add(path)
    for path, names in used.items():
        for around, name in names:
            if path in (options := declared.get(name, ())) or not around and name in _RUBY_LIBRARY:
                continue
            folders = around.replace("::", "/").casefold()
            inside = {option for option in options if folders and posixpath.dirname(option).replace("_", "").endswith(folders.rstrip("/"))}
            if target := _nearest(path, inside or options):
                yield path, target, True


def _on_load_path(option, name, path):
    """`require "helper"` finds a file of `lib`, or of the `test` or `spec` folder that has this file."""
    folder = f"/{option}".removesuffix(name)
    return folder.endswith("/lib/") or folder.endswith(("/test/", "/spec/")) and f"/{path}".startswith(folder)


# Languages that name directories, modules or types


def _go(files, tree, modules):
    folders = {posixpath.dirname(path) for path in files}
    roots = sorted(modules.items(), key=lambda item: -len(item[0]))
    for path, source in files.items():
        for _, name in references(path, source) or ():
            module, root = next((item for item in roots if name == item[0] or name.startswith(item[0] + "/")), (None, ""))
            if module is not None:
                folder = posixpath.join(root, name[len(module) + 1:]).rstrip("/")
                if folder in folders and folder != posixpath.dirname(path):
                    yield path, (folder or ".") + "/", False
                elif folder not in tree.folders:
                    yield path, None, name
    yield from _go_packages(files)


def _go_packages(files):
    """An exported type or function links the files of its package, which need no import to use it."""
    packages = defaultdict(dict)
    for path, source in files.items():
        rows = _masked(".go", source) or ()
        name = next((match[1] for row in rows if (match := _GO_PACKAGE.match(row))), "")
        packages[posixpath.dirname(path), name][path] = rows
    for package in packages.values():
        declared, used = defaultdict(set), {}
        for path, rows in package.items():
            names, used[path] = _go_names(rows)
            for name in names:
                declared[name].add(path)
        for path, names in used.items():
            for name in names & declared.keys():
                if path not in declared[name]:
                    yield path, min(declared[name]), False  # the others are the same name for other systems


def _go_names(rows):
    """(the exported types and functions of a file, the names that it uses)."""
    declared, used, group, body = set(), set(), False, False
    for row in rows:
        group = row.startswith("type (") or group and not row.startswith(")")
        if match := _GO_TOP.match(row) or group and _GO_GROUP.match(row):
            declared.add(match[1])
        if body and (match := _GO_FIELD.match(row)):
            row = row[match.end():]  # the name of a field or of a method of an interface
        body = _GO_BODY.search(row) is not None or body and row.strip() != "}"
        used.update(_NAMED_GO.findall(_GO_METHOD.sub(r"\1", row, count=1)))
    return declared, used


def _rust(files, _tree):
    roots = {posixpath.dirname(path) for path in files if posixpath.basename(path) in {"lib.rs", "main.rs"}}
    crates = {}
    for root in roots:
        folder = posixpath.dirname(root) if posixpath.basename(root) == "src" else root
        crates.setdefault(posixpath.basename(folder).replace("-", "_"), root)

    def home(path):
        """(the folder of the crate, the names of the module of a file)."""
        folder = posixpath.dirname(path)
        root = max((r for r in roots if folder == r or folder.startswith(r + "/") or not r), key=len, default=None)
        if root is None:
            return None, ()
        parts = path[len(root) + bool(root):].removesuffix(".rs").split("/")
        return root, tuple(parts[:-1] if parts[-1] in {"mod", "lib", "main"} else parts)

    def module(root, names):
        """The file of the longest known module, as in `crate::routing::Router`."""
        for end in range(min(len(names), _MOST_NESTED), 0, -1):
            base = posixpath.join(root, *names[:end])
            for option in (base + ".rs", base + "/mod.rs"):
                if option in files:
                    return option
        return next((option for option in (posixpath.join(root, "lib.rs"), posixpath.join(root, "main.rs")) if option in files), None)

    for path, source in files.items():
        root, here = home(path)
        rows = _masked(".rs", source) or ()
        for row in rows:
            if match := _RUST_MOD.match(row):
                folder = posixpath.dirname(path) if posixpath.basename(path) in {"mod.rs", "lib.rs", "main.rs"} else path.removesuffix(".rs")
                target = next((o for o in (f"{folder}/{match[1]}.rs".lstrip("/"), f"{folder}/{match[1]}/mod.rs".lstrip("/")) if o in files), None)
                if target:
                    yield path, target, False
        inside, held = [], []  # the braces that are open, and the names of the ones of `mod name { }`
        for match in _RUST_USE.finditer("\n".join(rows)):
            if match[1] is None:
                if match[0] != "}":
                    inside.append(match[2])
                    held += [match[2]] if match[2] else []
                elif inside and inside.pop():
                    held.pop()
                continue
            if len(held) > _MOST_NESTED:
                continue  # text made to be slow
            for names in _use_tree(match[1]):
                if names[0] == "crate" and root is not None:
                    yield path, module(root, names[1:]), False
                elif names[0] in {"self", "super"} and root is not None:
                    up = sum(1 for name in names if name == "super")
                    rest = [name for name in names if name not in {"self", "super"}]
                    now = [*here, *held]
                    yield path, module(root, [*now[:max(0, len(now) - up)], *rest]), False
                elif names[0] in crates and crates[names[0]] != root:
                    yield path, module(crates[names[0]], names[1:]), False


def _use_tree(text):
    """The full paths of `a::{b, c::{d, e as f}}`, without the names after `as`."""
    found, stack, names, position = [], [], [], 0
    tokens = re.findall(r"\w+|::|[{},*]", re.sub(r"\bas\s+\w+", "", text))
    while position < len(tokens) and len(found) < 500:
        token = tokens[position]
        if token == "{":
            stack.append(list(names))
        elif token in {",", "}"}:
            if names and names != (stack[-1] if stack else []):
                found.append(tuple(names))
            names = list(stack[-1]) if stack else []
            if token == "}" and stack:
                stack.pop()
                names = []
        elif token not in {"::", "*"}:
            names = [*names, token]
        position += 1
    if names and not stack:
        found.append(tuple(names))
    return [item for item in found if item]


class _File(NamedTuple):
    package: str
    types: set[tuple[str, str]]  # (the types around it, name)
    exact: dict[str, str]  # visible name -> full name of an import
    packages: set[str]  # packages whose types are all visible
    words: set[str]
    full: set[str]  # full names, imported or written in the code
    around: set[str]  # types that this file continues, whose nested types it sees
    own: set[str]  # what only this file sees


def _types(files, _tree):
    """A type written in a file links to its declaration when an import or the package makes it visible."""
    declared, described = defaultdict(set), {}  # (package, name) -> files. The package of `Outer.Inner` ends with `Outer`.
    for path, source in files.items():
        suffix = PurePosixPath(path).suffix.casefold()
        rows = _masked(suffix, source) or ()
        described[path] = item = _describe(path, suffix, rows)
        for outer, name in item.types:
            declared[".".join(filter(None, (item.package, outer))), name].add(path)
    leaves = defaultdict(set)
    for package, name in declared:
        leaves[name].add(package)
    for path, item in described.items():
        for name in item.words & leaves.keys() - {name for _, name in item.types} - item.own:
            packages = leaves[name]
            full = item.exact.get(name)
            if full is not None:
                visible = [full.rpartition(".")[0]] if full.rpartition(".")[0] in packages else []
            elif found := [package for package in packages if package in item.around]:
                visible = found
            elif item.package in packages:
                visible = [item.package]
            else:
                visible = [package for package in packages if package in item.packages]
            options = {option for package in visible for option in declared[package, name if full is None else full.rpartition(".")[2]]}
            if target := _declaring(path, name if full is None else full.rpartition(".")[2], options):
                yield path, target, False
        for full in item.full:
            # `import a.b.Outer.Inner` and `import static a.b.Tools.total` name a member of the type.
            while full and tuple(full.rpartition(".")[::2]) not in declared:
                full = full.rpartition(".")[0]
            if full and (target := _declaring(path, full.rpartition(".")[2], declared[full.rpartition(".")[0], full.rpartition(".")[2]])):
                yield path, target, False


def _declaring(path, name, options):
    """The file of a type in several parts is the one with its name."""
    if path in options:
        return None
    return _nearest(path, {option for option in options if PurePosixPath(option).stem == name} or options)


def _declarations(suffix, rows):
    """The types of a file, each with the types around it, the ones that other files continue and the private ones of Kotlin and Swift."""
    found, continued, own, stack, pending = set(), set(), set(), [], None
    private = _PRIVATE if suffix in {".kt", ".kts", ".swift"} else None
    for row in rows:
        # Only the first marker matters. Rescanning every prefix is quadratic on a line with many declarations.
        partial = row.find("partial")
        if suffix in {".kt", ".kts"} and not stack and row[:1] not in " \t" and (match := _TOP_KOTLIN.match(row)):
            own.add(match["name"]) if match["own"] else found.add(("", match["name"]))
        for match in _TYPE.finditer(row):
            if match[0] == "{":
                stack.append(pending)
                pending = None
            elif match[0] == "}":
                if stack:
                    stack.pop()
            elif len(stack) <= _MOST_NESTED:
                outer = ".".join(filter(None, stack))
                if match[1] != "namespace":
                    pending = match[2]
                    if match[1] or 0 <= partial <= match.start() - len("partial"):
                        continued.add(".".join(filter(None, (outer, pending))))
                    if private and not stack and private.search(row[max(0, match.start() - 60):match.start()]):
                        own.add(pending)
                    elif not match[1]:
                        found.add((outer, pending))
    return found, continued, own


def _describe(path, suffix, rows):
    package, exact, packages, words, written = "", {}, set(), set(), set()
    if suffix == ".swift" and (module := _MODULE_SWIFT.search(path)):
        package = module[1]
    for row in rows:
        if not package and (match := _PACKAGE.get(suffix) and _PACKAGE[suffix].match(row)):
            package = match[1].replace("\\", ".").replace("`", "").strip(".")
            continue
        match = None
        if suffix in {".java", ".kt", ".kts"}:
            match = (_IMPORT_JAVA if suffix == ".java" else _IMPORT_KOTLIN).match(row)
            if match and match[2]:
                packages.add(match[1])
            elif match:
                full = match[1].replace("`", "")
                exact[(match[3] if suffix != ".java" else None) or full.rpartition(".")[2]] = full
        elif suffix == ".cs" and (match := _USING.match(row)):
            packages.add(match[1])
        elif suffix == ".swift" and (match := _IMPORT_SWIFT.match(row)):
            packages.add(match[1])
        elif suffix == ".php" and (match := _USE_PHP.match(row)):
            full = match[1].replace("\\", ".").strip(".")
            if match[3] == "{":
                packages.add(full)
            else:
                exact[match[2] or full.rpartition(".")[2]] = full
        if not match:
            words.update((_NAMED_PHP if suffix == ".php" else _NAMED).findall(row))
            written.update(name.replace("\\", ".") for name in _QUALIFIED.findall(row))
            if suffix == ".php":
                written.update("." + name.replace("\\", ".") for name in _ROOTED.findall(row))
    if suffix == ".cs":  # `namespace A.B` also sees the types of `A`
        parts = package.split(".")
        packages.update(".".join(parts[:end]) for end in range(1, len(parts)))
    full = set(exact.values())
    for name in written:
        first, _, rest = name.partition(".")
        if not first:
            full.add(rest)
        elif suffix == ".php":
            full.add(f"{exact[first]}.{rest}" if first in exact else f"{package}.{name}" if package else name)
        elif first not in exact:
            full.add(name)
    types, continued, own = _declarations(suffix, rows)
    return _File(package, types, exact, packages, words, full, {".".join(filter(None, (package, name))) for name in continued}, own)
