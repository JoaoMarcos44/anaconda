"""Keep useful context and imports while omitting empty structural lines."""

import pytest

from anaconda_harness import conversation, cross_file, envelope
from anaconda_harness.conversation import GitScope
from anaconda_harness.cross_file import Candidate, Unresolved
from anaconda_harness.experiment_data import fixture_repository


def _all(source):
    return {number: text for number, text in enumerate(source.replace("\r\n", "\n").split("\n"), 1)}


def _kept(path, source, numbers=None):
    rows = _all(source)
    if numbers is not None:
        rows = {number: rows[number] for number in numbers}
    return tuple(cross_file.lean_rows(path, source, rows))


def test_python_drops_blank_brackets_unused_imports_and_loose_comments():
    source = ("import os\n"
              "import sys\n"
              "# comentário solto\n"
              "\n"
              "# explica o cálculo\n"
              "def total(valores):\n"
              "    resultado = sum([\n"
              "        len(os.sep),\n"
              "    ])\n"
              "\n"
              "    return resultado\n")
    assert _kept("a.py", source, range(1, 12)) == (1, 5, 6, 7, 8, 11)


def test_python_never_drops_lines_inside_multiline_strings():
    source = ('def texto():\n'
              '    """Documento.\n'
              '\n'
              '    }\n'
              '    """\n'
              '    return f"""\n'
              '{1}\n'
              '\n'
              '"""\n')
    assert _kept("a.py", source, range(1, 10)) == tuple(range(1, 10))


def test_python_comment_inside_sent_statement_stays():
    source = "def f(x):\n    # unidade: metros\n    return x\n# depois\n"
    assert _kept("a.py", source, (1, 2, 3, 4)) == (1, 2, 3)


def test_unparsable_python_keeps_rows_untouched():
    source = "def f(:\n\n    )\n"
    assert _kept("a.py", source, (1, 2, 3)) == (1, 2, 3)


def test_java_drops_braces_and_unused_imports_keeps_text_blocks():
    source = ("import java.util.List;\n"
              "import java.util.Map;\n"
              "import java.util.*;\n"
              "class A {\n"
              "    String s = \"\"\"\n"
              "        }\n"
              "\n"
              "        \"\"\";\n"
              "    List<String> f() {\n"
              "        return run(() -> {\n"
              "        });\n"
              "    }\n"
              "}\n")
    assert _kept("A.java", source, range(1, 14)) == (1, 3, 4, 5, 6, 7, 8, 9, 10)


def test_typescript_template_literal_and_import_names():
    source = ("import { a, b as c } from './x';\n"
              "import d from './d';\n"
              "import './efeito';\n"
              "export function f() {\n"
              "  const t = `\n"
              "  ;\n"
              "\n"
              "  `;\n"
              "  return c(t);\n"
              "}\n")
    assert _kept("m.ts", source, range(1, 11)) == (1, 3, 4, 5, 6, 7, 8, 9)


def test_go_import_block_keeps_only_used_packages():
    source = ("package p\n"
              "import (\n"
              "\t\"fmt\"\n"
              "\t\"strings\"\n"
              ")\n"
              "func F() {\n"
              "\tfmt.Println(`\n"
              "}\n"
              "`)\n"
              "}\n")
    assert _kept("p.go", source, range(1, 11)) == (1, 2, 3, 6, 7, 8, 9)


def test_rust_use_and_lifetimes_do_not_confuse_the_lexer():
    source = ("use crate::modelo::Pedido;\n"
              "use std::fmt::{Display, Debug};\n"
              "fn f<'a>(p: &'a Pedido) -> &'a str {\n"
              "    let s = \"\n"
              "}\n"
              "\";\n"
              "    s\n"
              "}\n")
    assert _kept("src/a.rs", source, range(1, 9)) == (1, 3, 4, 5, 6, 7)


def test_only_imports_or_brackets_never_empty_the_block():
    assert _kept("a.py", "import os\n", (1,)) == (1,)


def _scope(tmp_path, files, scope):
    repo = tmp_path / "repo"
    fixture_repository(repo, files, "lean")
    return GitScope(repo, scope, tmp_path / "profile").revision()


def test_target_excerpt_and_lines_by_path_skip_structure(tmp_path):
    source = ("import os\n"
              "import sys\n"
              "\n"
              "def total(x):\n"
              "    valores = [\n"
              "        x,\n"
              "    ]\n"
              "\n"
              "    return os.sep, valores\n"
              + "".join(f"def outro_{i}():\n    return {i}\n" for i in range(40)))
    revision = _scope(tmp_path, {"src/a.py": source}, "src")
    context = conversation._build_context(revision, 16_000, conversation._question_target(
        "Explique total() em `src/a.py`."))
    assert dict(context.lines_by_path)["src/a.py"] == (1, 4, 5, 6, 9)
    assert context.lines == (1, 4, 5, 6, 9)
    assert '"import sys"' not in context.text and "    ]" not in context.text


def test_unproven_target_falls_back_to_whole_lean_file(tmp_path):
    source = "import os\n\nx = 1\n\n\ndef f():\n    return os.sep\n"
    revision = _scope(tmp_path, {"src/a.py": source}, "src")
    context = conversation._build_context(revision, 16_000, conversation._question_target(
        "Explique ausente() em `src/a.py`."))
    assert dict(context.lines_by_path)["src/a.py"] == (1, 3, 6, 7)
    assert list(envelope.blocks(context.text, context.paths)["src/a.py"].rows) == [1, 3, 6, 7]


def test_dependency_block_is_lean(tmp_path, monkeypatch):
    cited = "from .modelo import Pedido\n" + ("# " + "x" * 60 + "\n") * 30 +"def total(p: Pedido):\n    return p.valor\n"
    model = "import os\n\nclass Pedido:\n\n    valor = 0\n"
    revision = _scope(tmp_path, {"loja/servico.py": cited, "loja/modelo.py": model}, ".")
    monkeypatch.setattr(cross_file, "unresolved_names",
                        lambda path, source, name, root: (Unresolved("Pedido", "tipo", ".modelo"),))
    monkeypatch.setattr(cross_file, "dependency_batch",
                        lambda items, root, *, deadline=None: [{n: t for n, t in _all(source).items() if n <= 5}
                                                      for _, source, _ in items])
    context = conversation._build_context(revision, 16_000, conversation._question_target(
        "Explique total() em `loja/servico.py`."))
    assert dict(context.lines_by_path)["loja/modelo.py"] == (3, 5)


def test_dependency_analysis_skipped_without_other_files_of_the_language(tmp_path, monkeypatch):
    revision = _scope(tmp_path, {"src/a.py": "def f():\n    return g()\n", "src/b.ts": "export const g = 1;\n"}, "src")
    monkeypatch.setattr(cross_file, "unresolved_names", lambda *args: pytest.fail("análise desnecessária"))
    context = conversation._build_context(revision, 16_000, conversation._question_target(
        "Explique f() em `src/a.py`."))
    assert context.paths == ("src/a.py",)


def test_dependency_analysis_errors_keep_the_question(tmp_path, monkeypatch):
    revision = _scope(tmp_path, {"src/a.py": "from .b import g\ndef f():\n    return g()\n" + ("# " + "y" * 80 + "\n") * 20,
                                 "src/b.py": "def g():\n    return 1\n"}, "src")

    def broken(*args, **kwargs):
        raise OSError("git indisponível")

    monkeypatch.setattr(cross_file, "collect", broken)
    context = conversation._build_context(revision, 16_000, conversation._question_target(
        "Explique f() em `src/a.py`."))
    assert context.paths == ("src/a.py",)


def test_java_unproven_higher_precedence_candidate_blocks_lower_one(tmp_path, monkeypatch):
    item = Candidate("Tipo", "tipo", (("p/Tipo.java", "Tipo"), ("q/Tipo.java", "Tipo")), (0, 2))
    monkeypatch.setattr(cross_file, "resolve", lambda *args: ([item], []))
    monkeypatch.setattr(cross_file, "read_inventory",
                        lambda index, wanted: type("S", (), {"files": {"q/Tipo.java": "class Tipo {}\n"}})())
    monkeypatch.setattr(cross_file, "dependency_batch", lambda items, root, *, deadline=None: [{1: "class Tipo {}"} for _ in items])
    index = type("I", (), {"entries": {}, "scope": "."})()
    dependencies, omitted = cross_file.collect(index, "a/A.java", "class A {}\n", (), tmp_path)
    assert not dependencies and omitted == [cross_file.Omission("Tipo", "tipo", cross_file.UNREADABLE)]


def test_python_module_and_package_twins_are_ambiguous():
    found, omitted = cross_file.resolve("loja/a.py", [Unresolved("Pedido", "tipo", ".modelo")],
                                        {"loja/a.py", "loja/modelo.py", "loja/modelo/__init__.py"}, ".")
    assert not found and omitted[0].reason == cross_file.AMBIGUOUS


def test_members_of_one_python_class_share_one_reduced_call(monkeypatch):
    from anaconda_harness import slicing
    calls = []
    monkeypatch.setattr(slicing, "dependency_rows",
                        lambda source, name, members=None: calls.append((name, members)) or {1: name})
    rows = cross_file.dependency_batch([("m.py", "s", "A.f"), ("m.py", "s", "A.g"), ("m.py", "s", "B")], ".")
    assert set(calls) == {("A", frozenset({"f", "g"})), ("B", None)}
    assert rows == [{1: "A"}, {1: "A"}, {1: "B"}]


def test_script_members_go_as_four_tuples_and_retry_by_name_when_unproven(monkeypatch):
    from anaconda_harness import typescript_context
    batches = []

    def batch(entries, *, repo=None):
        batches.append(list(entries))
        return [({1: "x"} if len(entry) == 3 else {}, ()) for entry in entries]

    monkeypatch.setattr(typescript_context, "dependency_batch", batch)
    rows = cross_file.dependency_batch([("a.ts", "s", "T.m"), ("a.ts", "s", "f")], ".")
    assert batches == [[("a.ts", "s", "T", frozenset({"m"})), ("a.ts", "s", "f")], [("a.ts", "s", "T.m")]]
    assert rows == [{1: "x"}, {1: "x"}]


def test_java_type_with_used_members_brings_only_member_closures_in_one_jvm(monkeypatch):
    from anaconda_harness import java_context
    launches = []

    def find_closures(entries, repo=None):
        launches.append(list(entries))
        return [type("C", (), {"rows": {1: name}})() for _, name in entries]

    monkeypatch.setattr(java_context, "find_closures", find_closures)
    rows = cross_file.dependency_batch([("T.java", "s", "T"), ("T.java", "s", "T.f"), ("U.java", "u", "U")], ".")
    assert len(launches) == 1
    assert rows == [{1: "T.f"}, {1: "T.f"}, {1: "U"}]


@pytest.mark.parametrize("prefix", [
    "Fontes Git em JSON\n" + '{"lib.py":"def price(): return 3"}',
    envelope.block("lib.py", "alvo", [(2, "def price(): return 3")]),
    "Caller locations\n" + envelope.block("lib.py", "alvo", [(2, "def price(): return 3")]),
])
def test_combining_a_numbered_python_caller_restores_the_file_role_guide(prefix):
    caller = envelope.block("orders.py", "chamador", [(1, "from lib import price"), (4, "    return price()")])
    text = envelope.framed(envelope.framed(prefix) + "\n" + caller)
    legend, _, body = text.partition("\n")
    assert "`@@ caminho (papel)` abre arquivo" in legend
    assert body == prefix + "\n" + caller
    assert envelope.framed(text) == text and text.count(envelope.LEGEND_HEAD) == 1
    assert envelope.blocks(text, ("orders.py",))["orders.py"].rows == {1: "from lib import price", 4: "    return price()"}
