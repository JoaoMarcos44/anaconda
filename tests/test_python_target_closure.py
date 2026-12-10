"""Recorte Python da conversa: alvo (função ou Classe.metodo) com o fechamento de dependências do arquivo."""

import pytest

from anaconda_harness.slicing import _conversation_source_variants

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


METODO = ("import math\n"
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
    rows, external = _closure(METODO, "Conta.sacar")
    expected = _lines(METODO, "import math", "ESCALA = 10", "TAXA = 2", "def arredondar(v):", "class Base:",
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
