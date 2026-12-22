"""R5: targets implied by the question (no cited file, trace frames, named callers) and leaner whole files.

Synthetic fixtures in Python, Java, TypeScript, Rust and Go; every implied target must be unique in the scope.
"""
import json
import time

import pytest

from anaconda_harness import conversation, question_focus
from anaconda_harness.conversation import Revision
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.policy import ScopePolicy


FILLER = "".join(f"// linha alheia {i} FORA_DO_RECORTE\n" for i in range(40))
PY_FILLER = FILLER.replace("//", "#")


def _revision(tmp_path, files, scope=".", include_config=False):
    tmp_path.mkdir(parents=True, exist_ok=True)
    repo = tmp_path / "repo"
    commit = fixture_repository(repo, files, "R5")
    return Revision(repo, repo, commit, scope, tmp_path / "profile", ScopePolicy(), include_config=include_config)


def _context(revision, question, budget=16_000):
    return conversation._build_context(revision, budget, conversation._question_target(question), question=question)


def _plan_route(context):
    """The no-target route sends whole planned files without line numbers."""
    return context.lines == () and all(rows is None for _, rows in context.lines_by_path)


def _lines(context, path):
    return dict(context.lines_by_path)[path]


# --- Class 1: symbol named without a cited file ---

PY_REQUEST = ("class Pedido:\n    def __init__(self):\n        self.itens = []\n\n"
             "    def fechar(self):\n        return sum(self.itens)\n" + PY_FILLER)
PY_OTHER_SAMPLE = "def frete(peso):\n    return peso * 2\n" + PY_FILLER


def test_python_type_dot_method_without_backticks_is_the_target(tmp_path):
    revision = _revision(tmp_path, {"loja/pedido.py": PY_REQUEST, "loja/outro.py": PY_OTHER_SAMPLE})
    context = _context(revision, "Pedido.fechar não soma o frete")
    assert context.paths[0] == "loja/pedido.py" and "loja/outro.py" not in context.paths
    assert 5 in _lines(context, "loja/pedido.py") and "FORA_DO_RECORTE" not in context.text


RS_QUEUE = ("pub struct Fila { itens: Vec<u32> }\n\nimpl Fila {\n    pub fn drenar(&mut self) -> u32 {\n"
           "        self.itens.pop().unwrap()\n    }\n}\n" + FILLER)
RS_OTHER = "pub fn outro() -> u32 {\n    1\n}\n" + FILLER


def test_rust_type_path_method_is_the_target(tmp_path):
    pytest.importorskip("tree_sitter_rust")  # slicer needs the grammar; runs in the native CI step
    revision = _revision(tmp_path, {"src/fila.rs": RS_QUEUE, "src/outro.rs": RS_OTHER})
    context = _context(revision, "Fila::drenar trava com fila vazia")
    assert context.paths[0] == "src/fila.rs" and "src/outro.rs" not in context.paths
    assert 4 in _lines(context, "src/fila.rs") and "FORA_DO_RECORTE" not in context.text


GO_REQUEST = ("package loja\n\ntype Pedido struct{ n int }\n\nfunc (p Pedido) Fechar() int {\n\treturn p.n\n}\n\n"
             "func (p *Pedido) Abrir() int {\n\treturn p.n + 1\n}\n" + FILLER)
GO_OTHER = "package loja\n\nfunc Outro() int {\n\treturn 2\n}\n" + FILLER


@pytest.mark.parametrize(("question", "line"), [
    ("Pedido.Fechar devolve zero", 5),   # Value receiver.
    ("Pedido.Abrir devolve zero", 9),    # Pointer receiver.
])
def test_go_method_with_value_or_pointer_receiver_is_the_target(tmp_path, question, line):
    pytest.importorskip("tree_sitter_go")  # slicer needs the grammar; runs in the native CI step
    revision = _revision(tmp_path, {"loja/pedido.go": GO_REQUEST, "loja/outro.go": GO_OTHER})
    context = _context(revision, question)
    assert context.paths[0] == "loja/pedido.go" and line in _lines(context, "loja/pedido.go")
    assert "FORA_DO_RECORTE" not in context.text


TS_REQUEST = ("export function fecharPedido(itens: number[]): number {\n  let total = 0;\n"
             "  for (const i of itens) { total += i; }\n  return 0;\n}\n" + FILLER)
TS_OTHER = "export function outro(): number {\n  return 1;\n}\n" + FILLER


@pytest.mark.parametrize("question", [
    "o fechar_pedido devolve zero",          # snake contra camel
    "FECHAR_PEDIDO devolve zero",            # Different case
    "o `fecharPedio` devolve zero",          # A typo enclosed in backticks.
])
def test_typescript_name_with_other_casing_or_small_typo_is_the_target(tmp_path, question):
    pytest.importorskip("tree_sitter_typescript")  # slicer needs the grammar; runs in the native CI step
    revision = _revision(tmp_path, {"src/pedido.ts": TS_REQUEST, "src/outro.ts": TS_OTHER})
    context = _context(revision, question)
    assert context.paths[0] == "src/pedido.ts" and 1 in _lines(context, "src/pedido.ts")
    assert "src/outro.ts" not in context.paths


JAVA_REQUEST = ("package app;\n\npublic class Pedido {\n    int frete;\n\n    int fechar() {\n"
               "        return frete;\n    }\n}\n" + FILLER)
JAVA_OTHER = "package app;\n\npublic class Outro {\n    int x() {\n        return 1;\n    }\n}\n" + FILLER


def _spy_java(monkeypatch):
    calls = []

    def find_methods(files, names, _root):
        calls.append(tuple(names))
        return {path: ({names[0]: [(6, 8)]} if path.endswith("Pedido.java") else {}) for path in files}

    monkeypatch.setattr("anaconda_harness.java_context.find_methods", find_methods)
    return calls


def test_java_type_dot_method_without_file_goes_to_the_java_route(tmp_path, monkeypatch):
    calls = _spy_java(monkeypatch)
    revision = _revision(tmp_path, {"src/app/Pedido.java": JAVA_REQUEST, "src/app/Outro.java": JAVA_OTHER})
    context = _context(revision, "Pedido.fechar não soma o frete")
    assert ("Pedido.fechar",) in calls
    assert context.paths[0] == "src/app/Pedido.java" and "FORA_DO_RECORTE" not in context.text


def test_ambiguous_name_keeps_the_current_route(tmp_path):
    twin = "def fechar_pedido():\n    return 1\n"
    revision = _revision(tmp_path, {"a/x.py": twin, "b/y.py": twin})
    assert _plan_route(_context(revision, "o fechar_pedido devolve zero"))


def test_plain_prose_word_is_not_a_target(tmp_path):
    revision = _revision(tmp_path, {"loja/pedido.py": "def total():\n    return 1\n" + PY_FILLER,
                                    "loja/outro.py": PY_OTHER_SAMPLE})
    assert _plan_route(_context(revision, "o total está errado"))


def test_named_definitions_rejects_ambiguity_and_keeps_mention_order():
    found = question_focus.definitions("a.py", "def fechar_pedido():\n    pass\n\ndef somar_itens():\n    pass\n")
    named = question_focus.named_definitions("somar_itens quando fechar_pedido roda", found)
    assert [d.name for d in named] == ["somar_itens", "fechar_pedido"]
    twice = found + question_focus.definitions("b.py", "def fechar_pedido():\n    pass\n")
    assert question_focus.named_definitions("o fechar_pedido", twice) == ()


# --- Stack frames and file:line ---

PY_TRACE_APP = ("from loja.pedido import total\n\n\ndef checkout(itens):\n    valor = total(itens)\n"
                "    return valor * 2\n" + PY_FILLER)
PY_TRACE_LIB = "def total(itens):\n    soma = 0\n    return soma / len(itens)\n" + PY_FILLER


def test_python_traceback_targets_the_innermost_function_and_keeps_the_caller_frame(tmp_path):
    revision = _revision(tmp_path, {"loja/app.py": PY_TRACE_APP, "loja/pedido.py": PY_TRACE_LIB})
    question = ('Traceback (most recent call last):\n  File "loja/app.py", line 5, in checkout\n'
                '  File "loja/pedido.py", line 3, in total\nZeroDivisionError: division by zero')
    context = _context(revision, question)
    assert context.paths[0] == "loja/pedido.py" and {1, 3} <= set(_lines(context, "loja/pedido.py"))
    assert "loja/app.py" in context.paths and 5 in _lines(context, "loja/app.py")
    assert "FORA_DO_RECORTE" not in context.text


def test_java_stack_frame_targets_the_method(tmp_path, monkeypatch):
    calls = _spy_java(monkeypatch)
    revision = _revision(tmp_path, {"src/app/Pedido.java": JAVA_REQUEST, "src/app/Outro.java": JAVA_OTHER})
    question = "Exception in thread main java.lang.NullPointerException\n  at app.Pedido.fechar(Pedido.java:7)"
    context = _context(revision, question)
    assert ("Pedido.fechar",) in calls and context.paths[0] == "src/app/Pedido.java"
    assert "FORA_DO_RECORTE" not in context.text


def test_rust_panic_location_targets_the_function(tmp_path):
    pytest.importorskip("tree_sitter_rust")  # slicer needs the grammar; runs in the native CI step
    revision = _revision(tmp_path, {"src/fila.rs": RS_QUEUE, "src/outro.rs": RS_OTHER})
    context = _context(revision, "thread 'main' panicked at src/fila.rs:5:30:\ncalled `Option::unwrap()` on a `None` value")
    assert context.paths[0] == "src/fila.rs" and 4 in _lines(context, "src/fila.rs")
    assert "FORA_DO_RECORTE" not in context.text


def test_go_panic_frame_targets_the_method(tmp_path):
    pytest.importorskip("tree_sitter_go")  # slicer needs the grammar; runs in the native CI step
    revision = _revision(tmp_path, {"loja/pedido.go": GO_REQUEST, "loja/outro.go": GO_OTHER})
    question = "panic: runtime error\n\nloja.(*Pedido).Abrir(...)\n\t/home/u/proj/loja/pedido.go:10 +0x1d"
    context = _context(revision, question)
    assert context.paths[0] == "loja/pedido.go" and 9 in _lines(context, "loja/pedido.go")
    assert "FORA_DO_RECORTE" not in context.text


TS_PANEL = ("export class Painel {\n  linhas: string[] = [];\n  render(): string {\n"
             "    return this.linhas.join('');\n  }\n}\n" + FILLER)


def test_typescript_stack_line_targets_the_method(tmp_path):
    pytest.importorskip("tree_sitter_typescript")  # slicer needs the grammar; runs in the native CI step
    revision = _revision(tmp_path, {"src/painel.ts": TS_PANEL, "src/outro.ts": TS_OTHER})
    context = _context(revision, "TypeError: x is undefined\n    at Painel.render (src/painel.ts:4:23)")
    assert context.paths[0] == "src/painel.ts" and 3 in _lines(context, "src/painel.ts")
    assert "FORA_DO_RECORTE" not in context.text


def test_frame_outside_any_function_keeps_the_whole_file_route(tmp_path):
    revision = _revision(tmp_path, {"loja/pedido.py": "X = 1\n" + PY_TRACE_LIB})
    context = _context(revision, "erro em loja/pedido.py:1")
    assert context.paths == ("loja/pedido.py",) and "FORA_DO_RECORTE" in context.text


# --- Class 5: caller named in the question ---

GO_DISPATCHER = ("package envio\n\ntype Despachante struct{ f Fabrica }\n\n"
                  "func (d *Despachante) Enviar(c string) {\n\tn := d.f.Criar(c)\n\tif n == nil {\n"
                  "\t\tn = Nulo{}\n\t}\n\tn.Enviar()\n}\n" + FILLER)
GO_FACTORY = ("package envio\n\ntype Fabrica struct{}\n\nfunc (f Fabrica) Criar(c string) Notificador {\n"
              "\tvar s *SMS\n\treturn s\n}\n" + FILLER)


def test_go_other_symbol_named_in_the_question_is_sent_with_the_target(tmp_path):
    pytest.importorskip("tree_sitter_go")  # slicer needs the grammar; runs in the native CI step
    revision = _revision(tmp_path, {"envio/despachante.go": GO_DISPATCHER, "envio/fabrica.go": GO_FACTORY})
    context = _context(revision, "Despachante.Enviar não cai no fallback quando Fabrica.Criar devolve SMS nulo")
    assert context.paths[0] == "envio/despachante.go" and 5 in _lines(context, "envio/despachante.go")
    assert "envio/fabrica.go" in context.paths and {5, 7} <= set(_lines(context, "envio/fabrica.go"))
    assert "FORA_DO_RECORTE" not in context.text


PY_CALLER = ("from loja.pedido import total\n\n\ndef checkout(itens):\n    x = 1\n    y = 2\n    z = 3\n"
             "    a = 4\n    b = 5\n    c = 6\n    valor = total(itens)\n    if valor < 0:\n        valor = 0\n"
             "    return valor\n" + PY_FILLER)


def test_python_caller_named_in_the_question_sends_its_call_site(tmp_path):
    revision = _revision(tmp_path, {"loja/app.py": PY_CALLER, "loja/pedido.py": PY_TRACE_LIB})
    context = _context(revision, "`total` divide por zero quando `checkout` recebe lista vazia")
    assert context.paths[0] == "loja/pedido.py"
    sent = set(_lines(context, "loja/app.py"))
    assert {4, 11, 12, 13, 14} <= sent and not {5, 6, 7} & sent


@pytest.mark.parametrize("body, is_call", [
    ("\n    return totalPedido()\n", True),
    (" return totalPedido() ", True),
    ("\n    return 2 // totalPedido()\n", False),
    (' return len("totalPedido()") ', False),
    ("\n    /* totalPedido() */ return 2\n", False),
])
def test_go_named_caller_ignores_spelling_in_comments_and_strings(tmp_path, body, is_call):
    pytest.importorskip("tree_sitter_go")
    target = "envio/pedido.go"
    caller = "envio/caixa.go"
    revision = _revision(tmp_path, {
        target: "package envio\nfunc totalPedido() int {\n    return 17\n}\n" + FILLER,
        caller: f"package envio\nfunc fecharCaixa() int {{{body}}}\n",
    })
    context = _context(revision, f"Confira totalPedido() em {target} para fecharCaixa")
    assert context.paths == ((target, caller) if is_call else (target,))


def test_go_caller_keeps_raw_strings_but_not_standalone_comments(tmp_path):
    pytest.importorskip("tree_sitter_go")
    target, caller = "envio/pedido.go", "envio/caixa.go"
    revision = _revision(tmp_path, {
        target: "package envio\nfunc totalPedido(s string) int {\n    return len(s)\n}\n" + FILLER,
        caller: ("package envio\nfunc fecharCaixa() int {\n    n := totalPedido(`itens\n// literal\n`)\n"
                 "    // observação\n    return n // quantidade\n}\n"),
    })
    context = _context(revision, f"Confira totalPedido() em {target} para fecharCaixa")
    assert dict(context.lines_by_path)[caller] == (2, 3, 4, 5, 7, 8)
    assert "// literal" in context.text and "// quantidade" in context.text and "// observação" not in context.text


# --- Classs 2 e 7: whole files are lean and bring their dependencies ---

PY_RUN = "from a.conv import to_rows\n\n\ndef main(data):\n    return total(to_rows(data))\n\n\ndef total(rows):\n    return len(rows)\n"
PY_OTHER = "def outro():\n\n    return 1\n"
PY_CONV = ("def to_rows(xs):\n    return [_row(x) for x in xs]\n\n\ndef _row(x):\n"
           "    return {\"precoUnit\": x.preco}\n\n\ndef alheio():\n    return 'FORA_DO_RECORTE'\n")


def test_several_cited_files_are_numbered_lean_and_bring_their_dependencies(tmp_path):
    revision = _revision(tmp_path, {"a/run.py": PY_RUN, "a/other.py": PY_OTHER, "a/conv.py": PY_CONV})
    context = _context(revision, "Compare `a/run.py` com `a/other.py`: o preço sai errado")
    assert context.paths[:2] == ("a/other.py", "a/run.py") and "a/conv.py" in context.paths
    assert 2 not in _lines(context, "a/run.py")             # Blank line excluded
    assert {1, 2, 5, 6} <= set(_lines(context, "a/conv.py"))  # to_rows e o helper _row
    assert "FORA_DO_RECORTE" not in context.text
    base = context.fallback_context
    assert base is not None and "a/conv.py" not in base.paths and conversation._within_confirmed(base, context)


GO_MAIN = "package cmd\n\nfunc main() {\n\tx := NovoX()\n\tx.Rodar()\n}\n"
GO_USEFUL = "package cmd\n\nfunc util() int {\n\treturn 1\n}\n"
GO_NEW = "package cmd\n\ntype X struct{}\n\nfunc NovoX() *X {\n\treturn nil\n}\n"


def test_go_whole_files_bring_a_same_package_function(tmp_path):
    pytest.importorskip("tree_sitter_go")  # slicer needs the grammar; runs in the native CI step
    revision = _revision(tmp_path, {"cmd/main.go": GO_MAIN, "cmd/util.go": GO_USEFUL, "cmd/novo.go": GO_NEW})
    context = _context(revision, "Por que `cmd/main.go` e `cmd/util.go` quebram?")
    assert "cmd/novo.go" in context.paths and 5 in _lines(context, "cmd/novo.go")
    assert 6 not in _lines(context, "cmd/main.go")  # Omit the standalone closing brace.


def test_clean_small_whole_files_without_dependencies_stay_as_before(tmp_path):
    files = {"a/x.py": "def x():\n    return 1\n", "a/y.py": "def y():\n    return 2\n"}
    context = _context(_revision(tmp_path, files), "Compare `a/x.py` e `a/y.py`")
    assert json.loads(context.text.splitlines()[-1]) == files and context.lines == ()


# --- Validation stays as it was ---

@pytest.mark.parametrize("question", [
    "Veja `loja/inexistente.py` e Pedido.fechar",
])
def test_missing_cited_file_is_still_an_error(tmp_path, question):
    revision = _revision(tmp_path, {"loja/pedido.py": PY_REQUEST})
    with pytest.raises(ValueError, match="ausente ou ambíguo"):
        _context(revision, question)


def test_missing_cited_data_file_is_dropped_with_a_note(tmp_path):
    # R8 fail-soft: an absent cited data file is not an error; the question routes as if it had not been cited.
    revision = _revision(tmp_path, {"loja/pedido.py": PY_REQUEST})
    context = _context(revision, "Veja `config/inexistente.json`")
    assert "arquivo citado não encontrado no escopo: config/inexistente.json" in context.text
    assert "config/inexistente.json" not in context.paths


@pytest.mark.parametrize("question", ["Veja `../fora.py`", "Veja `/etc/x.py`"])
def test_invalid_cited_paths_are_still_rejected(tmp_path, question):
    revision = _revision(tmp_path, {"loja/pedido.py": PY_REQUEST})
    with pytest.raises(ValueError):
        _context(revision, question)


# --- Data files: only when cited or literally named by the sent code ---

PY_LOADER = ("import json\n\n\ndef limites():\n    with open(\"config/limits.json\") as f:\n"
             "        return json.load(f)\n")
LIMITS = '{\n\n  "max": 10\n}\n'


def test_cited_json_is_sent_numbered_with_the_code(tmp_path):
    revision = _revision(tmp_path, {"app/run.py": PY_OTHER, "config/limits.json": LIMITS})
    context = _context(revision, "Por que `app/run.py` ignora `config/limits.json`?")
    assert set(context.paths) == {"app/run.py", "config/limits.json"}
    assert _lines(context, "config/limits.json") == (1, 3, 4)


def test_cited_json_alone_is_sent(tmp_path):
    revision = _revision(tmp_path, {"app/run.py": PY_OTHER, "config/limits.json": LIMITS})
    context = _context(revision, "O que `config/limits.json` define?")
    assert context.paths == ("config/limits.json",) and 'max' in context.text


def test_uncited_unreferenced_json_is_not_sent(tmp_path):
    revision = _revision(tmp_path, {"app/run.py": PY_OTHER, "config/limits.json": LIMITS})
    context = _context(revision, "Por que `app/run.py` falha?")
    assert "config/limits.json" not in context.paths


def test_json_named_by_a_literal_in_the_sent_code_is_sent_only_with_config_on(tmp_path):
    off = _context(_revision(tmp_path / "off", {"app/run.py": PY_LOADER, "config/limits.json": LIMITS}),
                   "Por que `limites` em `app/run.py` falha?")
    assert "config/limits.json" not in off.paths
    revision = _revision(tmp_path, {"app/run.py": PY_LOADER, "config/limits.json": LIMITS}, include_config=True)
    context = _context(revision, "Por que `limites` em `app/run.py` falha?")
    assert "config/limits.json" in context.paths and context.paths[0] == "app/run.py"
    assert conversation._within_confirmed(context.fallback_context, context)


@pytest.mark.parametrize("name", ["config/secrets.json", "config/api_token.json", "config/credentials.yaml"])
def test_secret_named_data_file_is_not_sent_even_when_cited(tmp_path, name):
    revision = _revision(tmp_path, {"app/run.py": PY_OTHER, name: '{"a": 1}\n'})
    context = _context(revision, f"Por que `app/run.py` lê `{name}`?")
    assert name not in context.paths and '"a": 1' not in context.text
    assert f"arquivo citado não encontrado no escopo: {name}" in context.text


def test_secret_named_data_file_named_by_code_is_not_sent(tmp_path):
    loader = PY_LOADER.replace("config/limits.json", "config/secrets.json")
    revision = _revision(tmp_path, {"app/run.py": loader, "config/secrets.json": '{"a": 1}\n'}, include_config=True)
    context = _context(revision, "Por que `limites` em `app/run.py` falha?")
    assert "config/secrets.json" not in context.paths


def test_caller_in_a_file_flagged_by_privacy_is_not_sent(tmp_path):
    flagged = PY_CALLER + "# -----BEGIN RSA PRIVATE KEY-----\n"
    revision = _revision(tmp_path, {"loja/app.py": flagged, "loja/pedido.py": PY_TRACE_LIB})
    context = _context(revision, "`total` divide por zero quando `checkout` recebe lista vazia")
    assert context.paths[0] == "loja/pedido.py" and "loja/app.py" not in context.paths



def test_data_file_cited_and_named_by_code_is_sent_once(tmp_path):
    revision = _revision(tmp_path, {"app/run.py": PY_LOADER, "config/limits.json": LIMITS}, include_config=True)
    context = _context(revision, "Por que `limites` em `app/run.py` ignora `config/limits.json`?")
    assert context.paths.count("config/limits.json") == 1 and context.text.count("@@ config/limits.json (") == 1


WORKFLOW = "name: ci\non: push\n"


def test_hidden_cited_data_file_needs_config_on(tmp_path):
    files = {"app/run.py": PY_OTHER, ".github/workflows/ci.yml": WORKFLOW}
    off = _context(_revision(tmp_path / "off", files), "O que `.github/workflows/ci.yml` roda?")
    assert ".github/workflows/ci.yml" not in off.paths and "on: push" not in off.text
    assert "arquivo citado não encontrado no escopo: .github/workflows/ci.yml" in off.text
    context = _context(_revision(tmp_path, files, include_config=True), "O que `.github/workflows/ci.yml` roda?")
    assert context.paths == (".github/workflows/ci.yml",)


@pytest.mark.parametrize(("path", "text"), [
    ("config/app.properties", "cache.maxItens=10\n"),
    ("go.mod", "module exemplo.com/loja\n\ngo 1.21\n"),
])
def test_cited_properties_and_go_mod_are_sent(tmp_path, path, text):
    revision = _revision(tmp_path, {"loja/pedido.go": GO_REQUEST, path: text})
    context = _context(revision, f"O que `{path}` define?")
    assert context.paths == (path,) and text.split("\n")[0].split("=")[0] in context.text


def test_uncited_properties_and_go_mod_are_not_sent(tmp_path):
    files = {"loja/pedido.go": GO_REQUEST, "config/app.properties": "a=1\n", "go.mod": "module x\n"}
    context = _context(_revision(tmp_path, files), "Por que `loja/pedido.go` falha?")
    assert context.paths == ("loja/pedido.go",)


def test_secret_named_properties_is_not_sent_even_when_cited(tmp_path):
    revision = _revision(tmp_path, {"app/run.py": PY_OTHER, "config/credentials.properties": "a=1\n"})
    context = _context(revision, "O que `config/credentials.properties` define?")
    assert "config/credentials.properties" not in context.paths and "a=1" not in context.text


# --- Precision guards: fuzzy only when the name is clearly code, library frames ignored ---

def test_unquoted_near_name_is_not_a_fuzzy_target(tmp_path):
    files = {"lib/parse.py": "def parse_items(xs):\n    return xs\n", "lib/b.py": PY_OTHER_SAMPLE}
    context = _context(_revision(tmp_path, files), "chamo parse_item da biblioteca externa e quebra")
    assert _plan_route(context)


def test_library_python_frame_is_not_matched_by_basename(tmp_path):
    revision = _revision(tmp_path, {"loja/util.py": PY_TRACE_LIB, "loja/outro.py": PY_OTHER_SAMPLE})
    question = 'File "/usr/lib/python3.12/site-packages/foo/util.py", line 3, in total\nValueError'
    context = _context(revision, question)
    assert context.lines == () or "FORA_DO_RECORTE" in context.text  # no inferred function target


def test_jdk_frame_is_not_matched_by_basename(tmp_path, monkeypatch):
    calls = _spy_java(monkeypatch)
    objects = "package app;\n\npublic class Objects {\n    static void requireNonNull() {\n        return;\n    }\n}\n"
    revision = _revision(tmp_path, {"src/app/Objects.java": objects, "src/app/Outro.java": JAVA_OTHER})
    question = "NullPointerException\n  at java.base/java.util.Objects.requireNonNull(Objects.java:233)"
    _context(revision, question)
    assert ("Objects.requireNonNull",) not in calls


def test_caller_in_the_target_file_joins_the_target_block(tmp_path):
    source = ("def total(itens):\n    return sum(itens) / len(itens)\n" + PY_FILLER
              + "\n\ndef checkout(itens):\n    valor = total(itens)\n    return valor\n")
    revision = _revision(tmp_path, {"loja/pedido.py": source, "loja/outro.py": PY_OTHER_SAMPLE})
    context = _context(revision, "`total` divide por zero quando `checkout` recebe lista vazia")
    assert context.paths == ("loja/pedido.py",) and context.text.count("@@ loja/pedido.py (") == 1
    assert {1, 45} <= set(_lines(context, "loja/pedido.py"))


# --- Robustness: inference failures and hostile inputs fall back to the previous route ---

def test_inference_error_falls_back_to_the_previous_route(tmp_path, monkeypatch):
    def broken(*args):
        raise RuntimeError("falha inesperada")

    monkeypatch.setattr(question_focus, "definitions", broken)
    revision = _revision(tmp_path, {"loja/pedido.py": PY_REQUEST, "loja/outro.py": PY_OTHER_SAMPLE})
    assert _plan_route(_context(revision, "Pedido.fechar não soma o frete"))


def test_inference_time_budget_falls_back_to_the_previous_route(tmp_path, monkeypatch):
    monkeypatch.setattr("anaconda_harness.chat_context._INFERENCE_SECONDS", 0.0)
    revision = _revision(tmp_path, {"loja/pedido.py": PY_REQUEST, "loja/outro.py": PY_OTHER_SAMPLE})
    assert _plan_route(_context(revision, "Pedido.fechar não soma o frete"))


HOSTILE = 48 * 1024
_SPACES = " " * (HOSTILE - 16)


@pytest.mark.parametrize(("path", "source"), [
    ("x.go", "package x\nfunc (" + _SPACES),
    ("x.go", "func (a " + "*" * (HOSTILE - 16) + "\n"),
    ("x.rs", "impl" + " <" * (HOSTILE // 2 - 4) + "\n"),
    ("x.rs", "impl X for " + "a " * (HOSTILE // 2 - 8)),
    ("x.ts", "function" + _SPACES + "\n"),
    ("x.ts", "const a = (" + "a, " * (HOSTILE // 3 - 8) + "\n"),
    ("X.java", "class A {\n" * (HOSTILE // 10)),
    ("X.java", "class A {\n  " + "Tipo<" * (HOSTILE // 5 - 4) + "\n}\n"),
    ("X.java", "class A {\n" + "  @a " * (HOSTILE // 5 - 4) + "\n}\n"),
    ("x.py", "def f():\n" + "    x = 1\n" * (HOSTILE // 10)),
], ids=["go-receiver-spaces", "go-stars", "rust-impl-generics", "rust-impl-for", "ts-function-spaces",
        "ts-arrow-open", "java-unclosed-classes", "java-generic-line", "java-annotations", "python-long-body"])
def test_hostile_files_are_indexed_quickly(path, source):
    start = time.perf_counter()
    found = question_focus.definitions(path, source)
    question_focus.named_definitions("`aaaaaaaa` e Tipo.metodo", found)
    for definition in found[:50]:
        question_focus.call_rows(source, definition, "f")
    assert time.perf_counter() - start < 2.0


@pytest.mark.parametrize(("path", "source"), [
    ("x.ts", "\n" * HOSTILE),
    ("x.ts", "import {\n" * (HOSTILE // 9)),
    ("x.rs", "use crate::{\n" * (HOSTILE // 13)),
    ("X.java", "\n" * HOSTILE),
    ("x.ts", "import { " + ", ".join(f"n{i}" for i in range(6000)) + " } from './a';\n" + "n1\n" * 2000),
], ids=["ts-blank", "ts-open-imports", "rust-open-uses", "java-blank", "ts-many-names"])
def test_hostile_imports_are_read_quickly(path, source):
    start = time.perf_counter()
    conversation._imported_names(path, source)
    assert time.perf_counter() - start < 2.0
