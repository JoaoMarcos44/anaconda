"""Interpret aliases, argument forms and typed expressions in commands."""
from __future__ import annotations

import re

from .catalog import Signal
from .constants import _constant_literal, _shadowed_until
from .guards import _guarded
from .index import _DEF_REGEX
from .patterns import _ALIASES
from .scopes import (
    _Context, _at_top, _condition, _disjoint_parts, _file_context, _last_assignment, _output, _reassigns, _scope,
)
from .syntax import (
    _LITERAL_PURE, _arguments, _blind, _call_end, _end_grouping, _first_argument, _identifiers, _ordered,
    _statement, _without_blocks, _without_texts,
)
from .value_flow import _private, _protected

_SHELL_DYNAMIC = re.compile(
    r"[\"'](?:/(?:usr/)?bin/)?(?:sh|bash|zsh|dash|ksh|cmd|cmd\.exe|powershell|powershell\.exe|pwsh)[\"']"
    r"[^\n]{0,200}?[\"'](?:-c|/c|/C|-Command|-command)[\"']\s*\)?\s*(?:,|\.args?\(\s*(?:&?\[|vec!\[)?)\s*"
    r"(?![\"'][^\"'\\\n]{0,400}[\"']\s*[,)\]}])")
_SHELL_TEXT = {
    "python": re.compile(r"\b(?:subprocess\.)?(?:run|call|check_call|check_output|Popen)\((?=[^\n]{0,2000}\bshell\s*=\s*True)"
                         r"|\bos\.(?:system|popen)\(|\b(?:subprocess|commands)\.(?:getoutput|getstatusoutput)\("),
    "typescript": re.compile(r"(?<![\w.$])(?:exec|execSync)\(|\b(?:child_process|cp|childProcess)\.(?:exec|execSync)\("),
    "java": re.compile(r"\.exec\(\s*(?!new\s+String\s*\[)"),
}
_ESCAPES = re.compile(r"\b(?:shlex\.quote|pipes\.quote|shellescape\.Quote|shell_escape::escape|quote)\(\s*\[?[^()\n]{0,200}\]?\s*\)")


def _alias_calls(language: str, path: str, lines: list[str], logical, findings, index):
    """Calls through an alias of a command-execution function: a sink that no control clears unless every value
    passed is a literal or escaped (then 'guard'). The alias definition line itself is only a reference."""
    definition = _ALIASES[language]
    names = index.aliases(language) if index is not None else frozenset(
        m.group("a") for m in map(definition.search, lines) if m)
    findings = [Signal(s.path, s.line, "guard") if s.role == "sink" and definition.search(lines[s.line - 1])
               else s for s in findings]
    sinks = {s.line for s in findings if s.role == "sink"}
    new, hard = [], set()
    code = index.code(path) if index is not None else _without_blocks(language, lines)
    for i, line in enumerate(code):
        # Dynamic lookup of an exec function (`getattr(subprocess, "run")`, `cp["exec"]`): always an open sink.
        if _EXEC_DYNAMIC.search(line):
            hard.add(i + 1)
            if i + 1 not in sinks:
                new.append(Signal(path, i + 1, "sink"))
    if not names:
        return _ordered(findings + new), hard
    # K10: an alias of a non-shell API defined in this file keeps direct-call semantics (argv checked like a call)
    not_shell = {n for n in names if language == "typescript" and _alias_not_shell(code, n)}
    alternative = "|".join(map(re.escape, sorted(names)))
    call = re.compile(r"(?<![\w.$])(?:" + alternative + r")(?:\s*\(|\.(?:apply|accept|call|run|get|exec)\()")
    usage = re.compile(r"(?<![\w.$])(?:" + alternative + r")\b")
    for i, line in enumerate(code):
        if definition.search(line):
            continue
        stripped = _without_texts(line)
        # Any use of the alias that is not a direct call (passed on, reassigned, returned): the sink stays open.
        if any(not call.match(stripped, u.start()) for u in usage.finditer(stripped)):
            hard.add(i + 1)
            if i + 1 not in sinks:
                new.append(Signal(path, i + 1, "sink"))
                sinks.add(i + 1)
            continue
        m = call.search(stripped)
        if not m:
            continue
        logic = logical[i][0]
        start = logic.find(m.group(0))
        data = _identifiers(_ESCAPES.sub(" ", logic[max(0, start) + len(m.group(0)) - 1:]), None, True)
        if data and not (not_shell and re.match(r"(?:" + "|".join(map(re.escape, not_shell)) + r")\b", m.group(0))):
            hard.add(i + 1)
        if i + 1 not in sinks:
            new.append(Signal(path, i + 1, "sink" if data else "guard"))
    return _ordered(findings + new), hard


_INTERPRETER = r"[\"'](?:/(?:usr/)?bin/)?(?:sh|bash|zsh|dash|python3?|node|ruby|perl)[\"']\s*(?:,\s*[\"']-s?[\"']\s*)?\]"
_POPEN_INTERPRETER = re.compile(r"^(?P<r>\s*)(?P<v>[A-Za-z_]\w*)\s*=\s*(?:subprocess\.)?Popen\(\s*\[\s*" + _INTERPRETER)

# C7-3: `with Popen(["bash"], ...) as p:` binds p too (the header may span lines)
_POPEN_WITH = re.compile(r"^(?P<r>\s*)(?:async\s+)?with\s+(?:subprocess\.)?Popen\(\s*\[\s*" + _INTERPRETER)
_WITH_AS = re.compile(r"\)\s*as\s+(?P<v>[A-Za-z_]\w*)\s*:\s*(?:#.*)?$")
_NOT_LITERAL = r"(?![rbuRBU]{0,2}[\"'][^\"'\n]{0,400}[\"']\s*[,)]|\)|None\b)"


def _interpreter_stdin(lines: list[str]) -> set[int]:
    """L1: `p = Popen(["bash"], stdin=PIPE)` (a literal shell/interpreter reading its program from stdin) and later,
    in the same function, `p.communicate(<non-literal>)` or `p.stdin.write(<non-literal>)`: 1-based sink lines."""
    sinks = set()
    for i, line in enumerate(lines):
        if "Popen" not in line:
            continue
        statement = _statement(lines, i)  # C7-3: a Black-formatted call spans lines
        m = _POPEN_INTERPRETER.match(statement)
        name = m.group("v") if m else None
        if m is None:
            m = _POPEN_WITH.match(statement)
            as_match = _WITH_AS.search(statement) if m else None
            if as_match is None:
                continue
            name = as_match.group("v")
        indent = len(m.group("r").expandtabs())
        definition = next((len(re.match(r"\s*", lines[k]).group(0).expandtabs()) for k in range(i - 1, -1, -1)
                          if re.match(r"\s*(?:async\s+)?def\b", lines[k])
                          and len(re.match(r"\s*", lines[k]).group(0).expandtabs()) < indent), -1)
        v = re.escape(name)
        usage = re.compile(r"(?<![\w.])" + v + r"\s*\.\s*(?:communicate\(\s*(?:input\s*=\s*)?|stdin\s*\.\s*write\(\s*)"
                         + _NOT_LITERAL)
        for k in range(i + 1, len(lines)):
            current = lines[k]
            if current.strip() and not current.lstrip().startswith("#") and len(current) - len(current.lstrip()) <= definition \
                    and definition >= 0:
                break
            if re.match(r"\s*" + v + r"\s*=(?!=)", current):
                break
            if usage.search(current):
                sinks.add(k + 1)
    return sinks


_EXEC_DYNAMIC = re.compile(r"\bgetattr\(\s*(?:subprocess|os|commands|pty)\s*,|\b(?:child_process|childProcess|cp)\s*\[|"
                            r"\brequire\(\s*[\"'](?:node:)?child_process[\"']\s*\)\s*\[")


def _shell_text(language: str, logic: str) -> bool:
    """Shell execution whose command string is not a plain literal: only a recognized escape of every value
    (a `nenhum` neutralizer) can clear it."""
    pattern = _SHELL_TEXT.get(language)
    if pattern is None:
        return False
    for m in pattern.finditer(logic):
        if not _LITERAL_PURE.match(_first_argument(logic[m.start():])):
            return True
    return False


_FIELD_SECRET = re.compile(r"(?i)\bself\.\w*(?:pass(?:wd|word)?|senha|secret|segredo|key|token|credential|cred|private|auth)\w*\b")


def _debug_redacted(context: _Context, i: int) -> bool:
    """K13: line i only `{:?}`-formats one value whose type T is known (`let x = T::new/T::from_*(..)` / `T {..}`)
    and T has exactly one hand-written `impl Debug for T` in the analysed files that never reads a secret-named
    field (a literal stands in for it), with no `derive(.. Debug ..)` on T."""
    line = context.code[i]
    m = re.search(r"!\(\s*\"[^\"\n]{0,200}\"\s*,\s*&?(?P<x>[a-z_]\w*)\s*\)\s*;?\s*$", line)
    if not m or context.index is None or len(re.findall(r"\{[^{}\n]{0,20}\}", line)) != 1:
        return False
    start_index, _, own = _scope(context, i)
    k = _last_assignment(context, m.group("x"), start_index, i) if own else None
    kind = re.match(r"\s*let\s+(?:mut\s+)?" + re.escape(m.group("x")) + r"\s*(?::\s*(?P<a>[A-Z]\w*)\s*)?=\s*(?P<t>[A-Z]\w*)"
                    r"(?:::(?:new|from_\w+|default|load\w*)\(|\s*\{)", context.code[k]) if k is not None else None
    if not kind or (kind.group("a") and kind.group("a") != kind.group("t")) or not _at_top(context, k, i):
        return False
    t = re.escape(kind.group("t"))
    impls, derived = [], False
    for c in context.index.files:
        if context.index.files[c][0] != "rust":
            continue
        code = context.index.code(c)
        for j, l in enumerate(code):
            if re.match(r"\s*impl(?:<[^>\n]{0,80}>)?\s+(?:(?:std::)?fmt::)?Debug\s+for\s+" + t + r"\b", l):
                impls.append((code, j))
            if re.match(r"\s*(?:pub(?:\([^)\n]{0,40}\))?\s+)?(?:struct|enum)\s+" + t + r"\b", l):
                attributes = []
                for a in range(j - 1, max(-1, j - 12), -1):
                    if not code[a].strip().startswith("#["):
                        break
                    attributes.append(code[a])
                derived = derived or any(re.search(r"\bderive\([^)]*\bDebug\b", a) for a in attributes)
    if derived or len(impls) != 1:
        return False
    code, j = impls[0]
    level, end = 0, None
    for f in range(j, min(len(code), j + 200)):
        stripped = _without_texts(code[f])
        level += stripped.count("{") - stripped.count("}")
        if f > j and level <= 0 or (f == j and "{" in stripped and level == 0):
            end = f
            break
    if end is None:
        return False
    return not any(_FIELD_SECRET.search(_without_texts(l)) for l in code[j:end + 1])


_NOT_SHELL = frozenset(("execFile", "execFileSync", "spawn", "spawnSync"))
_SHELL_TS = frozenset(("exec", "execSync"))
_PROGRAM_SHELL = re.compile(r"(?:/bin/)?(?:sh|bash|zsh|dash|ksh|fish|cmd|cmd\.exe|powershell|pwsh)")


def _validated_argv(context: _Context, i: int) -> bool:
    """K10: line i imports child_process non-shell APIs (`execFile`/`spawn`, also through `promisify(..)` aliases) and
    every call of them in the file runs a literal non-shell program with an argv literal whose dynamic elements are
    checked, behind a literal prefix that does not start with `-`, or numeric. Shell APIs used at all: no credit."""
    code = context.code
    m = (re.match(r"\s*import\s*\{(?P<n>[^}\n]*)\}\s*from\s*[\"'](?:node:)?child_process[\"']\s*;?\s*$", code[i])
         or re.match(r"\s*(?:const|let|var)\s*\{(?P<n>[^}\n]*)\}\s*=\s*require\(\s*[\"'](?:node:)?child_process[\"']\s*\)"
                     r"\s*;?\s*$", code[i]))
    if not m:
        return False
    names = {}
    for part in m.group("n").split(","):
        p = re.fullmatch(r"\s*(?P<o>\w+)(?:\s*(?:as|:)\s*(?P<a>\w+))?\s*", part)
        if not p:
            if part.strip():
                return False
            continue
        if p.group("o") not in _NOT_SHELL | _SHELL_TS:
            return False
        names[p.group("a") or p.group("o")] = p.group("o") in _NOT_SHELL
    callables, aliases = {n for n, safe in names.items() if safe}, {}
    for k, line in enumerate(code):
        a = re.match(r"\s*(?:const|let|var)\s+(?P<a>\w+)\s*=\s*(?:util\.)?promisify\(\s*(?P<f>\w+)\s*\)\s*;?\s*$", line)
        if a and a.group("f") in names:
            if not names[a.group("f")]:
                return False  # an alias of a shell API stays a hard sink
            aliases[a.group("a")] = k
    callables |= set(aliases)
    shell = [n for n, safe in names.items() if not safe]
    ref = re.compile(r"(?<![\w$.])(" + "|".join(map(re.escape, sorted(callables | set(shell)))) + r")(?![\w$])") \
        if callables or shell else None
    calls = 0
    for j, line in enumerate(code):
        if j == i or ref is None:
            continue
        blind = _blind(line)
        for r in ref.finditer(blind):
            if aliases.get(r.group(1)) == j and re.match(r"\s*(?:const|let|var)\s+" + r.group(1) + r"\b", line):
                continue
            if r.group(1) not in callables:
                if re.search(r"\(\s*" + r.group(1) + r"\s*\)", blind[:r.end() + 2]) and aliases:
                    continue  # `promisify(exec)` was rejected above; `promisify(execFile)` is the alias itself
                return False
            if re.search(r"promisify\(\s*$", blind[:r.start()]):
                continue
            if not blind[r.end():].lstrip().startswith("(") or not _argv_ok(context, line, r.end(), j):
                return False
            calls += 1
    return calls > 0


def _alias_not_shell(code: list[str], name: str) -> bool:
    """Every definition of alias `name` in this file binds a non-shell child_process API."""
    definitions = [re.match(r"\s*(?:export\s+)?(?:const|let|var)\s+" + re.escape(name) + r"\s*(?::[^=\n]{1,80})?=\s*(?:(?:util\.)?"
                           r"promisify\(\s*)?(?:[\w$]+\.)?(?P<f>\w+)", l) for l in code]
    definitions = [d for d in definitions if d]
    return bool(definitions) and all(d.group("f") in _NOT_SHELL for d in definitions)


_CALL_EXEC = re.compile(
    r"\s*(?:(?:const|let|var)\s+(?:[\w$]+|\{[\w$\s,:]{1,200}\}|\[[\w$\s,]{1,200}\])\s*(?::[^=\n]{1,60})?=\s*"
    r"|return\s+)?(?:await\s+)?(?P<f>[A-Za-z_$][\w$]*)\s*\(")


def _call_argv_ok(context: _Context, i: int) -> bool:
    """K10: line i is one call statement of a non-shell alias or imported non-shell API with a validated argv."""
    line = context.code[i]
    # M10b-5b: the left side (a name or a `{..}` / `[..]` destructuring pattern) has no bearing on argv safety
    m = _CALL_EXEC.match(line)
    if not m:
        return False
    f = m.group("f")
    imported = any(re.match(r"\s*import\s*\{[^}\n]*\b" + re.escape(f) + r"\b[^}\n]*\}\s*from\s*[\"'](?:node:)?child_process[\"']", l)
                    for l in context.code) and f in _NOT_SHELL
    if not (imported or _alias_not_shell(context.code, f)):
        return False
    blind = _blind(line)
    opens = m.end() - 1
    if not re.fullmatch(r"\s*;?\s*", blind[opens + _call_end(blind[opens:]):]):
        return False
    return _argv_ok(context, line, m.start("f") + len(f), i)


def _argv_ok(context: _Context, line: str, start: int, j: int) -> bool:
    blind = _blind(line)
    opens = start + blind[start:].find("(")
    end = opens + _call_end(blind[opens:])
    positions, k = [], opens + 1
    for part in _arguments(blind[opens:end]):
        positions.append((k, k + len(part)))
        k += len(part) + 1
    args = [line[a:b].strip() for a, b in positions]
    program = re.fullmatch(r"[\"'](?P<p>[\w./-]{1,80})[\"']", args[0]) if args else None
    if not program or _PROGRAM_SHELL.fullmatch(program.group("p").rsplit("/", 1)[-1]):
        return False
    if len(args) == 1:
        return True
    argv = args[1]
    if re.fullmatch(r"[A-Za-z_$][\w$]*", argv):
        argv = _constant_argv(context, argv, j) or ""  # M10: a const array bound once, used only here
    sequence = re.fullmatch(r"\[(?P<x>.*)\]", argv, re.S)
    if not sequence or (len(args) > 2 and re.search(r"\bshell\b", args[2])):
        return False
    elements = [e.strip() for e in _arguments("(" + sequence.group("x") + ")") if e.strip()]
    return all(_argv_element(context, e, j, elements[k - 1] if k else "") for k, e in enumerate(elements))


def _constant_argv(context: _Context, name: str, j: int) -> str | None:
    """M10: the array literal of `const nome = [..]`, bound once in the function of line j before it, when every
    other occurrence of `name` is the argv argument at line j (never mutated, aliased or passed elsewhere)."""
    start_index, end, own = _scope(context, j)
    if not own:
        return None
    ref = re.compile(r"(?<![\w$.])" + re.escape(name) + r"(?![\w$])")
    uses = [k for k in range(start_index, end + 1) if ref.search(_without_texts(context.code[k]))]
    definition = [k for k in uses if re.match(r"\s*const\s+" + re.escape(name) + r"\s*(?::[^=\n]{1,40})?=\s*\[", context.code[k])]
    if len(definition) != 1 or sorted(uses) != sorted(definition + [j]) or definition[0] >= j:
        return None
    if len(ref.findall(_without_texts(context.code[j]))) != 1 or not _at_top(context, definition[0], j):
        return None
    text = _statement(context.lines, definition[0])
    m = re.match(r"\s*const\s+" + re.escape(name) + r"\s*(?::[^=\n]{1,40})?=\s*", text)
    rest = text[m.end():].rstrip().rstrip(";").rstrip()
    if not rest.startswith("[") or _end_grouping(_blind(rest)) != len(rest):
        return None
    return rest


def _numeric_ts(context: _Context, e: str, j: int, level: int = 0) -> bool:
    """M10b-2: an expression that always yields a number whatever its arguments: a numeric literal, `Number(..)`,
    `parseInt(..)`, `parseFloat(..)`, `X || n` / `X ?? n` of such forms, `Math.min/max/abs(..)` of such forms, a
    module const bound to a numeric literal, or a const / options field (M10b-1) resolved to such a form."""
    e = _without_parentheses(e)
    if level > 6 or not e:
        return False
    if re.fullmatch(r"\d{1,15}(?:\.\d{1,15})?", e):
        return True
    parts = _disjoint_ts(e)
    if len(parts) > 1:
        return all(_numeric_ts(context, x, j, level + 1) for x in parts)
    blind = _blind(e)
    if re.match(r"(?:Number|parseInt|parseFloat)\s*\(", e) and _call_end(blind) == len(e):
        return True
    m = re.match(r"Math\.(?:min|max|abs)\s*\(", e)
    if m and _call_end(blind) == len(e):
        args = _arguments(e[m.end() - 1:])
        return bool(args) and all(_numeric_ts(context, x, j, level + 1) for x in args)
    return any(_numeric_ts(context, x, k, level + 1) for x, k in _resolved(context, e, j)) and all(
        _numeric_ts(context, x, k, level + 1) for x, k in _resolved(context, e, j))


def _nonnegative(context: _Context, e: str, j: int, level: int = 0) -> bool:
    """A numeric form proven never negative: a non-negative literal, `Math.abs(..)`, `Math.max(K, ..)` with K a
    non-negative literal or module const, or a name guarded by an exiting `x < 0` / `x <= 0` / `x < 1` /
    `!(x >= 0)` check (NaN and Infinity print without a leading `-`)."""
    e = _without_parentheses(e)
    if level > 6 or not e:
        return False
    if re.fullmatch(r"\d{1,15}(?:\.\d{1,15})?", e):
        return True
    blind = _blind(e)
    if re.match(r"Math\.abs\s*\(", e) and _call_end(blind) == len(e):
        return True
    m = re.match(r"Math\.max\s*\(", e)
    if m and _call_end(blind) == len(e):
        return any(_nonnegative(context, x, j, level + 1) and not re.search(r"[(|?]", x)
                   for x in _arguments(e[m.end() - 1:]))
    if re.fullmatch(r"[A-Za-z_$][\w$]*", e) and _guard_not_negative(context, e, j):
        return True
    resolved = _resolved(context, e, j)
    return bool(resolved) and all(_nonnegative(context, x, k, level + 1) for x, k in resolved)


def _without_parentheses(e: str) -> str:
    e = e.strip()
    while e.startswith("(") and _end_grouping(_blind(e)) == len(e):
        e = e[1:-1].strip()
    return e


def _disjoint_ts(e: str) -> list[str]:
    """Top-level `||` / `??` operands of a TS expression."""
    blind, parts, level, start_index, k = _blind(e), [], 0, 0, 0
    while k < len(blind):
        c = blind[k]
        if c in "([{":
            level += 1
        elif c in ")]}":
            level -= 1
        elif level == 0 and blind.startswith(("||", "??"), k):
            parts.append(e[start_index:k])
            start_index, k = k + 2, k + 2
            continue
        k += 1
    return parts + [e[start_index:]]


def _resolved(context: _Context, e: str, j: int) -> list[tuple[str, int]]:
    """The expressions `e` stands for, each with the line whose scope resolves its own names: a module const bound
    once to a numeric literal (not shadowed), a function const bound once before j, or a field of an options
    object (M10b-1); [] when it cannot be resolved."""
    if re.fullmatch(r"[A-Za-z_$][\w$]*", e):
        if _constant_literal(context, e) and not _shadowed_until(context, e, j):
            line = next((x for x in _file_context(context).lines if re.match(r"\s*(?:export\s+)?const\s+" + re.escape(e) + r"\b", x)), "")
            value = re.search(r"=\s*(?P<v>-?\d{1,15}(?:\.\d{1,15})?)\s*;?\s*$", line)
            return [(value.group("v"), j)] if value else []
        definition = _const_local(context, e, j)
        return [(definition[0], definition[1])] if definition else []
    field = re.fullmatch(r"(?P<o>[A-Za-z_$][\w$]*)\.(?P<f>[A-Za-z_$][\w$]*)", e)
    if not field:
        return []
    fields = _constant_object(context, field.group("o"), j)
    if not fields:
        return []
    values = [c.get(field.group("f")) for c in fields]
    return [v for v in values if v is not None] if all(v is not None for v in values) else []


def _const_local(context: _Context, name: str, j: int) -> tuple[str, int] | None:
    """(initializer, line) of `const nome = ..;` bound once in j's function before j."""
    start_index, end, own = _scope(context, j)
    if not own:
        return None
    bindings = [k for k in range(start_index, end + 1) if _reassigns(context.code[k], name)]
    if len(bindings) != 1 or bindings[0] > j:
        return None
    k = bindings[0]
    text = _statement(context.lines, k)
    m = re.match(r"\s*const\s+" + re.escape(name) + r"\s*(?::[^=\n]{1,40})?=\s*(?P<v>[^;]*?)\s*;?\s*$", text)
    if not m:
        m = re.search(r"(?:^|[;{]\s*)const\s+" + re.escape(name) + r"\s*(?::[^=\n]{1,40})?=\s*(?P<v>[^;]{1,400});", text)
    return (m.group("v"), k) if m else None


def _guard_not_negative(context: _Context, name: str, j: int) -> bool:
    """A dominating exiting guard on a const `name` whose condition (or one disjunct, no assignment) is `nome < 0`,
    `nome <= 0`, `nome < 1` or `!(nome >= 0)`."""
    if _const_local(context, name, j) is None:
        return False
    n = re.escape(name)
    test = re.compile(r"\s*(?:" + n + r"\s*(?:<\s*0|<=\s*0|<\s*1)|!\s*\(\s*" + n + r"\s*>=\s*0\s*\))\s*")
    start_index, _, _ = _scope(context, j)
    for k in range(j - 1, start_index, -1):
        if not re.match(r"\s*if\b", context.code[k]) or not _at_top(context, k, j) or not _output(context, k):
            continue
        parts = _disjoint_parts(context, k)
        condition = _condition(context, k)
        if any(test.fullmatch(x) for x in parts or [_without_parentheses(condition or "")]):
            return True
    return False


def _constant_object(context: _Context, name: str, j: int) -> list[dict[str, tuple[str, int]]] | None:
    """Fields of options object `name` (one dict per possible object): `const nome = {..}` or, M10b-1,
    `const nome = [await] h(..)` with h a same-file non-exported ES-module function whose every return is an
    object literal without spread. `name` is bound once in j's function before j, no field is ever written and
    every other use reads a field (never passed on or spread)."""
    start_index, end, own = _scope(context, j)
    if not own:
        return None
    n = re.escape(name)
    bindings = [k for k in range(start_index, end + 1) if _reassigns(context.code[k], name)]
    if len(bindings) != 1 or bindings[0] >= j:
        return None
    k = bindings[0]
    write = re.compile(r"(?<![\w$.])" + n + r"\s*(?:\.\s*[\w$]+|\[[^\]\n]*\])\s*(?:[-+*/%|&^]|\?\?|\|\||&&)?=(?![=>])|"
                         r"\bObject\.assign\(\s*" + n + r"\b")
    usage = re.compile(r"(?<![\w$.])" + n + r"(?![\w$])")
    for x in range(start_index, end + 1):
        text = _without_texts(context.code[x])
        if write.search(text):
            return None
        if x != k and any(not re.match(r"\s*\.\s*[\w$]+(?!\s*\()", text[u.end():]) for u in usage.finditer(text)):
            return None
    statement = _statement(context.lines, k)
    literal = re.match(r"\s*const\s+" + n + r"\s*(?::[^=\n]{1,60})?=\s*(?=\{)", statement)
    if literal:
        fields = _object_fields(statement[literal.end():])
        return [{c: (v, k) for c, v in fields.items()}] if fields is not None else None
    call = re.match(r"\s*const\s+" + n + r"\s*(?::[^=\n]{1,60})?=\s*(?:await\s+)?(?P<f>[A-Za-z_$][\w$]*)\s*\(", statement)
    if not call or context.language != "typescript" or context.index is None:
        return None
    defs = [(a, b) for f, a, b in context.index.functions(context.path) if f == call.group("f")]
    if len(defs) != 1 or not _private(context, call.group("f"), defs[0][0]):
        return None
    a, b = defs[0]
    objects = []
    for x in range(a, b + 1):
        for r in re.finditer(r"\breturn\b", _blind(context.lines[x])):
            rest = context.lines[x][r.end():].lstrip()
            fields = _object_fields(rest) if rest.startswith("{") else None
            if fields is None:
                return None
            # shorthand `{ f }`: h's own const f; anything else stays the expression itself
            objects.append({c: (_const_local(context, v, x) or (v, x)) if v == c else (v, x) for c, v in fields.items()})
    return objects or None


def _object_fields(text: str) -> dict[str, str] | None:
    """`{ a, b: e }` at the start of texto -> {"a": "a", "b": "e"}; None with a spread, computed key or method."""
    end = _end_grouping(_blind(text))
    if end > len(text):
        return None
    body, fields = text[1:end - 1], {}
    for part in _arguments("(" + body + ")"):
        part = part.strip()
        if not part:
            continue
        m = re.fullmatch(r"(?P<k>[A-Za-z_$][\w$]*)\s*(?::\s*(?P<v>.+))?", part, re.S)
        if not m or "..." in part:
            return None
        fields[m.group("k")] = (m.group("v") or m.group("k")).strip()
    return fields


def _protected_field(context: _Context, e: str, j: int) -> bool:
    """`obj.f` of an options object (literal or private helper) never written nor passed, checked exactly as
    `obj.f` by a dominating guard (resolution alone gives no credit)."""
    field = re.fullmatch(r"(?P<o>[A-Za-z_$][\w$]*)\.[A-Za-z_$][\w$]*", e)
    return bool(field) and _constant_object(context, field.group("o"), j) is not None and _guarded(context, e, j)


def _argv_element(context: _Context, e: str, j: int, previous: str = "") -> bool:
    if re.fullmatch(r"\"[^\"\n]*\"|'[^'\n]*'|\x60[^\x60$\n]*\x60|\d+", e):
        return True
    number = re.fullmatch(r"String\((?P<e>.*)\)", e, re.S)
    if number and _call_end(_blind(e)) == len(e) and _numeric_ts(context, number.group("e"), j):
        # a number may print as `-7` / `-Infinity`: credited only when proven non-negative or when it is the value
        # of the preceding literal option (ADVERSARIAL-ONLY residue: that option may really be a flag)
        return _nonnegative(context, number.group("e"), j) or re.fullmatch(r"[\"']-[^\"'\n]*[\"']", previous) is not None
    concatenation = re.fullmatch(r"[\"'](?P<l>[^\"'\n]+)[\"']\s*\+\s*(?P<x>[A-Za-z_$][\w$]*)", e)
    if concatenation:
        return _fixed_prefix(concatenation.group("l")) and (
            _constant_ts(context, concatenation.group("x")) or _protected(context, concatenation.group("x"), j))
    name_ts = r"[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)?"
    model = re.fullmatch(r"\x60(?P<t>(?:[^\x60$\n]|\$\{[^{}\x60\n]{1,200}\}){1,300})\x60", e)
    if model:
        # the text before the first dynamic value (literals and constants) must exist and not start with `-`
        start, dynamic = "", False
        for part in re.split(r"(\$\{[^{}\x60\n]{1,200}\})", model.group("t")):
            internal = re.fullmatch(r"\$\{(.*)\}", part, re.S)
            x = internal.group(1).strip() if internal else None
            if x is not None and re.fullmatch(name_ts, x) and _constant_ts(context, x) and not dynamic:
                start += _value_constant_ts(context, x)
            elif x is not None:
                if re.fullmatch(name_ts, x) and (_protected_field(context, x, j) if "." in x else _protected(context, x, j)):
                    dynamic = True
                elif _numeric_ts(context, x, j):  # M10b-2: a number after a fixed prefix never starts the element
                    dynamic = True
                else:
                    return False
            elif not dynamic:
                start += part
        return not dynamic or _fixed_prefix(start)
    if re.fullmatch(r"[A-Za-z_$][\w$]*", e):
        return _protected(context, e, j) and _without_dash_initial(context, e, j)
    return False


def _constant_ts(context: _Context, name: str) -> bool:
    """A module-level `const NAME = "literal"` bound once."""
    n = re.escape(name)
    definitions = [l for l in context.code if re.search(r"(?<![\w$.])" + n + r"\s*=(?!=)", _without_texts(l))]
    return len(definitions) == 1 and re.match(r"const\s+" + n + r"\s*(?::\s*string\s*)?=\s*[\"'\x60][^\"'\x60$\n]*[\"'\x60]\s*;?\s*$",
                                             definitions[0]) is not None


def _fixed_prefix(prefix: str) -> bool:
    """A literal argv prefix that pins the element: not an option, or a whole `--opt=` whose value follows."""
    return prefix != "" and (not prefix.startswith("-") or re.fullmatch(r"-{1,2}[A-Za-z0-9][\w-]{0,40}=", prefix) is not None)


def _value_constant_ts(context: _Context, name: str) -> str:
    for l in context.code:
        m = re.match(r"const\s+" + re.escape(name) + r"\s*(?::\s*string\s*)?=\s*[\"'\x60](?P<v>[^\"'\x60$\n]*)[\"'\x60]", l)
        if m:
            return m.group("v")
    return ""


def _without_dash_initial(context: _Context, value: str, j: int) -> bool:
    """Every check of `value` before line j in its function is a literal anchored regex whose first atom cannot match
    `-` (so the checked value is never read as an option); membership checks (no regex) are fine."""
    start_index, _, _ = _scope(context, j)
    v = re.escape(value)
    for line in context.code[start_index:j]:
        if not re.search(r"\.(?:test|match|exec)\(\s*" + v + r"\s*\)|\b" + v + r"\.match\(", line):
            continue
        start = r"\^(?P<a>\[(?P<c>[^\]\n]{1,80})\]|\\[wd]|[A-Za-z0-9_])"
        rx = re.search(r"/" + start + r"[^/\n]*/[gimsuy]*\.test\(\s*" + v + r"\s*\)", line)
        named = re.search(r"(?<![\w.$])(?P<n>[A-Za-z_$][\w$]*)\.test\(\s*" + v + r"\s*\)", line) if not rx else None
        if named and context.index is not None and re.fullmatch(context.index.regexes(context.path)[0],
                                                                    named.group("n")):
            # M10b-4: a named anchored regex bound once: its own first atom decides
            definition = next((m for m in map(_DEF_REGEX.match, _file_context(context).code)
                              if m and m.group("n") == named.group("n")), None)
            pattern = (definition.group("l") or definition.group("p") or "") if definition else ""
            rx = re.match(start, pattern)
        if not rx:
            return False
        class_name = rx.group("c")
        if class_name is not None and (class_name.startswith(("-", "^")) or class_name.endswith("-") or "\\-" in class_name):
            return False
    return True
