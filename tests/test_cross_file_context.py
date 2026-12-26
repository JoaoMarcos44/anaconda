"""Assemble cited target plus dependencies defined in other committed files, with a fallback chain."""
import json
import shutil
from contextvars import copy_context

import pytest

from anaconda_harness import conversation, cross_file, envelope, terminal, typescript_context
from anaconda_harness.conversation import ChatSettings, Conversation, GitScope, Prompt, Revision
from anaconda_harness.cross_file import Unresolved
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.policy import ScopePolicy


FILLER = "".join(f"# linha alheia {i} FORA_DO_RECORTE\n" for i in range(40))
CITED = "loja/servico.py"
CITED_SOURCE = ("from .modelo import Pedido\nfrom .regras import aplicar\nfrom .taxas import TAXA\n" + FILLER
                + "def total(pedido: Pedido):\n    return aplicar(pedido.valor) + TAXA\n")
FILES = {
    CITED: CITED_SOURCE,
    "loja/modelo.py": FILLER + "class Pedido:\n    valor = 0\n",
    "loja/regras.py": "def aplicar(valor):\n    return valor * 2\n" + FILLER,
    "loja/taxas.py": "TAXA = 3\n" + FILLER,
}
UNRESOLVED = (Unresolved("aplicar", "chamada", ".regras"), Unresolved("Pedido", "tipo", ".modelo"),
              Unresolved("TAXA", "constante", ".taxas"))
QUESTION = f"Explique total() em `{CITED}`."


def _rows_of(source, name):
    lines = source.splitlines()
    for number, text in enumerate(lines, 1):
        if text.startswith((f"class {name}", f"def {name}", f"{name} =")):
            end = number
            while end < len(lines) and lines[end].startswith(" "):
                end += 1
            return {line: lines[line - 1] for line in range(number, end + 1)}
    return {}


@pytest.fixture
def doubles(monkeypatch):
    calls = {"unresolved": UNRESOLVED}
    monkeypatch.setattr(cross_file, "unresolved_names", lambda path, source, name, root: calls["unresolved"])
    monkeypatch.setattr(cross_file, "dependency_batch",
                        lambda items, root, *, deadline=None: [_rows_of(source, name) for _, source, name in items])
    return calls


def _revision(tmp_path, files=FILES, scope="."):
    repo = tmp_path / "repo"
    commit = fixture_repository(repo, files, "Dependências entre arquivos")
    return Revision(repo, repo, commit, scope, tmp_path / "profile", ScopePolicy())


def _context(revision, question=QUESTION, budget=16_000):
    return conversation._build_context(revision, budget, conversation._question_target(question))


def _shown_lines(context):
    """Line numbers per file as they appear in the text actually sent."""
    shown = {}
    for line in context.text.splitlines():
        if line.startswith("{"):
            shown.update({path: None for path in json.loads(line) if path in context.paths})
    shown.update({path: tuple(item.rows) for path, item in envelope.blocks(context.text, context.paths).items()})
    return shown


def _consistent(context):
    while context is not None:
        assert _shown_lines(context) == dict(context.lines_by_path)
        assert tuple(path for path, _ in context.lines_by_path) == context.paths
        context = context.base_context


def test_copied_context_stops_reusing_dependency_rows_after_the_question(monkeypatch):
    from anaconda_harness import slicing

    calls = []

    def dependencies(source, name):
        calls.append(name)
        return {1: "target"}

    monkeypatch.setattr(slicing, "dependency_rows", dependencies)
    with pytest.raises(KeyboardInterrupt), cross_file.question_cache():
        saved = copy_context()
        for _ in range(2):
            assert cross_file._python_rows(CITED_SOURCE, "total") == {1: "target"}
        raise KeyboardInterrupt
    assert calls == ["total"]
    for _ in range(2):
        saved.run(cross_file._python_rows, CITED_SOURCE, "total")
    assert calls == ["total"] * 3


def test_target_brings_dependency_blocks_types_and_constants_first(tmp_path, doubles):
    context = _context(_revision(tmp_path))
    assert context.paths == (CITED, "loja/modelo.py", "loja/taxas.py", "loja/regras.py")
    assert "FORA_DO_RECORTE" not in context.text
    assert "@@ loja/modelo.py (dependência)" in context.text
    assert "@@ loja/regras.py (dependência)" in context.text
    cited = envelope.blocks(context.text, context.paths)[CITED]
    assert not any(line.startswith(envelope.UNRESOLVED) for line in cited.meta)
    assert dict(context.lines_by_path)["loja/modelo.py"] == (41, 42)
    _consistent(context)


def test_fallback_chain_drops_dependencies_before_the_target(tmp_path, doubles):
    context = _context(_revision(tmp_path))
    chain = []
    while context is not None:
        chain.append(context.paths)
        context = context.base_context
    assert chain[:4] == [(CITED, "loja/modelo.py", "loja/taxas.py", "loja/regras.py"),
                         (CITED, "loja/modelo.py", "loja/taxas.py"), (CITED, "loja/modelo.py"), (CITED,)]


def test_prompt_window_discards_dependencies_first(tmp_path, doubles):
    context = _context(_revision(tmp_path))
    target_only = context.base_context.base_context.base_context
    system = ChatSettings().instructions
    budget = Prompt(system, target_only, conversation._messages([], "q")).size()
    prompt = Prompt(system, context, conversation._messages([], "q"))
    assert prompt.fit_history([], budget) <= budget
    assert prompt.sources is target_only and "(dependência)" not in prompt.text


def test_dependencies_never_exceed_the_floor_over_the_whole_cited_file(tmp_path, doubles):
    files = {**FILES, "loja/modelo.py": "class Pedido:\n" + "".join(f"    campo_{i} = {i}\n" for i in range(900))}
    context = _context(_revision(tmp_path, files))
    whole = len(conversation._source_json({CITED: CITED_SOURCE}, conversation._FULL_HEADER).encode("utf-8"))
    assert context.size_bytes <= max(whole * 1.25, whole + conversation._DEPENDENCY_FLOOR)
    assert "loja/modelo.py" not in context.paths
    cited = envelope.blocks(context.text, context.paths)[CITED]
    assert "Pedido (tipo, orçamento)" in cited.meta[0] and cited.meta[0].startswith(envelope.UNRESOLVED)


def test_small_cited_file_still_fits_a_proven_dependency_of_a_few_kilobytes(tmp_path, doubles):
    files = {**FILES, "loja/modelo.py": "class Pedido:\n" + "".join(f"    campo_{i} = {i}\n" for i in range(100))}
    context = _context(_revision(tmp_path, files))
    whole = len(conversation._source_json({CITED: CITED_SOURCE}, conversation._FULL_HEADER).encode("utf-8"))
    assert context.size_bytes > whole * 1.25
    assert "loja/modelo.py" in context.paths
    _consistent(context)


def test_fit_history_never_falls_back_to_lines_that_were_not_confirmed(doubles):
    other_file = conversation.SourceContext(None, ("b.py",), "b" * 10, (1,))
    other_lines = conversation.SourceContext(None, ("a.py",), "a" * 10, (7,))
    for base in (other_file, other_lines):
        sources = conversation.SourceContext(None, ("a.py",), "a" * 500, (1, 2), base)
        prompt = Prompt("s", sources, conversation._messages([], "q"))
        assert prompt.fit_history([], 200) > 200
        assert prompt.sources is sources


def test_at_most_three_dependency_files(tmp_path, doubles):
    files = {**FILES, "loja/extra.py": "def extra():\n    return 1\n"}
    doubles["unresolved"] = (*UNRESOLVED, Unresolved("extra", "chamada", ".extra"))
    source = "from .extra import extra\n" + CITED_SOURCE
    files[CITED] = source
    context = _context(_revision(tmp_path, files))
    assert len(context.paths) == 4 and "loja/extra.py" not in context.paths


def test_file_scope_sends_nothing_from_other_files(tmp_path, doubles):
    context = _context(_revision(tmp_path, scope=CITED))
    assert context.paths == (CITED,) and "(dependência)" not in context.text


def test_private_dependency_is_omitted(tmp_path, doubles):
    files = {**FILES, "loja/regras.py": 'api_key = "fixture-sensitive-1234"\n' + FILES["loja/regras.py"]}
    context = _context(_revision(tmp_path, files))
    assert "loja/regras.py" not in context.paths and "fixture-sensitive" not in context.text
    cited = envelope.blocks(context.text, context.paths)[CITED]
    assert "aplicar (chamada, privacidade)" in cited.meta[0] and cited.meta[0].startswith(envelope.UNRESOLVED)


def test_without_unresolved_list_the_context_is_unchanged(tmp_path, doubles):
    # R5: only None (unproven target) skips the analysis; an empty list still runs it, and an imported
    # constant referenced in the cited file outside its imports is within reach.
    revision = _revision(tmp_path)
    doubles["unresolved"] = None
    without = _context(revision)
    doubles["unresolved"] = ()
    empty = _context(revision)
    assert without.paths == (CITED,) and dict(empty.restorable) == {CITED: (3,)}  # R6: import covered by its block
    assert set(dict(empty.lines_by_path)[CITED]) | {3} == set(without.lines)
    assert "@@ loja/taxas.py (dependência)\n1|TAXA = 3" in empty.text


def test_whole_cited_file_also_gains_dependencies(tmp_path, doubles):
    body = "".join(f"    # passo {i} do cálculo\n" for i in range(80))
    small = "from .modelo import Pedido\ndef total(pedido: Pedido):\n" + body + "    return pedido.valor\n"
    doubles["unresolved"] = (Unresolved("Pedido", "tipo", ".modelo"),)
    context = _context(_revision(tmp_path, {**FILES, CITED: small}))
    assert context.lines_by_path == ((CITED, None), ("loja/modelo.py", (41, 42)))
    assert json.loads(context.text.splitlines()[2]) == {CITED: small}
    _consistent(context)


def test_confirmation_lists_every_file_and_line_that_is_sent(tmp_path, doubles, monkeypatch, capsys):
    revision = _revision(tmp_path)
    source = GitScope(revision.location, ".", revision.profile)
    previews, sent = [], []
    operator = terminal.Session(data_dir=revision.profile)
    monkeypatch.setattr("builtins.input", lambda _: "sim")

    def confirm(context):
        previews.append(context)
        return operator.confirm_sources(context)

    def submit(prompt, settings, *, authorized, data_dir):
        sent.append(prompt.sources)
        return "Resposta local.", None, {}

    monkeypatch.setattr(Prompt, "submit", submit)
    Conversation().ask(QUESTION, ChatSettings(), source, confirm=confirm)
    preview, = previews
    assert sent == [preview]
    _consistent(preview)
    shown = capsys.readouterr().out
    for path, lines in preview.lines_by_path:
        assert f"Selected lines in {path}: " + ", ".join(map(str, lines)) in shown


def test_java_same_package_shadows_wildcard_import(tmp_path, doubles):
    files = {"src/br/loja/Servico.java": "package br.loja;\nimport br.outro.*;\nclass Servico {}\n",
             "src/br/loja/Item.java": "class Item {\n}\n", "src/br/outro/Item.java": "class Item {\n}\n"}
    revision = _revision(tmp_path, files)
    index = conversation.inventory(revision.location, ".", permits=revision.policy.includes)
    found, omitted = cross_file.collect(index, "src/br/loja/Servico.java", files["src/br/loja/Servico.java"],
                                        (Unresolved("Item", "tipo", "br.outro.*"), Unresolved("Item", "tipo", "")),
                                        revision.root)
    assert [item.path for item in found] == ["src/br/loja/Item.java"] and not omitted


# Real language APIs, without doubles.

def test_python_real_closure_brings_imported_class_and_function(tmp_path):
    files = {CITED: CITED_SOURCE, "loja/modelo.py": FILES["loja/modelo.py"], "loja/regras.py": FILES["loja/regras.py"],
             "loja/taxas.py": FILES["loja/taxas.py"]}
    context = _context(_revision(tmp_path, files))
    assert context.paths == (CITED, "loja/modelo.py", "loja/taxas.py", "loja/regras.py")
    assert dict(context.lines_by_path)["loja/regras.py"] == (1, 2)
    _consistent(context)


def _script_revision(tmp_path, files):
    revision = _revision(tmp_path, files)
    if not typescript_context._parser_path(revision.root):
        pytest.skip("Parser tree-sitter indisponível")
    return revision


def test_typescript_real_closure_follows_relative_import(tmp_path):
    cited = "src/app/main.ts"
    source = ("import { calcular } from './util';\nimport type { Item } from '../tipos';\n"
              + FILLER.replace("#", "//") + "export function total(i: Item): number {\n  return calcular(i.valor);\n}\n")
    files = {cited: source, "src/app/util.ts": "export function calcular(v: number): number {\n  return v * 2;\n}\n"
             + FILLER.replace("#", "//"), "src/tipos/index.ts": "export interface Item {\n  valor: number;\n}\n"}
    context = _context(_script_revision(tmp_path, files), f"Explique total() em `{cited}`.")
    assert context.paths == (cited, "src/tipos/index.ts", "src/app/util.ts")
    assert dict(context.lines_by_path)["src/app/util.ts"] == (1, 2)  # C4 omits standalone closing braces.
    _consistent(context)


def test_go_real_closure_uses_same_package_file(tmp_path):
    cited = "estoque/estoque.go"
    source = "package estoque\n\n" + FILLER.replace("#", "//") + "func Total(i Item) int {\n\treturn i.Valor\n}\n"
    files = {cited: source, "estoque/tipos.go": "package estoque\n\ntype Item struct {\n\tValor int\n}\n",
             "estoque/tipos_test.go": "package estoque\n\ntype Item struct{}\n"}
    context = _context(_script_revision(tmp_path, files), f"Explique Total() em `{cited}`.")
    assert context.paths == (cited, "estoque/tipos.go")
    _consistent(context)


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
def test_java_real_closure_follows_same_package_type(tmp_path):
    cited = "src/br/loja/Servico.java"
    filler = FILLER.replace("#", "//")
    source = ("package br.loja;\n" + filler + "public class Servico {\n    int total(Item item) {\n"
              "        return item.valor;\n    }\n}\n")
    files = {cited: source, "src/br/loja/Item.java": "package br.loja;\nclass Item {\n    int valor;\n}\n" + filler}
    context = _context(_revision(tmp_path, files), f"Explique o método `Servico.total` em `{cited}`.")
    assert context.paths == (cited, "src/br/loja/Item.java")
    _consistent(context)
