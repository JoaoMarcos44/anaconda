"""Questions about the project as a whole: "o que este projeto faz?", "tem algum bug?".

They name no code, so the search by words had nothing to go on and sent whatever was small. An overview carries the
README, the folders with their languages and the outline of the entry points and of the files that the others import the
most. A question about bugs or risks carries the code that a review would read first.
"""
from __future__ import annotations

import math
import time
from collections import Counter
from pathlib import PurePosixPath

from . import lazy_re as re
from . import chat_context, envelope, file_overview, import_links, question_focus, review_order, snapshot
from .languages import language_for
from .name_definitions import readable, understood
from .partial_sources import _attach_citations
from .privacy import privacy_flags
from .scope_lookup import MAX_EXCERPT_FILE_BYTES
from .slicing import physical_lines

_SECONDS = 4.0
_MOST_BYTES = 24 * 1024 * 1024
_README_SHARE = 0.3
_KEY_FILES = 6
_FEW = 4
_FOLDERS = 24
_MAX_LINE = 400
# Whole words, without accents. A stem would take `controller` for `contar` and `codec` for `code`.
_REVIEW = frozenset("""revise revisa revisar revisao review reviews reviewing analise analisa analisar analyze analyse analysis analiza analizar auditoria audite audita auditar audit
    bug bugs buggy erro erros error errors errores problema problemas problem problems issue issues falha falhas falla fallas failure failures defeito defeitos defect defects
    vulneravel vulneraveis vulnerabilidade vulnerabilidades vulnerable vulnerability vulnerabilities vulnerabilidad vulnerabilidades seguranca seguro segura inseguro insegura
    seguridad security secure insecure safe unsafe risco riscos risk risks risky riesgo riesgos melhorar melhoria melhorias melhorado melhorada melhore improve improved improvement
    improvements mejorar mejoras mejora refatorar refatoracao refactor refactoring refactorizar qualidade quality calidad perigo perigoso perigosos danger dangerous peligro smell
    smells corrigir corrija corrige correcao correcoes fix fixes fraqueza fraquezas weakness weaknesses weak ataque ataques attack attacks hackear explorar exploit exploits
    sicherheit fehler schwachstellen securite failles erreurs problemes sicurezza rischi errori""".split())
_GENERAL = frozenset("""projeto projetos project projects proyecto proyectos progetto projekt projet repositorio repositorios repository repositories repo repos codigo code codebase base
    sistema system aplicacao aplicativo application app aplicacion software programa program biblioteca library libreria ferramenta tool herramienta produto product
    funciona funcionam funcionamento works work working explique explica explicar explicame explain explains descreva descreve describe description descricao resuma resumo resumir
    summarize summary resumen visao vision geral general overview arquitetura architecture arquitectura estrutura estruturado estruturada structure structured estructura
    organizado organizada organizacao organiza organized organization organizacion modulo modulos module modules parte partes part parts pasta pastas folder folders diretorio
    diretorios directory directories carpeta carpetas principal principais main importante importantes important key objetivo objetivos purpose proposito goal serve sirve about
    conte conta contar tell fale fala falar mostre mostra show rapido rapida quick quickly breve brief detalhes detalhe detail details componente componentes component components
    camada camadas layer layers tecnologia tecnologias technology technologies tecnologia stack linguagem linguagens language languages lenguaje feito feita built escrito escrita written
    usado usada usados usadas usa used uses rodar roda rodo executar executa run running instalar instala instalo instalacao install installed installation compilar build iniciar inicio
    inicia start started comecar comeco comeca begin configurar configuracao setup deploy usar use usage using entender entendo understand entenda ajuda ajude help inteiro inteira whole
    entire tudo existe existem exist exists find finds achar ache encontre encontrar encontra procure procurar look looking ver veja olhe olhada see novo nova new leitura guia guide
    documentacao documentation document fluxo flow entrada entry point points ponto pontos""".split())
_PROJECT = frozenset("""projeto project proyecto progetto projekt projet repositorio repository repo codebase sistema system aplicacao aplicativo application aplicacion
    software programa program biblioteca library""".split())
# General words that are a subject of their own when the question is about a problem: `por que o build falha?`.
_TOPICS = frozenset("""build compilar deploy setup install installed installation instalar instala instalo instalacao configurar configuracao start stack
    entry entrada documentation documentacao documento document""".split())
_QUESTION_WORD = re.compile(r"\w{3,}")
# `por que run falha?` and `a função error` name one thing, although the word is a general one.
_PART = re.compile(r"(?i)\bpor[ \t]+qu[eê][ \t]+(?:[oa][ \t]+)?(\w+)(?=[ \t]+(?:falha|quebra|trava|demora|retorna|n[aã]o)\b)|"
                   r"\b(?:fun[cç][aã]o|m[eé]todo|function|method|funci[oó]n)[ \t]+(\w+)|\bthe[ \t]+(\w+)(?=[ \t]+(?:function|method)\b)")
_WHOLE = _PROJECT | frozenset("codigo code tudo everything principal principais important importante importantes key".split())
_FILLERS = frozenset("""este esta estes estas deste desta destes destas desse dessa neste nesta nesse nessa aquele aquela isso voce voces quero queria gostaria favor
    any anything every some possivel posso poderia pode faz faca fazer make opiniao acha acho bom boa ruim ler lendo primeira primeiro vez agora dizer diz diga lugar coisa coisas certo there here your you has have can
    could would should please opinion think good bad read reading first time now say thing things right its our want need like more give bien aqui alla usted puede
    quiero algo favor mejor cest quoi questo cosa ist das was eigentlich""".split())
_FOLDERS_NOTE = "pastas do escopo com os arquivos de código de cada uma: "
_LARGE_NOTE = "arquivos grandes que ficaram fora desta revisão, e que pedem uma pergunta própria: "
_REVIEW_NOTE = "arquivos do escopo cabe nas fontes, com o código de operações sensíveis primeiro"
_WHOLE_SOURCES = re.compile(rf"(?m)^(?:({_FOLDERS_NOTE})|só uma parte dos \d+ {_REVIEW_NOTE}$)")  # a line of code has its number before it
_NOT_MODULES = frozenset(b"from import use using mod require require_relative include export static public const class type pub crate self super".split())
_ENTRY = re.compile(r"(?i)^(?:__main__|main|app|application|index|cli|server|program|startup|console|lib|mod|core|api|run|manage|urls|routes?|router)$")
_IMPORT = re.compile(rb"(?m)^[ \t]*(?:pub[ \t]+)?(?:from|import|use|using|mod|require\w*|include\w*|autoload|#[ \t]*include|export)\b[^\n]{0,200}|\brequire\([^\n)]{0,120}\)")
_WORD = re.compile(rb"[A-Za-z_]\w{2,}")


def kind(question):
    """`review` for bugs, risks and improvements, `overview` for the project in general, None when it is about something else.

    A problem of one part, as in `por que o build falha?`, is about that part: the files that write its name answer it.
    """
    terms = question_focus.focus_terms(question) - _FILLERS
    parts = {question_focus._ascii(match[match.lastindex]).lower() for match in _PART.finditer(question)}
    if terms - _REVIEW - _GENERAL or parts & (_GENERAL | _REVIEW) - _WHOLE:
        return None
    # `erro` and `problema` say nothing about which code is asked, so `focus_terms` leaves them out.
    if not terms & _REVIEW and not {question_focus._ascii(word).lower() for word in _QUESTION_WORD.findall(question)} & _REVIEW:
        return "overview"
    return None if terms & _TOPICS else "review"


def subject(text):
    """`overview` or `review` when the sources of a conversation are about the project as a whole, or None.

    The last question does not tell: `por quê?` and `explique melhor` name nothing, and go on with a function as well.
    """
    found = _WHOLE_SOURCES.search(text)
    return found and ("overview" if found[1] else "review")


def changes_subject(question, text):
    """Whether a follow-up leaves the sources of the conversation for the project as a whole, or for the other kind of answer.

    `tem algum bug?` after a function is about that function. After `o que este projeto faz?` it is about the project.
    """
    asked, last = kind(question), subject(text)
    terms = question_focus.focus_terms(question) - _FILLERS
    return bool(terms) and asked not in {None, last} and (last is not None or bool(terms & _PROJECT))


def _signals(index, known, permits):
    """{path: (group, files that import it, project files that it imports, trivial)} of the files read within the limits."""
    deadline, entries, used = time.monotonic() + _SECONDS, {}, 0
    own = review_order._own_names(list(known))
    group = {path: review_order._group(path, own) for path in known}
    for path in sorted(known, key=lambda path: (group[path], path)):
        if (used := used + known[path].size) > _MOST_BYTES:
            break
        entries[path] = known[path]
    words, texts, trivial = {}, {}, {}
    for path, contents in snapshot.scan(index, entries, deadline):
        trivial[path] = review_order._score(path, contents)[0]
        if group[path] >= 3:
            continue  # what the tests import says little about the project
        if PurePosixPath(path).suffix.casefold() in import_links.SUFFIXES:
            texts[path] = snapshot.text_of(contents)[0] or ""
        else:
            words[path] = {word for line in _IMPORT.findall(contents) for word in _WORD.findall(line)} - _NOT_MODULES
    importers, imported = _linked(index, texts, permits)
    # The import lines of the other languages, Python included, name the modules, and the name of a file is one.
    names = Counter(_module_name(path).encode("utf-8") for path in words)
    written = Counter(word for path, found in words.items() for word in found if word != PurePosixPath(path).stem.encode("utf-8"))
    for path, found in words.items():
        importers[path], imported[path] = written[_module_name(path).encode("utf-8")], len(found & names.keys())
    return {path: (group[path], importers[path], imported[path], trivial[path]) for path in trivial}


def _linked(index, texts, permits):
    """(how many files import each one, how many each one imports), from the literal imports and the names of types."""
    if not texts:
        return Counter(), Counter()
    _, manifests = snapshot.project_files(index, import_links.MANIFESTS, permits)
    edges = import_links.link(texts, import_links.module_names(manifests)).edges
    return Counter(target for _, target in edges), Counter(source for source, _ in edges)


def _module_name(path):
    file = PurePosixPath(path)
    return file.parent.name if file.stem in {"__init__", "index", "mod", "lib"} and file.parent.name else file.stem


def key_files(index, known, permits):
    """The entry points and the files that most others import or that join the most of them, the shallow ones first."""
    signals = _signals(index, known, permits)

    def value(path):
        group, importers, imported, trivial = signals[path]
        file = PurePosixPath(path)
        entry = _ENTRY.match(file.stem) is not None or file.stem.casefold() == index.repo.name.casefold()
        links = math.log2(1 + importers) + math.log2(1 + imported)
        return (group, trivial and importers < 2, -(2.5 * entry + links - 0.4 * len(file.parts)), known[path].size, path)

    found = {}
    for path in sorted(signals, key=value):
        if signals[path][0] < 3:
            found.setdefault(_module_name(path), path)  # one of `Assertions.java` and `Assertions.kt`
    return list(found.values())


def _folders(paths):
    """`src (45 C), src/web (12 TypeScript, 3 CSS)`: where the code is, in at most two levels."""
    held = {}
    for path in paths:
        parts = path.split("/")[:-1]
        language = (language_for(path) or "?").partition(" / ")[0]  # `C / C++ / Objective-C header`
        held.setdefault("/".join(parts[:2]) or ".", Counter())[language] += 1
    largest = sorted(held, key=lambda name: (-sum(held[name].values()), name))[:_FOLDERS]
    rows = [f"{envelope.escape(name)} ({', '.join(f'{number} {language}' for language, number in held[name].most_common(2))})" for name in sorted(largest)]
    more = f" e mais {len(held) - len(largest)} pastas" if len(held) > len(largest) else ""
    return f"{_FOLDERS_NOTE}{', '.join(rows)}{more}"


def _readme(revision, limit, first=()):
    """(path, {line: text}) with these lines and the beginning of the README of the project, when the policy allows it."""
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
    rows, used, lines = {}, 0, physical_lines(source)
    for number in dict.fromkeys([*first, *range(1, len(lines) + 1)]):
        line = lines[number - 1]
        text = line.strip()
        if not text or len(line) > _MAX_LINE or re.match(r"(?:\[?!\[|<(?:img|a|p|div|picture|source|br|/)|\[[^\]]+\]:)", text):
            continue  # badges, pictures and link targets
        used += len(line.encode("utf-8")) + 7
        if used > limit:
            break
        rows[number] = line
    return (path, dict(sorted(rows.items()))) if rows else None


def review_files(index, paths):
    """(the files that a review of the project reads first, a note that they are a part of it)."""
    found = (review_order.ordered(index, paths, {}, {}) or [])[:4 * snapshot.MAX_FILES]
    large = [envelope.escape(path) for path in _large_code(index)]
    note = f"\n{_LARGE_NOTE}{', '.join(large[:_KEY_FILES])}" + (f" (+{len(large) - _KEY_FILES})" if len(large) > _KEY_FILES else "") if large else ""
    return found, f"só uma parte dos {len(index.entries)} {_REVIEW_NOTE}{note}" if found else ""


def _large_code(index):
    """The code files that a capture leaves out for their size, the largest first."""
    known = readable(index)
    own = review_order._own_names(list(known))
    return sorted((path for path in known.keys() - index.entries.keys() if understood(path) or path.endswith(".py")), key=lambda path: (review_order._group(path, own), -known[path].size, path))


def review_with_large(index, budget):
    """The files of a review whose main code is in files too large to go whole: these first, then the others, which leave room for them."""
    large = [path for path in _large_code(index) if not review_order.is_test(path)]
    if not large or sum(entry.size for entry in index.entries.values()) > budget // 2:
        return []
    others = [path for path in review_order.ordered(index, list(index.entries), {}, {}) or [] if not review_order.is_test(path)]
    return [*large[:_KEY_FILES], *others][:2 * _KEY_FILES]


def small(index, budget):
    """Whether the ordinary selection says enough: every file goes whole, or there are only a few."""
    return len(index.entries) < _FEW and readable(index).keys() <= index.entries.keys() or not index.size_limits and sum(entry.size for entry in index.entries.values()) <= budget


def overview(index, revision, budget, question, *, first=()):
    """The README, the folders and the outline of the key files, or None when they cannot be read. `first` has lines of the README."""
    known = readable(index)
    paths = list(known)
    try:
        note, readme = _folders(paths), _readme(revision, int(budget * _README_SHARE), first)
        data, rows = "", ()
        if readme:
            data = chat_context._numbered_source("documento do projeto", {"path": readme[0], "lines": sorted(readme[1].items())})
            rows = ((readme[0], tuple(sorted(readme[1]))),)
        files, chosen = {}, key_files(index, known, revision.policy.includes)[:4 * _KEY_FILES]
        if large := [path for path in chosen[:_KEY_FILES] if known[path].size > MAX_EXCERPT_FILE_BYTES]:
            note += f"\narquivos centrais grandes demais para as fontes: {', '.join(map(envelope.escape, large))}"
        room = budget - len(note.encode("utf-8")) - len(data.encode("utf-8")) - 2
        captured = snapshot.read_inventory(index, [path for path in chosen if path in index.entries]).files
        for path in chosen:
            if len(files) == _KEY_FILES:
                break
            text = captured.get(path) if path in index.entries else snapshot.oversized_text(index, path, MAX_EXCERPT_FILE_BYTES)[0]
            if text is not None and not privacy_flags({path: text}):
                files[path] = text
        while files:
            context = file_overview.select(revision, files, room, question)
            result = context and _attach_citations(context, note, data, rows)
            if result and result.size_bytes <= budget:
                return result
            files.popitem()
    except (ValueError, OSError):
        return None
    return None
