"""A stored generator captures its first iterator now and resolves free names later."""
from textwrap import indent

import pytest

from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.retrieval import search_index
from anaconda_harness.snapshot import inventory


def _check(tmp_path, body, expected, *, proof=(), asynchronous=True, module="", other_calls=()):
    repo = tmp_path / "repo"
    prefix = "async " if asynchronous else ""
    source = module + prefix + "def checkout(rows, flag):\n" + indent(body, "    ") + "\n"
    fixture_repository(repo, {
        "price.py": "def total(): return 3\n", "other.py": "def total(): return 7\n", "cart.py": source,
    }, "Check stored generator bindings [skip ci]")
    index = inventory(repo, ".")
    for query in ("checkout", "calls:checkout", "callers:total"):
        edges = [edge for row in search_index(index, query)["results"] for edge in row["relations"]]
        wanted = expected if query == "callers:total" else [*expected, *other_calls]
        assert sorted((edge["source_line"], edge["target_path"]) for edge in edges) == sorted(wanted)
    scope = GitScope(repo, ".", tmp_path / "profile")
    for path in ("price.py", "other.py"):
        view = Conversation().preview(f"Explain total() in {path} for `checkout`", ChatSettings(), scope)
        selected = dict(view.lines_by_path)
        calls = {line for line, target in expected if target == path}
        if calls:
            evidence = proof.get(path, ()) if isinstance(proof, dict) else proof
            assert {module.count("\n") + 1, *calls, *evidence} <= set(selected["cart.py"])
        else:
            assert "cart.py" not in selected


_START = "import price as unit\nimport other as alt\nstream = (unit.total() for n in (1, 2))\n"


@pytest.mark.parametrize("consumer", [
    "return next(stream)", "return sum(stream)", "return list(stream)", "return tuple(stream)",
    "return [*stream]", "a, b = stream\nreturn b", "return [n for n in stream]",
    "for n in stream:\n    return n", "return next(enumerate(stream))", "return next(iter(stream))",
])
def test_consumer_sees_reassigned_module(tmp_path, consumer):
    _check(tmp_path, _START + "unit = alt\n" + consumer, [(4, "other.py")], proof=(3, 5, 6))


@pytest.mark.parametrize("consumer", ["return await anext(stream)", "return [x async for x in stream]",
                                      "async for x in stream:\n    return x"])
def test_async_iteration(tmp_path, consumer):
    _check(tmp_path, "from price import total\nstream = (total() async for n in rows)\n"
           "from other import total\n" + consumer, [(3, "other.py")], proof=(4, 5))


@pytest.mark.parametrize("binding", [
    "ref = stream", "ref: object = stream", "ref = stream\nref: object", "ref = second = stream",
    "ref = iter(stream)", "ref = enumerate(stream)", "ref = (n for n in stream)",
    "mid = (n for n in stream)\nref = (n for n in mid)", "ref = zip(stream, rows)",
])
def test_iterator_copy_survives_replacement_of_original(tmp_path, binding):
    _check(tmp_path, _START + binding + "\nstream = None\nunit = alt\nreturn next(ref)",
           [(4, "other.py")], proof=(3, 5))


@pytest.mark.parametrize("use", [
    "return bool(stream)", "return iter(stream)", "return stream is None", "stream = rows\nreturn next(stream)",
    "return [next(stream) for stream in rows]", "del stream",
])
def test_no_evidence_of_iteration(tmp_path, use):
    _check(tmp_path, _START + use, [])


def test_eager_iterable_and_late_filter_share_a_source_line(tmp_path):
    _check(tmp_path, "import price as unit\nstream = (n for n in (unit.total(),) if unit.total())\n"
           "import other as unit\nreturn next(stream)", [(3, "price.py"), (3, "other.py")])


def test_multiple_reads_across_reimport(tmp_path):
    _check(tmp_path, _START + "first = next(stream)\nimport other as unit\nreturn first + next(stream)",
           [(4, "price.py"), (4, "other.py")])


def test_copied_function_keeps_its_identity(tmp_path):
    _check(tmp_path, "import price as unit\nfee = unit.total\nstream = (fee() for n in rows)\n"
           "import other as unit\nreturn list(stream)", [(4, "price.py")], proof=(2, 3))


def test_conditional_change_does_not_prove_a_target(tmp_path):
    _check(tmp_path, _START + "if flag: unit = alt\nreturn next(stream)", [])


def test_generator_variable_shadows_reimport(tmp_path):
    _check(tmp_path, "import price as unit\nstream = (unit.total() for unit in rows)\n"
           "import other as unit\nreturn next(stream)", [])


def test_distant_consumer_and_reimport_remain_in_evidence(tmp_path):
    _check(tmp_path, _START + "ref = stream\n" + "pass\n" * 8 + "import other as unit\nreturn next(ref)",
           [(4, "other.py")], proof=(5, 14, 15))


@pytest.mark.parametrize("body, expected", [
    ("stream = list(stream)\nreturn stream", [(4, "price.py")]),
    ("ref = stream\nlist(ref)\nunit = alt\nreturn list(stream)", [(4, "price.py")]),
    ("tuple(stream)\nunit = alt\nreturn next(stream, None)", [(4, "price.py")]),
    ("for stream in stream:\n    return stream", [(4, "price.py")]),
    ("unit = alt\nreturn 7 in stream", [(4, "other.py")]),
    ("unit = alt\nreturn 3 not in stream", [(4, "other.py")]),
    ("if flag: stream = rows\nreturn next(stream)", []),
    ("return [next(stream) for next in rows]", []),
    ("next = bool\nreturn next(stream)", []),
    ("unit.total = alt.total\nreturn list(stream)", [(4, "other.py")]),
    ("unit.total = alt.total\nalt.total = flag\nreturn list(stream)", [(4, "other.py")]),
    ("unit.total = alt.total\nunit.total = flag\nreturn list(stream)", []),
    ("unit.total = alt.total\nif flag: unit.total = flag\nreturn list(stream)", []),
    ("if flag: unit.total = alt.total\nreturn list(stream)", []),
    ("alt.total = flag\nunit.total = alt.total\nreturn list(stream)", []),
    ("unit.total = alt.total\nunit = alt\nunit.total = flag\nreturn list(stream)", []),
])
def test_iterator_lifetime_and_member_identity(tmp_path, body, expected):
    _check(tmp_path, _START + body, expected)


@pytest.mark.parametrize("body, expected", [
    ("ref = (next(stream) for k in rows)\nimport other as unit\nreturn next(ref)", [(4, "other.py")]),
    ("ref = (next(stream) for k in rows)\nstream = rows\nreturn next(ref)", []),
    ("ref = (v for v in stream)\nstream = rows\nunit = alt\nreturn next(ref)", [(4, "other.py")]),
    ("ref = (v for v in stream)\nunit = alt\nreturn next(ref)", [(4, "other.py")]),
    ("ref = zip(stream, (1,))\nlist(ref)\nunit = alt\nreturn next(stream, None)", [(4, "price.py")]),
    ("ref = zip((1,), stream)\nlist(ref)\nunit = alt\nreturn next(stream)", [(4, "price.py"), (4, "other.py")]),
    ("ref = iter(stream)\nlist(ref)\nunit = alt\nreturn next(stream, None)", [(4, "price.py")]),
])
def test_first_iterable_captures_an_iterator_but_body_uses_live_names(tmp_path, body, expected):
    _check(tmp_path, _START + body, expected)


@pytest.mark.parametrize("wrapper", ["iter", "enumerate", "zip"])
def test_iterator_wrapper_does_not_run_generator_body(tmp_path, wrapper):
    _check(tmp_path, f"import price as unit\nstream = {wrapper}(unit.total() for n in rows)\n"
           "import other as unit\nreturn next(stream)", [(3, "other.py")], proof=(4, 5))


def test_nested_reads_do_not_multiply_the_same_call_site(tmp_path):
    repo = tmp_path / "repo"
    body = "import price as unit\ns0 = (unit.total() for x in rows)\n"
    for i in range(8):
        body += f"s{i + 1} = (next(s{i}) + next(s{i}) for x in rows)\n"
    source = "def checkout(rows):\n" + indent(body + "return next(s8)\n", "    ")
    fixture_repository(repo, {"price.py": "def total(): return 3\n", "cart.py": source},
                       "Check shared generator consumption [skip ci]")
    report = search_index(inventory(repo, "."), "calls:checkout")
    assert report["coverage"]["examined_calls"] == 18
    assert [edge["source_line"] for row in report["results"] for edge in row["relations"]] == [3]


@pytest.mark.parametrize("expression", [
    "(x for x in (unit.total() for i in rows))",
    "iter(enumerate(unit.total() for i in rows))",
    "(x for x in iter(unit.total() for i in rows))",
])
def test_nested_lazy_iterators_share_the_consumption_time(tmp_path, expression):
    _check(tmp_path, f"import price as unit\nstream = {expression}\nimport other as unit\nreturn next(stream)",
           [(3, "other.py")], proof=(4, 5))


def test_distant_member_copy_needs_both_imports_and_the_store(tmp_path):
    _check(tmp_path, _START + "pass\n" * 8 + "unit.total = alt.total\nreturn list(stream)",
           [(4, "other.py")], proof=(2, 3, 13, 14))


@pytest.mark.parametrize("items, first, expected", [
    ("()", "pass", []),
    ("(1,)", "next(stream)", [(3, "price.py")]),
    ("(1,)", "ref = stream\nnext(ref)", [(3, "price.py")]),
    ("(1, 2)", "next(stream)\nnext(stream)", [(3, "price.py")]),
    ("(1, 2)", "next(iter(stream))", [(3, "price.py"), (3, "other.py")]),
    ("(1, 2)", "if flag: list(stream)", [(3, "price.py"), (3, "other.py")]),
    ("(1, 2)", "items = [*stream]", [(3, "price.py")]),
    ("(1, 2)", "items = [n for n in stream]", [(3, "price.py")]),
    ("(1, 2)", "items = (n for n in stream)", [(3, "other.py")]),
])
def test_exhausted_stream_cannot_observe_a_later_import(tmp_path, items, first, expected):
    _check(tmp_path, f"import price as unit\nstream = (unit.total() for n in {items})\n{first}\n"
           "import other as unit\nreturn next(stream, None)", expected)


@pytest.mark.parametrize("unpack", ["first, last = stream", "[first, *rest] = stream", "first, *rest = iter(stream)"])
def test_successful_unpacking_exhausts_the_source(tmp_path, unpack):
    _check(tmp_path, _START + unpack + "\nunit = alt\nreturn next(stream, None)", [(4, "price.py")])


@pytest.mark.parametrize("use", [
    "list(zip((), stream))",
    "pairs = map(max, [], stream)\nnext(pairs, None)",
    "pairs = zip((), enumerate(stream))\nlist(pairs)",
])
def test_earlier_empty_input_prevents_a_read(tmp_path, use):
    _check(tmp_path, _START + use + "\nunit = alt\nreturn next(stream)", [(4, "other.py")])


def test_empty_zip_input_still_evaluates_the_following_generator_iterable(tmp_path):
    _check(tmp_path, "import price as unit\npairs = zip((), (unit.total() for n in (unit.total(),)))\n"
           "import other as unit\nreturn list(pairs)", [(3, "price.py")])


def test_zip_advances_an_input_to_the_left_of_an_empty_one(tmp_path):
    _check(tmp_path, _START + "list(zip(stream, ()))\nunit = alt\nreturn next(stream)",
           [(4, "price.py"), (4, "other.py")])


@pytest.mark.parametrize("use", [
    "for value in stream:\n    pass",
    "for value in (item for item in stream):\n    continue",
    "for value in enumerate(stream):\n    marker = value",
    "items = (next(stream), next(stream))",
    "items = tuple([list(stream)])",
])
def test_unconditional_nested_reads_exhaust_the_iterator(tmp_path, use):
    _check(tmp_path, _START + use + "\nunit = alt\nreturn next(stream, None)", [(4, "price.py")])


@pytest.mark.parametrize("use", [
    "for value in stream:\n    break",
    "flag and list(stream)",
    "items = next(stream) or next(stream)",
    "items = list(stream) if flag else None",
    "items = flag is None is list(stream)",
])
def test_conditional_reads_do_not_guarantee_exhaustion(tmp_path, use):
    _check(tmp_path, _START + use + "\nunit = alt\nreturn next(stream, None)", [(4, "price.py"), (4, "other.py")])


@pytest.mark.parametrize("use", [
    "for value in stream:\n    break",
    "value = next(stream, None) is None",
    "value = next(stream, None) or next(stream, None)",
])
def test_one_guaranteed_step_is_enough_for_a_singleton(tmp_path, use):
    _check(tmp_path, "import price as unit\nstream = (unit.total() for n in (1,))\n" + use
           + "\nimport other as unit\nreturn next(stream, None)", [(3, "price.py")])


@pytest.mark.parametrize("use", [
    "pairs = zip((1,), stream)\nnext(pairs)\nlist(pairs)",
    "pairs = zip((1,), stream)\ncopy = pairs\nlist(pairs)\nnext(copy, None)",
    "pairs = map(max, (1,), stream)\nlist(pairs)\nunit = alt\nlist(pairs)",
])
def test_iterator_copies_share_the_remaining_input_limit(tmp_path, use):
    _check(tmp_path, _START + use + "\nunit = alt\nreturn next(stream, None)", [(4, "price.py"), (4, "other.py")])


def test_empty_zip_input_with_explicit_non_strict_mode(tmp_path):
    _check(tmp_path, _START + "list(zip((), stream, strict=False))\nunit = alt\nreturn next(stream)", [(4, "other.py")])


@pytest.mark.parametrize("use", [
    "yield from stream", "yield from iter(stream)", "yield from enumerate(stream)",
    "return stream.__next__()", "return stream.send(None)", "return iter(stream).__next__()",
])
def test_delegating_or_advancing_a_generator_runs_its_body(tmp_path, use):
    _check(tmp_path, _START + "unit = alt\n" + use, [(4, "other.py")], proof=(3, 5, 6), asynchronous=False)


@pytest.mark.parametrize("consume", ["','.join(stream)", "''.join(map(str, stream))", "str.join('', stream)"])
def test_builtin_join_consumes_the_iterator(tmp_path, consume):
    text = _START.replace("unit.total()", "str(unit.total())")
    _check(tmp_path, text + f"unit = alt\nreturn {consume}", [(4, "other.py")])


@pytest.mark.parametrize("use", [
    "return stream.__next__", "return stream.close()", "return flag.join(stream)",
    "str = flag\nreturn str.join('', stream)",
])
def test_method_lookup_or_unproven_consumption_is_not_a_read(tmp_path, use):
    _check(tmp_path, _START + use, [])


_ASYNC = "import price as unit\nstream = (unit.total() async for n in rows)\n"


@pytest.mark.parametrize("operation", ["anext(stream)", "stream.__anext__()", "stream.asend(None)"])
def test_async_step_resolves_names_when_awaited(tmp_path, operation):
    body = _ASYNC + f"pending = {operation}\ncopy = pending\nstream = pending = None\n"
    body += "pass\n" * 8 + "import other as unit\nreturn await copy"
    _check(tmp_path, body, [(3, "other.py")], proof=(4, 5, 15, 16))


@pytest.mark.parametrize("operation", ["anext(stream)", "stream.__anext__()", "stream.asend(None)"])
def test_direct_async_step(tmp_path, operation):
    _check(tmp_path, _ASYNC + f"import other as unit\nreturn await {operation}", [(3, "other.py")])


@pytest.mark.parametrize("use", [
    "return anext(stream)", "return stream.__anext__()", "return stream.asend(None)",
    "pending = anext(stream)\nreturn pending", "pending = anext(stream)\npending = flag\nreturn await pending",
])
def test_preparing_an_async_step_does_not_execute_the_body(tmp_path, use):
    _check(tmp_path, _ASYNC + use, [])


@pytest.mark.parametrize("value", ["'batch'", "False", "4120"])
def test_unused_assignments_do_not_displace_a_distant_consumer(tmp_path, value):
    repo = tmp_path / "repo"
    labels = "".join(f"    delivery_status_for_log_{i} = {value}\n" for i in range(8))
    source = ("def checkout(rows):\n    import other as unit\n    stream = (unit.total() for n in rows)\n"
              + labels + "    import price as unit\n    return next(stream)\n")
    fixture_repository(repo, {"price.py": "def total(): return 3\n", "other.py": "def total(): return 7\n",
                              "cart.py": source}, "Check distant iteration evidence [skip ci]")
    scope = GitScope(repo, ".", tmp_path / "profile")
    for budget in (2200, 5400):
        view = Conversation().preview("Explain total() in price.py for `checkout`", ChatSettings(budget=budget), scope)
        assert dict(view.lines_by_path)["cart.py"] == (1, 3, 12, 13)


@pytest.mark.parametrize("line, result, question", [
    ("label = 'ready'", "next(stream), label", ""),
    ("label = 'ready'", "next(stream), locals()", ""),
    ("label = 'ready'", "next(stream)", " and `label`"),
    ("label = 'ready'  # when consumed", "next(stream)", ""),
    ("label = True; notify()", "next(stream)", ""),
    ("label = record()", "next(stream)", ""),
    ("global label\n    label = 4", "next(stream)", ""),
])
def test_iteration_evidence_keeps_relevant_or_shared_statements(tmp_path, line, result, question):
    repo = tmp_path / "repo"
    source = ("def checkout(rows):\n    import price as unit\n    stream = (unit.total() for n in rows)\n"
              f"    {line}\n    return {result}\n")
    fixture_repository(repo, {"price.py": "def total(): return 3\n", "cart.py": source},
                       "Keep statements needed to explain iteration [skip ci]")
    scope = GitScope(repo, ".", tmp_path / "profile")
    view = Conversation().preview(f"Explain total() in price.py for `checkout`{question}", ChatSettings(), scope)
    assert dict(view.lines_by_path)["cart.py"] == tuple(range(1, len(source.splitlines()) + 1))


@pytest.mark.parametrize("statement, name", [
    ("from itertools import chain", "chain"), ("from itertools import chain as concat", "concat"),
    ("import itertools", "itertools.chain"), ("import itertools as tools", "tools.chain"),
])
@pytest.mark.parametrize("local", [False, True])
def test_loop_over_chained_generators_preserves_the_call_and_the_chain_import(tmp_path, statement, name, local):
    # A second generator filters the first before a loop consumes both.
    before = statement + "\n"
    body = ((before if local else "") + "import price as unit\nstream = (unit.total() for n in rows)\n"
            "pending = (v for v in stream if v)\nimport other as unit\n"
            f"for value in {name}(pending, (9,)):\n    pass")
    _check(tmp_path, body, [(4, "other.py")], proof=(1, 2, 5, 6, 7), module="" if local else before)


@pytest.mark.parametrize("use, expected", [
    ("queue = chain(stream, ())\nunit = alt\nreturn tuple(queue)", [(5, "other.py")]),
    ("unit = alt\nreturn list(chain((0,), stream))", [(5, "other.py")]),
    ("return next(chain((), stream))", [(5, "price.py")]),
    ("return next(chain((0,), stream))", []),
    ("queue = chain((0,), stream)\nreturn next(queue)", []),
    ("queue = chain((0,), stream)\nnext(queue)\nunit = alt\nreturn next(queue)", [(5, "other.py")]),
    ("queue = chain((0,), stream)\ncopy = queue\nnext(copy)\nunit = alt\nreturn next(queue)", [(5, "other.py")]),
    ("return chain(stream)", []),
    ("return bool(chain(stream))", []),
    ("chain = flag\nreturn tuple(chain(stream))", []),
    ("return [list(chain(stream)) for chain in rows]", []),
])
def test_chain_only_advances_inputs_it_reaches(tmp_path, use, expected):
    _check(tmp_path, _START + use, expected, proof=(1,), module="from itertools import chain\n")


@pytest.mark.parametrize("module, use", [
    ("list = bool", "list(stream)"), ("from builtins import bool as next", "next(stream)"),
    ("sum = bool", "sum(stream)"), ("class any:\n    def __init__(self, obj): pass", "any(stream)"),
    ("from itertools import chain\nchain = lambda *args: ()", "list(chain(stream))"),
    ("from .iterators import chain", "list(chain(stream))"),
    ("import itertools as tools\ntools.chain = lambda *args: ()", "tuple(tools.chain(stream))"),
])
def test_unrelated_global_consumer_does_not_prove_a_read(tmp_path, module, use):
    _check(tmp_path, _START + "return " + use, [], module=module + "\n")


def test_user_defined_chain_is_a_call_but_does_not_consume_its_argument(tmp_path):
    _check(tmp_path, _START + "return tuple(chain(stream))", [], module="def chain(*args): return ()\n",
           other_calls=[(6, "cart.py")])


@pytest.mark.parametrize("use, reads", [
    ("queue = chain((0, 1), stream)\nlist(zip((0,), queue))", 0),
    ("queue = chain((0, 1), stream)\nlist(zip(queue, (0,)))", 0),
    ("queue = chain((0, 1), stream)\nlist(map(max, (0,), queue))", 0),
    ("list(zip((0, 1, 2), chain((0, 1), stream)))", 1),
    ("queue = chain((0, 1), stream)\nlist(zip(queue, (0, 1)))", 1),
    ("queue = chain(stream, stream)\nnext(queue)", 1),
    ("queue = chain((0,), stream)\nlist(zip((0, 1, 2), queue))", 2),
])
def test_chain_prefix_spends_only_the_reads_allowed_by_the_outer_iterator(tmp_path, use, reads):
    expected = [(5, "price.py")] if reads else []
    if reads < 2:
        expected.append((5, "other.py"))
    end = 6 + use.count("\n")
    proof = {"price.py": (1, 3, 6, end), "other.py": (4, end + 1, end + 2)}
    _check(tmp_path, _START + use + "\nunit = alt\nreturn list(stream)", expected, proof=proof,
           module="from itertools import chain\n")


@pytest.mark.parametrize("statement", [
    "if list(stream):\n    pass",
    "while next(stream, None):\n    break",
    "match tuple(stream):\n    case _:\n        pass",
    "with flag(list(stream)):\n    pass",
    "for item in (list(stream),):\n    pass",
    "found = 3 in stream",
    "if 3 not in stream:\n    pass",
])
def test_header_or_membership_read_exhausts_singleton(tmp_path, statement):
    _check(tmp_path, "import price as unit\nstream = (unit.total() for n in (1,))\n" + statement +
           "\nimport other as unit\nreturn list(stream)", [(3, "price.py")], proof=(2, 4))


@pytest.mark.parametrize("statement", [
    "if flag and list(stream):\n    pass",
    "if flag:\n    list(stream)",
    "found = flag == 3 in stream",
    "if bool(stream):\n    pass",
])
def test_header_does_not_guarantee_a_conditional_read(tmp_path, statement):
    expected = [(3, "other.py")]
    if statement != "if bool(stream):\n    pass":
        expected.append((3, "price.py"))
    _check(tmp_path, "import price as unit\nstream = (unit.total() for n in (1,))\n" + statement +
           "\nimport other as unit\nreturn list(stream)", expected)


@pytest.mark.parametrize("items, providers", [
    ("''", ()), ("b''", ()), ("range(3, 3)", ()), ("range(7, 2)", ()),
    ("'🐍'", ("price",)), ("b'a'", ("price",)), ("range(1)", ("price",)),
    ("range(4, 3, -1)", ("price",)), ("range(1, 6, 3)", ("price", "other")),
    ("'🐍b'", ("price", "other")), ("range(rows)", ("price", "other")),
])
def test_known_input_length_prevents_reads_past_the_end(tmp_path, items, providers):
    body = (f"import price as unit\nstream = (unit.total() for n in {items})\n"
            "next(stream, None)\nimport other as unit\nreturn list(stream)")
    _check(tmp_path, body, [(3, name + ".py") for name in providers])


@pytest.mark.parametrize("local", [False, True])
def test_a_user_defined_range_has_no_builtin_length(tmp_path, local):
    replacement = "range = lambda stop: (1, 2)\n"
    body = ("import price as unit\nstream = (unit.total() for n in range(1))\n"
            "next(stream)\nimport other as unit\nreturn list(stream)")
    _check(tmp_path, (replacement if local else "") + body, [(4, "price.py"), (4, "other.py")],
           module="" if local else replacement)
