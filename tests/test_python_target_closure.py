"""Collect a Python function or method and its same-file dependencies."""

import pytest

from anaconda_harness.slicing import _conversation_source_variants, dependency_rows

FILLER = "".join(f"# linha alheia {i}\n" for i in range(30))
BUDGET = 64_000


def _closure(source, name, budget=BUDGET):
    body, module, helper, expanded, external = _conversation_source_variants(source, name, budget)
    assert body == module == helper == expanded
    return body, external


def _lines(source, *needles):
    rows = source.splitlines()
    return {rows.index(needle) + 1 for needle in needles}


def _text(rows):
    return "\n".join(rows.values())


def test_function_brings_every_direct_helper_including_comprehension_lambda_and_closure_calls():
    source = ("def um(x):\n    return x\n"
              "def dois(x):\n    return x * 2\n"
              "def tres(x):\n    return x * 3\n"
              "def quatro(x):\n    return x * 4\n"
              "def alheia():\n    return 'FORA'\n"
              + FILLER +
              "def alvo(itens):\n"
              "    a = [dois(i) for i in itens]\n"
              "    f = lambda v: tres(v)\n"
              "    def interna(v):\n        return quatro(v)\n"
              "    return um(a), f(1), interna(2)\n")
    rows, _ = _closure(source, "alvo")
    for helper in ("def um(x):", "def dois(x):", "def tres(x):", "def quatro(x):"):
        assert helper in rows.values()
    assert "FORA" not in _text(rows) and "linha alheia" not in _text(rows)


def test_called_helper_body_is_depth_one_only():
    source = ("def folha():\n    return 'PROFUNDO'\n"
              "def meio():\n    return folha()\n" + FILLER +
              "def alvo():\n    return meio()\n")
    rows, _ = _closure(source, "alvo")
    assert "    return folha()" in rows.values()
    assert "PROFUNDO" not in _text(rows)


def test_function_brings_module_classes_used_with_their_header_dependencies():
    source = ("from dataclasses import dataclass\n"
              "import os\n"
              "class ErroBase(Exception):\n    pass\n"
              "class ErroValor(ErroBase):\n    pass\n"
              "@dataclass(frozen=True)\nclass Item:\n    nome: str\n"
              "class Alheia:\n    FORA = 1\n" + FILLER +
              "def alvo(nome):\n"
              "    if not nome:\n        raise ErroValor(nome)\n"
              "    return Item(nome)\n")
    rows, _ = _closure(source, "alvo")
    expected = _lines(source, "from dataclasses import dataclass", "class ErroBase(Exception):",
                      "class ErroValor(ErroBase):", "@dataclass(frozen=True)", "class Item:", "    nome: str")
    assert expected <= rows.keys()
    assert "FORA" not in _text(rows) and "import os" not in rows.values()


def test_module_state_with_any_initializer_is_closed_transitively():
    source = ("import json\n"
              "def carregar():\n    return json.loads('{}')\n"
              "BASE = carregar()\n"
              "PADRAO = {\n    'base': BASE,\n}\n"
              "CONTADOR = 0\n"
              "REGISTRO = []\n"
              "REGISTRO.append('inicial')\n"
              "OUTRO = 'FORA'\n" + FILLER +
              "def alvo():\n"
              "    global CONTADOR\n"
              "    CONTADOR += 1\n"
              "    return PADRAO, REGISTRO\n")
    rows, _ = _closure(source, "alvo")
    expected = _lines(source, "import json", "def carregar():", "    return json.loads('{}')", "BASE = carregar()",
                      "PADRAO = {", "    'base': BASE,", "}", "CONTADOR = 0", "REGISTRO = []",
                      "REGISTRO.append('inicial')")
    assert expected <= rows.keys()
    assert "FORA" not in _text(rows)


def test_shadowed_names_are_not_dependencies():
    source = ("def ajuda(x):\n    return 'FORA'\n" + FILLER +
              "def alvo(ajuda, itens):\n"
              "    return ajuda(1), [ajuda(i) for ajuda in itens]\n")
    rows, _ = _closure(source, "alvo")
    assert "FORA" not in _text(rows)


METHOD = ("import math\n"
          "ESCALA = 10\n"
          "TAXA = 2\n"
          "def arredondar(v):\n    return math.ceil(v)\n"
          "class Base:\n    def herdado(self):\n        return 'BASE'\n"
          + FILLER +
          "class Conta(Base):\n"
          "    LIMITE = TAXA * 3\n"
          "    ALHEIO = 'FORA_ATRIBUTO'\n"
          "    def __init__(self, saldo):\n"
          "        self.saldo = saldo * ESCALA\n"
          "        self.historico = []\n"
          "    def _registrar(self, valor):\n"
          "        self.historico.append(valor)\n"
          "    def alheio(self):\n"
          "        return 'FORA_METODO'\n"
          "    def sacar(self, valor):\n"
          "        if valor > self.LIMITE:\n"
          "            raise ValueError(valor)\n"
          "        self._registrar(valor)\n"
          "        self.saldo -= arredondar(valor)\n"
          "        return self.saldo\n"
          + FILLER)


def test_method_target_brings_class_header_attributes_init_siblings_and_module_dependencies():
    rows, external = _closure(METHOD, "Conta.sacar")
    expected = _lines(METHOD, "import math", "ESCALA = 10", "TAXA = 2", "def arredondar(v):", "class Base:",
                      "class Conta(Base):", "    LIMITE = TAXA * 3", "    def __init__(self, saldo):",
                      "        self.saldo = saldo * ESCALA", "    def _registrar(self, valor):",
                      "        self.historico.append(valor)", "    def sacar(self, valor):",
                      "        return self.saldo")
    assert expected <= rows.keys()
    text = _text(rows)
    assert "FORA_ATRIBUTO" not in text and "FORA_METODO" not in text and "linha alheia" not in text
    assert "arredondar" in external


@pytest.mark.parametrize("source", [
    "class A:\n    def m(self):\n        return 1\nclass A:\n    def m(self):\n        return 2\n",
    "class A:\n    def m(self):\n        return 1\n    def m(self):\n        return 2\n",
    "class A:\n    def m(self):\n        return 1\n    m = staticmethod(m)\n",
    "class A:\n    pass\n",
    "if x:\n    class A:\n        def m(self):\n            return 1\n",
    "def alvo():\n    return 1\ndef alvo():\n    return 2\n",
], ids=["duplicated-class", "duplicated-method", "rebound-method", "missing-method", "conditional-class",
        "duplicated-function"])
def test_unproven_target_returns_no_rows(source):
    name = "alvo" if "def alvo" in source else "A.m"
    rows, _ = _closure(source + FILLER, name)
    assert rows == {}


@pytest.mark.parametrize("module", [
    "from pacote import *\n",
    "A = 1; ajuda = 2\n",
], ids=["wildcard", "shared-line"])
def test_unresolvable_dependency_returns_no_rows(module):
    source = module + FILLER + "def alvo():\n    return ajuda\n"
    rows, _ = _closure(source, "alvo")
    assert rows == {}


def test_conditional_module_binding_keeps_every_defining_statement():
    source = ("try:\n    import rapido as motor\nexcept ImportError:\n    motor = None\n"
              + FILLER + "def alvo():\n    return motor\n")
    rows, _ = _closure(source, "alvo")
    assert set(range(1, 5)) <= rows.keys()


def test_called_helper_brings_module_state_it_reads_but_not_its_calls():
    source = ("BASE = 2\nLIMITE = BASE * 5\nALHEIO = 'FORA'\n"
              "def folha():\n    return 'PROFUNDO'\n"
              "def meio(x):\n    return folha() + min(x, LIMITE)\n" + FILLER +
              "def alvo(x):\n    return meio(x)\n")
    rows, _ = _closure(source, "alvo")
    assert {"BASE = 2", "LIMITE = BASE * 5", "def meio(x):"} <= set(rows.values())
    assert "PROFUNDO" not in _text(rows) and "FORA" not in _text(rows)


def test_called_sibling_method_brings_module_state_it_reads():
    source = ("TAXA = 3\nALHEIO = 'FORA'\n" + FILLER +
              "class Conta:\n"
              "    def taxa(self):\n        return TAXA\n"
              "    def total(self):\n        return self.taxa()\n")
    rows, _ = _closure(source, "Conta.total")
    assert {"TAXA = 3", "    def taxa(self):"} <= set(rows.values()) and "FORA" not in _text(rows)


def _attribute_writers(count):
    return "".join(f"    def escrever{n}(self, v):\n        self.itens = v\n" for n in range(count))


def test_attribute_writers_are_skipped_when_the_class_has_too_many():
    head = "class Lista:\n    def __init__(self):\n        self.itens = []\n"
    tail = "    def todos(self):\n        return self.itens\n"
    rows, _ = _closure(head + _attribute_writers(5) + tail + FILLER, "Lista.todos")
    assert _text(rows).count("self.itens = v") == 5
    rows, _ = _closure(head + _attribute_writers(6) + tail + FILLER, "Lista.todos")
    assert "self.itens = v" not in _text(rows) and "def todos(self):" in _text(rows)


@pytest.mark.parametrize("factory", ["load()", "{'rate': load()}['rate']", "Box.rate"])
def test_member_read_does_not_hide_initializer_needed_by_target(factory):
    source = ("def load(): return 7\n"
              "class Box: rate = 7\n"
              f"RATE = {factory}\n"
              "class Invoice:\n"
              "    def fee(self): return RATE\n"
              "    def charge(self): return RATE + self.fee()\n")
    rows, _ = _closure(source, "Invoice.charge")
    # The sibling is visited first and reaches RATE with a one-level limit.
    required = 2 if factory == "Box.rate" else 1
    assert set(rows) == {required, 3, 4, 5, 6}


def test_helper_keeps_the_initializer_of_module_state_without_following_body_calls():
    source = ("def load(): return 7\n"
              "def extra(): return 1\n"
              "RATE = load()\n"
              "def fee(): return RATE + extra()\n"
              "def charge(): return fee()\n")
    rows, _ = _closure(source, "charge")
    assert set(rows) == {1, 3, 4, 5}


@pytest.mark.parametrize("helper", [
    "def fee(RATE=2): return RATE",
    "def fee():\n    RATE = 2\n    return RATE",
    "def fee(): return sum(RATE for RATE in (2,))",
])
def test_local_helper_binding_cannot_pull_in_module_state(helper):
    source = f"def load(): return 7\nRATE = load()\n{helper}\ndef charge(): return fee()\n"
    rows, _ = _closure(source, "charge")
    assert set(rows) == set(range(3, len(source.splitlines()) + 1))


def test_initialized_dependency_does_not_use_a_factory_parameter_as_a_global():
    source = "FEE = 11\ndef factory(FEE=7): return FEE\nRATE = factory()\n"
    assert set(dependency_rows(source, "RATE")) == {2, 3}


def test_cached_state_cycle_preserves_factory_and_target_once():
    source = ("def load(): return 7\n"
              "def helper(): return STATE['rate']\n"
              "STATE = {'helper': helper, 'rate': load()}\n"
              "def charge(): return helper()\n")
    rows, _ = _closure(source, "charge")
    assert set(rows) == {1, 2, 3, 4}


@pytest.mark.parametrize(("expression", "reads_module"), [
    ("sum(rate for rate in (2, 3))", False),
    ("(lambda rate: rate)(2)", False),
    ("sum(rate for rate in (rate, 3))", True),
    ("(lambda rate=rate: rate)()", True),
])
def test_initializer_uses_only_free_names_in_expression_scopes(expression, reads_module):
    source = ("def load(): return 7\n"
              "rate = load()\n"
              f"BASE = {expression}\n"
              "def fee(): return BASE\n"
              "def charge(): return fee()\n")
    rows, _ = _closure(source, "charge")
    assert set(rows) == ({1, 2, 3, 4, 5} if reads_module else {3, 4, 5})


@pytest.mark.parametrize("setup", [
    "registry = tmp = {}",
    "registry = {}\ntmp = registry",
    "registry = {}\nview = registry\ntmp = view",
])
def test_helper_parameter_does_not_hide_changes_to_the_target_state(setup):
    source = (f"{setup}\n"
              "tmp[1] = 7\n"
              "del tmp\n"
              "tmp = {}\n"
              "tmp[1] = 19\n"
              "def fee(tmp): return tmp\n"
              "def charge(): return fee(2) + registry[1]\n")
    rows, _ = _closure(source, "charge")
    assert set(rows.values()) == {*setup.splitlines(), "tmp[1] = 7", "def fee(tmp): return tmp",
                                  "def charge(): return fee(2) + registry[1]"}


def test_unrelated_helper_keeps_state_writes_through_chained_assignment():
    source = ("registry = tmp = {}\n"
              "tmp.update(rate=7)\n"
              "def fee(): return registry['rate']\n"
              "def charge(): return fee()\n")
    rows, _ = _closure(source, "charge")
    assert set(rows) == {1, 2, 3, 4}


@pytest.mark.parametrize("replacement", ["tmp = {}", "registry = {}"])
def test_replaced_alias_does_not_contribute_unrelated_module_writes(replacement):
    source = ("registry = tmp = {}\n"
              f"{replacement}\n"
              "tmp['unused'] = 7\n"
              "def fee(tmp): return tmp\n"
              "def charge(): return fee(2) + len(registry)\n")
    rows, _ = _closure(source, "charge")
    assert {4, 5} <= rows.keys()
    assert "tmp['unused'] = 7" not in rows.values()


@pytest.mark.parametrize("write", [
    "for key in (1, 2): tmp[key] = amount()",
    "if ready: tmp[1] = amount()",
])
def test_module_block_can_initialize_shared_state(write):
    source = ("def amount(): return 7\n"
              "ready = True\n"
              "registry = tmp = {}\n"
              f"{write}\n"
              "def charge(): return registry[1]\n")
    rows, _ = _closure(source, "charge")
    assert set(rows) == ({1, 2, 3, 4, 5} if "ready" in write else {1, 3, 4, 5})


def test_loop_target_does_not_mutate_the_previous_object():
    source = ("registry = tmp = {}\n"
              "for tmp in ({},): tmp[1] = 7\n"
              "def charge(): return len(registry)\n")
    rows, _ = _closure(source, "charge")
    assert set(rows) == {1, 3}


def test_script_exit_is_not_an_initializer_for_an_import():
    source = ("import sys\n"
              "def launch(): return 0\n"
              "def runtime_name(): return sys.implementation.name\n"
              "if __name__ == '__main__': sys.exit(launch())\n")
    rows, _ = _closure(source, "runtime_name")
    assert set(rows) == {1, 3}


def test_loop_mutation_does_not_pull_in_a_later_use_of_the_same_alias():
    source = ("registry = tmp = {}\n"
              "for key in (1, 2): tmp[key] = 7\n"
              "del tmp, key\n"
              "other = tmp = {}\n"
              "tmp[3] = 21\n"
              "def charge(): return registry[1]\n")
    rows, _ = _closure(source, "charge")
    assert set(rows) == {1, 2, 6}


@pytest.mark.parametrize("setup", [
    "saved = items.append(price())",
    "saved: object = items.append(price())",
    "def fee(arg=items.append(price())): pass",
    "async def fee(*, arg=items.append(price())): pass",
])
def test_module_write_in_a_default_or_assignment_runs_before_the_target(setup):
    source = f"def price(): return 7\nitems = []\n{setup}\ndef charge(): return sum(items)\n"
    rows, _ = _closure(source, "charge")
    assert set(rows) == {1, 2, 3, 4}


@pytest.mark.parametrize("setup", [
    "saved = items.count(7)",
    "def fee(n=items.count(7)): pass",
    "def fee(): items.append(7)",
    "def fee(arg=lambda: items.append(7)): pass",
])
def test_unevaluated_or_read_only_calls_do_not_initialize_the_target(setup):
    source = f"items = []\n{setup}\ndef charge(): return sum(items)\n"
    rows, _ = _closure(source, "charge")
    assert set(rows) == {1, 3}


def test_default_preserves_the_previous_alias_and_the_call_that_supply_a_write():
    source = ("def price(): return 7\n"
              "items = []\n"
              "view = items\n"
              "def register(*, entry=view.append(price())): pass\n"
              "view = []\n"
              "def unrelated(arg=view.append(19)): pass\n"
              "def charge(): return sum(items)\n")
    rows, _ = _closure(source, "charge")
    assert set(rows) == {1, 2, 3, 4, 7}


@pytest.mark.parametrize(("setup", "expression"), [
    ("import operator as obj\nresult = obj.add(137, 12)", "obj.mul(3, 2)"),
    ("class Counter:\n    def add(self, x): return x + 1\nobj = Counter()\n"
     "def fee(value=obj.add(137)): pass", "obj.add(5)"),
    ("obj = []\nview = obj\nobj = []\nresult = obj.append(137)", "sum(view)"),
    ("obj = []\nview = obj\nview = []\ndef fee(value=obj.append(137)): pass", "sum(view)"),
    ("obj = []\nresult = obj.append(137)\nobj = []", "sum(obj)"),
])
def test_a_method_name_or_a_reused_name_does_not_prove_a_container_write(setup, expression):
    rows, _ = _closure(f"{setup}\ndef charge(): return {expression}\n", "charge")
    assert "137" not in _text(rows)
    assert f"def charge(): return {expression}" in rows.values()


@pytest.mark.parametrize("call", [
    "write(price())",
    "result = write(price())",
    "def configure(*, fee=write(price())): pass",
])
def test_copied_mutator_keeps_the_receiver_and_the_arguments_at_the_call(call):
    source = ("def price(): return 7\n"
              "fees = []\n"
              "current = fees\n"
              "add = current.append\n"
              "write = add\n"
              "current = []\n"
              "add = current.append\n"
              "add(300)\n"
              f"{call}\n"
              "def charge(): return sum(fees)\n")
    rows, _ = _closure(source, "charge")
    assert set(rows) == {1, 2, 3, 4, 5, 9, 10}


@pytest.mark.parametrize("setup", [
    "write = fees.append\nwrite = other.append\nwrite(300)",
    "write = fees.append\ndel write\ndef write(x): return x\nwrite(300)",
    "write = fees.append\nfees = []\nwrite(300)",
    "write = fees.copy().append\nwrite(300)",
    "write = fees.count\nwrite(300)",
    "write = fees.append\ndef configure(): write(300)",
    "write = fees.append\ndef configure(fn=lambda: write(300)): pass",
    "class list:\n    @staticmethod\n    def append(items, fee): pass\nlist.append(fees, 300)",
    "current = fees\ncurrent = other\ncurrent += [300]",
])
def test_unrelated_or_deferred_calls_do_not_supply_fees(setup):
    source = f"fees = []\nother = []\n{setup}\ndef charge(): return sum(fees)\n"
    rows, _ = _closure(source, "charge")
    assert "300" not in _text(rows)
    assert "def charge(): return sum(fees)" in rows.values()


@pytest.mark.parametrize("operation", [
    "list.append(view, fee)",
    "receipt = list.append(view, fee)",
    "def configure(f=list.append(view, fee)): pass",
    "(current := view).append(fee)",
    "view += [fee]",
])
def test_a_write_through_an_alias_keeps_the_value_and_its_source(operation):
    source = ("fees = []\n"
              "view = fees\n"
              "fee = 7\n"
              f"{operation}\n"
              "view = []\n"
              "view.append(300)\n"
              "def charge(): return sum(fees)\n")
    rows, _ = _closure(source, "charge")
    assert set(rows) == {1, 2, 3, 4, 7}


def test_unpacking_reads_the_original_objects_before_replacing_either_name():
    source = ("fees = []\n"
              "other = []\n"
              "left = other\n"
              "right = fees\n"
              "left, right = right, left\n"
              "left.append(7)\n"
              "right.append(300)\n"
              "def charge(): return sum(fees)\n")
    rows, _ = _closure(source, "charge")
    assert set(rows) == {1, 2, 3, 4, 5, 6, 8}


def test_in_place_update_preserves_a_shared_container_for_later_writes():
    source = ("fees = set()\n"
              "view = fees\n"
              "view |= {5}\n"
              "view.add(7)\n"
              "def charge(): return sum(fees)\n")
    rows, _ = _closure(source, "charge")
    assert set(rows) == {1, 2, 3, 4, 5}


def test_constructor_lookup_precedes_the_later_definition_of_a_builtin():
    source = ("fees = bytearray()\n"
              "class bytearray:\n"
              "    @staticmethod\n"
              "    def append(values, x): return False\n"
              "bytearray.append(fees, 42)\n"
              "def charge(): return sum(fees)\n")
    rows, _ = _closure(source, "charge")
    assert set(rows) == {1, 6}


def test_constructor_defined_before_the_collection_is_still_required():
    source = ("def list(): return [7]\n"
              "fees = list()\n"
              "def charge(): return sum(fees)\n")
    rows, _ = _closure(source, "charge")
    assert set(rows) == {1, 2, 3}


@pytest.mark.parametrize(("operand", "shared"), [
    ("frozenset({2})", True),
    ("{2: 3}.keys()", False),
    ("{2: 3}.items()", False),
])
def test_set_union_can_replace_the_alias_instead_of_mutating_the_set(operand, shared):
    source = ("fees = {1}\n"
              "view = fees\n"
              f"view |= {operand}\n"
              "view.add(7)\n"
              "def charge(): return fees\n")
    rows, _ = _closure(source, "charge")
    assert set(rows) == ({1, 2, 3, 4, 5} if shared else {1, 5})


@pytest.mark.parametrize("write", [
    "add = fees.add\nadd(7)",
    "receipt = fees.add(7)",
    "set.add(fees, 7)",
    "def configure(fee=set.add(fees, 7)): pass",
])
def test_a_later_type_definition_does_not_erase_a_builtin_write(write):
    source = (f"fees = set()\n{write}\n"
              "class set:\n"
              "    @staticmethod\n"
              "    def add(values, fee): return 19\n"
              "def charge(): return sum(fees)\n")
    rows, _ = _closure(source, "charge")
    assert _text(rows) == f"fees = set()\n{write}\ndef charge(): return sum(fees)"


def test_a_later_type_is_still_visible_to_the_function_body():
    source = ("fees = set()\n"
              "class set: fee = 7\n"
              "def charge(): return sum(fees) + set.fee\n")
    rows, _ = _closure(source, "charge")
    assert set(rows) == {1, 2, 3}


@pytest.mark.parametrize("block", [
    "if ready: view.append(price())",
    "if not ready: pass\nelse: view.append(price())",
    "if ready: receipt = view.append(price())",
    "if ready: list.append(view, price())",
    "if ready: (current := view).append(price())",
    "if ready:\n    def configure(fee=view.append(price())): pass",
    "for n in (price(),): view.append(n)",
    "for n in (price(),): receipt = view.append(n)",
    "for n in (price(),): list.append(view, n)",
    "for n in ():\n    pass\nelse:\n    view.append(price())",
    "while ready:\n    view.append(price())\n    break",
    "for n in (price(),):\n    if ready: view.append(n)",
])
def test_block_write_keeps_its_original_alias_and_inputs(block):
    source = ("def price(): return 7\n"
              "ready = True\n"
              "fees = []\n"
              "view = fees\n"
              f"{block}\n"
              "view = []\n"
              "view.append(300)\n"
              "def charge(): return sum(fees)\n")
    rows, _ = _closure(source, "charge")
    expected = source.replace("view = []\nview.append(300)\n", "")
    if "ready" not in block:
        expected = expected.replace("ready = True\n", "")
    assert _text(rows) == expected.rstrip()


@pytest.mark.parametrize(("container", "method", "argument", "lookup"), [
    ("[]", "append", "n", "sum(fees)"),
    ("{}", "update", "daily=n", "sum(fees.values())"),
    ("set()", "add", "n", "sum(fees)"),
    ("bytearray()", "extend", "[n]", "sum(fees)"),
])
def test_bound_method_in_a_loop_keeps_the_captured_container(container, method, argument, lookup):
    source = (f"fees = {container}\n"
              "view = fees\n"
              f"store = view.{method}\n"
              f"view = {container}\n"
              f"for n in (7,): store({argument})\n"
              "def price(): return " + lookup + "\n"
              "def charge(): return price()\n")
    rows, _ = _closure(source, "charge")
    assert set(rows) == {1, 2, 3, 5, 6, 7}


@pytest.mark.parametrize("block", [
    "for view[0] in (price(),): pass",
    "for view[0], _ in [(price(), 0)]: pass",
    "if True: view[0], _ = price(), 0",
    "if True: [view[0]] = [price()]",
    "while True:\n    view[0] = price()\n    break",
])
def test_subscript_targets_in_a_block_are_writes(block):
    source = f"def price(): return 7\nfees = [0]\nview = fees\n{block}\ndef charge(): return fees[0]\n"
    rows, _ = _closure(source, "charge")
    assert _text(rows) == source.rstrip()


@pytest.mark.parametrize("block", [
    "if ready: view.count(300)",
    "if ready: receipt = view.count(300)",
    "if ready: view.copy().append(300)",
    "if ready: view[0]",
    "if ready: receipt = view[0]",
    "if ready: view[0]: int",
    "if ready: other[view[0]] = 300",
    "if ready:\n    def later(): view.append(300)",
    "if ready: later = lambda: view.append(300)",
    "if ready: later = (view.append(n) for n in (300,))",
    "if ready: result = [view.append(300) for view in ([],)]",
    "if ready:\n    view = []\n    view.append(300)",
    "for view in ([],): view.append(300)",
    "for store in (other.append,): store(300)",
    "for n in (300,): view.count(n)",
    "while not ready: view.count(300)",
    "view = other\nif ready: view.append(300)",
    "store = other.append\nif ready: store(300)",
])
def test_reads_deferred_calls_and_rebound_receivers_are_not_block_writes(block):
    source = ("fees = [0]\n"
              "view = fees\n"
              "store = view.append\n"
              "other = [0]\n"
              "ready = True\n"
              f"{block}\n"
              "def charge(): return sum(fees)\n")
    rows, _ = _closure(source, "charge")
    assert _text(rows) == "fees = [0]\ndef charge(): return sum(fees)"


@pytest.mark.parametrize("outer", ["if True:", "for row in (7,):"])
def test_nested_loop_target_does_not_pull_in_unrelated_bindings(outer):
    source = ("fees = []\n"
              "n = 300\n"
              f"{outer}\n"
              "    for n in (7,): fees.append(n)\n"
              "def charge(): return sum(fees)\n")
    rows, _ = _closure(source, "charge")
    assert set(rows) == {1, 3, 4, 5}


def test_nested_loop_iterable_can_read_the_previous_binding():
    source = ("fees = []\n"
              "n = 7\n"
              "if True:\n"
              "    for n in (n,): fees.append(n)\n"
              "def charge(): return sum(fees)\n")
    rows, _ = _closure(source, "charge")
    assert set(rows) == {1, 2, 3, 4, 5}


@pytest.mark.parametrize("block", [
    "if False: fees.append(300)",
    "if True: pass\nelse: fees.append(300)",
    "while False: fees.append(300)",
    "for n in (): fees.append(300)",
    "for n in []: fees.append(300)",
])
def test_statically_unreachable_body_does_not_initialize_the_collection(block):
    source = f"fees = []\n{block}\ndef charge(): return sum(fees)\n"
    rows, _ = _closure(source, "charge")
    assert _text(rows) == "fees = []\ndef charge(): return sum(fees)"


def test_two_aliases_in_one_block_do_not_pull_in_later_mutations():
    source = ("fees = []\n"
              "left = fees\n"
              "right = fees\n"
              "if True:\n"
              "    left.append(3)\n"
              "    right.append(4)\n"
              "left = []\n"
              "left.append(300)\n"
              "def charge(): return sum(fees)\n")
    rows, _ = _closure(source, "charge")
    assert set(rows) == {1, 2, 3, 4, 5, 6, 9}


@pytest.mark.parametrize("snapshot", ["sum(fees)", "fees[0]", "fees.copy()"])
def test_module_initializer_sees_only_stored_writes_before_its_read(snapshot):
    source = ("fees = []\n"
              "if True: fees.append(7)\n"
              f"saved = {snapshot}\n"
              "if True: fees.append(300)\n"
              "def charge(): return saved\n")
    rows, _ = _closure(source, "charge")
    assert set(rows) == {1, 2, 3, 5}


def test_several_reads_do_not_consume_the_history_of_a_collection():
    source = ("fees = []\n"
              "if True: fees.append(3)\n"
              "first = sum(fees)\n"
              "if True: fees.append(4)\n"
              "second = sum(fees)\n"
              "def charge(): return first, second, sum(fees)\n")
    rows, _ = _closure(source, "charge")
    assert set(rows) == {1, 2, 3, 4, 5, 6}


def test_condition_itself_can_consume_an_item():
    source = "fees = [7, 11]\nif fees.pop(): pass\ndef charge(): return sum(fees)\n"
    rows, _ = _closure(source, "charge")
    assert set(rows) == {1, 2, 3}


def test_repeated_mutations_do_not_rescan_the_block_for_every_call(monkeypatch):
    from anaconda_harness import python_closure

    source = "fees = []\nif True:\n" + "    fees.append(7)\n" * 80 + "def charge(): return sum(fees)\n"
    visited = []
    original = python_closure._initializer_names

    def record(statement):
        visited.append(statement.lineno)
        return original(statement)

    monkeypatch.setattr(python_closure, "_initializer_names", record)
    rows, _ = _closure(source, "charge")
    assert _text(rows) == source.rstrip()
    assert visited.count(2) <= 1


def test_repeated_reads_follow_each_stored_write_once(monkeypatch):
    from anaconda_harness import python_closure

    values = [f"saved_{i}" for i in range(24)]
    setup = "".join(f"if True: fees.append(1)\n{name} = sum(fees)\n" for name in values)
    source = f"fees = []\n{setup}def charge(): return {', '.join(values)}\n"
    visited = []
    original = python_closure._initializer_names

    def record(statement):
        visited.append(statement.lineno)
        return original(statement)

    monkeypatch.setattr(python_closure, "_initializer_names", record)
    rows, _ = _closure(source, "charge")
    assert _text(rows) == source.rstrip()
    assert all(visited.count(2 * n) == 1 for n in range(1, len(values) + 1))


@pytest.mark.parametrize("block", [
    "if False: fees[0] = 300",
    "if True: pass\nelse: fees[0] = 300",
    "if False: fees[0], _ = 300, 0",
    "for n in []: fees[0] = 300",
    "for fees[0] in (): pass",
    "for fees[0], _ in []: pass",
    "while False: fees[0] = 300",
    "if True:\n    while False: fees[0] = 300",
])
def test_unreachable_subscript_writes_do_not_initialize_the_collection(block):
    source = f"fees = [7]\n{block}\ndef charge(): return sum(fees)\n"
    rows, _ = _closure(source, "charge")
    assert _text(rows) == "fees = [7]\ndef charge(): return sum(fees)"


def test_empty_loop_can_still_write_to_a_different_object_in_its_else_clause():
    source = ("fees = [7]\n"
              "extras = []\n"
              "for fees[0] in ():\n"
              "    pass\n"
              "else:\n"
              "    extras.append(11)\n"
              "def charge(): return sum(fees)\n"
              "def surcharge(): return sum(extras)\n")
    assert set(_closure(source, "charge")[0]) == {1, 7}
    assert set(_closure(source, "surcharge")[0]) == {1, 2, 3, 4, 5, 6, 8}


@pytest.mark.parametrize("setup", [
    "if enabled: view.add(price())",
    "for amount in (price(),): view.add(amount)",
    "receipt = view.add(price())",
])
def test_optional_setup_in_a_conditional_block_keeps_the_write_and_its_inputs(setup):
    source = ("def price(): return 7\n"
              "enabled = True\n"
              "fees = set()\n"
              "view = fees\n"
              "if enabled:\n"
              "    try:\n"
              f"        {setup}\n"
              "    except ImportError:\n"
              "        pass\n"
              "def charge(): return sum(fees)\n")
    rows, _ = _closure(source, "charge")
    assert _text(rows) == source.rstrip()


@pytest.mark.parametrize("setup", [
    "view.issubset({300})",
    "view.copy().add(300)",
    "def later(): view.add(300)",
    "view = set()\n        view.add(300)",
])
def test_optional_setup_ignores_reads_deferred_calls_and_replaced_aliases(setup):
    source = ("fees = set()\nview = fees\n"
              f"if True:\n    try:\n        {setup}\n    except ImportError:\n        pass\n"
              "def charge(): return sum(fees)\n")
    rows, _ = _closure(source, "charge")
    assert _text(rows) == "fees = set()\ndef charge(): return sum(fees)"


@pytest.mark.parametrize("bucket", ["[].append", "set().add"])
def test_loop_keeps_the_bucket_created_by_setdefault(bucket):
    init, method = bucket.split(".")
    source = ("fees = {}\n"
              "view = fees\n"
              f"for n in (7,): view.setdefault('daily', {init}).{method}(n)\n"
              "def charge(): return sum(fees.get('daily', ()))\n")
    rows, _ = _closure(source, "charge")
    assert _text(rows) == source.rstrip()


@pytest.mark.parametrize("receiver", ["fees.get('daily', [])", "other.setdefault('daily', [])",
                                     "fees.copy().setdefault('daily', [])"])
def test_loop_does_not_confuse_an_unstored_default_with_a_shared_bucket(receiver):
    source = ("fees = {}\nother = {}\n"
              f"for n in (300,): {receiver}.append(n)\n"
              "def charge(): return sum(fees.get('daily', ()))\n")
    rows, _ = _closure(source, "charge")
    assert set(rows) == {1, 4}
