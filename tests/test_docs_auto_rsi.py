from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]


def test_runbook_auto_rsi_cobre_comandos_estados_e_limites():
    texto = (RAIZ / "docs" / "auto-rsi.md").read_text(encoding="utf-8")
    for termo in ("anaconda rsi ciclo", "anaconda rsi status", "MANIFESTO.sha256", "--authorized",
                  "--yes-i-reviewed", "PROPOSTO", "VALIDADO", "REJEITADO", "APLICADO", "DESCARTADO",
                  "rede", "orçamento"):
        assert termo in texto, termo


def test_readme_aponta_para_o_runbook():
    assert "docs/auto-rsi.md" in (RAIZ / "README.md").read_text(encoding="utf-8")
