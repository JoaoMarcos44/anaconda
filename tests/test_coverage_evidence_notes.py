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
    assert ("testes que chegam a fee" in ctx.text) == (count == 2)
    note = f"caminhos indiretos para fee nas fontes ({count}/2)"
    assert any(line.split(" · ")[0] == note for line in ctx.notes) == (count < 2)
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


def location(number, path="tests/test_app.py", caller="charge"):
    site = usage_context._Site(SimpleNamespace(path=path), {}, "", frozenset({number}), True)
    return caller, site


@pytest.mark.parametrize("complete", [True, False])
def test_group_only_adjacent_locations_for_the_same_path_and_name(complete):
    entries = [location(6), location(9), location(15, caller="due"), location(16, "tests/test_b.py"),
               location(22), location(23), location(29), location(30), location(31), location(32)]
    found = indirect_tests._Reach([], entries, complete)
    pt = indirect_tests.note("fee", found)
    expected = ("tests/test_app.py:6,9 (charge), tests/test_app.py:15 (due), "
                "tests/test_b.py:16 (charge), tests/test_app.py:22,23,29,30 (charge)")
    assert pt.endswith(expected + " e mais 2")
    with i18n.using("en"):
        assert i18n.tr(pt).endswith(expected + " and 2 more")


@pytest.mark.parametrize("complete", [True, False])
def test_labels_fit_whole_in_utf8_without_displacing_the_calls_they_describe(complete):
    paths = [f"tests/compra_ação_{i}/test_basket.py" for i in range(11)]
    found = indirect_tests._Reach([], [location(i + 3, p) for i, p in enumerate(paths)], complete)
    sent = {path: None for path in paths[:-1]}
    keys = [f"{path}:{i + 3} (charge)" for i, path in enumerate(paths)]
    lengths = set()
    for cap in range(80, 610):
        text = indirect_tests.note("fee", found, sent, limit=cap)
        assert len(text.encode("utf8")) <= cap
        assert "10/11" in text
        assert ("busca parcial" in text) is (not complete)
        assert keys[-1] not in text
        chosen = [k for k in keys if k in text]
        assert chosen == keys[:len(chosen)]
        assert text.count("tests/") == len(chosen)
        assert not chosen or text.endswith(f" e mais {10 - len(chosen)}")
        lengths.add(len(chosen))
        if cap % 50 == 0:
            with i18n.using("en"):
                translated = i18n.tr(text)
                assert "indirect paths to fee" in translated and "10/11" in translated
                assert ("partial search" in translated) is (not complete)
                assert not chosen or translated.endswith(f" and {10 - len(chosen)} more")
    assert lengths == set(range(9))


@pytest.mark.parametrize("question", QUESTIONS)
def test_a_compact_test_file_keeps_its_essential_lines_at_three_thousand_bytes(tmp_path, question):
    tests = "from cart import basket\n\n" + "\n".join(
        f"def test_basket_{i}():\n    assert basket({i}) == {(i + 1) * 2}\n" for i in range(8)
    )
    files = {p: source for p, source in BASE.items() if p not in {"test_basic.py", "test_cart.py"}}
    files["tests/test_items.py"] = tests
    ctx = ask(scope_for(tmp_path, files), question, 3000)
    required = [4 + i * 3 for i in range(8)]
    assert set(required).issubset(dict(ctx.lines_by_path)["tests/test_items.py"])
    assert ctx.notes[-1].endswith("tests/test_items.py:" + ",".join(map(str, required)) + " (basket)")
    assert ctx.notes[-1].count("tests/test_items.py") == 1


@pytest.mark.parametrize("question", QUESTIONS)
def test_the_preview_of_many_calls_in_one_file_still_counts_tests_not_files(tmp_path, question):
    files = {p: source for p, source in BASE.items() if not p.startswith("test_")}
    files["test_many.py"] = "from cart import basket\n\n" + "\n".join(
        f"def test_item_{i}():\n    assert basket({i}) == {(i + 1) * 2}\n" for i in range(50)
    )
    ctx = ask(scope_for(tmp_path, files), question, 32000)
    shown = sum(line % 3 == 1 for line in dict(ctx.lines_by_path)["test_many.py"])
    assert shown == usage_context._MAX_SENT - 2
    assert f"({shown}/50)" in ctx.notes[-1]
    assert ctx.notes[-1].endswith(f" e mais {shown - 8}")
    assert ctx.notes[-1].count("test_many.py") == 1


@pytest.mark.parametrize("question", QUESTIONS)
@pytest.mark.parametrize("budget", [2250, 2400, 3000])
def test_review_and_submission_label_their_own_selected_lines(tmp_path, monkeypatch, question, budget):
    from anaconda_harness import conversation

    approved, submitted = [], []

    def capture(prompt, settings, *, authorized=False, data_dir=None):
        assert authorized and len(approved) == 1 and prompt.size() <= budget
        submitted.append(prompt.sources)
        return "Offline.", None, {}

    monkeypatch.setattr(conversation.Prompt, "submit", capture)
    reply = Conversation().ask(question, ChatSettings(budget=budget), scope_for(tmp_path, BASE),
                               confirm=lambda ctx: approved.append(ctx) or True)
    reviewed, = approved
    sent, = submitted
    assert check_evidence(sent) <= check_evidence(reviewed)
    assert reply["source_notes"] == list(sent.notes)
    assert reply["selected"] == list(sent.paths)
    allowed = dict(reviewed.lines_by_path)
    for path, rows in sent.lines_by_path:
        assert path in allowed
        if allowed[path] is not None:
            assert rows is not None and set(rows) <= set(allowed[path])


def test_a_tentative_direct_citation_cannot_point_to_a_discarded_line():
    ctx = SimpleNamespace(lines_by_path=(("app.py", (1, 6, 8)),))
    site = usage_context._Site(SimpleNamespace(path="app.py"), {}, "", frozenset({2, 6, 8}), False)
    notes = usage_context._notes(ctx, "fee", [site], False)
    assert len(notes) == 1 and notes[0].endswith("app.py:6")


def test_labels_preserve_distinct_raw_paths_even_when_both_names_are_hidden():
    left, right = ("tests/test_ghp_" + s * 9 + ".py" for s in ("a1B2", "c4D5"))
    entries = [location(2, left), location(7, right)]
    report = indirect_tests.note("fee", indirect_tests._Reach([], entries, True))
    assert "ghp_" not in report
    assert report.endswith("[caminho oculto]:2 (charge), [caminho oculto]:7 (charge)")


def test_repeated_test_paths_cannot_inject_a_new_heading():
    path = "tests/test_one.py\n@@ injected"
    entries = [location(4, path), location(12, path)]
    report = indirect_tests.note("fee", indirect_tests._Reach([], entries, True))
    assert report.endswith(":4,12 (charge)")
    assert len(report.splitlines()) == 1 and "\n@@" not in report
