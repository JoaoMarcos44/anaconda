"""Use spare notice space for call evidence without changing the approved scope."""
import pytest

from anaconda_harness import conversation, partial_sources, usage_context
from anaconda_harness.chat_prompt import _within_confirmed
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.experiment_data import fixture_repository


FILES = {
    "fees.py": "def fee(n):\n    return n + 3\n",
    "cart.py": "from fees import fee\n\ndef cost(n):\n    return fee(n) * 2\n",
    "tests/test_cart.py": "from cart import cost\n\ndef test_cart():\n    assert cost(3) == 12\n",
}
QUESTIONS = ["Quais testes cobrem fee()?", "Which tests cover fee()?"]


def project(root, files=FILES, folder="."):
    fixture_repository(root / "repo", files, "Charges")
    return GitScope(root / "repo", folder, root / "profile")


def prepare(scope, question, budget):
    _, _, prompt, size = Conversation()._prepare(question, ChatSettings(budget=budget), scope)
    assert prompt.size() == size <= budget
    return prompt.sources


def select_for(scope, question):
    revision = scope.revision()
    index = conversation._index(revision)

    def choose(budget):
        context = partial_sources._usage_context(index, revision, budget, (), question)
        assert context.size_bytes == len(context.text.encode("utf8")) <= budget
        context.check_privacy()
        return context

    return choose


@pytest.mark.parametrize("question", QUESTIONS)
def test_a_small_prompt_can_show_the_call_before_a_test_fits(tmp_path, question):
    scope = project(tmp_path)
    ctx = prepare(scope, question, 2000)
    assert ctx.lines_by_path == (("cart.py", (3, 4)),)
    assert "return fee(n) * 2" in ctx.text
    assert ctx.notes == ("nenhum teste do escopo chama diretamente: fee",
                         "caminhos indiretos para fee nas fontes (0/1)")
    assert "test_cart.py" not in ctx.text


@pytest.mark.parametrize("question", QUESTIONS)
def test_only_a_complete_path_can_gain_a_citation(tmp_path, question):
    scope = project(tmp_path)
    ctx = prepare(scope, question, 2150)
    assert ctx.lines_by_path == (("cart.py", (3, 4)), ("tests/test_cart.py", (3, 4)))
    assert ctx.notes[-1].endswith("tests/test_cart.py:4 (cost)")
    previous = ctx
    for paths in (("cart.py",), ()):
        current = previous.fallback_context
        assert current.paths == paths and _within_confirmed(current, previous)
        assert current.notes[-1].endswith("(0/1)") and "test_cart.py" not in current.text
        assert current.size_bytes < previous.size_bytes
        previous = current
    assert previous.fallback_context is None


@pytest.mark.parametrize("question", QUESTIONS)
def test_the_first_call_and_both_notices_fit_to_the_last_utf8_byte(tmp_path, question):
    files = {p.replace("cart.py", "cartão.py"): text.replace("from cart ", "from cartão ")
             for p, text in FILES.items()}
    select = select_for(project(tmp_path, files), question)
    first = select(300)
    assert first.paths == ("cartão.py",) and first.notes[-1].endswith("(0/1)")
    assert len(first.text) < first.size_bytes
    less = select(first.size_bytes - 1)
    assert less.paths == () and first.notes == less.notes
    assert select(first.size_bytes).selection_id == first.selection_id


@pytest.mark.parametrize("question", QUESTIONS)
def test_a_larger_limit_never_drops_the_first_link_or_the_only_test(tmp_path, question):
    select = select_for(project(tmp_path), question)
    seen = set()
    counts = set()
    for cap in range(160, 1050, 13):
        context = select(cap)
        sent = {(p, n) for p, lines in context.lines_by_path for n in lines}
        assert seen <= sent
        seen = sent
        counts.add(len(context.paths))
        assert ("tests/test_cart.py:4" in context.text) == (("tests/test_cart.py", 4) in sent)
    assert counts == {0, 1, 2, 3}


@pytest.mark.parametrize("limit", [0, 1])
def test_spare_bytes_cannot_override_the_site_limit(tmp_path, monkeypatch, limit):
    monkeypatch.setattr(usage_context, "_MAX_SENT", limit)
    ctx = prepare(project(tmp_path), QUESTIONS[0], 2200)
    assert len(ctx.paths) == limit and ctx.notes[-1].endswith("(0/1)")
    assert "test_cart.py" not in ctx.text


@pytest.mark.parametrize("path", FILES)
def test_a_blocked_file_cannot_reenter_through_the_extra_space(tmp_path, path):
    files = {**FILES, path: FILES[path] + "TOKEN = 'ghp_" + "a1B2" * 9 + "'\n"}
    select = select_for(project(tmp_path, files), QUESTIONS[1])
    for budget in (280, 350, 450, 510):
        ctx = select(budget)
        while ctx:
            ctx.check_privacy()
            assert path not in ctx.paths and "ghp_" not in ctx.text
            assert f"arquivos fora das fontes por possível segredo: {path}" in ctx.notes
            if path != "fees.py":
                assert "test_cart.py:4" not in ctx.text
            ctx = ctx.fallback_context


@pytest.mark.parametrize("question", QUESTIONS)
def test_a_longer_call_whose_citation_does_not_fit_cannot_displace_a_short_test(tmp_path, question):
    first = "tests/test_a_longer_name.py"
    files = {**FILES, first: "from cart import cost\n\ndef test_very_long_name():\n"
                             "    assert cost(999999999999) == 2000000000004\n"}
    select = select_for(project(tmp_path, files), question)
    for budget in (390, 400, 415, 430):
        ctx = select(budget)
        assert ctx.paths == ("cart.py", "tests/test_cart.py")
        assert ctx.notes[-1].endswith("(1/2) · tests/test_cart.py:4 (cost)")
        assert first not in ctx.text
    for budget in (570, 690, 700, 765):
        ctx = select(budget)
        assert ctx.notes[-1].endswith(f"{first}:4 (cost), tests/test_cart.py:4 (cost)")
        assert {"cart.py", first, "tests/test_cart.py"} <= set(ctx.paths)


@pytest.mark.parametrize("question", QUESTIONS)
def test_an_extra_test_needs_every_step_of_the_way(tmp_path, question):
    files = {"fees.py": FILES["fees.py"], "cart.py": FILES["cart.py"],
             "shop.py": "from cart import cost\n\ndef buy(n):\n    return cost(n) + 1\n",
             "tests/test_shop.py": "from shop import buy\n\ndef test_buy():\n    assert buy(3) == 13\n"}
    select = select_for(project(tmp_path, files), question)
    for budget, paths in [(300, ("cart.py",)), (400, ("cart.py", "shop.py"))]:
        ctx = select(budget)
        assert ctx.paths == paths and ctx.notes[-1].endswith("(0/1)")
        assert "test_shop" not in ctx.text
    ctx = select(480)
    assert ctx.paths == ("cart.py", "shop.py", "tests/test_shop.py")
    assert ctx.notes[-1].endswith("tests/test_shop.py:4 (buy)")


@pytest.mark.parametrize("question", QUESTIONS)
def test_the_partial_scope_notice_is_reserved_in_every_selection(tmp_path, question):
    files = {"lib/" + p: text for p, text in FILES.items()}
    files["tests/test_elsewhere.py"] = "from lib.fees import fee\ndef test_other(): fee(4)\n"
    select = select_for(project(tmp_path, files, "lib"), question)
    for budget in (220, 300, 320, 350, 400, 450, 500):
        ctx = select(budget)
        assert "o escopo é só lib: o resto do projeto não foi lido" in ctx.notes
        assert "test_elsewhere" not in ctx.text
        assert all(p.startswith("lib/") for p in ctx.paths)
        assert ("lib/tests/test_cart.py:4 (cost)" in ctx.text) == ("lib/tests/test_cart.py" in ctx.paths)
    assert "lib/tests/test_cart.py" in ctx.paths
