"""R6 context rules: deduplicated options, named callers on the explicit route, shorter envelope, covered imports,
short reasons and /config-only data links. Synthetic fixtures."""
import pytest

from anaconda_harness import conversation, cross_file, envelope, typescript_context
from anaconda_harness.conversation import ChatSettings, Prompt, Revision, SourceContext
from anaconda_harness.cross_file import Unresolved
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.policy import ScopePolicy

FILLER = "".join(f"# linha alheia {i} FORA_DO_RECORTE\n" for i in range(40))


def _revision(tmp_path, files, scope=".", include_config=False):
    tmp_path.mkdir(parents=True, exist_ok=True)
    repo = tmp_path / "repo"
    commit = fixture_repository(repo, files, "R6")
    return Revision(repo, repo, commit, scope, tmp_path / "profile", ScopePolicy(), include_config=include_config)


def _context(revision, question, budget=16_000):
    return conversation._build_context(revision, budget, conversation._question_target(question), question=question)


def _consistent(context):
    """Every link of the fallback chain sends exactly the lines its confirmation lists."""
    while context is not None:
        parsed = envelope.blocks(context.text, context.paths)
        for path, lines in context.lines_by_path:
            if lines is not None:
                assert tuple(parsed[path].rows) == lines
        context = context.base_context


# S1 -------------------------------------------------------------------------------------------------------------

def test_same_definition_reached_twice_is_one_option():
    found, omitted = cross_file.resolve("src/oven.rs", [
        Unresolved("MAX_LOAVES", "constante", "crate::knobs"),
        Unresolved("MAX_LOAVES", "constante", "crate::knobs::MAX_LOAVES")], {"src/knobs.rs", "src/oven.rs"}, ".")
    assert [(item.name, item.options) for item in found] == [("MAX_LOAVES", (("src/knobs.rs", "MAX_LOAVES"),))]
    assert not omitted


def test_two_files_defining_the_name_stay_two_options():
    found, _ = cross_file.resolve("src/oven.rs", [
        Unresolved("MAX_LOAVES", "constante", "crate::a::MAX_LOAVES"),
        Unresolved("MAX_LOAVES", "constante", "crate::b::MAX_LOAVES")], {"src/a.rs", "src/b.rs", "src/oven.rs"}, ".")
    assert found[0].options == (("src/a.rs", "MAX_LOAVES"), ("src/b.rs", "MAX_LOAVES"))


def test_duplicated_proof_is_not_ambiguous(tmp_path, monkeypatch):
    files = {"src/knobs.rs": "pub const MAX_LOAVES: u16 = 900;\n",
             "src/oven.rs": "use crate::knobs::MAX_LOAVES;\n" + "// x\n" * 40
                            + "pub fn bake(n: u16) -> bool {\n    n < MAX_LOAVES\n}\n"}
    revision = _revision(tmp_path, files)
    monkeypatch.setattr(cross_file, "unresolved_names", lambda *_: (
        Unresolved("MAX_LOAVES", "constante", "crate::knobs"),
        Unresolved("MAX_LOAVES", "constante", "crate::knobs::MAX_LOAVES")))
    monkeypatch.setattr(cross_file, "dependency_batch", lambda items, root, *, deadline=None: [{1: s.splitlines()[0]} for _, s, _ in items])
    index = conversation.inventory(revision.location, ".", permits=revision.policy.includes)
    dependencies, omitted = cross_file.collect(index, "src/oven.rs", files["src/oven.rs"],
                                               cross_file.unresolved_names(), revision.root)
    assert [item.path for item in dependencies] == ["src/knobs.rs"] and not omitted


# S2 -------------------------------------------------------------------------------------------------------------

OVEN = "def pick(kind):\n    if kind == 'rye':\n        return 'Rye'\n    return None\n" + FILLER
SHOP = ("import os\n\n\ndef serve(kind):\n    b = pick(kind)\n    if b is None:\n        b = 'Plain'\n"
        "    return b\n" + FILLER + "\ndef bake():\n    return 1\n")
QUESTION = "Por que pick() em `bakery/oven.py` faz `serve` cair no Plain?"


def test_named_caller_joins_the_explicit_route(tmp_path):
    context = _context(_revision(tmp_path, {"bakery/oven.py": OVEN, "bakery/shop.py": SHOP}), QUESTION)
    assert context.paths == ("bakery/oven.py", "bakery/shop.py")
    assert dict(context.lines_by_path)["bakery/shop.py"] == (4, 5, 6, 7, 8)
    _consistent(context)


def test_named_symbol_that_does_not_call_the_target_is_not_added(tmp_path):
    question = "Por que pick() em `bakery/oven.py` difere de `bake`?"
    context = _context(_revision(tmp_path, {"bakery/oven.py": OVEN, "bakery/shop.py": SHOP}), question)
    assert context.paths == ("bakery/oven.py",)


def test_caller_in_the_target_file_merges_into_its_block(tmp_path):
    source = OVEN + "\ndef use(kind):\n    x = pick(kind)\n    return x\n"
    question = "Por que pick() em `bakery/oven.py` quebra `use`?"
    context = _context(_revision(tmp_path, {"bakery/oven.py": source}), question)
    assert context.paths == ("bakery/oven.py",) and context.text.count("@@ bakery/oven.py (") == 1
    assert {46, 47} <= set(dict(context.lines_by_path)["bakery/oven.py"])
    _consistent(context)


def test_ambiguous_caller_adds_nothing(tmp_path):
    files = {"bakery/oven.py": OVEN, "bakery/shop.py": SHOP, "bakery/other.py": SHOP}
    context = _context(_revision(tmp_path, files), QUESTION)
    assert context.paths == ("bakery/oven.py",)


def test_tight_budget_keeps_the_context_without_the_caller(tmp_path):
    revision = _revision(tmp_path, {"bakery/oven.py": OVEN, "bakery/shop.py": SHOP})
    full = _context(revision, QUESTION)
    plain = _context(revision, "Por que pick() em `bakery/oven.py` cai no Plain?", full.size_bytes - 1)
    tight = _context(revision, QUESTION, full.size_bytes - 1)
    assert tight.paths == ("bakery/oven.py",) and tight.text == plain.text


# S3, S5, S6 -----------------------------------------------------------------------------------------------------

def test_dependency_header_is_short():
    item = cross_file.Dependency("src/crust.ts", ((1, "export class Crust {}"), (3, "export const CRUST_LIMIT = 3;")),
                                 (("Crust", "tipo"), ("CRUST_LIMIT", "constante"), ("Dough", "tipo")))
    text = conversation._dependency_block(item)
    assert text.split("\n")[0] == "@@ src/crust.ts (dependência)"
    assert envelope.blocks(text, ("src/crust.ts",))["src/crust.ts"].rows == dict(item.rows)


@pytest.mark.parametrize("reason, short", [
    (cross_file.OUTSIDE, "fora do escopo"), (cross_file.NOT_IMPORTED, "sem import"), (cross_file.AMBIGUOUS, "ambíguo"),
    (cross_file.EXTERNAL, "externo"), (cross_file.UNSUPPORTED, "sem resolvedor"), (cross_file.NOT_FOUND, "não provado"),
    (cross_file.UNREADABLE, "fora da captura"), (cross_file.PRIVATE, "privacidade"),
    (cross_file.LIMIT, "limite de arquivos"), (cross_file.BUDGET, "orçamento"),
])
def test_unresolved_reasons_are_short(reason, short):
    block = conversation._numbered_source("alvo", {"path": "a.py", "lines": [(1, "x")]})
    context = SourceContext(None, ("a.py",), block, (1,))
    text = conversation._dependency_payload(context, "a.py", [cross_file.Omission("N;o", "tipo", reason)])
    meta = envelope.blocks(text, ("a.py",))["a.py"].meta
    assert meta == (f"sem definição: N\\U{{3B}}o (tipo, {short})",)


def test_legend_is_shorter_and_idempotent():
    block = conversation._numbered_source("alvo", {"path": "a.py", "lines": [(1, "x"), (3, "y")]})
    framed = envelope.framed(block)
    assert envelope.framed(framed) == framed and framed.count(envelope.LEGEND_HEAD) == 1
    assert len(framed.partition("\n")[0].encode("utf-8")) <= 85
    escaped = envelope.framed(conversation._numbered_source("alvo", {"path": "a.py", "lines": [(1, "x\x0b")]}))
    assert "U+hex" in escaped.partition("\n")[0]


# S4 -------------------------------------------------------------------------------------------------------------

CITED = "loja/servico.py"
CITED_SOURCE = ("import math\nfrom .modelo import Pedido, Item\nfrom .regras import (\n    aplicar,\n)\n"
                "from .taxas import TAXA\nfrom .fmt import formatar as fmt\n" + FILLER
                + "def total(pedido: Pedido, item: Item):\n"
                  "    return fmt(math.ceil(aplicar(pedido.valor) + TAXA))\n")
DEPS = {
    "loja/modelo.py": FILLER + "class Pedido:\n    valor = 0\n",
    "loja/regras.py": "def aplicar(valor):\n    return valor * 2\n" + FILLER,
    "loja/taxas.py": "TAXA = 3\n" + FILLER,
    "loja/fmt.py": "def formatar(v):\n    return str(v)\n" + FILLER,
}
UNRESOLVED = (Unresolved("aplicar", "chamada", ".regras"), Unresolved("Pedido", "tipo", ".modelo"),
              Unresolved("TAXA", "constante", ".taxas"), Unresolved("Item", "tipo", ".modelo"))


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
def imports_context(tmp_path, monkeypatch):
    monkeypatch.setattr(cross_file, "unresolved_names", lambda *_: UNRESOLVED)
    monkeypatch.setattr(cross_file, "dependency_batch",
                        lambda items, root, *, deadline=None: [_rows_of(source, name) for _, source, name in items])
    revision = _revision(tmp_path, {CITED: CITED_SOURCE, **DEPS})
    return _context(revision, f"Explique total() em `{CITED}`.")


def _imports_sent(context):
    rows = envelope.blocks(context.text, context.paths)[CITED].rows
    return {n for n in (1, 2, 3, 4, 6, 7) if n in rows}


def test_covered_imports_are_dropped_and_others_stay(imports_context):
    context = imports_context
    assert set(context.paths) >= {"loja/regras.py", "loja/taxas.py", "loja/modelo.py"}
    # math (external) and the alias stay; Pedido+Item stay because Item has no block; regras and taxas go.
    assert _imports_sent(context) == {1, 2, 7}
    assert envelope.blocks(context.text, context.paths)[CITED].rows.keys() == set(dict(context.lines_by_path)[CITED])
    _consistent(context)


def test_fallback_without_the_dependency_brings_its_import_back(imports_context):
    context = imports_context
    while context is not None:
        sent = set(context.paths)
        imports = _imports_sent(context)
        assert (3 in imports) == ("loja/regras.py" not in sent)
        assert (6 in imports) == ("loja/taxas.py" not in sent)
        context = context.base_context


def test_prompt_window_may_fall_back_to_a_link_that_restores_imports(imports_context):
    context = imports_context
    target_only = context
    while target_only.base_context is not None:
        target_only = target_only.base_context
    system = ChatSettings().instructions
    budget = Prompt(system, target_only, conversation._messages([], "q")).size()
    prompt = Prompt(system, context, conversation._messages([], "q"))
    assert prompt.fit_history([], budget) <= budget and prompt.sources is target_only
    assert {3, 6} <= _imports_sent(target_only)


# S7 -------------------------------------------------------------------------------------------------------------

GO = ("package laco\n\nfunc Coleta(xs []int) []func() int {\n    var fs []func() int\n"
      "    for _, x := range xs {\n        fs = append(fs, func() int { return x })\n    }\n    return fs\n}\n"
      + "// alheia\n" * 40)
GO_MOD = ("module exemplo/laco\n\ngo 1.21\n\nrequire exemplo/outro v1.0.0\n"
          "replace exemplo/outro => https://u:hunter2@h/outro v1.0.1\n")


def test_go_version_line_is_sent_only_with_config(tmp_path):
    files = {"laco/laco.go": GO, "go.mod": GO_MOD}
    revision = _revision(tmp_path / "on", files, include_config=True)
    if not typescript_context._parser_path(revision.root, "tree_sitter_go"):
        pytest.skip("Parser Go indisponível")
    question = "Por que Coleta() em `laco/laco.go` repete o último valor?"
    on = _context(revision, question)
    assert dict(on.lines_by_path)["go.mod"] == (3,) and "require" not in on.text and "hunter2" not in on.text
    off = _context(_revision(tmp_path / "off", files), question)
    assert "go.mod" not in off.paths
    none = _context(_revision(tmp_path / "none", {"laco/laco.go": GO}, include_config=True), question)
    assert "go.mod" not in none.paths


SECRET_APP = ("def total(cfg):\n    return (cfg[\"db.pwd\"], cfg[\"spring.datasource.url\"], cfg[\"app.maxTemp\"],\n"
              "            cfg[\"app-max-temp\"], cfg[\"db-pwd\"], cfg[\"db-dsn\"], cfg[\"app-endpoint\"])\n" + FILLER)


def test_uncited_properties_never_join_with_config(tmp_path):
    files = {"src/app.py": SECRET_APP, "src/application.properties":
             "db.pwd=hunter2\nspring.datasource.url=jdbc:mysql://root:hunter2@db/x\napp.max-temp=9\n"}
    context = _context(_revision(tmp_path, files, scope="src", include_config=True),
                       "Explique total() em `src/app.py`.")
    assert context.paths == ("src/app.py",) and "hunter2" not in context.text


def test_config_key_lines_are_never_sent(tmp_path):
    source = "def total(cfg):\n    return cfg[\"app-max-temp\"], cfg[\"app.db-url\"]\n" + FILLER
    yaml = "app-max-temp: 9\napp.db-url: user:hunter2@tcp(h:3306)/d\n"
    context = _context(_revision(tmp_path, {"src/app.py": source, "src/app.yaml": yaml}, scope="src",
                                 include_config=True), "Explique total() em `src/app.py`.")
    assert context.paths == ("src/app.py",) and "hunter2" not in context.text and "app-max-temp: 9" not in context.text


@pytest.mark.parametrize("path", ["src/list.go", "web/index.ts", "Main.java", "src/lib.rs", "sales (net).json"])
def test_compact_python_legend_preserves_other_languages_and_mixed_blocks(path):
    original = "Fontes: `@@ caminho (papel)` abre arquivo; `n|` = linha n; `…` = linhas omitidas."
    python = envelope.block("dir (copy)/list.PY", "alvo", [(7, "return '@@ example.go (alvo)'")])
    other = envelope.block(path, "dependência", [(2, "value")])
    first = envelope.framed(python)
    assert len(first.partition("\n")[0].encode("utf-8")) < len((original + " `\\U{hex}` = caractere U+hex.").encode())
    assert "U+hex" in first.partition("\n")[0]
    for block in (other, other + "\n" + python, first + "\n" + other):
        context = envelope.framed(block)
        assert context.startswith(original)
        assert envelope.framed(context) == context
        assert context.count(envelope.LEGEND_HEAD) == 1
        assert envelope.blocks(context, (path,))[path].rows == {2: "value"}
