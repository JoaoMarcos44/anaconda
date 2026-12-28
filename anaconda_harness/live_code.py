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
        preview = Preview(waiting, patch, source)
    token = _current.set(preview)
    try:
        if preview and preview.source:
            waiting.preview(preview.source)
        yield preview
    finally:
        if preview:
            preview.closed = True
            preview.source, preview.source_path = [], ""
            waiting.defer_preview(None)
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


def _git_header_path(section: str) -> str:
    """Keep the full Git path while the optional file markers are still arriving."""
    if not section.startswith("diff --git "):
        return ""
    from .patch_ui import _diff_styles
    from .patching import _git_path, _headers, _markers

    lines = section.replace("\r\n", "\n").removesuffix("\n").split("\n")
    path = _git_path(lines[0])
    index, new, deleted = _headers(lines, 1)
    if new and deleted:
        return ""
    # A streamed header can end after the first marker.
    if index + 1 == len(lines) and lines[index] == ("--- /dev/null" if new else f"--- a/{path}"):
        return path
    start = _markers(lines, index, path, new, deleted)
    # Inside hunks, lines starting with --- or +++ may be ordinary source.
    if any(line.startswith(("--- ", "+++ ")) for line in lines[start:]) and "muted" in _diff_styles(lines[start:]):
        return ""
    return path


def _code(heading, rows, *, diff=False) -> theme.Fragments:
    from .answer_ui import diff_style

    parts = [("class:brand", heading), ("", "\n")]
    for number, line in rows:
        style = diff_style(line) if diff else ""
        parts.extend([("class:muted", f"{number:>4}  "),
                      ("class:" + style if style else "", safe_text(readable(line))), ("", "\n")])
    return parts


class Preview:
    """Show only checked code, never a provider event, private turn, rationale or prose."""

    def __init__(self, waiting, patch: bool, source=None):
        self.waiting = waiting
        self.patch = patch
        self.source_path, rows = source or ("", ())
        self.source = _code(tr("Current code") + "  " + safe_text(self.source_path), rows) if source else []
        self.closed = False
        self._next = 0.0

    def clear(self) -> None:
        if not self.closed:
            self.waiting.preview([])
            self._next = 0.0

    def start_message(self) -> None:
        """Discard a previous snapshot and let the new message draw immediately."""
        if not self.closed and self._next:
            self.waiting.preview(self.source)
            self._next = 0.0

    def update(self, text: str, *, complete: bool = True) -> None:
        if self.closed:
            return
        if (not isinstance(text, str) or len(text) > MAX_REPLY_BYTES
                or len(text.encode("utf-8", "surrogatepass")) > MAX_REPLY_BYTES):
            self.clear()
            return
        if self.patch and not complete and "diff --git " not in text:
            # A replacement snapshot may have withdrawn the previous draft.
            self.start_message()
            return
        now = time.monotonic()
        if not complete and self._next > now:
            # The provider may pause here. Render only its newest snapshot on the next frame.
            self.waiting.defer_preview(lambda: self._parts(text, False))
            return
        self._next = now + 0.12
        if (parts := self._parts(text, complete)) is not None:
            self.waiting.preview(parts)
        else:
            self.waiting.defer_preview(None)

    def _parts(self, text: str, complete: bool) -> theme.Fragments | None:
        """A closed preview produces no frame. An invalid draft clears the old one."""
        if self.closed:
            return None
        try:
            if self.patch:
                from .patch_ui import _diff_fragments
                diff = _patch(text, complete)
                if not diff:
                    return self.source
                _, sep, tail = diff.rpartition("\ndiff --git ")
                section = "diff --git " + tail if sep else diff
                path = _git_header_path(section)
                if not path:
                    return []
                fragments = _diff_fragments(section, self.waiting.m, preview=True)
                if not fragments:
                    # Show a matching source excerpt or the new heading until its first hunk arrives.
                    if not sep and path == self.source_path:
                        return self.source
                    fragments = [("class:title", safe_text(path)), ("", "\n")]
                fragments.insert(0, ("class:brand", tr("Draft") + "  "))
                return fragments
            from .answer_ui import CodeBlock, sections
            if not complete:
                text = text[:text.rfind("\n") + 1]
            number, block = 0, None
            for part in sections(text):
                if isinstance(part, CodeBlock):
                    number, block = number + 1, part
            if not block or not any(row.strip() for row in block.rows) or prompt_privacy.sensitive(text):
                return []
            heading = f"{tr('Draft code')}  #{number}"
            if language := block.language:
                heading += f" {theme.glyph('dot', self.waiting.m)} {language}"
            rows = enumerate(block.rows[-7:], max(1, len(block.rows) - 6))
            fragments = _code(heading, rows, diff=block.diff)
            if block.diff:
                from .motion import DiffPreview

                return DiffPreview(fragments, block.rows, range(len(block.rows))[-7:])
            return fragments
        except (ValueError, UnicodeError, RecursionError):
            # Incomplete or sensitive responses never become terminal content.
            return []
