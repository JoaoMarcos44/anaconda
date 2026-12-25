"""`explique o achado f1e19223` and `corrija f1e19223` take what the saved report says about the finding."""
import json

import pytest

from anaconda_harness import claude_code, finding_request, report_ui
from anaconda_harness.experiment_data import fixture_repository
from anaconda_harness.provenance import Reply
from anaconda_harness.workflow import finding_detail
from tests.test_patch_follow_up import Console, proposal

FILES = {"loja/__init__.py": "", "loja/preco.py": "import os\n\n\ndef total(itens):\n    return sum(itens)\n", "loja/caixa.py": "from loja.preco import total\n\n\ndef vender(v):\n    return total(v) * 2\n", "tests/__init__.py": ""}


def finding(path, line, quote, observation, **more):
    return {"path": path, "line": line, "quote": quote, "observation": observation, "recommendation": "Recuse uma lista vazia.", "cause": "Falta uma guarda.", "impact": "Pedido com valor zero.",
            "preconditions": ["lista vazia"], "references": [], **more}


FOUND = [finding("loja/preco.py", 5, "return sum(itens)", "O total aceita lista vazia."), finding("loja/caixa.py", 5, "return total(v) * 2", "O dobro ignora o desconto.")]


@pytest.fixture
def console(tmp_path, monkeypatch):
    """A console with a saved formal review of the two files."""
    def build(files=FILES, answers=(), typed="sim", found=FOUND):
        console = Console(tmp_path, monkeypatch, files, answers, typed=typed)
        execution = {"client": "claude-code-cli", "requested_model": "claude-sonnet-4-6", "reported_model": "claude-sonnet-4-6", "invocation_id": "1" * 32, "provider_session_id": "2" * 32,
                     "configuration_sha256": "0" * 64, "identity_status": "matched", "provider_calls": 1}
        text = json.dumps({"summary": "Duas contas sem guarda.", "limitations": ["Só o commit foi lido."], "findings": found}, ensure_ascii=False)
        monkeypatch.setattr(claude_code, "review", lambda *_args, **_kwargs: Reply(text, {"input_tokens": 1, "output_tokens": 1}, dict(execution)))
        console.session.use_sources = False
        console.session.execute("/provedor claude-code")
        console.session.execute("/auditar")
        console.session.execute("/provedor codex")
        console.session.use_sources = True
        root = console.session.repo
        from anaconda_harness.inspection import repository_report
        console.findings = {item["path"]: item for item in repository_report(console.session.data_dir, root, console.session.audit_id)["findings"]}
        console.short = {path: report_ui.short_id(item["finding_id"]) for path, item in console.findings.items()}
        return console
    return build


def test_a_question_takes_the_finding_and_its_line(console):
    console = console(answers=["ok"])
    console.session.execute(f"explique o achado {console.short['loja/preco.py']}")
    prompt = console.sent[0][0]
    assert "O total aceita lista vazia." in prompt and "Cause: Falta uma guarda." in prompt and "loja/preco.py:5-5" in prompt and "@@ loja/preco.py" in prompt and "sum(itens)" in prompt and "loja/caixa.py" not in prompt


def test_a_patch_for_one_finding(console, capsys):
    console = console(answers=[proposal()])
    capsys.readouterr()
    console.session.execute(f"corrija {console.short['loja/preco.py']}")
    prompt, patch = console.sent[0]
    out = capsys.readouterr().out
    assert patch and "TARGET: loja/preco.py" in prompt and "TARGET: loja/caixa.py" not in prompt and "Impact: Pedido com valor zero." in prompt and "They are hypotheses" in prompt
    assert "Patch request from the review" in out and f"{console.short['loja/preco.py']} (loja/preco.py)" in out


@pytest.mark.parametrize("text", ["corrija os achados", "fix all the findings", "corrija todos os achados"])
def test_a_patch_for_all_the_findings_of_the_last_report(console, text):
    console = console(answers=[proposal()])
    console.session.execute(text)
    prompt = console.sent[0][0]
    assert "TARGET: loja/preco.py" in prompt and "TARGET: loja/caixa.py" in prompt and "O dobro ignora" in prompt and "O total aceita" in prompt


def test_the_order_of_the_list_names_a_finding(console):
    console = console(answers=["ok", proposal(), "ok", "ok"])
    console.session.execute("explique o segundo achado")
    assert "O total aceita lista vazia." in console.sent[0][0] and "O dobro" not in console.sent[0][0]  # caixa.py comes before preco.py
    console.session.execute("corrija o achado 1")
    assert "TARGET: loja/caixa.py" in console.sent[1][0] and "TARGET: loja/preco.py" not in console.sent[1][0]
    console.session.chat.clear()
    console.session.execute("os achados são graves?")
    assert "O total aceita" in console.sent[2][0] and "O dobro ignora" in console.sent[2][0]
    assert finding_request.question(console.session, "explique o quinto achado") == "explique o quinto achado"
    console.session.audit_id = None
    assert finding_request.question(console.session, "explique o primeiro achado") == "explique o primeiro achado"


def test_a_line_that_moved_is_found_again(console):
    console = console()
    item = console.findings["loja/preco.py"]
    root = console.session.repo
    fixture = root.parent / "outro"
    fixture_repository(fixture, FILES | {"loja/preco.py": "import os\nimport re\n\n\n\ndef total(itens):\n    return sum(itens)\n"}, "Mudou")
    index = finding_request.snapshot.inventory(fixture, ".")
    assert finding_request._line(index, item) == 7
    fixture_repository(root.parent / "sumiu", FILES | {"loja/preco.py": "def total(itens):\n    return 0\n"}, "Sumiu")
    index = finding_request.snapshot.inventory(root.parent / "sumiu", ".")
    assert finding_request._line(index, item) == 0 and "the quoted line changed" in finding_request._described(item, 0)
    fixture_repository(root.parent / "duas", FILES | {"loja/preco.py": "def a(itens):\n    return sum(itens)\ndef b(itens):\n    return sum(itens)\n"}, "Duas")
    assert finding_request._line(finding_request.snapshot.inventory(root.parent / "duas", "."), item) == 0


def test_a_project_without_python_asks_the_chat(console):
    files = {"loja/preco.js": "function total(itens) {\n  return soma(itens);\n}\n"}
    console = console(files=files, answers=["ok"], found=[finding("loja/preco.js", 2, "return soma(itens);", "O total aceita lista vazia.")])
    console.session.execute(f"corrija {console.short['loja/preco.js']}")
    prompt, patch = console.sent[0]
    assert not patch and "O total aceita lista vazia." in prompt and "soma(itens)" in prompt


@pytest.mark.parametrize("text", ["explique o achado 00000000", "revise o commit 1b228dc9", "corrija 12345678", "o que é f1e19223?", "explique loja/f1e19223.py", "corrija deadbeef"])
def test_another_number_changes_nothing(console, text):
    console = console()
    assert finding_request.question(console.session, text) == text and finding_request.cited(console.session, text) == []


def test_mentions_reads_no_history():
    for text, wanted in (("explique f1e19223", True), ("corrija os achados", True), ("corrija os bugs", False), ("o que faz total?", False), ("os achados são bons?", True), ("explique o primeiro achado", True), ("achado 2", True), ("um achado arqueológico", False), ("os achados do museu", False), ("f1e19223 " * 1_000, False)):
        assert finding_request.mentions(text) is wanted, text[:40]


def test_the_state_screen_says_why(console, capsys, monkeypatch):
    from anaconda_harness import terminal_history
    console = console()
    detail = finding_detail(console.session.data_dir, console.findings["loja/preco.py"]["finding_id"])
    fields = {block.label: block.value for block in report_ui.reasons(detail)}
    assert fields == {"Citação": "return sum(itens)", "Causa": "Falta uma guarda.", "Impacto": "Pedido com valor zero.", "Condições": "lista vazia", "Recomendação": "Recuse uma lista vazia."}
    monkeypatch.setattr(terminal_history, "_rich", lambda: True)
    capsys.readouterr()
    console.session.execute(f"/estado {console.short['loja/preco.py']}")
    assert "Falta uma guarda." in capsys.readouterr().out


def test_the_report_shows_the_summary_the_reasons_and_the_limitations(console, capsys, monkeypatch):
    from anaconda_harness import terminal_reports
    console = console()
    monkeypatch.setattr(terminal_reports, "_rich", lambda: True)
    console.session.execute(f"/classificar {console.short['loja/preco.py']} CWE-20")
    capsys.readouterr()
    console.session.execute("/relatorio")
    out = capsys.readouterr().out
    assert "Duas contas sem guarda." in out and "Falta uma guarda." in out and "Só o commit foi lido." in out and "##" not in out
    assert f"{console.short['loja/preco.py']}  CWE-20 (humano)" in out


def test_a_finding_of_a_test_file_is_no_target(console):
    files = FILES | {"tests/test_total.py": "def test_total():\n    assert True\n"}
    console = console(files=files, found=[*FOUND[:1], finding("tests/test_total.py", 2, "assert True", "O teste não prova nada.")])
    index = finding_request.snapshot.inventory(console.session.repo, ".")
    assert finding_request.order(console.session, index, "corrija os achados").targets == ("loja/preco.py",)
    assert finding_request.order(console.session, index, f"corrija {console.short['tests/test_total.py']}") is None
