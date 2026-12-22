"""Render prompt previews, confirmed source rows, chat answers and cache usage."""
from __future__ import annotations

import re
from typing import TYPE_CHECKING

from . import theme
from .conversation import MAX_PAIRS, SourceContext
from .display import kilobytes, readable, safe_text as _safe
from .provider_usage import TOTAL_INPUT, token_counts
from .review import DESTINATIONS
from .theme import Field, Item, Line, Note, Spans, Title, emit

from .terminal_reports import _program
from .terminal_views import _count, _path_label, _rich, _working

if TYPE_CHECKING:
    from .terminal import Session

_CITATION = re.compile(r"(?<![\w/.-])((?:[\w.-]+/)*[\w.-]+\.\w+:\d+)")
_FENCE = "```"


def _answer_line(text: str) -> Spans:
    """One prose line of an answer, ``caminho:linha`` in accent (the text is escaped when rendered)."""
    parts = [("accent" if index % 2 else "", piece) for index, piece in enumerate(_CITATION.split(text)) if piece]
    return Spans((("", "  "), *parts), hang=2)


def _ranges(numbers) -> str:
    """``1–2, 4–9`` for 1, 2, 4, 5, 6, 7, 8, 9 (``-`` without Unicode)."""
    dash = "–" if theme.mode().unicode else "-"
    groups: list[list[int]] = []
    for number in sorted(set(numbers)):
        if groups and number == groups[-1][-1] + 1:
            groups[-1].append(number)
        else:
            groups.append([number])
    return ", ".join(str(group[0]) if len(group) == 1 else f"{group[0]}{dash}{group[-1]}" for group in groups)


def _answer_blocks(result: dict, provider: str, model: str) -> list:
    """Rich answer: header, prose with citations in accent, code blocks indented, then sources and next step."""
    m = theme.mode()
    rule, dot = theme.glyph("rule", m) * 2, theme.glyph("dot", m)
    provider = result.get("provider") or provider
    blocks: list = [Line(""), Spans((("muted", rule + " "), ("title", "Resposta"),
                                     ("muted", f" {dot} {DESTINATIONS.get(provider, provider)} {dot} "
                                               f"{result.get('model') or model}")), hang=3)]
    code, cited = False, None
    for line in readable(result["answer"]).split("\n"):
        if line.strip().startswith(_FENCE):
            code = not code
            blocks.append(Line("  " + line.strip(), "muted"))
        elif code:
            blocks.append(Line("      " + line, hard=True))
        else:
            cited = cited or next(iter(_CITATION.findall(line)), None)
            blocks.append(_answer_line(line))
    selected = result.get("selected") or []
    if selected:
        footer = f"Fontes: {_count(len(selected), 'arquivo', 'arquivos')}"
        if isinstance(result.get("prompt_bytes"), int):
            footer += f" {dot} {kilobytes(result['prompt_bytes'])}"
        if result.get("commit"):
            footer += f" {dot} commit {result['commit'][:12]}"
        blocks.append(Line("  " + footer, "muted"))
    following = f"/ler {cited} para conferir a citação, " if cited else ""
    blocks.append(Line(f"  Próximo: {following}outra pergunta ou /limpar para recomeçar.", "muted"))
    return blocks


def preview_prompt(session: Session, question: str, *, include_tokens: bool = False) -> None:
    method = None

    def count(text):
        # Only load the optional tokenizer once the fitted prompt passes local checks.
        nonlocal method
        from .experiment_tokens import token_counter

        counter, method = token_counter()
        return counter(text)

    with _working("Preparando prévia local"):
        preview = session.chat.preview(question, session.chat_settings(), session.chat_source(),
                                       count_tokens=count if include_tokens else None)
    required = preview.prompt_bytes - preview.source_bytes - preview.history_bytes
    blocks = [
        Title("Prévia local do prompt"),
        Field("Total", f"{preview.prompt_bytes} de {session.budget} bytes UTF-8"),
        Field("Instruções e pergunta", f"{required} bytes UTF-8"),
        Field("Fontes Git", f"{preview.source_bytes} bytes UTF-8"),
        Field("Histórico", f"{preview.history_bytes} bytes UTF-8 · "
              f"{preview.turns} de {len(session.chat.history)} turnos"),
    ]
    if preview.prompt_tokens is not None:
        label = "Tokens (estimativa)" if method == "bytes/4" else "Tokens locais"
        blocks.append(Field(label, f"{preview.prompt_tokens} · {method}"))
    if preview.commit:
        blocks.append(Field("Commit", preview.commit))
        for path, lines in preview.lines_by_path:
            where = "arquivo inteiro" if lines is None else "linhas " + _ranges(lines)
            blocks.append(Item(f"{_path_label(path)} ({where})"))
    if preview.turns:
        blocks.append(Line("Use /limpar manter 0 para retirar os turnos anteriores.", "muted"))
    emit(*blocks, Note("Nada foi enviado.", "info"))


def show_sources(session: Session, context: SourceContext) -> None:
    """Rich confirmation of the Git sources a conversation will use (same facts as the plain text)."""
    revision = context.revision
    blocks = [_program(session.blue), Field("Repositório", _path_label(revision.root)),
              Field("Commit", _safe(revision.commit)), Field("Escopo", _path_label(revision.scope)),
              Title("Fontes", note=str(len(context.paths)), level=2)]
    blocks += [Item(_path_label(path) + (" (referência)" if path in context.reference_paths else ""))
               for path in context.paths]
    excerpts = [(path, lines) for path, lines in context.lines_by_path if lines is not None]
    for path, lines in excerpts:
        where = f" em {_path_label(path)}" if len(excerpts) > 1 else ""
        blocks.append(Field(f"Linhas da fatia{where}", _ranges(lines), indent="  "))
    blocks.insert(4, Field("Tamanho", f"{kilobytes(context.size_bytes)} de {kilobytes(session.budget)}"))
    for path, lines in context.restorable:
        blocks.append(Note(f"Imports omitidos por estarem nas dependências, enviados se uma dependência sair, "
                           f"em {_path_label(path)}: " + ", ".join(map(str, lines)), "info"))
    if context.may_reduce:
        subset = "parte destas linhas" if excerpts else (
            "alguns destes arquivos" if len(context.paths) > 1 else "parte do arquivo")
        blocks.append(Note(f"O limite de tamanho pode reduzir o envio a {subset}.", "warn"))
    blocks.append(Line("Vale para as próximas perguntas desta conversa; /contexto off para parar.", "muted"))
    emit(*blocks)


def _history_usage(session: Session):
    yield "Turnos em memória", f"{len(session.chat.history)}/{MAX_PAIRS}"
    if session.chat.last_history_window is not None:
        sent, available = session.chat.last_history_window
        yield "Turnos anteriores no último prompt respondido", f"{sent} de {available}"


def _lookup_usage(session):
    cache = session.lookup_cache
    files = _count(len(cache.blobs.files), "arquivo", "arquivos")
    reads = _count(cache.blobs.hits, "leitura evitada", "leituras evitadas")
    searches = _count(cache.search_hits, "reutilização", "reutilizações")
    return f"{files}, {cache.blobs.size_bytes} bytes UTF-8, {reads}, {searches} da análise de busca"


def show_cache(session: Session):
    if _rich():
        emit(*_cache_blocks(session))
        return
    context_bytes = session.chat.context.size_bytes if session.chat.context else 0
    history_bytes = sum(len(text.encode("utf-8")) for pair in session.chat.history for text in pair)
    print(f"Limite local do prompt: {session.budget} bytes UTF-8")
    print(f"Contexto Git em memória: {context_bytes} bytes UTF-8")
    base_context = getattr(session.chat.context, "base_context", None)
    if base_context is not None:
        base_bytes = base_context.size_bytes
        print(f"Recorte-base Git em memória: {base_bytes} bytes UTF-8 (separado do contexto máximo preparado)")
    print(f"Texto do histórico em memória: {history_bytes} bytes UTF-8")
    for label, value in _history_usage(session):
        print(f"{label}: {value}")
    print(f"Contextos Git preparados: {session.chat.builds} · Reutilizações: {session.chat.hits}")
    print(f"Entradas no cache de AST da sessão: {len(session.ast_cache.entries)}/{session.ast_cache.capacity}")
    if session.lookup_cache.partition is not None:
        print(f"Cache de leitura e busca: {_lookup_usage(session)}")
    if session.last_ast_usage:
        print(f"ASTs na última análise local: preparadas {session.last_ast_usage['ast_parses']} · "
              f"reutilizadas {session.last_ast_usage['ast_cache_hits']}")
    size = session.chat.last_prompt_bytes
    latest = f"{size} bytes UTF-8" if size is not None else "não informado"
    print(f"Último prompt: {latest}")
    elapsed = session.chat.last_elapsed_ms
    print(f"Duração local em ms na última resposta: {elapsed if elapsed is not None else 'não informado'}")
    usage = {key: value for key, value in (session.chat.last_usage or {}).items() if type(value) is int and value >= 0}
    provider = session.chat.last_provider or session.provider
    claude = provider == "claude-code"
    input_label = "Tokens de entrada sem cache" if claude else "Tokens de entrada"
    for keys, label in ((("input_tokens",), input_label),
                        (("output_tokens",), "Tokens de saída"),
                        (("cached_input_tokens",), "Tokens lidos do cache"),
                        (("cache_creation_input_tokens", "cache_write_input_tokens"), "Tokens gravados no cache")):
        value = next((usage[key] for key in keys if key in usage), "não informado")
        print(f"{label} na última resposta: {value}")
    if claude:
        source = session.chat.last_usage_source
        total = token_counts(usage, provider)[TOTAL_INPUT] if source == "result" else None
        value = total if total is not None else "não informado"
        print(f"Tokens de entrada total na última resposta: {value}")
        if source == "assistant_message":
            print("Uso parcial informado pela mensagem do assistente.")
    elif provider == "codex" and "input_tokens" in usage:
        print("A entrada do Codex já inclui as leituras do cache.")


def _cache_blocks(session: Session) -> list:
    """Rich /cache: the same numbers as the plain report, as fields under two headings."""
    def value(item, unit=""):
        return Field(*item, tone="muted") if item[1] == "não informado" else Field(item[0], f"{item[1]}{unit}")

    utf8 = " bytes UTF-8"
    blocks = [Title("Cache da sessão"), Field("Limite do prompt", f"{session.budget}{utf8}"),
              Field("Contexto Git", f"{session.chat.context.size_bytes if session.chat.context else 0}{utf8}")]
    base_context = getattr(session.chat.context, "base_context", None)
    if base_context is not None:
        blocks.append(Field("Recorte-base Git", f"{base_context.size_bytes}{utf8} (fora do contexto máximo)"))
    history_bytes = sum(len(text.encode("utf-8")) for pair in session.chat.history for text in pair)
    blocks.append(Field("Histórico", f"{history_bytes}{utf8}"))
    blocks.extend(Field(label, value) for label, value in _history_usage(session))
    blocks += [Field("Contextos preparados", session.chat.builds),
               Field("Reutilizações", session.chat.hits),
               Field("Cache de AST", f"{len(session.ast_cache.entries)}/{session.ast_cache.capacity} entradas")]
    if session.lookup_cache.partition is not None:
        blocks.append(Field("Cache de leitura e busca", _lookup_usage(session)))
    if session.last_ast_usage:
        blocks.append(Field("ASTs na última análise", f"preparadas {session.last_ast_usage['ast_parses']} · "
                                                     f"reutilizadas {session.last_ast_usage['ast_cache_hits']}"))
    blocks.append(Title("Última resposta", level=2))
    size, elapsed = session.chat.last_prompt_bytes, session.chat.last_elapsed_ms
    blocks += [value(("Prompt", "não informado" if size is None else size), utf8),
               value(("Duração local", "não informado" if elapsed is None else elapsed), " ms")]
    usage = {key: value_ for key, value_ in (session.chat.last_usage or {}).items()
             if type(value_) is int and value_ >= 0}
    provider = session.chat.last_provider or session.provider
    claude = provider == "claude-code"
    blocks.append(Title("Tokens da última resposta", level=2))
    for keys, label in ((("input_tokens",), "Entrada sem cache" if claude else "Entrada"),
                        (("output_tokens",), "Saída"), (("cached_input_tokens",), "Lidos do cache"),
                        (("cache_creation_input_tokens", "cache_write_input_tokens"), "Gravados no cache")):
        blocks.append(value((label, next((usage[key] for key in keys if key in usage), "não informado"))))
    if claude:
        source = session.chat.last_usage_source
        total = token_counts(usage, provider)[TOTAL_INPUT] if source == "result" else None
        blocks.append(value(("Entrada total", "não informado" if total is None else total)))
        if source == "assistant_message":
            blocks.append(Note("Uso parcial informado pela mensagem do assistente.", "info"))
    elif provider == "codex" and "input_tokens" in usage:
        blocks.append(Note("A entrada do Codex já inclui as leituras do cache.", "info"))
    return blocks
