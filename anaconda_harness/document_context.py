"""Sources for a question about a document that it names: "resuma o README", "o que docs/uso.md diz sobre cache?".

The same documents that `/ler` opens: `README.md` and the `.md` files under `docs`. No other question sends one whole.
"""
from __future__ import annotations


from . import lazy_re as re
from . import chat_context, envelope, howto_context, path_spelling, snapshot, word_ranking
from .chat_context import SourceContext, _refuse_secrets
from .privacy import display_path
from .question_target import _question_target
from .slicing import physical_lines

ROLE = "documento citado"
_MOST = 3
_NAMED = re.compile(r"(?i)(?<![\w/\\.-])(?:\.[\\/])?((?:docs[\\/](?:[\w-][\w.-]*[\\/])*)?[\w-][\w.-]*\.md)\b|(?<![\w/\\.-])(readme)(?![\w/\\(]|\.\w)")

# `como escrever um bom README?` is about none in particular.
_ANY = re.compile(r"(?i)\b(?:uma?|an|bom|boa|good|qualquer|any|(?:escrever|escrevo|criar|crio|write|writing|create|creating)(?:[ \t]+\w+){0,3})[ \t]+$")


def asked(question):
    """The documents that a question names, as it writes them, or None."""
    found = ["README.md" if match[2] or match[1].casefold() == "readme.md" else match[1].replace("\\", "/") for match in _NAMED.finditer(question)
             if not (match[2] and _ANY.search(question, max(0, match.start() - 80), match.start()))]
    return tuple(dict.fromkeys(found))[:_MOST] or None


def paths(revision, question):
    """The ones that this commit has and that may be read."""
    return [path for path in _committed(revision, question) if snapshot.is_document_path(path) and revision.policy.includes(path)]


def _committed(revision, question):
    if revision.scope not in {".", ""}:
        return []
    found = dict.fromkeys(path_spelling.spelled(revision.root, name) for name in asked(question) or ())
    return [path for path in found if snapshot.head_kind(revision.root, path) == "blob"]


def select(revision, budget, question):
    """The lines of the documents, or None when the question names none or also names code."""
    if asked(question) is None or any(_question_target(question)):
        return None
    if not (chosen := paths(revision, question)):
        if refused := _committed(revision, question):
            raise ValueError(f"{envelope.escape(display_path(refused[0]))} não entra nas fontes: de documentos, só vão README.md e os arquivos .md de docs que a política permite. "
                             "Cole na pergunta o trecho que pode ser enviado.")
        return None
    texts = {}
    for path in chosen:
        index = snapshot.inventory_document(revision.location, path, permits=revision.policy.includes)
        if index.commit != revision.commit:
            raise ValueError("O commit mudou durante a preparação. Repita a pergunta.")
        text = (snapshot.read_inventory(index, [path]).files.get(path) if path in index.entries
                else snapshot.oversized_text(index, path, snapshot.MAX_EXCERPT_FILE_BYTES)[0] if path in index.oversized else None)
        if text is None:
            return None
        texts[path] = text
    _refuse_secrets(texts)
    blocks, rows, notes, left = [], [], [], budget - 200 * len(texts)
    for position, (path, text) in enumerate(texts.items()):
        lines = physical_lines(text)
        numbers = _fitting(lines, _NAMED.sub(" ", question), left // (len(texts) - position))
        if not numbers:
            return None
        whole = sum(bool(line.strip()) for line in lines)
        if len(numbers) < whole:
            notes.append(f"arquivo maior que o orçamento, {len(numbers)} de {whole} linhas nas fontes: {envelope.escape(display_path(path))}")
        block = chat_context._numbered_source(ROLE, {"path": path, "lines": [(number, lines[number - 1]) for number in numbers]})
        left -= len(block.encode("utf-8")) + 1
        blocks.append(block)
        rows.append((path, tuple(numbers)))
    context = SourceContext(revision, tuple(path for path, _ in rows), "\n".join([*notes, *blocks]), rows[0][1] if len(rows) == 1 else (), lines_by_path=tuple(rows),
                            notes=tuple(notes), fit_factory=lambda limit: select(revision, limit, question))
    return context if context.size_bytes <= budget else None


def _fitting(lines, question, limit):
    """All the lines or, when they do not fit, the parts that the question is about and then the beginning."""
    # Each line has its number, and a mark takes the place of a blank line.
    prices = {number: len(line.encode("utf-8")) + 7 + 4 * (not "".join(lines[number:number + 1]).strip()) for number, line in enumerate(lines, 1) if line.strip()}
    if sum(prices.values()) <= limit:
        return sorted(prices)
    matcher, first = word_ranking.Matcher(question), []
    if matcher:
        for section in sorted(howto_context._sections(lines, (), matcher), key=lambda section: (-section.score, section.lines[0])):
            first += [*section.heading, *section.lines]
    chosen = set()
    for number in dict.fromkeys([*first, *prices]):
        if number in prices and number not in chosen:
            if (limit := limit - prices[number]) < 0:
                break
            chosen.add(number)
    return sorted(chosen)
