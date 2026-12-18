"""An attribute belongs to the imported object even when a caller uses a second alias."""
from pathlib import Path

import pytest

from anaconda_harness.conversation import ChatSettings, Conversation, GitScope
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.retrieval import search_index
from anaconda_harness.snapshot import inventory


def _identity_files(caller):
    return {
        "loja/calculo.py": "def total(): return 17\nclass Conta:\n    def total(self): return 42\n",
        "loja/outro.py": "def total(): return 99\nclass Conta:\n    def total(self): return 78\n",
        "loja/app.py": caller,
    }


def _observe(tmp_path: Path, caller, *, method=False):
    repo = tmp_path / "repo"
    fixture_repository(repo, _identity_files(caller), "Identidade de imports")
    target = "método `Conta.total`" if method else "total()"
    question = f"Confira {target} em loja/calculo.py para fechar_caixa"
    preview = Conversation().preview(question, ChatSettings(), GitScope(repo, ".", tmp_path / "profile"))
    included = "loja/app.py" in dict(preview.lines_by_path)
    if not method:
        found = search_index(inventory(repo, "."), "fechar_caixa")
        calls = [edge for row in found["results"] for edge in row["relations"]]
        assert all(edge["target_path"] == "loja/calculo.py" and edge["source_path"] == "loja/app.py" for edge in calls)
        assert bool(calls) == included
    return included


@pytest.mark.parametrize("module, statement, expected", [
    ("calculo", "copia.total = outra", False),
    ("calculo", "del copia.total", False),
    ("calculo", "copia.outra = total", True),
    ("outro", "copia.total = outra", True),
    ("outro", "del copia.total", True),
    ("outro", "copia.outra = total", True),
])
@pytest.mark.parametrize("place", ["module", "function", "mixed", "local_alias"])
@pytest.mark.parametrize("second, receiver", [
    ("import loja.calculo", "loja.calculo"),
    ("from . import calculo as soma", "soma"),
    ("import loja.calculo as mesmo", "mesmo"),
])
def test_alias_and_dotted_name_resolve_to_the_same_object(tmp_path, module, statement, expected, place, second, receiver):
    first = f"from . import {module} as copia"
    header = "def fechar_caixa():"
    code = {
        "module": [first, second, statement, header],
        "function": [header, "    " + first, "    " + second, "    " + statement],
        "mixed": [first, statement, header, "    " + second],
        "local_alias": [second, header, "    " + first, "    " + statement],
    }[place]
    source = "\n".join(code + [f"    return {receiver}.total()", ""])
    assert _observe(tmp_path, source) is expected


@pytest.mark.parametrize("caller", [
    "from . import calculo as c, calculo as d\ndef fechar_caixa(c):\n    c.total = 5\n    return d.total()\n",
    "from . import outro as c\nc.total = 5\ndef fechar_caixa():\n    from . import calculo as c\n    return c.total()\n",
    "import loja.calculo as c\nfrom . import calculo as d\ndef mudar():\n    c.total = outra\n"
    "def fechar_caixa(): return d.total()\n",
    "import loja.calculo as c\nfrom . import calculo as d\n"
    "def fechar_caixa():\n    def mudar(): c.total = outra\n    return d.total()\n",
    "from . import calculo as c\nfrom .calculo import total as preco\nc.total = nova\n"
    "def fechar_caixa(): return preco()\n",
])
def test_unrelated_writes_do_not_suppress_a_call(tmp_path, caller):
    assert _observe(tmp_path, caller)


@pytest.mark.parametrize("origin, mutation, expected", [
    ("from .calculo import Conta as c", "c.total = nova", False),
    ("from .calculo import Conta as c", "c.valor = 3", True),
    ("from .outro import Conta as c", "c.total = nova", True),
    ("from . import calculo as c", "c.Conta = Outra", False),
    ("from . import calculo as c", "c.Conta.total = nova", False),
    ("from . import calculo as c", "c.total = nova", True),
])
def test_method_uses_the_owning_class_and_member(tmp_path, origin, mutation, expected):
    source = f"{origin}\nimport loja.calculo\n{mutation}\ndef fechar_caixa(): return loja.calculo.Conta().total()\n"
    assert _observe(tmp_path, source, method=True) is expected


_MOD = "from . import calculo as c"
_DIRECT = "from .calculo import total as f"
_WRITE = "c.total = nova"


@pytest.mark.parametrize("module, local, expected", [
    ([_MOD, _DIRECT, _WRITE], [], True),
    ([_MOD, _WRITE, _DIRECT], [], False),
    ([_MOD, _WRITE], [_DIRECT], False),
    ([_MOD], [_WRITE, _DIRECT], False),
    ([_MOD], [_DIRECT, _WRITE], True),
    ([], [_MOD, _WRITE, _DIRECT], False),
    ([], [_MOD, _DIRECT, _WRITE], True),
    ([_MOD, _DIRECT], [_WRITE], True),
    ([_MOD, "c.valor = 2", _DIRECT], [], True),
    ([_MOD], [_WRITE + "; " + _DIRECT], False),
    ([_MOD], [_DIRECT + "; " + _WRITE], True),
    ([_MOD, _WRITE, _DIRECT, _WRITE], [], False),
])
def test_direct_import_takes_the_object_available_at_import_time(tmp_path, module, local, expected):
    source = "\n".join([*module, "def fechar_caixa():", *("    " + s for s in local), "    return f()", ""])
    assert _observe(tmp_path, source) is expected


@pytest.mark.parametrize("change, before, expected", [
    ("c.Conta = Outra", False, True),
    ("c.Conta = Outra", True, False),
    ("c.Conta.total = nova", False, False),
    ("c.Conta.total = nova", True, False),
])
def test_direct_class_import_retains_the_class_but_not_a_replaced_method(tmp_path, change, before, expected):
    declaration = "from .calculo import Conta as Compra"
    steps = [change, declaration] if before else [declaration, change]
    source = "\n".join([_MOD, *steps, "def fechar_caixa(): return Compra().total()", ""])
    assert _observe(tmp_path, source, method=True) is expected


@pytest.mark.parametrize("module, expected", [
    ("import loja.calculo\nloja.calculo = outra", False),
    ("import loja.calculo\nloja.outra = outra", True),
    ("from . import outro as loja\nloja.calculo = outra", True),
])
def test_repeated_dotted_import_does_not_restore_a_replaced_package_member(tmp_path, module, expected):
    caller = f"{module}\ndef fechar_caixa():\n    import loja.calculo\n    return loja.calculo.total()\n"
    assert _observe(tmp_path, caller) is expected


@pytest.mark.parametrize("steps, expected", [
    ([_DIRECT, "return f()", _DIRECT], True),
    (["return f()", _DIRECT, _DIRECT], False),
    ([_DIRECT, _WRITE, _DIRECT, "return f()"], False),
    ([_DIRECT, _WRITE, "return f()", _DIRECT], True),
    ([_DIRECT, _DIRECT, _WRITE, "return f()"], True),
])
def test_repeated_local_import_uses_the_capture_at_the_call(tmp_path, steps, expected):
    caller = _MOD + "\ndef fechar_caixa():\n    " + "\n    ".join(steps) + "\n"
    assert _observe(tmp_path, caller) is expected


def test_repeated_local_import_excludes_the_old_definition_and_resolves_the_new_one(tmp_path):
    # The shared helper assumes the alternative to calculo is an unresolved call.
    # Here the second import has its own known destination.
    caller = f"{_MOD}\ndef fechar_caixa():\n    {_DIRECT}\n    from .outro import total as f\n    return f()\n"
    repo = tmp_path / "repo"
    fixture_repository(repo, _identity_files(caller), "Local import destinations [skip ci]")
    index = inventory(repo, ".")
    for query in ("fechar_caixa", "calls:fechar_caixa", "callers:total"):
        found = search_index(index, query)
        assert [edge for row in found["results"] for edge in row["relations"]] == [
            {"kind": "calls", "source_path": "loja/app.py", "source_line": 5,
             "target_path": "loja/outro.py", "target_line": 1},
        ]
    scope = GitScope(repo, ".", tmp_path / "profile")
    for name, expected in (("calculo", False), ("outro", True)):
        question = f"Confira total() em loja/{name}.py para fechar_caixa"
        preview = Conversation().preview(question, ChatSettings(), scope)
        assert ("loja/app.py" in dict(preview.lines_by_path)) is expected


@pytest.mark.parametrize("statement, expected", [
    ("amount: total()", False),
    ("amount: total() = 0", False),
    ("amount: float = total()", True),
    ("total().amount: float", True),
])
def test_local_annotation_expression_is_not_a_runtime_call(tmp_path, statement, expected):
    caller = f"from .calculo import total\ndef fechar_caixa():\n    {statement}\n    return 0\n"
    assert _observe(tmp_path, caller) is expected


@pytest.mark.parametrize("body, expected", [
    ("return [billing.total() for billing.total in rows]", False),
    ("return {billing.total() for key, alias.total in rows}", False),
    ("return {key: billing.total() for key, *alias.total in rows}", False),
    ("return (billing.total() for alias.total in rows)", False),
    ("values = [0 for alias.total in rows]\nreturn billing.total()", False),
    ("return [0 for alias.total in billing.total()]", True),
    ("return [billing.total() for alias.other in rows]", True),
    ("return [billing.total() for rows[[billing for billing in rows][0]] in rows]", True),
    ("values = [0 for alias in rows for alias.total in rows]\nreturn billing.total()", True),
    ("values = [[0 for alias.total in rows] for alias in rows]\nreturn billing.total()", True),
    ("return [billing.total() for alias in rows for alias.total in rows]", True),
])
def test_comprehension_member_writes_follow_the_receiver_and_iteration_scope(tmp_path, body, expected):
    source = ("from . import calculo as billing\nfrom . import calculo as alias\n"
              "def fechar_caixa(rows):\n    " + body.replace("\n", "\n    ") + "\n")
    assert _observe(tmp_path, source) is expected


@pytest.mark.parametrize("target, expected", [
    ("alias.total", False),
    ("alias.other", True),
    ("alias in rows for alias.total", True),
])
def test_top_level_comprehension_can_write_through_an_import(tmp_path, target, expected):
    source = ("from . import calculo as billing\nfrom . import calculo as alias\n"
              f"values = [0 for {target} in rows]\ndef fechar_caixa(): return billing.total()\n")
    assert _observe(tmp_path, source) is expected


@pytest.mark.parametrize("body, expected", [
    ("value = billing.total(); alias.total = replacement\nreturn value", True),
    ("value = billing.total()\ndel alias.total\nreturn value", True),
    ("alias.total = billing.total()\nreturn alias.total", True),
    ("values[billing.total()] += [0 for alias.total in (replacement,)]", True),
    ("alias.total: int = billing.total()\nreturn alias.total", True),
    ("for alias.total in (billing.total(),):\n    return alias.total", True),
    ("for alias.total in values:\n    return billing.total()", False),
    ("alias.total = replacement\nalias.total = billing.total()", False),
    ("del alias.total\nreturn billing.total()", False),
    ("for again in (False, True):\n    if again: return billing.total()\n    alias.total = replacement", False),
    ("_, alias.total = (0, billing.total())\nreturn alias.total", True),
])
def test_member_write_occurs_after_its_input_is_evaluated(tmp_path, body, expected):
    source = ("from . import calculo as billing\ndef fechar_caixa(values, replacement):\n"
              "    from . import calculo as alias\n    " + body.replace("\n", "\n    ") + "\n")
    assert _observe(tmp_path, source) is expected


def test_only_calls_before_the_member_change_reach_the_original_definition(tmp_path):
    repo = tmp_path / "repo"
    fixture_repository(repo, {
        "shop/pricing.py": "def total(): return 17\n",
        "shop/cart.py": ("from . import pricing\ndef checkout(other):\n"
                         "    value = pricing.total()\n    pricing.total = other\n"
                         "    return value, pricing.total()\n"),
    }, "Member evaluation order [skip ci]")
    index = inventory(repo, ".")
    for query in ("checkout", "calls:checkout", "callers:total"):
        result = search_index(index, query)
        sites = {(e["source_line"], e["target_path"]) for row in result["results"] for e in row["relations"]}
        assert sites == {(3, "shop/pricing.py")}


@pytest.mark.parametrize("body, expected", [
    ("value = f()\nf = other\nreturn value", True),
    ("f = other\nreturn f()", False),
    ("f = f()\nreturn f", True),
    ("_, f = (0, f())\nreturn f", True),
    ("for f in (f(),):\n    return f", True),
    ("for f in (other,):\n    return f()", False),
    ("value = f(); del f\nreturn value", True),
    ("if flag: f = other\nreturn f()", False),
    ("return [f() for f in (other,)]", False),
])
@pytest.mark.parametrize("scope", ["import", "global"])
def test_tracked_name_changes_only_after_the_write(tmp_path, scope, body, expected):
    source = (_DIRECT + "\n" if scope == "global" else "") + "def fechar_caixa(other, flag):\n    "
    source += ("global f" if scope == "global" else _DIRECT) + "\n    " + body.replace("\n", "\n    ") + "\n"
    assert _observe(tmp_path, source) is expected


def test_reimport_keeps_only_the_binding_in_force_at_each_call(tmp_path):
    repo = tmp_path / "repo"
    fixture_repository(repo, {
        "shop/calc.py": "def total(): return 17\n",
        "shop/cart.py": ("def checkout(other):\n    from . import calc as fee\n"
                         "    first = fee.total()\n    fee = other\n    second = fee.total()\n"
                         "    from . import calc as fee\n    return first, second, fee.total()\n"),
    }, "Local alias order [skip ci]")
    index = inventory(repo, ".")
    for query in ("checkout", "calls:checkout", "callers:total"):
        result = search_index(index, query)
        sites = {e["source_line"] for row in result["results"] for e in row["relations"]}
        assert sites == {3, 7}
        assert result["coverage"]["unresolved_calls"] == 1


@pytest.mark.parametrize("body, expected", [
    ("value = f()\nf = other\nreturn value", False),
    ("f: object\nreturn f()", False),
    ("from .calculo import total as f\nf: object\nreturn f()", True),
    ("f = other\nfrom .calculo import total as f\nreturn f()", True),
])
def test_ordinary_local_still_shadows_the_module_before_assignment(tmp_path, body, expected):
    source = _DIRECT + "\ndef fechar_caixa(other):\n    " + body.replace("\n", "\n    ") + "\n"
    assert _observe(tmp_path, source) is expected


def test_global_refers_to_the_root_bound_by_a_dotted_import(tmp_path):
    source = ("import loja.calculo\ndef fechar_caixa(other):\n    global loja\n"
              "    value = loja.calculo.total()\n    loja = other\n    return value\n")
    assert _observe(tmp_path, source)


@pytest.mark.parametrize("args, body, expected", [
    ("*, f", "from .calculo import total as f\nreturn f()", True),
    ("f, /", "first = f()\nfrom .calculo import total as f\nreturn first", False),
    ("f, other", "from .calculo import total as f\nf = other\nreturn f()", False),
    ("f, flag", "if flag:\n    from .calculo import total as f\nreturn f()", False),
    ("c, other", "c.total = other\nfrom . import calculo as c\nreturn c.total()", True),
    ("loja", "import loja.calculo\nreturn loja.calculo.total()", True),
])
def test_parameter_yields_to_a_direct_import_only_after_it_runs(tmp_path, args, body, expected):
    source = f"def fechar_caixa({args}):\n    " + body.replace("\n", "\n    ") + "\n"
    assert _observe(tmp_path, source) is expected


def test_only_the_call_between_import_and_reassignment_uses_the_module(tmp_path):
    repo = tmp_path / "repo"
    source = ("def checkout(fee, other):\n    first = fee()\n    from .calc import total as fee\n"
              "    second = fee()\n    fee = other\n    return first, second, fee()\n")
    fixture_repository(repo, {"shop/calc.py": "def total(): return 17\n", "shop/cart.py": source},
                       "Parameter and local import [skip ci]")
    index = inventory(repo, ".")
    for query in ("checkout", "calls:checkout", "callers:total"):
        result = search_index(index, query)
        sites = [(e["source_line"], e["target_path"]) for row in result["results"] for e in row["relations"]]
        assert sites == [(4, "shop/calc.py")]
        assert result["coverage"]["unresolved_calls"] == 2
    view = Conversation().preview("Explain total() in shop/calc.py for `checkout`", ChatSettings(),
                                  GitScope(repo, ".", tmp_path / "profile"))
    assert {3, 4} <= set(dict(view.lines_by_path)["shop/cart.py"])


@pytest.mark.parametrize("statement, expected", [
    ("with manager(fee()) as fee: pass", True),
    ("with manager() as fee: return fee()", False),
    ("with manager(fee()) as (_, fee): pass", True),
    ("with manager() as fee, manager(fee()): pass", False),
    ("async with manager(prices.total()) as alias.total: pass", True),
    ("async with manager() as alias.total: return prices.total()", False),
])
def test_context_manager_binds_its_target_after_the_input(tmp_path, statement, expected):
    repo = tmp_path / "repo"
    source = ("from . import calc as prices, calc as alias\n"
              "async def checkout(manager):\n    from .calc import total as fee\n"
              f"    {statement}\n")
    fixture_repository(repo, {"shop/calc.py": "def total(): return 17\n", "shop/cart.py": source},
                       "Context manager binding [skip ci]")
    index = inventory(repo, ".")
    for query in ("checkout", "calls:checkout", "callers:total"):
        result = search_index(index, query)
        sites = {(e["source_line"], e["target_path"]) for row in result["results"] for e in row["relations"]}
        assert sites == ({(4, "shop/calc.py")} if expected else set())
    view = Conversation().preview("Explain total() in shop/calc.py for `checkout`", ChatSettings(),
                                  GitScope(repo, ".", tmp_path / "profile"))
    assert ("shop/cart.py" in dict(view.lines_by_path)) is expected


@pytest.mark.parametrize("source, expected", [
    ("import shop.calc\nrates = shop.calc\nshop.calc = None\n"
     "def checkout(): return rates.total()\n", True),
    ("import shop.calc\nshop.calc = None\nrates = shop.calc\n"
     "def checkout(): return rates.total()\n", False),
    ("import shop.calc\nshop.calc = None\ncallback = shop.calc.total\n"
     "def checkout(): return callback()\n", False),
    ("from . import calc\ndef checkout(other):\n    rates = calc\n"
     "    if other: rates.total = other\n    return calc.total()\n", False),
    ("from . import calc\ndef checkout(other):\n    rates = calc\n"
     "    if other: del rates.unit\n    return calc.total()\n", True),
    ("from . import calc\ndef checkout(other):\n    rates = calc\n"
     "    if other: del rates.total\n    callback = calc.total\n    return callback()\n", False),
    ("from .calc import total\ncallback = total\ndef checkout(other):\n    global callback\n"
     "    result = callback()\n    callback = other\n    return result\n", True),
    ("from .calc import total\ncallback = total\ndef checkout(other):\n    global callback\n"
     "    callback = other\n    return callback()\n", False),
    ("from .other import subtotal\ndef checkout():\n    total = subtotal\n    return total()\n", False),
])
def test_copied_binding_lifetime_in_search_and_context(tmp_path, source, expected):
    repo = tmp_path / "repo"
    target = "shop/calc.py"
    fixture_repository(repo, {target: "def total(): return 17\n", "shop/other.py": "def subtotal(): return 42\n",
                              "shop/cart.py": source}, "Copied binding lifetime [skip ci]")
    index = inventory(repo, ".")
    for query in ("checkout", "calls:checkout", "callers:total"):
        result = search_index(index, query)
        sites = [edge["target_path"] for row in result["results"] for edge in row["relations"]]
        assert (target in sites) is expected
    preview = Conversation().preview("Explain total() in shop/calc.py for `checkout`", ChatSettings(),
                                     GitScope(repo, ".", tmp_path / "profile"))
    assert ("shop/cart.py" in dict(preview.lines_by_path)) is expected


@pytest.mark.parametrize("steps, resolved", [(16, True), (17, False)])
def test_alias_proof_is_complete_or_unresolved(tmp_path, steps, resolved):
    repo = tmp_path / "repo"
    chain = "".join(f"    fee{i + 1} = fee{i}\n" for i in range(steps))
    source = f"from .calc import total as fee0\ndef checkout():\n{chain}    return fee{steps}()\n"
    fixture_repository(repo, {"shop/calc.py": "def total(): return 17\n", "shop/cart.py": source},
                       "Bounded assignment proof [skip ci]")
    result = search_index(inventory(repo, "."), "callers:total")
    assert bool(result["results"]) is resolved
    preview = Conversation().preview("Explain total() in shop/calc.py for `checkout`", ChatSettings(),
                                     GitScope(repo, ".", tmp_path / "profile"))
    selected = dict(preview.lines_by_path)
    if resolved:
        assert set(selected["shop/cart.py"]) == set(range(1, steps + 4))
    else:
        assert "shop/cart.py" not in selected


@pytest.mark.parametrize("prefix, proof", [
    ("from .calc import total as temp\nfee = temp\ndel temp\n", (1, 2)),
    ("from . import calc as temp\nfee = temp.total\ntemp = None\n", (1, 2)),
    ("from .calc import total as temp\nfee = temp\nfrom .other import total as temp\n", (1, 2)),
    ("from .other import total as temp\nfee = temp\nfrom .calc import total as temp\n", ()),
    ("from .calc import total as temp\ndel temp\nfee = temp\n", ()),
    ("from . import calc as a, calc as b\nb.total = None\ndel b\nfee = a.total\n", ()),
    ("from . import calc as a, calc as b\nfee = a.total\nb.total = None\ndel b\n", (1, 2)),
])
def test_module_capture_survives_only_a_later_change_to_its_source(tmp_path, prefix, proof):
    repo = tmp_path / "repo"
    target, client = "shop/calc.py", "shop/cart.py"
    source = prefix + "def checkout(): return fee()\n"
    fixture_repository(repo, {
        target: "def total(): return 17\n", "shop/other.py": "def total(): return 98\n", client: source,
    }, "Capture lifetime [skip ci]")
    index = inventory(repo, ".")
    for query in ("checkout", "calls:checkout", "callers:total"):
        sites = {edge["target_path"] for row in search_index(index, query)["results"] for edge in row["relations"]}
        assert (target in sites) is bool(proof)
    preview = Conversation().preview("Explain total() in shop/calc.py for `checkout`", ChatSettings(),
                                     GitScope(repo, ".", tmp_path / "profile"))
    selected = dict(preview.lines_by_path)
    assert (client in selected) is bool(proof)
    if proof:
        assert set(proof) <= set(selected[client])


@pytest.mark.parametrize("placement", ["module", "function", "global", "crossover"])
@pytest.mark.parametrize("before", [True, False])
def test_unreportable_copy_still_invalidates_a_member_at_the_write(tmp_path, placement, before):
    copies = [f"p{i + 1} = p{i}" for i in range(18)]
    writes = ["p18.total = alternate", "apply = p0.total"]
    if not before:
        writes.reverse()
    prefix = ["from . import calc as p0", "from .other import total as alternate"]
    split = {"module": 18, "function": 0, "global": 18, "crossover": 16}[placement]
    prefix.extend(copies[:split])
    if placement == "module":
        prefix.extend(writes)
    body = copies[split:] + (writes if placement != "module" else []) + ["return apply()"]
    source = "\n".join([*prefix, "def checkout():", *("    " + line for line in body)]) + "\n"
    repo = tmp_path / "repo"
    target, client = "shop/calc.py", "shop/cart.py"
    fixture_repository(repo, {
        target: "def total(): return 1\n", "shop/other.py": "def total(): return 2\n", client: source,
    }, "Copy limit and member writes [skip ci]")
    rows = search_index(inventory(repo, "."), "callers:total")["results"]
    expected = not before
    assert any(e["target_path"] == target for row in rows for e in row["relations"]) is expected
    view = Conversation().preview("Explain total() in shop/calc.py for `checkout`", ChatSettings(),
                                  GitScope(repo, ".", tmp_path / "profile"))
    assert (client in dict(view.lines_by_path)) is expected


@pytest.mark.parametrize("body, expected", [
    ("temp = calc.total\none = temp()\ntemp = other.total\nreturn one, temp()", {4}),
    ("temp = other.total\none = temp()\ntemp = calc.total\nreturn one, temp()", {6}),
    ("temp = calc.total\none = temp()\ntemp = callback\nreturn one, temp()", {4}),
    ("temp = calc.total\ntemp = temp()\nreturn callback(temp)", {4}),
    ("temp = calc.total\ndel temp\nreturn temp()", set()),
    ("temp = calc.total\nif callback: temp = callback\nreturn temp()", set()),
    ("temp = calc\ntemp.total = callback\ntemp = None\nreturn calc.total()", set()),
    ("temp = other\ntemp.total = callback\ntemp = calc\nreturn temp.total()", {6}),
    ("temp = calc\nfirst = temp.total()\ntemp = other\ntemp.total = callback\nreturn calc.total()", {4, 7}),
    ("temp = calc.total\nitems = [temp() for temp in rows]\nresult = temp()\ndel temp\nreturn result", {5}),
])
def test_local_copy_resolves_at_each_use_not_at_the_end_of_the_function(tmp_path, body, expected):
    repo = tmp_path / "repo"
    source = ("from . import calc, other\ndef checkout(callback, rows):\n    "
              + body.replace("\n", "\n    ") + "\n")
    target, client = "shop/calc.py", "shop/cart.py"
    fixture_repository(repo, {
        target: "def total(): return 1\n", "shop/other.py": "def total(): return 2\n", client: source,
    }, "Reused local aliases [skip ci]")
    index = inventory(repo, ".")
    for query in ("checkout", "calls:checkout", "callers:total"):
        found = search_index(index, query)
        lines = {edge["source_line"] for row in found["results"] for edge in row["relations"]
                 if edge["source_path"] == client and edge["target_path"] == target}
        assert lines == expected
    preview = Conversation().preview("Explain total() in shop/calc.py for `checkout`", ChatSettings(),
                                     GitScope(repo, ".", tmp_path / "profile"))
    selected = dict(preview.lines_by_path)
    assert (client in selected) is bool(expected)
    if expected:
        assert {1, *expected} <= set(selected[client])


@pytest.mark.parametrize("steps, resolved", [(16, True), (17, False)])
def test_chained_assignment_counts_lines_once_across_every_name(tmp_path, steps, resolved):
    repo = tmp_path / "repo"
    steps_text = "".join(f"    hold{i} = fee{i + 1} = fee{i}\n" for i in range(steps))
    client = "shop/cart.py"
    source = f"from .calc import total as fee0\ndef checkout():\n{steps_text}    return fee{steps}()\n"
    fixture_repository(repo, {"shop/calc.py": "def total(): return 1\n", client: source},
                       "Chained proof [skip ci]")
    result = search_index(inventory(repo, "."), "callers:total")
    assert bool(result["results"]) is resolved
    preview = Conversation().preview("Explain total() in shop/calc.py for `checkout`", ChatSettings(),
                                     GitScope(repo, ".", tmp_path / "profile"))
    selected = dict(preview.lines_by_path)
    if resolved:
        assert selected[client] == tuple(range(1, steps + 4))
    else:
        assert client not in selected


@pytest.mark.parametrize("body, expected", [
    ("first = second = calc\n    first = None\n    return second.total()", True),
    ("first = second = calc\n    if replace: first.total = replace\n    return second.total()", False),
    ("first = second = calc\n    second.total = replace\n    return calc.total()", False),
    ("current = calc\n    current = saved = current.total\n    return saved()", True),
    ("old = saved = calc.total\n    saved = replace\n    return old()", True),
    ("first = saved = calc.total\n    if replace: saved = replace\n    return saved()", False),
    ("first = saved = calc.total\n    first = saved = replace\n    return saved()", False),
    ("first = saved = (calc.total, replace)\n    return saved()", False),
])
def test_chained_assignment_tracks_each_binding_and_shared_member_writes(tmp_path, body, expected):
    source = "from . import calculo as calc\ndef fechar_caixa(replace):\n    " + body + "\n"
    assert _observe(tmp_path, source) is expected


@pytest.mark.parametrize("body, expected", [
    ("from . import calculo as unit\nunit: object = unit.total\nreturn unit()", True),
    ("from . import calculo as unit\nunit = saved = unit.total\ndel unit\nreturn saved()", True),
    ("from . import calculo as unit\nunit = unit.total\nunit = replace\nreturn unit()", False),
    ("from . import calculo as unit\nunit = unit.total\nif replace: unit = replace\nreturn unit()", False),
    ("from . import outro as unit\nunit = rates\nunit.total = replace\nreturn rates.total()", False),
    ("from . import outro as unit\nunit = rates\nif replace: unit.total = replace\nreturn rates.total()", False),
    ("from . import outro as unit\nunit.total = replace\nunit = rates\nreturn unit.total()", True),
    ("from . import calculo as unit\nunit.total = replace\nunit = rates\nreturn unit.total()", False),
    ("from . import calculo as unit\nunit = backup\nfrom . import calculo as unit\nreturn unit.total()", True),
    ("from . import outro as unit\nunit = rates\nsaved = unit.total\nfrom . import outro as unit\nreturn saved()", True),
    ("from . import calculo as unit\nunit = unit.total\nfrom . import outro as unit\nreturn unit()", False),
    ("unit = unit.total\nreturn unit()\nfrom . import calculo as unit", False),
])
def test_reused_local_import_follows_the_value_at_each_store(tmp_path, body, expected):
    source = ("from . import calculo as rates, outro as backup\ndef fechar_caixa(replace):\n    "
              + body.replace("\n", "\n    ") + "\n")
    assert _observe(tmp_path, source) is expected


@pytest.mark.parametrize("body, expected", [
    ("if flag: unit.total = change\nfrom . import calculo as unit\nreturn unit.total()", True),
    ("unit = backup\nif flag: unit.total = change\nunit = rates\nreturn unit.total()", True),
    ("unit = rates\nunit = backup\nif flag: unit.total = change\nreturn rates.total()", True),
    ("amount = rates.total()\nif flag: rates.total = change\nreturn amount", True),
    ("unit = rates\nif flag: unit.total = change\nunit = backup\nreturn rates.total()", False),
    ("unit = backup\nif flag: unit.total = change\nunit = rates\nif flag: unit.total = change\nreturn rates.total()", False),
    ("for index in (0, 1):\n    if index: return rates.total()\n    rates.total = change", False),
])
def test_conditional_member_uses_the_name_at_the_enclosing_statement(tmp_path, body, expected):
    source = ("from . import calculo as rates, outro as backup\ndef fechar_caixa(flag, unit, change):\n    "
              + body.replace("\n", "\n    ") + "\n")
    assert _observe(tmp_path, source) is expected


def test_local_import_switch_keeps_distinct_destinations_at_each_call(tmp_path):
    repo = tmp_path / "repo"
    source = ("def checkout():\n    from .first import total\n    initial = total()\n"
              "    from .second import total\n    middle = total()\n"
              "    from .first import total\n    return initial, middle, total()\n")
    fixture_repository(repo, {
        "shop/first.py": "def total(): return 17\n",
        "shop/second.py": "def total(): return 99\n",
        "shop/cart.py": source,
    }, "Local import switch [skip ci]")
    index = inventory(repo, ".")
    for query in ("checkout", "calls:checkout", "callers:total"):
        report = search_index(index, query)
        hits = sorted((edge["source_line"], edge["target_path"]) for row in report["results"]
                      for edge in row["relations"] if edge["source_path"] == "shop/cart.py")
        assert hits == [(3, "shop/first.py"), (5, "shop/second.py"), (7, "shop/first.py")]
        assert report["coverage"]["unresolved_calls"] == 0
    scope = GitScope(repo, ".", tmp_path / "profile")
    for module, expected in (("first", {2, 3, 6, 7}), ("second", {4, 5})):
        question = f"Explain total() in shop/{module}.py for `checkout`"
        preview = Conversation().preview(question, ChatSettings(budget=2600), scope)
        assert expected <= set(dict(preview.lines_by_path)["shop/cart.py"])


@pytest.mark.parametrize("body, expected", [
    ("from . import outro as aux\nfrom . import calculo as aux\nreturn aux.Conta().total()", True),
    ("from . import calculo as aux\nfrom . import outro as aux\nreturn aux.Conta().total()", False),
    ("from .calculo import Conta as Box\nbox = Box()\nfrom .outro import Conta as Box\nreturn Box().total()", False),
    ("from .calculo import Conta as Box\nvalue = Box().total()\nfrom .outro import Conta as Box\nreturn value", True),
])
def test_method_receiver_follows_the_current_local_import(tmp_path, body, expected):
    caller = "def fechar_caixa():\n    " + body.replace("\n", "\n    ") + "\n"
    assert _observe(tmp_path, caller, method=True) is expected


@pytest.mark.parametrize("before, after, expected", [
    ("import price", "import spare as price", False),
    ("import spare as price", "import price", True),
    ("import spare as price", "if flag: import price", True),
])
def test_member_change_stays_on_the_plain_module_import_that_received_it(tmp_path, before, after, expected):
    repo = tmp_path / "repo"
    source = ("def checkout(other, flag):\n    import price as original\n"
              f"    {before}\n    price.total = other\n    {after}\n    return original.total()\n")
    fixture_repository(repo, {
        "price.py": "def total(): return 17\n", "spare.py": "def total(): return 99\n", "cart.py": source,
    }, "Member change on a reused root [skip ci]")
    result = search_index(inventory(repo, "."), "calls:checkout")
    links = [(e["source_line"], e["target_path"]) for row in result["results"] for e in row["relations"]]
    assert links == ([(6, "price.py")] if expected else [])
    view = Conversation().preview("Explain total() in price.py for `checkout`", ChatSettings(),
                                  GitScope(repo, ".", tmp_path / "profile"))
    assert ("cart.py" in dict(view.lines_by_path)) is expected


@pytest.mark.parametrize("change", ["import spare as unit", "unit = fallback", "unit = None"])
@pytest.mark.parametrize("body, expected", [
    ("unit.total = other\nif flag: {change}\nreturn original.total()", False),
    ("if flag: {change}\nunit.total = other\nreturn original.total()", False),
    ("amount = unit.total()\nif flag: {change}\nreturn amount", True),
    ("if flag: {change}\nreturn unit.total()", False),
    ("if flag: {change}\nimport price as unit\nreturn unit.total()", True),
    ("if flag: {change}\nunit = original\nreturn unit.total()", True),
    ("if flag: {change}\nunit = fallback\nunit.total = other\nreturn original.total()", True),
])
def test_conditional_rebinding_has_a_start_and_a_direct_reset(tmp_path, body, change, expected):
    source = ("def checkout(other, flag):\n    import price as original, spare as fallback\n"
              "    import price as unit\n    " + body.format(change=change).replace("\n", "\n    ") + "\n")
    repo = tmp_path / "repo"
    fixture_repository(repo, {
        "price.py": "def total(): return 17\n", "spare.py": "def total(): return 99\n", "cart.py": source,
    }, "Conditional local source [skip ci]")
    index = inventory(repo, ".")
    for query in ("checkout", "calls:checkout", "callers:total"):
        links = [e["target_path"] for row in search_index(index, query)["results"] for e in row["relations"]]
        assert links == (["price.py"] if expected else [])
    view = Conversation().preview("Explain total() in price.py for `checkout`", ChatSettings(),
                                  GitScope(repo, ".", tmp_path / "profile"))
    assert ("cart.py" in dict(view.lines_by_path)) is expected


@pytest.mark.parametrize("target, expected", [
    ("unit.total in (other,)", False),
    ("unit in others for unit.total in (other,)", True),
    ("unit.value in (other,)", True),
])
def test_comprehension_distinguishes_possible_modules_from_iteration_names(tmp_path, target, expected):
    source = ("def fechar_caixa(flag, others, other):\n    from . import calculo as source, outro as unit\n"
              "    if flag: unit = source\n"
              f"    changed = [1 for {target}]\n    return source.total()\n")
    assert _observe(tmp_path, source) is expected


@pytest.mark.parametrize("body, expected", [
    ("value = unit.total()\nif flag: unit = spare\nreturn value", True),
    ("if flag: unit = spare\ncopy = unit\ncopy.total = changed\nreturn prices.total()", False),
    ("if flag: unit = spare\nunit = spare\nunit.total = changed\nreturn prices.total()", True),
    ("unit = spare\nif flag: temp = prices; unit = temp\nunit.total = changed\nreturn prices.total()", False),
])
def test_conditional_changes_to_a_copy_of_a_module_level_import(tmp_path, body, expected):
    caller = ("from . import calculo as prices, outro as spare\ndef fechar_caixa(flag, changed):\n"
              "    unit = prices\n    " + body.replace("\n", "\n    ") + "\n")
    assert _observe(tmp_path, caller) is expected
