"""A single source file can contain more uses than the whole search allows."""
from types import SimpleNamespace

import pytest

from anaconda_harness import question_focus, usage_context
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.python_parsing import reuse_module_trees


def _files(count):
    return {
        "fees.py": "def price(units):\n    return units * 2\n",
        "sales.py": "from fees import price\n" + "".join(
            f"def ship_{i}(units):\n    return price(units)\n" for i in range(count)
        ),
    }


def _sites(files, deadline=float("inf")):
    index = SimpleNamespace(entries=dict.fromkeys(files), resolution_paths=list(files), scope="")
    with reuse_module_trees():
        found = {path: question_focus.definitions(path, text) for path, text in files.items()}
        return usage_context._sites(index, files, found, "price", found["fees.py"], deadline)


@pytest.mark.parametrize("count", [1, 40, 99, 100, 101, 500])
def test_single_file_limit_is_exact_and_preserves_order(count, monkeypatch):
    seen = []
    original = question_focus.call_rows

    def observe(source, definition, *args, **kwargs):
        seen.append(definition.name)
        return original(source, definition, *args, **kwargs)

    monkeypatch.setattr(question_focus, "call_rows", observe)
    sites, complete = _sites(_files(count))
    expected = min(usage_context._MAX_SITES, count)
    assert len(sites) == expected
    assert [s.definition.name for s in sites] == seen == [f"ship_{n}" for n in range(expected)]
    assert all(s.proven and s.lines == {3 + 2 * n} for n, s in enumerate(sites))
    assert complete is (count <= usage_context._MAX_SITES)


@pytest.mark.parametrize("extra,expected", [(0, ["", "f_0"]), (1, ["ship_0", ""]), (8, ["ship_0", "ship_1"])])
def test_scope_limit_is_shared_between_files_and_outside_calls(monkeypatch, extra, expected):
    monkeypatch.setattr(usage_context, "_MAX_SITES", 4)
    files = _files(2)
    files["kiosk.py"] = ("from fees import price\nprice(1)\n" + _files(extra)["sales.py"]
                         + "def f_0(price): return price()\n")
    sites, complete = _sites(files)
    assert complete is (extra == 0)
    assert [(s.definition.path, s.definition.name) for s in sites[:2]] == [
        ("sales.py", "ship_0"), ("sales.py", "ship_1")
    ]
    assert [s.definition.path for s in sites[2:]] == ["kiosk.py"] * 2
    assert [s.definition.name for s in sites[2:]] == expected


def test_deadline_in_the_middle_of_a_file_preserves_only_checked_calls(monkeypatch):
    checked = []
    original = question_focus.call_rows

    def observe(source, definition, *args, **kwargs):
        checked.append(definition.name)
        return original(source, definition, *args, **kwargs)

    clock = SimpleNamespace(monotonic=lambda: len(checked))
    monkeypatch.setattr(usage_context, "time", clock)
    monkeypatch.setattr(question_focus, "call_rows", observe)
    sites, complete = _sites(_files(25), deadline=2)
    assert not complete
    assert checked == ["ship_0", "ship_1"]
    assert [s.definition.name for s in sites] == checked


def test_an_excluded_parameter_does_not_consume_a_slot(monkeypatch):
    monkeypatch.setattr(usage_context, "_MAX_SITES", 2)
    files = _files(2)
    files["sales.py"] = "def echo(price):\n    return price\n" + files["sales.py"]
    index = SimpleNamespace(entries=dict.fromkeys(files), resolution_paths=list(files), scope="")
    found = {path: question_focus.definitions(path, text) for path, text in files.items()}
    sites, complete = usage_context._sites(index, files, found, "price", found["fees.py"], float("inf"),
                                           with_direct_imports=True)
    assert complete and [s.definition.name for s in sites] == ["ship_0", "ship_1"]


def _sources(tmp_path, files, question):
    repo = tmp_path / "shop"
    fixture_repository(repo, files, "Check call search bounds")
    scope = GitScope(repo, ".", tmp_path / "profile")
    return Conversation()._prepare(question, ChatSettings(budget=32000), scope)[2].sources


def test_preview_reports_a_partial_search_for_a_single_crowded_file(tmp_path):
    sources = _sources(tmp_path, _files(130), "Who calls price()?")
    assert "40 de 100 lugares que usam o nome estão nas fontes (busca parcial): price" in sources.notes
    assert "ship_39" in sources.text and "ship_40" not in sources.text


@pytest.mark.parametrize("count", [100, 150])
def test_explicit_coverage_question_reaches_direct_tests_after_many_helpers(tmp_path, count):
    files = _files(count)
    tests = "tests/test_fees.py"
    files[tests] = "from fees import price\ndef test_fee():\n    assert price(3) == 6\n"
    sources = _sources(tmp_path, files, "Which tests cover price()?")
    assert {tests, "fees.py"} <= set(sources.paths)
    assert "assert price(3) == 6" in sources.text
    assert "sales.py" not in sources.paths
    assert any("busca parcial" in note for note in sources.notes)


def test_helper_lookup_reaches_its_test_before_the_limit(tmp_path):
    files = _files(1)
    files["tools.py"] = "from sales import ship_0\n" + "".join(
        f"def order_{i}():\n    return ship_0(2)\n" for i in range(125)
    )
    files["tests/test_sales.py"] = "from sales import ship_0\ndef test_ship():\n    assert ship_0(2) == 4\n"
    sources = _sources(tmp_path, files, "Which tests cover price()?")
    assert {"fees.py", "sales.py", "tests/test_sales.py"} <= set(sources.paths)
    assert "assert ship_0(2) == 4" in sources.text
    assert "tools.py" not in sources.paths


@pytest.mark.parametrize("number", [2, 3, 4, 30])
def test_confirmed_caller_still_precedes_earlier_unproven_uses_in_one_file(monkeypatch, number):
    monkeypatch.setattr(usage_context, "_MAX_SITES", 3)
    files = _files(0)
    files["sales.py"] += "".join(f"def callback_{i}(price):\n    return price()\n" for i in range(number))
    files["sales.py"] += "def basket():\n    return price(1)\n"
    sites, complete = _sites(files)
    assert [s.definition.name for s in sites] == ["basket", "callback_0", "callback_1"]
    assert [s.proven for s in sites] == [True, False, False]
    assert complete is (number == 2)


def test_top_level_and_unproven_uses_share_the_same_limit(monkeypatch):
    monkeypatch.setattr(usage_context, "_MAX_SITES", 3)
    files = _files(0)
    files["sales.py"] += "price(1)\n" + "".join(f"def f_{i}(price):\n    return price()\n" for i in range(30))
    sites, complete = _sites(files)
    assert [s.definition.name for s in sites] == ["", "f_0", "f_1"]
    assert not complete


@pytest.mark.parametrize("trailing", ["", "from fees import price\n",
                                      "from fees import price\n# price(15)\n",
                                      "from fees import price\ndef index(price):\n    return 1\n"])
@pytest.mark.parametrize("reverse", [False, True])
def test_an_exact_limit_is_complete_independently_of_source_order(trailing, reverse):
    files = _files(100)
    files["unused.py"] = trailing
    if reverse:
        files = dict(reversed(files.items()))
    sites, complete = _sites(files)
    assert complete and len(sites) == 100
    assert [site.definition.name for site in sites] == [f"ship_{n}" for n in range(100)]


@pytest.mark.parametrize("trailing", ["price(2)\n", "def another():\n    return price(4)\n"])
def test_one_more_use_marks_the_result_partial_without_an_extra_resolution(monkeypatch, trailing):
    files = _files(100)
    files["extra.py"] = "from fees import price\n" + trailing
    checked = []
    original = question_focus.call_rows

    def observe(source, definition, *args, **kwargs):
        checked.append(definition.name)
        return original(source, definition, *args, **kwargs)

    monkeypatch.setattr(question_focus, "call_rows", observe)
    sites, complete = _sites(files)
    assert not complete
    assert len(sites) == len(checked) == 100 and "another" not in checked


@pytest.mark.parametrize("signature", [
    "def basket(price): return 1", "async def basket(*, price=0): return 1",
    "def basket(*price):\n    return 1", "def basket(**price):\n    return 1",
    "def basket(\n    price: int,\n):\n    return 1",
])
def test_a_bare_parameter_is_not_a_caller(signature):
    files = _files(1)
    files["shop.py"] = "from fees import price\n" + signature + "\n"
    sites, complete = _sites(files)
    assert complete and [s.definition.name for s in sites] == ["ship_0"]


@pytest.mark.parametrize("signature", [
    "def basket(price=price): return 1", "def basket(price=price(2)): return 1",
    "def basket(price): return price()", "def basket(price, item): return item.price(5)",
    "def basket(f): return f(price=2)", "def basket(price: price): return 1",
])
def test_argument_defaults_annotations_and_same_line_uses_are_not_lost(signature):
    files = _files(1)
    files["shop.py"] = "from fees import price\n" + signature + "\n"
    sites, complete = _sites(files)
    assert complete and [s.definition.name for s in sites] == ["ship_0", "basket"]


def test_only_a_resolved_call_can_make_a_python_site_visible(monkeypatch):
    files = _files(0)
    files["sales.py"] += ("def checkout(qty):\n"
                          "    amount = price\n"
                          "    assert callable(price)\n"
                          "    subtotal = amount(qty)\n"
                          "    return subtotal + price(1)\n")
    calls = []
    original = question_focus.call_rows

    def watch(*args, **kwargs):
        calls.append(args[1].name)
        return original(*args, **kwargs)

    monkeypatch.setattr(question_focus, "call_rows", watch)
    sites, complete = _sites(files)
    assert complete and calls == ["checkout"]
    site, = sites
    assert site.proven and site.lines == {5, 6}
    assert set(site.lines) <= site.rows.rows.keys()

    def notes(rows):
        context = SimpleNamespace(lines_by_path=(("sales.py", rows),))
        return usage_context._notes(context, "price", sites, False)

    assert notes((1, 2, 3, 4))[0].startswith("0 de 1 ")
    assert notes((5,)) == notes((6,)) == notes(None) == ()
