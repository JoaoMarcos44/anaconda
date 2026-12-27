"""Transient, display-only code from the active, non-private console request."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import time

from . import prompt_privacy, theme
from .display import readable, safe_text
from .i18n import tr
from .review import MAX_REPLY_BYTES


_current: ContextVar[Preview | None] = ContextVar("anaconda_code_preview", default=None)


def current() -> Preview | None:
    """Capture in the requesting thread before handing the stream to its reader."""
    return None if prompt_privacy.in_private_turn() else _current.get()


def checking_changes(text: str) -> None:
    """The full reply is available even when a client published no intermediate events."""
    if preview := current():
        preview.update(text)
        preview.waiting.set_label(tr("Checking proposed changes"))


@contextmanager
def showing(waiting, *, patch: bool = False, source=None):
    preview = None
    if getattr(waiting, "active", False) is True and not prompt_privacy.in_private_turn():
        preview = Preview(waiting, patch)
    token = _current.set(preview)
    try:
        if preview and source:
            path, rows = source
            preview.code(tr("Current code") + "  " + safe_text(path), rows)
        yield preview
    finally:
        if preview:
            preview.closed = True
        _current.reset(token)


def _patch(text: str, complete: bool) -> str:
    from .patch_prompt import END, START, extract_response

    # Both formats put the diff last. Close only the preview copy at a complete
    # line. The provider's original bytes still undergo the full validation.
    if not complete:
        if "\n" + START + "\n" in text:
            text = text.rpartition("\n")[0] + "\n" + END
        else:
            text = text.rpartition(r"\n")[0] + r'\n"}'
    diff = extract_response(text).patch
    # A JSON backslash followed by a literal 'n' can be part of the code itself.
    return diff if complete else diff[:diff.rfind("\n") + 1]


class Preview:
    """Show only checked code, never a provider event, private turn, rationale or prose."""

    def __init__(self, waiting, patch: bool):
        self.waiting = waiting
        self.patch = patch
        self.closed = False
        self._next = 0.0
        self._last: theme.Fragments = []

    def _draw(self, parts: theme.Fragments) -> None:
        if not self.closed and parts != self._last:
            self._last = parts
            self.waiting.preview(parts)

    def clear(self) -> None:
        self._draw([])
        self._next = 0.0

    def code(self, heading, rows, *, diff=False) -> None:
        from .answer_ui import diff_style

        parts = [("class:brand", heading), ("", "\n")]
        for number, line in rows:
            style = diff_style(line) if diff else ""
            parts.extend([("class:muted", f"{number:>4}  "),
                          ("class:" + style if style else "", safe_text(readable(line))), ("", "\n")])
        self._draw(parts)

    def update(self, text: str, *, complete: bool = True) -> None:
        if self.closed:
            return
        if (not isinstance(text, str) or len(text) > MAX_REPLY_BYTES
                or len(text.encode("utf-8", "surrogatepass")) > MAX_REPLY_BYTES):
            self.clear()
            return
        if self.patch and not complete and "diff --git " not in text:
            return  # Keep the original excerpt in view while the response header arrives.
        now = time.monotonic()
        if not complete and self._next > now:
            return
        self._next = now + 0.12
        try:
            if self.patch:
                from .patch_ui import _diff_fragments
                diff = _patch(text, complete)
                if not diff:
                    return
                _, sep, tail = diff.rpartition("\ndiff --git ")
                section = "diff --git " + tail if sep else diff
                fragments = _diff_fragments(section, self.waiting.m, preview=True)
                if fragments:
                    self._draw([("class:brand", tr("Draft") + "  ")] + fragments)
            else:
                from .answer_ui import CodeBlock, sections
                if not complete:
                    text = text.rpartition("\n")[0].removesuffix("\r")
                number, block = 0, None
                for part in sections(text):
                    if isinstance(part, CodeBlock):
                        number, block = number + 1, part
                if not block or not any(row.strip() for row in block.rows) or prompt_privacy.sensitive(text):
                    self.clear()
                    return
                heading = f"{tr('Draft code')}  #{number}"
                if language := block.language:
                    heading += f" {theme.glyph('dot', self.waiting.m)} {language}"
                rows = enumerate(block.rows[-7:], max(1, len(block.rows) - 6))
                self.code(heading, rows, diff=block.diff)
        except (ValueError, UnicodeError, RecursionError):
            # Incomplete or sensitive responses never become terminal content.
            self.clear()
