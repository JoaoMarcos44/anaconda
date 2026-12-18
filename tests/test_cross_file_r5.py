"""Cross-file closure: Rust without crate root, imported constants, value producers, detached Go methods."""
import shutil

import pytest

from anaconda_harness import conversation, cross_file, typescript_context
from anaconda_harness.conversation import Revision
from anaconda_harness.cross_file import Unresolved
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.policy import ScopePolicy
from anaconda_harness.typescript_context import go_excerpt_variants


def _resolve(path, names, entries):
    found, omitted = cross_file.resolve(path, [Unresolved(*name) for name in names], set(entries), ".")
    return ([(item.name, item.options) for item in found], {item.name: item.reason for item in omitted})


def _revision(tmp_path, files):
    repo = tmp_path / "repo"
    commit = fixture_repository(repo, files, "r5")
    return Revision(repo, repo, commit, ".", tmp_path / "profile", ScopePolicy())


def _index(revision):
    return conversation.inventory(revision.location, ".", permits=revision.policy.includes)


def _parsed(tmp_path, files, grammar):
    revision = _revision(tmp_path, files)
    if not typescript_context._parser_path(revision.root, grammar):
        pytest.skip("Parser tree-sitter indisponível")
    return revision


def _collect(revision, path, name, question=""):
    source = (revision.root / path).read_text(encoding="utf-8")
    unresolved = cross_file.unresolved_names(path, source, name, revision.root) or ()
    return cross_file.collect(_index(revision), path, source, unresolved, revision.root, name=name, question=question)


def _rows(dependencies):
    return {item.path: dict(item.rows) for item in dependencies}


# Class 3 covers Rust without a crate root.

def test_rust_crate_path_without_root_maps_to_the_unique_module_file():
    found, omitted = _resolve("src/retry.rs", [("LIMITE", "constante", "crate::cfg::LIMITE")],
                              {"src/retry.rs", "src/cfg.rs"})
    assert found == [("LIMITE", (("src/cfg.rs", "LIMITE"),))] and not omitted


def test_rust_crate_path_without_root_searches_ancestor_directories():
    found, _ = _resolve("a/src/net/retry.rs", [("LIMITE", "constante", "crate::cfg::LIMITE")],
                        {"a/src/net/retry.rs", "a/src/cfg/mod.rs"})
    assert found == [("LIMITE", (("a/src/cfg/mod.rs", "LIMITE"),))]


@pytest.mark.parametrize("entries", [
    {"src/retry.rs", "src/cfg.rs", "src/cfg/mod.rs"},
    {"src/net/retry.rs", "src/net/cfg.rs", "src/cfg.rs"},
])
def test_rust_crate_path_without_root_is_ambiguous_when_not_unique(entries):
    cited = next(path for path in entries if path.endswith("retry.rs"))
    found, omitted = _resolve(cited, [("LIMITE", "constante", "crate::cfg::LIMITE")], entries)
    assert not found and omitted == {"LIMITE": cross_file.AMBIGUOUS}


def test_rust_super_and_self_without_root_follow_the_directory():
    entries = {"src/net/retry.rs", "src/net/cfg.rs", "src/net/retry/tempo.rs"}
    found, _ = _resolve("src/net/retry.rs", [("A", "constante", "super::cfg::A"),
                                             ("B", "constante", "self::tempo::B")], entries)
    assert ("A", (("src/net/cfg.rs", "A"),)) in found and ("B", (("src/net/retry/tempo.rs", "B"),)) in found


def test_rust_root_still_wins_when_present():
    found, _ = _resolve("src/net/retry.rs", [("LIMITE", "constante", "crate::cfg::LIMITE")],
                        {"src/lib.rs", "src/net/retry.rs", "src/cfg.rs", "cfg.rs"})
    assert found == [("LIMITE", (("src/cfg.rs", "LIMITE"),))]


def test_rust_real_closure_without_crate_root_brings_the_constant(tmp_path):
    files = {"src/cfg.rs": "pub const LIMITE: u16 = 300;\n\npub fn nada() {}\n",
             "src/retry.rs": "use crate::cfg::LIMITE;\n\npub struct R {\n    n: u8,\n}\n\n"
                             "pub fn tentar(r: &mut R) -> bool {\n    (r.n as u16) < LIMITE\n}\n"}
    revision = _parsed(tmp_path, files, "tree_sitter_rust")
    dependencies, omitted = _collect(revision, "src/retry.rs", "tentar")
    assert _rows(dependencies) == {"src/cfg.rs": {1: "pub const LIMITE: u16 = 300;"}}
    assert not omitted


# Class 4 covers a constant imported but unused by the target.

TS_CONSTS = ("export const ESCALA = 10_000;\nexport const TAXA = 7;\nexport const UNUSADA_FN = () => 1;\n"
             "export function ajuda(v: number): number {\n  return v + 1;\n}\nexport enum Modo { A, B }\n")
TS_TARGET = ('import { ESCALA, TAXA, ajuda, Modo } from "./consts";\n\n'
             "export function aplicar(v: number): number {\n  return v * TAXA / 1000;\n}\n\n"
             "export function aplicarCerto(v: number): number {\n  return ajuda(v * TAXA / ESCALA);\n}\n")


def test_typescript_imported_constant_unused_by_target_comes_as_one_line(tmp_path):
    revision = _parsed(tmp_path, {"src/consts.ts": TS_CONSTS, "src/aplicar.ts": TS_TARGET}, "tree_sitter_typescript")
    dependencies, omitted = _collect(revision, "src/aplicar.ts", "aplicar",
                                     "aplicar deveria dividir por ESCALA ou usar Modo?")
    rows = _rows(dependencies)["src/consts.ts"]
    assert rows == {1: "export const ESCALA = 10_000;", 2: "export const TAXA = 7;",
                    7: "export enum Modo { A, B }"}
    names = dict(dependencies[0].names)
    assert names["TAXA"] == "constante" and names["ESCALA"] == cross_file.IMPORTED_CONSTANT
    assert {item.name for item in omitted} <= {"TAXA"}  # helpers and unused functions are never listed


def test_imported_constant_used_by_a_sibling_function_is_reachable(tmp_path):
    revision = _parsed(tmp_path, {"src/consts.ts": TS_CONSTS, "src/aplicar.ts": TS_TARGET}, "tree_sitter_typescript")
    dependencies, _ = _collect(revision, "src/aplicar.ts", "aplicar", "aplicar arredonda errado")
    rows = _rows(dependencies)["src/consts.ts"]
    assert 1 in rows  # The sibling aplicarCerto in the same file uses ESCALA.
    assert 7 not in rows  # Modo is imported but never referenced in this file.


def test_python_imported_constant_unused_by_target(tmp_path):
    files = {"loja/consts.py": "ESCALA = 10_000\nTAXA = 7\n\ndef ajuda(v):\n    return v + 1\n",
             "loja/__init__.py": "",
             "loja/aplicar.py": "from .consts import ESCALA, TAXA, ajuda\n\n\ndef aplicar(v):\n"
                                "    return v * TAXA / 1000\n"}
    revision = _revision(tmp_path, files)
    dependencies, omitted = _collect(revision, "loja/aplicar.py", "aplicar", "aplicar não usa ESCALA")
    assert _rows(dependencies) == {"loja/consts.py": {1: "ESCALA = 10_000", 2: "TAXA = 7"}}
    assert not omitted
    unrelated, _ = _collect(revision, "loja/aplicar.py", "aplicar", "aplicar arredonda errado")
    assert _rows(unrelated) == {"loja/consts.py": {2: "TAXA = 7"}}  # Exclude constants outside the target's scope.


def test_imported_constants_are_capped():
    names = ", ".join(f"C{i}" for i in range(9))
    source = f"from .consts import {names}\n\ndef alvo():\n    return 1\n"
    extras = cross_file.imported_values("loja/alvo.py", source, ())
    assert [item.name for item in extras] == [f"C{i}" for i in range(cross_file.MAX_IMPORTED_SCAN)]


def test_imported_values_skip_names_the_target_already_uses_and_star_imports():
    source = "from .consts import *\nfrom .outros import A, B\nimport os\n"
    extras = cross_file.imported_values("loja/alvo.py", source, (Unresolved("A", "constante", ".outros"),))
    assert [(item.name, item.origin) for item in extras] == [("B", ".outros")]


def test_rust_and_java_imported_values():
    rust = "use crate::cfg::{LIMITE, ESCALA as E};\nuse std::fmt;\n"
    assert [(i.name, i.origin) for i in cross_file.imported_values("src/a.rs", rust, ())] == [
        ("LIMITE", "crate::cfg::LIMITE"), ("ESCALA", "crate::cfg::ESCALA")]
    java = "package a;\nimport static br.cfg.Consts.ESCALA;\nimport br.cfg.Outro;\n"
    assert [(i.name, i.origin) for i in cross_file.imported_values("src/a/A.java", java, ())] == [
        ("Consts.ESCALA", "br.cfg.Consts")]


# Class 6 checks value provenance.

def test_typescript_annotated_literal_producer_in_another_file(tmp_path):
    files = {
        "src/tipos.ts": "export interface DataSimples {\n  dia: number;\n  mes: number;\n}\n",
        "src/ler.ts": ('import { DataSimples } from "./tipos";\n\nexport function ler(texto: string): DataSimples {\n'
                       "  const m = /(\\d+)\\/(\\d+)/.exec(texto)!;\n  const outro = 1;\n"
                       "  const d: DataSimples = { dia: Number(m[1]), mes: Number(m[2]) };\n  return d;\n}\n"),
        "src/alvo.ts": ('import { DataSimples } from "./tipos";\n\nexport function nomeMes(d: DataSimples): string {\n'
                        '  return ["jan", "fev"][d.mes];\n}\n'),
    }
    revision = _parsed(tmp_path, files, "tree_sitter_typescript")
    dependencies, _ = _collect(revision, "src/alvo.ts", "nomeMes")
    rows = _rows(dependencies)
    assert rows["src/ler.ts"] == {3: "export function ler(texto: string): DataSimples {",
                                  4: "  const m = /(\\d+)\\/(\\d+)/.exec(texto)!;",
                                  6: "  const d: DataSimples = { dia: Number(m[1]), mes: Number(m[2]) };"}
    assert ("DataSimples", cross_file.PRODUCER) in next(i.names for i in dependencies if i.path == "src/ler.ts")


def test_go_constructor_in_another_file_and_receiver_type(tmp_path):
    files = {
        "reg/tipos.go": "package reg\n\ntype Registro struct {\n\titens map[string]int\n}\n",
        "reg/novo.go": "package reg\n\nfunc NovoRegistro() *Registro {\n\tx := 1\n\t_ = x\n"
                       "\treturn &Registro{}\n}\n",
        "reg/add.go": "package reg\n\nfunc (r *Registro) Add(k string) {\n\tr.itens[k]++\n}\n",
    }
    revision = _parsed(tmp_path, files, "tree_sitter_go")
    dependencies, _ = _collect(revision, "reg/add.go", "Registro.Add")
    rows = _rows(dependencies)
    assert rows["reg/novo.go"] == {3: "func NovoRegistro() *Registro {", 6: "\treturn &Registro{}"}
    assert 3 in rows["reg/tipos.go"]


def test_python_producers_bring_argument_definitions_and_headers(tmp_path):
    files = {
        "banco/__init__.py": "",
        "banco/conta.py": "class Conta:\n    def __init__(self, s):\n        self.saldo = s\n",
        "banco/leitor.py": ("from decimal import Decimal\nfrom .conta import Conta\n\n\nclass Leitor:\n"
                            "    def ler(self, texto):\n        valor = Decimal(texto)\n        nada = 0\n"
                            "        return Conta(valor)\n"),
        "banco/outro.py": ("from decimal import Decimal\nfrom .conta import Conta\n\n\ndef ler():\n"
                           "    return Conta(Decimal(1000).scaleb(-2))\n"),
        "banco/igual.py": "from .conta import Conta\n\n\ndef igual(a: Conta, b: Conta):\n    return a.saldo == b.saldo\n",
        "tests/test_conta.py": "from banco.conta import Conta\n\nConta(1)\n",
    }
    revision = _revision(tmp_path, files)
    dependencies, _ = _collect(revision, "banco/igual.py", "igual")
    rows = _rows(dependencies)
    assert rows["banco/leitor.py"] == {5: "class Leitor:", 6: "    def ler(self, texto):",
                                       7: "        valor = Decimal(texto)", 9: "        return Conta(valor)"}
    assert rows["banco/outro.py"] == {5: "def ler():", 6: "    return Conta(Decimal(1000).scaleb(-2))"}
    assert "tests/test_conta.py" not in rows


def test_more_than_two_producers_are_left_out_without_report(tmp_path):
    files = {"m/__init__.py": "", "m/conta.py": "class Conta:\n    pass\n",
             "m/alvo.py": "from .conta import Conta\n\n\ndef usar(c: Conta):\n    return c\n"}
    files.update({f"m/p{i}.py": f"from .conta import Conta\n\n\ndef f{i}():\n    return Conta()\n" for i in range(3)})
    revision = _revision(tmp_path, files)
    dependencies, omitted = _collect(revision, "m/alvo.py", "usar")
    assert not any(path.startswith("m/p") for path in _rows(dependencies))
    assert not any(item.kind == cross_file.PRODUCER for item in omitted)  # unproven producers are never reported


def test_producers_are_not_concluded_from_a_partial_read(tmp_path, monkeypatch):
    files = {"m/__init__.py": "", "m/conta.py": "class Conta:\n    pass\n",
             "m/alvo.py": "from .conta import Conta\n\n\ndef usar(c: Conta):\n    return c\n",
             "m/p0.py": "from .conta import Conta\n\n\ndef f0():\n    return Conta()\n"}
    revision = _revision(tmp_path, files)
    real = cross_file.read_inventory

    def partial(index, paths, **options):
        snapshot = real(index, paths, **options)
        snapshot.files.pop("m/conta.py", None)
        return snapshot

    monkeypatch.setattr(cross_file, "read_inventory", partial)
    assert cross_file.value_producers(_index(revision), "m/alvo.py", files["m/alvo.py"], "usar",
                                      (Unresolved("Conta", "tipo", ".conta"),)).dependencies == ()


def test_same_file_producer_is_returned_apart_for_the_target_block(tmp_path):
    source = ("class Conta:\n    pass\n\n\ndef criar():\n    return Conta()\n\n\n"
              "def usar(c: Conta):\n    return c\n")
    revision = _revision(tmp_path, {"m/alvo.py": source, "m/outro.py": "X = 1\n"})
    found = cross_file.value_producers(_index(revision), "m/alvo.py", source, "usar", ())
    assert found.local_rows == {5: "def criar():", 6: "    return Conta()"} and not found.dependencies


def test_collect_without_name_keeps_old_behaviour(tmp_path):
    files = {"m/__init__.py": "", "m/conta.py": "class Conta:\n    pass\n",
             "m/p.py": "from .conta import Conta\n\n\ndef f():\n    return Conta()\n",
             "m/alvo.py": "from .conta import Conta\n\n\ndef usar(c: Conta):\n    return c\n"}
    revision = _revision(tmp_path, files)
    source = files["m/alvo.py"]
    unresolved = cross_file.unresolved_names("m/alvo.py", source, "usar", revision.root)
    dependencies, _ = cross_file.collect(_index(revision), "m/alvo.py", source, unresolved, revision.root)
    assert [item.path for item in dependencies] == ["m/conta.py"]


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
def test_java_producers_of_a_parameter_type(tmp_path):
    files = {
        "src/b/Conta.java": "package b;\nclass Conta {\n    java.math.BigDecimal saldo;\n"
                            "    Conta(java.math.BigDecimal s) { saldo = s; }\n}\n",
        "src/b/Leitor.java": "package b;\nclass Leitor {\n    Conta ler() {\n"
                             "        return new Conta(new java.math.BigDecimal(\"10.0\"));\n    }\n}\n",
        "src/b/Igual.java": "package b;\nclass Igual {\n    boolean igual(Conta a, Conta b) {\n"
                            "        return a.saldo.equals(b.saldo);\n    }\n}\n",
    }
    revision = _revision(tmp_path, files)
    dependencies, _ = _collect(revision, "src/b/Igual.java", "Igual.igual")
    assert _rows(dependencies)["src/b/Leitor.java"] == {
        2: "class Leitor {", 3: "    Conta ler() {",
        4: "        return new Conta(new java.math.BigDecimal(\"10.0\"));"}


# Go methods can have value or pointer receivers.

@pytest.mark.parametrize("receiver", ["p Pedido", "p *Pedido"])
def test_go_method_with_type_in_another_file_is_proven(tmp_path, receiver):
    pytest.importorskip("tree_sitter_go")
    source = f"package loja\n\nfunc (p0 Outro) X() {{}}\n\nfunc ({receiver}) Total() int {{\n\treturn p.frete\n}}\n"
    rows, expanded = go_excerpt_variants(source, "Pedido.Total", tmp_path)
    assert tuple(rows) == (5, 6, 7) and tuple(expanded) == (5, 6, 7)


@pytest.mark.parametrize("receiver", ["p Pedido", "p *Pedido"])
def test_go_method_of_grouped_type_declaration(tmp_path, receiver):
    pytest.importorskip("tree_sitter_go")
    source = ("package loja\n\ntype (\n\tPedido struct {\n\t\tfrete int\n\t\tnada  int\n\t}\n\tOutro int\n)\n\n"
              f"func ({receiver}) Total() int {{\n\treturn p.frete\n}}\n")
    rows, _ = go_excerpt_variants(source, "Pedido.Total", tmp_path)
    assert tuple(rows) == (3, 4, 5, 11, 12, 13)


def test_go_detached_method_brings_the_type_from_the_package(tmp_path):
    files = {"loja/tipos.go": "package loja\n\ntype Pedido struct {\n\tfrete int\n}\n",
             "loja/total.go": "package loja\n\nfunc (p Pedido) Total() int {\n\treturn p.frete\n}\n"}
    revision = _parsed(tmp_path, files, "tree_sitter_go")
    dependencies, _ = _collect(revision, "loja/total.go", "Pedido.Total")
    assert 3 in _rows(dependencies)["loja/tipos.go"]


def test_external_parameter_types_have_no_producer_search(tmp_path):
    files = {"m/__init__.py": "", "m/p.py": "from decimal import Decimal\n\n\ndef f():\n    return Decimal(1)\n",
             "m/q.py": "from decimal import Decimal\n\nA = Decimal(2)\nB = Decimal(3)\n",
             "m/alvo.py": "from decimal import Decimal\n\n\ndef usar(c: Decimal):\n    return c + 1\n"}
    revision = _revision(tmp_path, files)
    dependencies, omitted = _collect(revision, "m/alvo.py", "usar")
    assert not dependencies and not any(item.kind == cross_file.PRODUCER for item in omitted)


@pytest.mark.parametrize("local", [False, True])
def test_python_dependency_uses_only_the_relative_package(tmp_path, local):
    files = {"loja/pedido.py": "from .taxa import TAXA\n\ndef total(valor):\n    return valor * TAXA\n",
             "src/loja/taxa.py": "TAXA = 99\n"}
    if local:
        files["loja/taxa.py"] = "TAXA = 2\n"
    revision = _revision(tmp_path, files)
    dependencies, omitted = _collect(revision, "loja/pedido.py", "total")
    if local:
        assert _rows(dependencies) == {"loja/taxa.py": {1: "TAXA = 2"}}
        assert not omitted
    else:
        assert not dependencies
        assert [(item.name, item.reason) for item in omitted] == [("TAXA", cross_file.OUTSIDE)]
