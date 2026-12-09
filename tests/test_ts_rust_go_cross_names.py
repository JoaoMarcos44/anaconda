"""Recortes TS/Rust/Go informam os nomes que o fechamento não resolve no próprio arquivo."""

import pytest

from anaconda_harness import processes, typescript_context
from anaconda_harness.typescript_context import dependency_batch, dependency_rows, target_with_unresolved

TS = """import { formatar as fmt } from "./fmt";
import { Moeda, Pedido } from "../tipos";
import * as regras from "./regras";
import { naoUsado } from "./outro";

const TAXA = 0.1;

interface Item {
  preco: Moeda;
}

export interface Resumo {
  itens: Item[];
  total: Moeda;
}

export class Caixa {
  private itens: Item[] = [];

  fechar(pedido: Pedido): string {
    const parcial = this.itens.reduce((a, i) => a + i.preco * TAXA, 0);
    const final = regras.descontar(parcial);
    return fmt(Math.round(final));
  }
}
"""


def _names(unresolved):
    return {tuple(entry) for entry in unresolved}


def test_typescript_method_reports_imported_names_with_original_name_and_origin(tmp_path):
    pytest.importorskip("tree_sitter_typescript")
    rows, unresolved = target_with_unresolved("src/caixa.ts", TS, "Caixa.fechar", repo=tmp_path)
    assert {17, 18, 20, 21, 22, 23, 24} <= set(rows)  # C4: no class closing brace
    assert _names(unresolved) == {
        ("formatar", "chamada", "./fmt"),
        ("Pedido", "tipo", "../tipos"),
        ("Moeda", "tipo", "../tipos"),
        ("descontar", "chamada", "./regras"),
    }


def test_typescript_type_target_brings_same_file_types_and_reports_imports(tmp_path):
    pytest.importorskip("tree_sitter_typescript")
    rows, unresolved = target_with_unresolved("src/caixa.ts", TS, "Resumo", repo=tmp_path)
    assert {8, 9, 10, 12, 13, 14, 15} <= set(rows)
    assert not {17, 20} & set(rows)
    assert _names(unresolved) == {("Moeda", "tipo", "../tipos")}
    assert set(dependency_rows("src/caixa.ts", TS, "TAXA", repo=tmp_path)) == {6}


GO = """package caixa

import (
\t"fmt"
\t"exemplo.com/app/util"
)

type Item struct {
\tPreco Moeda
}

type Caixa struct {
\tItens []Item
}

func Fechar(c Caixa, limite int) string {
\tfiltro := func(i Item) bool { return i.Preco > 0 }
\tcfg := Config{Limite: limite}
\ttotal := NovoTotal(cfg)
\tfor _, item := range c.Itens {
\t\tif filtro(item) {
\t\t\ttotal += len(c.Itens)
\t\t}
\t}
\tfmt.Println(total)
\treturn util.Formatar(total)
}
"""


def test_go_function_reports_same_package_names_and_package_selectors(tmp_path):
    pytest.importorskip("tree_sitter_go")
    rows, unresolved = target_with_unresolved("caixa/caixa.go", GO, "Fechar", repo=tmp_path)
    assert {16, 27} <= set(rows)
    assert _names(unresolved) == {
        ("Config", "tipo", ""),
        ("NovoTotal", "chamada", ""),
        ("Formatar", "chamada", "exemplo.com/app/util"),
        ("Moeda", "tipo", ""),
    }


def test_go_type_target_brings_field_types_from_the_same_file(tmp_path):
    pytest.importorskip("tree_sitter_go")
    rows, unresolved = target_with_unresolved("caixa/caixa.go", GO, "Caixa", repo=tmp_path)
    assert set(rows) == {8, 9, 10, 12, 13, 14}
    assert _names(unresolved) == {("Moeda", "tipo", "")}


RUST = """use std::collections::HashMap;
use crate::modelo::{Endereco, Cliente as Pessoa};
use crate::util;

pub struct Tarefa {
    pub prazo: u32,
    pub destino: Endereco,
}

impl Tarefa {
    pub fn atrasada(&self, agora: u32) -> bool {
        let ajuste = |v: u32| v + 1;
        let mut vistos: HashMap<u32, u32> = HashMap::new();
        vistos.insert(agora, ajuste(agora));
        let dono: Option<Pessoa> = None;
        util::registrar(&self.destino);
        super::auditoria::marcar(agora);
        self.prazo + LIMITE < agora && validar(agora)
    }
}

impl PartialOrd for Tarefa {
    fn partial_cmp(&self, outro: &Self) -> Option<std::cmp::Ordering> {
        self.prazo.partial_cmp(&outro.prazo)
    }
}

fn solto() -> u32 {
    7
}
"""


def test_rust_method_reports_use_origins_calls_paths_and_consts_without_locals(tmp_path):
    pytest.importorskip("tree_sitter_rust")
    rows, unresolved = target_with_unresolved("src/tarefa.rs", RUST, "Tarefa.atrasada", repo=tmp_path)
    assert {10, 11, 19} <= set(rows)  # C4: impl shell without its closing brace
    assert _names(unresolved) == {
        ("Endereco", "tipo", "crate::modelo::Endereco"),
        ("Cliente", "tipo", "crate::modelo::Cliente"),
        ("registrar", "chamada", "crate::util"),
        ("marcar", "chamada", "super::auditoria"),
        ("LIMITE", "constante", ""),
        ("validar", "chamada", ""),
    }


def test_rust_type_target_brings_impls_and_order_impls_but_not_unrelated_items(tmp_path):
    pytest.importorskip("tree_sitter_rust")
    rows = dependency_rows("src/tarefa.rs", RUST, "Tarefa", repo=tmp_path)
    assert {2, 5, 6, 7, 8, 10, 20, 22, 23, 24, 25, 26} <= set(rows)
    assert not {28, 29, 30} & set(rows)


def test_unknown_or_ambiguous_targets_report_nothing(tmp_path):
    pytest.importorskip("tree_sitter_go")
    assert target_with_unresolved("caixa/caixa.go", GO, "Inexistente", repo=tmp_path) == ({}, ())
    assert dependency_rows("caixa/caixa.go", GO, "Inexistente", repo=tmp_path) == {}


def test_batch_runs_every_entry_in_one_process_with_single_mode_results(tmp_path, monkeypatch):
    pytest.importorskip("tree_sitter_go")
    pytest.importorskip("tree_sitter_typescript")
    calls = []
    original = processes.capture

    def counted(*args, **kwargs):
        calls.append(args[0])
        return original(*args, **kwargs)

    monkeypatch.setattr(processes, "capture", counted)
    results = dependency_batch([("src/caixa.ts", TS, "Resumo"), ("caixa/caixa.go", GO, "Caixa"),
                                ("caixa/caixa.go", GO, "Inexistente")], repo=tmp_path)
    assert len(calls) == 1
    monkeypatch.setattr(processes, "capture", original)
    assert results == [target_with_unresolved("src/caixa.ts", TS, "Resumo", repo=tmp_path),
                       target_with_unresolved("caixa/caixa.go", GO, "Caixa", repo=tmp_path), ({}, ())]


def test_missing_parser_reports_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(typescript_context, "_parser_path", lambda *_: None)
    assert target_with_unresolved("caixa/caixa.go", GO, "Caixa", repo=tmp_path) == ({}, ())
    assert dependency_batch([("caixa/caixa.go", GO, "Caixa")], repo=tmp_path) == [({}, ())]
