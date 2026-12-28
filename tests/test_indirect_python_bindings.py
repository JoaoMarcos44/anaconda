"""A unique spelling does not establish that a Python test calls the target."""
import pytest

from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.experiment_data import fixture_repository

FLOOR = "def floor(n):\n    return max(0, n)\n"
QUOTE = "from values import floor\n\ndef quote(n):\n    return floor(n) + 1\n"
CHECK = "from estimate import quote\n\ndef test_quote():\n    assert quote(-5) == 1\n"
TEST_PATH = "tests/test_estimate.py"


def _ask(tmp_path, helper, test, query, extra=None):
    files = {"values.py": FLOOR, "estimate.py": helper, TEST_PATH: test, **(extra or {})}
    fixture_repository(tmp_path / "store", files, "Estimate")
    scope = GitScope(tmp_path / "store", ".", tmp_path / "profile")
    prompt = Conversation()._prepare(query, ChatSettings(budget=3000), scope)[2]
    assert prompt.size() <= 3000
    assert "return max(0, n)" in prompt.text
    return prompt.sources


@pytest.mark.parametrize("question", ["Which tests cover floor()?", "Quais testes cobrem floor()?"])
@pytest.mark.parametrize("helper, test", [
    pytest.param("def quote(floor):\n    return floor(-5) + 1\n", CHECK.replace("quote(-5)", "quote(lambda n: 0)"),
                 id="parameter-in-caller"),
    pytest.param(QUOTE, "def test_stub(quote):\n    assert quote(2) == 4\n", id="fixture-in-test"),
    pytest.param(QUOTE.replace("from values", "from math"), CHECK.replace("== 1", "== -4"), id="other-floor"),
    pytest.param(QUOTE, "from urllib.parse import quote\n\ndef test_escape():\n    assert quote('a b') == 'a%20b'\n",
                 id="other-quote"),
    pytest.param("def quote(n):\n    floor = abs\n    return floor(n) + 1\n", CHECK.replace("== 1", "== 6"), id="local-in-caller"),
    pytest.param(QUOTE, "def test_abs():\n    quote = abs\n    assert quote(-5) == 5\n", id="local-in-test"),
    pytest.param(QUOTE, "from estimate import quote\n\ndef test_shape():\n    assert callable(quote)\n",
                 id="function-as-an-argument"),
    pytest.param("from values import floor\n\ndef quote():\n    return floor\n",
                 "from estimate import quote\n\ndef test_shape():\n    assert callable(quote())\n", id="returned-function"),
    pytest.param(QUOTE, "def test_fake(fake):\n    assert fake.quote(3) == 1\n", id="unrelated-method"),
])
def test_unrelated_usage_cannot_prove_an_indirect_test(tmp_path, question, helper, test):
    src = _ask(tmp_path, helper, test, question)
    assert src.paths == ("values.py",)
    assert src.notes == ("nenhum teste do escopo chama diretamente: floor",)


@pytest.mark.parametrize("helper, test", [
    (QUOTE, CHECK),
    ("from values import floor as limit\n\ndef quote(n):\n    return limit(n) + 1\n",
     "from estimate import quote as cost\n\ndef test_cost():\n    assert cost(-5) == 1\n"),
    ("import values\n\ndef quote(n):\n    return values.floor(n) + 1\n",
     "import estimate\n\ndef test_cost():\n    assert estimate.quote(-5) == 1\n"),
    (QUOTE, "def test_cost():\n    from estimate import quote\n    assert quote(-5) == 1\n"),
])
def test_a_real_call_survives_ambiguous_mentions_in_other_tests(tmp_path, helper, test):
    noise = {
        "tests/test_display.py": "def test_display(quote):\n    assert quote(3) == 5\n",
        "tests/test_string.py": "from urllib.parse import quote\ndef test_string():\n    assert quote(' ') == '%20'\n",
    }
    src = _ask(tmp_path, helper, test, "Quais testes cobrem floor()?", noise)
    assert set(src.paths) == {"values.py", "estimate.py", TEST_PATH}
    assert helper.splitlines()[-1] in src.text and test.splitlines()[-1] in src.text
    assert src.notes[-1] == f"testes que chegam a floor por quem a chama: {TEST_PATH}:{len(test.splitlines())} (quote)"


def test_a_shadowed_intermediate_cannot_join_two_real_endpoint_calls(tmp_path):
    bridge = "def invoice(quote):\n    return quote(-5)\n"
    test = "from bridge import invoice\n\ndef test_invoice():\n    assert invoice(abs) == 5\n"
    src = _ask(tmp_path, QUOTE, test, "Which tests cover floor()?", {"bridge.py": bridge})
    assert src.paths == ("values.py",)
    assert all("test_invoice" not in note for note in src.notes)


@pytest.mark.parametrize("invocation, line", [
    ("from estimate import quote\nassert quote(-5) == 1\n", 2),
    ("from estimate import quote as amount\nassert 1 == amount(-5)\n", 2),
    ("import estimate as pricing\nassert pricing.quote(-5) == 1\n", 2),
    ("from estimate import quote\nassert callable(quote)\nassert quote(-5) == 1\n", 3),
    ("from estimate import quote\nquote(-5)\n", 2),
])
def test_a_module_level_test_needs_a_resolved_call_and_points_at_that_line(tmp_path, invocation, line):
    src = _ask(tmp_path, QUOTE, invocation, "Which tests cover floor()?")
    assert set(src.paths) == {"values.py", "estimate.py", TEST_PATH}
    assert invocation.splitlines()[line - 1] in src.text
    assert src.notes[-1].endswith(f"{TEST_PATH}:{line} (quote)")


@pytest.mark.parametrize("example", [
    "from estimate import quote\nassert callable(quote)\n",
    "from estimate import quote\nassert (lambda: quote(1)) is not None\n",
    "from urllib.parse import quote\nassert quote(' ') == '%20'\n",
    "from estimate import quote\nquote = abs\nassert quote(-5) == 5\n",
    "import estimate\nestimate.quote = abs\nassert estimate.quote(-5) == 5\n",
    "assert quote(-5) == 1\nfrom estimate import quote\n",
    "from estimate import quote\nif False:\n    assert quote(0) == 1\n",
])
def test_unverified_module_expressions_do_not_connect_a_test(tmp_path, example):
    src = _ask(tmp_path, QUOTE, example, "Which tests cover floor()?")
    assert src.paths == ("values.py",)
    assert src.notes == ("nenhum teste do escopo chama diretamente: floor",)


@pytest.mark.parametrize("question", ["Which tests cover floor()?", "Quais testes cobrem floor()?"])
@pytest.mark.parametrize("imports,body,line", [
    pytest.param("from estimate import quote", "assert callable(quote)\nassert quote(-5) == 1", 5, id="reference"),
    pytest.param("from estimate import quote", "price = quote\nassert price(-5) == 1", 5, id="assignment"),
    pytest.param("from estimate import quote as price", "assert callable(price)\nassert price(-5) == 1", 5,
                 id="import-alias"),
    pytest.param("import estimate as costs", "assert callable(costs.quote)\nassert costs.quote(-5) == 1", 5,
                 id="attribute"),
    pytest.param("import estimate as costs", "assert callable(costs.quote)\nassert (costs\n        .quote(-5)) == 1",
                 6, id="wrapped-attribute"),
    pytest.param("from estimate import quote", "assert callable(quote)\nassert quote(\n    -5\n) == 1", 5,
                 id="wrapped-arguments"),
    pytest.param("from estimate import quote", "assert callable(quote)\nassert quote(-5) == quote(-4)\n"
                 "assert quote(-6) == 1", 5, id="first-real-call"),
    pytest.param("from estimate import quote\nfrom urllib.parse import quote as escape",
                 "assert escape(' ') == '%20'\nassert quote(-5) == 1", 6, id="other-function"),
])
def test_named_test_points_to_the_resolved_callee_in_the_excerpt(tmp_path, question, imports, body, line):
    test = imports + "\n\ndef test_quote():\n    " + body.replace("\n", "\n    ") + "\n"
    src = _ask(tmp_path, QUOTE, test, question)
    assert src.notes[-1].endswith(f"{TEST_PATH}:{line} (quote)")
    assert line in dict(src.lines_by_path)[TEST_PATH]
    assert f"{line}|{test.splitlines()[line - 1]}" in src.text


@pytest.mark.parametrize("mention", [
    "assert floor == 7", "assert callable(floor)", "assert floor(-5) == 0",
])
def test_a_fixture_with_the_target_name_cannot_hide_an_indirect_call(tmp_path, mention):
    test = f"from estimate import quote\n\ndef test_price(floor):\n    {mention}\n    assert quote(-5) == 1\n"
    src = _ask(tmp_path, QUOTE, test, "Which tests cover floor()?")
    assert src.notes == ("nenhum teste do escopo chama diretamente: floor",
                         f"testes que chegam a floor por quem a chama: {TEST_PATH}:5 (quote)")
    assert set(src.paths) == {"values.py", "estimate.py", TEST_PATH}
    assert "return floor(n) + 1" in src.text
    assert "assert quote(-5) == 1" in src.text
    assert src.text.count("def test_price(floor):") == 1


def test_real_direct_call_wins_over_indirect_call_in_the_same_test(tmp_path):
    test = ("from values import floor\nfrom estimate import quote\n\ndef test_estimate():\n"
            "    assert quote(-5) == 1\n    assert floor(-5) == 0\n")
    src = _ask(tmp_path, QUOTE, test, "Which tests cover floor()?")
    assert src.notes == ()
    assert src.paths == ("values.py", TEST_PATH)
    assert "assert floor(-5) == 0" in src.text


@pytest.mark.parametrize("setup,mention", [
    ("", "assert service.floor(5) == 6"),
    ("from math import floor\n", "assert floor(1.5) == 1"),
])
def test_a_tentative_direct_match_does_not_hide_a_proven_route(tmp_path, setup, mention):
    test = (f"from estimate import quote\n{setup}\ndef test_price(service):\n    {mention}\n"
            "    assert quote(-5) == 1\n")
    src = _ask(tmp_path, QUOTE, test, "Quais testes cobrem floor()?")
    last = len(test.splitlines())
    loose, via = src.notes
    assert loose == f"usos achados só pelo nome, sem prova do destino: {TEST_PATH}:{last - 1}"
    assert via == f"testes que chegam a floor por quem a chama: {TEST_PATH}:{last} (quote)"
    assert "return floor(n) + 1" in src.text
    assert src.text.count("assert quote(-5) == 1") == 1
    assert src.paths.count(TEST_PATH) == 1


@pytest.mark.parametrize("expr,line", [
    ("assert (pricing\n        .quote(-2)) == 1", 4),
    ("assert 1 == (pricing\n             .quote(-5))", 4),
    ("assert (pricing\n        .quote(\n            -7)) == 1", 4),
])
def test_module_assertion_uses_the_member_line_of_a_wrapped_call(tmp_path, expr, line):
    test = "import estimate as pricing\nassert callable(pricing.quote)\n" + expr + "\n"
    src = _ask(tmp_path, QUOTE, test, "Which tests cover floor()?")
    assert src.notes[-1].endswith(f"{TEST_PATH}:{line} (quote)")
    assert line in dict(src.lines_by_path)[TEST_PATH]
    assert f"{line}|{test.splitlines()[line - 1]}" in src.text
    assert "return floor(n) + 1" in src.text
