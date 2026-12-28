"""A note about a call must still match the selection after fitting the prompt."""
from types import SimpleNamespace

import pytest

from anaconda_harness import i18n, indirect_tests, usage_context
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.experiment_data import fixture_repository

BASE = {
    "fees.py": "def fee(n):\n    return n + 1\n",
    "orders.py": "from fees import fee\ndef charge(n):\n    return fee(n) * 2\n",
    "cart.py": "from orders import charge\ndef basket(n):\n    return charge(n)\n",
    "test_cart.py": "from cart import basket\ndef test_cart():\n    assert basket(3) == 8\n",
    "test_basic.py": "from orders import charge\ndef test_basic():\n    assert charge(4) == 10\n",
}
QUESTIONS = ["Quais testes cobrem fee()?", "Which tests cover fee()?"]


def scope_for(root, files):
    fixture_repository(root / "repo", files, "Evidence")
    return GitScope(root / "repo", ".", root / "profile")


def ask(scope, question, budget=8000):
    prompt = Conversation()._prepare(question, ChatSettings(budget=budget), scope)[2]
    assert prompt.size() <= budget
    return prompt.sources


def follow(ctx):
    previous = float("inf")
    while ctx is not None:
        assert ctx.size_bytes < previous
        assert all(line in ctx.text for line in ctx.notes)
        ctx.check_privacy()
        yield ctx
        previous = ctx.size_bytes
        ctx = ctx.fallback_context


def check_evidence(ctx):
    rows = dict(ctx.lines_by_path)

    def shown(path):
        return path in rows and (rows[path] is None or 3 in rows[path])

    short = shown("orders.py") and shown("test_basic.py")
    long = shown("orders.py") and shown("cart.py") and shown("test_cart.py")
    count = int(short) + int(long)
    assert ("test_basic.py:3 (charge)" in ctx.text) == short
    assert ("test_cart.py:3 (basket)" in ctx.text) == long
    assert ("testes que chegam a fee" in ctx.text) == (count > 0)
    note = f"caminhos indiretos para fee nas fontes ({count}/2)"
    assert (note in ctx.notes) == (count < 2)
    if count < 2:
        with i18n.using("en"):
            assert i18n.tr(note) == f"indirect paths to fee in the sources ({count}/2)"
    return count


@pytest.mark.parametrize("question", QUESTIONS)
@pytest.mark.parametrize("excluded,count", [
    ("test_cart.py", 1), ("test_basic.py", 1), ("cart.py", 1), ("orders.py", 0),
])
def test_every_call_in_a_reported_path_must_be_shareable(tmp_path, excluded, count, question):
    files = BASE.copy()
    files[excluded] += "TOKEN = 'ghp_" + "a1B2" * 9 + "'\n"
    full = ask(scope_for(tmp_path, files), question)
    assert check_evidence(full) == count
    for ctx in follow(full):
        assert excluded not in ctx.paths and "ghp_" not in ctx.text
        assert f"arquivos fora das fontes por possível segredo: {excluded}" in ctx.notes
        check_evidence(ctx)


@pytest.mark.parametrize("question", QUESTIONS)
def test_each_fallback_reports_only_the_remaining_proof_without_searching_again(tmp_path, monkeypatch, question):
    full = ask(scope_for(tmp_path, BASE), question)
    assert full.notes[-1] == ("testes que chegam a fee por quem a chama: "
                              "test_basic.py:3 (charge), test_cart.py:3 (basket)")

    def no_search(*args, **kwargs):
        pytest.fail("fitting tried to search the working tree again")

    monkeypatch.setattr(usage_context, "_files_using", no_search)
    monkeypatch.setattr(usage_context.snapshots, "read_inventory", no_search)
    counts = [check_evidence(ctx) for ctx in follow(full)]
    assert counts == sorted(counts, reverse=True) and set(counts) == {0, 1, 2}


@pytest.mark.parametrize("question", QUESTIONS)
def test_the_actual_prompt_budget_can_drop_any_part_of_a_chain(tmp_path, question):
    scope = scope_for(tmp_path, BASE)
    counts = [check_evidence(ask(scope, question, budget)) for budget in range(2000, 3001, 50)]
    assert sorted(counts) == counts
    assert set(counts) == {0, 1, 2}
    with pytest.raises(ValueError, match="orçamento|budget"):
        ask(scope, question, 1200)


@pytest.mark.parametrize("question", QUESTIONS)
@pytest.mark.parametrize("limit", [1, 2, 3, 4])
def test_the_source_limit_is_independent_of_the_number_of_indirect_tests_found(
        tmp_path, monkeypatch, question, limit):
    monkeypatch.setattr(usage_context, "_MAX_SENT", limit)
    full = ask(scope_for(tmp_path, BASE), question)
    assert len(full.paths) == limit + 1
    assert check_evidence(full) == max(0, limit - 2)


@pytest.mark.parametrize("partial", [True, False])
@pytest.mark.parametrize("visible,number", [(None, 4), ((3,), None), ((4, 8), 4), ((8,), 8), ((), None)])
def test_first_reported_line_is_an_included_call_and_a_partial_search_stays_partial(partial, visible, number):
    site = usage_context._Site(SimpleNamespace(path="check.py"), {}, "", frozenset({8, 4}), True)
    reached = indirect_tests._Reach([], [("charge", site)], not partial)
    result = indirect_tests.note("fee", reached, {"check.py": visible})
    if number is None:
        assert result == "caminhos indiretos para fee nas fontes (0/1)" + (" (busca parcial)" if partial else "")
    else:
        assert result.endswith(f"check.py:{number} (charge)")
    assert ("busca parcial" in result) == partial
    with i18n.using("en"):
        assert ("partial search" in i18n.tr(result)) == partial
        assert "caminhos" not in i18n.tr(result)


@pytest.mark.parametrize("question", ["Who calls fee()?", "Quem chama fee()?", *QUESTIONS])
def test_direct_count_also_tracks_the_actual_approved_selection(tmp_path, question):
    files = {"fees.py": BASE["fees.py"], **{
        f"test_{i}.py": f"from fees import fee\ndef test_{i}():\n    assert fee({i}) == {i+1}\n"
        for i in range(4)
    }}
    whole = ask(scope_for(tmp_path, files), question)
    shown = []
    for ctx in follow(whole):
        count = sum(path.startswith("test_") for path in ctx.paths)
        shown.append(count)
        note = f"{count} de 4 lugares que usam o nome estão nas fontes: fee"
        assert (note in ctx.notes) == (count < 4)
    assert shown[0] == 4 and shown[-1] == 0 and len(set(shown)) >= 4
