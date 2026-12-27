"""A simple returned call can connect two explicit Python imports."""
import pytest

from anaconda_harness import conversation, cross_file
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.experiment_data import fixture_repository


APP = "shop/app.py"
COST = "shop/cost.py"
TAX = "shop/tax.py"
QUESTION = "Por que checkout() em `shop/app.py` devolve 17?"
PADDING = "".join(f"# unrelated padding {number}\n" for number in range(180))
APP_SOURCE = "from .cost import calc\ndef checkout():\n    return calc()\n"
COST_SOURCE = "from .tax import rate\ndef calc():\n    return rate()\n"
TAX_SOURCE = "def rate():\n    return 17\n"


def project(tmp_path, app=APP_SOURCE, cost=COST_SOURCE, tax=TAX_SOURCE, extra=None):
    repo = tmp_path / "repo"
    fixture_repository(repo, {
        APP: app + PADDING,
        COST: cost + PADDING,
        TAX: tax + PADDING,
        **(extra or {}),
    }, "Synthetic returned dependency")
    return GitScope(repo, ".", tmp_path / "profile")


def context(scope, budget=6000):
    return conversation._build_context(scope.revision(), budget, conversation._question_target(QUESTION), question=QUESTION)


def test_returned_call_keeps_both_imports_and_definitions_within_budget(tmp_path):
    scope = project(tmp_path)
    full = context(scope)
    preview = Conversation().preview(QUESTION, ChatSettings(budget=6000), scope)
    assert preview.lines_by_path == full.lines_by_path
    assert set(full.paths) == {APP, COST, TAX}
    lines = dict(full.lines_by_path)
    assert {1, 2, 3} <= set(lines[APP])
    assert {1, 2, 3} <= set(lines[COST])
    assert {1, 2} <= set(lines[TAX])
    assert "from .cost import calc" in full.text
    assert "from .tax import rate" in full.text
    assert "return 17" in full.text
    assert "unrelated padding" not in full.text

    assert context(scope, full.size_bytes).text == full.text
    smaller = context(scope, full.size_bytes - 1)
    assert set(smaller.paths) == {APP, COST}
    assert "return calc()" in smaller.text and "return rate()" in smaller.text
    assert "return 17" not in smaller.text


@pytest.mark.parametrize("app", [
    "from .cost import calc\ndef checkout(calc=lambda: 19): return calc()\n",
    "from .cost import calc\ndef checkout():\n    calc = lambda: 19\n    return calc()\n",
])
def test_shadowed_first_import_does_not_start_a_chain(tmp_path, app):
    result = context(project(tmp_path, app=app))
    assert COST not in result.paths and TAX not in result.paths
    assert "return 17" not in result.text


@pytest.mark.parametrize("cost", [
    "from .tax import rate\ndef calc(rate=lambda: 19): return rate()\n",
    "from .tax import rate\ndef calc():\n    rate = lambda: 19\n    return rate()\n",
    "from .tax import rate\nrate = lambda: 19\ndef calc(): return rate()\n",
])
def test_shadowed_second_import_does_not_extend_the_chain(tmp_path, cost):
    result = context(project(tmp_path, cost=cost))
    assert set(result.paths) == {APP, COST}
    assert "return 17" not in result.text


def test_ambiguous_second_import_does_not_select_a_definition(tmp_path):
    other = "shop/tax/__init__.py"
    result = context(project(tmp_path, extra={other: "def rate(): return 29\n" + PADDING}))
    assert set(result.paths) == {APP, COST}
    assert "return 17" not in result.text and "return 29" not in result.text


@pytest.mark.parametrize("tax", [
    "def rate(): return 17\ndef rate(): return 19\n",
    "def rate(): return 17\nrate = lambda: 19\n",
    "@decorate\ndef rate(): return 17\n",
    "rate = 17\n",
    "class rate:\n    value = 17\n",
])
def test_the_last_callable_must_be_a_unique_plain_function(tmp_path, tax):
    assert set(context(project(tmp_path, tax=tax)).paths) == {APP, COST}


def test_intermediate_calls_back_to_the_original_module_do_not_duplicate_it(tmp_path):
    cost = "from .app import checkout\ndef calc(): return checkout()\n"
    assert context(project(tmp_path, cost=cost)).paths == (APP, COST)


@pytest.mark.parametrize("withheld, expected", [(COST, {APP}), (TAX, {APP, COST})])
def test_private_dependency_is_not_included(tmp_path, monkeypatch, withheld, expected):
    flags = cross_file.privacy_flags
    monkeypatch.setattr(cross_file, "privacy_flags",
                        lambda files: [withheld] if withheld in files else flags(files))
    result = context(project(tmp_path))
    assert set(result.paths) == expected
    assert "return 17" not in result.text


def test_chain_stops_before_an_additional_import(tmp_path):
    detail = "shop/detail.py"
    tax = "from .detail import base\ndef rate():\n    return base()\n"
    result = context(project(tmp_path, tax=tax, extra={detail: "def base(): return 17\n" + PADDING}))
    assert set(result.paths) == {APP, COST, TAX}
    assert "return base()" in result.text
    assert detail not in result.paths and "return 17" not in result.text


def test_aliases_preserve_only_the_required_bindings(tmp_path):
    from anaconda_harness.chat_prompt import _within_confirmed

    app = "from shop.cost import calc as total\ndef checkout(): return total()\n"
    cost = ("from .tax import (\n    unused,\n    rate as fee,\n)\n"
            "def calc(): return fee()\n")
    result = context(project(tmp_path, app=app, cost=cost))
    assert set(result.paths) == {APP, COST, TAX}
    assert "calc as total" in result.text and "rate as fee" in result.text
    assert "return 17" in result.text and "unused" not in result.text
    smaller = result.fallback_context
    assert smaller and smaller.paths == (APP, COST)
    assert _within_confirmed(smaller, result) and "unused" not in smaller.text


@pytest.mark.parametrize("numbers", [(2, 3), (1, 2)])
def test_reduced_target_without_the_import_or_call_does_not_read_the_last_file(tmp_path, monkeypatch, numbers):
    revision = project(tmp_path).revision()
    source = APP_SOURCE + PADDING
    block = conversation._numbered_source("alvo", {
        "path": APP, "lines": [(n, source.splitlines()[n - 1]) for n in numbers],
    })
    target = conversation.SourceContext(revision, (APP,), block, numbers)
    read = cross_file.read_inventory

    def track(index, paths, **options):
        assert TAX not in paths
        return read(index, paths, **options)

    monkeypatch.setattr(cross_file, "read_inventory", track)
    result = conversation._cross_file_context(
        target, conversation._index(revision), revision, APP, source, "checkout", 6000, QUESTION)
    assert result.paths == (APP, COST)
    assert set(dict(result.lines_by_path)[APP]) <= set(numbers)
    assert "return 17" not in result.text


def test_prompt_shrinking_falls_back_one_definition_at_a_time(tmp_path, monkeypatch):
    scope = project(tmp_path)
    sent, approved = [], []

    def capture(prompt, *args, **kwargs):
        sent.append(prompt.text)
        return "ok", None, {}

    monkeypatch.setattr(conversation.Prompt, "submit", capture)
    settings, chat = ChatSettings(budget=2800), Conversation()
    result = chat.ask(QUESTION, settings, scope, confirm=lambda item: approved.append(item) or True)
    assert result["selected"] == [APP, COST, TAX]
    more = settings.budget - result["prompt_bytes"] + len(QUESTION.encode()) + 1
    assert chat.ask("x" * more, settings, scope)["selected"] == [APP, COST]
    assert "return rate()" in sent[-1] and "return 17" not in sent[-1]
    assert chat.ask("why?", settings, scope)["selected"] == [APP, COST, TAX]
    assert "return 17" in sent[-1] and len(approved) == 1


def test_lookup_occurs_once_before_the_deadline(tmp_path, monkeypatch):
    scope = project(tmp_path)
    seen = []
    original = cross_file.read_inventory

    def track(index, paths, **options):
        seen.append((paths, options.get("deadline")))
        return original(index, paths, **options)

    monkeypatch.setattr(cross_file, "read_inventory", track)
    assert context(scope).paths == (APP, COST, TAX)
    assert [paths for paths, _ in seen] == [[COST], [TAX]]
    assert seen[0][1] and seen[0][1] == seen[1][1]


@pytest.mark.parametrize("limit", ["dependencies", "files", "bytes", "unreadable"])
def test_second_lookup_keeps_the_first_definition_and_respects_capture_limits(tmp_path, monkeypatch, limit):
    from anaconda_harness import snapshot

    scope = project(tmp_path)
    original = cross_file.read_inventory
    seen = []

    def track(index, paths, **options):
        seen.extend(paths)
        if limit == "unreadable" and TAX in paths:
            raise OSError("unreadable optional dependency")
        return original(index, paths, **options)

    monkeypatch.setattr(cross_file, "read_inventory", track)
    if limit == "dependencies":
        monkeypatch.setattr(cross_file, "MAX_FILES", 1)
    elif limit == "files":
        monkeypatch.setattr(snapshot, "MAX_FILES", 2)
    elif limit == "bytes":
        total = len((APP_SOURCE + COST_SOURCE + TAX_SOURCE + PADDING * 3).encode())
        monkeypatch.setattr(snapshot, "MAX_TOTAL_BYTES", total - 1)
    result = context(scope)
    assert set(result.paths) == {APP, COST}
    assert seen.count(COST) == 1
    assert seen.count(TAX) == int(limit == "unreadable")


@pytest.mark.parametrize("cost", [
    "from .tax import rate\ndef calc(flag=False):\n    if flag:\n        return rate()\n    return 31\n",
    "from .tax import rate\ndef calc():\n    rate()\n    return 31\n",
    "from .tax import rate\ndef calc():\n    return rate\n",
    "from .tax import rate\ndef calc():\n    return 1 + rate()\n",
])
def test_only_a_simple_returned_call_extends_the_chain(tmp_path, cost):
    result = context(project(tmp_path, cost=cost))
    assert set(result.paths) == {APP, COST}
    assert "return 17" not in result.text


@pytest.mark.parametrize("reexport", [False, True], ids=["returned", "reexported"])
def test_a_question_builds_one_python_module_index(tmp_path, monkeypatch, reexport):
    from anaconda_harness import dependency_paths

    if reexport:
        package = "shop/__init__.py"
        scope = project(tmp_path, app=APP_SOURCE.replace(".cost", "shop"),
                        extra={package: "from .cost import calc\n" + PADDING})
        paths = {APP, package, COST}
    else:
        scope = project(tmp_path)
        paths = {APP, COST, TAX}
    visited = []
    aliases = dependency_paths._aliases

    def count(module, directory):
        visited.append(module)
        return aliases(module, directory)

    monkeypatch.setattr(dependency_paths, "_aliases", count)
    result = context(scope)
    assert set(result.paths) == paths
    expected = ["shop.app", "shop.cost", "shop.tax"]
    assert sorted(visited) == (["shop"] if reexport else []) + expected
