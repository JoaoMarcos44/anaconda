"""Dependencies include a package reexport only when the call can be proved."""
import pytest

from anaconda_harness import conversation, cross_file
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.experiment_data import fixture_repository


APP = "shop/app.py"
PACKAGE = "shop/__init__.py"
IMPLEMENTATION = "shop/calc.py"
QUESTION = "Por que checkout() em `shop/app.py` devolve 17?"
PADDING = "".join(f"# unrelated padding {number}\n" for number in range(180))
EXPORT = "from .calc import total as price\n"


def project(tmp_path, caller, package=EXPORT, extra=None, scope="."):
    repo = tmp_path / "repo"
    fixture_repository(repo, {
        APP: caller + PADDING,
        PACKAGE: package + PADDING,
        IMPLEMENTATION: "def total():\n    return 17\n" + PADDING,
        **(extra or {}),
    }, "Synthetic reexport")
    return GitScope(repo, scope, tmp_path / "profile")


def context(scope, budget=6000):
    return conversation._build_context(scope.revision(), budget, conversation._question_target(QUESTION), question=QUESTION)


@pytest.mark.parametrize("caller", [
    "from shop import price\ndef checkout():\n    return price()\n",
    "from . import price as amount\ndef checkout():\n    return amount()\n",
    "import shop\ndef checkout():\n    return shop.price()\n",
])
def test_direct_reexport_shows_import_and_actual_definition(tmp_path, caller):
    scope = project(tmp_path, caller)
    result = context(scope)
    preview = Conversation().preview(QUESTION, ChatSettings(budget=6000), scope)
    assert preview.lines_by_path == result.lines_by_path
    lines = dict(result.lines_by_path)
    assert set(lines) == {APP, PACKAGE, IMPLEMENTATION}
    assert 1 in lines[APP] and 1 in lines[PACKAGE] and {1, 2} <= set(lines[IMPLEMENTATION])
    assert EXPORT.strip() in result.text and "return 17" in result.text
    assert "unrelated padding" not in result.text


@pytest.mark.parametrize("caller, package, extra", [
    ("from shop import price\ndef checkout(price):\n    return price()\n", EXPORT, {}),
    ("from shop import price\ndef checkout():\n    price = lambda: 19\n    return price()\n", EXPORT, {}),
    ("from shop import price\nprice = lambda: 19\ndef checkout():\n    return price()\n", EXPORT, {}),
    ("from shop import price\ndef checkout():\n    return price()\n", EXPORT + "price = lambda: 19\n", {}),
    ("import shop\nshop.price = lambda: 19\ndef checkout():\n    return shop.price()\n", EXPORT, {}),
    ("from shop import price\ndef checkout():\n    return price()\n", EXPORT,
     {"shop/price.py": "def price(): return 19\n"}),
    ("from shop import price\ndef checkout():\n    return price()\n", "from .api import price\n",
     {"shop/api.py": "from .calc import total as price\n"}),
    ("from shop import price\ndef checkout():\n    return price()\n", EXPORT,
     {"src/shop/__init__.py": EXPORT, "src/shop/calc.py": "def total(): return 23\n"}),
    ("from shop import price\ndef checkout():\n    return price()\n", EXPORT + "from .other import total as price\n",
     {"shop/other.py": "def total(): return 23\n"}),
    ("from shop import price\ndef checkout():\n    return price()\n", "from .calc import *\n", {}),
    ("from shop import price\ndef checkout():\n    return price()\n", "if enabled:\n    " + EXPORT, {}),
    ("from shop import price\ndef checkout():\n    return price\n", EXPORT, {}),
    ("from shop import price\ndef checkout():\n    return price()\n", EXPORT,
     {IMPLEMENTATION: "def total(): return 17\ndef total(): return 61\n"}),
])
def test_ambiguous_or_shadowed_reexports_never_claim_the_implementation(tmp_path, caller, package, extra):
    result = context(project(tmp_path, caller, package, extra))
    assert IMPLEMENTATION not in result.paths and "return 17" not in result.text


@pytest.mark.parametrize("withheld", [PACKAGE, IMPLEMENTATION])
def test_private_evidence_is_not_sent(tmp_path, monkeypatch, withheld):
    flags = cross_file.privacy_flags
    monkeypatch.setattr(cross_file, "privacy_flags",
                        lambda files: [withheld] if withheld in files else flags(files))
    result = context(project(tmp_path, "from shop import price\ndef checkout():\n    return price()\n"))
    assert withheld not in result.paths
    assert IMPLEMENTATION not in result.paths


def test_reexport_respects_the_global_dependency_file_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(cross_file, "MAX_FILES", 1)
    result = context(project(tmp_path, "from shop import price\ndef checkout():\n    return price()\n"))
    assert len(result.paths) <= 2
    assert IMPLEMENTATION not in result.paths


def test_file_scope_never_reads_or_includes_other_files(tmp_path):
    result = context(project(tmp_path, "from shop import price\ndef checkout():\n    return price()\n", scope=APP))
    assert result.paths == (APP,)


def test_forwarder_and_definition_are_one_budget_choice(tmp_path):
    scope = project(tmp_path, "from shop import price\ndef checkout():\n    return price()\n")
    full = context(scope)
    assert set(full.paths) == {APP, PACKAGE, IMPLEMENTATION}
    assert context(scope, full.size_bytes).text == full.text
    assert full.base_context.paths == (APP,)
    smaller = context(scope, full.size_bytes - 1)
    assert smaller.paths == (APP,) and smaller.size_bytes < full.size_bytes
    assert "from shop import price" in smaller.text


def test_shared_package_keeps_both_reexports_together(tmp_path):
    scope = project(tmp_path, "from shop import price, tax\ndef checkout(): return price() + tax()\n",
                    EXPORT + "from .fees import tax\n", {"shop/fees.py": "def tax(): return 2\n" + PADDING})
    result = context(scope)
    assert set(result.paths) == {APP, PACKAGE, IMPLEMENTATION, "shop/fees.py"}
    assert result.paths.count(PACKAGE) == 1
    assert dict(result.lines_by_path)[PACKAGE] == (1, 2)
    assert result.base_context.paths == (APP,)
    assert context(scope, result.size_bytes - 1).paths == (APP,)


def test_multiline_reexport_keeps_only_the_needed_binding(tmp_path):
    scope = project(tmp_path, "from shop import price\ndef checkout(): return price()\n",
                    "from .calc import (\n    unused,\n    total as price,\n)\n")
    result = context(scope)
    assert "total as price" in result.text and "unused" not in result.text
    assert "return 17" in result.text and "from shop import price" in result.text


@pytest.mark.parametrize("unit", ["files", "bytes"])
def test_secondary_read_shares_the_capture_limit(tmp_path, monkeypatch, unit):
    from anaconda_harness import snapshot

    caller = "from shop import price\ndef checkout(): return price()\n"
    scope = project(tmp_path, caller)
    original = cross_file.read_inventory
    seen = []

    def track(index, paths, **options):
        seen.extend(paths)
        return original(index, paths, **options)

    monkeypatch.setattr(cross_file, "read_inventory", track)
    if unit == "files":
        monkeypatch.setattr(snapshot, "MAX_FILES", 2)
    else:
        total = len((caller + PADDING + EXPORT + PADDING).encode("utf-8"))
        monkeypatch.setattr(snapshot, "MAX_TOTAL_BYTES", total)
    assert context(scope).paths == (APP,)
    assert PACKAGE in seen and IMPLEMENTATION not in seen


def test_shrinking_a_prompt_drops_and_restores_the_export_with_its_definition(tmp_path, monkeypatch):
    scope = project(tmp_path, "from shop import price\ndef checkout(): return price()\n")
    chat, settings = Conversation(), ChatSettings(budget=2800)
    approved, sent = [], []

    def capture(prompt, *args, **kwargs):
        sent.append(prompt.text)
        return "OK", None, {}

    monkeypatch.setattr(conversation.Prompt, "submit", capture)
    first = chat.ask(QUESTION, settings, scope, confirm=lambda ctx: approved.append(ctx) or True)
    assert set(first["selected"]) == {APP, PACKAGE, IMPLEMENTATION}
    padding = settings.budget - first["prompt_bytes"] + len(QUESTION.encode()) + 1
    assert chat.ask("x" * padding, settings, scope)["selected"] == [APP]
    assert "from .calc import" not in sent[-1] and "def total" not in sent[-1]
    assert set(chat.ask("Why?", settings, scope)["selected"]) == {APP, PACKAGE, IMPLEMENTATION}
    assert len(approved) == 1 and "from .calc import" in sent[-1] and "def total" in sent[-1]
