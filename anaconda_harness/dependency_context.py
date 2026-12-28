"""Sources for a question about the links between files: who imports one, what one imports and which imports are circular.

The text of a file cannot tell who imports it, and a search by its name also finds every other use of the word. Here the
links come from the imports, as in `/arquitetura`, and the sources are the lines that make each one.
"""
from __future__ import annotations

import posixpath
import time
from pathlib import PurePosixPath
from typing import NamedTuple

from . import lazy_re as re
from . import architecture, chat_context, envelope, import_links, name_imports, project_graph, review_order, snapshot
from .chat_context import SourceContext
from .languages import C_SUFFIXES, SCRIPT_SUFFIXES
from .name_definitions import readable
from .policy import policy_for
from .privacy import display_path, privacy_flags
from .question_usage import _folded, cited_subject
from .slicing import physical_lines
from .source_layout import _masked

_SECONDS = 6.0
_MOST_BYTES = 24 * 1024 * 1024
_MOST_LINES = 4  # of one file
_CYCLES = 6
ROLES = ("importa o alvo", "imports do alvo", "import do ciclo")
_NAMED = 40  # files that the note names
_LATIN = r"(?:a|am|ar|em|e|er|i|ir|ad[oa]s?|id[oa]s?|an|en)?"
_USE = (rf"(?:import(?:{_LATIN}|s|ed|ing)|inclu(?:{_LATIN}|des?|ded|ding|yen?)|depend(?:{_LATIN}|s|ed|ing)|requ[ei]r(?:{_LATIN}|es?|ed|ing)|carreg{_LATIN}|loads?|loaded|"
        rf"us(?:{_LATIN}|es?|ed|ing)|utiliz{_LATIN}|referenc(?:{_LATIN}|es?|ed|ing|iad[oa]s?|ia|iam))")
# `dependency_rows()`, `importLinks` and a name in backticks are not the words of the question.
_CODE = re.compile(r"`[^`\n]*`|(?<!\w)(?:\w*_\w*|\w*[a-z][A-Z]\w*|\w+[?!]?(?=\())")  # from the start of a word, or a pasted text takes minutes
_CALL = re.compile(r"\b(?:cham\w+|calls?|called|callers?|invo[ck]\w*|llam\w+)\b")
_WHO = r"\b(?:quem|o que|que|quais|qual|quant[oa]s|quien|cuales|what|who|which|how many|qui|quels?|quelles?|chi|wer)\b"
_CHANGE = r"(?:mud\w*|alter\w*|remov\w*|renom\w*|renam\w*|apag\w*|delet\w*|exclu\w*|chang\w*|mov\w*|cambi\w*|elimin\w*|troc\w*|modif\w*)"
# `@` takes the place of the path that the question cites.
_NOUN = r"(?:dependencias?|dependencies|dependency|imports|importacoes|includes)"
_IMPORTERS = tuple(re.compile(pattern) for pattern in (
    rf"{_WHO}[^.;\n@]{{0,60}}\b{_USE}\b[^.;\n@]{{0,25}}@", rf"\b(?:onde|where|donde)\b[^.;\n@]{{0,20}}@[^.;\n]{{0,30}}\b{_USE}\b",
    rf"\b(?:se|si|if|when)\b[^.;\n@]{{0,30}}\b{_CHANGE}\b[^.;\n@]{{0,20}}@", r"\b(?:dependentes|importadores|dependents|importers|dependants)\b[^.;\n@]{0,20}@"))
_IMPORTS = tuple(re.compile(pattern) for pattern in (
    rf"(?:{_WHO}|\bon what\b)[^.;\n@]{{0,40}}@[^.;\n@]{{0,20}}\b{_USE}\b",
    rf"(?<!tem )(?<!ter )(?<!have )(?<!has )\b{_NOUN}\b[^.;\n@]{{0,15}}\b(?:de|do|da|of|in|em|no|na|del|for)\b[^.;\n@]{{0,20}}@",
    r"@[^.;\n@]{0,10}\bdepend\w*\b[^.;\n]{0,10}\b(?:de|do|da|on)\b[^.;\n]{0,10}\b(?:que|quem|quais|what|which)\b"))
_NAME = re.compile(rf"{_WHO}[^.;\n@]{{0,60}}\b(?:import\w*|inclu\w*|depend\w*\s+(?:de|do|da|dos|das|on|of|del)|requer\w*|requir\w*)\s+"
                   r"(?:(?:o|a|os|as|the|el|la|modulo|pacote|arquivo|pasta|module|package|file|folder|paquete|archivo|carpeta|classe|class|tipo|type|clase)\s+)*"
                   r"[`\"']?([\w./-]*\w)[`\"']?(?:\s+(?:module|package|file|folder|class|header))?\s*[?.!]*\s*$")
_PACKAGE = re.compile(rf"{_WHO}[^.;\n@]{{0,60}}\b{_USE}\s+(?:(?:o|a|the|el|la)\s+)?(?:modulo|pacote|arquivo|pasta|module|package|file|folder|paquete|archivo|carpeta)\s+"
                      r"[`\"']?([\w./-]*\w)[`\"']?\s*[?.!]*\s*$")
# A change or a reason needs the code of the file, and not only the links.
_ELSE = re.compile(r"\W*(?:por ?que|why|pourquoi|warum|corrij\w*|corrig\w*|fix|arrum\w*|ajust\w*|refator\w*|refactor|melhor\w*|improve|remov\w*|adicion\w*|add|crie|escrev\w*|write|"
                   r"organiz\w*|implement\w*|troque|mude|change|delete|apague|renomeie|rename|tire|gere|generate|create)\b")
_LINKS = r"(?:dependenc\w*|import\w*|include\w*|referenc\w*|modul\w*)"
_CIRCULAR = re.compile(rf"\b{_LINKS}\b[^.;\n]{{0,20}}\b(?:circular\w*|c[iy]clic\w*)|\b(?:circular\w*|c[iy]clic\w*)\s+{_LINKS}|"
                       rf"\b(?:ciclos?|cycles?|loops?)\s+(?:de|of|in|entre|between|nos|nas|em)\s+(?:\w+\s+)?{_LINKS}|\b(?:import|dependency|include|module)\s+(?:cycles?|loops?)\b")


_DECLARED = re.compile(rb"\b(?:class|interface|enum|record|struct|trait|object|protocol|actor|typealias|delegate|type|func|fun|val|var|module)[ \t]+(?:<[^>\n]{0,80}>[ \t]*)?(?:[\w<>?]+\.)?(\w+)")


class Asked(NamedTuple):
    kind: str  # importers, imports or cycles
    name: str  # the path that the question cites, a plain name, or an empty text for the whole scope


def asked(question, cited=""):
    """What a question asks about the links between files, or None. `cited` is the path as the question writes it."""
    folded = _folded(question)
    if _ELSE.match(folded):
        return None
    if _CIRCULAR.search(folded):
        return Asked("cycles", cited)
    if cited:
        text = _folded(_CODE.sub("#", question.replace(cited, "@", 1).replace("`@`", "@")))
        if _CALL.search(text) or cited_subject(question, folded=folded):
            return None
        for kind, patterns in (("imports", _IMPORTS), ("importers", _IMPORTERS)):
            if any(pattern.search(text) for pattern in patterns):
                return Asked(kind, cited)
        return None
    match = _NAME.search(folded) or _PACKAGE.search(folded)
    if match is None:
        return None
    folder = re.search(r"\b(?:pacote|package|pasta|folder|paquete|carpeta)\s+[`\"']?$", folded[:match.start(1)])
    return Asked("importers", question[match.start(1):match.end(1)] + ("/" if folder else ""))


def select(index, revision, budget, question, cited=""):
    """The lines that link the files, or None when the question is about something else or the name is not one file."""
    found = asked(question, cited)
    if found is None:
        return None
    known = readable(index)
    target = _target(known, found.name) if found.name else ""
    if target is None:
        return None
    if found.kind == "cycles":
        return _circular(index, revision, budget, known, target)
    if not _family(target):
        return None
    paths, manifests = snapshot.project_files(index, import_links.MANIFESTS, revision.policy.includes)
    names = import_links.module_names(manifests)
    texts = _texts(index, known, target, names, incoming=found.kind == "importers")
    if texts is None:
        return None
    edges = _edges(index, known, texts, names, paths)
    if found.kind == "importers":
        rows = _importers(edges, target, texts, names)
        note = f"arquivos do escopo que importam ou usam {_shown(target)}: {len(rows)}"
        return _compose(revision, budget, rows, texts, note if rows else f"nenhum arquivo do escopo importa {_shown(target)}", ROLES[0])
    chosen = sorted({to for source, to in edges if source == target})
    lines = {number for number, _ in _references(target, texts[target])}
    for path in chosen:
        if not edges[target, path]:
            lines.update(_evidence(target, texts[target], path, texts.get(path, ""), _words(path, names))[:1])
    more = f" e mais {len(chosen) - _NAMED}" if len(chosen) > _NAMED else ""
    note = f"arquivos do escopo que {_shown(target)} importa ou usa: {', '.join(map(_shown, chosen[:_NAMED]))}{more}" if chosen else (
        f"{_shown(target)} não importa outro arquivo do escopo")
    return _compose(revision, budget, [(target, sorted(lines))], texts, note, ROLES[1])


def both(repo, scope, data_dir, name) -> dict:
    """The two directions of one file, for the screen: {path, importers: [(path, lines)], imports: [path]}."""
    name = name.replace("\\", "/")
    root = snapshot.repository_root(repo)
    policy = policy_for(data_dir, root)
    if not policy.includes(snapshot._scope(scope)):
        raise ValueError("O escopo solicitado está fora da política deste repositório.")
    index = snapshot.inventory(repo, scope, permits=policy.includes)
    known = readable(index)
    found = [path for path in _candidates(known, name) if _family(path)]
    if len(found) > 1:
        shown = ", ".join(map(_shown, found[:_CYCLES])) + (f" e mais {len(found) - _CYCLES}" if len(found) > _CYCLES else "")
        raise ValueError(f"Mais de um arquivo corresponde a {_shown(name)}: {shown}. Informe o caminho a partir da raiz.")
    if not found:
        raise ValueError(f"Nenhum arquivo de código do escopo corresponde a {_shown(name)}. Informe o caminho a partir da raiz, como src/loja.py.")
    target = found[0]
    paths, manifests = snapshot.project_files(index, import_links.MANIFESTS, policy.includes)
    names, result = import_links.module_names(manifests), {"path": target}
    for kind in ("importers", "imports"):
        if kind == "imports" and target.endswith("/"):
            result[kind] = []
            continue
        texts = _texts(index, known, target, names, incoming=kind == "importers")
        if texts is None:
            raise ValueError("A leitura do escopo passou do tempo limite. Escolha uma pasta menor com /escopo.")
        edges = _edges(index, known, texts, names, paths)
        if kind == "importers":
            result[kind] = _importers(edges, target, texts, names)
        else:
            result[kind] = sorted({to for source, to in edges if source == target and to != target})
    return result


def _importers(edges, target, texts, names):
    folder = f"{PurePosixPath(target).parent}/" if target.endswith(".go") and not target.endswith("_test.go") else target
    sources = {source for source, to in edges if to in {target, folder} and source != target}
    rows = []
    for path in sorted(sources, key=lambda path: (review_order.is_test(path), path)):
        lines = edges.get((path, target)) or _evidence(path, texts[path], target, texts.get(target, ""), _words(target, names))
        rows.append((path, lines))
    return rows


def _script_lines(edges, *, loading=False):
    """Keep the lines of each resolved import. The basename alone can refer to several different modules."""
    def record(source, target, number, deferred):
        if loading and deferred:
            return
        lines = edges.setdefault((source, target), [])
        if len(lines) < _MOST_LINES and number not in lines:
            lines.append(number)
    return record


def _circular(index, revision, budget, known, target):
    """The imports that close each cycle. A scope without cycles gets only the note that says so."""
    scripts = {}
    found, deferred, groups, read = project_graph.cycles(index, revision.policy.includes, on_script=_script_lines(scripts, loading=True))
    if target:
        found = [item for item in found if target in item["path"]]
    chosen = found[:_CYCLES]
    paths = dict.fromkeys(path for item in chosen for path in item["path"])
    try:
        texts = {path: snapshot.text_of(contents)[0] or "" for path, contents in
                 snapshot.scan(index, {path: known[path] for path in paths}, time.monotonic() + _SECONDS)}
    except (ValueError, OSError):
        return None
    lines = {path: set() for path in paths}
    for item in chosen:
        for source, to in zip(item["path"], [*item["path"][1:], item["path"][0]]):
            evidence = scripts.get((source, to)) or _evidence(source, texts[source], to, texts[to], {_title(to)})
            lines[source].update(evidence[:2])
    where = f" que passam por {_shown(target)}" if target else ""
    notes = [f"ciclos de imports{where} nos {read} arquivos lidos do escopo: {len(found) or 'nenhum'}"]
    notes += [f"ciclo: {' -> '.join(map(_shown, (*item['path'], item['path'][0])))}" for item in chosen]
    if deferred:
        notes.append(f"ciclos só por causa de imports dentro de funções ou só de tipos: {deferred}")
    if groups:
        notes.append(f"arquivos que se referem uns aos outros em linguagens que permitem isso: {groups['files']} em {groups['count']} grupos")
    return _compose(revision, budget, [(path, sorted(numbers)) for path, numbers in lines.items()], texts, "\n".join(notes), ROLES[2])


def _references(path, source):
    """[(line, what it imports)] of the literal imports."""
    if path.casefold().endswith(".rb"):
        return [(number, operand) for number, _, operand, _ in import_links.ruby_operands(source)]
    return name_imports.references(path, source) or []


def _shown(path):
    return envelope.escape(display_path(path))


def _target(known, name):
    """The file or the Go folder that a name means, or None when none or many have it."""
    found = _candidates(known, name)
    return found[0] if len(found) == 1 else None


def file_called(known, name):
    """Whether a name without a path is the one of a single file, as `auth` of `auth.py`, and not of the folder of its package."""
    found = [path for path in _candidates(known, name) if _family(path)] if not name.endswith(("/", "\\")) else ()
    return len(found) == 1 and not found[0].endswith("/") and PurePosixPath(found[0]).stem == name


def _candidates(known, name):
    folder, name = name.endswith("/"), name.strip("/").removeprefix("./")
    exact = [path for path in known if path == name] or [path for path in known if f"/{path}".endswith("/" + name)] or (
        [path for path in known if f"/{path}".casefold().endswith("/" + name.casefold())] if PurePosixPath(name).suffix else [])
    if not exact and "/" not in name:
        exact = [path for path in known if name in {_title(path), PurePosixPath(path).stem} and PurePosixPath(path).suffix.casefold() in {".py", *import_links.SUFFIXES}]
        exact = [path for path in exact if not review_order.is_test(path)] or exact
    folders = {f"{PurePosixPath(path).parent}/" for path in known if path.endswith(".go")}
    packages = [folder for folder in folders if f"/{folder}".endswith(f"/{name}/")]
    if len(packages) == 1 and (folder or not exact or all(path.startswith(packages[0]) for path in exact)):
        return packages
    return exact


def _title(path):
    """The word that names a file in an import. An import of Go names the folder."""
    file = PurePosixPath(path)
    if path.endswith((".go", "/")):
        return file.parent.name if path.endswith(".go") else file.name
    return file.parent.name if file.stem in {"__init__", "index", "mod"} and file.parent.name else file.stem


def _words(target, names):
    """The words that name a target in an import."""
    file = PurePosixPath(target)
    if target.endswith((".go", "/")):
        folder = "/".join(file.parts) if target.endswith("/") else str(file.parent)
        roots = [module for module, root in names["go.mod"].items() if (root or ".") == (folder or ".")]
        return {_title(target)} - {""} | {part for module in roots for part in module.split("/")[-2:] if not re.fullmatch(r"v\d+", part)}
    if target.endswith(".rs") and file.stem in {"lib", "main"}:
        folder = file.parent.parent if file.parent.name == "src" else file.parent
        return {"crate", folder.name.replace("-", "_")} - {""}
    if target.endswith((".d.ts", ".d.mts", ".d.cts")):
        return {file.stem.removesuffix(".d")}  # A reference to ./price.js can resolve to price.d.ts.
    return {_title(target)}


def _texts(index, known, target, names, *, incoming):
    """{path: text} of the target and of the files that can link to it, or that it can link to. None without time to read them."""
    own, family = {}, _family(target)
    try:
        if target in known:
            own = {path: snapshot.text_of(contents)[0] for path, contents in snapshot.scan(index, {target: known[target]}, time.monotonic() + _SECONDS)}
            if own.get(target) is None:
                return None
        file, entries, used = PurePosixPath(target), {}, 0
        for path, entry in sorted(known.items(), key=lambda item: (review_order.is_test(item[0]), item[0])):
            if path != target and _family(path) == family and (used := used + entry.size) <= _MOST_BYTES:
                entries[path] = entry
        # `./`, `super` and the like name these files by their place, so any file can link to them.
        anywhere = file.stem in {"index", "index.d", "mod", "lib", "main", "__init__"} or target in {"./"} or target.endswith(".go") and str(file.parent) == "."
        words = [name.encode("utf-8") for name in _words(target, names) | _types(target, own.get(target, ""))]
        said = set() if incoming else {word.casefold().encode("utf-8") for word in re.findall(r"[^\W_]+", own[target])}
        found = {}
        for path, contents in snapshot.scan(index, entries, time.monotonic() + _SECONDS):
            if incoming:
                near = anywhere or any(word in contents for word in words)
            else:
                stem = _title(path).casefold().encode("utf-8")
                near = any(part in said for part in re.findall(rb"[^\W_]+", stem)) or any(name.lower() in said for name in _DECLARED.findall(contents))
            if near and (text := snapshot.text_of(contents)[0]) is not None:
                found[path] = text
    except (ValueError, OSError):
        return None
    return {**own, **found}


def _family(path):
    """The files that can link to each other."""
    suffix = ".go" if path.endswith("/") else PurePosixPath(path).suffix.casefold()
    for family in (SCRIPT_SUFFIXES, C_SUFFIXES, {".java", ".kt", ".kts"}):
        if suffix in family:
            return min(family)
    return suffix if suffix in {".py", *import_links.SUFFIXES} else ""


def _types(path, source):
    """The names that link to this file without an import."""
    suffix = PurePosixPath(path).suffix.casefold()
    rows = _masked(suffix, source) or () if suffix in {".go", ".rb", *import_links.TYPED} else ()
    if suffix == ".go":
        return import_links._go_names(rows)[0]
    if suffix == ".rb":
        return {match[2] for row in rows if (match := import_links._RUBY_TYPE.match(row)) and match[2].casefold() == PurePosixPath(path).stem.replace("_", "")}
    return {name for _, name in import_links._declarations(suffix, rows)[0]}


def _edges(index, known, texts, names, paths):
    """Map each link to its script lines, or None for languages whose evidence comes from names."""
    python = [path for path in known if path.casefold().endswith(".py")]
    edges = {(edge["source"], edge["target"]): None for edge in architecture.analyze_imports(python, {
        path: text for path, text in texts.items() if path.casefold().endswith(".py")}, index.scope)["edges"]} if python else {}
    others = {path: texts.get(path, "") for path in known if PurePosixPath(path).suffix.casefold() in import_links.SUFFIXES}
    if any(path in texts for path in others):
        links = import_links.link(others, names, paths, on_script=_script_lines(edges))
        for edge in links.edges:
            edges.setdefault(edge, None)
    return edges


def _folder_of(path, module, target):
    """Whether an operand without a name, as `../..`, is the folder of the target, which is its `index`."""
    return not module.strip("./") and PurePosixPath(target).stem == "index" and (
        posixpath.normpath(posixpath.join(posixpath.dirname(path), module)) == (posixpath.dirname(target) or "."))


def _evidence(path, source, target, declared, words):
    """The lines of a file that import the target or, in the languages where a name is enough, that use one of its types."""
    lines, title = physical_lines(source), re.compile(rf"(?<![A-Za-z0-9])(?:{'|'.join(map(re.escape, sorted(words)))})(?![A-Za-z0-9])")
    found = [number for number, module in _references(path, source) if number <= len(lines) and (
        title.search(module) or title.search(lines[number - 1]) or _folder_of(path, module, target))]
    if not found:
        names = _types(target, declared) or words
        used = re.compile(rf"(?<![\w$])(?:{'|'.join(map(re.escape, sorted(names, key=len, reverse=True)))})(?![\w$])")
        rows = _masked(PurePosixPath(path).suffix.casefold(), source) or lines
        found = [number for number, row in enumerate(rows[:len(lines)], 1) if used.search(row)]
    return list(dict.fromkeys(found))[:_MOST_LINES]


class _Link(NamedTuple):
    path: str
    numbers: tuple[int, ...]
    block: str


def _compose(revision, budget, rows, texts, note, role):
    """Inspect each file before selecting any of its lines, even for a small window."""
    notes = note.splitlines()
    if scope := chat_context.partial_scope(revision.scope):
        notes.append(scope)
    links, withheld = [], 0
    for path, numbers in rows:
        if privacy_flags({path: texts[path]}):
            withheld += 1
            continue
        lines = physical_lines(texts[path])
        block = chat_context._numbered_source(role, {"path": path, "lines": [(n, lines[n - 1]) for n in numbers]}) if numbers else ""
        if block or role != ROLES[1]:
            links.append(_Link(path, tuple(numbers), block))
    if withheld:
        notes.append(f"arquivos com possível segredo fora das fontes: {withheld}")
    return _fit_links(revision, budget, tuple(notes), links)


def _select_links(links, room):
    """Pay for whole blocks and a single legend, including any escape explanation."""
    selected, omitted, legend = [], [], 0
    for link in links:
        cost = 1 + len(link.block.encode("utf-8"))
        if link.block and cost <= room:
            # A dependency summary always precedes the first block.
            header = 1 + len(envelope.legend("\n" + link.block).encode("utf-8"))
            price = cost + max(0, header - legend)
            if price <= room:
                room -= price
                legend = max(legend, header)
                selected.append(link)
                continue
        omitted.append(_shown(link.path))
    return selected, omitted, room


_MISSING = "ligações sem a linha nas fontes: "


def _omissions(names, count, room):
    """Show only names that fit together with the count of all remaining links."""
    used = len(_MISSING.encode("utf-8"))
    visible = 0
    for number, name in enumerate(names, 1):
        used += len(name.encode("utf-8")) + (2 if number > 1 else 0)
        if used > min(room, 2_000):
            break
        more = f" e mais {count - number}" if number < count else ""
        if used + len(more) <= room:
            visible = number
    if visible:
        more = f" e mais {count - visible}" if visible < count else ""
        return _MISSING + ", ".join(names[:visible]) + more, names[:visible]
    notice = _MISSING + str(count)
    return (notice if len(notice.encode("utf-8")) <= room else ""), ()


def _fit_links(revision, budget, notes, links, named=(), anonymous=0):
    room = budget - len("\n".join(notes).encode("utf-8"))
    selected, omitted, remaining = _select_links(links, room)
    total = len(links) + len(named) + anonymous
    missing = total - len(selected)
    labels = notes
    if missing:
        # Only reserve room for a count if we actually have omissions.
        if selected and remaining < 1 + len((_MISSING + str(missing)).encode("utf-8")):
            reserve = 1 + len((_MISSING + str(total)).encode("utf-8"))
            selected, omitted, remaining = _select_links(links, room - reserve)
            remaining += reserve
            missing = total - len(selected)
        notice, named = _omissions((*omitted, *named), missing, remaining - 1)
        if notice:
            labels = (*notes, notice)

    def fit(limit):
        # Retain just the confirmed blocks and visible names. Unnamed paths stay anonymous.
        candidate = _fit_links(revision, limit, notes, selected, named, missing - len(named))
        return candidate if candidate.size_bytes <= limit else None

    by_path = tuple((link.path, link.numbers) for link in selected)
    body = "\n".join((*labels, *(link.block for link in selected)))
    return SourceContext(revision, tuple(link.path for link in selected), body, by_path[0][1] if len(by_path) == 1 else (),
                         lines_by_path=by_path, notes=labels, fit_factory=fit)
