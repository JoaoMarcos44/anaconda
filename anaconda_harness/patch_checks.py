"""Render reviewed test outcomes and distinguish current results from older successful checks."""
from . import theme
from .display import readable
from .i18n import tr
from .terminal_views import _when
from .theme import Field, Line, Note, emit


_OUTPUT = 1500  # characters of test output shown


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
    output = readable(tests.get("saida") or "")[-_OUTPUT:]
    clipped = len(tests.get("saida") or "") > _OUTPUT
    emit(Note(f"{label}: {note.text}", note.kind))
    if theme.mode().rich:
        from .terminal import code_fragments
        if clipped:
            emit(Line(f"  (last {_OUTPUT} characters)", "muted"))
        theme.emit_fragments(code_fragments([(line, "muted") for line in output.splitlines()], indent=2))
    else:  # Line keeps the output's line breaks (safe_text with keep_newlines)
        emit(*([Line(f"(last {_OUTPUT} characters)", "muted")] if clipped else []), Line(output, "muted"))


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
