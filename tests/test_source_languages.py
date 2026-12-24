"""The source catalog classifies names without inspecting repository contents."""

import builtins
import os

import pytest

from anaconda_harness.languages import SOURCE_EXTENSIONS, language_for


@pytest.mark.parametrize(
    ("language", "extensions"),
    [
        ("Ada", (".adb", ".ads")),
        ("Batch", (".bat", ".cmd")),
        ("COBOL", (".cob", ".cbl")),
        ("Fortran", (".f", ".for", ".f90", ".f95", ".f03", ".f08")),
        ("Visual Basic", (".vb",)),
        ("VBScript", (".vbs",)),
        ("Lisp", (".lisp", ".lsp")),
        ("Pascal", (".pas", ".dpr")),
        ("Tcl", (".tcl",)),
        ("D", (".d",)),
        ("Crystal", (".cr",)),
        ("Haxe", (".hx",)),
        ("Vala", (".vala",)),
        ("CoffeeScript", (".coffee",)),
        ("GDScript", (".gd",)),
        ("Luau", (".luau",)),
        ("SystemVerilog", (".sv", ".svh")),
        ("VHDL", (".vhd", ".vhdl")),
        ("Assembly", (".asm", ".s")),
        ("Bash", (".bash",)),
        ("C", (".c",)),
        ("C / C++ / Objective-C header", (".h",)),
        ("C++", (".cc", ".cpp", ".cxx", ".hh", ".hpp", ".hxx")),
        ("C#", (".cs",)),
        ("CMake", (".cmake",)),
        ("Clojure", (".clj", ".cljc", ".cljs")),
        ("CSS", (".css",)),
        ("Dart", (".dart",)),
        ("Elixir", (".ex", ".exs")),
        ("Erlang", (".erl", ".hrl")),
        ("F# / Forth", (".fs",)),
        ("F#", (".fsi", ".fsx")),
        ("Fish", (".fish",)),
        ("Go", (".go",)),
        ("Groovy", (".groovy", ".gradle")),
        ("Haskell", (".hs", ".lhs")),
        ("HTML", (".htm", ".html")),
        ("Java", (".java",)),
        ("JavaScript", (".cjs", ".js", ".jsx", ".mjs")),
        ("Julia", (".jl",)),
        ("Kotlin", (".kt", ".kts")),
        ("Lua", (".lua",)),
        ("Nim", (".nim", ".nims")),
        ("Objective-C / MATLAB / Octave", (".m",)),
        ("Objective-C++", (".mm",)),
        ("OCaml / Standard ML", (".ml",)),
        ("OCaml", (".mli",)),
        ("Perl / Prolog", (".pl",)),
        ("Perl", (".pm",)),
        ("PHP", (".php",)),
        ("PowerShell", (".ps1", ".psm1")),
        ("Python", (".py", ".pyi", ".pyw")),
        ("R / Rebol", (".r",)),
        ("Ruby", (".rb", ".rake")),
        ("Rust", (".rs",)),
        ("Scala", (".scala",)),
        ("SCSS", (".scss",)),
        ("Shell", (".sh",)),
        ("Solidity", (".sol",)),
        ("SQL", (".sql",)),
        ("Svelte", (".svelte",)),
        ("Swift", (".swift",)),
        ("TypeScript", (".cts", ".mts", ".ts", ".tsx")),
        ("Vue", (".vue",)),
        ("Zig", (".zig",)),
        ("Zsh", (".zsh",)),
    ],
)
def test_known_source_extensions(language, extensions):
    for extension in extensions:
        assert extension in SOURCE_EXTENSIONS
        assert language_for("src/example" + extension) == language


def test_all_legacy_snapshot_extensions_remain_available():
    legacy_extensions = {
        ".bash", ".c", ".cc", ".cpp", ".cs", ".css", ".dart", ".erl", ".ex",
        ".exs", ".go", ".h", ".hpp", ".hrl", ".hs", ".html", ".java", ".js",
        ".jsx", ".kt", ".kts", ".lua", ".m", ".mjs", ".ml", ".mli", ".mm",
        ".php", ".pl", ".ps1", ".py", ".rb", ".rs", ".scala", ".scss", ".sh",
        ".sql", ".svelte", ".swift", ".ts", ".tsx", ".vue", ".zig",
    }
    assert legacy_extensions <= SOURCE_EXTENSIONS
    assert all(language_for("source" + ext) for ext in legacy_extensions)


def test_extensions_are_immutable_normalized_and_classifiable():
    assert isinstance(SOURCE_EXTENSIONS, frozenset)
    for extension in SOURCE_EXTENSIONS:
        assert extension.startswith(".") and extension == extension.lower()
        assert not any(char in extension for char in "*?[]")
        assert language_for("example" + extension)


@pytest.mark.parametrize(
    ("path", "language"),
    [
        ("Makefile", "Make"),
        ("build/makefile", "Make"),
        ("build/GNUmakefile", "Make"),
        ("deploy/Dockerfile", "Dockerfile"),
        ("deploy/Containerfile", "Dockerfile"),
        ("Rakefile", "Ruby"),
        ("ci/Jenkinsfile", "Groovy"),
        ("src/CMakeLists.txt", "CMake"),
        ("src/example.CXX", "C++"),
        ("pages/[id]/[...slug].tsx", "TypeScript"),
        (r"src\nested\example.MTS", "TypeScript"),
        (r"C:\repo\Jenkinsfile", "Groovy"),
    ],
)
def test_known_names_and_portable_paths(path, language):
    assert language_for(path) == language


@pytest.mark.parametrize(
    "path",
    [
        "", ".", "src/", "src/example.py/", ".py", ".env", ".env.local",
        ".gitignore", ".bashrc", "README.md", "guide.rst", "notes.txt",
        "settings.json", "settings.toml", "settings.yaml", "settings.yml",
        "settings.ini", "settings.properties", "go.mod", "notebook.ipynb",
        "archive.zip", "image.png", "font.woff2", "binary.exe", "lib.dll",
        "object.o", "module.pyc", "private.pem", "private.key", "private.p12",
        "unknown.extension", "Dockerfile.dev",
    ],
)
def test_non_source_paths_are_not_classified(path):
    assert language_for(path) is None


def test_classification_never_accesses_file_contents_or_metadata(monkeypatch):
    def fail_on_access(*args, **kwargs):
        raise AssertionError("classifying a path must not access the filesystem")

    with monkeypatch.context() as patch:
        patch.setattr(builtins, "open", fail_on_access)
        patch.setattr(os, "stat", fail_on_access)
        patch.setattr(os, "lstat", fail_on_access)
        labels = [language_for("does/not/exist.py"), language_for("docs/readme.md")]
    assert labels == ["Python", None]
