"""Choose the code that goes with a patch request.

A file up to the capture limit goes whole. From a larger one goes a part: the functions of the request with the lines around them, what they
call and who calls them in the file, the imports and the signatures. The diff is still checked and applied against the whole file.
"""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import NamedTuple

from . import engineering_context, error_places, error_text, file_overview, name_definitions, question_focus, scope_lookup, snapshot, word_ranking
from . import lazy_re as re
from .patching import _protected
from .policy import ScopePolicy
from .privacy import display_path, privacy_flags
from .python_bindings import physical_lines

_WRITTEN_FILE = re.compile(r"(?<![\w./\\-])[\w./\\@+-]*\w\.[A-Za-z]\w{0,9}(?![\w/\\])")
_EXCERPT = 28_000  # bytes of the code of the large files of a request
_LEAST = 8_000
_MARGIN = 3  # lines around each part, which a diff needs as context
_LONGEST_FUNCTION = 48 * 1024
_CALLED = re.compile(r"(?<![\w$])([A-Za-z_$][\w$]*)[ \t]*\(")
_DECLARED = re.compile(r"^\s*(?:(?:pub|export|default|async|public|private|static)\s+)*"
                       r"(?:def|class|function|func|fn|fun)\s+([A-Za-z_$][\w$]*)")


class Chosen(NamedTuple):
    targets: dict[str, str]  # whole, also when only a part of one goes
    neighbors: dict[str, str]
    excerpts: dict[str, tuple[int, ...]]  # the lines of the targets that go in part


def _too_large(path: str) -> ValueError:
    return ValueError(f"{display_path(path)} passa de {snapshot.MAX_EXCERPT_FILE_BYTES // 1024} KiB, o limite de um arquivo no patch. "
                      "Escolha um arquivo menor ou divida este antes.")


def lines_in(text: str) -> int:
    return len(physical_lines(text))


def _lines_of(text: str, rows) -> list[str]:
    lines = physical_lines(text)
    return [lines[number - 1] for number in rows]


def _leaf(name: str) -> str:
    return re.split(r"::|\.", name)[-1]


def excerpt(path: str, text: str, request: str, places, budget: int, root: Path | None) -> tuple[int, ...]:
    """The numbers of the lines that go. `places` are the lines of a pasted error."""
    lines = physical_lines(text)
    outline, = file_overview.outlined({path: text}, root, question_focus.focus_terms(request, excluded=(path,)))
    functions = [body for body in outline.bodies if body.function]
    words = set(re.findall(r"\w+", request))
    asked = [body for body in functions if _leaf(body.name) in words or any(body.lines[0] <= place <= body.lines[-1] for place in places)]
    rows: set[int] = set()
    used = 0

    def add(numbers, limit: int) -> bool:
        nonlocal used
        new = [number for number in numbers if 1 <= number <= len(lines) and number not in rows]
        price = sum(len(lines[number - 1].encode("utf-8")) + 9 for number in new)
        if used + price > limit:
            return False
        rows.update(new)
        used += price
        return True

    def around(numbers):
        first = file_overview.comment_above(lines, numbers[0]).start
        while first > 1 and lines[first - 2].lstrip().startswith("@"):
            first -= 1  # the decorators of the function
        return range(first - _MARGIN, numbers[-1] + _MARGIN + 1)

    for body in sorted(asked, key=lambda body: len(body.lines)):
        if not add(around(body.lines), _LONGEST_FUNCTION if not rows else max(budget, used)):
            add(range(body.lines[0] - _MARGIN, body.lines[0] + _MARGIN), _LONGEST_FUNCTION)
    if asked and not any(rows.issuperset(body.lines) for body in asked):
        raise ValueError(f"{_leaf(asked[0].name)} em {display_path(path)} é longa demais para um patch. Divida a função antes, ou peça só o código com /perguntar.")
    budget += used if used > budget // 2 else 0
    for place in places:
        add(range(place - 20, place + 21), budget)
    start = min((body.lines[0] for body in functions), default=len(lines) + 1)
    for number in outline.base:  # imports and constants, then the class of each function
        if number < start and not add([number], used + budget // 5):
            break
    for body in asked:
        add([number for number in outline.base if number < body.lines[0] and lines[number - 1].strip() and _indent(lines[number - 1]) < _indent(lines[body.lines[0] - 1])][-1:], budget)
    called = {name for body in asked for number in body.lines for name in _CALLED.findall(lines[number - 1])}
    names = {_leaf(body.name) for body in asked}
    related = [body for body in functions if body not in asked and (_leaf(body.name) in called or any(names.intersection(_CALLED.findall(lines[number - 1])) for number in body.lines))]
    for body in sorted(related, key=lambda body: (_leaf(body.name) not in called, len(body.lines), body.lines[0])):
        add(around(body.lines), budget * 7 // 10)
    for number in outline.base:
        if not add([number], budget * 8 // 10):
            break
    # Without a function of the request, its words choose, and then the order of the file.
    for body in sorted(outline.bodies, key=lambda body: body.rank if not asked else (body.rank[0], body.rank[1], body.rank[2])):
        if asked and not body.rank[0]:
            break
        add(around(body.lines) if body.function else body.lines, budget)
    shown = sorted(rows)
    for one, other in zip(shown, shown[1:]):
        if other - one <= _MARGIN + 1:
            rows.update(range(one, other))  # a gap of a few lines says less than the lines
    return tuple(sorted(rows))


def _written_lines(path: str, request: str) -> list[int]:
    """The lines of `src/caixa.py:300`, of a finding (`src/caixa.py:300-300`) and of the changes of a commit (`src/caixa.py: 10-12, 40`)."""
    found: list[int] = []
    for written in re.findall(rf"(?<![\w/]){re.escape(path)}:[ \t]*(\d{{1,7}}(?:-\d{{1,7}})?(?:, \d{{1,7}}(?:-\d{{1,7}})?){{0,50}})", request):
        for part in written.split(", "):
            first, _, last = part.partition("-")
            found += range(int(first), min(int(last or first), int(first) + 200) + 1)
    return found


def preview_source(targets: dict[str, str], request: str, excerpts: dict[str, tuple[int, ...]],
                   named: list[str] | tuple[str, ...]) -> tuple[str, tuple[tuple[int, str], ...]] | None:
    """Prefer a location in the request over the first file, without opening any new source."""
    if not targets:
        return None
    path = named[0] if named else next(iter(targets))
    line = None
    known = error_places._by_name(targets)
    # Normalize review ranges to a single location for the preview only.
    locations = re.sub(r"(\.[a-zA-Z]\w{0,9}):[ \t]*(\d{1,7})(?:-\d{1,7})?(?!\d)", r"\1:\2", request)
    written = error_text.written(locations)
    places = reversed(list(written)) if error_text.PYTHON in locations else written
    lengths = {}
    for place in places:
        match = error_places._committed(place.path, known)
        if not match or place.line <= 0:
            continue
        if match not in lengths:
            lengths[match] = lines_in(targets[match])
        if place.line > lengths[match] or (match in excerpts and place.line not in excerpts[match]):
            continue
        path, line = match, place.line
        break
    rows = preview_rows(path, targets[path], request, excerpts.get(path), line=line)
    return (path, rows) if rows else None


def preview_rows(path: str, text: str, request: str, excerpt_rows: tuple[int, ...] | None, *,
                 line: int | None = None) -> tuple[tuple[int, str], ...]:
    """Show the requested location using only lines already included in the checked prompt."""
    lines = physical_lines(text)
    numbers = range(1, len(lines) + 1) if excerpt_rows is None else excerpt_rows
    if len(numbers) > 7:
        places = {line} if line else set(_written_lines(path, request.replace("\\", "/")))
        index = next((i for i, number in enumerate(numbers) if number in places), None)
        if index is None:
            words = set(re.findall(r"[\w$]+", request))
            for pattern in (_DECLARED, _CALLED):
                index = next((i for i, number in enumerate(numbers)
                              if words.intersection(pattern.findall(lines[number - 1]))), None)
                if index is not None:
                    break
            index = index or 0
        start = min(max(0, index - 2), len(numbers) - 7)
        numbers = numbers[start:start + 7]
    return tuple((n, lines[n - 1][:512]) for n in numbers)


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())


def secret_in(path: str, flags) -> ValueError:
    lines = sorted({flag["line"] for flag in flags if flag["line"]})
    place = f"{display_path(path)}:{lines[0]}" if lines else display_path(path)
    return ValueError(f"A verificação de privacidade achou um possível segredo em {place}, então o arquivo não vai para o modelo. Troque o valor por uma variável de ambiente "
                      "ou escolha outro arquivo com --alvo.")


def without_secrets(files: dict[str, str]) -> tuple[dict[str, str], dict[str, list]]:
    """The files that can go, and the flags of the ones that stay out."""
    flagged = {path: flags for path, source in files.items() if (flags := privacy_flags({path: source}))}
    return {path: source for path, source in files.items() if path not in flagged}, flagged


def focused(index: snapshot.Inventory, selected: tuple[str, ...], request: str = "", root: Path | None = None) -> Chosen:
    """The sources of the files that the request names. One above the capture limit goes in part."""
    large = snapshot.large_files(index)
    for path in selected:
        if path in index.entries or path in large:
            continue
        if path in index.size_limits:
            raise _too_large(path)
        from .nearby import look_alike
        if similar := look_alike([*index.entries, *index.oversized], path):
            raise ValueError(f"Arquivo-alvo indisponível ou fora do escopo autorizado. Você quis dizer {similar}?")
        raise ValueError("Arquivo-alvo indisponível ou fora do escopo autorizado.")
    if any(_protected(path) or engineering_context.is_test_path(path) for path in selected):
        raise ValueError("Um arquivo-alvo não pode ser um teste existente ou arquivo protegido.")
    if not selected:
        return Chosen({}, {}, {})
    whole = [path for path in selected if path in index.entries]
    size = sum(index.entries[path].size for path in whole)
    if len(selected) > snapshot.MAX_FILES or size > snapshot.MAX_TOTAL_BYTES:
        raise ValueError("Arquivos-alvo excedem o orçamento de leitura.")
    targets = snapshot.read_inventory(index, whole).files if whole else {}
    for path in selected:
        if path in large and path not in index.entries and (text := snapshot.oversized_text(index, path, snapshot.MAX_EXCERPT_FILE_BYTES)[0]) is not None:
            targets[path] = text
    if set(targets) != set(selected):
        raise ValueError("Não foi possível ler todos os arquivos-alvo solicitados.")
    for path, source in targets.items():
        if flags := privacy_flags({path: source}):
            raise secret_in(path, flags)
    partial = [path for path in selected if path not in index.entries]
    places: dict[str, list[int]] = {}
    if partial:
        for place in error_places.cited(request, lambda: index):
            places.setdefault(place.path, []).append(place.line)
        for path in partial:
            places.setdefault(path, []).extend(_written_lines(path, request))
    excerpts = {path: excerpt(path, targets[path], request, places.get(path, ()), max(_LEAST, _EXCERPT // len(partial)), root) for path in partial}
    size += sum(sum(len(line.encode("utf-8")) for line in _lines_of(targets[path], rows)) for path, rows in excerpts.items())
    candidates = engineering_context.dependency_paths(targets, list(index.entries), index.scope)
    neighbors: list[str] = []
    for path in candidates:
        if path not in index.entries or path in targets or path in neighbors:
            continue
        entry = index.entries[path]
        if len(selected) + len(neighbors) >= snapshot.MAX_FILES or size + entry.size > snapshot.MAX_TOTAL_BYTES:
            continue
        neighbors.append(path)
        size += entry.size
    sources = without_secrets(snapshot.read_inventory(index, neighbors).files)[0] if neighbors else {}
    return Chosen(targets, engineering_context.public_signatures(sources), excerpts)


def include_documents(index: snapshot.Inventory, overall: snapshot.Inventory, location: Path,
                       policy: ScopePolicy, paths: tuple[str, ...]) -> tuple[snapshot.Inventory, snapshot.Inventory]:
    documents = tuple(path for path in paths if snapshot.is_document_path(path))
    if not documents:
        return index, overall
    if len(paths) > snapshot.MAX_FILES:
        raise ValueError("The selected files exceed the read budget.")
    entries = {}
    for path in documents:
        if index.scope != "." and path != index.scope and not path.startswith(index.scope + "/"):
            continue
        document = snapshot.inventory_document(location, path, permits=policy.includes)
        if document.commit != index.commit or document.commit != overall.commit:
            raise ValueError("The commit changed while selecting documentation. Please retry.")
        if path not in document.entries:
            raise ValueError("The selected documentation file is unavailable at HEAD or excluded by policy.")
        entries[path] = document.entries[path]
    return (replace(index, entries={**index.entries, **entries}),
            replace(overall, entries={**overall.entries, **entries}))


def about(index, paths: list[str], request: str) -> list[str]:
    """The files that a request is about: the ones it writes, then the ones with its names or, when it names no code, its words."""
    written = [name.replace("\\", "/") for name in _WRITTEN_FILE.findall(request)]
    cited = [path for path in paths if any(f"/{path}".endswith(f"/{name}") for name in written)
             or path in request and re.search(rf"(?<![\w./-]){re.escape(path)}(?![\w/-]|\.\w)", request)]  # one with spaces or accents
    about = scope_lookup.ranked(index, paths, request)
    # A name counts even in a language whose definitions this search does not know.
    written = about.homes or question_focus.named_words(request) and not about.absent
    words = None if cited or written else word_ranking.ranked(index, index.entries, request)
    named = [path for path in about.files if path not in about.alike] if about.homes else about.files
    return [*cited, *([path for path, _ in words.files] if words else named)]


def large_subject(index, request: str) -> str | None:
    """The file above the capture limit that the request is about, when no smaller one is."""
    if not (large := snapshot.large_files(index)):
        if index.size_limits:
            _refuse_larger(index, request, ())
        return None
    written = [name.replace("\\", "/") for name in _WRITTEN_FILE.findall(request)]
    code = [path for path in sorted(large) if not engineering_context.is_test_path(path) and not _protected(path)]
    for path in code:
        if any(f"/{path}".endswith(f"/{name}") for name in written):
            return None if any(f"/{known}".endswith(f"/{name}") for name in written for known in index.entries) else path
    _refuse_larger(index, request, large)
    if written:
        return None  # it names a smaller file
    named = question_focus.named_words(request)
    for name in named[:4]:
        found = {path for path, _ in name_definitions.find(index, name.replace(".", "::")).locations}
        if found and found.isdisjoint(index.entries) and (places := [path for path in code if path in found]):
            return places[0]
    if named or not code:
        return None
    ranked = word_ranking.ranked(index, {**index.entries, **{path: large[path] for path in code}}, request)
    return ranked.files[0][0] if ranked and ranked.files and ranked.files[0][0] in large else None


def _refuse_larger(index, request: str, large) -> None:
    """Stop when the request names a file that is too large even for a part of it: any other one would not help."""
    written = [name.replace("\\", "/") for name in _WRITTEN_FILE.findall(request)]
    for path in index.oversized:
        if (path in index.size_limits and path not in large and any(f"/{path}".endswith(f"/{name}") for name in written)
                and not any(f"/{known}".endswith(f"/{name}") for name in written for known in index.entries)):
            raise _too_large(path)
