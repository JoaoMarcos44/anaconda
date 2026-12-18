"""Per-selection index of files, declarations, summaries and the scan budget."""
from __future__ import annotations

import logging
import posixpath
import re
import time
from bisect import bisect_right
from pathlib import PurePosixPath

from . import prefilter
from .catalog import CONFIG, Lens
from .patterns import _ALIASES, _DEFINITION_LIST, _E1, _E12, _E2, _NAME_LIST, _WRAPPER_LIST, _anchored, _safe
from .scopes import _scopes
from .summaries import _SUMMARY_EMPTY, _Summary, _summarize
from .syntax import (
    _TEXTS, _WORDS, _arguments, _end_keys, _functions, _indent, _normal, _parameters, _without_blocks,
    _without_texts,
)


class _Exhausted(Exception):
    """The global scan budget ran out in the middle of a file: the selection fails open."""


_ASSIGNMENT_NAME = re.compile(
    r"(?<![\w$.])(?:(?:self|this|cls)\.)?(?P<n>[A-Za-z_]\w*)\s*(?::\s*[\w\[\]<>&;., ]{1,60})?\s*(?::=|(?<![=!<>])=)(?![=>])")
_MUTATION = re.compile(
    r"(?<![\w$])(?:(?:self|this|cls)\.)?(?P<n>[A-Za-z_]\w*)\s*(?:\.\s*(?:add|append|push|update|extend|insert|set|put|"
    r"setdefault|splice|unshift|putAll|addAll|putIfAbsent|merge|compute|computeIfAbsent|entry|insert_str|push_back|"
    r"push_front|appendleft|__setitem__|__ior__)\s*\(|\[[^\]\n]{0,200}\]\s*(?:<<|>>|[-+*/%|&^])?=(?![=>])"
    r"|(?:<<|>>|[-+*/%|&^])=(?![=>]))|\bglobal\s+(?P<g>\w+(?:\s*,\s*\w+){0,20})")
_CAST_OR_ATTRIBUTE = re.compile(  # `NAME as T` casts, and `module.NAME = ...` rebinds from any file
    r"(?<![\w$.])(?P<n>[A-Za-z_]\w*)\s+as\b(?!\s+const\b)|(?<=[\w$\])])(?<!self)(?<!this)(?<!cls)\.\s*(?P<n2>[A-Za-z_]\w*)\s*"
    r"(?:(?:<<|>>|\*\*|//|[-+*/%&|^:])?=)(?![=>])")
_USAGE_LOOSE = re.compile(
    r"(?:(?P<f>\b(?:sorted|join|Join|len|list|tuple|frozenset|set|iter|enumerate|Contains|repr|str|keys|values|freeze|"
    r"unmodifiable\w*)\s*)?\(|[,=]|\breturn)\s*(?:(?:self|this|cls)\.)?(?P<n>[A-Za-z_]\w*)\s*(?=[,);\]}]|$)")
_VALUE_WRAPPERS = re.compile(
    r"\bnew\s+\w+(?:<[^>\n]{0,80}>)?|\b(?:frozenset|set|tuple|dict|Set\.of|List\.of|Map\.of|Map\.entry|Arrays\.asList|"
    r"\w+::from|vec!|phf_set!|phf_map!)|map\[[^\]\n]{0,60}\][\w.*\[\]]{0,60}|\[\][\w.*]{1,60}|<[\w\s,<>?]{1,80}>"
    r"|\bas\s+const\b|\b(?:true|false|True|False|None|null|nil)\b|-?\b\d[\w.]*")
_DEF_REGEX = re.compile(
    r"^\s*(?:(?:pub(?:\([^)\n]*\))?|static|const|let|var|final|private|public|protected|readonly|export)\s+)*"
    r"(?:[\w<>\[\]]+\s+)?(?P<n>[A-Za-z_]\w*)\s*(?::\s*[^=\n]{1,80}?)?\s*:?=\s*(?:Lazy::new\(\s*(?:move\s*)?\|\|\s*)?"
    r"(?:(?:re\.compile|regexp\.MustCompile|regexp\.Compile|Regex::new|Pattern\.compile|new\s+RegExp)\(\s*(?P<raw>r?)"
    r"(?P<h>#{0,3})(?P<q>[\"'\x60])(?P<p>[^\"'\x60\n]{1,300})(?P=q)(?P=h)\s*\)|/(?P<l>[^/\n]{1,300})/(?P<fl>[a-z]{0,4})\s*;?\s*$)")


def _balance_keys(text: str) -> int:
    stripped = _TEXTS.sub(" ", text)
    return sum(stripped.count(c) for c in "([{") - sum(stripped.count(c) for c in ")]}")


def _declaration_text(lines: list[str], k: int, start: int) -> str | None:
    text, j = lines[k][start:], k
    while _balance_keys(text) > 0 and j + 1 < len(lines) and j - k < 200:
        j += 1
        text += "\n" + lines[j]
    return None if _balance_keys(text) > 0 else text


def _only_literals(lines: list[str], k: int, start: int) -> bool:
    """The collection whose value starts at column `start` of line k is built only from literals."""
    text = _declaration_text(lines, k, start)
    if text is None:
        return False
    text = re.sub(r"^\s*Object\.freeze\s*\(", "", text)
    if not _WRAPPER_LIST.match(text):
        return False
    for m in _TEXTS.finditer(text):
        if (m.group("f") and "{" in (m.group("fc") or "")) or "${" in (m.group("tc") or ""):
            return False
    rest = _VALUE_WRAPPERS.sub(" ", _TEXTS.sub(" ", text))
    return re.fullmatch(r"[\s\[\](){},:;&]*", rest) is not None


class _Index:
    """Function summaries over every analyzed file (lazy): which parameters a function checks for a lens, whether
    every value it returns is checked; constant literal allowlists and safe compiled regexes."""

    def __init__(self, files, limit: float = float("inf"), work: float = float("inf")):
        self.files, self.limit, self.work, self.spent, self.timed_out = files, limit, work, 0, False
        self._code = {}
        self._defs, self._summaries, self._lists, self._aliases = None, {}, None, None
        self._regexes, self._count, self._functions, self._scopes = None, None, {}, {}
        self._words: dict[str, frozenset[str]] | None = None

    def with_word(self, name: str) -> frozenset[str]:
        """C7-1: files whose raw text contains `name` as a whole `[\\w$]` token. Blanking only turns characters
        into spaces, so a file where `name` is not a token cannot define, mention or rebind it. Built once."""
        if self._words is None:
            words: dict[str, set[str]] = {}
            for c, (_, lines) in self.files.items():
                self.spend(len(lines) // 8 + 1)
                for w in set(re.findall(r"[\w$]+", "\n".join(lines))):
                    words.setdefault(w, set()).add(c)
            self._words = {w: frozenset(cs) for w, cs in words.items()}
        return self._words.get(name, frozenset())

    def exhausted(self) -> bool:
        """Budget exhausted: deterministic work units first; the wall-clock cap is only a safety net (its trigger
        is logged as non-reproducible). Whole-project facts are then reported as unknown (no suppression)."""
        if self.spent > self.work:
            return True
        if time.monotonic() > self.limit:
            if not self.timed_out:
                _LOG_LENSES.warning("lens selection hit the %.0f s wall-clock cap: result is not reproducible",
                                    TIME_BUDGET_SECONDS)
            self.timed_out = True
            return True
        return False

    def spend(self, units: int) -> None:
        self.spent += units
        if self.exhausted():
            raise _Exhausted

    def functions(self, path: str) -> list[tuple[str, int, int]]:
        if path not in self._functions:
            self._functions[path] = _functions(self.files[path][0], self.code(path), minimum=1)
        return self._functions[path]

    def scopes(self, path: str) -> list[tuple[int, int]]:
        if path not in self._scopes:
            self._scopes[path] = _scopes(self.files[path][0], self.code(path), self.functions(path))
        return self._scopes[path]

    def normal(self, path: str, logical) -> dict[int, str]:
        key = ("normais", path)
        if key not in self._summaries:
            self._summaries[key] = _normal(logical)
        return self._summaries[key]

    def code(self, path: str) -> list[str]:
        """Blanked code of the file, computed on first use; past the budget a new file is never prepared."""
        if path not in self._code:
            if self.exhausted():
                raise _Exhausted
            self.spend(len(self.files[path][1]))
            self._code[path] = _without_blocks(*self.files[path])
        return self._code[path]

    def aliases(self, language: str) -> frozenset:
        if self._aliases is None:
            self._aliases = {}
            for c, (lang, lines) in self.files.items():
                pattern = _ALIASES.get(lang)
                if pattern:
                    # C7-1: a file without the definition's required literals defines no alias (blanking only
                    # turns characters into spaces), so it is not blanked for this
                    if not prefilter._can_match((pattern,), "\n".join(lines)):
                        self.spend(len(lines) // 8 + 1)
                        continue
                    self._aliases.setdefault(lang, set()).update(
                        m.group("a") for m in map(pattern.search, self.code(c)) if m)
        return frozenset(self._aliases.get(language, ()))

    def _constants(self, path: str | None) -> set[str]:
        """Names defined in file `path` that could be an allowlist or a regex constant and are bound exactly
        once in all files, never mutated, never passed or aliased as a bare value. C7-1: per-name results are
        cached; only files whose text contains one of the names are blanked and scanned (a line can only change a
        name's count when it mentions it)."""
        if self._count is None:
            self._count, self._candidates = {}, {}
        if path not in self._candidates:
            candidates = set()
            if path in self.files:
                code = self.code(path)
                self.spend(len(code))
                candidates.update(m.group("n") for m in map(_DEFINITION_LIST.match, code)
                                  if m and _NAME_LIST.fullmatch(m.group("n")))
                candidates.update(m.group("n") for m in map(_DEF_REGEX.match, code) if m)
            self._candidates[path] = frozenset(candidates)
        candidates = self._candidates[path]
        new = sorted(candidates - self._count.keys())
        if new:
            count, excluded = {}, set()
            mention = re.compile(r"(?<![\w$])(?:" + "|".join(map(re.escape, new)) + r")(?![\w$])")
            files = frozenset().union(*map(self.with_word, new))
            for c in (c for c in self.files if c in files):
                if self.exhausted():
                    count, excluded = {}, set()
                    break
                code = self.code(c)
                self.spend(len(code))
                starts, total = [], 0
                for line in code:
                    starts.append(total)
                    total += len(line) + 1
                for k in sorted({bisect_right(starts, m.start()) - 1 for m in mention.finditer("\n".join(code))}):
                    line = code[k]
                    stripped = _TEXTS.sub('""', line)
                    for m in _ASSIGNMENT_NAME.finditer(stripped):
                        count[m.group("n")] = count.get(m.group("n"), 0) + 1
                    for m in _MUTATION.finditer(stripped):
                        excluded.update([m.group("n")] if m.group("n") else re.findall(r"\w+", m.group("g")))
                    excluded.update(m.group("n") for m in _USAGE_LOOSE.finditer(stripped) if not m.group("f"))
                    excluded.update(m.group("n") or m.group("n2") for m in _CAST_OR_ATTRIBUTE.finditer(stripped))
            for n in new:
                self._count[n] = count.get(n) == 1 and n not in excluded
        return {n for n in candidates if self._count[n]}

    def lists(self, path: str | None = None) -> str:
        """Regex of the constant collections of file `path` that are immutable, built only from literals, bound
        once and never mutated or passed on (keyed by file: a name in another file or language never counts)."""
        if self._lists is None:
            self._lists = {}
        if path not in self._lists:
            names, constants = set(), self._constants(path)
            if path in self.files:
                lang, lines = self.files[path]
                for k, line in enumerate(self.code(path)):
                    m = _DEFINITION_LIST.match(line)
                    if not m or m.group("n") not in constants or m.group("n") in _WORDS:
                        continue
                    if (_NAME_LIST.fullmatch(m.group("n")) and _immutable(lang, lines, k, m.start("r"))
                            and _only_literals(lines, k, m.start("r"))):
                        names.add(m.group("n"))
            names = sorted(names)[:500]
            self._lists[path] = (r"(?:(?:self|this|cls)\.)?(?:" + "|".join(map(re.escape, names)) + ")"
                                     if names else "(?!)")
        return self._lists[path]

    def regexes(self, path: str | None = None) -> tuple[str, str]:
        """(anchored, full-match) alternations of the names of file `path` bound once to a safe pattern literal."""
        if self._regexes is None:
            self._regexes = {}
        if path not in self._regexes:
            constants, anchored, bodies = self._constants(path), set(), set()
            for line in (self.code(path) if path in self.files else ()):
                m = _DEF_REGEX.match(line)
                if not m or m.group("n") not in constants or (
                        self.files[path][0] == "typescript" and re.match(r"\s*(?:export\s+)?(?:let|var)\b", line)):
                    continue  # M10b-4: a rebindable `let`/`var` binding is never a constant pattern
                if m.group("l") is not None and m.group("fl") not in ("", "i"):
                    continue
                pattern = m.group("p") if m.group("p") is not None else m.group("l")
                is_raw = m.group("l") is not None or m.group("raw") or m.group("q") == "\x60"
                e = _E1 if is_raw else _E12 if self.files[path][0] == "python" else _E2
                if re.fullmatch(_anchored(e), pattern):
                    anchored.add(m.group("n"))
                    bodies.add(m.group("n"))
                elif re.fullmatch(r"\^?" + _safe(e) + r"\$?", pattern):
                    bodies.add(m.group("n"))

            def alternative(names):
                names = sorted(names)[:500]
                return "(?:" + "|".join(map(re.escape, names)) + ")" if names else "(?!)"
            self._regexes[path] = (alternative(anchored), alternative(bodies))
        return self._regexes[path]

    def defs(self, language: str, name: str) -> list[tuple[str, int, list[str], list[str]]]:
        """(file, first line, parameters, blanked body) of each definition (test files included: `summary` keeps
        them for same-file calls only)."""
        if self._defs is None:
            self._defs, self._defs_ready, self._defs_by_file = {}, {}, set()
        # C7-1: only files where `name` is a token can define it; each file is indexed (and charged) once
        order = {c: k for k, c in enumerate(self.files)}
        for c in sorted(self.with_word(name) - self._defs_by_file, key=order.__getitem__):
            lang, lines = self.files[c]
            self._defs_by_file.add(c)
            if lang == CONFIG:  # test files are indexed for same-file calls only (see summary)
                continue
            self.spent += len(lines)
            if self.exhausted():  # an incomplete index could hide a second candidate: report none at all
                self._defs, self._defs_ready = {}, {}
                self._defs_by_file = set(self.files)
                break
            code = self.code(c)
            tests = [(j, _end_keys(code, j)) for j in range(len(code) - 1)
                      if re.search(r"#\[cfg\(test\)\]", lines[j])] if lang == "rust" else []
            for name_, start_index, end in (f for f in self.functions(c) if len(f[0]) >= 3):
                if any(a <= start_index <= b for a, b in tests):
                    continue
                self._defs.setdefault((lang, name_), []).append((c, start_index, end))
        key = (language, name)
        if key not in self._defs_ready:
            self._defs_ready[key] = [(c, start_index, _parameters(language, self.code(c), start_index, name),
                                          self.code(c)[start_index:end + 1])
                                         for c, start_index, end in sorted(self._defs.get(key, []), key=lambda d: (order[d[0]], d[1]))]
        return self._defs_ready[key]

    def cited_outside(self, name: str, path: str) -> bool:
        """`name` occurs (as a whole word) in some analysed file other than `path`."""
        key = ("citado", name)
        if key not in self._summaries:
            ref = re.compile(r"(?<![\w$])" + re.escape(name) + r"(?![\w$])")
            self.spend(sum(len(lines) for _, lines in self.files.values()) // 8)
            self._summaries[key] = frozenset(c for c in self.files if c in self.with_word(name)
                                             and ref.search("\n".join(self.code(c))))
        return bool(self._summaries[key] - {path})

    def attribute_rebound(self, name: str) -> bool:
        """Some analysed file rebinds `x.nome = ...`."""
        key = ("religado", name)
        if key not in self._summaries:
            rebind = re.compile(r"\.\s*" + re.escape(name) + r"\s*=(?!=)")
            self.spend(sum(len(lines) for _, lines in self.files.values()) // 8)
            self._summaries[key] = any(rebind.search("\n".join(self.code(c))) for c in self.files
                                       if c in self.with_word(name))
        return self._summaries[key]

    def classes(self, path: str, line: int) -> tuple[str, ...]:
        """Names of the classes/impl blocks enclosing `line`, innermost first."""
        key = ("classes", path, line)
        if key not in self._summaries:
            self._summaries[key] = _classes(self.files[path][0], self.code(path), line)
        return self._summaries[key]

    def summary(self, lens_: Lens, language: str, name: str, path: str = "", qualifier: str | None = "",
               line: int | None = None, waits: bool = False) -> _Summary:
        """Summary of the single definition the call at `line` of `path` resolves to:
        - unqualified: a function of the same file (module level or a method of an enclosing class), else the one
          named by an explicit import of an analysed file/module;
        - self/this: a method of the caller's own innermost class/impl;
        - a qualifier: case-sensitive class/impl name of the definition's own innermost class (Java: also the file
          name, and no import binding the name to another package), or a module imported under that name.
        Anything else, an async helper called without await, or uncertain lexing in the helper → empty summary."""
        if line is None or path not in self.files:
            return _SUMMARY_EMPTY
        # K16: a helper in a test-named file resolves only for calls from that same file (test doubles never
        # resolve across files)
        candidates = [d for d in self.defs(language, name) if d[0] == path or not _TEST.search(d[0])]
        q = (qualifier or "").strip()
        q = q[:-2] if q.endswith("::") else q[:-1] if q.endswith(".") else q
        own = self.classes(path, line)
        code = self.code(path)
        if q in ("self", "this"):
            selected = [d for d in candidates if d[0] == path and own and self.classes(d[0], d[1])[:1] == own[:1]]
        elif not q:
            selected = [d for d in candidates if d[0] == path and
                          (not self.classes(d[0], d[1]) or self.classes(d[0], d[1])[0] in own)]
            if not selected and not any(d[0] == path for d in candidates):
                module = _imported_module(language, code, name, False)
                selected = [d for d in candidates if module and _matches_module(path, d[0], module, language)
                              and not self.classes(d[0], d[1])]
        elif re.fullmatch(r"[A-Za-z_]\w*", q):
            module = _imported_module(language, code, q, True)
            selected = []
            for d in candidates:
                theirs = self.classes(d[0], d[1])
                if theirs and theirs[0] == q and (language != "java" or (
                        len(theirs) == 1 and PurePosixPath(d[0]).stem == q
                        and _package_ok(code, q, self.code(d[0])))):
                    if language != "rust" or d[0] == path:
                        selected.append(d)
                elif not theirs and language != "java" and module and _matches_module(path, d[0], module, language):
                    selected.append(d)
        else:
            selected = []
        if len(selected) != 1:
            return _SUMMARY_EMPTY
        c, start_index, params, body = selected[0]
        if _ASYNCHRONOUS.search(self.code(c)[start_index]) and not waits:
            return _SUMMARY_EMPTY
        if any(start_index <= k <= start_index + len(body) for k in self.code(c).uncertain):
            return _SUMMARY_EMPTY
        key = (lens_.id, c, start_index)
        if key not in self._summaries:
            self._summaries[key] = _SUMMARY_EMPTY
            self._summaries[key] = _summarize(lens_, language, params, body, self, c)
        return self._summaries[key]


_ASYNCHRONOUS = re.compile(r"\basync\b")
_CLASS = re.compile(r"^\s*(?:(?:pub(?:\([^)\n]*\))?|public|private|protected|static|final|abstract|export|default|"
                     r"sealed|unsafe)\s+)*(?:class|interface|enum|record|struct|trait|object|impl(?:<[^>\n]*>)?)\s+"
                     r"(?:[\w:<>, ]+?\s+for\s+)?(?:\w+::)*(?P<n>[A-Za-z_]\w*)")


def _classes(language: str, code: list[str], line: int) -> tuple[str, ...]:
    names, target = [], line
    for h in range(line, -1, -1):
        m = _CLASS.match(code[h])
        if not m or (h == line and line != target):
            continue
        if language == "python":
            indent = _indent(code[h])
            contains = all(not code[j].strip() or _indent(code[j]) > indent for j in range(h + 1, target + 1)) and h < target
        else:
            contains = h <= target <= _end_keys(code, h) and (h < target or "{" in code[h])
        if contains:
            names.append(m.group("n"))
            target = h
    return tuple(names)


def _imported_module(language: str, code: list[str], name: str, as_module: bool) -> str | None:
    """Module path an import of the caller's file binds `name` to (only analysable, local forms), or None."""
    n = re.escape(name)
    for line in code:
        if language == "python":
            m = re.match(r"\s*from\s+(?P<m>\.*[\w.]*)\s+import\s+(?P<n>[^#\n]+)", line)
            if m and not as_module and re.search(r"(?<![\w.])" + n + r"\s*(?:,|\)|$)", m.group("n")):
                return m.group("m")
            if m and as_module and re.search(r"(?<![\w.])" + n + r"\s*(?:,|\)|$)", m.group("n")):
                return m.group("m") + ("" if m.group("m").endswith(".") else ".") + name
            m = re.match(r"\s*import\s+(?P<m>[\w.]+)(?:\s+as\s+(?P<a>\w+))?\s*$", line)
            if m and as_module and (m.group("a") or m.group("m").split(".")[-1]) == name:
                return m.group("m")
        elif language == "typescript":
            m = re.match(r"\s*import\s+(?P<n>[^;\n]+?)\s+from\s+[\"'](?P<m>\.{1,2}/[^\"'\n]+)[\"']", line)
            if m and (re.search(r"\*\s*as\s+" + n + r"\b", m.group("n")) if as_module
                      else re.search(r"\{[^}]*(?<![\w$])" + n + r"(?![\w$])(?!\s+as\b)[^}]*\}", m.group("n"))):
                return m.group("m")
        elif language == "rust":
            m = re.match(r"\s*use\s+(?P<m>(?:crate|self|super)(?:::\w+)*)::(?P<n>\w+)\s*;", line)
            if m and m.group("n") == name:
                return m.group("m") + ("::" + name if as_module else "")
            m = re.match(r"\s*(?:pub\s+)?mod\s+(?P<n>\w+)\s*;", line)
            if m and as_module and m.group("n") == name:
                return name
    return None


_EXTENSIONS_TS = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")


def _ends_in(path: str, suffix: str) -> bool:
    return path == suffix or path.endswith("/" + suffix)


def _matches_module(importer: str, path: str, module: str, language: str) -> bool:
    """The file is the module an import of `importer` names, resolved against the importer's own path: Python
    relative dots from the importer's package or a dotted path the file path ends with; a TS relative specifier
    from the importer's directory (extensions, index files); Rust `crate::`/`mod` paths the file path ends with.
    Anything else → False (no credit)."""
    folder = posixpath.dirname(importer)
    if language == "python":
        dots = len(module) - len(module.lstrip("."))
        rest = module[dots:].replace(".", "/")
        if dots:
            base = folder
            for _ in range(dots - 1):
                base = posixpath.dirname(base)
            target = posixpath.normpath(posixpath.join(base, rest)) if rest else base
            return bool(target) and not target.startswith("..") and path in (target + ".py", target + "/__init__.py")
        return bool(rest) and (_ends_in(path, rest + ".py") or _ends_in(path, rest + "/__init__.py"))
    if language == "typescript":
        if not module.startswith(("./", "../")):
            return False
        target = posixpath.normpath(posixpath.join(folder, module))
        if target.startswith(".."):
            return False
        return path == target or any(path in (target + e, target + "/index" + e) for e in _EXTENSIONS_TS)
    if language == "rust":
        parts = module.split("::")
        if parts[0] in ("self", "super"):
            return False
        parts = [x for x in parts if x != "crate"]
        if len(parts) == 1 and not module.startswith("crate"):  # `mod x;` beside the importer
            return path in (posixpath.join(folder, parts[0] + ".rs"), posixpath.join(folder, parts[0], "mod.rs"))
        rest = "/".join(parts)
        return bool(rest) and (_ends_in(path, rest + ".rs") or _ends_in(path, rest + "/mod.rs"))
    return False


def _package(code: list[str]) -> str:
    return next((m.group(1) for m in (re.match(r"\s*package\s+([\w.]+)\s*;", l) for l in code) if m), "")


def _package_ok(caller: list[str], class_name: str, definer: list[str]) -> bool:
    """Java: the caller sees the defining file's class — same `package`, or a single-type import `<pkg>.Classe` —
    and no import binds `class_name` to another package. Wildcard imports or no import → False."""
    package, imports = _package(definer), False
    for line in caller:
        m = re.match(r"\s*import\s+(?:static\s+)?([\w.]+)\.(\w+)\s*;", line)
        if m and m.group(2) == class_name:
            if m.group(1) != package or line.lstrip().startswith("import static"):
                return False
            imports = True
    return imports or _package(caller) == package


_TEST = re.compile(r"(?:^|/)(?:tests?|src/test|src/it|src/testFixtures|__tests__|examples|benches)/|_test\.(?:go|py)$|(?:^|/)test_[^/]*\.py$|"
                    r"\.(?:spec|test)\.[jt]sx?$|Tests?\.java$")
_IMMUTABLE = {
    "python": re.compile(r"^\s*(?:frozenset\s*\(|\()"),
    "java": re.compile(r"^\s*(?:(?:Set|List|Map)\.(?:of|copyOf|ofEntries)\s*\(|Collections\.unmodifiable\w*\(|"
                       r"Immutable\w+\.of\s*\()"),
    "typescript": re.compile(r"^\s*Object\.freeze\s*\(|\bas\s+const\b"),
}


def _immutable(language: str, lines: list[str], k: int, start: int) -> bool:
    """The collection is immutable by construction (frozenset/tuple, Set.of/List.of/Map.of, `as const`/freeze,
    Rust const/static). Go has no immutable collection."""
    if language == "rust":
        return re.match(r"^\s*(?:pub(?:\([^)\n]*\))?\s+)?(?:const|static)\s+(?!mut\b)", lines[k]) is not None
    pattern = _IMMUTABLE.get(language)
    if pattern is None:
        return False
    text = _declaration_text(lines, k, start)
    if text is None:
        return False
    if language == "typescript" and re.search(r":\s*(?:Readonly\w*<|readonly\b)", lines[k][:start]):
        return True
    if language == "typescript" and _ts_private_read(lines, k, start):
        return True
    if language == "python" and text.lstrip().startswith("("):
        args = _arguments(_without_texts(text))  # a parenthesized str is not a tuple: needs a top-level comma
        return len(args) >= 2
    return pattern.search(text) is not None


def _ts_private_read(lines: list[str], k: int, start: int) -> bool:
    """K5: a module-level non-exported `const X = new Set([..])` / `new Map([..])` / array literal of a TS/JS ES
    module whose every other occurrence in the file is a read-only lookup (`X.has(`, `X.includes(`, `X.get(`). Not
    exported, so no unanalysed file can mutate it; a classic script (no import/export) shares globals: no credit."""
    m = re.match(r"const\s+(?P<n>[A-Za-z_$][\w$]*)\s*(?::\s*[^=\n]{1,80})?=\s*(?:new\s+(?:Set|Map)\s*(?:<[^>\n]{0,80}>)?"
                 r"\s*\(\s*\[|\[)", lines[k])
    if not m or m.end() > start + 20 or not any(re.match(r"(?:import|export)\b", line) for line in lines):
        return False
    ref = re.compile(r"(?<![\w$.])" + re.escape(m.group("n")) + r"(?![\w$])")
    for j, line in enumerate(lines):
        for r in ref.finditer(_without_texts(line)):
            if j == k and r.start() == m.start("n"):
                continue
            if not re.match(r"\s*\.\s*(?:has|includes|get)\(", line[r.end():]):
                return False
    return True


TIME_BUDGET_SECONDS = 120.0
_LOG_LENSES = logging.getLogger("anaconda_harness.lenses")
