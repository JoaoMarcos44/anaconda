"""A single Python test module can prove several distinct calls along the same chain."""
from hashlib import sha256

import pytest

from anaconda_harness import envelope, indirect_tests, usage_context
from anaconda_harness.chat_prompt import _within_confirmed
from tests.test_many_coverage_paths import QUESTIONS, lookup, project
from tests.test_multistep_test_paths import chain


def grouped(levels, *, path="tests/test_shop.py", first=3, count=8, uneven=False):
    files = chain(0, levels=levels)
    module, caller = ("till", "buy") if levels == 3 else ("shop", "sale")
    lines = [f"from {module} import {caller}"] + [""] * (first - 2)
    calls = []
    for i in range(count):
        n = i * 10 ** (12 if i % 3 == 1 else 1) if uneven else i
        if i:
            lines.append("")
        lines.extend([f"def test_pay_{i}():", f"    assert {caller}({n}) == {3*n+1}"])
        calls.append(len(lines))
    files[path] = "\n".join(lines) + "\n"
    return files, path, calls


def expected(files, module, calls):
    count = len(calls)
    heads = [f"credit: sem testes diretos, {count}/{count} caminhos indiretos"]
    for path, text in files.items():
        if path == module:
            rows = [i for n in calls for i in (n - 1, n)]
            role = "teste"
        elif path == "account.py":
            rows, role = (1, 2), "alvo sem análise de dependências"
        else:
            rows, role = (3, 4), "uso"
        heads.append(envelope.block(path, role, [(n, text.splitlines()[n - 1]) for n in rows]))
    return envelope.framed("\n".join(heads))


def check(ctx, files, module, calls):
    ctx.check_privacy()
    assert ctx.selection_id == sha256(ctx.text.encode("utf8")).hexdigest()
    assert len(ctx.paths) == len(set(ctx.paths))
    blocks = envelope.blocks(ctx.text, ctx.paths)
    rows = dict(ctx.lines_by_path)
    assert set(blocks) == set(rows) == set(ctx.paths) <= files.keys()
    for path, selected in rows.items():
        assert blocks[path].rows == {n: files[path].splitlines()[n - 1] for n in selected}
    visible = set(calls).intersection(rows.get(module, ()))
    assert set(rows.get(module, ())) == visible | {n - 1 for n in visible}
    if visible:
        assert all(4 in rows[path] for path in files if path not in (module, "account.py"))
    if len(visible) < len(calls):
        assert f"({len(visible)}/{len(calls)})" in ctx.notes[-1]
        assert "caminhos indiretos" in ctx.notes[-1]
        assert "sem testes diretos" not in ctx.text
    return visible


@pytest.mark.parametrize("question", QUESTIONS)
@pytest.mark.parametrize("levels", [2, 3])
@pytest.mark.parametrize("options", [
    {}, {"uneven": True}, {"path": "tests/ação (EUR)/test_shop.py", "first": 2, "count": 6},
])
def test_exact_fit_counts_functions_instead_of_files(tmp_path, question, levels, options):
    files, path, calls = grouped(levels, **options)
    get = lookup(project(tmp_path, files), question)
    text = expected(files, path, calls)
    size = len(text.encode("utf8"))
    before, exact, after = [get(n) for n in (size - 1, size, size + 1)]
    assert exact.text == after.text == text
    assert "linhas omitidas" in exact.text.partition("\n")[0]
    assert ("U+hex" in exact.text.partition("\n")[0]) == ("(" in path)
    assert text.count(envelope.header(path, "teste")) == 1
    assert check(before, files, path, calls) < set(calls)
    assert check(exact, files, path, calls) == check(after, files, path, calls) == set(calls)
    assert _within_confirmed(before, exact)


@pytest.mark.parametrize("question", QUESTIONS)
@pytest.mark.parametrize("levels", [2, 3])
def test_shrinking_cannot_reuse_an_omitted_call_or_an_old_count(tmp_path, question, levels, monkeypatch):
    files, path, calls = grouped(levels)
    get = lookup(project(tmp_path, files), question)
    ctx = get(len(expected(files, path, calls).encode("utf8")))

    def unexpected(*args, **kwargs):
        pytest.fail("reducing approved source lines cannot reopen a file")

    monkeypatch.setattr(usage_context, "_files_using", unexpected)
    monkeypatch.setattr(usage_context.snapshots, "read_inventory", unexpected)
    seen = set()
    while ctx:
        visible = check(ctx, files, path, calls)
        assert visible == set(calls[:len(visible)])
        seen.add(len(visible))
        smaller = ctx.fallback_context
        if smaller:
            assert smaller.size_bytes < ctx.size_bytes and _within_confirmed(smaller, ctx)
        ctx = smaller
    assert seen == set(range(len(calls) + 1))


@pytest.mark.parametrize("mode", ["hidden", "limited", "partial"])
def test_hidden_or_unchecked_calls_never_allow_a_full_summary(tmp_path, monkeypatch, mode):
    files, path, calls = grouped(3)
    size = len(expected(files, path, calls).encode("utf8"))
    if mode == "hidden":
        files[path] += "SECRET='ghp_" + "1Ag8" * 9 + "'\n"
    if mode == "limited":
        monkeypatch.setattr(usage_context, "_MAX_SENT", 5)
    if mode == "partial":
        original = indirect_tests.reach
        monkeypatch.setattr(indirect_tests, "reach", lambda *a, **kw: original(*a, **kw)._replace(complete=False))
    ctx = lookup(project(tmp_path, files), QUESTIONS[0])(size)
    visible = check(ctx, files, path, calls)
    assert "8/8 caminhos indiretos" not in ctx.text
    if mode == "hidden":
        assert path not in ctx.paths and not visible
        assert "possível segredo" in ctx.text and "ghp_" not in ctx.text
    if mode == "limited":
        assert visible == set(calls[:2])
    if mode == "partial":
        assert "busca parcial" in ctx.text


@pytest.mark.parametrize("question", QUESTIONS)
def test_one_more_byte_cannot_exchange_a_longer_call_for_a_shorter_one(tmp_path, question):
    files, path, calls = grouped(3, uneven=True)
    get = lookup(project(tmp_path, files), question)
    seen = set()
    for cap in (535, 536, 560, 605, 606, 608, 609, 620, 621, 622, 640, 641, 642, 661):
        ctx = get(cap)
        visible = check(ctx, files, path, calls)
        assert seen <= visible
        if cap >= 620:
            assert {4, 7, 10} <= visible
            assert "linhas omitidas" in ctx.text.partition("\n")[0]
        seen = visible


@pytest.mark.parametrize("question", QUESTIONS)
def test_one_test_does_not_switch_to_shorter_titles(tmp_path, question):
    files, path, calls = grouped(2, count=1)
    get = lookup(project(tmp_path, files), question)
    first = get(300)
    assert first.paths == ("order.py",)
    assert "@@ order.py (caminho até os testes de credit)" in first.text
    assert not check(first, files, path, calls)
    for size in (500, 620, 900):
        ctx = get(size)
        assert "alvo sem análise" not in ctx.text
        assert "sem testes diretos" not in ctx.text
        check(ctx, files, path, calls)


def test_an_earlier_block_cannot_be_mistaken_for_a_notice():
    first = envelope.block("other.py", "uso", [(3, "return item()")])
    target = envelope.block("account.py", envelope.CHAIN_TARGET, [(1, "def credit(n):"), (2, "    return n * 3")])
    assert "abre arquivo" in envelope.legend(first + "\n" + target)
