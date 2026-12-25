"""Validate a proposed unified diff before it ever reaches git apply."""
from __future__ import annotations

import ast
from dataclasses import dataclass
from functools import cache
import hashlib
import json
from pathlib import Path
import re
import sys
import textwrap
import unicodedata

from .python_parsing import parse_text
from .snapshot import _secret

_NULL = "/dev/null"
_MODES_EXISTING = frozenset({"100644", "100755"})
_HUNK = re.compile(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(?: .*)?\Z")
_INDEX = re.compile(r"index [0-9a-f]+\.\.[0-9a-f]+(?: (\d{6}))?\Z")
_SUPPRESSION = re.compile(r"#\s*noqa|pytest\.skip|pytest\.mark\.skip|xfail|unittest\.skip|\bskiptest\b|\bimportorskip\b",
                          re.IGNORECASE)
# These reorder what a person reads without changing what Python runs ("Trojan Source").
_BIDI = re.compile("[\u202a-\u202e\u2066-\u2069]")
_FORBIDDEN = ("old mode ", "new mode ", "similarity index ", "dissimilarity index ", "rename from ",
              "rename to ", "copy from ", "copy to ", "Binary files ", "GIT binary patch")
_MARKER_CONTRACT = "CONTRATO-ALTERADO"
_REVIEW = "revisão humana obrigatória"
_SHADOWABLE = frozenset(sys.stdlib_module_names) | {
    "pytest", "_pytest", "pluggy", "anaconda_harness", "sitecustomize", "usercustomize"}
# Check imports and aliases in every touched Python file, including tests, for forced exits.
# This covers os/nt/posix process functions, signal handlers, ctypes, subprocess, atexit
# and common interpreter and test exit functions. The check is heuristic.
# Literal __import__, import_module, getattr, vars, __dict__ and sys.modules lookups are resolved too.
# Computed names, assignment aliases and scope changes may escape the flat alias map.
# Stronger isolation would require a separate candidate process.
_MODULES_PROCESS = frozenset({"os", "nt", "posix"})
_FUNCTIONS_PROCESS = frozenset({"_exit", "kill", "killpg", "abort", "system", "popen", "fork", "forkpty",
                                "posix_spawn", "posix_spawnp"})
_SIGNALS = frozenset({"raise_signal", "pthread_kill", "alarm", "setitimer"})
_MODULES_BLOCKED = frozenset({"ctypes", "_ctypes", "subprocess", "_posixsubprocess", "pty", "atexit"})
_IMPORTERS = frozenset({"builtins.__import__", "importlib.import_module", "importlib.__import__"})
_OUTPUTS = frozenset({"sys.exit", "builtins.SystemExit", "builtins.exit", "builtins.quit", "pytest.exit",
                     "_pytest.outcomes.exit"})
# This heuristic has limits because the candidate and evaluator share a process.
# Changing that boundary would require modifying the protected evaluator.
_INTROSPECTION = re.compile(
    r"sys\._getframe|\binspect\.(stack|currentframe|getouterframes|getframeinfo|trace)\b|\.f_back\b"
    r"|\.f_locals\b|\.f_globals\b|\bgc\.get_(objects|referrers|referents)\b|(?i:gabarito)|MANIFESTO"
    r"|sys\.modules\s*\[\s*['\"]__main__|\bsys\.argv\b|\bctypes\b")
_HEADER_DIFF = ("diff --git ", "index ", "--- ", "+++ ", "@@")


@dataclass(frozen=True)
class Limits:
    max_files: int = 6
    max_lines: int = 300


@dataclass(frozen=True)
class Validation:
    accepted: bool
    reasons: tuple[str, ...]
    files: tuple[str, ...]
    lines_added: int
    lines_removed: int
    sha256: str


@dataclass(frozen=True)
class _File:
    path: str
    new: bool
    deleted: bool
    added: tuple[str, ...]
    removed: int
    snippets: tuple[tuple[int, tuple[str, ...], frozenset[int]], ...] = ()  # New start line, postimage and added lines.


class _InvalidDiff(ValueError):
    pass


@cache
def protected() -> tuple[str, ...]:
    data = json.loads(Path(__file__).with_name("rsi_protegidos.json").read_text("utf-8"))
    return tuple(data["protegidos"])


def _regex_glob(pattern: str) -> re.Pattern:
    parts = re.split(r"(\*\*/|\*\*|\*|\?)", pattern.casefold())
    translation = {"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*", "?": "[^/]"}
    return re.compile("".join(translation.get(p, re.escape(p)) for p in parts) + r"\Z")


@cache
def _regexes() -> tuple[re.Pattern, ...]:
    return tuple(map(_regex_glob, protected()))


def _protected(path: str) -> bool:
    return any(r.match(path.casefold()) for r in _regexes())


def _git_path(line: str) -> str:
    rest = line[len("diff --git "):]
    middle = len(rest) - 5
    path = rest[2:2 + middle // 2] if middle > 0 and middle % 2 == 0 else ""
    if rest != f"a/{path} b/{path}":
        raise _InvalidDiff(f"renomeação ou cabeçalho diff --git inválido: {line!r}")
    return path


def _headers(lines: list[str], i: int) -> tuple[int, bool, bool]:
    new = deleted = False
    while i < len(lines) and not lines[i].startswith(("--- ", "diff --git ", "@@")):
        line = lines[i]
        if line.startswith(_FORBIDDEN):
            raise _InvalidDiff(f"mudança de modo, renomeação, cópia ou binário recusada: {line!r}")
        if line.startswith("new file mode "):
            if line != "new file mode 100644":
                raise _InvalidDiff(f"modo de arquivo novo recusado: {line!r}")
            new = True
        elif line.startswith("deleted file mode "):
            if line[len("deleted file mode "):] not in _MODES_EXISTING:
                raise _InvalidDiff(f"modo de arquivo apagado recusado: {line!r}")
            deleted = True
        elif m := _INDEX.match(line):
            if m[1] is not None and m[1] not in _MODES_EXISTING:
                raise _InvalidDiff(f"modo recusado (symlink/submódulo): {line!r}")
        else:
            raise _InvalidDiff(f"cabeçalho desconhecido: {line!r}")
        i += 1
    return i, new, deleted


def _markers(lines: list[str], i: int, path: str, new: bool, deleted: bool) -> int:
    if i >= len(lines) or not lines[i].startswith("--- "):
        return i
    before = _NULL if new else f"a/{path}"
    after = _NULL if deleted else f"b/{path}"
    if lines[i] != f"--- {before}" or i + 1 >= len(lines) or lines[i + 1] != f"+++ {after}":
        raise _InvalidDiff(f"cabeçalho ---/+++ não confere com {path}")
    return i + 2


def _hunk(lines: list[str], i: int) -> tuple[int, list[str], int, tuple]:
    m = _HUNK.match(lines[i])
    if not m:
        raise _InvalidDiff(f"hunk inválido: {lines[i]!r}")
    old = int(m[2]) if m[2] is not None else 1
    new = int(m[4]) if m[4] is not None else 1
    added, removed, pos, numbers = [], 0, [], set()
    i += 1
    while old or new:
        if i >= len(lines):
            raise _InvalidDiff("hunk incompleto")
        line = lines[i]
        signal = line[:1]
        if signal in (" ", "") and old and new:
            old, new = old - 1, new - 1
            pos.append(line[1:])
        elif signal == "-" and old:
            old, removed = old - 1, removed + 1
        elif signal == "+" and new:
            new = new - 1
            added.append(line[1:])
            numbers.add(int(m[3]) + len(pos))
            pos.append(line[1:])
        elif signal != "\\":
            raise _InvalidDiff(f"hunk inválido: linha {line!r}")
        i += 1
    while i < len(lines) and lines[i].startswith("\\"):
        i += 1
    return i, added, removed, (int(m[3]), tuple(pos), frozenset(numbers))


def _block(lines: list[str], i: int) -> tuple[int, _File]:
    path = _git_path(lines[i])
    i, new, deleted = _headers(lines, i + 1)
    i = _markers(lines, i, path, new, deleted)
    added, removed, snippets = [], 0, []
    while i < len(lines) and lines[i].startswith("@@"):
        i, more, less, snippet = _hunk(lines, i)
        added += more
        removed += less
        snippets.append(snippet)
    if not snippets and not new and not deleted:
        raise _InvalidDiff(f"bloco sem alteração: {path}")
    return i, _File(path, new, deleted, tuple(added), removed, tuple(snippets))


def _analyze(diff: str) -> list[_File]:
    lines = diff.split("\n")
    if lines[-1] == "":
        lines.pop()
    files, i = [], 0
    while i < len(lines):
        if not lines[i].startswith("diff --git "):
            raise _InvalidDiff(f"linha fora de bloco diff --git: {lines[i]!r}")
        i, file = _block(lines, i)
        files.append(file)
    return files


def _invalid_path(path: str) -> str | None:
    parts = path.split("/")
    if (not path or path.startswith("/") or any(c in path for c in '\\:"')
            or any(unicodedata.category(c) in {"Cc", "Cf", "Cs", "Zl", "Zp"} for c in path)
            or any(p in ("", ".", "..") or p.endswith((".", " ")) for p in parts)):
        return f"caminho inválido: {path!r}"
    if ".git" in (p.casefold() for p in parts):
        return f"caminho dentro de .git recusado: {path}"
    if _secret(parts):
        return f"nome de segredo recusado: {path}"
    return None


def _parent_present(path: str, inventory: frozenset[str]) -> bool:
    parent = path.rpartition("/")[0]
    return not parent or any(item.startswith(parent + "/") for item in inventory)


def _file_reasons(file: _File, inventory: frozenset[str], policy, contract: bool) -> list[str]:
    path = file.path
    if invalid := _invalid_path(path):
        return [invalid]
    reasons = []
    if not policy.includes(path):
        reasons.append(f"fora da política de escopo: {path}")
    if _protected(path):
        reasons.append(f"arquivo protegido: {path}")
    if file.new and path in inventory:
        reasons.append(f"arquivo novo já existe no inventário: {path}")
    elif file.new and not _parent_present(path, inventory):
        reasons.append(f"diretório pai ausente do inventário: {path}")
    elif not file.new and path not in inventory:
        reasons.append(f"arquivo fora do inventário: {path}")
    if path.startswith("tests/") and not file.new and path in inventory:
        reasons.append(f"{_REVIEW}: teste existente com marca {_MARKER_CONTRACT}: {path}"
                       if contract else f"teste existente não pode ser alterado: {path}")
    if file.new and path.rpartition("/")[2] == "conftest.py":
        reasons.append(f"{_REVIEW}: conftest.py novo: {path}")
    reasons += [f"supressão adicionada recusada em {path}: {line.strip()!r}"
                for line in file.added if _SUPPRESSION.search(line)]
    reasons += [f"controle bidirecional invisível recusado em {path}: {ascii(line.strip())}"
                for line in file.added if _BIDI.search(line)]
    if file.new and (shadow := _shadows(path)):
        reasons.append(shadow)
    return reasons + _content_reasons(path, file.added) + _snippet_reasons(file)


def _shadows(path: str) -> str | None:
    parent, _, name = path.rpartition("/")
    if not name.endswith(".py"):
        return None
    if not parent or (parent == "tests" and name[:-3] in _SHADOWABLE):
        return f"módulo .py novo na raiz ou em tests/ recusado (pode sombrear stdlib/pytest): {path}"
    return None


def _content_reasons(path: str, added: tuple[str, ...]) -> list[str]:
    if path.startswith("tests/"):
        return []
    return [f"{_REVIEW}: introspecção/acesso ao oráculo em {path}: {line.strip()!r}"
            for line in added if _INTROSPECTION.search(line)]


def _dangerous(name: str) -> bool:
    module, _, attr = name.rpartition(".")
    if name.split(".")[0] in _MODULES_BLOCKED or name in _OUTPUTS:
        return True
    if module in _MODULES_PROCESS and (attr in _FUNCTIONS_PROCESS or attr.startswith(("exec", "spawn"))):
        return True
    if attr == "*" and module in _MODULES_PROCESS | {"signal", "sys"}:
        return True
    return module == "signal" and attr in _SIGNALS


def _aliases(tree: ast.AST) -> dict[str, str]:
    names = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                names[a.asname or a.name.split(".")[0]] = a.name if a.asname else a.name.split(".")[0]
        elif isinstance(node, ast.ImportFrom) and not node.level:
            for a in node.names:
                names[a.asname or a.name] = f"{node.module}.{a.name}"
    return names


def _text(node: ast.AST | None) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _call_name(node: ast.Call, aliases: dict[str, str]) -> str | None:
    """Resolve ``__import__("os")`` to the module and ``getattr(os, "kill")`` to the attribute."""
    function, first = _name(node.func, aliases), node.args[0] if node.args else None
    if function in _IMPORTERS:
        name = next((k.value for k in node.keywords if k.arg == "name"), first)
        module = _text(name)
        return module if module is None or function == "importlib.import_module" else module.split(".")[0]
    if function == "builtins.getattr" and len(node.args) > 1:
        base, attr = _name(node.args[0], aliases), _text(node.args[1])
        return f"{base}.{attr}" if base and attr else None
    return None


def _item_name(node: ast.Subscript, aliases: dict[str, str]) -> str | None:
    """Resolve ``sys.modules["os"]``, ``vars(os)["kill"]`` and ``os.__dict__["kill"]``."""
    if not (key := _text(node.slice)):
        return None
    if _name(node.value, aliases) == "sys.modules":
        return key
    owner = None
    if isinstance(node.value, ast.Attribute) and node.value.attr == "__dict__":
        owner = node.value.value
    elif isinstance(node.value, ast.Call) and node.value.args and _name(node.value.func, aliases) == "builtins.vars":
        owner = node.value.args[0]
    base = _name(owner, aliases) if owner is not None else None
    return f"{base}.{key}" if base else None


def _name(node: ast.AST, aliases: dict[str, str]) -> str | None:
    if isinstance(node, ast.Name):
        return aliases.get(node.id, f"builtins.{node.id}")
    if isinstance(node, ast.Attribute) and (base := _name(node.value, aliases)):
        return f"{base}.{node.attr}"
    if isinstance(node, ast.Call):
        return _call_name(node, aliases)
    if isinstance(node, ast.Subscript):
        return _item_name(node, aliases)
    return None


def _node_names(node: ast.AST, aliases: dict[str, str]) -> list[str]:
    if isinstance(node, ast.Import):
        return [a.name for a in node.names]
    if isinstance(node, ast.ImportFrom):
        return [] if node.level else [f"{node.module}.{a.name}" for a in node.names]
    if (isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)) or isinstance(
            node, (ast.Attribute, ast.Call, ast.Subscript)):
        return [n] if (n := _name(node, aliases)) else []
    return []


def _ast_reasons(path: str, text: str, lines: frozenset[int] | None, strict: bool) -> list[str]:
    """Resolve aliases across the file and report nodes touching the requested lines, or all nodes for None."""
    try:
        tree = parse_text(text.removeprefix("\ufeff"))  # Python accepts one byte order mark at the start of a file
    except (SyntaxError, ValueError):
        return [f"arquivo .py não parseia: {path}"] if strict else []
    aliases, findings = _aliases(tree), set()
    for node in ast.walk(tree):
        start = getattr(node, "lineno", None)
        if start is None or (lines is not None and lines.isdisjoint(range(start, (node.end_lineno or start) + 1))):
            continue
        findings.update(n for n in _node_names(node, aliases) if _dangerous(n))
    return [f"saída forçada do processo recusada em {path}: {n}" for n in sorted(findings)]


def _snippet_reasons(file: _File) -> list[str]:
    """Before applying a patch, parse new Python files in full and check edited fragments that parse independently."""
    if not file.path.endswith(".py") or file.deleted:
        return []
    if file.new:
        text = "\n".join(line for _, pos, _ in file.snippets for line in pos)
        return _ast_reasons(file.path, text, None, True)
    reasons = []
    for start, pos, numbers in file.snippets:
        relative = frozenset(n - start + 1 for n in numbers)
        reasons += _ast_reasons(file.path, textwrap.dedent("\n".join(pos)), relative, False)
    return reasons


def applied_reasons(worktree: Path, diff: str) -> list[str]:
    """After applying in a disposable worktree, parse entire Python files and report only added lines."""
    try:
        files = _analyze(diff)
    except _InvalidDiff as exc:
        return [str(exc)]
    reasons = []
    for file in files:
        if not file.path.endswith(".py") or file.deleted:
            continue
        try:
            text = (worktree / file.path).read_text("utf-8")
        except (OSError, UnicodeDecodeError):
            reasons.append(f"arquivo .py não parseia: {file.path}")
            continue
        numbers = frozenset().union(*(n for _, _, n in file.snippets))
        reasons += _ast_reasons(file.path, text, numbers, True)
    return reasons


def _as_set(inventory) -> frozenset[str]:
    return frozenset(getattr(inventory, "entries", inventory))


def _hidden_line_break(line: str) -> str:
    """The first character Python treats as a line break in ``line``, besides one final CR (CRLF files); else ''."""
    body = line[:-1] if line.endswith("\r") else line
    return next((char for char in body if len(f"x{char}x".splitlines()) > 1), "")


def validate_patch(diff: str, inventory, policy, resource_limits: Limits = Limits()) -> Validation:
    """Pure check of a unified git diff; any reason in motivos means rejection."""
    sha256 = hashlib.sha256(diff.encode("utf-8")).hexdigest()
    if not diff.strip():
        return Validation(False, ("diff vazio",), (), 0, 0, sha256)
    if any(line.startswith(_HEADER_DIFF) and line.endswith("\r") for line in diff.split("\n")):
        return Validation(False, ("diff com fim de linha CRLF recusado; envie com LF",), (), 0, 0, sha256)
    hidden = next(((number, char) for number, line in enumerate(diff.split("\n"), 1)
                      if (char := _hidden_line_break(line))), None)
    if hidden:
        number, char = hidden
        return Validation(False, (f"quebra de linha escondida ({char!r} na linha {number} do diff): o Python a lê "
                                 "como linha nova, mas a revisão mostraria uma linha só; remova o caractere",),
                         (), 0, 0, sha256)
    try:
        files = _analyze(diff)
    except _InvalidDiff as exc:
        return Validation(False, (str(exc),), (), 0, 0, sha256)
    paths = tuple(a.path for a in files)
    added = sum(len(a.added) for a in files)
    removed = sum(a.removed for a in files)
    reasons = []
    if len(set(paths)) != len(paths):
        reasons.append("arquivo repetido no diff")
    if len(paths) > resource_limits.max_files:
        reasons.append(f"arquivos demais: {len(paths)} > {resource_limits.max_files}")
    if added + removed > resource_limits.max_lines:
        reasons.append(f"linhas alteradas demais: {added + removed} > {resource_limits.max_lines}")
    collection, contract = _as_set(inventory), _MARKER_CONTRACT in diff
    for file in files:
        reasons += _file_reasons(file, collection, policy, contract)
    return Validation(not reasons, tuple(reasons), paths, added, removed, sha256)
