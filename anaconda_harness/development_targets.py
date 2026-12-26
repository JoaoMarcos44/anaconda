"""Resolve an engineering request against one authorized Git inventory."""
from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import PurePosixPath
import time

from . import lazy_re as re
from . import engineering_context as context, patching, retrieval, snapshot
from .development_intent import _normalize, _short_symbol
from .question_focus import focus_terms
from .question_target import _path_reference, _question_frames, _question_target, _reference_words
from .reader import LookupCache


MAX_SEARCH_BATCHES = 32


@dataclass(frozen=True)
class Selection:
    targets: tuple[str, ...] = ()
    choices: tuple[str, ...] = ()
    tests: tuple[str, ...] = ()
    locations: tuple[tuple[str, int], ...] = ()
    partial: bool = False
    layout: tuple[tuple[str, int], ...] = ()
    searched: tuple[int, int] | None = None
    withheld: int = 0


_IGNORE = """
add adjust adicione ajuste altere existe existem exist exists aplique apply arquivo arquivos atualize bug busque change code
conserte corrija corrigir could create crie defeito develop edit edite encontre error explore feature
files find fix implement implementa implementar implemente improve inspect issue local locate lookup
melhorar melhore modify objetivo please preview previa procure project projeto refactor refatore related
relacionado relacionados repair repo repositorio repository request rsi search show software structure
estrutura update use using which would you look term containing contains named matching definition definicao
list liste listar mostre method methods current atual directory directories all
"""
_FILLER = re.compile(
    r"\b(?:source(?=\s+files?\b)|nao\s+(?:envie|enviar)\s+nada|"
    r"(?:do\s+not|dont|don't)\s+send\s+anything)\b"
)
_NAME = r"((?:[^\W\d]|_)\w*)"
_CONTENT = re.compile(
    r"\b(?:containing|contains?|mentions?|contem|contendo|mencionam?)\s+"
    r"(?:(?:the|o|a)\s+)?(?:(?:term|text|termo|texto)\s+)?[`\"']?" + _NAME
)
_DECLARATION_PATTERNS = (
    re.compile(r"\b(?:class|classe|function|fun[cç][aã]o|method|m[eé]todo)\s+[`\"']?" + _NAME, re.I),
    re.compile(r"\b(?:definition\s+of|defini[cç][aã]o\s+(?:de|da|do))\s+"
               r"(?:(?:the|a|o)\s+)?(?:(?:class|classe|function|fun[cç][aã]o|method|m[eé]todo)\s+)?"
               r"[`\"']?" + _NAME, re.I),
    re.compile(r"\bwhere\s+(?:is\s+)?[`\"']?" + _NAME + r"[`\"']?\s+(?:is\s+)?(?:defined|declared)\b", re.I),
    re.compile(r"\bonde\s+(?:est[áa]\s+)?[`\"']?" + _NAME
               + r"[`\"']?\s+(?:(?:[ée]|est[áa])\s+)?(?:definid[oa]|declarad[oa])\b", re.I),
)
_ALIASES = {
    "design": "ui", "interface": "ui", "layout": "ui", "tela": "ui", "ux": "ui",
    "modelo": "model", "modelos": "model", "models": "model", "selecao": "selection",
    "selector": "selection", "picker": "selection", "seletor": "selection", "escolha": "selection",
    "autenticacao": "authentication", "busca": "search", "botao": "button", "filtro": "filter",
    "documentacao": "docs", "documentation": "docs", "readme": "docs",
}
_UNAVAILABLE = ("A requested file is unavailable, protected or outside the selected scope. "
                "Use /index to check paths or /implement --target=PATH TEXT to specify a file.")


def _features(text: str, repository: str | None) -> set[str]:
    text = _FILLER.sub(" ", text)
    words = focus_terms(text, excluded=(_IGNORE, repository or ""))
    short = set(re.findall(r"\b(?:ui|ux|interface)\b", text))
    terms = {_ALIASES.get(word, word) for word in words | short}
    if re.search(r"(?<!\w)/models?\b", text):
        terms.add("selection")
    if {"model", "selection"} <= terms:
        terms.add("ui")
    return terms


def _declaration_symbol(text: str) -> str | None:
    names = {match[1] for pattern in _DECLARATION_PATTERNS for match in pattern.finditer(text)}
    return names.pop() if len(names) == 1 else None


def _quoted_symbol(text: str) -> str | None:
    """The one name that the request writes between backticks."""
    names = set(re.findall(r"`([^\W\d]\w*)`", text))
    return names.pop() if len(names) == 1 else None


def _matches(paths, terms: set[str], *, tests: bool = False, explore: bool = False) -> tuple[str, ...]:
    """Prefer complete module names, then shared filename components. Keep ties."""
    scores = {}
    for path in paths:
        stem = PurePosixPath(path).stem
        if tests:
            stem = stem.removeprefix("test_").removesuffix("_test")
        words = {_ALIASES.get(word, word) for word in retrieval._tokens(stem) if "_" not in word}
        shared = words & terms
        if explore and shared == {"ui"} and "model" in terms:
            continue
        common = len(shared)
        if common and (not tests or common >= 2):
            scores[path] = (common, -len(words - terms))
    if explore:
        return tuple(sorted(scores, key=lambda path: (-scores[path][0], -scores[path][1], path)))
    best = max(scores.values(), default=None)
    return tuple(sorted(path for path, score in scores.items() if score == best))


def _references(text: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    try:
        paths, symbols = _question_target(text)
        refs = set(paths)
        for raw, quoted, _, end in _reference_words(text):
            path, _, _ = _path_reference(text, raw, quoted, end)
            if path.casefold().endswith(".md") or path.startswith(".env"):
                refs.add(path)
        if len(refs) > patching.Limits().max_files:
            raise ValueError
        return tuple(sorted(snapshot._scope(path) for path in refs)), symbols
    except ValueError:
        raise ValueError("Invalid or ambiguous file path. Use repository-relative paths.") from None


def named_paths(text: str) -> tuple[str, ...]:
    return _references(text)[0]


def names_a_path(text: str) -> bool:
    return bool(named_paths(text))


def _path_matches(paths, ref: str) -> tuple[str, ...]:
    return tuple(sorted(p for p in paths if p == ref or "/" not in ref and p.endswith("/" + ref)))


def read_targets(index: snapshot.Inventory, text: str) -> tuple[tuple[str, ...], int | None]:
    """A request to display source must name a file. Never guess from keywords."""
    refs, _ = _references(text)
    if len(refs) != 1:
        raise ValueError("Name one tracked file to read, for example /read src/cart.py:10.")
    ref = refs[0]
    matches = (refs if snapshot.is_document_path(ref) else
               _path_matches((path for path in index.resolution_paths if context._safe_path(path)), ref))
    if not matches:
        raise ValueError("File unavailable in this scope. Use /index to check the path.")
    frames = _question_frames(text)
    return matches, frames[0].line if frames else None


def _lookup(index, paths, query, cache, progress, *, exact_text=False):
    """Try likely modules first. Continue exact definition lookups in disjoint local batches."""
    words = {_ALIASES.get(part, part) for part in retrieval._tokens(query.removeprefix("defs:"))}
    definition = query.startswith("defs:")
    if definition:
        words.update(word + suffix for word in tuple(words) for suffix in ("s", "er"))
    likely = _matches(paths, words, explore=True)
    pending = dict.fromkeys(p for p in (*likely, *paths) if p in index.entries)
    # Retrieval scans large files separately. Give it only the selected paths, once per query.
    large = {p: index.oversized[p] for p in paths if p in index.oversized}
    deadline = time.monotonic() + snapshot.TIMEOUT_SECONDS
    locations: dict[str, int] = {}
    read = searched = withheld = 0
    partial = False
    for batch in range(1, (MAX_SEARCH_BATCHES if definition or exact_text else 1) + 1):
        if not (pending or large) or time.monotonic() >= deadline:
            break
        selected = {}
        remaining = snapshot.MAX_TOTAL_BYTES
        for path in pending:
            if len(selected) == snapshot.MAX_FILES or not remaining:
                break
            entry = index.entries[path]
            if entry.size <= remaining:
                selected[path] = entry
                remaining -= entry.size
        if not selected and not large:
            break
        if progress:
            progress(batch, searched, len(paths))
        for path in selected:
            del pending[path]
        report = retrieval.search_index(replace(index, entries=selected, oversized=large), query, cache=cache)
        coverage = report["coverage"]
        if large:
            partial |= coverage["eligible_files"] < len(selected) + len(large)
            large = {}
        read += coverage["read_files"]
        searched += coverage["searchable_files"]
        withheld += coverage.get("withheld_files", 0) + coverage.get("privacy_path", 0)
        partial |= bool(coverage["unread_files"] or coverage["omitted_results"])
        exact = [hit for hit in report["results"] if hit["exact_match"]]
        hits = exact if exact_text else exact or report["results"]
        for hit in hits:
            if hit["signals"]["lexical"] or hit.get("declaration_kinds"):
                locations.setdefault(hit["path"], hit["start_line"])
        if locations:
            break
    return Selection(locations=tuple(locations.items()), partial=partial or bool(pending or large),
                     searched=(searched, len(paths)) if read else None, withheld=withheld)


def _layout(paths: list[str], scope: str) -> Selection:
    counts: Counter[str] = Counter()
    for path in paths:
        relative = path.removeprefix(scope + "/")
        folder, separator, _ = relative.partition("/")
        counts[folder + "/" if separator else "./"] += 1
    return Selection(layout=tuple(counts.most_common(12)), partial=len(counts) > 12)


def find_targets(index: snapshot.Inventory, text: str, *, repository: str | None = None,
                 cache: LookupCache | None = None, explore: bool = False,
                 progress: Callable[[int, int, int], None] | None = None) -> Selection:
    """Prefer explicit paths to filenames and then bounded, privacy-filtered source search.

    Documentation candidates still require an exact HEAD check by the caller.
    """
    paths, symbols = _references(text)
    if not paths and not symbols and (name := _declaration_symbol(text) or not explore and _quoted_symbol(text) or (explore and _short_symbol(text))):
        symbols = (name,)
    normalized = _normalize(text)
    content = _CONTENT.search(normalized) if explore and not paths else None
    terms = _features(normalized, repository)
    docs = "docs" in terms and not content
    terms.discard("docs")
    candidates = list(index.entries)
    if explore:
        candidates.extend(p for p, entry in index.oversized.items()
                          if p in index.size_limits and entry.size <= snapshot.MAX_EXCERPT_FILE_BYTES)
    eligible = [p for p in candidates if context._safe_path(p) and not patching._protected(p)]
    only_tests = explore and bool(terms & {"test", "tests", "testes", "teste"})
    if explore and not (paths or terms or symbols or docs):
        return _layout(eligible, index.scope)
    if only_tests:
        terms -= {"test", "tests", "testes", "teste"}
    source = eligible if explore and paths else [p for p in eligible if context.is_test_path(p) == only_tests]
    targets: set[str] = set()
    choices: tuple[str, ...] = ()
    result = Selection()

    for ref in paths:
        if snapshot.is_document_path(ref):
            targets.add(ref)
            continue
        matches = _path_matches(source, ref)
        if not matches or (len(matches) > 1 and len(paths) > 1):
            raise ValueError(_UNAVAILABLE)
        if len(matches) == 1:
            targets.add(matches[0])
        else:
            choices = matches

    if docs and not any(snapshot.is_document_path(path) for path in targets):
        guide = ("model" in terms and "anaconda_harness/model_ui.py" in index.entries
                 and "anaconda_harness/cli.py" in index.entries)
        targets.add("docs/skills.md" if guide else "README.md")

    code_and_docs = docs and re.search(
        r"\b(?:and|e)\b.{0,35}\b(?:docs|documentacao|documentation|readme|design|ui|interface|code|codigo)\b",
        normalized)
    if not paths and (not docs or code_and_docs):
        if not symbols and not content:
            choices = _matches(source, terms, explore=explore)
        if not choices and source and (symbols or terms or content):
            if content:
                query = content[1]
            elif len(symbols) == 1 and symbols[0].isidentifier():
                query = "defs:" + symbols[0]
            else:
                query = " ".join(sorted(terms)[:8])
            if query:
                result = _lookup(index, source, query, cache, progress, exact_text=bool(content))
                choices = tuple(path for path, _ in result.locations)
        if only_tests and not terms and not symbols:
            choices = tuple(sorted(source))
        if not choices and code_and_docs:
            raise ValueError("No matching source file. Specify a code path alongside the documentation.")

    selected = tuple(sorted(targets))
    if explore:
        selected = (*selected, *choices)
        if len(selected) > retrieval.MAX_RESULTS:
            result = replace(result, partial=True)
        selected = selected[:retrieval.MAX_RESULTS]
        choices = ()
    elif len(choices) == 1:
        selected = tuple(sorted((*selected, *choices)))
        choices = ()
    tests = context.suggested_tests(selected, eligible)
    if selected and not only_tests and (explore or not tests):
        candidates = [p for p in eligible if p.endswith(".py") and context.is_test_path(p)
                      and context.valid_test_target(p) and p not in selected]
        related = _matches(candidates, terms, tests=True)
        tests = tuple(dict.fromkeys((*tests, *related)))[:context.MAX_PATHS]
    return replace(result, targets=selected, choices=choices, tests=tests)
