"""`/fatiar`: show the slice of a line and keep it as the source of the next questions."""
from __future__ import annotations

from . import lazy_re as re
from . import nearby, theme
from .chat_context import GitScope
from .languages import language_for
from .slicing import committed_slice
from .terminal_reports import _numbered_fragments
from .terminal_views import _numbered, _path_label, _rich, restart_chat
from .theme import Note, Spans, Title, emit

_INTERVAL = re.compile(r"(?:(.+):)?(\d{1,12})-(\d{1,12})")


def show(session, arg: str) -> None:
    """`LINE`, `PATH:LINE`, `PATH:NAME` or `off`. The session only changes when the slice works."""
    if arg.casefold() == "off":
        session.slice_line = None
        restart_chat(session.chat, english=True)
        emit(Note("Source slicing is off.", "ok"))
        return
    if interval := _INTERVAL.fullmatch(arg):
        place = f"{_path_label(interval[1] or session.scope)}:{interval[2]}-{interval[3]}"
        raise ValueError(f"/fatiar parte de uma só linha. Para ler o intervalo, use /ler {place}. Para perguntar sobre ele, escreva: explique {place}")
    usage = "Use /fatiar LINHA, /fatiar CAMINHO:LINHA ou /fatiar off em um arquivo de código-fonte."
    path, colon, line = (arg := nearby.with_line(session, arg)).rpartition(":")
    scope = session.scope
    if colon and path:  # /fatiar CAMINHO:LINHA = /escopo CAMINHO + /fatiar LINHA, only if the slice works
        if not language_for(path):
            raise ValueError(usage)
        arg = line
    if not arg.isascii() or not arg.isdecimal() or len(arg) > 12:
        raise ValueError(usage)
    if colon and path:
        scope = session.checked_scope(path)
    result = committed_slice(GitScope(session.repo, scope, session.data_dir).revision(), int(arg))
    if colon and path and (scope != session.scope or not session.use_sources):  # the slice worked: now switch
        session.apply_scope(scope)
    if result is not None:
        session.slice_line, session.use_sources = int(arg), True
        restart_chat(session.chat, english=True)
        if result.get("mode") == "text":
            emit(Note("Showing the text around this line. Dependencies were not analyzed.", "info"))
        elif result.get("mode") in {"tree_sitter", "python_ast"}:
            emit(Note("Showing the enclosing declaration. Dependencies were not analyzed.", "info"))
        if _rich():
            numbers = [row["line"] for row in result["lines"]]
            span = f" · lines {min(numbers)}–{max(numbers)}" if numbers else ""
            emit(Title(f"Slice at line {int(arg)}{span}",
                       note=f"{_path_label(result['path'])} · {result['commit'][:12]}"))
            theme.emit_fragments(_numbered_fragments(((row["line"], row["text"]) for row in result["lines"]),
                                                     mark=int(arg)))
        else:
            emit(Spans((("accent", _path_label(result["path"])), ("muted", f" · {result['commit'][:12]}"))),
                 *(_numbered(row["line"], row["text"]) for row in result["lines"]))
