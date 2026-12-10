"""Nomes Python que o alvo usa e o próprio arquivo não define: nome, espécie e origem do import."""

import pytest

from anaconda_harness.slicing import _target_closure, dependency_rows, target_closure_dependencies


def _unresolved(source, name):
    result = target_closure_dependencies(source, name)
    assert result is not None
    return result[2]


def _lines(source, *needles):
    rows = source.splitlines()
    return {rows.index(needle) + 1 for needle in needles}


def test_from_import_names_keep_the_relative_origin_and_the_original_name():
    source = ("from .util import formatar\n"
              "from ..modelos.base import Coisa as C\n"
              "from pkg.consts import LIMITE\n"
              "def alvo(x):\n"
              "    if x > LIMITE:\n"
              "        return C(formatar(x))\n"
              "    return None\n")
    assert _unresolved(source, "alvo") == (
        ("LIMITE", "constante", "pkg.consts"),
        ("Coisa", "tipo", "..modelos.base"),
        ("formatar", "chamada", ".util"),
    )


def test_module_import_attributes_become_names_of_that_module():
    source = ("import util\n"
              "import pkg.tipos as tp\n"
              "def alvo(v):\n"
              "    if isinstance(v, tp.Registro):\n"
              "        return util.converter(v, tp.PADRAO)\n"
              "    return util.atual\n")
    assert _unresolved(source, "alvo") == (
        ("Registro", "tipo", "pkg.tipos"),
        ("converter", "chamada", "util"),
        ("PADRAO", "constante", "pkg.tipos"),
        ("atual", "referência", "util"),
    )


def test_free_names_without_binding_have_empty_origin_and_builtins_are_ignored():
    source = ("def alvo(x: Modelo) -> int:\n"
              "    print(__file__)\n"
              "    return len(ajudar(x, TAXA, contexto))\n")
    assert _unresolved(source, "alvo") == (
        ("Modelo", "tipo", ""),
        ("ajudar", "chamada", ""),
        ("TAXA", "constante", ""),
        ("contexto", "referência", ""),
    )


def test_names_defined_in_the_same_file_are_not_unresolved():
    source = ("import os\n"
              "LOCAL = 1\n"
              "def ajuda(x):\n    return x\n"
              "class Tipo:\n    pass\n"
              "def alvo(x):\n"
              "    return Tipo(), ajuda(LOCAL), os\n")
    assert _unresolved(source, "alvo") == ()


def test_typed_receiver_attribute_from_init_annotation_or_construction_is_a_member():
    source = ("from .repositorio import Repo\n"
              "from cache import Cache\n"
              "class Servico:\n"
              "    def __init__(self, repo: Repo, nome):\n"
              "        self.repo = repo\n"
              "        self.cache = Cache(nome)\n"
              "        self.nome = nome\n"
              "    def executar(self, item):\n"
              "        self.cache.limpar()\n"
              "        self.nome.upper()\n"
              "        return self.repo.salvar(item)\n")
    assert _unresolved(source, "Servico.executar") == (
        ("Cache.limpar", "membro", "cache"),
        ("Repo.salvar", "membro", ".repositorio"),
    )


def test_annotated_attribute_and_typed_parameter_receivers_are_members():
    source = ("from loja import Estoque, Fila\n"
              "class Caixa:\n"
              "    estoque: Estoque\n"
              "    def fechar(self, fila: Fila | None):\n"
              "        fila.esvaziar()\n"
              "        return self.estoque.contar()\n")
    assert _unresolved(source, "Caixa.fechar") == (
        ("Fila", "tipo", "loja"),
        ("Fila.esvaziar", "membro", "loja"),
        ("Estoque.contar", "membro", "loja"),
    )


def test_receiver_of_a_class_from_the_same_file_is_not_unresolved():
    source = ("class Repo:\n    def salvar(self):\n        return 1\n"
              "def alvo(repo: Repo):\n"
              "    return repo.salvar()\n")
    assert _unresolved(source, "alvo") == ()


def test_rows_and_external_match_the_existing_closure():
    source = ("from .util import formatar\n"
              "BASE = 3\n"
              "def alvo(x):\n    return formatar(x * BASE)\n")
    rows, external, _ = target_closure_dependencies(source, "alvo")
    assert (rows, external) == _target_closure(source, "alvo")


@pytest.mark.parametrize("source", ["from x import *\ndef alvo():\n    return y\n",
                                    "def alvo(:\n",
                                    "def outro():\n    pass\n"])
def test_unproven_target_returns_none(source):
    assert target_closure_dependencies(source, "alvo") is None


DEPENDENCIAS = ("import math\n"
                "BASE = 2\n"
                "LIMITE = BASE * 10\n"
                "OUTRO = 'FORA'\n"
                "class Pai:\n    pass\n"
                "class Filho(Pai):\n"
                "    def medir(self):\n"
                "        return math.ceil(LIMITE)\n"
                "def calcular(v):\n    return v + BASE\n")


def test_dependency_rows_of_a_constant_closes_its_initializers():
    rows = dependency_rows(DEPENDENCIAS, "LIMITE")
    assert set(rows) == _lines(DEPENDENCIAS, "BASE = 2", "LIMITE = BASE * 10")


def test_dependency_rows_of_a_whole_class_brings_its_base():
    rows = dependency_rows(DEPENDENCIAS, "Filho")
    expected = _lines(DEPENDENCIAS, "class Pai:", "class Filho(Pai):", "    def medir(self):",
                      "        return math.ceil(LIMITE)")
    assert expected <= rows.keys()
    assert "FORA" not in "\n".join(rows.values())


def test_dependency_rows_of_function_and_method_use_the_target_closure():
    assert dependency_rows(DEPENDENCIAS, "calcular") == _target_closure(DEPENDENCIAS, "calcular")[0]
    assert dependency_rows(DEPENDENCIAS, "Filho.medir") == _target_closure(DEPENDENCIAS, "Filho.medir")[0]
    assert dependency_rows(DEPENDENCIAS, "Filho.medir")


@pytest.mark.parametrize("name", ["inexistente", "math", "Filho.nada", ""])
def test_dependency_rows_is_empty_for_unknown_or_imported_names(name):
    assert dependency_rows(DEPENDENCIAS, name) == {}


def test_dotted_module_import_resolves_the_longest_imported_path():
    source = ("import pkg.sub\n"
              "def alvo():\n"
              "    return pkg.sub.criar(), pkg.raiz()\n")
    assert _unresolved(source, "alvo") == (("criar", "chamada", "pkg.sub"), ("raiz", "chamada", "pkg"))


def test_receiver_with_conflicting_types_is_not_a_member():
    source = ("from a import Um, Dois\n"
              "class Usa:\n"
              "    def __init__(self, flag):\n"
              "        self.alvo: Um = Um()\n"
              "        if flag:\n"
              "            self.alvo = Dois()\n"
              "    def rodar(self):\n"
              "        return self.alvo.agir()\n")
    assert _unresolved(source, "Usa.rodar") == ()
