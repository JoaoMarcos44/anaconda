"""Exercise scoped Java investigations with committed, inert fixtures."""
import json
import shutil
import subprocess

import pytest

from anaconda_harness import cli, conversation
from anaconda_harness.experiment_data import fixture_repository


SOURCE = """package contas;
import java.math.BigDecimal;

public final class Total {
    // misturar() is an example in this comment.
    public static BigDecimal calcular() {
        return BigDecimal.ONE;
    }

    public static BigDecimal calcular(long unidades) {
        return BigDecimal.valueOf(unidades);
    }
}
"""
PATH = "src/contas/Total.java"


@pytest.fixture
def java_repo(tmp_path):
    repo = tmp_path / "repo"
    same = SOURCE.replace("package contas", "package outra")
    fixture_repository(repo, {
        PATH: SOURCE,
        "src/outra/Total.java": same.replace("calcular", "convertido"),
        "src/contas/Exemplo.java": 'class Exemplo { String texto = "calcular()"; }\n',
        "src/contas/README.py": "def auxiliar():\n    return 1\n",
    }, "Java scope")
    return repo, tmp_path / "profile"


def test_cli_sends_java_evidence_and_keeps_original_file(java_repo, monkeypatch):
    repo, profile = java_repo
    sent = []
    proposal = SOURCE.replace("BigDecimal.ONE", "BigDecimal.ZERO")

    def complete(prompt, model, blue, **kwargs):
        sent.append(prompt)
        return proposal, None

    monkeypatch.setattr(conversation.codex, "complete", complete)
    answer = []
    args = ["--repo", str(repo), "--scope", "src", "--ledger-dir", str(profile),
            "--authorized", "--format", "json", "--prompt", f"Reescreva calcular() em {PATH}."]
    assert cli.main(args, on_json=answer.append) == 0
    assert answer[0]["answer"] == proposal and answer[0]["selected"] == [PATH]
    prompt, = sent
    assert "Use Java" in prompt and "return BigDecimal.ONE;" in prompt
    assert (repo / PATH).read_text(encoding="utf-8") == SOURCE


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
def test_cli_suggests_java_method_when_file_exceeds_budget(tmp_path, monkeypatch, capsys):
    repo = tmp_path / "repo"
    source = SOURCE + "// comentário fora do método\n" * 120
    fixture_repository(repo, {PATH: source}, "Java prompt budget")
    sent = []

    def complete(prompt, model, blue, **kwargs):
        sent.append(prompt)
        return "Proposta Java.", None

    monkeypatch.setattr(conversation.codex, "complete", complete)
    args = ["--repo", str(repo), "--scope", "src", "--ledger-dir", str(tmp_path / "profile"),
            "--budget-bytes", "2600", "--format", "json"]
    assert cli.main([*args, "--authorized", "--prompt", f"Confira calcular em {PATH}."]) == 1
    assert not sent
    assert "nomeDoMetodo()" in capsys.readouterr().err

    question = ["--prompt", f"Confira calcular() em {PATH}."]
    assert cli.main([*args, *question]) == 1
    assert not sent
    assert cli.main([*args, "--authorized", *question]) == 0
    prompt, = sent
    assert len(prompt.encode("utf-8")) <= 2600
    assert "return BigDecimal.ONE;" in prompt and "comentário fora do método" not in prompt


def test_named_java_file_remains_usable_without_a_jdk(java_repo, monkeypatch):
    repo, profile = java_repo
    monkeypatch.setattr(conversation, "find_methods", lambda *_: None)
    monkeypatch.setattr(conversation.Prompt, "submit", lambda *_args, **_kwargs: ("Java.", None, {}))
    chat = conversation.Conversation()
    scope = conversation.GitScope(repo, "src", profile)
    settings = conversation.ChatSettings()
    with pytest.raises(ValueError, match="JDK"):
        chat.ask("Confira calcular()", settings, scope, confirm=lambda _: True)
    assert chat.ask(f"Confira calcular() em {PATH}", settings, scope,
                    confirm=lambda _: True)["selected"] == [PATH]


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
def test_java_named_target_matches_declaration_and_keeps_overloads(java_repo, monkeypatch):
    from anaconda_harness.java_context import find_methods

    repo, profile = java_repo
    indexes = find_methods({PATH: SOURCE, "src/Exemplo.java": 'class Exemplo { String s = "calcular()"; }'},
                           ("calcular", "misturar"), repo)
    assert indexes[PATH]["calcular"] == [(6, 8), (10, 12)]
    assert indexes["src/Exemplo.java"] == {}
    assert "misturar" not in indexes[PATH]

    sent = []
    def fake_submit(prompt, settings, **kwargs):
        sent.append(prompt.sources)
        return "Proposta Java.", None, {}

    monkeypatch.setattr(conversation.Prompt, "submit", fake_submit)
    ctx = conversation.GitScope(repo, "src", profile)
    result = conversation.Conversation().ask("Confira calcular()", conversation.ChatSettings(), ctx,
                                              confirm=lambda _: True)
    assert result["selected"] == [PATH]
    assert "Use Java" in sent[0].text


@pytest.mark.skipif(not shutil.which("java"), reason="JDK indisponível")
def test_java_ambiguous_method_needs_a_file_and_preview_keeps_original_lines(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    padding = "".join(f"    // comentário {i}\n" for i in range(120))
    source = SOURCE.replace("    // misturar()", padding + "    // misturar()")
    fixture_repository(repo, {PATH: source, "src/outra/Total.java": SOURCE.replace("package contas", "package outra")},
                       "Java ambiguity")
    scope = conversation.GitScope(repo, "src", tmp_path / "profile")
    chat = conversation.Conversation()
    sent = []
    def fake_submit(prompt, *_args, **_kwargs):
        sent.append(prompt)
        return "Proposta Java.", None, {}

    monkeypatch.setattr(conversation.Prompt, "submit", fake_submit)
    with pytest.raises(ValueError, match="ambíguo"):
        chat.ask("Confira calcular()", conversation.ChatSettings(), scope, confirm=lambda _: True)
    question = f"Confira o método `calcular` em {PATH}"
    settings = conversation.ChatSettings(budget=2600)
    with pytest.raises(ValueError, match="cancelado"):
        chat.ask(question, settings, scope, confirm=lambda _: False)
    assert not sent
    result = chat.ask(question, settings, scope, confirm=lambda _: True)
    prompt, = sent
    assert result["selected"] == [PATH] and result["prompt_bytes"] <= settings.budget
    data = json.loads(prompt.sources.text.split("\n", 1)[1])
    observed = dict(data["lines"])
    assert observed[1] == "package contas;" and observed[2] == "import java.math.BigDecimal;"
    assert observed[127] == "        return BigDecimal.ONE;"
    assert observed[131] == "        return BigDecimal.valueOf(unidades);"
    assert "comentário" not in prompt.sources.text


@pytest.mark.skipif(not shutil.which("javac"), reason="JDK indisponível")
def test_java_proposal_compiles_in_isolation(tmp_path):
    source = tmp_path / "Total.java"
    source.write_text(SOURCE.replace("BigDecimal.ONE", "BigDecimal.ZERO"), encoding="utf-8")
    compiled = tmp_path / "output"
    compiled.mkdir()
    process = subprocess.run([shutil.which("javac"), "-J-Xmx128m", "-proc:none", "-encoding",
                              "UTF-8", "-d", str(compiled), str(source)], cwd=tmp_path,
                             capture_output=True, timeout=30)
    assert process.returncode == 0, process.stderr.decode("utf-8", errors="replace")
    assert (compiled / "contas/Total.class").is_file()
