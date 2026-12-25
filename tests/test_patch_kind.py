"""Tests for the code as it is, a refactoring and a document cannot have a test that fails before the patch."""
import json
import time

import pytest

from anaconda_harness import implementation, ledger, patch_kind, patch_prompt, rsi
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.patch_kind import CHANGE, DOCUMENTS, SAME, TESTS
from anaconda_harness.provenance import Reply

FILES = {"loja/__init__.py": "", "tests/__init__.py": "", "loja/preco.py": "def desconto(v, p):\n    return v - v * p / 100\n", "README.md": "# Loja\n"}


@pytest.mark.parametrize("request_text, kind", [
    ("corrija total()", CHANGE), ("corrija total() e adicione testes", CHANGE), ("adicione um teste que mostra o bug", CHANGE), ("implemente cache em total()", CHANGE), ("adicione cache e testes", CHANGE), ("renomeie total para soma", CHANGE),
    ("refatore total() para aceitar listas", CHANGE), ("aplique 10% de desconto. Teste quatro e cinco unidades.", CHANGE), ("melhore a mensagem", CHANGE), ("", CHANGE), ("mude total()", CHANGE),
    ("adicione testes para total()", TESTS), ("adicione testes", TESTS), ("crie um teste para New", TESTS), ("write unit tests for total()", TESTS), ("add tests for it", TESTS), ("melhore a cobertura de testes de total()", TESTS), ("teste total()", TESTS),
    ("refatore total()", SAME), ("simplifique essa função", SAME), ("otimize total()", SAME), ("documente total()", SAME), ("adicione docstrings", SAME), ("deixe total() mais rápida", SAME), ("remova o código morto", SAME), ("refactor total()", SAME),
    ("crie testes e refatore total()", SAME), ("melhore o desempenho de total()", SAME),
])
def test_the_kind_of_a_request(request_text, kind):
    assert patch_kind.of(request_text) == kind


# Words such as `formate`, `divida`, `limpe` and `mais rápido` also ask for something else at run time. Each of these needs a test that fails first.
OTHER_BEHAVIOR = [
    "formate o preço com duas casas", "formate a data como dd/mm/aaaa", "format the date as ISO 8601", "divida o total pelo número de parcelas", "divida a lista em páginas de 20", "split the csv on semicolons", "limpe os espaços do nome antes de salvar",
    "limpe o cache quando o usuário sair", "clean up temp files on exit", "extraia o domínio do e-mail", "extract the title from the html", "simplifique a senha: exija só 8 caracteres", "otimize o desconto para clientes antigos", "deixe a mensagem mais clara",
    "deduplicate the results", "filtre os comentários vazios", "adicione comentários aos pedidos", "ignore comentários no parser", "relate imports não usados", "add caching for better performance", "make it faster by caching for 5 minutes",
    "adicione type hints e valide os argumentos", "otimize total() para não ler o arquivo duas vezes e trate lista vazia", "melhore a performance e corte pedidos duplicados", "deixe o login mais rápido e bloqueie após 3 tentativas",
    "refatore ler() para validar o caminho", "refatore login() e bloqueie 3 tentativas", "simplifique total() e pare de usar o frete", "otimize total(), mas arredonde para baixo", "make the function async", "adicione docstrings; troque o cálculo",
    "escreva testes e trate lista vazia", "write tests and handle empty input", "adicione testes; valide o e-mail", "adicione testes para total() e impeça valores negativos", "adicione testes para total(). Some o frete também.",
    "aumente a cobertura do plano para 3 meses", "adicione cobertura para clientes do exterior", "teste se o usuário é admin antes de apagar", "teste o e-mail antes de salvar e recuse inválidos", "adicione um teste de conexão ao iniciar",
]
SAME_BEHAVIOR = [
    "refatore a classe Pedido", "refatore src/a.py", "refatore total() para usar um dicionário", "refatore total() e soma()", "simplifique a lógica de ler()", "melhore a legibilidade de parse()", "extraia a validação para uma função",
    "divida essa função em funções menores", "remova imports não usados", "remova duplicação em a.py", "adicione type hints em src/a.py", "torne essa função mais rápida", "refatore total() sem mudar o comportamento", "limpe esse código, por favor",
    "please refactor this module", "você pode simplificar essa função?", "speed up parse()", "documente `total`", "adicione testes e docstrings",
]


@pytest.mark.parametrize("request_text", OTHER_BEHAVIOR)
def test_another_behavior_needs_a_test_that_fails_first(request_text):
    assert patch_kind.of(request_text) == CHANGE


@pytest.mark.parametrize("request_text", SAME_BEHAVIOR)
def test_a_request_that_keeps_the_behavior(request_text):
    assert patch_kind.of(request_text) == SAME


@pytest.mark.parametrize("request_text", ["cubra parse com testes", "adicione testes de integração", "crie testes de regressão para parse()", "write tests for src/a.py", "por favor, adicione mais testes para a função ler()", "teste `total` com testes unitários"])
def test_a_request_only_for_tests(request_text):
    assert patch_kind.of(request_text) == TESTS


def test_a_test_that_passes_before_the_patch_proves_no_other_behavior(project, monkeypatch):
    prepared, result = proposed(project, monkeypatch, "formate o desconto com duas casas", change("return round(v - v * p / 100, 2)") + NOW)
    assert "(RED)" in prepared.prompt and "keeps the current behavior" not in prepared.prompt
    assert reviewed(project, result.patch_id)[0] == ["teste novo não falha na base (sem RED)"]


def test_only_documents():
    assert patch_kind.of("corrija o texto", ("README.md", "docs/uso.md")) == DOCUMENTS and patch_kind.of("corrija", ("README.md", "a.py")) == CHANGE


def test_long_text_stays_fast():
    started = time.monotonic()
    for word in ("adicione ", "adicione um ", "refatore ", "teste ", "mais ", "a", " "):
        patch_kind.of(word * 20_000)
    assert time.monotonic() - started < 2


def new_file(path, text):
    lines = text.rstrip("\n").split("\n")
    return f"diff --git a/{path} b/{path}\nnew file mode 100644\n--- /dev/null\n+++ b/{path}\n@@ -0,0 +1,{len(lines)} @@\n" + "".join(f"+{line}\n" for line in lines)


def change(line):
    return ("diff --git a/loja/preco.py b/loja/preco.py\n--- a/loja/preco.py\n+++ b/loja/preco.py\n@@ -1,2 +1,2 @@\n def desconto(v, p):\n"
            f"-    return v - v * p / 100\n+    {line}\n")


NOW = new_file("tests/test_atual.py", "from loja.preco import desconto\n\n\ndef test_atual():\n    assert desconto(100, 10) == 90\n")
WRONG = new_file("tests/test_atual.py", "from loja.preco import desconto\n\n\ndef test_atual():\n    assert desconto(100, 10) == 80\n")
README = "diff --git a/README.md b/README.md\n--- a/README.md\n+++ b/README.md\n@@ -1 +1,3 @@\n # Loja\n+\n+Use `desconto`.\n"


@pytest.fixture
def project(tmp_path):
    fixture_repository(tmp_path / "repo", FILES, "Base")
    return tmp_path


def proposed(project, monkeypatch, request_text, diff, **options):
    """(preparation, patch ID) of a proposal with this diff."""
    prepared = implementation.prepare(project / "repo", ".", project / "p", request_text, **options)
    files = [line.split(" b/")[1] for line in diff.splitlines() if line.startswith("diff --git ")]
    text = json.dumps({"justificativa": "Ok", "arquivos_tocados": files, "testes_novos": [path for path in files if "test_" in path], "riscos": [], "patch": diff})
    monkeypatch.setattr(implementation, "send", lambda *_args, **_kwargs: Reply(text, {}, {}))
    result = implementation.implement(prepared, provider="codex", model="fixture", blue=False, data_dir=project / "p")
    return prepared, result


def reviewed(project, patch_id, **options):
    return implementation.verify_after_review(project / "p", project / "repo", patch_id, **options)


def test_tests_for_the_current_code_can_be_applied(project, monkeypatch):
    prepared, result = proposed(project, monkeypatch, "adicione testes para desconto()", NOW)
    assert prepared.kind == TESTS and "must pass on the base commit" in prepared.prompt and "(RED)" not in prepared.prompt and result.state == "VALIDADO"
    reasons, checks = reviewed(project, result.patch_id, test_only=True)
    assert not reasons and checks["testes"]["codigo"] == 0 and "testes_base" not in checks  # there is no other version of the code to compare
    implementation.apply(project / "p", project / "repo", result.patch_id)
    assert (project / "repo/tests/test_atual.py").exists()


def test_a_wrong_test_is_still_refused(project, monkeypatch):
    _, result = proposed(project, monkeypatch, "adicione testes para desconto()", WRONG)
    reasons, _ = reviewed(project, result.patch_id)
    assert any("testes reprovados" in reason for reason in reasons) and ledger.patch_record(project / "p", result.patch_id)["estado"] == "REJEITADO"


def test_code_changed_by_a_request_for_tests_needs_a_failing_test(project, monkeypatch):
    _, result = proposed(project, monkeypatch, "adicione testes para desconto()", change("return v * (100 - p) / 100") + NOW)
    assert reviewed(project, result.patch_id)[0] == ["teste novo não falha na base (sem RED)"]


def test_a_refactoring_keeps_the_tests_green_on_both_sides(project, monkeypatch):
    prepared, result = proposed(project, monkeypatch, "refatore desconto()", change("return v * (100 - p) / 100") + NOW)
    assert prepared.kind == SAME and "both on the base commit and with the patch" in prepared.prompt
    reasons, checks = reviewed(project, result.patch_id, test_only=True)
    assert not reasons and checks["testes_base"]["codigo"] == 0 and checks["testes"]["codigo"] == 0
    record = ledger.patch_record(project / "p", result.patch_id)
    assert record["desfechos"]["ultima_verificacao"]["base"] == 0 and record["desfechos"]["pedido"] == SAME


def test_a_refactoring_that_breaks_the_code_can_be_repaired(project, monkeypatch):
    _, result = proposed(project, monkeypatch, "refatore desconto()", change("return v * (100 + p) / 100") + NOW)
    reasons, checks = reviewed(project, result.patch_id)
    assert any("testes reprovados" in reason for reason in reasons)
    assert implementation.failed_on_base_and_candidate({"pedido": SAME, **checks}) and not implementation.failed_on_base_and_candidate(checks)
    again = implementation.prepare(project / "repo", ".", project / "p", "use a conta certa", repair_id=result.patch_id, preview=True)
    assert again.kind == SAME and "broke that behavior" in again.prompt and "failed on the base and" not in again.prompt


def test_a_fix_still_needs_a_test_that_fails_first(project, monkeypatch):
    prepared, result = proposed(project, monkeypatch, "corrija desconto()", change("return max(0, v - v * p / 100)") + NOW)
    assert prepared.kind == CHANGE and "(RED)" in prepared.prompt and "pedido" not in ledger.patch_record(project / "p", result.patch_id)["desfechos"]
    assert reviewed(project, result.patch_id)[0] == ["teste novo não falha na base (sem RED)"]


def test_a_document_needs_no_test(project, monkeypatch):
    prepared, result = proposed(project, monkeypatch, "explique o uso", README, target_paths=("README.md",))
    assert prepared.kind == DOCUMENTS and "create no test" in prepared.prompt and result.state == "VALIDADO"
    reasons, checks = reviewed(project, result.patch_id)
    assert not reasons and "testes" not in checks
    implementation.apply(project / "p", project / "repo", result.patch_id, verification=checks)
    assert "Use `desconto`" in (project / "repo/README.md").read_text(encoding="utf-8")


def test_a_document_and_code_need_a_test(project, monkeypatch):
    _, result = proposed(project, monkeypatch, "explique o uso e mude desconto()", README + change("return 0"), target_paths=("README.md", "loja/preco.py"))
    assert result.state == "REJEITADO" and "nenhum teste para executar" in result.reasons[0]


def test_new_modules_always_need_a_failing_test(project):
    prepared = implementation.prepare(project / "repo", ".", project / "p", "refatore desconto()", target_paths=("loja/preco.py",), new_files=("loja/conta.py",), preview=True)
    assert prepared.kind == CHANGE and "(RED)" in prepared.prompt


def test_the_improvement_cycle_keeps_its_rule(project, monkeypatch):
    prompts = []

    def send(prompt, *_args, **_kwargs):
        prompts.append(prompt)
        raise ValueError("fim")
    monkeypatch.setattr(implementation, "send", send)
    with pytest.raises(ValueError, match="fim"):
        rsi.implementation_generator(project / "repo", ".", project / "p", provider="codex", model="fixture")("refatore desconto()")
    assert "(RED)" in prompts[0]


def test_a_record_that_passes_on_the_base_belongs_to_such_a_request(tmp_path):
    from anaconda_harness import ledger_patches
    pid = ledger.record_patch(tmp_path, commit_base="a" * 40, request_sha256="b" * 64, files=["a.py"])
    record = ledger.transition_patch(tmp_path, pid, "VALIDADO", outcomes={"diff": "x", "testes_solicitados": [], "pedido": SAME})
    ledger_patches.record_verification(tmp_path, pid, record["selo"]["root"], base=0, candidate=0)
    assert ledger.patch_record(tmp_path, pid)["desfechos"]["ultima_verificacao"]["base"] == 0


def test_every_kind_has_instructions():
    assert set(patch_prompt.patch_kind.INSTRUCTIONS) == {CHANGE, TESTS, SAME, DOCUMENTS}
