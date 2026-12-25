"""Sources for a question about using the project: "como eu rodo os testes?", "quais variáveis de ambiente ele usa?".

The words of such a question are in any test or script, so a search by words sent files that do not answer it. The answer
is in the README, in the build files and in the lines that read the environment. A data file such as `package.json`
only goes when a question names it, so a note says which ones talk about the subject.
"""
from __future__ import annotations

import time
from pathlib import PurePosixPath
from typing import NamedTuple

from . import lazy_re as re
from . import chat_context, envelope, external_imports, file_overview, project_context, question_focus, review_order, snapshot, word_context, word_ranking
from .name_definitions import readable
from .partial_sources import _attach_citations
from .privacy import display_path, privacy_flags
from .question_usage import _folded
from .slicing import physical_lines
from .source_layout import _masked

DATA_NOTE = "arquivos de dados sobre isso, que só vão quando a pergunta cita o nome"
OTHER_NOTE = "arquivos sobre isso que não entram nas fontes"
ENV_NOTE = "variáveis de ambiente lidas no código"
_ENTRY_NOTE = "arquivos que iniciam o programa"
_TESTS_NOTE = "pastas com testes"
_ENV_ROLE = "leitura do ambiente"
_SECONDS = 4.0
_MOST_BYTES = 32 * 1024 * 1024
_README_SHARE = 0.5
_LONG_LINE, _NEAR = 400, 2
_MOST_NAMED, _MOST_DATA, _MOST_FILES, _MOST_LINES = 60, 10, 6, 6

# What each subject is called in a question and in the headings of a README, without accents.
_TOPICS = {name: re.compile(rf"\b(?:{words})\b") for name, words in {
    "env": r"variave(?:l|is) (?:de |do )?ambiente|vars? de ambiente|environment(?:al)? variables?|env(?:ironment)?[ -]vars?|envs|variables? de entorno|entorno",
    "test": r"test(?:e|es|ar|o|s|ing|ed|am|amos|a)?|prueba\w*|probar|pruebo|unit tests?|coverage|cobertura",
    "build": r"compil\w*|build(?:ing|s|ar|o)?|constru(?:ir|o|cao)|empacot\w*|binario|binary|gerar (?:o )?(?:pacote|executavel)",
    "install": r"versao (?:\w+ ){0,3}d[eoa] (?:python|node(?:\.?js)?|java|go|ruby|php|rust|dotnet|\.net|git|npm)|(?:python|node(?:\.?js)?|java|go|ruby|php|rust|\.net) versions?|instal\w*|setup|set up|setting up|requirements?|requisitos?|pre ?-?requisit\w*|prerequisites?|baix(?:ar|o)|download\w*|getting started|primeiros passos|quick ?start",
    "deploy": r"deploy\w*|implant\w*|publicar|publico|publish\w*|releas(?:e|es|ing)|hospedar|producao|production|desplegar",
    "deps": r"dependenc(?:ia|ias|y|ies)|bibliotecas|libraries|librerias|libs|third[ -]party|frameworks?|pacotes externos",
    "config": r"configur\w*|config|settings?|opcoes|options|ajustes|parametros|porta|port|puerto",
    "run": r"rod(?:ar|o|a|e|amos)|execut(?:ar|o|a|e|amos|ing|e)|inici(?:ar|o|a|e|amos)|arranc\w*|ejecut\w*|run(?:ning|s)?|start(?:ing|s)?|launch\w*|serve|sub(?:ir|o|a)|levant\w*|"
           r"usar|uso|usage|using|use|utilizar|utilizo|quick ?start|getting started|primeiros passos|demo",
}.items()}
_ASKS = re.compile(r"^\W*(?:(?:e|and|mas|but|ok|oi|ola|hi|then|entao)\b\W*)?(?:(?:em|in|on|com|with|de|from|a|por)\s+)?(?:como|how|qua(?:l|is)|which|what|onde|where|o que|que|cual(?:es)?|preciso|i need|existe\w*|tem|ha|are there|is there|does|"
                   r"(?:me )?(?:mostre|mostra|explique|explica|diga|liste|lista)|(?:show|tell|list|explain)(?: me)?|quero|i want|cade)\b")
# `o que faz run?` and `explique o método run` are about the code with that name.
_MEANING = re.compile(r"\b(?:o )?que (?:ele |ela |eles |elas )?(?:faz(?:em)?|hacen?)\b|\bo que\b[^.?!]{0,60}\bfaz(?:em)?\b|\bwhat (?:does|do)\b[^.?!]{0,60}\bdo\b")
# The other words that such a question may have. Any more of them is a subject of its own: `como eu testo o carrinho?`.
_OTHERS = frozenset("""comando comandos command commands local localmente locally maquina machine computador computer windows linux mac macos terminal servidor server servidores desenvolvimento
    development dev producao production ambiente ambientes environment variavel variaveis variable variables variables vars env envs entorno unitario unitarios unidade unit integracao integration
    integrados e2e ponta sozinho unico unica single only apenas versao version antes before depois after primeiro passo passos step steps preciso precisa need needs necessario necessaria necessarios
    necessarias required obrigatorias obrigatorios lidas lidos lida lido read aceita aceitas aceitos accepts accept suporta supports support disponiveis disponivel available externas externos
    externa externo external party third terceiros eu ele ela eles elas they them ligar executavel executable pacote pacotes package packages manual console linha cobertura coverage todas todos all
    which where what how mostre mostra show explique explica explain diga tell cade donde cual cuales pra lista listar listed liste list correto correta certa jeito maneira forma way ways seria would docker compose container definir definidas definidos set sets setar passar pass defaults default padrao versao minima minimo minimum suportada suportadas supported exigida exigido uso recommended recomendada python node nodejs java ruby php rust dotnet npm""".split())
_FIRM = re.compile(r"\b(?:os|the|all|todos os|estos|los|seus|its|those|meus)\s+(?:\w+\s+)?(?:testes|tests|pruebas)\b|\b(?:o|the|este|esse|this|deste|do|el|meu|my|no|a|esta|essa)\s+(?:projeto|project|proyecto|servidor|server|"
                   r"aplicacao|aplicativo|app|application|sistema|system|programa|program|build|site|api)\b")
# `como o servidor inicia?` asks what the code does. `como eu inicio o servidor?` and `como o projeto roda?` ask how to use it.
_BY_ITSELF = re.compile(r"\bcomo (?:o|a|os|as|el|la|los|las) ((?:\w+ ){1,3}?)(?:inicia|rod[ae]|execut[ae]|sobe|arranca|ejecuta)m?\b|"
                        r"\bhow (?:does|do|is|are) (?:the|an?) ((?:\w+ ){1,3}?)(?:start|run|launch|serve)(?:s|ed)?\b")
_FENCE = re.compile(r" {0,3}(```+|~~~+)")
_HEADING = re.compile(r" {0,3}(#{1,6})[ \t]+(\S.*)")
_NAMED_FILES = {
    "test": re.compile(r"(?i)(?:^|/)(?:(?:run|start)?[-_]?(?:all[-_]?)?tests?(?:[-_]?(?:all|runner|suite))?\.(?:sh|ps1|bat|cmd|py|rb|js|pl)|noxfile\.py|conftest\.py|(?:jest|vitest|karma|playwright|cypress|ava|mocha)\.(?:config|conf|setup)\.\w+)$"),
    "build": re.compile(r"(?i)(?:^|/)(?:build|make|compile|package|bundle)(?:[-_]\w+)?\.(?:sh|ps1|bat|cmd|py|rb|js|mjs|ts|xml|zig|sbt|gradle|gradle\.kts|rs)$|(?:^|/)(?:setup\.py|package\.swift|(?:webpack|vite|rollup|esbuild|tsup|next|nuxt|babel)\.config\.\w+|gulpfile\.\w+)$"),
    "install": re.compile(r"(?i)(?:^|/)(?:install|setup|bootstrap)(?:[-_]\w+)?\.(?:sh|ps1|bat|cmd|py|rb)$"),
    "deploy": re.compile(r"(?i)(?:^|/)(?:deploy|release|publish)(?:[-_]\w+)?\.(?:sh|ps1|bat|cmd|py|rb|js|ts)$|(?:^|/)(?:docker|container)file$"),
    "config": re.compile(r"(?i)(?:^|/)(?:app|application|server|base|global|default)?[-_.]?(?:config|configs|configuration|settings|options|defaults|constants|env|environment)\.(?!gradle)\w+$"),
    "run": re.compile(r"(?i)(?:^|/)(?:run|start|serve|dev)(?:[-_]\w+)?\.(?:sh|ps1|bat|cmd|py|rb|js)$|(?:^|/)manage\.py$"),
}
_BUILD_FILE = re.compile(r"(?i)(?:^|/)(?:gnu|bsd)?makefile$|(?:^|/)(?:cmakelists\.txt|rakefile|justfile|(?:docker|container)file|build\.gradle(?:\.kts)?)$")
_BUILD_TOPICS = frozenset({"test", "build", "install", "deploy", "run"})
_MANIFESTS = r"package\.json|pyproject\.toml|setup\.cfg|cargo\.toml|go\.mod|pom\.xml|composer\.json|pipfile|[\w.-]+\.csproj|requirements[\w.-]*\.txt|gradle/libs\.versions\.toml|directory\.packages\.props|pubspec\.yaml"
_DATA = {name: re.compile(rf"(?i)(?:^|/)(?:{names})$") for name, names in {
    "test": rf"{_MANIFESTS}|tox\.ini|pytest\.ini|phpunit\.xml(?:\.dist)?|(?:jest|vitest)\.config\.json|taskfile\.ya?ml|docker-compose[\w.-]*\.ya?ml|compose\.ya?ml",
    "build": rf"{_MANIFESTS}|taskfile\.ya?ml|tsconfig\.json|cmakepresets\.json|docker-compose\.ya?ml", "install": rf"{_MANIFESTS}|docker-compose\.ya?ml|compose\.ya?ml", "deps": _MANIFESTS,
    "run": rf"{_MANIFESTS}|taskfile\.ya?ml|docker-compose[\w.-]*\.ya?ml|compose\.ya?ml", "deploy": r"docker-compose[\w.-]*\.ya?ml|compose\.ya?ml|fly\.toml|vercel\.json|netlify\.toml|serverless\.ya?ml|app\.ya?ml|render\.ya?ml",
    "config": r"(?:app|application|config|configuration|settings|default|server)[\w-]*\.(?:ya?ml|toml|json|properties|ini|cfg|xml)|appsettings[\w.-]*\.json", "env": r"docker-compose[\w.-]*\.ya?ml|compose\.ya?ml",
}.items()}
_NAME = rb"[ \t]*[\"'`]?([A-Za-z_][A-Za-z0-9_]*)?"
_ENV = re.compile(
    rb"(?:\benviron(?:\.(?:get|setdefault|pop)[ \t]*\(|[ \t]*\[)|\b(?:secure_)?getenv[ \t]*\(|\bprocess\.env(?:\?)?(?:\.|\[)|\bimport\.meta\.env\.|\b(?:Deno|Bun)\.env\.(?:get[ \t]*\()?|(?<![\w$.])ENV(?:\.fetch[ \t]*\(|\[)|"
    rb"\bGetEnvironmentVariable[ \t]*\(|\benv::var(?:_os)?[ \t]*\(|\b(?:option_)?env![ \t]*\(|\bos\.(?:Getenv|LookupEnv)[ \t]*\(|\$_ENV\[|(?<![\w$.>:])env[ \t]*\((?=[ \t]*[\"'])|\benvironment\[(?=\")|"
    rb"(?m:^[ \t]*ENV[ \t]+))" + _NAME)
_LITERAL = re.compile(rb"(?:[\"'`]|\.|ENV[ \t]+)([A-Za-z_][A-Za-z0-9_]*)$")
_MAIN = re.compile(rb"(?m)^(?:if[ \t]+__name__[ \t]*==[ \t]*[\"']__main__[\"']|func[ \t]+main[ \t]*\(|(?:pub[ \t]+)?(?:async[ \t]+)?fn[ \t]+main[ \t]*\(|(?:int|void)[ \t]+(?:\w+[ \t]+)?main[ \t]*\(|"
                   rb"(?:suspend[ \t]+)?fun[ \t]+main[ \t]*\(|@main\b)|\bstatic[ \t]+(?:async[ \t]+)?(?:void|int|Task(?:<int>)?)[ \t]+[Mm]ain[ \t]*\(|\bcreateRoot[ \t]*\(|\bapp\.listen[ \t]*\(|\bWebApplication\.CreateBuilder\b")


class _Section(NamedTuple):
    heading: tuple[int, ...]  # the line of its heading, after the ones above it
    lines: tuple[int, ...]
    near: tuple[int, ...]  # the ones that speak about the subject
    titled: bool  # whether the heading does
    score: int


class _Asked(NamedTuple):
    topics: tuple[str, ...]
    subject: frozenset[str]  # `banco`, `dados` in `como configurar o banco de dados?`


def _parsed(question):
    folded = _folded(question)
    if not _ASKS.match(folded) or _MEANING.search(folded) or project_context._PART.search(question):
        return None
    if set(re.findall(r"\w+", folded)) & project_context._REVIEW:
        return None  # `tem erro na configuração?` needs the code
    found = [name for name, words in _TOPICS.items() if words.search(folded)]
    if found == ["run"] and (alone := _BY_ITSELF.search(folded)) and not {*(alone[1] or alone[2]).split()} & {*project_context._PROJECT, "app"}:
        return None
    if "env" in found:
        found = ["env"]
    elif len(found) > 1 and "run" in found and found != ["install", "run"]:
        found.remove("run")  # `como eu rodo os testes?`
    if "config" in found and len(found) > 1:
        found.remove("config")  # `como configurar o build?`
    left = question_focus.focus_terms(question) - project_context._FILLERS - project_context._GENERAL - _OTHERS
    if "install" in found and re.search(r"\bdocker\b", folded):
        return None  # `como instalar o docker?` is not about this project
    return _Asked(tuple(found), frozenset(word for word in left if not any(words.fullmatch(word) for words in _TOPICS.values()))) if found else None


def asked(question):
    """The subjects of a question about using the project, or None when it is about something else or has a subject of its own."""
    found = _parsed(question)
    return found.topics if found and not found.subject else None


def asked_firmly(question):
    """The subjects, when the question names the project or its tests. `e como eu testo?` goes on with the code of the conversation."""
    topics = asked(question)
    return topics if topics and ({"env", "install", "deploy", "deps"} & {*topics} or _FIRM.search(_folded(question))) else None


def select(index, revision, budget, question):
    """What tells how to use the project, or None when nothing in the scope does."""
    if (found := _parsed(question)) is None:
        return None
    if found.subject:
        return _with_a_subject(index, revision, budget, question, found)
    topics, known = found.topics, readable(index)
    own = review_order._own_names(list(known))
    try:
        notes, blocks, rows = [], [], []
        paths, _ = snapshot.project_files(index, frozenset(), revision.policy.includes)
        texts = _scanned(index, known, topics, own)
        if "env" in topics or "config" in topics:
            found = _environment(texts, budget // (2 if "env" in topics else 4), own)
            notes, blocks, rows = notes + found[0], blocks + found[1], rows + found[2]
        if "deps" in topics and (outside := external_imports.find(index, known, revision.policy.includes)):
            notes += outside.notes
            found = _blocks(outside.lines, outside.texts, "import de fora do projeto", budget // 3)
            blocks, rows = blocks + found[0], rows + found[1]
        if "test" in topics and (folders := _test_folders(known)):
            notes.append(f"{_TESTS_NOTE}: {folders}")
        entries = [path for path, contents in texts.items() if _MAIN.search(contents)] if "run" in topics else []
        entries = [path for path in entries if review_order._group(path, own) in {0, 2}] or [path for path in entries if review_order._group(path, own) == 1]
        if entries := sorted(entries, key=lambda path: (review_order._group(path, own), path.count("/"), path)):
            notes.append(f"{_ENTRY_NOTE}: {_some(entries, _MOST_DATA)}")
        inside = [path for path in paths if revision.scope in {".", ""} or path.startswith(revision.scope + "/")]
        notes += _data_notes(inside, topics, own, revision.policy.includes)
        note = "\n".join(notes)
        used = len(note.encode("utf-8")) + sum(len(block.encode("utf-8")) + 1 for block in blocks)
        if readme := _readme(revision, topics, None, int((budget - used) * _README_SHARE)):
            block = chat_context._numbered_source("documento do projeto", {"path": readme[0], "lines": readme[1]})
            blocks, rows, used = [block, *blocks], [(readme[0], tuple(number for number, _ in readme[1])), *rows], used + len(block.encode("utf-8")) + 1
        if project_context.small(index, budget - used):
            blocks, rows = [block for block in blocks if block.startswith("@@ README.md ")], [row for row in rows if row[0] == "README.md"]
            used, files = len(note.encode("utf-8")) + sum(len(block.encode("utf-8")) + 1 for block in blocks), _whole(index)
        else:
            files = _files(index, known, topics, entries, {path for path, _ in rows}, own)
        body = "\n".join(blocks)
        while files:
            context = file_overview.select(revision, files, budget - used - 2, f"{question} {' '.join(topics)}")
            result = context and _attach_citations(context, note, body, tuple(rows))
            if result and result.size_bytes <= budget:
                return result
            files.popitem()
    except (ValueError, OSError):
        return None
    if not blocks or "run" in topics:
        # Nothing tells it: the project in general says more than files with the same words.
        room = budget - len(note.encode("utf-8")) - 1
        overview = known and project_context.overview(index, revision, room, question, first=readme and [number for number, _ in readme[1]] or ())
        if overview or not blocks:
            return _attach_citations(overview or None, note, "", ())
    return chat_context.SourceContext(revision, tuple(path for path, _ in rows), "\n".join(filter(None, [note, body])), rows[0][1] if len(rows) == 1 else (),
                                      lines_by_path=tuple(rows), notes=tuple(notes), fit_factory=lambda limit: select(index, revision, limit, question))


def _with_a_subject(index, revision, budget, question, found):
    """The part of the README about the subject with the code that has its words, or None when no heading names it."""
    readme = _readme(revision, (), word_ranking.Matcher(" ".join(sorted(found.subject))), budget // 3)
    if readme is None:
        return None
    try:
        paths, _ = snapshot.project_files(index, frozenset(), revision.policy.includes)
    except (ValueError, OSError):
        return None
    note = "\n".join(_data_notes(paths, found.topics, frozenset(), revision.policy.includes))
    block = chat_context._numbered_source("documento do projeto", {"path": readme[0], "lines": readme[1]})
    context = word_context.select(index, revision, budget - len(f"{note}{block}".encode("utf-8")) - 2, question)
    if context is None or word_context.nothing_found(context):
        return None
    return _attach_citations(context, note, block, ((readme[0], tuple(number for number, _ in readme[1])),))


def _data_notes(paths, topics, own, permits):
    named = sorted((path for path in paths if any(topic in _DATA and _DATA[topic].search(path) for topic in topics) and _named(path, permits) and not _aside(path, own)),
                   key=lambda path: (path.count("/"), path))
    sendable = [path for path in named if _citable(path)]
    return [f"{title}: {_some(names, _MOST_DATA)}" for title, names in ((DATA_NOTE, sendable), (OTHER_NOTE, [path for path in named if path not in sendable])) if names]


def _aside(path, own):
    """Examples, tests and third parties have build files of their own."""
    return bool((review_order._folders(path) - own) & (review_order._ASIDE | review_order._TESTS))


def _scanned(index, known, topics, own):
    """{path: contents} of the code that may start the program or read the environment."""
    if not {"env", "config", "run"} & {*topics}:
        return {}
    pattern, found, entries, used = _ENV if {"env", "config"} & {*topics} else _MAIN, {}, {}, 0
    written = (b"env", b"ENV", b"Env") if pattern is _ENV else (b"main", b"Main", b"createRoot", b"listen", b"WebApplication")
    for path in sorted(known, key=lambda path: (review_order._group(path, own), path)):
        if (used := used + known[path].size) > _MOST_BYTES:
            break
        entries[path] = known[path]
    for path, contents in snapshot.scan(index, entries, time.monotonic() + _SECONDS):
        # Looking for the word first takes a tenth of the time: most files do not have it.
        if any(word in contents for word in written) and pattern.search(contents):
            found[path] = contents
    return found


def _whole(index):
    texts = snapshot.read_inventory(index, list(index.entries)).files
    return {path: text for path, text in sorted(texts.items(), key=lambda item: (review_order._group(item[0]), item[0])) if text.strip() and not privacy_flags({path: text})}


def _blocks(lines, texts, role, limit):
    """([block], [(path, lines)]) of the lines that fit. A file with a possible secret stays out."""
    blocks, rows = [], []
    for path, numbers in lines.items():
        source = physical_lines(texts[path])
        if privacy_flags({path: texts[path]}):
            continue
        block = chat_context._numbered_source(role, {"path": path, "lines": [(number, source[number - 1]) for number in numbers if number <= len(source)]})
        if (limit := limit - len(block.encode("utf-8")) - 1) < 0:
            break
        blocks.append(block)
        rows.append((path, tuple(numbers)))
    return blocks, rows


def _environment(texts, limit, names_of_the_project):
    """([note], [blocks], [rows]) with the lines that read the environment. The tests only count when nothing else reads it."""
    code = {path: contents for path, contents in texts.items() if review_order._group(path, names_of_the_project) in {0, 2} and not _aside(path, names_of_the_project)} or texts
    names, lines, held, withheld = {}, {}, {}, []
    for path in sorted(code, key=lambda path: (path.count("/") > 4, path)):
        text = snapshot.text_of(code[path])[0]
        if text is None:
            continue
        # A name in a comment, a text or a pattern reads nothing.
        masked, numbers, reads = _masked(PurePosixPath(path).suffix.casefold(), text), [], []
        for number, line in enumerate(physical_lines(text), 1):
            matches = list(_ENV.finditer(line.encode("utf-8"))) if len(line) <= _LONG_LINE else []
            if matches := [match for match in matches if _is_code(masked, number, line, match)]:
                numbers.append(number)
                reads += [literal[1].decode("ascii") for match in matches if (literal := _LITERAL.search(match[0]))]
        if not numbers:
            continue
        if privacy_flags({path: text}):
            withheld.append(f"{path}:{numbers[0]}")
            continue
        for name in reads:
            names.setdefault(name, path)
        lines[path], held[path] = numbers[:_MOST_LINES], text
    blocks, rows = _blocks(lines, held, _ENV_ROLE, limit)
    notes = [f"{ENV_NOTE} ({len(names)}): {_some(sorted(names), _MOST_NAMED)}"] if names else []
    if withheld:
        notes.append(f"leituras do ambiente em arquivos com possível segredo, fora das fontes: {_some(withheld, _MOST_DATA)}")
    return notes, blocks, rows


def _is_code(masked, number, line, match):
    if masked is None:
        return not line.lstrip().startswith(("#", "//", "*", "--"))
    start = len(line.encode("utf-8")[:match.start()].decode("utf-8", "ignore"))
    word = re.match(r"\W*\w+", line[start:])
    return number <= len(masked) and masked[number - 1][start:start + len(word[0])] == word[0]


def _test_folders(known):
    held = {}
    for path in known:
        if review_order.is_test(path) and not review_order._folders(path) & review_order._ASIDE:
            folder = path.split("/")[:-1]
            deep = next((position for position, part in enumerate(folder) if re.search(r"(?i)test|spec", part)), len(folder) - 1)
            name = "/".join(folder[:deep + 1]) or "."
            held[name] = held.get(name, 0) + 1
    largest = sorted(held, key=lambda name: (-held[name], name))
    return ", ".join(f"{_shown(name)} ({held[name]})" for name in largest[:_MOST_DATA]) + (f" e mais {len(held) - _MOST_DATA}" if len(held) > _MOST_DATA else "")


def _files(index, known, topics, entries, sent, own):
    """{path: text} of the build files, the scripts and the entry points that answer, the ones nearest the root first."""
    def rank(path):
        return (not any(topic in _NAMED_FILES and _NAMED_FILES[topic].search(path) for topic in topics), path.count("/"), known[path].size, path)

    near = [path for path in known if path.count("/") <= 3 and (not _aside(path, own) or path.count("/") == 1 and "test" in topics)]
    chosen = sorted((path for path in near if any(topic in _NAMED_FILES and _NAMED_FILES[topic].search(path) for topic in topics)), key=rank)[:_MOST_FILES]
    if _BUILD_TOPICS & {*topics}:
        build = sorted((path for path in near if _BUILD_FILE.search(path) and (topics != ("test",) or not _NAMED_FILES["deploy"].search(path))), key=lambda path: (path.count("/"), path))
        chosen = list(dict.fromkeys([path for path in build if "/" not in path] + chosen + build[:2]))
    chosen = list(dict.fromkeys(chosen + entries[:2]))
    files = {}
    texts = snapshot.read_inventory(index, [path for path in chosen if path in index.entries]).files
    for path in chosen:
        text = texts.get(path) if path in index.entries else snapshot.oversized_text(index, path, snapshot.MAX_EXCERPT_FILE_BYTES)[0]
        if path not in sent and text is not None and text.strip() and not privacy_flags({path: text}):
            files[path] = text
    return dict(list(files.items())[:_MOST_FILES])


def _readme(revision, topics, subject, limit):
    """(path, [(number, line)]) with the parts of the README about the subjects, the closest ones first."""
    path = "README.md"
    if revision.scope not in {".", ""} or not revision.policy.includes(path):
        return None
    try:
        index = snapshot.inventory_document(revision.location, path, permits=revision.policy.includes)
        source = snapshot.read_inventory(index, [path]).files.get(path) if index.commit == revision.commit and path in index.entries else None
    except (ValueError, OSError):
        return None
    if source is None or privacy_flags({path: source}):
        return None
    lines, chosen, used = physical_lines(source), set(), 0
    prices = [len(line.encode("utf-8")) + 7 if line.strip() and len(line) <= _LONG_LINE else 0 for line in lines]
    for section in sorted(_sections(lines, topics, subject), key=lambda section: (-section.score, section.lines[0])):
        rows = section.lines
        if section.near and (not section.titled or sum(prices[number - 1] for number in rows) > limit - used):
            # A long part, or one about something else, that says a little about the subject.
            distance = {number: min(abs(number - place) for place in section.near) for number in rows}
            rows = [number for number in sorted(rows, key=lambda number: (distance[number], number)) if section.titled or distance[number] <= _NEAR]
        for number in (*section.heading, *rows):
            price = prices[number - 1]
            if number not in chosen and price:
                if used + price > limit:
                    break
                used += price
                chosen.add(number)
    return (path, [(number, lines[number - 1]) for number in sorted(chosen)]) if chosen else None


def _sections(lines, topics, subject):
    """The parts of a document under a heading about the subjects, or with a command for them."""
    found, above, fence, start = [], [], None, []
    parts = [((), start)]
    for number, line in enumerate(lines, 1):
        if mark := _FENCE.match(line):
            fence = (None if mark[1].startswith(fence) else fence) if fence else mark[1]
        heading = None if fence or mark else _HEADING.match(line)
        if heading:
            level = len(heading[1])
            above = [(held, place) for held, place in above if held < level] + [(level, number)]
            start = []
            parts.append((tuple(place for _, place in above), start))
        else:
            start.append(number)
    for above, numbers in parts:
        titles = [_folded(lines[number - 1]) for number in above]
        folded = {number: _folded(lines[number - 1]) for number in numbers if len(lines[number - 1]) <= _LONG_LINE}
        said = [topic for topic in topics if _TOPICS[topic].search(titles[-1] if titles else "")]
        parent = [topic for topic in topics if any(_TOPICS[topic].search(title) for title in titles[:-1])]
        near = tuple(number for number, text in folded.items() if any(topic in _COMMANDS and _COMMANDS[topic].search(text) or _TOPICS[topic].search(text) for topic in topics))
        commands = sum(any(_COMMANDS[topic].search(text) for text in folded.values()) for topic in topics if topic in _COMMANDS)
        if subject and titles and subject.count(titles[-1].encode("utf-8")):
            said = ["subject"]
        score = 6 * len(said) + 3 * len(parent) + 5 * commands + min(4, len(near))
        if score >= 3 and any(lines[number - 1].strip() for number in numbers):
            found.append(_Section(above, tuple(numbers), near, bool(said or parent), score))
    return found


_COMMANDS = {name: re.compile(pattern) for name, pattern in {
    "test": r"\b(?:pytest|tox|nox|unittest|(?:npm|yarn|pnpm|bun|go|cargo|make|rake|mix|swift|dotnet|composer|mvn|mvnw|gradle|gradlew|php artisan|manage\.py)(?: run)?(?: \S+)? \.?\w*:?test|phpunit|rspec|jest|vitest|ctest|runtest)\b",
    "build": r"\b(?:cmake|make(?: all| build)?$|(?:npm|yarn|pnpm|bun)(?: run)? build|go build|cargo build|swift build|dotnet (?:build|publish)|mvnw? (?:\S+ )?package|gradlew? (?:\S+ )?(?:build|assemble)|docker build|python -m build|tsc)\b",
    "install": r"\b(?:pip3? install|pipx? |uv (?:add|sync|pip)|poetry (?:add|install)|(?:npm|pnpm|bun) (?:i|install|add|ci)|yarn(?: add)?|go (?:get|install)|cargo (?:add|install)|gem install|bundle (?:add|install)|composer require|"
               r"dotnet add|install-package|apt(?:-get)? install|brew install|docker pull|git clone|<dependency>|implementation\W)",
    "run": r"\b(?:docker(?:-| )compose up|docker run|(?:npm|yarn|pnpm|bun)(?: run)? (?:start|dev|serve)|go run|cargo run|dotnet run|flask run|uvicorn|gunicorn|rails s\w*|python3? \S+|node \S+|spring-boot:run|bootrun|php artisan serve|java -jar)",
    "env": r"\bexport [a-z_]\w*=|(?<![\w-])[a-z]+_[a-z_]+=", "config": r"\b(?:localhost|127\.0\.0\.1|0\.0\.0\.0):\d+", "deploy": r"\b(?:docker (?:build|push|run)|docker(?:-| )compose|kubectl|helm|terraform|fly deploy|vercel|heroku)\b",
}.items()}


def _named(path, permits):
    """Whether a note can write this path: nothing that the policy leaves out, hidden or with the name of a secret."""
    return snapshot.exclusion(path, b"100644", permits) in {"", "extension"} and path.count("/") <= 4


def _citable(path):
    return snapshot._cited_data_path(path, path.split("/"), path)


def _some(names, most):
    more = f" e mais {len(names) - most}" if len(names) > most else ""
    return ", ".join(map(_shown, names[:most])) + more


def _shown(path):
    return envelope.escape(display_path(path))
