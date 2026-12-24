"""Committed Java fixtures shared by excerpt, routing and proposal tests."""
import pytest

from anaconda_harness import providers
from anaconda_harness import cli, envelope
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


def _asks_for_java(prompt):
    """The target's `.java` path names the language (R7/R5: no extra header sentence) in JSON or numbered form."""
    json_keys = (f'"{PATH}":', f'\\"{PATH}\\":')  # plain or inside a JSON-encoded message
    return any(key in prompt for key in json_keys) or (envelope.LEGEND_HEAD in prompt and f"@@ {PATH} (" in prompt)


SIGNATURE_PATH = "src/Conta.java"
SIGNATURE_SOURCE = """class Conta {
    int calcular() { return 1; }
    int debitar(int valor) { return valor - 1; }
    int debitar(String valor) { return valor.length(); }
}
"""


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


@pytest.fixture
def java_cli(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    sent = []

    def complete(prompt, model, blue, **kwargs):
        sent.append(prompt)
        return "Java.", None

    def run(question, budget=32000):
        return cli.main(["--repo", str(repo), "--scope", "src", "--ledger-dir", str(tmp_path / "profile"),
                         "--authorized", "--format", "json", "--budget-bytes", str(budget), "--prompt", question])

    monkeypatch.setattr(providers.codex, "complete", complete)
    return repo, run, sent
