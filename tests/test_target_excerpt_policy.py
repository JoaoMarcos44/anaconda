"""Exercise the economy policy: one proven symbol sends its excerpt even when the whole file fits."""
import importlib.util
import json
from pathlib import Path
import shutil

import pytest

from anaconda_harness import conversation, cross_file, envelope, typescript_context
from anaconda_harness.slicing import physical_lines
from anaconda_harness.conversation import Revision, SourceContext
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.policy import ScopePolicy


FILLER = "".join(f"// linha alheia {i} FORA_DO_RECORTE\n" for i in range(40))
PY_FILLER = FILLER.replace("//", "#")

_SCRIPT = Path(__file__).resolve().parents[1] / "benchmarks" / "ab_contexto.py"
_SPEC = importlib.util.spec_from_file_location("ab_contexto_politica", _SCRIPT)
ab = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(ab)


def _revision(tmp_path, files):
    repo = tmp_path / "repo"
    commit = fixture_repository(repo, files, "Política de recorte")
    return Revision(repo, repo, commit, ".", tmp_path / "profile", ScopePolicy())


def _excerpt(revision, path, question, budget=16_000):
    return conversation._build_context(revision, budget, conversation._question_target(question))


def _full(context, path, source):
    assert context.lines == () and context.lines_by_path == ((path, None),)
    assert json.loads(context.text.splitlines()[-1]) == {path: source}


def _lean_full(context, path, source):
    """Build the compact full-file fallback with original line numbers."""
    lines = physical_lines(source)
    # The full-file fallback retains comments.
    rows = cross_file.lean_rows(path, source, dict(enumerate(lines, 1)), keep_comments=True)
    if len(rows) == len(lines):
        _full(context, path, source)
        return
    assert context.lines == tuple(rows) and context.lines_by_path == ((path, tuple(rows)),)
    assert " (arquivo)\n" in context.text


def _rows(context):
    return envelope.blocks(context.text, context.paths)[context.paths[0]].rows


def _has_parser(revision, grammar=None):
    return bool(typescript_context._parser_path(revision.root, grammar) if grammar
                else typescript_context._parser_path(revision.root))


PYTHON = ("from decimal import Decimal\nTAXA = 10\n" + PY_FILLER
          + "def calcular(valor):\n    return Decimal(valor) * TAXA\n")


def test_python_symbol_sends_excerpt_with_module_dependencies_under_a_loose_budget(tmp_path):
    path = "src/calculo.py"
    revision = _revision(tmp_path, {path: PYTHON})
    context = _excerpt(revision, path, f"Explique calcular() em `{path}`.")
    rows = _rows(context)
    assert "FORA_DO_RECORTE" not in context.text
    assert rows[1] == "from decimal import Decimal" and rows[2] == "TAXA = 10"
    assert "    return Decimal(valor) * TAXA" in rows.values()
    assert context.lines_by_path == ((path, context.lines),) and context.lines


def test_python_general_question_keeps_the_whole_file(tmp_path):
    path = "src/calculo.py"
    revision = _revision(tmp_path, {path: PYTHON})
    _full(_excerpt(revision, path, f"Explique `{path}`."), path, PYTHON)


def test_python_excerpt_larger_than_the_file_sends_the_file(tmp_path):
    path = "src/curto.py"
    source = "def calcular():\n    return 1\n"
    revision = _revision(tmp_path, {path: source})
    _lean_full(_excerpt(revision, path, f"Explique calcular() em `{path}`."), path, source)


def test_python_unprovable_target_falls_back_to_the_whole_file(tmp_path):
    path = "src/duplo.py"
    source = "def calcular():\n    return 1\n" + PY_FILLER + "def calcular():\n    return 2\n"
    revision = _revision(tmp_path, {path: source})
    _lean_full(_excerpt(revision, path, f"Explique calcular() em `{path}`."), path, source)


def test_python_multiple_targets_keep_the_whole_file(tmp_path):
    path = "src/calculo.py"
    source = PYTHON + "def revisar():\n    return 2\n"
    revision = _revision(tmp_path, {path: source})
    _full(_excerpt(revision, path, f"Explique calcular() e revisar() em `{path}`."), path, source)


JAVA = """package demo;
import java.math.BigDecimal;
class Conta {
    static BigDecimal saldo() { return BigDecimal.valueOf(auxiliar()); }
    private static int auxiliar() { return 42; }
    int alheio() { return 7; }
""" + FILLER + "}\n"


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
def test_java_method_sends_excerpt_with_same_file_helper_under_a_loose_budget(tmp_path):
    path = "src/Conta.java"
    revision = _revision(tmp_path, {path: JAVA})
    context = _excerpt(revision, path, f"Explique saldo() em `{path}`.")
    rows = _rows(context)
    assert "FORA_DO_RECORTE" not in context.text and "alheio" not in context.text
    assert rows[1] == "package demo;" and rows[2] == "import java.math.BigDecimal;"
    assert "auxiliar() { return 42; }" in context.text
    assert context.lines_by_path == ((path, context.lines),)


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
def test_java_general_question_keeps_the_whole_file(tmp_path):
    path = "src/Conta.java"
    revision = _revision(tmp_path, {path: JAVA})
    _full(_excerpt(revision, path, f"Explique `{path}`."), path, JAVA)


def test_java_without_jdk_keeps_the_whole_file(tmp_path, monkeypatch):
    path = "src/Conta.java"
    revision = _revision(tmp_path, {path: JAVA})
    monkeypatch.setattr("anaconda_harness.java_context.find_methods", lambda *_: None)
    _lean_full(_excerpt(revision, path, f"Explique saldo() em `{path}`."), path, JAVA)


TYPESCRIPT = ('import { formatar } from "./formato";\nimport { outro } from "./outro";\n'
              "export function render(valor: number) { return formatar(valor); }\n"
              "export function vizinha() { return outro(); }\n" + FILLER)


def test_typescript_symbol_sends_excerpt_with_used_imports_under_a_loose_budget(tmp_path):
    path = "src/render.ts"
    revision = _revision(tmp_path, {path: TYPESCRIPT})
    if not _has_parser(revision):
        pytest.skip("Extra typescript indisponível")
    context = _excerpt(revision, path, f"Explique render() em `{path}`.")
    # Omit the import for outro because the selected lines never use it.
    assert context.lines == (1, 3) and context.lines_by_path == ((path, (1, 3)),)
    assert "formatar" in context.text and "FORA_DO_RECORTE" not in context.text and "vizinha" not in context.text


def test_typescript_without_parser_keeps_the_whole_file(tmp_path, monkeypatch):
    path = "src/render.ts"
    revision = _revision(tmp_path, {path: TYPESCRIPT})
    monkeypatch.setattr(typescript_context, "_parser_path", lambda *_: None)
    _lean_full(_excerpt(revision, path, f"Explique render() em `{path}`."), path, TYPESCRIPT)


def test_typescript_general_question_keeps_the_whole_file(tmp_path):
    path = "src/render.ts"
    revision = _revision(tmp_path, {path: TYPESCRIPT})
    _full(_excerpt(revision, path, f"Explique `{path}`."), path, TYPESCRIPT)


GO = ('package contas\nimport "strings"\n'
      "func alvo(s string) string { return strings.TrimSpace(s) }\n"
      "func vizinha() int { return 7 }\n" + FILLER)


def test_go_function_sends_excerpt_with_used_import_under_a_loose_budget(tmp_path):
    path = "src/alvo.go"
    revision = _revision(tmp_path, {path: GO})
    if not _has_parser(revision, "tree_sitter_go"):
        pytest.skip("Parser Go indisponível")
    context = _excerpt(revision, path, f"Explique alvo() em `{path}`.")
    assert context.lines == (2, 3) and context.lines_by_path == ((path, (2, 3)),)
    assert "strings.TrimSpace" in context.text and "vizinha" not in context.text


def test_go_general_question_keeps_the_whole_file(tmp_path):
    path = "src/alvo.go"
    revision = _revision(tmp_path, {path: GO})
    _full(_excerpt(revision, path, f"Explique `{path}`."), path, GO)


RUST = "#[inline]\nfn alvo(x: u32) -> u32 { x + 1 }\nfn vizinha() -> u32 { 7 }\n" + FILLER


def test_rust_function_sends_excerpt_with_attributes_under_a_loose_budget(tmp_path):
    path = "src/alvo.rs"
    revision = _revision(tmp_path, {path: RUST})
    if not _has_parser(revision, "tree_sitter_rust"):
        pytest.skip("Parser Rust indisponível")
    context = _excerpt(revision, path, f"Explique alvo() em `{path}`.")
    assert context.lines == (1, 2) and context.lines_by_path == ((path, (1, 2)),)
    assert "#[inline]" in context.text and "vizinha" not in context.text


def test_rust_general_question_keeps_the_whole_file(tmp_path):
    path = "src/alvo.rs"
    revision = _revision(tmp_path, {path: RUST})
    _full(_excerpt(revision, path, f"Explique `{path}`."), path, RUST)


def test_lines_by_path_adapts_legacy_fields(tmp_path):
    revision = Revision(tmp_path, tmp_path, "0" * 40, ".", tmp_path, ScopePolicy())
    assert SourceContext(revision, ("a.py",), "x").lines_by_path == (("a.py", None),)
    assert SourceContext(revision, ("a.py",), "x", (2, 3)).lines_by_path == (("a.py", (2, 3)),)
    mixed = SourceContext(revision, ("A.java", "b.py"), "x", (4,), reference_paths=("b.py",))
    assert mixed.lines_by_path == (("A.java", (4,)), ("b.py", None))
    explicit = SourceContext(revision, ("a.py", "b.py"), "x", lines_by_path=(("a.py", (1,)), ("b.py", None)))
    assert explicit.lines_by_path == (("a.py", (1,)), ("b.py", None))
    with pytest.raises(ValueError):
        SourceContext(revision, ("a.py",), "x", lines_by_path=(("b.py", None),))


def test_benchmark_prefers_lines_by_path(tmp_path):
    revision = Revision(tmp_path, tmp_path, "0" * 40, ".", tmp_path, ScopePolicy())
    files = {"a.py": "um\ndois\ntrês\n", "b.py": "x\ny\n"}
    context = SourceContext(revision, ("a.py", "b.py"), "x", lines_by_path=(("a.py", (2,)), ("b.py", None)))
    assert ab.context_lines(context, files) == {("a.py", 2), ("b.py", 1), ("b.py", 2)}


@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_python_target_fits_when_numbering_pushes_the_file_over_budget(tmp_path, newline):
    path = "billing.py"
    source = ("def fee():\n    return '" + "é" * 400 + "'\n"
              "def charge():\n    return len(fee())\n").replace("\n", newline)
    revision = _revision(tmp_path, {path: source})
    budget = len(source.encode("utf-8"))
    question = f"Explain charge() in {path}"
    # A larger budget must not prevent delivery of a target the bounded slice already fits.
    smaller = _excerpt(revision, path, question, budget=budget - 1)
    context = _excerpt(revision, path, question, budget=budget)
    assert context.lines == smaller.lines == (3, 4)
    assert context.size_bytes <= budget
    assert "fee" in context.text
    full = _excerpt(revision, path, question, budget=budget + 1024)
    assert "é" * 400 in full.text


def test_python_budget_retains_helper_state_when_the_initializer_does_not_fit(tmp_path):
    path = "billing.py"
    source = ("class Schedule:\n    value = '" + "x" * 1200 + "'\n"
              "registry = {'base': Schedule}\n"
              "def fee(): return registry['base'].value\n"
              "def charge(): return fee()\n")
    revision = _revision(tmp_path, {path: source})
    question = f"Explain charge() in {path}"
    budget = len(source.encode("utf-8"))
    context = _excerpt(revision, path, question, budget=budget)
    assert {3, 4, 5} <= set(context.lines)
    assert context.size_bytes <= budget
    full = _excerpt(revision, path, question, budget=budget + 1024)
    assert "class Schedule:" in full.text and "x" * 1200 in full.text


@pytest.mark.parametrize("other", ["previous = 10", "title = 'preço'", "def obsolete(): return 9"])
def test_compact_python_file_uses_the_smaller_numbered_target(tmp_path, other):
    # Omitting the blank line changes the full file from JSON to numbered text.
    # Compare the actual renderings, including their headings and line numbers.
    path = "invoice.py"
    source = f"rate = 7\n{other}\n\ndef charge(units):\n    return rate * units\n"
    revision = _revision(tmp_path, {path: source})
    question = f"Explain charge() in {path}"
    context = _excerpt(revision, path, question)
    assert _rows(context) == {1: "rate = 7", 4: "def charge(units):", 5: "    return rate * units"}
    assert context.lines == (1, 4, 5)
    assert " (alvo)\n" in context.text


def test_short_python_file_keeps_the_more_economical_complete_context(tmp_path):
    path = "invoice.py"
    source = ("rate = 7\nfrom contextlib import nullcontext\n\n"
              "def charge():\n    with nullcontext(3) as rate:\n        return rate\n")
    revision = _revision(tmp_path, {path: source})
    # The external name label makes the target more expensive in this case.
    _lean_full(_excerpt(revision, path, f"Explain charge() in {path}"), path, source)


def test_short_python_file_does_not_change_format_just_for_the_role_label(tmp_path):
    path = "invoice.py"
    source = "rate = 7\n\ndef charge(units):\n    return rate * units\n"
    revision = _revision(tmp_path, {path: source})
    _lean_full(_excerpt(revision, path, f"Explain charge() in {path}"), path, source)


@pytest.mark.parametrize(("declaration", "lookup"), [
    ("def rate(): return 7", "rate()"),
    ("class Fee: rate = 7", "Fee.rate"),
])
def test_compact_python_target_keeps_indirect_helper_evidence(tmp_path, declaration, lookup):
    path = "invoice.py"
    source = f"{declaration}\ndef price(): return {lookup}\n\ndef charge(): return price()\n"
    revision = _revision(tmp_path, {path: source})
    # The normal excerpt stops at price(). Switching to it would discard
    # a declaration used by the helper that the whole file already supplies.
    context = _excerpt(revision, path, "Explain charge() in invoice.py")
    _lean_full(context, path, source)
    assert _rows(context)[1] == declaration


def test_numbered_python_file_retains_units_when_only_a_comment_would_be_dropped(tmp_path):
    path = "invoice.py"
    source = "# Prices in cents.\nrate = 7\n\ndef charge(): return rate\n"
    revision = _revision(tmp_path, {path: source})
    context = _excerpt(revision, path, "Explain charge() in invoice.py")
    _lean_full(context, path, source)
    assert _rows(context)[1] == "# Prices in cents."


@pytest.mark.parametrize(("setup", "expression", "needed"), [
    ("items = []\nvalue = items.append(7)", "len(items)", "value = items.append(7)"),
    ("items = []\ndef fee(arg=items.append(7)): pass", "len(items)", "def fee(arg=items.append(7)): pass"),
    ("rate = 7", "globals()['rate']", "rate = 7"),
])
def test_short_excerpt_preserves_setup_outside_ordinary_name_reads(tmp_path, setup, expression, needed):
    path = "invoice.py"
    source = f"{setup}\n\ndef charge(): return {expression}\n"
    revision = _revision(tmp_path, {path: source})
    context = _excerpt(revision, path, "Explain charge() in invoice.py")
    assert needed in context.text


def test_numbered_python_file_keeps_a_reference_through_the_current_module(tmp_path):
    path = "invoice.py"
    source = "cost = 137\n\ndef charge(): return __import__(__name__).cost\n"
    revision = _revision(tmp_path, {path: source})
    context = _excerpt(revision, path, "Explain charge() in invoice.py")
    assert _rows(context)[1] == "cost = 137"


@pytest.mark.parametrize(("setup", "expression"), [
    ("fees = {'daily': []}\nview = fees['daily']\nview.append(137)", "sum(fees['daily'])"),
    ("items = []\nfees = [items]\nwrite = items.append\nwrite(137)", "sum(fees[0])"),
])
def test_python_file_keeps_the_write_to_an_item_read_through_its_container(tmp_path, setup, expression):
    path = "invoice.py"
    source = f"{setup}\n{PY_FILLER}def charge(): return {expression}\n"
    revision = _revision(tmp_path, {path: source})
    context = _excerpt(revision, path, "Explain charge() in invoice.py")
    assert list(_rows(context).values()) == [*setup.splitlines(), f"def charge(): return {expression}"]


@pytest.mark.parametrize("setup", [
    "def store(out, n): out.append(n)\nstore(fees, 137)",
    "def store(n): fees.append(n)\nstore(137)",
    "def current(): return fees\ncurrent().append(137)",
])
def test_short_python_file_keeps_the_module_call_that_initializes_fees(tmp_path, setup):
    path = "invoice.py"
    source = f"fees = []\n{setup}\ndef charge(): return sum(fees)\n"
    revision = _revision(tmp_path, {path: source})
    context = _excerpt(revision, path, "Explain charge() in invoice.py")
    _full(context, path, source)


def test_custom_item_method_named_count_can_change_the_value(tmp_path):
    path = "invoice.py"
    setup = ("class Fee:\n    def count(self, n): self.amount = n\n"
             "fees = [Fee()]\nview = fees\nview[0].count(7)\n")
    target = "def charge(): return fees[0].amount"
    revision = _revision(tmp_path, {path: setup + PY_FILLER + target + "\n"})
    context = _excerpt(revision, path, "Explain charge() in invoice.py")
    assert list(_rows(context).values()) == [*setup.splitlines(), target]


@pytest.mark.parametrize("setup", [
    "fees[1].append(7)\nsaved = sum(map(sum, fees))",
    "view = fees[1]\nview.append(7)\nsaved = sum(map(sum, fees))",
    "def store(out, n): out.append(n)\nstore(fees[1], 7)\nsaved = sum(map(sum, fees))",
])
def test_a_saved_aggregate_and_a_later_item_read_have_independent_inputs(tmp_path, setup):
    path = "invoice.py"
    start = f"fees = [[], []]\n{setup}\n"
    target = "def charge(): return saved + sum(fees[0])"
    revision = _revision(tmp_path, {path: start + "fees[1].append(300)\n" + PY_FILLER + target + "\n"})
    context = _excerpt(revision, path, "Explain charge() in invoice.py")
    assert list(_rows(context).values()) == [*start.splitlines(), target]


@pytest.mark.parametrize("write", ["fees[0].append(7)", "view = fees[0]\nview.append(7)"])
def test_snapshot_does_not_collect_other_keys_or_later_calls(tmp_path, write):
    path = "invoice.py"
    start = f"fees = [[], []]\n{write}\n"
    read = "saved = sum(fees[0])"
    target = "def charge(): return saved"
    source = start + f"fees[1].append(300)\n{read}\nfees[0].append(300)\n{PY_FILLER}{target}\n"
    revision = _revision(tmp_path, {path: source})
    context = _excerpt(revision, path, "Explain charge() in invoice.py")
    assert list(_rows(context).values()) == [*start.splitlines(), read, target]


@pytest.mark.parametrize("expression", [
    "sum(map(sum, fees))",
    "sum(sum(item) for item in fees)",
])
def test_iteration_over_the_container_keeps_the_item_alias_write(tmp_path, expression):
    path = "invoice.py"
    setup = "fees = [[]]\nview = fees[0]\nview.append(7)\n"
    target = f"def charge(): return {expression}"
    revision = _revision(tmp_path, {path: setup + PY_FILLER + target + "\n"})
    context = _excerpt(revision, path, "Explain charge() in invoice.py")
    assert list(_rows(context).values()) == [*setup.splitlines(), target]


@pytest.mark.parametrize("setup", [
    "saved = sum(fees[0]) + 1",
    "saved = 1 if not fees[0] else sum(fees[0])",
    "saved = (sum(fees[0]), 1)",
    "saved = bool(fees[0]) and sum(fees[0])",
    "def saved(total=sum(fees[0])): return total",
])
def test_item_write_remains_visible_in_a_compound_initializer_or_default(tmp_path, setup):
    path = "invoice.py"
    start = f"fees = [[], 5]\nfees[0].append(7)\n{setup}\n"
    target = "def charge(): return saved" + ("()" if setup.startswith("def") else "")
    revision = _revision(tmp_path, {path: start + "fees[0].append(300)\n" + PY_FILLER + target + "\n"})
    context = _excerpt(revision, path, "Explain charge() in invoice.py")
    assert list(_rows(context).values()) == [*start.splitlines(), target]


@pytest.mark.parametrize("setup", ["view = fees[0]\nview.append(300)", "fees[0].append(300)"])
@pytest.mark.parametrize("expression", ["fees[1]", "int(fees[1])"])
def test_reading_a_scalar_sibling_does_not_require_item_writes(tmp_path, setup, expression):
    path = "invoice.py"
    start = "fees = [[], 5]"
    target = f"def charge(): return {expression}"
    source = f"{start}\n{setup}\n{PY_FILLER}{target}\n"
    context = _excerpt(_revision(tmp_path, {path: source}), path, "Explain charge() in invoice.py")
    assert list(_rows(context).values()) == [start, target]


@pytest.mark.parametrize(("literal", "key", "change"), [
    ("[[], 5]", "0", "fees[1] = 0"),
    ("[[], 5]", "0", "fees.append([])"),
    ("{'a': [], 'b': 5}", "'a'", "fees['b'] = 0"),
    ("{'a': [], 'b': 5}", "'a'", "fees.update(c=[])"),
])
def test_changing_another_slot_does_not_detach_a_live_item(tmp_path, literal, key, change):
    path = "invoice.py"
    start = f"fees = {literal}\nview = fees[{key}]\nview.append(7)\n{change}\n"
    target = f"def charge(): return sum(fees[{key}])"
    revision = _revision(tmp_path, {path: start + PY_FILLER + target + "\n"})
    context = _excerpt(revision, path, "Explain charge() in invoice.py")
    assert list(_rows(context).values()) == [*start.splitlines(), target]


@pytest.mark.parametrize("write", ["fees[0].append(7)", "view = fees[0]\nview.append(7)"])
@pytest.mark.parametrize(("setup", "body"), [
    ("class Cart:\n    price = sum(fees[0])", "return Cart.price"),
    ("class Cart:\n    def price(self): return sum(fees[0])", "return Cart().price()"),
    ("ledger = []\nledger.extend(fees[0])", "return sum(ledger)"),
    ("ledger = []\nledger.append(sum(fees[0]))", "return sum(ledger)"),
    ("ledger = []\nif True: ledger.extend(fees[0])", "return sum(ledger)"),
    ("ledger = []\ndef fill(out, source): out.extend(source)\nfill(ledger, fees[0])", "return sum(ledger)"),
])
def test_another_initializer_can_read_the_item_before_the_target(tmp_path, write, setup, body):
    path = "invoice.py"
    start = f"fees = [[]]\n{write}\n{setup}\n"
    target = f"def charge(): {body}"
    revision = _revision(tmp_path, {path: start + PY_FILLER + target + "\n"})
    context = _excerpt(revision, path, "Explain charge() in invoice.py")
    assert list(_rows(context).values()) == [*start.splitlines(), target]


@pytest.mark.parametrize("receiver", ["fees[0]", "view"])
@pytest.mark.parametrize("later", ["fees = [[]]", "fees[0].append(300)"])
def test_target_default_sees_only_the_writes_before_its_declaration(tmp_path, receiver, later):
    path = "invoice.py"
    start = "fees = [[]]\n" + ("view = fees[0]\n" if receiver == "view" else "")
    start += f"{receiver}.append(7)\n"
    target = "def charge(total=sum(fees[0])): return total"
    revision = _revision(tmp_path, {path: start + PY_FILLER + f"{target}\n{later}\n"})
    context = _excerpt(revision, path, "Explain charge() in invoice.py")
    rows = list(_rows(context).values())
    assert all(line in rows for line in [*start.splitlines(), target])
    assert "fees[0].append(300)" not in rows


@pytest.mark.parametrize("key", [0, 1])
def test_an_item_mutation_can_consume_another_item_in_its_argument(tmp_path, key):
    path = "invoice.py"
    start = "fees = [[], []]\nfees[0].extend([5, 6])\nfees[1].append(fees[0].pop())\n"
    target = f"def charge(): return sum(fees[{key}])"
    revision = _revision(tmp_path, {path: start + PY_FILLER + target + "\n"})
    context = _excerpt(revision, path, "Explain charge() in invoice.py")
    assert list(_rows(context).values()) == [*start.splitlines(), target]


@pytest.mark.parametrize("write", [
    "daily.append(7)",
    "def load(out, amount): out.append(amount)\nload(daily, 7)",
])
@pytest.mark.parametrize(("expression", "uses_write"), [
    ("sum(rates.get('tax', ()))", True),
    ("sum(rates.get('local', rates['tax']))", True),
    ("sum(map(sum, rates.values()))", True),
    ("sum(rates.get('shipping', ()))", False),
    ("sum(rates.get('local', ()))", False),
    ("len(rates.keys())", False),
    ("int('tax' in rates)", False),
    ("int('local' not in rates)", False),
])
def test_dictionary_queries_only_keep_writes_to_observed_values(tmp_path, write, expression, uses_write):
    path = "invoice.py"
    start = "rates = {'tax': [], 'shipping': []}"
    setup = f"daily = rates['tax']\n{write}"
    target = f"def charge(): return {expression}"
    source = f"{start}\n{setup}\n{PY_FILLER}{target}\n"
    context = _excerpt(_revision(tmp_path, {path: source}), path, "Explain charge() in invoice.py")
    expected = setup.splitlines() if uses_write else []
    assert list(_rows(context).values()) == [start, *expected, target]


def test_membership_in_a_sequence_still_compares_its_item_values(tmp_path):
    path = "invoice.py"
    start = "rates = [[]]\ndaily = rates[0]\ndaily.append(7)\n"
    target = "def charge(): return int([7] in rates)"
    revision = _revision(tmp_path, {path: start + PY_FILLER + target + "\n"})
    context = _excerpt(revision, path, "Explain charge() in invoice.py")
    assert list(_rows(context).values()) == [*start.splitlines(), target]


@pytest.mark.parametrize("middle,leaf,setup,required", [
    ("return price()", "def price(n=sum(fees[0])): return n", "fees = [[]]\nfees[0].append(17)", (1, 2, 3, 4)),
    ("return price()", "def price(): return sum(fees[0])", "fees = [[]]\nfees[0].append(17)", (1, 2, 3, 4)),
    ("return len(fees)", "def len(arg): return sum(arg[0])", "fees = [[]]\nfees[0].append(17)", (1, 2, 3, 4)),
    ("return sum(fees[0]) + price([])", "def price(fees): return 0", "fees = [[]]\nfees[0].append(17)", (1, 2, 3, 4)),
    ("return price(2)", "def price(count): return count * rate", "rate = 17\nother = 99", (1, 3, 4)),
])
def test_named_return_chain_keeps_the_unique_leaf_and_its_state(tmp_path, middle, leaf, setup, required):
    path = "invoice.py"
    source = (f"{setup}\n{leaf}\ndef total(): {middle}\n" + PY_FILLER + "def charge(): return total()\n")
    context = _excerpt(_revision(tmp_path, {path: source}), path, "Explain charge() in invoice.py")
    assert context.lines == (*required, len(source.splitlines()))
    assert "FORA_DO_RECORTE" not in context.text


@pytest.mark.parametrize("declarations,middle", [
    ("def price(): return 900", "def total(price=lambda: 0): return price()"),
    ("def price(): return 900", "def total(): return (lambda price: price())(lambda: 0)"),
    ("def price(): return 900", "def total(): return False and price()"),
    ("def price(): return 900", "def total(): return price() if False else 0"),
    ("def price(): return 900", "def total(): return other.price()"),
    ("def price(): return 900", "def total(): return [price() for price in funcs]"),
    ("def price(): return 900\ndef price(): return 0", "def total(): return price()"),
    ("@register\ndef price(): return 900", "def total(): return price()"),
    ("if active:\n    def price(): return 900", "def total(price=lambda: 0): return price()"),
    ("def price(): return 900\nprice = calculate", "def total(): return price()"),
    ("def price(): return 900", "def total(): return price"),
    ("def price(): return 900", "def total(): return sum(price() for _ in ())"),
    ("def price(): return 900", "def total(): return 0 if paused else price()"),
    ("def price(): return 900", "def total(): return globals()['price']()"),
    ("def price(): return 900", "def total(): return (price := lambda: 0)()"),
])
def test_unproven_return_sites_never_pull_in_a_same_spelling_leaf(tmp_path, declarations, middle):
    path = "invoice.py"
    source = f"{declarations}\n{middle}\n" + PY_FILLER + "def charge(): return total()\n"
    context = _excerpt(_revision(tmp_path, {path: source}), path, "Explain charge() in invoice.py")
    assert middle in context.text
    assert "900" not in context.text


@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_intermediate_return_keeps_the_called_function_and_its_setup_as_one_group(tmp_path, newline):
    path = "shop/names.py"
    source = (
        "def find_key(raw):\n    return normalize(raw)\n"
        "def normalize(raw):\n    clean = strip_prefix(raw)\n    return clean.casefold()\n"
        "def strip_prefix(raw):\n    return raw.removeprefix(PREFIX)\n"
        "PREFIX = 'CÓD-'\n" + PY_FILLER
    ).replace("\n", newline)
    revision = _revision(tmp_path, {path: source})
    question = "Por que find_key() em `shop/names.py` remove CÓD-?"
    context = _excerpt(revision, path, question)
    assert context.lines == tuple(range(1, 9))
    assert "FORA_DO_RECORTE" not in context.text
    exact = _excerpt(revision, path, question, context.size_bytes)
    assert exact.text == context.text
    smaller = _excerpt(revision, path, question, context.size_bytes - 1)
    assert smaller.lines == tuple(range(1, 6))
    assert smaller.size_bytes < context.size_bytes


@pytest.mark.parametrize("middle", [
    "def normalize(raw, strip_prefix): clean = strip_prefix(raw); return clean",
    "def normalize(raw): clean = other.strip_prefix(raw); return clean",
    "def normalize(raw): clean = strip_prefix(raw); return raw",
    "def normalize(raw): clean = strip_prefix(raw); return clean if raw else None",
    "def normalize(raw): clean = strip_prefix(raw); return clean or raw",
    "def normalize(raw): clean = strip_prefix(raw); return lambda: clean",
    "def normalize(raw): clean = strip_prefix(raw); return convert(clean)",
    "def normalize(raw): clean = alias = strip_prefix(raw); return clean",
    "def normalize(raw): clean = strip_prefix(raw); clean = raw; return clean",
    "def normalize(raw): clean = unknown(raw); return strip_prefix(clean)",
    "def normalize(raw): clean = strip_prefix(raw); return [clean for clean in raw]",
])
def test_intermediate_return_requires_one_known_unshadowed_call_and_direct_use(tmp_path, middle):
    path = "names.py"
    source = ("def find_key(raw): return normalize(raw)\n" + middle + "\n"
              "def strip_prefix(raw): return raw.removeprefix('SKU-')\n"
              "def convert(raw): return raw.casefold()\n" + PY_FILLER)
    context = _excerpt(_revision(tmp_path, {path: source}), path, "Explain find_key() in names.py")
    assert middle in context.text
    assert "def strip_prefix" not in context.text and "def convert" not in context.text


def test_named_return_evidence_does_not_expand_an_unbounded_chain(tmp_path):
    path = "invoice.py"
    source = ("def third(): return 900\ndef second(): return third()\ndef first(): return second()\n"
              + PY_FILLER + "def charge(): return first()\n")
    context = _excerpt(_revision(tmp_path, {path: source}), path, "Explain charge() in invoice.py")
    assert "def first()" in context.text
    assert "900" not in context.text


@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
@pytest.mark.parametrize("caller_doc, helper_doc", [(True, False), (False, True), (True, True)])
def test_documented_return_chain_preserves_state_without_repeating_a_docstring(
        tmp_path, newline, caller_doc, helper_doc):
    path = "invoice.py"
    helper = '    """Return the current invoice total."""\n' if helper_doc else ""
    caller = '    """Compute the payable charge."""\n' if caller_doc else ""
    source = ("tax_rate = 3\n"
              "unused_rate = 47\n"
              "def price(units): return tax_rate * units\n"
              f"def total():\n{helper}    return price(2)\n"
              + PY_FILLER + f"def charge():\n{caller}    return total()\n")
    target = _revision(tmp_path, {path: source.replace("\n", newline)})
    context = _excerpt(target, path, "Explain charge() in invoice.py")
    rows = _rows(context)
    assert {1, 3, 4, len(source.splitlines())} <= rows.keys()
    assert "unused_rate" not in context.text and "FORA_DO_RECORTE" not in context.text


@pytest.mark.parametrize("setup, middle", [
    ("async def price(): return 900", "return price()"),
    ("def price(): return 900", "return other(price)"),
    ("def price(): return 900", "return price() if active else other()"),
    ("def price(): return 900", "return 0 < fee < price()"),
    ("def price(): return 900", "return (n for n in [] if price())"),
    ("def price(): return 900\ndef tax(): return 3", "return price() + tax()"),
])
def test_optional_return_dependency_requires_one_known_eager_call(tmp_path, setup, middle):
    path = "invoice.py"
    source = f"{setup}\ndef total(): {middle}\n" + PY_FILLER + "def charge(): return total()\n"
    context = _excerpt(_revision(tmp_path, {path: source}), path, "Explain charge() in invoice.py")
    assert middle in context.text
    assert "900" not in context.text


def test_unshadowed_guarded_definition_stays_with_its_condition(tmp_path):
    path = "invoice.py"
    source = ("if active:\n    def price(): return 900\ndef total(): return price()\n"
              + PY_FILLER + "def charge(): return total()\n")
    context = _excerpt(_revision(tmp_path, {path: source}), path, "Explain charge() in invoice.py")
    assert context.lines == (1, 2, 3, len(source.splitlines()))
    assert _rows(context)[1] == "if active:" and "900" in _rows(context)[2]


@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
@pytest.mark.parametrize(("initial", "action", "read", "keep"), [
    ("fees = []\nview = []", "view.append(87)", "sum(fees)", (1,)),
    ("fees = set()\nview = set()", "view.add(87)", "sum(fees)", (1,)),
    ("fees = [[2]]", "fees[0].count(87)", "len(fees)", (1,)),
    ("items = []\nfees = [items.copy()]", "list.append(items, 87)", "sum(fees[0])", (1, 2)),
    ("items = []\nfees = [items.copy()]", "put = items.append\nput(87)", "sum(fees[0])", (1, 2)),
    ("items = []\nfees = {'net': items.copy()}", "prior = items.append(87)", "sum(fees['net'])", (1, 2)),
])
@pytest.mark.parametrize("via_helper", [False, True], ids=["direct", "via-helper"])
def test_short_detached_write_fits_an_excerpt_cheaper_than_the_full_file(
        tmp_path, initial, action, read, keep, via_helper, newline):
    path = "invoice.py"
    tail = f"def price(): return {read}\ndef charge(): return price()" if via_helper else f"def charge(): return {read}"
    source = (initial + "\n" + action + "\n" + tail + "\n").replace("\n", newline)
    revision = _revision(tmp_path, {path: source})
    question = f"Explain charge() in {path}"
    full = conversation._source_json({path: source}, conversation._FULL_HEADER)
    whole_bytes = len(full.encode("utf-8"))
    lines = physical_lines(source)
    expected = (*keep, *range(len(lines) - int(via_helper), len(lines) + 1))
    for budget in (whole_bytes, 16_000):
        context = _excerpt(revision, path, question, budget=budget)
        assert context.lines == expected and context.size_bytes < whole_bytes
        assert _rows(context) == {i: lines[i - 1] for i in expected}
        assert "87" not in context.text


@pytest.mark.parametrize(("setup", "read"), [
    ("fees = []\nview = fees\nview.append(87)", "sum(fees)"),
    ("items = []\nfees = [items]\nput = items.append\nput(87)", "sum(fees[0])"),
    ("items = []\nfees = {'net': items}\nprior = items.append(87)", "sum(fees['net'])"),
    ("fees = set()\nview = fees\nview.add(87)", "sum(fees)"),
    ("fees = [[2]]\nfees[0].append(87)", "sum(fees[0])"),
])
def test_short_live_write_remains_in_the_first_question(tmp_path, setup, read):
    path = "invoice.py"
    source = f"{setup}\ndef charge(): return {read}\n"
    revision = _revision(tmp_path, {path: source})
    context = _excerpt(revision, path, question=f"Explain charge() in {path}")
    assert "87" in context.text
    assert not context.lines or tuple(_rows(context)) == tuple(range(1, len(source.splitlines()) + 1))


@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
@pytest.mark.parametrize(("setup", "read"), [
    ("rate = 7", "globals()['rate']"),
    ("rate = 7", "charge.__globals__['rate']"),
    ("cost = 7", "__import__(__name__).cost"),
    ("# Prices in cents.\nrate = 7", "rate"),
    ("class Fee: rate = 7\ndef price(): return Fee.rate", "price()"),
    ("def rate(): return 7\ndef price(): return rate()", "price()"),
    ("fees = []\ndef fee(n=fees.append(7)): pass", "len(fees)"),
    ("fees = []\nvalue = fees.append(7)", "len(fees)"),
])
def test_short_json_fallback_does_not_lose_setup_when_no_line_is_blank(tmp_path, setup, read, newline):
    path = "invoice.py"
    source = f"{setup}\ndef charge(): return {read}\n".replace("\n", newline)
    revision = _revision(tmp_path, {path: source})
    full = conversation._source_json({path: source}, conversation._FULL_HEADER)
    context = _excerpt(revision, path, question=f"Explain charge() in {path}")
    if context.lines:
        assert tuple(_rows(context).values()) == tuple(physical_lines(source))
    else:
        _full(context, path, source)
    assert context.size_bytes <= len(full.encode("utf-8"))


@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
@pytest.mark.parametrize("declaration, dependency", [
    ("from amounts import *", "price"),
    ("rate = 2; price = 4", "price"),
])
def test_a_larger_budget_keeps_the_same_unique_body_when_module_dependencies_are_unproven(
        tmp_path, newline, declaration, dependency):
    path = "receipt.py"
    source = (declaration + "\n" + "# unit conversion in euros €\n" * 18
              + f"def charge(amount):\n    return amount * {dependency}\n").replace("\n", newline)
    revision = _revision(tmp_path, {path: source})
    raw = len(source.encode("utf-8"))
    serialized = len(conversation._source_json({path: source}, conversation._FULL_HEADER).encode("utf-8"))
    question = f"Explain charge() in {path}"
    assert raw < serialized
    smaller = _excerpt(revision, path, question, budget=raw - 1)
    assert {20, 21} <= set(smaller.lines)
    for budget in (raw, raw + 1, serialized - 1):
        selected = _excerpt(revision, path, question, budget=budget)
        assert selected.size_bytes <= budget
        assert set(smaller.lines) <= set(selected.lines)
        assert _rows(selected)[21] == f"    return amount * {dependency}"
        assert dependency in selected.text
    _lean_full(_excerpt(revision, path, question, budget=serialized), path, source)


@pytest.mark.parametrize("definition", [
    "def other(): return 1",
    "def charge(): return 1\ndef charge(): return 2",
    "def charge():\n    return 1\ncharge = other",
    "def charge(): return 1\nfrom later import *",
])
def test_unproven_function_is_not_replaced_by_a_different_target_at_the_raw_file_budget(tmp_path, definition):
    path = "receipt.py"
    source = "from names import *\n" + "# historic prices\n" * 24 + definition + "\n"
    revision = _revision(tmp_path, {path: source})
    question = f"Explain charge() in {path}"
    with pytest.raises(ValueError):
        _excerpt(revision, path, question, budget=len(source.encode()))
    _lean_full(_excerpt(revision, path, question), path, source)


@pytest.mark.parametrize("setup", [
    "def apply(out=alias): out.append(39)\napply()",
    "def apply(): alias.append(39)\nrun = apply\nrun()",
    "def apply():\n    alias.extend([39])\n    alias.append(1)\napply()",
    "first = [alias.append(39)]",
    "seen = (alias.append(39),)",
    "result = alias.append(39) or 0",
    "True and alias.append(39)",
    "list(alias.append(39) for _ in [0])",
    "[alias.append(n) for n in [39]]",
    "def apply(group): group[0].append(39)\napply([alias])",
    "group = [alias]\ndef apply(): group[0].append(39)\napply()",
    "run = lambda: alias.append(39)\nrun()",
    "(lambda: alias.append(39))()",
    "list(map(alias.append, [39]))",
])
@pytest.mark.parametrize("used", [True, False], ids=["live", "independent"])
@pytest.mark.parametrize("target", ["def charge(): return sum(fees)", "base = sum(fees)\ndef charge(): return base"])
def test_short_module_keeps_only_the_setup_that_can_affect_the_sum(tmp_path, setup, used, target):
    path = "receipt.py"
    value = "fees" if used else "[]"
    source = f"fees = []\nalias = {value}\n{setup}\n{target}\n"
    revision = _revision(tmp_path, {path: source})
    question = f"Explain charge() in {path}"
    serialized = len(conversation._source_json({path: source}, conversation._FULL_HEADER).encode())
    context = _excerpt(revision, path, question, budget=serialized)
    assert context.size_bytes <= serialized
    if used:
        assert "39" in context.text
        assert not context.lines or tuple(_rows(context).values()) == tuple(physical_lines(source))
    else:
        assert "39" not in context.text and "alias" not in context.text
        assert tuple(_rows(context).values()) == ("fees = []", *target.splitlines())


@pytest.mark.parametrize("activity", [
    "def apply(out=alias): out.append(52)\napply()",
    "run = lambda: alias.append(52)\nrun()",
    "(lambda: alias.append(52))()",
    "list(map(alias.append, [52]))",
    "seen = (alias.append(52),)",
])
def test_an_indirect_write_after_the_only_snapshot_does_not_replace_it(tmp_path, activity):
    path = "receipt.py"
    source = ("fees = []\nfees.append(8)\nbase = sum(fees)\nalias = fees\n"
              f"{activity}\ndef charge(): return base\n")
    context = _excerpt(_revision(tmp_path, {path: source}), path, f"Explain charge() in {path}")
    assert tuple(_rows(context).values()) == ("fees = []", "fees.append(8)", "base = sum(fees)",
                                              "def charge(): return base")


@pytest.mark.parametrize("setup", [
    "alias = prices\nrecords = alias\nlist(map(records.append, [29]))",
    "alias = prices\ndef collect(): alias.append(29)\nrun = collect\nrun()",
    "alias = prices\n(lambda: alias.append(29))()",
    "alias = prices\nsaved = [alias.append(29)]",
])
def test_preserve_an_indirect_write_even_when_the_omitted_statements_are_long(tmp_path, setup):
    path = "receipt.py"
    source = f"prices = [1]\n{setup}\ndef charge(): return sum(prices)\n"
    context = _excerpt(_revision(tmp_path, {path: source}), path, f"Explain charge() in {path}")
    assert "29" in context.text
    assert not context.lines or tuple(_rows(context).values()) == tuple(physical_lines(source))


@pytest.mark.parametrize("container,slot", [("[[]]", "0"), ("{'tax': []}", "'tax'")])
@pytest.mark.parametrize("operation", ["len(row) * 0", "0 * len(row)", "7 + (0 * bool(row))"])
@pytest.mark.parametrize("via_helper", [False, True])
def test_zero_weight_on_builtin_size_preserves_the_lookup_without_unrelated_writes(
    tmp_path, container, slot, operation, via_helper,
):
    path = "basket.py"
    calculation = operation.replace("row", f"fees[{slot}]")
    name = "total" if via_helper else "charge"
    source = (f"fees = {container}\nview = fees[{slot}]\nview.append(23)\n" + PY_FILLER
              + f"def {name}(): return {calculation}\n")
    if via_helper:
        source += "def charge(): return total()\n"
    context = _excerpt(_revision(tmp_path, {path: source}), path, f"Explain charge() in {path}")
    rows = _rows(context)
    assert rows[1] == f"fees = {container}"
    assert any(calculation in row for row in rows.values())
    assert 2 not in rows and 3 not in rows


@pytest.mark.parametrize("expression,params", [
    ("len(fees[0])", ""),
    ("bool(fees[0])", ""),
    ("len(fees[0]) * rate", "rate=1"),
    ("len(fees[0]) * 1", ""),
    ("1 - len(fees[0])", ""),
    ("sum(fees[0][0]) + 0 * len(fees[0])", ""),
    ("len(fees[0]) * 0 + sum(fees[0][0])", ""),
    ("len(fees[0]) * 0", "len"),
    ("0 * bool(fees[0])", "bool"),
    ("len(fees[0]) * 0", "*, len"),
    ("0 * measure(fees[0])", "measure"),
    ("[0] * len(fees[0])", ""),
    ("0 * len(fees[0].pop())", ""),
    ("len(fees[0][0]) * 0", ""),
])
def test_nonzero_weights_shadowed_functions_and_deeper_lookups_keep_writes(tmp_path, expression, params):
    path = "basket.py"
    source = ("fees = [[]]\nview = fees[0]\nview.append([23])\n" + PY_FILLER
              + f"def charge({params}): return {expression}\n")
    revision = _revision(tmp_path, {path: source})
    rows = _rows(_excerpt(revision, path, f"Explain charge() in {path}"))
    assert rows[2] == "view = fees[0]" and rows[3] == "view.append([23])"


@pytest.mark.parametrize("fn", ["len", "bool"])
@pytest.mark.parametrize("collection,root,member", [("[[[]]]", "0", "0"), ("{'mon': {'fee': []}}", "'mon'", "'fee'")])
def test_size_of_a_nested_container_uses_its_direct_writes_only(tmp_path, fn, collection, root, member):
    path = "basket.py"
    source = (f"fees = {collection}\nline = fees[{root}][{member}]\nline.append(13)\n" + PY_FILLER
              + f"def charge(): return {fn}(fees[{root}])\n")
    revision = _revision(tmp_path, {path: source})
    rows = _rows(_excerpt(revision, path, f"Explain charge() in {path}"))
    assert rows[1] == f"fees = {collection}"
    assert 2 not in rows and 3 not in rows


@pytest.mark.parametrize("call", ["len(fees[0])", "bool(fees[0])"])
def test_size_of_a_nested_container_keeps_changes_to_its_own_length(tmp_path, call):
    path = "basket.py"
    source = "fees = [[[]]]\nrow = fees[0]\nrow.clear()\n" + PY_FILLER + f"def charge(): return {call}\n"
    rows = _rows(_excerpt(_revision(tmp_path, {path: source}), path, f"Explain charge() in {path}"))
    assert rows[2] == "row = fees[0]" and rows[3] == "row.clear()"
