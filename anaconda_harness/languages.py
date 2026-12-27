"""Classify source paths by name alone, without reading or executing files.

This catalog describes filenames; it does not validate contents or authorize
access to a file. In particular, some extensions have more than one use.
"""
from . import lazy_re as re

_EXTENSION_LANGUAGES = {
    ".adb": "Ada",
    ".ads": "Ada",
    ".asm": "Assembly",
    ".astro": "Astro",
    ".bash": "Bash",
    ".bat": "Batch",
    ".c": "C",
    ".cbl": "COBOL",
    ".cc": "C++",
    ".cjs": "JavaScript",
    ".clj": "Clojure",
    ".cljc": "Clojure",
    ".cljs": "Clojure",
    ".cmake": "CMake",
    ".cmd": "Batch",
    ".cob": "COBOL",
    ".coffee": "CoffeeScript",
    ".cpp": "C++",
    ".cr": "Crystal",
    ".cs": "C#",
    ".css": "CSS",
    ".cts": "TypeScript",
    ".cu": "CUDA",
    ".cuh": "CUDA",
    ".cxx": "C++",
    ".d": "D",
    ".dart": "Dart",
    ".dpr": "Pascal",
    ".elm": "Elm",
    ".erl": "Erlang",
    ".ex": "Elixir",
    ".exs": "Elixir",
    ".f": "Fortran",
    ".f03": "Fortran",
    ".f08": "Fortran",
    ".f90": "Fortran",
    ".f95": "Fortran",
    ".fish": "Fish",
    ".for": "Fortran",
    ".fs": "F# / Forth",
    ".fsi": "F#",
    ".fsx": "F#",
    ".gd": "GDScript",
    ".gleam": "Gleam",
    ".go": "Go",
    ".gql": "GraphQL",
    ".gradle": "Groovy",
    ".graphql": "GraphQL",
    ".graphqls": "GraphQL",
    ".groovy": "Groovy",
    ".h": "C / C++ / Objective-C header",
    ".hh": "C++",
    ".hpp": "C++",
    ".hrl": "Erlang",
    ".hs": "Haskell",
    ".htm": "HTML",
    ".html": "HTML",
    ".hx": "Haxe",
    ".hxx": "C++",
    ".java": "Java",
    ".jl": "Julia",
    ".js": "JavaScript",
    ".jsx": "JavaScript",
    ".kt": "Kotlin",
    ".kts": "Kotlin",
    ".lhs": "Haskell",
    ".lisp": "Lisp",
    ".lsp": "Lisp",
    ".lua": "Lua",
    ".luau": "Luau",
    ".m": "Objective-C / MATLAB / Octave",
    ".mjs": "JavaScript",
    ".ml": "OCaml / Standard ML",
    ".mli": "OCaml",
    ".mm": "Objective-C++",
    ".mts": "TypeScript",
    ".nim": "Nim",
    ".nims": "Nim",
    ".pas": "Pascal",
    ".php": "PHP",
    ".php5": "PHP",
    ".php7": "PHP",
    ".php8": "PHP",
    ".phtml": "PHP",
    ".pl": "Perl / Prolog",
    ".pm": "Perl",
    ".prisma": "Prisma",
    ".proto": "Protocol Buffers",
    ".ps1": "PowerShell",
    ".psm1": "PowerShell",
    ".py": "Python",
    ".pyi": "Python",
    ".pyw": "Python",
    ".r": "R / Rebol",
    ".rake": "Ruby",
    ".rb": "Ruby",
    ".rs": "Rust",
    ".s": "Assembly",
    ".scala": "Scala",
    ".scss": "SCSS",
    ".sh": "Shell",
    ".sol": "Solidity",
    ".sql": "SQL",
    ".sv": "SystemVerilog",
    ".svelte": "Svelte",
    ".svh": "SystemVerilog",
    ".swift": "Swift",
    ".tcl": "Tcl",
    ".ts": "TypeScript",
    ".tsx": "TypeScript",
    ".vala": "Vala",
    ".vb": "Visual Basic",
    ".vbs": "VBScript",
    ".vhd": "VHDL",
    ".vhdl": "VHDL",
    ".vue": "Vue",
    ".zig": "Zig",
    ".zsh": "Zsh",
}

# JavaScript is read with the TypeScript rules: the syntax is the same without the types, plus require().
# Languages whose functions are found in the text, without a parser that follows what they use.
C_SUFFIXES = (".c", ".h", ".cc", ".cpp", ".cxx", ".hh", ".hpp", ".hxx")
SCRIPT_SUFFIXES = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")

_FILENAME_LANGUAGES = {
    "cmakelists.txt": "CMake",
    "containerfile": "Dockerfile",
    "dockerfile": "Dockerfile",
    "gnumakefile": "Make",
    "jenkinsfile": "Groovy",
    "makefile": "Make",
    "rakefile": "Ruby",
}

SOURCE_EXTENSIONS = frozenset(_EXTENSION_LANGUAGES)
LANGUAGES = frozenset(_EXTENSION_LANGUAGES.values()) | frozenset(_FILENAME_LANGUAGES.values())


def _key(label):
    return label.strip().casefold().replace(" ", "_")


def _filters():
    selectors = {_key(label): {label} for label in LANGUAGES}
    # A language may share some of its extensions with others, e.g. C and C++ headers.
    for label in LANGUAGES:
        if " / " in label:
            for candidate in label.removesuffix(" header").split(" / "):
                selectors.setdefault(_key(candidate), set()).add(label)
    for extension, label in _EXTENSION_LANGUAGES.items():
        selectors[extension] = selectors[_key(label)]
        selectors.setdefault(extension[1:], selectors[extension])
    return selectors


_FILTERS = _filters()


def language_selection(values):
    """Resolve language labels and suffixes before reading any blobs."""
    selected = set()
    for value in values or ():
        for token in value.split(","):
            labels = _FILTERS.get(_key(token))
            if not labels:
                raise ValueError("Unknown language. Use names or extensions, such as --language=Rust,Java or --language=.ts.")
            selected.update(labels)
    return tuple(sorted(selected))


_FILTER = re.compile(r"""(--(?:linguagem|language|lote|batch))(?:=|\s+|$)(?:"([^"]*)"|'([^']*)'|(\S*))(?=\s|$)""")


def starts_with_filter(value: str) -> bool:
    """A filter marks a local command even when the value is missing or invalid."""
    return bool(_FILTER.match(value))


def split_completed_filters(value: str) -> tuple[str, str]:
    """Leave the option under the cursor intact, using the parser's quoting rules."""
    pos = 0
    while (option := _FILTER.match(value, pos)) and option.end() < len(value):
        pos = option.end()
        while pos < len(value) and value[pos].isspace():
            pos += 1
    return value[:pos], value[pos:]


def filter_argument(value):
    """Separate the leading `languages` and `batch` filters from the console path or query."""
    tokens, batch = [], None
    while value and (option := _FILTER.match(value)):
        name, double, single, plain = option.groups()
        token = double or single or plain or ""
        if name in ("--lote", "--batch"):
            if batch or not token.isascii() or not token.isdecimal() or len(token) > 18 or not int(token):
                raise ValueError("Choose one batch number, starting at 1.")
            batch = int(token)
        else:
            tokens.extend(language_selection([token]))
        value = value[option.end():].lstrip() or None
    filters = {"languages": language_selection(tokens)} if tokens else {}
    return filters | ({"batch": batch} if batch else {}), value


def language_rounds(paths):
    """Give each language its first file before another receives its second."""
    counts, rounds = {}, {}
    for path in paths:
        label = language_for(path)
        rounds[path] = counts.get(label, 0)
        counts[label] = rounds[path] + 1
    return rounds


_FENCE_TAGS = {
    "typescript": ".ts", "javascript": ".js", "csharp": ".cs", "c#": ".cs", "golang": ".go",
    "kotlin": ".kt", "rust": ".rs", "ruby": ".rb", "c++": ".cpp", "python": ".py", "python3": ".py",
}
_FENCE_LABELS = {name.casefold(): name for name in (*LANGUAGES, "JSON", "YAML", "TOML", "XML", "Markdown")}


def fence_language(tag: str) -> str:
    """A display label from the local catalog, never the fence's free-form metadata."""
    key = tag.partition(" ")[0].casefold().lstrip(".")
    return _FENCE_LABELS.get(key) or _EXTENSION_LANGUAGES.get(_FENCE_TAGS.get(key, "." + key), "")


def fence_suffix(tag: str) -> str:
    """Map a Markdown code fence to the extension used for a proposed change."""
    tag = tag.strip().partition(" ")[0].casefold().lstrip(".")
    return _FENCE_TAGS.get(tag, f".{tag}" if tag and language_for(f"x.{tag}") else "")


def language_for(path: str) -> str | None:
    """Return a readable source label for a literal path, if recognized."""
    name = path.replace("\\", "/").rsplit("/", 1)[-1].casefold()
    if name in _FILENAME_LANGUAGES:
        return _FILENAME_LANGUAGES[name]

    dot = name.rfind(".")
    if dot <= 0:
        return None
    return _EXTENSION_LANGUAGES.get(name[dot:])
