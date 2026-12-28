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
