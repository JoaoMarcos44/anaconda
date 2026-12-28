"""Fit actual test calls ahead of repeated headings, retaining the provenance of every line."""
import pytest

from anaconda_harness import conversation, envelope, partial_sources, usage_context
from anaconda_harness.chat_prompt import _within_confirmed
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.experiment_data import fixture_repository


QUESTIONS = ["Quais testes cobrem credit()?", "Which tests cover credit()?"]
BASE = {
    "account.py": "def credit(n):\n    return n * 3\n",
    "order.py": "from account import credit\n\ndef price(n):\n    return credit(n) + 1\n",
}


def shop(count, prefix="tests/"):
    return {**BASE, **{
        f"{prefix}test_sale{n}.py": f"from order import price\n\ndef test_pay{n}():\n    assert price({n}) == {3*n+1}\n"
        for n in range(count)
    }}


def project(tmp_path, files):
    fixture_repository(tmp_path / "shop", files, "Sales")
    return GitScope(tmp_path / "shop", ".", tmp_path / "profile")


def lookup(scope, question):
    revision = scope.revision()
    index = conversation._index(revision)

    def get(size):
        result = partial_sources._usage_context(index, revision, size, (), question)
        assert result.size_bytes == len(result.text.encode("utf-8")) <= size
        result.check_privacy()
        return result

    return get


def confirm_sources(ctx, files):
    assert len(ctx.paths) == len(set(ctx.paths))
    blocks = envelope.blocks(ctx.text, ctx.paths)
    assert set(blocks) == set(ctx.paths)
    for path, rows in ctx.lines_by_path:
        source = files[path].splitlines()
        assert blocks[path].rows == {n: source[n - 1] for n in rows}
        if path.startswith("tests/"):
            assert {3, 4} <= set(rows)
    assert all(note in ctx.text for note in ctx.notes)
    ctx.check_privacy()


@pytest.mark.parametrize("question", QUESTIONS)
@pytest.mark.parametrize("count,prefix", [(10, "tests/"), (6, "tests/" + "north/" * 10)])
def test_a_three_kilobyte_prompt_can_show_every_test_with_its_caller(tmp_path, question, count, prefix):
    files = shop(count, prefix)
    args = ChatSettings(budget=3000)
    _, _, prompt, size = Conversation()._prepare(question, args, project(tmp_path, files))
    assert prompt.size() == size <= args.budget
    ctx = prompt.sources
    assert set(ctx.paths) == set(files)
    assert ctx.text.count(" (teste)") == count
    assert "@@ order.py (chamada)" in ctx.text
    assert "definição sem análise de dependências: credit" in ctx.text
    assert ctx.notes[0] == "nenhum teste do escopo chama diretamente: credit"
    confirm_sources(ctx, files)


@pytest.mark.parametrize("question", QUESTIONS)
def test_smaller_followups_retain_only_approved_lines_and_matching_test_counts(tmp_path, question, monkeypatch):
    files = shop(10)
    get = lookup(project(tmp_path, files), question)
    current = get(1170)
    assert set(current.paths) == set(files)

    def no_read(*args, **kwargs):
        pytest.fail("the approved selection already has every line")

    monkeypatch.setattr(usage_context, "_files_using", no_read)
    monkeypatch.setattr(usage_context.snapshots, "read_inventory", no_read)
    counts = []
    while current:
        confirm_sources(current, files)
        visible = [p for p in current.paths if p.startswith("tests/")]
        counts.append(len(visible))
        count = len(visible)
        label = ("testes que chegam a credit por quem a chama: " if count == 10 else
                 f"caminhos indiretos para credit nas fontes ({count}/10)" + (" · " if count else ""))
        if count:
            assert "order.py" in current.paths
            label += "tests/test_sale0.py:4 (price)" + (f" e mais {count - 1}" if count > 1 else "")
        assert current.notes[-1] == label
        for path in set(files) - set(current.paths):
            assert f"{path}:4" not in current.text
        nxt = current.fallback_context
        if nxt is not None:
            assert _within_confirmed(nxt, current) and nxt.size_bytes < current.size_bytes
        current = nxt
    assert counts == [*range(10, -1, -1), 0]


@pytest.mark.parametrize("question", QUESTIONS)
def test_shortening_preserves_the_full_secret_warning_and_omits_the_entire_file(tmp_path, question):
    files = shop(10)
    blocked = "tests/test_sale3.py"
    files[blocked] += "TOKEN = 'ghp_" + "a1B2" * 9 + "'\n"
    ctx = lookup(project(tmp_path, files), question)(1260)
    assert set(ctx.paths) == set(files) - {blocked}
    assert f"arquivos fora das fontes por possível segredo: {blocked}" in ctx.notes
    assert "ghp_" not in ctx.text and f"{blocked}:4" not in ctx.text
    assert "(9/10)" in ctx.notes[-1]
    confirm_sources(ctx, files)


@pytest.mark.parametrize("question", QUESTIONS)
def test_envelope_escapes_and_source_strings_that_look_like_headers_survive(tmp_path, question):
    files = shop(8, "tests/preço (EUR)/")
    files["account.py"] = ('def credit(n):\n    s = "@@ order.py (caminho até os testes de credit)"\n'
                           '    return n * 3\n')
    ctx = lookup(project(tmp_path, files), question)(1310)
    assert set(ctx.paths) == set(files)
    assert 's = "@@ order.py (caminho até os testes de credit)"' in ctx.text
    assert "@@ order.py (chamada)" in ctx.text
    confirm_sources(ctx, files)


def test_the_existing_file_cap_still_applies_even_when_every_heading_is_short(tmp_path, monkeypatch):
    files = shop(10)
    monkeypatch.setattr(usage_context, "_MAX_SENT", 7)
    ctx = lookup(project(tmp_path, files), QUESTIONS[0])(955)
    assert len(ctx.paths) == 8
    assert "6/10" in ctx.notes[-1]
    confirm_sources(ctx, files)


@pytest.mark.parametrize("question", QUESTIONS)
def test_increasing_the_budget_does_not_trade_a_test_for_the_definition(tmp_path, question):
    files = shop(10)
    get = lookup(project(tmp_path, files), question)
    previous = set()
    for cap in (542, 543, 579, 633, 678, 711, 726, 727, 728, 734, 735, 813):
        current = get(cap)
        confirm_sources(current, files)
        sent = {(p, n) for p, lines in current.lines_by_path for n in lines}
        assert previous <= sent
        if cap >= 543:
            assert ("account.py", 2) in sent
            assert "definição sem análise de dependências: credit" in current.text
        previous = sent
    assert len(previous) == 16


@pytest.mark.parametrize("prefix,limit", [("tests/", 1165), ("tests/", 1270), ("tests/" + "north/" * 10, 883)])
def test_the_newline_between_notes_and_source_also_costs_a_byte(tmp_path, prefix, limit):
    files = shop(10 if prefix == "tests/" else 6, prefix)
    get = lookup(project(tmp_path, files), QUESTIONS[0])
    for cap in range(limit - 1, limit + 2):
        ctx = get(cap)
        confirm_sources(ctx, files)
        assert "order.py" in ctx.paths


@pytest.mark.parametrize("reason", ["secret", "large"])
def test_spare_space_does_not_restore_a_hidden_or_incomplete_definition(tmp_path, reason):
    files = shop(10)
    if reason == "secret":
        files["account.py"] += "KEY = 'ghp_" + "a1B2" * 9 + "'\n"
    else:
        files["account.py"] = "def credit(n):\n    return n * 3" + " + 1" * 400 + "\n"
    ctx = lookup(project(tmp_path, files), QUESTIONS[0])(690)
    assert "account.py" not in ctx.paths and "ghp_" not in ctx.text
    assert len(ctx.paths) >= 3
    if reason == "secret":
        assert "arquivos fora das fontes por possível segredo: account.py" in ctx.notes
    confirm_sources(ctx, files)
