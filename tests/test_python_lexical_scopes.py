"""External names, nested functions, class scopes and comprehensions."""
import subprocess
from textwrap import indent

import pytest

from anaconda_harness import envelope
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope, Prompt
from anaconda_harness.experiment_context import context, prepare
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.slicing import contract_source


@pytest.mark.parametrize(("source", "expected"), [
    ('aliquota = 2\n\ndef calcular(lancamentos):\n    return [linha * aliquota for linha in lancamentos if linha > 0]\n', ['aliquota']),
    ('sum = lambda valores: 0\naliquota = 2\n\ndef calcular(lancamentos):\n    return sum(linha * aliquota for linha in lancamentos)\n', ['aliquota', 'sum']),
    ('entradas = (1, 2)\n\ndef calcular():\n    return [entradas for entradas in entradas]\n', ['entradas']),
    ('desconto = 4\n\ndef calcular(valores):\n    return [(lambda abatimento=desconto: abatimento + taxa)() for taxa in valores]\n', ['desconto']),
    ('aliquota = 2\n\ndef calcular(grupos):\n    return [[(lambda parcela: parcela + indice)(valor) for indice, valor in linhas if valor > aliquota] for linhas in grupos]\n', ['aliquota']),
    ('referencia = 4\n\ndef calcular(linhas):\n    return ([referencia for referencia in linhas], referencia)\n', ['referencia']),
    ('referencia = (1, 2)\n\ndef calcular(itens):\n    return [(a, b) for a in itens for b in referencia if b > a]\n', ['referencia']),
    ('premio = 2\n\ndef calcular(linhas):\n    return {pessoa: {valor + premio for valor in valores} for pessoa, valores in linhas}\n', ['premio']),
    ('juros = 2\n\ndef calcular(linhas):\n    return [(lambda preco, acrescimo=juros: preco + acrescimo)(linha) for linha in linhas]\n', ['juros']),
    ('sum = lambda valores: 0\n\ndef calcular(valores):\n    return [sum for sum in valores]\n', []),
    ('taxa = 2\n\ndef calcular(valores, taxa=taxa):\n    return [parcela * taxa for parcela in valores]\n', ['taxa']),
    ('taxa = 2\n\ndef calcular():\n    return (lambda taxa=taxa: taxa)()\n', ['taxa']),
    ('aliquota = 2\n\ndef calcular(valor):\n    parcial = valor * aliquota\n    return parcial\n', ['aliquota']),
    ('aliquota = 2\n\ndef calcular(lancamentos):\n    def gerar():\n        return [linha * aliquota for linha in lancamentos]\n    return gerar()\n', ['aliquota']),
    ('cadastro = None\ntaxa = 2\n\ndef calcular(valores):\n    return [taxa for cadastro.valor in valores]\n', ['cadastro', 'taxa']),
    ("planilha = {}\ncoluna = 'total'\ntaxa = 2\n\ndef calcular(valores):\n    return [taxa for planilha[coluna] in valores]\n", ['coluna', 'planilha', 'taxa']),
    ("cadastro = None\nplanilha = {}\ncoluna = 'total'\naliquota = 2\n\ndef calcular(valores):\n    return [(conta, aliquota) for conta, cadastro.valor, planilha[coluna] in valores]\n", ['aliquota', 'cadastro', 'coluna', 'planilha']),
    ('taxa = 2\n\ndef calcular(valores):\n    return [linha * taxa for linha in valores]\n', ['taxa']),
    ('cadastro = None\norigem = (1, 2)\n\ndef calcular(cadastro, dados=[1 for cadastro.valor in origem]):\n    return cadastro\n', ['cadastro', 'origem']),
    ('planilha = {}\nindice = 9\n\ndef calcular(valores):\n    return [indice for indice, planilha[indice] in valores]\n', ['planilha']),
    ("coluna = 'total'\nplanilha = {}\n\nasync def calcular(valores):\n    return [valor async for valor, planilha[coluna] in valores]\n", ['coluna', 'planilha']),
    ('taxa = 5\n\ndef calcular(valores):\n    global taxa\n    return [linha * taxa for linha in valores]\n', ['taxa']),
    ('taxa = 5\n\ndef calcular(valores):\n    def gerar():\n        global taxa\n        return [linha * taxa for linha in valores]\n    return gerar()\n', ['taxa']),
])
def test_function_external_names_respect_comprehension_scopes(source, expected):
    lines = source.splitlines()
    start = next(number for number, line in enumerate(lines, 1)
                 if line.startswith(("def calcular(", "async def calcular(")))
    blob = source + "\nreserva = '" + ("z" * 8000) + "'\n"
    rows, _, external = contract_source(blob, "calcular", 1000, include_module=False)
    assert external == expected
    assert rows == {number: line for number, line in enumerate(lines, 1) if number >= start}


@pytest.mark.parametrize(("body", "expected"), [
    ("    global saldo\n    saldo += parcela", ["saldo"]),
    ("    global saldo, taxa\n    saldo -= parcela\n    taxa *= 2", ["saldo", "taxa"]),
    ("    global saldo\n    saldo = parcela", []),
    ("    saldo = 0\n    saldo += parcela", []),
    ("    global saldo\n    def ajustar(saldo):\n        saldo += parcela\n    return ajustar(parcela)", []),
    ("    global saldo\n    class Contagem:\n        saldo = 1\n        saldo += 2\n    return Contagem()", []),
])
def test_augmented_assignment_reports_direct_module_reads(body, expected):
    source = "saldo = 20\ntaxa = 2\n\ndef calcular(parcela):\n" + body + "\n"
    rows, _, external = contract_source(source, "calcular", 1000, include_module=False)
    assert external == expected
    assert list(rows.values()) == ["def calcular(parcela):", *body.splitlines()]


@pytest.mark.parametrize(("inner", "expected"), [
    ("    def aplicar(valor):\n        return valor", []),
    ("    def aplicar(valor):\n        global taxa\n        return valor + taxa", ["taxa"]),
    ("    def aplicar(valor):\n        global taxa\n        taxa += valor", ["taxa"]),
    ("    def aplicar(valor):\n        nonlocal taxa\n        taxa += valor", []),
])
def test_nested_function_owns_its_parameters_and_global_reads(inner, expected):
    source = f"taxa = 10\n\ndef calcular(total):\n    taxa = total\n{inner}\n    return aplicar(total)\n"
    rows, _, names = contract_source(source, "calcular", 1000, include_module=False)
    assert names == expected
    assert list(rows.values()) == source.splitlines()[2:]


@pytest.mark.parametrize(("body", "expected"), [
    ("global taxa\n        total = taxa", ["taxa"]),
    ("global taxa\n        taxa += valor", ["taxa"]),
    ("global taxa\n        taxa = valor", []),
    ("total = taxa", []),
    ("nonlocal taxa\n        taxa += valor", []),
    ("global taxa\n        total = [taxa for taxa in valor]", []),
])
def test_class_without_methods_owns_its_global_reads(body, expected):
    source = ("taxa = 7\n\ndef calcular(valor):\n    taxa = valor\n"
              f"    class Livro:\n        {body}\n    return Livro\n")
    lines, size, names = contract_source(source, "calcular", 1000, include_module=False)
    assert names == expected
    assert list(lines.values()) == source.splitlines()[2:]
    assert size == len(source[source.index("def calcular"):].encode("utf-8"))


def test_class_global_read_includes_the_module_definition_in_planned_context(tmp_path):
    source = ("taxa = 7\n\ndef calcular(valor):\n    taxa = valor\n"
              "    class Livro:\n        global taxa\n        total = taxa\n    return Livro\n")
    files = {"calculo.py": source}
    repo = tmp_path / "repo"
    fixture_repository(repo, {"contas/calculo.py": source}, "leitura global na classe")
    case = prepare(repo, "contas", {"files": files, "function": "calcular",
                                   "contract": "Conferir a origem da taxa."}, tmp_path / "perfil", len(source.encode()))
    result = context(case, planning=True, slicing=True)
    assert result["lines"]["calculo.py"][1] == "taxa = 7"
    assert result["coverage"]["target_complete"]


@pytest.mark.parametrize(("before", "after", "expected"), [
    ("        taxa = 2\n", "", []),
    ("", "        taxa = 2\n", ["taxa"]),
    ("        taxa = 2\n        del taxa\n", "", ["taxa"]),
    ("        if ativo:\n            taxa = 2\n", "", ["ativo", "taxa"]),
    ("        if ativo:\n            taxa = 2\n        else:\n            taxa = 3\n", "", ["ativo"]),
    ("        taxa = 2\n        if ativo:\n            del taxa\n", "", ["ativo", "taxa"]),
    ("        def taxa(self):\n            return 2\n", "", []),
])
def test_method_default_sees_bindings_already_present_in_the_class(before, after, expected):
    source = ("taxa = 7\nativo = True\n\ndef calcular():\n    class Livro:\n" + before
              + "        def aplicar(self, valor=taxa):\n            return valor\n" + after
              + "    return Livro\n")
    lines, _, names = contract_source(source, "calcular", 1000, include_module=False)
    assert names == expected
    assert list(lines.values()) == source.splitlines()[3:]


@pytest.mark.parametrize("body", [
    "        anterior = taxa\n        taxa = 2",
    "        taxa = 2\n        def aplicar(self, valor=taxa):\n            return valor + taxa",
    "        taxa = 2\n        valores = [taxa for item in (1, 2)]",
])
def test_class_namespace_does_not_hide_a_real_module_dependency(body):
    source = f"taxa = 7\n\ndef calcular():\n    class Livro:\n{body}\n    return Livro\n"
    _, _, names = contract_source(source, "calcular", 1000, include_module=False)
    assert "taxa" in names


@pytest.mark.parametrize("name", ["__module__", "__qualname__", "__doc__"])
def test_class_metadata_exists_before_an_explicit_assignment(name):
    source = (f'{name} = "módulo"\n\ndef calcular({name}):\n'
              f'    class Livro:\n        "Registro"\n        def aplicar(self, valor={name}):\n'
              f'            return valor\n        {name} = "metadado"\n    return Livro\n')
    _, _, names = contract_source(source, "calcular", 1000, include_module=False)
    assert name not in names


def test_class_default_leaves_context_for_the_imported_rule(tmp_path):
    source = ("# " + "n" * 512 + "\n\ndef calcular():\n    from .regras import arredondar\n"
              "    class Livro:\n        taxa = 2\n        def aplicar(self, valor=taxa):\n"
              "            return arredondar(valor)\n    return Livro\n")
    files = {"calculo.py": source, "regras.py": "def arredondar(valor):\n    return max(0, valor)\n"}
    repo = tmp_path / "repo"
    fixture_repository(repo, {"contas/" + name: text for name, text in files.items()}, "default de classe")
    budget = len(source.encode("utf-8"))
    case = prepare(repo, "contas", {"files": files, "function": "calcular",
                                   "contract": "Conferir o arredondamento do valor padrão."}, tmp_path / "perfil", budget)
    result = context(case, planning=True, slicing=True)
    assert result["selected"] == ["calculo.py", "regras.py"]
    assert result["lines"]["regras.py"][2] == "    return max(0, valor)"
    assert result["coverage"]["target_complete"] and result["source_bytes"] <= budget


@pytest.mark.parametrize(("body", "expected"), [
    ("    def aplicar(item: Moeda) -> Moeda:\n        return item", ["Moeda"]),
    ("    def aplicar(item):\n        montante: Moeda = item\n        return montante", ["Moeda"]),
    ("    Moeda = type(lote)\n    def aplicar(item: Moeda) -> Moeda:\n        return item", []),
    ("    def aplicar(item):\n        global taxa\n        return [taxa for taxa in item]", []),
])
def test_nested_annotations_and_comprehensions_keep_the_owning_scope(body, expected):
    source = ("from __future__ import annotations\nclass Moeda: pass\ntaxa = 5\n\n"
              f"def calcular(lote):\n{body}\n    return aplicar(lote)\n")
    rows, _, names = contract_source(source, "calcular", 1000, include_module=False)
    assert names == expected
    assert list(rows.values()) == source.splitlines()[4:]


def test_nested_operation_uses_the_available_budget_for_the_imported_rule(tmp_path):
    target = (
        "# " + "n" * 512 + "\n\n"
        "def calcular(lotes):\n"
        "    from .regras import arredondar\n"
        "    def parcela(item):\n"
        "        return arredondar(item)\n"
        "    return [parcela(v) for v in lotes]\n"
    )
    rule = "def arredondar(valor):\n    return max(0, valor)\n"
    files = {"calculo.py": target, "regras.py": rule}
    repo = tmp_path / "repo"
    fixture_repository(repo, {f"contas/{p}": src for p, src in files.items()}, "contas")
    (repo / "contas/regras.py").write_text("# rascunho\n", encoding="utf-8")
    budget = len(target.encode("utf-8"))
    case = prepare(repo, "contas", {"files": files, "function": "calcular",
                                   "contract": "Conferir o piso de cada parcela."}, tmp_path / "perfil", budget)
    result = context(case, planning=True, slicing=True)
    assert result["coverage"]["target_complete"]
    assert result["selected"] == ["calculo.py", "regras.py"]
    assert result["lines"]["regras.py"][2] == "    return max(0, valor)"
    assert result["source_bytes"] <= budget


@pytest.mark.parametrize("whole_file", [False, True])
def test_comprehension_preview_keeps_git_lines_and_target_dependencies(tmp_path, monkeypatch, whole_file):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    path = repo / "src" / "contas.py"
    path.parent.mkdir()
    source = (
        "cadastro = None\nplanilha = {}\ncoluna = 'total'\ntaxa = 2\n\n"
        "def calcular(valores):\n"
        "    return [(conta, taxa) for conta, cadastro.valor, planilha[coluna] in valores]\n"
    )
    if not whole_file:
        source += "\nreserva = '" + ("z" * 8000) + "'\n"
    path.write_text(source, encoding="utf-8", newline="\n")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
                    "-c", "commit.gpgsign=false", "commit", "-qm", "fixture"], check=True)
    revision = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
    path.write_text("raise AssertionError('uncommitted source')\n", encoding="utf-8")
    monkeypatch.setattr(Prompt, "submit", lambda *_args, **_kwargs: pytest.fail("unexpected transport"))
    settings = ChatSettings(budget=len(ChatSettings().instructions.encode("utf-8")) + 1000)
    captured = []
    with pytest.raises(ValueError, match="(?i)cancelado"):
        Conversation().ask("Explique calcular() no arquivo src/contas.py.", settings,
                           GitScope(repo, "src", tmp_path / "profile"),
                           confirm=lambda context: captured.append(context) or False)
    assert len(captured) == 1
    context, = captured
    assert context.revision.commit == revision and context.paths == ("src/contas.py",)
    block = envelope.blocks(context.text, context.paths)["src/contas.py"]
    if whole_file:
        # C4 numbers the whole file and skips blank lines.
        assert context.lines == tuple(block.rows) and " (arquivo)\n" in context.text
        assert [n for n, text in enumerate(source.splitlines(), 1) if text.strip()] == list(context.lines)
    else:
        assert block.meta == ("nomes externos: planilha",)  # R7: definitions sent in rows 1, 3, 4
        body = {6: "def calcular(valores):",
                7: "    return [(conta, taxa) for conta, cadastro.valor, planilha[coluna] in valores]"}
        assert block.rows == {1: "cadastro = None", 3: "coluna = 'total'", 4: "taxa = 2", **body}
        assert context.lines == (1, 3, 4, 6, 7)
        assert context.base_context.lines == (6, 7)
        assert envelope.blocks(context.base_context.text, context.paths)["src/contas.py"].rows == body


@pytest.mark.parametrize("use", [
    "rate += 3",
    "rate = rate + 1",
    "rate: int = rate",
    "rate = int(rate)",
    "rate = max((rate, 2))",
    "rate, other = (rate, 2)",
    "for rate in (rate,):\n    pass",
    "with manager(rate) as rate:\n    pass",
    "def apply(self, x=rate + 1):\n    return x\nrate = 2",
])
@pytest.mark.parametrize("initialized", [False, True])
def test_class_read_before_local_write_ignores_function_argument(use, initialized):
    # A class-local read can fall through to the module, even when the enclosing
    # function has a parameter with the exact same name.
    body = ("rate = 2\n" if initialized else "") + use
    function = ("def charge(rate, manager):\n    class Fee:\n" + indent(body, "        ") +
                "\n    return Fee\n")
    source = "rate = 7\nnoise = 9\n" + function + "# padding\n" * 100
    selected, size, names = contract_source(source, "charge", len(function.encode()) + len(b"rate = 7\n"))
    assert names == ([] if initialized else ["rate"])
    assert set(selected) == set(range(3, 3 + len(function.splitlines()))) | (set() if initialized else {1})
    assert size == len(function.encode()) + (0 if initialized else len(b"rate = 7\n"))


@pytest.mark.parametrize(("body", "uses_module"), [
    ("rate += 1", True),
    ("rate = 2\nrate += 1", False),
    ("rate: int\nrate += 1", True),
    ("rate: int = 3\nrate += 1", False),
    ("rate = 2\ndel rate\nrate += 1", True),
    ("if flag:\n    rate = 1\nrate += 1", True),
    ("if flag:\n    rate = 1\nelse:\n    rate = 2\nrate += 1", False),
    ("try:\n    raise ValueError\nexcept ValueError as rate:\n    pass\nrate += 1", True),
    ("rate = 2\nclass Inner:\n    rate += 3", True),
    ("rate = 2\nclass Inner:\n    rate = 1\n    rate += 3", False),
    ("rate = 2\nfor item in (1,):\n    del rate\nrate += 1", True),
])
def test_augmented_class_read_requires_a_live_binding(body, uses_module):
    source = ("rate = 7\n\ndef charge(flag):\n    class Fee:\n" + indent(body, "        ") +
              "\n    return Fee\n")
    _, _, names = contract_source(source, "charge", 4096, include_module=False)
    assert names == (["rate"] if uses_module else [])


@pytest.mark.parametrize(("before", "expected"), [
    ("", True), ("rate = 11", False), ("rate = 11\ndel rate", True),
])
def test_bounded_prompt_shows_only_the_rate_used_by_the_class(tmp_path, before, expected):
    body = (before + "\n" if before else "") + "rate += 2"
    source = ("rate = 7\nunused = 3\n\ndef charge(rate):\n    class Fee:\n" + indent(body, "        ") +
              "\n    return Fee.rate\n" + "# unrelated\n" * 800)
    repo = tmp_path / "repo"
    fixture_repository(repo, {"billing.py": source}, "Check class module reads in the prompt [skip ci]")
    view = Conversation().preview("Explain charge() in billing.py", ChatSettings(budget=3200),
                                  GitScope(repo, ".", tmp_path / "profile"))
    selected = dict(view.lines_by_path)["billing.py"]
    assert (1 in selected) is expected and 2 not in selected
    assert {4, 5, 6 + before.count("\n") + bool(before)} <= set(selected)


@pytest.mark.parametrize(("body", "uses_module"), [
    ("for rate in (1, 2):\n    amount = rate", False),
    ("for rate in ():\n    pass\namount = rate", True),
    ("for rate in (1,):\n    pass\namount = rate", False),
    ("for rate in values:\n    pass\namount = rate", True),
    ("rate = 1\nfor n in (1, 2):\n    amount = rate\n    if n == 1:\n        del rate", True),
    ("rate = 1\nfor n in (1,):\n    amount = rate\n    del rate", False),
    ("for rate, other in [(1, 2)]:\n    amount = rate", False),
    ("with manager(1) as rate:\n    amount = rate", False),
    ("with manager(1) as rate:\n    pass\namount = rate", False),
    ("with manager(1) as rate:\n    del rate\namount = rate", True),
    ("with manager(1) as rate, manager(rate) as price:\n    pass", False),
    ("with manager(1):\n    raise ValueError\n    rate = 1\namount = rate", True),
    ("rate, other = (1, 2)\namount = rate", False),
    ("rate = 2\nif rate + 2:\n    amount = rate", False),
    ("rate = 2\nclass Nested:\n    rate = 3\namount = rate", False),
    ("rate = 2\n@staticmethod\ndef cost(amount: int = rate) -> int:\n    return amount", False),
])
def test_class_target_is_visible_only_after_a_successful_binding(body, uses_module):
    source = ("rate = 7\n\ndef charge(values, manager):\n    class Fee:\n" +
              indent(body, "        ") + "\n    return Fee\n")
    _, _, names = contract_source(source, "charge", 4096, include_module=False)
    assert names == (["rate"] if uses_module else [])


@pytest.mark.parametrize(("body", "uses_module"), [
    ("amount = [rate for item in (1,)]\nrate = 2", False),
    ("amount = tuple(rate for item in (1,))\nrate = 2", False),
    ("amount = [item for item in (rate,)]\nrate = 2", True),
    ("rate = 2\namount = [item for item in (rate,)]", False),
    ("amount = [rate for item in (rate,)]\nrate = 2", True),
])
def test_first_iterable_and_comprehension_body_see_different_scopes(body, uses_module):
    source = ("rate = 7\n\ndef charge(rate):\n    class Fee:\n" + indent(body, "        ") +
              "\n    return Fee.amount\n")
    _, _, names = contract_source(source, "charge", 4096, include_module=False)
    assert names == (["rate"] if uses_module else [])


@pytest.mark.parametrize("body", [
    "info = __module__\n__module__ = 'fees'\nrate += 2",
    "'Fees'\ninfo = __doc__\n__doc__ = 'help'\nrate += 2",
    "__amount = 2\nrate += __amount",
    "__amount__ = 2\nrate += __amount__",
    "class Part:\n    __amount = 2\n    price = __amount\nrate += 2",
])
def test_class_metadata_does_not_hide_unrelated_module_reads(body):
    source = "rate = 7\n\ndef charge(rate):\n    class Fee:\n" + indent(body, "        ") + "\n    return Fee\n"
    _, _, names = contract_source(source, "charge", 4096, include_module=False)
    assert names == ["rate"]


@pytest.mark.parametrize("loop", [
    "for item in (1, 2):\n    amount = rate\nelse:\n    del rate",
    "for item in (1, 2):\n    amount = rate\n    def cost(self, rate):\n        del rate",
    "for item in (1, 2):\n    amount = rate\n    del rate\n    rate = 3",
])
def test_loop_keeps_class_binding_when_the_next_iteration_can_read_it(loop):
    source = ("rate = 7\n\ndef charge():\n    class Fee:\n        rate = 2\n" +
              indent(loop, "        ") + "\n    return Fee\n")
    _, _, names = contract_source(source, "charge", 4096, include_module=False)
    assert names == []


@pytest.mark.parametrize(("body", "uses_module"), [
    ("__rate += 1", True),
    ("__rate = 2\namount = __rate", False),
    ("amount = __rate\n__rate = 2", True),
    ("_Fee__rate = 2\namount = __rate", False),
    ("__rate = 2\namount = _Fee__rate", False),
    ("__rate = 2\ndel _Fee__rate\namount = __rate", True),
    ("def cost(self, __rate):\n    return __rate", False),
    ("__rate = 2\ndef cost(self):\n    return __rate", True),
    ("__rate = 2\namount = [__rate for i in (1,)]", True),
    ("__rate = 2\namount = [i for i in (__rate,)]", False),
    ("__rate = 2\namount = [_Fee__rate for __rate in (1,)]", False),
    ("from builtins import int as __rate\namount = __rate(1)", False),
    ("try:\n    raise ValueError\nexcept ValueError as __rate:\n    pass\namount = __rate", True),
])
def test_class_private_reads_include_only_the_runtime_spelling(body, uses_module):
    function = "def charge():\n    class _Fee:\n" + indent(body, "        ") + "\n    return _Fee\n"
    source = "_Fee__rate = 7\n__rate = 11\n\n" + function + "# unrelated\n" * 500
    lines, _, names = contract_source(source, "charge", 4096)
    assert names == (["_Fee__rate"] if uses_module else [])
    assert (1 in lines) is uses_module and 2 not in lines


@pytest.mark.parametrize("method", [False, True])
@pytest.mark.parametrize(("body", "uses_module"), [
    ("rate += 1", True),
    ("rate = 2\nrate += 1", False),
    ("rate = int(rate)", True),
    ("rate = 2\namount = [rate for item in (1,)]", False),
    ("amount = [item for item in (rate,)]\nrate = 2", True),
])
def test_small_file_prompt_keeps_class_dependencies_for_functions_and_methods(tmp_path, method, body, uses_module):
    # The file fits, but the proven dependency closure is smaller than the full source.
    target = "Invoice.charge" if method else "charge"
    signature = "def charge(self, rate):" if method else "def charge(rate):"
    function = signature + "\n    class Fee:\n" + indent(body, "        ") + "\n    return Fee\n"
    definition = "class Invoice:\n" + indent(function, "    ") if method else function
    source = "rate = 7\nnoise = 9\n\n" + definition + "# unrelated\n" * 50
    repo = tmp_path / "repo"
    fixture_repository(repo, {"billing.py": source}, "Verify the small-file class closure [skip ci]")
    view = Conversation().preview(f"Explain `{target}()` in billing.py", ChatSettings(budget=3200),
                                  GitScope(repo, ".", tmp_path / "profile"))
    selected = dict(view.lines_by_path)["billing.py"]
    assert (1 in selected) is uses_module and 2 not in selected
    assert set(range(4, 4 + len(definition.splitlines()))) <= set(selected)
