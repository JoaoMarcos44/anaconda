"""Regression cases for lexical dependencies in Python function contexts."""
import sys
from textwrap import indent

import pytest

from anaconda_harness.experiment_context import context, prepare
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.slicing import contract_source


@pytest.mark.parametrize(("source", "expected"), [
    ("def calcular[T: Limite](valor: T) -> T:\n    return valor\n", ["Limite"]),
    ("def calcular():\n    class Livro[T: Limite]:\n"
     "        def aplicar(self, valor: T) -> T:\n            return valor\n    return Livro\n", ["Limite"]),
    ("def calcular():\n    class Livro:\n        def aplicar[T: Limite](self, valor: T) -> T:\n"
     "            return valor\n    return Livro\n", ["Limite"]),
    ("def calcular[T](valor: T = T) -> T:\n    return valor\n", ["T"]),
    ("@registrar(T)\ndef calcular[T](valor: T) -> T:\n    return valor\n", ["T", "registrar"]),
    ("def calcular[T](valor=lambda: T):\n    return valor\n", ["T"]),
    ("def calcular[T]():\n    return T\n", []),
    ("def calcular(Limite):\n    def aplicar[T: Limite](valor: T):\n"
     "        return valor\n    return aplicar\n", []),
    ("def calcular():\n    def converter[T](valor: T):\n        return valor\n"
     "    def nome():\n        global T\n        return T\n    return converter, nome\n", ["T"]),
    ("def calcular():\n    def converter[T](valor: T):\n        return valor\n"
     "    def ajustar():\n        global T\n        T += 1\n    return converter, ajustar\n", ["T"]),
    ("def calcular():\n    class Livro[T](Base[T]):\n        pass\n    return Livro\n", ["Base"]),
    pytest.param("def calcular[T = Padrao, U = T](valor: U) -> T:\n    return valor\n", ["Padrao"],
                 marks=pytest.mark.skipif(sys.version_info < (3, 13), reason="PEP 696")),
])
def test_generic_definition_preserves_external_reads(source, expected):
    lines, size, names = contract_source(source, "calcular", 1000, include_module=False)
    assert names == expected
    assert list(lines.values()) == source.splitlines()
    assert size == len(source.encode("utf-8"))


def assert_imported_rule_fits(tmp_path, target):
    rule = "def ajustar(valor):\n    return valor\n"
    files = {"calculo.py": target, "regras.py": rule}
    repo = tmp_path / "repo"
    fixture_repository(repo, {"contas/" + path: text for path, text in files.items()}, "regra de cálculo")
    budget = len(target.encode("utf-8"))
    case = prepare(repo, "contas", {"files": files, "function": "calcular",
                                    "contract": "Conferir a aplicação da regra."}, tmp_path / "perfil", budget)
    result = context(case, planning=True, slicing=True)
    assert result["selected"] == ["calculo.py", "regras.py"]
    assert result["lines"]["regras.py"][2] == "    return valor"
    assert result["coverage"]["target_complete"] and result["source_bytes"] <= budget


def test_generic_function_keeps_the_imported_rule_in_the_planned_context(tmp_path):
    target = ("# " + "n" * 512 + "\n\ndef calcular[T](valor: T) -> T:\n"
              "    from .regras import ajustar\n    return ajustar(valor)\n")
    assert_imported_rule_fits(tmp_path, target)


@pytest.mark.parametrize(("protected", "handlers", "read", "expected"), [
    ("raise Falha()", "except Falha as taxa:\n    pass", "taxa", ["Falha", "taxa"]),
    ("raise Falha()", "except Falha as erro:\n    pass", "taxa", ["Falha"]),
    ("raise Falha()", "except Falha as taxa:\n    vista = taxa", "0", ["Falha"]),
    ("raise Falha(taxa)", "except Falha as erro:\n    pass", "taxa", ["Falha"]),
    ("del taxa\nraise Falha()", "except Falha as erro:\n    vista = taxa", "0", ["Falha", "taxa"]),
    ("condicao", "except Erro as taxa:\n    pass\nexcept Falha as outro:\n    pass",
     "taxa", ["Erro", "Falha", "condicao", "taxa"]),
    ("condicao", "except Erro:\n    pass\nelse:\n    del taxa", "taxa", ["Erro", "condicao", "taxa"]),
    ("condicao", "except Erro as erro:\n    taxa = 8\nelse:\n    taxa = 6", "taxa", ["Erro", "condicao"]),
])
def test_class_after_exception_keeps_only_definite_bindings(protected, handlers, read, expected):
    body = indent(protected, " " * 12)
    clauses = indent(handlers, " " * 8)
    source = ("def calcular():\n    class Livro:\n        taxa = 2\n        try:\n"
              f"{body}\n{clauses}\n        def aplicar(self, valor={read}):\n"
              "            return valor\n    return Livro\n")
    rows, size, names = contract_source(source, "calcular", 1000, include_module=False)
    assert names == expected
    assert list(rows.values()) == source.splitlines()
    assert size == len(source.encode("utf-8"))


def test_exception_handler_keeps_the_imported_rule_in_the_planned_context(tmp_path):
    target = ("# " + "n" * 512 + "\n\ndef calcular():\n    from .regras import ajustar\n"
              "    class Livro:\n        taxa = 2\n        try:\n            raise ValueError()\n"
              "        except ValueError as erro:\n            pass\n"
              "        def aplicar(self, valor=taxa):\n            return ajustar(valor)\n"
              "    return Livro\n")
    assert_imported_rule_fits(tmp_path, target)
