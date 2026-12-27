"""Render reviewed test outcomes and distinguish current results from older successful checks."""
import re

from . import theme
from .display import readable
from .i18n import tr
from .implementation import RECORD_OUTPUT_LIMIT
from .sandbox_git import UNFINISHED_CODE
from .sandbox_io import _TRUNCATION_MARKER
from .terminal_views import _when
from .theme import Field, Line, Note, emit


_OUTPUT = 1500  # characters of test output shown
_EARLY_EXIT = re.compile(r"\n\[o processo terminou com código (-?[0-9]+) antes de o pytest concluir\]\Z")


def situation(tests: dict) -> Note:
    situation = "timed out" if tests["estourou_prazo"] else f"exit code {tests['codigo']}"
    approved = not tests["estourou_prazo"] and tests["codigo"] == 0
    return Note(f"{situation} in {tests['tempo']:.1f} s", "ok" if approved else "error")


def last_check(check: dict, *, historical: bool = False) -> Field:
    """Show when the reviewed tests ran and how each side ended."""
    dot = f" {theme.glyph('dot', theme.mode())} "
    parts = [_when(check["em"])]
    for code, place in ((check["base"], "on the base"), (check["candidato"], "with the patch")):
        if code is not None:
            parts.append(tr(f"passed {place}" if code == 0 else f"failed {place} (exit code {code})"))
    label = "Previous successful local check" if historical else "Last local check"
    return Field(label, dot.join(parts))


def show_output(tests: dict, label: str) -> None:
    """Show the test exit code, elapsed time and escaped output tail."""
    note = situation(tests)
    raw = tests.get("saida") or ""
    text = raw
    stopped = _EARLY_EXIT.search(raw) if tests["codigo"] == UNFINISHED_CODE else None
    if stopped:
        text = raw[:stopped.start()]
    # Older runs saved the beginning and appended the marker after that prefix.
    historical = len(raw) == RECORD_OUTPUT_LIMIT and text.endswith(_TRUNCATION_MARKER)
    if historical:
        text = text.removesuffix(_TRUNCATION_MARKER)
    text = readable(text)
    output = text[-_OUTPUT:]
    emit(Note(f"{label}: {note.text}", note.kind))
    rich = theme.mode().rich
    if historical:
        emit(Note("The end of the output may be missing from this older record.", "warn"))
    elif len(text) > _OUTPUT:
        hint = (f"(last {_OUTPUT} captured characters)" if tests["estourou_prazo"] else
                f"(last {_OUTPUT} characters)")
        emit(Line(("  " if rich else "") + hint, "muted"))
    if rich:
        from .terminal import code_fragments
        lines = output.removesuffix("\n").split("\n") if output else []
        theme.emit_fragments(code_fragments([(line, "muted") for line in lines], indent=2))
    else:
        emit(Line(output, "muted", data=True))
    if stopped:
        emit(Note(f"The process exited with code {stopped[1]} before pytest finished.", "error"))


def show_recorded(outcomes: dict, *, rejected: bool) -> None:
    """A rejection can preserve outputs from an earlier check when a later step never ran."""
    historical = rejected and bool(outcomes.get("ultima_verificacao"))
    tests = outcomes.get("testes")
    if tests:
        label = "Candidate tests"
        if historical:
            stopped = outcomes.get("aplicacao") or outcomes.get("aplicacao_base")
            label = "Earlier candidate tests" if stopped else "Recorded candidate tests"
        show_output(tests, label)
    if rejected and (historical or not tests) and (base := outcomes.get("testes_base")):
        show_output(base, "Recorded tests on the base" if historical else "New tests on the base")
