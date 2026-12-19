"""Exercise target recognition beside the cited file and routing of qualified symbols by file suffix."""
import json

import pytest

from anaconda_harness import conversation, cross_file
from anaconda_harness.slicing import physical_lines
from anaconda_harness.conversation import Revision
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.policy import ScopePolicy


FILLER = "".join(f"// linha alheia {i} FORA_DO_RECORTE\n" for i in range(40))
PY_FILLER = FILLER.replace("//", "#")


@pytest.mark.parametrize(("question", "expected"), [
    ("Por que `calcular_frete` em `loja/frete.py` cobra a mais?", (("loja/frete.py",), ("calcular_frete",))),
    ("`Agenda::proximo` (`agenda/agenda.rs`) devolve o item errado.", (("agenda/agenda.rs",), ("Agenda.proximo",))),
    ("`Estoque.Reservar` em `estoque.go` aceita quantidade negativa?", (("estoque.go",), ("Estoque.Reservar",))),
    ("Em `src/painel.ts`: `Painel.render` repete linhas.", (("src/painel.ts",), ("Painel.render",))),
    ("Veja a função `normalizar` do arquivo `util/texto.py`.", (("util/texto.py",), ("normalizar",))),
    ("`Conta.saldo` em `src/Conta.java` arredonda?", (("src/Conta.java",), ("Conta.saldo",))),
    ("`soma()` em `mat/soma.py` erra?", (("mat/soma.py",), ("soma",))),
])
def test_identifier_beside_the_cited_file_is_the_target(question, expected):
    assert conversation._question_target(question) == expected


def test_type_beside_the_file_yields_to_its_qualified_method_in_the_question():
    question = "`Fila` em `fila/fila.rs`: quando `Fila::retirar` esvazia, o tamanho fica errado."
    assert conversation._question_target(question) == (("fila/fila.rs",), ("Fila.retirar",))


def test_identifier_beside_the_file_wins_over_incidental_calls():
    question = "Por que `aplicar_desconto` em `vendas/pedido.py` faz o total() ficar menor?"
    assert conversation._question_target(question) == (("vendas/pedido.py",), ("aplicar_desconto",))


@pytest.mark.parametrize("question", [
    "Compare `rotulo` e depois `src/a.py`.",
    "Confira obj.`rotulo` em `src/a.py`.",
    "Confira `rotulo` `src/a.py`.",
    "Confira `Tipo::metodo` em `src/A.java`.",
    "Confira `a.b.c` em `src/a.py`.",
])
def test_unrelated_or_invalid_quoted_names_are_not_targets(question):
    assert conversation._question_target(question)[1] == ()


def test_identifier_beside_one_of_two_files_is_ignored():
    question = "Compare `calcular` em `a.py` com `b.py`."
    assert conversation._question_target(question) == (("a.py", "b.py"), ())


def _revision(tmp_path, files):
    repo = tmp_path / "repo"
    commit = fixture_repository(repo, files, "Roteamento de alvo")
    return Revision(repo, repo, commit, ".", tmp_path / "profile", ScopePolicy())


def _context(revision, question, budget=16_000):
    return conversation._build_context(revision, budget, conversation._question_target(question))


def _is_full(context, path, source):
    if context.lines == ():
        return json.loads(context.text.splitlines()[-1]) == {path: source}
    # The full-file fallback retains comments and skips structural lines.
    rows = cross_file.lean_rows(path, source, dict(enumerate(physical_lines(source), 1)), keep_comments=True)
    return context.lines == tuple(rows) and " (arquivo)\n" in context.text


PY_PATH = "loja/pedido.py"
PY_SOURCE = "class Pedido:\n    def total(self):\n        return 1\n" + PY_FILLER


def _spy_python(monkeypatch, rows):
    calls = []

    def variants(source, name, budget):
        calls.append(name)
        return rows, rows, rows, rows, []

    monkeypatch.setattr("anaconda_harness.target_context._conversation_source_variants", variants)
    return calls


def test_python_qualified_method_goes_to_the_python_slicer(tmp_path, monkeypatch):
    calls = _spy_python(monkeypatch, {1: "class Pedido:", 2: "    def total(self):", 3: "        return 1"})
    context = _context(_revision(tmp_path, {PY_PATH: PY_SOURCE}), f"`Pedido.total` em `{PY_PATH}` soma errado?")
    assert calls == ["Pedido.total"]
    assert context.lines == (1, 2, 3) and "FORA_DO_RECORTE" not in context.text


def test_python_qualified_method_without_proof_sends_the_whole_file(tmp_path, monkeypatch):
    calls = _spy_python(monkeypatch, {})
    context = _context(_revision(tmp_path, {PY_PATH: PY_SOURCE}), f"`Pedido.total` em `{PY_PATH}` soma errado?")
    assert calls == ["Pedido.total"] and _is_full(context, PY_PATH, PY_SOURCE)


def test_python_unknown_plain_name_beside_the_file_sends_the_whole_file(tmp_path):
    context = _context(_revision(tmp_path, {PY_PATH: PY_SOURCE}), f"`LIMITE` em `{PY_PATH}` é usado?")
    assert _is_full(context, PY_PATH, PY_SOURCE)


TS_PATH = "src/painel.ts"
TS_SOURCE = "export class Painel {\n  render() { return 1; }\n}\n" + FILLER


@pytest.mark.parametrize("rows", [{1: "export class Painel {", 2: "  render() { return 1; }", 3: "}"}, {}])
def test_typescript_qualified_method_goes_to_the_typescript_slicer(tmp_path, monkeypatch, rows):
    calls = []

    def variants(source, path, name, root, relevant=False):
        calls.append((path, name))
        return rows, rows, rows

    monkeypatch.setattr("anaconda_harness.target_context.typescript_excerpt_variants", variants)
    context = _context(_revision(tmp_path, {TS_PATH: TS_SOURCE}), f"`Painel.render` em `{TS_PATH}` repete?")
    assert calls == [(TS_PATH, "Painel.render")]
    if rows:
        assert context.lines == (1, 2)  # C4 omits the standalone closing brace.
    else:
        assert _is_full(context, TS_PATH, TS_SOURCE)


RS_PATH = "agenda/agenda.rs"
RS_SOURCE = "struct Agenda;\nimpl Agenda {\n    fn proximo(&self) -> u32 { 1 }\n}\n" + FILLER


@pytest.mark.parametrize("rows", [{1: "struct Agenda;", 2: "impl Agenda {", 3: "    fn proximo(&self) -> u32 { 1 }", 4: "}"}, {}])
def test_rust_qualified_method_goes_to_the_rust_slicer(tmp_path, monkeypatch, rows):
    calls = []

    def excerpt(source, name, root):
        calls.append(name)
        return rows

    monkeypatch.setattr("anaconda_harness.target_context.rust_excerpt", excerpt)
    context = _context(_revision(tmp_path, {RS_PATH: RS_SOURCE}), f"`Agenda::proximo` (`{RS_PATH}`) devolve?")
    assert calls == ["Agenda.proximo"]
    if rows:
        assert context.lines == (1, 2, 3)  # C4 omits the standalone closing brace.
    else:
        assert _is_full(context, RS_PATH, RS_SOURCE)


GO_PATH = "estoque/estoque.go"
GO_SOURCE = "package estoque\ntype Estoque struct{}\nfunc (e *Estoque) Reservar() int { return 1 }\n" + FILLER


def test_go_receiver_method_beside_the_file_goes_to_the_go_slicer(tmp_path, monkeypatch):
    calls = []
    rows = {2: "type Estoque struct{}", 3: "func (e *Estoque) Reservar() int { return 1 }"}

    def variants(source, name, root):
        calls.append(name)
        return rows, rows

    monkeypatch.setattr("anaconda_harness.target_context.go_excerpt_variants", variants)
    context = _context(_revision(tmp_path, {GO_PATH: GO_SOURCE}), f"`Estoque.Reservar` em `{GO_PATH}` falha?")
    assert calls == ["Estoque.Reservar"] and context.lines == (2, 3)


JAVA_PATH = "src/Conta.java"
JAVA_SOURCE = "class Conta {\n    int saldo() { return 1; }\n}\n" + FILLER


def _spy_java(monkeypatch, spans):
    calls = []

    def find_methods(files, names, _root):
        calls.append(tuple(names))
        return {path: ({names[0]: spans} if spans else {}) for path in files if path.endswith(".java")}

    monkeypatch.setattr("anaconda_harness.java_context.find_methods", find_methods)
    return calls


def test_java_qualified_method_keeps_the_java_route(tmp_path, monkeypatch):
    calls = _spy_java(monkeypatch, [(1, 3)])
    context = _context(_revision(tmp_path, {JAVA_PATH: JAVA_SOURCE}), f"`Conta.saldo` em `{JAVA_PATH}` arredonda?")
    assert calls == [("Conta.saldo",)] and context.lines == (1, 2)  # C4 omits the standalone closing brace.


@pytest.mark.parametrize("symbol", ["Conta.extrato", "limite", "Conta"])
def test_java_name_beside_the_file_that_is_not_a_method_sends_the_whole_file(tmp_path, monkeypatch, symbol):
    _spy_java(monkeypatch, [])
    context = _context(_revision(tmp_path, {JAVA_PATH: JAVA_SOURCE}), f"`{symbol}` em `{JAVA_PATH}` é usado?")
    assert _is_full(context, JAVA_PATH, JAVA_SOURCE)


@pytest.mark.parametrize(("question", "error"), [
    (f"O método `limite` em `{JAVA_PATH}` é usado?", "ausente nos arquivos citados"),
    (f"`limite()` em `{JAVA_PATH}` é usado?", "ausente nos arquivos citados"),
    (f"O método `Conta.extrato` em `{JAVA_PATH}` arredonda?", "Método Java qualificado ausente"),
])
def test_java_labeled_or_called_missing_method_keeps_the_error(tmp_path, monkeypatch, question, error):
    _spy_java(monkeypatch, [])
    with pytest.raises(ValueError, match=error):
        _context(_revision(tmp_path, {JAVA_PATH: JAVA_SOURCE}), question)


def test_go_unproven_method_beside_the_file_sends_the_whole_file(tmp_path, monkeypatch):
    monkeypatch.setattr("anaconda_harness.target_context.go_excerpt_variants", lambda source, name, root: ({}, {}))
    context = _context(_revision(tmp_path, {GO_PATH: GO_SOURCE}), f"`Estoque.Inexistente` em `{GO_PATH}` falha?")
    assert _is_full(context, GO_PATH, GO_SOURCE)


def test_mixed_java_and_python_reference_keeps_the_java_route(tmp_path, monkeypatch):
    calls = _spy_java(monkeypatch, [(1, 3)])
    files = {JAVA_PATH: JAVA_SOURCE, "ref/conta.py": "def saldo():\n    return 1\n"}
    question = f"Porte o método `Conta.saldo` de `{JAVA_PATH}` conforme `ref/conta.py`."
    context = _context(_revision(tmp_path, files), question)
    assert calls == [("Conta.saldo",)]
    assert context.paths == (JAVA_PATH, "ref/conta.py") and context.reference_paths == ("ref/conta.py",)


def test_uncited_java_method_runs_the_parser_once_on_the_only_file_that_can_declare_it(tmp_path, monkeypatch):
    calls = []

    def find_methods(files, names, _root):
        calls.append((tuple(files), tuple(names)))
        return {path: ({names[0]: [(1, 3)]} if names[0] in source else {}) for path, source in files.items()}

    monkeypatch.setattr("anaconda_harness.java_context.find_methods", find_methods)
    files = {JAVA_PATH: JAVA_SOURCE, "src/Outro.java": "class Outro {}\n" + FILLER}
    context = _context(_revision(tmp_path, files), "Por que saldo() arredonda?")
    assert calls == [((JAVA_PATH,), ("saldo",))] and context.lines == (1, 2)  # C4 omits the standalone closing brace.


def test_uncited_java_method_named_in_several_files_keeps_the_batch_lookup(tmp_path, monkeypatch):
    calls = []

    def find_methods(files, names, _root):
        calls.append(tuple(files))
        return {path: ({names[0]: [(1, 3)]} if path == JAVA_PATH else {}) for path in files}

    monkeypatch.setattr("anaconda_harness.java_context.find_methods", find_methods)
    files = {JAVA_PATH: JAVA_SOURCE, "src/Outro.java": "class Outro { int saldo; }\n" + FILLER}
    _context(_revision(tmp_path, files), "Por que saldo() arredonda?")
    assert [sorted(files) for files in calls] == [[JAVA_PATH, "src/Outro.java"], [JAVA_PATH]]


_RECEIPTS = (
    "def charge():\n    return -1\n\n"
    "class Invoice:\n    def charge(self):\n        return 7\n\n"
    "class Quote:\n    def charge(self):\n        return 11\n"
    + PY_FILLER
)


@pytest.mark.parametrize("question", [
    "Explain Invoice.charge() in billing.py",
    "In `billing.py`, why is Invoice.charge() here?",
    "Explain `Invoice.charge()` in billing.py",
])
def test_python_method_call_keeps_its_owner_beside_a_file(tmp_path, question):
    revision = _revision(tmp_path, {"billing.py": _RECEIPTS})
    context = _context(revision, question)
    assert context.lines == (4, 5, 6)


def test_switching_python_owners_requires_new_evidence_and_approval(tmp_path, monkeypatch):
    revision = _revision(tmp_path, {"billing.py": _RECEIPTS})
    scope = conversation.GitScope(revision.root, ".", revision.profile)
    settings = conversation.ChatSettings()
    chat = conversation.Conversation()
    approvals = []
    prompts = []

    def capture(prompt, settings, *, authorized=False, data_dir=None):
        assert authorized
        prompts.append(prompt)
        return "Local answer.", None, {}

    monkeypatch.setattr(conversation.Prompt, "submit", capture)
    for owner in ("Invoice", "Quote"):
        chat.ask(f"Explain {owner}.charge() in billing.py", settings, scope,
                 confirm=lambda context: approvals.append(context.lines) or True)

    assert approvals == [(4, 5, 6), (8, 9, 10)]
    assert [prompt.sources.lines for prompt in prompts] == approvals
    assert "Invoice" not in prompts[1].text

    with pytest.raises(conversation.Cancelled):
        chat.ask("Explain Invoice.charge() in billing.py", settings, scope, confirm=lambda _: False)
    assert len(prompts) == 2 and not chat.approved


@pytest.mark.parametrize(("path", "target"), [
    ("billing.py", "charge()"), ("billing.py", "billing.charge()"), ("Billing.py", "Billing.charge()"),
])
def test_python_function_call_can_still_name_the_cited_module(tmp_path, path, target):
    revision = _revision(tmp_path, {path: _RECEIPTS})
    assert _context(revision, f"Explain {target} in {path}").lines == (1, 2)


def test_python_traceback_call_is_not_an_explicit_method_request():
    trace = '  File "billing.py", line 2, in charge\n    Invoice.charge()\nValueError'
    assert conversation._question_target(trace)[1] == ()
