"""R8 fail-soft target resolution: an absent or ambiguous name, a name read inside a trace and a missing cited data
file fall back to the route of a question that names nothing, never outside the authorized scope. Synthetic."""
from anaconda_harness import conversation
from anaconda_harness.conversation import Revision
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.policy import ScopePolicy

FILLER = "".join(f"# linha alheia {i}\n" for i in range(30))


def _revision(tmp_path, files, scope="."):
    repo = tmp_path / "repo"
    commit = fixture_repository(repo, files, "R8")
    return Revision(repo, repo, commit, scope, tmp_path / "profile", ScopePolicy())


def _context(revision, question, budget=16_000):
    return conversation._build_context(revision, budget, conversation._question_target(question), question=question)


def _nameless(revision, question, budget=16_000):
    return conversation._build_context(revision, budget, ((), ()), question=question)


PLANO = ("class Plano:\n    def __init__(self, contas):\n        self._contas = contas\n\n"
         "    def obter(self, codigo):\n        return self._contas[codigo.strip()]\n")
BALANCE = "def saldo_conta(plano, codigo):\n    conta = plano.obter(codigo)\n    return conta\n"
TRACE = """fechamento quebrou:

```
Traceback (most recent call last):
  File "razao/saldo.py", line 2, in saldo_conta
    conta = plano.obter(codigo)
  File "razao/plano.py", line 6, in obter
    return self._contas[codigo.strip()]
KeyError: '1.1.01'
```
"""


def test_name_inside_trace_source_line_is_not_a_named_target():
    filenames, functions = conversation._question_target(TRACE)
    assert functions == ()
    assert {str(name) for name in filenames} == {"razao/saldo.py", "razao/plano.py"}


def test_python_trace_reaches_innermost_frame_function(tmp_path):
    revision = _revision(tmp_path, {"razao/plano.py": PLANO, "razao/saldo.py": BALANCE, "razao/util.py": FILLER})
    context = _context(revision, TRACE)
    assert "razao/plano.py" in context.paths
    assert "def obter(self, codigo):" in context.text
    assert "razao/util.py" not in context.paths


BASE_GO = ("package conta\n\ntype Base struct{ saldo int }\n\nfunc (b Base) Disponivel() int {\n"
           "\treturn b.saldo\n}\n")
CURRENT_GO = ("package conta\n\ntype Corrente struct {\n\tBase\n\tlimite int\n}\n\n"
               "func (c Corrente) Disponivel() int {\n\treturn c.saldo + c.limite\n}\n\n"
               "func (c Corrente) Debitar(v int) error {\n\tif v > c.Base.Disponivel() {\n\t\treturn nil\n\t}\n"
               "\treturn nil\n}\n")
GO_QUESTION = "`Corrente.Debitar` ignora o limite. Chamando `Disponivel()` direto vem certo."


def test_go_method_defined_on_two_types_falls_back_instead_of_raising(tmp_path):
    revision = _revision(tmp_path, {"conta/base.go": BASE_GO, "conta/corrente.go": CURRENT_GO, "go.mod": "module x\n"})
    assert conversation._question_target(GO_QUESTION)[1] == ("Disponivel",)
    context = _context(revision, GO_QUESTION)
    assert context.text == _nameless(revision, GO_QUESTION).text
    assert context.paths == _nameless(revision, GO_QUESTION).paths


APP = "def carregar(caminho):\n    with open(caminho) as arquivo:\n        return arquivo.read()\n"


def test_missing_cited_data_file_is_dropped_with_a_note(tmp_path):
    revision = _revision(tmp_path, {"app.py": APP})
    question = "Mesmo com `janela = 1800` no sentinela.toml, carregar() devolve vazio."
    context = _context(revision, question)
    assert "arquivo citado não encontrado no escopo: sentinela.toml" in context.text
    assert "app.py" in context.paths
    assert "def carregar(caminho):" in context.text


def test_existing_cited_data_file_still_sent_beside_a_missing_one(tmp_path):
    revision = _revision(tmp_path, {"app.py": APP, "conf.toml": "janela = 1800\n"})
    question = "O conf.toml e o sentinela.toml têm `janela = 1800`, mas carregar() devolve vazio."
    context = _context(revision, question)
    assert "conf.toml" in context.paths and "app.py" in context.paths
    assert "arquivo citado não encontrado no escopo: sentinela.toml" in context.text
    assert "conf.toml" not in context.text.split("arquivo citado não encontrado no escopo:", 1)[1].splitlines()[0]


def test_unique_named_function_keeps_its_targeted_route(tmp_path):
    revision = _revision(tmp_path, {"a.py": "def alvo(x):\n    return x + 1\n" + FILLER, "b.py": FILLER})
    question = "Por que alvo() soma um?"
    target = conversation._question_target(question)
    assert target == ((), ("alvo",))
    context = _context(revision, question)
    assert context.paths == ("a.py",)
    assert context.lines and "def alvo(x):" in context.text
    assert "não encontrado" not in context.text


def test_fallback_never_leaves_the_authorized_scope(tmp_path):
    revision = _revision(tmp_path, {"sub/a.py": "def dentro():\n    return 1\n", "sub/b.py": FILLER,
                                    "fora/x.py": "def ausente():\n    return 'FORA_DO_ESCOPO'\n"}, scope="sub")
    question = "Por que ausente() devolve outro valor?"
    context = _context(revision, question)
    assert all(path.startswith("sub/") for path in context.paths)
    assert "FORA_DO_ESCOPO" not in context.text
    assert context.text == _nameless(revision, question).text
