"""Shrink a confirmed selection of importers without another scan or any transport."""
import json

import pytest

from anaconda_harness import chat_context, chat_prompt, dependency_context, envelope
from anaconda_harness.policy import ScopePolicy


FILES = {
    "app/base.py": "total = 1\n",
    "app/a.py": "x = 1\nfrom app.base import total  # extensa " + "ç" * 1100 + "\n",
    "app/b.py": "a = 3\nimport app.base  # ação\nb = 4\nfrom app.base import total  # caixa\n",
    "app/c.py": "x = 1\nfrom app.base import total  # suplente " + "ç" * 450 + "\n",
    "app/d.py": "import app.base  # pronta\n",
    "app/e.py": "import app.base\n# [privado]material sintético[/privado]\n",
}
TOTAL = "arquivos do escopo que importam ou usam app/base.py: 5"
WITHHELD = "arquivos com possível segredo fora das fontes: 1"
SMALL = (("app/b.py", (2, 4)), ("app/d.py", (1,)))


@pytest.fixture
def importers(tmp_path):
    revision = chat_context.Revision(tmp_path, tmp_path, "1" * 40, "app", tmp_path / "p", ScopePolicy())
    edges = dependency_context._edges(revision, FILES, FILES, {}, [])
    rows = dependency_context._importers(edges, "app/base.py", FILES, {})
    assert rows == [("app/a.py", [2]), ("app/b.py", [2, 4]), ("app/c.py", [2]),
                    ("app/d.py", [1]), ("app/e.py", [1])]
    return revision, rows


@pytest.fixture
def confirmed(importers):
    revision, rows = importers
    context = dependency_context._compose(revision, 3400, rows, FILES, TOTAL, dependency_context.ROLES[0])
    assert context.lines_by_path == (("app/a.py", (2,)), *SMALL)
    assert context.size_bytes <= 3400 and context.fit_factory
    assert any("app/c.py" in note for note in context.notes)
    assert "app/e.py" not in context.text and WITHHELD in context.notes
    return context


def check_reduced(candidate, parent, limit):
    assert candidate and candidate.size_bytes == len(candidate.text.encode("utf-8")) <= limit
    assert chat_prompt._within_confirmed(candidate, parent)
    assert candidate.lines_by_path == SMALL
    blocks = envelope.blocks(candidate.text, FILES)
    assert tuple(blocks) == candidate.paths
    for path, numbers in SMALL:
        assert blocks[path].rows == {n: FILES[path].splitlines()[n - 1] for n in numbers}
    assert "app/e.py" not in candidate.text and "material sintético" not in candidate.text
    assert "extensa" not in candidate.text and "suplente" not in candidate.text
    for note in (TOTAL, chat_context.partial_scope("app"), WITHHELD):
        assert candidate.notes.count(note) == candidate.text.splitlines().count(note) == 1
    for omitted in ("app/a.py", "app/c.py"):
        assert sum(omitted in note for note in candidate.notes) == candidate.text.count(omitted) == 1


@pytest.mark.parametrize("limit", [2050, 1150])
def test_smaller_window_keeps_confirmed_importers_and_notices(confirmed, limit):
    # Dropping the long first block frees enough space at 2050 to add an unconfirmed third one.
    reduced = confirmed.fit_factory(limit)
    check_reduced(reduced, confirmed, limit)


@pytest.mark.parametrize("question", ["E os outros módulos? 🌱", 'Which files import "base"?'])
def test_refit_prompt_with_multiple_importers_keeps_wire_within_budget(confirmed, question):
    system = chat_context.ChatSettings().instructions
    history = [("pergunta", "resposta" * 500)]
    prompt = chat_prompt.Prompt(system, confirmed, chat_prompt._messages(history, question))
    required = chat_prompt.Prompt(system, None, chat_prompt._messages([], question)).size() + 1
    size = prompt.fit_history(history, required + 2050)
    assert size == len(prompt.text.encode("utf-8")) <= required + 2050
    assert history == [] and prompt.history_bytes == 0
    assert prompt.messages == [{"role": "user", "content": question}]
    check_reduced(prompt.sources, confirmed, 2050)
    wire_question = json.dumps(prompt.messages[0], ensure_ascii=False, separators=(",", ":"))
    assert prompt.text == "\n".join((system, prompt.sources.text, wire_question))
    assert confirmed.lines_by_path == (("app/a.py", (2,)), *SMALL)


def test_confirmation_checks_paths_and_physical_rows_separately(confirmed):
    for path, numbers in (("app/c.py", [2]), ("app/b.py", [2, 3, 4])):
        other = dependency_context._compose(confirmed.revision, 3000, [(path, numbers)], FILES,
                                            TOTAL, dependency_context.ROLES[0])
        assert other.lines_by_path == ((path, tuple(numbers)),)
        assert not chat_prompt._within_confirmed(other, confirmed)


def test_second_reduction_cannot_restore_an_importer_from_an_earlier_window(importers):
    revision, rows = importers
    full = dependency_context._compose(revision, 5000, rows, FILES, TOTAL, dependency_context.ROLES[0])
    assert "app/c.py" in full.paths and full.size_bytes > 3400
    middle = full.fit_factory(3400)
    assert middle.lines_by_path == (("app/a.py", (2,)), *SMALL)
    assert 2050 < middle.size_bytes <= 3400 and chat_prompt._within_confirmed(middle, full)
    check_reduced(middle.fit_factory(2050), middle, 2050)


def test_shorter_window_does_not_name_importers_previously_in_the_unnamed_count(importers):
    revision, _ = importers
    files = {p: FILES[p] for p in ("app/a.py", "app/b.py")}
    files.update({f"app/modulo_{i:03}_fatura.py": FILES["app/a.py"] for i in range(80)})
    rows = [(p, [2, 4] if p == "app/b.py" else [2]) for p in files]
    total = f"arquivos do escopo que importam ou usam app/base.py: {len(rows)}"
    full = dependency_context._compose(revision, 3400, rows, files, total, dependency_context.ROLES[0])
    assert full.paths == ("app/a.py", "app/b.py") and 2050 < full.size_bytes <= 3400
    shown = {p for p in files if p in full.text}
    assert len(full.paths) < len(shown) < len(files)
    reduced = full.fit_factory(2050)
    assert reduced.lines_by_path == (SMALL[0],) and reduced.size_bytes <= 2050
    assert chat_prompt._within_confirmed(reduced, full)
    remaining = {p for p in files if p in reduced.text}
    assert remaining <= shown
    assert total in reduced.notes
    assert any(note.startswith("ligações sem a linha nas fontes: ") and
               note.endswith(f" e mais {len(files) - len(remaining)}") for note in reduced.notes)
