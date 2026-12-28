"""Use the last bytes for verified paths without hiding scope, omissions or direct calls."""
import pytest

from anaconda_harness import envelope, i18n, indirect_tests, usage_context
from anaconda_harness.chat_prompt import _within_confirmed
from tests.test_many_coverage_paths import QUESTIONS, confirm_sources, lookup, project, shop


def summary(count):
    return f"credit: sem testes diretos, {count}/{count} caminhos indiretos"


def exact_cap(files, count):
    parts = [summary(count)]
    for path, source in files.items():
        role = "chamada" if path == "order.py" else "teste"
        start = 3
        if path == "account.py":
            role, start = "definição sem análise de dependências: credit", 1
        parts.append(envelope.block(path, role, enumerate(source.splitlines()[start - 1:], start)))
    return len(envelope.framed("\n".join(parts)).encode("utf-8"))


@pytest.mark.parametrize("question", QUESTIONS)
@pytest.mark.parametrize("count,prefix", [
    (6, "tests/"), (10, "tests/"), (8, "tests/ação (EUR)/"), (6, "tests/" + "north/" * 10),
])
def test_one_byte_can_complete_the_paths_without_dropping_any_proof(tmp_path, question, count, prefix):
    files = shop(count, prefix)
    budget = exact_cap(files, count)
    get = lookup(project(tmp_path, files), question)
    below, exact, spare = (get(budget + delta) for delta in (-1, 0, 1))
    assert set(below.paths) < set(files) and summary(count) not in below.text
    for ctx in (below, exact, spare):
        confirm_sources(ctx, files)
    assert exact.size_bytes == budget
    assert set(exact.paths) == set(spare.paths) == set(files)
    assert exact.notes == (summary(count),)
    assert _within_confirmed(below, exact)
    with i18n.using("en"):
        assert i18n.tr(exact.notes[0]) == f"credit: no direct tests, {count}/{count} indirect paths"
    rich = get(budget + 1000)
    assert rich.notes[0] == "nenhum teste do escopo chama diretamente: credit"
    assert "testes que chegam a credit" in rich.notes[-1]
    assert _within_confirmed(exact, rich)


@pytest.mark.parametrize("question", QUESTIONS)
def test_smaller_followups_recompute_the_number_of_visible_tests(tmp_path, question, monkeypatch):
    files = shop(10)
    ctx = lookup(project(tmp_path, files), question)(exact_cap(files, 10))
    assert ctx.notes == (summary(10),)
    confirm_sources(ctx, files)

    def unexpected(*args, **kwargs):
        pytest.fail("a smaller selection must use only previously approved lines")

    monkeypatch.setattr(usage_context, "_files_using", unexpected)
    monkeypatch.setattr(usage_context.snapshots, "read_inventory", unexpected)
    seen = []
    while smaller := ctx.fallback_context:
        assert _within_confirmed(smaller, ctx) and smaller.size_bytes < ctx.size_bytes
        count = sum(p.startswith("tests/") for p in smaller.paths)
        assert count < 10 and summary(10) not in smaller.text
        if count:
            assert f"({count}/10)" in smaller.notes[-1]
            assert "order.py" in smaller.paths
            confirm_sources(smaller, files)
        seen.append(count)
        ctx = smaller
    assert seen and seen[0] == 9 and seen[-1] == 0


@pytest.mark.parametrize("restriction", ["partial", "cap", "private", "direct"])
@pytest.mark.parametrize("question", QUESTIONS)
def test_the_short_notice_cannot_mask_restrictions_or_a_direct_test(tmp_path, monkeypatch, restriction, question):
    files = shop(10)
    size = exact_cap(files, 10)
    if restriction == "partial":
        reach = indirect_tests.reach
        monkeypatch.setattr(indirect_tests, "reach", lambda *a, **kw: reach(*a, **kw)._replace(complete=False))
    elif restriction == "cap":
        monkeypatch.setattr(usage_context, "_MAX_SENT", 8)
    elif restriction == "private":
        files["tests/test_sale2.py"] += "TOKEN = 'ghp_" + "a1B2" * 9 + "'\n"
    else:
        files["tests/test_direct.py"] = "from account import credit\n\ndef test_credit():\n    assert credit(2) == 6\n"
    ctx = lookup(project(tmp_path, files), question)(size)
    assert "sem testes diretos" not in ctx.text
    if restriction == "partial":
        assert "busca parcial" in ctx.notes[-1]
    elif restriction == "cap":
        assert len([p for p in ctx.paths if p.startswith("tests/")]) == 7
        assert "(7/10)" in ctx.notes[-1]
    elif restriction == "private":
        assert "tests/test_sale2.py" not in ctx.paths and "ghp_" not in ctx.text
        assert "arquivos fora das fontes por possível segredo: tests/test_sale2.py" in ctx.notes
    else:
        assert "tests/test_direct.py" in ctx.paths
        assert "nenhum teste do escopo" not in ctx.text
    confirm_sources(ctx, files)
