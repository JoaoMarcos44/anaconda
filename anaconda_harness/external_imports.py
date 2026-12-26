"""The packages that the code of a project imports and that are not in it, counted by file.

The list of the dependencies is in a data file, which only goes when a question names it. The imports are code, and they
also tell where each package is used.
"""
from __future__ import annotations

import re
import sys
import time
from collections import Counter
from pathlib import PurePosixPath
from typing import NamedTuple

from . import envelope, import_links, name_imports, review_order, snapshot
from .languages import C_SUFFIXES, SCRIPT_SUFFIXES
from .privacy import display_path

NOTE = "pacotes de fora do projeto importados pelo código, com o número de arquivos"
TEST_NOTE = "só pelos testes"
_SECONDS = 4.0
_MOST_BYTES = 8 * 1024 * 1024
_MOST = 40
_NODE = frozenset("""assert async_hooks buffer child_process cluster console constants crypto dgram diagnostics_channel dns domain events fs http http2 https inspector module net os path perf_hooks
    process punycode querystring readline repl stream string_decoder sys timers tls trace_events tty url util v8 vm wasi worker_threads zlib""".split())
_RUST = frozenset("std core alloc crate self super proc_macro test".split())
_RUBY = frozenset("""abbrev base64 benchmark bigdecimal bundler cgi coverage csv date delegate digest drb English erb etc fcntl fiddle fileutils find forwardable getoptlong io ipaddr irb json logger
    matrix monitor mutex_m net nkf objspace observer open-uri open3 openssl optparse ostruct pathname pp prettyprint prime pstore psych pty racc rbconfig readline reline resolv ripper rubygems
    securerandom set shellwords singleton socket stringio strscan syslog tempfile thread time timeout tmpdir tracer tsort un uri weakref yaml zlib""".split())
_C = frozenset("sys arpa netinet net linux bits asm mach machine netdb rpc sound scsi mach-o libkern os".split())
_APPLE = frozenset("Foundation Swift Darwin Glibc Musl Dispatch XCTest Testing CoreFoundation FoundationNetworking FoundationEssentials WinSDK ucrt Android Bionic os".split())
_JVM_SUFFIXES = frozenset({".java", ".kt", ".kts"})
_JVM = ("java.", "javax.", "kotlin.", "jdk.", "sun.")
_PYTHON = re.compile(r"(?m)(?:^|;)[ \t]*(?:from[ \t]+([\w.]+)[ \t]+import\b|import[ \t]+([\w.]+(?:[ \t]+as[ \t]+\w+)?(?:[ \t]*,[ \t]*[\w.]+(?:[ \t]+as[ \t]+\w+)?)*))")
_DOMAINS = frozenset("org com net io dev edu gov br de ru co me app ai fr uk eu info tech".split())
_NAMESPACE = re.compile(r"(?m)^[ \t]*(?:package|namespace)[ \t]+([\w.\\]+)")


class Outside(NamedTuple):
    notes: list[str]
    lines: dict[str, list[int]]  # where the code imports each package for the first time
    texts: dict[str, str]


def find(index, known, permits):
    """The packages from outside that the code imports, or None when no file of a language with imports was read."""
    entries, used = {}, 0
    for path in sorted(known, key=lambda path: (review_order._group(path, frozenset()), path)):
        if PurePosixPath(path).suffix.casefold() in {".py", *import_links.SUFFIXES} and (used := used + known[path].size) <= _MOST_BYTES:
            entries[path] = known[path]
    paths, manifests = snapshot.project_files(index, import_links.MANIFESTS, permits)
    own = _own(paths, manifests)
    texts = {}
    deadline = time.monotonic() + _SECONDS
    for path, contents in snapshot.scan(index, entries, deadline):
        texts[path] = snapshot.text_of(contents)[0] or ""
    declared = {match[1].replace("\\", ".") for text in texts.values() for match in [_NAMESPACE.search(text)] if match}
    code, tests, first, read = Counter(), Counter(), {}, 0
    for path, text in texts.items():
        if time.monotonic() > deadline:
            break
        read += 1
        names = {}
        for line, module in _modules(path, text, own):
            if package := _package(path, module, own, declared):
                names.setdefault(package, line)
        tested = review_order._group(path, frozenset()) == 3
        (tests if tested else code).update(names.keys())
        for package, line in {} if tested else names.items():
            first.setdefault(package, (path, line))
    rows = [(NOTE, code), (TEST_NOTE, Counter({name: count for name, count in tests.items() if name not in code}))]
    if not read:
        return None
    notes = [f"{title}: {_listed(found)}" for title, found in rows if found] or [f"nenhum pacote de fora do projeto importado nos {read} arquivos lidos"]
    if read < len(entries):
        notes.append(f"imports lidos em {read} de {len(entries)} arquivos")
    lines = {}
    for package, _ in sorted(code.items(), key=lambda item: (-item[1], item[0]))[:_MOST]:
        path, line = first[package]
        lines.setdefault(path, []).append(line)
    return Outside(notes, {path: sorted(set(numbers)) for path, numbers in lines.items()}, {path: texts[path] for path in lines})


def _listed(found):
    ordered = sorted(found.items(), key=lambda item: (-item[1], item[0]))
    more = f" e mais {len(ordered) - _MOST}" if len(ordered) > _MOST else ""
    return ", ".join(f"{envelope.escape(display_path(name))} ({count})" for name, count in ordered[:_MOST]) + more


def _own(paths, manifests):
    """The names that an import can use for something of the project itself."""
    names = import_links.module_names(manifests)
    folders = {part for path in paths for part in path.split("/")[:-1]}
    stems = {PurePosixPath(path).stem for path in paths}
    return {"modules": {*names["go.mod"]}, "packages": {*names["package.json"]}, "pubs": {*names["pubspec.yaml"]}, "folders": folders, "stems": stems, "paths": paths,
            "crates": {name.replace("-", "_") for name in folders | stems}}


def _modules(path, text, own):
    if path.casefold().endswith(".py"):
        # The parser is slow, and nearly every file only imports the project and the standard library.
        written = {name for match in _PYTHON.finditer(text) for name in re.split(r"[ \t]*,[ \t]*", match[1] or match[2])}
        if not any(_package(path, name, own, ()) for name in written):
            return []
    if path.casefold().endswith(".rb"):
        return [(line, operand) for line, kind, operand, _ in import_links.ruby_operands(text) if kind == "require"]
    return name_imports.references(path, text) or []


def _package(path, module, own, declared):
    """The package that an import takes from outside, or "" for the project and the standard library of the language."""
    suffix = PurePosixPath(path).suffix.casefold()
    first = re.split(r"[./\\:]", module)[0]
    if suffix == ".py":
        return "" if not first or first in sys.stdlib_module_names or first in own["folders"] or first in own["stems"] else first
    if suffix in SCRIPT_SUFFIXES:
        name = "/".join(module.split("/")[:2 if module.startswith("@") else 1])
        return "" if module.startswith((".", "/", "@/", "~", "#", "node:")) or not name or name in _NODE or name in own["packages"] or ":" in name else name
    if suffix == ".go":
        if "." not in module.split("/")[0] or any(module == name or module.startswith(name + "/") for name in own["modules"]):
            return ""
        return "/".join(module.split("/")[:3])
    if suffix == ".rs":
        return "" if first in _RUST or first in own["crates"] or not first.islower() else first
    if suffix in C_SUFFIXES:
        return "" if "/" not in module or module.startswith(".") or first in _C or first in own["folders"] else first
    if suffix == ".rb":
        inside = any(path.endswith("/" + module + ".rb") or path == module + ".rb" for path in own["paths"])
        return "" if inside or module.startswith((".", "/")) or first in _RUBY or first in own["folders"] else module.split("/")[0]
    if suffix == ".dart":
        scheme, _, inner = module.partition(":")
        return name if scheme == "package" and (name := inner.partition("/")[0]) not in own["pubs"] else ""
    if suffix == ".swift":
        return "" if first in _APPLE or first in own["folders"] else first
    parts = re.split(r"[.\\]", module.strip("\\"))
    size = 3 if suffix in _JVM_SUFFIXES else 2
    if module.startswith(_JVM) or parts[0] == "System" or any(
            name == ".".join(parts[:len(name.split("."))]) or name.split(".")[:size] == parts[:size] for name in declared):
        return ""
    if suffix == ".cs":
        return ".".join(parts[:2])
    if suffix == ".php":
        return "\\".join(parts[:2]) if len(parts) > 1 else ""
    # The last part is a class or a function, except in `import org.junit.*`.
    least = 2 if parts[0] in _DOMAINS else 1
    size = next((place for place, part in enumerate(parts) if part[:1].isupper()), max(least, len(parts) - 1))
    return ".".join(parts[:min(size, 3)])
