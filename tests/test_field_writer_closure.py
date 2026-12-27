"""Include methods of the same type that write fields read by the selected method."""
import shutil

import pytest

from anaconda_harness import conversation, java_context
from anaconda_harness.typescript_context import go_excerpt_variants, rust_excerpt, typescript_excerpt_variants

WRITER_LIMIT = 6


def _text(rows):
    return "\n".join(rows.values())


def _assert_writers(text, writes, unrelated, target):
    assert target in text
    for line in writes:
        assert line in text, line
    assert unrelated not in text


GO = """package p
type Lista struct {
    itens []int
    total int
}
func (l *Lista) Adicionar(v int) {
    l.itens = append(l.itens, v)
}
func (l *Lista) Trocar(v int) {
    l.itens[0] = v
}
func (l *Lista) Somar(v int) {
    l.total += v
}
func (l *Lista) Itens() []int {
    return l.itens
}
"""


def _go_writers(count):
    return "".join(f"func (l *Lista) Escrever{n}(v int) {{\n    l.itens = append(l.itens, v)\n}}\n"
                   for n in range(count))


def test_go_method_brings_same_type_methods_that_write_the_fields_it_reads(tmp_path):
    pytest.importorskip("tree_sitter_go")
    _, expanded = go_excerpt_variants(GO, "Lista.Itens", tmp_path)
    _assert_writers(_text(expanded), ("l.itens = append(l.itens, v)", "l.itens[0] = v"), "l.total += v",
                    "return l.itens")


def test_go_field_writer_limit_ignores_writers_of_other_fields(tmp_path):
    pytest.importorskip("tree_sitter_go")
    unrelated = "".join(f"func (l *Lista) Outro{n}(v int) {{\n    l.total += v\n}}\n"
                        for n in range(WRITER_LIMIT + 1))
    anchor = "func (l *Lista) Adicionar"
    source = GO.replace(anchor, _go_writers(WRITER_LIMIT - 2) + unrelated + anchor)
    _, expanded = go_excerpt_variants(source, "Lista.Itens", tmp_path)
    text = _text(expanded)
    _assert_writers(text, ("func (l *Lista) Adicionar", "func (l *Lista) Trocar", "l.itens[0] = v"),
                    "l.total += v", "return l.itens")
    assert text.count("l.itens = append(l.itens, v)") == WRITER_LIMIT - 1
    assert all(f"func (l *Lista) Escrever{n}(" in text for n in range(WRITER_LIMIT - 2))
    assert "func (l *Lista) Outro" not in text and "func (l *Lista) Somar" not in text


def test_go_field_writers_are_skipped_when_the_type_has_too_many(tmp_path):
    pytest.importorskip("tree_sitter_go")
    source = GO.split("func (l *Lista) Adicionar")[0] + _go_writers(WRITER_LIMIT + 1) + GO.split("}\n", 4)[-1]
    _, expanded = go_excerpt_variants(source, "Lista.Itens", tmp_path)
    assert "return l.itens" in _text(expanded) and "append" not in _text(expanded)


RUST = """pub struct Lista {
    itens: Vec<i32>,
    total: i32,
}
impl Lista {
    pub fn adicionar(&mut self, v: i32) {
        self.itens.push(v);
    }
    pub fn trocar(&mut self, v: i32) {
        self.itens[0] = v;
    }
    pub fn somar(&mut self, v: i32) {
        self.total += v;
    }
    pub fn itens(&self) -> &Vec<i32> {
        &self.itens
    }
}
"""


def test_rust_method_brings_same_type_methods_that_write_the_fields_it_reads(tmp_path):
    pytest.importorskip("tree_sitter_rust")
    _assert_writers(_text(rust_excerpt(RUST, "Lista.itens", tmp_path)),
                    ("self.itens.push(v);", "self.itens[0] = v;"), "self.total += v;", "&self.itens")


def test_rust_field_writer_limit_ignores_writers_of_other_fields(tmp_path):
    pytest.importorskip("tree_sitter_rust")
    writers = "".join(f"    pub fn escrever{n}(&mut self, v: i32) {{\n        self.itens.push(v);\n    }}\n"
                      for n in range(WRITER_LIMIT - 2))
    unrelated = "".join(f"    pub fn outro{n}(&mut self, v: i32) {{\n        self.total += v;\n    }}\n"
                        for n in range(WRITER_LIMIT + 1))
    source = RUST.replace("impl Lista {\n", "impl Lista {\n" + writers + unrelated)
    text = _text(rust_excerpt(source, "Lista.itens", tmp_path))
    _assert_writers(text, ("fn adicionar(", "fn trocar(", "self.itens[0] = v;"), "self.total += v;", "&self.itens")
    assert text.count("self.itens.push(v);") == WRITER_LIMIT - 1
    assert all(f"fn escrever{n}(" in text for n in range(WRITER_LIMIT - 2))
    assert "fn outro" not in text and "fn somar(" not in text


def test_rust_field_writers_are_skipped_when_the_type_has_too_many(tmp_path):
    pytest.importorskip("tree_sitter_rust")
    writers = "".join(f"    pub fn escrever{n}(&mut self, v: i32) {{\n        self.itens.push(v);\n    }}\n"
                      for n in range(WRITER_LIMIT + 1))
    source = RUST.replace("impl Lista {\n", "impl Lista {\n" + writers)
    text = _text(rust_excerpt(source, "Lista.itens", tmp_path))
    assert "&self.itens" in text and "push" not in text


TS = """export class Lista {
  private itens: number[] = [];
  private total = 0;

  adicionar(v: number): void {
    this.itens.push(v);
  }

  trocar(v: number): void {
    this.itens[0] = v;
  }

  somar(v: number): void {
    this.total += v;
  }

  todos(): number[] {
    return this.itens;
  }
}
"""


def test_typescript_method_brings_same_class_methods_that_write_the_fields_it_reads(tmp_path):
    pytest.importorskip("tree_sitter_typescript")
    _, widest = typescript_excerpt_variants(TS, "src/lista.ts", "Lista.todos", tmp_path)
    _assert_writers(_text(widest), ("this.itens.push(v);", "this.itens[0] = v;"), "this.total += v;",
                    "return this.itens;")


def test_typescript_field_writer_limit_ignores_writers_of_other_fields(tmp_path):
    pytest.importorskip("tree_sitter_typescript")
    writers = "".join(f"  escrever{n}(v: number): void {{\n    this.itens.push(v);\n  }}\n"
                      for n in range(WRITER_LIMIT - 2))
    unrelated = "".join(f"  outro{n}(v: number): void {{\n    this.total += v;\n  }}\n"
                        for n in range(WRITER_LIMIT + 1))
    source = TS.replace("  private total = 0;\n", "  private total = 0;\n" + writers + unrelated)
    _, widest = typescript_excerpt_variants(source, "src/lista.ts", "Lista.todos", tmp_path)
    text = _text(widest)
    _assert_writers(text, ("adicionar(", "trocar(", "this.itens[0] = v;"), "this.total += v;", "return this.itens;")
    assert text.count("this.itens.push(v);") == WRITER_LIMIT - 1
    assert all(f"escrever{n}(" in text for n in range(WRITER_LIMIT - 2))
    assert all(f"outro{n}(" not in text for n in range(WRITER_LIMIT + 1)) and "somar(" not in text


def test_typescript_field_writers_are_skipped_when_the_class_has_too_many(tmp_path):
    pytest.importorskip("tree_sitter_typescript")
    writers = "".join(f"  escrever{n}(v: number): void {{\n    this.itens.push(v);\n  }}\n"
                      for n in range(WRITER_LIMIT + 1))
    source = TS.replace("  private total = 0;\n", "  private total = 0;\n" + writers)
    _, widest = typescript_excerpt_variants(source, "src/lista.ts", "Lista.todos", tmp_path)
    assert "return this.itens;" in _text(widest) and "push" not in _text(widest)


JAVA_PATH = "src/demo/Lista.java"
JAVA = """package demo;

import java.util.ArrayList;
import java.util.List;

class Lista {
    private final List<Integer> itens = new ArrayList<>();
    private int total;

    void adicionar(int v) {
        itens.add(v);
    }

    void trocar(int v) {
        this.itens.set(0, v);
    }

    void somar(int v) {
        total += v;
    }

    void sombra(List<Integer> itens) {
        itens.add(1);
    }

    List<Integer> todos() {
        return itens;
    }
}
"""


def _java_text(source, name):
    files = {JAVA_PATH: source}
    methods = java_context.find_methods(files, (name,), ".")[JAVA_PATH]
    return _text(conversation._java_excerpt(files, JAVA_PATH, methods, name))


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
def test_java_method_brings_same_class_methods_that_write_the_fields_it_reads():
    text = _java_text(JAVA, "Lista.todos")
    _assert_writers(text, ("itens.add(v);", "this.itens.set(0, v);"), "total += v;", "return itens;")
    assert "sombra" not in text


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
def test_java_field_writer_limit_ignores_writers_of_other_fields():
    writers = "".join(f"    void escrever{n}(int v) {{\n        itens.add(v);\n    }}\n\n"
                      for n in range(WRITER_LIMIT - 2))
    unrelated = "".join(f"    void outro{n}(int v) {{\n        total += v;\n    }}\n\n"
                        for n in range(WRITER_LIMIT + 1))
    source = JAVA.replace("    private int total;\n", "    private int total;\n" + writers + unrelated)
    text = _java_text(source, "Lista.todos")
    _assert_writers(text, ("void adicionar(", "void trocar(", "this.itens.set(0, v);"), "total += v;", "return itens;")
    assert text.count("itens.add(v);") == WRITER_LIMIT - 1
    assert all(f"void escrever{n}(" in text for n in range(WRITER_LIMIT - 2))
    assert "void outro" not in text and "void somar(" not in text


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
def test_java_field_writers_are_skipped_when_the_class_has_too_many():
    writers = "".join(f"    void escrever{n}(int v) {{\n        itens.add(v);\n    }}\n\n"
                      for n in range(WRITER_LIMIT + 1))
    text = _java_text(JAVA.replace("    private int total;\n", "    private int total;\n" + writers), "todos")
    assert "return itens;" in text and "add(v)" not in text


RUST_CONSTRUCTORS = """use std::time::Duration;

pub struct Relogio {
    passo: u64,
}

pub struct Outro {
    passo: u64,
}

impl Relogio {
    pub fn novo(passo_ms: u64) -> Self {
        Relogio { passo: passo_ms }
    }

    pub fn atalho(passo: u64) -> Self {
        Self { passo }
    }

    fn auxiliar() -> u64 {
        7
    }

    fn intervalo(&self) -> Duration {
        Duration::from_secs(self.passo)
    }
}

impl Outro {
    pub fn novo(passo: u64) -> Self {
        Outro { passo }
    }
}
"""


def test_rust_method_brings_associated_constructors_that_initialize_the_fields_it_reads(tmp_path):
    pytest.importorskip("tree_sitter_rust")
    text = _text(rust_excerpt(RUST_CONSTRUCTORS, "Relogio.intervalo", tmp_path))
    assert "Duration::from_secs(self.passo)" in text and "use std::time::Duration;" in text
    assert "Relogio { passo: passo_ms }" in text and "Self { passo }" in text
    assert "fn auxiliar" not in text and "Outro { passo }" not in text
