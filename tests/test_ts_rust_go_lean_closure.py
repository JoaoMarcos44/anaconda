"""Fechamentos TS/Rust/Go enviam só os statements que explicam o estado lido pelo alvo."""

import pytest

from anaconda_harness import processes, typescript_context
from anaconda_harness.typescript_context import (dependency_batch, go_excerpt_variants, rust_excerpt,
                                                 target_with_unresolved, typescript_excerpt_variants)


def _text(rows):
    return "\n".join(rows.values())


def _absent(text, *fragments):
    return [fragment for fragment in fragments if fragment in text]


TS = """export class Fila {
  private itens: number[] = [];
  private nome: string;
  private total = 0;

  constructor(nome: string, itens: number[]) {
    registrar(nome);
    this.nome = nome;
    this.itens = itens;
  }

  incluir(v: number): void {
    auditar(v);
    if (v > 0) {
      this.itens.push(v);
    }
    this.total += v;
  }

  primeiro(): number {
    return this.itens[0];
  }
}

function registrar(n: string) {}
function auditar(n: number) {}
"""


def test_typescript_writer_and_constructor_keep_signature_and_writing_statements_only(tmp_path):
    pytest.importorskip("tree_sitter_typescript")
    core, widest = typescript_excerpt_variants(TS, "src/fila.ts", "Fila.primeiro", tmp_path)
    text = _text(widest)
    for line in ("export class Fila {", "private itens: number[] = [];", "constructor(nome: string, itens: number[]) {",
                 "this.itens = itens;", "incluir(v: number): void {", "if (v > 0) {", "this.itens.push(v);",
                 "return this.itens[0];"):
        assert line in text, line
    assert not _absent(text, "registrar(nome);", "this.nome = nome;", "auditar(v);", "this.total += v;",
                       "private nome", "private total", "function registrar", "function auditar")
    assert 23 not in core and 23 not in widest


RUST = """pub struct Fila {
    itens: Vec<i32>,
    nome: String,
    total: i32,
}

impl Fila {
    pub fn new(nome: String) -> Self {
        let base = Vec::new();
        Fila {
            itens: base,
            nome,
            total: 0,
        }
    }

    pub fn incluir(&mut self, v: i32) {
        auditar(v);
        if v > 0 {
            self.itens.push(v);
        }
        self.total += v;
    }

    pub fn primeiro(&self) -> i32 {
        self.itens[0]
    }
}

fn auditar(_v: i32) {}
"""


def test_rust_writer_constructor_and_struct_keep_only_what_explains_the_read_field(tmp_path):
    pytest.importorskip("tree_sitter_rust")
    rows = rust_excerpt(RUST, "Fila.primeiro", tmp_path)
    text = _text(rows)
    for line in ("pub struct Fila {", "itens: Vec<i32>,", "impl Fila {", "pub fn new(nome: String) -> Self {",
                 "Fila {", "itens: base,", "pub fn incluir(&mut self, v: i32) {", "if v > 0 {",
                 "self.itens.push(v);", "self.itens[0]"):
        assert line in text, line
    assert not _absent(text, "nome: String,", "total: i32,", "total: 0,", "auditar(v);", "self.total += v;",
                       "fn auditar")
    assert 28 not in rows


RUST_ORDER = """use std::cmp::Ordering;

pub struct Nota {
    valor: u32,
}

impl PartialEq for Nota {
    fn eq(&self, o: &Self) -> bool {
        self.valor == o.valor
    }
}

impl Eq for Nota {}

impl PartialOrd for Nota {
    fn partial_cmp(&self, o: &Self) -> Option<Ordering> {
        Some(self.cmp(o))
    }

    fn lt(&self, o: &Self) -> bool {
        self.valor < o.valor
    }
}

impl Ord for Nota {
    fn cmp(&self, o: &Self) -> Ordering {
        self.valor.cmp(&o.valor)
    }
}

pub fn maior(mut v: Vec<Nota>) -> Option<Nota> {
    v.sort();
    v.pop()
}
"""


def test_rust_order_impls_keep_only_the_comparison_method(tmp_path):
    pytest.importorskip("tree_sitter_rust")
    text = _text(rust_excerpt(RUST_ORDER, "maior", tmp_path))
    for line in ("impl PartialOrd for Nota {", "fn partial_cmp(&self, o: &Self) -> Option<Ordering> {",
                 "impl Ord for Nota {", "self.valor.cmp(&o.valor)", "v.sort();"):
        assert line in text, line
    assert "fn lt(" not in text


GO = """package p

const (
\tlimite = 10
\tsobra  = 20
)

type Fila struct {
\titens []int
\tnome  string
\ttotal int
}

func NovaFila(nome string) *Fila {
\tregistrar(nome)
\treturn &Fila{
\t\titens: make([]int, 0, limite),
\t\tnome:  nome,
\t}
}

func (f *Fila) Incluir(v int) {
\tauditar(v)
\tif v > 0 {
\t\tf.itens = append(f.itens, v)
\t}
\tf.total += v
}

func (f *Fila) Primeiro() int {
\treturn f.itens[0]
}

func registrar(n string) {}
func auditar(n int) {}
"""


def test_go_writer_constructor_struct_and_grouped_const_are_reduced(tmp_path):
    pytest.importorskip("tree_sitter_go")
    core, expanded = go_excerpt_variants(GO, "Fila.Primeiro", tmp_path)
    text = _text(expanded)
    for line in ("type Fila struct {", "itens []int", "func NovaFila(nome string) *Fila {", "return &Fila{",
                 "itens: make([]int, 0, limite),", "const (", "limite = 10", "func (f *Fila) Incluir(v int) {",
                 "if v > 0 {", "f.itens = append(f.itens, v)", "return f.itens[0]"):
        assert line in text, line
    assert not _absent(text, "nome  string", "total int", "registrar(nome)", "nome:  nome,", "auditar(v)",
                       "f.total += v", "sobra", "func registrar", "func auditar")
    assert "nome  string" not in _text(core) and 11 not in core


TS_TYPES = """export interface Config {
  porta: number;
  host: string;
  rotulo(): string;
}

export class Servico {
  private ativo = false;
  private nome = "x";

  ligar(): void {
    this.ativo = true;
  }

  parar(): void {
    this.ativo = false;
  }
}
"""


def test_typescript_type_dependency_with_members_brings_header_and_only_those_members(tmp_path):
    pytest.importorskip("tree_sitter_typescript")
    rows, _ = target_with_unresolved("src/t.ts", TS_TYPES, "Config", repo=tmp_path, members=("porta",))
    assert set(rows) == {1, 2}
    rows, _ = target_with_unresolved("src/t.ts", TS_TYPES, "Servico", repo=tmp_path, members=("ligar",))
    assert set(rows) == {7, 11, 12, 13}
    dotted, _ = target_with_unresolved("src/t.ts", TS_TYPES, "Config.host", repo=tmp_path)
    assert set(dotted) == {1, 3}
    whole, _ = target_with_unresolved("src/t.ts", TS_TYPES, "Config", repo=tmp_path)
    assert set(whole) >= {1, 2, 3, 4}


GO_TYPES = """package p

type Porta int

type Config struct {
\tPorta Porta
\tHost  string
}

func (c Config) Endereco() string { return c.Host }

func (c Config) Outro() int { return 0 }
"""


def test_go_type_dependency_with_members_brings_header_fields_and_methods_used(tmp_path):
    pytest.importorskip("tree_sitter_go")
    rows, _ = target_with_unresolved("p/c.go", GO_TYPES, "Config", repo=tmp_path, members=("Porta", "Endereco"))
    assert set(rows) == {3, 5, 6, 10}
    whole, _ = target_with_unresolved("p/c.go", GO_TYPES, "Config", repo=tmp_path)
    assert {5, 6, 7, 8} <= set(whole)


RUST_TYPES = """pub struct Config {
    pub porta: u16,
    pub host: String,
}

impl Config {
    pub fn endereco(&self) -> String {
        self.host.clone()
    }

    pub fn outro(&self) -> u8 {
        0
    }
}
"""


def test_rust_type_dependency_with_members_brings_header_fields_and_methods_used(tmp_path):
    pytest.importorskip("tree_sitter_rust")
    rows, _ = target_with_unresolved("src/c.rs", RUST_TYPES, "Config", repo=tmp_path, members=("porta", "endereco"))
    assert set(rows) == {1, 2, 6, 7, 8, 9}
    whole, _ = target_with_unresolved("src/c.rs", RUST_TYPES, "Config", repo=tmp_path)
    assert {1, 2, 3, 11} <= set(whole)


def test_unknown_member_falls_back_to_the_whole_type(tmp_path):
    pytest.importorskip("tree_sitter_typescript")
    rows, _ = target_with_unresolved("src/t.ts", TS_TYPES, "Config", repo=tmp_path, members=("inexistente",))
    assert set(rows) >= {1, 2, 3, 4}


def test_batch_sends_each_source_once_with_its_names(tmp_path, monkeypatch):
    pytest.importorskip("tree_sitter_go")
    payloads, original = [], processes.capture

    def spy(argv, work, data, *args, **kwargs):
        payloads.append(data)
        return original(argv, work, data, *args, **kwargs)

    monkeypatch.setattr(processes, "capture", spy)
    names = ("Config", "Porta", "Inexistente")
    results = dependency_batch([("p/c.go", GO_TYPES, name) for name in names], repo=tmp_path)
    assert len(payloads) == 1 and payloads[0].count(b"func (c Config) Outro") == 1
    monkeypatch.setattr(processes, "capture", original)
    assert results == [target_with_unresolved("p/c.go", GO_TYPES, name, repo=tmp_path) for name in names]


def test_parser_lookup_failure_reports_nothing(tmp_path, monkeypatch):
    def broken(*_):
        raise OSError("sem acesso")

    monkeypatch.setattr(typescript_context, "_parser_path", broken)
    assert dependency_batch([("p/c.go", GO_TYPES, "Config")], repo=tmp_path) == [({}, ())]


GO_GENERIC = """package fila

type Fila[T any] struct {
\titens []T
\tnome  string
}

func NovaFila[T any]() *Fila[T] {
\treturn &Fila[T]{
\t\titens: nil,
\t\tnome:  "x",
\t}
}

func (f *Fila[T]) Len() int {
\treturn len(f.itens)
}
"""


def test_go_generic_constructor_is_a_partial_writer_of_the_generic_type(tmp_path):
    pytest.importorskip("tree_sitter_go")
    _, expanded = go_excerpt_variants(GO_GENERIC, "Fila.Len", tmp_path)
    text = _text(expanded)
    for line in ("func NovaFila[T any]() *Fila[T] {", "return &Fila[T]{", "itens: nil,", "return len(f.itens)"):
        assert line in text, line
    assert not _absent(text, 'nome:  "x",')
