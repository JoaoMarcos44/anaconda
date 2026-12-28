"""Render prompt previews, confirmed source rows, chat answers and cache usage."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
from typing import TYPE_CHECKING

from . import answer_ui, chat_history, clipboard, theme
from .commands import COMPACT_WORDS, choice_number, english_name, portuguese_name
from .conversation import MAX_PAIRS, SourceContext
from .display import print_answer, safe_text as _safe
from .i18n import language, tr, word
from .inspection import write_markdown
from .prompt_privacy import check, sensitive
from .provider_usage import TOTAL_INPUT, token_counts
from .snapshot import repository_root
from .review import DESTINATIONS
from .theme import Block, Field, Item, Line, Note, Spans, Title, emit

from .terminal_views import _IDENTITY, _NOT_KEPT, _argument, _count, _path_label, _scope_field, _working
from .worktree import uncommitted

if TYPE_CHECKING:
    from .terminal import Session


def show_once(result: dict, *, withheld: bool) -> None:
    """Show a private or withheld reply without hiding identity or receipt warnings."""
    execution = result.get("provider_execution") or {}
    if execution.get("evaluation_status") == "inconclusive":
        emit(Note(_IDENTITY, "warn"))
    if withheld:
        emit(Note(_NOT_KEPT, "info"))
    else:
        print_answer(result["answer"])
    if reason := execution.get("receipt_error"):
        emit(Note(f"A resposta está completa, mas o recibo dela não foi gravado: {reason}.", "warn"))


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


def _answer_blocks(result: dict, provider: str, model: str, *, first: bool = True) -> list:
    """Rich answer: header, the answer (see ``answer_ui``), then sources and next step."""
    m = theme.mode()
    rule, dot = theme.glyph("rule", m) * 2, theme.glyph("dot", m)
    provider = result.get("provider") or provider
    blocks: list = [Line(""), Spans((("muted", rule + " "), ("title", "Answer"),
                                     ("muted", f" {dot} {DESTINATIONS.get(provider, provider)} {dot} "
                                               f"{result.get('model') or model}")), hang=3)]
    copy_command = portuguese_name("/copiar") if language() == "pt" else english_name("/copiar")
    blocks += answer_ui.answer_blocks(result["answer"], m, copy_command=copy_command)
    cited = answer_ui.citation(result["answer"])
    blocks.append(Line(""))
    selected = result.get("selected") or []
    if selected:
        footer = f"Sources: {_count(len(selected), 'file', 'files')}"
        if isinstance(result.get("prompt_bytes"), int):
            footer += f" {dot} {result['prompt_bytes']:,} UTF-8 bytes"
        if result.get("commit"):
            footer += f" {dot} commit {result['commit'][:12]}"
        blocks.append(Line("  " + footer, "muted"))
    if cited:
        blocks.append(Line(f"  Check the citation with /read {cited}.", "muted"))
    if first:  # the same hint under every answer is noise
        blocks.append(Line("  Ask another question or use /clear to start over.", "muted"))
    return blocks


def _patch_to_copy(session: Session, value: str) -> tuple[str, str, str] | None:
    """(the short ID, the diff, the file) for `/copiar patch [ID] [FILE]` and `/copiar ID [FILE]`, or None for an answer."""
    from . import implementation  # lazy: an ordinary answer does not need the patches
    from .ledger import patch_record, patches
    first, _, rest = value.strip().partition(" ")
    if first.casefold() in {"patch", "diff"}:
        first, _, rest = rest.strip().partition(" ")
        if not re.fullmatch(r"(?:patch_)?[0-9a-f]{8,32}", first):  # the newest one, and a file name or nothing
            newest = patches(session.data_dir, 1)
            if not newest:
                raise ValueError("There is no patch in the local history to copy.")
            first, rest = newest[0]["id"], f"{first} {rest}".strip()
    elif not re.fullmatch(r"patch_[0-9a-f]{32}|[0-9a-f]{8}", first) or session.last_answer and first.isdecimal():
        return None
    record = patch_record(session.data_dir, implementation.resolve_id(session.data_dir, first))
    if not (diff := implementation.recorded_diff(record)):
        raise ValueError("This record does not contain a diff.")
    return implementation.short_id(record["id"]), diff, rest


def _save(text: str, destination: str, *, code: int = 0) -> None:
    target = Path(destination).expanduser()
    if code and not target.parent.exists() and target.parent.absolute().is_relative_to(Path.cwd()):
        target.parent.mkdir(parents=True)  # a new file of the project can start a folder
    try:
        emit(Note(f"Saved: {_path_label(write_markdown(text, Path(destination).expanduser()))}", "ok"))
    except FileExistsError:
        if code and target.suffix.casefold() != ".py":
            raise ValueError(f"O arquivo já existe, e nada foi gravado. Para trocar só a função nele, escreva: aplique o código {code} em {_path_label(destination)}") from None
        raise ValueError("The file already exists. Choose another name. Nothing was saved.") from None


_NO_CLIPBOARD = "The system did not accept the text in the clipboard. Save it to a file: /copy N FILE, or /copy FILE for the whole answer."


def offer_to_apply(session: Session) -> None:
    """Say once in a window that the code of the answer can go to its file."""
    if session.apply_offered or session.one_shot or "```" not in session.last_answer and "~~~" not in session.last_answer:
        return
    from . import apply_answer  # lazy: most answers have no code for a file of the project
    if hint := apply_answer.hint(session):
        session.apply_offered = True
        emit(Line(f"  {hint}", "muted", data=True))


_MOST_TRANSCRIPT = 4 * 1024 * 1024  # characters of one window


@dataclass(frozen=True)
class AnswerSources:
    """The locations sent for this answer. Preparing another question may change the context even if cancelled."""
    revision: tuple[Path, str]
    paths: tuple[str, ...]


def remember(session: Session, question: str, result: dict) -> None:
    """Keep the answer, its destinations and the transcript only in this window."""
    session.clear_answer()
    if result.get("answer_withheld") or sensitive(question) or sensitive(result["answer"]):
        return
    session.last_answer = result["answer"]
    if session.chat.context:
        revision = session.chat.context.revision
        session.answer_sources = AnswerSources((revision.root, revision.commit), tuple(result["selected"]))
    provider = result.get("provider") or session.provider
    about = [DESTINATIONS.get(provider, provider), str(result.get("model") or session.model)]
    if result.get("commit") and result.get("selected"):
        about.append(f"commit {result['commit'][:12]}")
    label = " · ".join(about)
    if sensitive(label):
        return
    session.transcript.append((question, result["answer"], label))
    while len(session.transcript) > 1 and sum(len(part) for turn in session.transcript for part in turn) > _MOST_TRANSCRIPT:
        del session.transcript[0]


def _chat_text(session: Session) -> str:
    """The questions and answers of this window in Markdown."""
    turns = [f"## {number}. {_heading(question)}\n\n{answer.strip()}\n\n*{about}*\n" for number, (question, answer, about) in enumerate(session.transcript, 1)]
    return clipboard.clean("\n".join([f"# {tr('Conversa do ANACONDA')} · {_path_label(session.repo.name)}\n", *turns]))


def _heading(question: str) -> str:
    """A question on one line stays in the title. A longer one, such as a pasted error, goes under it as it was typed."""
    if "\n" not in question.strip() and len(question) <= 200:
        return question.strip()
    fence = "```" if "```" not in question else "~~~~"
    return f"{tr('Pergunta')}\n\n{fence}\n{question.strip()}\n{fence}"


def _copy_chat(session: Session, path: str) -> None:
    if not session.transcript:
        raise ValueError("There is no answer to copy in this session. Ask a question first.")
    for turn in session.transcript:
        for field in turn:
            check(field)
    text = _chat_text(session)
    if destination := _argument(path):
        _save(text, destination)
    elif not clipboard.copy(text):
        raise ValueError("The system did not accept the text in the clipboard. Save it to a file: /copy chat FILE.md.")
    else:
        emit(Note(f"Chat copied to the clipboard: {_count(len(session.transcript), 'question', 'questions')}.", "ok"))


def missing_block(count: int) -> str:
    if not count:
        return "The last answer has no code block. Use /copy to copy the whole answer."
    return f"The last answer has {_count(count, 'code block', 'code blocks')}. Use /copy N with the number above the code."


def copy_answer(session: Session, value: str) -> None:
    """Put the last answer, one code block of it, the whole chat or the diff of a patch in the clipboard or in a new file."""
    what, _, rest = value.strip().partition(" ")
    if what.casefold() in {"conversa", "chat", "conversation"}:
        return _copy_chat(session, rest)
    if patch := _patch_to_copy(session, value):
        short, diff, path = patch
        if destination := _argument(path):
            _save(diff, destination)  # as it is: `git apply` needs every line ending
        elif not clipboard.copy(clipboard.clean(diff)):
            raise ValueError(_NO_CLIPBOARD)
        else:
            emit(Note(f"Patch {short} copied to the clipboard: {_count(diff.rstrip().count(chr(10)) + 1, 'line', 'lines')}.", "ok"))
        return
    if not session.last_answer:
        raise ValueError("There is no answer to copy in this session. Ask a question first.")
    check(session.last_answer)
    blocks = answer_ui.codes(session.last_answer)
    first, _, path = value.strip().partition(" ")
    number = 0
    if first.casefold() in {"codigo", "código", "code"}:
        number = 1 if len(blocks) == 1 else -1
    elif re.fullmatch(r"#?[+-]?\d+", first):
        number = choice_number(first.removeprefix("#"), len(blocks)) or -1
    else:
        path = value
    if number < 0:
        raise ValueError(missing_block(len(blocks)))
    text = clipboard.clean(blocks[number - 1] if number else session.last_answer)
    if destination := _argument(path):
        _save(text, destination, code=number)
        return
    if not clipboard.copy(text):
        raise ValueError(_NO_CLIPBOARD)
    size = _count(text.rstrip("\n").count("\n") + 1, "line", "lines")
    emit(Note(f"Code block {number} copied to the clipboard: {size}." if number else f"Answer copied to the clipboard: {size}.", "ok"))


def compact_chat(session: Session, value: str) -> None:
    words = [COMPACT_WORDS.get(word, word) for word in value.casefold().split()]
    preview = words[:1] == ["preview"]
    if preview:
        words = words[1:]
    keep = 1
    if words:
        if len(words) != 2 or words[0] != "keep" or words[1] not in {str(n) for n in range(MAX_PAIRS + 1)}:
            raise ValueError(f"Use /compact [preview] [keep N] with N from 0 to {MAX_PAIRS}.")
        keep = int(words[1])
    plan = session.chat.compact(keep=keep, preview=preview)
    if not plan.summarized:
        command = "/compact preview" if preview else "/compact"
        hint = f" Try {command} keep 0 to include the latest turn." if keep and plan.kept else ""
        emit(Note("Nothing to compact. The chat is unchanged." + hint, "info"))
        return
    blocks: list[Block] = [
        Title("Preview of local compaction" if preview else "Chat compacted locally"),
        Field("History", f"{plan.before:,} -> {plan.after:,} UTF-8 bytes"),
        Field("Potential savings" if preview else "Saved", f"{plan.before - plan.after:,} bytes"),
        Field("Full turns kept", plan.kept),
        Field("Turns shortened", plan.summarized),
    ]
    if plan.dropped:
        blocks.append(Field("Oldest excerpts dropped", plan.dropped, tone="warn"))
    blocks.append(Line("Excerpts can omit details. Git sources stay unchanged. No data was sent.", "muted"))
    if preview:
        blocks.append(Line(f"Run /compact keep {keep} to apply. The chat is unchanged.", "muted"))
    emit(*blocks)


def preview_prompt(session: Session, question: str, *, include_tokens: bool = False) -> None:
    check(question)  # Check the complete paste before dropping repeated lines, just as Session.ask does.
    question = without_repetition(session, question)
    method = None

    def count(text):
        # Only load the optional tokenizer once the fitted prompt passes local checks.
        nonlocal method
        from .experiment_tokens import token_counter

        counter, method = token_counter()
        return counter(text)

    with _working("Preparing local preview"):
        preview = session.chat.preview(question, session.chat_settings(), session.chat_source(),
                                       count_tokens=count if include_tokens else None)
    required = preview.prompt_bytes - preview.source_bytes - preview.history_bytes
    blocks: list[Block] = [
        Title("Local prompt preview"),
        Field("Total", f"{preview.prompt_bytes} of {session.budget} UTF-8 bytes"),
        Field("Instructions and question", f"{required} UTF-8 bytes"),
        Field("Git sources", f"{preview.source_bytes} UTF-8 bytes"),
        Field("Chat history", f"{preview.history_bytes} UTF-8 bytes · "
              f"{preview.turns} of {len(session.chat.history)} full turn{'s' if len(session.chat.history) != 1 else ''}"),
    ]
    if session.chat.excerpts:
        blocks.append(Field("Earlier excerpts included", f"{preview.excerpts}/{len(session.chat.excerpts)}"))
    if preview.prompt_tokens is not None:
        label = "Token estimate" if method == "bytes/4" else "Local token count"
        blocks.append(Field(label, f"{preview.prompt_tokens} · {method}"))
    if preview.commit:
        blocks.append(Field("Commit", preview.commit))
        for path, lines in preview.lines_by_path:
            where = "whole file" if lines is None else "lines " + _ranges(lines)
            blocks.append(Item(f"{_path_label(path)} ({where})"))
        blocks += _source_notes(preview.notes)
        blocks += uncommitted_note(repository_root(session.repo), preview.commit, [path for path, _ in preview.lines_by_path])
    if preview.turns or preview.excerpts:
        blocks.append(Line("Use /clear keep 0 to remove previous turns and excerpts while keeping Git context.", "muted"))
    emit(*blocks, Note("No data was sent.", "info"))


_MAX_RANGES = 8
_MOST_NAMED = 6  # of a list in a note
_LISTED = 5


def without_repetition(session: Session, text: str) -> str:
    """The text, or its start, its end and each kind of error when it is a long pasted error, so that the code also fits."""
    budget = session.chat_settings().budget
    if len(text.encode("utf-8")) <= budget // 2:
        return text
    from . import error_text
    shorter, left_out = error_text.shortened(text, budget // 4, lambda count: tr(f"[… {_count(count, 'line', 'lines')} left out …]"))
    if left_out:
        total = text.count("\n") + 1
        emit(Note(f"The pasted error has {total:,} lines. {total - left_out:,} go: the start, the end and each kind of error. Raise /budget to send more.", "info"))
    return shorter


def uncommitted_note(root, commit, paths) -> list[Block]:
    """Sources come from the commit: say which of them were edited since, because the answer will not see that."""
    if not (changed := uncommitted(root, commit, paths)):
        return []
    named = ", ".join(map(_path_label, changed[:_LISTED])) + (tr(f" and {len(changed) - _LISTED} more") if len(changed) > _LISTED else "")
    return [Note(f"Changes without a commit in {_count(len(changed), 'file', 'files')} are not sent: {named}. "
                 "Commit them to include them.", "warn")]


def _source_notes(notes, whole=True) -> list[Block]:
    """Localize the explanation for the screen without changing the prompt or translating file names."""
    shown = (_source_note(_safe(note)) for note in notes)
    return [Note(text[:1].upper() + text[1:] + ".", "warn", data=True)
            for text in (shown if whole else map(_shortened, shown)) if text]


def _source_note(note: str) -> str:
    title, colon, listed = note.partition(": ")
    if colon and (label := tr(title)) != title:
        listed = re.sub(r" e mais [0-9]+$", lambda match: tr(match[0]), listed)
        return label + colon + listed
    return tr(note)


def _shortened(note: str) -> str:
    title, colon, listed = note.partition(": ")
    names = re.split(r", (?![^(]*\))", listed)
    if len(names) <= _MOST_NAMED + 1:
        return note
    omitted = len(names) - _MOST_NAMED
    if more := re.search(r" (?:e mais ([0-9]{1,9})|and ([0-9]{1,9}) more)$", listed):
        omitted += int(more[1] or more[2])
    return f"{title}{colon}{', '.join(names[:_MOST_NAMED])}{tr(f' and {omitted} more')}"


def show_sources(session: Session, context: SourceContext, lead: tuple[Block, ...] = ()) -> None:
    """Show the files and lines covered by consent, including any possible fallback. ``lead`` shares the columns."""
    revision = context.revision
    blocks: list[Block] = [
        *lead,
        Field("Access program", "Daybreak Blue" if session.blue else "standard"),
        Field("Repository", _path_label(revision.root)), Field("Commit", _safe(revision.commit)),
        _scope_field(revision.scope),
        Field("Source size", f"{context.size_bytes:,} of {session.budget:,} UTF-8 bytes"),
        Title("Sources", note=str(len(context.paths)), level=2),
    ]
    excerpts, summarized = {path: lines for path, lines in context.lines_by_path if lines is not None}, False
    inline = theme.mode().rich and len(excerpts) > 1  # A label with the path would not fit in the column of labels.
    items, fields = [], []
    for path in context.paths:
        shown, lines = _path_label(path) + (" (reference)" if path in context.reference_paths else ""), excerpts.get(path)
        if not lines:
            items.append(Item(shown))
            continue
        rows = "lines " + _ranges(lines)
        if rows.count(",") >= _MAX_RANGES:
            # An outline has hundreds of parts. The count and the span say more than a screen of numbers.
            rows = f"{len(lines)} lines in {rows.count(',') + 1} parts, from {lines[0]} to {lines[-1]}"
            summarized = summarized or theme.mode().rich
        items.append(Item(f"{shown} ({rows})" if inline else shown))
        if not inline:
            where = f" in {_path_label(path)}" if len(excerpts) > 1 else ""
            rows = rows.removeprefix("lines ") if theme.mode().rich else ", ".join(map(str, lines))
            fields.append(Field(f"Selected lines{where}", rows, indent="  "))
    blocks += items + fields
    for path, lines in context.restorable:
        blocks.append(Note(f"Imports in {_path_label(path)} covered by dependencies may be sent if a dependency "
                           "is omitted. Lines: " + ", ".join(map(str, lines)), "info"))
    notes = _source_notes(context.notes, whole=not theme.mode().rich)
    if summarized or notes != _source_notes(context.notes):
        blocks.append(Line("Run /budget preview QUESTION to list every line and name.", "muted"))
    blocks += notes
    blocks += uncommitted_note(revision.root, revision.commit, context.paths)
    if context.may_reduce:
        subset = "these lines" if excerpts else ("these files" if len(context.paths) > 1 else "this file")
        blocks.append(Note(f"The size limit may restrict the request to part of {subset}.", "warn"))
    blocks.append(Line("Approval covers future questions in this chat. Use /context off to stop.", "muted"))
    emit(*blocks)


def _lookup_usage(session):
    cache = session.lookup_cache
    files = _count(len(cache.blobs.files), "file", "files")
    reads = _count(cache.blobs.hits, "read avoided", "reads avoided")
    searches = _count(cache.search_hits, "search cache hit", "search cache hits")
    return f"{files}, {cache.blobs.size_bytes} UTF-8 bytes, {reads}, {searches}"


def show_cache(session: Session):
    """Show the same local and reported counters in the console and in pipes."""
    def measured(label, number, unit=""):
        if number is None:
            return Field(label, word("unavailable"), tone="muted")
        return Field(label, f"{number}{unit}")

    chat = session.chat
    utf8 = " UTF-8 bytes"
    blocks = [
        Title("Session cache"),
        measured("Local prompt limit", session.budget, utf8),
        measured("Git context in memory", chat.context.size_bytes if chat.context else 0, utf8),
    ]
    base = getattr(chat.context, "base_context", None)
    if base is not None:
        blocks.append(Field("Base Git slice in memory", f"{base.size_bytes}{utf8} (stored separately)"))
    blocks += [
        measured("Stored chat text", chat_history.text_bytes(chat.history, chat.excerpts), utf8),
        Field("Full turns in memory", f"{len(chat.history)}/{MAX_PAIRS}"),
    ]
    if chat.excerpts:
        blocks.append(Field("Compacted turns", len(chat.excerpts)))
    if chat.last_history_window is not None:
        sent, available = chat.last_history_window
        blocks.append(Field("Previous turns in last prompt", f"{sent} of {available}"))
    blocks += [
        Field("Git contexts prepared", chat.builds),
        Field("Git contexts reused", chat.hits),
        Field("Session AST cache", f"{len(session.ast_cache.entries)}/{session.ast_cache.capacity}"),
    ]
    if session.lookup_cache.partition is not None:
        blocks.append(Field("Read and search cache", _lookup_usage(session)))
    if session.last_ast_usage:
        blocks.append(Field("Last local analysis", f"parsed {session.last_ast_usage['ast_parses']} · "
                                                    f"reused {session.last_ast_usage['ast_cache_hits']}"))
    provider = chat.last_provider or session.provider
    blocks += [
        Title("Last response", level=2),
        measured("Last prompt", chat.last_prompt_bytes, utf8),
        measured("Local duration (ms)", chat.last_elapsed_ms),
        Title("Reported tokens", level=2, note=provider),
    ]
    usage = {key: value for key, value in (chat.last_usage or {}).items() if type(value) is int and value >= 0}
    claude = provider == "claude-code"
    blocks += [
        measured("Uncached input tokens" if claude else "Input tokens", usage.get("input_tokens")),
        measured("Output tokens", usage.get("output_tokens")),
        measured("Tokens read from cache", usage.get("cached_input_tokens")),
        measured("Tokens written to cache", usage.get("cache_creation_input_tokens", usage.get("cache_write_input_tokens"))),
    ]
    if claude:
        source = chat.last_usage_source
        total = token_counts(usage, provider)[TOTAL_INPUT] if source == "result" else None
        blocks.append(measured("Total input tokens", total))
        if source == "assistant_message":
            blocks.append(Note("Partial usage from the assistant message.", "info"))
    elif provider == "codex" and "input_tokens" in usage:
        blocks.append(Note("Codex input already includes tokens read from the cache.", "info"))
    emit(*blocks)
