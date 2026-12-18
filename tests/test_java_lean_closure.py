"""Java closures carry only the statements of state dependencies, not their whole bodies."""
import shutil

import pytest

from anaconda_harness import java_context


pytestmark = pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")

ACCOUNT = """package banco;

import java.util.ArrayList;
import java.util.List;
import java.util.logging.Logger;

public class Conta {
    private static final Logger LOG = Logger.getLogger("conta");
    private static final int LIMITE;
    private static final String MOEDA;
    static {
        MOEDA = "BRL";
        LIMITE =
            100 * 2;
    }
    static {
        LOG.info("pronto");
    }
    private final String titular;
    private int saldo;
    private int operacoes;
    private final List<String> historico = new ArrayList<>();

    public Conta(String titular, int inicial) {
        this.titular = titular.trim();
        validar(inicial);
        this.saldo =
            inicial;
        operacoes = 0;
    }

    public Conta(String titular) {
        this(titular, 0);
    }

    public void depositar(int valor) {
        String nota = "deposito " + valor;
        historico.add(nota);
        if (valor > 0) {
            operacoes++;
            saldo += valor;
        }
        LOG.fine(nota);
    }

    public void sacar(int valor) {
        try {
            validar(valor);
            LOG.fine("saque");
        } catch (IllegalStateException erro) {
            saldo -= 1;
        }
    }

    public int disponivel() {
        return saldo + LIMITE;
    }

    private void validar(int valor) {
        if (valor < 0) {
            throw new IllegalStateException();
        }
    }
}
"""


def _text(source, name, path="T.java"):
    spans = java_context.find_methods({path: source}, (name,), ".")[path]
    assert "-" in spans, spans
    numbers = {line for ranges in spans.values() for first, last in ranges for line in range(first, last + 1)}
    rows = source.splitlines()
    return "\n".join(rows[line - 1] for line in sorted(numbers) if line <= len(rows))


def _closure(source, name):
    result, = java_context.find_closures([(source, name)])
    assert result.rows
    return "\n".join(result.rows.values())


def _check(text, present, absent):
    for expected in present:
        assert expected in text, expected
    for unexpected in absent:
        assert unexpected not in text, unexpected


def test_writer_brings_signature_control_headers_and_only_the_writing_statements():
    _check(_text(ACCOUNT, "disponivel"),
           ("public void depositar(int valor) {", "if (valor > 0) {", "saldo += valor;",
            "public void sacar(int valor) {", "try {", "} catch (IllegalStateException erro) {", "saldo -= 1;"),
           ("String nota", "historico.add(nota);", "operacoes++;", "LOG.fine", "validar(valor);"))


def test_constructor_brings_only_statements_writing_the_read_field():
    _check(_text(ACCOUNT, "disponivel"),
           ("public Conta(String titular, int inicial) {", "this.saldo =", "            inicial;",
            "public Conta(String titular) {", "this(titular, 0);", "private int saldo;"),
           ("this.titular = titular.trim();", "validar(inicial);", "operacoes = 0;", "private void validar(",
            "throw new IllegalStateException();"))


def test_static_block_brings_only_the_statement_writing_the_read_field():
    _check(_text(ACCOUNT, "disponivel"),
           ("private static final int LIMITE;", "LIMITE =", "            100 * 2;", "public class Conta {"),
           ('MOEDA = "BRL";', 'LOG.info("pronto");', "private static final String MOEDA;", "Logger.getLogger"))


def test_called_methods_stay_whole():
    source = """class Pedido {
    private int total;

    int fechar() {
        return arredondar(total);
    }

    private int arredondar(int valor) {
        int base = valor / 10;
        String sobra = "x";
        return base * 10;
    }
}
"""
    _check(_text(source, "fechar"),
           ("private int arredondar(int valor) {", "int base = valor / 10;", 'String sobra = "x";',
            "return base * 10;", "private int total;"), ())


def test_referenced_inner_type_brings_header_and_used_members_only():
    filler = "".join(f"        int extra{index}() {{ return {index}; }}\n" for index in range(16))
    source = """class Loja {
    private final Item item = Item.padrao();

    int preco() {
        return item.valor() + item.peso;
    }

    static class Item {
        int peso = 2;
        int cor = 3;

        static Item padrao() {
            return new Item();
        }

        int valor() {
            return peso * 2;
        }

        int descartado() {
            return cor;
        }
""" + filler + """    }
}
"""
    _check(_text(source, "preco", path="Loja.java"),
           ("static class Item {", "int valor() {", "int peso = 2;", "private final Item item = Item.padrao();"),
           ("int descartado()", "int cor = 3;", "extra0", "extra15"))


def test_enclosing_classes_keep_only_their_declaration_lines():
    source = """class Externa {
    private int ignorado = 1;

    void outro() {
        ignorado++;
    }

    static class Interna {
        private int passo = 1;

        int andar() {
            return passo;
        }

        int parar() {
            return 0;
        }
    }
}
"""
    _check(_text(source, "Externa.Interna.andar", path="Externa.java"),
           ("class Externa {", "static class Interna {", "int andar() {", "private int passo = 1;"),
           ("ignorado", "void outro()", "int parar()"))


def test_dependency_type_target_returns_header_field_declarations_and_constructor_signatures():
    _check(_closure(ACCOUNT, "Conta"),
           ("public class Conta {", "private int saldo;", "private static final int LIMITE;",
            "private final List<String> historico = new ArrayList<>();",
            "public Conta(String titular, int inicial) {", "public Conta(String titular) {",
            "import java.util.List;"),
           ("this.titular = titular.trim();", "this(titular, 0);", "public void depositar(", "saldo += valor;",
            "return saldo + LIMITE;", 'MOEDA = "BRL";'))


def test_dependency_small_type_target_stays_whole():
    source = """class Par {
    private final int a;

    Par(int a) {
        this.a = a;
    }

    int soma(int b) {
        return a + b;
    }
}
"""
    _check(_closure(source, "Par"), ("this.a = a;", "return a + b;", "int soma(int b) {"), ())


@pytest.mark.parametrize("name", ["Conta.disponivel", "disponivel"])
def test_dependency_member_target_brings_member_header_and_sliced_state(name):
    _check(_closure(ACCOUNT, name),
           ("public class Conta {", "public int disponivel() {", "return saldo + LIMITE;", "saldo += valor;",
            "this.saldo ="),
           ("String nota", "this.titular = titular.trim();", "public int fechar", "historico.add(nota);"))


def test_dependency_field_target_brings_declaration_and_writing_statements_only():
    _check(_closure(ACCOUNT, "Conta.saldo"),
           ("private int saldo;", "public Conta(String titular, int inicial) {", "this.saldo ="),
           ("this.titular = titular.trim();", "validar(inicial);", "operacoes = 0;"))
