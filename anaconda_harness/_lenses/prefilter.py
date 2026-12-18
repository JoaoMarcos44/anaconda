"""Pattern prefilters and literal matching."""
from __future__ import annotations

import re
from bisect import bisect_right
from functools import lru_cache

from .catalog import Lens
from .syntax import _WHITESPACE

try:  # literal prefilter for sink scans (optional: without it every line is searched)
    import re._parser as _sre
except ImportError:  # pragma: no cover
    _sre = None


@lru_cache(maxsize=1024)
def _union(patterns: tuple) -> tuple[re.Pattern, ...]:
    """The patterns joined in one alternation (group names made unique, global flags scoped); patterns with
    numbered backreferences stay separate. Searching the union is equivalent to searching each pattern."""
    alternatives, separated = [], []
    for k, p in enumerate(patterns):
        source = p.pattern
        if re.search(r"\\[1-9]", source):
            separated.append(p)
            continue
        m = re.match(r"\(\?([aiLmsux]+)\)", source)
        if m:
            source = f"(?{m.group(1)}:{source[m.end():]})"
        source = re.sub(r"\(\?P<(\w+)>", lambda g: f"(?P<{g.group(1)}_{k}>", source)
        source = re.sub(r"\(\?P=(\w+)\)", lambda g: f"(?P={g.group(1)}_{k})", source)
        alternatives.append(f"(?:{source})")
    return ((re.compile("|".join(alternatives)),) if alternatives else ()) + tuple(separated)


def _required_literal(pattern: re.Pattern) -> tuple[str, bool] | None:
    """Longest literal run (>= 3 chars) that every match of the pattern contains, and whether it is
    case-insensitive; None when there is none (then the pattern cannot be prefiltered)."""
    if _sre is None:
        return None
    try:
        tree = _sre.parse(pattern.pattern, pattern.flags)
    except Exception:  # noqa: BLE001 - any parser change disables the prefilter
        return None
    global_ci = bool(tree.state.flags & re.IGNORECASE)

    def best(items, ci):
        finding, literal_run = ("", ci), ""
        for op, av in items:
            if op is _sre.LITERAL and not chr(av).isspace():
                literal_run += chr(av)
                continue
            if len(literal_run) > len(finding[0]):
                finding = (literal_run, ci)
            literal_run = ""
            inside = None
            if op is _sre.SUBPATTERN:
                inside = best(av[3], (ci or bool(av[1] & re.IGNORECASE)) and not av[2] & re.IGNORECASE)
            elif op in (_sre.MAX_REPEAT, _sre.MIN_REPEAT) and av[0] >= 1:
                inside = best(av[2], ci)
            if inside is not None and len(inside[0]) > len(finding[0]):
                finding = inside
        return (literal_run, ci) if len(literal_run) > len(finding[0]) else finding

    literal, ci = best(tree, global_ci)
    return (literal, ci) if len(literal) >= 3 else None


@lru_cache(maxsize=1024)
def _filter(patterns: tuple) -> re.Pattern | None:
    """Regex of required literals: a line can match one of the patterns only if it contains one of them."""
    sensitive, insensitive = set(), set()
    for p in patterns:
        finding = _required_literal(p)
        if finding is None:
            return None
        (insensitive if finding[1] else sensitive).add(finding[0])
    parts = ["|".join(map(re.escape, sorted(sensitive)))] if sensitive else []
    if insensitive:
        parts.append("(?i:" + "|".join(map(re.escape, sorted(insensitive))) + ")")
    return re.compile("|".join(parts)) if parts else None


_MAX_LANGUAGE = 64


def _conjunctions(pattern: re.Pattern) -> tuple[frozenset[tuple[str, bool]], ...] | None:
    """C7-1: requirements of a pattern in conjunctive form: every match contains, for each returned set, at least
    one of its literals (non-space strings with their case-insensitivity). Runs of literals, small character
    classes and finite alternations are expanded into literal sets; alternations of open branches give one set
    made of each branch's best set. None when the pattern cannot be parsed; () when nothing is required."""
    if _sre is None:
        return None
    try:
        tree = _sre.parse(pattern.pattern, pattern.flags)
    except Exception:  # noqa: BLE001 - any parser change disables the prefilter
        return None

    def product(a, b):
        if a is None or b is None or len(a) * len(b) > _MAX_LANGUAGE:
            return None
        return {x + y for x in a for y in b}

    def finite(items):
        collection = {""}
        for op, av in items:
            collection = product(collection, element(op, av))
            if collection is None:
                return None
        return collection

    def element(op, av):
        if op is _sre.LITERAL:
            return None if chr(av).isspace() else {chr(av)}
        if op is _sre.IN:
            chars = set()
            for o, v in av:
                if o is _sre.LITERAL:
                    chars.add(chr(v))
                elif o is _sre.RANGE and v[1] - v[0] < 4:
                    chars.update(chr(c) for c in range(v[0], v[1] + 1))
                else:
                    return None
            return None if not chars or len(chars) > 4 or any(c.isspace() for c in chars) else chars
        if op is _sre.SUBPATTERN:  # a scoped flag change is handled by `collection` (it knows the case-insensitivity)
            return None if (av[1] | av[2]) & re.IGNORECASE else finite(av[3])
        if op in (_sre.MAX_REPEAT, _sre.MIN_REPEAT) and av[1] <= 2:  # `x?`, `x{1,2}`: finite too
            base, union, current = finite(av[2]), set(), {""}
            if base is None:
                return None
            for k in range(av[1] + 1):
                if k >= av[0]:
                    union |= current
                current = product(current, base)
                if current is None or len(union) > _MAX_LANGUAGE:
                    return None
            return union
        if op is _sre.BRANCH:
            union = set()
            for branch in av[1]:
                f = finite(branch)
                if f is None or len(union | f) > _MAX_LANGUAGE:
                    return None
                union |= f
            return union
        return None

    def quality(collection):
        return (min(len(x) for x, _ in collection), -len(collection))

    def best(sets):
        return max(sets, key=quality) if sets else None

    def collection(items, ci):
        output, literal_run, run_ignore_case = [], {""}, ci

        def closes():
            if literal_run and all(literal_run):
                output.append(frozenset((x, run_ignore_case) for x in literal_run))
        for op, av in items:
            local_ci = ci
            if op is _sre.SUBPATTERN:
                local_ci = (ci or bool(av[1] & re.IGNORECASE)) and not av[2] & re.IGNORECASE
            f = product(literal_run, element(op, av))
            if f is not None:
                literal_run, run_ignore_case = f, run_ignore_case or local_ci
                continue
            closes()
            literal_run, run_ignore_case = {""}, ci
            if op is _sre.SUBPATTERN:
                output += collection(av[3], local_ci)
            elif op in (_sre.MAX_REPEAT, _sre.MIN_REPEAT) and av[0] >= 1:
                output += collection(av[2], ci)
            elif op is _sre.ASSERT and av[0] == 1:  # a positive lookahead matches inside the same text
                output += collection(av[1], ci)
            elif op is _sre.BRANCH:
                branches = [best(collection(branch, ci)) for branch in av[1]]
                if all(r is not None for r in branches):
                    output.append(frozenset().union(*branches))
        closes()
        return output

    return tuple(collection(tree, bool(tree.state.flags & re.IGNORECASE)))


def _trie(words) -> str:
    """B-1: a presence-only regex for a literal set factored by common prefixes (a literal that is a prefix of
    another already suffices). A flat alternation tries every literal at every position: on identifier-heavy text
    it cost up to ~26 ms per 76 KB search; the factored form tries one branch per character."""
    root: dict = {}
    for p in words:
        node = root
        for c in p:
            node = node.setdefault(c, {})
        node[""] = {}

    def emit(node: dict) -> str:
        if "" in node:
            return ""
        branches = [re.escape(c) + emit(child) for c, child in sorted(node.items())]
        return branches[0] if len(branches) == 1 else "(?:" + "|".join(branches) + ")"
    return emit(root)


class _Requirement:
    """A requirement set compiled for a fast presence test: case-sensitive literals searched in the text, case-
    insensitive ASCII literals searched lowercased in the lowercased text when the text is ASCII (exactly what
    IGNORECASE matches there), otherwise one IGNORECASE alternation."""

    def __init__(self, collection):
        sensitive = sorted(x for x, ci in collection if not ci)
        insensitive = sorted(x for x, ci in collection if ci)
        self.sensitive = re.compile(_trie(sensitive)) if sensitive else None
        self.ascii = all(x.isascii() for x in insensitive)
        self.low = re.compile(_trie({x.lower() for x in insensitive})) if insensitive else None
        self.insensitive = re.compile("(?i:" + "|".join(map(re.escape, insensitive)) + ")") if insensitive else None

    def present(self, text: str, low: str | None) -> bool:
        if self.sensitive is not None and self.sensitive.search(text):
            return True
        if self.insensitive is None:
            return False
        if low is not None and self.ascii:
            return self.low.search(low) is not None
        return self.insensitive.search(text) is not None


@lru_cache(maxsize=4096)
def _requirement(collection: frozenset) -> _Requirement:
    return _Requirement(collection)


@lru_cache(maxsize=1024)
def _prefilter(patterns: tuple) -> tuple[_Requirement, tuple[tuple[_Requirement, ...], ...]] | None:
    """C7-1: (every pattern's most selective requirement set joined, each pattern's requirement sets most
    selective first); None when some pattern has no requirement at all."""
    best, by_pattern = set(), []
    for p in patterns:
        sets = _conjunctions(p)
        if not sets:
            return None
        ordered = sorted(sets, key=lambda c: (min(len(x) for x, _ in c), -len(c)), reverse=True)
        best |= ordered[0]
        by_pattern.append(tuple(_requirement(c) for c in ordered))
    return _requirement(frozenset(best)), tuple(by_pattern)


def _live(patterns: tuple, text: str, index=None) -> list[tuple[_Requirement, ...]] | None:
    """C7-1: requirement sets of the patterns whose every requirement occurs in `text` (only those can match
    there); None when some pattern has no requirement (anything may match)."""
    pattern_filter = _prefilter(patterns) if patterns else None
    if pattern_filter is None:
        return None if patterns else []
    low = text.lower() if text.isascii() else None
    fast, by_pattern = pattern_filter
    if not fast.present(text, low):
        return []
    seen: dict[int, bool] = {}  # one search per distinct requirement set

    def present(r):
        if id(r) not in seen:
            seen[id(r)] = r.present(text, low)
        return seen[id(r)]
    live = [conjunctions for conjunctions in by_pattern if all(present(r) for r in conjunctions)]
    return live


def _can_match(patterns: tuple, text: str, index=None) -> bool:
    """C7-1: False only when no pattern can match anywhere in `text` (strict over-approximation)."""
    live = _live(patterns, text, index)
    return live is None or bool(live)


def _can_match_in_targets(patterns: tuple, text: str, targets, index=None) -> bool:
    """C7-1: like `_can_match` over `text`, then (when every live pattern needs two or more literals) all of one
    pattern's requirements must occur in a single target string (a line, a joined statement or a normal form):
    the per-line scan only ever searches such targets, and `text` contains them all."""
    if not _can_match(patterns, text, index):
        return False
    live = _live(patterns, text)
    if live is None or any(len(c) < 2 for c in live):
        return True
    for n, target in enumerate(targets):
        if index is not None and n % 64 == 0:  # B-1: the per-target search is charged for its real work
            index.spend(64 * len(live))  # one unit per conjunction searched, like one unit per scanned line
        low = target.lower() if target.isascii() else None
        if any(all(r.present(target, low) for r in c) for c in live):
            return True
    return False


def _candidate_lines(patterns, text: str, starts: list[int], logical) -> set[int] | None:
    """Lines that may match (literal prefilter over the whole file), or None when it cannot be prefiltered."""
    pattern_filter = _filter(tuple(patterns)) if patterns else None
    if pattern_filter is None:
        return None if patterns else set()
    matching_lines = {bisect_right(starts, m.start()) - 1 for m in pattern_filter.finditer(text)}
    extras = {i for i, (_, end) in enumerate(logical) if end > i and any(k in matching_lines for k in range(i, end + 1))}
    return matching_lines | extras


def _matches_patterns(patterns, lines: list[str], i: int, logic: tuple[str, int]) -> bool:
    union = _union(tuple(patterns))
    line = lines[i].lstrip()  # leading indentation never decides a match; scanning it is quadratic
    text, end = logic
    text = text.lstrip()
    if any(p.search(line) for p in union):
        # P1b: a call left open at the line end is judged on its whole statement (`prepareStatement(` then the
        # literal on the next line): the joined text starts with the line, so only end-of-line effects differ
        return end <= i or any(p.search(text) for p in union)
    if end <= i or not any(p.search(text) for p in union):
        return False
    return any(p.search(text) and not any(p.search(lines[k]) for k in range(i + 1, end + 1))
               for p in patterns)


def _sink_patterns(lens_: Lens, language: str, text: str) -> tuple[re.Pattern, ...]:
    """Sink patterns of a language; a composite sink counts only when its 'exige' occurs in the same file."""
    compounds = dict(lens_.compounds).get(language, ())
    if compounds:  # runs of indentation collapsed: scanning deep indentation with `\s*`-led patterns is quadratic
        text = _WHITESPACE.sub(" ", text)
    contextual = tuple(sink for sink, requires in compounds if requires.search(text))
    if lens_.id == "ssrf_xxe_redirect" and language == "python":
        contextual += _http_clients(text)
    return dict(lens_.sinks).get(language, ()) + contextual


_REQUEST_BY_NAME = re.compile(r"(?<![\w$])(?:[\w$]+\.)*\w*(?i:client|session|http|pool)\w*\.request\(")


def _http_clients(text: str) -> tuple[re.Pattern, ...]:
    """Python `.request(` on an HTTP client: a receiver whose name contains client/session/http/pool, or a name the
    file binds to a client constructor (`s = requests.Session()`, `with httpx.Client() as c`)."""
    names = set()
    for line in text.splitlines():
        if not re.search(r"Session\(|Client\(|PoolManager\(|ConnectionPool\(", line):
            continue
        a = re.match(r"\s*(?:self\.)?(?P<a>[A-Za-z_]\w*)\s*=\s*(?:await\s+)?(?:requests\.Session|httpx\.(?:Async)?Client|urllib3\."
                     r"(?:PoolManager|HTTPS?ConnectionPool)|aiohttp\.ClientSession)\(", line)
        if a:
            names.add(a.group("a"))
        names.update(re.findall(r"(?:requests\.Session|httpx\.(?:Async)?Client|urllib3\.(?:PoolManager|HTTPS?ConnectionPool)|"
                                r"aiohttp\.ClientSession)\([^()\n]{0,200}\)\s+as\s+([A-Za-z_]\w*)", line))
    patterns = [_REQUEST_BY_NAME]
    if names:
        patterns.append(re.compile(r"(?<![\w$.])(?:self\.)?(?:" + "|".join(map(re.escape, sorted(names))) + r")\.request\("))
    return tuple(patterns)
