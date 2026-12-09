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


@pytest.mark.parametrize(("suite", "expected"), [
    ("taxa = 2\ntry:\n    pass\nfinally:\n    pass", []),
    ("taxa = 2\ntry:\n    pass\nfinally:\n    del taxa", ["taxa"]),
    ("try:\n    taxa = origem\nfinally:\n    pass", ["origem"]),
    ("try:\n    taxa = origem\nfinally:\n    vista = taxa", ["origem", "taxa"]),
    ("try:\n    try:\n        raise Falha()\n    finally:\n        taxa = 2\n"
     "except Falha:\n    vista = taxa", ["Falha"]),
    ("taxa = 2\ntry:\n    try:\n        raise Falha()\n    finally:\n        del taxa\n"
     "except Falha:\n    vista = taxa", ["Falha", "taxa"]),
    ("taxa = 2\ntry:\n    try:\n        pass\n    finally:\n        del taxa\n        raise Outra()\n"
     "except Outra:\n    vista = taxa", ["Outra", "taxa"]),
    ("taxa = 2\ntry:\n    raise Falha()\nexcept Falha as taxa:\n    pass\n"
     "finally:\n    vista = taxa", ["Falha", "taxa"]),
    ("try:\n    condicao\nexcept Falha:\n    pass\nelse:\n    taxa = 2\nfinally:\n    taxa = 3",
     ["Falha", "condicao"]),
], ids=["preserved", "deleted", "normal-only", "read-while-propagating", "rebound-before-handler",
        "deleted-before-handler", "cleanup-raises", "handler-alias-cleared", "after-else"])
def test_finally_respects_which_exits_reach_each_class_read(suite, expected):
    source = ("def calcular():\n    class Caixa:\n" + indent(suite, " " * 8) + "\n"
              "        def aplicar(self, item=taxa):\n            return item\n    return Caixa\n")
    rows, size, names = contract_source(source, "calcular", 1000, include_module=False)
    assert names == expected
    assert list(rows.values()) == source.splitlines()
    assert size == len(source.encode("utf-8"))


def test_finally_keeps_the_imported_rule_in_the_planned_context(tmp_path):
    target = ("# " + "n" * 512 + "\n\ndef calcular():\n    from .regras import ajustar\n"
              "    class Caixa:\n        taxa = 2\n        try:\n            pass\n"
              "        finally:\n            taxa = 3\n        def aplicar(self, item=taxa):\n"
              "            return ajustar(item)\n    return Caixa\n")
    assert_imported_rule_fits(tmp_path, target)


def test_cleanup_deletion_reads_module_despite_enclosing_homonym():
    source = ("taxa = 7\n\ndef calcular():\n    taxa = 9\n    class Caixa:\n        taxa = 2\n"
              "        try:\n            pass\n        finally:\n            del taxa\n"
              "        def aplicar(self, item=taxa):\n            return item\n    return Caixa\n")
    lines, size, names = contract_source(source, "calcular", 1000, include_module=False)
    assert names == ["taxa"]
    assert lines[9] == "        finally:" and lines[10] == "            del taxa"
    assert size == len(source.split("\n\n", 1)[1].encode("utf-8"))


@pytest.mark.parametrize(("suite", "expected"), [
    ("taxa = 2\ntry:\n    raise grupo\nexcept* ValueError as erro:\n    taxa = 3", []),
    ("taxa = 2\ntry:\n    raise grupo\nexcept* ValueError as taxa:\n    vista = taxa", ["taxa"]),
    ("taxa = 2\ntry:\n    try:\n        raise grupo\n    except* ValueError:\n        del taxa\n"
     "except BaseException:\n    vista = taxa\ntaxa = 3", ["taxa"]),
], ids=["class-binding", "handler-alias-cleared", "partial-match-escapes"])
def test_single_exception_group_handler_preserves_class_dependencies(suite, expected):
    source = ("taxa = 7\n\ndef calcular(grupo):\n    taxa = 9\n    class Caixa:\n"
              + indent(suite, " " * 8) + "\n"
              "        def aplicar(self, item=taxa):\n            return item\n    return Caixa\n")
    rows, size, names = contract_source(source, "calcular", 1000, include_module=False)
    assert names == expected
    assert list(rows.values()) == source.splitlines()[2:]
    assert size == len(source.split("\n\n", 1)[1].encode("utf-8"))


def test_single_exception_group_handler_leaves_room_for_imported_rule(tmp_path):
    target = ("# " + "n" * 512 + "\n\ndef calcular(grupo):\n    from .regras import ajustar\n"
              "    class Caixa:\n        taxa = 2\n        try:\n            raise grupo\n"
              "        except* ValueError:\n            taxa = 3\n"
              "        def aplicar(self, item=taxa):\n            return ajustar(item)\n"
              "    return Caixa\n")
    assert_imported_rule_fits(tmp_path, target)


@pytest.mark.parametrize(("suite", "expected"), [
    ("match entrada:\n    case [taxa]:\n        pass", ["taxa"]),
    ("match entrada:\n    case taxa:\n        pass", []),
    ("match taxa:\n    case taxa:\n        pass", ["taxa"]),
    ("match entrada:\n    case [taxa] if taxa:\n        vista = taxa\n"
     "    case _:\n        taxa = 4", []),
    ("match entrada:\n    case [taxa] if aceitar:\n        vista = taxa\n"
     "    case _:\n        taxa = 4", ["aceitar"]),
    ("taxa = 2\nmatch entrada:\n    case _:\n        pass", []),
], ids=["conditional-capture", "irrefutable-capture", "subject-before-capture",
        "guard-sees-capture", "guard-reads-module", "wildcard-keeps-binding"])
def test_class_match_keeps_definite_bindings_and_module_reads(suite, expected):
    source = ("taxa = 7\naceitar = True\nitem = 100\n\ndef calcular(entrada):\n    taxa = 9\n    class Caixa:\n"
              + indent(suite, " " * 8) + "\n"
              "        def aplicar(self, item=taxa):\n            return item\n    return Caixa\n")
    lines, size, names = contract_source(source, "calcular", 1000, include_module=False)
    assert names == expected
    assert list(lines.values()) == source.splitlines()[4:]
    assert size == len(source.split("\n\n", 1)[1].encode("utf-8"))


@pytest.mark.parametrize(("suite", "expected"), [
    ("from .alternativa import regra\ndef aplicar(self, item=regra):\n    return item", []),
    ("import alternativa.regras as regra\ndef aplicar(self, item=regra):\n    return item", []),
    ("import regra.alternativa\ndef aplicar(self, item=regra):\n    return item", []),
    ("from .alternativa import regra\ndef aplicar(self):\n    return regra", ["regra"]),
    ("def aplicar(self, item=regra):\n    return item\nfrom .alternativa import regra", ["regra"]),
    ("if sinal:\n    from .alternativa import regra\ndef aplicar(self, item=regra):\n    return item",
     ["regra"]),
    ("if sinal:\n    from .alternativa import regra\nelse:\n    from .outra import regra\n"
     "def aplicar(self, item=regra):\n    return item", []),
    ("try:\n    from .alternativa import regra\nexcept ImportError:\n    pass\n"
     "def aplicar(self, item=regra):\n    return item", ["regra"]),
], ids=["from-import-default", "aliased-import-default", "dotted-import-default", "method-body",
        "read-before-import", "one-branch-imports", "both-branches-import", "import-can-raise"])
def test_class_import_bindings_in_function_context(suite, expected):
    module_import = "from .padrao import regra\n"
    body = "def calcular(sinal):\n    class Caixa:\n" + indent(suite, " " * 8) + "\n    return Caixa\n"
    source = module_import + "# " + "z" * 1500 + "\n" + body
    body_rows = dict(enumerate(body.splitlines(), start=3))
    body_size = len(body.encode("utf-8"))
    import_size = len(module_import.encode("utf-8"))
    budget = body_size + import_size
    rows, size, names = contract_source(source, "calcular", budget, include_module=False)
    assert (rows, size, names) == (body_rows, body_size, expected)

    rows, size, names = contract_source(source, "calcular", budget)
    expected_rows = {1: module_import.rstrip("\n"), **body_rows} if expected else body_rows
    assert (rows, size, names) == (expected_rows, body_size + (import_size if expected else 0), expected)
    assert contract_source(source, "calcular", budget - 1) == (body_rows, body_size, expected)
