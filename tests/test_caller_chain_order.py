"""Never show a later intermediate or an indirect test without the preceding calls."""
from hashlib import sha256

import pytest

from anaconda_harness import usage_context
from anaconda_harness.chat_prompt import _within_confirmed
from tests.test_many_coverage_paths import QUESTIONS, confirm_sources, lookup, project
from tests.test_multistep_test_paths import chain


def calls(levels, count, first=0, second=0):
    files = chain(count, levels=levels)
    if first:
        pad = " + " + "9" * first + " * 0"
        files["order.py"] = files["order.py"].replace(" + 1", pad + " + 1")
    if second:
        pad = " + 0 * " + "7" * second
        files["shop.py"] = files["shop.py"].replace("return price(n)", "return price(n)" + pad)
    return files


def check_route(ctx, files):
    confirm_sources(ctx, files)
    assert ctx.selection_id == sha256(ctx.text.encode("utf8")).hexdigest()
    route = [p for p in files if p != "account.py" and not p.startswith("tests/")]
    sent = [p for p in ctx.paths if p in route]
    assert sent == route[:len(sent)]
    tests = [p for p in ctx.paths if p.startswith("tests/")]
    total = sum(p.startswith("tests/") for p in files)
    if tests:
        assert sent == route
        assert ctx.paths.index(sent[-1]) < min(ctx.paths.index(p) for p in tests)
    if len(tests) < total:
        assert f"({len(tests)}/{total})" in ctx.notes[-1]
    assert all(rows == ((1, 2) if p == "account.py" else (3, 4)) for p, rows in ctx.lines_by_path)
    return set(ctx.paths)


def check_reductions(ctx, files):
    while ctx:
        check_route(ctx, files)
        smaller = ctx.fallback_context
        if smaller:
            assert smaller.size_bytes < ctx.size_bytes and _within_confirmed(smaller, ctx)
        ctx = smaller


@pytest.mark.parametrize("question", QUESTIONS)
@pytest.mark.parametrize("levels,count,first,second,cap", [
    (2, 1, 0, 0, 263),
    (2, 1, 0, 0, 394),
    (3, 1, 0, 0, 261),
    (3, 1, 0, 230, 618),
    (3, 1, 0, 230, 805),
    (3, 4, 260, 110, 744),
    (3, 4, 260, 110, 933),
    (3, 6, 160, 0, 1450),
])
def test_tests_and_callers_follow_the_route_even_in_smaller_views(
        tmp_path, monkeypatch, question, levels, count, first, second, cap):
    files = calls(levels, count, first, second)
    ctx = lookup(project(tmp_path, files), question)(cap)

    def no_new_files(*args, **kwargs):
        pytest.fail("a reduced view must use only confirmed lines")

    monkeypatch.setattr(usage_context, "_files_using", no_new_files)
    monkeypatch.setattr(usage_context.snapshots, "read_inventory", no_new_files)
    check_reductions(ctx, files)
    if cap == 618:
        assert ctx.paths == ("order.py", "shop.py")
        assert "test_sale0.py" not in ctx.text and "till.py" not in ctx.text
    if cap == 933:
        assert ctx.paths[:4] == ("account.py", "order.py", "shop.py", "till.py")
        assert "tests/test_sale0.py" in ctx.paths


@pytest.mark.parametrize("question", QUESTIONS)
def test_a_newly_fitting_definition_cannot_evict_the_last_caller(tmp_path, question):
    files = calls(3, 1, second=230)
    get = lookup(project(tmp_path, files), question)
    prior = set()
    for cap in (261, 270, 394, 610, 618, 671, 725, 726, 727, 728, 735, 772, 773, 850, 900, 1000):
        ctx = get(cap)
        selected = check_route(ctx, files)
        assert prior <= selected
        if cap >= 671:
            assert {"order.py", "shop.py", "till.py"} <= selected
        if cap >= 727:
            assert "account.py" in selected
        if cap >= 900:
            assert ctx.notes[-1].endswith("tests/test_sale0.py:4 (buy)")
        prior = selected
    assert prior == set(files)


@pytest.mark.parametrize("question", QUESTIONS)
@pytest.mark.parametrize("blocked", ["order.py", "shop.py", "till.py", "tests/test_sale0.py"])
def test_a_withheld_caller_stops_only_the_paths_that_depend_on_it(tmp_path, question, blocked):
    files = calls(3, 2)
    files[blocked] += "TOKEN='ghp_" + "1Af9" * 9 + "'\n"
    ctx = lookup(project(tmp_path, files), question)(1600)
    original = list(files)
    if blocked.startswith("tests/"):
        assert set(ctx.paths) == set(files) - {blocked}
    else:
        assert list(ctx.paths) == original[:original.index(blocked)]
    while ctx:
        check_route(ctx, files)
        assert blocked not in ctx.paths and "ghp_" not in ctx.text
        assert f"arquivos fora das fontes por possível segredo: {blocked}" in ctx.notes
        ctx = ctx.fallback_context


@pytest.mark.parametrize("limit", range(6))
def test_a_long_caller_is_never_skipped_to_bypass_the_site_cap(tmp_path, monkeypatch, limit):
    files = calls(3, 2, second=230)
    monkeypatch.setattr(usage_context, "_MAX_SENT", limit)
    get = lookup(project(tmp_path, files), QUESTIONS[1])
    for cap in (618, 805, 1620):
        ctx = get(cap)
        check_reductions(ctx, files)
        assert len(set(ctx.paths) - {"account.py"}) <= limit
        if cap == 1620:
            assert list(ctx.paths) == list(files)[:limit + 1]
