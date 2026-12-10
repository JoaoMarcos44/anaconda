from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]


def test_runbook_auto_rsi_cobre_comandos_estados_e_limites():
    texto = (RAIZ / "docs" / "auto-rsi.md").read_text(encoding="utf-8")
    for termo in ("anaconda rsi ciclo", "anaconda rsi status", "MANIFESTO.sha256", "--authorized",
                  "--yes-i-reviewed", "PROPOSTO", "VALIDADO", "REJEITADO", "APLICADO", "DESCARTADO",
                  "ID completo", "rede", "orçamento"):
        assert termo in texto, termo


def test_readme_aponta_para_o_runbook():
    assert "docs/auto-rsi.md" in (RAIZ / "README.md").read_text(encoding="utf-8")


def _opcoes_do_ciclo():
    import argparse
    from unittest.mock import patch

    from anaconda_harness import rsi

    capturados = {}

    def capturar(parser, args=None, namespace=None):
        capturados["parser"] = parser
        raise SystemExit(0)

    with patch.object(argparse.ArgumentParser, "parse_args", capturar):
        try:
            rsi.main_cli(["ciclo"])
        except SystemExit:
            pass
    sub = next(a for a in capturados["parser"]._actions if isinstance(a, argparse._SubParsersAction))
    return [opcao for acao in sub.choices["ciclo"]._actions if not acao.required
            for opcao in acao.option_strings if opcao not in ("-h", "--help")]


def test_guia_lista_todas_as_opcoes_do_ciclo():
    texto = (RAIZ / "docs" / "auto-rsi.md").read_text(encoding="utf-8")
    opcoes = _opcoes_do_ciclo()
    assert "--max-saida" in opcoes
    faltando = [opcao for opcao in opcoes if f"`{opcao}" not in texto]
    assert not faltando, faltando


def test_guia_descreve_reserva_motivos_de_parada_e_entrada_base():
    texto = (RAIZ / "docs" / "auto-rsi.md").read_text(encoding="utf-8")
    for termo in ("max_tokens_previsto", "max_custo_previsto", "entrada `base`", "prazo", "max_ciclos",
                  "max_tokens", "max_custo_usd", "IntegridadeViolada", "REGUA_ALTERADA", "physical_lines"):
        assert termo in texto, termo
