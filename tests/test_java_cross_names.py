"""Java closures list the names the file itself cannot resolve, with the import that declares them."""
from io import BytesIO
from pathlib import Path
import shutil

import pytest

from anaconda_harness import java_context


pytestmark = pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")

SOURCE = """package app.servico;

import java.util.List;
import app.dados.Repositorio;
import app.dominio.*;
import static app.util.Texto.formatar;

public class Servico extends BaseExterna {
    private static final int LIMITE = calcular() + 1;
    private final Repositorio repositorio;

    public Servico(Repositorio repositorio) {
        this.repositorio = repositorio;
    }

    private static int calcular() {
        return Config.MAXIMO * 2;
    }

    public String registrar(Pedido pedido, List<String> notas) {
        String rotulo = formatar(pedido);
        repositorio.salvar(pedido);
        auditar(rotulo);
        if (notas.size() > LIMITE) {
            return ajustar(rotulo);
        }
        return rotulo.trim();
    }

    private String ajustar(String texto) {
        return texto + Config.SUFIXO;
    }

    private void sobra() {
    }

    record Item(Preco preco, int quantidade) {
        int total() {
            return quantidade * 2;
        }
    }
}
"""


def _texts(result):
    return "\n".join(result.rows.values())


def _closure(name, source=SOURCE):
    results = java_context.find_closures([(source, name)])
    assert len(results) == 1
    return results[0]


def test_method_closure_lists_external_names_with_their_imports():
    result = _closure("registrar")
    text = _texts(result)
    for expected in ("public String registrar(", "private String ajustar(String texto) {",
                     "LIMITE = calcular() + 1;", "private static int calcular() {",
                     "private final Repositorio repositorio;", "public class Servico extends BaseExterna {",
                     "import app.dados.Repositorio;", "package app.servico;"):
        assert expected in text, expected
    assert "sobra" not in text
    unresolved = set(result.unresolved)
    for expected in (
        ("Repositorio.salvar", "membro", "app.dados.Repositorio"),
        ("formatar", "chamada", "app.util.Texto"),
        ("auditar", "chamada", ""),
        ("Pedido", "tipo", "app.dominio.*"),
        ("Config.MAXIMO", "constante", ""),
        ("Config.SUFIXO", "constante", ""),
    ):
        assert expected in unresolved, expected
    reported = {name for name, _, _ in result.unresolved}
    for absent in ("String", "List", "List.size", "rotulo", "notas", "pedido", "texto", "LIMITE", "calcular",
                   "ajustar", "java", "String.trim"):
        assert absent not in reported, absent


def test_type_target_returns_the_whole_declaration():
    result = _closure("Item")
    text = _texts(result)
    for expected in ("record Item(Preco preco, int quantidade) {", "int total() {", "return quantidade * 2;",
                     "public class Servico extends BaseExterna {"):
        assert expected in text, expected
    assert "registrar" not in text
    assert ("Preco", "tipo", "") in result.unresolved


@pytest.mark.parametrize("name", ["LIMITE", "Servico.LIMITE"])
def test_field_target_brings_transitive_initializers(name):
    result = _closure(name)
    text = _texts(result)
    for expected in ("LIMITE = calcular() + 1;", "private static int calcular() {", "return Config.MAXIMO * 2;"):
        assert expected in text, expected
    assert "registrar" not in text
    assert ("Config.MAXIMO", "constante", "") in result.unresolved


def test_many_targets_share_one_java_process(monkeypatch):
    calls, compilations = [], []
    original = java_context.capture

    def counted(argv, *args, **kwargs):
        if Path(argv[0]).stem == "javac" or "jdk.compiler/com.sun.tools.javac.Main" in argv:
            compilations.append(argv)
        else:
            calls.append(argv)
        return original(argv, *args, **kwargs)

    monkeypatch.setattr(java_context, "capture", counted)
    results = java_context.find_closures([(SOURCE, "registrar"), (SOURCE, "inexistente"),
                                          ("class Quebrado {", "x"), (SOURCE, "Item")])
    assert len(calls) == 1
    assert "--closure-deps" in calls[0] and len(compilations) <= 1
    assert [bool(result.rows) for result in results] == [True, False, False, True]
    assert results[1].unresolved == () and results[2].unresolved == ()
    assert "record Item(" in _texts(results[3])


def test_ambiguous_type_name_is_omitted():
    source = "class A {\n    class Caixa {}\n}\n\nclass B {\n    class Caixa {}\n}\n"
    result = _closure("Caixa", source)
    assert result.rows == {} and result.unresolved == ()


@pytest.mark.parametrize("output", [
    b"0\t@\t3\t999\n",
    b"1\t@\t1\t1\n",
    b"0\tz\t1\t1\n",
    b"0\t?\tinventada\tQQ==\t\n",
    b"0\t?\ttipo\t!!\t\n",
])
def test_invalid_parser_output_falls_back_to_empty(monkeypatch, output):
    monkeypatch.setattr(java_context, "capture",
                        lambda argv, cwd, data, reader, deadline, **kwargs: reader(BytesIO(output)))
    results = java_context.find_closures([("class A {\n}\n", "A")])
    assert [(result.rows, result.unresolved) for result in results] == [({}, ())]


def test_missing_launcher_falls_back_to_empty(monkeypatch):
    monkeypatch.setattr(java_context, "select", lambda *args, **kwargs: None)
    results = java_context.find_closures([(SOURCE, "registrar"), (SOURCE, "Item")])
    assert [(result.rows, result.unresolved) for result in results] == [({}, ()), ({}, ())]
