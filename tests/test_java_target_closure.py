"""Java target excerpts carry the same-file declarations the method depends on."""
import shutil

import pytest

from anaconda_harness import conversation, java_context


pytestmark = pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")

PATH = "src/demo/Registro.java"
SOURCE = """package demo;

import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Set;

public class Registro extends Base
        implements Comparable<Registro> {
    private static final int LIMITE = calcularLimite();
    private static final Map<String, Integer> PESOS;
    static {
        PESOS = Map.of("a", 1);
    }
    private final List<Entrada> entradas = new ArrayList<>(
        LIMITE);
    private int soma;
    private String rotulo = "sem uso";

    public Registro(int inicial) {
        this.soma = inicial;
    }

    public Registro() {
        this(0);
    }

    private static int calcularLimite() {
        return 10 * 2;
    }

    public int incluir(Entrada entrada) {
        if (entradas.size() >= LIMITE) {
            return anotar(soma);
        }
        entradas.add(entrada);
        this.soma += entrada.valor() + PESOS.get("a");
        entradas.forEach(item -> conferir(item));
        return soma;
    }

    private int anotar(int valor) {
        return valor;
    }

    private int anotar(int valor, String motivo) {
        return valor + motivo.length();
    }

    private void conferir(Entrada item) {
        Set.of(item);
    }

    private void avulso() {
        rotulo = rotulo.trim();
    }

    public int compareTo(Registro outro) {
        return 0;
    }

    record Entrada(int valor) {}

    enum Tipo { UM, DOIS }
}

class Base {
}
"""


def _excerpt(source, name, *, compact=False, path=PATH):
    files = {path: source}
    methods = java_context.find_methods(files, (name,), ".")[path]
    rows = conversation._java_excerpt(files, path, methods, name, compact_imports=compact)
    return "\n".join(rows.values())


def _assert_closure(text):
    for expected in (
        "public class Registro extends Base", "implements Comparable<Registro> {",
        "LIMITE = calcularLimite();", "private static int calcularLimite() {", "return 10 * 2;",
        "Map<String, Integer> PESOS;", "PESOS = Map.of(\"a\", 1);",
        "entradas = new ArrayList<>(", "        LIMITE);", "private int soma;",
        "public Registro(int inicial) {", "this.soma = inicial;", "public Registro() {", "this(0);",
        "private int anotar(int valor) {", "private void conferir(Entrada item) {", "Set.of(item);",
        "record Entrada(int valor) {}", "public int incluir(Entrada entrada) {",
    ):
        assert expected in text, expected
    for absent in ("String motivo", "avulso", "rotulo", "compareTo(Registro outro)", "enum Tipo"):
        assert absent not in text, absent


def test_unqualified_target_brings_fields_initializers_constructors_and_called_methods():
    _assert_closure(_excerpt(SOURCE, "incluir"))


def test_qualified_target_brings_the_same_closure():
    _assert_closure(_excerpt(SOURCE, "Registro.incluir"))


def test_compact_imports_keep_imports_used_by_the_closure():
    text = _excerpt(SOURCE, "incluir", compact=True)
    _assert_closure(text)
    for used in ("import java.util.ArrayList;", "import java.util.List;", "import java.util.Map;",
                 "import java.util.Set;"):
        assert used in text, used


def test_nested_target_brings_outer_header_and_nested_state():
    source = """package demo;

class Externo {
    private static final String PREFIXO = "p-";
    private final String nome = "x";

    static class Interno {
        private int passos = Externo.base();

        int avancar() {
            passos++;
            return passos + PREFIXO.length();
        }

        int parado() {
            return 0;
        }
    }

    static int base() {
        return 1;
    }
}
"""
    text = _excerpt(source, "Externo.Interno.avancar", path="src/demo/Externo.java")
    for expected in ("class Externo {", "static class Interno {", "private int passos = Externo.base();",
                     "static int base() {", "PREFIXO = \"p-\";", "int avancar() {"):
        assert expected in text, expected
    for absent in ("parado", "nome"):
        assert absent not in text, absent


def test_typed_receiver_and_varargs_overloads_resolve_within_the_unit():
    source = """class Pedido {
    private final Linha linha = new Linha();

    int total(Pedido outro) {
        return outro.parcial(1, 2, 3) + linha.preco();
    }

    int parcial(int... valores) {
        return valores.length;
    }

    int parcial() {
        return 0;
    }

    static class Linha {
        int preco() {
            return 1;
        }
    }
}
"""
    text = _excerpt(source, "total", path="Pedido.java")
    for expected in ("int parcial(int... valores) {", "static class Linha {", "int preco() {",
                     "private final Linha linha = new Linha();"):
        assert expected in text, expected
    assert "int parcial() {" not in text


def test_closure_is_limited_to_a_single_named_source():
    files = {PATH: SOURCE, "src/Outro.java": "class Outro {}\n"}
    methods = java_context.find_methods(files, ("incluir",), ".")[PATH]
    rows = conversation._java_excerpt(files, PATH, methods, "incluir")
    assert "private int soma;" not in "\n".join(rows.values())


def test_duplicate_owner_still_reports_unproven_target_without_closure():
    source = """class Dup {
    int a() { return 1; }
}
class Dup {
    int a() { return 2; }
}
"""
    methods = java_context.find_methods({"Dup.java": source}, ("Dup.a",), ".")
    assert methods["Dup.java"]["Dup.a"] == [(0, 0)]


def test_called_method_brings_static_state_it_reads():
    source = """class Taxas {
    private static final int BASE = 2;
    private static final int TAXA = BASE * 3;
    private static final String ALHEIO = "FORA";

    private int ajuda(int v) {
        return v * TAXA;
    }

    int alvo(int v) {
        return ajuda(v);
    }
}
"""
    text = _excerpt(source, "alvo", path="src/Taxas.java")
    for expected in ("private int ajuda(int v) {", "TAXA = BASE * 3;", "BASE = 2;"):
        assert expected in text, expected
    assert "FORA" not in text


def test_method_references_bring_methods_and_constructor():
    source = """import java.util.List;

class Fluxo {
    void alvo(List<String> itens) {
        itens.forEach(this::validar);
        itens.stream().map(Util::normalizar).map(Caixa::new).count();
    }

    void validar(String item) {
        item.length();
    }

    void avulso() {
    }
}

class Util {
    static String normalizar(String texto) {
        return texto.trim();
    }

    static String outro(String texto) {
        return texto;
    }
}

class Caixa {
    private final String valor;
    private int extra1;
    private int extra2;
    private int extra3;
    private int extra4;
    private int extra5;
    private int extra6;
    private int extra7;
    private int extra8;
    private int extra9;
    private int extra10;
    private int extra11;

    Caixa(String valor) {
        this.valor = valor;
    }

    int tamanho() {
        return 0;
    }
}
"""
    text = _excerpt(source, "Fluxo.alvo", path="Fluxo.java")
    for expected in ("void validar(String item) {", "static String normalizar(String texto) {",
                     "Caixa(String valor) {"):
        assert expected in text, expected
    for absent in ("avulso", "outro", "int tamanho()"):
        assert absent not in text, absent


def test_bounded_type_variable_receiver_resolves_to_its_bound():
    source = """class Calculo {
    <T extends Forma> double total(T f) {
        return f.area();
    }
}

class Forma {
    double area() {
        return 1;
    }

    double perimetro() {
        return 2;
    }

    int a1; int a2; int a3; int a4; int a5; int a6;
    int a7; int a8; int a9; int a10; int a11; int a12;
}
"""
    text = _excerpt(source, "Calculo.total", path="Calculo.java")
    assert "double area() {" in text
    assert "perimetro" not in text


def test_bounded_class_type_variable_field_resolves_to_its_bound():
    source = """class Caixa<T extends Item> {
    private T item;

    void abrir() {
        item.usar();
    }
}

class Item {
    void usar() {
    }

    void guardar() {
    }

    int a1; int a2; int a3; int a4; int a5; int a6;
    int a7; int a8; int a9; int a10; int a11; int a12;
}
"""
    text = _excerpt(source, "Caixa.abrir", path="Caixa.java")
    assert "void usar() {" in text
    assert "guardar" not in text


def test_unbounded_type_variable_does_not_break_the_closure():
    source = """class Lista {
    <T> int contar(T valor) {
        valor.hashCode();
        return ajuda();
    }

    int ajuda() {
        return 1;
    }
}
"""
    text = _excerpt(source, "Lista.contar", path="Lista.java")
    assert "int ajuda() {" in text and "<T> int contar(T valor) {" in text
