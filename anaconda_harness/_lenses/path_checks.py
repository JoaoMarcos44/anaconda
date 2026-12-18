"""Path containment and component checks."""
from __future__ import annotations

import re

from .catalog import Neutralizer, VARIABLE_MARKER
from .constants import _value_literal
from .containment import _c8_base_name, _c8_const_ts, _c8_literal
from .guards import _lens_guard
from .operands import _ARROW_HEADER
from .path_values import (
    _C8_SAFE, _c8_active, _c8_args, _c8_closes, _c8_condition, _c8_expr, _c8_memo, _c8_output, _c8_positive,
    _c8_receiver,
)
from .patterns import NEUTRALIZATION_COST, _IF_SIMPLE
from .scopes import _Context, _at_loop_top, _at_top, _last_assignment, _reassigns, _scope
from .summaries import _alternative_ok, _alternatives, _is_guard
from .syntax import _ASSIGNMENT, _blind, _indent, _statement, _without_texts

# C13: archive readers that take a stream (never a path), and archive opens that take a path
_C8_READER = re.compile(r"\btar\.NewReader\(|\bzip\.NewReader\(|\bnew\s+ZipInputStream\(|\.getNextEntry\(|\bZipEntry\b|"
                        r"\bZipArchive::new\(|\btar::Archive::new\(|\.by_index\(")
_C8_OPENS_FILE = re.compile(r"\b(?:zipfile\.ZipFile|tarfile\.open|tarfile\.TarFile|zip\.OpenReader)\(|"
                              r"\bnew\s+(?:ZipFile|JarFile)\(")
_C8_BINDING = re.compile(r"\bos\.(?:Symlink|Link|symlink|link)\(|\bcreateSymbolicLink\(|\bcreateLink\(|"
                         r"\b(?:unix::)?fs::(?:symlink|hard_link|soft_link)\(|\bsymlink(?:Sync)?\(|\bfs\.link(?:Sync)?\(|"
                         r"\.makelink\(|\bLinkname\b|\blinkname\b|\blink_name\(|\bgetLinkName\(")
_C8_UPLOAD_PY = re.compile(r"^\s*(?:request\.(?:FILES|files)\s*(?:\.get\(|\[)|io\.BytesIO\()")
_C8_PURE = frozenset(
    "join Join resolve normalize realpath abspath normpath canonicalize Path PurePath PosixPath get of File new from Clean "
    "Abs EvalSymlinks FromSlash toAbsolutePath toRealPath getCanonicalPath getCanonicalFile ok map_err unwrap expect "
    "to_owned to_string toString to_path_buf as_path clone getOriginalFilename getSubmittedFileName cleanPath "
    "requireNonNullElse file_name and_then to_str str String basename dirname Base Dir secure_filename getName "
    "getFileName toPath enclosed_name name unwrap_or_default into".split())
_C8_CHECK = frozenset(
    "Rel relpath relative commonpath components all any matches starts_with startsWith startswith contains includes "
    "is_relative_to isAbsolute IsAbs IsLocal isabs test exec fullmatch match is_match MatchString matcher".split())


def _c8_construction_guarded(context: _Context, i: int) -> bool:
    """C12/C14/C15: line i binds T to a pure construction (joins, normalization, name reads; no effect) and, before
    any other use of T, a later statement of the same block proves T: an exit guard, a positive containment branch
    (P2c), or `rel := Rel(B, T)` / a check flag followed by such a guard. The construction line is then credited;
    every effect on T is still judged on its own line."""
    code = context.code
    a = _ASSIGNMENT.match(code[i])
    if not a or re.match(r"\s*(?:for|try|using|while|if)\b", code[i]):
        return False
    t = a.group("t")
    end = context.logical[i][1]
    rhs = _statement(context.lines, i)[a.end():]
    calls = re.findall(r"(?<![\w$])([A-Za-z_]\w*)\s*(?:<[^<>()\n]*>)?\s*!?\s*\(", _blind(rhs))
    if any(c not in _C8_PURE for c in calls):
        return False
    start_index, _, own = _scope(context, i)
    if not own:
        return False
    usage = re.compile(r"(?<![\w$.])" + re.escape(t) + r"(?![\w$])")
    g = end
    while g + 1 < min(len(code), end + 60):
        g += 1
        line = code[g]
        if not line.strip():
            continue
        if _scope(context, g)[:2] != _scope(context, i)[:2] or _indent(line) < _indent(code[i]):
            return False
        if _IF_SIMPLE.match(line) and _indent(line) == _indent(code[i]):
            if _c8_output(context, g, g + 1) and (_lens_guard(context, t, g, i) or _c8_condition(
                    context, t, g, i) in ("caminho", "comp") or (_c8_condition(context, t, g, i) == "pontos"
                                                                    and _c8_expr(context, rhs, i) == "nome")):
                return True
            body = next((x for x in range(g + 1, min(len(code), g + 40)) if code[x].strip()), None)
            return body is not None and usage.search(_without_texts(code[body])) is not None \
                and _c8_positive(context, t, body, i)
        if not usage.search(_without_texts(line)):
            continue
        if _reassigns(line, t):
            return False
        # a check binding: T appears only as a receiver or as an argument of a check call
        b = _ASSIGNMENT.match(line)
        stripped = _blind(context.logical[g][0])
        if not b or any(p.search(context.logical[g][0]) for p in dict(context.lens.sinks).get(context.language, ())):
            return False
        names = re.findall(r"(?<![\w$])(?<!::)([a-z_]\w*|[A-Z]\w*(?=\s*\())\s*!?\s*\(", stripped[b.end():])
        if any(x not in _C8_CHECK and x not in ("matches", "string") and not (
                x[0].isupper() and context.language != "go") for x in names):
            return False
        g = context.logical[g][1]
    return False


def _c8_file(context: _Context, text: str, m: re.Match, i: int) -> bool:
    """C13: an archive reader over a stream is not a path operation when no analysed file of the language
    materializes link entries; an archive opened by path needs a safe path. Per-entry writes and bulk extraction
    calls stay sinks of their own lines."""
    project_index, lang = context.index, context.language
    key = ("c8_ligacoes", lang)
    if key not in project_index._summaries:
        binding = False
        for c, (l, lines) in project_index.files.items():
            if l != lang:
                continue
            project_index.spend(len(lines) // 8 + 1)
            binding = binding or any(_C8_BINDING.search(x) for x in project_index.code(c))
        project_index._summaries[key] = binding
    if project_index._summaries[key]:
        return False
    if _C8_READER.match(text, m.start()) or _C8_READER.search(text[m.start():m.end() + 1]):
        return True
    opens = text.find("(", m.start())
    args = _c8_args(text, opens) if opens >= 0 else []
    if not args:
        return False
    first = args[0].strip()
    if lang == "python" and re.match(r"fileobj\s*=", first):
        return True
    if lang == "python" and re.fullmatch(r"[a-z_]\w*", first):
        start_index, _, own = _scope(context, i)
        j = _last_assignment(context, first, start_index, i) if own else None
        if j is not None and _at_top(context, j, i):
            b = _ASSIGNMENT.match(context.logical[j][0])
            if b and b.group("t") == first and _C8_UPLOAD_PY.match(context.logical[j][0][b.end():]):
                return True
    return _c8_expr(context, first, i) in ("base", "caminho")


def _c8_upload(context: _Context, i: int) -> bool:
    """P12/C15 (Go): `fh, err := c.FormFile(..)` (or `f, fh, err := r.FormFile(..)`) where the header is only
    opened or sized in its function: the client file name is never read and the upload is never saved by name."""
    line = context.logical[i][0]
    m = re.match(r"\s*(?P<a>\w+)\s*,\s*(?P<b>\w+)(?:\s*,\s*(?P<c>\w+))?\s*:?=\s*(?:\w+\.)+FormFile\(\s*\"[^\"]*\"\s*\)\s*;?\s*$",
                 line)
    if not m:
        return False
    header = m.group("b") if m.group("c") else m.group("a")
    if header == "_":
        return True
    start_index, end, own = _scope(context, i)
    if not own:
        return False
    usage = re.compile(r"(?<![\w$.])" + re.escape(header) + r"(?![\w$])")
    allowed = re.compile(r"(?<![\w$.])" + re.escape(header) + r"\s*\.\s*(?:Open\(\)|Size\b|Header\b)")
    for j in range(i + 1, end + 1):
        stripped = _without_texts(context.code[j])
        if len(usage.findall(stripped)) != len(allowed.findall(stripped)):
            return False
    return True


_C8_ONLY_NAME = re.compile(r"(?:Path::new|PathBuf::from)\(\s*&?[\w.]+\s*\)\s*\.\s*(?:file_name|extension|file_stem)\(\)")


def _c8_match(context: _Context, text: str, m: re.Match, i: int) -> bool:
    """One sink match on the statement is accounted for by a cycle-8 rule."""
    lang = context.language
    snippet = text[m.start():]
    window = text[m.start():m.end() + 1]
    if _C8_READER.search(window) or _C8_OPENS_FILE.search(window):
        return _c8_file(context, text, m, i)
    if lang == "go" and re.match(r"\.FormFile\(", snippet):
        return _c8_upload(context, i)
    if lang == "rust" and _C8_ONLY_NAME.match(text, m.start()):
        return True  # C15: the path is only read for its last component, never opened
    if lang == "typescript" and re.match(r"res\.(?:sendFile|download)\(", snippet):
        return _c8_send_ts(context, text, m.start(), i)
    blind = _blind(text)
    if re.match(r"\.\s*(?:join|resolve)\(", snippet):
        start = _c8_receiver(text, m.start())
        receiver = text[start:m.start()].strip()
        if _c8_url(context, receiver, i):
            return True  # P8: URL resolution, judged by the ssrf lens
        end = _c8_closes(blind, m.start() + snippet.find("("))
        return _c8_expr(context, text[start:end], i) in _C8_SAFE
    if snippet.startswith("."):
        return False  # any other method sink (extractall, unpack, save with the client name, ...) stays
    if lang == "python" and re.search(r"\s/\s|\)\s*/", window):
        return _c8_pathlib(context, text, m, i)
    opens = text.find("(", m.start())
    if opens < 0 or not re.fullmatch(r"(?:new\s+)?[\w.:$]+\s*", text[m.start():opens]):
        return False
    name = re.sub(r"\s+", " ", text[m.start():opens].strip())
    end = _c8_closes(blind, opens)
    if _c8_expr(context, text[m.start():end], i) in _C8_SAFE:
        return True
    args = _c8_args(text, opens)
    roles = _c8_roles(context, name, args)
    return roles is not None and all(_c8_expr(context, args[p], i) in _C8_SAFE for p in roles)


def _c8_roles(context: _Context, name: str, args: list[str]) -> tuple[int, ...] | None:
    """Positions of the path arguments of an effect call (None: not a known effect call)."""
    if not args:
        return None
    short = re.split(r"\.|::", name)[-1]
    if re.fullmatch(r"(?:shutil\.(?:copy\w*|move)|os\.(?:rename|replace|symlink|link|Rename|Symlink|Link)|"
                    r"(?:std::)?(?:tokio::)?(?:os::unix::)?fs::(?:copy|rename|hard_link|symlink)|fs\.(?:promises\.)?(?:copyFile|rename|symlink|link)"
                    r"(?:Sync)?|Files\.move)", name) or name in ("copyFile", "rename", "copyFileSync", "renameSync"):
        return (0, 1) if len(args) >= 2 else None
    if name == "Files.copy":
        if len(args) >= 2 and context.language == "java" and re.fullmatch(
                r"\s*[a-z_]\w*(?:\.[a-z_]\w*)*\.(?:getInputStream|openStream)\(\s*\)\s*", args[0]):
            return (1,)  # Files.copy(InputStream, Path): only the target is a path
        return (1,) if len(args) >= 2 and re.fullmatch(r"\s*[a-z_]\w*\s*", args[0]) and context.language == "java" \
            and _c8_flow_java(context, args[0].strip()) else (0, 1) if len(args) >= 2 else None
    if name == "http.ServeFile":
        return (2,) if len(args) == 3 else None
    if short in ("join", "Join", "resolve", "get", "of", "File", "Path", "new", "from"):
        return None
    return (0,)


def _c8_flow_java(context: _Context, name: str) -> bool:
    return any(re.search(r"\b\w*(?:InputStream|Reader)\s+" + re.escape(name) + r"\b", l) for l in context.code)


def _c8_pathlib(context: _Context, text: str, m: re.Match, i: int) -> bool:
    """Python pathlib `A / b` sink match: the division expression around the match."""
    if context.language != "python":
        return False
    blind = _blind(text)
    end = m.end()
    while end < len(blind) and (blind[end].isalnum() or blind[end] in "_."):
        end += 1
    start = m.start()
    while start > 0 and (blind[start - 1].isalnum() or blind[start - 1] in "_."):
        start -= 1
    return _c8_expr(context, text[start:end], i) in _C8_SAFE


def _c8_url(context: _Context, receiver: str, i: int) -> bool:
    """P8: the receiver is a URL value (bound from Url::parse/Url::join/url.Parse/new URL/URI.create)."""
    url = r"(?:Url::parse|Url::join|url::Url::parse|reqwest::Url::parse|url\.Parse|new\s+URL|URI\.create|new\s+URI)\("
    if re.match(r"\s*" + url, receiver):
        return True
    if not re.fullmatch(r"[a-z_]\w*", receiver):
        return False
    start_index, _, own = _scope(context, i)
    j = _last_assignment(context, receiver, start_index, i) if own else None
    if j is None or not (_at_top(context, j, i) or _at_loop_top(context, j, i)):
        return False
    a = _ASSIGNMENT.match(context.logical[j][0])
    if not a or a.group("t") != receiver:
        return False
    rhs = context.logical[j][0][a.end():]
    return re.match(r"\s*(?:" + url + r"|[a-z_]\w*\.join\()", rhs) is not None and (
        re.match(r"\s*" + url, rhs) is not None or _c8_url(context, re.match(r"\s*([a-z_]\w*)", rhs).group(1), j))


def _c8_send_ts(context: _Context, text: str, start: int, i: int) -> bool:
    """P3/weak-credit fix: `res.sendFile(p, { root: R, .. })` (or download with options.root) is safe whatever p is
    when R is a trusted base other than "/"; otherwise the path argument itself must be safe."""
    opens = text.find("(", start)
    args = _c8_args(text, opens)
    if not args:
        return False
    for a in args[1:]:
        r = re.search(r"(?:^|[{,])\s*root\s*:\s*(?P<r>[^,{}]+?)\s*(?:,|\})", a)
        if r:
            root = r.group("r").strip()
            value = _c8_literal(root)
            if value is None and re.fullmatch(r"[A-Za-z_$][\w$]*", root) and _c8_base_name(context, root, i):
                value = _value_literal(context, root) or ("x" if _c8_const_ts(context, root) else None)
            return value is not None and value.strip() not in ("", "/", "\\") and not re.fullmatch(r"[A-Za-z]:[/\\]?", value)
    return _c8_expr(context, args[0], i) in _C8_SAFE


def _c8_line(sinks, context: _Context, i: int) -> bool:
    """Cycle-8 statement credit for the caminho lens: every sink match on the statement is accounted for."""
    if not _c8_active(context):
        return False

    def calculate() -> bool:
        context.index.spend(NEUTRALIZATION_COST)
        if _c8_construction_guarded(context, i):
            return True
        text = context.logical[i][0]
        if context.language == "typescript":
            text = _ARROW_HEADER.sub(lambda m: " " * len(m.group(0)), text)
        blind = _blind(text)
        findings = [m for p in sinks for m in p.finditer(blind)]
        return bool(findings) and all(_c8_match(context, text, m, i) for m in findings)
    return bool(_c8_memo(context, ("c8_linha", i), calculate))


def _c8_derived_ok(context: _Context, n: Neutralizer, derived: str, i: int) -> bool:
    """C11a: in the caminho lens a name DERIVED from the sink's value credits it only through a guard on that name
    (a containment check of `t = realpath(join(B, v))` speaks for v); a sanitizer binding (`f = secure_filename(v)`)
    credits only its result, never its argument."""
    if context.lens is None or context.lens.id != "caminho":
        return True
    return any(_is_guard(a) and _alternative_ok(context, a, derived, n.scope, i)
               for c in n.controls for a in _alternatives(c) if VARIABLE_MARKER in a)


_C8_PRESERVES = frozenset("lower upper toLowerCase toUpperCase to_ascii_lowercase to_lowercase ToLower Clean uuid4 hex "
                         "NewString New new_v4 randomUUID str String format Sprintf to_string toString to_owned clone "
                         "Base basename secure_filename join Join resolve normalize realpath abspath normpath canonicalize "
                         "Abs EvalSymlinks dirname Dir parent toPath Path PathBuf from new get of File ok unwrap expect "
                         "as_path to_path_buf".split())


def _c8_origins_ok(context: _Context, value: str, i: int) -> bool:
    """C11b: in the caminho lens the value's last binding passes the checked origin through containment-preserving
    operations only: a decoder or any other call between the guard and the sink breaks the credit."""
    if context.lens is None or context.lens.id != "caminho":
        return True
    start_index, _, own = _scope(context, i)
    k = _last_assignment(context, value, start_index, i) if own else None
    if k is None:
        return True
    a = _ASSIGNMENT.match(context.logical[k][0])
    if not a or a.group("t") != value:
        return False
    calls = re.findall(r"(?<![\w$])([A-Za-z_]\w*)\s*!?\s*\(", _blind(context.logical[k][0][a.end():]))
    return all(c in _C8_PRESERVES for c in calls)
