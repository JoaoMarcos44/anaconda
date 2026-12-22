from textwrap import indent

import pytest

from anaconda_harness.slicing import contract_source


@pytest.mark.parametrize(("body", "result", "settings", "values", "expected", "names"), [
    ("taxa = 1\nwhile ativo:\n    taxa += limite\n    break", "taxa", {}, (7, 99), (4, 4),
     ["ativo", "limite"]),
    ("taxa = 1\nwhile taxa < limite:\n    taxa += 1", "taxa", {}, (7, 99), (3, 3), ["limite"]),
    ("taxa = 1\nwhile False:\n    del taxa\ntaxa += limite", "taxa", {}, (7, 99), (4, 4), ["limite"]),
    ("taxa = 1\nwhile ativo:\n    taxa += 10\n    break\nelse:\n    taxa += limite", "taxa",
     {"ativo": False}, (7, 99), (4, 4), ["ativo", "limite"]),
    ("taxa = 1\nwhile ativo:\n    while True:\n        break\n    taxa += limite\n    break", "taxa", {},
     (7, 99), (4, 4), ["ativo", "limite"]),
    ("taxa = 1\nwhile ativo:\n    taxa += limite\n    if taxa > 0:\n        break\n    taxa += 10", "taxa",
     {}, (7, 99), (4, 4), ["ativo", "limite"]),
    ("while ativo:\n    taxa += limite\n    break", "taxa", {}, (7, 99), (10, 102),
     ["ativo", "limite", "taxa"]),
    ("taxa = 1\ndel taxa\nwhile ativo:\n    taxa += limite\n    break", "taxa", {}, (7, 99), (10, 102),
     ["ativo", "limite", "taxa"]),
    ("taxa = 1\nwhile ativo:\n    if limpar:\n        del taxa\n    taxa += limite\n    break", "taxa", {},
     (7, 99), (10, 102), ["ativo", "limite", "limpar", "taxa"]),
    ("taxa = 1\ncontador = 0\nwhile contador < 2:\n    if contador:\n        resultado = taxa + limite\n"
     "    else:\n        del taxa\n    contador += 1", "resultado", {}, (7, 99), (10, 102),
     ["limite", "taxa"]),
    ("taxa = 1\ncontador = 0\nwhile contador < 2:\n    contador += 1\n    if contador == 1:\n"
     "        del taxa\n        continue\n    resultado = taxa + limite", "resultado", {}, (7, 99), (10, 102),
     ["limite", "taxa"]),
    ("taxa = 1\ncontador = 0\nwhile taxa:\n    contador += 1\n    if contador == 2:\n"
     "        break\n    del taxa", "contador", {}, (0, 7), (1, 2), ["taxa"]),
    ("taxa = 1\nwhile ativo:\n    del taxa\n    break\ntaxa += limite", "taxa", {}, (7, 99), (10, 102),
     ["ativo", "limite", "taxa"]),
    ("taxa = 1\nwhile ativo:\n    break\nelse:\n    del taxa\ntaxa += limite", "taxa", {"ativo": False},
     (7, 99), (10, 102), ["ativo", "limite", "taxa"]),
    ("taxa = 1\nwhile ativo:\n    try:\n        break\n    finally:\n        del taxa\ntaxa += limite", "taxa", {},
     (7, 99), (10, 102), ["ativo", "limite", "taxa"]),
    ("taxa = 1\ncontador = 0\ntry:\n    while 1 / taxa:\n        contador += 1\n        if contador == 2:\n"
     "            break\n        del taxa\nexcept ZeroDivisionError:\n    resultado = taxa + limite\n"
     "else:\n    resultado = contador", "resultado", {}, (0, 7), (3, 2), ["limite", "taxa"]),
    ("global taxa\nwhile ativo:\n    taxa += limite\n    break\nresultado = taxa", "resultado", {},
     (7, 99), (10, 102), ["ativo", "limite", "taxa"]),
    ("taxa = 1\nwhile ativo:\n    locals().pop('taxa')\n    taxa += limite\n    break", "taxa", {},
     (7, 99), (10, 102), ["ativo", "limite", "taxa"]),
    ("taxa = 1\nwhile ativo:\n    try:\n        raise ValueError\n    except ValueError as taxa:\n"
     "        pass\n    taxa += limite\n    break", "taxa", {}, (7, 99), (10, 102),
     ["ativo", "limite", "taxa"]),
], ids=["local-break", "local-condition", "never-entered", "local-else", "nested-break", "conditional-break",
        "global-body", "deleted-before", "conditional-delete", "reentry", "continue", "condition-recheck",
        "break-exit", "else-exit", "finally-break", "exception-on-recheck", "global-declaration",
        "namespace-mutation", "exception-target-cleanup"])
def test_class_while_dependencies_follow_real_execution(body, result, settings, values, expected, names):
    source = ("taxa = 7\nlimite = 3\nativo = True\nlimpar = True\n"
              "# " + "x" * 2000 + "\n"
              "def calcular():\n    class Livro:\n" + indent(body, "        ") + "\n"
              f"    return Livro.{result}\n")

    def execute(code, initial):
        namespace = {}
        code = code.replace("taxa = 7\n", f"taxa = {initial}\n", 1)
        exec(compile(code, "<class-while-context>", "exec"), namespace)
        namespace.update(settings)
        return namespace["calcular"]()

    assert tuple(execute(source, initial) for initial in values) == expected
    rows, _, external = contract_source(source, "calcular", 1200)
    assert external == names
    assert (1 in rows) == ("taxa" in names)
    sliced = "\n".join(rows.values())
    assert tuple(execute(sliced, initial) for initial in values) == expected


def test_class_while_nonlocal_declaration_uses_enclosing_binding():
    source = ("taxa = 7\nlimite = 3\nativo = True\n# " + "x" * 2000 + "\n"
              "def calcular():\n    taxa = 2\n    class Livro:\n        nonlocal taxa\n"
              "        while ativo:\n            taxa += limite\n            break\n    return taxa\n")
    rows, _, names = contract_source(source, "calcular", 1200)
    assert names == ["ativo", "limite"]
    assert 1 not in rows
    for code in (source, "\n".join(rows.values())):
        namespace = {}
        exec(compile(code, "<class-while-nonlocal>", "exec"), namespace)
        assert namespace["calcular"]() == 5
