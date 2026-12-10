"""Recortes TS/Rust/Go trazem o fechamento de dependências do mesmo arquivo."""

import pytest

from anaconda_harness.typescript_context import go_excerpt_variants, rust_excerpt, typescript_excerpt_variants

PADDING = "// omitido\n" * 40

TS_CLASS = """import { formatar } from "./fmt";
import { outro } from "./outro";

const TAXA = 0.1;
const LIMITE = TAXA * 100;

interface Item {
  preco: number;
}

enum Modo { Normal, Rapido }

function arredondar(v: number): number {
  return Math.round(v);
}

export class Carrinho {
  private itens: Item[] = [];
  private modo: Modo;
  private nada = 0;

  constructor(modo: Modo) {
    this.modo = modo;
  }

  adicionar(item: Item): void {
    this.itens.push(item);
  }

  total(): string {
    const soma = this.itens.reduce((a, i) => a + arredondar(i.preco * TAXA), 0);
    if (this.modo === Modo.Rapido) this.adicionar({ preco: LIMITE });
    return formatar(soma);
  }

  ignorado(): number { return outro(); }
}
""" + PADDING


def _lines(rows):
    return tuple(rows)


def test_typescript_method_brings_class_shell_fields_constructor_siblings_and_file_dependencies(tmp_path):
    pytest.importorskip("tree_sitter_typescript")
    rows, relevant, widest = typescript_excerpt_variants(TS_CLASS, "src/carrinho.ts", "Carrinho.total", tmp_path,
                                                         relevant=True)
    # C4: class shell is its header line only; the constructor keeps its signature and the read-field write.
    assert _lines(rows) == (17, 30, 31, 32, 33, 34)
    expected = (1, 4, 5, 7, 8, 9, 11, 13, 14, 15, 17, 18, 19, 22, 23, 26, 27, 28, 30, 31, 32, 33, 34)
    assert _lines(relevant) == expected
    assert set(widest) == set(expected) | {2}


def test_typescript_unknown_method_or_class_is_not_reduced(tmp_path):
    pytest.importorskip("tree_sitter_typescript")
    for symbol in ("Carrinho.inexistente", "Outro.total", "Carrinho.total.extra"):
        assert typescript_excerpt_variants(TS_CLASS, "a.ts", symbol, tmp_path, relevant=True) == ({}, {}, {})


def test_typescript_function_brings_helpers_consts_and_types(tmp_path):
    pytest.importorskip("tree_sitter_typescript")
    source = """import { a } from "x";
type Opcao = { n: number };
const BASE = 2;
const dobrar = (n: number) => n * BASE;
function nao() {}
export function calcular(o: Opcao): number {
  return [o].map((item) => dobrar(item.n))[0] + a;
}
""" + PADDING
    rows, relevant, _ = typescript_excerpt_variants(source, "a.ts", "calcular", tmp_path, relevant=True)
    assert _lines(rows) == (6, 7, 8)
    assert _lines(relevant) == (1, 2, 3, 4, 6, 7, 8)


RUST_SOURCE = """use std::cmp::Ordering;
use std::collections::BinaryHeap;
use std::fmt;

const MAX: usize = 10;

#[derive(Debug, PartialEq, Eq)]
pub struct Evento {
    pub prioridade: u32,
}

impl Ord for Evento {
    fn cmp(&self, outro: &Self) -> Ordering {
        self.prioridade.cmp(&outro.prioridade)
    }
}

impl PartialOrd for Evento {
    fn partial_cmp(&self, outro: &Self) -> Option<Ordering> {
        Some(self.cmp(outro))
    }
}

pub struct Agenda {
    fila: BinaryHeap<Evento>,
}

fn validar(n: usize) -> bool {
    n <= MAX
}

impl Agenda {
    pub fn novo() -> Self {
        Agenda { fila: BinaryHeap::new() }
    }

    fn tamanho(&self) -> usize {
        self.fila.len()
    }

    pub fn proximo(&mut self) -> Option<Evento> {
        if !validar(self.tamanho()) {
            return None;
        }
        self.fila.pop()
    }

    fn sobra(&self) {}
}

impl fmt::Display for Agenda {
    fn fmt(&self, f: &mut fmt::Formatter) -> fmt::Result {
        write!(f, "agenda")
    }
}
""" + PADDING


def test_rust_method_brings_impl_shell_types_order_impls_uses_consts_and_helpers(tmp_path):
    pytest.importorskip("tree_sitter_rust")
    rows = rust_excerpt(RUST_SOURCE, "Agenda.proximo", tmp_path)
    # C4: impl shells keep the `impl ... {` line, order impls only cmp/partial_cmp, the owner struct only
    # the fields read, and the constructor only its signature and the read-field initializer.
    expected = (1, 2, 5, 7, 8, 9, 10, *range(12, 16), *range(18, 22), 24, 25, 28, 29, 30,
                32, 33, 34, 37, 38, 39, *range(41, 47))
    assert _lines(rows) == expected


def test_rust_trait_method_keeps_its_trait_impl_shell(tmp_path):
    pytest.importorskip("tree_sitter_rust")
    rows = set(rust_excerpt(RUST_SOURCE, "Evento.cmp", tmp_path))
    assert {1, 7, 8, 9, 12, 13, 14, 15} <= rows and not rows & {10, 16}
    assert not rows & {24, 32, 41}


def test_rust_free_function_brings_consts(tmp_path):
    pytest.importorskip("tree_sitter_rust")
    assert _lines(rust_excerpt(RUST_SOURCE, "validar", tmp_path)) == (5, 28, 29, 30)


@pytest.mark.parametrize(("source", "symbol"), [
    ("struct A;\nimpl A { fn f(&self) {} }\n", "A.f"),
    ("struct A;\nimpl A {\n    fn f(&self) { g() }\n}\nfn g() {} fn h() {}\n", "A.f"),
    ("struct A;\nimpl A {\n    fn f(&self) {}\n}\nimpl A {\n    fn f(&self) {}\n}\n", "A.f"),
    ("struct A;\nimpl A {\n    fn f(&self) {}\n}\n", "B.f"),
])
def test_rust_unproven_method_or_dependency_is_not_reduced(tmp_path, source, symbol):
    pytest.importorskip("tree_sitter_rust")
    assert rust_excerpt(source, symbol, tmp_path) == {}


GO_SOURCE = """package estoque

import (
	"errors"
	"fmt"
)

const limitePadrao = 10

var ErrSemSaldo = errors.New("sem saldo")

type Quantidade int

type Item struct {
	Nome string
	Qtd  Quantidade
}

type Estoque struct {
	itens  map[string]*Item
	limite int
}

func NovoEstoque() *Estoque {
	return &Estoque{itens: map[string]*Item{}, limite: limitePadrao}
}

func validar(n int) bool { return n > 0 }

func registrar(msg string) { fmt.Println(msg) }

func naoUsada() {}

func (e *Estoque) disponivel(nome string) Quantidade {
	return e.itens[nome].Qtd
}

func (e *Estoque) Reservar(nome string, n int) error {
	if !validar(n) || int(e.disponivel(nome)) < n {
		registrar("falha")
		return ErrSemSaldo
	}
	e.itens[nome].Qtd -= Quantidade(n)
	return nil
}
""" + PADDING


def test_go_method_brings_constructor_siblings_helpers_field_types_and_package_values(tmp_path):
    pytest.importorskip("tree_sitter_go")
    core, expanded = go_excerpt_variants(GO_SOURCE, "Estoque.Reservar", tmp_path)
    # C4: the owner struct keeps its header and the fields read (`limite` is not); the constructor keeps
    # its signature and the literal that initializes them.
    assert _lines(core) == (19, 20, *range(38, 46))
    assert _lines(expanded) == (4, 5, 8, 10, 12, *range(14, 18), 19, 20, 24, 25, 28, 30,
                                34, 35, 36, *range(38, 46))


def test_go_function_brings_every_helper_and_imports_together(tmp_path):
    pytest.importorskip("tree_sitter_go")
    source = ('package p\nimport "strings"\nconst sep = ","\n'
              'func a(s string) string { return strings.ToUpper(s) }\n'
              'func b(s string) string { return s + sep }\n'
              'func T(s string) string { return a(s) + func() string { return b(s) }() + strings.TrimSpace(s) }\n')
    core, expanded = go_excerpt_variants(source, "T", tmp_path)
    assert _lines(core) == (6,)
    assert _lines(expanded) == (2, 3, 4, 5, 6)


def test_go_unisolated_dependency_is_not_reduced(tmp_path):
    pytest.importorskip("tree_sitter_go")
    source = "package p\nfunc helper() {}; func outro() {}\nfunc T() { helper() }\n"
    core, expanded = go_excerpt_variants(source, "T", tmp_path)
    # The target is proven but its closure is not, so the router falls back to the whole file.
    assert _lines(core) == (3,) and expanded == {}


def _text(rows):
    return "\n".join(rows.values())


GO_OTHER_TYPES = """package p

type Pedido struct {
	itens []int
}

func (p *Pedido) Total() int {
	return len(p.itens)
}

func (p *Pedido) Sobra() int { return 0 }

type Estoque struct {
	livre int
}

func (e *Estoque) Reservar(n int) bool {
	return e.livre >= n
}

type Loja struct {
	estoque *Estoque
}

func (l *Loja) Vender(n int) bool {
	return l.estoque.Reservar(n)
}

func Resumo(p *Pedido) int {
	return p.Total()
}
""" + PADDING


def test_go_function_brings_methods_of_the_local_type_it_calls_on_a_typed_parameter(tmp_path):
    pytest.importorskip("tree_sitter_go")
    _, expanded = go_excerpt_variants(GO_OTHER_TYPES, "Resumo", tmp_path)
    text = _text(expanded)
    assert "type Pedido struct" in text and "func (p *Pedido) Total() int" in text
    assert "Sobra" not in text and "Reservar" not in text


def test_go_method_brings_methods_called_on_a_typed_field_of_another_local_type(tmp_path):
    pytest.importorskip("tree_sitter_go")
    _, expanded = go_excerpt_variants(GO_OTHER_TYPES, "Loja.Vender", tmp_path)
    text = _text(expanded)
    assert "func (e *Estoque) Reservar(n int) bool" in text and "type Estoque struct" in text
    assert "Total" not in text


def _go_homonyms(count):
    types = "".join(f"type T{n} struct{{}}\nfunc (t T{n}) Total() int {{ return {n} }}\n" for n in range(count))
    return f"package p\n{types}func Usar(x interface{{ Total() int }}) int {{\n\ty := x\n\treturn y.Total()\n}}\n"


def test_go_untyped_receiver_brings_every_local_homonym_or_falls_back(tmp_path):
    pytest.importorskip("tree_sitter_go")
    _, expanded = go_excerpt_variants(_go_homonyms(3) + PADDING, "Usar", tmp_path)
    assert all(f"func (t T{n}) Total() int" in _text(expanded) for n in range(3))
    core, expanded = go_excerpt_variants(_go_homonyms(4) + PADDING, "Usar", tmp_path)
    assert core and expanded == {}


RUST_OTHER_TYPES = """pub struct Pedido {
    itens: Vec<u32>,
}

impl Pedido {
    pub fn total(&self) -> u32 {
        self.itens.iter().sum()
    }

    pub fn taxa() -> u32 {
        5
    }

    fn sobra(&self) {}
}

pub struct Agenda {
    livre: u32,
}

impl Agenda {
    pub fn proximo(&self) -> u32 {
        self.livre
    }
}

pub struct Painel {
    agenda: Agenda,
}

impl Painel {
    pub fn mostrar(&self) -> u32 {
        self.agenda.proximo()
    }
}

fn resumo(p: &Pedido) -> u32 {
    p.total() + Pedido::taxa()
}
""" + PADDING


def test_rust_function_brings_impl_methods_of_the_local_type_it_calls(tmp_path):
    pytest.importorskip("tree_sitter_rust")
    text = _text(rust_excerpt(RUST_OTHER_TYPES, "resumo", tmp_path))
    assert "pub struct Pedido {" in text and "impl Pedido {" in text
    assert "pub fn total(&self) -> u32 {" in text and "pub fn taxa() -> u32 {" in text
    assert "sobra" not in text and "proximo" not in text


def test_rust_method_brings_methods_called_on_a_typed_field_of_another_local_type(tmp_path):
    pytest.importorskip("tree_sitter_rust")
    text = _text(rust_excerpt(RUST_OTHER_TYPES, "Painel.mostrar", tmp_path))
    assert "impl Agenda {" in text and "pub fn proximo(&self) -> u32 {" in text and "pub struct Agenda {" in text
    assert "total" not in text


def _rust_homonyms(count):
    types = "".join(f"struct T{n};\nimpl T{n} {{\n    fn total(&self) -> u32 {{\n        {n}\n    }}\n}}\n"
                    for n in range(count))
    return types + "fn usar() -> u32 {\n    let x = criar();\n    x.total()\n}\n" + PADDING


def test_rust_untyped_receiver_brings_every_local_homonym_or_falls_back(tmp_path):
    pytest.importorskip("tree_sitter_rust")
    text = _text(rust_excerpt(_rust_homonyms(3), "usar", tmp_path))
    assert all(f"impl T{n} {{" in text for n in range(3)) and text.count("fn total") == 3
    assert rust_excerpt(_rust_homonyms(4), "usar", tmp_path) == {}


RUST_MACROS = """macro_rules! guarda {
    ($v:expr) => { assert!($v > 0) };
}
macro_rules! sobra {
    () => {};
}
pub fn validar(v: i32) -> i32 {
    guarda!(v);
    v
}
""" + PADDING


def test_rust_function_brings_the_local_macro_it_calls_and_nothing_else(tmp_path):
    pytest.importorskip("tree_sitter_rust")
    rows = rust_excerpt(RUST_MACROS, "validar", tmp_path)
    assert _lines(rows) == (1, 2, 3, 7, 8, 9, 10)
