"""Follow an explicit package export only when it points to a stable definition."""
from pathlib import Path

import pytest

from anaconda_harness.conversation import ChatSettings, Conversation, GitScope, Prompt
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.retrieval import search_index
from anaconda_harness.snapshot import inventory


TARGET = "shop/calc.py"
CALLER = "shop/app.py"
PACKAGE = "shop/__init__.py"
QUESTION = "Explain total() in shop/calc.py for `checkout`"
EXPORT = "from .calc import total as price\n"


def project(root: Path, package, caller, extra=None):
    repo = root / "repo"
    fixture_repository(repo, {
        TARGET: "def total(): return 17\n",
        "shop/other.py": "def total(): return 99\n",
        PACKAGE: package, CALLER: caller, **(extra or {}),
    }, "Package export fixture [skip ci]")
    return GitScope(repo, ".", root / "profile")


def check(scope, expected):
    index = inventory(scope.location, ".")
    for query in ("checkout", "calls:checkout", "callers:total"):
        results = search_index(index, query)["results"]
        edges = [edge for row in results for edge in row["relations"]]
        assert any(edge["source_path"] == CALLER and edge["target_path"] == TARGET
                   and edge["target_line"] == 1 for edge in edges) is expected
        assert not any(edge["target_path"] == PACKAGE for edge in edges)
    preview = Conversation().preview(QUESTION, ChatSettings(budget=3200), scope)
    selection = dict(preview.lines_by_path)
    assert (CALLER in selection) is expected
    assert (PACKAGE in selection) is expected
    return selection


@pytest.mark.parametrize("caller", [
    "from . import price as fee\ndef checkout(): return fee()\n",
    "from shop import price\ndef checkout(): return price()\n",
    "def checkout():\n    from shop import price\n    return price()\n",
    "import shop as store\ndef checkout(): return store.price()\n",
    "import shop\ndef checkout(): return shop.price()\n",
])
def test_package_reexport_resolves_to_the_file_and_includes_only_its_import(tmp_path, caller):
    package = "from .calc import (\n    total as price,\n    total as other,\n)\nVERSION = 1\n"
    selection = check(project(tmp_path, package, caller), True)
    assert selection[PACKAGE] == (1, 2, 4)
    assert selection[CALLER] == tuple(range(1, len(caller.splitlines()) + 1))


@pytest.mark.parametrize("package, expected", [
    ("from .other import total as price\n", False),
    (EXPORT + "price = other\n", False),
    ("if enabled:\n    " + EXPORT, False),
    (EXPORT + "from .other import *\n", False),
    (EXPORT + "from .other import total as price\n", False),
    ("from . import calc\ncalc.total = replacement\n" + EXPORT, False),
    (EXPORT + "from . import calc\ncalc.total = replacement\n", True),
    ("from . import price\n", False),
])
def test_only_an_unambiguous_capture_reaches_the_original_function(tmp_path, package, expected):
    check(project(tmp_path, package, "from shop import price\ndef checkout(): return price()\n"), expected)


@pytest.mark.parametrize("source, expected", [
    ("import shop as s\ns.price = other\nfrom shop import price\ndef checkout(): return price()", False),
    ("from shop import price\nimport shop as s\ns.price = other\ndef checkout(): return price()", True),
    ("import shop as s\nimport shop\ns.price = other\ndef checkout(): return shop.price()", False),
    ("from shop import price\ndef checkout(price): return price()", False),
    ("from shop import price\ndef checkout(): return [price() for price in rows]", False),
])
def test_package_rebinding_and_local_shadowing(tmp_path, source, expected):
    check(project(tmp_path, EXPORT, source + "\n"), expected)


def test_package_and_caller_are_one_budget_choice(tmp_path, monkeypatch):
    def no_send(*args, **kwargs):
        pytest.fail("preview attempted a send")

    monkeypatch.setattr(Prompt, "submit", no_send)
    scope = project(tmp_path, EXPORT, "from shop import price\ndef checkout(): return price()\n")
    chat = Conversation()
    full = chat.preview(QUESTION, ChatSettings(), scope)
    assert set(dict(full.lines_by_path)) == {TARGET, CALLER, PACKAGE}
    tight = chat.preview(QUESTION, ChatSettings(budget=full.prompt_bytes - 1), scope)
    assert set(dict(tight.lines_by_path)) == {TARGET}
    assert not chat.history and chat.context is None and not scope.profile.exists()


@pytest.mark.parametrize("package, extra", [
    (EXPORT + "import shop as store\nstore.price = other\n", {}),
    (EXPORT, {"shop/price.py": "def total(): return 42\n"}),
    (EXPORT, {"src/shop/__init__.py": "from .other import total as price\n"}),
    ("from .api import price\n", {"shop/api.py": EXPORT}),
])
def test_replaced_or_ambiguous_exports_and_chains_are_not_inferred(tmp_path, package, extra):
    check(project(tmp_path, package, "from shop import price\ndef checkout(): return price()\n", extra), False)


def test_follow_up_fits_and_restores_the_approved_call_and_import_together(tmp_path, monkeypatch):
    scope = project(tmp_path, EXPORT, "from shop import price\ndef checkout(): return price()\n")
    chat, settings = Conversation(), ChatSettings(budget=2800)
    approvals, sent = [], []

    def capture(prompt, *args, **kwargs):
        sent.append(prompt.text)
        return "OK", None, {}

    monkeypatch.setattr(Prompt, "submit", capture)
    first = chat.ask(QUESTION, settings, scope, confirm=lambda context: approvals.append(context) or True)
    assert set(first["selected"]) == {TARGET, PACKAGE, CALLER}
    assert "from .calc import total as price" in sent[-1]
    original = chat.context
    padding = settings.budget - first["prompt_bytes"] + len(QUESTION.encode()) + 1
    assert chat.ask("x" * padding, settings, scope)["selected"] == [TARGET]
    assert "return price()" not in sent[-1] and "import total as price" not in sent[-1]
    assert set(chat.ask("Why?", settings, scope)["selected"]) == {TARGET, PACKAGE, CALLER}
    assert len(approvals) == 1 and chat.context is original
    assert sent[-1].count("@@ shop/__init__.py") == 1


def test_withheld_package_cannot_leave_a_partial_call_site(tmp_path, monkeypatch):
    from anaconda_harness import conversation

    scope = project(tmp_path, EXPORT, "from shop import price\ndef checkout(): return price()\n")
    original = conversation.privacy_flags
    monkeypatch.setattr("anaconda_harness.privacy.privacy_flags", lambda files: [PACKAGE] if PACKAGE in files else original(files))
    selected = Conversation().preview(QUESTION, ChatSettings(), scope).lines_by_path
    assert set(dict(selected)) == {TARGET}


def test_reexport_evidence_is_only_for_calls_in_the_prompt(tmp_path):
    source = ("from shop import price as indirect\nfrom .calc import total as direct\ndef checkout():\n"
              "    indirect('" + "x" * 2100 + "')\n    return direct()\n")
    scope = project(tmp_path, EXPORT, source)
    preview = Conversation().preview(QUESTION, ChatSettings(), scope)
    selected = dict(preview.lines_by_path)
    assert selected[CALLER] == (2, 3, 5)
    assert PACKAGE not in selected


@pytest.mark.parametrize("question", [
    "Explain total() for `checkout` in shop/calc.py 🍏",
    "Confira total() para `checkout` no arquivo `shop/calc.py`.",
])
def test_quoted_caller_before_the_path_keeps_the_explicit_definition_and_import(tmp_path, question):
    scope = project(tmp_path, "from .calc import total as preço\n",
                    "from . import preço\ndef checkout(): return preço()\n")
    first = Conversation().preview(QUESTION, ChatSettings(), scope)
    last = Conversation().preview(question, ChatSettings(), scope)
    assert set(dict(first.lines_by_path)) == {TARGET, PACKAGE, CALLER}
    assert last.lines_by_path == first.lines_by_path


@pytest.mark.parametrize("package, proof", [
    ("from .calc import total as base\nprice = base\nVERSION = 2\n", (1, 2)),
    ("from . import calc\nrates = calc\nprice: object = (\n    rates.total\n)\ncalc.total = None\n", (1, 2, 3, 4, 5)),
    ("from .calc import total as base\nfrom . import calc\ncalc.total = None\nprice = base\n", (1, 4)),
    ("from . import calc\nrates = calc\nrates.total = None\nprice = calc.total\n", ()),
    ("from .calc import total as base\nprice = base\nif enabled: price = None\n", ()),
    ("from .calc import total as base\nprice = base\nimport shop as store\nstore.price = None\n", ()),
    ("from .other import total as base\nprice = base\n", ()),
])
def test_assignment_exports_preserve_only_the_captured_binding(tmp_path, package, proof):
    caller = "from . import price as fee\ndef checkout():\n    callback = fee\n    return callback()\n"
    selection = check(project(tmp_path, package, caller), bool(proof))
    if proof:
        assert selection[PACKAGE] == proof and selection[CALLER] == (1, 2, 3, 4)


@pytest.mark.parametrize("extra", [
    {"shop/price.py": "def price(): return 11\n"},
    {"src/shop/__init__.py": "from .other import total as price\n"},
])
def test_assignment_does_not_override_competing_package_paths(tmp_path, extra):
    package = "from .calc import total as base\nprice = base\n"
    caller = "from shop import price\ndef checkout(): return price()\n"
    check(project(tmp_path, package, caller, extra), False)


@pytest.mark.parametrize("copies, expected", [(15, True), (16, False)])
def test_assignment_limit_covers_both_package_and_caller(tmp_path, copies, expected):
    assignments = "".join(f"f{i + 1} = f{i}\n" for i in range(copies))
    package = f"from .calc import total as f0\n{assignments}"
    caller = f"import shop as store\ndef checkout():\n    shop_alias = store\n    return shop_alias.f{copies}()\n"
    selection = check(project(tmp_path, package, caller), expected)
    if expected:
        assert selection[PACKAGE] == tuple(range(1, copies + 2))


@pytest.mark.parametrize("initializer, proof", [
    ("from .calc import total as temp\nprice = temp\ndel temp\n", (1, 2)),
    ("from . import calc as temp\nns = temp\ntemp = None\nprice = ns.total\n", (1, 2, 4)),
    ("from .calc import total as f\ntemp = f\nprice = temp\ntemp = None\n", (1, 2, 3)),
    ("from .calc import total as temp\ntemp = None\nprice = temp\n", ()),
    ("from . import calc as temp\nprice = temp.total\ntemp.total = None\ndel temp\n", (1, 2)),
    ("from . import calc as temp\ntemp.total = None\nprice = temp.total\ndel temp\n", ()),
    ("from . import calc\nfrom . import calc as temp\ntemp.total = None\ndel temp\nprice = calc.total\n", ()),
    ("from . import calc\ntemp = calc\ntemp.total = None\ntemp = None\nprice = calc.total\n", ()),
    ("from . import calc\ntemp = calc\nif enabled: temp.total = None\ndel temp\nprice = calc.total\n", ()),
    ("from . import calc, other\ntemp = calc\ntemp = other\ntemp.total = None\nprice = calc.total\n", (1, 5)),
    ("from . import calc, other\ntemp = other\ntemp = calc\ntemp.total = None\nprice = calc.total\n", ()),
    ("from .calc import total as temp\nif enabled: temp = None\nprice = temp\n", ()),
    ("from .calc import total as temp\nprice = temp\ndel price\n", ()),
    ("from .other import total\nfrom . import calc as shop\nimport shop.other\nprice = shop.total\n", ()),
    ("from . import calc as shop\nimport shop.other as info\nprice = shop.total\n", (1, 3)),
    ("from . import other as temp\ntemp.total = None\nfrom . import calc as temp\nprice = temp.total\n", (3, 4)),
    ("from . import calc, other\ntemp = calc\nif flag: temp = other\ntemp.total = None\nprice = calc.total\n", ()),
    ("from . import calc, other\ntemp = other\nif flag: temp = calc\ntemp.total = None\nprice = calc.total\n", ()),
    ("from . import calc, other\ntemp = calc\nif flag: temp = other\ntemp.unit = 1\nprice = calc.total\n", (1, 5)),
    ("from . import calc, other\ntemp = calc\nif flag: temp = other\n"
     "temp = other\ntemp.total = None\nprice = calc.total\n", (1, 6)),
    ("from . import calc, other\ntemp = calc\nif flag: temp = other\n"
     "saved = temp\nsaved.total = None\nprice = calc.total\n", ()),
    ("import shop.calc\nprice = shop.calc.total\ndel shop\n", (1, 2)),
    ("import shop.calc\nshop = None\nprice = shop.calc.total\n", ()),
    ("import shop.calc\nimport shop.other\nprice = shop.calc.total\n", (1, 3)),
])
def test_initializer_capture_uses_the_binding_live_at_that_statement(tmp_path, initializer, proof):
    caller = "from shop import price\ndef checkout(): return price()\n"
    selected = check(project(tmp_path, initializer, caller), bool(proof))
    if proof:
        assert selected[PACKAGE] == proof


@pytest.mark.parametrize("last, expected", [
    ("price = p17.total", False),
    ("p17.total = None\nprice = p0.total", False),
    ("p17.unit = None\nprice = p0.total", True),
    ("price = p0.total\np17.total = None", True),
])
def test_long_module_chain_cannot_prove_a_call_but_can_disprove_one(tmp_path, last, expected):
    copies = "".join(f"p{i + 1} = p{i}\n" for i in range(17))
    package = f"from . import calc as p0\n{copies}{last}\n"
    selected = check(project(tmp_path, package, "from shop import price\ndef checkout(): return price()\n"), expected)
    if expected:
        assert selected[PACKAGE] == (1, 20 if last.startswith("p17") else 19)


def test_importing_a_child_already_loaded_its_package_export(tmp_path):
    caller = ("import shop.calc\nshop.calc.total = None\nfrom shop import price\n"
              "def checkout(): return price()\n")
    selected = check(project(tmp_path, EXPORT, caller), True)
    assert selected[PACKAGE] == (1,)
