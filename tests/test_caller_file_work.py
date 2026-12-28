"""Bound per-file work while identifying Python callers, without caching across lookups."""
import ast
from collections import Counter
import gc
from types import SimpleNamespace
import weakref

import pytest

from anaconda_harness import caller_evidence, question_focus, usage_context
from anaconda_harness.python_parsing import reuse_module_trees


TARGET = "fees.py"
SOURCE = "def price(n):\n    return 2 * n\n"


def _selection(text):
    files = {TARGET: SOURCE, "sales.py": text}
    index = SimpleNamespace(entries=dict.fromkeys(files), resolution_paths=list(files), scope="")
    with reuse_module_trees():
        found = {k: question_focus.definitions(k, v) for k, v in files.items()}
        return usage_context._sites(index, files, found, "price", found[TARGET], float("inf"), with_direct_imports=True)


@pytest.mark.parametrize("count", [2, 40, 100])
@pytest.mark.parametrize("mode", ["direct", "alias", "callback", "implicit"])
def test_module_parse_walk_and_binding_counts_do_not_scale_with_callers(count, mode, monkeypatch):
    name = "net" if mode == "alias" else "price"
    pre = {"alias": "from fees import price as net\n", "implicit": ""}.get(mode, "from fees import price\n")
    param = "price" if mode == "callback" else ""
    sales = pre + "".join(f"def ship_{n}({param}):\n    return {name}(1)\n" for n in range(count))
    if param:
        sales += "async def dispatch():\n    return price(3)\n"
    seen = Counter()
    parse = caller_evidence.parse_source
    walk = ast.walk
    bindings = caller_evidence._scope_binding_counts

    def observe_parse(source, *args, **kwargs):
        if source == sales:
            seen["parse"] += 1
        return parse(source, *args, **kwargs)

    def observe_walk(node):
        if isinstance(node, ast.Module) and len(node.body) >= count:
            seen["walk"] += 1
        return walk(node)

    def observe_bindings(body, *args, **kwargs):
        if len(body) >= count:
            seen["bindings"] += 1
        return bindings(body, *args, **kwargs)

    monkeypatch.setattr(caller_evidence, "parse_source", observe_parse)
    monkeypatch.setattr(ast, "walk", observe_walk)
    monkeypatch.setattr(caller_evidence, "_scope_binding_counts", observe_bindings)
    sites, complete = _selection(sales)
    assert complete and all(s.proven for s in sites)
    assert [s.definition.name for s in sites] == (["dispatch"] if param else [f"ship_{n}" for n in range(count)])
    assert seen["parse"] == 1 and seen["walk"] <= 1 and seen["bindings"] <= 1, seen


@pytest.mark.parametrize("ending", ["\n", "\r\n", "\r"])
def test_async_homonyms_in_different_classes_keep_their_own_lines(ending):
    sales = ending.join(["from fees import price", "class Shop:", "    def show(self):", "        return price(1)",
                         "class Order:", "    async def show(self):", "        return price(2)", ""])
    sites, complete = _selection(sales)
    assert complete and [s.definition.name for s in sites] == ["Shop.show", "Order.show"]
    for site, first, number in zip(sites, (2, 5), (1, 2), strict=True):
        assert site.rows.owner_header == (first, f"class {site.definition.owner}:")
        assert site.rows.direct_imports == ((1, "from fees import price"),)
        assert site.rows.rows[first + 2].strip() == f"return price({number})"
        assert set(site.rows.rows) == {first + 1, first + 2}


def test_out_of_order_queries_and_changed_source_do_not_reuse_stale_nodes():
    path = "sales.py"
    original = "from fees import price\ndef first(): return price(1)\ndef last(): return price(2)\n"
    files = {TARGET: SOURCE, path: original}
    found = question_focus.definitions(TARGET, SOURCE)
    targets = question_focus.PythonTargets(files, found, "")
    first, last = question_focus.definitions(path, original)

    def rows(source, caller):
        return question_focus.call_rows(source, caller, "price", target_path=TARGET, targets=targets)

    assert rows(original, last) == {3: "def last(): return price(2)"}
    assert rows(original, first) == {2: "def first(): return price(1)"}
    assert not rows(original.replace("def first():", "def first(price):"), first)
    assert not rows("def (broken:", last)
    assert rows(original, last) == {3: "def last(): return price(2)"}


def test_only_the_current_file_is_retained_during_a_lookup(monkeypatch):
    sources = {f"s{i}.py": f"def ship():\n    return price({i})\n" for i in range(10)}
    files = {TARGET: SOURCE, **sources}
    targets = question_focus.PythonTargets(files, question_focus.definitions(TARGET, SOURCE), "")
    original = caller_evidence.parse_source
    parsed = []

    def observe(text):
        tree = original(text)
        if text != SOURCE:
            parsed.append(weakref.ref(tree))
        return tree

    monkeypatch.setattr(caller_evidence, "parse_source", observe)
    for path, source in sources.items():
        caller, = question_focus.definitions(path, source)
        rows = question_focus.call_rows(source, caller, "price", target_path=TARGET, targets=targets)
        assert rows[2] in source
    gc.collect()
    assert len(parsed) == len(sources)
    assert all(ref() is None for ref in parsed[:-1])
    del targets
    gc.collect()
    assert all(ref() is None for ref in parsed)


@pytest.mark.parametrize("other", ["", "def price(): return 0\n", "def quote(): return 0\n"])
def test_competing_free_functions_never_share_the_bare_call_fallback(other):
    caller = "def sell(): return price(1)\ndef cancel(): return price(-1)\n"
    path = "sales.py"
    files = {TARGET: SOURCE, path: caller, "quote.py": other}
    definitions = [d for name, source in files.items() for d in question_focus.definitions(name, source)]
    targets = question_focus.PythonTargets(files, definitions, "")
    for d in question_focus.definitions(path, caller):
        rows = question_focus.call_rows(caller, d, "price", target_path=TARGET, targets=targets)
        assert bool(rows) == (not other.startswith("def price"))
