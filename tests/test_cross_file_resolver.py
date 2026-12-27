"""Resolve names missing from the cited file to (file, name) using only the authorized inventory."""
from anaconda_harness import cross_file
from anaconda_harness.cross_file import Unresolved


def _resolve(path, source, names, entries, scope="."):
    found, omitted = cross_file.resolve(path, [Unresolved(*name) for name in names], set(entries), scope)
    return ([(item.name, item.options) for item in found],
            {item.name: item.reason for item in omitted})


def test_python_relative_import_points_to_the_module_and_original_name():
    entries = {"loja/servico.py", "loja/modelo.py", "util.py", "loja/__init__.py"}
    found, omitted = _resolve("loja/servico.py", "", [("Pedido", "tipo", ".modelo"), ("util", "chamada", "..")],
                              entries)
    assert found == [("Pedido", (("loja/modelo.py", "Pedido"),))] and omitted == {"util": cross_file.OUTSIDE}


def test_python_package_module_and_attribute_call_through_import():
    entries = {"loja/servico.py", "loja/calculo/__init__.py", "loja/regras.py"}
    found, _ = _resolve("loja/servico.py", "",
                        [("total", "chamada", "loja.calculo"), ("regras.TAXA", "constante", ".")], entries)
    assert ("total", (("loja/calculo/__init__.py", "total"),)) in found
    assert ("regras.TAXA", (("loja/regras.py", "TAXA"),)) in found


def test_python_member_of_imported_class_keeps_the_qualified_target():
    source = "from .repo import Repositorio\n"
    entries = {"app/servico.py", "app/repo.py"}
    found, _ = _resolve("app/servico.py", source, [("Repositorio.salvar", "membro", ".repo")], entries)
    assert found == [("Repositorio.salvar", (("app/repo.py", "Repositorio.salvar"),))]


def test_python_external_and_unimported_names_are_omitted_with_reason():
    source = "from decimal import Decimal\n"
    found, omitted = _resolve("a.py", source, [("Decimal", "tipo", "decimal"), ("solto", "chamada", "")], {"a.py"})
    assert not found
    assert omitted["Decimal"] == cross_file.OUTSIDE and omitted["solto"] == cross_file.NOT_IMPORTED


def test_typescript_relative_import_tries_extensions_and_index():
    entries = {"src/app/main.ts", "src/app/util.ts", "src/tipos/index.ts"}
    found, _ = _resolve("src/app/main.ts", "", [("calcular", "chamada", "./util"), ("Item", "tipo", "../tipos")],
                        entries)
    assert found == [("Item", (("src/tipos/index.ts", "Item"),)), ("calcular", (("src/app/util.ts", "calcular"),))]


def test_typescript_ambiguous_package_and_escaping_imports_are_omitted():
    source = ("import { a } from './dup';\nimport { b } from 'lodash';\n"
              "import { c } from '../../../fora';\n")
    entries = {"src/main.ts", "src/dup.ts", "src/dup/index.ts"}
    found, omitted = _resolve("src/main.ts", source, [("a", "chamada", "./dup"), ("b", "chamada", "lodash"),
                                                      ("c", "chamada", "../../../fora")], entries)
    assert not found
    assert omitted == {"a": cross_file.AMBIGUOUS, "b": cross_file.EXTERNAL, "c": cross_file.OUTSIDE}


def test_rust_crate_super_and_mod_paths():
    entries = {"core/src/lib.rs", "core/src/servico.rs", "core/src/modelo.rs", "core/src/fila/mod.rs",
               "core/src/fila/item.rs"}
    found, omitted = _resolve("core/src/fila/item.rs", "", [
        ("Pedido", "tipo", "crate::modelo::Pedido"), ("Fila", "tipo", "super::Fila"),
        ("Duplo", "tipo", "std::collections::Duplo")], entries)
    assert ("Pedido", (("core/src/modelo.rs", "Pedido"),)) in found
    assert ("Fila", (("core/src/fila/mod.rs", "Fila"),)) in found
    assert omitted == {"Duplo": cross_file.EXTERNAL}


def test_go_unqualified_name_searches_same_directory_without_tests():
    entries = {"estoque/estoque.go", "estoque/tipos.go", "estoque/tipos_test.go", "outro/tipos.go"}
    found, omitted = _resolve("estoque/estoque.go", "", [("Item", "tipo", ""), ("fmt.Sprintf", "chamada", "fmt")],
                              entries)
    assert found == [("Item", (("estoque/tipos.go", "Item"),))]
    assert omitted == {"fmt.Sprintf": cross_file.EXTERNAL}


def test_java_explicit_wildcard_same_package_and_member():
    entries = {"src/br/loja/Servico.java", "src/br/loja/Repo.java", "src/br/modelo/Pedido.java",
               "src/br/util/Taxas.java"}
    found, omitted = _resolve("src/br/loja/Servico.java", "", [
        ("Pedido", "tipo", "br.modelo.Pedido"), ("Taxas", "tipo", "br.util.*"),
        ("Repo.salvar", "membro", ""), ("List", "tipo", "java.util.List")], entries)
    assert found == [("Pedido", (("src/br/modelo/Pedido.java", "Pedido"),)),
                     ("Taxas", (("src/br/util/Taxas.java", "Taxas"),)),
                     ("Repo.salvar", (("src/br/loja/Repo.java", "Repo.salvar"),))]
    assert omitted == {"List": cross_file.OUTSIDE}


def test_types_and_constants_come_before_calls_and_members():
    source = "from .a import f\nfrom .b import T\nfrom .c import K\n"
    entries = {"p/x.py", "p/a.py", "p/b.py", "p/c.py"}
    found, _ = _resolve("p/x.py", source, [("f", "chamada", ".a"), ("T", "tipo", ".b"), ("K", "constante", ".c")],
                        entries)
    assert [name for name, _ in found] == ["T", "K", "f"]


def test_unknown_language_or_unsafe_cited_path_resolves_nothing():
    assert _resolve("a.txt", "", [("x", "tipo", "")], {"a.txt"}) == ([], {"x": cross_file.UNSUPPORTED})
    assert _resolve("../a.py", "from .b import x\n", [("x", "tipo", ".b")], {"b.py"})[0] == []


def test_java_same_name_keeps_import_precedence_stages():
    entries = {"src/br/loja/Servico.java", "src/br/loja/Item.java", "src/br/outro/Item.java"}
    found, _ = cross_file.resolve("src/br/loja/Servico.java", [
        Unresolved("Item", "tipo", "br.outro.*"), Unresolved("Item", "tipo", "")], entries, ".")
    (item,) = found
    assert item.options == (("src/br/loja/Item.java", "Item"), ("src/br/outro/Item.java", "Item"))
    assert item.stages == (1, 2)


def test_relative_import_from_parent_does_not_probe_another_source_root():
    entries = {"loja/api/pedido.py", "loja/taxa.py", "src/loja/taxa.py"}
    found, omitted = _resolve("loja/api/pedido.py", "", [("taxa.TAXA", "constante", "..")], entries)
    assert found == [("taxa.TAXA", (("loja/taxa.py", "TAXA"),))]
    assert not omitted


def test_python_module_index_is_shared_by_names_but_not_by_inventories(monkeypatch):
    from anaconda_harness import dependency_paths

    aliases = dependency_paths._aliases
    scanned = []

    def track(module, scope):
        scanned.append(module)
        return aliases(module, scope)

    monkeypatch.setattr(dependency_paths, "_aliases", track)
    names = [("TAXA", "constante", ".taxa"), ("calcular", "chamada", "loja.taxa")]
    entries = {"loja/pedido.py", "src/loja/taxa.py"}
    found, omitted = _resolve("loja/pedido.py", "", names, entries)
    assert len(scanned) == len(entries)
    assert found == [("calcular", (("src/loja/taxa.py", "calcular"),))]
    assert omitted == {"TAXA": cross_file.OUTSIDE}
    scanned.clear()
    found, omitted = _resolve("loja/pedido.py", "", names, {"loja/pedido.py", "loja/taxa.py"})
    assert sorted(scanned) == ["loja.pedido", "loja.taxa"]
    assert not omitted
    assert found == [("TAXA", (("loja/taxa.py", "TAXA"),)), ("calcular", (("loja/taxa.py", "calcular"),))]


def test_question_index_tracks_path_changes_scope_and_ambiguity():
    path = "loja/app.py"
    entries = {path, "loja/preco.py"}
    request = [Unresolved("calcular", "chamada", "preco")]

    def matches(scope):
        found, _ = cross_file.resolve(path, request, entries, scope)
        return [item.options for item in found]

    with cross_file.question_cache():
        assert matches("loja") == [(("loja/preco.py", "calcular"),)]
        assert matches(".") == []
        entries.remove("loja/preco.py")
        entries.add("loja/outro.py")
        assert matches("loja") == []
        entries.add("loja/preco/__init__.py")
        assert matches("loja") == [(("loja/preco/__init__.py", "calcular"),)]
        entries.add("loja/preco.py")
        assert matches("loja") == []


def test_alias_index_is_lazy_and_released_even_in_a_copied_context(monkeypatch):
    from contextvars import copy_context
    from anaconda_harness import dependency_paths

    visits = []
    aliases = dependency_paths._aliases

    def count(module, scope):
        visits.append(module)
        return aliases(module, scope)

    monkeypatch.setattr(dependency_paths, "_aliases", count)
    entries = {"loja/app.py", "loja/fatura.py", "loja/preco.py"}

    def resolve_price(path):
        found, _ = _resolve(path, "", [("total", "chamada", ".preco")], entries)
        assert found == [("total", (("loja/preco.py", "total"),))]

    with cross_file.question_cache():
        saved = copy_context()
        _resolve("loja/app.py", "", [("local", "chamada", "")], entries)
        assert visits == []
        resolve_price("loja/app.py")
        resolve_price("loja/fatura.py")
        assert len(visits) == len(entries)
    saved.run(resolve_price, "loja/app.py")
    saved.run(resolve_price, "loja/app.py")
    assert len(visits) == 3 * len(entries)
