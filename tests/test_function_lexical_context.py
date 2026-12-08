"""Exercise lexical dependencies in bounded Git function previews."""

import json
import subprocess

import pytest

from anaconda_harness.conversation import ChatSettings, Conversation, GitScope, Prompt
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
    with pytest.raises(ValueError, match="cancelado"):
        Conversation().ask("Explique calcular() no arquivo src/contas.py.", settings,
                           GitScope(repo, "src", tmp_path / "profile"),
                           confirm=lambda context: captured.append(context) or False)
    assert len(captured) == 1
    context, = captured
    assert context.revision.commit == revision and context.paths == ("src/contas.py",)
    payload = json.loads(context.text.split("\n", 1)[1])
    if whole_file:
        assert payload == {"src/contas.py": source} and context.lines == ()
    else:
        assert payload["external_names"] == ["cadastro", "coluna", "planilha", "taxa"]
        assert payload["lines"] == [[6, "def calcular(valores):"],
                                    [7, "    return [(conta, taxa) for conta, cadastro.valor, planilha[coluna] in valores]"]]
        assert context.lines == (6, 7)
